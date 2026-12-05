#!/bin/bash
# sub-merge agent installer v3.0 — run ON each sing-box server that should
# appear in the merged subscription (including the merger host itself).
# After this, the server reports its own subscription URL to the merger
# every 5 minutes; tunnel-domain / UUID changes need no manual edit.
#
# Usage:
#   bash install-agent.sh --merger-url https://dd.corg.cc.cd \
#                         --register-token <secret-from-merger-install>
#   Optional: --name CC --prefix CC
#   Or run with no args and answer the two prompts.
# Existing /etc/sub-merge-agent.conf is kept (re-run to change it: pass
# the args again, they overwrite the two values, NAME/PREFIX only if given).
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
MERGER_URL=""
REGISTER_TOKEN=""
NAME=""
PREFIX=""
while [ $# -gt 0 ]; do
  case "$1" in
    --merger-url) MERGER_URL="$2"; shift 2 ;;
    --register-token) REGISTER_TOKEN="$2"; shift 2 ;;
    --name) NAME="$2"; shift 2 ;;
    --prefix) PREFIX="$2"; shift 2 ;;
    *) echo "unknown arg: $1"; exit 1 ;;
  esac
done
[ -n "$MERGER_URL" ] || { printf 'Merger URL (e.g. https://dd.corg.cc.cd): '; read -r MERGER_URL; }
[ -n "$REGISTER_TOKEN" ] || { printf 'Register token (from the merger install output): '; read -r REGISTER_TOKEN; }
[ -n "$MERGER_URL" ] && [ -n "$REGISTER_TOKEN" ] || { echo "merger URL and register token are both required"; exit 1; }
MERGER_URL="${MERGER_URL%/}"

echo "== sub-merge agent v3.0 install =="
[ -f /etc/sing-box/install.env ] || { echo "ERROR: no sing-box install found (/etc/sing-box/install.env) — this agent only runs on a sing-box server."; exit 1; }
mkdir -p /opt/sub-merge-agent
cp "$DIR/register.sh" /opt/sub-merge-agent/register.sh
chmod +x /opt/sub-merge-agent/register.sh
# Keep an existing NAME/PREFIX when re-running without them.
# (CLI values win over the saved ones.)
# BUGFIX (2026-12-05): sourcing the old conf below used to overwrite
# MERGER_URL and REGISTER_TOKEN too, so a re-run with corrected
# --merger-url / --register-token silently kept the OLD (possibly
# broken) values — on DD this kept a bad merger URL and every register
# failed with curl (3) "Bad hostname" no matter how often the install
# was re-run with the right args. CLI / prompt values must win for
# ALL four values; the old conf only supplies NAME/PREFIX defaults.
_cli_merger_url="$MERGER_URL"; _cli_register_token="$REGISTER_TOKEN"
_cli_name="$NAME"; _cli_prefix="$PREFIX"
if [ -f /etc/sub-merge-agent.conf ]; then
  # shellcheck disable=SC1091
  . /etc/sub-merge-agent.conf
