#!/bin/bash
# sub-merge v3.2 installer — run on ANY VPS that will host the merged link.
# No source URL is typed here any more: the merger auto-generates its two
# tokens, and every sing-box server (including this one) registers itself
# with agent/install-agent.sh. Install on whichever server you like —
# DD (fixed tunnel) is recommended, but any host works,
# and moving the merger to another server later is just re-running this.
#
# Usage:
#   bash install.sh            (installs service, prints TOKEN + REGISTER_TOKEN)
#   bash install.sh --nginx    (also adds the nginx proxy so the merged link
#      works through this server's Argo tunnel:
#      https://<tunnel-domain>/<TOKEN>/sub)
#   bash install.sh --nginx --register-self [--name CC]
#                              (also install the agent on THIS server so it
#                               reports its own subscription URL)
# After install, run `sub` on this host for the management menu
# (rotate the subscription token, check status).
# Existing /etc/sub-merge/config.json is NEVER overwritten on re-install.
# The two tokens are printed once at first install — save them. The public
# TOKEN goes in the client link; REGISTER_TOKEN is the agent secret and
# must never be shared in a client link or a public repo.
#
# Port safety (v2.0+): the service listens on a Unix socket by default
# (/run/sub-merge/sub-merge.sock), NOT a TCP port, so it cannot take a
# node port and no node can take its port.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_DIR="/opt/sub-merge"
CONF_DIR="/etc/sub-merge"
DO_NGINX=0
DO_REGISTER_SELF=0
SELF_NAME=""
while [ $# -gt 0 ]; do
  case "$1" in
    --nginx) DO_NGINX=1; shift ;;
    --register-self) DO_REGISTER_SELF=1; shift ;;
    --name) SELF_NAME="${2:-}"; shift 2 ;;
    *) echo "unknown arg: $1"; exit 1 ;;
  esac
done

echo "== sub-merge v3.2 install =="
# Config: v3 needs no hand-filled source URLs. If there is no config yet,
# start from the example (tokens are CHANGE-ME there); sub_merge.py
# auto-generates both tokens on first start and saves them back.
if [ ! -f "$DIR/config.json" ]; then
  cp "$DIR/config.example.json" "$DIR/config.json"
  echo "Created $DIR/config.json from the example (tokens will be auto-generated)."
fi
python3 -c "import json; c=json.load(open('$DIR/config.json')); print('manual sources in config:', len(c.get('sources') or []), '(0 is normal in v3 — servers register themselves)')"

mkdir -p "$INSTALL_DIR" "$CONF_DIR"
cp "$DIR/sub_merge.py" "$INSTALL_DIR/sub_merge.py"
chmod +x "$INSTALL_DIR/sub_merge.py"
cp "$DIR/nginx-apply.sh" "$INSTALL_DIR/nginx-apply.sh"
chmod +x "$INSTALL_DIR/nginx-apply.sh"
cp "$DIR/menu.sh" "$INSTALL_DIR/menu.sh"
chmod +x "$INSTALL_DIR/menu.sh"
# `sub` shortcut: type it on the merger host to open the menu
# (rotate the subscription token, check status). Re-link on every
# install so a stale link is repaired, not left dangling. The old
# `sub-merge` shortcut is removed (renamed to `sub` 2026-12-05).
ln -sf "$INSTALL_DIR/menu.sh" /usr/local/bin/sub
rm -f /usr/local/bin/sub-merge
if [ -f "$CONF_DIR/config.json" ]; then
  echo "Keeping existing $CONF_DIR/config.json (not overwritten)."
else
  cp "$DIR/config.json" "$CONF_DIR/config.json"
  chmod 600 "$CONF_DIR/config.json"
  echo "Installed config to $CONF_DIR/config.json"
fi
# Registry lives next to the installed config; keep it across re-installs.
[ -f "$CONF_DIR/registry.json" ] || echo '{"sources":[]}' > "$CONF_DIR/registry.json"
chmod 600 "$CONF_DIR/registry.json" 2>/dev/null || true
cp "$DIR/systemd/sub-merge.service" /etc/systemd/system/sub-merge.service
systemctl daemon-reload
systemctl enable sub-merge.service
# restart (not just enable --now): a re-install must actually reload the
# NEW sub_merge.py — enable --now on an already-running service is a
# no-op and the old code keeps serving, so /status stays English/old.
systemctl restart sub-merge.service
sleep 1
systemctl status sub-merge.service --no-pager -l | head -n 20

