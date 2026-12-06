#!/bin/bash
# sub-merge v3.9 installer — run on ANY VPS that will host the merged link.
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
#   bash install.sh --uninstall
#                              (removes the merger from this host; the agent
#                               is NOT touched. The flag itself is the
#                               confirmation — no prompt.)
#   bash install.sh --uninstall-all
#                              (removes the agent FIRST — its unregister
#                               needs the merger still running — then the
#                               merger. The flag itself is the confirmation.)
#   bash install.sh --set-release <commit> <sha256>
#                              (only records the release pin in
#                               /etc/sub-merge/release.json so the
#                               agent one-liner installs that exact
#                               commit, verified; no reinstall.
#                               For a merger installed from a
#                               manually uploaded folder.)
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
# v3.4: when there is no tunnel domain, the merged link is served by
# nginx on WIZ_NGINX_PORT (default 8080), so the printed URL carries
# that port (http://<IP>:8080/<TOKEN>/sub — plain http://<IP> would
# fail, nginx is not on port 80). If nginx cannot serve it (no server
# block, or the port is taken by another program, or it is not
# listening at all), install.sh automatically switches the merger to
# direct TCP on a verified-free port from 18080 and prints that URL
# instead. See merger-url.sh for the URL rules.
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_DIR="/opt/sub-merge"
CONF_DIR="/etc/sub-merge"
# Env overrides (for tests): INSTALL_ENV, INSTALL_NGINX_CONF.
INSTALL_ENV="${INSTALL_ENV:-/etc/sing-box/install.env}"
INSTALL_NGINX_CONF="${INSTALL_NGINX_CONF:-/etc/nginx/conf.d/sing-box-sub.conf}"
# v3.9: release pinning (fixed commit + SHA-256). The v3.8 pin was
# broken by design: PINNED_TARBALL_SHA256 lived in install.sh,
# which is INSIDE the tarball it pinned — fill the pin, push
# install.sh again, and the tarball hash changes, so the pin could
# never match and every fresh agent install failed verification.
# A tarball's hash can only be pinned from OUTSIDE that tarball,
# and only once the tarball is frozen — i.e. for a fixed commit
# (a commit never changes, so its tarball hash never changes).
# The pin therefore lives in two places, neither inside the
# tarball being verified:
#   1. README.md — the merger one-liner downloads
#      archive/<COMMIT>.tar.gz and checks its SHA-256 before
#      extracting; the commit + hash are filled in at release time
#      (see "发布新版本" in README.md).
#   2. /etc/sub-merge/release.json on the merger host — written by
#      this script at install time from SUB_MERGE_RELEASE_COMMIT /
#      SUB_MERGE_RELEASE_SHA256 (passed by the README one-liner) or
#      from --release-commit / --release-sha256, or later with
#      `bash install.sh --set-release <commit> <sha256>`.
# The agent one-liner printed at the end reads the pin from
# release.json and installs that exact commit, verified. If no pin
# is recorded (e.g. installed from a manually uploaded folder),
# the one-liner falls back to the unverified main tarball with a
# warning — the old behaviour, never silent.
# A release pin is a 40-hex git commit + a 64-hex SHA-256.
# Anything else (a placeholder, a short hash, garbage) is refused,
# never written — a bad pin would make every later agent install
# fail verification.
_valid_hex() { # $1=value $2=length
  local v="$1" len="$2"
  [ "${#v}" = "$len" ] || return 1
  case "$v" in *[!0-9a-f]*) return 1 ;; esac
  return 0
}
# Write the release pin to $CONF_DIR/release.json (0600). The pin is
# host state, never part of any tarball — that is the whole point.
write_release_pin() { # $1=commit $2=sha256
  if ! _valid_hex "$1" 40 || ! _valid_hex "$2" 64; then
    echo "ERROR: 发布 pin 无效：commit 要 40 位十六进制，SHA-256 要 64 位十六进制（占位符 <COMMIT> / <SHA256> 不算）。"
    return 1
  fi
  mkdir -p "$CONF_DIR"
  python3 - "$CONF_DIR/release.json" "$1" "$2" <<'PYEOF'
import json, os, sys
path, commit, sha = sys.argv[1], sys.argv[2], sys.argv[3]
with open(path, "w") as f:
    json.dump({"commit": commit, "sha256": sha}, f, indent=2)
os.chmod(path, 0o600)
PYEOF
  echo "已记录发布 pin：commit ${1:0:12}… sha256 ${2:0:12}…（$CONF_DIR/release.json）"
}
# Read the recorded pin into RELEASE_COMMIT / RELEASE_SHA256 (empty
# when there is none, or when it is malformed — malformed is treated
# as absent, with a warning, so a bad file can never block installs).
read_release_pin() {
  RELEASE_COMMIT=""; RELEASE_SHA256=""
  [ -f "$CONF_DIR/release.json" ] || return 0
  RELEASE_COMMIT="$(python3 -c "import json; print(json.load(open('$CONF_DIR/release.json')).get('commit',''))" 2>/dev/null)" || RELEASE_COMMIT=""
  RELEASE_SHA256="$(python3 -c "import json; print(json.load(open('$CONF_DIR/release.json')).get('sha256',''))" 2>/dev/null)" || RELEASE_SHA256=""
  if [ -n "$RELEASE_COMMIT" ] || [ -n "$RELEASE_SHA256" ]; then
    if ! _valid_hex "$RELEASE_COMMIT" 40 || ! _valid_hex "$RELEASE_SHA256" 64; then
      echo "WARNING: $CONF_DIR/release.json 里的 pin 格式不对，已忽略（删掉它或用 bash install.sh --set-release <commit> <sha256> 重写）。"
      RELEASE_COMMIT=""; RELEASE_SHA256=""
    fi
  fi
}
DO_NGINX=0
DO_REGISTER_SELF=0
DO_UNINSTALL=0
DO_UNINSTALL_ALL=0
DO_SET_RELEASE=0
RELEASE_COMMIT_ARG=""
RELEASE_SHA256_ARG=""
SET_COMMIT=""
SET_SHA=""
SELF_NAME=""
while [ $# -gt 0 ]; do
  case "$1" in
    --nginx) DO_NGINX=1; shift ;;
    --register-self) DO_REGISTER_SELF=1; shift ;;
    --name) SELF_NAME="${2:-}"; shift 2 ;;
    --release-commit) RELEASE_COMMIT_ARG="${2:-}"; shift 2 ;;
    --release-sha256) RELEASE_SHA256_ARG="${2:-}"; shift 2 ;;
    --set-release) DO_SET_RELEASE=1; SET_COMMIT="${2:-}"; SET_SHA="${3:-}"; shift 3 ;;
    --uninstall) DO_UNINSTALL=1; shift ;;
    --uninstall-all) DO_UNINSTALL_ALL=1; shift ;;
    *) echo "unknown arg: $1"; exit 1 ;;
  esac
