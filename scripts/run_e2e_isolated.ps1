<#
.SYNOPSIS
  Self-contained, reproducible, isolated Playwright E2E runner for Trulin.
  Starts disposable PostgreSQL 16/pgvector + local FastAPI API (MockLLMProvider)
  + Vite preview production build, generates runtime credentials automatically,
  runs Chromium, Firefox, and WebKit sequentially (--workers=1), and tears down
  only resources created by this invocation.
#>
param(
  [string]$ProjectName = ("trulin-e2e-" + (Get-Date -Format "yyyyMMddHHmmss") + "-" + ([guid]::NewGuid().ToString("N").Substring(0, 6))),
  [string]$DisposableDb = ("trulin_test_fresh_" + (Get-Date -Format "yyyyMMddHHmm")),
  [int]$ApiPort = 14000,
  [int]$FrontendPort = 4173,
  [string[]]$Browsers = @("chromium", "firefox", "webkit"),
  [switch]$SkipBuild
)

$ErrorActionPreference = "Continue"

if ($ProjectName -notmatch '^trulin-e2e-[a-z0-9-]+$') {
  throw "Invalid ProjectName '$ProjectName'."
}
if ($DisposableDb -notmatch '^trulin_test_(?:cp|local|ci|fresh)_[0-9]{6,12}$') {
  throw "Invalid DisposableDb '$DisposableDb'."
}

