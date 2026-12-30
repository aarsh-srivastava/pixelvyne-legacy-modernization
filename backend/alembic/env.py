import io
import sys
from contextlib import contextmanager
from logging.config import fileConfig

from alembic import context
from alembic.util import CommandError
from sqlalchemy import engine_from_config, pool, text
from sqlalchemy.exc import OperationalError

from app.config import settings
from app.database import Base
from app.database.revision import MIGRATION_LOCK_KEY

config = context.config
config.set_main_option("sqlalchemy.url", settings.APP_DATABASE_URL)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    script = io.StringIO()                 # written out only when every step was allowed
    context.configure(
        output_buffer=script,
        on_version_apply=_refuse_offline_loss,
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()
    (config.output_buffer or sys.stdout).write(script.getvalue())


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True,
                          on_version_apply=_refuse_loss)
        with context.begin_transaction():
            _take_turns(connection)
            _count_what_a_downgrade_would_lose(connection)
            _refuse_purge(connection)
            with _bounded("A table stayed in use for {s} s, so the migration gave up. Stop the API and the "
                          "worker, then run it again."):
                context.run_migrations()


def _take_turns(connection) -> None:
    """One migration at a time per database, and no wait without an end. Both settings last until the
    transaction ends, so a revision that commits midway (autocommit_block) must take the lock again."""
    connection.execute(text(f"SET LOCAL lock_timeout = '{settings.MIGRATION_LOCK_TIMEOUT_SECONDS}s'"))
    with _bounded("Gave up after {s} s: another migration of this database is running."):
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK_KEY})


# What a downgrade through a revision would destroy for good. No override (migration 0007 design, section 8).
_LOSS = {"0004": 0, "0006": 0}
_WHY = {
    "0004": "Downgrade refused: going below revision 0004 deletes audit_events, which holds {n} schema-map "
            "decision(s). Without them a confirmed map could come back as another one. Nothing was changed.",
    "0006": "Downgrade refused: going below revision 0006 deletes the schema map of {n} run(s), and they cannot be "
            "worked out again. Nothing was changed.",
}
_PURGE = ("Refused: stamp --purge forgets the revision first, so what it goes below cannot be checked, and this database "
          "holds {what}. Stamp without --purge, or to the newest revision. Nothing was changed.")
_UNRECORDED: list[str] = []         # the projects whose current map has no trusted record, as 0007 names them
_WHY_UNRECORDED = ("Downgrade refused: going below revision 0006 deletes {what}. Upgrade to 0007 and set or confirm "
                   "each map first. Nothing was changed.")
_OFFLINE = ("Refused: an offline (--sql) downgrade through revision {r} cannot check what it would delete. Run the "
            "downgrade against the database instead. No SQL was written.")


def _refuse_below_0007(connection, scripts) -> None:
    """A stamp runs no downgrade(), so 0007's own refusal is asked for here."""
    if connection.execute(text("SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('projects') "
                               "AND attname = 'schema_map_state' AND NOT attisdropped")).first():
        scripts.get_revision("0007").module.refuse_while_blocked(connection)


def _refuse_purge(connection) -> None:
    """stamp --purge forgets the revision first, so no step shows what it goes below. Unless it goes to the
    head, it is refused while there is anything any downgrade would be refused for."""
    if not context.get_context().opts.get("purge"):
        return
    target = context.get_revision_argument()
    if target and [r.revision for r in context.script.get_revisions(target)] == [context.get_head_revision()]:
        return
    if _UNRECORDED:
        raise CommandError(_PURGE.format(what=_UNRECORDED[0]))
    for revision, what in (("0006", "the schema map of {n} run(s)"), ("0004", "{n} schema-map decision(s)")):
        if _LOSS[revision]:
            raise CommandError(_PURGE.format(what=what.format(n=_LOSS[revision])))
    _refuse_below_0007(connection, context.script)


def _count_what_a_downgrade_would_lose(connection) -> None:
    """Before any step. The SHARE locks wait for writes in progress and hold new ones back until this
    command ends, so nothing can be added between the count and the step."""
    def has(table: str, column: str) -> bool:
        return bool(connection.execute(text(
            "SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass(:t) AND attname = :c AND NOT attisdropped"),
            {"t": table, "c": column}).first())

    with _bounded("A table stayed in use for {s} s, so the migration gave up. Stop the API and the "
                  "worker, then run it again."):
        if has("projects", "schema_map"):      # first, in the order in which the API writes them
            connection.execute(text("LOCK TABLE projects IN SHARE MODE"))
        if has("audit_events", "action"):
            connection.execute(text("LOCK TABLE audit_events IN SHARE MODE"))
            _LOSS["0004"] = connection.execute(text(
                "SELECT count(*) FROM audit_events WHERE action IN "
                "('schema_map_repair', 'schema_map_confirmed', 'schema_map_changed') "
                "OR (action = 'project_created' AND coalesce(detail, '{}'::jsonb) ? 'state')")).scalar()
        if has("migration_runs", "schema_map"):
            connection.execute(text("LOCK TABLE migration_runs IN SHARE MODE"))
            _LOSS["0006"] = connection.execute(text(
                "SELECT count(*) FROM migration_runs WHERE schema_map IS NOT NULL")).scalar()
        if has("projects", "schema_map"):
            _UNRECORDED.extend(filter(None, [context.script.get_revision("0007").module.unrecorded_maps(connection)]))


def _taken_back(step) -> tuple[str, ...]:
    """The revisions this step goes below. A downgrade takes one at a time; a stamp jumps over several and
    names only the first."""
    if not step.is_stamp:
        return step.up_revision_ids
    return tuple(s.revision for s in step.revision_map.iterate_revisions(
        step.up_revision_ids, (step.down_revision_ids or ("base",))[0], select_for_downgrade=True))


def _refuse_loss(*, ctx, step, **_) -> None:
    """After each step, inside the one transaction: raising undoes every step of the command."""
    if not step.is_upgrade:
        for revision in _taken_back(step):
            if step.is_stamp and revision == "0007":
                _refuse_below_0007(ctx.connection, step.revision_map)
            if _LOSS.get(revision):
                raise CommandError(_WHY[revision].format(n=_LOSS[revision]))
            if revision == "0006" and _UNRECORDED:
                raise CommandError(_WHY_UNRECORDED.format(what=_UNRECORDED[0]))


def _refuse_offline_loss(*, step, **_) -> None:
    if not step.is_upgrade:
        for revision in _taken_back(step):
            if revision in ("0004", "0006", "0007"):
                raise CommandError(_OFFLINE.format(r=revision))


@contextmanager
def _bounded(message: str):
    try:
        yield
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":        # lock_not_available
            raise
        raise CommandError(message.format(s=settings.MIGRATION_LOCK_TIMEOUT_SECONDS)
                           + " Nothing was changed.") from exc


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
