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
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            _take_turns(connection)
            with _bounded("A table stayed in use for {s} s, so the migration gave up. Stop the API and the "
                          "worker, then run it again."):
                context.run_migrations()


def _take_turns(connection) -> None:
    """One migration at a time per database, and no wait without an end. Both settings last until the
    transaction ends, so a revision that commits midway (autocommit_block) must take the lock again."""
    connection.execute(text(f"SET LOCAL lock_timeout = '{settings.MIGRATION_LOCK_TIMEOUT_SECONDS}s'"))
    with _bounded("Gave up after {s} s: another migration of this database is running."):
        connection.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": MIGRATION_LOCK_KEY})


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
