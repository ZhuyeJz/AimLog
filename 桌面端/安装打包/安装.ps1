param(
  [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'Programs\AimLog'),
  [switch]$NoLaunch,
  [switch]$NoDesktopShortcut
)
$ErrorActionPreference = 'Stop'
$source = $PSScriptRoot
$version = '0.6.11'

# Ask any running AimLog instance to exit before replacing its files.
try {
  Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:52731/api/app/quit' -ContentType 'application/json' -Body '{}' -TimeoutSec 2 | Out-Null
  Start-Sleep -Milliseconds 1500
} catch {}

# Stop leftover AimLog/Python processes whose executable lives under this install directory.
try {
  $prefix = [System.IO.Path]::GetFullPath($InstallDir).TrimEnd('\') + '\'
  Get-CimInstance Win32_Process | Where-Object {
    $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)
  } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
} catch {}

New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
foreach ($name in @('程序', '运行时')) {
  $target = Join-Path $InstallDir $name
  if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Recurse -Force }
  Copy-Item -LiteralPath (Join-Path $source $name) -Destination $target -Recurse -Force
}
Copy-Item -LiteralPath (Join-Path $source '卸载.ps1') -Destination (Join-Path $InstallDir '卸载.ps1') -Force

# 0.1.0 早先的英文目录布局：升级时移除旧程序副本；训练数据不在安装目录，不受影响。
foreach ($legacyName in @('app', 'runtime', 'uninstall.ps1')) {
  $legacyPath = Join-Path $InstallDir $legacyName
  if (Test-Path -LiteralPath $legacyPath) { Remove-Item -LiteralPath $legacyPath -Recurse -Force }
}

$pyw = Join-Path $InstallDir '运行时\pythonw.exe'
$launcher = Join-Path $InstallDir '程序\启动器.py'
$icon = Join-Path $InstallDir '程序\界面资源\图标\瞄准日志.ico'

$ws = New-Object -ComObject WScript.Shell
function New-AimLogShortcut([string]$Path) {
  $parent = Split-Path -Parent $Path
  New-Item -ItemType Directory -Force -Path $parent | Out-Null
  $sc = $ws.CreateShortcut($Path)
  $sc.TargetPath = $pyw
  $sc.Arguments = '"' + $launcher + '" --show'
  $sc.WorkingDirectory = Join-Path $InstallDir '程序'
  $sc.IconLocation = $icon + ',0'
  $sc.Description = 'AimLog 瞄准训练复盘'
  $sc.Save()
}

$startMenu = Join-Path ([Environment]::GetFolderPath('Programs')) 'AimLog.lnk'
New-AimLogShortcut $startMenu
if (-not $NoDesktopShortcut) {
  $desktop = Join-Path ([Environment]::GetFolderPath('Desktop')) 'AimLog.lnk'
  New-AimLogShortcut $desktop
}

# The default is silent autostart at Windows sign-in. No window, dialog, toast or console.
$runValue = '"' + $pyw + '" "' + $launcher + '" --silent'
New-Item -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Force | Out-Null
New-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'AimLog' -Value $runValue -PropertyType String -Force | Out-Null

$uninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AimLog'
New-Item -Path $uninstallKey -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name 'DisplayName' -Value 'AimLog' -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name 'DisplayVersion' -Value $version -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name 'Publisher' -Value 'AimLog' -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name 'InstallLocation' -Value $InstallDir -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name 'DisplayIcon' -Value ($icon + ',0') -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name 'UninstallString' -Value ('powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $InstallDir '卸载.ps1') + '"') -PropertyType String -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name 'NoModify' -Value 1 -PropertyType DWord -Force | Out-Null
New-ItemProperty -Path $uninstallKey -Name 'NoRepair' -Value 1 -PropertyType DWord -Force | Out-Null

Write-Host ''
Write-Host 'AimLog 已安装。' -ForegroundColor Green
Write-Host ('  程序位置：' + $InstallDir)
Write-Host '  开机自启：已开启（静默启动，只显示托盘图标）'
Write-Host '  快捷方式：开始菜单和桌面'
Write-Host '  训练数据保存在程序目录之外，卸载时不会删除。'
if (-not $NoLaunch) {
  Start-Process -FilePath $pyw -ArgumentList ('"' + $launcher + '" --show') -WorkingDirectory (Join-Path $InstallDir '程序') -WindowStyle Hidden
}
