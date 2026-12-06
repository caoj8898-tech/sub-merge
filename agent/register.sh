#!/bin/bash
# sub-merge agent v3.1 — report this server's subscription URL to the merger.
# Runs every 5 minutes via systemd timer (sub-merge-agent.timer).
# It reads the LOCAL sing-box install, so a tunnel-domain change, UUID
# change or reinstall is picked up automatically — nothing is hand-typed
# here except the merger address + register secret, set once at install.
#
# Config: /etc/sub-merge-agent.conf  (created by install-agent.sh)
#   MERGER_URL="https://<你的合并服务域名>"        # merger host, no trailing /
#   REGISTER_TOKEN="..."                      # agent secret from the merger
#   NAME=""      # optional display name; empty = auto-derived on the merger
#   PREFIX=""    # optional fixed prefix; empty = auto-derived on the merger
# Node selection (v3.1): /etc/sub-merge-agent.include, one picked node
# name per line (written by install-agent.sh); empty file = all nodes.
# Env overrides (for testing): SB_INSTALL_ENV, AGENT_CONF,
# AGENT_INCLUDE_FILE.
set -u
# v3.8: the register response file can hold the server's URL (with
# its UUID) — keep everything this script creates 0600. curl -o
# preserves an existing file's mode, so the files are also chmod'ed
# after each run (see main()).
umask 077
SB_INSTALL_ENV="${SB_INSTALL_ENV:-/etc/sing-box/install.env}"
AGENT_CONF="${AGENT_CONF:-/etc/sub-merge-agent.conf}"
AGENT_INCLUDE_FILE="${AGENT_INCLUDE_FILE:-/etc/sub-merge-agent.include}"
# Rotate script (v3.4): register.sh runs it when the merger answers
# a report with {"rotate": true} (menu option 3 flagged this server).
# Same directory as register.sh; ROTATE_SH overrides it for tests.
ROTATE_SH="${ROTATE_SH:-$(cd "$(dirname "$0")" && pwd)/rotate.sh}"
# Optional env overrides (install-agent.sh writes them into the conf file,
# but a one-off run can also pass them directly):
MERGER_URL="${MERGER_URL:-}"
REGISTER_TOKEN="${REGISTER_TOKEN:-}"
NAME="${NAME:-}"
PREFIX="${PREFIX:-}"

[ -f "$AGENT_CONF" ] && . "$AGENT_CONF"
# NOTE: MERGER_URL / REGISTER_TOKEN are checked in main(), not here —
# `build-url` mode must work without a merger config (install / tests).
[ -f "$SB_INSTALL_ENV" ] || {
  echo "sub-merge-agent: no sing-box install at $SB_INSTALL_ENV" >&2
  exit 2
}

# Read one KEY=VALUE line from install.env (values are plain, no quotes
# with spaces in this file; strip surrounding quotes if present).
get_env() {
  local v
  v="$(grep -E "^$1=" "$SB_INSTALL_ENV" 2>/dev/null | tail -n 1 | cut -d= -f2-)"
  v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; v="${v#\'}"
  printf '%s' "$v"
}

build_sub_url() {
  # Prints this server's CURRENT subscription URL, or exits 1.
  # Same rule as sing-box export_list: Argo tunnel on -> the tunnel
  # domain on https; otherwise direct IP:port on http.
  local uuid argo domain server port
  uuid="$(get_env WIZ_UUID)"
  [ -n "$uuid" ] || { echo "sub-merge-agent: WIZ_UUID empty in $SB_INSTALL_ENV" >&2; return 1; }
  [ "$(get_env WIZ_SUBSCRIBE)" = "no" ] && {
    echo "sub-merge-agent: subscription is off (WIZ_SUBSCRIBE=no) — this server has no subscription to report." >&2
    echo "sub-merge-agent: fix on this server: run 'cj', menu 6 修改配置, choose 开启订阅, then re-run the agent install." >&2
    return 1; }
  argo="$(get_env WIZ_ARGO)"
  domain="$(get_env WIZ_ARGO_DOMAIN)"
  if [ -n "$domain" ] && { [ "$argo" = "try" ] || [ "$argo" = "token" ]; }; then
    # Explicit /sub/v2rayn (not bare /sub): bare /sub is also a merger
    # path on the merger host, and sing-box serves v2rayn at /sub/v2rayn.
    printf 'https://%s/%s/sub/v2rayn' "$domain" "$uuid"
    return 0
  fi
  server="$(get_env WIZ_SERVER_ADDR)"
  port="$(get_env WIZ_NGINX_PORT)"
  [ -n "$server" ] && [ -n "$port" ] || {
    echo "sub-merge-agent: WIZ_SERVER_ADDR / WIZ_NGINX_PORT missing" >&2; return 1; }
  case "$server" in
    *:* ) server="[$server]" ;;  # IPv6 literal needs brackets in a URL
  esac
  printf 'http://%s:%s/%s/sub/v2rayn' "$server" "$port" "$uuid"
}

