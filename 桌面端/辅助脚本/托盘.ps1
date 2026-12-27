param(
  [int]$Port = 52731,
  [Parameter(Mandatory=$true)][string]$IconPath
)
$ErrorActionPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$createdNew = $false
$mutex = New-Object System.Threading.Mutex($true, 'Local\AimLogTray', [ref]$createdNew)
if (-not $createdNew) { exit 0 }

if (-not (Test-Path -LiteralPath $IconPath)) { exit 0 }
$icon = New-Object System.Drawing.Icon($IconPath)
$notify = New-Object System.Windows.Forms.NotifyIcon
$notify.Icon = $icon
$notify.Text = 'AimLog · 射击训练复盘'
$notify.Visible = $true

$menu = New-Object System.Windows.Forms.ContextMenuStrip
$openItem = New-Object System.Windows.Forms.ToolStripMenuItem('打开 AimLog')
$folderItem = New-Object System.Windows.Forms.ToolStripMenuItem('打开数据文件夹')
$exitItem = New-Object System.Windows.Forms.ToolStripMenuItem('退出 AimLog')
[void]$menu.Items.Add($openItem)
[void]$menu.Items.Add($folderItem)
[void]$menu.Items.Add((New-Object System.Windows.Forms.ToolStripSeparator))
[void]$menu.Items.Add($exitItem)
$notify.ContextMenuStrip = $menu

function Invoke-AimLogPost([string]$Path) {
  try {
    Invoke-RestMethod -Uri ("http://127.0.0.1:$Port" + $Path) -Method Post -ContentType 'application/json' -Body '{}' -TimeoutSec 4 | Out-Null
  } catch {}
}

$openHandler = {
  Invoke-AimLogPost '/api/ui/show'
}
$folderHandler = {
  Invoke-AimLogPost '/api/ui/open-data'
}
$exitHandler = {
  Invoke-AimLogPost '/api/app/quit'
  Start-Sleep -Milliseconds 400
  $notify.Visible = $false
  $notify.Dispose()
  [System.Windows.Forms.Application]::Exit()
}
$openItem.Add_Click($openHandler)
$folderItem.Add_Click($folderHandler)
$exitItem.Add_Click($exitHandler)
$notify.Add_MouseDoubleClick($openHandler)

$appContext = New-Object System.Windows.Forms.ApplicationContext
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 5000
$failures = 0
$timer.Add_Tick({
  try {
    $null = Invoke-WebRequest -Uri ("http://127.0.0.1:$Port/api/health") -UseBasicParsing -TimeoutSec 2
    $script:failures = 0
  } catch {
    $script:failures = $script:failures + 1
    if ($script:failures -ge 2) {
      $notify.Visible = $false
      $notify.Dispose()
      [System.Windows.Forms.Application]::Exit()
    }
  }
})
$timer.Start()
[System.Windows.Forms.Application]::Run($appContext)
$timer.Stop()
$notify.Visible = $false
$notify.Dispose()
$mutex.ReleaseMutex()
