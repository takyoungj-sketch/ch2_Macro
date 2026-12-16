# CH2 Macro — Windows 로컬 → Lightsail VPS 배포
# Usage:
#   # 에이전트: 먼저 관련 파일만 commit 한 뒤
#   .\deploy\scripts\deploy-from-windows.ps1 -Scope built
#   .\deploy\scripts\deploy-from-windows.ps1 -Scope built -SkipPush   # push 이미 한 경우
#   .\deploy\scripts\deploy-from-windows.ps1 -Scope rent -AllowCommit <HEAD 전체 해시>
#
# This script creates a server-side predeploy backup before any selected file is
# overwritten. It never removes old backups and does not perform rollback.
#
# 배포 전 점검 (built, 2026-11-11):
#   1) 범위 밖 의존 점검 — built 패키지가 import하는 범위 밖 backend/pipeline 파일이 서버와
#      다르면(줄바꿈 무시 sha256) 멈춘다. 의도한 경우 -AllowDrift. 건너뛰기 -SkipPreflight.
#   2) 서버 import 점검 — 파일을 올린 뒤 restart 전에 서버 venv로 `import app.main`.
#      실패하면 restart 하지 않는다(실행 중 프로세스는 이전 코드 유지).
param(
  [ValidateSet("built", "land", "collective", "profile", "rent", "lab", "insight", "all")]
  [string]$Scope = "built",
  [switch]$SkipCommit = $true,
  [switch]$SkipPush,
  [switch]$SkipVerify,
  [switch]$SkipPreflight,
  [switch]$AllowDrift,
  [switch]$ReadOnlyProbe,
  [string]$KeyPath = "",
  [string]$AllowCommit = ""
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "../..")).Path
. (Join-Path $PSScriptRoot "deploy-origin-guard.ps1")
if (-not $ReadOnlyProbe) {
  Invoke-DeployOriginGuard -RepoRoot $RepoRoot -AllowCommit $AllowCommit
}
$Key = if ($KeyPath) { (Resolve-Path -LiteralPath $KeyPath).Path } else { Join-Path $RepoRoot "LightsailDefaultKey-ap-northeast-2.pem" }
$VpsHost = "ubuntu@13.209.203.178"
$SshTarget = "${VpsHost}:/opt/ch2_Macro"

if (-not (Test-Path $Key)) {
  Write-Error "SSH key not found: $Key"
}

function Invoke-SshBashScript([string]$ScriptText) {
  $normalizedScript = $ScriptText -replace "`r`n", "`n" -replace "`r", "`n"
  $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
  $startInfo = New-Object System.Diagnostics.ProcessStartInfo
  $startInfo.FileName = "ssh.exe"
  $startInfo.Arguments = "-i `"$Key`" -o BatchMode=yes $VpsHost `"tr -d '\r' | bash`""
  $startInfo.UseShellExecute = $false
  $startInfo.CreateNoWindow = $true
  $startInfo.RedirectStandardInput = $true
  $startInfo.RedirectStandardOutput = $true
  $startInfo.RedirectStandardError = $true
  $process = New-Object System.Diagnostics.Process
  $process.StartInfo = $startInfo
  if (-not $process.Start()) {
    throw "ssh 프로세스를 시작하지 못했습니다."
  }
  $stdoutTask = $process.StandardOutput.ReadToEndAsync()
  $stderrTask = $process.StandardError.ReadToEndAsync()
  $bytes = $utf8NoBom.GetBytes($normalizedScript)
  $process.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
  $process.StandardInput.Close()
  $process.WaitForExit()
  $stdout = $stdoutTask.Result
  $stderr = $stderrTask.Result
  $exitCode = $process.ExitCode
  $process.Dispose()
  [pscustomobject]@{
    ExitCode = $exitCode
    Stdout = $stdout
    Stderr = $stderr
    InputPrefix = (($bytes[0..([Math]::Min(2, $bytes.Length - 1))] | ForEach-Object { $_.ToString("X2") }) -join " ")
  }
}

$RemoteSafetyPreamble = @(
  ":"
  "set -euo pipefail"
  "case `$- in"
  "  *e*) ;;"
  "  *) printf 'REMOTE_ERREXIT_OFF\n' >&2; exit 97 ;;"
  "esac"
) -join "`n"
$RemoteSafetyPreamble += "`n"

function Join-RemoteBashScript([string]$Body) {
  $normalizedBody = $Body -replace "`r`n", "`n" -replace "`r", "`n"
  $RemoteSafetyPreamble + $normalizedBody
}

function Invoke-SafeSshBashScript([string]$ScriptText) {
  Invoke-SshBashScript (Join-RemoteBashScript $ScriptText)
}

