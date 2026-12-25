# AgenticOS Search — one-click build & launch (Windows)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Exe = Join-Path $Root 'agenticos-search.exe'
$Config = Join-Path $Root 'agenticos-search\config.yml'

$Go = Get-Command go -ErrorAction SilentlyContinue
if (-not $Go) {
  $LocalGo = 'D:\Cache\go-sdk\go\bin\go.exe'
  if (Test-Path $LocalGo) { $Go = @{ Source = $LocalGo } } else { throw 'Go 1.26.7 toolchain not found.' }
}
$GoExe = $Go.Source

if (-not (Test-Path $Config)) {
  Copy-Item (Join-Path $Root 'agenticos-search\config.example.yml') $Config
  Write-Host "[init] Created agenticos-search/config.yml from template"
}
Push-Location $Root
try {
  if (-not (Test-Path $Exe)) {
    Write-Host "[build] Compiling agenticos-search.exe ..."
    & $GoExe build -o $Exe .
    if ($LASTEXITCODE -ne 0) { throw 'go build failed' }
  }
  Write-Host "[start] http://127.0.0.1:4433  (admin: /admin)"
  & $Exe listen --config $Config
} finally { Pop-Location }
