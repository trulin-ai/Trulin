<#
.SYNOPSIS
  Canonical reproducible backend verification script for Trulin.
  Enforces unique/non-colliding Compose project identity (IA-07),
  deterministic content-based source + mounted-input fingerprinting (IA-08),
  disposable DB validation, alembic migrations + check, pytest inventory
  fingerprinting, full suite execution, and ownership-safe cleanup.
#>
param(
  [string]$ProjectName = ("trulin-verify-" + (Get-Date -Format "yyyyMMddHHmmss") + "-" + ([guid]::NewGuid().ToString("N").Substring(0, 6))),
  [string]$DisposableDb = ("trulin_test_fresh_" + (Get-Date -Format "yyyyMMddHHmm")),
  [string]$OutputDir = "verify-artifacts",
  [switch]$KeepStack
)

$ErrorActionPreference = "Continue"

if ($ProjectName -notmatch '^trulin-verify-[a-z0-9-]+$') {
  throw "ProjectName '$ProjectName' must start with 'trulin-verify-' and contain only lowercase alphanumeric/hyphen characters."
}
if ($DisposableDb -notmatch '^trulin_test_(?:cp|local|ci|fresh)_[0-9]{6,12}$') {
  throw "DisposableDb '$DisposableDb' does not match required safety pattern."
}

