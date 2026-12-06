#!/usr/bin/env python3
"""v3.8 security tests: host pinning + stale-gated overwrite, unregister
gate, 0600 registry/config, token redaction in logs, 1MB fetch cap, no
redirects, private-IP rejection, unauthenticated homepage, token
compare via hmac.compare_digest, REGISTER_TOKEN rotation (grace +
agent pickup), per-IP rate limit, 16-source cap, parallel merge
(order preserved), socket 0660 + www-data, handler socket timeout,
and the tarball pin mechanism (static + idiom check).
No real servers / UUIDs. Run: python3 tests/test_v38.py
"""
import base64
import grp
import hashlib
import hmac
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import sub_merge  # noqa: E402

checks = []


def check(name, ok, extra=None):
    checks.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + (
        (" " + str(extra)[:500]) if extra is not None and not ok else ""))


def b64(text):
    return base64.b64encode(text.encode()).decode()


# Mock subscription servers: links differ per UUID so merge order can
# be checked; unknown UUIDs get one default link.
LINKS = {
    "uuid-cc": ["vless://aaaaaaaa-1111-2222-3333-444444444444@10.0.0.1:443?encryption=none#%3CJ%3E%20CC-VLESS",
                "hysteria2://s@10.0.0.1:8884?insecure=1#%3CJ%3E%20CC-Hy2"],
    "uuid-p1": ["trojan://pw1@10.0.0.2:8890?security=tls#%3CJ%3E%20P1-Trojan"],
    "uuid-p2": ["ss://c2hhZG93c29ja3M6cGFzcw@10.0.0.3:9001#%3CJ%3E%20P2-SS"],
    "uuid-rot": ["vless://cccccccc-1111-2222-3333-444444444444@10.0.0.4:443?encryption=none#%3CJ%3E%20ROT-VLESS"],
}
DEFAULT_LINK = ["vless://dddddddd-1111-2222-3333-444444444444@10.0.0.9:443?encryption=none#%3CJ%3E%20Default"]


def mock_sub_handler():
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            parts = [p for p in path.split("/") if p]
            uuid = parts[0] if parts else ""
            if "uuid-big" in uuid:
                body = b"A" * 1000001  # just over the 1MB cap
                self._send(200, body)
                return
            if "uuid-redir" in uuid:
                self.send_response(302)
                self.send_header("Location",
                                 "http://127.0.0.1:26401/uuid-cc/sub")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            links = LINKS.get(uuid, DEFAULT_LINK)
            self._send(200, b64("\n".join(links) + "\n").encode())

        def _send(self, code, body):
            self.send_response(code)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return H


def serve(port, handler):
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def req(method, url, data=None, headers=None):
    body = json.dumps(data).encode() if data is not None else None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    r = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except Exception as e:
        return 0, str(e).encode()


def start_merger(cfg_path):
    proc = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "sub_merge.py"),
         "--config", cfg_path],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return proc


def wait_ready(base, timeout=10):
    for _ in range(int(timeout * 10)):
        try:
            code, _ = req("GET", base + "/status")
            if code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.1)
    return False


def stop_merger(proc):
    proc.terminate()
    try:
        out, _ = proc.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, _ = proc.communicate(timeout=10)
    return out or ""


def write_cfg(tmp, name, token, reg, extra=None, listen=None):
    cfg_path = os.path.join(tmp, name)
    cfg = {"listen": listen or "tcp:127.0.0.1:26400",
           "cache_ttl": 60, "timeout": 5, "token": token,
           "register_token": reg,
           "registry_file": os.path.join(tmp, name + ".registry.json"),
           "stale_seconds": 900, "sources": []}
    if extra:
        cfg.update(extra)
    with open(cfg_path, "w") as f:
        json.dump(cfg, f)
    return cfg_path


