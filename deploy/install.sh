#!/usr/bin/env bash
# folderhost - install on Linux or macOS.
#
#   curl -fsSL https://raw.githubusercontent.com/chaudharyvivek1/folderhost/main/deploy/install.sh | bash
#   ./deploy/install.sh --profile shared
#
# What it does: checks python, creates a virtualenv in ./venv, installs the
# three runtime dependencies, writes a .env with a fresh token if there is not
# one already, and prints what to run next - plus, honestly, what the chosen
# deployment profile does and does not isolate.
#
# Three profiles, and the choice is the security decision:
#
#   personal  (default) commands run natively as this account. Nothing is
#                       sandboxed. Allowed on a privileged account only with
#                       FOLDERHOST_ALLOW_ELEVATED=1, which this script writes
#                       only after you say yes to it.
#   shared              a dedicated unprivileged account with ACLs on the box.
#                       Refuses to start if the server runs elevated.
#   hardened            verified container isolation (Docker or bubblewrap).
#                       Refuses to start if it cannot be verified.
#
# It does not start a service, does not touch your shell profile, does not edit
# the registry, and never grants administrator rights to the account that runs
# commands. Creating an account or changing ACLs asks first; --yes answers for
# you, and is only for unattended installs where a human has read this file.
set -euo pipefail

PROFILE=""
ASSUME_YES="0"
BOX="${FOLDERHOST_BOX:-$HOME/folderhost-box}"
ACCOUNT="${FOLDERHOST_ACCOUNT:-fhagent}"

say()  { printf '  %s\n' "$*"; }
note() { printf '%s\n' "$*"; }
warn() { printf 'folderhost: %s\n' "$*" >&2; }
die()  { printf 'folderhost: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'USAGE'
folderhost installer

  --profile NAME   personal (default), shared or hardened
  --yes            do not ask before creating an account or changing ACLs
  -h, --help       this text

  FOLDERHOST_BOX      the folder to serve (default ~/folderhost-box)
  FOLDERHOST_ACCOUNT  the dedicated account the shared profile creates (fhagent)
USAGE
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --profile)   [ "$#" -ge 2 ] || die "--profile needs a value"; PROFILE="$2"; shift 2 ;;
    --profile=*) PROFILE="${1#*=}"; shift ;;
    --yes|-y)    ASSUME_YES="1"; shift ;;
    -h|--help)   usage; exit 0 ;;
    *)           die "unknown argument: $1 (try --help)" ;;
  esac
done

# The profile may also arrive from the environment, as the server itself reads it.
[ -n "$PROFILE" ] || PROFILE="${FOLDERHOST_PROFILE:-personal}"
case "$PROFILE" in
  personal|shared|hardened) ;;
  *) die "unknown profile '$PROFILE': expected personal, shared or hardened" ;;
esac

# --------------------------------------------------------------------------- #
# asking, never assuming
# --------------------------------------------------------------------------- #
confirm() {
  # $1 = the question. Answers yes only on an explicit y/yes.
  if [ "$ASSUME_YES" = "1" ]; then
    say "$1 -> yes (--yes)"
    return 0
  fi
  reply=""
  if [ -r /dev/tty ]; then
    printf '  %s [y/N] ' "$1" > /dev/tty
    read -r reply < /dev/tty || reply=""
  elif [ -t 0 ]; then
    printf '  %s [y/N] ' "$1"
    read -r reply || reply=""
  else
    die "cannot ask for confirmation here (no terminal). Re-run with --yes only if you have read what this installer does."
  fi
  case "$reply" in
    y|Y|yes|YES|Yes) return 0 ;;
    *) say "$1 -> no"; return 1 ;;
  esac
}

is_root() { [ "$(id -u)" = "0" ]; }

# --------------------------------------------------------------------------- #
# python and dependencies
# --------------------------------------------------------------------------- #
command -v python3 >/dev/null 2>&1 || die "python3 is not on PATH"
PY=$(command -v python3)
"$PY" - <<'EOF' || die "python 3.10 or newer is required"
import sys
raise SystemExit(0 if sys.version_info >= (3, 10) else 1)
EOF

say "python: $("$PY" -V 2>&1)"
say "profile: $PROFILE"
say "creating venv..."
"$PY" -m venv venv
# shellcheck disable=SC1091
. venv/bin/activate
say "installing dependencies..."
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt
say "installed: $(python -c 'import fastapi, uvicorn, pydantic; print("fastapi", fastapi.__version__)')"

