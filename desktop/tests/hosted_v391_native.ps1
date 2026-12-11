# 临时验收分支：执行真实构建及回环测试，不打包，不访问现场。
$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:GITHUB_ACTIONS -ne 'true' -or !$IsWindows) {
    throw 'Only the disposable hosted Windows runner is supported.'
}
$env:SHSI_WIN_FIXTURE = '1'
$ev = Join-Path $env:RUNNER_TEMP shsi-win-evidence
$fixture = New-Item -ItemType Directory -Force (Join-Path $env:RUNNER_TEMP shsi-win-local)
$source = (Resolve-Path candidate).Path
$scripts = $PSScriptRoot
function Recorded([string]$name, [scriptblock]$command) {
    & $command 2>&1 | Tee-Object (Join-Path $ev "$name.log")
    $rc = $LASTEXITCODE
    $rc | Set-Content (Join-Path $ev "$name.exit")
    if ($rc -ne 0) { throw "$name exited $rc" }
}
npm --prefix "$source/frontend" ci --include=dev
if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed.' }
Recorded 'frontend-build' { npm --prefix "$source/frontend" run build }
# 只编入每次重新生成的合成根公开证书、127.0.0.1 服务，不改系统根证书信任。
$ssl = (Get-Command openssl.exe -ErrorAction SilentlyContinue).Source
if (!$ssl) { $ssl = "$env:ProgramFiles/Git/usr/bin/openssl.exe" }
& $ssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=SHSI-V391-QA -keyout "$fixture/ca.key" -out "$fixture/ca.pem" '-addext' 'basicConstraints=critical,CA:TRUE' '-addext' 'keyUsage=critical,keyCertSign,cRLSign' 2>$null
if ($LASTEXITCODE -ne 0) { throw 'Fixture root generation failed.' }
& $ssl req -new -newkey rsa:2048 -nodes -subj /CN=127.0.0.1 -keyout "$fixture/leaf.key" -out "$fixture/leaf.csr" 2>$null
if ($LASTEXITCODE -ne 0) { throw 'Fixture leaf generation failed.' }
@('basicConstraints=critical,CA:FALSE','keyUsage=critical,digitalSignature,keyEncipherment','extendedKeyUsage=serverAuth','subjectAltName=IP:127.0.0.1') | Set-Content "$fixture/leaf.ext" -Encoding ascii
& $ssl x509 -req -days 2 -in "$fixture/leaf.csr" -CA "$fixture/ca.pem" -CAkey "$fixture/ca.key" -CAcreateserial -out "$fixture/leaf.pem" -extfile "$fixture/leaf.ext" 2>$null
if ($LASTEXITCODE -ne 0) { throw 'Fixture leaf signing failed.' }
$env:SHANGHENG_DEFAULT_SERVER_URL = 'https://127.0.0.1:48231'
$env:SHANGHENG_SITE_CA_PATH = "$fixture/ca.pem"
try {
    Recorded 'native-build' { cargo build --locked --manifest-path "$source/desktop/src-tauri/Cargo.toml" }
} finally {
    Remove-Item Env:SHANGHENG_DEFAULT_SERVER_URL, Env:SHANGHENG_SITE_CA_PATH
}
node "$scripts/hosted_v391_native.cjs" "$source" "$fixture" "$ev" 2>&1 | Tee-Object "$ev/native-probe.log"
$probeExit = $LASTEXITCODE
$probeExit | Set-Content "$ev/native-probe.exit"
if ($probeExit -ne 0) { exit $probeExit }
