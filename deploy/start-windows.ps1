# folderhost on Windows (PowerShell)
#
#   .\deploy\start-windows.ps1 -Box "D:\work\box"
#
# Runs the API on 127.0.0.1:8787, then prints the cloudflared command.

param(
  [string]$Box = "$env:USERPROFILE\box",
  [int]$Port = 8787
)

$ErrorActionPreference = "Stop"
$AppDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $AppDir

if (-not (Test-Path $Box)) { New-Item -ItemType Directory -Path $Box | Out-Null }

if (-not (Test-Path ".venv")) {
  python -m venv .venv
  .\.venv\Scripts\python.exe -m pip install --upgrade pip
  .\.venv\Scripts\python.exe -m pip install -r requirements.txt
}

$envFile = Join-Path $AppDir ".env"
if (-not (Test-Path $envFile)) {
  $token = .\.venv\Scripts\python.exe -m folderhost token
  @(
    "FOLDERHOST_ROOT=$Box"
    "FOLDERHOST_TOKEN=$token"
    "FOLDERHOST_HOST=127.0.0.1"
    "FOLDERHOST_PORT=$Port"
    "FOLDERHOST_MAX_TIMEOUT=300"
    "FOLDERHOST_AUDIT_LOG=$Box\.folderhost\audit.log"
  ) | Set-Content -Path $envFile -Encoding utf8
  Write-Host "Wrote $envFile - keep that token secret." -ForegroundColor Yellow
}

Get-Content $envFile | ForEach-Object {
  if ($_ -match '^\s*([^#=]+)=(.*)$') {
    [Environment]::SetEnvironmentVariable($matches[1].Trim(), $matches[2].Trim(), "Process")
  }
}

Write-Host ""
Write-Host "API:  http://127.0.0.1:$Port" -ForegroundColor Green
Write-Host "Box:  $Box" -ForegroundColor Green
Write-Host ""
Write-Host "In a second terminal, expose it with cloudflared:" -ForegroundColor Cyan
Write-Host "  cloudflared tunnel --url http://127.0.0.1:$Port"
Write-Host ""
Write-Host "Optional: run commands inside bubblewrap-style isolation is Linux only;" -ForegroundColor DarkGray
Write-Host "on Windows use the Docker option (see README) if you want a real jail." -ForegroundColor DarkGray
Write-Host ""

.\.venv\Scripts\python.exe -m folderhost serve