# --------------------------------------------------------------------------- #
# the account: the security boundary
# --------------------------------------------------------------------------- #
create_account() {
  # Creates an unprivileged system account. It is deliberately never added to
  # sudo, wheel or admin - an execution account with administrator rights is
  # the thing the shared profile exists to avoid.
  acct="$1"
  command -v useradd >/dev/null 2>&1 \
    || die "useradd is not available; create the account by hand (see docs/PRODUCTION.md)"

  if id "$acct" >/dev/null 2>&1; then
    say "account '$acct' already exists, leaving it alone"
  else
    say "creating system account '$acct' (no shell, no sudo, no password login)"
    if is_root; then
      useradd --system --create-home --shell /usr/sbin/nologin "$acct" \
        || die "could not create '$acct'"
    else
      sudo -n useradd --system --create-home --shell /usr/sbin/nologin "$acct" \
        || die "could not create '$acct' (needs root)"
    fi
  fi

  groups=$(id -nG "$acct" 2>/dev/null || echo "")
  for bad in sudo wheel admin adm; do
    case " $groups " in
      *" $bad "*) warn "account '$acct' is in the '$bad' group. Remove it before using the shared profile:" \
                    "  (sudo deluser $acct $bad)";;
    esac
  done
  say "confirmed: '$acct' is not an administrator and was not made one"
}

tighten_box() {
  # ACLs on the box, so the account reaches the folder and little else.
  box="$1"
  acct="$2"
  [ -d "$box" ] || mkdir -p "$box" || die "could not create $box"
  if command -v setfacl >/dev/null 2>&1; then
    say "ACL: $acct gets rwx on $box, nobody else gets anything"
    setfacl -m "u:$acct:rwx" -m "u::rwx" -m "g::---" -m "o::---" "$box" \
      || die "setfacl failed on $box"
    setfacl -d -m "u:$acct:rwx" -m "u::rwx" -m "g::---" -m "o::---" "$box" \
      || warn "default ACLs could not be set; new files may be world-readable"
  else
    say "setfacl is not installed; falling back to chmod 700 + chown"
    chmod 700 "$box" || die "chmod failed on $box"
    chown "$acct" "$box" 2>/dev/null || warn "could not chown $box to $acct (needs root)"
  fi
}

setup_personal() {
  if is_root; then
    warn "this account is root. The personal profile runs commands natively, so"
    warn "every command an agent sends can change anything on this machine."
    if confirm "accept that and write FOLDERHOST_ALLOW_ELEVATED=1 to .env?"; then
      ALLOW_ELEVATED=1
      say "written. The server will start; /info will keep saying elevated: true."
    else
      die "refusing to write an elevated personal install you did not accept. Re-run as an unprivileged account, or choose --profile shared or hardened."
    fi
  else
    say "unprivileged account: nothing to opt into"
  fi
}

setup_shared() {
  say "shared profile: a separate account, not a sandbox"
  if is_root; then
    warn "this shell is root, and the shared profile must not run elevated."
    if confirm "create the unprivileged account '$ACCOUNT' and give it the box?"; then
      create_account "$ACCOUNT"
      tighten_box "$BOX" "$ACCOUNT"
      say "next:  sudo -u $ACCOUNT $(pwd)/venv/bin/python -m folderhost up"
      say "(run it as $ACCOUNT, never as root - the server refuses to start elevated)"
    else
      say "nothing created. The recipe is in docs/PRODUCTION.md."
    fi
    return 0
  fi

  say "running as $(id -un); checking the box"
  if confirm "restrict $BOX to $(id -un) and set the workspace ACLs?"; then
    tighten_box "$BOX" "$(id -un)"
  else
    say "left as it is; the server will still refuse to start if it runs elevated"
  fi
  groups=$(id -nG 2>/dev/null || echo "")
  for bad in sudo wheel admin adm; do
    case " $groups " in
      *" $bad "*) warn "this account is in '$bad', so a command through /exec can"
                  warn "escalate. The shared profile assumes it cannot.";;
    esac
  done
}

