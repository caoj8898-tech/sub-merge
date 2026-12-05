#!/bin/bash
# sub-merge agent v3.0 — report this server's subscription URL to the merger.
# Runs every 5 minutes via systemd timer (sub-merge-agent.timer).
# It reads the LOCAL sing-box install, so a tunnel-domain change, UUID
# change or reinstall is picked up automatically — nothing is hand-typed
# here except the merger address + register secret, set once at install.
#
# Config: /etc/sub-merge-agent.conf  (created by install-agent.sh)
#   MERGER_URL="https://dd.corg.cc.cd"        # merger host, no trailing /
#   REGISTER_TOKEN="..."                      # agent secret from the merger
#   NAME=""      # optional display name; empty = auto-derived on the merger
#   PREFIX=""    # optional fixed prefix; empty = auto-derived on the merger
# Env overrides (for testing): SB_INSTALL_ENV, AGENT_CONF.
set -u
SB_INSTALL_ENV="${SB_INSTALL_ENV:-/etc/sing-box/install.env}"
AGENT_CONF="${AGENT_CONF:-/etc/sub-merge-agent.conf}"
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

main() {
  local url hostname payload code merger_host domain sock local_merger
  [ -n "${MERGER_URL:-}" ] && [ -n "${REGISTER_TOKEN:-}" ] || {
    echo "sub-merge-agent: MERGER_URL / REGISTER_TOKEN not set in $AGENT_CONF" >&2
    exit 2
  }
  url="$(build_sub_url)" || exit 1
  hostname="$(hostname 2>/dev/null || echo "")"
  payload="$(printf '{"url":"%s","name":"%s","prefix":"%s","hostname":"%s"}' \
    "$(json_escape "$url")" "$(json_escape "${NAME:-}")" \
    "$(json_escape "${PREFIX:-}")" "$(json_escape "$hostname")")"
  # Same-host shortcut: if the merger lives on THIS server, talk to it
  # over its Unix socket instead of going out to Cloudflare and back
  # through the tunnel. DD proved the round-trip can fail: its agent
  # got HTTP 000 (curl could not even connect) on every attempt for
  # 45 minutes, while the same POST from outside worked fine — the
  # socket cannot fail that way, and it works even while the tunnel
  # is down. Detected by the merger URL naming this server's own
  # tunnel domain (or SUB_MERGE_SOCK set explicitly, for tests).
  merger_host="$(printf '%s' "$MERGER_URL" | sed -E 's|^https?://([^/:]+).*|\1|')"
  domain="$(get_env WIZ_ARGO_DOMAIN)"
  sock="${SUB_MERGE_SOCK:-/run/sub-merge/sub-merge.sock}"
  local_merger=0
  if [ -S "$sock" ]; then
    if [ -n "${SUB_MERGE_SOCK:-}" ]; then
      local_merger=1
    elif [ -n "$merger_host" ] && [ -n "$domain" ] && [ "$merger_host" = "$domain" ]; then
      local_merger=1
    fi
  fi
  # The merger verifies the URL serves nodes before accepting it;
  # a 400 here means the URL is wrong (tunnel down / subscribe off).
  if [ "$local_merger" = "1" ]; then
    echo "sub-merge-agent: merger is on this server, registering via its Unix socket"
    code="$(curl -fsS -o /tmp/sub-merge-register.out -w '%{http_code}' \
      --max-time 10 --unix-socket "$sock" -X POST \
      -H 'Content-Type: application/json' \
      -d "$payload" \
      "http://localhost/${REGISTER_TOKEN}/register" 2>/tmp/sub-merge-register.err || echo 000)"
  else
    code="$(curl -fsS -o /tmp/sub-merge-register.out -w '%{http_code}' \
      --max-time 10 -X POST \
      -H 'Content-Type: application/json' \
      -d "$payload" \
      "${MERGER_URL%/}/${REGISTER_TOKEN}/register" 2>/tmp/sub-merge-register.err || echo 000)"
  fi
  if [ "$code" = "200" ] && grep -q '"ok": *true' /tmp/sub-merge-register.out 2>/dev/null; then
    echo "sub-merge-agent: registered $url"
    rm -f /tmp/sub-merge-register.out /tmp/sub-merge-register.err
    return 0
  fi
  # HTTP 200 alone is NOT success: when the merger's nginx locations
  # are missing, the request falls through to sing-box's `location /`,
  # which answers "sing-box subscription server" with HTTP 200 — the
  # old code called that "registered" and the server silently never
  # appeared in the merge. The merger always answers {"ok": true, ...}.
  echo "sub-merge-agent: register failed (HTTP $code): $(cat /tmp/sub-merge-register.out 2>/dev/null)" >&2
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