if ($ReadOnlyProbe) {
  Write-Output ("PS_VERSION=" + $PSVersionTable.PSVersion)
  Write-Output ("PS_EDITION=" + $PSVersionTable.PSEdition)
  Write-Output ("OUTPUT_ENCODING=" + [Console]::OutputEncoding.WebName)
  Write-Output ("INPUT_ENCODING=" + [Console]::InputEncoding.WebName)
  $assemblySample = Join-RemoteBashScript "printf 'ASSEMBLY_BODY\n'"
  if ($assemblySample.Contains("`r") -or $assemblySample.IndexOf("esac`nprintf", [System.StringComparison]::Ordinal) -lt 0) {
    throw "remote safety preamble/body assembly is not LF-delimited"
  }
  Write-Output "ASSEMBLY_LF_ONLY=True"
  Write-Output "ASSEMBLY_ESAC_LF=True"
  $probeBody = @'
printf 'REMOTE_WRAPPER_BODY_RAN\n'
printf 'REMOTE_FLAGS=%s\n' "$-"
for path in /health /api/billing/status /privacy/ /account-delete/ /learn/stats/; do
  code=$(curl -sS -o /dev/null -w '%{http_code}' --max-time 10 "http://127.0.0.1:8000$path")
  printf 'GET_%s=%s\n' "${path#/}" "$code"
done
'@
  $normalResult = Invoke-SafeSshBashScript $probeBody
  Write-Output ("PROBE=normal INPUT_PREFIX=" + $normalResult.InputPrefix + " EXIT=" + $normalResult.ExitCode)
  if ($normalResult.Stdout) { Write-Output ("PROBE_STDOUT=" + ($normalResult.Stdout.TrimEnd() -replace "`r?`n", "|")) }
  if ($normalResult.Stderr) { Write-Output ("PROBE_STDERR=" + ($normalResult.Stderr.TrimEnd() -replace "`r?`n", "|")) }
  if ($normalResult.ExitCode -ne 0 -or $normalResult.InputPrefix -notlike "3A 0A *" -or $normalResult.Stdout -notmatch "REMOTE_WRAPPER_BODY_RAN" -or $normalResult.Stdout -notmatch "REMOTE_FLAGS=.*e") {
    throw "normal wrapper probe failed"
  }

  $bomResult = Invoke-SshBashScript (([char]0xFEFF).ToString() + (Join-RemoteBashScript $probeBody))
  Write-Output ("PROBE=bom INPUT_PREFIX=" + $bomResult.InputPrefix + " EXIT=" + $bomResult.ExitCode)
  if ($bomResult.Stdout) { Write-Output ("PROBE_STDOUT=" + ($bomResult.Stdout.TrimEnd() -replace "`r?`n", "|")) }
  if ($bomResult.Stderr) { Write-Output ("PROBE_STDERR=" + ($bomResult.Stderr.TrimEnd() -replace "`r?`n", "|")) }
  if ($bomResult.ExitCode -notin @(0, 97) -or $bomResult.Stdout -notmatch "REMOTE_FLAGS=.*e") {
    throw "deliberate BOM wrapper probe failed"
  }

  $disabledScript = (Join-RemoteBashScript $probeBody).Replace("set -euo pipefail", ":")
  $disabledResult = Invoke-SshBashScript $disabledScript
  Write-Output ("PROBE=disabled INPUT_PREFIX=" + $disabledResult.InputPrefix + " EXIT=" + $disabledResult.ExitCode)
  if ($disabledResult.Stdout) { Write-Output ("PROBE_STDOUT=" + ($disabledResult.Stdout.TrimEnd() -replace "`r?`n", "|")) }
  if ($disabledResult.Stderr) { Write-Output ("PROBE_STDERR=" + ($disabledResult.Stderr.TrimEnd() -replace "`r?`n", "|")) }
  if ($disabledResult.ExitCode -ne 97 -or $disabledResult.Stdout -match "REMOTE_WRAPPER_BODY_RAN") {
    throw "disabled safety guard probe failed"
  }

  $markerResult = Invoke-SafeSshBashScript "printf 'BACKUP_PATH=/tmp/ops-027-read-only-probe\n'; printf 'BACKUP_FILES=0\n'"
  $markerLines = @($markerResult.Stdout -split "`r?`n" | Where-Object { $_ -like "BACKUP_PATH=*" })
  Write-Output ("MARKER_PROBE_INPUT_PREFIX=" + $markerResult.InputPrefix + " EXIT=" + $markerResult.ExitCode + " COUNT=" + $markerLines.Count)
  if ($markerResult.Stdout) { Write-Output ("MARKER_STDOUT=" + ($markerResult.Stdout.TrimEnd() -replace "`r?`n", "|")) }
  if ($markerResult.Stderr) { Write-Output ("MARKER_STDERR=" + ($markerResult.Stderr.TrimEnd() -replace "`r?`n", "|")) }
  if ($markerResult.ExitCode -ne 0 -or $markerLines.Count -ne 1) {
    exit 1
  }
  exit 0
}

function Invoke-Scp([string[]]$Paths, [string]$RemoteSubdir) {
  foreach ($rel in $Paths) {
    $local = Join-Path $RepoRoot $rel
    if (-not (Test-Path $local)) {
      Write-Warning "SKIP missing: $rel"
      continue
    }
    $dest = "${VpsHost}:/opt/ch2_Macro/$RemoteSubdir"
    Write-Host "scp -> $rel"
    & scp -i $Key -r $local $dest
    if ($LASTEXITCODE -ne 0) { throw "scp failed: $rel" }
  }
}

# built가 서버로 보내는 backend 경로. 공통 지역 모듈(region_*)은 built 쿼리 경로가 직접
# import하므로 함께 보낸다 — 빠지면 서버 구버전과 섞여 addr1_scope_sql import 오류 (코덱스 P1).
$BuiltBackendAppPaths = @(
  "backend/app/built", "backend/app/recommendation", "backend/app/ai", "backend/app/map",
  "backend/app/config.py", "backend/app/main.py",
  "backend/app/region_sido.py", "backend/app/region_canonical.py", "backend/app/region_scope.py"
)
$BuiltCovered = $BuiltBackendAppPaths + @("backend/app/collective/schemas.py", "pipeline/region_canonical.py")
$BuiltClosureStart = @("backend/app/built", "backend/app/recommendation", "backend/app/map", "backend/app/ai")

function Get-NormalizedSha256([string]$Path) {
  $bytes = [System.IO.File]::ReadAllBytes($Path)
  $clean = New-Object System.Collections.Generic.List[byte] $bytes.Length
  foreach ($b in $bytes) { if ($b -ne 13) { $clean.Add($b) } }
  $sha = [System.Security.Cryptography.SHA256]::Create()
  return (-join ($sha.ComputeHash($clean.ToArray()) | ForEach-Object { $_.ToString("x2") }))
}

