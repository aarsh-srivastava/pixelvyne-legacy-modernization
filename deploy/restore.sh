#!/usr/bin/env bash
# Restore the platform database from a backup made by backup.sh. Stops the API and worker first,
# replaces every table, migrates the restored database to this code's revision, then starts them
# again. If a step fails, they stay stopped.
#   deploy/restore.sh deploy/backups/pixelvyne-20270115T021700Z.dump
set -euo pipefail
cd "$(dirname "$0")/.."
file=${1:?the .dump file to restore}
[ -s "$file" ] || { echo "no such backup: $file"; exit 1; }
read -r -p "This replaces every project, run, user and audit event with the backup's. Type RESTORE: " ok
[ "$ok" = "RESTORE" ] || { echo "Nothing was changed."; exit 1; }
compose="docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod"
$compose stop api worker
$compose exec -T app-db pg_restore -U pixelvyne -d pixelvyne --clean --if-exists --no-owner < "$file"
$compose run --rm -T api alembic upgrade head
$compose start api worker
echo "restored from $file"
