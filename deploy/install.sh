#!/usr/bin/env bash
# folderhost - install on Linux or macOS.
#
#   curl -fsSL https://raw.githubusercontent.com/chaudharyvivek1/folderhost/main/deploy/install.sh | bash
#
# What it does: checks python, creates a virtualenv in ./venv, installs the
# three runtime dependencies, writes a .env with a fresh token if there is not
# one already, and prints what to run next. It does not start anything, does not
# touch your shell profile, and does not need sudo.
set -euo pipefail

say() { printf '  %s\n' "$*"; }
die() { printf 'folderhost: %s\n' "$*" >&2; exit 1; }

command -v python3 >/dev/null 2>&1 || die "python3 is not on PATH"
PY=$(command -v python3)
"$PY" - <<'EOF' || die "python 3.10 or newer is required"
import sys
raise SystemExit(0 if sys.version_info >= (3, 10) else 1)
EOF

say "python: $("$PY" -V 2>&1)"
say "creating venv..."
"$PY" -m venv venv
# shellcheck disable=SC1091
. venv/bin/activate
say "installing dependencies..."
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt
say "installed: $(python -c 'import fastapi, uvicorn, pydantic; print("fastapi", fastapi.__version__)')"

if [ -f .env ]; then
  say ".env exists, leaving it alone"
else
  TOKEN=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')
  umask 077
  cat > .env <<ENV
# folderhost - written by deploy/install.sh
FOLDERHOST_ROOT=$HOME/folderhost-box
FOLDERHOST_TOKEN=$TOKEN
FOLDERHOST_PORT=8787
ENV
  mkdir -p "$HOME/folderhost-box"
  say "wrote .env with a fresh token (mode 600)"
fi

cat <<'NEXT'

Next:

  . venv/bin/activate
  python -m folderhost up

That prints a URL and a token. Paste both into your AI client.

Before you expose it, read this - it is the difference between a useful tool
and a shell on your machine:

  1. Run folderhost as an ordinary user, never root. If this account can sudo,
     so can a command an agent runs through /exec.
  2. The folder is a jail for the API, not for processes. Nothing in /etc or
     $HOME is protected from a shell command.
  3. Set FOLDERHOST_APPROVALS=1 and FOLDERHOST_MIN_FREE_MB=500 in .env.
  4. Put a named Cloudflare tunnel and Cloudflare Access in front of it if it
     leaves your network. A quick tunnel URL is public.

The full list is in SECURITY.md, section 2 and the safety notes in README.md.
NEXT
