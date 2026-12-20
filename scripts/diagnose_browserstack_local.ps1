<#
.SYNOPSIS
  Runs a standalone BrowserStack Local diagnostic with a loopback-only synthetic endpoint.

.DESCRIPTION
  Does not start Docker, PostgreSQL, Trulin services, or remote browser sessions.
  Uses only the already-cached, Authenticode-verified BrowserStack Local binary.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$binaryPath = Join-Path $env:USERPROFILE ".browserstack\BrowserStackLocal.exe"
$pythonPath = Join-Path $repoRoot "backend\.venv\Scripts\python.exe"
$utcStamp = [DateTime]::UtcNow.ToString("yyyyMMdd'T'HHmmss'Z'")
$runId = "trulin-bslocal-$utcStamp-$([guid]::NewGuid().ToString('N').Substring(0,8))"
$outputDir = Join-Path $repoRoot "verify-artifacts\browserstack-local\$runId"
$signatureStatus = "Unavailable"
$signatureSubject = ""

if (-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)) {
  Write-Host "BROWSERSTACK_LOCAL_DIAGNOSTIC=BLOCKED reason=backend_venv_python_missing"
  Write-Host "Expected Python: $pythonPath"
  exit 2
}

if (-not (Test-Path -LiteralPath $binaryPath -PathType Leaf)) {
  $signatureStatus = "Missing"
} else {
  $signature = Get-AuthenticodeSignature -FilePath $binaryPath
  $signatureStatus = [string]$signature.Status
  if ($signature.SignerCertificate) {
    $signatureSubject = [string]$signature.SignerCertificate.Subject
  }
}

$escapedSignatureSubject = $signatureSubject.Replace('"', '\"')
New-Item -ItemType Directory -Path $outputDir -Force | Out-Null
Push-Location (Join-Path $repoRoot "backend")
try {
  & $pythonPath -u -m tests.e2e.browserstack_local_diagnostic `
    --binary-path "$binaryPath" `
    --output-dir "$outputDir" `
    --signature-status "$signatureStatus" `
    --signature-subject "$escapedSignatureSubject"
  $runnerExit = $LASTEXITCODE
} finally {
  Pop-Location
}

Write-Host "BROWSERSTACK_LOCAL_DIAGNOSTIC_EXIT=$runnerExit"
Write-Host "BROWSERSTACK_LOCAL_DIAGNOSTIC_ARTIFACTS=$outputDir"
exit $runnerExit