TOKEN="$(python3 -c "import json; print(json.load(open('$CONF_DIR/config.json'))['token'])")"
REGISTER_TOKEN="$(python3 -c "import json; print(json.load(open('$CONF_DIR/config.json'))['register_token'])")"
# Where does this server's own subscription live? (for the printed URLs)
# install.env stores values quoted, e.g. WIZ_ARGO_DOMAIN='sub.example.com' —
# strip the surrounding quotes or the printed URLs (and self-register)
# end up as https://'sub.example.com'/... which no browser/client accepts.
TUNNEL_DOMAIN="$(grep -E '^WIZ_ARGO_DOMAIN=' /etc/sing-box/install.env 2>/dev/null | cut -d= -f2- || echo "")"
TUNNEL_DOMAIN="${TUNNEL_DOMAIN%\"}"; TUNNEL_DOMAIN="${TUNNEL_DOMAIN#\"}"
TUNNEL_DOMAIN="${TUNNEL_DOMAIN%\'}"; TUNNEL_DOMAIN="${TUNNEL_DOMAIN#\'}"
SERVER_IP="$(grep -E '^WIZ_SERVER_ADDR=' /etc/sing-box/install.env 2>/dev/null | cut -d= -f2- || hostname -I 2>/dev/null | awk '{print $1}')"
SERVER_IP="${SERVER_IP%\"}"; SERVER_IP="${SERVER_IP#\"}"
SERVER_IP="${SERVER_IP%\'}"; SERVER_IP="${SERVER_IP#\'}"
if [ -n "$TUNNEL_DOMAIN" ]; then MERGER_HOST="https://$TUNNEL_DOMAIN"; else MERGER_HOST="http://$SERVER_IP"; fi
echo ""
echo -e "\033[1;33m================ 请保存以下信息 ================\033[0m"
echo -e "\033[1;33m合并订阅链接： $MERGER_HOST/$TOKEN/sub#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85\033[0m"
# ^ '#...' 是订阅备注名（合并订阅）的 URL 编码：客户端用它当订阅名，
# 浏览器/客户端发请求时自动去掉它，服务器收不到，不影响拉取。
echo -e "\033[1;33m查看订阅状态： $MERGER_HOST/$TOKEN/status\033[0m"
echo -e "\033[1;33m注册密钥（仅供服务器注册用，不要放进客户端）： $REGISTER_TOKEN\033[0m"
echo -e "\033[1;33m注册接口地址： $MERGER_HOST/$REGISTER_TOKEN/register\033[0m"
echo -e "\033[1;33m============================================\033[0m"
# 终端里直接能扫的二维码（2026-12-05，用户要求：不只在“查看订阅状态”
# 网页上有，安装输出里、保存信息下面也要有一个，手机对着屏幕就能扫）。
# 用本仓库自己的纯标准库二维码编码画成 ANSI 半方块（黑底白字的反色
# 终端也能扫），和网页上 240px 的码是同一个矩阵。
echo -e "\033[1;33m扫码添加订阅（备注名：合并订阅）：\033[0m"
python3 "$DIR/sub_merge.py" --qr-text "$MERGER_HOST/$TOKEN/sub#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85" || echo "（二维码生成失败，用上面的链接添加）"
echo ""
echo "Local check (via Unix socket):"
if _status_json="$(curl -fsS --unix-socket /run/sub-merge/sub-merge.sock "http://localhost/${TOKEN}/status" 2>/dev/null)"; then
  printf '%s' "$_status_json" | python3 "$DIR/sub_merge.py" --format-status \
    || echo "socket check failed — see systemctl status sub-merge above"
else
  echo "socket check failed — see systemctl status sub-merge above"
fi

