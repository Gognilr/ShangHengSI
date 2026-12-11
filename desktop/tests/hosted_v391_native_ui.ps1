param([ValidateSet('None','Pick','Save','Tray','Login','Retention','Review','SaveClick','Saved','Uncheck')][string]$Mode, [int]$AppPid, [string]$Value, [string]$Evidence)
$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:SHSI_WIN_FIXTURE -ne '1' -or !$IsWindows) {
    throw 'Only the disposable hosted Windows runner is supported.'
}
if ((Get-Process -Id $AppPid).ProcessName -ne 'shangheng-si-desktop') { throw 'Wrong process' }
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,System.Windows.Forms,System.Drawing
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class V391Win {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x,int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags,uint dx,uint dy,uint data,UIntPtr extra);
  [DllImport("user32.dll")] public static extern IntPtr FindWindowW([MarshalAs(UnmanagedType.LPWStr)]string cls,[MarshalAs(UnmanagedType.LPWStr)]string title);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hwnd);
  [DllImport("user32.dll")] public static extern bool PostMessageW(IntPtr hwnd,uint msg,IntPtr wp,IntPtr lp);
  [DllImport("user32.dll")] public static extern IntPtr SendMessageW(IntPtr hwnd,uint msg,IntPtr wp,IntPtr lp);
  [DllImport("user32.dll")] public static extern int GetMenuItemCount(IntPtr menu);
  [DllImport("user32.dll",CharSet=CharSet.Unicode)] public static extern int GetMenuString(IntPtr menu,uint pos,StringBuilder name,int max,uint flags);
  [DllImport("user32.dll")] public static extern uint GetMenuState(IntPtr menu,uint pos,uint flags);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hwnd,out uint pid);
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
function MainHandle {
  foreach($window in $root.FindAll($children,(WhereProperty $processProp $AppPid))){
    if ($window.Current.Name -eq '商衡SI' -and !$window.Current.IsOffscreen -and $window.Current.NativeWindowHandle) {
      return [IntPtr]$window.Current.NativeWindowHandle
    }
  }
}
function FindControl([string]$name,[string]$kind,[bool]$prefix=$false) {
  $handle=MainHandle
  if (!$handle) {return}
  $scope=[System.Windows.Automation.AutomationElement]::FromHandle($handle)
  if($kind) {
    $controlTypeClass=[System.Windows.Automation.ControlType]
    $type=$controlTypeClass.GetField($kind).GetValue($null)
    $filter=WhereProperty $typeProp $type
  }else {$filter=[System.Windows.Automation.Condition]::TrueCondition}
  foreach ($el in $scope.FindAll($descendants,$filter)) {
    # Element Plus 原生复选框 input 以零宽高隐藏；其真实 TogglePattern 仍可读取和切换。
    if ($el.Current.IsOffscreen -and $kind -ne 'CheckBox') {continue}
    $label=$el.Current.Name
    if ((!$prefix -and $label -eq $name) -or ($prefix -and $label -and $label.StartsWith($name))) {return $el}
  }
}
function GetControl([string]$name,[string]$kind,[bool]$prefix=$false) {
  $element=Until {FindControl $name $kind $prefix} 18
  if (!$element) {throw "WebView2 native accessible control not found: $name ($kind)"}
  return $element
}
function InvokeControl([System.Windows.Automation.AutomationElement]$element) {
  try {$pattern=$element.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)}
  catch {$pattern=$null}
  if ($pattern) {$pattern.Invoke()} else {ClickElement $element}
}
if ($Mode -in @('Login','Retention','Review','SaveClick','Saved','Uncheck')) {
  $handle=Until {MainHandle} 18
  if (!$handle) {throw 'No visible main product window in interactive desktop'}
  [void][V391Win]::SetForegroundWindow($handle)
  switch($Mode) {
    'Login' {
      foreach($pair in @(@('用户名','synthetic'),@('密码','Fixture123'))) {
        $element=GetControl $pair[0] 'Edit'
        ClickElement $element
        [System.Windows.Forms.SendKeys]::SendWait($pair[1])
      }
      $keep=Until {FindControl '保持登录' 'CheckBox'} 3
      if($keep) {
        $toggle=$keep.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
        if($toggle.Current.ToggleState -eq [System.Windows.Automation.ToggleState]::On){$toggle.Toggle()}
        if($toggle.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::Off){throw 'Could not uncheck keep-login'}
      } else {
        # 此非验收项。保留正常产品登录；Node 结束时只删除此次回环 origin 的虚构凭据。
        [Console]::Error.WriteLine('Keep-login control not exposed in native accessibility tree; checking real device binding next.')
      }
      InvokeControl (GetControl '登录' 'Button')
      'native-webview-login';return
    }
    'Retention' {
      InvokeControl (GetControl '文件审核' 'Hyperlink')
      InvokeControl (GetControl '本地保留' 'Button')
      InvokeControl (GetControl '确认保留方式' 'Button')
      $closed=Until {-not (FindControl '确认保留方式' 'Button')} 10
      if (!$closed) {throw 'Retention dialog did not close after confirmation.'}
      'native-webview-retention';return
    }
    'Review' {
      InvokeControl (GetControl '验收：打开审核结果' 'Hyperlink')
      $check=GetControl '默认保存至原文件同目录' 'CheckBox'
      if ($check.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern).Current.ToggleState -ne [System.Windows.Automation.ToggleState]::On) {
        throw 'Same-directory mode not default'
      }
      'native-webview-review-default';return
    }
    'SaveClick' {InvokeControl (GetControl '保存修改版本' 'Button' $true);return}
    'Saved' {GetControl '已保存到本机' '' $true | Out-Null;return}
    'Uncheck' {
      $check=GetControl '默认保存至原文件同目录' 'CheckBox'
      $toggle=$check.GetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern)
      if($toggle.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::On){throw 'Expected initial checked box'}
      $toggle.Toggle()
      if($toggle.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::Off){throw 'Did not select alternate destination'}
      return
    }
  }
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
      if($el.Current.ClassName -match 'TaskList|TaskbarButton' -or $el.Current.Name -match 'running window'){continue}
      # 安全排除固定任务栏按钮。仅接受真实通知区图标的品牌或其配置提示。
      $brandIcon = $el.Current.Name -match '^商衡SI(\s*·.*)?$' -or $el.Current.HelpText -match '^商衡SI\s*·'
      if (!$el.Current.IsOffscreen -and $brandIcon -and !$el.Current.BoundingRectangle.IsEmpty) {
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
# 先验证原生图标后再点击，仅用当前 Win32 desktop 发真实操作，不模拟菜单事件。
$iconName=$icon.Current.Name
$iconClass=$icon.Current.ClassName
Write-Output "tray-icon: $iconName ($iconClass)"
ClickElement $icon $true
$menuHandle=Until {
  $window=[V391Win]::FindWindowW('#32768',$null)
  if($window -ne [IntPtr]::Zero -and [V391Win]::IsWindowVisible($window)){
    $owningProcess=[uint32]0
    [void][V391Win]::GetWindowThreadProcessId($window,[ref]$owningProcess)
    if($owningProcess -eq $AppPid){return $window}
  }
}
if (!$menuHandle) {throw 'Right-click did not open an actual Win32 popup menu for the app'}
# 原生菜单通过 HMENU 验收，不依赖 Narrator/菜单可访问树是否暴露。
$hm=[V391Win]::SendMessageW($menuHandle,0x1e1,[IntPtr]::Zero,[IntPtr]::Zero) # MN_GETHMENU
$count=[V391Win]::GetMenuItemCount($hm)
if($count -ne 8) {throw "Unexpected real menu size: $count"}
$labels = for($i=0;$i -lt $count;$i++){
  if($i -in @(1,5)){
    if(([V391Win]::GetMenuState($hm,$i,0x400) -band 0x800) -eq 0){throw "Missing separator $i"}
    continue
  }
  $buf=[System.Text.StringBuilder]::new(192)
  [void][V391Win]::GetMenuString($hm,$i,$buf,$buf.Capacity,0x400)
  $buf.ToString()
}
$want=@('打开商衡SI','服务器设置','检查更新','开机自启','退出登录','完全退出商衡SI')
if (($labels -join '|') -ne ($want -join '|')) {throw ('Unexpected menu labels/order: ' + ($labels -join '|'))}
$menu=[System.Windows.Automation.AutomationElement]::FromHandle($menuHandle)
$rect=$menu.Current.BoundingRectangle
$bitmap=[System.Drawing.Bitmap]::new([int]$rect.Width,[int]$rect.Height)
$graphics=[System.Drawing.Graphics]::FromImage($bitmap)
try {
  $graphics.CopyFromScreen([int]$rect.X,[int]$rect.Y,0,0,$bitmap.Size)
  $bitmap.Save((Join-Path $Evidence 'native-tray-menu.png'),[System.Drawing.Imaging.ImageFormat]::Png)
} finally {$graphics.Dispose();$bitmap.Dispose()}
# 经真实菜单选择“打开商衡SI”，同时检查该动作未退出客户端。
[System.Windows.Forms.SendKeys]::SendWait('{HOME}{ENTER}')
if (!(Until {(Get-Process -Id $AppPid).MainWindowHandle -ne [IntPtr]::Zero} 6)) {throw 'Main window not available after the tray menu command'}
"native right-click menu: $($labels -join ' | ')"
