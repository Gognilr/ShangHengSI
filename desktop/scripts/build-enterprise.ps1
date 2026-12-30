# 只有 -UpdateChannel 且实包自检通过时才输出 Windows 更新目录接受的文件名。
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
  [switch]$UpdateChannel,
  [switch]$IsolatedAssistTest,
  [string]$AssistSourceRoot,
  [string]$AssistServerPath,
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
$isolatedRoot = Join-Path $desktop 'assist\runtime\.ra2-02\ra2-10'
$features = if ($UpdateChannel) { 'enterprise-defaults' } else { 'enterprise-install' }
if ($UpdateChannel) {
  if ($PSVersionTable.PSVersion -lt [version]'7.4') { throw '正式更新包需要 PowerShell 7.4 或以上' }
  if ($WebView2InstallerPath) { throw '更新通道沿用已安装的 WebView2，不能指定其他安装器' }
  $RequireAssistBuilt = $true
  if (!$AssistRuntimeDir) { $AssistRuntimeDir = Join-Path $desktop 'assist\runtime\release' }
  if (!$AssistServerPath) { $AssistServerPath = Join-Path $AssistRuntimeDir 'crossdesk-server-linux-amd64' }
  if (!$AssistSourceRoot) { $AssistSourceRoot = "$repo-assist-sources" }
  if (!$IsolatedAssistTest) {
    if (!$ca -or $AssistSignalingUrl -cnotmatch '^wss://[^/\\?#@\s]+/ws/signal$') {
      throw '正式更新包必须指定站点公开根证书与内网 wss://主机[:端口]/ws/signal'
    }
    $gateway = [Uri]$AssistSignalingUrl
    if ($uri.IsLoopback -or $gateway.IsLoopback -or $gateway.Port -eq 0 -or
        $gateway.Host -eq 'assist.internal.example' -or $AssistAllowedCidrs -match '^127\.' -or
        (Get-FileHash -LiteralPath $key).Hash -eq '4d327fdb7018d4bd49fa588a7932fbf764e7779a921c6f4586b0026b2d57909a' -or
        (Get-FileHash -LiteralPath $ca).Hash -eq '3f8b333309456d7de745c7ddf5a16c8933ab30bea12860f609f93871aeeb5e96') {
      throw '正式更新包禁止使用回环、示例网关或 RA2 隔离测试用的证书和公钥'
    }
  }
}
if ($IsolatedAssistTest) {
  if ($PSVersionTable.PSVersion -lt [version]'7.4' -or !$RequireAssistBuilt -or !$AssistRuntimeDir -or
      !$AssistServerPath -or !$AssistSourceRoot -or !$ca -or $WebView2InstallerPath -or
      $origin -cne 'https://127.0.0.1:8444' -or (Split-Path $out) -ne $isolatedRoot) {
    throw 'RA2-10 仅使用独立测试目录、回环地址、测试公开根、锁定实物和预装 WebView2'
  }
  $AssistSignalingUrl = 'wss://127.0.0.1:8445/ws/signal'
  $AssistAllowedCidrs = @('127.0.0.0/8')
} elseif ($out.StartsWith($repo + '\', [StringComparison]::OrdinalIgnoreCase)) {
  throw 'Choose a fresh private staging directory outside the repository'
}
if (Test-Path -LiteralPath $out) { throw 'Choose a fresh staging directory' }
$commit = git -C $repo rev-parse HEAD
if ($LASTEXITCODE -ne 0) { throw 'Missing source commit' }
$dirty = git -C $repo status --porcelain '--' desktop deploy/assist backend/app/assist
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
function Probe([string]$file, [string]$expected, [int]$code, [string]$check = '--check-enterprise-default') {
  $env:SHANGHENG_VERIFY_ORIGIN = $expected
  $start = [System.Diagnostics.ProcessStartInfo]::new()
  $start.FileName = $file
  $start.Arguments = $check
  $start.WorkingDirectory = Split-Path $file
  $start.UseShellExecute = $false
  $child = [System.Diagnostics.Process]::Start($start)
  try {
    if (!$child.WaitForExit(30000)) { $child.Kill(); throw 'Self-test timed out' }
    if ($child.ExitCode -ne $code) { throw "$check 实包自检失败，实际 $($child.ExitCode)，预期 $code" }
    Write-Host "$check exit=$($child.ExitCode)"
  } finally { $child.Dispose() }
}

$null = New-Item -ItemType Directory -Path $out

# 用锁定的原生实物重新装配，只在本次输出目录生成配置、证书和带摘要的清单。
$assistDir = Join-Path $desktop 'assist'
$assistManifestPath = Join-Path $assistDir 'manifest.json'
$assistManifest = Get-Content -Raw -Encoding UTF8 -LiteralPath $assistManifestPath | ConvertFrom-Json
$assistStage = Join-Path $out 'assist-stage'
$null = New-Item -ItemType Directory -Path $assistStage
if ($IsolatedAssistTest -or $UpdateChannel) {
  & "$assistDir\upstream\stage-managed.ps1" -Manifest $assistManifest -SourceRoot $AssistSourceRoot -Server $AssistServerPath -Stage $assistStage -Isolated ([bool]$IsolatedAssistTest)
}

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
  $assistTpl.signaling.trusted_ca_pem_path = 'enterprise-ca.crt'
}
$assistTpl | ConvertTo-Json -Depth 10 | Set-Content -Encoding UTF8 -LiteralPath $assistConfigPath

