#!/bin/bash
# sub-merge agent installer v3.6 — run ON each sing-box server that should
# appear in the merged subscription (including the merger host itself).
# After this, the server reports its own subscription URL to the merger
# every 5 minutes; tunnel-domain / UUID changes need no manual edit.
#
# Usage:
#   bash install-agent.sh --merger-url https://<你的合并服务域名> \
#                         --register-token <secret-from-merger-install>
#   Optional: --name CC --prefix CC
#   --include "1,3" (or "all"): pick which local nodes enter the merge
#     without prompting; without it, the install lists the local nodes
#     and asks (Enter = all nodes, re-run shows the current pick).
#   Or run with no args and answer the two prompts.
#   bash install-agent.sh --uninstall
#     (removes the agent from this host: timer/service, /opt/sub-merge-agent,
#      /etc/sub-merge-agent.conf + .include; best-effort unregisters from
#      the merger first. The merger is NOT touched. The flag itself is
#      the confirmation — no prompt.)
# Existing /etc/sub-merge-agent.conf is kept (re-run to change it: pass
# the args again, they overwrite the two values, NAME/PREFIX only if given).
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
SUB_MERGE_PY="$DIR/../sub_merge.py"
INCLUDE_FILE="${AGENT_INCLUDE_FILE:-/etc/sub-merge-agent.include}"
MERGER_URL=""
REGISTER_TOKEN=""
NAME=""
PREFIX=""
INCLUDE_ARG=""
DO_UNINSTALL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --merger-url) MERGER_URL="$2"; shift 2 ;;
    --register-token) REGISTER_TOKEN="$2"; shift 2 ;;
    --name) NAME="$2"; shift 2 ;;
    --prefix) PREFIX="$2"; shift 2 ;;
    --include) INCLUDE_ARG="$2"; shift 2 ;;
    --uninstall) DO_UNINSTALL=1; shift ;;
    *) echo "unknown arg: $1"; exit 1 ;;
  esac
done
# --uninstall: remove the agent from this host (shared
# uninstall-agent.sh). The flag itself is the confirmation — no
# prompt. The merger is NOT touched. Handled before the
# merger-URL / register-token prompts: uninstall needs neither.
if [ "$DO_UNINSTALL" = "1" ]; then
  exec bash "$DIR/uninstall-agent.sh"
fi
[ -n "$MERGER_URL" ] || { printf 'Merger URL (e.g. https://sub.example.com): '; read -r MERGER_URL; }
[ -n "$REGISTER_TOKEN" ] || { printf 'Register token (from the merger install output): '; read -r REGISTER_TOKEN; }
[ -n "$MERGER_URL" ] && [ -n "$REGISTER_TOKEN" ] || { echo "merger URL and register token are both required"; exit 1; }
MERGER_URL="${MERGER_URL%/}"

echo "== sub-merge agent v3.6 install =="
[ -f /etc/sing-box/install.env ] || { echo "ERROR: no sing-box install found (/etc/sing-box/install.env) — this agent only runs on a sing-box server."; exit 1; }
mkdir -p /opt/sub-merge-agent
cp "$DIR/register.sh" /opt/sub-merge-agent/register.sh
chmod +x /opt/sub-merge-agent/register.sh
# v3.4 one-click rotate all: the local rotation script, run by
# register.sh when the merger answers {"rotate": true}. Idempotent
# on re-run (same copy + chmod as register.sh).
cp "$DIR/rotate.sh" /opt/sub-merge-agent/rotate.sh
chmod +x /opt/sub-merge-agent/rotate.sh
# v3.5 agent uninstall: the uninstall script, run by
# install-agent.sh --uninstall, menu option 5 (uninstall all) and
# install.sh --uninstall-all. Idempotent on re-run.
cp "$DIR/uninstall-agent.sh" /opt/sub-merge-agent/uninstall-agent.sh
chmod +x /opt/sub-merge-agent/uninstall-agent.sh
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

