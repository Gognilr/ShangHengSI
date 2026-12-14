# Enterprise manual installer only. The receipt and staging directory stay private.
[CmdletBinding()]
param(
  [Parameter(Mandatory)][string]$ServerUrl,
  [Parameter(Mandatory)][string]$UpdaterPublicKeyPath,
  [Parameter(Mandatory)][string]$TauriCli,
  [Parameter(Mandatory)][string]$OutDir,
  [string]$SiteCaPath,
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
  & $cli build --ci --bundles nsis --features enterprise-install --target $target '--' '--locked'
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
    blank_profile_and_override='passed'; native_first_login='pending'; channel='manual'
  } | ConvertTo-Json | Set-Content -Encoding UTF8 -LiteralPath "$out\private-receipt.json"
  Write-Host 'Packaged EXE probe passed. Native clean-account launch is still required.'
} finally {
  Pop-Location
  foreach ($name in $old.Keys) { [Environment]::SetEnvironmentVariable($name, $old[$name], 'Process') }
}