done

# --uninstall: remove the merger from this host (shared uninstall.sh,
# the same one menu option 4 runs). The flag itself is the
# confirmation — no prompt. The agent is NOT touched.
if [ "$DO_UNINSTALL" = "1" ]; then
  exec bash "$DIR/uninstall.sh"
fi

# --uninstall-all: remove the agent first, then the merger (same
# order as menu option 5, same shared scripts — nothing is
# duplicated here). The agent uninstall unregisters this host from
# the merger, which only works while the merger is still running,
# so it must go first. The flag itself is the confirmation.
if [ "$DO_UNINSTALL_ALL" = "1" ]; then
  if [ -f "$DIR/agent/uninstall-agent.sh" ]; then
    bash "$DIR/agent/uninstall-agent.sh" || echo "agent 卸载时有点问题，继续卸载合并服务。"
  else
    echo "没找到 agent/uninstall-agent.sh，跳过 agent 卸载。"
  fi
  UNINSTALL_ALL=1 exec bash "$DIR/uninstall.sh"
fi

# --set-release: record the release pin without reinstalling (for a
# merger installed from a manually uploaded folder: push the release,
# hash its tarball, then run this). Validates before writing.
if [ "$DO_SET_RELEASE" = "1" ]; then
  if write_release_pin "$SET_COMMIT" "$SET_SHA"; then
    echo "下次跑 install.sh 打印的 agent 一键命令就会校验这个版本。"
    exit 0
  fi
  exit 1
