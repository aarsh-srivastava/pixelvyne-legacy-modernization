# Docker smoke test for the developer stack (PR #42): localhost-only ports, readiness, recovery.
#
# Run from the repository root, on a branch that has #42, with Docker Desktop running:
#     powershell -ExecutionPolicy Bypass -File scripts\smoke_compose.ps1          # cleans up at the end
#     powershell -ExecutionPolicy Bypass -File scripts\smoke_compose.ps1 -Keep    # leaves it running
# macOS / Linux: scripts/smoke_compose.sh does the same.
#
# It uses its own Compose project ("pvsmoke"): your usual containers and their data are never touched.
# The ports are the usual ones, so stop your usual stack first (docker compose stop). At the end it
# removes only the pvsmoke containers and volumes (docker compose -p pvsmoke down -v).
# No real Oracle, no Gemini: the demo engine only. The result is also written to smoke_compose_result.txt.
param([switch]$Keep)
$ErrorActionPreference = "Continue"
$P = "pvsmoke"
$Result = "smoke_compose_result.txt"
Set-Content -Path $Result -Value ""
$script:Failed = $false
$CreatedEnv = $false

function Say($m)  { Write-Host $m; Add-Content -Path $Result -Value $m }
function Pass($m) { Say "PASS  $m" }
function Fail($m) { Say "FAIL  $m"; $script:Failed = $true }
function Dc { docker compose -p $P @args }
function Cid($s) { (Dc ps -q $s) | Select-Object -First 1 }
function Health($s) { docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' (Cid $s) 2>$null }
function Restarts($s) { docker inspect -f '{{.RestartCount}}' (Cid $s) 2>$null }
function Http($url) {
  try { (Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 5).StatusCode }
  catch { if ($_.Exception.Response) { [int]$_.Exception.Response.StatusCode } else { 0 } }
}
function WaitHealth($s, $want, $seconds) {
  for ($t = 0; $t -lt $seconds; $t += 5) { if ((Health $s) -eq $want) { return $true }; Start-Sleep 5 }
  return $false
}
function PortInUse($port) {
  try { $c = New-Object Net.Sockets.TcpClient; $c.Connect("127.0.0.1", $port); $c.Close(); return $true } catch { return $false }
}

try {
  Say "PixelVyne Compose smoke test  $(Get-Date)  commit $(git rev-parse --short HEAD 2>$null)"
  docker info *> $null
  if ($LASTEXITCODE -ne 0) { Fail "Docker is not running"; exit 1 }
  if (-not (Select-String -Path docker-compose.yml -Pattern "health/ready" -Quiet)) {
    Fail "this checkout does not have #42 (no /health/ready in docker-compose.yml)"; exit 1 }
  foreach ($port in 5432, 5433, 1521, 6379, 8000) {
    if (PortInUse $port) { Fail "port $port is in use: stop your usual stack (docker compose stop) and run again"; exit 1 }
  }
  if (-not (Test-Path .env)) { Copy-Item .env.example .env; $CreatedEnv = $true; Say "no .env: using a copy of .env.example (removed at the end)" }
  if (-not (Select-String -Path .env -Pattern "^PV_ENV=development" -Quiet)) { Fail ".env must have PV_ENV=development for this test"; exit 1 }

  Say "1. start the stack (the first time this builds images and pulls Oracle: several minutes)"
  Dc up -d --build *>> $Result
  if ($LASTEXITCODE -ne 0) { Fail "docker compose up"; exit 1 }
  if ((WaitHealth api healthy 600) -and (WaitHealth worker healthy 600)) {
    Pass "api and worker became healthy (oracle was: $(Health oracle))"
  } else { Fail "api ($(Health api)) or worker ($(Health worker)) did not become healthy within 10 minutes" }

  Say "2. ports are published on 127.0.0.1 only"
  foreach ($pair in @(@("api", 8000), @("app-db", 5432), @("target-db", 5432), @("redis", 6379), @("oracle", 1521))) {
    $bound = (Dc port $pair[0] $pair[1]) 2>$null
    if ("$bound" -like "127.0.0.1:*") { Pass "$($pair[0]) is published on $bound" } else { Fail "$($pair[0]) is published on '$bound'" }
  }
  $lan = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
          Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.InterfaceAlias -notlike "*vEthernet*" } |
          Select-Object -First 1).IPAddress
  if ($lan) {
    $code = Http "http://${lan}:8000/api/v1/health"
    if ($code -eq 0) { Pass "the API does not answer on the network address $lan" } else { Fail "the API answered $code on $lan" }
  } else { Say "SKIP  no network address found for the network check" }

  Say "3. health and readiness"
  if ((Http "http://127.0.0.1:8000/api/v1/health") -eq 200) { Pass "/api/v1/health 200" } else { Fail "/api/v1/health" }
  if ((Http "http://127.0.0.1:8000/api/v1/health/ready") -eq 200) { Pass "/api/v1/health/ready 200" } else { Fail "/api/v1/health/ready" }

  Say "4. the worker runs a job"
  $state = ""
  try {
    $job = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/jobs/ping?seconds=1" -TimeoutSec 10
    for ($i = 0; $i -lt 30; $i++) {
      $state = (Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/jobs/$($job.job_id)" -TimeoutSec 5).status
      if ($state -eq "succeeded") { break }; Start-Sleep 2
    }
  } catch { $state = "error: $($_.Exception.Message)" }
  if ($state -eq "succeeded") { Pass "a test job ran on the worker" } else { Fail "the test job ended as '$state'" }

  Say "5. the API reports a database outage, and recovers without a restart"
  $apiRestarts = Restarts api
  Dc stop app-db *> $null
  if ((Http "http://127.0.0.1:8000/api/v1/health/ready") -eq 503) { Pass "/health/ready 503 with app-db stopped" } else { Fail "/health/ready did not answer 503" }
  if ((Http "http://127.0.0.1:8000/api/v1/health") -eq 200) { Pass "/health still 200 (liveness)" } else { Fail "/health" }
  if (WaitHealth api unhealthy 240) { Pass "api turned unhealthy" } else { Fail "api stayed $(Health api)" }
  Dc start app-db *> $null
  if ((WaitHealth app-db healthy 120) -and (WaitHealth api healthy 240)) { Pass "api healthy again" } else { Fail "api is $(Health api)" }
  if ((Restarts api) -eq $apiRestarts) { Pass "api recovered without restarting" } else { Say "NOTE  api restarted $(Restarts api) time(s)" }
  if ((Http "http://127.0.0.1:8000/api/v1/health/ready") -eq 200) { Pass "/health/ready 200 again" } else { Fail "/health/ready after recovery" }

  Say "6. a stopped worker is restarted"
  $before = Restarts worker
  Dc exec -T worker sh -c "kill -TERM 1" *> $null
  for ($t = 0; $t -lt 120 -and (Restarts worker) -eq $before; $t += 3) { Start-Sleep 3 }
  if ((Restarts worker) -ne $before) { Pass "worker restarted (restart count $before -> $(Restarts worker))" } else { Fail "worker was not restarted" }
  if (WaitHealth worker healthy 180) { Pass "worker healthy again" } else { Fail "worker is $(Health worker)" }

  Say ""
  if ($script:Failed) { Say "RESULT: SOME CHECKS FAILED (see above and $Result)" } else { Say "RESULT: ALL PASSED" }
}
finally {
  if (-not $Keep) { Say "cleaning up the pvsmoke stack"; Dc down -v --remove-orphans *> $null }
  if ($CreatedEnv) { Remove-Item .env -ErrorAction SilentlyContinue }
}
if ($script:Failed) { exit 1 } else { exit 0 }
