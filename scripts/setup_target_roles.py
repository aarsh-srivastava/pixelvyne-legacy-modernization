"""Create (or re-restrict) the two least-privilege roles in the target sandbox.

Usage, from the repo root on your laptop, after seed_target.py:
    python scripts/setup_target_roles.py

pv_deployer creates and owns converted objects; pv_runner executes them during
validation. Neither is a superuser. Run it again after every seed_target.py,
because seeding recreates the public schema and its grants.

With --schema-owner it also creates pv_schema_owner, which creates and owns the
tables when a run makes them itself. Leave it out for a target prepared by hand.

Connects as the sandbox admin (TARGET_DATABASE_URL_HOST, default as below). Role
passwords come from PV_DEPLOYER_PASSWORD / PV_RUNNER_PASSWORD /
PV_SCHEMA_OWNER_PASSWORD; the defaults are
for the local throwaway sandbox only.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

ADMIN_URL = os.getenv("TARGET_DATABASE_URL_HOST", "postgresql://sandbox:sandbox@localhost:5433/target")
DEPLOYER_PASSWORD = os.getenv("PV_DEPLOYER_PASSWORD", "pv_deployer")
RUNNER_PASSWORD = os.getenv("PV_RUNNER_PASSWORD", "pv_runner")
SCHEMA_OWNER_PASSWORD = os.getenv("PV_SCHEMA_OWNER_PASSWORD", "pv_schema_owner")


def main(argv: list[str] | None = None) -> int:
    from dev_only import require_development

    require_development("setup_target_roles.py")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--schema-owner", action="store_true", help="also create pv_schema_owner")
    args = parser.parse_args(argv)
    import psycopg

    from app.migration.target_roles import (
        DEPLOYER_ROLE, RUNNER_ROLE, SCHEMA_OWNER_ROLE, ensure_roles, ensure_schema_owner, role_report,
    )

    with psycopg.connect(ADMIN_URL) as conn:
        db = conn.execute("SELECT current_database()").fetchone()[0]
        if db != "target":
            print(f"Refusing to change roles in database '{db}': expected 'target'.")
            return 1
        ensure_roles(conn, deployer_password=DEPLOYER_PASSWORD, runner_password=RUNNER_PASSWORD)
        roles = (DEPLOYER_ROLE, RUNNER_ROLE)
        if args.schema_owner:
            ensure_schema_owner(conn, password=SCHEMA_OWNER_PASSWORD)
            roles += (SCHEMA_OWNER_ROLE,)
        for role in roles:
            facts = role_report(conn, role)
            unsafe = [k for k in ("superuser", "createdb", "createrole", "replication", "bypassrls") if facts[k]]
            if unsafe or facts["member_of"]:
                print(f"{role}: NOT restricted: {unsafe or facts['member_of']}")
                return 1
            print(f"{role}: restricted (no superuser, no createdb/createrole, member of no roles)")
    print("Roles ready. Connect as pv_deployer to deploy and pv_runner to validate.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
