#!/usr/bin/env python3
"""sub-merge v3.0 — merge several sing-box v1.0.40 subscriptions into one.

v3.0 is registration-based (see README "v3.0 自动版"):
  - No source URL is hand-written on the merger any more. Every
    sing-box server runs agent/register.sh every 5 minutes; it reads
    its own /etc/sing-box/install.env, builds its CURRENT subscription
    URL (tunnel domain if Argo is on, else direct IP:port), and POSTs
    it to POST /<REGISTER_TOKEN>/register. The merger verifies the
    URL really serves nodes before accepting it.
  - A tunnel-domain change, UUID change or reinstall is picked up
    at the next report — no config edit on the merger, no client
    re-sync. A server that stops reporting for 15 minutes drops out
    of the merge automatically (shown as stale in /status).
  - Manual sources still work (config "sources"): they never expire,
    for servers that cannot run the agent (e.g. no SSH access).
  - Installing the merger on ANY server: install.sh auto-generates
    TOKEN + REGISTER_TOKEN and auto-registers the local server.


Each 40版 server serves its admin subscription as base64 of a plain-text
list, one node link per line:
    http(s)://<host>:<port>/<UUID>/sub
e.g. https://dd.corg.cc.cd/<UUID>/sub  (via the fixed Argo tunnel)
or   http://<server-IP>:8080/<UUID>/sub (direct)

This service fetches those source subscriptions live on every request
(cached 60s), renames every node with its server prefix so identically
named "<J> ..." nodes stay distinguishable, dedupes, and serves ONE
merged subscription:

    https://<merged-host>/<TOKEN>/sub        (base64, v2rayn format)
    https://<merged-host>/<TOKEN>/sub.txt    (plain text, one link/line)
    https://<merged-host>/<TOKEN>/status     (per-source counts / errors)

v2.0 changes (2026-12-05, user review):
  1. Unknown servers: a source needs NO name at all. The prefix is
     resolved in this order — explicit `prefix`, then `name`, then
     auto-derived from the subscription URL (see derive_prefix()).
     Two sources resolving to the same prefix get -2, -3, ... and
     /status shows the prefix actually used + where it came from,
     so an unknown server is always identifiable and renamable.
  2. No port conflict: default listen is a Unix socket
     (/run/sub-merge/sub-merge.sock), NOT a TCP port — there is
     nothing for sing-box / s-ui / nginx to collide with, and no
     node can ever be broken by the merger taking its port (or the
     reverse). TCP is only a fallback: if the configured port is
     busy, the server walks to the next free port OUTSIDE the
     node-port ranges (never 20390-29023, the s-ui xray range that
     25900 sits inside), and logs the port it actually uses.
  3. A Cloudflare Worker version with the same merge logic lives
     in cloudflare/worker.js — no VPS, no port, no install at all.

Stdlib only — no pip install, no dependencies (same approach as corg-panel).
Run:  python3 sub_merge.py --config config.json
Config: see config.example.json. Never commit a config with real URLs.
"""
import base64
import html
import json
import os
import re
import socket
import socketserver
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "v3.0 (2026.12.05)"
DEFAULT_CONFIG = "config.json"
DEFAULT_SOCKET = "/run/sub-merge/sub-merge.sock"

# Ports the merger must never pick when auto-selecting a TCP port:
# s-ui's xray inbounds live in 20390-29023 (25900 is inside that range),
# plus the ports our own stack already uses.
RESERVED_PORTS = {8080, 25800, 25900, 9527, 5887, 2095, 2096, 35957, 35410}
RESERVED_RANGES = [(20390, 29023)]


def is_reserved_port(port):
    if port in RESERVED_PORTS:
        return True
    return any(lo <= port <= hi for lo, hi in RESERVED_RANGES)


def sanitize_prefix(raw):
    """Keep a short, display-safe prefix: letters/digits/CJK/-/_/. only."""
    s = (raw or "").strip()
    s = re.sub(r"[\[\]]", "", s)
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._-]+", "-", s)
    s = re.sub(r"-+", "-", s).strip("-._")
    return s[:12]


