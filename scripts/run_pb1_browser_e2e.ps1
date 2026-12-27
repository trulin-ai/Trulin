<#
.SYNOPSIS
  Durable authenticated Chrome E2E runner for PB1-F01 / PB1-F02 / PB1-F03.
  Provisions an invocation-owned disposable PostgreSQL + FastAPI (MockLLMProvider)
  + Vite preview stack with a legitimate 2-org synthetic user, runs
  frontend/e2e/pb1_security_and_multiorg.mjs, and cleans up all owned resources.
#>
param(
  [string]$ProjectName = ("trulin-e2e-pb1mo-" + (Get-Date -Format "yyyyMMddHHmmss")),
  [string]$DisposableDb = ("trulin_test_fresh_" + (Get-Date -Format "yyyyMMddHHmm")),
  [string]$OutputDir = "verify-artifacts\pb1-final-targeted-20261227\browser",
  [int]$ApiPort = 14021,
  [int]$FrontendPort = 4191
)

$ErrorActionPreference = "Stop"

if ($ProjectName -notmatch '^trulin-e2e-[a-z0-9-]+$') { throw "Invalid ProjectName '$ProjectName'." }
if ($DisposableDb -notmatch '^trulin_test_(?:cp|local|ci|fresh)_[0-9]{6,12}$') { throw "Invalid DisposableDb '$DisposableDb'." }

