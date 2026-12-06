#!/bin/bash
# sub-merge nginx-apply.sh — (re)insert the merger's nginx locations into
# the sing-box nginx server block (/etc/nginx/conf.d/sing-box-sub.conf).
#
# Usage: bash nginx-apply.sh <TOKEN> <REGISTER_TOKEN> [PREV_REGISTER_TOKEN]
#
# PREV_REGISTER_TOKEN (v3.8, optional): the rotated-away register
# token, still valid during its 24h grace window (menu option 6).
# Its register/unregister locations are added alongside the new
# ones so old-token agents can still reach the merger through the
# tunnel while they pick up the new token; the merger itself
# enforces the grace expiry. Omit it and only the current token's
# locations are installed.
#
# Why a separate script: the merger's locations MUST live inside the
# sing-box server block (a bare `location` in its own conf.d file is
# invalid — conf.d is included at http level). But sing-box rewrites
# that whole file whenever its own config changes (write_nginx_conf),
# which silently wipes the merger's locations out: /<TOKEN>/sub,
# /status, /qr and /<REGISTER_TOKEN>/register then fall through to
# sing-box's `location /` and answer "sing-box subscription server"
# (HTTP 200!) instead of the merger. So BOTH install.sh AND the
# agent's subscription resync (which also calls write_nginx_conf)
# must re-apply these locations afterwards — they both call this
# script, instead of each carrying its own copy of the insertion.
#
# Idempotent: removes any earlier sub-merge block first (old regex,
# old tokens), then inserts the new one just before the server's
# final "}". Exit codes: 0 ok, 2 the sing-box conf was not found
# (warn and continue — the merger still runs on its Unix socket),
# 1 nginx -t failed (conf restored from backup).
set -euo pipefail
TOKEN="${1:-}"
REGISTER_TOKEN="${2:-}"
PREV_REGISTER_TOKEN="${3:-}"
[ -n "$TOKEN" ] && [ -n "$REGISTER_TOKEN" ] || {
  echo "usage: $0 <TOKEN> <REGISTER_TOKEN> [PREV_REGISTER_TOKEN]"; exit 1; }
NGX_CONF="${NGX_CONF:-/etc/nginx/conf.d/sing-box-sub.conf}"
if [ ! -f "$NGX_CONF" ]; then
  echo "WARNING: $NGX_CONF not found — skipping nginx proxy."
  echo "The merger still runs on its Unix socket; add the location below"
  echo "to your nginx server block by hand, then run: nginx -t && systemctl reload nginx"
  exit 2
fi
cp -n "$NGX_CONF" "$NGX_CONF.bak-sub-merge" 2>/dev/null || true
python3 - "$NGX_CONF" "$TOKEN" "$REGISTER_TOKEN" "$PREV_REGISTER_TOKEN" <<'PYEOF'
import sys
path, token, reg = sys.argv[1], sys.argv[2], sys.argv[3]
prev = sys.argv[4] if len(sys.argv) > 4 else ""
def loc_block(p, extra=""):
    # v3.8: access_log off — the request URI holds a token, and the
    # nginx access log would otherwise record it on every request.
    return ("    location = %s {\n"
            "        proxy_pass http://unix:/run/sub-merge/sub-merge.sock;\n"
            "        proxy_set_header Host $http_host;\n"
            "        proxy_http_version 1.1;\n"
            "        access_log off;\n%s    }\n" % (p, extra))
loc = ("    # sub-merge: proxy through the existing Argo tunnel.\n"
       "    # Upstream is the Unix socket — no TCP port involved.\n"
       "    # Exact paths only: a regex here would also match sing-box\n"
       "    # UUIDs (/<UUID>/sub) and hijack the server's own subscription.\n"
       + loc_block("/%s/sub" % token)
       + loc_block("/%s/sub.txt" % token)
       + loc_block("/%s/status" % token)
       + loc_block("/%s/qr" % token)
       + loc_block("/%s/register" % reg, "        client_max_body_size 16k;\n")
       + loc_block("/%s/unregister" % reg, "        client_max_body_size 16k;\n")
       # v3.8: bare /register and /unregister take the token in the
       # X-Register-Token header instead of the URL (new agents).
       # The merger still 403s without a valid token, so these paths
       # grant nothing by themselves.
       + loc_block("/register", "        client_max_body_size 16k;\n")
       + loc_block("/unregister", "        client_max_body_size 16k;\n"))
if prev and prev != reg:
    # Rotated-away token, still inside its grace window: keep its
    # locations so old-token agents can reach the merger until they
    # pick up the new token (the merger enforces the expiry).
    loc += (loc_block("/%s/register" % prev, "        client_max_body_size 16k;\n")
            + loc_block("/%s/unregister" % prev, "        client_max_body_size 16k;\n"))
with open(path, encoding="utf-8") as f:
    lines = f.readlines()
# Remove any earlier sub-merge block (old regex or old tokens) first,
# so a re-apply updates the paths instead of duplicating them.
# The block is always inserted just before the server's final "}",
# so delete from the marker to that final brace.
if any("sub-merge:" in ln for ln in lines):
    start = next(i for i, ln in enumerate(lines) if "sub-merge:" in ln)
    end = len(lines) - 1
    while end > start and lines[end].strip() == "":
        end -= 1
    assert lines[end].strip() == "}", "server closing brace not found"
    del lines[start:end]
    text = "".join(lines)
    print("Removed old sub-merge location from %s" % path)
else:
    text = "".join(lines)
idx = text.rstrip().rfind("\n}")
if idx < 0:
    raise SystemExit("cannot find closing brace of server block in %s" % path)
text = text[:idx+1] + loc + text[idx+1:]
with open(path, "w", encoding="utf-8") as f:
    f.write(text)
print("Inserted sub-merge location into %s" % path)
PYEOF
if nginx -t; then
  systemctl reload nginx
else
  echo "ERROR: nginx -t failed — restoring $NGX_CONF from backup."
  cp "$NGX_CONF.bak-sub-merge" "$NGX_CONF"
  exit 1
fi
