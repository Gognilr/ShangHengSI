#requires -Version 7.4
<#
.SYNOPSIS
    仅从本地锁定源码和 xmake 离线包重建 SI-02B。输出独立于装配目录与产品清单。
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$SourceRoot,
    [string]$Packages = "$env:LOCALAPPDATA\.xmake\packages",
    [string]$VisualStudio = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\2022\BuildTools",
    [ValidateRange(1,32)][int]$Jobs = 4
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$assist = Split-Path $PSScriptRoot
$manifest = Get-Content -LiteralPath "$assist\manifest.json" -Raw | ConvertFrom-Json
$mini = $manifest.upstream.minirtc.commit
$client = $manifest.upstream.crossdesk.commit
$rtc = Join-Path $SourceRoot "minirtc-$($mini.Substring(0,8))"
$desk = Join-Path $SourceRoot "crossdesk-$($client.Substring(0,8))"
if ((git -C $desk rev-parse HEAD) -ne $client -or (git -C $rtc rev-parse HEAD) -ne $mini -or
    (git -C $desk rev-parse HEAD:deps/submodules/minirtc) -ne $mini) {
    throw '本机源码提交或 MiniRTC 子模块与锁定版本不符'
}

# 链接次序与原 link.rsp 一致。只用原预编译包，不允许按包名自动安装。
$Packages = (Resolve-Path -LiteralPath $Packages).Path
$libraries = foreach ($line in Get-Content -LiteralPath "$PSScriptRoot\windows-libs.lock") {
    $sha, $path = $line -split '  ', 2
    $lib = Join-Path $Packages $path
    if ((Get-FileHash -LiteralPath $lib).Hash -ne $sha) { throw "静态库摘要不符 $path" }
    $lib
}
$includes = foreach ($path in Get-Content -LiteralPath "$PSScriptRoot\windows-includes.txt") {
    $dir = Join-Path $Packages $path
    if (!(Test-Path -LiteralPath $dir -PathType Container)) { throw "缺少头文件目录 $path" }
    $dir.Replace('\','/')
}
$openssl = $includes | Where-Object { $_ -like '*/openssl3/*' }
$json = $includes | Where-Object { $_ -like '*/nlohmann_json/*' }
$build = Join-Path $assist "runtime\.ra2-02\win-$([guid]::NewGuid().ToString('N').Substring(0,8))"
$tree = Join-Path $build 'minirtc'
New-Item -ItemType Directory -Path $build | Out-Null
Write-Host "构建目录 $build"
git -c protocol.allow=never -c protocol.file.allow=always clone --quiet --no-local --no-checkout -c core.autocrlf=false $rtc $tree
git -C $tree checkout -q --detach $mini
git -C $tree apply --whitespace=error-all "$PSScriptRoot\minirtc-si02b.patch"

# 只在构建副本替换包解析段。保留上游的目标、源文件、平台选项和警告策略。
$project = Join-Path $tree 'xmake.lua'
$lua = [IO.File]::ReadAllText($project)
$start = $lua.IndexOf('if is_plat("windows") then')
$end = $lua.IndexOf('includes("thirdparty")')
if ($start -lt 0 -or $end -le $start) { throw 'MiniRTC 工程结构已变更' }
$local = @'
set_policy("network.mode", "private")
add_defines("ASIO_STANDALONE", "_WEBSOCKETPP_CPP11_STL_", "RTC_ENABLE_WEBSOCKET=0",
    "RTC_STATIC", "LIBXML_STATIC", "FFI_STATIC_BUILD", "PCRE2_CODE_UNIT_WIDTH=8",
    "PCRE2_STATIC", "ssize_t=int", "NGHTTP2_STATICLIB", "PSL_STATIC")
'@
$local += ($includes | ForEach-Object { "`nadd_sysincludedirs([[$_]])" }) -join ''
[IO.File]::WriteAllText($project, $lua.Substring(0,$start) + $local + $lua.Substring($end + 'includes("thirdparty")'.Length))

Push-Location -LiteralPath $tree
try {
    xmake f -c -p windows -a x64 -m release --vs=2022 --ccache=n --require=n
    xmake b -j $Jobs minirtc
    Import-Module "$VisualStudio\Common7\Tools\Microsoft.VisualStudio.DevShell.dll"
    Enter-VsDevShell -VsInstallPath $VisualStudio -SkipAutomaticLocation -DevCmdArguments '-arch=amd64 -host_arch=amd64'
    Set-Location -LiteralPath $build
    $sources = Get-ChildItem -LiteralPath "$PSScriptRoot\agent" -Filter '*.cpp' -File | Sort-Object Name
    $objects = foreach ($source in $sources) { Join-Path $build "$($source.BaseName).obj" }
    & "$PSScriptRoot\clipboard-build.ps1" -Desk $desk -Json $json
    $objects += 'file_transfer.obj','clipboard_bridge.obj','clipboard_file_transfer.obj','clipboard_file_promise.obj'
    $platform = "$desk\apps\desktop\src\platform"
    $native = @("/I$platform\windows\screen_capturer", "/I$platform\windows\input", "/I$platform\common\input",
                "/I$platform\windows", "/I$platform\windows\virtual_display", "/I$platform\common", "/I$platform\..\common",
                "/I$platform\..\tools", "/I$desk\libs\controller\include", "/I$($includes | Where-Object { $_ -like '*/libyuv/*' })")
    $native += "/I$PSScriptRoot\agent", "/I$platform\..", "/I$platform\..\speaker_capturer", "/I$platform\windows\speaker_capturer"
    $native += "/I$platform\..\gui"
    $modules = 'clipboard_image','clipboard_file_offer','drop_directory','speaker_capturer\process_audio_loopback'
    $files = $modules | ForEach-Object { "$platform\windows\$_.cpp" }
    $objects += $modules | ForEach-Object { (Split-Path $_ -Leaf) + '.obj' }
    # 545db6a8 将剪贴板操作与监听、DPI 与驱动安装写在同一翻译单元。只取原版所需函数，不链接监听或驱动安装。
    $clip = Get-Content -LiteralPath "$platform\windows\clipboard.cpp"
    $dpi = Get-Content -LiteralPath "$platform\windows\virtual_display\vdd_display.cpp"
    if ($clip[189] -ne 'namespace platform {' -or $dpi[728] -notlike 'std::string ManagedVddKey*' -or
        (git -C $desk status --porcelain -- apps/desktop/src/platform/windows)) { throw '原版 Windows 源码不符' }
    $clip[0..34]+$clip[45..188]+'}' | Set-Content -LiteralPath "$build\clipboard_scope.cpp" -Encoding utf8
    $dpi[0..230]+$dpi[290..298]+'}'+$dpi[514..569]+$dpi[589..602]+$dpi[647..657]+$dpi[663..696]+$dpi[726..738]+'}' |
        Set-Content -LiteralPath "$build\display_scope.cpp" -Encoding utf8
    $files += "$build\clipboard_scope.cpp","$build\display_scope.cpp","$platform\..\common\private_file.cpp","$platform\..\gui\runtime\display_resolution_restoration.cpp"
    $objects += 'clipboard_scope.obj','display_scope.obj','private_file.obj','display_resolution_restoration.obj'
    cl.exe /nologo /c /std:c++20 /Zc:char8_t- /Gy $native /O2 /MT /EHsc /utf-8 /W3 /DUNICODE /D_UNICODE /DNOMINMAX /DWIN32_LEAN_AND_MEAN /DASIO_STANDALONE "/I$tree\src\api" "/I$json" "/I$openssl" "/I$desk\libs\wire\include" $files $sources.FullName
    if ($LASTEXITCODE) { throw '受管组件编译失败' }
    $system = 'windowscodecs mmdevapi runtimeobject shcore propsys uiautomationcore kernel32 user32 gdi32 ws2_32 mswsock iphlpapi crypt32 advapi32 shell32 shlwapi dnsapi secur32 bcrypt ole32 oleaut32 uuid winmm d3d11 dxgi dxguid cfgmgr32 mfplat mf mfuuid wmcodecdspuuid strmiids version winhttp ntdll netapi32 userenv psapi'
    $systemLibs = $system.Split(' ') | ForEach-Object { "$_.lib" }
    $exe = Join-Path $build 'shangheng-assist-agent.exe'
    link.exe /nologo "/OUT:$exe" /SUBSYSTEM:CONSOLE /MANIFEST:EMBED "/MANIFESTUAC:level='asInvoker' uiAccess='false'" /OPT:REF /OPT:ICF $objects "$tree\build\windows\x64\release\minirtc.lib" $libraries $systemLibs
    # 复用同一批已核摘要的依赖验证官方设备挑战和撤销代次。测试程序不装包。
    cl.exe /nologo /std:c++17 /O2 /MT /EHsc /utf-8 "/I$json" "/I$openssl" "/I$PSScriptRoot\agent" "$assist\tests\pairing-offline.cpp" /link $libraries $systemLibs
    & "$build\pairing-offline.exe"
    cl.exe /nologo /std:c++17 /O2 /MT /EHsc /utf-8 /DNOMINMAX "/I$json" "/I$openssl" "/I$PSScriptRoot\agent" "$assist\tests\pairing-loopback.cpp" /link $libraries $systemLibs
    Write-Host '设备挑战及一次邀请离线检查通过'
    Get-FileHash -LiteralPath $exe | Format-List Path, Hash
} finally {
    Pop-Location
}
