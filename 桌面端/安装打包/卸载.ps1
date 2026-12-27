$ErrorActionPreference = 'SilentlyContinue'
$installDir = $PSScriptRoot
try {
  Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:52731/api/app/quit' -ContentType 'application/json' -Body '{}' -TimeoutSec 2 | Out-Null
  Start-Sleep -Milliseconds 1500
} catch {}
try {
  $prefix = [System.IO.Path]::GetFullPath($installDir).TrimEnd('\') + '\'
  Get-CimInstance Win32_Process | Where-Object {
    $_.ExecutablePath -and $_.ExecutablePath.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase)
  } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
} catch {}
Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'AimLog' -Force
Remove-Item -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AimLog' -Recurse -Force
Remove-Item -LiteralPath (Join-Path ([Environment]::GetFolderPath('Programs')) 'AimLog.lnk') -Force
Remove-Item -LiteralPath (Join-Path ([Environment]::GetFolderPath('Desktop')) 'AimLog.lnk') -Force
Start-Sleep -Milliseconds 400
Remove-Item -LiteralPath $installDir -Recurse -Force
Write-Host 'AimLog 已卸载。训练记录和录像已保留。'
Write-Host '如需删除，请先在 AimLog 的“设置 → 数据位置”查看数据文件夹，再手动删除该文件夹。'
