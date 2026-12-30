#!/usr/bin/env bash
# PROTOTYPE v7 for design review, not for use on a real server.
# Needs deploy/maintenance-lock.sh beside it: the lock and fence_state(), shared with upgrade.sh and backup.sh.
#   deploy/restore.sh FILE.dump          restore a backup
#   deploy/restore.sh --resume           after an interruption: finish, or go back, and reopen the site
#   deploy/restore.sh --undo [PREVIOUS]  explicit recovery: go back to a kept database, leaving newer work behind
#
# * The name "pixelvyne" always belongs to one complete database (the swap is one transaction).
# * From before the swap until every check has passed, a fence is up: PostgreSQL itself rejects every
#   network connection to every database (pg_hba.conf), whatever the client or account. The platform's account is a superuser, so
#   read-only settings do not bind it; a connection it cannot open does. This script uses the socket
#   inside the database container, which the API and worker containers cannot reach.
#   The checks sign in with a temporary account that can only read. The fence and the record of the unfinished restore are
#   in the data volume and survive crashes and restarts. If they disagree, nothing is guessed: the site
#   stays closed and both databases are kept.
#   Fence up: the promoted database has accepted no write, so going back is safe and automatic.
#   Fence down: going back is only ever done by --undo.
# * Nothing is dropped except this run's own unfinished copy, and only before the swap is sent.
set -euo pipefail
cd "$(dirname "$0")/.."
[ -r deploy/maintenance-lock.sh ] || { echo "deploy/maintenance-lock.sh is missing. Nothing was done." >&2; exit 1; }
. deploy/maintenance-lock.sh
project=${COMPOSE_PROJECT_NAME:-pixelvyne-prod}
compose="docker compose -f deploy/docker-compose.prod.yml --env-file deploy/env.prod"
stamp=$(date -u +%Y%m%dt%H%M%Sz)
new=pixelvyne_restore_$stamp
checker=$project-restore-check
RESERVE_KB=$((2 * 1024 * 1024))
WAIT=${RESTORE_WAIT_SECONDS:-180}
role=pv_restore_check
SESSION_END="UPDATE user_sessions SET revoked = true WHERE NOT revoked"

say() { echo "== $*"; }
ask() {     # $1: what is about to happen, $2: the word that agrees. No answer within ten minutes is a no: the lock is held meanwhile.
  local answer=""
  read -r -t "${RESTORE_ANSWER_SECONDS:-600}" -p "$1 Type $2: " answer || echo >&2
  [ "$answer" = "$2" ]
}
die() { echo "RESTORE FAILED: $*" >&2; exit 1; }
sql() { $compose exec -T app-db psql -U pixelvyne -d "$1" -XAtq -v ON_ERROR_STOP=1 -c "$2" < /dev/null; }
oid() { sql postgres "SELECT oid FROM pg_database WHERE datname = '$1'"; }
note() { sql postgres "SELECT coalesce(shobj_description(oid, 'pg_database'), '') FROM pg_database WHERE datname = '$1'"; }
leftovers() { sql postgres "SELECT datname || '  ' || pg_size_pretty(pg_database_size(oid)) FROM pg_database
                            WHERE datname LIKE 'pixelvyne\_%' ORDER BY datname"; }
state_is() {     # is the fence in one of these states? "none" for no fence
  local state want
  state=$(fence_state) || die "the database server does not answer."
  state=${state%% *}
  for want in "$@"; do [ "${state:-none}" = "$want" ] && return 0; done
  return 1
}
# Every decision about an unfinished restore is made on one answer of the server, read here. No answer, or one without
# the names of the databases, stops the script: it must never pass for "not accepted" or "not exposed".
read_record() {
  seen=$(fence_state) && [[ $seen =~ $fence_names ]] \
    || die "the record of the unfinished restore could not be read, so nothing was decided. The site is closed. Run: deploy/restore.sh --resume"
}
recorded() { sed -n "s/.* $1=\([a-z0-9_]*\).*/\1/p" <<< "$seen"; }      # from what read_record or its caller read last
record_flag() {      # $1: exposed (the fence was not in place all the time) or accepted (no way back)
  sql postgres "UPDATE pv_restore SET record = record || ' $1=yes' WHERE record NOT LIKE '% $1=yes%'"
}

# $1 database, $2 text to record. Everyone is signed out of the database being prepared, never of the live one.
prepare() { sql "$1" "BEGIN; $SESSION_END; COMMENT ON DATABASE $1 IS 'unfinished $2'; COMMIT"; }
# A new database starts with PostgreSQL's default access rights, and a backup does not hold those of the database
# itself. So the copy gets the rights the live database has: a restore must not let anyone in who was kept out.
same_access() {     # $1: the copy
  $compose exec -T app-db psql -U pixelvyne -d postgres -XAtq -v ON_ERROR_STOP=1 -v copy="$1" << 'SQL'
\set rights '(SELECT (aclexplode(coalesce(datacl, acldefault(''d'', datdba)))).* FROM pg_database WHERE datname = '
SELECT format('REVOKE ALL ON DATABASE %I FROM %s', :'copy', CASE grantee WHEN 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(grantee)) END)
FROM :rights :'copy') AS r GROUP BY grantee \gexec
SELECT format('GRANT %s ON DATABASE %I TO %s%s', privilege_type, :'copy',
              CASE grantee WHEN 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(grantee)) END,
              CASE WHEN is_grantable THEN ' WITH GRANT OPTION' ELSE '' END)
FROM :rights 'pixelvyne') AS r \gexec
SELECT '== not carried over, set by hand if wanted: ' || coalesce('ALTER ROLE ' || setrole::regrole || ' IN DATABASE', 'ALTER DATABASE')
       || ' pixelvyne SET ' || unnest(setconfig)
FROM (SELECT nullif(setrole, 0) AS setrole, setconfig FROM pg_db_role_setting
      WHERE setdatabase = (SELECT oid FROM pg_database WHERE datname = 'pixelvyne')) AS s;
SQL
}

