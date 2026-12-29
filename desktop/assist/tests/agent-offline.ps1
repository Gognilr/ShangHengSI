#requires -Version 7.4
# 真实程序的离线入口。仅核对元数据和未授权退出，不构造有效会话。
param([Parameter(Mandatory)][string]$Agent)
$ErrorActionPreference = 'Stop'
$assist = Split-Path $PSScriptRoot
$expected = (Get-Content -LiteralPath "$assist\manifest.json" -Raw | ConvertFrom-Json).component_version

function Invoke-OfflineAgent([string]$Mode, [int]$ExpectedExit, [string]$InputLine = '') {
    $process = [Diagnostics.Process]::new()
    $info = $process.StartInfo
    $info.FileName = (Get-Item -LiteralPath $Agent).FullName
    $info.WorkingDirectory = $assist
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.StandardOutputEncoding = [Text.Encoding]::UTF8
    foreach ($arg in '--mode', $Mode, '--config', "$assist\config.template.json") {
        $info.ArgumentList.Add($arg)
    }
    try {
        [void]$process.Start()
        if ($InputLine) { $process.StandardInput.WriteLine($InputLine) }
        $process.StandardInput.Close()
        $output = $process.StandardOutput.ReadToEndAsync()
        if (!$process.WaitForExit(10000)) { $process.Kill(); throw "$Mode 超时" }
        if ($process.ExitCode -ne $ExpectedExit) { throw "$Mode 退出码异常 $($process.ExitCode)" }
        Write-Host "$Mode exit=$ExpectedExit"
        $output.Result.Trim()
    } finally {
        $process.Dispose()
    }
}

$result = Invoke-OfflineAgent probe 0 | ConvertFrom-Json
if ($result.protocol -ne 2 -or @($result.modes).Count -ne 1 -or $result.modes[0] -ne 'view_only' -or
    $null -eq $result.extras -or $result.extras.Count -ne 0 -or $result.topology_version -notmatch '^[0-9a-f]{64}$' -or $result.type -ne 'probe_result' -or !$result.available -or $result.component_version -ne $expected -or
    !$result.displays.Count -or ($result.displays | Where-Object { !$_.screen_id -or !$_.width -or !$_.height })) {
    throw '请更新协助组件，探针版本、能力或显示器元数据不一致'
}
Write-Host "探针版本 $expected，显示器数 $($result.displays.Count)"
if (Invoke-OfflineAgent session 15) { throw '未发送命令时存在多余事件' }
$denied = Invoke-OfflineAgent session 10 '{"type":"start_session"}' | ConvertFrom-Json
if ($denied.type -ne 'error' -or !$denied.fatal) { throw '未拒绝不完整申请' }
