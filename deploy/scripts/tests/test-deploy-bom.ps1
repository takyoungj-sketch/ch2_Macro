Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$scriptPath = (Resolve-Path (Join-Path $PSScriptRoot "..\deploy-from-windows.ps1")).Path
$scriptText = [System.IO.File]::ReadAllText($scriptPath)
$scriptBytes = [System.IO.File]::ReadAllBytes($scriptPath)

if ($scriptBytes.Length -ge 3 -and $scriptBytes[0] -eq 0xEF -and $scriptBytes[1] -eq 0xBB -and $scriptBytes[2] -eq 0xBF) {
  throw "deploy-from-windows.ps1 must not have a UTF-8 BOM"
}

$required = @(
  "function Invoke-SshBashScript",
  "New-Object System.Text.UTF8Encoding(`$false)",
  "function Join-RemoteBashScript",
  "function Invoke-SafeSshBashScript",
  "case ``$- in",
  "REMOTE_ERREXIT_OFF"
)
foreach ($needle in $required) {
  if ($scriptText.IndexOf($needle, [System.StringComparison]::Ordinal) -lt 0) {
    throw "missing BOM safety element: $needle"
  }
}

$safeCallCount = ([regex]::Matches($scriptText, "Invoke-SafeSshBashScript")).Count
if ($safeCallCount -lt 5) {
  throw "expected all production here-document call sites and the wrapper definition to use Invoke-SafeSshBashScript"
}
if ($scriptText.IndexOf('$RemoteSafetyPreamble += "`n"', [System.StringComparison]::Ordinal) -lt 0) {
  throw "the remote safety preamble must end with an explicit LF"
}
if ($scriptText.IndexOf('$normalizedScript = $ScriptText -replace "`r`n", "`n" -replace "`r", "`n"', [System.StringComparison]::Ordinal) -lt 0) {
  throw "SSH input must normalize CRLF and CR to LF before encoding"
}
if ($scriptText.IndexOf('$normalizedBody = $Body -replace "`r`n", "`n" -replace "`r", "`n"', [System.StringComparison]::Ordinal) -lt 0) {
  throw "wrapper body must normalize CRLF and CR to LF before assembly"
}

Write-Output "OPS-027_STATIC_BOM_TEST_OK"
Write-Output "SCRIPT_UTF8_BOM=absent"
Write-Output "SAFE_REMOTE_CALLS=$safeCallCount"
