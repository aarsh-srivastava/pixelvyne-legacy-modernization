#!/usr/bin/env bash
# Docker smoke test for the developer stack (PR #42): localhost-only ports, readiness, recovery.
#
# Run from the repository root, on a branch that has #42, with Docker running:
#     bash scripts/smoke_compose.sh                       # cleans up at the end
#     bash scripts/smoke_compose.sh --keep                # leaves the smoke stack running
#     bash scripts/smoke_compose.sh --port-offset 10000   # host ports 15432, 15433, 11521, 16379, 18000
# Windows: scripts/smoke_compose.ps1 does the same.
#
# It uses its own Compose project ("pvsmoke"): your usual containers and their data are never touched.
# By default it uses the usual host ports (5432, 5433, 1521, 6379, 8000); if any is taken (your usual
# stack, another local PostgreSQL), stop that or move all five with --port-offset. At the end it
# removes only the pvsmoke containers and volumes (docker compose -p pvsmoke down -v).
# No real Oracle, no Gemini: the demo engine only. The result is also written to smoke_compose_result.txt.
set -u
P=pvsmoke
KEEP=0; OFFSET=0
while [ $# -gt 0 ]; do
  case "$1" in
    --keep) KEEP=1 ;;
    --port-offset) OFFSET="${2:-}"; shift ;;
    *) echo "unknown option: $1"; exit 2 ;;
  esac
  shift
done
case "$OFFSET" in ''|*[!0-9]*) echo "--port-offset needs a whole number"; exit 2 ;; esac
[ "$OFFSET" -le 50000 ] || { echo "--port-offset must be at most 50000"; exit 2; }
# docker-compose.yml reads these (each defaults to the usual port); containers still use the usual ones.
export PV_APP_DB_PORT=$((5432 + OFFSET)) PV_TARGET_DB_PORT=$((5433 + OFFSET)) PV_ORACLE_PORT=$((1521 + OFFSET))
export PV_REDIS_PORT=$((6379 + OFFSET)) PV_API_PORT=$((8000 + OFFSET))
unset PV_BIND_ADDRESS                     # the test is that the default binding is localhost
API="http://127.0.0.1:$PV_API_PORT"
RESULT=smoke_compose_result.txt
: > "$RESULT"
FAILED=0
CREATED_ENV=0

