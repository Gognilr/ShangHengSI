param([ValidateSet('None','Pick','Save','Tray')][string]$Mode, [int]$AppPid, [string]$Value, [string]$Evidence)
$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:SHSI_WIN_FIXTURE -ne '1' -or !$IsWindows) {
    throw 'Only the disposable hosted Windows runner is supported.'
}
if ((Get-Process -Id $AppPid).ProcessName -ne 'shangheng-si-desktop') { throw 'Wrong process' }
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,System.Windows.Forms,System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class V391Win {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x,int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags,uint dx,uint dy,uint data,UIntPtr extra);
  [DllImport("user32.dll")] public static extern IntPtr FindWindowW([MarshalAs(UnmanagedType.LPWStr)]string cls,[MarshalAs(UnmanagedType.LPWStr)]string title);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hwnd);
  [DllImport("user32.dll")] public static extern bool PostMessageW(IntPtr hwnd,uint msg,IntPtr wp,IntPtr lp);
  [DllImport("user32.dll")] public static extern IntPtr GetDlgItem(IntPtr hwnd,int id);
  [DllImport("user32.dll",CharSet=CharSet.Unicode)] public static extern IntPtr SendMessageW(IntPtr hwnd,uint msg,IntPtr wp,string lp);
}
'@
$root = [System.Windows.Automation.AutomationElement]::RootElement
$children = [System.Windows.Automation.TreeScope]::Children
$descendants = [System.Windows.Automation.TreeScope]::Descendants
$classProp = [System.Windows.Automation.AutomationElement]::ClassNameProperty
$processProp = [System.Windows.Automation.AutomationElement]::ProcessIdProperty
$typeProp = [System.Windows.Automation.AutomationElement]::ControlTypeProperty
function WhereProperty($prop,$value) {[System.Windows.Automation.PropertyCondition]::new($prop,$value)}
function Until([scriptblock]$probe, [int]$seconds = 14) {
  $end = [DateTime]::UtcNow.AddSeconds($seconds)
  do {
    $value = & $probe
    if ($value) { return $value }
    Start-Sleep -Milliseconds 140
  } while ([DateTime]::UtcNow -lt $end)
  return $null
}
function FindDialog {
    $matches = [System.Windows.Automation.AndCondition]::new(
      (WhereProperty $processProp $AppPid),(WhereProperty $classProp '#32770'))
    foreach ($d in $root.FindAll($children,$matches)) {
      if (!$d.Current.IsOffscreen -and [V391Win]::IsWindowVisible([IntPtr]$d.Current.NativeWindowHandle)) {return $d}
    }
}
function ClickElement([System.Windows.Automation.AutomationElement]$element,[bool]$right=$false){
    $rect=$element.Current.BoundingRectangle
    if ($rect.IsEmpty -or $rect.Width -lt 3 -or $rect.Height -lt 3) {throw 'Control bounds unavailable'}
    $x = [int]($rect.X+$rect.Width/2); $y = [int]($rect.Y+$rect.Height/2)
    if (![V391Win]::SetCursorPos($x,$y)) { throw 'Cannot move pointer in hosted Windows interactive desktop' }
    [V391Win]::mouse_event($(if($right){8}else{2}),0,0,0,[UIntPtr]::Zero)
    [V391Win]::mouse_event($(if($right){16}else{4}),0,0,0,[UIntPtr]::Zero)
}
if ($Mode -eq 'None') {
  if (Until { FindDialog } 2) {throw 'Unexpected Windows native dialog'}
  'no-native-dialog'; return
}
if ($Mode -in @('Pick','Save')) {
  $guard = (Join-Path $env:RUNNER_TEMP shsi-win-local) + [IO.Path]::DirectorySeparatorChar
  if (!$Value.StartsWith($guard,[StringComparison]::OrdinalIgnoreCase) -or [IO.Path]::GetExtension($Value) -ne '.docx') { throw 'Not a fixture DOCX' }
  $dialog = Until { FindDialog }
  if (!$dialog) {throw "Actual native file dialog is absent"}
  if ($Mode -eq 'Pick' -and !$dialog.Current.Name.Contains('选择送审原件')) {throw 'Wrong dialog for ascertaining original location'}
  if ($Mode -eq 'Save' -and $dialog.Current.Name.Contains('选择送审原件')) {throw 'Unexpected original chooser instead of alternate destination'}
  $hwnd=[IntPtr]$dialog.Current.NativeWindowHandle
  $edit=$null
  # Windows Common Item Dialog 的文件名框在 ComboBox 1148 下。
  $autoProp=[System.Windows.Automation.AutomationElement]::AutomationIdProperty
  $combo=$dialog.FindFirst($descendants,(WhereProperty $autoProp 'FileNameControlHost'))
  if (!$combo) {$combo=$dialog.FindFirst($descendants,(WhereProperty $autoProp '1148'))}
  if ($combo) {$edit=$combo.FindFirst($descendants,(WhereProperty $typeProp ([System.Windows.Automation.ControlType]::Edit)))}
  if (!$edit) {$edit=$dialog.FindFirst($descendants,(WhereProperty $autoProp '1001'))}
  if (!$edit) {throw "Native filename control missing in '$($dialog.Current.Name)'"}
  $pattern=$edit.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
  $pattern.SetValue($Value)
  $ok=$dialog.FindFirst($descendants,(WhereProperty $autoProp '1'))
  if(!$ok){throw 'Native confirmation button missing'}
  $ok.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
  'native-file-dialog'; return
}