fi

echo "== sub-merge v3.9 install =="
# Config: v3 needs no hand-filled source URLs. If there is no config yet,
# start from the example (tokens are CHANGE-ME there); sub_merge.py
# auto-generates both tokens on first start and saves them back.
if [ ! -f "$DIR/config.json" ]; then
  cp "$DIR/config.example.json" "$DIR/config.json"
  echo "Created $DIR/config.json from the example (tokens will be auto-generated)."
fi
python3 -c "import json; c=json.load(open('$DIR/config.json')); print('manual sources in config:', len(c.get('sources') or []), '(0 is normal in v3 — servers register themselves)')"

mkdir -p "$INSTALL_DIR" "$CONF_DIR"
# v3.9: record the release pin this install came from (the README
# one-liner passes it in the environment; --release-commit /
# --release-sha256 do the same). A newer re-install overwrites the
# pin with its own release. Without a pin the agent one-liner at
# the end stays unverified (with a warning) — see below.
if [ -n "${SUB_MERGE_RELEASE_COMMIT:-}${RELEASE_COMMIT_ARG:-}" ] || [ -n "${SUB_MERGE_RELEASE_SHA256:-}${RELEASE_SHA256_ARG:-}" ]; then
  write_release_pin "${RELEASE_COMMIT_ARG:-${SUB_MERGE_RELEASE_COMMIT:-}}" "${RELEASE_SHA256_ARG:-${SUB_MERGE_RELEASE_SHA256:-}}" || echo "WARNING: 发布 pin 没记下来，agent 一键命令将不校验（见上面的报错）。"
fi
cp "$DIR/sub_merge.py" "$INSTALL_DIR/sub_merge.py"
chmod +x "$INSTALL_DIR/sub_merge.py"
cp "$DIR/nginx-apply.sh" "$INSTALL_DIR/nginx-apply.sh"
chmod +x "$INSTALL_DIR/nginx-apply.sh"
cp "$DIR/menu.sh" "$INSTALL_DIR/menu.sh"
chmod +x "$INSTALL_DIR/menu.sh"
# v3.4: the shared merger-URL derivation (install.sh + menu.sh) and
# the shared uninstaller (menu option 4 + install.sh --uninstall).
cp "$DIR/merger-url.sh" "$INSTALL_DIR/merger-url.sh"
chmod +x "$INSTALL_DIR/merger-url.sh"
cp "$DIR/uninstall.sh" "$INSTALL_DIR/uninstall.sh"
chmod +x "$INSTALL_DIR/uninstall.sh"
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
# The restart is deferred until after the TCP-fallback decision
# below: a re-install must actually reload the NEW sub_merge.py
# (enable --now on an already-running service is a no-op and the old
# code keeps serving), and the fallback may rewrite the config's
# listen mode, which also needs a restart to take effect — one
# restart covers both.
# NOTE: TOKEN/REGISTER_TOKEN are read AFTER the restart below, not
# here. On a fresh install the config holds CHANGE-ME placeholders
# and sub_merge.py generates the real tokens on first start
# (load_config) and saves them back — reading them before the
# restart prints the placeholders, applies nginx locations for the
# wrong tokens, and makes self-register fail with 403.
# Where does this server's own subscription live? (for the printed URLs)
# install.env stores values quoted, e.g. WIZ_ARGO_DOMAIN='sub.example.com' —
# strip the surrounding quotes or the printed URLs (and self-register)
# end up as https://'sub.example.com'/... which no browser/client accepts.
_env_val() {
  local v
  v="$(grep -E "^$1=" "$INSTALL_ENV" 2>/dev/null | tail -n 1 | cut -d= -f2-)"
  v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; v="${v#\'}"
  printf '%s' "$v"
}
TUNNEL_DOMAIN="$(_env_val WIZ_ARGO_DOMAIN)"
NGINX_PORT="$(_env_val WIZ_NGINX_PORT)"
[ -n "$NGINX_PORT" ] || NGINX_PORT="8080"
LISTEN_MODE="$(python3 -c "import json; c=json.load(open('$CONF_DIR/config.json')); print((c.get('listen') or 'unix:/run/sub-merge/sub-merge.sock'))" 2>/dev/null)"

