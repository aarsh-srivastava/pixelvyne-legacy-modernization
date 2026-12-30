#!/usr/bin/env bash
# Upgrade the hosted stack to the code in this checkout: build, stop the API and worker, back up,
# migrate the database, start. Nothing else migrates it: the API and worker refuse to run on a
# database at another revision (backend/app/database/revision.py).
#   git pull && deploy/upgrade.sh
# If a step fails after the stop, the API and worker stay stopped and the backup is kept.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -r deploy/maintenance-lock.sh ] || { echo "deploy/maintenance-lock.sh is missing. Nothing was done." >&2; exit 1; }
. deploy/maintenance-lock.sh
maintenance_lock
compose="docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod"
$compose up -d --wait app-db
refuse_unfinished_restore
$compose build
stopped=""
trap '[ -z "$stopped" ] || echo "UPGRADE FAILED: the API and worker are stopped. Fix the problem above, then run this again." >&2' ERR
stopped=1
echo "stopping the API and worker; a run in progress finishes first (at most 15 minutes)"
$compose stop api
$compose stop -t 960 worker      # -t: a container keeps the stop time it was created with
deploy/backup.sh
$compose run --rm -T api alembic upgrade head
stopped=""
$compose up -d --wait || { echo "The database is migrated, but the stack did not come up healthy. See: $compose logs api worker" >&2; exit 1; }
echo "upgraded; check: $compose ps"