# Rewrites pg_hba.conf and has the server load it. $2: the names in the record.
#   raise    puts the fence at the top; only into a file that holds nothing of a fence
#   lower    takes out this restore's fence; only if it is the only one, whole and at the very top (no fence at all is fine)
#   repair   used by --resume and --undo only: keeps the file as it is beside the new one, takes out whole fences
#            wherever they stand, and puts one at the top. Never if anything else of a fence is left.
# In every other case the file is not touched. The new file replaces the old one in one step, so a crash leaves
# either the one or the other. PostgreSQL ignores a file it cannot read, so the result is read back.
write_fence() {
  [ "$1" = lower ] || [ -n "$2" ] || { echo "The names for the fence are not known." >&2; return 1; }
  $compose exec -T -u postgres app-db bash -euc '
    mode=$1; own="# pv-fence begin $2"$'\''\n'\''$3$'\''\n# pv-fence end\n'\''; any="(^|"$'\''\n'\''")$4"
    f=$(psql -U pixelvyne -d postgres -XAtc "SHOW hba_file"); [ -s "$f" ]
    now=$(cat "$f"; echo .); now=${now%.}; rest=$now
    case $mode in
      lower) rest=${now#"$own"} ;;
      repair) while [[ $rest =~ $any ]]; do rest=${rest/"${BASH_REMATCH[0]}"/"${BASH_REMATCH[1]}"}; done ;;
    esac
    case $rest in *pv-fence*) echo "pg_hba.conf holds a fence, or parts of one, that do not belong there. It is not touched." >&2; exit 1 ;; esac
    if [ $mode = repair ]; then
      kept=$f.pv-exposed; [ "$rest" = "$now" ] || [ "${now#"$own"}" = "$now" ] || kept=$f.pv-damaged
      cp -p --backup=numbered "$f" "$kept"; sync "$kept"
    fi
    put() { cp -p "$f" "$f.pv"; cat > "$f.pv"; sync "$f.pv"; mv "$f.pv" "$1"; sync "$(dirname "$f")"; }
    if [ $mode != lower ]; then
      rest=$own$rest
      printf "%s" "$rest" | put "$f.pv-fenced"
    fi
    printf "%s" "$rest" | put "$f"' fence "$1" "$2" "$fence_rules" "$fence_block" < /dev/null || return 1
  reload
}
names() {     # empty if there is no record; fails if the server does not answer
  local state
  state=$(fence_state) || return 1
  grep -oE "$fence_names" <<< "$state" || true
}
# Whatever is left in the file becomes something lower_fence accepts. Only for --resume and --undo.
one_fence() {
  local n
  state_is valid || { n=$(names) && { write_fence lower "$n" 2> /dev/null || write_fence repair "$n"; }; }
}
reload() {
  [ "$(sql postgres "SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL")" = 0 ] \
    || { echo "PostgreSQL cannot read pg_hba.conf, so it keeps the rules it has." >&2; return 1; }
  [ "$(sql postgres "SELECT pg_reload_conf()")" = t ]
}
# Puts the kept copy back over a file that is malformed or holds parts of a fence. Works without a running
# server, because PostgreSQL does not start on a file it cannot read. Only a copy that is whole is used. If the
# fence in the damaged file is not intact, network connections may have been possible: the damaged file is then
# kept as .pv-exposed, which --resume records.
repair_fence() {
  $compose run --rm -T --no-deps -u postgres --entrypoint bash app-db -euc '
    f=$PGDATA/pg_hba.conf; copy=$f.pv-fenced; [ -s "$copy" ]
    [[ $(head -n 5 "$copy") =~ ^"# pv-fence begin "$1$'\''\n'\''"$2"$'\''\n'\''"# pv-fence end"$ ]]
    [ "$(grep -c pv-fence "$copy")" = 2 ]
    if cmp -s <(head -n 5 "$f") <(head -n 5 "$copy"); then kept=$f.pv-damaged; else kept=$f.pv-exposed; fi
    cp -p --backup=numbered "$f" "$kept"; cp -p "$copy" "$f.pv"; sync "$kept" "$f.pv"; mv "$f.pv" "$f"; sync "$PGDATA"' \
    fence "$fence_names" "$fence_rules" < /dev/null \
    || die "pg_hba.conf is damaged, and the kept copy pg_hba.conf.pv-fenced is missing or not whole, so it is not repaired.
The site is closed; both databases are kept. See deploy/README.md, \"Unclear restore state\"."
  say "put the kept copy of pg_hba.conf back; the damaged file is kept beside it."
}

# Neither the reload nor the file is trusted as proof: the platform's own account, from the API's and the
# worker's own container, settings and address, must be turned away by the server from every database that
# accepts connections, with and without SSL, also when it asks for a writable session. The names go through as one
# JSON argument, and the server has to name the database it refused: it refuses names that do not exist, too.
fence_holds() {
  local service names
  state_is valid || { echo "The fence is not in place: $(fence_state)" >&2; return 1; }
  names=$(sql postgres "SELECT json_agg(datname ORDER BY datname) FROM pg_database WHERE datallowconn") || return 1
  for service in api worker; do
    $compose run --rm -T --no-deps "$service" python -c '
import json, os, socket, sys, time, psycopg
from sqlalchemy.engine import make_url
u = make_url(os.environ["APP_DATABASE_URL"])
port = u.port or 5432
addresses = sorted({a[4][0] for a in socket.getaddrinfo(u.host, port, type=socket.SOCK_STREAM)})
def attempt(address, ssl, name):
    try:
        psycopg.connect(host=u.host, hostaddr=address, port=port, user=u.username, password=u.password, dbname=name,
                        sslmode=ssl, connect_timeout=10, options="-c default_transaction_read_only=off").close()
        return "accepted"
    except psycopg.OperationalError as e:
        return str(e)
for address in addresses:
    for ssl in ("disable", "require"):
        for name in json.loads(sys.argv[1]):
            for wait in (1, 1, 0):          # the server applies a reload within moments, not at once
                answer = attempt(address, ssl, name)
                if answer != "accepted": break
                time.sleep(wait)
            if ssl == "require" and "server does not support SSL" in answer: continue
            if "pg_hba.conf rejects connection" not in answer or f"database \"{name}\"," not in answer:
                sys.exit(f"The fence does not hold: {name} at {address}, SSL {ssl}: {answer}")' "$names" < /dev/null \
      || { echo "The fence could not be verified from the $service container." >&2; return 1; }
  done
}
raise_fence() {      # $1: OID to promote, $2: name for the live database, $3: name for a rejected one
  local source record
  source=$(oid pixelvyne) && [ -n "$source" ] || return 1
  record="target=$1 source=$source previous=$2 failed=$3"
  sql postgres "BEGIN; CREATE TABLE pv_restore (record text NOT NULL, rights text); INSERT INTO pv_restore VALUES ('$record'); COMMIT" || return 1
  write_fence raise "$record" && fence_holds
}
# The temporary account, with the right to connect if check_fenced had to give it that. PostgreSQL refuses to drop an
# account that owns anything or was granted anything else.
drop_checker="SET client_min_messages = error;
DO \$\$ BEGIN
  IF EXISTS (SELECT FROM pg_database, aclexplode(datacl) WHERE datname = 'pixelvyne' AND grantee = to_regrole('$role')) THEN
    REVOKE CONNECT ON DATABASE pixelvyne FROM $role;
  END IF; END \$\$;