# v3.4 automatic TCP fallback: with no tunnel domain, the merger is
# served by nginx on WIZ_NGINX_PORT — but only if nginx can actually
# serve it. Usable = the sing-box nginx server block exists AND the
# nginx port is listening AND owned by nginx (ss -tlnp; if ss is
# absent, a python connect test — conf exists + port listening =
# assume nginx, best effort). If nginx is NOT usable, the merger
# switches to direct TCP on a verified-free port (from 18080) so the
# printed URL can actually connect, instead of a dead http://<IP>
# that assumes nginx on a port nothing is listening on.
nginx_usable() {
  [ -f "$INSTALL_NGINX_CONF" ] || return 1
  if command -v ss >/dev/null 2>&1; then
    ss -tlnp 2>/dev/null | grep -E ":${NGINX_PORT}[[:space:]]" | grep -q "nginx" || return 1
    return 0
  fi
  python3 -c "import socket; s=socket.socket(); s.settimeout(2); s.connect(('127.0.0.1', $NGINX_PORT)); s.close()" 2>/dev/null || return 1
  return 0
}

# Pick a free TCP port starting from 18080 (verified free with ss,
# or a python bind test when ss is absent).
pick_free_port() {
  local port=18080
  while [ "$port" -le 18999 ]; do
    if command -v ss >/dev/null 2>&1; then
      if ! ss -tln 2>/dev/null | grep -qE ":${port}[[:space:]]"; then
        echo "$port"; return 0
      fi
    else
      if python3 -c "import socket; s=socket.socket(); s.bind(('0.0.0.0', $port)); s.close()" 2>/dev/null; then
        echo "$port"; return 0
      fi
    fi
    port=$((port + 1))
  done
  return 1
}

TCP_FALLBACK=0
TCP_FALLBACK_REASON=""
case "$LISTEN_MODE" in
  tcp:*) ;; # already TCP: the merger does not need nginx at all
  *)
    if [ -z "$TUNNEL_DOMAIN" ] && ! nginx_usable; then
      if [ ! -f "$INSTALL_NGINX_CONF" ]; then
        TCP_FALLBACK_REASON="没有 nginx 配置 $INSTALL_NGINX_CONF"
      else
        TCP_FALLBACK_REASON="nginx 端口 $NGINX_PORT 不可用（被其他程序占用，或没在监听）"
      fi
      TCP_PORT="$(pick_free_port)" || { echo "ERROR: 找不到空闲 TCP 端口（18080-18999 都被占了）。"; exit 1; }
      # Write the TCP listen into the config, preserving every other
      # key (tokens, sources, registry_file, ...).
      python3 -c "import json; p='$CONF_DIR/config.json'; c=json.load(open(p)); c['listen']='tcp:0.0.0.0:$TCP_PORT'; json.dump(c, open(p,'w'), indent=2)"
      TCP_FALLBACK=1
    fi
    ;;
esac

# Effective listen mode after the fallback decision above.
if [ "$TCP_FALLBACK" = "1" ]; then IS_TCP=1; else case "$LISTEN_MODE" in tcp:*) IS_TCP=1 ;; *) IS_TCP=0 ;; esac; fi

# restart (not just enable --now): a re-install must actually reload the
# NEW sub_merge.py — enable --now on an already-running service is a
# no-op and the old code keeps serving, so /status stays English/old.
systemctl restart sub-merge.service
sleep 1
systemctl status sub-merge.service --no-pager -l | head -n 20

