# folderhost - install on Windows.
#
#   powershell -ExecutionPolicy Bypass -File deploy\install-windows.ps1
#   powershell -ExecutionPolicy Bypass -File deploy\install-windows.ps1 -Profile shared
#
# Checks python, creates a virtualenv, installs the dependencies, writes a .env
# with a fresh token if there is not one, and prints the next steps - plus what
# the chosen deployment profile does and does not isolate.
#
#   personal  (default) commands run natively as this account. Nothing is
#                       sandboxed. On an Administrator shell it writes
#                       FOLDERHOST_ALLOW_ELEVATED=1 only after you say yes.
#   shared              a dedicated standard account with ACLs on the box.
#                       Refuses to start if the server runs elevated.
#   hardened            verified container isolation. On Windows that means the
#                       Docker image with the WSL2 backend; there is no
#                       bubblewrap here, so no other sandbox can be verified.
#
# It does not start a service, does not change the registry, and never grants
# administrator rights to the account that runs commands. Creating an account or
# changing ACLs asks first; -Yes answers for you and is only for unattended
# installs where a human has read this file.

param(
    # Named -Profile for the operator; the variable is not called $PROFILE,
    # which is an automatic PowerShell variable holding the profile paths.
    [Alias('Profile')]
    [string]$DeployProfile = '',
    [string]$Account = 'fhagent',
    [string]$Box = '',
    [switch]$Yes
)

$ErrorActionPreference = 'Stop'

function Say($message) { Write-Host "  $message" }
function Warn($message) { Write-Warning $message }

function Confirm-Action($question) {
    if ($Yes) { Say "$question -> yes (-Yes)"; return $true }
    try {
        $reply = Read-Host "  $question [y/N]"
    } catch {
        Warn "cannot ask for confirmation here (no interactive host)."
        Warn "Re-run with -Yes only if you have read what this installer does."
        return $false
    }
    if ($reply -match '^(y|yes)$') { return $true }
    Say "$question -> no"
    return $false
}

function Get-AdminNames {
    # Best effort: a Windows edition without the LocalAccounts module must not
    # make the installer fail, only make this check silent.
    try {
        return @(Get-LocalGroupMember -Group 'Administrators' -ErrorAction Stop |
                 Select-Object -ExpandProperty Name)
    } catch {
        return @()
    }
}

function Test-IsAdmin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# --------------------------------------------------------------------------- #
# which profile
# --------------------------------------------------------------------------- #
if (-not $DeployProfile) { $DeployProfile = $env:FOLDERHOST_PROFILE }
if (-not $DeployProfile) { $DeployProfile = 'personal' }
$DeployProfile = $DeployProfile.Trim().ToLower()
if ($DeployProfile -notin @('personal', 'shared', 'hardened')) {
    throw "unknown profile '$DeployProfile': expected personal, shared or hardened"
}

# --------------------------------------------------------------------------- #
# python and dependencies
# --------------------------------------------------------------------------- #
$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) { throw "python is not on PATH. Install it from python.org and tick 'Add to PATH'." }
$version = & python -c "import sys; print('.'.join(map(str, sys.version_info[:3])))"
if ([version]$version -lt [version]'3.10') { throw "python 3.10 or newer is required (found $version)" }
Say "python: $version"
Say "profile: $DeployProfile"

Say "creating venv..."
& python -m venv venv
$venvPython = Join-Path (Get-Location) 'venv\Scripts\python.exe'
Say "installing dependencies..."
& $venvPython -m pip install --quiet --upgrade pip
& $venvPython -m pip install --quiet -r requirements.txt
Say "installed fastapi, uvicorn, pydantic"

$elevated = Test-IsAdmin
if ($elevated) {
    Warn "this shell is elevated: every command an agent runs through /exec will have administrator rights."
}

if (-not $Box) { $Box = Join-Path $env:USERPROFILE 'folderhost-box' }

# --------------------------------------------------------------------------- #
# the account: the security boundary
# --------------------------------------------------------------------------- #
function New-AgentAccount($name) {
    # A standard account, created with no elevation, never added to any group.
    # There is no code path here that puts it in Administrators - that would
    # undo the only boundary the shared profile has.
    $existing = Get-LocalUser -Name $name -ErrorAction SilentlyContinue
    if ($existing) {
        Say "account '$name' already exists, leaving it alone"
    } else {
        # A random password nobody is told, so nothing secret is printed here.
        # Reset it with:  net user <name> *
        $password = & $venvPython -c "import secrets, string; a=string.ascii_letters+string.digits+'!@#%^*-_'; print(''.join(secrets.choice(a) for _ in range(28)))"
        & net user $name $password /add /passwordchg:yes /expires:never | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "could not create the account '$name' (this needs an elevated shell)" }
        Say "created standard account '$name' with a random password that is not printed"
        Say "set a password you know with:  net user $name *"
    }
    $adminGroup = Get-AdminNames
    if ($adminGroup | Where-Object { $_ -match "(\\|^)$([regex]::Escape($name))$" }) {
        Warn "account '$name' is in Administrators. Remove it before using the shared profile:"
        Warn "  net localgroup Administrators $name /delete"
    } else {
        Say "confirmed: '$name' is not an administrator and was not made one"
    }
}

function Set-BoxAcl($path, $name) {
    # Modify on the box, not Full, and nothing inherited from the parent. The
    # account must reach the workspace and little else.
    if (-not (Test-Path $path)) { New-Item -ItemType Directory -Force -Path $path | Out-Null }
    & icacls $path /inheritance:r | Out-Null
    & icacls $path /grant:r "${name}:(OI)(CI)M" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls failed on $path" }
    Say "ACL: '$name' gets Modify on $path; inheritance from the parent is off"
    Say "note: this does not remove other explicit grants already on the folder"
}