# 通知区真实图标，Windows 11 收纳区和旧托盘窗口均检查，绝不点击其他应用。
$tray=[V391Win]::FindWindowW('Shell_TrayWnd',$null)
if ($tray -eq [IntPtr]::Zero) {throw 'Hosted shell has no notification area desktop'}
function FindIcon {
  foreach($cls in @('Shell_TrayWnd','NotifyIconOverflowWindow','TopLevelWindowForOverflowXamlIsland','OverflowFlyoutWindow')) {
    $h=[V391Win]::FindWindowW($cls,$null)
    if ($h -eq [IntPtr]::Zero -or ![V391Win]::IsWindowVisible($h)) {continue}
    $search=[System.Windows.Automation.AutomationElement]::FromHandle($h)
    foreach($el in $search.FindAll($descendants,[System.Windows.Automation.Condition]::TrueCondition)) {
      if(!$el.Current.IsOffscreen -and ($el.Current.Name -match '^商衡SI(\b|\s|$)' -or $el.Current.HelpText -match '^商衡SI(\b|\s|$)') -and !$el.Current.BoundingRectangle.IsEmpty){
        return $el
      }
    }
  }
}
$icon=FindIcon
if (!$icon) {
  $shell=[System.Windows.Automation.AutomationElement]::FromHandle($tray)
  $autoProp=[System.Windows.Automation.AutomationElement]::AutomationIdProperty
  $overflow=$shell.FindFirst($descendants,(WhereProperty $autoProp 'SystemTrayIconOverflowButton'))
  if (!$overflow) {
    $overflow=$shell.FindAll($descendants,(WhereProperty $typeProp ([System.Windows.Automation.ControlType]::Button))) |
      Where-Object {$_.Current.Name -match '^(Show hidden icons|显示隐藏的图标)$'} | Select-Object -First 1
  }
  if (!$overflow) {throw 'No visible matching tray icon or accessible overflow chevron'}
  ClickElement $overflow
  $icon=Until {FindIcon}
}
if(!$icon) {throw '商衡SI actual notification-area icon was not located'}
ClickElement $icon $true
$menuMatch=[System.Windows.Automation.AndCondition]::new(
    (WhereProperty $classProp '#32768'),(WhereProperty $processProp $AppPid))
$menu=Until {$root.FindAll($children,$menuMatch)|Where-Object {!$_.Current.IsOffscreen}|Select-Object -First 1}
if (!$menu) {throw 'Right-click did not open an actual Win32 popup menu for the app'}
$items=$menu.FindAll($descendants,(WhereProperty $typeProp ([System.Windows.Automation.ControlType]::MenuItem)))
$labels=@($items|ForEach-Object {$_.Current.Name}|Where-Object {$_})
$want=@('打开商衡SI','服务器设置','检查更新','开机自启','退出登录','完全退出商衡SI')
if (($labels -join '|') -ne ($want -join '|')) {throw ('Unexpected menu labels/order: ' + ($labels -join '|'))}
$rect=$menu.Current.BoundingRectangle
$bitmap=[System.Drawing.Bitmap]::new([int]$rect.Width,[int]$rect.Height)
$graphics=[System.Drawing.Graphics]::FromImage($bitmap)
try {
  $graphics.CopyFromScreen([int]$rect.X,[int]$rect.Y,0,0,$bitmap.Size)
  $bitmap.Save((Join-Path $Evidence 'native-tray-menu.png'),[System.Drawing.Imaging.ImageFormat]::Png)
} finally {$graphics.Dispose();$bitmap.Dispose()}
# 经真实菜单选择“打开商衡SI”，同时检查该动作未退出客户端。
ClickElement $items[0]
if (!(Until {(Get-Process -Id $AppPid).MainWindowHandle -ne [IntPtr]::Zero} 6)) {throw 'Main window not available after the tray menu command'}
"native right-click menu: $($labels -join ' | ')"