$assistStatus = [string]$assistManifest.build_status
$assistArtifacts = @{}
$runtimeSource = if ($AssistRuntimeDir) { (Get-Item -LiteralPath $AssistRuntimeDir -ErrorAction Stop).FullName } else { Join-Path $assistDir 'runtime' }
if ($assistStatus -eq 'ready') {
  if (!$ca -or !$AssistSignalingUrl) { throw '启用协助必须提供信令地址和公开根证书' }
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
  foreach ($rel in 'assist-runtime-config.json','enterprise-ca.crt') {
    $sha = Digest (Join-Path $assistStage $rel)
    $assistManifest.artifacts += [pscustomobject]@{path=$rel; required=$true; status='ready'; sha256=$sha}
    $assistArtifacts[$rel] = $sha
  }
} elseif ($RequireAssistBuilt) {
  throw "Assist component is not built (build_status=$assistStatus). Complete offline build first or omit -RequireAssistBuilt."
}
$stagedManifest = Join-Path $assistStage 'manifest.json'
$assistManifest | ConvertTo-Json -Depth 10 | Set-Content -Encoding UTF8 -LiteralPath $stagedManifest
if ($assistStatus -eq 'ready') {
  $protocol = Get-Content -Raw -Encoding UTF8 -LiteralPath "$assistDir\protocol.json" | ConvertFrom-Json
  $scope = $protocol.shell_to_agent_commands.start_session.field_constraints
  if ($protocol.schema_version -ne $assistManifest.schema_version -or $scope.protocol -ne 2 -or
      ($scope.granted_mode -join ',') -cne 'view_only,control' -or
      ($scope.extras -join ',') -cne 'clipboard,files,system_audio,microphone,display_settings' -or
      !$scope.displays -or !$assistManifest.enforced_capabilities.require_employee_grant -or
      $assistManifest.enforced_capabilities.default_mode -cne 'view_only' -or
      $assistManifest.enforced_capabilities.default_extras.Count -ne 0) {
    throw '受管协议版本或授权范围不匹配'
  }
  & python -B "$assistDir\validator.py" --manifest $stagedManifest --config $assistConfigPath --runtime-dir $assistStage --require-built
  if ($LASTEXITCODE) { throw '协助装配校验失败' }
}

