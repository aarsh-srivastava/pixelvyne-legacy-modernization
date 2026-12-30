# shellcheck shell=bash
# One restore, upgrade or backup at a time for this deployment. Sourced by the three scripts.
# A file lock of the host, not a database lock: it covers every database, survives a database restart,
# and the kernel releases it when the last process holding it ends, however it ends. It is tied to the
# Compose project, not to a checkout.
# upgrade.sh runs backup.sh while it holds the lock. No variable says so, because anybody could set one:
# the child inherits the open file itself (descriptor 9), and locking that again succeeds at once only
# if it is the one that holds the lock. Any other caller has to get the lock like everybody else.
# Single host only: it cannot see a script on another machine, so a remote Docker endpoint is refused.
maintenance_lock() {      # $1: seconds to wait (default: do not wait)
  local file=/run/lock/${COMPOSE_PROJECT_NAME:-pixelvyne-prod}-maintenance.lock endpoint
  endpoint=$(docker context inspect -f '{{.Endpoints.docker.Host}}') || exit 1
  case $endpoint in unix://*) ;; *) echo "Run this on the server itself: Docker is at $endpoint, where the maintenance lock does not reach." >&2; exit 1 ;; esac
  [ -e "$file" ] || (umask 022; : > "$file")
  [ /proc/$$/fd/9 -ef "$file" ] || exec 9< "$file"
  flock -w "${1:-0}" 9 || { echo "Another restore, upgrade or backup is running (sudo fuser -v $file). Nothing was done." >&2; exit 75; }
  [ /proc/$$/fd/9 -ef "$file" ] || { echo "$file was replaced meanwhile. Nothing was done; run this again." >&2; exit 75; }
  # Somebody may have deleted the file while a script held it: then the file locked here is a new one.
  [ -z "$(find /proc/[0-9]*/fd -lname "$file (deleted)" 2> /dev/null)" ] \
    || { echo "$file was deleted while another restore, upgrade or backup is running. Nothing was done." >&2; exit 75; }
}

# An unfinished restore is recorded in four places, so that losing some of them is noticed:
#   record   the table pv_restore in the database "postgres". It is written first and removed last.
#   fence    the block below, at the very top of pg_hba.conf
#   copy     pg_hba.conf.pv-fenced, the fenced file as it was written
#   comment  the comment of the restored database itself. It starts with "unfinished" until the record is removed.
# All of them name the same databases. The scripts of one restore never leave them in disagreement, whatever
# crashes: only the fence and the copy can be missing while the record is there.
fence_rules='host pixelvyne pv_restore_check all scram-sha-256
host all all all reject
host replication all all reject'
fence_names='target=[0-9]+ source=[0-9]+ previous=[a-z0-9_]+ failed=[a-z0-9_]+'
fence_block="# pv-fence begin ($fence_names)
$fence_rules
# pv-fence end
"
# Prints nothing if no restore is unfinished and nothing is left of one. Else one word and the record:
#   valid       exactly one fence, its five exact lines at the very top, read by PostgreSQL as its first
#               three rules, and no error in the file
#   duplicate   the same, with further whole fences below it
#   malformed   PostgreSQL cannot read the file, so it still uses the rules it loaded before
#   missing     no fence, or one with something above it
#   damaged     parts of a fence that are not a whole one
#   conflict    the record is gone or unreadable while a fence, a copy or an "unfinished" live database is left,
#               or they name different databases
# An unreadable answer is an error, never "nothing".
fence_state() {
  $compose exec -T app-db psql -U pixelvyne -d postgres -XAtq -v ON_ERROR_STOP=1 \
    -v block="$fence_block" -v names="$fence_names" -f - << 'SQL'
SELECT to_regclass('public.pv_restore') IS NOT NULL AS known \gset
\if :known
SELECT coalesce((SELECT string_agg(record, ' and ') FROM public.pv_restore), 'empty') AS record \gset
\else
\set record ''
\endif
WITH d AS (SELECT oid::text AS live, coalesce(shobj_description(oid, 'pg_database'), '') AS comment
           FROM pg_database WHERE datname = 'pixelvyne'),
f AS (SELECT :'record' AS record, (SELECT live FROM d) AS live, coalesce((SELECT comment FROM d), '') AS comment, pg_read_file(current_setting('hba_file')) AS now,
             pg_read_file(current_setting('hba_file') || '.pv-fenced', true) AS copy),
g AS (SELECT *, substring(now FROM '(?n)^' || :'block') AS fence, substring(copy FROM '\A' || :'block') AS copied,
             substring(record FROM '\A(' || :'names' || ')( exposed=yes)?( accepted=yes)?\Z') AS named,
             regexp_replace(now, '(?n)^' || :'block', '', 'g') ~ 'pv-fence' AS parts,
             EXISTS (SELECT FROM regexp_matches(now, '(?n)^' || :'block', 'g') AS other
                     WHERE other[1] <> substring(record FROM :'names')) AS others,
             live = substring(record FROM 'target=([0-9]+)')
               AND comment !~ (' previous=' || substring(record FROM 'previous=([a-z0-9_]+)') || '$') AS foreign_comment FROM f),
r AS (SELECT count(*) FILTER (WHERE error IS NOT NULL) AS errors,
             array_agg(concat_ws(' ', line_number, type, database, user_name, coalesce(address, 'local'), auth_method, options)
                       ORDER BY rule_number) FILTER (WHERE rule_number <= 3)
             = ARRAY['2 host {pixelvyne} {pv_restore_check} all scram-sha-256', '3 host {all} {all} all reject',
                     '4 host {replication} {all} all reject'] AS first
      FROM pg_hba_file_rules)
SELECT CASE WHEN record = '' AND copy IS NULL AND now !~ 'pv-fence' AND comment !~ '^unfinished' THEN ''
            WHEN named IS NULL OR fence <> named OR copied <> named OR others OR foreign_comment THEN 'conflict ' || record
            WHEN errors > 0 THEN 'malformed ' || record
            WHEN parts THEN 'damaged ' || record
            WHEN fence IS NULL OR now !~ ('\A' || :'block') OR first IS NOT TRUE THEN 'missing ' || record
            WHEN regexp_count(now, '(?n)^# pv-fence begin') > 1 THEN 'duplicate ' || record
            ELSE 'valid ' || record END
FROM g, r;
SQL
}
refuse_unfinished_restore() {
  local state
  state=$(fence_state) || { echo "The database server does not answer, so it is not known whether a restore is unfinished." >&2; exit 1; }
  [ -z "$state" ] || { echo "A restore is not finished. Run: deploy/restore.sh --resume" >&2; exit 1; }
}
