# 仅编译锁定上游的原生传输与承诺对象。保留原件与版权，不引入 SDL、Slint、浏览器或日志。
param([Parameter(Mandatory)][string]$Desk, [Parameter(Mandatory)][string]$Json)
$expected = (Get-Content -LiteralPath "$PSScriptRoot\..\manifest.json" -Raw | ConvertFrom-Json).upstream.crossdesk.commit
if ((git -C $Desk rev-parse HEAD) -ne $expected) { throw 'CrossDesk 提交不符' }
$src = "$Desk\apps\desktop\src"
$clip = "$src\gui\features\clipboard"
$include = @("/I$Desk\libs\wire\include", "/I$Desk\libs\controller\include", "/I$src\common",
             "/I$src\tools", "/I$clip", "/I$PSScriptRoot\clipboard", "/I$Json")
cl.exe /nologo /c /std:c++20 /Zc:char8_t- /O2 /MT /EHsc /utf-8 /DNOMINMAX /DWIN32_LEAN_AND_MEAN /DUNICODE /D_UNICODE $include "$Desk\libs\wire\src\file_transfer.cpp" "$clip\clipboard_file_transfer.cpp" "$src\tools\clipboard_file_promise.cpp" "$PSScriptRoot\clipboard\clipboard_bridge.cpp"
if ($LASTEXITCODE) { throw '受管剪贴板编译失败' }