if [ "$DO_NGINX" = "1" ]; then
  echo ""
  echo "== nginx proxy (through this server's Argo tunnel) =="
  # BUGFIX (2026-12-05): a bare `location` in its own conf.d file is
  # INVALID — conf.d is included at http level, and nginx refuses
  # "location directive is not allowed here", so the reload failed
  # and /<TOKEN>/sub fell through to sing-box's `location /`, which
  # just returns "sing-box subscription server". The location MUST
  # live INSIDE the existing sing-box server block
  # (/etc/nginx/conf.d/sing-box-sub.conf, the same port Argo points to).
  # CRITICAL (2026-12-05, live DD): the location must match ONLY this
  # merger's TOKEN and REGISTER_TOKEN, exactly. A generic regex like
  # ^/[A-Za-z0-9_-]{8,}/sub$ also matches every sing-box UUID
  # (/<UUID>/sub), so DD's own subscription was hijacked to the
  # merger (404), the merger's own verification of that URL failed,
  # and no server could ever register — total stayed 0.
  # The locations live in their own script now (nginx-apply.sh): the
  # agent's subscription resync also rewrites this same file via
  # sing-box's write_nginx_conf, and must re-apply them afterwards —
  # see agent/install-agent.sh. Both call the same helper.
  rm -f /etc/nginx/conf.d/sub-merge.conf
  if bash "$INSTALL_DIR/nginx-apply.sh" "$TOKEN" "$REGISTER_TOKEN"; then
    _ngx_rc=0
  else
    _ngx_rc=$?
  fi
  if [ "$_ngx_rc" = "2" ]; then
    echo "WARNING: nginx proxy skipped (no sing-box server block found)."
    echo "The merger still runs on its Unix socket."
  elif [ "$_ngx_rc" != "0" ]; then
    exit 1
  fi
  # Verify through the public URL, not just the socket: the socket
  # check above passes even when nginx is not routing to the merger
  # (then /status answers "sing-box subscription server" in a browser
  # while the merger itself is fine). Catch that here, at install time.
  echo "Checking $MERGER_HOST/$TOKEN/status through the tunnel…"
  if curl -fsS --max-time 10 "$MERGER_HOST/$TOKEN/status" 2>/dev/null | grep -q '"total"'; then
    echo "OK: status page answers through the tunnel."
  else
    echo "WARNING: status page did NOT answer through the tunnel."
    echo "The merger runs on its socket, but nginx is not routing to it."
    echo "Re-run: bash install.sh --nginx"
  fi
  echo "Merged subscription (via tunnel): $MERGER_HOST/${TOKEN}/sub#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85"
  echo "Test it: curl -fsS $MERGER_HOST/${TOKEN}/status"
fi

if [ "$DO_REGISTER_SELF" = "1" ]; then
  echo ""
  echo "== registering this server as a source =="
  if [ -f /etc/sing-box/install.env ]; then
    bash "$DIR/agent/install-agent.sh" --merger-url "$MERGER_HOST" \
      --register-token "$REGISTER_TOKEN" ${SELF_NAME:+--name "$SELF_NAME"} \
      || echo "Self-register failed — run agent/install-agent.sh manually with the register token above."
  else
    echo "No local sing-box install (/etc/sing-box/install.env) — skipping self-register."
    echo "On each sing-box server, run: bash agent/install-agent.sh --merger-url $MERGER_HOST --register-token $REGISTER_TOKEN"
  fi
fi

echo ""
# v3.2 (2026-12-05, user request): the command prints in bold yellow
# like the SAVE THESE block above, and the notes below it are Chinese.
# The header line itself is bold green (user request 2026-12-05 14:03
# CST: "这些字改成绿色") — green + bold is the house style for
# highlighted text; the command line stays bold yellow.
echo -e "\033[1;32m== 在其他服务器上装 agent（复制下面这行，粘贴到 CC / Oracle 上就能跑）==\033[0m"
# v3.2 (2026-12-05, user request): print the agent install as a
# COMPLETE one-liner — download + merger URL + register token
# already filled in, nothing left to type or replace by hand.
# The old form printed `bash agent/install-agent.sh ... [--name <name>]`,
# which needed the folder uploaded first AND a placeholder filled in
# (a placeholder was once pasted literally). The token here is the
# agent secret: it is only ever printed in this terminal, never in
# a client link, a web page or a public repo.
echo -e "\033[1;33mrm -rf /tmp/sub-merge-main && curl -fsSL https://github.com/caoj8898-tech/sub-merge/archive/refs/heads/main.tar.gz | tar xz -C /tmp && cd /tmp/sub-merge-main && bash agent/install-agent.sh --merger-url $MERGER_HOST --register-token $REGISTER_TOKEN --name CC\033[0m"
echo -e "\033[1;32m（这行是给 CC 的；Oracle 把末尾 --name CC 改成 --name Oracle 就行，密码不用动。）\033[0m"
echo -e "\033[1;32m各服务器每 5 分钟上报一次；隧道域名换了也不用改这里。\033[0m"
echo -e "\033[1;32m查看已注册的服务器：curl -fsS $MERGER_HOST/${TOKEN}/status\033[0m"
echo -e "\033[1;32m管理菜单：在合并服务这台机器上敲 sub 就能换订阅密码、看合并状态。\033[0m"
