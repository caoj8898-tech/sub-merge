#!/bin/bash
# sub-merge v2.0 installer — run on the VPS that will host the merged link
# (recommended: DD 107.174.123.59, it has the fixed tunnel dd.corg.cc.cd).
# Usage:
#   1. Edit config.json first (copy config.example.json -> config.json,
#      fill in the real /<UUID>/sub URLs and a random token; a source
#      needs NO name — without one the prefix is auto-derived from
#      its URL, see README "未知服务器怎么标识").
#   2. bash install.sh            (installs service, does NOT touch sing-box)
#   3. bash install.sh --nginx    (also adds an nginx proxy so the merged
#      link works through the existing fixed tunnel:
#      https://dd.corg.cc.cd/<TOKEN>/sub)
# Existing config.json is NEVER overwritten on re-install.
#
# Port safety (v2.0): the service listens on a Unix socket by default
# (/run/sub-merge/sub-merge.sock), NOT a TCP port, so it cannot take a
# node port and no node can take its port. If config sets a TCP listen
# instead, the service auto-picks a free port outside the node ranges
# (never s-ui xray 20390-29023) and prints the port it actually uses.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_DIR="/opt/sub-merge"
CONF_DIR="/etc/sub-merge"

echo "== sub-merge v2.0 install =="
[ -f "$DIR/config.json" ] || { echo "ERROR: $DIR/config.json not found — copy config.example.json to config.json and fill in the sub URLs + token first."; exit 1; }
python3 -c "import json; c=json.load(open('$DIR/config.json')); assert c.get('token') and 'CHANGE-ME' not in c['token'], 'token not set'; [ (_ for _ in ()) if 'CHANGE-ME' not in s['url'] else (_ for _ in ()).throw(SystemExit('source #%d URL still placeholder' % (i+1))) for i,s in enumerate(c['sources']) ]; print('config OK:', len(c['sources']), 'sources')"

# Pre-flight: warn if the configured TCP port (if any) is already in use,
# and say who owns it — the service itself would auto-pick another port,
# but the operator should know before nginx is pointed at the old one.
python3 - "$DIR/config.json" <<'PY'
import json, socket, sys
c = json.load(open(sys.argv[1]))
listen = c.get("listen", "")
if listen.startswith("tcp:"):
    host, _, port = listen[4:].rpartition(":")
    s = socket.socket()
    try:
        s.bind((host or "127.0.0.1", int(port)))
        print(f"TCP port {port} is free.")
    except OSError as e:
        print(f"WARNING: TCP port {port} is already in use ({e}) — sub-merge will auto-pick a free port outside the node ranges; check 'ss -tlnp' for the owner.")
    finally:
        s.close()
else:
    print("Listen mode: Unix socket (no TCP port, no conflict possible).")
PY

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
SOCK="$(python3 -c "import json; print(json.load(open('$CONF_DIR/config.json')).get('listen','unix:/run/sub-merge/sub-merge.sock').removeprefix('unix:'))" 2>/dev/null || echo /run/sub-merge/sub-merge.sock)"
echo ""
echo "Local check (via Unix socket):"
curl -fsS --unix-socket "$SOCK" "http://localhost/${TOKEN}/status" | head -n 40 || echo "socket check failed — see systemctl status sub-merge above"

if [ "${1:-}" = "--nginx" ]; then
  echo ""
  echo "== nginx proxy (through the existing fixed tunnel) =="
  cat > /etc/nginx/conf.d/sub-merge.conf <<'EOF'
# sub-merge: proxy /<token>/sub through the existing Argo tunnel (port 8080 nginx).
# Upstream is the Unix socket — no TCP port involved.
# The token is part of the path, so this location only matches token paths.
location ~ ^/[A-Za-z0-9_-]{8,}/(sub|sub\.txt|status)$ {
    proxy_pass http://unix:/run/sub-merge/sub-merge.sock;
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
echo "To see the prefix actually used for each source (incl. auto-derived ones):"
echo "  curl -fsS --unix-socket /run/sub-merge/sub-merge.sock http://localhost/${TOKEN}/status"
