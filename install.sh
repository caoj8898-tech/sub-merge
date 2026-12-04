#!/bin/bash
# sub-merge v1.0 installer — run on the VPS that will host the merged link
# (recommended: DD 107.174.123.59, it has the fixed tunnel dd.corg.cc.cd).
# Usage:
#   1. Edit config.json first (copy config.example.json -> config.json,
#      fill in the 3 real /<UUID>/sub URLs and a random token).
#   2. bash install.sh            (installs service, does NOT touch sing-box)
#   3. bash install.sh --nginx    (also adds an nginx proxy so the merged
#      link works through the existing fixed tunnel:
#      https://dd.corg.cc.cd/<TOKEN>/sub)
# Existing config.json is NEVER overwritten on re-install.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_DIR="/opt/sub-merge"
CONF_DIR="/etc/sub-merge"

echo "== sub-merge v1.0 install =="
[ -f "$DIR/config.json" ] || { echo "ERROR: $DIR/config.json not found — copy config.example.json to config.json and fill in the 3 sub URLs + token first."; exit 1; }
python3 -c "import json; c=json.load(open('$DIR/config.json')); assert c.get('token') and 'CHANGE-ME' not in c['token'], 'token not set'; [ (_ for _ in ()) if 'CHANGE-ME' not in s['url'] else (_ for _ in ()).throw(SystemExit('source '+s.get('name','?')+' URL still placeholder')) for s in c['sources'] ]; print('config OK:', len(c['sources']), 'sources')"

mkdir -p "$INSTALL_DIR" "$CONF_DIR"
cp "$DIR/sub_merge.py" "$INSTALL_DIR/sub_merge.py"
chmod +x "$INSTALL_DIR/sub_merge.py"
if [ -f "$CONF_DIR/config.json" ]; then
  echo "Keeping existing $CONF_DIR/config.json (not overwritten)."
else
  cp "$DIR/config.json" "$CONF_DIR/config.json"
  chmod 600 "$CONF_DIR/config.json"
  echo "Installed config to $CONF_DIR/config.json"
fi
cp "$DIR/systemd/sub-merge.service" /etc/systemd/system/sub-merge.service
systemctl daemon-reload
systemctl enable --now sub-merge.service
sleep 1
systemctl status sub-merge.service --no-pager -l | head -n 20
TOKEN="$(python3 -c "import json; print(json.load(open('$CONF_DIR/config.json'))['token'])")"
echo ""
echo "Local check:"
curl -fsS "http://127.0.0.1:25900/${TOKEN}/status" | head -n 30
echo ""
echo "Merged subscription (direct): http://<this-server-IP>:25900/${TOKEN}/sub"

if [ "${1:-}" = "--nginx" ]; then
  echo ""
  echo "== nginx proxy (through the existing fixed tunnel) =="
  cat > /etc/nginx/conf.d/sub-merge.conf <<'EOF'
# sub-merge: proxy /<token>/sub through the existing Argo tunnel (port 8080 nginx).
# The token is part of the path, so this location only matches token paths.
location ~ ^/[A-Za-z0-9_-]{8,}/(sub|sub\.txt|status)$ {
    proxy_pass http://127.0.0.1:25900;
    proxy_set_header Host $host;
    proxy_http_version 1.1;
}
EOF
  nginx -t && systemctl reload nginx
  echo "Merged subscription (via tunnel): https://<tunnel-domain>/${TOKEN}/sub"
  echo "Test it: curl -fsS https://<tunnel-domain>/${TOKEN}/status"
fi
echo ""
echo "Done. If a source URL changes (e.g. CC try-tunnel domain), edit"
echo "$CONF_DIR/config.json and run: systemctl restart sub-merge"
