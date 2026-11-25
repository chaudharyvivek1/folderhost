#!/usr/bin/env bash
# One-shot Linux setup: venv, token, systemd service, cloudflared quick tunnel.
#
#   bash deploy/setup.sh /home/me/box
#
# Edit the generated .env before exposing anything to the internet.
set -euo pipefail

BOX="${1:-$HOME/box}"
APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> folderhost setup"
echo "    app:  $APP_DIR"
echo "    box:  $BOX"
mkdir -p "$BOX"

command -v python3 >/dev/null || { echo "python3 is required"; exit 1; }
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

TOKEN="$("$APP_DIR/.venv/bin/python" -m folderhost token)"

cat > "$APP_DIR/.env" <<EOF
FOLDERHOST_ROOT=$BOX
FOLDERHOST_TOKEN=$TOKEN
FOLDERHOST_HOST=127.0.0.1
FOLDERHOST_PORT=8787
FOLDERHOST_SANDBOX=none
FOLDERHOST_MAX_TIMEOUT=300
FOLDERHOST_AUDIT_LOG=$BOX/.folderhost/audit.log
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
echo "    $APP_DIR/.venv/bin/python -m folderhost serve"
echo
echo "==> or install it as a service:"
echo "    edit deploy/folderhost.service, then:"
echo "    sudo cp deploy/folderhost.service /etc/systemd/system/folderhost@.service"
echo "    sudo systemctl enable --now folderhost@\$(whoami)"