function Get-RemoteBackupPaths([string]$SelectedScope) {
  $paths = [System.Collections.Generic.List[string]]::new()
  switch ($SelectedScope) {
    "built" {
      @(
        "backend/app/built", "backend/app/recommendation", "backend/app/ai",
        "backend/app/map", "backend/app/config.py", "backend/app/main.py",
        "backend/app/region_sido.py", "backend/app/region_canonical.py",
        "backend/app/region_scope.py", "backend/app/collective/schemas.py",
        "pipeline/region_canonical.py", "shared", "frontend-built/tsconfig.json",
        "frontend-built/vite.config.ts", "frontend-built/tailwind.config.js", "frontend-built/src"
      ) | ForEach-Object { [void]$paths.Add($_) }
    }
    "land" {
      @(
        "backend/app", "shared", "frontend/tsconfig.json",
        "frontend/vite.config.ts", "frontend/tailwind.config.js", "frontend/src"
      ) | ForEach-Object { [void]$paths.Add($_) }
    }
    "collective" {
      @(
        "backend/app/collective", "backend/app/collective_commercial",
        "backend/app/collective2", "backend/app/ai", "backend/app/config.py",
        "backend/app/main.py", "backend/app/feature_gates.py",
        "backend/app/product_gate.py", "backend/app/map/vworld_client.py",
        "shared", "frontend-collective/tsconfig.json",
        "frontend-collective/vite.config.ts", "frontend-collective/tailwind.config.js", "frontend-collective/src"
      ) | ForEach-Object { [void]$paths.Add($_) }
    }
    "profile" {
      @(
        "backend/app", "shared", "frontend-profile/package.json",
        "frontend-profile/package-lock.json", "frontend-profile/tsconfig.json",
        "frontend-profile/vite.config.ts", "frontend-profile/tailwind.config.js",
        "frontend-profile/postcss.config.js", "frontend-profile/index.html",
        "frontend-profile/src", "deploy/templates", "deploy/macro-gateway",
        "deploy/scripts"
      ) | ForEach-Object { [void]$paths.Add($_) }
    }
    "lab" {
      @(
        "backend/app/qa_audit", "backend/app/parcel_lab",
        "backend/app/regional_profile", "backend/app/insight",
        "backend/app/macro_ts", "backend/app/ai", "backend/app/config.py",
        "backend/app/main.py", "shared", "docs/lab",
        "frontend-lab/package.json", "frontend-lab/package-lock.json",
        "frontend-lab/tsconfig.json", "frontend-lab/vite.config.ts",
        "frontend-lab/tailwind.config.js", "frontend-lab/postcss.config.js",
        "frontend-lab/index.html", "frontend-lab/src",
        "frontend-built/tsconfig.json", "frontend-built/vite.config.ts",
        "frontend-built/tailwind.config.js", "frontend-built/src", "frontend-rent/src", "deploy/templates",
        "deploy/scripts/setup-ch2-lab-auth.sh",
        "deploy/scripts/vps_apply_scope.sh",
        "data/한은 연간", "data/한은 월간"
      ) | ForEach-Object { [void]$paths.Add($_) }
    }
    "rent" {
      @(
        "backend/app/rent", "backend/app/config.py", "backend/app/main.py",
        "backend/app/ai/knowledge", "backend/app/ai/bundles/extractors.py",
        "backend/app/ai/bundles/registry.py", "backend/app/ai/panel_capabilities.py",
        "backend/app/ai/stats_kb.py", "shared",
        "frontend-rent/package.json", "frontend-rent/package-lock.json",
        "frontend-rent/tsconfig.json", "frontend-rent/vite.config.ts",
        "frontend-rent/tailwind.config.js", "frontend-rent/postcss.config.js",
        "frontend-rent/index.html", "frontend-rent/src",
        "deploy/templates", "deploy/macro-gateway", "deploy/scripts"
      ) | ForEach-Object { [void]$paths.Add($_) }
    }
    "insight" {
      @(
        "backend/app/insight", "backend/app/macro_ts",
        "backend/app/regional_profile", "backend/app/ai",
        "backend/app/config.py", "backend/app/main.py", "shared",
        "frontend-insight/package.json", "frontend-insight/package-lock.json",
        "frontend-insight/tsconfig.json", "frontend-insight/vite.config.ts",
        "frontend-insight/tailwind.config.js", "frontend-insight/postcss.config.js",
        "frontend-insight/index.html", "frontend-insight/src",
        "docs/lab/land_road_jimok_ratio_public.json",
        "docs/lab/macro_annual_scale_screen.json",
        "docs/lab/sangkwon_apt_yield.json", "deploy/templates",
        "deploy/macro-gateway", "deploy/scripts",
        "data/한은 연간", "data/한은 월간"
      ) | ForEach-Object { [void]$paths.Add($_) }
    }
    "all" {
      @(
        "backend/app", "shared", "pipeline/region_canonical.py",
        "frontend/tsconfig.json", "frontend/vite.config.ts",
        "frontend/tailwind.config.js", "frontend/src",
        "frontend-built/tsconfig.json", "frontend-built/vite.config.ts",
        "frontend-built/tailwind.config.js", "frontend-built/src", "frontend-collective/tsconfig.json",
        "frontend-collective/vite.config.ts", "frontend-collective/tailwind.config.js",
        "frontend-collective/src", "frontend-profile/package.json",
        "frontend-profile/package-lock.json", "frontend-profile/tsconfig.json",
        "frontend-profile/vite.config.ts", "frontend-profile/tailwind.config.js",
        "frontend-profile/postcss.config.js", "frontend-profile/index.html",
        "frontend-profile/src", "frontend-rent/package.json",
        "frontend-rent/tsconfig.json", "frontend-rent/vite.config.ts",
        "frontend-rent/tailwind.config.js", "frontend-rent/postcss.config.js",
        "frontend-rent/index.html", "frontend-rent/src",
        "frontend-lab/package.json", "frontend-lab/package-lock.json",
        "frontend-lab/tsconfig.json", "frontend-lab/vite.config.ts",
        "frontend-lab/tailwind.config.js", "frontend-lab/postcss.config.js",
        "frontend-lab/index.html", "frontend-lab/src",
        "frontend-insight/package.json", "frontend-insight/package-lock.json",
        "frontend-insight/tsconfig.json", "frontend-insight/vite.config.ts",
        "frontend-insight/tailwind.config.js", "frontend-insight/postcss.config.js",
        "frontend-insight/index.html", "frontend-insight/src",
        "deploy/macro-gateway", "deploy/hub", "deploy/scripts",
        "deploy/templates", "data/한은 연간", "data/한은 월간"
      ) | ForEach-Object { [void]$paths.Add($_) }
    }
  }
  return @($paths)
}

