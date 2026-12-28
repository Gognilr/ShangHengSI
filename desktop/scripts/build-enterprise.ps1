# Enterprise manual installer only. The receipt and staging directory stay private.
[CmdletBinding()]
param(
  [Parameter(Mandatory)][string]$ServerUrl,
  [Parameter(Mandatory)][string]$UpdaterPublicKeyPath,
  [Parameter(Mandatory)][string]$TauriCli,
  [Parameter(Mandatory)][string]$OutDir,
  [string]$SiteCaPath,
  [string]$AssistSignalingUrl,
  [string[]]$AssistAllowedCidrs = @('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'),
  [string]$AssistRuntimeDir,
  [string]$WebView2InstallerPath,
  [switch]$RequireAssistBuilt,
  [string]$SevenZip = "$env:ProgramFiles\7-Zip\7z.exe"
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$desktop = (Get-Item -LiteralPath "$PSScriptRoot\..").FullName
$repo = Split-Path $desktop
$origin = $ServerUrl.Trim()
if ($origin -notmatch '^https://[^/\\?#@\s]+/?$') { throw 'Expected a bare HTTPS origin' }
$uri = [Uri]$origin
if (!$uri.IsAbsoluteUri -or !$uri.Host -or $uri.Port -eq 0) { throw 'Invalid HTTPS origin' }
$origin = $uri.GetLeftPart([UriPartial]::Authority)
$cli = (Get-Item -LiteralPath $TauriCli -ErrorAction Stop).FullName
$zip = (Get-Item -LiteralPath $SevenZip -ErrorAction Stop).FullName
$key = (Get-Item -LiteralPath $UpdaterPublicKeyPath -ErrorAction Stop).FullName
$ca = if ($SiteCaPath) { (Get-Item -LiteralPath $SiteCaPath -ErrorAction Stop).FullName }
foreach ($pem in @($key, $ca)) {
  if ($pem -and (Select-String -LiteralPath $pem -Pattern 'PRIVATE KEY' -Quiet)) { throw 'Public material only' }
}
$out = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutDir)
if ((Test-Path -LiteralPath $out) -or $out.StartsWith($repo + '\', [StringComparison]::OrdinalIgnoreCase)) {
  throw 'Choose a fresh private staging directory outside the repository'
}
$commit = git -C $repo rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Missing source commit' }
$dirty = git -C $repo status --porcelain '--' desktop
if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'Desktop source must match HEAD' }
$version = (Get-Content -Raw -Encoding UTF8 -LiteralPath "$desktop\src-tauri\tauri.conf.json" | ConvertFrom-Json).version
if ($version -notmatch '^\d+\.\d+\.\d+$') { throw 'Expected a three-part release version' }
function Digest([string]$file) { (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash.ToLowerInvariant() }
function NsisPatchedDigest([string]$file) {
  $bytes = [System.IO.File]::ReadAllBytes($file)
  $latin1 = [System.Text.Encoding]::GetEncoding('iso-8859-1')
  $text = $latin1.GetString($bytes)
  $from = '__TAURI_BUNDLE_TYPE_VAR_UNK'
  $to = '__TAURI_BUNDLE_TYPE_VAR_NSS'
  $idx = $text.IndexOf($from, [System.StringComparison]::Ordinal)
  if ($idx -lt 0 -or $text.IndexOf($from, $idx + $from.Length, [System.StringComparison]::Ordinal) -ge 0) {
    return $null
  }
  $patch = [System.Text.Encoding]::ASCII.GetBytes($to)
  [Array]::Copy($patch, 0, $bytes, $idx, $patch.Length)
  $sha = [System.Security.Cryptography.SHA256]::Create()
  try { ([BitConverter]::ToString($sha.ComputeHash($bytes)) -replace '-', '').ToLowerInvariant() } finally { $sha.Dispose() }
}
function Probe([string]$file, [string]$expected, [int]$code) {
  $env:SHANGHENG_VERIFY_ORIGIN = $expected
  $start = [System.Diagnostics.ProcessStartInfo]::new()
  $start.FileName = $file
  $start.Arguments = '--check-enterprise-default'
  $start.WorkingDirectory = Split-Path $file
  $start.UseShellExecute = $false
  $child = [System.Diagnostics.Process]::Start($start)
  try {
    if (!$child.WaitForExit(30000)) { $child.Kill(); throw 'Self-test timed out' }
    if ($child.ExitCode -ne $code) { throw 'Packaged application did not prove its default and override precedence' }
  } finally { $child.Dispose() }
}

$null = New-Item -ItemType Directory -Path $out

# 装配并校验 SI-02B 远程协助离线组件与运行时配置（在仓库外私有暂存目录生成，不污染工作区）
$assistDir = Join-Path $desktop 'assist'
$assistManifestPath = Join-Path $assistDir 'manifest.json'
$assistManifest = Get-Content -Raw -Encoding UTF8 -LiteralPath $assistManifestPath | ConvertFrom-Json
$assistStage = Join-Path $out 'assist-stage'
$null = New-Item -ItemType Directory -Path $assistStage
Copy-Item -LiteralPath $assistManifestPath -Destination (Join-Path $assistStage 'manifest.json')

$assistConfigPath = Join-Path $assistStage 'assist-runtime-config.json'
$assistTpl = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $assistDir 'config.template.json') | ConvertFrom-Json
if ($AssistSignalingUrl) {
  if ($AssistSignalingUrl -notmatch '^wss://[^/\\?#@\s]+(/[^\s]*)?$') {
    throw 'AssistSignalingUrl must be a fixed intranet wss:// URL'
  }
  $assistTpl.signaling.wss_url = $AssistSignalingUrl.Trim()
}
$assistTpl.network.allowed_cidrs = @($AssistAllowedCidrs)
$assistTpl.network.ice_servers = @()
if ($ca) {
  Copy-Item -LiteralPath $ca -Destination (Join-Path $assistStage 'enterprise-ca.crt')
  $assistTpl.signaling.trusted_ca_pem_path = 'resources/assist/enterprise-ca.crt'
}
$assistTpl | ConvertTo-Json -Depth 10 | Set-Content -Encoding UTF8 -LiteralPath $assistConfigPath

