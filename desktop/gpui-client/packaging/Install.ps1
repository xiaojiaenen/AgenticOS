# AgenticOS Desktop - per-user Windows installer.
# Usage: powershell -ExecutionPolicy Bypass -File .\Install.ps1
$ErrorActionPreference = 'Stop'

$AppName = 'AgenticOS'
$Source = Split-Path -Parent $MyInvocation.MyCommand.Path
$Exe = Join-Path $Source 'workbench-desktop.exe'
$Icon = Join-Path $Source 'app_icon.ico'
$Target = Join-Path $env:LOCALAPPDATA 'Programs\AgenticOS'
$StartMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
$Desktop = Join-Path $env:USERPROFILE 'Desktop'
$UninstallKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\AgenticOSDesktop'

if (-not (Test-Path $Exe)) { throw "Missing workbench-desktop.exe next to Install.ps1" }

Get-Process -Name 'workbench-desktop' -ErrorAction SilentlyContinue | Stop-Process -Force
New-Item -ItemType Directory -Path $Target -Force | Out-Null
Copy-Item -Path $Exe -Destination (Join-Path $Target 'workbench-desktop.exe') -Force
if (Test-Path $Icon) { Copy-Item -Path $Icon -Destination (Join-Path $Target 'app_icon.ico') -Force }
$InstalledExe = Join-Path $Target 'workbench-desktop.exe'
$InstalledIcon = Join-Path $Target 'app_icon.ico'

$Shell = New-Object -ComObject WScript.Shell
foreach ($dir in @($StartMenu, $Desktop)) {
    if (-not (Test-Path $dir)) { continue }
    $name = if ($dir -eq $StartMenu) { "$AppName.lnk" } else { "$AppName.lnk" }
    $lnk = $Shell.CreateShortcut((Join-Path $dir $name))
    $lnk.TargetPath = $InstalledExe
    $lnk.WorkingDirectory = $Target
    $lnk.Description = 'AgenticOS 桌面工作台'
    if (Test-Path $InstalledIcon) { $lnk.IconLocation = "$InstalledIcon,0" }
    $lnk.Save()
}

$version = (Get-Item $InstalledExe).VersionInfo.ProductVersion
if ([string]::IsNullOrWhiteSpace($version)) { $version = '0.1.0' }
New-Item -Path $UninstallKey -Force | Out-Null
Set-ItemProperty -Path $UninstallKey -Name 'DisplayName' -Value "$AppName Desktop"
Set-ItemProperty -Path $UninstallKey -Name 'DisplayVersion' -Value $version
Set-ItemProperty -Path $UninstallKey -Name 'InstallLocation' -Value $Target
Set-ItemProperty -Path $UninstallKey -Name 'DisplayIcon' -Value $InstalledIcon
Set-ItemProperty -Path $UninstallKey -Name 'Publisher' -Value 'AgenticOS'
Set-ItemProperty -Path $UninstallKey -Name 'UninstallString' -Value "powershell -ExecutionPolicy Bypass -File `"$(Join-Path $Target 'Uninstall.ps1')`""

Write-Host "Installed AgenticOS Desktop to $Target"
