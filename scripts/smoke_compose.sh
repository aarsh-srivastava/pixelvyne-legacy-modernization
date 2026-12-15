#!/usr/bin/env bash
# Docker smoke test for the developer stack (PR #42): localhost-only ports, readiness, recovery.
#
# Run from the repository root, on a branch that has #42, with Docker running:
#     bash scripts/smoke_compose.sh            # cleans up at the end
#     bash scripts/smoke_compose.sh --keep     # leaves the smoke stack running
# Windows: scripts/smoke_compose.ps1 does the same.
#
# It uses its own Compose project ("pvsmoke"): your usual containers and their data are never touched.
# The ports are the usual ones, so stop your usual stack first (docker compose stop). At the end it
# removes only the pvsmoke containers and volumes (docker compose -p pvsmoke down -v).
# No real Oracle, no Gemini: the demo engine only. The result is also written to smoke_compose_result.txt.
set -u
P=pvsmoke
KEEP=0; [ "${1:-}" = "--keep" ] && KEEP=1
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
http() { curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$1" 2>/dev/null || echo 000; }
wait_health() {  # service wanted-status seconds
  local s=$1 want=$2 limit=$3 t=0
  while [ $t -lt "$limit" ]; do [ "$(health "$s")" = "$want" ] && return 0; sleep 5; t=$((t + 5)); done
  return 1
}
cleanup() {
  if [ $KEEP -eq 0 ]; then say "cleaning up the pvsmoke stack"; dc down -v --remove-orphans >/dev/null 2>&1; fi
  [ $CREATED_ENV -eq 1 ] && rm -f .env
}
trap cleanup EXIT

say "PixelVyne Compose smoke test  $(date)  commit $(git rev-parse --short HEAD 2>/dev/null)"
docker info >/dev/null 2>&1 || { fail "Docker is not running"; exit 1; }
grep -q "health/ready" docker-compose.yml || { fail "this checkout does not have #42 (no /health/ready in docker-compose.yml)"; exit 1; }
for port in 5432 5433 1521 6379 8000; do
  if (exec 3<>/dev/tcp/127.0.0.1/$port) 2>/dev/null; then fail "port $port is in use: stop your usual stack (docker compose stop) and run again"; exit 1; fi
done
if [ ! -f .env ]; then cp .env.example .env; CREATED_ENV=1; say "no .env: using a copy of .env.example (removed at the end)"; fi
grep -q "^PV_ENV=development" .env || { fail ".env must have PV_ENV=development for this test"; exit 1; }

say "1. start the stack (the first time this builds images and pulls Oracle: several minutes)"
dc up -d --build >>"$RESULT" 2>&1 || { fail "docker compose up"; exit 1; }
if wait_health api healthy 600 && wait_health worker healthy 600; then
  pass "api and worker became healthy (oracle was: $(health oracle))"
else
  fail "api ($(health api)) or worker ($(health worker)) did not become healthy within 10 minutes"
fi

say "2. ports are published on 127.0.0.1 only"
for svc in "api 8000" "app-db 5432" "target-db 5432" "redis 6379" "oracle 1521"; do
  set -- $svc
  bound=$(dc port "$1" "$2" 2>/dev/null)
  case "$bound" in 127.0.0.1:*) pass "$1 is published on $bound" ;; *) fail "$1 is published on '$bound'" ;; esac
done
LAN=$(hostname -I 2>/dev/null | awk '{print $1}')
[ -z "$LAN" ] && LAN=$(ipconfig getifaddr en0 2>/dev/null || true)
if [ -n "$LAN" ]; then
  code=$(http "http://$LAN:8000/api/v1/health")
  [ "$code" = "000" ] && pass "the API does not answer on the network address $LAN" || fail "the API answered $code on $LAN"
else
  say "SKIP  no network address found for the network check"
fi

say "3. health and readiness"
[ "$(http http://127.0.0.1:8000/api/v1/health)" = 200 ] && pass "/api/v1/health 200" || fail "/api/v1/health"
[ "$(http http://127.0.0.1:8000/api/v1/health/ready)" = 200 ] && pass "/api/v1/health/ready 200" || fail "/api/v1/health/ready"

say "4. the worker runs a job"
job=$(curl -s -X POST "http://127.0.0.1:8000/api/v1/jobs/ping?seconds=1" | sed -n 's/.*"job_id":"\([^"]*\)".*/\1/p')
state=""
for _ in $(seq 1 30); do
  state=$(curl -s "http://127.0.0.1:8000/api/v1/jobs/$job" | sed -n 's/.*"status":"\([^"]*\)".*/\1/p')
  [ "$state" = succeeded ] && break; sleep 2
done
[ "$state" = succeeded ] && pass "a test job ran on the worker" || fail "the test job ended as '$state'"

say "5. the API reports a database outage, and recovers without a restart"
api_restarts=$(restarts api)
dc stop app-db >/dev/null 2>&1
[ "$(http http://127.0.0.1:8000/api/v1/health/ready)" = 503 ] && pass "/health/ready 503 with app-db stopped" || fail "/health/ready did not answer 503"
[ "$(http http://127.0.0.1:8000/api/v1/health)" = 200 ] && pass "/health still 200 (liveness)" || fail "/health"
wait_health api unhealthy 240 && pass "api turned unhealthy" || fail "api stayed $(health api)"
dc start app-db >/dev/null 2>&1
if wait_health app-db healthy 120 && wait_health api healthy 240; then pass "api healthy again"; else fail "api is $(health api)"; fi
[ "$(restarts api)" = "$api_restarts" ] && pass "api recovered without restarting" || say "NOTE  api restarted $(restarts api) time(s)"
[ "$(http http://127.0.0.1:8000/api/v1/health/ready)" = 200 ] && pass "/health/ready 200 again" || fail "/health/ready after recovery"

say "6. a stopped worker is restarted"
before=$(restarts worker)
dc exec -T worker sh -c 'kill -TERM 1' >/dev/null 2>&1
t=0; while [ $t -lt 120 ] && [ "$(restarts worker)" = "$before" ]; do sleep 3; t=$((t + 3)); done
[ "$(restarts worker)" != "$before" ] && pass "worker restarted (restart count $before -> $(restarts worker))" || fail "worker was not restarted"
wait_health worker healthy 180 && pass "worker healthy again" || fail "worker is $(health worker)"

say ""
[ $FAILED -eq 0 ] && say "RESULT: ALL PASSED" || say "RESULT: SOME CHECKS FAILED (see above and $RESULT)"
exit $FAILED