$assistStatus = [string]$assistManifest.build_status
$assistArtifacts = @{}
$runtimeSource = if ($AssistRuntimeDir) { (Get-Item -LiteralPath $AssistRuntimeDir -ErrorAction Stop).FullName } else { Join-Path $assistDir 'runtime' }
if ($assistStatus -eq 'ready') {
  foreach ($art in $assistManifest.artifacts) {
    $srcFile = Join-Path $runtimeSource $art.path
    if (!(Test-Path -LiteralPath $srcFile)) {
      throw "Missing required assist runtime artifact: $srcFile"
    }
    $actualSha = Digest $srcFile
    if (!$art.sha256 -or $actualSha -ne $art.sha256.ToLowerInvariant()) {
      throw "Assist artifact SHA-256 mismatch for $($art.path)"
    }
    Copy-Item -LiteralPath $srcFile -Destination (Join-Path $assistStage $art.path)
    $assistArtifacts[$art.path] = $actualSha
  }
} elseif ($RequireAssistBuilt) {
  throw "Assist component is not built (build_status=$assistStatus). Complete offline build first or omit -RequireAssistBuilt."
}

$extraTauriConfig = Join-Path $out 'tauri-assist-override.json'
$bundleResources = [ordered]@{
  'tools/pdfium.dll' = 'tools/pdfium.dll'
  'tools/PDFium-LICENSE.txt' = 'tools/PDFium-LICENSE.txt'
  'tools/PDFium-VERSION.txt' = 'tools/PDFium-VERSION.txt'
  (Join-Path $assistStage 'manifest.json') = 'resources/assist/manifest.json'
  $assistConfigPath = 'resources/assist/assist-runtime-config.json'
}
if ($ca) {
  $bundleResources[(Join-Path $assistStage 'enterprise-ca.crt')] = 'resources/assist/enterprise-ca.crt'
}
foreach ($rel in $assistArtifacts.Keys) {
  $bundleResources[(Join-Path $assistStage $rel)] = "resources/assist/$rel"
}
$webview2Sha = $null
$windowsBundleOverride = [ordered]@{}
if ($WebView2InstallerPath) {
  $wv2 = (Get-Item -LiteralPath $WebView2InstallerPath -ErrorAction Stop).FullName
  $webview2Sha = Digest $wv2
  $windowsBundleOverride['webviewInstallMode'] = [ordered]@{
    type = 'offlineInstaller'
    path = $wv2
  }
}
$overrideObj = [ordered]@{
  bundle = [ordered]@{
    resources = $bundleResources
  }
}
if ($windowsBundleOverride.Count -gt 0) {
  $overrideObj.bundle['windows'] = $windowsBundleOverride
}
$overrideObj | ConvertTo-Json -Depth 10 | Set-Content -Encoding UTF8 -LiteralPath $extraTauriConfig

