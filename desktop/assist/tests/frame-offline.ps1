#requires -Version 7.4
param(
    [Parameter(Mandatory)][string]$Build,
    [string]$ViewerDirectory,
    [switch]$RestoreOnly,
    [string]$Packages = "$env:LOCALAPPDATA\.xmake\packages",
    [string]$VisualStudio = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\2022\BuildTools"
)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$upstream = Join-Path (Split-Path $PSScriptRoot) 'upstream'
$Build = (Resolve-Path -LiteralPath $Build).Path
$includes = foreach ($folder in 'api','common','frame','media','media\resolution_adapter','log','shared') {
    "/I$Build\minirtc\src\$folder"
}
$includes += Get-Content -LiteralPath "$upstream\windows-includes.txt" | ForEach-Object { "/I$Packages\$_" }
$libs = foreach ($line in Get-Content -LiteralPath "$upstream\windows-libs.lock") {
    if ($line -match '/(openh264|yuv)\.lib$') {
        $sha, $path = $line -split '  ', 2
        if ((Get-FileHash -LiteralPath "$Packages\$path").Hash -ne $sha) { throw $path }
        "$Packages\$path"
    }
}
Import-Module "$VisualStudio\Common7\Tools\Microsoft.VisualStudio.DevShell.dll"
Enter-VsDevShell -VsInstallPath $VisualStudio -SkipAutomaticLocation -DevCmdArguments '-arch=amd64 -host_arch=amd64'
Push-Location -LiteralPath $Build
try {
    cl.exe /nologo /MT /utf-8 /EHsc /O2 /std:c++17 /DNOMINMAX /DWIN32_LEAN_AND_MEAN /DUNICODE /D_UNICODE $includes "$PSScriptRoot\frame-offline.cpp" /link "$Build\minirtc\build\windows\x64\release\minirtc.lib" $libs gdi32.lib user32.lib winmm.lib
    if ($RestoreOnly) {
        & "$Build\frame-offline.exe" --restore $Build
    } elseif ($ViewerDirectory) {
        & "$Build\frame-offline.exe" $ViewerDirectory
    } else {
        & "$Build\frame-offline.exe"
    }
} finally {
    Pop-Location
}
