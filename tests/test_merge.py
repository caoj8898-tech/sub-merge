#!/usr/bin/env python3
"""Local test for sub-merge v2.0 — no real servers, no real UUIDs.

Spins up 3 mock subscription servers (CC / DD / Oracle) serving the
exact format 40版 serves (base64 of one link per line), plus a 4th
dead source, then checks the merger:
  1. total count = sum of live sources, dead source skipped, merge still 200
  2. every node renamed with its [CC]/[DD]/[Oracle] prefix (incl. vmess ps)
  3. exact-duplicate links deduped
  4. merged /sub decodes back to plain links, one per line
  5. wrong token -> 404, /status reports per-source ok/failed
"""
import base64
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

VMESS = "vmess://" + base64.b64encode(json.dumps(
    {"v": "2", "ps": "<J> VMess-WS-TLS", "add": "cf.example.com", "port": "443",
     "id": "11111111-2222-3333-4444-555555555555", "aid": "0", "scy": "auto",
     "net": "ws", "type": "none", "host": "tunnel.example.com",
     "path": "/vmess-ws-tls", "tls": "tls"}, ensure_ascii=False).encode()).decode()

MOCK = {
    # CC: 3 links, one of them an exact duplicate of a DD link (same UUID etc.)
    "cc": [
        "vless://aaaaaaaa-1111-2222-3333-444444444444@cf.example.com:443"
        "?encryption=none&security=tls&sni=tunnel.example.com&type=ws"
        "&host=tunnel.example.com&path=/vless-ws-tls#%3CJ%3E%20VLESS-WS-TLS",
        VMESS,
        "hysteria2://secret@1.2.3.4:8884?insecure=1&sni=example.com#%3CJ%3E%20Hysteria2",
    ],
    "dd": [
        "vless://aaaaaaaa-1111-2222-3333-444444444444@cf.example.com:443"
        "?encryption=none&security=tls&sni=tunnel.example.com&type=ws"
        "&host=tunnel.example.com&path=/vless-ws-tls#%3CJ%3E%20VLESS-WS-TLS",
        "trojan://trojanpw@5.6.7.8:8890?security=tls&sni=example.com&allowInsecure=1#%3CJ%3E%20Trojan-TLS",
        "ss://c2hhZG93c29ja3M6cGFzcw@5.6.7.8:9001#%3CJ%3E%20Shadowsocks",
    ],
    "oracle": [
        "vless://bbbbbbbb-1111-2222-3333-444444444444@9.9.9.9:8881"
        "?encryption=none&security=reality&sni=example.com&fp=chrome"
        "&pbk=pubkey&sid=&type=tcp#%3CJ%3E%20VLESS-Reality-Vision",
    ],
}


def b64(text):
    return base64.b64encode(text.encode()).decode()


