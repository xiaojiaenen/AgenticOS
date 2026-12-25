# Build a distributable Windows zip package for AgenticOS Desktop.
# Usage: powershell -ExecutionPolicy Bypass -File .\packaging\build_package.ps1
$ErrorActionPreference = 'Stop'

$Root = Split-Path -Parent $PSScriptRoot
$Dist = Join-Path $Root 'dist'
$Stage = Join-Path $Dist 'AgenticOS-Desktop'
if (Test-Path $Stage) { Remove-Item -Path $Stage -Recurse -Force }
New-Item -ItemType Directory -Path $Stage -Force | Out-Null

if (-not $env:GPUI_SHADERS_DIR) {
    $env:GPUI_SHADERS_DIR = Join-Path $env:LOCALAPPDATA 'agenticos-gpui-toolchain\d3d11'
}
# Use the bundled MinGW toolchain matching the GPUI D3D11 build.
$ToolchainBin = 'C:\Users\Public\agenticos-mingw64\bin'
if (Test-Path $ToolchainBin) { $env:PATH = "$ToolchainBin;$env:PATH" }
$TmpDir = 'C:\Users\Public\agenticos-tmp'
if (Test-Path $TmpDir) {
    $env:TMP = $TmpDir
    $env:TEMP = $TmpDir
    $env:TMPDIR = $TmpDir
}
Push-Location $Root
try {
    cargo build --release --offline
    if ($LASTEXITCODE -ne 0) { throw 'cargo build --release failed' }
    Copy-Item -Path (Join-Path $Root 'target\release\workbench-desktop.exe') -Destination $Stage -Force
    Copy-Item -Path (Join-Path $Root 'assets\app_icon.ico') -Destination $Stage -Force
    Copy-Item -Path (Join-Path $PSScriptRoot 'Install.ps1') -Destination $Stage -Force
    Copy-Item -Path (Join-Path $PSScriptRoot 'Uninstall.ps1') -Destination $Stage -Force
    Copy-Item -Path (Join-Path $Root 'README.md') -Destination $Stage -Force
} finally {
    Pop-Location
}

$Zip = Join-Path $Dist 'AgenticOS-Desktop-win64.zip'
if (Test-Path $Zip) { Remove-Item -Path $Zip -Force }
Compress-Archive -Path (Join-Path $Stage '*') -DestinationPath $Zip -CompressionLevel Optimal
Write-Host "Package ready: $Zip"
