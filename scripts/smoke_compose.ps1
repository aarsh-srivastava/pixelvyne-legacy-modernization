# Docker smoke test for the developer stack (PR #42): localhost-only ports, readiness, recovery.
#
# Run from the repository root, on a branch that has #42, with Docker Desktop running:
#     powershell -ExecutionPolicy Bypass -File scripts\smoke_compose.ps1                     # cleans up at the end
#     powershell -ExecutionPolicy Bypass -File scripts\smoke_compose.ps1 -Keep               # leaves it running
#     powershell -ExecutionPolicy Bypass -File scripts\smoke_compose.ps1 -PortOffset 10000   # host ports 15432,
#         15433, 11521, 16379, 18000 instead of 5432, 5433, 1521, 6379, 8000
# macOS / Linux: scripts/smoke_compose.sh does the same.
#
# It uses its own Compose project ("pvsmoke"): your usual containers and their data are never touched.
# By default it uses the usual host ports (5432, 5433, 1521, 6379, 8000); if any is taken (your usual
# stack, another local PostgreSQL), stop that or move all five with -PortOffset. At the end it
# removes only the pvsmoke containers and volumes (docker compose -p pvsmoke down -v).
# No real Oracle, no Gemini: the demo engine only. The result is also written to smoke_compose_result.txt.
param([switch]$Keep, [ValidateRange(0, 50000)][int]$PortOffset = 0)
$ErrorActionPreference = "Continue"
$P = "pvsmoke"
$Result = "smoke_compose_result.txt"
Set-Content -Path $Result -Value ""
$script:Failed = $false
$CreatedEnv = $false
# docker-compose.yml reads these (each defaults to the usual port); containers still use the usual ones.
$Ports = [ordered]@{ "app-db" = 5432 + $PortOffset; "target-db" = 5433 + $PortOffset; "oracle" = 1521 + $PortOffset;
                     "redis" = 6379 + $PortOffset; "api" = 8000 + $PortOffset }
$env:PV_APP_DB_PORT = $Ports["app-db"]; $env:PV_TARGET_DB_PORT = $Ports["target-db"]
$env:PV_ORACLE_PORT = $Ports["oracle"]; $env:PV_REDIS_PORT = $Ports["redis"]; $env:PV_API_PORT = $Ports["api"]
Remove-Item Env:PV_BIND_ADDRESS -ErrorAction SilentlyContinue   # the test is that the default binding is localhost
$Api = "http://127.0.0.1:$($Ports['api'])"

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
function TryConnect([string]$address, [int]$port) {  # "Connected", or why not (a .NET SocketError name)
  $c = New-Object Net.Sockets.TcpClient
  try {
    if ($c.ConnectAsync($address, $port).Wait(5000)) { return "Connected" }
    return "TimedOut"
  } catch {
    $e = $_.Exception.GetBaseException()
    if ($e -is [Net.Sockets.SocketException]) { return "$($e.SocketErrorCode)" }
    return $e.Message
  } finally { $c.Close() }
}
function LanCheck($address, $port) {  # only a refused connection proves that the port is not open there
  if (-not $address) { Say "SKIP  no network address found for the network check"; return }
  $outcome = TryConnect $address $port
  if ($outcome -eq "Connected") {
    $code = Http "http://${address}:$port/api/v1/health"
    if ($code -ne 0) { Fail "the API answered $code on $address" } else { Fail "port $port accepted a connection on $address" }
  } elseif ($outcome -eq "ConnectionRefused") {
    Pass "the API does not answer on the network address $address (connection refused)"
  } else { Say "SKIP  the network address $address could not be checked: $outcome" }
}

