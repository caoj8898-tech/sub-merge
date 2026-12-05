#!/usr/bin/env python3
"""v2.0 tests: unknown-server prefix derivation, prefix collisions,
Unix-socket listen, and TCP auto port-pick. No real servers / UUIDs.
Run: python3 tests/test_v2.py
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import sub_merge  # noqa: E402

checks = []


def check(name, ok, extra=None):
    checks.append((name, bool(ok), extra))
    print(("PASS " if ok else "FAIL ") + name + ((" " + str(extra)) if extra is not None and not ok else ""))


def test_prefix_derivation():
    cases = [
        # (source, index, expected prefix, expected derived_from)
        ({"prefix": "MyBox", "url": "https://dd.corg.cc.cd/uuid/sub"}, 0, "MyBox", "prefix"),
        ({"name": "CC", "url": "https://x.trycloudflare.com/uuid/sub"}, 0, "CC", "name"),
        ({"url": "https://dd.corg.cc.cd/uuid-1/sub"}, 0, "dd", "url-host"),
        ({"url": "https://cf.xreak.top/uuid/sub"}, 0, "cf", "url-host"),
        ({"url": "https://age-unsigned-sail-tract.trycloudflare.com/uuid/sub"}, 0, "age-unsigned", "url-tunnel"),
        ({"url": "http://107.174.123.59:8080/uuid/sub"}, 0, "123.59", "url-ip"),
        ({"url": "http://113.20.0.50:8080/uuid/sub"}, 0, "0.50", "url-ip"),
        ({"url": "https://[2600:1f18::1]:8080/uuid/sub"}, 0, "1", "url-ip"),
        ({"url": "not-a-url"}, 2, "server-3", "fallback"),
        ({"url": ""}, 0, "server-1", "fallback"),
        # explicit prefix wins over name and URL
        ({"prefix": "BoxA", "name": "CC", "url": "https://dd.corg.cc.cd/u/sub"}, 0, "BoxA", "prefix"),
        # dirty prefix is sanitized, not rejected
        ({"prefix": " [My Box!] ", "url": "https://example.com/u/sub"}, 0, "My-Box", "prefix"),
    ]
    for src, idx, want_p, want_k in cases:
        p, k = sub_merge.derive_prefix(src, idx)
        check(f"derive_prefix {src} -> {want_p}/{want_k}", (p, k) == (want_p, want_k), (p, k))

    # Collisions: two unnamed servers deriving the same prefix get -2.
    resolved = sub_merge.resolve_prefixes([
        {"url": "https://dd.corg.cc.cd/u1/sub"},
        {"url": "https://dd.example.com/u2/sub"},
        {"url": "https://dd.corg.cc.cd/u3/sub"},
        {"url": "http://107.174.123.59:8080/u/sub"},
        {"url": "http://203.0.113.59:8080/u/sub"},  # also ends .123.59? no: 113.59
    ])
    prefixes = [r["prefix"] for r in resolved]
    check("duplicate prefixes de-collided to dd, dd-2, dd-3",
          prefixes[:3] == ["dd", "dd-2", "dd-3"], prefixes)
    check("different IPs do not collide", prefixes[3] == "123.59" and prefixes[4] == "113.59", prefixes)
    # Same IP last-octets DO collide -> -2
    resolved2 = sub_merge.resolve_prefixes([
        {"url": "http://107.174.123.59:8080/u/sub"},
        {"url": "http://203.0.113.59:8080/u/sub"},  # wait: 113.59 != 123.59
        {"url": "http://198.51.100.59:8080/u/sub"},
    ])
    check("IP last-octet collision check (113.59 vs 123.59 differ)",
          [r["prefix"] for r in resolved2] == ["123.59", "113.59", "100.59"],
          [r["prefix"] for r in resolved2])


def test_tcp_auto_pick():
    # Occupy 26200, then ask make_server for it: it must NOT crash and
    # must NOT pick a port inside the s-ui range 20390-29023.
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 26200))
    blocker.listen(1)
    try:
        cfg = {"token": "t", "sources": [],
               "listen": "tcp:127.0.0.1:26200"}
        merger = sub_merge.Merger(cfg)
        handler = sub_merge.make_handler(merger, "t", "r")
        server, desc = sub_merge.make_server(cfg, handler)
        port = server.server_address[1]
        check("TCP busy port auto-picked another port", port != 26200, desc)
        check("auto-picked port is outside s-ui range 20390-29023",
              not (20390 <= port <= 29023), desc)
        # 26201 is also inside the s-ui range 20390-29023, so it must be
        # skipped too — auto-pick jumps to the dynamic range.
        check("auto-picked port skips s-ui range to 49152+", port >= 49152, desc)
        server.server_close()
    finally:
        blocker.close()

    # Occupied port inside the reserved range: must skip the whole range.
    blocker2 = socket.socket()
    blocker2.bind(("127.0.0.1", 25900))
    blocker2.listen(1)
    try:
        cfg = {"token": "t", "sources": [],
               "listen": "tcp:127.0.0.1:25900"}
        merger = sub_merge.Merger(cfg)
        handler = sub_merge.make_handler(merger, "t", "r")
        server, desc = sub_merge.make_server(cfg, handler)
        port = server.server_address[1]
        check("reserved 25900 busy -> jumps out of s-ui range, not 25901",
              port >= 49152, desc)
        server.server_close()
    finally:
        blocker2.close()


def test_unix_socket():
    sock = "/tmp/sub-merge-test.sock"
    try:
        os.unlink(sock)
    except FileNotFoundError:
        pass
    cfg = {"token": "test-token-12345678", "sources": [],
           "listen": "unix:%s" % sock}
    merger = sub_merge.Merger(cfg)
    handler = sub_merge.make_handler(merger, "test-token-12345678", "register-12345678")
    server, desc = sub_merge.make_server(cfg, handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        check("unix socket file exists", os.path.exists(sock), desc)
        out = subprocess.run(
            ["curl", "-fsS", "--unix-socket", sock,
             "http://localhost/test-token-12345678/status"],
            capture_output=True, text=True, timeout=5)
        st = json.loads(out.stdout)
        check("unix socket /status answers", out.returncode == 0 and st["total"] == 0, out.stdout[:200])
        check("unix socket listen desc", desc == "unix:%s" % sock, desc)
    finally:
        server.shutdown()
        server.server_close()
        try:
            os.unlink(sock)
        except FileNotFoundError:
            pass


def main():
    test_prefix_derivation()
    test_tcp_auto_pick()
    test_unix_socket()
    failed = [c for c in checks if not c[1]]
    print("%d/%d checks passed" % (len(checks) - len(failed), len(checks)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
