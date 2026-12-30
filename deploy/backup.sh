#!/usr/bin/env bash
# Back up the platform database (projects, files, runs, fixes, users, audit) to deploy/backups/.
# Run daily from cron on the server, e.g.:  17 2 * * *  cd /opt/pixelvyne && deploy/backup.sh
# Keeps the last KEEP_DAYS days (default 14). The test target is throwaway and is not backed up.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -r deploy/maintenance-lock.sh ] || { echo "deploy/maintenance-lock.sh is missing. Nothing was done." >&2; exit 1; }
. deploy/maintenance-lock.sh
maintenance_lock "${BACKUP_LOCK_SECONDS:-3600}"      # waits for a restore or upgrade, then fails
compose="docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod"
refuse_unfinished_restore
KEEP_DAYS=${KEEP_DAYS:-14}
umask 077                  # readable only by this user from the first byte: it holds every user and project
mkdir -p deploy/backups
out="deploy/backups/pixelvyne-$(date -u +%Y%m%dT%H%M%SZ).dump"
trap 'rm -f "$out.partial"' EXIT      # only this run's own unfinished file
$compose exec -T app-db \
  pg_dump -U pixelvyne -d pixelvyne --format=custom > "$out.partial"
mv "$out.partial" "$out"
find deploy/backups -name 'pixelvyne-*.dump' -mtime +"$KEEP_DAYS" -delete
echo "backup written: $out ($(du -h "$out" | cut -f1))"
