<#
.SYNOPSIS
  Fail-closed orchestrator for Performance Batch 1 benchmarks (PB1-F04..F06).
  Pins baseline to immutable commit 3718295332f9c1b8c192a724ea02f7ac0cca9ca5
  (never silently substitutes HEAD). Executes controlled pooled A/B/C blocks
  (plus optional NullPool & loopback) and cleans up invocation-owned Docker resources.
#>
param(
  [string]$ProjectName = ("trulin-verify-pb1pool-" + (Get-Date -Format "yyyyMMddHHmmss")),
  [string]$DisposableDb = ("trulin_test_fresh_" + (Get-Date -Format "yyyyMMddHHmm")),
  [string]$OutputDir = "verify-artifacts\pb1-final-targeted-20261227\benchmarks",
  [string]$BaselineRef = "3718295332f9c1b8c192a724ea02f7ac0cca9ca5",
  [switch]$AllowAlternativeBaseline,
  [switch]$PooledOnly,
  [switch]$VerifyBaselinePinOnly,
  [int]$SamplesPerBlock = 50,
  [int]$Warmup = 5
)

$ErrorActionPreference = "Stop"
$PinnedBaselineCommit = "3718295332f9c1b8c192a724ea02f7ac0cca9ca5"

if ($ProjectName -notmatch '^trulin-verify-[a-z0-9-]+$') {
  throw "Invalid ProjectName '$ProjectName'."
}
if ($DisposableDb -notmatch '^trulin_test_(?:cp|local|ci|fresh)_[0-9]{6,12}$') {
  throw "Invalid DisposableDb '$DisposableDb'."
}

# PB1-F05: Verify pinned baseline exists and matches unless explicitly overridden.
git cat-file -e "${BaselineRef}^{commit}" 2>$null
if ($LASTEXITCODE -ne 0) {
  throw "Pinned baseline commit '$BaselineRef' is unavailable. Refusing to substitute HEAD."
}
$resolvedBaseline = (git rev-parse "${BaselineRef}^{commit}").Trim()
if ($LASTEXITCODE -ne 0 -or -not $resolvedBaseline) {
  throw "Unable to resolve baseline commit '$BaselineRef'."
}
$isAlternative = $resolvedBaseline -ne $PinnedBaselineCommit
if ($isAlternative -and -not $AllowAlternativeBaseline) {
  throw "Baseline '$resolvedBaseline' differs from pinned Batch 1 baseline '$PinnedBaselineCommit'. Pass -AllowAlternativeBaseline explicitly to run an alternative comparison."
}
Write-Host "BASELINE_PINNED=$PinnedBaselineCommit"
Write-Host "BASELINE_RESOLVED=$resolvedBaseline"
Write-Host "BASELINE_IS_ALTERNATIVE=$isAlternative"
if ($VerifyBaselinePinOnly) { exit 0 }