def derive_prefix(src, index):
    """Resolve one source's display prefix + where it came from.

    Order: explicit `prefix` > `name` > auto from the sub URL.
    Auto rules (same in cloudflare/worker.js — keep them in sync):
      - IP host: last two octets, e.g. 107.174.123.59 -> "123.59"
        (IPv6: last hextet).
      - *.trycloudflare.com: first 12 chars of the random subdomain,
        e.g. age-unsigned-sail-tract -> "age-unsigned".
      - any other domain: first label, e.g. dd.corg.cc.cd -> "dd",
        cf.xreak.top -> "cf".
    Returns (prefix, derived_from) where derived_from is one of
    "prefix" / "name" / "url-ip" / "url-tunnel" / "url-host" / "fallback".
    """
    for key, kind in (("prefix", "prefix"), ("name", "name")):
        p = sanitize_prefix(src.get(key) or "")
        if p:
            return p, kind
    url = src.get("url") or ""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    except Exception:
        host = ""
    if not host:
        return "server-%d" % (index + 1), "fallback"
    # IPv4 / IPv6 literal.
    if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", host):
        parts = host.split(".")
        return "%s.%s" % (parts[2], parts[3]), "url-ip"
    if ":" in host:
        return host.split(":")[-1][-12:] or ("server-%d" % (index + 1)), "url-ip"
    if host.endswith(".trycloudflare.com"):
        first = host.split(".")[0]
        p = sanitize_prefix(first)
        return (p or ("server-%d" % (index + 1))), "url-tunnel"
    p = sanitize_prefix(host.split(".")[0])
    if p:
        return p, "url-host"
    return "server-%d" % (index + 1), "fallback"


def resolve_prefixes(sources):
    """Resolve every source's prefix, de-colliding duplicates.

    Two sources with the same prefix (e.g. two unnamed servers both
    deriving "dd", or two IPs ending in the same octets) become
    "dd", "dd-2", "dd-3" in config order. Returns a list of dicts
    with the source, prefix and derived_from for /status.
    """
    used = {}
    out = []
    for i, src in enumerate(sources):
        prefix, kind = derive_prefix(src, i)
        base = prefix
        n = 2
        while prefix.lower() in used:
            prefix = "%s-%d" % (base, n)
            n += 1
        used[prefix.lower()] = True
        out.append({"src": src, "prefix": prefix, "derived_from": kind,
                    "name": src.get("name") or prefix})
    return out


def b64_decode_loose(text):
    """Decode base64 (standard or urlsafe, with or without padding)."""
    s = "".join(text.split())
    s += "=" * (-len(s) % 4)
    try:
        return base64.urlsafe_b64decode(s)
    except Exception:
        return base64.b64decode(s)


def decode_sub_body(body):
    """A source subscription body -> list of node links.

    40版 default is base64 of list_plain.txt. Accept plain text too,
    so a mis-pasted URL still merges instead of failing the whole merge.
    """
    text = body.decode("utf-8", "replace").strip()
    if not text:
        return []
    if "://" in text:
        return [ln.strip() for ln in text.splitlines() if ln.strip()]
    try:
        raw = b64_decode_loose(text).decode("utf-8", "replace")
    except Exception:
        return [ln.strip() for ln in text.splitlines() if ln.strip()]
    if "://" not in raw:
        return []
    return [ln.strip() for ln in raw.splitlines() if ln.strip()]


