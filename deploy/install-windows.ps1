# folderhost - install on Windows.
#
#   powershell -ExecutionPolicy Bypass -File deploy\install-windows.ps1
#
# Checks python, creates a virtualenv, installs the dependencies, writes a .env
# with a fresh token if there is not one, and prints the next steps. It does not
# start a service, does not change the registry, and does not need Administrator.
$ErrorActionPreference = 'Stop'

function Say($message) { Write-Host "  $message" }

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { throw "python is not on PATH. Install it from python.org and tick 'Add to PATH'." }
$version = & python -c "import sys; print('.'.join(map(str, sys.version_info[:3])))"
if ([version]$version -lt [version]'3.10') { throw "python 3.10 or newer is required (found $version)" }
Say "python: $version"

Say "creating venv..."
& python -m venv venv
$venvPython = Join-Path (Get-Location) 'venv\Scripts\python.exe'
Say "installing dependencies..."
& $venvPython -m pip install --quiet --upgrade pip
& $venvPython -m pip install --quiet -r requirements.txt
Say "installed fastapi, uvicorn, pydantic"

if (Test-Path .env) {
  Say ".env exists, leaving it alone"
} else {
  $token = & $venvPython -c "import secrets; print(secrets.token_urlsafe(32))"
  $box = Join-Path $env:USERPROFILE 'folderhost-box'
  New-Item -ItemType Directory -Force -Path $box | Out-Null
  $lines = @(
    '# folderhost - written by deploy/install-windows.ps1',
    "FOLDERHOST_ROOT=$($box -replace '\\','/')",
    "FOLDERHOST_TOKEN=$token",
    'FOLDERHOST_PORT=8787',
    'FOLDERHOST_APPROVALS=1',
    'FOLDERHOST_MIN_FREE_MB=500'
  )
  Set-Content -Path .env -Value $lines -Encoding utf8
  Say "wrote .env with a fresh token"
}

# The one check that matters on Windows: are you about to run this as admin?
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  Write-Warning "This shell is elevated. Every command an agent runs through /exec will have administrator rights."
  Write-Warning "Run folderhost as a standard user account instead - see SECURITY.md section 2."
}

Write-Host @"

Next:

  .\venv\Scripts\Activate.ps1
  python -m folderhost up

That prints a URL and a token. Paste both into your AI client.

Before you expose it:

  1. Run as a standard user, never as Administrator.
  2. The folder is a jail for the API, not for processes.
  3. Keep FOLDERHOST_APPROVALS=1 so /spawn and /delete wait for a click.
  4. Use a named Cloudflare tunnel with Cloudflare Access if it leaves your
     network. A quick tunnel URL is public and changes on every restart.

"@