# IA-07 collision protection
$ec = @(docker ps -a --format "{{.Names}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
$en = @(docker network ls --format "{{.Name}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
$ev = @(docker volume ls --format "{{.Name}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
if ($ec.Count -gt 0 -or $en.Count -gt 0 -or $ev.Count -gt 0) {
  Write-Error "Collision detected for '$ProjectName'. Refusing to mutate existing Docker resources."
  exit 2
}

$env:TRULIN_DISPOSABLE_DB = $DisposableDb
$stackCreated = $false
$apiContainer = "${ProjectName}-api"
$apiStarted = $false
$previewProc = $null
$repoRoot = (Get-Location).Path
$overallExit = 0

try {
  Write-Host "==> Building backend test/E2E image ($ProjectName)"
  docker compose -p $ProjectName -f docker-compose.test.yml build backend-tests
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

  $stackCreated = $true
  docker compose -p $ProjectName -f docker-compose.test.yml up -d --wait postgres
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

  Write-Host "==> Running alembic upgrade head"
  docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T backend-tests alembic upgrade head
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

  Write-Host "==> Seeding isolated 2-org/multi-workspace fixtures with runtime credentials"
  $seedRaw = docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T backend-tests python /app/scripts/seed_isolated_e2e.py
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  $seedLine = ($seedRaw | Where-Object { $_ -match '^\{' } | Select-Object -Last 1)
  $cfg = $seedLine | ConvertFrom-Json

  Write-Host "==> Starting isolated FastAPI server on 127.0.0.1:${ApiPort} (MockLLMProvider)"
  $netName = "${ProjectName}_testnet"
  $hostNet = "${ProjectName}-hostpub"
  $hostNetCreated = $false
  docker network create $hostNet | Out-Null
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  $hostNetCreated = $true
  $envFile = Join-Path $env:TEMP "${ProjectName}.env"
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
    --env-file $envFile `
    "${ProjectName}-backend-tests:latest" `
    uvicorn app.main:app --host 0.0.0.0 --port 8000 | Out-Null
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  docker network connect $netName $apiContainer | Out-Null
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  $apiStarted = $true

  # Wait for backend readiness
  $ready = $false
  for ($i = 0; $i -lt 40; $i++) {
    try {
      $r = Invoke-WebRequest -Uri "http://127.0.0.1:${ApiPort}/ready" -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
      if ($r.StatusCode -eq 200) { $ready = $true; break }
    } catch {}
    Start-Sleep -Milliseconds 500
  }
  if (-not $ready) {
    docker logs $apiContainer
    throw "Isolated API failed readiness check."
  }

  # Optional frontend build
  if (-not $SkipBuild) {
    Write-Host "==> Building frontend production bundle"
    Push-Location (Join-Path $repoRoot "frontend")
    npm run build
    $bExit = $LASTEXITCODE
    Pop-Location
    if ($bExit -ne 0) { exit $bExit }
  }

  # Start Vite preview proxying /v1 -> isolated API
  Write-Host "==> Starting Vite preview on http://127.0.0.1:${FrontendPort}"
  $env:VITE_BACKEND_URL = "http://127.0.0.1:${ApiPort}"
  $previewProc = Start-Process -FilePath "cmd.exe" `
    -ArgumentList "/c", "npx vite preview --host 127.0.0.1 --port ${FrontendPort} --strictPort" `
    -WorkingDirectory (Join-Path $repoRoot "frontend") `
    -PassThru -WindowStyle Hidden

  $feReady = $false
  for ($i = 0; $i -lt 30; $i++) {
    try {
      $r = Invoke-WebRequest -Uri "http://127.0.0.1:${FrontendPort}/" -UseBasicParsing -TimeoutSec 2 -ErrorAction Stop
      if ($r.StatusCode -eq 200) { $feReady = $true; break }
    } catch {}
    Start-Sleep -Milliseconds 500
  }
  if (-not $feReady) { throw "Vite preview failed readiness check." }

  # Wire TRULIN_E2E_* environment dynamically
  $env:TRULIN_E2E_API_URL = "http://127.0.0.1:${ApiPort}"
  $env:TRULIN_E2E_FRONTEND_URL = "http://127.0.0.1:${FrontendPort}"
  $env:TRULIN_E2E_ORG_A_ID = $cfg.org_a_id
  $env:TRULIN_E2E_ORG_B_ID = $cfg.org_b_id
  $env:TRULIN_E2E_ORG_A_WS = $cfg.ws_a1
  $env:TRULIN_E2E_ORG_A_WS2 = $cfg.ws_a2
  $env:TRULIN_E2E_ORG_B_WS = $cfg.ws_b1
  $env:TRULIN_E2E_EMAIL_A = $cfg.email_a
  $env:TRULIN_E2E_PASSWORD_A = $cfg.password_a
  $env:TRULIN_E2E_EMAIL_VIEWER_A = $cfg.email_viewer_a
  $env:TRULIN_E2E_PASSWORD_VIEWER_A = $cfg.password_viewer_a
  $env:TRULIN_E2E_EMAIL_B = $cfg.email_b
  $env:TRULIN_E2E_PASSWORD_B = $cfg.password_b
  $env:TRULIN_E2E_ORG_A_DOC_ID = $cfg.doc_a1_id
  $env:TRULIN_E2E_ORG_A_DOC2_ID = $cfg.doc_a2_id
  $env:TRULIN_E2E_ORG_B_DOC_ID = $cfg.doc_b1_id
  $env:TRULIN_E2E_PENDING_APPROVE_ID = $cfg.pending_approve_id
  $env:TRULIN_E2E_PENDING_REJECT_ID = $cfg.pending_reject_id
  $env:TRULIN_E2E_CONFLICT_ID = $cfg.conflict_id
  $env:TRULIN_E2E_HIST_SESSION_ID = $cfg.hist_session_id
  $env:TRULIN_PW_ALL_BROWSERS = "1"

  Push-Location (Join-Path $repoRoot "frontend")
  foreach ($b in $Browsers) {
    Write-Host "==> Running Playwright browser suite: $b"
    $env:TRULIN_E2E_BROWSER_DIR = "e2e-artifacts/$b"
    New-Item -ItemType Directory -Force -Path "e2e-artifacts/$b" | Out-Null
    npx playwright test --project=$b --workers=1 --reporter=list
    $code = $LASTEXITCODE
    Write-Host "BROWSER_EXIT[$b]=$code"
    if ($code -ne 0) { $overallExit = $code }
  }
  Pop-Location
  exit $overallExit
} finally {
  if ($previewProc -and -not $previewProc.HasExited) {
    cmd /c "taskkill /PID $($previewProc.Id) /T /F > nul 2>&1"
  }
  if ($apiStarted) {
    docker rm -f $apiContainer > $null 2>&1
  }
  if ($stackCreated) {
    docker compose -p $ProjectName -f docker-compose.test.yml down -v > $null 2>&1
  }
  if ($hostNetCreated) {
    docker network rm $hostNet > $null 2>&1
  }
  if ($envFile -and (Test-Path $envFile)) {
    Remove-Item -Path $envFile -Force -ErrorAction SilentlyContinue
  }
}