def rename_link(link, prefix):
    """Prefix a node name with [CC] / [DD] / [123.59] etc.

    All servers use the same node name "<J>", so without renaming
    the merged list would contain identical "<J> VLESS-WS-TLS"
    entries and the client cannot tell them apart (some clients also
    dedupe by name). The fragment after '#' is renamed; for vmess://
    the "ps" field inside the base64 JSON is renamed instead.
    """
    if link.startswith("vmess://"):
        rest = link[len("vmess://"):]
        frag = ""
        if "#" in rest:
            rest, frag = rest.split("#", 1)
        try:
            obj = json.loads(b64_decode_loose(rest).decode("utf-8", "replace"))
            ps = obj.get("ps", "") or ""
            obj["ps"] = "[%s] %s" % (prefix, ps) if ps else "[%s]" % prefix
            new = "vmess://" + base64.b64encode(
                json.dumps(obj, ensure_ascii=False).encode("utf-8")
            ).decode("ascii")
            if frag:
                new += "#" + urllib.parse.quote(
                    "[%s] %s" % (prefix, urllib.parse.unquote(frag)),
                    safe="",
                )
            return new
        except Exception:
            pass  # fall through to fragment rename
    if "#" in link:
        head, frag = link.split("#", 1)
        name = urllib.parse.unquote(frag)
        new_name = "[%s] %s" % (prefix, name) if name else "[%s]" % prefix
        return head + "#" + urllib.parse.quote(new_name, safe="")
    return link + "#" + urllib.parse.quote("[%s]" % prefix, safe="")


def server_id_for_url(url):
    """Stable identity for a source: the UUID in /<UUID>/sub.

    The UUID does not change when the tunnel domain, IP or port
    changes, so a re-register with a new domain updates the SAME
    entry instead of creating a duplicate. URLs without a UUID
    fall back to a hash of the URL.
    """
    try:
        path = urllib.parse.urlparse(url).path.strip("/")
        parts = [x for x in path.split("/") if x]
        if len(parts) >= 2 and parts[-1] == "sub":
            return "uuid:" + parts[-2]
    except Exception:
        pass
    import hashlib
    return "hash:" + hashlib.sha256(url.encode()).hexdigest()[:16]


def valid_sub_url(url):
    """True if url looks like a 40版 subscription URL."""
    try:
        u = urllib.parse.urlparse(url)
    except Exception:
        return False
    if u.scheme not in ("http", "https") or not u.hostname:
        return False
    parts = [x for x in u.path.strip("/").split("/") if x]
    return len(parts) >= 1 and parts[-1] == "sub"