DROP ROLE IF EXISTS $role"
lower_fence() {      # the record goes last: until then a crash is seen as an unfinished restore
  local names
  # an object it owns keeps the role from being dropped; that must not keep the site closed
  sql postgres "$drop_checker" \
    || { sql postgres "ALTER ROLE $role NOLOGIN PASSWORD NULL" \
         && echo "The temporary account $role is kept, unable to sign in, because it owns something (see above)." >&2; } || return 1
  names=$(names) && write_fence lower "$names" && state_is missing none || return 1
  $compose exec -T -u postgres app-db bash -euc '
    f=$(psql -U pixelvyne -d postgres -XAtc "SHOW hba_file"); rm -f "$f.pv-fenced"
    [ ! -e "$f.pv-exposed" ] || mv --backup=numbered "$f.pv-exposed" "$f.pv-damaged"; sync "$(dirname "$f")"' < /dev/null || return 1
  # with the record goes the word "unfinished" in the comment of the live database, in one transaction
  sql postgres "SET client_min_messages = error; BEGIN;
    DO \$\$ DECLARE c text := (SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = 'pixelvyne');
    BEGIN IF c LIKE 'unfinished %' THEN EXECUTE format('COMMENT ON DATABASE pixelvyne IS %L', substr(c, 12)); END IF; END \$\$;
    DROP TABLE IF EXISTS pv_restore; COMMIT" && state_is none
}

# One transaction: PostgreSQL applies all of it or none of it, whatever crashes.
# Database $1 gets the name $2; database $3 gets the name pixelvyne.
swap() {
  $compose exec -T -e PGAPPNAME="pv_swap_$stamp" app-db psql -U pixelvyne -d postgres -Xq -v ON_ERROR_STOP=1 -c "
    BEGIN;
    SET LOCAL lock_timeout = '10s';
    ALTER DATABASE $1 RENAME TO $2;
    ALTER DATABASE $2 ALLOW_CONNECTIONS false;
    ALTER DATABASE $3 ALLOW_CONNECTIONS true;
    ALTER DATABASE $3 RENAME TO pixelvyne;
    COMMIT" < /dev/null
}
# Which database is live, read from the server by OID. Never guessed from psql's exit code: the
# server can finish the commit after the client is gone.
outcome() {     # $1: the OID that should be live. Prints swapped, unchanged or unknown.
  local busy now i
  for i in $(seq 1 30); do
    sleep 1
    busy=$(sql postgres "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'pv_swap_$stamp'" 2>/dev/null) || continue
    [ "$busy" = 0 ] || continue
    now=$(oid pixelvyne 2>/dev/null) || continue
    if [ "$now" = "$1" ]; then echo swapped; else echo unchanged; fi
    return 0
  done
  echo unknown
}

# Nobody on the platform database, and nobody on the server over the network. Nobody is thrown out.
no_sessions() {
  local i left
  for i in $(seq 1 15); do
    left=$(sql postgres "SELECT string_agg(DISTINCT coalesce(nullif(application_name, ''), 'unnamed'), ', ')
                         FROM pg_stat_activity WHERE backend_type <> 'autovacuum worker'
                           AND (datname = 'pixelvyne' OR client_addr IS NOT NULL)") || return 1
    [ -n "$left" ] || return 0
    sleep 1
  done
  echo "Still connected to the database server: $left" >&2
  return 1
}
remove_checkers() { docker rm -f "$checker-api" "$checker-worker" "$checker-redis" > /dev/null 2>&1 || true; }
stop_site() {
  # The worker first, with the site still open: a run in progress finishes (at most 15 minutes), and
  # new ones wait in the queue. Then the site closes, for a short time only.
  echo "waiting for the worker to finish the run in progress, if there is one (at most 15 minutes)"
  # -t for the worker only: a container keeps the stop time it was created with, which can be 10 seconds,
  # and an API created by an older release ignores the signal, so it would hang for as long.
  $compose stop -t 960 worker && $compose stop web api || return 1
  remove_checkers
}
close_site() { stop_site && no_sessions; }

start_api() {
  $compose up -d --no-deps --no-recreate --wait --wait-timeout "$WAIT" api \
    || { echo "The API did not become ready." >&2; return 1; }
}
answers() {     # a worker's reply to a ping; the rest is the command that runs celery in its container
  local i
  for i in $(seq 1 20); do
    if "$@" celery -A app.worker:celery_app inspect ping -t 3 < /dev/null > /dev/null 2>&1; then return 0; fi
    sleep 2
  done
  echo "The worker does not answer." >&2
  return 1
}

healthy() {     # $1: container
  local state
  for _ in $(seq 1 "$WAIT"); do
    state=$(docker inspect -f '{{.State.Status}} {{.State.Health.Status}}' "$1") || return 1
    case $state in "running healthy") return 0 ;; running*) sleep 1 ;; *) break ;; esac
  done
  echo "The API did not become ready." >&2
  return 1
}