$extraTauriConfig = Join-Path $out 'tauri-assist-override.json'
$bundleResources = [ordered]@{
  # Tauri 合并覆盖配置时删除默认占位清单，保留 tools/ 原有映射。
  '../assist/manifest.json' = $null
}
foreach ($file in Get-ChildItem -LiteralPath $assistStage -File) {
  $bundleResources[$file.FullName] = "resources/assist/$($file.Name)"
}
$webview2Sha = $null
$windowsBundleOverride = [ordered]@{}
if ($IsolatedAssistTest -or $UpdateChannel) {
  $windowsBundleOverride['webviewInstallMode'] = @{type='skip'}
} elseif ($WebView2InstallerPath) {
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
if ($IsolatedAssistTest) {
  $overrideObj['identifier'] = 'com.shangheng.si.ra2test'
  $overrideObj['productName'] = '商衡SI-RA2-10-隔离测试'
}
$overrideObj | ConvertTo-Json -Depth 10 | Set-Content -Encoding UTF8 -LiteralPath $extraTauriConfig

$old = @{}
foreach ($name in 'CARGO_TARGET_DIR','CARGO_NET_OFFLINE','SHANGHENG_DEFAULT_SERVER_URL','SHANGHENG_SITE_CA_PATH','SHANGHENG_UPDATER_PUBKEY_PATH','SHANGHENG_VERIFY_ORIGIN','SHANGHENG_VERIFY_VERSION','SHANGHENG_VERIFY_UPDATER_SHA256','RA2_PACKAGE_ROOT','RA2_WINDOW_DIR') {
  $old[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
}
Push-Location $desktop
try {
  $env:CARGO_TARGET_DIR = Join-Path $out 'target'
  $env:SHANGHENG_DEFAULT_SERVER_URL = $ServerUrl
  $env:SHANGHENG_SITE_CA_PATH = $ca
  $env:SHANGHENG_UPDATER_PUBKEY_PATH = $key
  $env:SHANGHENG_VERIFY_VERSION = $version
  $env:SHANGHENG_VERIFY_UPDATER_SHA256 = Digest $key
  $target = 'x86_64-pc-windows-msvc'
  if ($IsolatedAssistTest -or $UpdateChannel) {
    $env:CARGO_NET_OFFLINE = 'true'
    if ($IsolatedAssistTest) { $env:CARGO_TARGET_DIR = Join-Path $desktop 'src-tauri\target\ra2-package' }
    $nsis = Join-Path $env:LOCALAPPDATA 'tauri\NSIS'
    $plugin = Join-Path $nsis 'Plugins\x86-unicode\additional\nsis_tauri_utils.dll'
    if ((& $cli --version) -ne 'tauri-cli 2.11.4' -or !(Test-Path -LiteralPath "$nsis\makensis.exe") -or
        (Get-FileHash -LiteralPath $plugin -Algorithm SHA1).Hash -ne '75197FEE3C6A814FE035788D1C34EAD39349B860') {
      throw '缺少对应版本的离线 Tauri 和 NSIS 工具'
    }
  }
  if (!$IsolatedAssistTest) {
    & cargo test --locked --manifest-path src-tauri/Cargo.toml --features $features --target $target --lib
    if ($LASTEXITCODE -ne 0) { throw 'Desktop unit tests failed' }
  }
  $buildStarted = [DateTime]::UtcNow
  & $cli build --ci --bundles nsis --features $features --target $target --config $extraTauriConfig '--' '--locked'
  if ($LASTEXITCODE -ne 0) { throw 'Desktop build failed' }
  $release = "$env:CARGO_TARGET_DIR\$target\release"
  $setup = @(Get-ChildItem -LiteralPath "$release\bundle\nsis" -Filter '*setup.exe' -File |
    Where-Object { $_.LastWriteTimeUtc -ge $buildStarted })
  if ($setup.Count -ne 1) { throw 'Expected one fresh NSIS installer' }
  $digest = Digest $setup[0].FullName
  $releaseExe = "$release\shangheng-si-desktop.exe"
  $expectedDigests = @((Digest $releaseExe))
  $patchedDigest = NsisPatchedDigest $releaseExe
  if ($patchedDigest) { $expectedDigests += $patchedDigest }
  $extract = Join-Path $out 'verify'
  & $zip x $setup[0].FullName "-o$extract" '-y' | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'Cannot inspect NSIS payload' }
  $found = @(Get-ChildItem -Recurse -LiteralPath $extract -Filter '*.exe' -File | Where-Object { $expectedDigests -contains (Digest $_.FullName) })
  if ($found.Count -ne 1) { throw 'NSIS executable does not match the release build' }
  $payload = Digest $found[0].FullName
  $root = $found[0].DirectoryName
  $resourceHashes = [ordered]@{}
  foreach ($file in Get-ChildItem -LiteralPath $assistStage -File) {
    $rel = "resources/assist/$($file.Name)"
    $resourceHashes[$rel] = Digest (Join-Path $root $rel)
    if ($resourceHashes[$rel] -ne (Digest $file.FullName)) { throw "协助资源与实包不符 $rel" }
  }
  foreach ($rel in 'tools/pdfium.dll','tools/PDFium-LICENSE.txt','tools/PDFium-VERSION.txt') {
    $resourceHashes[$rel] = Digest (Join-Path $root $rel)
    if ($resourceHashes[$rel] -ne (Digest "$desktop\src-tauri\$rel")) { throw "桌面资源与实包不符 $rel" }
  }
  Probe $found[0].FullName 'http://invalid.invalid' 42
  Probe $found[0].FullName $origin 0
  $name = "ShanghengSI-$version-MANUAL-x64-setup.exe"
  $channel = 'manual'
  if ($UpdateChannel) {
    Probe $found[0].FullName $origin 0 '--check-update-bundle'
    $name = "ShanghengSI-$version-x64-setup.exe"
    $channel = 'update'
  }
  if ($IsolatedAssistTest) {
    $channel = 'isolated-test-only'
    $name = "ShanghengSI-$version-RA2-10-UNSIGNED-TEST-x64-setup.exe"
    $env:RA2_PACKAGE_ROOT = $root
    $env:RA2_WINDOW_DIR = (New-Item -ItemType Directory -Path "$out\windows").FullName
    $checks = @('isolated_enterprise_payload','enterprise_feature_disables_app_updates_flag','employee_windows')
    if ($UpdateChannel) { $checks += @('update::tests::','update_gate::tests::') }
    & cargo test --offline --locked --release --manifest-path src-tauri/Cargo.toml --features $features --target $target --lib --test assist_bundle '--' @checks --include-ignored --test-threads=1
    if ($LASTEXITCODE -ne 0) { throw '隔离实包或原生窗口验证失败' }
    $missingShell = Join-Path $out "missing\$($found[0].Name)"
    Copy-Item -LiteralPath $found[0].FullName -Destination $missingShell
    Probe $missingShell $origin 0
    if ($UpdateChannel) { Probe $missingShell $origin 42 '--check-update-bundle' }
  }
  $result = Join-Path $out $name
  Copy-Item -LiteralPath $setup[0].FullName -Destination $result
  if ((Digest $result) -ne $digest) { throw 'Installer changed during verification' }
  [ordered]@{
    version=$version; commit=$commit; origin=$origin; installer=$name
    installer_sha256=$digest; application_sha256=$payload; updater_public_key_sha256=(Digest $key)
    updates_disabled=(!$UpdateChannel)
    assist_component_status=$assistStatus
    assist_manifest_sha256=(Digest $stagedManifest)
    assist_protocol_sha256=(Digest "$assistDir\protocol.json")
    assist_component_version=$assistManifest.component_version
    assist_schema=$assistManifest.schema_version
    assist_signaling_sha256=$(if ($IsolatedAssistTest -or $UpdateChannel) { $assistManifest.signaling_sha256 })
    resources_sha256=$resourceHashes
    assist_artifacts=$assistArtifacts
    webview2_offline_sha256=$webview2Sha
    blank_profile_and_override='passed'; native_first_login='pending'; channel=$channel
  } | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 -LiteralPath "$out\private-receipt.json"
  Write-Host "实包自检通过 (channel=$channel, assist_component_status=$assistStatus, updates_disabled=$(!$UpdateChannel))。全新账户首次登录仍需现场确认。"
} finally {
  Pop-Location
  foreach ($name in $old.Keys) { [Environment]::SetEnvironmentVariable($name, $old[$name], 'Process') }
}