class Merger:
    def __init__(self, config):
        self.config = config
        self.cache_ttl = int(config.get("cache_ttl", 60))
        self.timeout = int(config.get("timeout", 8))
        self.stale_seconds = int(config.get("stale_seconds", 900))
        self.prune_after = int(config.get("prune_after_seconds", 86400))
        self.registry_path = config.get(
            "registry_file") or os.path.join(
                os.path.dirname(os.path.abspath(
                    config.get("_config_path", "config.json"))),
                "registry.json")
        self.lock = threading.Lock()
        self.cached = None  # (fetched_at, merged_b64, merged_plain, stats)
        self.registry = self._load_registry()

    # -- registry (auto-registered sources, persisted on disk) --
    def _load_registry(self):
        try:
            with open(self.registry_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("sources"), list):
                return {e["server_id"]: e for e in data["sources"]
                        if isinstance(e, dict) and e.get("server_id")
                        and e.get("url")}
        except (FileNotFoundError, ValueError, OSError):
            pass
        return {}

    def _save_registry(self):
        try:
            d = os.path.dirname(self.registry_path)
            if d:
                os.makedirs(d, exist_ok=True)
            tmp = self.registry_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"sources": list(self.registry.values())},
                          f, ensure_ascii=False, indent=2)
            os.replace(tmp, self.registry_path)
        except OSError as e:
            print("WARNING: could not save registry %s: %s"
                  % (self.registry_path, e), flush=True)

    def _prune_registry(self, now):
        dead = [sid for sid, e in self.registry.items()
                if now - float(e.get("last_seen", 0)) > self.prune_after]
        for sid in dead:
            del self.registry[sid]
        return bool(dead)

    def register_source(self, data):
        """Validate + upsert one auto-registered source. Returns entry.

        Raises ValueError on a bad URL, RuntimeError when the URL
        does not actually serve a subscription (checked live).
        """
        url = (data.get("url") or "").strip()
        if not valid_sub_url(url):
            raise ValueError("bad subscription URL: %r" % url[:120])
        # Verify before accepting: a typo'd URL must never enter the merge.
        links = self.fetch_source({"url": url})
        now = time.time()
        sid = server_id_for_url(url)
        with self.lock:
            old = self.registry.get(sid, {})
            entry = {
                "server_id": sid,
                "url": url,
                "name": (data.get("name") or old.get("name") or "").strip(),
                "prefix": (data.get("prefix") or old.get("prefix") or "").strip(),
                "hostname": (data.get("hostname") or old.get("hostname") or "").strip(),
                "first_seen": old.get("first_seen", now),
                "last_seen": now,
                "last_count": len(links),
            }
            self.registry[sid] = entry
            if self._prune_registry(now):
                pass
            self._save_registry()
            self.cached = None
        return entry

    def unregister_source(self, data):
        sid = (data.get("server_id") or "").strip()
        if not sid and data.get("url"):
            sid = server_id_for_url(data["url"])
        if not sid:
            raise ValueError("need server_id or url")
        with self.lock:
            removed = self.registry.pop(sid, None) is not None
            if removed:
                self._save_registry()
                self.cached = None
        return removed

    def active_sources(self):
        """Manual sources + fresh registered ones, prefix-resolved.

        Returns (resolved_list, stale_list). Stale = registered but
        silent for > stale_seconds: shown in /status, excluded
        from the merge.
        """
        now = time.time()
        manual = [{"url": s["url"], "name": s.get("name", ""),
                   "prefix": s.get("prefix", ""), "source": "manual",
                   "hostname": s.get("hostname", "")}
                  for s in self.config.get("sources", [])
                  if isinstance(s, dict) and s.get("url")]
        fresh, stale = [], []
        for e in sorted(self.registry.values(),
                        key=lambda x: x.get("first_seen", 0)):
            item = {"url": e["url"], "name": e.get("name", ""),
                    "prefix": e.get("prefix", ""),
                    "source": "registered",
                    "hostname": e.get("hostname", ""),
                    "server_id": e["server_id"],
                    "last_seen": e.get("last_seen", 0),
                    "last_count": e.get("last_count", 0)}
            age = now - float(e.get("last_seen", 0))
            item["last_seen_age"] = int(age)
            if age <= self.stale_seconds:
                fresh.append(item)
            else:
                stale.append(item)
        resolved = resolve_prefixes(manual + fresh)
        for entry in resolved:
            entry["source"] = entry["src"].get("source", "manual")
            entry["hostname"] = entry["src"].get("hostname", "")
            entry["server_id"] = entry["src"].get("server_id", "")
            entry["last_seen_age"] = entry["src"].get("last_seen_age")
        return resolved, stale

    def fetch_source(self, src):
        url = src["url"]
        req = urllib.request.Request(url, headers={"User-Agent": "sub-merge/3.0"})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            if resp.status != 200:
                raise RuntimeError("HTTP %s" % resp.status)
            body = resp.read()
        links = decode_sub_body(body)
        if not links:
            raise RuntimeError("empty subscription (no node links decoded)")
        # Return raw links; renaming + dedupe happen in merged(), where
        # dedupe is on the ORIGINAL link — the same underlying node
        # (same server/port/credentials) listed by two sources must
        # appear once, not once per server prefix.
        return links

    def merged(self, force=False):
        now = time.time()
        with self.lock:
            if (not force and self.cached
                    and now - self.cached[0] < self.cache_ttl):
                return self.cached[1:]
            stats = []
            all_links = []
            seen = set()
            resolved, stale = self.active_sources()
            for entry in resolved:
                src = entry["src"]
                prefix = entry["prefix"]
                name = entry["name"]
                try:
                    links = self.fetch_source(src)
                    kept = 0
                    for ln in links:
                        if ln in seen:
                            continue
                        seen.add(ln)
                        all_links.append(rename_link(ln, prefix))
                        kept += 1
                    stats.append({"name": name, "prefix": prefix,
                                  "derived_from": entry["derived_from"],
                                  "source": entry.get("source", "manual"),
                                  "hostname": entry.get("hostname", ""),
                                  "last_seen_age": entry.get("last_seen_age"),
                                  "ok": True, "count": len(links),
                                  "kept": kept, "error": ""})
                except Exception as e:  # one dead source must not kill the merge
                    stats.append({"name": name, "prefix": prefix,
                                  "derived_from": entry["derived_from"],
                                  "source": entry.get("source", "manual"),
                                  "hostname": entry.get("hostname", ""),
                                  "last_seen_age": entry.get("last_seen_age"),
                                  "ok": False, "count": 0, "kept": 0,
                                  "error": str(e)[:200]})
            # Stale registered sources: not merged, but visible in /status
            # so a silent server is noticed instead of silently vanishing.
            for item in stale:
                prefix, kind = derive_prefix(item, 0)
                stats.append({"name": item.get("name") or prefix,
                              "prefix": prefix, "derived_from": kind,
                              "source": "registered", "hostname": item.get("hostname", ""),
                              "last_seen_age": item.get("last_seen_age"),
                              "ok": False, "count": 0, "kept": 0,
                              "error": "stale: no report for %ds (agent down / tunnel changed?)"
                                       % item.get("last_seen_age", 0)})
            plain = "\n".join(all_links) + ("\n" if all_links else "")
            b64 = base64.b64encode(plain.encode("utf-8")).decode("ascii")
            result = (b64, plain, stats)
            self.cached = (now,) + result
            return result


