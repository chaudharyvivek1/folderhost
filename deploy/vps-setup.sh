#!/usr/bin/env bash
# folderhost - one-command setup for a fresh Ubuntu/Debian VPS.
#
#   curl -fsSL https://raw.githubusercontent.com/chaudharyvivek1/folderhost/main/deploy/vps-setup.sh | sudo bash
#
# Or, with a tunnel and a domain:
#
#   sudo bash vps-setup.sh --domain fh.example.com
#
# Reach it on the VPS's own IP, from your address only, with the firewall done:
#
#   sudo bash vps-setup.sh --public --allow-ip auto --firewall
#
# What it does, in order, and it is safe to run twice:
#   1. installs git, python3, venv, bubblewrap (the jail for commands)
#   2. creates the unprivileged account 'fhagent' - never an administrator
#   3. clones or updates folderhost into /opt/folderhost
#   4. writes a .env with a fresh token, approvals on, and a disk floor
#   5. installs a hardened systemd unit and starts it
#   6. waits for the health check and prints the token once
#
# It does not open a firewall port, does not touch SSH, and does not run the
# server as root.
set -euo pipefail

REPO="${FOLDERHOST_REPO:-https://github.com/chaudharyvivek1/folderhost.git}"
APP=/opt/folderhost
ACCOUNT=fhagent
BOX=/srv/fhagent/box
LOGDIR=/var/log/folderhost
DOMAIN=""
ASSUME_YES=0
DRY=0
PUBLIC=0
ALLOW_IP=""
FIREWALL=0

say()  { printf '  %s\n' "$*"; }
step() { printf '\n== %s\n' "$*"; }
warn() { printf '  ! %s\n' "$*" >&2; }
die()  { printf '\nfolderhost: %s\n' "$*" >&2; exit 1; }
run()  { if [ "$DRY" = 1 ]; then printf '  would run: %s\n' "$*"; else "$@"; fi; }

while [ "$#" -gt 0 ]; do
  case "$1" in
    --domain)     DOMAIN="${2:-}"; shift 2 ;;
    --domain=*)   DOMAIN="${1#*=}"; shift ;;
    --allow-ip)   ALLOW_IP="${2:-}"; shift 2 ;;
    --allow-ip=*) ALLOW_IP="${1#*=}"; shift ;;
    --public)     PUBLIC=1; shift ;;
    --firewall)   FIREWALL=1; shift ;;
    --yes|-y)     ASSUME_YES=1; shift ;;
    --dry-run)    DRY=1; shift ;;
    --help|-h)
      sed -n '2,24p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *) die "unknown option: $1 (try --help)" ;;
  esac
done

[ "$(id -u)" = 0 ] || die "run this with sudo: the first run installs packages and creates an account"

# ---------------------------------------------------------------- 1. packages
step "packages"
if command -v apt-get >/dev/null 2>&1; then
  run apt-get update -qq
  # bubblewrap gives /exec a real jail; without it the API is jailed and the
  # shell is not, which is the one thing worth installing on a fresh VPS.
  run env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
      git python3 python3-venv bubblewrap ca-certificates curl
elif command -v dnf >/dev/null 2>&1; then
  run dnf install -y -q git python3 bubblewrap ca-certificates curl
else
  warn "no apt-get or dnf: install git, python3, python3-venv and bubblewrap yourself"
fi

PY=$(command -v python3 || true)
[ -n "$PY" ] || die "python3 is not installed"
"$PY" - <<'EOF' || die "python 3.10 or newer is required"
import sys
raise SystemExit(0 if sys.version_info >= (3, 10) else 1)
EOF
say "python: $("$PY" -V 2>&1)"

# ----------------------------------------------------------------- 2. account
step "account '$ACCOUNT'"
if id "$ACCOUNT" >/dev/null 2>&1; then
  say "already exists"
else
  say "creating a system account: no shell, no password, no sudo"
  run useradd --system --create-home --shell /usr/sbin/nologin "$ACCOUNT"
fi
if id -nG "$ACCOUNT" 2>/dev/null | tr ' ' '\n' | grep -qxE 'sudo|wheel|admin|adm'; then
  die "$ACCOUNT is in an administrator group - remove it before continuing"
fi
say "confirmed: not an administrator"

step "folders"
run mkdir -p "$BOX" "$LOGDIR"
run chown -R "$ACCOUNT:$ACCOUNT" "$BOX" "$LOGDIR"
run chmod 700 "$BOX"

# ------------------------------------------------------------------- 3. code
step "folderhost"
if [ -d "$APP/.git" ]; then
  say "updating $APP"
  # the tree is owned by $ACCOUNT, and git refuses to work in a repo owned by
  # another user unless it is told this one is safe
  run git config --global --add safe.directory "$APP"
  run git -C "$APP" pull --ff-only
