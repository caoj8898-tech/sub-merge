#!/usr/bin/env python3
"""v3.9 release pinning tests: fixed-commit tarball + pin outside the
tarball (release.json), both ends verified.

Why this exists: v3.8 pinned the tarball with a hash stored in
install.sh, which is INSIDE the tarball it pinned — fill the pin,
push again, the hash changes, the pin can never match. v3.9 pins a
fixed commit's tarball, and the pin (commit + sha256) lives in
/etc/sub-merge/release.json on the merger host (host state, never
inside any tarball) and in README.md for the merger one-liner.

Covers: static shape (no PINNED_TARBALL_SHA256, no main.tar.gz in
the verified paths, README one-liner is fixed-commit + verified),
and a real end-to-end run: the real install.sh (fake systemctl /
curl / ss, pre-seeded config) with release env prints the agent
one-liner; that exact line, run against a local HTTP server serving
a fake release tarball, installs (stub agent installer runs);
the same line against tampered bytes fails verification and nothing
is extracted or run; a wrong hash fails the same way; with no pin
recorded the line falls back to the unverified main tarball with a
warning.

Writes to real system paths (/etc/sub-merge/, /opt/sub-merge/,
/etc/systemd/system/sub-merge.service, /usr/local/bin/sub) and
refuses to run when a real merger install is present. Restores
everything afterwards.
Usage: python3 tests/test_v39.py
"""
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN = "tok-test-39393939"
REGISTER_TOKEN = "reg-test-93939393"
COMMIT = "0123456789abcdef" * 2 + "01234567"  # 40 hex


