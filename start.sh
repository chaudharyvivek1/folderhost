#!/usr/bin/env sh
# folderhost - one command to start everything.
#   ./start.sh
#   ./start.sh --no-tunnel
cd "$(dirname "$0")" || exit 1
exec python3 -m folderhost up "$@"