json_escape() {
  # Minimal JSON string escaping for the small values we send.
  local s="$1"
  s="${s//\\/\\\\}"; s="${s//\"/\\\"}"
  s="${s//$'\n'/ }"; s="${s//$'\r'/ }"
  printf '%s' "$s"
}

# Does this server's OWN subscription serve node links? Checks via
# 127.0.0.1 on the local nginx port, so a broken local subscription is
# reported as a LOCAL problem instead of blaming the merger.
# $1 = path (e.g. /<uuid>/sub/v2rayn). Returns 0 = serves nodes,
# 1 = checked and empty/broken, 2 = cannot check (no nginx port).
local_sub_ok() {
  local port tmp
  port="$(get_env WIZ_NGINX_PORT)"
  [ -n "$port" ] || return 2
  tmp="$(mktemp)"
  curl -fsS --max-time 10 "http://127.0.0.1:${port}$1" -o "$tmp" 2>/dev/null || { rm -f "$tmp"; return 1; }
  if base64 -d "$tmp" 2>/dev/null | grep -q '://'; then rm -f "$tmp"; return 0; fi
  if grep -q '://' "$tmp"; then rm -f "$tmp"; return 0; fi
  rm -f "$tmp"; return 1
}

main() {
  local url hostname payload code merger_host domain sock local_merger via _uuid _rc
  [ -n "${MERGER_URL:-}" ] && [ -n "${REGISTER_TOKEN:-}" ] || {
    echo "sub-merge-agent: MERGER_URL / REGISTER_TOKEN not set in $AGENT_CONF" >&2
    exit 2
  }
  url="$(build_sub_url)" || exit 1
  # Verify the LOCAL subscription first (2026-12-05, CC): if this
  # server's own nginx serves nothing — or only sing-box's
  # "sing-box subscription server" text — for the URL, the merger's
  # verification fetch fails the same way. Say so plainly instead of
  # blaming the merger's nginx locations. If only the bare /sub works
  # (no /v2rayn format on this server), report the bare URL instead.
  _uuid="$(get_env WIZ_UUID)"
  if [ -n "$_uuid" ]; then
    local_sub_ok "/${_uuid}/sub/v2rayn"; _rc=$?
    if [ "$_rc" = "1" ]; then
      if local_sub_ok "/${_uuid}/sub"; then
        url="${url%/sub/v2rayn}/sub"
        echo "sub-merge-agent: 本机只提供裸订阅地址，改报 $url"
      else
        echo "sub-merge-agent: 本机订阅是空的（127.0.0.1 上的 /${_uuid}/sub/v2rayn 和 /sub 都没有节点）—— 合并服务校验一定失败，不要怪合并服务。" >&2
        echo "sub-merge-agent: 先修本机订阅：检查 /etc/sing-box/subscribe/list.txt 是否有节点，再重装 agent 同步 nginx 配置。" >&2
        return 1
      fi
    fi
    # _rc = 0: local subscription is fine. _rc = 2: no nginx port
    # configured, cannot check — skip the check, do not block.
  fi
  hostname="$(hostname 2>/dev/null || echo "")"
  payload="$(printf '{"url":"%s","name":"%s","prefix":"%s","hostname":"%s"}' \
    "$(json_escape "$url")" "$(json_escape "${NAME:-}")" \
    "$(json_escape "${PREFIX:-}")" "$(json_escape "$hostname")")"
  # Per-server node selection (v3.1): the include file holds one
  # picked node name per line (written by install-agent.sh).
  # File EXISTS = the selection is managed by this server: an empty
  # file means "all nodes" (clears any stored selection on the
  # merger). File ABSENT = old install / never picked: send no
  # "include" key, so the merger leaves its stored selection alone.
  include_json=""
  if [ -f "$AGENT_INCLUDE_FILE" ]; then
    include_json='"include":['
    _first=1
    while IFS= read -r _n || [ -n "$_n" ]; do
      [ -n "$_n" ] || continue
      if [ "$_first" = 1 ]; then _first=0; else include_json="$include_json,"; fi
      include_json="$include_json\"$(json_escape "$_n")\""
    done < "$AGENT_INCLUDE_FILE"
    include_json="$include_json]"
  fi
  if [ -n "$include_json" ]; then
    payload="${payload%\}},${include_json}}"
  fi
  # Same-host shortcut: if the merger lives on THIS server, talk to it
  # over its Unix socket instead of going out to Cloudflare and back
  # through the tunnel. DD proved the round-trip can fail: its agent
  # got HTTP 000 (curl could not even connect) on every attempt for
  # 45 minutes, while the same POST from outside worked fine — the
  # socket cannot fail that way, and it works even while the tunnel
  # is down. Detected by the merger URL naming this server's own
  # tunnel domain (or SUB_MERGE_SOCK set explicitly, for tests).
  merger_host="$(printf '%s' "$MERGER_URL" | sed -E 's|^https?://([^/:]+).*|\1|')"
  if [ -z "$merger_host" ]; then
    echo "sub-merge-agent: MERGER_URL 里没有域名：'$MERGER_URL' —— 检查 /etc/sub-merge-agent.conf，重装 agent 时确认 --merger-url 写对了。" >&2
    return 1
  fi
  domain="$(get_env WIZ_ARGO_DOMAIN)"
  sock="${SUB_MERGE_SOCK:-/run/sub-merge/sub-merge.sock}"
  local_merger=0
  if [ -S "$sock" ]; then
    if [ -n "${SUB_MERGE_SOCK:-}" ]; then
      local_merger=1
    elif [ -n "$merger_host" ] && [ -n "$domain" ] && [ "$merger_host" = "$domain" ]; then
      local_merger=1
    fi
  elif [ -n "$domain" ] && [ "$merger_host" = "$domain" ]; then
    # Same host, but the merger's socket is not there: the socket path
    # cannot be used, so this falls back to the public URL — say so,
    # or the next failure looks like a network problem.
    echo "sub-merge-agent: WARNING: 合并服务就在本机，但 Unix socket $sock 不存在，改走公网地址上报（隧道断了就会失败）。检查合并服务是否在跑、监听地址是不是 socket。" >&2
  fi
  # The merger verifies the URL serves nodes before accepting it;
  # a 400 here means the URL is wrong (tunnel down / subscribe off).
  # v3.8: the register token travels in the X-Register-Token header,
  # not in the URL — a token in the URL lands in the nginx access
  # log and the merger's journal on every report. The merger still
  # accepts the old /<TOKEN>/register form (old agents keep working).
  if [ "$local_merger" = "1" ]; then
    via="Unix socket"
    echo "sub-merge-agent: merger is on this server, registering via its Unix socket"
    code="$(curl -fsS -o /tmp/sub-merge-register.out -w '%{http_code}' \
      --max-time 10 --unix-socket "$sock" -X POST \
      -H 'Content-Type: application/json' \
      -H "X-Register-Token: $REGISTER_TOKEN" \
      -d "$payload" \
      "http://localhost/register" 2>/tmp/sub-merge-register.err || echo 000)"
  else
    via="public URL ($merger_host)"
    code="$(curl -fsS -o /tmp/sub-merge-register.out -w '%{http_code}' \
      --max-time 10 -X POST \
      -H 'Content-Type: application/json' \
      -H "X-Register-Token: $REGISTER_TOKEN" \
      -d "$payload" \
      "${MERGER_URL%/}/register" 2>/tmp/sub-merge-register.err || echo 000)"
  fi
  # The response file can hold the server URL (with UUID); a previous
  # run may have created it 0644 — force 0600 every time.
  chmod 600 /tmp/sub-merge-register.out /tmp/sub-merge-register.err 2>/dev/null || true
  if [ "$code" = "200" ] && grep -q '"ok": *true' /tmp/sub-merge-register.out 2>/dev/null; then
    echo "sub-merge-agent: registered $url"
    if [ -f "$AGENT_INCLUDE_FILE" ] && [ -s "$AGENT_INCLUDE_FILE" ]; then
      echo "sub-merge-agent: 只并入已选的 $(grep -c . "$AGENT_INCLUDE_FILE") 个节点（其余节点不进合并订阅）"
    fi
    # v3.8 REGISTER_TOKEN rotation (menu option 6 on the merger host):
    # the merger rotated the token and this report still used the old
    # one — the response carries the current token. Save it (same
    # file format install-agent.sh writes, still 0600) so the next
    # report authenticates with the new token. Do this BEFORE the
    # rotate check below: rotate.sh re-registers at its end, and that
    # nested run deletes the response file. If the write fails the
    # old token still works until the grace window ends, and the
    # next report hands the new token over again.
    _new_token="$(python3 -c "import json,sys; print(json.load(open('/tmp/sub-merge-register.out')).get('register_token') or '')" 2>/dev/null)"
    if [ -n "$_new_token" ] && [ "$_new_token" != "$REGISTER_TOKEN" ]; then
      if cat > "$AGENT_CONF" <<EOF
# sub-merge agent config — created by install-agent.sh. The register token
# is a secret: it lets this server add itself to the merged subscription.
MERGER_URL="$MERGER_URL"
REGISTER_TOKEN="$_new_token"
NAME="$NAME"
PREFIX="$PREFIX"
EOF
      then
        chmod 600 "$AGENT_CONF"
        REGISTER_TOKEN="$_new_token"
        echo "sub-merge-agent: 注册密钥已更新（合并服务换了新密钥），下次上报用新密钥。"
      else
        echo "sub-merge-agent: WARNING: 注册密钥更新失败（$AGENT_CONF 写不了），下次上报会再拿到新密钥。"
      fi
    fi
    # v3.4 one-click rotate all: the merger flagged this server for
    # a credential rotation (menu option 3 on the merger host).
    # Parse the response with python3 (robust JSON, not a grep):
    # only an explicit "rotate": true triggers it. rotate.sh
    # rotates locally and re-registers at its end, which clears the
    # flag on the merger (same name, new UUID). An old agent without
    # rotate.sh just logs a warning — the flag stays set, so the
    # rotation still happens once the agent is re-installed (v3.4).
    if python3 -c "import json,sys; sys.exit(0 if json.load(open('/tmp/sub-merge-register.out')).get('rotate') is True else 1)" 2>/dev/null; then
      rm -f /tmp/sub-merge-register.out /tmp/sub-merge-register.err
      echo "sub-merge-agent: 合并服务要求轮换凭证，正在轮换..."
      if [ -x "$ROTATE_SH" ]; then
        bash "$ROTATE_SH"
        return $?
      else
        echo "sub-merge-agent: WARNING: 找不到 $ROTATE_SH，轮换不了。重装 agent（v3.4）后再上报会自动轮换。"
        return 0
      fi
    fi
    rm -f /tmp/sub-merge-register.out /tmp/sub-merge-register.err
    return 0
  fi
  # HTTP 200 alone is NOT success: when the merger's nginx locations
  # are missing, the request falls through to sing-box's `location /`,
  # which answers "sing-box subscription server" with HTTP 200 — the
  # old code called that "registered" and the server silently never
  # appeared in the merge. The merger always answers {"ok": true, ...}.
  echo "sub-merge-agent: register failed (HTTP $code) via $via: $(cat /tmp/sub-merge-register.out 2>/dev/null)" >&2
  if [ -s /tmp/sub-merge-register.err ]; then
    echo "sub-merge-agent: curl error: $(cat /tmp/sub-merge-register.err)" >&2
  fi
  if grep -q "sing-box subscription server" /tmp/sub-merge-register.out 2>/dev/null; then
    echo "sub-merge-agent: the merger's nginx locations are missing on the merger host — re-run the merger install there (bash install.sh --nginx)." >&2
  fi
  return 1
}

# Allow `bash register.sh build-url` to print just the URL (used by
# install-agent.sh to show what will be registered, and by tests).
if [ "${1:-}" = "build-url" ]; then
  build_sub_url; echo
  exit $?
fi

main