# BUGFIX (v3.6, 2026-12-05): read the tokens AFTER the restart.
# On a fresh install the config holds CHANGE-ME placeholders and
# sub_merge.py generates the real tokens on first start (load_config)
# and saves them back. Reading them before the restart (as v3.5 did)
# printed the placeholders, applied nginx locations for the wrong
# tokens, and made self-register fail with 403 (the merger only
# accepts the real register token) — total stayed 0. Wait briefly
# for the service to generate them, then verify they are real.
TOKEN=""; REGISTER_TOKEN=""
for _try in 1 2 3 4 5; do
  TOKEN="$(python3 -c "import json; print(json.load(open('$CONF_DIR/config.json'))['token'])" 2>/dev/null)"
  REGISTER_TOKEN="$(python3 -c "import json; print(json.load(open('$CONF_DIR/config.json'))['register_token'])" 2>/dev/null)"
  case "$TOKEN" in *CHANGE-ME*|"") sleep 1; continue ;; esac
  case "$REGISTER_TOKEN" in *CHANGE-ME*|"") sleep 1; continue ;; esac
  break
done
case "$TOKEN" in
  *CHANGE-ME*|"")
    echo "ERROR: 合并服务没有生成订阅密码（配置里还是 CHANGE-ME），检查：systemctl status sub-merge"
    exit 1
    ;;
esac
case "$REGISTER_TOKEN" in
  *CHANGE-ME*|"")
    echo "ERROR: 合并服务没有生成注册密钥（配置里还是 CHANGE-ME），检查：systemctl status sub-merge"
    exit 1
    ;;
esac

# The merged link's host: shared derivation (merger-url.sh, v3.4).
# TCP listen -> http://<IP>:<port>; tunnel domain -> https://<domain>;
# else http://<IP>:<nginx-port> (default 8080, omitted only for 80).
MERGER_HOST="$(MERGER_URL_CONF="$CONF_DIR/config.json" MERGER_URL_INSTALL_ENV="$INSTALL_ENV" bash "$INSTALL_DIR/merger-url.sh" 2>/dev/null)" || MERGER_HOST=""
if [ -z "$MERGER_HOST" ]; then
  echo "ERROR: 算不出合并服务的访问地址（没有隧道域名，也没有服务器 IP）。"
  exit 1
fi
if [ "$TCP_FALLBACK" = "1" ]; then
  echo ""
  echo -e "\033[1;33m注意：$TCP_FALLBACK_REASON，合并服务已自动改成直连 TCP 模式，监听 0.0.0.0:$TCP_PORT，不走 nginx。\033[0m"
  # v3.8: say plainly that this mode is plaintext. The bind stays
  # 0.0.0.0 on purpose — binding localhost instead would make the
  # printed direct URL unreachable and break the fallback's whole
  # point (it exists exactly so the link works with no tunnel and
  # no usable nginx). The fix for plaintext is a tunnel or nginx,
  # not a different bind address.
  echo -e "\033[1;31m警告：当前是明文 HTTP 模式（没有隧道、nginx 也不可用），总链接和节点凭证在网络上是明文传输的，任何经过的网络设备都能看到。尽快给这台服务器配上固定隧道或可用的 nginx。\033[0m"
  echo -e "\033[1;33m总链接：$MERGER_HOST/$TOKEN/sub\033[0m"
fi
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
if [ "$IS_TCP" = "1" ]; then
  # TCP mode: no Unix socket exists, so check the merger over its
  # own TCP URL instead. If this fails, the merger may have ended
  # up on a different port than MERGER_HOST (its own auto-pick is
  # the safety net) — the startup log names the port it took.
  echo "Local check (via direct TCP $MERGER_HOST):"
  if _status_json="$(curl -fsS --max-time 10 "$MERGER_HOST/$TOKEN/status" 2>/dev/null)"; then
    printf '%s' "$_status_json" | python3 "$DIR/sub_merge.py" --format-status \
      || echo "TCP check failed — see systemctl status sub-merge above"
  else
    echo "TCP check failed — the merger may be on a different port than $MERGER_HOST. Check: systemctl status sub-merge"
  fi
