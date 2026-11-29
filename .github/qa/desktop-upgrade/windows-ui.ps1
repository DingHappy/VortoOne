param([string]$Phase, [int]$OldPid, [string]$Evidence)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing, System.Windows.Forms
$condition = [Windows.Automation.Condition]::TrueCondition
$root = [Windows.Automation.AutomationElement]::RootElement
$title = 'VortoOne ' + [char]0x66f4 + [char]0x65b0
$approve = -join (0x66f4,0x65b0,0x5e76,0x91cd,0x542f | ForEach-Object { [char]$_ })
function Save-Desktop([string]$Name) {
  $bounds = [Windows.Forms.Screen]::PrimaryScreen.Bounds
  $bitmap = [Drawing.Bitmap]::new($bounds.Width, $bounds.Height)
  $graphics = [Drawing.Graphics]::FromImage($bitmap)
  try {
    $graphics.CopyFromScreen($bounds.Location, [Drawing.Point]::Empty, $bounds.Size)
    $bitmap.Save((Join-Path $Evidence $Name))
  } finally {
    $graphics.Dispose()
    $bitmap.Dispose()
  }
}
if ($Phase -eq 'approve') {
  Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class NativeMenu {
  [DllImport("user32.dll")] public static extern IntPtr GetMenu(IntPtr hwnd);
  [DllImport("user32.dll")] public static extern IntPtr GetSubMenu(IntPtr menu, int pos);
  [DllImport("user32.dll")] public static extern int GetMenuItemCount(IntPtr menu);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)]
  public static extern int GetMenuString(IntPtr menu, uint item, StringBuilder value, int max, uint flags);
  [DllImport("user32.dll")] public static extern uint GetMenuItemID(IntPtr menu, int pos);
  [DllImport("user32.dll")] public static extern IntPtr GetDlgItem(IntPtr hwnd, int id);
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hwnd);
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hwnd);
  [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr hwnd, uint message, UIntPtr wp, IntPtr lp);
}
'@
  $check = -join (0x68c0,0x67e5,0x66f4,0x65b0 | ForEach-Object { [char]$_ })
  $main = (Get-Process -Id $OldPid).MainWindowHandle
  $menu = [NativeMenu]::GetMenu($main)
  for ($j = 0; $j -lt [NativeMenu]::GetMenuItemCount($menu); $j++) {
    $sub = [NativeMenu]::GetSubMenu($menu, $j)
    for ($i = 0; $i -lt [NativeMenu]::GetMenuItemCount($sub); $i++) {
      $label = [System.Text.StringBuilder]::new(256)
      [void][NativeMenu]::GetMenuString($sub, $i, $label, 256, 0x400)
      if ($label.ToString().Replace('&', '').StartsWith($check)) {
        $id = [NativeMenu]::GetMenuItemID($sub, $i)
        if ([NativeMenu]::PostMessage($main, 0x111, [UIntPtr]$id, [IntPtr]::Zero)) {
          [Console]::Error.WriteLine('Invoked Workspace > Check for updates')
        }
      }
    }
  }
}
$end = [DateTime]::UtcNow.AddSeconds(125)
do {
  foreach ($win in $root.FindAll([Windows.Automation.TreeScope]::Children, $condition)) {
    try {
      $info = $win.Current
      if ($Phase -eq 'approve' -and $info.ProcessId -eq $OldPid -and $info.Name -like "*$title*") {
        $nodes = $win.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)
        $offer = @($nodes | Where-Object { $_.Current.Name -match 'VortoOne 0\.3\.20' })
        $button = $nodes | Where-Object {
          $_.Current.ControlType -eq [Windows.Automation.ControlType]::Button -and
          $_.Current.Name.Replace('&', '') -eq $approve
        } | Select-Object -First 1
        if ($offer.Count -gt 0) {
          $dialog = [IntPtr]$info.NativeWindowHandle
          [void][NativeMenu]::BringWindowToTop($dialog)
          [void][NativeMenu]::SetForegroundWindow($dialog)
          if ($button) {
            Save-Desktop 'before-update.png'
            $button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
            '{"offeredVersion":"0.3.20","confirmed":true}'
            exit 0
          }
          # rfd uses 1000 for its custom affirmative action and IDOK (1)
          # with the standard Win32 MessageBox fallback.
          foreach ($buttonId in @(1000, 1)) {
            $nativeButton = [NativeMenu]::GetDlgItem($dialog, $buttonId)
            if ($nativeButton -ne [IntPtr]::Zero) {
              Start-Sleep -Milliseconds 250
              Save-Desktop 'before-update.png'
              if ([NativeMenu]::PostMessage($dialog, 0x111, [UIntPtr]$buttonId, $nativeButton)) {
                [Console]::Error.WriteLine("Confirmed native update button $buttonId")
                '{"offeredVersion":"0.3.20","confirmed":true}'
                exit 0
              }
            }
          }
        }
      }
      if ($Phase -eq 'reopened' -and $info.ProcessId -ne $OldPid -and $info.Name -like '*VortoOne*' -and -not $info.IsOffscreen) {
        $app = Get-Process -Id $info.ProcessId -ErrorAction SilentlyContinue
        if ($app -and $app.ProcessName -ieq 'vortoone' -and $info.Name -notlike "$title*") {
          Save-Desktop 'after-update.png'
          @{visibleWindow=$true; pid=$info.ProcessId; title=$info.Name} | ConvertTo-Json -Compress
          exit 0
        }
      }
    } catch [Windows.Automation.ElementNotAvailableException] {}
  }
  Start-Sleep -Seconds 1
} until ([DateTime]::UtcNow -gt $end)
Save-Desktop "timeout-$Phase.png"
foreach ($win in $root.FindAll([Windows.Automation.TreeScope]::Children, $condition)) {
  if ($win.Current.ProcessId -eq $OldPid) {
    $names = $win.FindAll([Windows.Automation.TreeScope]::Descendants, $condition) |
      Where-Object { $_.Current.ControlType -in @([Windows.Automation.ControlType]::Button, [Windows.Automation.ControlType]::Text) } |
      Select-Object -First 18 | ForEach-Object { $_.Current.Name }
    [Console]::Error.WriteLine("Window: " + $win.Current.Name + " | " + ($names -join " | "))
  }
}
throw "No matching VortoOne window for $Phase"
