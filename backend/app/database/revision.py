"""Is the platform database at the revision this code was written for?

Nothing migrates the database on its own: a migration is an explicit command (UPGRADE_COMMAND, or
deploy/upgrade.sh on a hosted stack). In exchange, nothing runs on a database at another revision:

* the API stays alive but is not ready (503) and refuses every request but health (SchemaGuard);
* the worker does not start (app/worker.py), and checks again before each task (orchestration/tasks.py).

An older database lacks columns the code needs. A newer one is refused too, even when its columns
would fit: older code ignores what a newer revision added and can store rows without it.

Reading the revision never changes the database.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text
from starlette.concurrency import run_in_threadpool

log = logging.getLogger("pixelvyne.revision")

UPGRADE_COMMAND = "docker compose run --rm api alembic upgrade head"
#: The advisory lock every migration takes (alembic/env.py). Any fixed number; per database.
MIGRATION_LOCK_KEY = 7_283_001
#: How long the API trusts its last look at the revision.
RECHECK_SECONDS = 5.0

_SCRIPTS = Path(__file__).resolve().parents[2] / "alembic"
_NUMBERED = re.compile(r"\d{4}")


@dataclass(frozen=True)
class Revision:
    state: str          # current, empty, behind, newer, unknown or unreachable
    message: str        # safe to show: revisions and what to do, never a URL

    @property
    def ok(self) -> bool:
        return self.state == "current"


@lru_cache(maxsize=1)
def _code() -> tuple[frozenset[str], frozenset[str]]:
    """The head revision(s) and every known revision, read once: they must stay those of the code this
    process loaded, even if another branch is checked out under it."""
    config = Config()
    config.set_main_option("script_location", str(_SCRIPTS))
    scripts = ScriptDirectory.from_config(config)
    return frozenset(scripts.get_heads()), frozenset(s.revision for s in scripts.walk_revisions())


def check(engine: Engine) -> Revision:
    """Compare the database's revision with the code's. Never raises for the database's own failures."""
    heads, known = _code()
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())       # Alembic's own reader logs two lines a look
            recorded = "alembic_version" in tables
            found = frozenset(conn.scalars(text("SELECT version_num FROM alembic_version")) if recorded else ())
    except Exception as exc:  # noqa: BLE001 - the driver's text could hold the URL: its type only
        return Revision("unreachable", f"The database revision could not be read ({type(exc).__name__}).")
    if found == heads:
        return Revision("current", "ok")
    shown = f"database revision: {', '.join(sorted(found)) or 'none'}; code expects: {', '.join(sorted(heads))}"
    upgrade = f"Stop the API and the worker, back up, then run: {UPGRADE_COMMAND} (hosted stack: deploy/upgrade.sh)."
    if not found and tables - {"alembic_version"}:
        return Revision("unknown", f"The database has tables but no recorded revision ({shown}). Find out what "
                                   "created them before migrating it.")
    if not found:
        return Revision("empty", f"The database has not been set up ({shown}). Run: {UPGRADE_COMMAND}")
    if found <= known:
        return Revision("behind", f"The database is older than this code ({shown}). {upgrade}")
    strange = found - known
    if all(_NUMBERED.fullmatch(r) and r > max(heads) for r in strange):
        return Revision("newer", f"The database was migrated by newer code ({shown}). Run the code that has that "
                                 "revision. Do not downgrade the database: that can lose data.")
    return Revision("unknown", f"The database is at a revision this code does not know ({shown}). Run the code that "
                               "has that revision.")


class SchemaGuard:
    """ASGI middleware: 503 for every API request but health while the revision does not match.

    Active from the server's start-up to its shutdown (the lifespan every ASGI server runs). It looks
    again every RECHECK_SECONDS, so the API serves as soon as the database is migrated, and stops if
    the database is migrated under it."""

    def __init__(self, app: Any, engine: Callable[[], Engine]):
        self.app, self.engine = app, engine
        self.active = False
        self.last: tuple[float, Revision] | None = None
        self.looking = asyncio.Lock()

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            self.active, self.last, self.looking = True, None, asyncio.Lock()      # a lock belongs to one event loop
            await self._look()
            try:
                await self.app(scope, receive, send)
            finally:
                self.active = False
            return
        path = scope.get("path", "")
        if (self.active and scope["type"] == "http" and path.startswith("/api/")
                and path not in ("/api/v1/health", "/api/v1/health/ready")):
            found = await self._look()
            if not found.ok:
                await _refuse(send, found.message)
                return
        await self.app(scope, receive, send)

    async def _look(self) -> Revision:
        async with self.looking:            # requests at the same moment share one look
            if self.last and time.monotonic() - self.last[0] < RECHECK_SECONDS:
                return self.last[1]
            found = await run_in_threadpool(check, self.engine())
            if not found.ok and (self.last is None or self.last[1] != found):
                log.error("not serving requests: %s", found.message)
            self.last = (time.monotonic(), found)
            return found


async def _refuse(send: Any, message: str) -> None:
    body = json.dumps({"detail": message}).encode()
    await send({"type": "http.response.start", "status": 503,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