else
  echo "Local check (via Unix socket):"
  if _status_json="$(curl -fsS --unix-socket /run/sub-merge/sub-merge.sock "http://localhost/${TOKEN}/status" 2>/dev/null)"; then
    printf '%s' "$_status_json" | python3 "$DIR/sub_merge.py" --format-status \
      || echo "socket check failed — see systemctl status sub-merge above"
  else
    echo "socket check failed — see systemctl status sub-merge above"
  fi
fi

if [ "$DO_NGINX" = "1" ]; then
  if [ "$IS_TCP" = "1" ]; then
    # TCP mode: the merger is served directly on its own port, not
    # through nginx — inserting the socket locations would only
    # create dead (502) paths, so skip them. The local TCP check
    # above already verified the merger answers on $MERGER_HOST.
    echo ""
    echo "== nginx proxy: skipped (merger is on direct TCP, not nginx) =="
    echo "Merged subscription (direct TCP): $MERGER_HOST/${TOKEN}/sub#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85"
    echo "Test it: curl -fsS $MERGER_HOST/${TOKEN}/status"
  else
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
# v3.9: the agent one-liner installs the pinned release — a fixed
# commit's tarball, SHA-256 checked before anything is extracted,
# so a tampered download cannot run as root. The pin comes from
# /etc/sub-merge/release.json (recorded at merger install time;
# host state, never inside the tarball it verifies — that is what
# was broken in v3.8). No pin recorded -> the old unverified main
# tarball with a warning, never silent.
read_release_pin
_pin_note=""
if [ -n "$RELEASE_COMMIT" ] && [ -n "$RELEASE_SHA256" ]; then
  _one_liner="rm -rf /tmp/sub-merge-release /tmp/sub-merge-release.tar.gz && curl -fsSL https://github.com/caoj8898-tech/sub-merge/archive/${RELEASE_COMMIT}.tar.gz -o /tmp/sub-merge-release.tar.gz && echo '${RELEASE_SHA256}  /tmp/sub-merge-release.tar.gz' | sha256sum -c - && mkdir -p /tmp/sub-merge-release && tar xz -C /tmp/sub-merge-release --strip-components=1 -f /tmp/sub-merge-release.tar.gz && cd /tmp/sub-merge-release && bash agent/install-agent.sh --merger-url $MERGER_HOST --register-token $REGISTER_TOKEN --name CC"
  _pin_note="（这行装的是固定版本 ${RELEASE_COMMIT:0:12}…，已校验 SHA-256。）"
else
  echo -e "\033[1;31m注意：这台合并服务没有记录发布 pin（$CONF_DIR/release.json 不存在），下面这行装的是未经校验的 main 包。发布新版本后，用 bash install.sh --set-release <commit> <sha256> 记下 pin，再重装一次合并服务。\033[0m"
  _one_liner="rm -rf /tmp/sub-merge-main /tmp/sub-merge-main.tar.gz && curl -fsSL https://github.com/caoj8898-tech/sub-merge/archive/refs/heads/main.tar.gz -o /tmp/sub-merge-main.tar.gz && mkdir -p /tmp/sub-merge-main && tar xz -C /tmp/sub-merge-main --strip-components=1 -f /tmp/sub-merge-main.tar.gz && cd /tmp/sub-merge-main && bash agent/install-agent.sh --merger-url $MERGER_HOST --register-token $REGISTER_TOKEN --name CC"
fi
echo -e "\033[1;33m$_one_liner\033[0m"
[ -n "$_pin_note" ] && echo -e "\033[1;32m$_pin_note\033[0m"
echo -e "\033[1;32m（这行是给 CC 的；Oracle 把末尾 --name CC 改成 --name Oracle 就行，密码不用动。）\033[0m"
echo -e "\033[1;32m各服务器每 5 分钟上报一次；隧道域名换了也不用改这里。\033[0m"
echo -e "\033[1;32m查看已注册的服务器：curl -fsS $MERGER_HOST/${TOKEN}/status\033[0m"
echo -e "\033[1;32m管理菜单：在合并服务这台机器上敲 sub 就能换全部凭证、一键换全部服务器凭证、看合并状态、卸载合并服务、卸载全部。\033[0m"
