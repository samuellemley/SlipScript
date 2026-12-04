#!/usr/bin/env bash
# Deploy SlipScript to the IONOS production server in one shot.
#
# Replaces manual SFTP: syncs files, preserves permissions, removes
# stale files that shouldn't be there, reinstalls dependencies only if
# requirements.txt changed, and smoke-tests the live site afterward.
#
# Usage:
#   ./deploy.sh
# Run from anywhere — it locates itself and syncs its own directory.
#
# One-time setup: fill in SSH_HOST below with the same login string
# you already use for `ssh ...` (e.g. u81063709@access.ionos.com).

set -euo pipefail

SSH_HOST="u81063709@home578180479.1and1-data.host"
REMOTE_DIR="samlemley.info/slipscript"   # relative to your home dir on the server
SITE_URL="https://samlemley.info/slipscript/"

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "$SSH_HOST" = "CHANGE_ME@access.ionos.com" ]; then
  echo "Edit deploy.sh and set SSH_HOST to your real SSH login first." >&2
  exit 1
fi

echo "==> Syncing $SRC_DIR -> $SSH_HOST:~/$REMOTE_DIR"
rsync -avz --delete \
  --exclude 'venv/' \
  --exclude '.env' \
  --exclude '__pycache__/' \
  --exclude '*.pyc' \
  --exclude 'error.log' \
  --exclude 'debug.cgi' \
  --exclude 'debug.log' \
  --exclude 'ping.cgi' \
  "$SRC_DIR"/ "$SSH_HOST:~/$REMOTE_DIR/"

echo "==> Fixing permissions (web-readable files, executable index.cgi)"
# rsync -a copies local permissions, and iCloud-synced copies can be
# owner-only (rw-------), which makes Apache serve a blank page.
ssh "$SSH_HOST" "cd ~/$REMOTE_DIR && find . -path ./venv -prune -o -type d -exec chmod 755 {} + && find . -path ./venv -prune -o -type f -exec chmod 644 {} + && chmod 755 index.cgi"

echo "==> Installing any new/updated dependencies"
ssh "$SSH_HOST" "cd ~/$REMOTE_DIR && venv/bin/pip install -q -r requirements.txt"

echo "==> Smoke test: $SITE_URL"
STATUS=$(curl -s -o /dev/null -w "%{http_code}" "$SITE_URL")
if [ "$STATUS" = "200" ]; then
  echo "OK — site returned 200."
else
  echo "WARNING — site returned $STATUS."
  echo "Check the log: ssh $SSH_HOST 'tail -50 ~/$REMOTE_DIR/error.log'"
fi
