#!/usr/bin/env python3
"""v3.1 tests: auto-registration, tunnel-change update, stale expiry,
unregister, bad URL / wrong token rejection, manual+registered merge,
per-server node selection (include), and agent build_sub_url from a
fake install.env.
No real servers / UUIDs. Run: python3 tests/test_v3.py
"""
import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

checks = []


def check(name, ok, extra=None):
    checks.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + ((" " + str(extra)) if extra is not None and not ok else ""))


def b64(text):
    return base64.b64encode(text.encode()).decode()


# Mock subscription servers: each serves a different set of links.
MOCK_LINKS = {
    26301: ["vless://aaaaaaaa-1111-2222-3333-444444444444@1.1.1.1:443?encryption=none#%3CJ%3E%20VLESS-WS-TLS",
            "hysteria2://s@1.1.1.1:8884?insecure=1#%3CJ%3E%20Hysteria2"],
    26302: ["trojan://pw@2.2.2.2:8890?security=tls#%3CJ%3E%20Trojan-TLS"],
    26303: [],  # serves an empty subscription -> register must reject it
}


def mock_handler(port):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            links = MOCK_LINKS[port]
            body = b64("\n".join(links) + "\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    return H


def serve(port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), mock_handler(port))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def req(method, url, data=None):
    body = json.dumps(data).encode() if data is not None else None
    r = urllib.request.Request(url, data=body, method=method,
                               headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def main():
    for port in (26301, 26302, 26303):
        serve(port)
    tmp = tempfile.mkdtemp(prefix="submerge-v3-")
    cfg_path = os.path.join(tmp, "config.json")
    reg_path = os.path.join(tmp, "registry.json")
    cfg = {"listen": "tcp:127.0.0.1:26300", "cache_ttl": 60, "timeout": 5,
           "token": "public-token-12345678",
           "register_token": "register-secret-87654321",
           "registry_file": reg_path, "stale_seconds": 900,
           "sources": [{"name": "Manual", "url": "http://127.0.0.1:26302/uuid-manual/sub"}]}
    with open(cfg_path, "w") as f:
        json.dump(cfg, f)
    proc = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "sub_merge.py"), "--config", cfg_path],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        base = "http://127.0.0.1:26300/public-token-12345678"
        reg = "http://127.0.0.1:26300/register-secret-87654321"
        for _ in range(50):
            try:
                req("GET", base + "/status")
                break
            except Exception:
                time.sleep(0.1)

        # 1. No registered sources yet: only the manual one merges.
        code, body = req("GET", base + "/status")
        st = json.loads(body)
        check("manual source merges before any registration", st["total"] == 1, st)

        # 2. Register CC (mock 26301) with a name.
        code, body = req("POST", reg + "/register",
                         {"name": "CC", "url": "http://127.0.0.1:26301/uuid-cc/sub"})
        check("register valid source -> 200", code == 200, (code, body))
        j = json.loads(body)
        check("register returns uuid server_id", j.get("server_id") == "uuid:uuid-cc", j)
        code, body = req("GET", base + "/status")
        st = json.loads(body)
        check("registered source merges (manual 1 + CC 2 = 3)", st["total"] == 3, st)
        check("status marks CC as registered",
              any(s["name"] == "CC" and s.get("source") == "registered" for s in st["sources"]), st)

        # 3. Wrong register token -> 403, nothing stored.
        code, body = req("POST", "http://127.0.0.1:26300/wrong-token/register",
                         {"url": "http://127.0.0.1:26302/uuid-x/sub"})
        check("wrong register token -> 403", code == 403, code)

        # 4. Bad URL (not a /sub URL) -> 400.
        code, body = req("POST", reg + "/register", {"url": "https://example.com/nope"})
        check("bad sub URL rejected -> 400", code == 400, (code, body))

        # 5. URL that serves an empty subscription -> 400, not stored.
        code, body = req("POST", reg + "/register",
                         {"url": "http://127.0.0.1:26303/uuid-empty/sub"})
        check("empty subscription rejected -> 400", code == 400, (code, body))
        code, body = req("GET", base + "/status")
        check("empty source not in status",
              not any("uuid-empty" in str(s) for s in json.loads(body)["sources"]))

        # 6. Tunnel-domain change: same UUID, new host -> ONE entry, updated URL.
        #    Point the new host at the same mock server by using a different
        #    path host is irrelevant here: use 127.0.0.1 with a different
        #    port that serves the same links (26301) via a new URL string.
        #    Simulate by re-registering the same UUID from a new domain
        #    that resolves to the same mock: we use 127.0.0.1:26301 again
        #    but with a tunnel-style host via /etc/hosts trick is not
        #    available, so instead re-register with a second mock port
        #    serving the same UUID links: add a mock on 26304.
        MOCK_LINKS[26304] = MOCK_LINKS[26301]
        serve(26304)
        code, body = req("POST", reg + "/register",
                         {"name": "CC", "url": "http://127.0.0.1:26304/uuid-cc/sub"})
        check("re-register same UUID new URL -> 200", code == 200, (code, body))
        code, body = req("GET", base + "/status")
        st = json.loads(body)
        cc = [s for s in st["sources"] if s["name"] == "CC"]
        check("tunnel change updates in place, no duplicate CC", len(cc) == 1, st)
        check("total unchanged after tunnel change", st["total"] == 3, st)

        # 7. Unnamed registered source: prefix auto-derived from URL (IP).
        #    Distinct mock port/link so it is not deduped against Manual.
        MOCK_LINKS[26305] = ["ss://c2hhZG93c29ja3M6cGFzcw@3.3.3.3:9001#%3CJ%3E%20Shadowsocks"]
        serve(26305)
        code, body = req("POST", reg + "/register",
                         {"url": "http://127.0.0.1:26305/uuid-unnamed/sub"})
        check("register unnamed source -> 200", code == 200, (code, body))
        code, body = req("GET", base + "/sub")
        merged = base64.b64decode(body).decode()
        check("unnamed source gets auto prefix [0.1]",
              "[0.1] " in merged or "%5B0.1%5D" in merged, merged)

        # 8. Unregister by UUID.
        code, body = req("POST", reg + "/unregister", {"server_id": "uuid:uuid-unnamed"})
        check("unregister -> 200 removed", code == 200 and json.loads(body).get("removed") is True, body)
        code, body = req("GET", base + "/status")
        check("unregistered source gone from merge", json.loads(body)["total"] == 3)

        # 9. Stale: backdate CC's last_seen in the registry file, restart
        #    is not needed — the merger reads last_seen from memory, so
        #    instead test expiry by editing the file and restarting.
        proc.terminate()
        proc.wait(timeout=5)
        data = json.load(open(reg_path))
        for e in data["sources"]:
            if e["server_id"] == "uuid:uuid-cc":
                e["last_seen"] = time.time() - 3600  # 1h ago, stale_seconds=900
        json.dump(data, open(reg_path, "w"))
        proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "sub_merge.py"), "--config", cfg_path],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(50):
            try:
                req("GET", base + "/status")
                break
            except Exception:
                time.sleep(0.1)
        code, body = req("GET", base + "/status")
        st = json.loads(body)
        check("stale source excluded from merge (only manual 1 left)",
              st["total"] == 1, st)
        check("stale source still shown in status as failed/stale",
              any(s["name"] == "CC" and not s["ok"] and "stale" in s["error"] for s in st["sources"]), st)

        # 10. Agent build_sub_url from a fake install.env.
        env_path = os.path.join(tmp, "install.env")
        with open(env_path, "w") as f:
            f.write('WIZ_UUID=aaaaaaaa-1111-2222-3333-444444444444\n'
                    'WIZ_SUBSCRIBE=yes\nWIZ_ARGO=try\n'
                    'WIZ_ARGO_DOMAIN=age-unsigned-sail-tract.trycloudflare.com\n'
                    'WIZ_SERVER_ADDR=107.174.123.59\nWIZ_NGINX_PORT=8080\n')
        out = subprocess.run(["bash", os.path.join(ROOT, "agent/register.sh"), "build-url"],
                             capture_output=True, text=True,
                             env={**os.environ, "SB_INSTALL_ENV": env_path,
                                  "AGENT_CONF": "/nonexistent.conf"})
        check("agent build-url uses tunnel domain when Argo on",
              out.stdout.strip() == "https://age-unsigned-sail-tract.trycloudflare.com/aaaaaaaa-1111-2222-3333-444444444444/sub/v2rayn",
              out.stdout)
        with open(env_path, "w") as f:
            f.write('WIZ_UUID=bbbbbbbb-1111-2222-3333-444444444444\n'
                    'WIZ_SUBSCRIBE=yes\nWIZ_ARGO=no\nWIZ_ARGO_DOMAIN=\n'
                    'WIZ_SERVER_ADDR=2001:db8::1\nWIZ_NGINX_PORT=8080\n')
        out = subprocess.run(["bash", os.path.join(ROOT, "agent/register.sh"), "build-url"],
                             capture_output=True, text=True,
                             env={**os.environ, "SB_INSTALL_ENV": env_path,
                                  "AGENT_CONF": "/nonexistent.conf"})
        check("agent build-url direct IPv6 brackets",
              out.stdout.strip() == "http://[2001:db8::1]:8080/bbbbbbbb-1111-2222-3333-444444444444/sub/v2rayn",
              out.stdout)

        # 11. Agent register must NOT trust HTTP 200 alone: when the
        # merger's nginx locations are missing, the POST falls through
        # to sing-box's `location /`, which answers "sing-box
        # subscription server" with HTTP 200 — the old code called
        # that "registered" and the server silently never appeared.
        # A mock merger returning that body must fail; one returning
        # {"ok": true} must succeed.
        class RegH(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_POST(self):
                ln = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(ln)
                if self.path.startswith("/good/"):
                    body = b'{"ok": true, "server_id": "uuid:x", "url": "u", "last_count": 3}'
                else:
                    body = b"sing-box subscription server\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        reg_srv = ThreadingHTTPServer(("127.0.0.1", 26306), RegH)
        threading.Thread(target=reg_srv.serve_forever, daemon=True).start()
        with open(env_path, "w") as f:
            f.write('WIZ_UUID=aaaaaaaa-1111-2222-3333-444444444444\n'
                    'WIZ_SUBSCRIBE=yes\nWIZ_ARGO=token\n'
                    'WIZ_ARGO_DOMAIN=dd.corg.cc.cd\n')
        for label, merger_url, want_ok in (
                ("bad", "http://127.0.0.1:26306/bad", False),
                ("good", "http://127.0.0.1:26306/good", True)):
            conf_path = os.path.join(tmp, "agent-%s.conf" % label)
            with open(conf_path, "w") as f:
                f.write('MERGER_URL="%s"\nREGISTER_TOKEN="tok"\nNAME="CC"\nPREFIX=""\n' % merger_url)
            out = subprocess.run(["bash", os.path.join(ROOT, "agent/register.sh")],
                                 capture_output=True, text=True,
                                 env={**os.environ, "SB_INSTALL_ENV": env_path,
                                      "AGENT_CONF": conf_path})
            check("agent register %s merger -> %s" % (
                      label, "ok" if want_ok else "fails"),
                  (out.returncode == 0) == want_ok, out.stdout + out.stderr)
        reg_srv.shutdown()

        # 12. Same-host agent registers via the merger's Unix socket,
        # even when the public merger URL is unreachable from here.
        # (DD, 2026-12-05: curl to its own tunnel URL failed with
        # HTTP 000 on every attempt for 45 min, while the same POST
        # from outside worked — the socket path cannot fail that way.)
        os.makedirs("/run/sub-merge", exist_ok=True)
        sock_path = "/run/sub-merge/sub-merge.sock"
        sock_cfg_path = os.path.join(tmp, "sock-config.json")
        sock_reg_path = os.path.join(tmp, "sock-registry.json")
        sock_cfg = {"listen": "unix:" + sock_path, "cache_ttl": 60,
                    "timeout": 5, "token": "sock-token-12345678",
                    "register_token": "sock-register-87654321",
                    "registry_file": sock_reg_path, "stale_seconds": 900,
                    "sources": []}
        with open(sock_cfg_path, "w") as f:
            json.dump(sock_cfg, f)
        sock_proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "sub_merge.py"),
             "--config", sock_cfg_path],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            for _ in range(50):
                if os.path.exists(sock_path):
                    break
                time.sleep(0.1)
            with open(env_path, "w") as f:
                f.write('WIZ_UUID=aaaaaaaa-1111-2222-3333-444444444444\n'
                        'WIZ_SUBSCRIBE=yes\nWIZ_ARGO=no\n'
                        'WIZ_SERVER_ADDR=127.0.0.1\nWIZ_NGINX_PORT=26301\n')
            sock_conf_path = os.path.join(tmp, "agent-sock.conf")
            with open(sock_conf_path, "w") as f:
                f.write('MERGER_URL="https://dd.corg.cc.cd"\n'
                        'REGISTER_TOKEN="sock-register-87654321"\n'
                        'NAME="DD"\nPREFIX=""\n')
            out = subprocess.run(["bash", os.path.join(ROOT, "agent/register.sh")],
                                 capture_output=True, text=True,
                                 env={**os.environ, "SB_INSTALL_ENV": env_path,
                                      "AGENT_CONF": sock_conf_path,
                                      "SUB_MERGE_SOCK": sock_path})
            check("agent register via local Unix socket -> ok",
                  out.returncode == 0 and "Unix socket" in out.stdout,
                  out.stdout + out.stderr)
            st = subprocess.run(["curl", "-fsS", "--unix-socket", sock_path,
                                 "http://localhost/sock-token-12345678/status"],
                                capture_output=True, text=True)
            check("socket merger shows DD with 2 nodes",
                  json.loads(st.stdout)["total"] == 2, st.stdout)
        finally:
            sock_proc.terminate()
            try:
                sock_proc.wait(timeout=5)
            except Exception:
                pass
            try:
                os.unlink(sock_path)
            except OSError:
                pass

        # 13. Local pre-check passes when the local subscription serves
        # nodes: register proceeds to the merger as before.
        with open(env_path, "w") as f:
            f.write('WIZ_UUID=dddddddd-1111-2222-3333-444444444444\n'
                    'WIZ_SUBSCRIBE=yes\nWIZ_ARGO=no\n'
                    'WIZ_SERVER_ADDR=127.0.0.1\nWIZ_NGINX_PORT=26301\n')
        conf13 = os.path.join(tmp, "agent-13.conf")
        with open(conf13, "w") as f:
            f.write('MERGER_URL="http://127.0.0.1:26300"\n'
                    'REGISTER_TOKEN="register-secret-87654321"\n'
                    'NAME="LocalOK"\nPREFIX=""\n')
        out = subprocess.run(["bash", os.path.join(ROOT, "agent/register.sh")],
                             capture_output=True, text=True,
                             env={**os.environ, "SB_INSTALL_ENV": env_path,
                                  "AGENT_CONF": conf13})
        check("agent register with healthy local subscription -> ok",
              out.returncode == 0 and "registered" in out.stdout,
              out.stdout + out.stderr)

        # 14. Local pre-check fails when the local subscription is empty
        # (mock 26303 serves nothing): register must fail LOCALLY with
        # a local-subscription message and never POST to the merger.
        with open(env_path, "w") as f:
            f.write('WIZ_UUID=cccccccc-1111-2222-3333-444444444444\n'
                    'WIZ_SUBSCRIBE=yes\nWIZ_ARGO=no\n'
                    'WIZ_SERVER_ADDR=127.0.0.1\nWIZ_NGINX_PORT=26303\n')
        out = subprocess.run(["bash", os.path.join(ROOT, "agent/register.sh")],
                             capture_output=True, text=True,
                             env={**os.environ, "SB_INSTALL_ENV": env_path,
                                  "AGENT_CONF": conf13})
        check("agent register with empty local subscription -> fails locally",
              out.returncode != 0 and "本机订阅是空的" in out.stdout + out.stderr,
              out.stdout + out.stderr)
        reg_data = json.load(open(reg_path))
        check("empty local subscription never reached the merger",
              not any(e.get("server_id") == "uuid:cccccccc-1111-2222-3333-444444444444"
                      for e in reg_data["sources"]), reg_data)

        # 15. Bare-subscription fallback: this server's /sub/v2rayn
        # answers only the sing-box root text, but bare /sub serves
        # nodes — the agent reports the bare URL instead.
        class BareH(BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def do_GET(self):
                if self.path.endswith("/sub/v2rayn"):
                    body = b"sing-box subscription server\n"
                else:
                    body = b64("\n".join(MOCK_LINKS[26301]) + "\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        bare_srv = ThreadingHTTPServer(("127.0.0.1", 26307), BareH)
        threading.Thread(target=bare_srv.serve_forever, daemon=True).start()
        with open(env_path, "w") as f:
            f.write('WIZ_UUID=bbbbbbbb-1111-2222-3333-444444444444\n'
                    'WIZ_SUBSCRIBE=yes\nWIZ_ARGO=no\n'
                    'WIZ_SERVER_ADDR=127.0.0.1\nWIZ_NGINX_PORT=26307\n')
        conf15 = os.path.join(tmp, "agent-15.conf")
        with open(conf15, "w") as f:
            f.write('MERGER_URL="http://127.0.0.1:26300"\n'
                    'REGISTER_TOKEN="register-secret-87654321"\n'
                    'NAME="Bare"\nPREFIX=""\n')
        out = subprocess.run(["bash", os.path.join(ROOT, "agent/register.sh")],
                             capture_output=True, text=True,
                             env={**os.environ, "SB_INSTALL_ENV": env_path,
                                  "AGENT_CONF": conf15})
        check("agent register with bare-only local subscription -> ok",
              out.returncode == 0 and "改报" in out.stdout,
              out.stdout + out.stderr)
        reg_data = json.load(open(reg_path))
        bare = [e for e in reg_data["sources"]
                if e.get("server_id") == "uuid:bbbbbbbb-1111-2222-3333-444444444444"]
        check("bare fallback reports the bare /sub URL",
              len(bare) == 1 and bare[0]["url"].endswith("/sub")
              and "/sub/v2rayn" not in bare[0]["url"], bare)
        bare_srv.shutdown()
        # server_close() matters: shutdown() alone leaves the listening
        # socket open with nobody accepting, so the merger's next fetch
        # of this (now dead) source hangs until its 5s timeout instead
        # of failing fast with connection-refused.
        bare_srv.server_close()

        # 16. Per-server node selection (v3.1): the agent sends the
        # names the user picked; the merger merges only those.
        MOCK_LINKS[26308] = [
            "vless://u@10.8.0.1:443?encryption=none#%3CJ%3E%20VLESS-WS-TLS",
            "trojan://pw@10.8.0.2:8890?security=tls#%3CJ%3E%20Trojan-TLS",
            "hysteria2://s@10.8.0.3:8884?insecure=1#%3CJ%3E%20Hysteria2"]
        serve(26308)
        inc_url = "http://127.0.0.1:26308/uuid-inc/sub"
        code, body = req("POST", reg + "/register",
                         {"name": "INC", "url": inc_url,
                          "include": ["<J> VLESS-WS-TLS"]})
        check("register with include -> 200", code == 200, (code, body))
        code, body = req("GET", base + "/status")
        st = json.loads(body)
        inc = [s for s in st["sources"] if s["name"] == "INC"]
        check("include source merges only the picked node (3 + 1 = 4)",
              st["total"] == 4 and len(inc) == 1
              and inc[0]["count"] == 3 and inc[0]["kept"] == 1
              and inc[0]["include"] == ["<J> VLESS-WS-TLS"]
              and inc[0]["missing"] == [], st)
        code, body = req("GET", base + "/sub")
        merged = base64.b64decode(body).decode()
        check("merged sub has the picked node, not the others",
              "10.8.0.1" in merged and "10.8.0.2" not in merged
              and "10.8.0.3" not in merged, merged)

        # Re-register WITHOUT the include key (old agent): the stored
        # selection must survive, not be wiped.
        code, body = req("POST", reg + "/register",
                         {"name": "INC", "url": inc_url})
        check("re-register without include -> 200", code == 200, (code, body))
        code, body = req("GET", base + "/status")
        st = json.loads(body)
        inc = [s for s in st["sources"] if s["name"] == "INC"]
        check("selection survives a re-register without include",
              st["total"] == 4 and inc[0]["include"] == ["<J> VLESS-WS-TLS"], st)

        # Re-register with include [] clears the selection (all nodes).
        code, body = req("POST", reg + "/register",
                         {"name": "INC", "url": inc_url, "include": []})
        code, body = req("GET", base + "/status")
        st = json.loads(body)
        inc = [s for s in st["sources"] if s["name"] == "INC"]
        check("include [] clears the selection (3 + 3 = 6)",
              st["total"] == 6 and inc[0]["include"] == []
              and inc[0]["kept"] == 3, st)

        # A selected name that is gone from the subscription is
        # reported as missing, not silently dropped.
        code, body = req("POST", reg + "/register",
                         {"name": "INC", "url": inc_url,
                          "include": ["<J> VLESS-WS-TLS", "<J> 已删除的节点"]})
        code, body = req("GET", base + "/status")
        st = json.loads(body)
        inc = [s for s in st["sources"] if s["name"] == "INC"]
        check("missing selected name reported in status",
              st["total"] == 4 and inc[0]["kept"] == 1
              and inc[0]["missing"] == ["<J> 已删除的节点"], st)

        # A node added AFTER the selection is NOT auto-included.
        MOCK_LINKS[26308].append(
            "vless://u@10.8.0.4:443?encryption=none#%3CJ%3E%20%E6%96%B0%E5%8D%8F%E8%AE%AE")
        code, body = req("POST", reg + "/register",
                         {"name": "INC", "url": inc_url,
                          "include": ["<J> VLESS-WS-TLS"]})
        code, body = req("GET", base + "/status")
        st = json.loads(body)
        inc = [s for s in st["sources"] if s["name"] == "INC"]
        check("new node stays out until re-picked (count 4, kept 1)",
              st["total"] == 4 and inc[0]["count"] == 4
              and inc[0]["kept"] == 1, st)
        code, body = req("GET", base + "/sub")
        merged = base64.b64decode(body).decode()
        check("new node absent from merged sub",
              "10.8.0.4" not in merged, merged)

        # include must be a list of names.
        code, body = req("POST", reg + "/register",
                         {"name": "INC", "url": inc_url,
                          "include": "<J> VLESS-WS-TLS"})
        check("include as a plain string -> 400", code == 400, (code, body))

        # --list-nodes prints the subscription's node names, numbered.
        out = subprocess.run([sys.executable, os.path.join(ROOT, "sub_merge.py"),
                              "--list-nodes", inc_url],
                             capture_output=True, text=True)
        check("--list-nodes lists numbered names",
              out.returncode == 0 and out.stdout == (
                  "1) <J> VLESS-WS-TLS\n2) <J> Trojan-TLS\n"
                  "3) <J> Hysteria2\n4) <J> 新协议\n"), out.stdout)

        # node_name(): fragment (percent-decoded), vmess ps, no name.
        sys.path.insert(0, ROOT)
        from sub_merge import node_name, _apply_include
        vmess = "vmess://" + b64(json.dumps(
            {"ps": "<J> VMess-WS-TLS", "v": "2"}, ensure_ascii=False))
        check("node_name decodes vmess ps",
              node_name(vmess) == "<J> VMess-WS-TLS", node_name(vmess))
        check("node_name decodes percent-encoded fragment",
              node_name("vless://u@1.1.1.1:443#%3CJ%3E%20VLESS-WS-TLS")
              == "<J> VLESS-WS-TLS")
        check("node_name is empty for a nameless link",
              node_name("trojan://pw@1.1.1.1:443") == "")
        kept, missing = _apply_include(
            ["vless://u@1.1.1.1:443#%3CJ%3E%20A",
             "vless://u@1.1.1.1:444#%3CJ%3E%20B"], ["<J> B"])
        check("_apply_include keeps only the picked name",
              len(kept) == 1 and node_name(kept[0]) == "<J> B"
              and missing == [], (kept, missing))

        # Manual config source with include: filtered the same way.
        from sub_merge import Merger
        m2 = Merger({"cache_ttl": 60, "timeout": 5, "stale_seconds": 900,
                     "registry_file": os.path.join(tmp, "reg2.json"),
                     "sources": [{"name": "M2", "url": inc_url,
                                  "include": ["<J> Trojan-TLS"]}]})
        _, plain2, stats2 = m2.merged()
        check("manual source with include merges only the picked node",
              plain2.count("://") == 1 and "10.8.0.2" in plain2
              and stats2[0]["include"] == ["<J> Trojan-TLS"]
              and stats2[0]["count"] == 4 and stats2[0]["kept"] == 1,
              (plain2, stats2))

        # v3.2/v3.3: homepage (and status page) carry the merger
        # install command as a complete one-liner (no placeholder left
        # for the user to fill in by hand). The agent command is NOT
        # on the page (user decision 2026-12-05): it carries the
        # register token, which stays in the install output only.
        code, body = req("GET", "http://127.0.0.1:26300/")
        home = body.decode("utf-8", "replace")
        check("homepage shows merger install one-liner",
              code == 200 and "bash install.sh --nginx --register-self" in home
              and "github.com/caoj8898-tech/sub-merge/archive" in home,
              home[:400])
        check("homepage has no placeholder left",
              "REGISTER_TOKEN" not in home and "换成" not in home, home[:400])
        check("homepage does NOT show the agent command or register token",
              "install-agent.sh" not in home
              and "register-secret-87654321" not in home, home[:400])
        r = urllib.request.Request(base + "/status",
                                   headers={"Accept": "text/html"})
        with urllib.request.urlopen(r, timeout=5) as resp:
            status_page = resp.read().decode("utf-8", "replace")
        check("status page shows merger command, no agent command",
              "bash install.sh --nginx --register-self" in status_page
              and "install-agent.sh" not in status_page,
              status_page[:400])
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
    failed = [c for c in checks if not c[1]]
    print("%d/%d checks passed" % (len(checks) - len(failed), len(checks)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