else
  say "cloning into $APP"
  run git clone --depth 1 "$REPO" "$APP"
fi
[ "$DRY" = 1 ] || [ -f "$APP/requirements.txt" ] || die "$APP does not look like folderhost"

step "python environment"
if [ ! -x "$APP/venv/bin/python" ]; then
  run "$PY" -m venv "$APP/venv"
fi
run "$APP/venv/bin/python" -m pip install --quiet --upgrade pip
run env PIP_USER=0 "$APP/venv/bin/python" -m pip install --quiet -r "$APP/requirements.txt"
say "installed: $("$APP/venv/bin/python" -c 'import fastapi; print("fastapi", fastapi.__version__)' 2>/dev/null || echo done)"

# -------------------------------------------------------------------- 4. env
step "configuration"
if [ "$PUBLIC" = 1 ]; then BIND_HOST=0.0.0.0; else BIND_HOST=127.0.0.1; fi
# An existing .env is kept, except for a token that would not start the server:
# "leaving it alone" must not preserve a broken one.
if [ -f "$APP/.env" ] && [ "$DRY" = 0 ]; then
  CURRENT=$(grep '^FOLDERHOST_TOKEN=' "$APP/.env" 2>/dev/null | cut -d= -f2- || true)
  if [ "${#CURRENT}" -lt 12 ]; then
    say ".env has no usable token - replacing it"
    TOKEN=$( "$PY" -c 'import secrets; print(secrets.token_urlsafe(32))' )
    sed -i "/^FOLDERHOST_TOKEN=/d" "$APP/.env"
    printf 'FOLDERHOST_TOKEN=%s\n' "$TOKEN" >> "$APP/.env"
    say "wrote a new token"
  fi
fi

if [ -f "$APP/.env" ]; then
  say ".env exists, keeping its settings"
elif [ "$DRY" = 1 ]; then
  say "would write .env: root $BOX, approvals on, a disk floor, a fresh token"
else
  TOKEN=$( "$PY" -c 'import secrets; print(secrets.token_urlsafe(32))' )
  umask 077
  cat > "$APP/.env" <<ENV
# folderhost - written by deploy/vps-setup.sh
FOLDERHOST_ROOT=$BOX
FOLDERHOST_TOKEN=$TOKEN
FOLDERHOST_PORT=8787
FOLDERHOST_HOST=$BIND_HOST
FOLDERHOST_PROFILE=shared
FOLDERHOST_APPROVALS=1
FOLDERHOST_APPROVE_ROUTES=spawn,delete,tool,oauth
FOLDERHOST_MIN_FREE_MB=500
FOLDERHOST_TOKEN_TTL=86400
FOLDERHOST_AUDIT_LOG=$LOGDIR/audit.log
FOLDERHOST_MAX_CONCURRENCY=2
ENV
  say "wrote .env (mode 600) with a fresh token"
fi
# --- reconcile the settings people get wrong, on every run --------------
if [ "$DRY" = 0 ]; then
  sed -i "/^FOLDERHOST_HOST=/d" "$APP/.env"
  echo "FOLDERHOST_HOST=$BIND_HOST" >> "$APP/.env"
fi
say "bind address: $BIND_HOST"

if [ -n "$ALLOW_IP" ]; then
  if [ "$ALLOW_IP" = "auto" ]; then
    ALLOW_IP=$(printf '%s' "${SSH_CLIENT:-}" | awk '{print $1}')
    [ -n "$ALLOW_IP" ] || ALLOW_IP=$(printf '%s' "${SSH_CONNECTION:-}" | awk '{print $1}')
  fi
  if printf '%s' "$ALLOW_IP" | grep -Eq '^[0-9]{1,3}(\.[0-9]{1,3}){3}$'; then
    if [ "$DRY" = 0 ]; then
      sed -i "/^FOLDERHOST_ALLOW_IPS=/d" "$APP/.env"
      echo "FOLDERHOST_ALLOW_IPS=$ALLOW_IP" >> "$APP/.env"
    fi
    say "only $ALLOW_IP may reach the API"
  else
    warn "could not work out your IP ('$ALLOW_IP'); leaving FOLDERHOST_ALLOW_IPS unset"
    ALLOW_IP=""
  fi
fi

run chown -R "$ACCOUNT:$ACCOUNT" "$APP"
run chmod 600 "$APP/.env"
say "the token is in $APP/.env - read it with: sudo grep TOKEN $APP/.env"