def main():
    tmp = tempfile.mkdtemp(prefix="submerge-v38-")
    serve(26401, mock_sub_handler())
    serve(26404, mock_sub_handler())  # same host (127.0.0.1), other port
    captured = []  # merger outputs, for the log-redaction checks

    # ---------- M1: pinning, stale gate, unregister gate, homepage,
    # oversize, redirect, private IP, perms, parallel order ----------
    token1 = "public-token-v38-aaaa1111"
    reg1 = "register-secret-v38-bbbb2222"
    cfg1 = write_cfg(tmp, "c1.json", token1, reg1,
                     listen="tcp:127.0.0.1:26400")
    reg_path1 = os.path.join(tmp, "c1.json.registry.json")
    proc = start_merger(cfg1)
    base = "http://127.0.0.1:26400/" + token1
    reg = "http://127.0.0.1:26400/" + reg1
    try:
        check("M1 starts", wait_ready(base), "merger did not answer")
        # 1. Register CC from 127.0.0.1 (pins host 127.0.0.1).
        code, body = req("POST", reg + "/register",
                         {"name": "CC", "url": "http://127.0.0.1:26401/uuid-cc/sub"})
        check("register CC -> 200", code == 200, (code, body))
        # 2. Impersonation: same UUID, different host (localhost),
        # while the entry is fresh -> refused.
        code, body = req("POST", reg + "/register",
                         {"name": "CC", "url": "http://localhost:26401/uuid-cc/sub"})
        check("impersonation (other host, fresh entry) -> 400",
              code == 400, (code, body))
        code, body = req("GET", base + "/status")
        st = json.loads(body)
        check("impersonation did not change the entry",
              any(s["name"] == "CC" and s["ok"] for s in st["sources"]), st)
        # 3. Same host, different port -> allowed (pin is on host).
        code, body = req("POST", reg + "/register",
                         {"name": "CC", "url": "http://127.0.0.1:26404/uuid-cc/sub"})
        check("same host, other port update -> 200", code == 200, (code, body))
        code, body = req("GET", base + "/status")
        st = json.loads(body)
        check("same-host update keeps one CC entry",
              len([s for s in st["sources"] if s["name"] == "CC"]) == 1, st)
        # 4. Unregister gate: server_id-only on a fresh entry -> 400;
        # wrong-host URL -> 400; matching URL -> 200.
        code, body = req("POST", reg + "/unregister",
                         {"server_id": "uuid:uuid-cc"})
        check("unregister by server_id only (fresh) -> 400",
              code == 400, (code, body))
        code, body = req("POST", reg + "/unregister",
                         {"url": "http://localhost:26401/uuid-cc/sub"})
        check("unregister with wrong-host URL -> 400",
              code == 400, (code, body))
        code, body = req("POST", reg + "/unregister",
                         {"url": "http://127.0.0.1:26404/uuid-cc/sub"})
        check("unregister with matching URL -> 200 removed",
              code == 200 and json.loads(body).get("removed") is True, body)
        # Re-register CC for the remaining M1 checks.
        code, body = req("POST", reg + "/register",
                         {"name": "CC", "url": "http://127.0.0.1:26401/uuid-cc/sub"})
        check("re-register CC -> 200", code == 200, (code, body))
        # 5. Stale gate: backdate last_seen, restart, other host -> 200.
        captured.append(stop_merger(proc))
        data = json.load(open(reg_path1))
        for e in data["sources"]:
            if e["server_id"] == "uuid:uuid-cc":
                e["last_seen"] = time.time() - 3600
        json.dump(data, open(reg_path1, "w"))
        proc = start_merger(cfg1)
        check("M1 restarts after backdate", wait_ready(base))
        code, body = req("POST", reg + "/register",
                         {"name": "CC", "url": "http://localhost:26401/uuid-cc/sub"})
        check("other host after stale -> 200", code == 200, (code, body))
        data = json.load(open(reg_path1))
        cc = [e for e in data["sources"]
              if e["server_id"] == "uuid:uuid-cc"][0]
        check("stale overwrite stored the new host + URL",
              cc.get("host") == "localhost"
              and cc.get("url") == "http://localhost:26401/uuid-cc/sub", cc)
        # 6. Homepage leaks nothing.
        code, body = req("GET", "http://127.0.0.1:26400/")
        check("homepage returns only 'service normal'",
              code == 200 and body == "服务正常\n".encode(), (code, body))
        check("homepage leaks no server name / node count",
              b"CC" not in body and "节点".encode() not in body, body)
        # 7. Oversize subscription rejected.
        code, body = req("POST", reg + "/register",
                         {"name": "BIG", "url": "http://127.0.0.1:26401/uuid-big/sub"})
        check("oversize subscription (>1MB) -> 400", code == 400, (code, body))
        code, body = req("GET", base + "/status")
        check("oversize source not registered",
              not any("uuid-big" in str(s) for s in json.loads(body)["sources"]))
        # 8. Redirect refused.
        code, body = req("POST", reg + "/register",
                         {"name": "REDIR", "url": "http://127.0.0.1:26401/uuid-redir/sub"})
        check("redirecting source -> 400", code == 400, (code, body))
        # 9. Private / reserved hosts refused (no fetch attempted).
        for bad in ("http://192.168.99.99/uuid-priv/sub",
                    "http://169.254.169.254/uuid-meta/sub",
                    "http://10.1.2.3/uuid-priv2/sub"):
            code, body = req("POST", reg + "/register",
                             {"name": "PRIV", "url": bad})
            check("private host rejected: %s" % bad, code == 400, (code, body))
        # 10. Registry file written 0600.
        check("registry.json is 0600 after saves",
              stat.S_IMODE(os.stat(reg_path1).st_mode) == 0o600,
              oct(os.stat(reg_path1).st_mode))
        # 11. Parallel merge keeps source order (CC, P1, P2).
        for name, uuid in (("P1", "uuid-p1"), ("P2", "uuid-p2")):
            code, body = req("POST", reg + "/register",
                             {"name": name,
                              "url": "http://127.0.0.1:26401/%s/sub" % uuid})
            check("register %s -> 200" % name, code == 200, (code, body))
        code, body = req("GET", base + "/sub")
        merged = base64.b64decode(body).decode()
        # Node remarks are URL-encoded in the merged links, so unquote
        # before looking for the [CC]/[P1]/[P2] prefixes.
        plain = urllib.parse.unquote(merged)
        idx_cc = plain.find("[CC]")
        idx_p1 = plain.find("[P1]")
        idx_p2 = plain.find("[P2]")
        check("parallel merge preserves source order (CC < P1 < P2)",
              0 <= idx_cc < idx_p1 < idx_p2, plain)
        check("parallel merge total is 4 links",
              len([ln for ln in merged.splitlines() if "://" in ln]) == 4, merged)
    finally:
        captured.append(stop_merger(proc))

    # 12. Log redaction + startup masking + http warning (M1 output).
    out = "\n".join(captured)
    check("full TOKEN never appears in merger output",
          token1 not in out, out[-2000:])
    check("full REGISTER_TOKEN never appears in merger output",
          reg1 not in out, out[-2000:])
    check("request lines are redacted with ***",
          "***" in out, out[-2000:])
    check("startup log shows only token prefixes",
          (token1[:4] + "...") in out and (reg1[:4] + "...") in out,
          out[-2000:])
    check("http source fetch logs a warning (host only, no URL)",
          "WARNING: fetching source 127.0.0.1 over plain http://" in out,
          out[-2000:])

    # 13. load_config rewrites a CHANGE-ME config as 0600.
    cfg_path = os.path.join(tmp, "c-change.json")
    with open(cfg_path, "w") as f:
        json.dump({"token": "CHANGE-ME-x", "register_token": "CHANGE-ME-y",
                   "sources": [], "registry_file": os.path.join(tmp, "c-change.reg.json")}, f)
    os.chmod(cfg_path, 0o644)
    cfg = sub_merge.load_config(cfg_path)
    check("load_config rewrites config as 0600",
          stat.S_IMODE(os.stat(cfg_path).st_mode) == 0o600,
          oct(os.stat(cfg_path).st_mode))
    check("generated tokens differ",
          cfg["token"] != cfg["register_token"]
          and "CHANGE-ME" not in cfg["token"], cfg["token"])

    # 14. Token compare goes through hmac.compare_digest (in-process).
    calls = []
    orig = hmac.compare_digest

    def recording(a, b):
        calls.append((a, b))
        return orig(a, b)

    sub_merge.hmac.compare_digest = recording
    try:
        m = sub_merge.Merger({"cache_ttl": 60, "timeout": 5,
                              "token": "tok-123", "register_token": "reg-456",
                              "registry_file": os.path.join(tmp, "c14.reg.json")})
        ok, prev = m.check_register_token("wrong-token")
        check("wrong token rejected", ok is False and prev is False)
        check("token compare uses hmac.compare_digest", len(calls) >= 1, calls)
        ok, prev = m.check_register_token("reg-456")
        check("right token accepted", ok is True and prev is False)
    finally:
        sub_merge.hmac.compare_digest = orig

    # 15. Handler socket timeout is 30s (in-process socketpair).
    Handler = sub_merge.make_handler(m, "tok-123", "reg-456")
    h = object.__new__(Handler)
    h.request, peer = socket.socketpair()
    h.client_address = ("127.0.0.1", 1234)
    h.server = None
    try:
        h.setup()
        check("handler socket timeout is 30s",
              h.request.gettimeout() == 30, h.request.gettimeout())
    finally:
        h.request.close()
        peer.close()

    # 16. Unix socket is 0660 + www-data group.
    sock_path = os.path.join(tmp, "sub-merge.sock")
    cfg5 = write_cfg(tmp, "c5.json", "tok-sock", "reg-sock",
                     listen="unix:" + sock_path)
    proc = start_merger(cfg5)
    try:
        for _ in range(50):
            if os.path.exists(sock_path):
                break
            time.sleep(0.1)
        st = os.stat(sock_path)
        check("unix socket is 0660",
              stat.S_IMODE(st.st_mode) == 0o660, oct(st.st_mode))
        check("unix socket group is www-data",
              st.st_gid == grp.getgrnam("www-data").gr_gid, st.st_gid)
    finally:
        stop_merger(proc)

    # 17. Rate limit: 31 rapid registers on a fresh merger -> 429.
    token2 = "public-token-v38-rate1111"
    reg2 = "register-secret-v38-rate2222"
    cfg2 = write_cfg(tmp, "c2.json", token2, reg2,
                     listen="tcp:127.0.0.1:26410")
    proc = start_merger(cfg2)
    base2 = "http://127.0.0.1:26410/" + token2
    reg2url = "http://127.0.0.1:26410/" + reg2
    try:
        check("M2 starts", wait_ready(base2))
        codes = []
        for _ in range(31):
            code, _ = req("POST", reg2url + "/register",
                          {"name": "RL", "url": "http://127.0.0.1:26401/uuid-cc/sub"})
            codes.append(code)
        check("first 30 rapid registers allowed",
              codes[:30] == [200] * 30, codes)
        check("31st rapid register -> 429", codes[30] == 429, codes)
        code, _ = req("GET", base2 + "/status")
        check("GET still works under rate limit", code == 200, code)
    finally:
        stop_merger(proc)

    # 18. Source cap: 16 sources ok, 17th refused.
    token3 = "public-token-v38-cap1111"
    reg3 = "register-secret-v38-cap2222"
    cfg3 = write_cfg(tmp, "c3.json", token3, reg3,
                     listen="tcp:127.0.0.1:26420")
    proc = start_merger(cfg3)
    base3 = "http://127.0.0.1:26420/" + token3
    reg3url = "http://127.0.0.1:26420/" + reg3
    try:
        check("M3 starts", wait_ready(base3))
        codes = []
        for i in range(17):
            code, _ = req("POST", reg3url + "/register",
                          {"name": "S%02d" % i,
                           "url": "http://127.0.0.1:26401/uuid-cap%02d/sub" % i})
            codes.append(code)
        check("first 16 sources accepted",
              codes[:16] == [200] * 16, codes)
        check("17th source -> 400 (cap)", codes[16] == 400, codes)
    finally:
        stop_merger(proc)

    # 19. REGISTER_TOKEN rotation with a 3s grace window.
    new_reg = "register-secret-v38-new3333"
    old_reg = "register-secret-v38-old4444"
    cfg4 = write_cfg(tmp, "c4.json", "public-token-v38-rot1111", new_reg,
                     listen="tcp:127.0.0.1:26430",
                     extra={"previous_register_token": old_reg,
                            "register_token_rotated_at": time.time(),
                            "register_token_grace_seconds": 3})
    proc = start_merger(cfg4)
    base4 = "http://127.0.0.1:26430/public-token-v38-rot1111"
    try:
        check("M4 starts", wait_ready(base4))
        url = "http://127.0.0.1:26401/uuid-rot/sub"
        code, body = req("POST", base4.replace("public-token-v38-rot1111", old_reg) + "/register",
                         {"name": "ROT", "url": url})
        check("old token inside grace -> 200", code == 200, (code, body))
        check("old-token response hands over the new token",
              json.loads(body).get("register_token") == new_reg, body)
        code, body = req("POST", base4.replace("public-token-v38-rot1111", new_reg) + "/register",
                         {"name": "ROT", "url": url})
        check("new token -> 200", code == 200, (code, body))
        check("new-token response does not repeat the token",
              "register_token" not in json.loads(body), body)
        # Header auth also works (new agent shape).
        code, body = req("POST", "http://127.0.0.1:26430/register",
                         {"name": "ROT", "url": url},
                         headers={"X-Register-Token": new_reg})
        check("header auth on bare /register -> 200", code == 200, (code, body))
        code, body = req("POST", "http://127.0.0.1:26430/register",
                         {"name": "ROT", "url": url},
                         headers={"X-Register-Token": "wrong-token"})
        check("wrong header token -> 403", code == 403, (code, body))
        time.sleep(4)  # grace (3s) expires
        code, body = req("POST", base4.replace("public-token-v38-rot1111", old_reg) + "/register",
                         {"name": "ROT", "url": url})
        check("old token after grace -> 403", code == 403, (code, body))
        code, body = req("POST", base4.replace("public-token-v38-rot1111", new_reg) + "/register",
                         {"name": "ROT", "url": url})
        check("new token still works after grace", code == 200, (code, body))
    finally:
        stop_merger(proc)

    # 20. Agent picks up the new token (real register.sh, mock merger
    # + mock local nginx).
    mock_seen = {}

    class MergerMock(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(length)
            mock_seen["path"] = self.path
            mock_seen["token_header"] = self.headers.get("X-Register-Token")
            body = json.dumps({"ok": True, "server_id": "uuid:agent-uuid",
                               "url": "http://127.0.0.1:26402/agent-uuid/sub/v2rayn",
                               "last_count": 1,
                               "register_token": "register-secret-v38-agent5555"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class NginxMock(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b64("\n".join(LINKS["uuid-cc"]) + "\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    serve(26402, NginxMock)
    serve(26403, MergerMock)
    agent_env = os.path.join(tmp, "install.env")
    with open(agent_env, "w") as f:
        f.write("WIZ_UUID=agent-uuid\nWIZ_SUBSCRIBE='yes'\nWIZ_ARGO=''\n"
                "WIZ_ARGO_DOMAIN=''\nWIZ_SERVER_ADDR=127.0.0.1\n"
                "WIZ_NGINX_PORT=26402\n")
    agent_conf = os.path.join(tmp, "agent.conf")
    with open(agent_conf, "w") as f:
        f.write('MERGER_URL="http://127.0.0.1:26403"\n'
                'REGISTER_TOKEN="register-secret-v38-agent-old6666"\n'
                'NAME="AgentTest"\nPREFIX=""\n')
    os.chmod(agent_conf, 0o600)
    env = dict(os.environ)
    env.update({"SB_INSTALL_ENV": agent_env, "AGENT_CONF": agent_conf,
                "AGENT_INCLUDE_FILE": os.path.join(tmp, "no-include"),
                "ROTATE_SH": "/nonexistent/rotate.sh",
                "SUB_MERGE_SOCK": "/nonexistent.sock"})
    out = subprocess.run(["bash", os.path.join(ROOT, "agent", "register.sh")],
                         capture_output=True, text=True, env=env, timeout=30)
    text = out.stdout + out.stderr
    check("agent register.sh exits 0", out.returncode == 0, text[-2000:])
    check("agent posted to bare /register (no token in URL)",
          mock_seen.get("path") == "/register", mock_seen)
    check("agent sent the old token in the header",
          mock_seen.get("token_header") == "register-secret-v38-agent-old6666",
          mock_seen)
    conf_text = open(agent_conf).read()
    check("agent conf updated to the new token",
          'REGISTER_TOKEN="register-secret-v38-agent5555"' in conf_text,
          conf_text)
    check("agent conf kept merger URL + name",
          'MERGER_URL="http://127.0.0.1:26403"' in conf_text
          and 'NAME="AgentTest"' in conf_text, conf_text)
    check("agent conf stays 0600",
          stat.S_IMODE(os.stat(agent_conf).st_mode) == 0o600,
          oct(os.stat(agent_conf).st_mode))
    out_path = "/tmp/sub-merge-register.out"
    if os.path.exists(out_path):
        check("register response file is 0600",
              stat.S_IMODE(os.stat(out_path).st_mode) == 0o600,
              oct(os.stat(out_path).st_mode))

    # 21. Tarball pin mechanism, v3.9 shape (install.sh): the v3.8
    # self-reference is gone — no PINNED_TARBALL_SHA256 anywhere in
    # the installer, the verified one-liner downloads a fixed
    # commit's tarball, and the pin lives in release.json (host
    # state, outside the tarball). The sha256sum -c idiom itself is
    # unchanged; the full end-to-end behaviour is in test_v39.py.
    install_text = open(os.path.join(ROOT, "install.sh")).read()
    check("install.sh defines/uses no PINNED_TARBALL_SHA256 (v3.8 self-reference removed)",
          "PINNED_TARBALL_SHA256=" not in install_text
          and "$PINNED_TARBALL_SHA256" not in install_text, "")
    check("verified one-liner downloads a fixed-commit tarball, pin in release.json",
          "archive/${RELEASE_COMMIT}.tar.gz" in install_text
          and "release.json" in install_text
          and "sha256sum -c" in install_text, "")
    pin_file = os.path.join(tmp, "pin.bin")
    with open(pin_file, "wb") as f:
        f.write(b"sub-merge-v3.8-test")
    digest = hashlib.sha256(open(pin_file, "rb").read()).hexdigest()
    good = subprocess.run(
        "echo '%s  %s' | sha256sum -c -" % (digest, pin_file),
        shell=True, capture_output=True, text=True)
    bad = subprocess.run(
        "echo '%s  %s' | sha256sum -c -" % ("0" * 64, pin_file),
        shell=True, capture_output=True, text=True)
    check("sha256 check passes for the right hash", good.returncode == 0,
          good.stdout + good.stderr)
    check("sha256 check fails for a wrong hash", bad.returncode != 0,
          bad.stdout + bad.stderr)

    passed = sum(1 for _, ok in checks if ok)
    failed = len(checks) - passed
    print("---- %d passed, %d failed ----" % (passed, failed))
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
