#requires -Version 7.4
# 临时自签证书只用于两个断网容器之间的内存管道，私钥及信令数据库仅存在于 tmpfs。
param([Parameter(Mandatory)][string]$Server)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$binary = (Get-Item -LiteralPath $Server).FullName
$builder = 'sha256:d077a88897d1d880948465b4a1ec0ca0f0d786c9888fe1db21721990e3f019f3'
$isolated = @('run', '--rm', '--network', 'none', '--pull=never', '--read-only', '--cap-drop=ALL',
              '--user', '10003:10003', '--tmpfs', '/tmp:uid=10003,gid=10003,mode=0700')
$cert = @'
set -eu
cd /tmp
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 1 \
  -subj /CN=localhost -addext subjectAltName=IP:127.0.0.1 \
  -keyout api.crossdesk.cn.key -out api.crossdesk.cn_bundle.crt
tar cf - api.crossdesk.cn.key api.crossdesk.cn_bundle.crt
'@
$test = @'
set -eu
cd /var/lib/crossdesk
mkdir certs db
tar xf - -C certs
export NODE_EXTRA_CA_CERTS=/var/lib/crossdesk/certs/api.crossdesk.cn_bundle.crt
export CROSSDESK_ICE_SERVERS='[]'
exec node /test/once-loopback.mjs
'@
# Windows 检出会把 ps1 换行改为 CRLF，传给两个 Linux shell 的命令都按 LF 发送。
$cert = $cert.ReplaceLineEndings("`n")
$test = $test.ReplaceLineEndings("`n")
docker @isolated $builder sh -c $cert |
    docker @isolated -i --tmpfs /var/lib/crossdesk:uid=10003,gid=10003,mode=0700 --tmpfs /var/log/crossdesk:uid=10003,gid=10003,mode=0700 -v "${binary}:/test/server:ro" -v "$PSScriptRoot/once-loopback.mjs:/test/once-loopback.mjs:ro" node:24.14.1-slim sh -c $test