def mock_handler(links):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b64("\n".join(links) + "\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    return H


def serve(handler, port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, r.read()


def main():
    serve(mock_handler(MOCK["cc"]), 26101)
    serve(mock_handler(MOCK["dd"]), 26102)
    serve(mock_handler(MOCK["oracle"]), 26103)
    # 26104: nothing listening -> dead source
    cfg = {
        "listen": "tcp:127.0.0.1:26100", "cache_ttl": 60, "timeout": 5,
        "token": "test-token-12345678",
        "sources": [
            {"name": "CC", "prefix": "CC",
             "url": "http://127.0.0.1:26101/uuid-cc/sub"},
            {"name": "DD", "prefix": "DD",
             "url": "http://127.0.0.1:26102/uuid-dd/sub"},
            {"name": "Oracle", "prefix": "Oracle",
             "url": "http://127.0.0.1:26103/uuid-oracle/sub"},
            {"name": "Dead", "prefix": "Dead",
             "url": "http://127.0.0.1:26104/uuid-dead/sub"},
        ],
    }
    cfg_path = os.path.join(ROOT, "tests", "test-config.json")
    with open(cfg_path, "w") as f:
        json.dump(cfg, f)
    proc = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "sub_merge.py"),
         "--config", cfg_path],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    checks = []
    try:
        base = "http://127.0.0.1:26100/test-token-12345678"
        for _ in range(50):
            try:
                get(base + "/status")
                break
            except Exception:
                time.sleep(0.1)
        status, body = get(base + "/status")
        st = json.loads(body)
        checks.append(("status 200", status == 200))
        checks.append(("total 6 (3+3+1 minus 1 exact duplicate)",
                       st["total"] == 6, st))
        checks.append(("dead source reported failed",
                       any(s["name"] == "Dead" and not s["ok"]
                           for s in st["sources"])))
        checks.append(("live sources ok",
                       all(s["ok"] for s in st["sources"]
                           if s["name"] != "Dead")))
        status, body = get(base + "/sub")
        # /sub must carry the profile name: Profile-Title header and
        # a #profile-title line as the first decoded line.
        import urllib.request as _rq
        _req = _rq.Request(base + "/sub")
        with _rq.urlopen(_req, timeout=5) as _resp:
            checks.append(("Profile-Title header is 合并订阅 (base64)",
                           _resp.headers.get("Profile-Title")
                           == "base64:5ZCI5bm26K6i6ZiF",
                           _resp.headers.get("Profile-Title")))
            checks.append(("Content-Disposition carries 合并订阅 filename*",
                           "filename*=UTF-8''%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85.txt"
                           in (_resp.headers.get("Content-Disposition") or "")))
        merged = base64.b64decode(body).decode()
        lines = [ln for ln in merged.splitlines()
                 if ln.strip() and not ln.startswith("#")]
        checks.append(("first decoded line is #profile-title 合并订阅",
                       merged.splitlines()[0]
                       == "#profile-title: base64:5ZCI5bm26K6i6ZiF",
                       merged.splitlines()[:1]))
        checks.append(("merged decodes to 6 links", len(lines) == 6, lines))
        import urllib.parse as _up
        names = [_up.unquote(ln.split("#", 1)[-1]) if "#" in ln else ""
                 for ln in lines]
        checks.append(("CC prefix present",
                       any(n.startswith("[CC] ") for n in names), names))
        checks.append(("all links carry a server prefix",
                       all(n.startswith(("[CC] ", "[DD] ", "[Oracle] "))
                           for ln, n in zip(lines, names)
                           if not ln.startswith("vmess://")), names))
        # vmess carries its name inside ps, checked separately below.
        # vmess ps renamed inside the base64 JSON
        vmess = [ln for ln in lines if ln.startswith("vmess://")]
        ps = json.loads(base64.b64decode(
            vmess[0][len("vmess://"):].split("#")[0] + "==").decode())["ps"]
        checks.append(("vmess ps renamed to [CC] <J> VMess-WS-TLS",
                       ps == "[CC] <J> VMess-WS-TLS", ps))
        checks.append(("no bare duplicate name left",
                       not any(ln.endswith("#%3CJ%3E%20VLESS-WS-TLS")
                               for ln in lines)))
        status, body = get(base + "/sub.txt")
        checks.append(("plain-text endpoint same count",
                       len([ln for ln in body.decode().splitlines()
                            if ln.strip() and not ln.startswith("#")]) == 6))
        checks.append(("plain-text endpoint starts with #profile-title",
                       body.decode().splitlines()[0]
                       == "#profile-title: base64:5ZCI5bm26K6i6ZiF"))
        # QR: /<TOKEN>/qr returns a small SVG that actually decodes
        # (checked for content here; full decode is in test_qr.py).
        status, body = get(base + "/qr")
        checks.append(("qr endpoint returns SVG",
                       status == 200 and body.decode().strip().startswith("<svg")
                       and 'width="240"' in body.decode(), body[:80]))
        status, body = get(base + "/status", headers={"Accept": "text/html"})
        checks.append(("status HTML shows QR and 合并订阅",
                       status == 200 and "<svg" in body.decode()
                       and "合并订阅" in body.decode(), body[:200]))
        checks.append(("status merged link carries #合并订阅 fragment",
                       "#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85" in body.decode(),
                       body[:200]))
        # Code pages: a browser opening /sub or /sub.txt gets an HTML
        # page with a 240px QR (double the status page's 120px);
        # clients (no text/html in Accept) still get the raw subscription.
        status, body = get(base + "/sub", headers={"Accept": "text/html"})
        checks.append(("/sub browser page shows 240px QR and code",
                       status == 200 and 'width="240"' in body.decode()
                       and "<pre>" in body.decode()
                       and "合并订阅" in body.decode(), body[:200]))
        status, body = get(base + "/sub.txt", headers={"Accept": "text/html"})
        checks.append(("/sub.txt browser page shows 240px QR and links",
                       status == 200 and 'width="240"' in body.decode()
                       and "vless://" in body.decode(), body[:200]))
        try:
            get("http://127.0.0.1:26100/wrong-token/sub")
            checks.append(("wrong token 404", False))
        except urllib.error.HTTPError as e:
            checks.append(("wrong token 404", e.code == 404))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        os.unlink(cfg_path)
    failed = [c for c in checks if not c[1]]
    for name, ok, *extra in checks:
        print(("PASS " if ok else "FAIL ") + name + ((" " + str(extra[0])) if extra and not ok else ""))
    print("%d/%d checks passed" % (len(checks) - len(failed), len(checks)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