def main():
    passed = failed = 0

    def check(name, ok, detail=""):
        nonlocal passed, failed
        if ok:
            passed += 1
            print("  ok - %s" % name)
        else:
            failed += 1
            print("  FAIL - %s\n%s" % (name, detail))

    # ---------- static shape (no root needed) ----------
    install_text = open(os.path.join(ROOT, "install.sh")).read()
    readme_text = open(os.path.join(ROOT, "README.md")).read()
    merge_text = open(os.path.join(ROOT, "sub_merge.py")).read()
    check("no PINNED_TARBALL_SHA256 defined/used in install.sh (v3.8 self-reference gone)",
          "PINNED_TARBALL_SHA256=" not in install_text
          and "$PINNED_TARBALL_SHA256" not in install_text, "")
    check("install.sh records the pin in release.json (outside the tarball)",
          "release.json" in install_text
          and "write_release_pin" in install_text
          and "read_release_pin" in install_text, "")
    check("install.sh has --set-release to record the pin later",
          "--set-release" in install_text, "")
    check("verified one-liner uses a fixed-commit tarball",
          "archive/${RELEASE_COMMIT}.tar.gz" in install_text, "")
    check("README one-liner is fixed-commit + verified",
          "archive/<COMMIT>.tar.gz" in install_text
          or ("archive/<COMMIT>.tar.gz" in readme_text
              and "sha256sum -c" in readme_text
              and "SUB_MERGE_RELEASE_COMMIT=<COMMIT>" in readme_text
              and "SUB_MERGE_RELEASE_SHA256=<SHA256>" in readme_text),
          "")
    check("README one-liner never downloads main.tar.gz",
          "refs/heads/main.tar.gz" not in readme_text, "")
    check("version is v3.9 everywhere it is printed",
          'VERSION = "v3.9' in merge_text
          and "== sub-merge v3.9 install ==" in install_text
          and "== sub-merge agent v3.9 install ==" in open(
              os.path.join(ROOT, "agent", "install-agent.sh")).read(),
          "")

    # ---------- end-to-end (needs root, no real merger install) ----------
    if os.geteuid() != 0:
        print("SKIP e2e: needs root (writes /etc/sub-merge, /opt/sub-merge)")
        print("v39: %d passed, %d failed" % (passed, failed))
        return 1 if failed else 0
    for p in ("/etc/sub-merge", "/opt/sub-merge",
              "/etc/systemd/system/sub-merge.service",
              "/usr/local/bin/sub", "/usr/local/bin/sub-merge"):
        if os.path.exists(p) or os.path.islink(p):
            print("SKIP e2e: a real merger install exists at %s; refusing to touch it" % p)
            print("v39: %d passed, %d failed" % (passed, failed))
            return 1 if failed else 0

    tmp = tempfile.mkdtemp(prefix="submerge-v39-")
    try:
        # --- fake release tarball: top dir sub-merge-<COMMIT>/,
        # agent/install-agent.sh is a stub that records it ran.
        marker = os.path.join(tmp, "agent-ran.txt")
        build = os.path.join(tmp, "build", "sub-merge-" + COMMIT, "agent")
        os.makedirs(build)
        with open(os.path.join(build, "install-agent.sh"), "w") as f:
            f.write("#!/bin/bash\n"
                    "printf '%s\\n' \"$*\" >> \"$STUB_MARKER\"\n"
                    "echo ran >> \"$STUB_MARKER\"\n"
                    "exit 0\n")
        os.chmod(os.path.join(build, "install-agent.sh"), 0o755)
        tarball = os.path.join(tmp, "release.tar.gz")
        with tarfile.open(tarball, "w:gz") as tf:
            tf.add(os.path.join(tmp, "build", "sub-merge-" + COMMIT),
                   arcname="sub-merge-" + COMMIT)
        good_bytes = open(tarball, "rb").read()
        sha = hashlib.sha256(good_bytes).hexdigest()
        state = {"bytes": good_bytes}

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.endswith("/archive/%s.tar.gz" % COMMIT):
                    body = state["bytes"]
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]

        # --- fake systemctl + curl + ss in PATH
        fakebin = os.path.join(tmp, "fakebin")
        os.makedirs(fakebin)
        with open(os.path.join(fakebin, "systemctl"), "w") as f:
            f.write("#!/bin/bash\nexit 0\n")
        with open(os.path.join(fakebin, "curl"), "w") as f:
            f.write("#!/bin/bash\n"
                    "echo '{\"version\":\"v3.9 (2026.12.06)\",\"total\":0,\"sources\":[]}'\n"
                    "exit 0\n")
        with open(os.path.join(fakebin, "ss"), "w") as f:
            f.write("#!/bin/bash\n"
                    "echo 'LISTEN 0 4096 0.0.0.0:8080 0.0.0.0:* users:((\"nginx\",pid=123,fd=6))'\n"
                    "exit 0\n")
        for name in ("systemctl", "curl", "ss"):
            os.chmod(os.path.join(fakebin, name), 0o755)
        install_env = os.path.join(tmp, "install.env")
        with open(install_env, "w") as f:
            f.write("WIZ_SERVER_ADDR=203.0.113.59\nWIZ_NGINX_PORT=8080\n")
        nginx_conf = os.path.join(tmp, "sing-box-sub.conf")
        with open(nginx_conf, "w") as f:
            f.write("server {\n    listen 8080 ssl;\n}\n")

        def run_install(extra_env=None):
            e = dict(os.environ, PATH=fakebin + ":" + os.environ["PATH"],
                     INSTALL_ENV=install_env,
                     INSTALL_NGINX_CONF=nginx_conf,
                     NGX_CONF=nginx_conf)
            if extra_env:
                e.update(extra_env)
            return subprocess.run(["bash", "install.sh"], cwd=ROOT,
                                  capture_output=True, text=True, env=e,
                                  timeout=60)

        def agent_line(text):
            lines = [ln for ln in text.splitlines()
                     if "bash agent/install-agent.sh" in ln]
            if len(lines) != 1:
                return None, lines
            return re.sub(r"\x1b\[[0-9;]*m", "", lines[0]), lines

        def wipe_release_paths():
            for p in ("/tmp/sub-merge-release", "/tmp/sub-merge-release.tar.gz",
                      "/tmp/sub-merge-main", "/tmp/sub-merge-main.tar.gz"):
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                elif os.path.exists(p):
                    os.unlink(p)
            try:
                os.unlink(marker)
            except FileNotFoundError:
                pass

        # Pre-seeded config with known tokens.
        os.makedirs("/etc/sub-merge", exist_ok=True)
        with open("/etc/sub-merge/config.json", "w") as f:
            json.dump({"token": TOKEN, "register_token": REGISTER_TOKEN,
                       "sources": [],
                       "listen": "unix:/run/sub-merge/sub-merge.sock"}, f)
        with open("/etc/sub-merge/registry.json", "w") as f:
            json.dump({"sources": []}, f)

        # 1. Pinned install: real install.sh with release env prints
        # the pinned agent line; that exact line, run against the
        # local server, installs (stub agent runs).
        out = run_install({"SUB_MERGE_RELEASE_COMMIT": COMMIT,
                           "SUB_MERGE_RELEASE_SHA256": sha})
        text = out.stdout + out.stderr
        check("pinned install exits 0", out.returncode == 0, text[-2000:])
        line, _ = agent_line(text)
        check("pinned install prints exactly one agent line", line is not None,
              text[-2000:])
        check("pinned line carries the fixed commit + sha",
              line is not None
              and ("archive/%s.tar.gz" % COMMIT) in line
              and ("echo '%s  /tmp/sub-merge-release.tar.gz' | sha256sum -c -" % sha) in line,
              line or "")
        check("pinned line has no main.tar.gz",
              line is not None and "refs/heads/main.tar.gz" not in line,
              line or "")
        check("release.json holds the pin (0600)",
              os.path.isfile("/etc/sub-merge/release.json")
              and json.load(open("/etc/sub-merge/release.json")) == {
                  "commit": COMMIT, "sha256": sha}
              and stat.S_IMODE(os.stat("/etc/sub-merge/release.json").st_mode) == 0o600,
              "")
        local_line = line.replace("https://github.com/caoj8898-tech/sub-merge",
                                  "http://127.0.0.1:%d" % port)
        wipe_release_paths()
        env = dict(os.environ, STUB_MARKER=marker)
        r = subprocess.run(["bash", "-c", local_line], capture_output=True,
                           text=True, env=env, timeout=60)
        ran = open(marker).read() if os.path.exists(marker) else ""
        check("pinned line runs clean against the local server",
              r.returncode == 0, r.stdout + r.stderr)
        check("stub agent installer actually ran with the right args",
              "ran" in ran
              and "--merger-url http://203.0.113.59:8080" in ran
              and ("--register-token %s --name CC" % REGISTER_TOKEN) in ran,
              ran)
        check("pinned install extracted the tarball",
              os.path.isfile("/tmp/sub-merge-release/agent/install-agent.sh"),
              "")

        # 2. Tampered bytes, same line: verification fails, nothing
        # is extracted and the stub never runs.
        tampered = bytearray(good_bytes)
        tampered[100] ^= 0xFF
        state["bytes"] = bytes(tampered)
        wipe_release_paths()
        r = subprocess.run(["bash", "-c", local_line], capture_output=True,
                           text=True, env=env, timeout=60)
        check("tampered tarball fails verification (nonzero exit)",
              r.returncode != 0, r.stdout + r.stderr)
        check("tampered tarball: stub agent never ran",
              not os.path.exists(marker), "")
        check("tampered tarball: nothing extracted",
              not os.path.exists("/tmp/sub-merge-release"), "")

        # 3. Wrong hash in the line, good bytes: same failure.
        state["bytes"] = good_bytes
        bad_line = local_line.replace(sha, "0" * 64, 1)
        wipe_release_paths()
        r = subprocess.run(["bash", "-c", bad_line], capture_output=True,
                           text=True, env=env, timeout=60)
        check("wrong hash fails verification (nonzero exit)",
              r.returncode != 0, r.stdout + r.stderr)
        check("wrong hash: stub agent never ran",
              not os.path.exists(marker), "")

        # 4. No pin recorded: the line falls back to the unverified
        # main tarball, with a warning — never silent.
        try:
            os.unlink("/etc/sub-merge/release.json")
        except FileNotFoundError:
            pass
        out = run_install()
        text = out.stdout + out.stderr
        line, _ = agent_line(text)
        check("no pin: install still exits 0", out.returncode == 0,
              text[-2000:])
        check("no pin: line is the unverified main tarball",
              line is not None
              and "refs/heads/main.tar.gz" in line
              and "sha256sum -c" not in line, line or "")
        check("no pin: warning is printed",
              "没有记录发布 pin" in text and "未经校验的 main 包" in text,
              text[-2000:])
        srv.shutdown()
    finally:
        shutil.rmtree("/etc/sub-merge", ignore_errors=True)
        shutil.rmtree("/opt/sub-merge", ignore_errors=True)
        for p in ("/etc/systemd/system/sub-merge.service",
                  "/usr/local/bin/sub", "/usr/local/bin/sub-merge",
                  "/tmp/sub-merge-release", "/tmp/sub-merge-release.tar.gz",
                  "/tmp/sub-merge-main", "/tmp/sub-merge-main.tar.gz"):
            try:
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.unlink(p)
            except FileNotFoundError:
                pass
        shutil.rmtree(tmp, ignore_errors=True)
    print("v39: %d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