# --- per-server node selection (v3.1) ---
# Lists this server's subscription nodes (numbered) and lets the user
# pick which ones enter the merged subscription. The pick is saved to
# $INCLUDE_FILE (one node name per line; an EMPTY file = all nodes)
# and register.sh sends it with every report, so the merger filters
# by name. A node added later is NOT in the list and stays out until
# the user re-picks (confirmed 2026-12-05). Re-running the install
# shows the current pick; Enter keeps it. Non-interactive runs
# (stdin not a terminal, no --include) keep the existing pick.
# The pick is best-effort: any failure here leaves the merge at
# "all nodes" and never blocks the install.
_env() {
  local v
  v="$(grep -E "^$1=" /etc/sing-box/install.env 2>/dev/null | tail -n 1 | cut -d= -f2-)"
  v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; v="${v#\'}"
  printf '%s' "$v"
}

list_local_nodes() {
  # Prints "N) name" lines for the LOCAL subscription (127.0.0.1, so
  # it works even while the tunnel is down), or exits 1.
  local uuid port url out
  uuid="$(_env WIZ_UUID)"; port="$(_env WIZ_NGINX_PORT)"
  [ -n "$uuid" ] && [ -n "$port" ] || return 1
  out="$(mktemp)"
  url="http://127.0.0.1:${port}/${uuid}/sub/v2rayn"
  if python3 "$SUB_MERGE_PY" --list-nodes "$url" > "$out" 2>/dev/null && [ -s "$out" ]; then
    cat "$out"; rm -f "$out"; return 0
  fi
  url="http://127.0.0.1:${port}/${uuid}/sub"
  if python3 "$SUB_MERGE_PY" --list-nodes "$url" > "$out" 2>/dev/null && [ -s "$out" ]; then
    cat "$out"; rm -f "$out"; return 0
  fi
  rm -f "$out"
  return 1
}

# $1 = input ("1,3", "1-3,5", "all", ""), $2 = names file, $3 = count.
# Writes the picked names to $INCLUDE_FILE (empty file = all nodes).
# Returns 0 ok, 1 invalid input, 2 empty input (caller: keep / all).
apply_selection() {
  local input="$1" names_file="$2" count="$3" token n a b nums sel_count
  input="$(printf '%s' "$input" | tr -d '[:space:]')"
  if [ -z "$input" ]; then
    return 2
  fi
  if [ "$input" = "all" ] || [ "$input" = "全部" ]; then
    : > "$INCLUDE_FILE"
    echo "已选全部节点（共 $count 个）。"
    return 0
  fi
  nums=""
  for token in $(printf '%s' "$input" | tr ',' ' '); do
    case "$token" in
      *-*)
        a="${token%-*}"; b="${token#*-}"
        [ -n "$a" ] && [ -n "$b" ] || return 1
        case "$a$b" in *[!0-9]*) return 1;; esac
        [ "$a" -ge 1 ] && [ "$b" -le "$count" ] && [ "$a" -le "$b" ] || return 1
        n="$a"; while [ "$n" -le "$b" ]; do nums="$nums $n"; n=$((n+1)); done
        ;;
      *)
        case "$token" in *[!0-9]*) return 1;; esac
        [ "$token" -ge 1 ] && [ "$token" -le "$count" ] || return 1
        nums="$nums $token"
        ;;
    esac
  done
  [ -n "$nums" ] || return 1
  nums="$(printf '%s\n' $nums | sort -nu | tr '\n' ' ')"
  sel_count="$(printf '%s' "$nums" | wc -w)"
  : > "$INCLUDE_FILE"
  _joined=""
  for n in $nums; do
    _name="$(sed -n "${n}s/^[0-9]*) //p" "$names_file")"
    printf '%s\n' "$_name" >> "$INCLUDE_FILE"
    _joined="${_joined:+$_joined、}$_name"
  done
  echo "已选 $sel_count 个节点：$_joined"
  return 0
}