say()  { echo "$*" | tee -a "$RESULT"; }
pass() { say "PASS  $*"; }
fail() { say "FAIL  $*"; FAILED=1; }
dc()   { docker compose -p "$P" "$@"; }
cid()  { dc ps -q "$1"; }
health() { docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$(cid "$1")" 2>/dev/null; }
restarts() { docker inspect -f '{{.RestartCount}}' "$(cid "$1")" 2>/dev/null; }
http() { local code; code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$1" 2>/dev/null) || code=000; echo "$code"; }
wait_health() {  # service wanted-status seconds
  local s=$1 want=$2 limit=$3 t=0
  while [ $t -lt "$limit" ]; do [ "$(health "$s")" = "$want" ] && return 0; sleep 5; t=$((t + 5)); done
  return 1
}
lan_check() {  # address port: only a refused connection proves that the port is not open there
  [ -n "$1" ] || { say "SKIP  no network address found for the network check"; return; }
  local out code connected reason
  # -w: the HTTP status and the time to connect, which stays 0 when no connection was made. The reason
  # for a failure is only in curl's messages (its exit status is 7 for "refused" and "no route" alike).
  out=$(LC_ALL=C curl -sSv --noproxy '*' -o /dev/null -w '\nprobe %{http_code} %{time_connect}\n' --max-time 5 \
        "http://$1:$2/api/v1/health" 2>&1)
  read -r code connected <<< "$(sed -n 's/^probe //p' <<< "$out")"
  reason=$(sed -n 's/^\* .* failed: //p; s/^\* Immediate connect fail for .*: //p; s/^curl: //p' <<< "$out" | head -n 1)
  if [ "${code:-000}" != 000 ]; then fail "the API answered $code on $1"
  elif [[ "$connected" == *[1-9]* ]]; then fail "port $2 accepted a connection on $1"
  elif [ "$reason" = "Connection refused" ]; then pass "the API does not answer on the network address $1 (connection refused)"
  else say "SKIP  the network address $1 could not be checked: ${reason:-no result from curl}"; fi
}
cleanup() {
  if [ $KEEP -eq 0 ]; then say "cleaning up the pvsmoke stack"; dc down -v --remove-orphans >/dev/null 2>&1; fi
  [ $CREATED_ENV -eq 1 ] && rm -f .env
}
trap cleanup EXIT

say "PixelVyne Compose smoke test  $(date)  commit $(git rev-parse --short HEAD 2>/dev/null)"
docker info >/dev/null 2>&1 || { fail "Docker is not running"; exit 1; }
grep -q "health/ready" docker-compose.yml || { fail "this checkout does not have #42 (no /health/ready in docker-compose.yml)"; exit 1; }
say "host ports: app-db $PV_APP_DB_PORT, target-db $PV_TARGET_DB_PORT, oracle $PV_ORACLE_PORT, redis $PV_REDIS_PORT, api $PV_API_PORT"
for port in $PV_APP_DB_PORT $PV_TARGET_DB_PORT $PV_ORACLE_PORT $PV_REDIS_PORT $PV_API_PORT; do
  if (exec 3<>/dev/tcp/127.0.0.1/"$port") 2>/dev/null; then
    fail "port $port is in use on this machine: stop what uses it, or run with --port-offset 10000"; exit 1
  fi
done
if [ ! -f .env ]; then cp .env.example .env; CREATED_ENV=1; say "no .env: using a copy of .env.example (removed at the end)"; fi
grep -q "^PV_ENV=development" .env || { fail ".env must have PV_ENV=development for this test"; exit 1; }

say "1. start the stack on an empty database, then migrate it (the first time this builds images and pulls Oracle: several minutes)"
dc build >>"$RESULT" 2>&1 || { fail "docker compose build"; exit 1; }
dc up -d >>"$RESULT" 2>&1 || { fail "docker compose up"; exit 1; }
t=0; while [ $t -lt 120 ] && [ "$(http $API/api/v1/health)" != 200 ]; do sleep 3; t=$((t + 3)); done
[ "$(http $API/api/v1/health)" = 200 ] && pass "before the migration the api is alive" || fail "/api/v1/health before the migration"
[ "$(http $API/api/v1/health/ready)" = 503 ] && pass "and not ready (503)" || fail "/api/v1/health/ready did not answer 503"
[ "$(http $API/api/v1/projects)" = 503 ] && pass "and serves nothing (503)" || fail "/api/v1/projects did not answer 503"
t=0; while [ $t -lt 60 ] && [ "$(restarts worker)" = 0 ]; do sleep 3; t=$((t + 3)); done
[ "$(restarts worker)" != 0 ] && pass "and the worker does not start" || fail "the worker did not refuse the empty database"
dc run --rm -T api alembic upgrade head >>"$RESULT" 2>&1 || { fail "alembic upgrade head"; exit 1; }
if wait_health api healthy 600 && wait_health worker healthy 600; then
  pass "after it api and worker became healthy without a restart by hand (oracle was: $(health oracle))"
else
  fail "api ($(health api)) or worker ($(health worker)) did not become healthy within 10 minutes"
fi

say "2. ports are published on 127.0.0.1 only"
for svc in "api 8000 $PV_API_PORT" "app-db 5432 $PV_APP_DB_PORT" "target-db 5432 $PV_TARGET_DB_PORT" \
           "redis 6379 $PV_REDIS_PORT" "oracle 1521 $PV_ORACLE_PORT"; do
  set -- $svc
  bound=$(dc port "$1" "$2" 2>/dev/null)
  [ "$bound" = "127.0.0.1:$3" ] && pass "$1 is published on $bound" || fail "$1 is published on '$bound' (expected 127.0.0.1:$3)"
done
LAN=$(hostname -I 2>/dev/null | awk '{print $1}')
[ -z "$LAN" ] && LAN=$(ipconfig getifaddr en0 2>/dev/null || true)
lan_check "$LAN" "$PV_API_PORT"

say "3. health and readiness"
[ "$(http $API/api/v1/health)" = 200 ] && pass "/api/v1/health 200" || fail "/api/v1/health"
[ "$(http $API/api/v1/health/ready)" = 200 ] && pass "/api/v1/health/ready 200" || fail "/api/v1/health/ready"

say "4. the worker runs a job"
job=$(curl -s -X POST "$API/api/v1/jobs/ping?seconds=1" | sed -n 's/.*"job_id":"\([^"]*\)".*/\1/p')
state=""
for _ in $(seq 1 30); do
  state=$(curl -s "$API/api/v1/jobs/$job" | sed -n 's/.*"status":"\([^"]*\)".*/\1/p')
  [ "$state" = succeeded ] && break; sleep 2
done
[ "$state" = succeeded ] && pass "a test job ran on the worker" || fail "the test job ended as '$state'"

say "5. the API reports a database outage, and recovers without a restart"
api_restarts=$(restarts api)
dc stop app-db >/dev/null 2>&1
[ "$(http $API/api/v1/health/ready)" = 503 ] && pass "/health/ready 503 with app-db stopped" || fail "/health/ready did not answer 503"
[ "$(http $API/api/v1/health)" = 200 ] && pass "/health still 200 (liveness)" || fail "/health"
wait_health api unhealthy 240 && pass "api turned unhealthy" || fail "api stayed $(health api)"
dc start app-db >/dev/null 2>&1
if wait_health app-db healthy 120 && wait_health api healthy 240; then pass "api healthy again"; else fail "api is $(health api)"; fi
[ "$(restarts api)" = "$api_restarts" ] && pass "api recovered without restarting" || say "NOTE  api restarted $(restarts api) time(s)"
[ "$(http $API/api/v1/health/ready)" = 200 ] && pass "/health/ready 200 again" || fail "/health/ready after recovery"

say "6. a stopped worker is restarted"
before=$(restarts worker)
dc exec -T worker sh -c 'kill -TERM 1' >/dev/null 2>&1
t=0; while [ $t -lt 120 ] && [ "$(restarts worker)" = "$before" ]; do sleep 3; t=$((t + 3)); done
[ "$(restarts worker)" != "$before" ] && pass "worker restarted (restart count $before -> $(restarts worker))" || fail "worker was not restarted"
wait_health worker healthy 180 && pass "worker healthy again" || fail "worker is $(health worker)"

say ""
[ $FAILED -eq 0 ] && say "RESULT: ALL PASSED" || say "RESULT: SOME CHECKS FAILED (see above and $RESULT)"
exit $FAILED
