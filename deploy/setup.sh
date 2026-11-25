#!/usr/bin/env bash
# One-shot Linux setup: venv, token, systemd service, cloudflared quick tunnel.
#
#   bash deploy/setup.sh /home/me/box
#
# Edit the generated .env before exposing anything to the internet.
set -euo pipefail

BOX="${1:-$HOME/box}"
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> folderbox setup"
echo "    app:  $APP_DIR"
echo "    box:  $BOX"
mkdir -p "$BOX"

command -v python3 >/dev/null || { echo "python3 is required"; exit 1; }
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

TOKEN="$("$APP_DIR/.venv/bin/python" -m folderbox token)"

cat > "$APP_DIR/.env" <<EOF
FOLDERBOX_ROOT=$BOX
FOLDERBOX_TOKEN=$TOKEN
FOLDERBOX_HOST=127.0.0.1
FOLDERBOX_PORT=8787
FOLDERBOX_SANDBOX=none
FOLDERBOX_MAX_TIMEOUT=300
FOLDERBOX_AUDIT_LOG=$BOX/.folderbox/audit.log
EOF
chmod 600 "$APP_DIR/.env"
echo "==> wrote $APP_DIR/.env (token: $TOKEN)"
echo "    keep that token secret - it is the only password on the door."

if command -v cloudflared >/dev/null; then
  echo
  echo "==> cloudflared found. For a temporary public URL run:"
  echo "    cloudflared tunnel --url http://127.0.0.1:8787"
  echo "    For a stable URL with your own domain, see deploy/cloudflared-config.yml.example"
else
  echo
  echo "==> cloudflared not installed. Install it with:"
  echo "    curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -o cloudflared"
  echo "    chmod +x cloudflared && sudo mv cloudflared /usr/local/bin/"
fi

echo
echo "==> start the server:"
echo "    set -a; . $APP_DIR/.env; set +a"
echo "    $APP_DIR/.venv/bin/python -m folderbox serve"
echo
echo "==> or install it as a service:"
echo "    edit deploy/folderbox.service, then:"
echo "    sudo cp deploy/folderbox.service /etc/systemd/system/folderbox@.service"
echo "    sudo systemctl enable --now folderbox@\$(whoami)"