# Checks behind the fence. The real API and worker stay stopped: they could not connect, and the queue still
# holds the other database's tasks. Temporary containers with the same image and settings take their place,
# signed in with the temporary read-only account and with a temporary Redis of their own.
check_fenced() {
  state_is valid || { echo "The fence is not in place: $(fence_state)" >&2; return 1; }
  remove_checkers
  local service password ok=0
  password=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
  # Always a new account: dropping one left by an interrupted check takes its memberships and settings with it.
  # If PostgreSQL refuses to drop it, the check fails.
  $compose exec -T app-db psql -U pixelvyne -d postgres -Xq -v ON_ERROR_STOP=1 << SQL || ok=1
$drop_checker;
CREATE ROLE $role LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD '$password';
GRANT pg_read_all_data TO $role;
ALTER ROLE $role SET default_transaction_read_only = on;
SELECT 'GRANT CONNECT ON DATABASE pixelvyne TO $role' WHERE NOT has_database_privilege('$role', 'pixelvyne', 'CONNECT') \gexec
SQL
  [ $ok = 0 ] && take_rights && checker_only_reads && $compose run -d --no-deps --name "$checker-redis" redis > /dev/null || ok=1
  for service in api worker; do
    [ $ok = 0 ] || break
    APP_DATABASE_URL=postgresql+psycopg://$role:$password@app-db:5432/pixelvyne REDIS_URL=redis://$checker-redis:6379/0 \
      $compose run -d --no-deps --name "$checker-$service" -e APP_DATABASE_URL -e REDIS_URL "$service" > /dev/null || ok=1
  done
  [ $ok = 0 ] && healthy "$checker-api" && answers docker exec "$checker-worker" && checker_cannot_write || ok=1
  if [ $ok != 0 ]; then for service in api worker; do docker logs --tail 20 "$checker-$service" >&2 || true; done; fi
  remove_checkers
  give_rights || ok=1
  sql postgres "$drop_checker" || ok=1       # refused if it owns anything: then something was written
  return $ok
}
# What PostgreSQL lets every account create anywhere by default: large objects and temporary tables. Taken from
# PUBLIC while the temporary account exists. An administrator may have taken some of it away for good, so what is
# there is recorded first, and exactly that is given back. The platform's own account is a superuser and not affected.
creators='lo_creat(integer) lo_create(oid) lo_from_bytea(oid,bytea)'
rights() {     # who may do what with the live database and those functions, as one line of text
  sql pixelvyne "SELECT string_agg(line, ', ' ORDER BY line) FROM (
    SELECT concat_ws(' ', what, CASE WHEN grantor = owner THEN 'owner' ELSE grantor::text END,
      CASE grantee WHEN 0 THEN 'PUBLIC' WHEN owner THEN 'owner' ELSE grantee::text END, privilege_type, is_grantable) AS line
    FROM (SELECT 'database' AS what, datdba AS owner, (aclexplode(coalesce(datacl, acldefault('d', datdba)))).*
          FROM pg_database WHERE datname = current_database()
          UNION ALL
          SELECT oid::regprocedure::text, proowner, (aclexplode(coalesce(proacl, acldefault('f', proowner)))).*
          FROM pg_proc WHERE oid = ANY (string_to_array('$creators', ' ')::regprocedure[])) AS r
    WHERE grantee IS DISTINCT FROM to_regrole('$role')) AS l"
}
take_rights() {
  local now what take
  now=$(rights) && [ -n "$now" ] || return 1
  sql postgres "UPDATE pv_restore SET rights = '$now' WHERE rights IS NULL" || return 1     # an interrupted check left the original there
  take="REVOKE TEMPORARY ON DATABASE pixelvyne FROM PUBLIC;"
  for what in $creators; do take+=" REVOKE EXECUTE ON FUNCTION $what FROM PUBLIC;"; done
  sql pixelvyne "BEGIN; $take COMMIT"
}
give_rights() {     # nothing to do if nothing is taken away
  local before what give=""
  before=$(sql postgres "SELECT rights FROM pv_restore") || return 1
  [ -n "$before" ] || return 0
  case $before in *"database owner PUBLIC TEMPORARY"*) give="GRANT TEMPORARY ON DATABASE pixelvyne TO PUBLIC;" ;; esac
  for what in $creators; do
    case $before in *"$what owner PUBLIC EXECUTE"*) give+=" GRANT EXECUTE ON FUNCTION $what TO PUBLIC;" ;; esac
  done
  sql pixelvyne "BEGIN; $give COMMIT" && [ "$(rights)" = "$before" ] && sql postgres "UPDATE pv_restore SET rights = NULL" \
    || { echo "The access rights could not be put back as they were. Before: $before" >&2; return 1; }
}
# Every right somebody besides the owner and the superusers has in database $1, one per line. The rights of tables,
# functions and the rest come with a backup, so an older one can bring back what an administrator has taken away since.
granted() {
  sql "$1" "SELECT DISTINCT privilege_type || option || ' on ' || what || ' to ' || CASE grantee WHEN 0 THEN 'PUBLIC' ELSE pg_get_userbyid(grantee) END
    FROM (SELECT 'the database' AS what, datdba AS owner, (aclexplode(coalesce(datacl, acldefault('d', datdba)))).* FROM pg_database WHERE datname = current_database()
      UNION ALL SELECT 'schema ' || nspname, nspowner, (aclexplode(nspacl)).* FROM pg_namespace
      UNION ALL SELECT oid::regclass::text, relowner, (aclexplode(relacl)).* FROM pg_class
      UNION ALL SELECT attrelid::regclass || '.' || attname, relowner, (aclexplode(attacl)).* FROM pg_attribute JOIN pg_class c ON c.oid = attrelid WHERE NOT attisdropped
      UNION ALL SELECT 'function ' || oid::regprocedure, proowner, (aclexplode(coalesce(proacl, acldefault('f', proowner)))).* FROM pg_proc
      UNION ALL SELECT 'type ' || oid::regtype, typowner, (aclexplode(coalesce(typacl, acldefault('T', typowner)))).* FROM pg_type
      UNION ALL SELECT 'language ' || lanname, lanowner, (aclexplode(coalesce(lanacl, acldefault('l', lanowner)))).* FROM pg_language
      UNION ALL SELECT 'large object ' || oid, lomowner, (aclexplode(lomacl)).* FROM pg_largeobject_metadata
      UNION ALL SELECT 'future objects (' || defaclobjtype::text || ') of ' || pg_get_userbyid(defaclrole) || coalesce(' in ' || nullif(defaclnamespace, 0)::regnamespace, ''),
        defaclrole, (aclexplode(defaclacl)).* FROM pg_default_acl) AS r,
      unnest(CASE WHEN is_grantable THEN ARRAY['', ' WITH GRANT OPTION'] ELSE ARRAY[''] END) AS option
    WHERE grantee <> owner AND grantee NOT IN (SELECT oid FROM pg_roles WHERE rolsuper)"
}
confirm_rights() {     # $1: the database about to go live. Fails unless it gives no more than the live one, or a person agrees.
  local now then more
  now=$(granted pixelvyne) && then=$(granted "$1") && [ -n "$now" ] && [ -n "$then" ] \
    || { echo "The access rights could not be compared." >&2; return 1; }
  more=$(LC_ALL=C comm -13 <(LC_ALL=C sort <<< "$now") <(LC_ALL=C sort <<< "$then"))
  [ -n "$more" ] || return 0
  say "this database gives rights that the live one does not give, because they were taken away or never given there:"
  echo "$more"
  ask "They would be in force again." RIGHTS || { echo "The additional rights were not accepted." >&2; return 1; }
  say "the additional rights were accepted."
}
# If the record of an unfinished restore was lost, so were the rights noted in it, and PUBLIC may have fewer than before.
# They are never given back on a guess; every restore says at its end what is missing.
report_rights() {
  local missing
  missing=$(sql pixelvyne "SELECT string_agg(what, ', ') FROM (
      SELECT 'TEMPORARY on the database' AS what WHERE NOT has_database_privilege('public', current_database(), 'TEMPORARY')
      UNION ALL SELECT 'EXECUTE on ' || f FROM unnest(string_to_array('$creators', ' ')) AS f
        WHERE NOT has_function_privilege('public', f, 'EXECUTE')) AS m") || { echo "The access rights of PUBLIC could not be read." >&2; return 0; }
  [ -z "$missing" ] || say "PUBLIC does not have these rights in the live database, which PostgreSQL gives by default: $missing.
That is right if an administrator took them away. If not, see deploy/README.md, \"Missing access rights\"."
}
# Everything the temporary account can effectively do, whether it was granted to the account, to a role it is in or
# to PUBLIC. Anything besides reading fails the check. pg_settings only changes the account's own session.
checker_only_reads() {
  local more
  more=$(sql pixelvyne "
    SELECT string_agg(can, '; ') FROM (
      SELECT 'is a member of ' || rolname AS can FROM pg_roles
        WHERE rolname NOT IN ('$role', 'pg_read_all_data') AND pg_has_role('$role', oid, 'MEMBER')
      UNION ALL SELECT 'has special attributes' FROM pg_roles
        WHERE rolname = '$role' AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
      UNION ALL SELECT 'owns something or was granted something' FROM pg_shdepend
        WHERE refclassid = 'pg_authid'::regclass AND refobjid = '$role'::regrole
          AND NOT (classid = 'pg_database'::regclass AND deptype = 'a')      -- the right to connect
      UNION ALL SELECT 'may create in database ' || datname FROM pg_database
        WHERE datname = current_database() AND has_database_privilege('$role', oid, 'CREATE, TEMPORARY')
      UNION ALL SELECT 'may create in schema ' || nspname FROM pg_namespace WHERE has_schema_privilege('$role', oid, 'CREATE')
      UNION ALL SELECT 'may change ' || oid::regclass FROM pg_class
        WHERE relkind IN ('r', 'p', 'v', 'm', 'f') AND oid <> 'pg_catalog.pg_settings'::regclass
          AND (has_table_privilege('$role', oid, 'INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER')
               OR has_any_column_privilege('$role', oid, 'INSERT, UPDATE, REFERENCES'))
      UNION ALL SELECT 'may change ' || oid::regclass FROM pg_class
        WHERE CASE WHEN relkind = 'S' THEN has_sequence_privilege('$role', oid, 'USAGE, UPDATE') END
      UNION ALL SELECT 'may run ' || oid::regprocedure FROM pg_proc
        WHERE has_function_privilege('$role', oid, 'EXECUTE')
          AND (prosecdef OR oid = ANY (string_to_array('$creators', ' ')::regprocedure[]))
      UNION ALL SELECT 'may change large object ' || oid FROM pg_largeobject_metadata
        WHERE EXISTS (SELECT FROM aclexplode(lomacl) WHERE grantee = 0 AND privilege_type = 'UPDATE')
      UNION ALL SELECT 'may change every large object (lo_compat_privileges)' WHERE current_setting('lo_compat_privileges')::bool
      UNION ALL SELECT 'may change the setting ' || parname FROM pg_parameter_acl
        WHERE EXISTS (SELECT FROM aclexplode(paracl) WHERE grantee = 0)) AS found") || return 1
  [ -z "$more" ] || { echo "The temporary account can do more than read: $more" >&2; return 1; }
  echo "temporary account: member of pg_read_all_data only; no right to write or create anywhere"
}
no_old_checker() {     # without an unfinished restore, an account of this name is not the script's
  [ "$(sql postgres "SELECT count(*) FROM pg_roles WHERE rolname = '$role'")" = 0 ] \
    || die "there is an account named $role, which this script did not create for an unfinished restore. Nothing was done.
Look at it (\\du+ $role), then remove it with DROP ROLE."
}
checker_cannot_write() {     # also not after it has switched its own read-only setting off
  docker exec "$checker-api" python -c '
import sys, psycopg
from app.database.session import engine
c = engine.raw_connection()
c.rollback(); c.autocommit = True
x = c.cursor()
x.execute("SET default_transaction_read_only = off")
for write in ("UPDATE alembic_version SET version_num = version_num", "CREATE TABLE public.pv_write (i int)",
              "CREATE TEMPORARY TABLE pv_write (i int)", "SELECT lo_create(0)", "SELECT lo_from_bytea(0, decode('\''00'\'', '\''hex'\''))",
              "SET ROLE pixelvyne"):
    x.execute("BEGIN READ WRITE")
    try:
        x.execute(write)
        sys.exit("The temporary account can write: " + write)
    except psycopg.errors.InsufficientPrivilege as refused:
        x.execute("ROLLBACK")          # each write is tried in a transaction of its own
        print("temporary account, refused:", write, "->", refused.diag.message_primary)' < /dev/null
}

# The old jobs, waiting or handed to a worker that was killed (Redis would deliver those again). Asked of
# Celery itself, so the names are the ones the worker uses. Every Celery application on one Redis database keeps its
# interrupted jobs under the same key, so only those that would come back to a queue of this platform are taken out,
# each with its entry in the index. Where a job would come back to is Celery's answer, never a guess from its name.
# First those, then the queues: a job that is delivered again meanwhile is moved in one step, so it is found in one
# place or the other. Nothing else in Redis is touched: other queues, the lock "unacked_mutex" (it expires by itself),
# the Gemini answers and the job results. An entry that Celery could not read either is left alone and counted.
# Such an entry stops every worker that tries to deliver it again, 16 minutes after its job began, so check_jobs looks
# for one before anything is closed.
discard_jobs() { jobs_in_redis discard; }
check_jobs() { jobs_in_redis check; }
jobs_in_redis() {
  $compose run --rm -T --no-deps api python -c '
import json, sys
from app.worker import celery_app
with celery_app.connection_for_write() as connection:
    channel = connection.default_channel
    queues = set(celery_app.amqp.queues)
    def ours():
        tags, unreadable = [], []
        for tag, entry in channel.client.hgetall(channel.unacked_key).items():
            try:
                message, exchange, routing_key = json.loads(entry)
                if set(channel._lookup(exchange, routing_key)) & queues: tags.append(tag)
            except (ValueError, TypeError, RecursionError): unreadable.append(tag)
        return tags, unreadable
    waiting = lambda: sum(channel._size(q) for q in queues)
    tags, unreadable = ours()
    if sys.argv[1] == "check":
        names = ", ".join(tag.decode("ascii", "backslashreplace") for tag in unreadable)
        if names: sys.exit("Job entries in Redis (hash \"unacked\") that no worker can read: " + names)
        sys.exit()
    for tag in tags:
        with channel.client.pipeline() as one: one.zrem(channel.unacked_index_key, tag).hdel(channel.unacked_key, tag).execute()
    count = waiting()
    for q in queues: channel._purge(q)
    if waiting() or ours()[0]: sys.exit("Old jobs are still in Redis.")
    print(f"== {count} waiting and {len(tags)} interrupted jobs of the replaced database were discarded.")
    others = channel.client.hlen(channel.unacked_key) - len(unreadable)
    if others > 0: print(f"== {others} jobs in progress of other applications were left alone.")
    if unreadable: print(f"== {len(unreadable)} unreadable entries among the jobs in progress were left alone. They can stop the",
                         "worker: see deploy/README.md, \"Unreadable job entries\".")' "$1" < /dev/null
}

# The point of no return, recorded before anything irreversible: from here on an interruption is always
# finished forwards. The old jobs go before the fence, so that none can ever reach this database.
accept_writes() {
  read_record
  if [ "$(recorded accepted)" != yes ]; then
    state_is valid || { echo "The fence is not in place: $(fence_state)" >&2; return 1; }
    record_flag accepted || return 1
  fi
  give_rights && discard_jobs && lower_fence
}

# The API and the real worker first, users last.
open_site() {
  start_api || return 1
  $compose exec -T api python -c "
from sqlalchemy import text
from app.database.session import engine
with engine.connect() as c:
    c.execute(text('UPDATE alembic_version SET version_num = version_num')); c.rollback()" < /dev/null \
    || { echo "The API cannot write to the database." >&2; return 1; }
  $compose up -d --no-deps --no-recreate worker || return 1
  answers $compose exec -T worker || return 1
  $compose up -d --no-deps --no-recreate web || { echo "The web server did not start." >&2; return 1; }
}

# From a fenced live database to an open site: forward if the checks pass, back if they do not.
settle() {      # $1: the database to go back to, $2: the name the failed one gets
  local back live
  read_record
  if [ "$(recorded accepted)" = yes ] || check_fenced; then
    accept_writes || die "the checks passed, but the database could not be opened. The site is closed. Run: deploy/restore.sh --resume"
    open_site || die "the checks passed and the database now accepts writes, so nothing is undone automatically. The site is
closed. See the logs, then run --resume to try again, or --undo to go back to $1."
    return 0
  fi
  [ "$(recorded exposed)" != yes ] || die "the checks failed, and the fence was not in place all the time, so this database may have been
written to. Nothing is undone automatically. The site is closed; both databases are kept. Fix the cause and run --resume,
or go back to $1 with --undo."
  echo "The stack does not work on this database, which has accepted no write; going back to $1." >&2
  give_rights || echo "The rejected copy is kept with fewer access rights than it should have." >&2      # once more, if it failed above
  close_site || die "something is still connected, so nothing was swapped back. The site is closed. Run: deploy/restore.sh --resume"
  state_is valid || die "the fence is not in place any more; not going back automatically. The site is closed. Run: deploy/restore.sh --resume"
  back=$(oid "$1") && [ -n "$back" ] && [ "$back" = "$(recorded source)" ] \
    || die "$1 is not the database that was live before. The site is closed; nothing was deleted."
  stamp=${stamp}b
  swap pixelvyne "$2" "$1" || true
  live=$(outcome "$back")
  [ "$live" = swapped ] || die "going back did not work ($live). The site is closed; both databases are kept. Run: deploy/restore.sh --resume"
  lower_fence || die "back on the previous database, unchanged, but it could not be opened. The site is closed. Run: deploy/restore.sh --resume"
  open_site || die "back on the previous database, unchanged, but the stack does not work on it either. The site is closed;
both databases are kept. See the logs, fix the cause, then run: deploy/restore.sh --resume"
  die "the site runs on the previous database again, unchanged. The other one is kept as $2."
}

# Puts database $1 in place of the live one, which gets the name $2. If its checks fail, $1 gets the name $3.
promote() {
  local target result was=$phase
  target=$(oid "$1") && [ -n "$target" ] || die "$1 was not found. Nothing was swapped."
  trap '' HUP INT TERM         # a closed terminal or Ctrl-C no longer stops the script
  if ! close_site || ! raise_fence "$target" "$2" "$3" || ! no_sessions; then
    phase=swapping
    echo "The live database could not be sealed off, so nothing is swapped." >&2
    lower_fence || die "nothing was swapped, but the fence may still be up. The site is closed. Run: deploy/restore.sh --resume"
    open_site || echo "The site did not come back. See the logs, then run: deploy/restore.sh --resume" >&2
    phase=$was
    return 1
  fi
  phase=swapping               # from here on nothing is dropped, whatever happens
  swap pixelvyne "$2" "$1" || true
  result=$(outcome "$target")
  case $result in
  unknown) die "the database server does not answer, so the result of the swap is not known. The site is closed and nothing
was deleted. Once the server answers, run: deploy/restore.sh --resume" ;;
  unchanged)
    lower_fence && open_site || die "the swap did not happen and the site did not come back. Run: deploy/restore.sh --resume"
    die "the swap did not happen. The site runs on the unchanged database." ;;
  esac
  settle "$2" "$3"
}

