#requires -Version 7.4
param([switch]$Multi, [switch]$Media, [Parameter(Mandatory)][string]$SourceRoot, [Parameter(Mandatory)][string]$Output,
    [string]$Packages = "$env:LOCALAPPDATA\.xmake\packages",
    [string]$VisualStudio = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\2022\BuildTools")
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$assist = Split-Path $PSScriptRoot
$client = (Get-Content -LiteralPath "$assist\manifest.json" -Raw | ConvertFrom-Json).upstream.crossdesk.commit
$desk = Join-Path $SourceRoot "crossdesk-$($client.Substring(0,8))"
$json = Join-Path $Packages (Get-Content "$assist\upstream\windows-includes.txt" | Where-Object { $_ -like '*/nlohmann_json/*' })
Import-Module "$VisualStudio\Common7\Tools\Microsoft.VisualStudio.DevShell.dll"
Enter-VsDevShell -VsInstallPath $VisualStudio -SkipAutomaticLocation -DevCmdArguments '-arch=amd64 -host_arch=amd64'
$dir = (New-Item -ItemType Directory -Path $Output).FullName
Push-Location -LiteralPath $dir
$oldTmp,$oldTemp = $env:TMP,$env:TEMP
try {
    $env:TMP = $env:TEMP = $dir
    & "$assist\upstream\clipboard-build.ps1" -Desk $desk -Json $json
    $yuv = Join-Path $Packages (Get-Content "$assist\upstream\windows-includes.txt" | Where-Object { $_ -like '*/libyuv/*' })
    cl.exe /nologo /MT "/I$yuv" /utf-8 /EHsc /O2 /std:c++17 /DNOMINMAX /DWIN32_LEAN_AND_MEAN /DUNICODE /D_UNICODE "/I$json" "/I$desk\libs\wire\include" "$PSScriptRoot\clipboard-offline.cpp" /link file_transfer.obj clipboard_bridge.obj clipboard_file_transfer.obj clipboard_file_promise.obj user32.lib gdi32.lib shell32.lib "$yuv\..\lib\yuv.lib"
    if ($Media) {
        & "$dir\clipboard-offline.exe" $dir --media
        return
    }
    if ($Multi) {
        & "$dir\clipboard-offline.exe" $dir --multi
        return
    }
    # 仅复制既有自建查看器的虚构色卡截图到本次隔离目录。
    Copy-Item -LiteralPath "$assist\..\..\docs\proposals\si-assist-v2\reports\RA2-06\08-view.png" -Destination "$dir\sample.png"
    & "$dir\clipboard-offline.exe" $dir
    if (Get-ChildItem -LiteralPath $dir -Filter 'crossdesk-clipboard-*') { throw '本次临时文件未释放' }
} finally {
    $env:TMP,$env:TEMP = $oldTmp,$oldTemp
    Pop-Location
}