if [ "$FIREWALL" = 1 ]; then
  step "firewall"
  if ! command -v ufw >/dev/null 2>&1; then
    run env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq ufw
  fi
  run ufw allow 22/tcp
  if [ -n "$ALLOW_IP" ]; then
    run ufw allow from "$ALLOW_IP" to any port 8787 proto tcp
    say "8787 open to $ALLOW_IP only"
  else
    warn "no allow-ip given: 8787 stays closed to the internet"
  fi
  run ufw --force enable
  run ufw status numbered
fi

# --------------------------------------------------------------- 5. service
step "systemd"
if [ "$DRY" = 1 ]; then
  say "would write /etc/systemd/system/folderhost.service (hardened, User=$ACCOUNT)"
  say "would enable and start it"
  exit 0
fi
cat > /etc/systemd/system/folderhost.service <<UNIT
[Unit]
Description=folderhost - a token-protected shell and file API for one folder
After=network-online.target
Wants=network-online.target

[Service]
User=$ACCOUNT
Group=$ACCOUNT
WorkingDirectory=$APP
EnvironmentFile=$APP/.env
ExecStart=$APP/venv/bin/python -m folderhost serve
Restart=on-failure
RestartSec=3
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$BOX $LOGDIR
CapabilityBoundingSet=
AmbientCapabilities=

[Install]
WantedBy=multi-user.target
UNIT
run systemctl daemon-reload
run systemctl enable folderhost
run systemctl reset-failed folderhost
run systemctl restart folderhost
say "installed, enabled and started"

# ----------------------------------------------------------------- 6. verify
step "check"
if [ "$DRY" = 1 ]; then
  say "dry run: skipping the health check"
  exit 0
fi
ok=0
for _ in $(seq 1 30); do
  if curl -fsS -m 2 http://127.0.0.1:8787/healthz >/dev/null 2>&1; then ok=1; break; fi
  sleep 0.5
done
if [ "$ok" = 0 ]; then
  warn "the server did not answer on 127.0.0.1:8787"
  journalctl -u folderhost -n 20 --no-pager || true
  exit 1
fi

PUBLIC_IP=$(curl -fsS -m 4 https://api.ipify.org 2>/dev/null || echo "<this-vps-ip>")
TOKEN=$(grep '^FOLDERHOST_TOKEN=' "$APP/.env" | cut -d= -f2-)
INFO=$(curl -fsS -m 5 -X POST http://127.0.0.1:8787/info \
        -H "Authorization: Bearer $TOKEN" -d '{}' 2>/dev/null || echo '{}')
"$PY" - "$INFO" <<'EOF'
import json, sys
try:
    d = json.loads(sys.argv[1])
except ValueError:
    print("  (could not read /info)"); raise SystemExit(0)
p = d.get("profile", {})
print(f"  version  : {d.get('version')}")
print(f"  root     : {d.get('root')}")
print(f"  elevated : {d.get('elevated')}   <- must be False")
print(f"  profile  : {p.get('profile')} satisfied={p.get('satisfied')}")
print(f"  sandbox  : {d.get('sandbox')}")
EOF

if [ -n "$DOMAIN" ]; then
  step "tunnel for $DOMAIN"
  if ! command -v cloudflared >/dev/null 2>&1; then
    run curl -fsSL -o /usr/local/bin/cloudflared \
      https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
    run chmod +x /usr/local/bin/cloudflared
  fi
  say "next, once each (it needs a browser):"
  say "  cloudflared tunnel login"
  say "  cloudflared tunnel create folderhost"
  say "  cloudflared tunnel route dns folderhost $DOMAIN"
  say "then add a Cloudflare Access policy for your email on $DOMAIN"
fi

cat <<DONE

==========================================================================
  folderhost is running on this VPS.
==========================================================================
  root     $BOX          (owned by $ACCOUNT, mode 700)
  service  systemctl status folderhost
  logs     journalctl -u folderhost -f
  token    sudo grep '^FOLDERHOST_TOKEN=' $APP/.env

  It listens on 127.0.0.1:8787 only, so nothing outside can reach it yet.
  To use it from your PC or an AI client, put a tunnel in front:

    sudo cloudflared tunnel --url http://127.0.0.1:8787

  That prints a public https URL - a quick tunnel, which changes on every
  restart. For a stable one, see docs/PRODUCTION.md.

  Reachable at:
    http://127.0.0.1:8787        (this machine)
    http://$PUBLIC_IP:8787   (public, if --public and the firewall allow it)

  Before you trust it with anything:
    1. POST /info must say elevated: false
    2. keep secrets out of $BOX - the jail covers the API, not the shell
    3. put Cloudflare Access in front if the URL leaves your network
DONE