def _random_token(nbytes=24):
    return base64.urlsafe_b64encode(
        os.urandom(nbytes)).decode().rstrip("=").replace("-", "x").replace("_", "y")


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["_config_path"] = os.path.abspath(path)
    changed = False
    for key in ("token", "register_token"):
        if not cfg.get(key) or "CHANGE-ME" in str(cfg.get(key)):
            cfg[key] = _random_token()
            changed = True
            print("Generated %s and saved it to %s — keep it safe, "
                  "it is the merged link / register password."
                  % (key, path), flush=True)
    if changed:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({k: v for k, v in cfg.items()
                       if not k.startswith("_")}, f, indent=2)
        os.replace(tmp, path)
    if cfg.get("token") == cfg.get("register_token"):
        raise SystemExit("config %s: token and register_token must differ "
                         "(one is public in the link, one is the agent secret)"
                         % path)
    for i, src in enumerate(cfg.get("sources") or []):
        if not isinstance(src, dict) or "CHANGE-ME" in src.get("url", ""):
            raise SystemExit(
                "config %s: manual source #%d still has a placeholder URL — "
                "remove it (v3 auto-registers) or fill in a real URL"
                % (path, i + 1))
    return cfg


def parse_listen(cfg):
    """Return ("unix", path) or ("tcp", host, port).

    Config `listen`: "unix:/run/sub-merge/sub-merge.sock" (v2.0 default)
    or "tcp:127.0.0.1:25900". Legacy host/port keys still work.
    """
    listen = (cfg.get("listen") or "").strip()
    if listen.startswith("unix:"):
        return ("unix", listen[len("unix:"):].strip() or DEFAULT_SOCKET)
    if listen.startswith("tcp:"):
        rest = listen[len("tcp:"):]
        host, _, port = rest.rpartition(":")
        return ("tcp", host or "127.0.0.1", int(port or 25900))
    if cfg.get("socket"):
        return ("unix", cfg["socket"])
    if cfg.get("host") or cfg.get("port"):
        return ("tcp", cfg.get("host", "127.0.0.1"),
                int(cfg.get("port", 25900)))
    return ("unix", DEFAULT_SOCKET)