$ec = @(docker ps -a --format "{{.Names}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
$en = @(docker network ls --format "{{.Name}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
$ev = @(docker volume ls --format "{{.Name}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
if ($ec.Count -gt 0 -or $en.Count -gt 0 -or $ev.Count -gt 0) {
  Write-Error "Collision detected for '$ProjectName'."
  exit 2
}

$repoRoot = (Get-Location).Path
$absOut = Join-Path $repoRoot $OutputDir
New-Item -ItemType Directory -Force -Path $absOut | Out-Null
$env:TRULIN_DISPOSABLE_DB = $DisposableDb
$stackCreated = $false
$hostNetCreated = $false
$apiStarted = $false
$previewProc = $null
$apiContainer = "${ProjectName}-api"
$hostNet = "${ProjectName}-hostpub"
$netName = "${ProjectName}_testnet"
$envFile = Join-Path $env:TEMP "${ProjectName}.env"

try {
  $fpLines = Get-ChildItem "backend\app","frontend\src","frontend\e2e" -Recurse -File | Where-Object { $_.FullName -notmatch '__pycache__' } | Sort-Object FullName | ForEach-Object {
    "$((Get-FileHash $_.FullName -Algorithm SHA256).Hash)  $($_.FullName.Substring($repoRoot.Length).TrimStart('\','/').Replace('\','/'))"
  }
  $sha = [System.Security.Cryptography.SHA256]::Create()
  $env:PB1_SOURCE_FINGERPRINT = (($sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes(($fpLines -join "`n") + "`n")) | ForEach-Object { $_.ToString("X2") }) -join "")

  Write-Host "==> Building E2E backend image ($ProjectName)"
  docker compose -p $ProjectName -f docker-compose.test.yml build backend-tests
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  $stackCreated = $true
  docker compose -p $ProjectName -f docker-compose.test.yml up -d --wait postgres
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

  Write-Host "==> Migrating disposable DB ($DisposableDb)"
  cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T backend-tests alembic upgrade head > `"$absOut\migrations.log`" 2>&1"
  if ($LASTEXITCODE -ne 0) { Get-Content "$absOut\migrations.log"; exit $LASTEXITCODE }

  Write-Host "==> Seeding legitimate 2-organization synthetic user"
  $seedRaw = docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T backend-tests python /app/scripts/seed_pb1_multiorg_e2e.py
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  $cfg = ($seedRaw | Where-Object { $_ -match '^\{' } | Select-Object -Last 1) | ConvertFrom-Json

  docker network create $hostNet | Out-Null
  $hostNetCreated = $true
  @(
    "APP_ENV=test",
    "LLM_PROVIDER=mock",
    "TRULIN_DISPOSABLE_DB=$DisposableDb",
    "DATABASE_URL=postgresql+asyncpg://trulin_test:local-only-test-password@postgres:5432/${DisposableDb}",
    "POSTGRES_SERVER=postgres",
    "POSTGRES_PORT=5432",
    "POSTGRES_DB=$DisposableDb",
    "POSTGRES_USER=trulin_test",
    "POSTGRES_PASSWORD=local-only-test-password",
    "JWT_SECRET_KEY=trulin-local-test-jwt-secret-not-for-production-0001",
    "SECRET_KEY=trulin-local-test-app-secret-not-for-production-0001",
    'MCP_PERMIT_KEYS={"test":"trulin-local-test-permit-key-not-for-production-0001"}',
    "MCP_PERMIT_ACTIVE_KID=test",
    "CORS_ORIGINS=http://127.0.0.1:${FrontendPort},http://localhost:${FrontendPort}"
  ) | Set-Content -Path $envFile -Encoding Ascii

  docker run -d --name $apiContainer --network $hostNet -p "127.0.0.1:${ApiPort}:8000" `
    --env-file $envFile "${ProjectName}-backend-tests:latest" `
    uvicorn app.main:app --host 0.0.0.0 --port 8000 | Out-Null
  docker network connect $netName $apiContainer | Out-Null
  $apiStarted = $true

  $ready = $false
  for ($i = 0; $i -lt 40; $i++) {
    try {
      $r = Invoke-WebRequest -Uri "http://127.0.0.1:${ApiPort}/ready" -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
      if ($r.StatusCode -eq 200) { $ready = $true; break }
    } catch {}
    Start-Sleep -Milliseconds 500
  }
  if (-not $ready) { docker logs $apiContainer; throw "API failed readiness" }

  Write-Host "==> Starting Vite preview on http://127.0.0.1:${FrontendPort}"
  $env:VITE_BACKEND_URL = "http://127.0.0.1:${ApiPort}"
  $previewProc = Start-Process -FilePath "cmd.exe" `
    -ArgumentList "/c", "npx vite preview --host 127.0.0.1 --port ${FrontendPort} --strictPort" `
    -WorkingDirectory (Join-Path $repoRoot "frontend") -PassThru -WindowStyle Hidden

  $feReady = $false
  for ($i = 0; $i -lt 30; $i++) {
    try {
      $r = Invoke-WebRequest -Uri "http://127.0.0.1:${FrontendPort}/" -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
      if ($r.StatusCode -eq 200) { $feReady = $true; break }
    } catch {}
    Start-Sleep -Milliseconds 500
  }
  if (-not $feReady) { throw "Vite preview failed readiness" }

  $env:TRULIN_E2E_API_URL = "http://127.0.0.1:${ApiPort}"
  $env:TRULIN_E2E_FRONTEND_URL = "http://127.0.0.1:${FrontendPort}"
  $env:PB1_E2E_EMAIL = $cfg.email
  $env:PB1_E2E_PASSWORD = $cfg.password
  $env:PB1_E2E_ORG_A_ID = $cfg.org_a_id
  $env:PB1_E2E_ORG_A_NAME = $cfg.org_a_name
  $env:PB1_E2E_ORG_B_ID = $cfg.org_b_id
  $env:PB1_E2E_ORG_B_NAME = $cfg.org_b_name
  $env:PB1_E2E_WS_A1 = $cfg.ws_a1
  $env:PB1_E2E_WS_A2 = $cfg.ws_a2
  $env:PB1_BROWSER_OUT_DIR = $absOut
  $env:PB1_PLAYWRIGHT_PATH = (Join-Path $repoRoot "frontend\node_modules\@playwright\test")

  Write-Host "==> Running durable PB1 multi-org Chrome E2E"
  node (Join-Path $repoRoot "frontend\e2e\pb1_security_and_multiorg.mjs")
  $code = $LASTEXITCODE
  Write-Host "PB1_MULTIORG_EXIT=$code"
  exit $code
} finally {
  if ($previewProc -and -not $previewProc.HasExited) { cmd /c "taskkill /PID $($previewProc.Id) /T /F > nul 2>&1" }
  if ($apiStarted) { docker rm -f $apiContainer > $null 2>&1 }
  if ($stackCreated) { cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml down -v > nul 2>&1" }
  if ($hostNetCreated) { docker network rm $hostNet > $null 2>&1 }
  docker volume rm "${ProjectName}_test_tmp" 2>$null | Out-Null
  docker rmi "${ProjectName}-backend-tests:latest" 2>$null | Out-Null
  if ($envFile -and (Test-Path $envFile)) { Remove-Item -Path $envFile -Force -ErrorAction SilentlyContinue }
}
