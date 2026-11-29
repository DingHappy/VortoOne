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
$end = [DateTime]::UtcNow.AddSeconds(125)
do {
  foreach ($win in $root.FindAll([Windows.Automation.TreeScope]::Children, $condition)) {
    try {
      $info = $win.Current
      if ($Phase -eq 'approve' -and $info.ProcessId -eq $OldPid -and $info.Name -eq $title) {
        $nodes = $win.FindAll([Windows.Automation.TreeScope]::Descendants, $condition)
        $offer = @($nodes | Where-Object { $_.Current.Name -match 'VortoOne 0\.3\.20' })
        $button = $nodes | Where-Object {
          $_.Current.ControlType -eq [Windows.Automation.ControlType]::Button -and
          $_.Current.Name.Replace('&', '') -eq $approve
        } | Select-Object -First 1
        if ($offer.Count -gt 0 -and $button) {
          Save-Desktop 'before-update.png'
          $button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
          '{"offeredVersion":"0.3.20","confirmed":true}'
          exit 0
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
throw "No matching VortoOne window for $Phase"