function Invoke-Pay003AHashGuard {
  $localRoot = Join-Path $RepoRoot "deploy/scripts/platform_backup"
  if (-not (Test-Path -LiteralPath $localRoot -PathType Container)) {
    throw "PAY-003-A 보호 확인 실패: 로컬 platform_backup 폴더가 없습니다."
  }
  $localFiles = @(Get-ChildItem -LiteralPath $localRoot -File -Recurse)
  if ($localFiles.Count -eq 0) {
    throw "PAY-003-A 보호 확인 실패: 로컬 platform_backup 파일이 0개입니다."
  }

  $localHashes = @{}
  $remoteLines = [System.Collections.Generic.List[string]]::new()
  [void]$remoteLines.Add("set -euo pipefail")
  [void]$remoteLines.Add("ROOT='/opt/ch2_Macro'")
  foreach ($file in $localFiles) {
    $relative = $file.FullName.Substring($localRoot.Length + 1).Replace("\", "/")
    $remotePath = "deploy/scripts/platform_backup/$relative"
    $localHashes[$remotePath] = Get-NormalizedSha256 $file.FullName
    [void]$remoteLines.Add("path='$remotePath'")
    [void]$remoteLines.Add('if [ ! -f "$ROOT/$path" ]; then echo "MISSING $path"; else hash=$(tr -d ''\r'' < "$ROOT/$path" | sha256sum | cut -d'' '' -f1) || { echo "HASH_ERROR $path" >&2; exit 1; }; if [[ ! "$hash" =~ ^[0-9a-f]{64}$ ]]; then echo "HASH_ERROR $path" >&2; exit 1; fi; printf "%s %s\n" "$hash" "$path"; fi')
  }

  Write-Host "==> PAY-003-A platform_backup SHA-256 guard (read-only)"
  $remoteResult = Invoke-SafeSshBashScript ($remoteLines -join "`n")
  if ($remoteResult.ExitCode -ne 0) {
    if ($remoteResult.Stderr) { Write-Warning ("PAY-003-A remote stderr: " + $remoteResult.Stderr.Trim()) }
    throw "PAY-003-A 보호 확인 실패: 서버 해시 조회가 실패했습니다."
  }
  $remoteOutput = @($remoteResult.Stdout -split "`r?`n" | Where-Object { $_ -and $_.Trim() })

  $remoteHashes = @{}
  foreach ($line in $remoteOutput) {
    $text = "$line".Trim()
    if ($text -like "MISSING *") {
      throw "PAY-003-A 보호 확인 실패: 서버 파일 없음 — $($text.Substring(8))"
    }
    $parts = $text.Split(" ", 2)
    if ($parts.Count -ne 2 -or $parts[0] -notmatch "^[0-9a-f]{64}$") {
      throw "PAY-003-A 보호 확인 실패: 서버 해시 응답을 해석하지 못했습니다."
    }
    $remoteHashes[$parts[1]] = $parts[0]
  }
  foreach ($remotePath in $localHashes.Keys) {
    if (-not $remoteHashes.ContainsKey($remotePath) -or $remoteHashes[$remotePath] -ne $localHashes[$remotePath]) {
      throw "PAY-003-A 보호 확인 실패: SHA-256 불일치 — $remotePath"
    }
  }
  Write-Host "PAY-003-A 보호 확인 통과: $($localFiles.Count)개 파일 일치"
}

function Invoke-RemotePredeployBackup([string]$SelectedScope) {
  $remotePaths = @(Get-RemoteBackupPaths $SelectedScope)
  if ($remotePaths.Count -eq 0) {
    throw "predeploy 보관 실패: 선택 범위의 보관 경로가 0개입니다."
  }
  $pathLines = ($remotePaths | ForEach-Object {
      $escaped = [System.Text.Encoding]::UTF8.GetBytes($_) | ForEach-Object {
        if ($_ -ge 0x20 -and $_ -le 0x7e -and $_ -ne [byte][char]"'") {
          [char]$_
        } else {
          "\x{0:x2}" -f $_
        }
      }
      "  `$'$(-join $escaped)'"
    }) -join "`n"
  $deploymentName = "scope-$SelectedScope"
  $backupScript = @'
set -euo pipefail
ROOT='/opt/ch2_Macro'
DEPLOYMENT_NAME='__DEPLOYMENT_NAME__'
STAMP=$(date -u +%Y%m%d_%H%M)
BACKUP="$ROOT/deploy_backup/${STAMP}_${DEPLOYMENT_NAME}_predeploy"
if [ -e "$BACKUP" ]; then
  echo "predeploy backup already exists: $BACKUP" >&2
  exit 1
fi
scope_paths=(
'@
  $backupScript += $pathLines
  $backupScript += @'
)
files=()
declare -A seen=()
add_file() {
  local absolute="$1"
  local relative="${absolute#$ROOT/}"
  case "$relative" in
    data/$'\xed\x95\x9c\xec\x9d\x80 \xec\x97\xb0\xea\xb0\x84'/*|data/$'\xed\x95\x9c\xec\x9d\x80 \xec\x9b\x94\xea\xb0\x84'/*) ;;
    deploy_backup/*|logs/*|data/*) return 0 ;;
  esac
  if [[ -z "${seen[$relative]+x}" ]]; then
    seen["$relative"]=1
    files+=("$relative")
  fi
}
for relative in "${scope_paths[@]}"; do
  absolute="$ROOT/$relative"
  if [ -f "$absolute" ]; then
    add_file "$absolute"
  elif [ -d "$absolute" ]; then
    inventory=$(mktemp)
    if ! find "$absolute" -type f -print0 > "$inventory"; then
      rm -f -- "$inventory"
      echo "predeploy backup refused: inventory failed for $relative" >&2
      exit 1
    fi
    while IFS= read -r -d '' file; do
      add_file "$file"
    done < "$inventory"
    rm -f -- "$inventory"
  fi
done
for required in backend/.env DEPLOYED_COMMIT; do
  if [ ! -f "$ROOT/$required" ]; then
    echo "required predeploy backup file missing: $ROOT/$required" >&2
    exit 1
  fi
  add_file "$ROOT/$required"
done
if [ "${#files[@]}" -eq 0 ]; then
  echo "predeploy backup refused: file count is zero" >&2
  exit 1
fi
required_bytes=0
for relative in "${files[@]}"; do
  size=$(stat -c '%s' "$ROOT/$relative")
  required_bytes=$((required_bytes + size + 4096))
done
data_backup_bytes=0
for relative in "${files[@]}"; do
  case "$relative" in
    data/$'\xed\x95\x9c\xec\x9d\x80 \xec\x97\xb0\xea\xb0\x84'/*|data/$'\xed\x95\x9c\xec\x9d\x80 \xec\x9b\x94\xea\xb0\x84'/*)
      data_backup_bytes=$((data_backup_bytes + $(stat -c '%s' "$ROOT/$relative")))
      ;;
  esac
done
echo "BACKUP_DATA_BYTES=$data_backup_bytes"
available_bytes=$(df -Pk "$ROOT" | awk 'NR == 2 { print $4 * 1024 }')
if [ -z "$available_bytes" ] || [ "$available_bytes" -lt "$required_bytes" ]; then
  echo "predeploy backup refused: insufficient disk space (need ${required_bytes} bytes, have ${available_bytes:-unknown})" >&2
  exit 1
fi
mkdir "$BACKUP"
copied=0
for relative in "${files[@]}"; do
  destination="$BACKUP/$(dirname "$relative")"
  mkdir -p "$destination"
  cp -p -- "$ROOT/$relative" "$BACKUP/$relative"
  copied=$((copied + 1))
done
if [ "$copied" -ne "${#files[@]}" ] || [ "$copied" -eq 0 ]; then
  echo "predeploy backup refused: copied file count mismatch" >&2
  exit 1
fi
echo "BACKUP_PATH=$BACKUP"
echo "BACKUP_FILES=$copied"
echo "ROLLBACK: restore files from $BACKUP to $ROOT, then restart the service; do not delete older backups automatically."
'@
  $backupScript = $backupScript.Replace("__DEPLOYMENT_NAME__", $deploymentName)
  Write-Host "==> server predeploy backup (scope=$SelectedScope; before any overwrite)"
  $backupResult = Invoke-SafeSshBashScript $backupScript
  if ($backupResult.ExitCode -ne 0) {
    if ($backupResult.Stderr) { Write-Warning ("predeploy remote stderr: " + $backupResult.Stderr.Trim()) }
    throw "predeploy 보관 실패: 서버 파일을 덮어쓰지 않았습니다."
  }
  $backupOutput = @($backupResult.Stdout -split "`r?`n" | Where-Object { $_ -ne "" })
  $backupOutput | ForEach-Object { Write-Host "$_" }
  $markers = @($backupOutput | Where-Object { "$_".StartsWith("BACKUP_PATH=") })
  if ($markers.Count -ne 1) {
    throw "predeploy 보관 실패: 보관 경로 표식을 확인하지 못했습니다."
  }
  return $markers[0].Substring("BACKUP_PATH=".Length)
}

function Invoke-DependencyPreflight([string[]]$Covered, [string[]]$Start) {
  $py = Join-Path $RepoRoot "backend/.venv/Scripts/python.exe"
  if (-not (Test-Path $py)) { $py = "python" }
  $helper = Join-Path $RepoRoot "deploy/scripts/deploy_import_closure.py"
  $deps = & $py -W ignore $helper --covered @Covered --start @Start
  if ($LASTEXITCODE -ne 0) { throw "preflight: import closure failed" }
  $deps = @($deps | Where-Object { $_ -and $_.Trim() })
  if (-not $deps.Count) {
    Write-Host "preflight: 범위 밖 의존 없음"
    return
  }
  Write-Host "preflight: 범위 밖 의존 $($deps.Count)개 — 서버와 내용 비교"
  $remoteScript = "cd /opt/ch2_Macro`n" + (($deps | ForEach-Object {
        "if [ -f '$_' ]; then echo `"`$(tr -d '\r' < '$_' | sha256sum | cut -d' ' -f1) $_`"; else echo `"MISSING $_`"; fi"
      }) -join "`n")
  $remoteResult = Invoke-SafeSshBashScript $remoteScript
  if ($remoteResult.ExitCode -ne 0) {
    if ($remoteResult.Stderr) { Write-Warning ("preflight remote stderr: " + $remoteResult.Stderr.Trim()) }
    throw "preflight: remote hash failed"
  }
  $remote = @($remoteResult.Stdout -split "`r?`n" | Where-Object { $_ -and $_.Trim() })
  $remoteMap = @{}
  foreach ($line in $remote) {
    $parts = "$line".Split(" ", 2)
    if ($parts.Count -eq 2) { $remoteMap[$parts[1]] = $parts[0] }
  }
  $drift = @()
  foreach ($rel in $deps) {
    $localHash = Get-NormalizedSha256 (Join-Path $RepoRoot $rel)
    $remoteHash = $remoteMap[$rel]
    if ($remoteHash -ne $localHash) { $drift += "$rel (server: $(if ($remoteHash) { $remoteHash.Substring(0, [Math]::Min(12, $remoteHash.Length)) } else { 'none' }))" }
  }
  if ($drift.Count) {
    Write-Warning "preflight: 범위 밖 의존 파일이 서버와 다릅니다 — 이 scope 배포 시 구버전과 섞입니다:"
    $drift | ForEach-Object { Write-Warning "  $_" }
    if (-not $AllowDrift) {
      throw "preflight drift: 위 파일을 scope에 추가하거나 -Scope all 로 배포하세요 (의도한 경우 -AllowDrift)"
    }
  } else {
    Write-Host "preflight: 범위 밖 의존 $($deps.Count)개 모두 서버와 동일"
  }
}

function Invoke-RemoteImportCheck {
  Write-Host "==> server import check (restart 전)"
  $check = "cd /opt/ch2_Macro/backend && .venv/bin/python -c 'import app.main' >/dev/null 2>/tmp/ch2_import_check.log || { echo 'IMPORT FAILED:'; tail -n 25 /tmp/ch2_import_check.log; exit 1; }; echo 'import app.main OK'"
  & ssh -i $Key $VpsHost $check
  if ($LASTEXITCODE -ne 0) {
    throw "server import check failed — restart 하지 않았습니다. 서버 파일은 이미 바뀌었으니 누락 파일을 올리거나 이전 커밋으로 되돌린 뒤 다시 배포하세요."
  }
}

Push-Location $RepoRoot
try {
  if (-not $SkipCommit) {
    $dirty = git status --porcelain
    if ($dirty) {
      Write-Warning "SkipCommit=false but auto-commit is discouraged. Commit scope-specific files manually, then re-run with -SkipCommit."
    }
  }

  if (-not $SkipPush) {
    $branch = (git rev-parse --abbrev-ref HEAD).Trim()
    Write-Host "==> git push -u origin $branch"
    git push -u origin $branch
    if ($LASTEXITCODE -ne 0) { throw "git push failed" }
  }

  if ($Scope -eq "built" -and -not $SkipPreflight) {
    Write-Host "==> preflight: built dependency closure"
    Invoke-DependencyPreflight -Covered $BuiltCovered -Start $BuiltClosureStart
  }

  if ($Scope -in @("profile", "rent", "insight", "all")) {
    Invoke-Pay003AHashGuard
  }
  $backupPath = Invoke-RemotePredeployBackup -SelectedScope $Scope

  Write-Host "==> scp to VPS (scope=$Scope)"
  if ($Scope -eq "profile" -or $Scope -eq "rent" -or $Scope -eq "lab" -or $Scope -eq "insight" -or $Scope -eq "all") {
    & ssh -i $Key $VpsHost "mkdir -p /opt/ch2_Macro/frontend-profile /opt/ch2_Macro/frontend-rent /opt/ch2_Macro/frontend-lab /opt/ch2_Macro/frontend-insight /opt/ch2_Macro/docs/lab /opt/ch2_Macro/backend/app/ai/knowledge /opt/ch2_Macro/backend/app/ai/bundles /opt/ch2_Macro/deploy/templates"
    if ($LASTEXITCODE -ne 0) { throw "remote mkdir failed" }
  }
  switch ($Scope) {
    "built" {
      Invoke-Scp $BuiltBackendAppPaths "backend/app/"
      Invoke-Scp @("backend/app/collective/schemas.py") "backend/app/collective/"
      # backend/app/region_canonical.py 가 sys.path로 re-export 하는 SSOT
      Invoke-Scp @("pipeline/region_canonical.py") "pipeline/"
      Invoke-Scp @("shared") "."
      Invoke-Scp @("frontend-built/tsconfig.json", "frontend-built/vite.config.ts", "frontend-built/tailwind.config.js", "frontend-built/src") "frontend-built/"
    }
    "land" {
      Invoke-Scp @("backend/app") "backend/"
      Invoke-Scp @("shared") "."
      Invoke-Scp @("frontend/tsconfig.json", "frontend/vite.config.ts", "frontend/tailwind.config.js", "frontend/src") "frontend/"
    }
    "collective" {
      Invoke-Scp @("backend/app/collective", "backend/app/collective_commercial", "backend/app/collective2", "backend/app/ai", "backend/app/config.py", "backend/app/main.py", "backend/app/feature_gates.py", "backend/app/product_gate.py") "backend/app/"
      Invoke-Scp @("backend/app/map/vworld_client.py") "backend/app/map/"
      Invoke-Scp @("shared") "."
      Invoke-Scp @("frontend-collective/tsconfig.json", "frontend-collective/vite.config.ts", "frontend-collective/tailwind.config.js", "frontend-collective/src") "frontend-collective/"
    }
    "profile" {
      Invoke-Scp @("backend/app") "backend/"
      Invoke-Scp @("shared") "."
      Invoke-Scp @("frontend-profile/package.json", "frontend-profile/package-lock.json", "frontend-profile/tsconfig.json", "frontend-profile/vite.config.ts", "frontend-profile/tailwind.config.js", "frontend-profile/postcss.config.js", "frontend-profile/index.html", "frontend-profile/src") "frontend-profile/"
      Invoke-Scp @("deploy/templates", "deploy/macro-gateway") "deploy/"  # OPS-006: apply_nginx 가 쓰는 deploy/templates/ 로 올린다(점검 조각·랩 조각 포함)
      Invoke-Scp @("deploy/scripts") "deploy/"
    }
    "lab" {
      Invoke-Scp @("backend/app/qa_audit", "backend/app/parcel_lab", "backend/app/regional_profile", "backend/app/insight", "backend/app/macro_ts", "backend/app/ai", "backend/app/config.py", "backend/app/main.py") "backend/app/"
      Invoke-Scp @("shared") "."
      Invoke-Scp @("docs/lab") "docs/"
      Invoke-Scp @("frontend-lab/package.json", "frontend-lab/package-lock.json", "frontend-lab/tsconfig.json", "frontend-lab/vite.config.ts", "frontend-lab/tailwind.config.js", "frontend-lab/postcss.config.js", "frontend-lab/index.html", "frontend-lab/src") "frontend-lab/"
      Invoke-Scp @("frontend-built/tsconfig.json", "frontend-built/vite.config.ts", "frontend-built/tailwind.config.js", "frontend-built/src") "frontend-built/"
      Invoke-Scp @("frontend-rent/src") "frontend-rent/"
      Invoke-Scp @("deploy/templates") "deploy/"
      Invoke-Scp @("deploy/scripts/setup-ch2-lab-auth.sh", "deploy/scripts/vps_apply_scope.sh") "deploy/scripts/"
      & ssh -i $Key $VpsHost "mkdir -p /opt/ch2_Macro/data"
      Invoke-Scp @(
        "data/한은 연간",
        "data/한은 월간"
      ) "data/"
    }
    "rent" {
      Invoke-Scp @("backend/app/rent", "backend/app/config.py", "backend/app/main.py") "backend/app/"
      Invoke-Scp @("backend/app/ai/knowledge") "backend/app/ai/"
      Invoke-Scp @("backend/app/ai/bundles/extractors.py", "backend/app/ai/bundles/registry.py") "backend/app/ai/bundles/"
      Invoke-Scp @("backend/app/ai/panel_capabilities.py", "backend/app/ai/stats_kb.py") "backend/app/ai/"
      Invoke-Scp @("shared") "."
      Invoke-Scp @("frontend-rent/package.json", "frontend-rent/package-lock.json", "frontend-rent/tsconfig.json", "frontend-rent/vite.config.ts", "frontend-rent/tailwind.config.js", "frontend-rent/postcss.config.js", "frontend-rent/index.html", "frontend-rent/src") "frontend-rent/"
      Invoke-Scp @("deploy/templates", "deploy/macro-gateway") "deploy/"  # OPS-006: apply_nginx 가 쓰는 deploy/templates/ 로 올린다(점검 조각·랩 조각 포함)
      Invoke-Scp @("deploy/scripts") "deploy/"
    }
    "insight" {
      Invoke-Scp @("backend/app/insight", "backend/app/macro_ts", "backend/app/regional_profile", "backend/app/ai", "backend/app/config.py", "backend/app/main.py") "backend/app/"
      Invoke-Scp @("shared") "."
      Invoke-Scp @("frontend-insight/package.json", "frontend-insight/package-lock.json", "frontend-insight/tsconfig.json", "frontend-insight/vite.config.ts", "frontend-insight/tailwind.config.js", "frontend-insight/postcss.config.js", "frontend-insight/index.html", "frontend-insight/src") "frontend-insight/"
      Invoke-Scp @("docs/lab/land_road_jimok_ratio_public.json", "docs/lab/macro_annual_scale_screen.json", "docs/lab/sangkwon_apt_yield.json") "docs/lab/"
      Invoke-Scp @("deploy/templates", "deploy/macro-gateway") "deploy/"
      Invoke-Scp @("deploy/scripts") "deploy/"
      & ssh -i $Key $VpsHost "mkdir -p /opt/ch2_Macro/data"
      Invoke-Scp @(
        "data/한은 연간",
        "data/한은 월간"
      ) "data/"
    }
    "all" {
      Invoke-Scp @("backend/app") "backend/"
      Invoke-Scp @("shared") "."
      # region_canonical SSOT (backend re-export imports pipeline module)
      Invoke-Scp @("pipeline/region_canonical.py") "pipeline/"
      Invoke-Scp @("frontend/tsconfig.json", "frontend/vite.config.ts", "frontend/tailwind.config.js", "frontend/src") "frontend/"
      Invoke-Scp @("frontend-built/tsconfig.json", "frontend-built/vite.config.ts", "frontend-built/tailwind.config.js", "frontend-built/src") "frontend-built/"
      Invoke-Scp @("frontend-collective/tsconfig.json", "frontend-collective/vite.config.ts", "frontend-collective/tailwind.config.js", "frontend-collective/src") "frontend-collective/"
      Invoke-Scp @("frontend-profile/package.json", "frontend-profile/package-lock.json", "frontend-profile/tsconfig.json", "frontend-profile/vite.config.ts", "frontend-profile/tailwind.config.js", "frontend-profile/postcss.config.js", "frontend-profile/index.html", "frontend-profile/src") "frontend-profile/"
      Invoke-Scp @("frontend-rent/package.json", "frontend-rent/tsconfig.json", "frontend-rent/vite.config.ts", "frontend-rent/tailwind.config.js", "frontend-rent/postcss.config.js", "frontend-rent/index.html", "frontend-rent/src") "frontend-rent/"
      Invoke-Scp @("frontend-lab/package.json", "frontend-lab/package-lock.json", "frontend-lab/tsconfig.json", "frontend-lab/vite.config.ts", "frontend-lab/tailwind.config.js", "frontend-lab/postcss.config.js", "frontend-lab/index.html", "frontend-lab/src") "frontend-lab/"
      Invoke-Scp @("frontend-insight/package.json", "frontend-insight/package-lock.json", "frontend-insight/tsconfig.json", "frontend-insight/vite.config.ts", "frontend-insight/tailwind.config.js", "frontend-insight/postcss.config.js", "frontend-insight/index.html", "frontend-insight/src") "frontend-insight/"
      Invoke-Scp @("deploy/macro-gateway", "deploy/hub", "deploy/scripts", "deploy/templates") "deploy/"
      & ssh -i $Key $VpsHost "mkdir -p /opt/ch2_Macro/data"
      Invoke-Scp @(
        "data/한은 연간",
        "data/한은 월간"
      ) "data/"
    }
  }

  if (-not $SkipPreflight) {
    Invoke-RemoteImportCheck
  }

  Write-Host "==> VPS build + restart"
  & ssh -i $Key $VpsHost "sed -i 's/\r$//' /opt/ch2_Macro/deploy/scripts/vps_apply_scope.sh 2>/dev/null; bash /opt/ch2_Macro/deploy/scripts/vps_apply_scope.sh $Scope"
  if ($LASTEXITCODE -ne 0) { throw "remote vps_apply_scope failed" }

  if (-not $SkipVerify) {
    Write-Host "==> verify production (health + land + built + collective)"
    # PowerShell here-string is CRLF; strip CR on the VPS or bash sees `VERIFY\r`.
    $verifyBash = @'
set -euo pipefail
ENV=/opt/ch2_Macro/backend/.env
TOKEN_LINE=$(grep -m1 '^API_TOKEN=' "$ENV" || true)
if [[ -z "$TOKEN_LINE" ]]; then
  echo "FAIL: API_TOKEN is missing from $ENV" >&2
  exit 1
fi
TOKEN=${TOKEN_LINE#API_TOKEN=}
TOKEN=${TOKEN%$'\r'}
if [[ -z "$TOKEN" ]]; then
  echo "FAIL: API_TOKEN is empty in $ENV" >&2
  exit 1
fi
HDR=(-H "X-Api-Token: $TOKEN")

echo "==> health"
health_ok=0
health_deadline=$((SECONDS + 60))
while (( SECONDS <= health_deadline )); do
  remaining=$((health_deadline - SECONDS))
  if (( remaining <= 0 )); then
    break
  fi
  health_response=$(mktemp)
  request_timeout=$(( remaining < 5 ? remaining : 5 ))
  health_code=$(curl -sS -o "$health_response" -w '%{http_code}' --max-time "$request_timeout" http://127.0.0.1:8000/health) || health_code=000
  if [[ "$health_code" == "200" ]] && python3 - "$health_response" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as health_file:
    payload = json.load(health_file)
raise SystemExit(0 if isinstance(payload, dict) and payload.get("status") == "ok" else 1)
PY
  then
    health_body=$(<"$health_response")
    printf '%s' "${health_body:0:200}"
    echo
    rm -f -- "$health_response"
    health_ok=1
    break
  fi
  rm -f -- "$health_response"
  echo "health not ready; retrying in 3s"
  remaining=$((health_deadline - SECONDS))
  if (( remaining <= 0 )); then
    break
  fi
  sleep "$(( remaining < 3 ? remaining : 3 ))"
done
if (( health_ok != 1 )); then
  echo "FAIL: health did not become normal within 60 seconds"
  echo "ROLLBACK: restore files from __BACKUP_PATH__ to /opt/ch2_Macro, restore backend/.env from __BACKUP_PATH__/backend/.env, then restart the service"
  exit 1
fi

echo "==> land regions search"
N=$(curl -sf "${HDR[@]}" "http://127.0.0.1:8000/api/free/v2/regions?search=%EA%B0%80%EA%B2%BD%EB%8F%99&limit=5" | python3 -c "import sys,json; d=json.load(sys.stdin); print(len(d) if isinstance(d,list) else len(d.get('items',[])))")
if [[ "$N" -lt 1 ]]; then echo "FAIL: land regions search"; exit 1; fi
echo "land hits: $N"

echo "==> collective meta/filters"
collective_filters=$(curl -sf "${HDR[@]}" http://127.0.0.1:8000/api/collective/meta/filters)
printf '%s' "${collective_filters:0:120}"
echo

echo "==> collective commercial meta/filters"
commercial_filters=$(curl -sf "${HDR[@]}" http://127.0.0.1:8000/api/collective/commercial/meta/filters)
printf '%s' "${commercial_filters:0:120}"
echo

echo "==> built regression gate (anonymous 401)"
# ASCII only. PowerShell 5.1 reads a BOM-less UTF-8 ps1 as cp949, then pipes
# this here-string to ssh. A raw Hangul literal becomes the wrong expected phrase.
python3 - <<'PY'
import json
body = {
    "asset_type": "commercial",
    "addr1": "\ucda9\uccad\ubd81\ub3c4",
    "addr2": "\uccad\uc8fc\uc2dc",
    "addr4_list": ["\uac00\uacbd\ub3d9"],
    "leaf_level": "addr4",
    "window_years": 5,
    "variables": {
        "gross_area": True,
        "land_area": True,
        "building_age": True,
        "road_width_dummy": True,
        "zone_type_dummy": True,
        "building_use_dummy": True,
        "structure_dummy": True,
    },
    "exclude_outliers_iqr": False,
}
with open("/tmp/built_reg_body.json", "w", encoding="utf-8") as fh:
    json.dump(body, fh, ensure_ascii=False)
PY
CODE=$(curl -sS -o /tmp/built_reg_smoke.json -w '%{http_code}' --max-time 20 "${HDR[@]}" -H "Content-Type: application/json" \
  -d @/tmp/built_reg_body.json http://127.0.0.1:8000/api/built/regression/run)
python3 - "$CODE" <<'PY'
import json, sys
code = sys.argv[1]
raw = open("/tmp/built_reg_smoke.json", "rb").read()
try:
    data = json.loads(raw) if raw else {}
except json.JSONDecodeError:
    data = {}
detail = data.get("detail") if isinstance(data, dict) else None
expected = "\ub85c\uadf8\uc778\uc774 \ud544\uc694\ud569\ub2c8\ub2e4."
if code == "401" and detail == expected:
    print("OK: built regression gate 401")
    raise SystemExit(0)
raise SystemExit(f"FAIL: expected 401 {expected!r}, got {code} detail={detail!r}")
PY
'@
    $verifyBash = $verifyBash.Replace("__BACKUP_PATH__", $backupPath)
    $verifyResult = Invoke-SafeSshBashScript $verifyBash
    if ($verifyResult.Stdout) { $verifyResult.Stdout.TrimEnd() | Write-Host }
    if ($verifyResult.Stderr) { $verifyResult.Stderr.TrimEnd() | Write-Warning }
    if ($verifyResult.ExitCode -ne 0) { throw "VPS smoke verify failed" }
  }

  Write-Host ""
  Write-Host "OK: deployed scope=$Scope to https://macro.ch2data.com"
} finally {
  Pop-Location
}