# IA-07: Refuse collisions with any pre-existing Docker container, network, or volume.
$existingContainers = @(docker ps -a --format "{{.Names}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
$existingNetworks = @(docker network ls --format "{{.Name}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
$existingVolumes = @(docker volume ls --format "{{.Name}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
if ($existingContainers.Count -gt 0 -or $existingNetworks.Count -gt 0 -or $existingVolumes.Count -gt 0) {
  Write-Error "Collision detected for Compose project '$ProjectName' (containers=$($existingContainers.Count), networks=$($existingNetworks.Count), volumes=$($existingVolumes.Count)). Refusing to mutate existing Docker resources."
  exit 2
}

$invocationId = [guid]::NewGuid().ToString("N")
$stackCreated = $false
New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
$env:TRULIN_DISPOSABLE_DB = $DisposableDb

function Get-CategoryFingerprint {
  param(
    [string]$RepoRoot,
    [string[]]$IncludeDirs,
    [string[]]$IncludeFiles
  )
  $excludePattern = '(__pycache__|\.pyc$|\.env$|node_modules|\.phase3b1r-build|e2e-artifacts|test-results|\.pytest_cache|\.log$|verify-artifacts)'
  $paths = New-Object System.Collections.Generic.List[string]
  foreach ($f in $IncludeFiles) {
    $full = Join-Path $RepoRoot $f
    if (Test-Path $full -PathType Leaf) { $paths.Add($f.Replace('\', '/')) }
  }
  foreach ($d in $IncludeDirs) {
    $fullDir = Join-Path $RepoRoot $d
    if (Test-Path $fullDir -PathType Container) {
      Get-ChildItem -Path $fullDir -Recurse -File | ForEach-Object {
        $rel = $_.FullName.Substring($RepoRoot.Length).TrimStart('\', '/').Replace('\', '/')
        if ($rel -notmatch $excludePattern) { $paths.Add($rel) }
      }
    }
  }
  $sorted = $paths | Sort-Object -Unique
  $manifestLines = foreach ($rel in $sorted) {
    $hash = (Get-FileHash (Join-Path $RepoRoot $rel) -Algorithm SHA256).Hash
    "$hash  $rel"
  }
  $manifestText = if ($manifestLines) { ($manifestLines -join "`n") + "`n" } else { "" }
  $sha = [System.Security.Cryptography.SHA256]::Create()
  $digest = ($sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($manifestText)) | ForEach-Object { $_.ToString("X2") }) -join ""
  return @{ Digest = $digest; FileCount = @($sorted).Count; Lines = @($manifestLines) }
}

function Get-ContentFingerprint {
  param([string]$RepoRoot)
  # IA-08: Separate executable source, test/fixture, test-relevant docs, and dependency/infra inputs.
  $exec = Get-CategoryFingerprint -RepoRoot $RepoRoot `
    -IncludeDirs @("backend/app", "backend/alembic", "frontend/src") `
    -IncludeFiles @("backend/mcp_stdio.py", "backend/start.sh")
  $tests = Get-CategoryFingerprint -RepoRoot $RepoRoot `
    -IncludeDirs @("backend/tests", "backend/scripts", "frontend/e2e", "research") `
    -IncludeFiles @()
  $docs = Get-CategoryFingerprint -RepoRoot $RepoRoot `
    -IncludeDirs @("docs") `
    -IncludeFiles @()
  $deps = Get-CategoryFingerprint -RepoRoot $RepoRoot `
    -IncludeDirs @() `
    -IncludeFiles @(
      "backend/requirements.txt",
      "backend/constraints-test.txt",
      "backend/Dockerfile",
      "backend/Dockerfile.test",
      "backend/alembic.ini",
      "backend/pytest.ini",
      "docker-compose.test.yml",
      "scripts/verify_backend.ps1",
      "scripts/run_e2e_isolated.ps1",
      "frontend/package.json",
      "frontend/package-lock.json",
      "frontend/vite.config.js",
      "frontend/playwright.config.js"
    )
  $allLines = @($exec.Lines + $tests.Lines + $docs.Lines + $deps.Lines) | Sort-Object -Unique
  $manifestText = ($allLines -join "`n") + "`n"
  $sha = [System.Security.Cryptography.SHA256]::Create()
  $digest = ($sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($manifestText)) | ForEach-Object { $_.ToString("X2") }) -join ""
  return @{
    Digest = $digest
    FileCount = $allLines.Count
    Manifest = $manifestText
    ExecDigest = $exec.Digest
    ExecCount = $exec.FileCount
    TestDigest = $tests.Digest
    TestCount = $tests.FileCount
    DocsDigest = $docs.Digest
    DocsCount = $docs.FileCount
    DepsDigest = $deps.Digest
    DepsCount = $deps.FileCount
  }
}

try {
  $repoRoot = (Get-Location).Path
  Write-Host "==> Environment & complete mounted-input fingerprint (invocation=$invocationId)"
  git rev-parse --abbrev-ref HEAD | Tee-Object -FilePath "$OutputDir/git_branch.txt"
  git rev-parse HEAD | Tee-Object -FilePath "$OutputDir/git_head.txt"
  git status --porcelain | Set-Content -Path "$OutputDir/git_status.txt"
  $statusHash = (Get-FileHash "$OutputDir/git_status.txt" -Algorithm SHA256).Hash

  $fp = Get-ContentFingerprint -RepoRoot $repoRoot
  $sourceHash = $fp.Digest
  $fp.Manifest | Set-Content -Path "$OutputDir/source_manifest.sha256" -Encoding UTF8

  Write-Host "GIT_STATUS_SHA256=$statusHash"
  Write-Host "EXEC_SOURCE_SHA256=$($fp.ExecDigest) (files=$($fp.ExecCount))"
  Write-Host "TEST_FIXTURE_SHA256=$($fp.TestDigest) (files=$($fp.TestCount))"
  Write-Host "TEST_DOCS_SHA256=$($fp.DocsDigest) (files=$($fp.DocsCount))"
  Write-Host "DEPENDENCY_SHA256=$($fp.DepsDigest) (files=$($fp.DepsCount))"
  Write-Host "SOURCE_CONTENT_SHA256=$sourceHash (files=$($fp.FileCount))"
  @(
    "INVOCATION_ID=$invocationId",
    "PROJECT_NAME=$ProjectName",
    "GIT_STATUS_SHA256=$statusHash",
    "EXEC_SOURCE_SHA256=$($fp.ExecDigest)",
    "EXEC_SOURCE_COUNT=$($fp.ExecCount)",
    "TEST_FIXTURE_SHA256=$($fp.TestDigest)",
    "TEST_FIXTURE_COUNT=$($fp.TestCount)",
    "TEST_DOCS_SHA256=$($fp.DocsDigest)",
    "TEST_DOCS_COUNT=$($fp.DocsCount)",
    "DEPENDENCY_SHA256=$($fp.DepsDigest)",
    "DEPENDENCY_COUNT=$($fp.DepsCount)",
    "SOURCE_CONTENT_SHA256=$sourceHash",
    "SOURCE_FILE_COUNT=$($fp.FileCount)"
  ) | Set-Content -Path "$OutputDir/fingerprint.txt"

  Write-Host "==> Building backend-tests image (project=$ProjectName, db=$DisposableDb)"
  docker compose -p $ProjectName -f docker-compose.test.yml build backend-tests
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  $imgId = (docker image inspect "${ProjectName}-backend-tests:latest" --format "{{.Id}}" 2>$null)
  Write-Host "IMAGE_ID=$imgId"
  "IMAGE_ID=$imgId" | Add-Content -Path "$OutputDir/fingerprint.txt"

  $stackCreated = $true
  docker compose -p $ProjectName -f docker-compose.test.yml up -d --wait postgres
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

  Write-Host "==> Capturing Python dependency versions"
  cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T backend-tests sh -c `"python --version && python -m pip freeze | sort`" > `"$OutputDir/pip_freeze.txt`" 2>&1"

  Write-Host "==> Running alembic upgrade head && alembic current && alembic check"
  cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T backend-tests sh -c `"alembic upgrade head && alembic current && alembic check`" > `"$OutputDir/migrations.log`" 2>&1"
  $migExit = $LASTEXITCODE
  Get-Content "$OutputDir/migrations.log" | Select-Object -Last 10
  Write-Host "MIGRATIONS_EXIT=$migExit"
  if ($migExit -ne 0) { exit $migExit }

  Write-Host "==> Capturing pytest collection inventory"
  cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T backend-tests python -m pytest tests --ignore=tests/e2e --collect-only -q > `"$OutputDir/pytest_collect.log`" 2>&1"
  $colExit = $LASTEXITCODE
  $nodes = Get-Content "$OutputDir/pytest_collect.log" | Where-Object { $_ -match '^tests/.*::' } | Sort-Object
  $nodesText = ($nodes -join "`n") + "`n"
  $nsha = [System.Security.Cryptography.SHA256]::Create()
  $invHash = ($nsha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($nodesText)) | ForEach-Object { $_.ToString("X2") }) -join ""
  Write-Host "TEST_INVENTORY_SHA256=$invHash (nodes=$($nodes.Count))"
  "TEST_INVENTORY_SHA256=$invHash" | Add-Content -Path "$OutputDir/fingerprint.txt"
  "COLLECTED_NODE_COUNT=$($nodes.Count)" | Add-Content -Path "$OutputDir/fingerprint.txt"
  Get-Content "$OutputDir/pytest_collect.log" | Select-Object -Last 3
  Write-Host "COLLECT_EXIT=$colExit"
  if ($colExit -ne 0) { exit $colExit }

  Write-Host "==> Executing complete backend suite (non-browser)"
  cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T backend-tests python -m pytest tests --ignore=tests/e2e -rs --tb=short --junitxml=/tmp/junit.xml -q > `"$OutputDir/pytest_run.log`" 2>&1"
  $pytestExit = $LASTEXITCODE
  Get-Content "$OutputDir/pytest_run.log" | Select-Object -Last 20
  Write-Host "PYTEST_EXIT=$pytestExit"
  exit $pytestExit
} finally {
  # IA-07: Only clean up resources created by THIS invocation.
  if ($stackCreated -and -not $KeepStack) {
    Write-Host "==> Cleaning up disposable stack '$ProjectName' (invocation=$invocationId)"
    cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml down -v > nul 2>&1"
  }
}