phase=before
maintenance_lock

if [ "${1:-}" = --resume ]; then
  if ! $compose up -d --wait --wait-timeout 60 app-db; then
    docker logs --tail 20 "$($compose ps -aq app-db)" 2>&1 | grep 'could not load .*pg_hba.conf' > /dev/null \
      || die "the database server does not start. The site is closed. See the logs."
    stop_site || die "the site could not be stopped."
    repair_fence
    $compose up -d --wait --wait-timeout 60 --force-recreate app-db || die "the database server does not start. The site is closed. See the logs."
  fi
  $compose up -d --wait redis target-db
  trap '' HUP INT TERM
  state_is none || stop_site || die "the site could not be stopped."      # it is closed already, unless someone started it by hand
  if state_is malformed damaged; then repair_fence; fi
  state_is conflict && die "the records of the unfinished restore disagree, so it is not known what is safe. The site is closed;
nothing was changed, and every database is kept. See deploy/README.md, \"Unclear restore state\". Found: $(fence_state)"
  reload || die "pg_hba.conf could not be loaded. The site is closed."   # the interruption may have come between file and reload
  seen=$(fence_state) && live=$(oid pixelvyne) || die "the database server does not answer. The site is closed."
  [ -n "$live" ] || die "there is no database named pixelvyne. Databases: $(leftovers)"
  if [ -z "$seen" ]; then
    remove_checkers
    open_site || die "the stack does not work on the current database. The site is closed. See the logs."
  elif [ "$live" = "$(recorded source)" ]; then      # not swapped, or already swapped back
    say "the restore was not completed; the previous database is live."
    one_fence && lower_fence || die "the database could not be opened. The site is closed."
    remove_checkers
    open_site || die "the stack does not work on the current database. The site is closed. See the logs."
  elif [ "$live" != "$(recorded target)" ]; then
    die "the live database is neither the restored nor the previous one. The site is closed; nothing was changed. See deploy/README.md,
