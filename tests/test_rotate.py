#!/usr/bin/env python3
"""v3.6 tests: one-click rotate all — the merger side (rotate_pending).

menu option 3 flags every registered source except the local one
(DD) for a credential rotation. The flag lives in the registry
file as rotate_pending (a set of source NAMES, persisted across
restarts). A flagged source gets {"rotate": true} in its next
/register response; its agent rotates locally and re-reports with
a new UUID, which clears the flag. The flag is cleared ONLY by a
report with a DIFFERENT UUID for that name — a re-report with the
SAME UUID leaves the flag set (the agent has not rotated yet).

Runs a real merger on TCP with mock subscription servers.
No real servers / UUIDs. Run: python3 tests/test_rotate.py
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

checks = []


def check(name, ok, extra=None):
    checks.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + ((" " + str(extra)) if extra is not None and not ok else ""))


def b64(text):
    return base64.b64encode(text.encode()).decode()


LINKS = ["vless://aaaaaaaa-1111-2222-3333-444444444444@1.1.1.1:443?encryption=none#%3CJ%3E%20VLESS-WS-TLS",
         "trojan://pw@1.1.1.1:8890?security=tls#%3CJ%3E%20Trojan-WS"]
DD_UUID = "aaaaaaaa-1111-2222-3333-444444444444"
CC_UUID = "bbbbbbbb-1111-2222-3333-444444444444"
CC_UUID_NEW = "bbbbbbbb-9999-8888-7777-666666666666"
ORACLE_UUID = "cccccccc-1111-2222-3333-444444444444"


def mock_handler():
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = b64("\n".join(LINKS) + "\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    return H


def serve(port):
    srv = ThreadingHTTPServer(("127.0.0.1", port), mock_handler())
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
    serve(26401)
    tmp = tempfile.mkdtemp(prefix="submerge-rotate-")
    cfg_path = os.path.join(tmp, "config.json")
    reg_path = os.path.join(tmp, "registry.json")
    cfg = {"listen": "tcp:127.0.0.1:26400", "cache_ttl": 60, "timeout": 5,
           "token": "public-token-12345678",
           "register_token": "register-secret-87654321",
           "registry_file": reg_path, "stale_seconds": 900,
           "sources": []}
    with open(cfg_path, "w") as f:
        json.dump(cfg, f)
    proc = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "sub_merge.py"), "--config", cfg_path],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        reg = "http://127.0.0.1:26400/register-secret-87654321"

        def register(name, uuid):
            return req("POST", reg + "/register",
                       {"name": name,
                        "url": "http://127.0.0.1:26401/%s/sub" % uuid})

        def pending():
            data = json.load(open(reg_path))
            return sorted(data.get("rotate_pending") or [])

        for _ in range(50):
            try:
                req("GET", "http://127.0.0.1:26400/public-token-12345678/status")
                break
            except Exception:
                time.sleep(0.1)

        # Register the three servers.
        for name, uuid in (("DD", DD_UUID), ("CC", CC_UUID),
                           ("Oracle", ORACLE_UUID)):
            code, body = register(name, uuid)
            check("register %s -> 200" % name, code == 200, (code, body))
        check("no rotate_pending before any request",
              pending() == [], pending())

        # --request-rotate-all with DD's UUID flags CC + Oracle only.
        out = subprocess.run(
            [sys.executable, os.path.join(ROOT, "sub_merge.py"),
             "--config", cfg_path, "--request-rotate-all", DD_UUID],
            capture_output=True, text=True, timeout=30)
        check("--request-rotate-all exits 0 and names CC + Oracle",
              out.returncode == 0 and "CC" in out.stdout
              and "Oracle" in out.stdout and "DD" not in out.stdout,
              out.stdout + out.stderr)
        check("registry rotate_pending is [CC, Oracle] (DD excluded)",
              pending() == ["CC", "Oracle"], pending())

        # A flagged source re-reporting with the SAME UUID gets
        # rotate:true; the unflagged local source does not.
        code, body = register("CC", CC_UUID)
        j = json.loads(body)
        check("flagged CC re-report (same UUID) -> rotate:true",
              code == 200 and j.get("rotate") is True, j)
        check("flag survives a same-UUID re-report",
              pending() == ["CC", "Oracle"], pending())
        code, body = register("DD", DD_UUID)
        j = json.loads(body)
        check("unflagged DD re-report -> no rotate key",
              code == 200 and "rotate" not in j, j)
        code, body = register("Oracle", ORACLE_UUID)
        j = json.loads(body)
        check("flagged Oracle re-report (same UUID) -> rotate:true",
              code == 200 and j.get("rotate") is True, j)

        # CC rotates (new UUID) and re-reports: the flag for CC is
        # cleared, the response has no rotate key, and Oracle's
        # flag is untouched.
        code, body = register("CC", CC_UUID_NEW)
        j = json.loads(body)
        check("CC re-report with a NEW UUID -> 200, no rotate key",
              code == 200 and "rotate" not in j, j)
        check("flag for CC cleared after the new-UUID report",
              pending() == ["Oracle"], pending())
        code, body = register("CC", CC_UUID_NEW)
        j = json.loads(body)
        check("CC re-report again (new UUID, flag gone) -> no rotate",
              code == 200 and "rotate" not in j, j)
        check("Oracle flag still set after CC cleared",
              pending() == ["Oracle"], pending())

        # Oracle still flagged: same-UUID re-report still asks for
        # a rotation (the flag is only cleared by a UUID change).
        code, body = register("Oracle", ORACLE_UUID)
        j = json.loads(body)
        check("Oracle same-UUID re-report still -> rotate:true",
              code == 200 and j.get("rotate") is True, j)

        # --request-rotate-all again: DD's old entry (same name, old
        # UUID, still in the registry until pruned) must NOT cause
        # DD to be flagged — the local NAME is excluded.
        out = subprocess.run(
            [sys.executable, os.path.join(ROOT, "sub_merge.py"),
             "--config", cfg_path, "--request-rotate-all", CC_UUID_NEW],
            capture_output=True, text=True, timeout=30)
        check("--request-rotate-all with CC's new UUID flags DD + Oracle, not CC",
              out.returncode == 0 and "DD" in out.stdout
              and "Oracle" in out.stdout and "CC" not in out.stdout,
              out.stdout + out.stderr)
        check("rotate_pending is now [DD, Oracle]",
              pending() == ["DD", "Oracle"], pending())

        # rotate_pending survives a merger restart (it is persisted
        # in the registry file, not just memory).
        proc.terminate()
        proc.wait(timeout=5)
        proc = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "sub_merge.py"),
             "--config", cfg_path],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(50):
            try:
                req("GET", "http://127.0.0.1:26400/public-token-12345678/status")
                break
            except Exception:
                time.sleep(0.1)
        check("rotate_pending survives a restart",
              pending() == ["DD", "Oracle"], pending())
        # ... and the merger still answers rotate:true for a flagged
        # source after the restart.
        code, body = register("DD", DD_UUID)
        j = json.loads(body)
        check("flagged DD re-report after restart -> rotate:true",
              code == 200 and j.get("rotate") is True, j)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    failed = [c for c in checks if not c[1]]
    print("%d/%d checks passed" % (len(checks) - len(failed), len(checks)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