select_nodes() {
  local names_file count cur_nums input rc tries
  if ! command -v python3 >/dev/null 2>&1 || [ ! -f "$SUB_MERGE_PY" ]; then
    echo "本机没有 python3，跳过节点选择，默认并入全部节点。"
    return 0
  fi
  names_file="$(mktemp)"
  if ! list_local_nodes > "$names_file" 2>/dev/null || [ ! -s "$names_file" ]; then
    rm -f "$names_file"
    echo "读不到本机订阅的节点列表，默认并入全部节点（想选节点的话，确认订阅正常后再重装一次 agent）。"
    return 0
  fi
  count="$(wc -l < "$names_file" | tr -d ' ')"
  echo ""
  echo "本机订阅共有 $count 个节点："
  cat "$names_file"
  # Current pick (if any) mapped back to numbers for display.
  cur_nums=""
  if [ -f "$INCLUDE_FILE" ] && [ -s "$INCLUDE_FILE" ]; then
    cur_nums="$(python3 - "$names_file" "$INCLUDE_FILE" <<'PYEOF'
import sys
names = {}
for line in open(sys.argv[1], encoding="utf-8"):
    if ") " in line:
        num, name = line.rstrip("\n").split(") ", 1)
        names[name] = num
print(",".join(names[n.rstrip("\n")] for n in open(sys.argv[2], encoding="utf-8") if n.strip() in names))
PYEOF
)"
  fi
  if [ -n "$cur_nums" ]; then
    echo "当前已选：$cur_nums（直接回车保持不变）"
  elif [ -f "$INCLUDE_FILE" ] && [ ! -s "$INCLUDE_FILE" ]; then
    echo "当前：全部节点（直接回车保持全部）"
  elif [ -f "$INCLUDE_FILE" ]; then
    echo "当前已选的节点都不在订阅里了（直接回车 = 全部节点）"
  fi
  # --include flag: non-interactive pick.
  if [ -n "${INCLUDE_ARG:-}" ]; then
    rc=0; apply_selection "$INCLUDE_ARG" "$names_file" "$count" || rc=$?
    if [ "$rc" != 0 ]; then
      echo "--include 无效：'$INCLUDE_ARG'（编号要在 1-$count 之间，用逗号分隔，可写 1-3 这样的范围），保持原选择。"
    fi
    rm -f "$names_file"
    return 0
  fi
  # Interactive prompt; non-TTY stdin keeps the existing pick.
  if [ ! -t 0 ]; then
    echo "非交互运行，保持原选择（没有原选择就是全部节点）。"
    rm -f "$names_file"
    return 0
  fi
  tries=0
  while [ "$tries" -lt 3 ]; do
    if [ -n "$cur_nums" ]; then
      printf '选择要加入合并订阅的节点（编号用逗号分隔，如 1,3 或 1-3,5；输入 all = 全部；直接回车 = 保持当前选择）：'
    else
      printf '选择要加入合并订阅的节点（编号用逗号分隔，如 1,3 或 1-3,5；输入 all = 全部；直接回车 = 全部节点）：'
    fi
    read -r input || input=""
    rc=0; apply_selection "$input" "$names_file" "$count" || rc=$?
    if [ "$rc" = 0 ]; then rm -f "$names_file"; return 0; fi
    if [ "$rc" = 2 ]; then
      # Empty input: keep the current pick, or all if there is none
      # (including when the stored pick went stale).
      if [ -n "$cur_nums" ]; then echo "保持当前选择：$cur_nums。"; else : > "$INCLUDE_FILE"; echo "已选全部节点（共 $count 个）。"; fi
      rm -f "$names_file"; return 0
    fi
    tries=$((tries+1))
    echo "输入无效：编号要在 1-$count 之间，用逗号分隔（可写 1-3 这样的范围），请重新输入。"
  done
  echo "输入 3 次都不对，保持原选择。"
  rm -f "$names_file"
  return 0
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
# Per-server node selection (v3.1): list this server's nodes and let
# the user pick which ones enter the merge (Enter = all; re-run shows
# the current pick). Runs before registering so the first register
# already carries the selection.
select_nodes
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