\"Unclear restore state\". Found: $seen"
  else
    read_record
    say "a restore was interrupted before it was finished; continuing it."
    if [ "$(recorded accepted)" = yes ]; then
      one_fence || die "pg_hba.conf could not be repaired. The site is closed. See above."
    else
      exposed=$($compose exec -T app-db sh -c 'if test -e "$PGDATA/pg_hba.conf.pv-exposed"; then echo yes; else echo no; fi' < /dev/null) \
        && [ -n "$exposed" ] || die "the database server does not answer. The site is closed. Run: deploy/restore.sh --resume"
      if [ "$exposed" = yes ] || state_is missing; then
        # Writes were possible, so it is never undone automatically. It still has to pass every check behind a new fence.
        record_flag exposed || die "the database server does not answer. The site is closed."
        say "the fence was not in place all the time, so this database may have been written to; not going back automatically."
        { state_is valid || write_fence repair "$(grep -oE "$fence_names" <<< "$seen")"; } && close_site \
          || die "the fence could not be raised again, or something is still connected. The site is closed. Run: deploy/restore.sh --resume"
      elif state_is duplicate; then
        write_fence repair "$(grep -oE "$fence_names" <<< "$seen")" || die "pg_hba.conf could not be repaired. The site is closed."
      fi
      fence_holds || die "the fence could not be verified. The site is closed. See above."
    fi
    settle "$(recorded previous)" "$(recorded failed)"
  fi
  say "open on: $(note pixelvyne | grep . || echo 'the database that was never replaced')"
  report_rights
  say "other databases kept:"; leftovers
  exit