$allowElevated = $false
$hardenedReady = $true

function Set-UpPersonal {
    if (-not $elevated) {
        Say "standard user shell: nothing to opt into"
        return
    }
    Warn "The personal profile runs commands natively, so a command from an agent can change anything on this machine."
    if (Confirm-Action "accept that and write FOLDERHOST_ALLOW_ELEVATED=1 to .env?") {
        $script:allowElevated = $true
        Say "written. The server will start; /info will keep saying elevated: true."
    } else {
        throw "refusing to write an elevated personal install you did not accept. Run this as a standard user, or choose -Profile shared or hardened."
    }
}

function Set-UpShared {
    Say "shared profile: a separate account, not a sandbox"
    if ($elevated) {
        Warn "this shell is elevated, and the shared profile must not run elevated."
        if (Confirm-Action "create the standard account '$Account' and give it Modify on $Box?") {
            New-AgentAccount $Account
            Set-BoxAcl $Box $Account
            Say "next: sign in as '$Account' and run  python -m folderhost up  there, never as Administrator"
        } else {
            Say "nothing created. The recipe is in docs/PRODUCTION.md."
        }
        return
    }

    Say "running as $env:USERNAME; checking the box"
    if (Confirm-Action "restrict $Box to $env:USERNAME (drop inheritance, grant Modify)?") {
        Set-BoxAcl $Box $env:USERNAME
    } else {
        Say "left as it is; the server will still refuse to start if it runs elevated"
    }
    $adminGroup = Get-AdminNames
    if ($adminGroup | Where-Object { $_ -match "(\\|^)$([regex]::Escape($env:USERNAME))$" }) {
        Warn "'$env:USERNAME' is in Administrators, so a command through /exec can"
        Warn "escalate. The shared profile assumes it cannot. Use a standard account."
    }
}

function Set-UpHardened {
    Say "hardened profile: container isolation, verified at startup"
    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $docker) {
        Warn "docker is not on PATH."
        Warn "On Windows the only verifiable isolation is the Docker image with the"
        Warn "WSL2 backend; there is no bubblewrap here. The hardened profile refuses"
        Warn "to start without it. Install Docker Desktop, or use -Profile shared."
        $script:hardenedReady = $false
        return
    }
    Say "found docker"
    Say "start it with:  docker compose up -d --build"
    Say "the container is the jail; do not bind-mount C:\ into it"
}

if (-not (Test-Path $Box)) { New-Item -ItemType Directory -Force -Path $Box | Out-Null }

if (Test-Path .env) {
    Say ".env exists, leaving it alone (set FOLDERHOST_PROFILE=$DeployProfile by hand if needed)"
} else {
    switch ($DeployProfile) {
        'personal' { Set-UpPersonal }
        'shared'   { Set-UpShared }
        'hardened' { Set-UpHardened }
    }

    $token = & $venvPython -c "import secrets; print(secrets.token_urlsafe(32))"
    $lines = @(
        '# folderhost - written by deploy/install-windows.ps1',
        "FOLDERHOST_ROOT=$($Box -replace '\\','/')",
        "FOLDERHOST_TOKEN=$token",
        'FOLDERHOST_PORT=8787',
        "FOLDERHOST_PROFILE=$DeployProfile",
        'FOLDERHOST_APPROVALS=1',
        'FOLDERHOST_MIN_FREE_MB=500'
    )
    if ($allowElevated) { $lines += 'FOLDERHOST_ALLOW_ELEVATED=1' }
    Set-Content -Path .env -Value $lines -Encoding utf8
    Say "wrote .env with a fresh token (never printed here)"
}

# --------------------------------------------------------------------------- #
# what you actually got
# --------------------------------------------------------------------------- #
switch ($DeployProfile) {
    'personal' {
        Write-Host @"

What this profile provides

  isolation : native execution - commands run with the rights of this account
              and are not confined by a sandbox
  defends   : the API cannot name a path outside the folder (enforced in code)
  does not  : stop a shell command from reading C:\Windows\win.ini, your user
              profile, .ssh keys, cloud credentials or other projects
  does not  : survive a hostile process racing the API (no kernel boundary)

"@
    }
    'shared' {
        Write-Host @"

What this profile provides

  isolation : a separate account, not a sandbox - NTFS permissions and ACLs are
              the boundary
  defends   : a command that wanders outside the box hits that account's
              permissions instead of yours
  does not  : contain a kernel or interpreter escape - the kernel is shared
  does not  : protect anything that account can read; keep secrets out of its
              reach, not just out of the workspace
  does not  : verify the ACLs at startup, only that the account is unprivileged

"@
    }
    'hardened' {
        Write-Host @"

What this profile provides

  isolation : container isolation, verified at startup
  defends   : the filesystem, process table and network namespace the container
              gives you, and the server refuses to start without one
  does not  : contain a kernel exploit - a container shares the host kernel
  does not  : help if the container is --privileged or bind-mounts C:\
  does not  : decide network egress for you (FOLDERHOST_SANDBOX_NET)

"@
        if (-not $hardenedReady) { Warn "no sandbox found: the server will refuse to start in this profile" }
    }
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
  5. Check `curl $URL/info` - "satisfied", "elevated" and "isolation" are the
     three fields worth reading before you trust it.

docs/PRODUCTION.md has the table of what each profile defends against, and
SECURITY.md sections 2 and 5 have the rest.

"@
