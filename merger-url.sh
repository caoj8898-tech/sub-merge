#!/bin/bash
# sub-merge merger-url.sh — print this merger's public URL (v3.4).
# One place for the derivation, used by install.sh AND menu.sh
# merger_host() (they used to each derive it, and both got the
# IP-only form wrong: http://<IP> with no port, which fails because
# nginx listens on WIZ_NGINX_PORT, not port 80).
#
# Priority:
#   1. The merger config "listen" is tcp:host:port (install.sh's
#      automatic TCP fallback, or a manual TCP config) -> the merger
#      is reached directly on that port:
#      http://<SERVER_IP>:<port> (port omitted only when it is 80).
#      SERVER_IP comes from install.env WIZ_SERVER_ADDR, else the
#      first address of `hostname -I`. The listen host is the BIND
#      address (often 0.0.0.0), never the public address.
#   2. A tunnel domain is set (WIZ_ARGO_DOMAIN) ->
#      https://<domain> (unchanged, no port).
#   3. Otherwise (Unix socket + nginx, IP-only) ->
#      http://<SERVER_IP>:<nginx-port>, where the nginx port is
#      WIZ_NGINX_PORT from install.env (default 8080 when unset or
#      empty), omitted only when it is 80.
#
# Usage: bash merger-url.sh
# Prints the URL to stdout, exits 0. Exits 1 (no output) when no
# server IP / tunnel domain can be found at all.
# Env overrides (for tests): MERGER_URL_CONF, MERGER_URL_INSTALL_ENV.
set -u
CONF="${MERGER_URL_CONF:-/etc/sub-merge/config.json}"
INSTALL_ENV="${MERGER_URL_INSTALL_ENV:-/etc/sing-box/install.env}"

# One KEY=VALUE line from install.env (values are quoted there).
env_val() {
  local v
  v="$(grep -E "^$1=" "$INSTALL_ENV" 2>/dev/null | tail -n 1 | cut -d= -f2-)"
  v="${v%\"}"; v="${v#\"}"; v="${v%\'}"; v="${v#\'}"
  printf '%s' "$v"
}

server_ip() {
  local ip
  ip="$(env_val WIZ_SERVER_ADDR)"
  if [ -z "$ip" ]; then
    ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
  fi
  printf '%s' "$ip"
}

# Print http://IP[:port] (port omitted only for 80). $1 = IP, $2 = port.
http_url() {
  local ip="$1" port="$2"
  if [ -z "$ip" ]; then
    return 1
  fi
  if [ "$port" = "80" ] || [ -z "$port" ]; then
    printf 'http://%s' "$ip"
  else
    printf 'http://%s:%s' "$ip" "$port"
  fi
}

# 1. TCP listen mode from the merger config.
tcp_port="$(python3 -c "
import json
try:
    c = json.load(open('$CONF'))
except Exception:
    c = {}
listen = (c.get('listen') or '').strip()
port = ''
if listen.startswith('tcp:'):
    port = listen[len('tcp:'):].rsplit(':', 1)[-1].strip()
print(port)
" 2>/dev/null)"
if [ -n "$tcp_port" ]; then
  if http_url "$(server_ip)" "$tcp_port"; then
    exit 0
  fi
  exit 1
fi

# 2. Tunnel domain.
domain="$(env_val WIZ_ARGO_DOMAIN)"
if [ -n "$domain" ]; then
  printf 'https://%s' "$domain"
  exit 0
fi

# 3. IP-only via nginx: the nginx port, default 8080.
ngx_port="$(env_val WIZ_NGINX_PORT)"
[ -n "$ngx_port" ] || ngx_port="8080"
if http_url "$(server_ip)" "$ngx_port"; then
  exit 0
fi
exit 1