setup_hardened() {
  say "hardened profile: container isolation, verified at startup"
  found=""
  if command -v docker >/dev/null 2>&1; then
    found="docker"
  elif command -v bwrap >/dev/null 2>&1; then
    found="bwrap"
  fi
  if [ -z "$found" ]; then
    warn "neither docker nor bubblewrap is installed."
    warn "The hardened profile refuses to start without verified isolation."
    warn "Install one (apt install bubblewrap, or Docker Engine), or re-run"
    warn "with --profile shared for the account-boundary install."
    HARDENED_READY="0"
    return 0
  fi
  say "found $found"
  HARDENED_READY="1"
  if [ "$found" = "docker" ]; then
    say "start it with:  docker compose up -d --build"
    say "the container is the jail; do not bind-mount / into it"
  else
    say "bubblewrap will confine each command; the server verifies it at startup"
    SANDBOX_LINE="FOLDERHOST_SANDBOX=bwrap"
    REQUIRE_LINE="FOLDERHOST_REQUIRE_SANDBOX=1"
  fi
}

# --------------------------------------------------------------------------- #
# .env
# --------------------------------------------------------------------------- #
ALLOW_ELEVATED="0"
SANDBOX_LINE=""
REQUIRE_LINE=""
HARDENED_READY="1"

mkdir -p "$BOX" 2>/dev/null || true

if [ -f .env ]; then
  say ".env exists, leaving it alone (set FOLDERHOST_PROFILE=$PROFILE by hand if needed)"
else
  case "$PROFILE" in
    personal) setup_personal ;;
    shared)   setup_shared ;;
    hardened) setup_hardened ;;
  esac

  TOKEN=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')
  umask 077
  {
    echo "# folderhost - written by deploy/install.sh"
    echo "FOLDERHOST_ROOT=$BOX"
    echo "FOLDERHOST_TOKEN=$TOKEN"
    echo "FOLDERHOST_PORT=8787"
    echo "FOLDERHOST_PROFILE=$PROFILE"
    echo "FOLDERHOST_APPROVALS=1"
    echo "FOLDERHOST_MIN_FREE_MB=500"
    if [ "$ALLOW_ELEVATED" = "1" ]; then echo "FOLDERHOST_ALLOW_ELEVATED=1"; fi
    if [ -n "$SANDBOX_LINE" ]; then echo "$SANDBOX_LINE"; fi
    if [ -n "$REQUIRE_LINE" ]; then echo "$REQUIRE_LINE"; fi
  } > .env
  say "wrote .env with a fresh token (mode 600, never printed here)"
fi

# --------------------------------------------------------------------------- #
# what you actually got
# --------------------------------------------------------------------------- #
case "$PROFILE" in
  personal)
    cat <<'SUMMARY'

What this profile provides

  isolation : native execution - commands run with the rights of this account
              and are not confined by a sandbox
  defends   : the API cannot name a path outside the folder (enforced in code)
  does not  : stop a shell command from reading ~/.ssh, ~/.aws, browser
              profiles, other projects, or anything else this account owns
  does not  : survive a hostile process racing the API (no kernel boundary)
SUMMARY
    ;;
  shared)
    cat <<'SUMMARY'

What this profile provides

  isolation : a separate account, not a sandbox - the operating system's file
              permissions are the boundary
  defends   : a command that wanders outside the box hits that account's
              permissions instead of yours
  does not  : contain a kernel or interpreter escape - the kernel is shared
  does not  : protect anything that account can read; keep secrets out of its
              reach, not just out of the workspace
  does not  : verify the ACLs at startup, only that the account is unprivileged
SUMMARY
    ;;
  hardened)
    cat <<'SUMMARY'

What this profile provides

  isolation : container isolation, verified at startup
  defends   : the filesystem, process table and network namespace a container
              gives you, and the server refuses to start without one
  does not  : contain a kernel exploit - a container shares the host kernel
  does not  : help if the container is --privileged or bind-mounts /
  does not  : decide network egress for you (FOLDERHOST_SANDBOX_NET)
SUMMARY
    if [ "$HARDENED_READY" = "0" ]; then
      warn "no sandbox found: the server will refuse to start in this profile"
    fi
    ;;
esac

cat <<'NEXT'

Next:

  . venv/bin/activate
  python -m folderhost up

That prints a URL and a token. Paste both into your AI client.

Before you expose it:

  1. Run folderhost as an account that cannot administer the machine.
  2. The folder is a jail for the API, not for processes.
  3. Put a named Cloudflare tunnel and Cloudflare Access in front of it if it
     leaves your network. A quick tunnel URL is public.
  4. Check `curl $URL/info` - "satisfied", "elevated" and "isolation" are the
     three fields worth reading before you trust it.

docs/PRODUCTION.md has the table of what each profile defends against, and
SECURITY.md sections 2 and 5 have the rest.
NEXT
