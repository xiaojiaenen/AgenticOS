# AgenticOS Desktop - per-user uninstaller.
$ErrorActionPreference = 'Stop'

$Target = Join-Path $env:LOCALAPPDATA 'Programs\AgenticOS'
$StartMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$Desktop = Join-Path $env:USERPROFILE 'Desktop'
$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AgenticOSDesktop'

Get-Process -Name 'workbench-desktop' -ErrorAction SilentlyContinue | Stop-Process -Force
foreach ($lnk in @((Join-Path $StartMenu 'AgenticOS.lnk'), (Join-Path $Desktop 'AgenticOS.lnk'))) {
    if (Test-Path $lnk) { Remove-Item -Path $lnk -Force }
}
if (Test-Path $Target) { Remove-Item -Path $Target -Recurse -Force }
if (Test-Path $UninstallKey) { Remove-Item -Path $UninstallKey -Recurse -Force }

Write-Host 'AgenticOS Desktop has been removed.'
