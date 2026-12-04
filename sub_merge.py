#!/usr/bin/env python3
"""sub-merge v1.0 — merge several sing-box v1.0.40 subscriptions into one.

Each 40版 server serves its admin subscription as base64 of a plain-text
list, one node link per line:
    http(s)://<host>:<port>/<UUID>/sub
e.g. https://dd.corg.cc.cd/<UUID>/sub  (via the fixed Argo tunnel)
or   http://<server-IP>:8080/<UUID>/sub (direct)

This service fetches those source subscriptions live on every request
(cached 60s), renames every node with its server prefix so the three
servers' identically-named "<J> ..." nodes stay distinguishable, dedupes,
and serves ONE merged subscription:

    https://<merged-host>/<TOKEN>/sub        (base64, v2rayn format)
    https://<merged-host>/<TOKEN>/sub.txt    (plain text, one link/line)
    https://<merged-host>/<TOKEN>/status     (per-source counts / errors)

Stdlib only — no pip install, no dependencies (same approach as corg-panel).
Run:  python3 sub_merge.py --config config.json
Config: see config.example.json. Never commit a config with real URLs.
"""
import base64
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "v1.0 (2026.12.05)"
DEFAULT_CONFIG = "config.json"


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
        # Already plain text (one link per line).
        return [ln.strip() for ln in text.splitlines() if ln.strip()]
    try:
        raw = b64_decode_loose(text).decode("utf-8", "replace")
    except Exception:
        return [ln.strip() for ln in text.splitlines() if ln.strip()]
    if "://" not in raw:
        return []
    return [ln.strip() for ln in raw.splitlines() if ln.strip()]


def rename_link(link, prefix):
    """Prefix a node name with [CC] / [DD] / [Oracle] etc.

    All three servers use the same node name "<J>", so without renaming
    the merged list would contain 3 identical "<J> VLESS-WS-TLS" entries
    and the client cannot tell them apart (some clients also dedupe
    by name). The fragment after '#' is renamed; for vmess:// the
    "ps" field inside the base64 JSON is renamed instead.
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


class Merger:
    def __init__(self, config):
        self.config = config
        self.cache_ttl = int(config.get("cache_ttl", 60))
        self.timeout = int(config.get("timeout", 8))
        self.lock = threading.Lock()
        self.cached = None  # (fetched_at, merged_b64, merged_plain, stats)

    def fetch_source(self, src):
        url = src["url"]
        req = urllib.request.Request(url, headers={"User-Agent": "sub-merge/1.0"})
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
            for src in self.config.get("sources", []):
                name = src.get("name", "?")
                try:
                    links = self.fetch_source(src)
                    prefix = src.get("prefix") or src.get("name", "?")
                    kept = 0
                    for ln in links:
                        if ln in seen:
                            continue
                        seen.add(ln)
                        all_links.append(rename_link(ln, prefix))
                        kept += 1
                    stats.append({"name": name, "ok": True,
                                  "count": len(links), "kept": kept,
                                  "error": ""})
                except Exception as e:  # one dead source must not kill the merge
                    stats.append({"name": name, "ok": False,
                                  "count": 0, "kept": 0, "error": str(e)[:200]})
            plain = "\n".join(all_links) + ("\n" if all_links else "")
            b64 = base64.b64encode(plain.encode("utf-8")).decode("ascii")
            result = (b64, plain, stats)
            self.cached = (now,) + result
            return result


def load_config(path):
    with open(path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    if not cfg.get("token"):
        raise SystemExit("config %s: token is empty — set a random token" % path)
    if not cfg.get("sources"):
        raise SystemExit("config %s: sources is empty — fill in the 3 sub URLs" % path)
    for src in cfg["sources"]:
        if "CHANGE-ME" in src.get("url", "") or not src.get("url", "").strip():
            raise SystemExit(
                "config %s: source %s still has a placeholder URL"
                % (path, src.get("name", "?")))
    return cfg


def make_handler(merger, token):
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

        def _handle(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/":
                b64, plain, stats = merger.merged()
                total = len([ln for ln in plain.splitlines() if ln.strip()])
                rows = "".join(
                    "<li>%s: %s</li>" % (
                        s["name"],
                        ("%d nodes" % s["count"]) if s["ok"]
                        else ("FAILED: %s" % (s["error"] or "?")))
                    for s in stats)
                html = (
                    "<html><head><meta charset=utf-8><title>sub-merge %s</title></head>"
                    "<body><h1>sub-merge %s</h1>"
                    "<p>Total merged nodes: <b>%d</b></p><ul>%s</ul>"
                    "<p>Fetch the merged subscription at "
                    "<code>/&lt;token&gt;/sub</code> (base64) or "
                    "<code>/&lt;token&gt;/sub.txt</code> (plain text).</p>"
                    "</body></html>" % (VERSION, VERSION, total, rows))
                self._send(200, html, "text/html; charset=utf-8")
                return
            parts = [p for p in path.split("/") if p]
            if len(parts) == 2 and parts[0] == token and parts[1] in ("sub", "sub.txt", "status"):
                if parts[1] == "status":
                    b64, plain, stats = merger.merged()
                    self._send(200, json.dumps(
                        {"version": VERSION, "total": len(plain.splitlines()),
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
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    args = ap.parse_args()
    cfg = load_config(args.config)
    merger = Merger(cfg)
    host = args.host or cfg.get("host", "127.0.0.1")
    port = args.port or int(cfg.get("port", 25900))
    token = cfg["token"]
    server = ThreadingHTTPServer((host, port), make_handler(merger, token))
    print("sub-merge %s listening on %s:%d" % (VERSION, host, port), flush=True)
    print("merged subscription: http://%s:%d/%s/sub" % (host, port, token), flush=True)
    print("sources: %s" % ", ".join(
        s.get("name", "?") for s in cfg.get("sources", [])), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