fi

if [ "${1:-}" = --undo ]; then
  $compose up -d --wait app-db redis target-db
  seen=$(fence_state) && live=$(oid pixelvyne) && [ -n "$live" ] || die "the database server does not answer. Nothing was done."
  [ -z "$seen" ] || { [ "$(recorded exposed)" = yes ] && [ "$live" = "$(recorded target)" ] && [ "${seen%% *}" != conflict ]; } \
    || die "a restore is not finished. Run: deploy/restore.sh --resume"
  if state_is none; then no_old_checker; else
    sql postgres "$drop_checker" || die "the temporary account $role cannot be removed (see above). The site is still closed."
  fi
  previous=${2:-$(note pixelvyne | sed -n 's/.*previous=\([a-z0-9_]*\).*/\1/p')}
  [[ $previous =~ ^pixelvyne_[a-z0-9_]+$ ]] && [ -n "$(oid "$previous")" ] || die "no previous database to go back to. Kept: $(leftovers)"
  since=$(note pixelvyne | sed -n 's/.*at=\([^ ]*\).*/\1/p')
  echo "Work in the current database since ${since:-the beginning}, which going back leaves behind:"
  sql pixelvyne "SELECT '  projects ' || (SELECT count(*) FROM projects WHERE created_at > '${since:--infinity}')
      || ', runs ' || (SELECT count(*) FROM migration_runs WHERE created_at > '${since:--infinity}')
      || ', fixes ' || (SELECT count(*) FROM fix_verifications WHERE created_at > '${since:--infinity}')
      || ', audit events ' || (SELECT count(*) FROM audit_events WHERE at > '${since:--infinity}')"
  ask "It stays in pixelvyne_undone_$stamp and is not merged. Everyone is signed out." UNDO || { echo "Nothing was changed."; exit 1; }
  sql postgres "ALTER DATABASE $previous ALLOW_CONNECTIONS true"
  check_jobs && confirm_rights "$previous" \
    || { sql postgres "ALTER DATABASE $previous ALLOW_CONNECTIONS false"; die "nothing was swapped. For job entries see deploy/README.md, \"Unreadable job entries\"."; }
  if ! state_is none; then      # --resume could neither open this database nor go back; now a person has decided
    close_site && discard_jobs && { give_rights || true; } && one_fence && lower_fence || die "the unfinished restore could not be ended. The site is closed. Run --undo again."
  fi
  prepare "$previous" "undone at=$(date -u +%FT%TZ) previous=pixelvyne_undone_$stamp" || die "$previous could not be prepared. The site was not touched."
  promote "$previous" "pixelvyne_undone_$stamp" "$previous" || die "the live database is in use; nothing was swapped."
  say "back on $previous. The database it replaces is kept as pixelvyne_undone_$stamp."
  report_rights
  exit