$old = @{}
foreach ($name in 'CARGO_TARGET_DIR','SHANGHENG_DEFAULT_SERVER_URL','SHANGHENG_SITE_CA_PATH','SHANGHENG_UPDATER_PUBKEY_PATH','SHANGHENG_VERIFY_ORIGIN') {
  $old[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
Push-Location $desktop
try {
  $env:CARGO_TARGET_DIR = Join-Path $out 'target'
  $env:SHANGHENG_DEFAULT_SERVER_URL = $ServerUrl
  $env:SHANGHENG_SITE_CA_PATH = $ca
  $env:SHANGHENG_UPDATER_PUBKEY_PATH = $key
  $target = 'x86_64-pc-windows-msvc'
  & cargo test --locked --manifest-path src-tauri/Cargo.toml --features enterprise-install --target $target --lib
  if ($LASTEXITCODE -ne 0) { throw 'Desktop unit tests failed' }
  & $cli build --ci --bundles nsis --features enterprise-install --target $target --config $extraTauriConfig '--' '--locked'
  if ($LASTEXITCODE -ne 0) { throw 'Desktop build failed' }
  $release = "$env:CARGO_TARGET_DIR\$target\release"
  $setup = @(Get-ChildItem -LiteralPath "$release\bundle\nsis" -Filter '*setup.exe' -File)
  if ($setup.Count -ne 1) { throw 'Expected one fresh NSIS installer' }
  $digest = Digest $setup[0].FullName
  $releaseExe = "$release\shangheng-si-desktop.exe"
  $expectedDigests = @((Digest $releaseExe))
  $patchedDigest = NsisPatchedDigest $releaseExe
  if ($patchedDigest) { $expectedDigests += $patchedDigest }
  $extract = Join-Path $out 'verify'
  & $zip x $setup[0].FullName '-r' '*.exe' "-o$extract" '-y' | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'Cannot inspect NSIS payload' }
  $found = @(Get-ChildItem -Recurse -LiteralPath $extract -Filter '*.exe' -File | Where-Object { $expectedDigests -contains (Digest $_.FullName) })
  if ($found.Count -ne 1) { throw 'NSIS executable does not match the release build' }
  $payload = Digest $found[0].FullName
  Probe $found[0].FullName 'http://invalid.invalid' 42
  Probe $found[0].FullName $origin 0
  $name = "ShanghengSI-$version-x64-setup.exe"
  $result = Join-Path $out $name
  Copy-Item -LiteralPath $setup[0].FullName -Destination $result
  if ((Digest $result) -ne $digest) { throw 'Installer changed during verification' }
  [ordered]@{
    version=$version; commit=$commit; origin=$origin; installer=$name
    installer_sha256=$digest; application_sha256=$payload; updater_public_key_sha256=(Digest $key)
    updates_disabled=$true
    assist_component_status=$assistStatus
    assist_manifest_sha256=(Digest $assistManifestPath)
    assist_artifacts=$assistArtifacts
    webview2_offline_sha256=$webview2Sha
    blank_profile_and_override='passed'; native_first_login='pending'; channel='manual'
  } | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 -LiteralPath "$out\private-receipt.json"
  Write-Host "Packaged EXE probe passed (assist_component_status=$assistStatus, updates_disabled=true). Native clean-account launch is still required."
} finally {
  Pop-Location
  foreach ($name in $old.Keys) { [Environment]::SetEnvironmentVariable($name, $old[$name], 'Process') }
}
