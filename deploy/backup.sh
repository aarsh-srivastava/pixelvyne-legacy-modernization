#!/usr/bin/env bash
# Back up the platform database (projects, files, runs, fixes, users, audit) to deploy/backups/.
# Run daily from cron on the server, e.g.:  17 2 * * *  cd /opt/pixelvyne && deploy/backup.sh
# Keeps the last KEEP_DAYS days (default 14). The test target is throwaway and is not backed up.
set -euo pipefail
cd "$(dirname "$0")/.."
KEEP_DAYS=${KEEP_DAYS:-14}
mkdir -p deploy/backups
out="deploy/backups/pixelvyne-$(date -u +%Y%m%dT%H%M%SZ).dump"
docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod exec -T app-db \
  pg_dump -U pixelvyne -d pixelvyne --format=custom > "$out.partial"
mv "$out.partial" "$out"
chmod 600 "$out"
find deploy/backups -name 'pixelvyne-*.dump' -mtime +"$KEEP_DAYS" -delete
echo "backup written: $out ($(du -h "$out" | cut -f1))"