fi
MERGER_URL="${_cli_merger_url:-$MERGER_URL}"
REGISTER_TOKEN="${_cli_register_token:-$REGISTER_TOKEN}"
NAME="${_cli_name:-$NAME}"; PREFIX="${_cli_prefix:-$PREFIX}"
cat > /etc/sub-merge-agent.conf <<EOF
# sub-merge agent config — created by install-agent.sh. The register token
# is a secret: it lets this server add itself to the merged subscription.
MERGER_URL="$MERGER_URL"
REGISTER_TOKEN="$REGISTER_TOKEN"
NAME="$NAME"
PREFIX="$PREFIX"
EOF
chmod 600 /etc/sub-merge-agent.conf
echo "agent 配置已保存：merger=$MERGER_URL name=${NAME:-（自动）}"
cp "$DIR/sub-merge-agent.service" /etc/systemd/system/sub-merge-agent.service
cp "$DIR/sub-merge-agent.timer" /etc/systemd/system/sub-merge-agent.timer
systemctl daemon-reload
systemctl enable --now sub-merge-agent.timer
# Rebuild this server's subscription files + nginx config with the
# installed sing-box script's own functions (export_list /
# write_nginx_conf / start_nginx_safe). Sourcing the installer whole
# would open its interactive menu, so copy it first and strip its
# final `main "$@"` line. This is what menu 6 开启订阅 does, plus a
# fresh export_list — it repairs a stale nginx config (e.g. written
# for an old UUID, so the current /<UUID>/sub/v2rayn answers only
# "sing-box subscription server" and the merger verifies an empty
# subscription). Idempotent: safe to run on every agent install.
refresh_singbox_sub() {
  local installer="/etc/sing-box/installer.sh" copy="/tmp/sub-merge-sb-copy.sh"
  [ -f "$installer" ] || {
    echo "ERROR: 找不到 sing-box 安装脚本 $installer，无法同步订阅配置。"; return 1; }
  cp "$installer" "$copy" || { echo "ERROR: 复制安装脚本失败。"; return 1; }
  sed -i '/^main "\$@"$/d' "$copy"
  bash -c 'source "$1"; set +e; load_install_env || exit 1; export_list >/dev/null 2>&1; write_nginx_conf || exit 1; start_nginx_safe || exit 1' _ "$copy"
  local rc=$?
  rm -f "$copy"
  if [ $rc -ne 0 ]; then return $rc; fi
  # CRITICAL: write_nginx_conf just rewrote the whole sing-box nginx
  # config, which silently wipes the merger's locations out of it
  # (they live inside that same server block). If this host IS the
  # merger, put them straight back with the shared helper, or
  # /<TOKEN>/sub, /status, /qr and /<REGISTER_TOKEN>/register all
  # fall through to sing-box's `location /` and answer
  # "sing-box subscription server" (HTTP 200!) instead of the merger.
  # On a non-merger host there is no /etc/sub-merge/config.json and
  # nothing to restore.
  if [ -f /etc/sub-merge/config.json ] && [ -x /opt/sub-merge/nginx-apply.sh ]; then
    _tok="$(python3 -c 'import json; print(json.load(open("/etc/sub-merge/config.json")).get("token",""))' 2>/dev/null)"
    _reg="$(python3 -c 'import json; print(json.load(open("/etc/sub-merge/config.json")).get("register_token",""))' 2>/dev/null)"
    if [ -n "$_tok" ] && [ -n "$_reg" ] && [ "$_tok" != "CHANGE-ME" ]; then
      echo "本机也是合并服务，正在恢复合并服务的 nginx 转发…"
      bash /opt/sub-merge/nginx-apply.sh "$_tok" "$_reg" || \
        echo "WARNING: 恢复合并服务 nginx 转发失败，/status 可能打不开。"
    fi
  fi
  return 0
}

# Auto-enable this server's subscription (v3.0, 2026-12-05): the agent
# cannot report a subscription that does not exist, and making the user
# go into `cj` menu 6 first is an extra step they should not need.
enable_subscription() {
  if grep -q '^WIZ_SUBSCRIBE=' /etc/sing-box/install.env 2>/dev/null; then
    sed -i -E "s/^WIZ_SUBSCRIBE=.*/WIZ_SUBSCRIBE='yes'/" /etc/sing-box/install.env
  else
    printf "WIZ_SUBSCRIBE='yes'\n" >> /etc/sing-box/install.env
  fi
  grep -q "^WIZ_SUBSCRIBE='yes'" /etc/sing-box/install.env || {
    echo "ERROR: 写 /etc/sing-box/install.env 失败。"; return 1; }
  refresh_singbox_sub
}

echo ""
echo "Local subscription URL this server will report:"
_sub="$(grep -E '^WIZ_SUBSCRIBE=' /etc/sing-box/install.env 2>/dev/null | tail -n 1 | cut -d= -f2-)"; _sub="${_sub%\"}"; _sub="${_sub#\"}"; _sub="${_sub%\'}"; _sub="${_sub#\'}"
if [ "$_sub" = "no" ]; then
  echo "这台服务器的订阅是关着的（WIZ_SUBSCRIBE=no），正在自动开启…"
  if ! enable_subscription; then
    echo "自动开启订阅失败。手动开一次再重装 agent：在这台服务器上运行 'cj'，"
    echo "菜单 6 修改配置，选 开启订阅，然后重新跑这条 agent 安装命令。"
    exit 1
  fi
  echo "订阅已开启，继续安装 agent…"
else
  # Subscription is on, but the nginx config / subscription files may
  # be stale (old UUID, old tunnel port): rebuild them from the
  # current install.env before registering, so the merger's
  # verification fetch actually finds nodes.
  echo "正在同步本机订阅文件和 nginx 配置…"
  refresh_singbox_sub || echo "WARNING: 同步订阅配置失败，继续尝试注册（注册失败的话会显示原因）。"
fi
SB_INSTALL_ENV=/etc/sing-box/install.env bash /opt/sub-merge-agent/register.sh build-url
echo ""
echo "Registering now..."
if bash /opt/sub-merge-agent/register.sh; then
  echo "Registered. It will re-report every 5 minutes (sub-merge-agent.timer)."
  echo "Check on the merger: curl -fsS https://<merger-host>/<TOKEN>/status"
else
  echo "First register failed — check the merger URL / register token, then run:"
  echo "  bash /opt/sub-merge-agent/register.sh"
  exit 1
fi