try {
  Say "PixelVyne Compose smoke test  $(Get-Date)  commit $(git rev-parse --short HEAD 2>$null)"
  docker info *> $null
  if ($LASTEXITCODE -ne 0) { Fail "Docker is not running"; exit 1 }
  if (-not (Select-String -Path docker-compose.yml -Pattern "health/ready" -Quiet)) {
    Fail "this checkout does not have #42 (no /health/ready in docker-compose.yml)"; exit 1 }
  Say "host ports: app-db $($Ports['app-db']), target-db $($Ports['target-db']), oracle $($Ports['oracle']), redis $($Ports['redis']), api $($Ports['api'])"
  foreach ($port in $Ports.Values) {
    if (PortInUse $port) { Fail "port $port is in use on this machine: stop what uses it, or run with -PortOffset 10000"; exit 1 }
  }
  if (-not (Test-Path .env)) { Copy-Item .env.example .env; $CreatedEnv = $true; Say "no .env: using a copy of .env.example (removed at the end)" }
  if (-not (Select-String -Path .env -Pattern "^PV_ENV=development" -Quiet)) { Fail ".env must have PV_ENV=development for this test"; exit 1 }

  Say "1. start the stack on an empty database, then migrate it (the first time this builds images and pulls Oracle: several minutes)"
  Dc build *>> $Result
  if ($LASTEXITCODE -ne 0) { Fail "docker compose build"; exit 1 }
  Dc up -d *>> $Result
  if ($LASTEXITCODE -ne 0) { Fail "docker compose up"; exit 1 }
  for ($t = 0; $t -lt 120 -and (Http "$Api/api/v1/health") -ne 200; $t += 3) { Start-Sleep 3 }
  if ((Http "$Api/api/v1/health") -eq 200) { Pass "before the migration the api is alive" } else { Fail "/api/v1/health before the migration" }
  if ((Http "$Api/api/v1/health/ready") -eq 503) { Pass "and not ready (503)" } else { Fail "/api/v1/health/ready did not answer 503" }
  if ((Http "$Api/api/v1/projects") -eq 503) { Pass "and serves nothing (503)" } else { Fail "/api/v1/projects did not answer 503" }
  for ($t = 0; $t -lt 60 -and [int](Restarts worker) -eq 0; $t += 3) { Start-Sleep 3 }
  if ([int](Restarts worker) -gt 0) { Pass "and the worker does not start" } else { Fail "the worker did not refuse the empty database" }
  Dc run --rm -T api alembic upgrade head *>> $Result
  if ($LASTEXITCODE -ne 0) { Fail "alembic upgrade head"; exit 1 }
  if ((WaitHealth api healthy 600) -and (WaitHealth worker healthy 600)) {
    Pass "after it api and worker became healthy without a restart by hand (oracle was: $(Health oracle))"
  } else { Fail "api ($(Health api)) or worker ($(Health worker)) did not become healthy within 10 minutes" }

  Say "2. ports are published on 127.0.0.1 only"
  foreach ($pair in @(@("api", 8000), @("app-db", 5432), @("target-db", 5432), @("redis", 6379), @("oracle", 1521))) {
    $bound = "$(Dc port $pair[0] $pair[1] 2>$null)".Trim()
    $want = "127.0.0.1:$($Ports[$pair[0]])"
    if ($bound -eq $want) { Pass "$($pair[0]) is published on $bound" } else { Fail "$($pair[0]) is published on '$bound' (expected $want)" }
  }
  $lan = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
          Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.InterfaceAlias -notlike "*vEthernet*" } |
          Select-Object -First 1).IPAddress
  LanCheck $lan $Ports["api"]

  Say "3. health and readiness"
  if ((Http "$Api/api/v1/health") -eq 200) { Pass "/api/v1/health 200" } else { Fail "/api/v1/health" }
  if ((Http "$Api/api/v1/health/ready") -eq 200) { Pass "/api/v1/health/ready 200" } else { Fail "/api/v1/health/ready" }

  Say "4. the worker runs a job"
  $state = ""
  try {
    $job = Invoke-RestMethod -Method Post -Uri "$Api/api/v1/jobs/ping?seconds=1" -TimeoutSec 10
    for ($i = 0; $i -lt 30; $i++) {
      $state = (Invoke-RestMethod -Uri "$Api/api/v1/jobs/$($job.job_id)" -TimeoutSec 5).status
      if ($state -eq "succeeded") { break }; Start-Sleep 2
    }
  } catch { $state = "error: $($_.Exception.Message)" }
  if ($state -eq "succeeded") { Pass "a test job ran on the worker" } else { Fail "the test job ended as '$state'" }

  Say "5. the API reports a database outage, and recovers without a restart"
  $apiRestarts = Restarts api
  Dc stop app-db *> $null
  if ((Http "$Api/api/v1/health/ready") -eq 503) { Pass "/health/ready 503 with app-db stopped" } else { Fail "/health/ready did not answer 503" }
  if ((Http "$Api/api/v1/health") -eq 200) { Pass "/health still 200 (liveness)" } else { Fail "/health" }
  if (WaitHealth api unhealthy 240) { Pass "api turned unhealthy" } else { Fail "api stayed $(Health api)" }
  Dc start app-db *> $null
  if ((WaitHealth app-db healthy 120) -and (WaitHealth api healthy 240)) { Pass "api healthy again" } else { Fail "api is $(Health api)" }
  if ((Restarts api) -eq $apiRestarts) { Pass "api recovered without restarting" } else { Say "NOTE  api restarted $(Restarts api) time(s)" }
  if ((Http "$Api/api/v1/health/ready") -eq 200) { Pass "/health/ready 200 again" } else { Fail "/health/ready after recovery" }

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