$ec = @(docker ps -a --format "{{.Names}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
$en = @(docker network ls --format "{{.Name}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
$ev = @(docker volume ls --format "{{.Name}}" 2>$null | Where-Object { $_ -like "${ProjectName}*" })
if ($ec.Count -gt 0 -or $en.Count -gt 0 -or $ev.Count -gt 0) {
  Write-Error "Collision detected for '$ProjectName'. Refusing to mutate existing Docker resources."
  exit 2
}

$repoRoot = (Get-Location).Path
$suiteDir = Join-Path $repoRoot "benchmarks\performance\batch1"
$absOut = Join-Path $repoRoot $OutputDir
New-Item -ItemType Directory -Force -Path $absOut | Out-Null
$baseSrc = Join-Path $absOut "baseline_src"
$baseApp = Join-Path $baseSrc "backend"
$optApp = Join-Path $repoRoot "backend"
$env:TRULIN_DISPOSABLE_DB = $DisposableDb
$stackCreated = $false

try {
  $baselineJson = @{
    pinned_commit = $PinnedBaselineCommit
    requested_ref = $BaselineRef
    resolved_commit = $resolvedBaseline
    is_alternative = $isAlternative
  } | ConvertTo-Json
  [System.IO.File]::WriteAllText("$absOut\baseline_identity.json", $baselineJson, [System.Text.UTF8Encoding]::new($false))

  Write-Host "==> Extracting isolated baseline archive ($resolvedBaseline)"
  New-Item -ItemType Directory -Force -Path $baseSrc | Out-Null
  $tarFile = Join-Path $absOut "baseline_pinned.tar"
  git archive --format=tar --output=$tarFile $resolvedBaseline backend/app
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  tar -xf $tarFile -C $baseSrc
  Remove-Item $tarFile -Force -ErrorAction SilentlyContinue

  Write-Host "==> Building benchmark container image ($ProjectName)"
  docker compose -p $ProjectName -f docker-compose.test.yml build backend-tests
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  $stackCreated = $true
  docker compose -p $ProjectName -f docker-compose.test.yml up -d --wait postgres
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

  Write-Host "==> Migrating disposable DB ($DisposableDb)"
  cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T backend-tests sh -c `"alembic upgrade head && alembic current && alembic check`" > `"$absOut\migrations.log`" 2>&1"
  if ($LASTEXITCODE -ne 0) { Get-Content "$absOut\migrations.log"; exit $LASTEXITCODE }

  cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T backend-tests sh -c `"python --version && python -m pip freeze | sort`" > `"$absOut\pip_freeze.txt`" 2>&1"
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

  Write-Host "==> Seeding deterministic dataset (seed=20261226)"
  docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T `
    -v "${suiteDir}:/suite:ro" -v "${absOut}:/bench_out" `
    backend-tests python /suite/benchmark.py seed /bench_out/dataset_meta.json
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

  $blocks = @()
  if (-not $PooledOnly) {
    $blocks += @(
      @{ L="a1"; V="A_baseline"; P="nullpool"; M="${baseApp}:/variant:ro"; S="/bench_out/snap_A_baseline.json" },
      @{ L="b1"; V="B_opt_no_gzip"; P="nullpool"; M="${optApp}:/variant:ro"; S="/bench_out/snap_B_opt_no_gzip.json" },
      @{ L="c1"; V="C_opt_gzip"; P="nullpool"; M="${optApp}:/variant:ro"; S="/bench_out/snap_C_opt_gzip.json" },
      @{ L="a2"; V="A_baseline"; P="nullpool"; M="${baseApp}:/variant:ro"; S="-" },
      @{ L="b2"; V="B_opt_no_gzip"; P="nullpool"; M="${optApp}:/variant:ro"; S="-" },
      @{ L="c2"; V="C_opt_gzip"; P="nullpool"; M="${optApp}:/variant:ro"; S="-" }
    )
  }
  # PB1-F06: Controlled alternating pooled QueuePool(10, 20) A / B / C blocks (N=100 each)
  $blocks += @(
    @{ L="ap1"; V="A_baseline"; P="pooled"; M="${baseApp}:/variant:ro"; S=$(if ($PooledOnly) { "/bench_out/snap_A_baseline.json" } else { "-" }) },
    @{ L="bp1"; V="B_opt_no_gzip"; P="pooled"; M="${optApp}:/variant:ro"; S=$(if ($PooledOnly) { "/bench_out/snap_B_opt_no_gzip.json" } else { "-" }) },
    @{ L="cp1"; V="C_opt_gzip"; P="pooled"; M="${optApp}:/variant:ro"; S=$(if ($PooledOnly) { "/bench_out/snap_C_opt_gzip.json" } else { "-" }) },
    @{ L="ap2"; V="A_baseline"; P="pooled"; M="${baseApp}:/variant:ro"; S="-" },
    @{ L="bp2"; V="B_opt_no_gzip"; P="pooled"; M="${optApp}:/variant:ro"; S="-" },
    @{ L="cp2"; V="C_opt_gzip"; P="pooled"; M="${optApp}:/variant:ro"; S="-" }
  )

  foreach ($b in $blocks) {
    Write-Host "==> Running $($b.L) ($($b.V) / $($b.P), N=$SamplesPerBlock, warmup=$Warmup)"
    docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T `
      -e "PYTHONPATH=/variant" -v "$($b.M)" -v "${suiteDir}:/suite:ro" -v "${absOut}:/bench_out" `
      backend-tests python /suite/benchmark.py run $b.L $b.V $b.P /variant /bench_out/dataset_meta.json $SamplesPerBlock $Warmup "/bench_out/raw_$($b.L).json" $b.S
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
  }

  Write-Host "==> Running semantic equivalence negative control"
  cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T -v `"${suiteDir}:/suite:ro`" -v `"${absOut}:/bench_out`" backend-tests python /suite/compare_responses.py --self-test > `"$absOut\equivalence_negative_control.json`" 2>&1"
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

  Write-Host "==> Summarizing & checking strict 13-endpoint equivalence"
  cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml run --rm -T -v `"${suiteDir}:/suite:ro`" -v `"${absOut}:/bench_out`" backend-tests python /suite/summarize.py /bench_out > `"$absOut\summary.txt`" 2>&1"
  if ($LASTEXITCODE -ne 0) { Get-Content "$absOut\summary.txt"; exit $LASTEXITCODE }
  Get-Content "$absOut\summary.txt"

  Remove-Item (Join-Path $absOut "dataset_meta.token") -Force -ErrorAction SilentlyContinue
  Remove-Item $baseSrc -Recurse -Force -ErrorAction SilentlyContinue
  Write-Host "PB1_CONTROLLED_BENCH_EXIT=0"
} finally {
  Remove-Item (Join-Path $absOut "dataset_meta.token") -Force -ErrorAction SilentlyContinue
  Remove-Item $baseSrc -Recurse -Force -ErrorAction SilentlyContinue
  if ($stackCreated) {
    Write-Host "==> Cleaning up disposable stack '$ProjectName'"
    cmd /c "docker compose -p $ProjectName -f docker-compose.test.yml down -v > nul 2>&1"
    docker volume rm "${ProjectName}_test_tmp" 2>$null | Out-Null
    docker rmi "${ProjectName}-backend-tests:latest" 2>$null | Out-Null
  }
}
