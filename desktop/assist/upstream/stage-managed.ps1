#requires -Version 7.4
# 两个通道共用已核过的原生组件与信令摘要。只修改本轮输出清单，不复制旧配置或证书。
[CmdletBinding()]
param(
    [Parameter(Mandatory)]$Manifest,
    [Parameter(Mandatory)][string]$SourceRoot,
    [Parameter(Mandatory)][string]$Server,
    [Parameter(Mandatory)][string]$Stage,
    [Parameter(Mandatory)][bool]$Isolated
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$agentSha = 'ff22dd20d223167fa4988140d767b12c495f357fdaba8befae25fcac5f96927f'
$serverSha = '9823fcafb9d446ed6c6c0e381a0d94b97edbf6cb4c0b41bc43c34ba669175b3b'
if ((Get-FileHash -LiteralPath $Server).Hash -ne $serverSha) { throw '信令与 RA2-02 重建件不符' }
if ($Manifest.component_version -cne '0.2.1-ra2' -or $Manifest.artifacts.Count -ne 1 -or
    $Manifest.artifacts[0].path -cne 'shangheng-assist-agent.exe') {
    throw '受管组件与固定版本不匹配'
}
$roots = @{}
foreach ($item in $Manifest.upstream.PSObject.Properties) {
    $rev = $item.Value.commit
    $dir = Join-Path $SourceRoot "$($item.Name)-$($rev.Substring(0,8))"
    $head = git -C $dir rev-parse HEAD
    if ($LASTEXITCODE -or $head -ne $rev) { throw "上游提交不符 $($item.Name)" }
    git -C $dir diff --quiet HEAD --
    if ($LASTEXITCODE) { throw "上游有未提交修改 $($item.Name)" }
    $roots[$item.Name] = $dir
    Copy-Item -LiteralPath "$dir\LICENSE" -Destination "$Stage\$($item.Name)-LICENSE.txt"
}
if ((git -C $roots.crossdesk rev-parse HEAD:deps/submodules/minirtc) -ne $Manifest.upstream.minirtc.commit) {
    throw 'MiniRTC gitlink 与清单不符'
}
$rtc = $roots.minirtc
Copy-Item -LiteralPath "$rtc\THIRD_PARTY_NOTICES.md" -Destination $Stage
Copy-Item -LiteralPath "$rtc\thirdparty\webrtc\LICENSE" -Destination "$Stage\webrtc-LICENSE.txt"
Copy-Item -LiteralPath "$rtc\thirdparty\webrtc\PATENTS" -Destination "$Stage\webrtc-PATENTS.txt"
Copy-Item -LiteralPath "$rtc\src\inih\LICENSE" -Destination "$Stage\inih-LICENSE.txt"
Copy-Item -LiteralPath "$PSScriptRoot\windows-sources.csv","$PSScriptRoot\windows-libs.lock","$PSScriptRoot\..\README.md" -Destination $Stage
$Manifest.build_status = 'ready'
$Manifest.build_status_reason = if ($Isolated) { '仅供本机隔离测试，禁止分发。' } else { '默认仅查看，按本次员工确认开放操作和附加项。' }
$Manifest.artifacts[0].status = 'ready'
$Manifest.artifacts[0].sha256 = $agentSha
$Manifest | Add-Member -NotePropertyName isolated_test_only -NotePropertyValue $Isolated
$Manifest | Add-Member -NotePropertyName signaling_sha256 -NotePropertyValue $serverSha