fi

file=${1:?the .dump file to restore}
[ -s "$file" ] || { echo "no such backup: $file"; exit 1; }
ask "This replaces every project, run, user and audit event with the backup's, and signs everyone out." RESTORE || { echo "Nothing was changed."; exit 1; }

enough_space() {     # $1: KB this step can take, besides the reserve for the write-ahead log and the live site
  local need=$(($1 + RESERVE_KB)) free
  free=$($compose exec -T app-db df -Pk /var/lib/postgresql/data < /dev/null | awk 'NR == 2 {print $4}')
  [ "$free" -ge "$need" ] || { echo "Not enough disk space: $((need / 1024)) MB needed, $((free / 1024)) MB free." >&2; exit 1; }
}
finish() {
  code=$?
  trap - EXIT
  [ $code -ne 0 ] || exit 0
  if [ $phase = copying ]; then
    $compose exec -T app-db dropdb -U pixelvyne --if-exists --force "$new" < /dev/null \
      || echo "An unfinished copy may be left: $new" >&2
  fi
  [ $phase = swapping ] || echo "RESTORE FAILED: the platform database was not changed." >&2
  exit $code
}
trap finish EXIT
trap 'exit 130' HUP INT TERM

# ---- 1. checks; the site keeps running
$compose up -d --wait app-db redis target-db
state_is none || die "an earlier restore is not finished. Run: deploy/restore.sh --resume"
no_old_checker
check_jobs || die "see deploy/README.md, \"Unreadable job entries\"."
for service in api worker; do     # the code that migrates the copy must be the code that will serve it
  id=$($compose ps -aq "$service"); id=${id%%$'\n'*}
  [ -z "$id" ] || [ "$(docker inspect -f '{{.Image}}' "$id")" = "$(docker image inspect -f '{{.Id}}' "$(docker inspect -f '{{.Config.Image}}' "$id")")" ] \
    || die "the $service container runs an older image than the one just built. Run deploy/upgrade.sh first."
done
[ "$(sql postgres "SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL")" = 0 ] \
  || die "pg_hba.conf has errors (see the view pg_hba_file_rules), so the site could not be closed safely. Repair it first."
kept=$(leftovers); [ -z "$kept" ] || { say "databases kept from earlier restores:"; echo "$kept"; }
bytes=$($compose exec -T app-db bash -c 'set -o pipefail; pg_restore -f - | wc -c' < "$file")      # reads the whole file
enough_space $((bytes * 2 / 1024))

# ---- 2. the backup into its own new database, migrated and checked; the site keeps running
$compose exec -T app-db createdb -U pixelvyne -T template0 "$new" < /dev/null
phase=copying
$compose exec -T app-db pg_restore -U pixelvyne -d "$new" --single-transaction --no-owner < "$file"
from=$(sql "$new" "SELECT version_num FROM alembic_version")
[ -n "$from" ] || { echo "The backup records no revision." >&2; exit 1; }
enough_space "$(sql postgres "SELECT pg_database_size('$new') / 1024")"      # migrating can rewrite all of it
$compose run --rm -T --no-deps api sh -c '
  case "$APP_DATABASE_URL" in */pixelvyne) ;; *) echo "APP_DATABASE_URL must end in /pixelvyne" >&2; exit 1;; esac
  export APP_DATABASE_URL="${APP_DATABASE_URL%/*}/$0"
  alembic upgrade head && alembic current | grep -q "(head)" && alembic check' "$new" < /dev/null
to=$(sql "$new" "SELECT version_num FROM alembic_version")
previous=pixelvyne_before_restore_$stamp
same_access "$new"
prepare "$new" "restored at=$(date -u +%FT%TZ) from=$from to=$to previous=$previous"

check_jobs || die "see deploy/README.md, \"Unreadable job entries\"."      # once more: the copy can take long
confirm_rights "$new" || die "nothing was swapped."

# ---- 3. close the site, swap, check behind the fence, then open or go back
promote "$new" "$previous" "pixelvyne_failed_$stamp"
say "restored from $file (revision $from, now $to). Everyone is signed out. The previous database is kept as $previous."
[ "$(sql pixelvyne "SELECT count(*) FROM users WHERE role = 'admin' AND active")" != 0 ] \
  || say "This backup has no administrator. Create one with scripts/create_user.py (deploy/README.md)."
report_rights