class ThreadingUnixServer(socketserver.ThreadingMixIn,
                         socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(cfg, handler):
    """Bind the merger, auto-picking a free port on TCP conflict.

    Unix socket: stale socket file is removed first; the socket is
    chmod 0666 so nginx (www-data) can proxy to it. No TCP port is
    used at all, so sing-box / s-ui nodes can never collide with it.
    TCP: try the configured port, then +1..+10, then 49152..49251
    (dynamic range — nodes never live there, and the reserved
    s-ui range 20390-29023 is skipped outright). Returns
    (server, listen_description).
    """
    kind = parse_listen(cfg)
    if kind[0] == "unix":
        path = kind[1]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        server = ThreadingUnixServer(path, handler)
        try:
            os.chmod(path, 0o666)
        except OSError:
            pass
        return server, "unix:%s" % path
    _, host, preferred = kind
    candidates = [preferred]
    candidates += [preferred + i for i in range(1, 11)]
    candidates += list(range(49152, 49252))
    last_err = None
    for port in candidates:
        if port != preferred and is_reserved_port(port):
            continue
        if port != preferred and port < 49152 and is_reserved_port(port):
            continue
        try:
            server = ThreadingHTTPServer((host, port), handler)
            if port != preferred:
                print("WARNING: TCP port %d busy or reserved, using %d "
                      "instead (update the nginx proxy if you use one)"
                      % (preferred, port), flush=True)
            if is_reserved_port(port):
                print("WARNING: TCP port %d is inside a node-port range "
                      "(s-ui xray uses 20390-29023) — prefer the Unix "
                      "socket listen mode" % port, flush=True)
            return server, "tcp:%s:%d" % (host, port)
        except OSError as e:
            last_err = e
            continue
    raise SystemExit("could not bind any TCP port (last error: %s)" % last_err)


def make_handler(merger, token, register_token):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # keep stdout clean
            sys.stderr.write("[%s] %s\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), fmt % args))

        def _send(self, code, body, ctype):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_GET(self):
            self._handle()

        def do_HEAD(self):
            self._handle()

        def do_POST(self):
            self._handle_post()

        def _handle_post(self):
            path = urllib.parse.urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            if len(parts) != 2 or parts[0] != register_token \
                    or parts[1] not in ("register", "unregister"):
                self._send(403, "forbidden\n", "text/plain; charset=utf-8")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 8192:
                self._send(400, "bad request: empty or oversized body\n",
                           "text/plain; charset=utf-8")
                return
            try:
                data = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("body must be a JSON object")
            except Exception as e:
                self._send(400, "bad request: invalid JSON (%s)\n" % e,
                           "text/plain; charset=utf-8")
                return
            try:
                if parts[1] == "register":
                    entry = merger.register_source(data)
                    self._send(200, json.dumps(
                        {"ok": True, "server_id": entry["server_id"],
                         "url": entry["url"],
                         "last_count": entry.get("last_count", 0)},
                        ensure_ascii=False), "application/json; charset=utf-8")
                else:
                    removed = merger.unregister_source(data)
                    self._send(200, json.dumps(
                        {"ok": True, "removed": removed}, ensure_ascii=False),
                        "application/json; charset=utf-8")
            except ValueError as e:
                self._send(400, "bad request: %s\n" % e,
                           "text/plain; charset=utf-8")
            except Exception as e:
                self._send(400, "register failed: %s\n" % str(e)[:200],
                           "text/plain; charset=utf-8")

        def _handle(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/":
                b64, plain, stats = merger.merged()
                total = len([ln for ln in plain.splitlines() if ln.strip()])
                rows = "".join(
                    "<li>[%s] %s：%s</li>" % (
                        html.escape(s["prefix"]), html.escape(s["name"]),
                        ("%d 个节点" % s["count"]) if s["ok"]
                        else ("失败：%s" % html.escape(s["error"] or "?")))
                    for s in stats)
                page = (
                    "<html><head><meta charset=utf-8><title>sub-merge %s</title></head>"
                    "<body><h1>sub-merge 合并订阅</h1>"
                    "<p>合并节点总数：<b>%d</b></p><ul>%s</ul>"
                    "<p>在客户端里添加合并订阅：<code>/&lt;TOKEN&gt;/sub</code>（base64）"
                    "或 <code>/&lt;TOKEN&gt;/sub.txt</code>（明文，一行一个节点）。</p>"
                    "</body></html>" % (VERSION, total, rows))
                self._send(200, page, "text/html; charset=utf-8")
                return
            parts = [p for p in path.split("/") if p]
            if len(parts) == 2 and parts[0] == token and parts[1] in ("sub", "sub.txt", "status"):
                if parts[1] == "status":
                    b64, plain, stats = merger.merged()
                    total = len([ln for ln in plain.splitlines() if ln.strip()])
                    # 浏览器打开显示中文页面；curl / 程序请求仍返回 JSON，
                    # 这样已有的测试和脚本不受影响。
                    if "text/html" in (self.headers.get("Accept") or ""):
                        if stats:
                            rows = "".join(
                                "<li>[%s] %s：%s%s</li>" % (
                                    html.escape(s["prefix"]),
                                    html.escape(s["name"]),
                                    ("%d 个节点" % s["count"]) if s["ok"]
                                    else ("失败：%s" % html.escape(s["error"] or "?")),
                                    ("，上次上报 %d 秒前" % s["last_seen_age"])
                                    if s.get("last_seen_age") is not None else "")
                                for s in stats)
                            body = "<ul>%s</ul>" % rows
                        else:
                            body = ("<p style='color:red'>还没有服务器注册进来，"
                                    "所以合并订阅是空的。请在合并器那台服务器上重新跑一遍"
                                    "一键安装（会自动注册本机），再在 CC、Oracle 等服务器上"
                                    "装 agent，5 分钟内就会出现在这里。</p>")
                        page = (
                            "<html><head><meta charset=utf-8>"
                            "<title>sub-merge 状态</title></head><body>"
                            "<h1>sub-merge 合并订阅状态</h1>"
                            "<p>版本：%s</p>"
                            "<p>合并节点总数：<b>%d</b></p>"
                            "<p>已注册服务器：<b>%d</b> 台</p>%s"
                            "</body></html>" % (VERSION, total, len(stats), body))
                        self._send(200, page, "text/html; charset=utf-8")
                    else:
                        self._send(200, json.dumps(
                            {"version": VERSION, "total": total,
                             "sources": stats}, ensure_ascii=False, indent=2),
                            "application/json; charset=utf-8")
                elif parts[1] == "sub.txt":
                    _, plain, _ = merger.merged()
                    self._send(200, plain, "text/plain; charset=utf-8")
                else:
                    b64, _, _ = merger.merged()
                    self._send(200, b64, "text/plain; charset=utf-8")
                return
            self._send(404, "not found\n", "text/plain; charset=utf-8")

    return Handler


def main():
    import argparse
    ap = argparse.ArgumentParser(description="sub-merge %s" % VERSION)
    ap.add_argument("--config", default=DEFAULT_CONFIG)
    ap.add_argument("--listen", default=None,
                    help="override config listen, e.g. unix:/tmp/sub-merge.sock or tcp:127.0.0.1:25900")
    args = ap.parse_args()
    cfg = load_config(args.config)
    if args.listen:
        cfg["listen"] = args.listen
    merger = Merger(cfg)
    token = cfg["token"]
    server, listen_desc = make_server(
        cfg, make_handler(merger, token, cfg["register_token"]))
    print("sub-merge %s listening on %s" % (VERSION, listen_desc), flush=True)
    print("merged subscription: %s/%s/sub" % (listen_desc, token), flush=True)
    print("register endpoint: %s/%s/register (agent secret, never public)"
          % (listen_desc, cfg["register_token"]), flush=True)
    resolved, stale = merger.active_sources()
    print("sources: %s" % ", ".join(
        "[%s] %s (%s, %s)" % (e["prefix"], e["name"], e["derived_from"],
                              e.get("source", "manual"))
        for e in resolved) or "(none yet — agents register themselves)", flush=True)
    if stale:
        print("stale: %d registered source(s) silent > %ds"
              % (len(stale), merger.stale_seconds), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
