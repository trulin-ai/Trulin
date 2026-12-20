<#
.SYNOPSIS
  Provisions an isolated PostgreSQL database and loopback-only application for
  the nine Selenium E2E scenarios, with local or BrowserStack execution.
#>
param(
  [ValidateSet("Local", "BrowserStack")]
  [string]$Mode = "Local",
  [ValidateSet("SMOKE", "DESKTOP", "MOBILE", "TABLET", "FULL", "CUSTOM")]
  [string]$MatrixProfile = "SMOKE",
  [ValidateSet("SMOKE", "CRITICAL", "FULL_FUNCTIONAL", "SECURITY", "RESPONSIVE", "RELEASE")]
  [string]$SuiteProfile = "SMOKE",
  [ValidateSet("chrome", "firefox", "edge", "safari")]
  [string[]]$LocalBrowsers = @("chrome"),
  [string[]]$CustomTargets = @(),
  [ValidateRange(1, 5)]
  [int]$Workers = 1,
  [ValidateRange(1, 25)]
  [int]$MaxSessions = 1,
  [ValidateRange(1, 240)]
  [int]$MaxAutomationMinutes = 20,
  [ValidateRange(1, 60)]
  [int]$EstimatedMinutesPerSession = 5,
  [switch]$FounderApprovedUsage,
  [switch]$DryRun,
  [switch]$DiscoverCapabilities,
  [switch]$BrowserStackSmoke,
  [switch]$GreetingDiagnostic,
  [string]$LocalPassEvidence,
  [string]$ProjectName = ("trulin-selenium-" + (Get-Date -Format "yyyyMMddHHmmss") + "-" + ([guid]::NewGuid().ToString("N").Substring(0, 6))),
  [string]$DisposableDb = ("trulin_test_fresh_" + (Get-Date -Format "yyMMddHH") + (Get-Random -Minimum 0 -Maximum 10000).ToString("D4")),
  [string]$OutputDir = "verify-artifacts\selenium",
  [switch]$KeepStack
)

$ErrorActionPreference = "Stop"
$script:secretsToRedact = @(
  "local-only-test-password",
  "trulin-local-test-jwt-secret-not-for-production-0001",
  "trulin-local-test-app-secret-not-for-production-0001",
  "trulin-local-test-permit-key-not-for-production-0001"
)
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $repoRoot
$script:runtimeCheckpoints = New-Object 'System.Collections.Generic.List[string]'

function Write-RunnerCheckpoint {
  param([string]$Name, [string]$Details = "")
  $line = "CHECKPOINT=$Name"
  if ($Details) { $line += " $Details" }
  $script:runtimeCheckpoints.Add($line)
  Write-Host $line
}

function Record-ChildCheckpoints {
  param([string]$Output)
  foreach ($line in ($Output -split "`r?`n")) {
    if ($line -match '^CHECKPOINT=[A-Z_]+(?:\s+.*)?$') {
      $safeLine = Protect-Text -Text $line.Trim()
      $script:runtimeCheckpoints.Add($safeLine)
      Write-Host $safeLine
    }
  }
}

function Write-SanitizedPortDiagnostics {
  param([string]$Output)
  foreach ($line in ($Output -split "`r?`n")) {
    if ($line -match '^(?:EXPECTED_COMPOSE_MAPPING|ACTUAL_COMPOSE_MAPPINGS|EXPECTED_DOCKER_BINDING|ACTUAL_DOCKER_BINDINGS)=') {
      Write-Host $line.Trim()
    }
  }
}

function Resolve-AlembicPaths {
  param([string]$Root)
  $configCandidate = Join-Path $Root "backend\alembic.ini"
  $migrationCandidate = Join-Path $Root "backend\alembic"
  if (-not (Test-Path -LiteralPath $configCandidate -PathType Leaf)) {
    throw "Alembic configuration is missing: $configCandidate"
  }
  if (-not (Test-Path -LiteralPath $migrationCandidate -PathType Container)) {
    throw "Alembic migration directory is missing: $migrationCandidate"
  }
  $configPath = (Resolve-Path -LiteralPath $configCandidate).Path
  $migrationPath = (Resolve-Path -LiteralPath $migrationCandidate).Path
  $iniText = Get-Content -LiteralPath $configPath -Raw
  if ($iniText -notmatch '(?m)^\[alembic\]\s*$') {
    throw "Alembic configuration does not contain an [alembic] section: $configPath"
  }
  $locationMatch = [regex]::Match($iniText, '(?m)^\s*script_location\s*=\s*(.+?)\s*$')
  if (-not $locationMatch.Success) { throw "Alembic configuration has no script_location: $configPath" }
  $configuredLocation = $locationMatch.Groups[1].Value.Trim().Replace('%(here)s', (Split-Path -Parent $configPath))
  if ([IO.Path]::IsPathRooted($configuredLocation)) {
    $resolvedConfiguredLocation = [IO.Path]::GetFullPath($configuredLocation)
  } else {
    $resolvedConfiguredLocation = [IO.Path]::GetFullPath((Join-Path (Split-Path -Parent $configPath) $configuredLocation))
  }
  if (-not [string]::Equals($resolvedConfiguredLocation, $migrationPath, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Alembic script_location does not resolve to the validated migration directory."
  }
  return [pscustomobject]@{
    BackendDirectory = (Resolve-Path -LiteralPath (Join-Path $Root "backend")).Path
    ConfigPath = $configPath
    MigrationDirectory = $migrationPath
  }
}

$alembicPaths = Resolve-AlembicPaths -Root $repoRoot
$backendDir = $alembicPaths.BackendDirectory
$alembicConfig = $alembicPaths.ConfigPath
$alembicDirectory = $alembicPaths.MigrationDirectory
Write-RunnerCheckpoint -Name "ALEMBIC_CONFIG_VALIDATED" -Details "config=$alembicConfig migrations=$alembicDirectory"

if ($ProjectName -notmatch '^trulin-selenium-[a-z0-9-]+$') { throw "ProjectName must start with trulin-selenium- and use lowercase letters, digits, and hyphens." }
if ($DisposableDb -notmatch '^trulin_test_(?:cp|local|ci|fresh)_[0-9]{6,12}$') { throw "DisposableDb does not match the required disposable database pattern." }
if ($BrowserStackSmoke -and $Mode -ne "BrowserStack") { throw "-BrowserStackSmoke requires -Mode BrowserStack." }
if ($BrowserStackSmoke -and ($SuiteProfile -ne "SMOKE" -or $MatrixProfile -ne "SMOKE")) { throw "-BrowserStackSmoke requires -SuiteProfile SMOKE -MatrixProfile SMOKE." }

$script:bsUser = $null
$script:bsKey = $null
if ($Mode -eq "BrowserStack") {
  $script:bsUser = [Environment]::GetEnvironmentVariable("BROWSERSTACK_USERNAME", "Process")
  $script:bsKey = [Environment]::GetEnvironmentVariable("BROWSERSTACK_ACCESS_KEY", "Process")
}

function ConvertTo-NativeArgument {
  param([string]$Value)
  if ([string]::IsNullOrEmpty($Value)) { return '""' }
  if ($Value -notmatch '[\s"]') { return $Value }
  $builder = New-Object System.Text.StringBuilder
  [void]$builder.Append('"')
  $slashes = 0
  foreach ($char in $Value.ToCharArray()) {
    if ($char -eq '\') { $slashes++; continue }
    if ($char -eq '"') {
      [void]$builder.Append(('\' * (2 * $slashes + 1)))
      [void]$builder.Append('"')
      $slashes = 0
      continue
    }
    if ($slashes) { [void]$builder.Append(('\' * $slashes)); $slashes = 0 }
    [void]$builder.Append($char)
  }
  if ($slashes) { [void]$builder.Append(('\' * (2 * $slashes))) }
  [void]$builder.Append('"')
  return $builder.ToString()
}

function Invoke-NativeSafely {
  param([string]$File, [string[]]$Arguments, [int]$TimeoutSeconds = 300, [string]$WorkingDirectory, [string]$StandardInputText, [string]$LiveOutputPath, [switch]$StreamOutput)
  # Read both redirected streams incrementally. The old ReadToEndAsync path hid
  # all child diagnostics until exit and discarded them entirely on timeout.
  $process = New-Object System.Diagnostics.Process
  $start = New-Object System.Diagnostics.ProcessStartInfo
  $start.FileName = $File
  $start.Arguments = (($Arguments | ForEach-Object { ConvertTo-NativeArgument ([string]$_) }) -join ' ')
  if ($WorkingDirectory) { $start.WorkingDirectory = $WorkingDirectory }
  $start.UseShellExecute = $false
  $start.CreateNoWindow = $true
  $start.RedirectStandardOutput = $true
  $start.RedirectStandardError = $true
  if ($PSBoundParameters.ContainsKey("StandardInputText")) { $start.RedirectStandardInput = $true }
  $process.StartInfo = $start
  $writer = $null
  try {
    if (-not $process.Start()) { return [pscustomobject]@{ ExitCode = 127; Output = "Could not start native command '$File'." } }
    $stdoutTask = $process.StandardOutput.ReadLineAsync()
    $stderrTask = $process.StandardError.ReadLineAsync()
    if ($PSBoundParameters.ContainsKey("StandardInputText")) {
      $process.StandardInput.Write($StandardInputText)
      $process.StandardInput.Close()
    }
    if ($LiveOutputPath) {
      $liveParent = Split-Path -Parent $LiveOutputPath
      if ($liveParent -and -not (Test-Path -LiteralPath $liveParent)) { New-Item -ItemType Directory -Force -Path $liveParent | Out-Null }
      $writer = [System.IO.StreamWriter]::new($LiveOutputPath, $false, [System.Text.UTF8Encoding]::new($false))
      $writer.AutoFlush = $true
    }
    $capturedStdout = New-Object 'System.Collections.Generic.List[string]'
    $capturedStderr = New-Object 'System.Collections.Generic.List[string]'
    $stdoutEnded = $false
    $stderrEnded = $false
    $timedOut = $false
    $timer = [Diagnostics.Stopwatch]::StartNew()
    $timeoutMilliseconds = [Math]::Max(1, $TimeoutSeconds) * 1000
    while (-not ($process.HasExited -and $stdoutEnded -and $stderrEnded)) {
      if (-not $stdoutEnded -and $stdoutTask.IsCompleted) {
        $line = $stdoutTask.GetAwaiter().GetResult()
        if ($null -eq $line) { $stdoutEnded = $true }
        else {
          [void]$capturedStdout.Add($line)
          $safeLine = Protect-Text -Text $line
          if ($writer) { $writer.WriteLine($safeLine) }
          if ($StreamOutput) { Write-Host $safeLine }
          $stdoutTask = $process.StandardOutput.ReadLineAsync()
        }
      }
      if (-not $stderrEnded -and $stderrTask.IsCompleted) {
        $line = $stderrTask.GetAwaiter().GetResult()
        if ($null -eq $line) { $stderrEnded = $true }
        else {
          [void]$capturedStderr.Add($line)
          $safeLine = Protect-Text -Text $line
          if ($writer) { $writer.WriteLine($safeLine) }
          if ($StreamOutput) { Write-Host $safeLine }
          $stderrTask = $process.StandardError.ReadLineAsync()
        }
      }
      if ($timer.ElapsedMilliseconds -ge $timeoutMilliseconds -and -not ($process.HasExited -and $stdoutEnded -and $stderrEnded)) {
        $timedOut = $true
        break
      }
      if (-not $stdoutTask.IsCompleted -and -not $stderrTask.IsCompleted) { Start-Sleep -Milliseconds 40 }
    }
    $timer.Stop()
    if ($timedOut) {
      try {
        $killer = New-Object System.Diagnostics.Process
        $killer.StartInfo.FileName = "taskkill.exe"
        $killer.StartInfo.Arguments = "/PID $($process.Id) /T /F"
        $killer.StartInfo.UseShellExecute = $false
        $killer.StartInfo.CreateNoWindow = $true
        $killer.Start() | Out-Null
        $null = $killer.WaitForExit(10000)
        $killer.Dispose()
        if (-not $process.HasExited) { $process.Kill(); $process.WaitForExit() }
      } catch { try { $process.Kill(); $process.WaitForExit() } catch {} }
      $timeoutMessage = "Native command timed out after $TimeoutSeconds seconds."
      $safeTimeoutMessage = Protect-Text -Text $timeoutMessage
      if ($writer) { $writer.WriteLine($safeTimeoutMessage) }
      if ($StreamOutput) { Write-Host $safeTimeoutMessage }
      $stdoutText = $capturedStdout -join [Environment]::NewLine
      $stderrText = $capturedStderr -join [Environment]::NewLine
      $outputParts = @()
      if ($stdoutText) { $outputParts += $stdoutText }
      if ($stderrText) { $outputParts += $stderrText }
      $outputParts += $timeoutMessage
      return [pscustomobject]@{ ExitCode = 124; Output = ($outputParts -join [Environment]::NewLine); Stdout = $stdoutText; Stderr = $stderrText; TimedOut = $true }
    }
    $process.WaitForExit()
    $stdoutText = $capturedStdout -join [Environment]::NewLine
    $stderrText = $capturedStderr -join [Environment]::NewLine
    $outputParts = @()
    if ($stdoutText) { $outputParts += $stdoutText }
    if ($stderrText) { $outputParts += $stderrText }
    $output = $outputParts -join [Environment]::NewLine
    return [pscustomobject]@{ ExitCode = [int]$process.ExitCode; Output = $output; Stdout = $stdoutText; Stderr = $stderrText; TimedOut = $false }
  } catch {
    return [pscustomobject]@{ ExitCode = 127; Output = [string]$_.Exception.Message }
  } finally {
    if ($writer) { $writer.Dispose() }
    $process.Dispose()
  }
}

function Invoke-CheckedNative {
  param([string]$File, [string[]]$Arguments, [string]$Failure, [int]$TimeoutSeconds = 300, [string]$WorkingDirectory)
  $result = Invoke-NativeSafely -File $File -Arguments $Arguments -TimeoutSeconds $TimeoutSeconds -WorkingDirectory $WorkingDirectory
  if ($result.ExitCode -ne 0) { throw "$Failure (exit $($result.ExitCode)). $($result.Output)" }
  return $result
}

function Get-FreeLoopbackPort {
  $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
  $listener.Start()
  try { return ([System.Net.IPEndPoint]$listener.LocalEndpoint).Port }
  finally { $listener.Stop() }
}

function Test-LoopbackPortFree {
  param([int]$Port)
  $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $Port)
  try { $listener.Start(); return $true }
  catch { return $false }
  finally { $listener.Stop() }
}

function Wait-HttpReady {
  param([string]$Uri, [int]$TimeoutSeconds = 90)
  $deadline = [DateTime]::UtcNow.AddSeconds($TimeoutSeconds)
  while ([DateTime]::UtcNow -lt $deadline) {
    try {
      $response = Invoke-WebRequest -Uri $Uri -UseBasicParsing -TimeoutSec 3 -ErrorAction Stop
      if ($response.StatusCode -eq 200) { return }
    } catch { Start-Sleep -Milliseconds 500 }
  }
  throw "Readiness check failed for $Uri."
}

function Stop-ProcessTree {
  param($Process)
  if ($Process -and -not $Process.HasExited) {
    $null = Invoke-NativeSafely -File "taskkill.exe" -Arguments @("/PID", [string]$Process.Id, "/T", "/F")
  }
}

function Protect-Text {
  param([string]$Text)
  if ($script:bsUser) { $Text = $Text.Replace($script:bsUser, "[REDACTED]") }
  if ($script:bsKey) { $Text = $Text.Replace($script:bsKey, "[REDACTED]") }
  foreach ($secret in $script:secretsToRedact) { $Text = $Text.Replace($secret, "[REDACTED]") }
  $Text = [regex]::Replace($Text, '(?i)Bearer\s+[A-Za-z0-9._~+/-]+=*', 'Bearer [REDACTED]')
  $Text = [regex]::Replace($Text, '(?i)("(?:access_token|refresh_token|password|access_key)"\s*:\s*")[^"]*(")', '$1[REDACTED]$2')
  return $Text
}

function Get-BrowserStackHeaders {
  if ([string]::IsNullOrWhiteSpace($script:bsUser) -or [string]::IsNullOrWhiteSpace($script:bsKey)) {
    throw "BrowserStack cleanup requires credentials from the process environment."
  }
  $authBytes = [Text.Encoding]::UTF8.GetBytes("$($script:bsUser):$($script:bsKey)")
  return @{ Authorization = "Basic $([Convert]::ToBase64String($authBytes))" }
}

function Stop-BrowserStackInvocationSessions {
  param([string]$BuildName, [string]$EvidenceDirectory)
  $result = [ordered]@{
    attempted = $true
    outcome = "no_invocation_sessions_found"
    session_ids_discovered = @()
    session_ids_closed = @()
    errors = @()
  }
  $candidates = @{}
  try {
    $headers = Get-BrowserStackHeaders
    # A WebDriver session ID is written atomically as soon as Remote returns.
    # It is invocation-owned because its record sits inside this unique report directory.
    if (Test-Path -LiteralPath $EvidenceDirectory) {
      Get-ChildItem -LiteralPath $EvidenceDirectory -Filter "active-session-*.json" -File | ForEach-Object {
        try {
          $record = Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json
          $sessionId = [string]$record.session_id
          if ($sessionId -match '^[A-Za-z0-9_-]{16,128}$' -and [string]$record.build_name -ceq $BuildName) {
            $candidates[$sessionId] = [string]$record.session_name
          }
        } catch { }
      }
    }

    try {
      $builds = Invoke-RestMethod -Uri "https://api.browserstack.com/automate/builds.json?limit=100" -Headers $headers -Method Get -TimeoutSec 20
      $ownedBuilds = @($builds | Where-Object {
        $entry = $_.automation_build
        $entry -and [string]$entry.name -ceq $BuildName -and [string]$entry.hashed_id -match '^[A-Za-z0-9_-]{16,128}$'
      })
      foreach ($buildEntry in $ownedBuilds) {
        $build = $buildEntry.automation_build
        $sessions = Invoke-RestMethod -Uri "https://api.browserstack.com/automate/builds/$($build.hashed_id)/sessions.json?limit=100&status=running" -Headers $headers -Method Get -TimeoutSec 20
        foreach ($sessionEntry in $sessions) {
          $remoteSession = $sessionEntry.automation_session
          if (-not $remoteSession) { continue }
          $sessionName = [string]$remoteSession.name
          $sessionId = [string]$remoteSession.hashed_id
          if ($sessionName.StartsWith("$BuildName-", [StringComparison]::Ordinal) -and $sessionId -match '^[A-Za-z0-9_-]{16,128}$' -and [string]$remoteSession.status -eq "running") {
            $candidates[$sessionId] = $sessionName
          }
        }
      }
    } catch {
      $result.errors += "session_lookup_failed:$($_.Exception.GetType().Name)"
    }

    $result.session_ids_discovered = @($candidates.Keys)
    foreach ($sessionId in @($candidates.Keys)) {
      try {
        $null = Invoke-RestMethod -Uri "https://hub-cloud.browserstack.com/wd/hub/session/$sessionId" -Headers $headers -Method Delete -TimeoutSec 20
        $result.session_ids_closed += $sessionId
      } catch {
        # The server may already have closed the session during pytest teardown.
        $statusCode = 0
        try { $statusCode = [int]$_.Exception.Response.StatusCode } catch { }
        if ($statusCode -eq 404 -or $statusCode -eq 410) { $result.session_ids_closed += $sessionId; continue }
        $result.errors += "session_close_failed:$($_.Exception.GetType().Name)"
      }
    }
    if ($result.session_ids_closed.Count -gt 0) { $result.outcome = "invocation_sessions_closed" }
    elseif ($result.session_ids_discovered.Count -gt 0) { $result.outcome = "sessions_found_but_close_unconfirmed" }
    elseif ($result.errors.Count -gt 0) { $result.outcome = "browserstack_api_cleanup_unavailable" }
  } catch {
    $result.outcome = "browserstack_api_cleanup_unavailable"
    $result.errors += "api_cleanup_failed:$($_.Exception.GetType().Name)"
  }
  return $result
}

function Get-BrowserStackStageEvidence {
  param([string]$EvidenceDirectory)
  $events = @()
  if (-not (Test-Path -LiteralPath $EvidenceDirectory)) { return $events }
  Get-ChildItem -LiteralPath $EvidenceDirectory -Filter "stage-checkpoints-*.jsonl" -File | Sort-Object Name | ForEach-Object {
    foreach ($line in (Get-Content -LiteralPath $_.FullName)) {
      try {
        $event = $line | ConvertFrom-Json
        if ($event.stage -match '^[a-z_]+$') {
          $events += [pscustomobject]@{
            timestamp_utc = [string]$event.timestamp_utc
            stage = [string]$event.stage
            test_name = [string]$event.test_name
            browser = [string]$event.browser
            error_type = [string]$event.error_type
          }
        }
      } catch { }
    }
  }
  return $events
}

function Get-BrowserStackDiscovery {
  if ([string]::IsNullOrWhiteSpace($script:bsUser) -or [string]::IsNullOrWhiteSpace($script:bsKey)) {
    throw "Capability discovery requires BrowserStack credentials in the process environment."
  }
  $authBytes = [Text.Encoding]::UTF8.GetBytes("$($script:bsUser):$($script:bsKey)")
  $headers = @{ Authorization = "Basic $([Convert]::ToBase64String($authBytes))" }
  try {
    $plan = Invoke-RestMethod -Uri "https://api.browserstack.com/automate/plan.json" -Headers $headers -Method Get -TimeoutSec 20
    $browsers = Invoke-RestMethod -Uri "https://api.browserstack.com/automate/browsers.json" -Headers $headers -Method Get -TimeoutSec 30
  } catch {
    Write-RunnerCheckpoint -Name "BROWSERSTACK_CAPABILITY_DISCOVERY_FAILED" -Details "error_type=$($_.Exception.GetType().Name)"
    throw "BrowserStack account discovery failed. No remote test session was started."
  }
  if (-not $plan.parallel_sessions_max_allowed -and $plan.parallel_sessions_max_allowed -ne 0) {
    throw "BrowserStack plan response did not include parallel session allowance."
  }
  return [pscustomobject]@{ Plan = $plan; Browsers = @($browsers) }
}

function Get-ProfileTargets {
  param($Discovery, $Matrix, [string]$Profile, [string[]]$SelectedCustomTargets)
  if ($Profile -eq "CUSTOM") {
    if (-not $SelectedCustomTargets -or $SelectedCustomTargets.Count -eq 0) { throw "CUSTOM profile requires -CustomTargets browser:os:os_version:browser_version[:device]." }
    $selectors = @()
    foreach ($target in $SelectedCustomTargets) {
      $parts = $target.Split(":")
      if ($parts.Count -lt 4) { throw "Invalid custom target. Expected browser:os:os_version:browser_version[:device]." }
      $selectors += [pscustomobject]@{ id = ($target -replace "[^A-Za-z0-9-]", "-"); browser = $parts[0].ToLowerInvariant(); os = $parts[1]; os_version = $parts[2]; browser_version = $parts[3]; device = if ($parts.Count -gt 4) { $parts[4] } else { $null } }
    }
  } elseif ($Profile -eq "FULL") {
    $selectors = @()
    foreach ($part in $Matrix.FULL) { $selectors += @($Matrix.profiles.$part) }
  } else {
    $selectors = @($Matrix.profiles.$Profile)
  }

  $resolved = @()
  foreach ($selector in $selectors) {
    $candidates = @($Discovery.Browsers | Where-Object {
      ([string]$_.browser).ToLowerInvariant() -eq ([string]$selector.browser).ToLowerInvariant() -and
      ([string]$_.os).ToLowerInvariant() -eq ([string]$selector.os).ToLowerInvariant() -and
      (([string]$selector.browser_version -match '^latest(?:-[0-9]+)?$') -or (-not $selector.browser_version) -or ([string]$_.browser_version -eq [string]$selector.browser_version)) -and
      (($selector.os_version -eq "DISCOVER_LATEST") -or ($selector.os_version -eq "DISCOVER") -or ([string]$_.os_version -eq [string]$selector.os_version)) -and
      (($selector.device -eq "DISCOVER") -or (-not $selector.device) -or ([string]$_.device -eq [string]$selector.device)) -and
      (-not $selector.device_contains -or ([string]$_.device -like "*$($selector.device_contains)*"))
    })
    if ($candidates.Count -eq 0) { throw "Requested capability '$($selector.id)' is not present in the live BrowserStack Automate catalog." }
    if ($selector.os_version -eq "DISCOVER_LATEST" -or $selector.os_version -eq "DISCOVER" -or [string]$selector.browser_version -match '^latest(?:-[0-9]+)?$') {
      if ([string]$selector.browser_version -match '^latest(?:-[0-9]+)?$') {
        $stableCandidates = @($candidates | Where-Object {
          ([string]$_.browser_version) -notmatch '(?i)(?:\b(?:alpha|beta|canary|dev|experimental|nightly|preview|unstable)\b|(?:^|[._-])rc(?:[._-]?[0-9]+)?(?:$|[._-]))'
        })
        if ($stableCandidates.Count -eq 0) { throw "No stable browser release is available for selector '$($selector.id)' in the live catalog." }
        $candidates = $stableCandidates
      }
      $candidates = @($candidates | Sort-Object -Property @{ Expression = { try { [version](([string]$_.browser_version) -replace '[^0-9.]', '') } catch { [version]'0.0' } }; Descending = $true })
      $skipVersions = 0
      if ([string]$selector.browser_version -match '^latest-([0-9]+)$') { $skipVersions = [int]$Matches[1] }
      $candidates = @($candidates | Select-Object -Skip $skipVersions -First 1)
      if ($candidates.Count -eq 0) { throw "No supported version was found for selector '$($selector.id)'." }
    }
    if (($selector.device -eq "DISCOVER" -or $selector.device_contains) -and $candidates.Count -gt 1) {
      $candidates = @($candidates | Sort-Object -Property os_version, device | Select-Object -First 1)
    }
    foreach ($cap in $candidates) {
      $resolved += [pscustomobject]@{
        id = [string]$selector.id
        browser = ([string]$cap.browser).ToLowerInvariant()
        os = [string]$cap.os
        os_version = [string]$cap.os_version
        browser_version = if ($cap.browser_version) { [string]$cap.browser_version } else { $null }
        device = if ($cap.device) { [string]$cap.device } else { $null }
        real_mobile = [bool]$cap.real_mobile
      }
    }
  }
  $unique = @($resolved | Group-Object { "$($_.id)|$($_.os)|$($_.os_version)|$($_.browser)|$($_.browser_version)|$($_.device)" } | ForEach-Object { $_.Group[0] })
  return $unique
}

$matrixPath = Join-Path $repoRoot "config\browserstack-matrix.json"
$suitePath = Join-Path $repoRoot "backend\tests\e2e\test_profiles.json"
$matrix = Get-Content -LiteralPath $matrixPath -Raw | ConvertFrom-Json
$suiteConfig = Get-Content -LiteralPath $suitePath -Raw | ConvertFrom-Json
$testNames = @($suiteConfig.profiles.$SuiteProfile)
if ($GreetingDiagnostic) {
  if ($Mode -ne "Local") { throw "-GreetingDiagnostic is local-only and cannot create BrowserStack sessions." }
  $greetingScenario = "test_e2e_greeting_returns_reply_with_zero_citations"
  if ($greetingScenario -notin @($suiteConfig.profiles.SMOKE)) { throw "Greeting diagnostic scenario is missing from the acceptance suite inventory." }
  $testNames = @($greetingScenario)
}

function Get-SeleniumSourceFingerprint {
  $files = New-Object 'System.Collections.Generic.List[string]'
  $includedDirectories = @(
    "backend\app", "backend\alembic", "backend\tests", "backend\scripts",
    "frontend\src", "frontend\e2e", "config", "docs"
  )
  $excludePattern = '[\\/](?:__pycache__|artifacts|e2e-artifacts|node_modules|\.venv|\.pytest_cache|test-results|playwright-report)(?:[\\/]|$)'
  foreach ($relativeDirectory in $includedDirectories) {
    $absoluteDirectory = Join-Path $repoRoot $relativeDirectory
    if (Test-Path -LiteralPath $absoluteDirectory -PathType Container) {
      Get-ChildItem -LiteralPath $absoluteDirectory -Recurse -File | ForEach-Object {
        $relative = $_.FullName.Substring($repoRoot.Length).TrimStart('\', '/').Replace('\', '/')
        if ($relative -notmatch $excludePattern) { $files.Add($relative) }
      }
    }
  }
  $includedFiles = @(
    "backend\requirements.txt", "backend\requirements-e2e.txt", "backend\constraints-test.txt",
    "backend\Dockerfile", "backend\Dockerfile.test", "backend\alembic.ini", "backend\pytest.ini",
    "docker-compose.test.yml", "frontend\package.json", "frontend\package-lock.json",
    "frontend\vite.config.js", "frontend\playwright.config.js", "scripts\run_selenium_isolated.ps1",
    "scripts\run_e2e_isolated.ps1"
  )
  foreach ($relativeFile in $includedFiles) {
    $absoluteFile = Join-Path $repoRoot $relativeFile
    if (Test-Path -LiteralPath $absoluteFile -PathType Leaf) { $files.Add($relativeFile.Replace('\', '/')) }
  }
  $relativeFiles = @($files | Sort-Object -Unique)
  $fingerprints = @()
  $manifestLines = @()
  foreach ($relativePath in $relativeFiles) {
    $hash = (Get-FileHash -LiteralPath (Join-Path $repoRoot $relativePath) -Algorithm SHA256).Hash
    $fingerprints += [pscustomobject]@{ path = $relativePath; sha256 = $hash }
    $manifestLines += "$hash  $relativePath"
  }
  $manifest = ($manifestLines -join "`n") + "`n"
  $sha = [System.Security.Cryptography.SHA256]::Create()
  try {
    $digest = ($sha.ComputeHash([System.Text.Encoding]::UTF8.GetBytes($manifest)) | ForEach-Object { $_.ToString("X2") }) -join ""
  } finally { $sha.Dispose() }
  return [pscustomobject]@{ Digest = $digest; Files = $fingerprints; Count = $relativeFiles.Count }
}

function Test-LocalNinePassEvidence {
  param([string]$EvidencePath, [string[]]$RequiredTests)
  if ([string]::IsNullOrWhiteSpace($EvidencePath)) { throw "BrowserStack sessions require -LocalPassEvidence pointing to a successful local nine-scenario report." }
  $resolvedEvidence = (Resolve-Path -LiteralPath $EvidencePath -ErrorAction Stop).Path
  $allowedRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot "verify-artifacts\selenium")).TrimEnd('\') + '\'
  if (-not $resolvedEvidence.StartsWith($allowedRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw "Local pass evidence must be inside verify-artifacts\selenium. No BrowserStack session was started."
  }
  $report = Get-Content -LiteralPath $resolvedEvidence -Raw | ConvertFrom-Json
  if ($report.mode -ne "Local" -or [int]$report.test_count -ne $RequiredTests.Count -or [int]$report.selenium_exit_code -ne 0 -or [int]$report.runner_exit_code -ne 0 -or [int]$report.cleanup_exit_code -ne 0) {
    throw "Local pass evidence does not describe a clean, successful nine-scenario local run. No BrowserStack session was started."
  }
  foreach ($testName in $RequiredTests) {
    if ($testName -notin @($report.test_ids)) { throw "Local pass evidence omits a required Selenium scenario. No BrowserStack session was started." }
  }
  $junitPath = Join-Path (Split-Path -Parent $resolvedEvidence) ([string]$report.junit_report)
  if (-not (Test-Path -LiteralPath $junitPath -PathType Leaf)) { throw "Local pass evidence has no adjacent JUnit report. No BrowserStack session was started." }
  [xml]$junit = Get-Content -LiteralPath $junitPath -Raw
  $cases = @($junit.SelectNodes("//testcase"))
  if ($cases.Count -lt $RequiredTests.Count -or @($cases | Where-Object { $_.failure -or $_.error -or $_.skipped }).Count -ne 0) {
    throw "Local JUnit evidence is not a complete all-pass nine-scenario result. No BrowserStack session was started."
  }
  $currentFingerprint = Get-SeleniumSourceFingerprint
  if ([string]::IsNullOrWhiteSpace([string]$report.source_fingerprint_sha256) -or $report.source_fingerprint_sha256 -ne $currentFingerprint.Digest) {
    throw "Local pass evidence does not match the complete current application, migration, configuration, dependency, fixture, and test inventory. No BrowserStack session was started."
  }
  return [pscustomobject]@{ Project = [string]$report.project_name; TestCases = $cases.Count }
}

$discovery = $null
$targetPlan = @()
$planSummary = $null
$unsupportedTargets = @()
if ($Mode -eq "BrowserStack") {
  if ([string]::IsNullOrWhiteSpace($script:bsUser) -or [string]::IsNullOrWhiteSpace($script:bsKey)) {
    throw "BrowserStack mode requires BROWSERSTACK_USERNAME and BROWSERSTACK_ACCESS_KEY in the process environment."
  }
  Write-RunnerCheckpoint -Name "BROWSERSTACK_CREDENTIALS_VALIDATED" -Details "source=process_environment"
  Write-RunnerCheckpoint -Name "BROWSERSTACK_CAPABILITY_DISCOVERY_STARTED"
  $discovery = Get-BrowserStackDiscovery
  Write-RunnerCheckpoint -Name "BROWSERSTACK_CAPABILITIES_DISCOVERED" -Details "count=$(@($discovery.Browsers).Count) parallel_limit=$($discovery.Plan.parallel_sessions_max_allowed) running=$($discovery.Plan.parallel_sessions_running) queued=$($discovery.Plan.queued_sessions)"
  if ($DiscoverCapabilities) {
    $targetPlan = @($discovery.Browsers | ForEach-Object { [pscustomobject]@{ os = $_.os; os_version = $_.os_version; browser = $_.browser; browser_version = $_.browser_version; device = $_.device; real_mobile = $_.real_mobile } })
  } elseif ($BrowserStackSmoke) {
    $chromeSmokeMatrix = [pscustomobject]@{ profiles = @{ SMOKE = @($matrix.profiles.SMOKE | Where-Object { $_.id -eq "win11-chrome" }) }; FULL = @() }
    $targetPlan = @(Get-ProfileTargets -Discovery $discovery -Matrix $chromeSmokeMatrix -Profile "SMOKE" -SelectedCustomTargets @())
  } else {
    $targetPlan = @(Get-ProfileTargets -Discovery $discovery -Matrix $matrix -Profile $MatrixProfile -SelectedCustomTargets $CustomTargets)
  }
  if ($BrowserStackSmoke -and -not $DiscoverCapabilities) {
    $testNames = @("test_e2e_greeting_returns_reply_with_zero_citations")
  }
  if (-not $targetPlan -or $targetPlan.Count -eq 0) { throw "The requested matrix resolved to zero supported capabilities." }
  $resolvedTargetSummary = (@($targetPlan | ForEach-Object { "$($_.id):$($_.browser):$($_.browser_version)" }) -join ",")
  Write-RunnerCheckpoint -Name "BROWSERSTACK_CAPABILITIES_RESOLVED" -Details "targets=$resolvedTargetSummary"
  $mobileEntitled = ([string]$discovery.Plan.automate_plan -match "(?i)mobile")
  $unsupportedTargets = @($targetPlan | Where-Object {
    if ($_.real_mobile) { -not $mobileEntitled } else { $_.browser -notin @("chrome", "edge", "firefox", "safari") }
  })
  if ($unsupportedTargets.Count -gt 0 -and -not ($DryRun -or $DiscoverCapabilities)) {
    throw "The live browser catalog or account plan does not confirm every requested capability (including mobile entitlement). No session was started. Use -DiscoverCapabilities and -DryRun, then select only confirmed capabilities."
  }
  $requestedSessions = if ($DiscoverCapabilities) { 0 } else { [Math]::Min($targetPlan.Count, $Workers) }
  $maxAllowed = [int]$discovery.Plan.parallel_sessions_max_allowed
  $running = [int]$discovery.Plan.parallel_sessions_running
  $queued = [int]$discovery.Plan.queued_sessions
  $available = [Math]::Max(0, $maxAllowed - $running - $queued)
  $estimatedMinutes = if ($DiscoverCapabilities) { 0 } else { $targetPlan.Count * $EstimatedMinutesPerSession }
  $planSummary = [ordered]@{
    automate_plan = [string]$discovery.Plan.automate_plan
    parallel_sessions_max_allowed = $maxAllowed
    parallel_sessions_running = $running
    queued_sessions = $queued
    currently_available_without_queue = $available
    requested_parallel_workers = $Workers
    requested_max_sessions = $MaxSessions
    estimated_session_count = if ($DiscoverCapabilities) { 0 } else { $targetPlan.Count }
    estimated_automation_minutes = $estimatedMinutes
    discovered_capability_count = if ($DiscoverCapabilities) { $targetPlan.Count } else { $null }
    automation_minutes_remaining = $null
    founder_confirmation_required = (-not $DiscoverCapabilities -and $Mode -eq "BrowserStack" -and $targetPlan.Count -gt 1)
  }
  if ($requestedSessions -gt $available) { throw "Requested parallel BrowserStack sessions ($requestedSessions) exceed the currently unqueued allowance ($available)." }
  if (-not $DiscoverCapabilities -and $targetPlan.Count -gt $MaxSessions) { throw "Resolved matrix requires $($targetPlan.Count) sessions, over -MaxSessions $MaxSessions. No session was started." }
  if (-not $DiscoverCapabilities -and $estimatedMinutes -gt $MaxAutomationMinutes) { throw "Estimated automation time ${estimatedMinutes}m exceeds -MaxAutomationMinutes $MaxAutomationMinutes. No session was started." }
  if (-not $DiscoverCapabilities -and -not $DryRun -and $targetPlan.Count -gt 1 -and -not $FounderApprovedUsage) { throw "BrowserStack does not expose remaining automation minutes through the plan response. Review -DryRun output, then rerun with -FounderApprovedUsage to confirm the multi-session usage. No session was started." }
} else {
  $targetPlan = @($LocalBrowsers | Select-Object -Unique | ForEach-Object { [pscustomobject]@{ id = "local-$_"; browser = $_; os = "Local"; os_version = "installed"; browser_version = $null; device = $null; real_mobile = $false } })
  if ($targetPlan.Count -gt $MaxSessions) { throw "Selected local matrix requires $($targetPlan.Count) sessions, over -MaxSessions $MaxSessions." }
  $localEstimate = $targetPlan.Count * $EstimatedMinutesPerSession
  if ($localEstimate -gt $MaxAutomationMinutes) { throw "Estimated local automation time ${localEstimate}m exceeds -MaxAutomationMinutes $MaxAutomationMinutes." }
  $planSummary = [ordered]@{ requested_parallel_workers = [Math]::Min($targetPlan.Count, $Workers); requested_max_sessions = $MaxSessions; estimated_session_count = $targetPlan.Count; estimated_automation_minutes = $localEstimate; automation_minutes_remaining = $null; founder_confirmation_required = $false }
}

$preflight = [ordered]@{
  mode = $Mode
  matrix_profile = $MatrixProfile
  suite_profile = $SuiteProfile
  test_count = $testNames.Count
  test_ids = $testNames
  targets = $targetPlan
  usage = $planSummary
  supported_matrix_source = if ($Mode -eq "BrowserStack") { "Live Automate browsers.json, filtered by profile selectors; the catalog is global and actual account entitlement is confirmed by session creation." } else { "Founder-installed local browsers selected by -LocalBrowsers; installation and driver availability are checked by Selenium at session creation." }
  unsupported_targets = $unsupportedTargets
  unimplemented_inventory = $suiteConfig.unimplemented_inventory
}
if ($DiscoverCapabilities) {
  if ($Mode -ne "BrowserStack") { throw "-DiscoverCapabilities requires -Mode BrowserStack." }
  $capabilityReport = Join-Path $repoRoot ("verify-artifacts\selenium\discovery-" + (Get-Date -Format "yyyyMMddHHmmss") + ".json")
  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $capabilityReport) | Out-Null
  $preflight | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $capabilityReport -Encoding UTF8
  Write-Host "CAPABILITY_REPORT=$capabilityReport"
  Write-Host ($preflight | ConvertTo-Json -Depth 8)
  exit 0
}
if ($DryRun) {
  Write-Host "DRY_RUN=true NO_DOCKER_OR_BROWSERSTACK_SESSION_STARTED"
  Write-Host ($preflight | ConvertTo-Json -Depth 8)
  exit 0
}
if ($testNames.Count -eq 0) { throw "Suite profile '$SuiteProfile' has no implemented Selenium tests; refusing to report a zero-test pass." }
if ($Mode -eq "BrowserStack") {
  $localPass = Test-LocalNinePassEvidence -EvidencePath $LocalPassEvidence -RequiredTests @($suiteConfig.profiles.SMOKE)
  Write-Host "LOCAL_NINE_SCENARIO_PASS_EVIDENCE=$($localPass.Project) cases=$($localPass.TestCases)"
}
# Refuse all Compose resource collisions before creating report files or Docker resources.
$containerCheck = Invoke-NativeSafely -File "docker" -Arguments @("ps", "-a", "--format", "{{.Names}}")
if ($containerCheck.ExitCode -ne 0) { throw "Could not inspect Docker containers; refusing to proceed." }
$existingContainers = @($containerCheck.Output -split "`r?`n" | Where-Object { $_ -like "${ProjectName}*" })
$networkCheck = Invoke-NativeSafely -File "docker" -Arguments @("network", "ls", "--format", "{{.Name}}")
if ($networkCheck.ExitCode -ne 0) { throw "Could not inspect Docker networks; refusing to proceed." }
$existingNetworks = @($networkCheck.Output -split "`r?`n" | Where-Object { $_ -like "${ProjectName}*" })
$volumeCheck = Invoke-NativeSafely -File "docker" -Arguments @("volume", "ls", "--format", "{{.Name}}")
if ($volumeCheck.ExitCode -ne 0) { throw "Could not inspect Docker volumes; refusing to proceed." }
$existingVolumes = @($volumeCheck.Output -split "`r?`n" | Where-Object { $_ -like "${ProjectName}*" })
if ($existingContainers.Count -or $existingNetworks.Count -or $existingVolumes.Count) {
  throw "Docker resource collision for '$ProjectName' (containers=$($existingContainers.Count), networks=$($existingNetworks.Count), volumes=$($existingVolumes.Count)); no resources were changed."
}

$python = Join-Path $repoRoot "backend\.venv\Scripts\python.exe"
if (-not (Test-Path $python -PathType Leaf)) { throw "Compatible Selenium Python environment not found at backend\.venv\Scripts\python.exe. Install backend\requirements-e2e.txt into that environment first." }
$pythonResult = Invoke-NativeSafely -File $python -Arguments @("-c", "import sys, fastapi, pytest, selenium, sqlalchemy, asyncpg, uvicorn, xdist; print(sys.version_info[:2])") -WorkingDirectory $backendDir
if ($pythonResult.ExitCode -ne 0) { throw "backend\.venv Python is missing a required backend or Selenium dependency." }
$versionMatch = [regex]::Match($pythonResult.Output, "\((\d+),\s*(\d+)\)")
if (-not $versionMatch.Success -or [int]$versionMatch.Groups[1].Value -lt 3 -or ([int]$versionMatch.Groups[1].Value -eq 3 -and [int]$versionMatch.Groups[2].Value -lt 10)) {
  throw "backend\.venv Python must be version 3.10 or newer and compatible with the application dependencies."
}
$alembicHeadsResult = Invoke-NativeSafely -File $python -Arguments @("-m", "alembic", "-c", $alembicConfig, "heads") -TimeoutSeconds 30 -WorkingDirectory $backendDir
if ($alembicHeadsResult.ExitCode -ne 0) { throw "Backend Alembic configuration could not load from backend working directory (exit $($alembicHeadsResult.ExitCode)). $($alembicHeadsResult.Output)" }
$headMatches = [regex]::Matches($alembicHeadsResult.Output, '(?m)^([A-Za-z0-9_-]+)\s+\(head\)\s*$')
if ($headMatches.Count -ne 1) { throw "Expected one Alembic migration head from '$alembicConfig'; found $($headMatches.Count). No infrastructure was provisioned." }
$expectedMigrationHead = $headMatches[0].Groups[1].Value
Write-Host "ALEMBIC_CONFIG_VALIDATED=$alembicConfig"
Write-Host "ALEMBIC_MIGRATIONS_VALIDATED=$alembicDirectory"
Write-Host "ALEMBIC_HEAD_EXPECTED=$expectedMigrationHead"
Write-RunnerCheckpoint -Name "ALEMBIC_HEAD_DISCOVERED" -Details "head=$expectedMigrationHead"

if ($Mode -ne "BrowserStack") { $script:bsUser = $null; $script:bsKey = $null }

$apiPort = Get-FreeLoopbackPort
if ($Mode -eq "BrowserStack") {
  # Prefer BrowserStack Safari-whitelisted local HTTP ports (3000-3012) instead of ephemeral high ports.
  $frontendPort = $null
  foreach ($candidatePort in 3000..3012) {
    if ($candidatePort -ne $apiPort -and (Test-LoopbackPortFree -Port $candidatePort)) {
      $frontendPort = $candidatePort
      break
    }
  }
  if ($null -eq $frontendPort) {
    do { $frontendPort = Get-FreeLoopbackPort } while ($frontendPort -eq $apiPort)
  }
} else {
  do { $frontendPort = Get-FreeLoopbackPort } while ($frontendPort -eq $apiPort)
}
do { $dbPort = Get-FreeLoopbackPort } while ($dbPort -eq $apiPort -or $dbPort -eq $frontendPort)
foreach ($port in @($apiPort, $frontendPort, $dbPort)) {
  if (-not (Test-LoopbackPortFree -Port $port)) { throw "Selected loopback port $port is already in use; no Docker resource was started." }
}

$outputPath = [IO.Path]::GetFullPath((Join-Path $repoRoot $OutputDir))
$projectOutput = Join-Path $outputPath $ProjectName
if (Test-Path $projectOutput) { throw "Report directory already exists: $projectOutput. Choose another ProjectName or OutputDir." }
New-Item -ItemType Directory -Force -Path $outputPath | Out-Null
New-Item -ItemType Directory -Path $projectOutput | Out-Null
$startedAt = [DateTime]::UtcNow
$timer = [Diagnostics.Stopwatch]::StartNew()
$ownedCompose = $false
$apiProc = $null
$frontendProc = $null
$composeOverride = Join-Path $env:TEMP "$ProjectName.compose.override.yml"
$sanitizedTestLog = Join-Path $projectOutput "pytest.log"
$junitPath = Join-Path $projectOutput "junit.xml"
$seleniumArtifactsDir = Join-Path $projectOutput "selenium-artifacts"
$testExit = $null
$runExit = 1
$testDuration = 0.0
$cleanupExit = 0
$cleanupError = $null
$primaryError = $null
$testSelection = "tests/e2e/test_smoke_e2e.py"
$composeFile = Join-Path $repoRoot "docker-compose.test.yml"
$composeArgs = @("compose", "-p", $ProjectName, "-f", $composeFile, "-f", $composeOverride)
$browserstackBuildName = if ($Mode -eq "BrowserStack") { $ProjectName } else { $null }
$browserstackLocalIdentifier = "trulin-$ProjectName"
$browserstackRemoteCleanup = [ordered]@{ attempted = $false; outcome = "not_needed"; session_ids_discovered = @(); session_ids_closed = @(); errors = @() }
$environmentNames = @("TRULIN_DISPOSABLE_DB", "APP_ENV", "LLM_PROVIDER", "DATABASE_URL", "POSTGRES_SERVER", "POSTGRES_PORT", "POSTGRES_DB", "POSTGRES_USER", "POSTGRES_PASSWORD", "JWT_SECRET_KEY", "SECRET_KEY", "MCP_PERMIT_KEYS", "MCP_PERMIT_ACTIVE_KID", "TRULIN_E2E_API_URL", "TRULIN_E2E_FRONTEND_URL", "TRULIN_E2E_ARTIFACTS_DIR", "VITE_API_BASE_URL", "TRULIN_ALLOW_BS_LOCAL", "PYTHONPATH", "BROWSERSTACK_USERNAME", "BROWSERSTACK_ACCESS_KEY", "BROWSERSTACK_TARGETS", "BROWSERSTACK_TARGET_CONFIG_JSON", "BROWSERSTACK_BUILD", "BROWSERSTACK_SESSION_PREFIX", "BROWSERSTACK_LOCAL", "BROWSERSTACK_LOCAL_ONLY", "BROWSERSTACK_LOCAL_IDENTIFIER", "TRULIN_BROWSERSTACK_LOCAL_IDENTIFIER", "BROWSERSTACK_LOCAL_LOG_PATH", "SELENIUM_REMOTE_URL", "BROWSERSTACK_EVIDENCE_DIR", "E2E_BROWSERS", "DOCKER_CLIENT_TIMEOUT", "COMPOSE_HTTP_TIMEOUT")
$savedEnvironment = @{}
foreach ($name in $environmentNames) { $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, "Process") }

try {
  $env:TRULIN_DISPOSABLE_DB = $DisposableDb
  $env:APP_ENV = "test"
  $env:LLM_PROVIDER = "mock"
  $env:DATABASE_URL = "postgresql+asyncpg://trulin_test:local-only-test-password@127.0.0.1:${dbPort}/${DisposableDb}"
  $env:POSTGRES_SERVER = "127.0.0.1"
  $env:POSTGRES_PORT = "$dbPort"
  $env:POSTGRES_DB = $DisposableDb
  $env:POSTGRES_USER = "trulin_test"
  $env:POSTGRES_PASSWORD = "local-only-test-password"
  $env:JWT_SECRET_KEY = "trulin-local-test-jwt-secret-not-for-production-0001"
  $env:SECRET_KEY = "trulin-local-test-app-secret-not-for-production-0001"
  $env:MCP_PERMIT_KEYS = '{"test":"trulin-local-test-permit-key-not-for-production-0001"}'
  $env:MCP_PERMIT_ACTIVE_KID = "test"
  $env:PYTHONPATH = Join-Path $repoRoot "backend"
  $env:TRULIN_E2E_API_URL = "http://127.0.0.1:${apiPort}"
  $env:TRULIN_E2E_FRONTEND_URL = "http://127.0.0.1:${frontendPort}"
  $env:TRULIN_E2E_ARTIFACTS_DIR = $seleniumArtifactsDir
  $env:VITE_API_BASE_URL = $env:TRULIN_E2E_API_URL
  $env:DOCKER_CLIENT_TIMEOUT = "60"
  $env:COMPOSE_HTTP_TIMEOUT = "60"
  $env:E2E_BROWSERS = (@($targetPlan | ForEach-Object { $_.browser }) -join ",")
  $env:SELENIUM_REMOTE_URL = $null

  if ($Mode -eq "Local") {
    $env:TRULIN_ALLOW_BS_LOCAL = $null
    $env:BROWSERSTACK_USERNAME = $null
    $env:BROWSERSTACK_ACCESS_KEY = $null
    $env:BROWSERSTACK_TARGETS = $null
    $env:BROWSERSTACK_TARGET_CONFIG_JSON = $null
    $env:BROWSERSTACK_LOCAL = "false"
    $env:BROWSERSTACK_LOCAL_IDENTIFIER = $null
    $env:BROWSERSTACK_LOCAL_ONLY = $null
    $env:E2E_BROWSERS = (@($targetPlan | ForEach-Object { $_.browser }) -join ",")
    $env:BROWSERSTACK_EVIDENCE_DIR = $null
    $env:BROWSERSTACK_BUILD = $null
    $env:BROWSERSTACK_SESSION_PREFIX = $null
    $env:TRULIN_BROWSERSTACK_LOCAL_IDENTIFIER = $null
    $env:BROWSERSTACK_LOCAL_LOG_PATH = $null
  } else {
    $env:TRULIN_ALLOW_BS_LOCAL = "1"
    $env:TRULIN_E2E_FRONTEND_URL = "http://localhost:${frontendPort}"
    $env:BROWSERSTACK_TARGETS = $null
    $env:BROWSERSTACK_TARGET_CONFIG_JSON = ConvertTo-Json -InputObject ([object[]]$targetPlan) -Compress -Depth 5
    $env:E2E_BROWSERS = (@($targetPlan | ForEach-Object { $_.id }) -join ",")
    $env:BROWSERSTACK_LOCAL = "true"
    $env:BROWSERSTACK_LOCAL_IDENTIFIER = $null
    $env:BROWSERSTACK_LOCAL_ONLY = "localhost,${frontendPort},0,bs-local.com,${frontendPort},0"
    $env:BROWSERSTACK_EVIDENCE_DIR = Join-Path $projectOutput "browserstack"
    $env:BROWSERSTACK_BUILD = $browserstackBuildName
    $env:BROWSERSTACK_SESSION_PREFIX = $ProjectName
    $env:TRULIN_BROWSERSTACK_LOCAL_IDENTIFIER = $browserstackLocalIdentifier
    # BrowserStack Local logs are directed to the OS null device; stage and
    # timeout records remain available without persisting binary log contents.
    $env:BROWSERSTACK_LOCAL_LOG_PATH = "NUL"
  }

  @"
services:
  postgres:
    ports:
      - "127.0.0.1:${dbPort}:5432"
networks:
  testnet:
    internal: false
"@ | Set-Content -LiteralPath $composeOverride -Encoding Ascii

  # Compose config may contain resolved environment values. Keep its output
  # in memory and send it directly to the credential-free validator over stdin.
  $effectiveCompose = Invoke-NativeSafely -File "docker" -Arguments ($composeArgs + @("config", "--format", "json")) -TimeoutSeconds 30
  if ($effectiveCompose.ExitCode -ne 0) { throw "Could not resolve effective Selenium Compose configuration (exit $($effectiveCompose.ExitCode)); no database was started." }
  $composeCheck = Invoke-NativeSafely -File $python -Arguments @(
    "scripts\selenium_runtime_checks.py", "validate-stdin", "--kind", "compose-config", "--expected-port", [string]$dbPort
  ) -TimeoutSeconds 20 -WorkingDirectory $backendDir -StandardInputText $effectiveCompose.Stdout
  Write-SanitizedPortDiagnostics -Output $composeCheck.Stdout
  if ($composeCheck.ExitCode -ne 0) { throw "Effective Selenium Compose configuration validation failed (exit $($composeCheck.ExitCode)). $($composeCheck.Output)" }
  Record-ChildCheckpoints -Output $composeCheck.Output

  Write-Host "==> Starting isolated disposable PostgreSQL on loopback port $dbPort (project=$ProjectName, database=$DisposableDb)"
  # The project was collision-checked above, so cleanup is safe even if `up`
  # creates some resources and then exits with an error.
  $ownedCompose = $true
  $null = Invoke-CheckedNative -File "docker" -Arguments ($composeArgs + @("up", "-d", "--wait", "--wait-timeout", "120", "postgres")) -Failure "Disposable PostgreSQL startup failed" -TimeoutSeconds 150
  Write-RunnerCheckpoint -Name "POSTGRES_STARTED" -Details "project=$ProjectName"

  $identityArgs = $composeArgs + @("exec", "-T", "postgres", "psql", "-U", "trulin_test", "-d", $DisposableDb, "-Atqc", "select current_database()")
  $identityResult = Invoke-NativeSafely -File "docker" -Arguments $identityArgs
  $actualDb = $identityResult.Output.Trim()
  if ($identityResult.ExitCode -ne 0 -or $actualDb -ne $DisposableDb) { throw "Disposable PostgreSQL identity validation failed; expected '$DisposableDb'." }
  Write-Host "DATABASE_IDENTITY=$DisposableDb (verified inside invocation-owned PostgreSQL container)"
  Write-RunnerCheckpoint -Name "DATABASE_IDENTITY_VERIFIED" -Details "database=$DisposableDb"

  $postgresContainer = Invoke-NativeSafely -File "docker" -Arguments ($composeArgs + @("ps", "-q", "postgres")) -TimeoutSeconds 20
  $containerId = $postgresContainer.Output.Trim()
  if ($postgresContainer.ExitCode -ne 0 -or $containerId -notmatch '^[0-9a-f]{12,64}$') { throw "Could not resolve the invocation-owned PostgreSQL container ID for binding inspection." }
  $inspectBindings = Invoke-NativeSafely -File "docker" -Arguments @("inspect", "--format", '{{json .NetworkSettings.Ports}}', $containerId) -TimeoutSeconds 20
  if ($inspectBindings.ExitCode -ne 0) { throw "Could not inspect structured PostgreSQL host bindings (exit $($inspectBindings.ExitCode))." }
  $mappingCheck = Invoke-NativeSafely -File $python -Arguments @(
    "scripts\selenium_runtime_checks.py", "validate-stdin", "--kind", "inspect-bindings", "--expected-port", [string]$dbPort
  ) -TimeoutSeconds 20 -WorkingDirectory $backendDir -StandardInputText $inspectBindings.Stdout
  Write-SanitizedPortDiagnostics -Output $mappingCheck.Stdout
  if ($mappingCheck.ExitCode -ne 0) { throw "PostgreSQL Docker binding validation failed (exit $($mappingCheck.ExitCode)). $($mappingCheck.Output)" }
  Record-ChildCheckpoints -Output $mappingCheck.Output

  $dbCheck = Invoke-CheckedNative -File $python -Arguments @(
    "scripts\selenium_runtime_checks.py", "verify-database", "--host", "127.0.0.1", "--port", [string]$dbPort, "--database", $DisposableDb
  ) -Failure "Host-side disposable PostgreSQL verification failed" -TimeoutSeconds 60 -WorkingDirectory $backendDir
  Record-ChildCheckpoints -Output $dbCheck.Output

  Write-RunnerCheckpoint -Name "MIGRATIONS_STARTED" -Details "head=$expectedMigrationHead"
  $null = Invoke-CheckedNative -File $python -Arguments @("-m", "alembic", "-c", $alembicConfig, "upgrade", "head") -Failure "Disposable database migration failed" -TimeoutSeconds 180 -WorkingDirectory $backendDir
  Write-RunnerCheckpoint -Name "MIGRATIONS_COMPLETE" -Details "exit=0"
  $currentResult = Invoke-NativeSafely -File $python -Arguments @("-m", "alembic", "-c", $alembicConfig, "current") -TimeoutSeconds 30 -WorkingDirectory $backendDir
  $headPattern = '(?m)^\s*' + [regex]::Escape($expectedMigrationHead) + '(?:\s+\(head\))?\s*$'
  if ($currentResult.ExitCode -ne 0 -or $currentResult.Output -notmatch $headPattern) {
    throw "Alembic current revision did not match expected head '$expectedMigrationHead'. Exit $($currentResult.ExitCode). $($currentResult.Output)"
  }
  Write-Host "ALEMBIC_CURRENT_VERIFIED=$expectedMigrationHead"
  Write-RunnerCheckpoint -Name "MIGRATION_HEAD_VERIFIED" -Details "head=$expectedMigrationHead"

  $apiLog = Join-Path $projectOutput "backend.log"
  $frontendLog = Join-Path $projectOutput "frontend.log"
  $apiErrorLog = Join-Path $projectOutput "backend.stderr.log"
  $frontendErrorLog = Join-Path $projectOutput "frontend.stderr.log"
  $apiProc = Start-Process -FilePath $python -ArgumentList @("-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "$apiPort") -WorkingDirectory (Join-Path $repoRoot "backend") -RedirectStandardOutput $apiLog -RedirectStandardError $apiErrorLog -PassThru -WindowStyle Hidden
  Wait-HttpReady -Uri "http://127.0.0.1:${apiPort}/ready" -TimeoutSeconds 120
  $readyResponse = Invoke-RestMethod -Uri "http://127.0.0.1:${apiPort}/ready" -TimeoutSec 5
  if ($readyResponse.status -ne "ready" -or -not $readyResponse.database -or $readyResponse.app_env -ne "test") { throw "Backend readiness response did not confirm APP_ENV=test and database connectivity." }
  Write-Host "BACKEND_READY=200 DATABASE=True APP_ENV=test LLM_PROVIDER=mock"
  Write-RunnerCheckpoint -Name "BACKEND_READY" -Details "port=$apiPort"

  $frontendProc = Start-Process -FilePath "cmd.exe" -ArgumentList @("/c", "npm run dev -- --host 127.0.0.1 --port $frontendPort --strictPort") -WorkingDirectory (Join-Path $repoRoot "frontend") -RedirectStandardOutput $frontendLog -RedirectStandardError $frontendErrorLog -PassThru -WindowStyle Hidden
  Wait-HttpReady -Uri "http://127.0.0.1:${frontendPort}/" -TimeoutSeconds 120
  $proxyHealth = Invoke-RestMethod -Uri "http://127.0.0.1:${frontendPort}/v1/health" -TimeoutSec 10
  if ($proxyHealth.status -ne "healthy" -or -not $proxyHealth.database) { throw "Frontend /v1 proxy did not reach the isolated backend health endpoint." }
  Write-Host "FRONTEND_READY=200 BIND=127.0.0.1:$frontendPort"
  Write-RunnerCheckpoint -Name "FRONTEND_READY" -Details "port=$frontendPort api_proxy=healthy"

  if ($testNames.Count -lt 9) { $testSelection += " [" + ($testNames -join ", ") + "]" }
  $browserSelector = if ($Mode -eq "BrowserStack") { (@($targetPlan | ForEach-Object { $_.id }) -join ",") } else { (@($targetPlan | ForEach-Object { $_.browser }) -join ",") }
  $pytestArgs = @("-u", "-m", "pytest", "tests/e2e/test_smoke_e2e.py", "-m", "e2e", "-vv", "-ra", "--tb=short", "-s", "--junitxml=$junitPath", "--browser", $browserSelector)
  $selectionExpression = ($testNames -join " or ")
  if ($selectionExpression) { $pytestArgs += @("-k", $selectionExpression) }
  if ($Workers -gt 1) { $pytestArgs += @("-n", [string]$Workers, "--dist=loadgroup") }
  $testTimer = [Diagnostics.Stopwatch]::StartNew()
  Write-Host "==> Running $(if ($Mode -eq 'BrowserStack') { 'BrowserStack' } else { 'local' }) Selenium selection: $testSelection"
  $pytestResult = Invoke-NativeSafely -File $python -Arguments $pytestArgs -TimeoutSeconds ($MaxAutomationMinutes * 60) -WorkingDirectory $backendDir -LiveOutputPath $sanitizedTestLog -StreamOutput
  Record-ChildCheckpoints -Output $pytestResult.Output
  $testExit = $pytestResult.ExitCode
  if ($Mode -eq "BrowserStack" -and $pytestResult.Output -match '(?i)BROWSERSTACK_LOCAL_STOP_FAILED|BrowserStack Local cleanup failed') {
    $cleanupError = "BrowserStack Local tunnel cleanup reported a failure."
  }
  $testTimer.Stop()
  $testDuration = [Math]::Round($testTimer.Elapsed.TotalSeconds, 3)
  $logText = if (Test-Path $sanitizedTestLog) { Get-Content -LiteralPath $sanitizedTestLog -Raw } else { "" }
  Protect-Text -Text $logText | Set-Content -LiteralPath $sanitizedTestLog -Encoding UTF8
  if (Test-Path $junitPath) {
    $junitText = Get-Content -LiteralPath $junitPath -Raw
    Protect-Text -Text $junitText | Set-Content -LiteralPath $junitPath -Encoding UTF8
  }
  Write-Host "SELENIUM_EXIT=$testExit"
  Write-Host "SELENIUM_DURATION_SECONDS=$testDuration"
  Write-RunnerCheckpoint -Name "SELENIUM_COMPLETE" -Details "exit_code=$testExit duration_seconds=$testDuration"
  Get-Content -LiteralPath $sanitizedTestLog | Select-Object -Last 15
  $runExit = $testExit
} catch {
  $runExit = 1
  $primaryError = Protect-Text -Text $_.Exception.Message
  Write-Host "RUN_ERROR=$primaryError"
} finally {
  $savedCleanupPreference = $ErrorActionPreference
  $ErrorActionPreference = "Continue"
  try {
  $timer.Stop()
  if ($Mode -eq "BrowserStack") {
    $evidenceDir = Join-Path $projectOutput "browserstack"
    if ($testExit -ne 0 -and (Test-Path -LiteralPath $evidenceDir)) {
      $browserstackRemoteCleanup = Stop-BrowserStackInvocationSessions -BuildName $browserstackBuildName -EvidenceDirectory $evidenceDir
      Write-RunnerCheckpoint -Name "BROWSERSTACK_REMOTE_SESSION_CLEANUP" -Details "outcome=$($browserstackRemoteCleanup.outcome) discovered=$($browserstackRemoteCleanup.session_ids_discovered.Count) closed=$($browserstackRemoteCleanup.session_ids_closed.Count)"
      if ($browserstackRemoteCleanup.outcome -in @("browserstack_api_cleanup_unavailable", "sessions_found_but_close_unconfirmed")) {
        $cleanupError = "BrowserStack invocation-owned remote session cleanup could not be confirmed ($($browserstackRemoteCleanup.outcome))."
      }
    }
    $tunnelStoppedInPytest = (Test-Path -LiteralPath $sanitizedTestLog) -and (Select-String -LiteralPath $sanitizedTestLog -Pattern '(?i)BROWSERSTACK_LOCAL_STOPPED|stage=local_tunnel_stop_completed' -Quiet)
    if (-not $tunnelStoppedInPytest) {
      Write-RunnerCheckpoint -Name "BROWSERSTACK_LOCAL_STOP_REQUESTED" -Details "identifier=$browserstackLocalIdentifier"
      $localStop = Invoke-NativeSafely -File $python -Arguments @("-u", "-m", "tests.e2e.browserstack_local_process", "stop") -TimeoutSeconds 20 -WorkingDirectory $backendDir
      if ($localStop.ExitCode -eq 0) {
        Write-RunnerCheckpoint -Name "BROWSERSTACK_LOCAL_STOP_CONFIRMED"
        if ($cleanupError -eq "BrowserStack Local tunnel cleanup reported a failure.") { $cleanupError = $null }
      } else {
        $cleanupError = "BrowserStack Local stop helper did not confirm tunnel cleanup (exit $($localStop.ExitCode))."
        if ($cleanupExit -eq 0) { $cleanupExit = if ($localStop.ExitCode -ne 0) { $localStop.ExitCode } else { 1 } }
      }
    }
  }
  Stop-ProcessTree -Process $frontendProc
  Stop-ProcessTree -Process $apiProc
  if (($frontendProc -and -not $frontendProc.HasExited) -or ($apiProc -and -not $apiProc.HasExited)) {
    $cleanupError = "An invocation-owned application process remained active after cleanup was requested."
  }
  if ($ownedCompose -and -not $KeepStack) {
    Write-Host "==> Removing only invocation-owned Compose project '$ProjectName'"
    $cleanupArgs = $composeArgs + @("down", "-v", "--remove-orphans")
    try {
      $cleanupResult = Invoke-NativeSafely -File "docker" -Arguments $cleanupArgs
      $cleanupExit = $cleanupResult.ExitCode
    } catch {
      $cleanupExit = 127
      $cleanupError = Protect-Text -Text $_.Exception.Message
    }
    if ($cleanupExit -ne 0) {
      if (-not $cleanupError) { $cleanupError = "Compose cleanup returned exit $cleanupExit for '$ProjectName'." }
      Write-Warning $cleanupError
      if ($runExit -eq 0) { $runExit = 1 }
    }
  }
  if (Test-Path $composeOverride) { Remove-Item -LiteralPath $composeOverride -Force -ErrorAction SilentlyContinue }
  foreach ($name in $environmentNames) { [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], "Process") }
  if ($cleanupError) {
    if ($cleanupExit -eq 0) { $cleanupExit = 1 }
    if ($runExit -eq 0) { $runExit = 1 }
  }
  if ($ownedCompose -and -not $KeepStack -and $cleanupExit -eq 0 -and -not $cleanupError) {
    Write-RunnerCheckpoint -Name "CLEANUP_COMPLETE" -Details "project=$ProjectName"
  }

  if (Test-Path $projectOutput) {
    Get-ChildItem -LiteralPath $projectOutput -Filter "*.log" -File -Recurse | ForEach-Object {
      $safeLog = Protect-Text -Text (Get-Content -LiteralPath $_.FullName -Raw)
      Set-Content -LiteralPath $_.FullName -Value $safeLog -Encoding UTF8
    }
  }

  $sessionIds = @()
  $sessionRecords = @()
  $browserstackStageCheckpoints = @()
  $evidenceDir = Join-Path $projectOutput "browserstack"
  if (Test-Path $evidenceDir) {
    $sessionRecords = @(Get-ChildItem -LiteralPath $evidenceDir -File | Where-Object { $_.Name -match '^(?:active-session-.*|selenium-.*)\.json$' } | ForEach-Object {
      try { Get-Content -LiteralPath $_.FullName -Raw | ConvertFrom-Json } catch { $null }
    } | Where-Object { $_ -and $_.session_id })
    $sessionIds = @($sessionRecords | ForEach-Object { [string]$_.session_id } | Select-Object -Unique)
    $browserstackStageCheckpoints = @(Get-BrowserStackStageEvidence -EvidenceDirectory $evidenceDir)
  }
  $junitSummary = $null
  if (Test-Path $junitPath) {
    try {
      [xml]$junitXml = Get-Content -LiteralPath $junitPath -Raw
      $cases = @($junitXml.SelectNodes("//testcase"))
      $junitSummary = [ordered]@{
        tests = $cases.Count
        passed = @($cases | Where-Object { -not $_.failure -and -not $_.error -and -not $_.skipped }).Count
        failed = @($cases | Where-Object { $_.failure }).Count
        errors = @($cases | Where-Object { $_.error }).Count
        skipped = @($cases | Where-Object { $_.skipped }).Count
      }
    } catch { $junitSummary = @{ parse_error = "JUnit parse failed; inspect sanitized JUnit artifact." } }
  }
  $sourceFingerprint = Get-SeleniumSourceFingerprint
  Write-Host "SELENIUM_SOURCE_SHA256=$($sourceFingerprint.Digest) files=$($sourceFingerprint.Count)"
  $gitBranchResult = Invoke-NativeSafely -File "git" -Arguments @("branch", "--show-current") -TimeoutSeconds 10
  $gitHeadResult = Invoke-NativeSafely -File "git" -Arguments @("rev-parse", "HEAD") -TimeoutSeconds 10
  $failureClass = "none"
  if ($cleanupError) { $failureClass = "infrastructure_cleanup_failure" }
  if ($testExit -ne $null -and $testExit -ne 0) {
    $failureClass = "application_or_browser_compatibility_or_test_automation_requires_triage"
    if ((Test-Path $sanitizedTestLog) -and (Select-String -LiteralPath $sanitizedTestLog -Pattern '(?i)unsupported capability|invalid browser|not supported|no matching capability' -Quiet)) { $failureClass = "unsupported_capability_or_account_entitlement" }
  } elseif ($primaryError -and $testExit -eq $null) { $failureClass = "infrastructure_failure" }
  $report = [ordered]@{
    project_name = $ProjectName
    git_branch = $gitBranchResult.Output.Trim()
    git_head = $gitHeadResult.Output.Trim()
    disposable_database = $DisposableDb
    mode = $Mode
    matrix_profile = $MatrixProfile
    local_browsers = if ($Mode -eq "Local") { @($targetPlan | ForEach-Object { $_.browser }) } else { $null }
    suite_profile = $SuiteProfile
    alembic_config = "backend/alembic.ini"
    migration_directory = "backend/alembic"
    expected_migration_head = $expectedMigrationHead
    runtime_checkpoints = @($script:runtimeCheckpoints.ToArray())
    targets = $targetPlan
    usage = $planSummary
    test_ids = $testNames
    test_count = $testNames.Count
    test_results = $junitSummary
    failure_classification = $failureClass
    report_schema_version = 2
    diagnostic_only = [bool]$GreetingDiagnostic
    source_fingerprint_sha256 = $sourceFingerprint.Digest
    source_fingerprint_file_count = $sourceFingerprint.Count
    fingerprints = $sourceFingerprint.Files
    selection = $testSelection
    started_utc = $startedAt.ToString("o")
    duration_seconds = [Math]::Round($timer.Elapsed.TotalSeconds, 3)
    selenium_duration_seconds = $testDuration
    selenium_exit_code = $testExit
    cleanup_exit_code = $cleanupExit
    primary_error = $primaryError
    cleanup_error = $cleanupError
    runner_exit_code = $runExit
    browserstack_build = $browserstackBuildName
    browserstack_session_ids = $sessionIds
    browserstack_sessions = $sessionRecords
    browserstack_stage_checkpoints = $browserstackStageCheckpoints
    browserstack_remote_cleanup = $browserstackRemoteCleanup
    browserstack_evidence_dir = if (Test-Path $evidenceDir) { "browserstack" } else { $null }
    browserstack_local_allowlist = if ($Mode -eq "BrowserStack") { "localhost,${frontendPort},0,bs-local.com,${frontendPort},0 (HTTP frontend only)" } else { $null }
    postgres_port_tunnelled = $false
    console_network_failure_collection = "Timeout diagnostics collect redacted browser console errors and failed /v1 requests where the WebDriver exposes browser/performance logs; unsupported drivers report unavailable data."
    junit_report = if (Test-Path $junitPath) { [IO.Path]::GetFileName($junitPath) } else { $null }
    sanitized_log = if (Test-Path $sanitizedTestLog) { [IO.Path]::GetFileName($sanitizedTestLog) } else { $null }
    selenium_artifacts_dir = if (Test-Path $seleniumArtifactsDir) { "selenium-artifacts" } else { $null }
    cleanup_requested = (-not $KeepStack)
    additional_spend_inr = 0
  }
  $report | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $projectOutput "run-report.json") -Encoding UTF8
  } catch {
    $cleanupExit = if ($cleanupExit -eq 0) { 1 } else { $cleanupExit }
    $cleanupError = Protect-Text -Text $_.Exception.Message
    if ($runExit -eq 0) { $runExit = 1 }
    Write-Warning "Secondary cleanup/report error: $cleanupError"
  } finally {
    $ErrorActionPreference = $savedCleanupPreference
  }
}

if ($primaryError) { Write-Error -Message $primaryError -ErrorAction Continue }
exit $runExit
