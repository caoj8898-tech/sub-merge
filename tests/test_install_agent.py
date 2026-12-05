#!/usr/bin/env python3
"""End-to-end test of agent/install-agent.sh's config handling.

Covers the 2026-12-05 bug: sourcing a pre-existing
/etc/sub-merge-agent.conf overwrote the CLI --merger-url /
--register-token, so a re-run with corrected args silently kept the
OLD (broken) values — on DD this kept a bad merger URL and every
register failed with curl (3) "Bad hostname" no matter how often the
install was re-run with the right args.

The test installs the agent for real (fake systemctl, fake sing-box
installer, mock merger + mock subscription server) with a BAD old
conf in place, then asserts the saved conf carries the GOOD CLI
values and the first register succeeds.

Writes to real system paths (/etc/sub-merge-agent.conf,
/etc/sing-box/, /opt/sub-merge-agent/, /etc/systemd/system/) and
refuses to run when a real sing-box install is present. Restores
any pre-existing agent conf afterwards.
Usage: python3 tests/test_install_agent.py
"""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINKS = ["vless://test-node-1@127.0.0.1:1#node1",
         "trojan://test-node-2@127.0.0.1:2#node2"]
UUID = "aaaaaaaa-1111-2222-3333-444444444444"


def b64(s):
    return base64.b64encode(s.encode()).decode()


def run(cmd, env=None, stdin=None):
    return subprocess.run(cmd, capture_output=True, text=True,
                          env=env, stdin=stdin)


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

    if os.geteuid() != 0:
        print("SKIP: needs root (writes /etc/sub-merge-agent.conf)")
        return 0
    if os.path.exists("/etc/sing-box"):
        print("SKIP: a real /etc/sing-box exists here; refusing to touch it")
        return 0

    tmp = tempfile.mkdtemp(prefix="submerge-install-agent-test-")
    old_conf = None
    conf_path = "/etc/sub-merge-agent.conf"
    include_path = "/etc/sub-merge-agent.include"
    old_include = None
    if os.path.exists(conf_path):
        with open(conf_path) as f:
            old_conf = f.read()
    if os.path.exists(include_path):
        with open(include_path) as f:
            old_include = f.read()
    try:
        # --- mock subscription server: serves node links on every path
        class SubH(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                body = b64("\n".join(LINKS) + "\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        sub_srv = ThreadingHTTPServer(("127.0.0.1", 0), SubH)
        sub_port = sub_srv.server_address[1]
        threading.Thread(target=sub_srv.serve_forever, daemon=True).start()

        # --- fake sing-box install + installer (stubs)
        os.makedirs("/etc/sing-box", exist_ok=True)
        with open("/etc/sing-box/install.env", "w") as f:
            f.write("WIZ_UUID='%s'\nWIZ_SUBSCRIBE='yes'\nWIZ_ARGO='no'\n"
                    "WIZ_SERVER_ADDR='127.0.0.1'\nWIZ_NGINX_PORT='%d'\n"
                    % (UUID, sub_port))
        with open("/etc/sing-box/installer.sh", "w") as f:
            f.write("load_install_env() { . /etc/sing-box/install.env; }\n"
                    "export_list() { touch %s/export_list_ran; }\n"
                    "write_nginx_conf() { touch %s/write_nginx_ran; }\n"
                    "start_nginx_safe() { touch %s/nginx_started; }\n"
                    % (tmp, tmp, tmp))

        # --- fake systemctl in PATH
        fakebin = os.path.join(tmp, "fakebin")
        os.makedirs(fakebin)
        with open(os.path.join(fakebin, "systemctl"), "w") as f:
            f.write("#!/bin/bash\necho \"systemctl $@\" >> %s/systemctl.log\n"
                    "exit 0\n" % tmp)
        os.chmod(os.path.join(fakebin, "systemctl"), 0o755)

        # --- mock merger on TCP
        cfg_path = os.path.join(tmp, "config.json")
        reg_path = os.path.join(tmp, "registry.json")
        cfg = {"listen": "tcp:127.0.0.1:0", "cache_ttl": 60, "timeout": 5,
               "token": "test-token-12345678",
               "register_token": "good-register-token",
               "registry_file": reg_path, "stale_seconds": 900, "sources": []}
        # sub_merge.py takes tcp:HOST:PORT; port 0 is not supported, so
        # pick a free port by binding once.
        import socket
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        merger_port = s.getsockname()[1]
        s.close()
        cfg["listen"] = "tcp:127.0.0.1:%d" % merger_port
        with open(cfg_path, "w") as f:
            json.dump(cfg, f)
        merger = subprocess.Popen(
            [sys.executable, os.path.join(ROOT, "sub_merge.py"),
             "--config", cfg_path],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            for _ in range(50):
                try:
                    r = run(["curl", "-fsS", "http://127.0.0.1:%d/status"
                             % merger_port])
                    if r.returncode == 0:
                        break
                except Exception:
                    pass
                time.sleep(0.1)

            # --- the BAD old conf (as left by an earlier broken install)
            with open(conf_path, "w") as f:
                f.write('MERGER_URL="https://wrong.example.invalid"\n'
                        'REGISTER_TOKEN="placeholder-bad-token"\n'
                        'NAME="Old"\nPREFIX=""\n')

            env = {**os.environ,
                   "PATH": fakebin + ":" + os.environ.get("PATH", "")}
            out = run(["bash", os.path.join(ROOT, "agent/install-agent.sh"),
                       "--merger-url", "http://127.0.0.1:%d" % merger_port,
                       "--register-token", "good-register-token",
                       "--name", "DD"], env=env, stdin=subprocess.DEVNULL)
            check("install-agent exits 0 with good CLI args over a bad old conf",
                  out.returncode == 0, out.stdout + out.stderr)
            saved = open(conf_path).read()
            check("saved conf carries the GOOD merger URL, not the old bad one",
                  'MERGER_URL="http://127.0.0.1:%d"' % merger_port in saved,
                  saved)
            check("saved conf carries the GOOD register token, not the placeholder",
                  'REGISTER_TOKEN="good-register-token"' in saved, saved)
            check("saved conf carries the CLI name",
                  'NAME="DD"' in saved, saved)
            check("install prints the effective merger URL",
                  "merger=http://127.0.0.1:%d" % merger_port in out.stdout,
                  out.stdout)
            check("first register succeeded (no 'Bad hostname', no stale conf)",
                  "Registered." in out.stdout, out.stdout + out.stderr)
            st = run(["curl", "-fsS",
                      "http://127.0.0.1:%d/test-token-12345678/status"
                      % merger_port])
            total = json.loads(st.stdout).get("total") if st.returncode == 0 else None
            check("merger shows the DD source with 2 nodes",
                  total == 2, st.stdout)

            def install(extra_args):
                return run(["bash", os.path.join(ROOT, "agent/install-agent.sh"),
                            "--merger-url", "http://127.0.0.1:%d" % merger_port,
                            "--register-token", "good-register-token",
                            "--name", "DD"] + extra_args,
                           env=env, stdin=subprocess.DEVNULL)

            def reg_include():
                data = json.load(open(reg_path))
                dd = [e for e in data["sources"]
                      if e.get("server_id") == "uuid:" + UUID]
                return dd[0].get("include") if dd else None

            def status_total():
                r = run(["curl", "-fsS",
                         "http://127.0.0.1:%d/test-token-12345678/status"
                         % merger_port])
                return json.loads(r.stdout).get("total") if r.returncode == 0 else None

            # --- v3.1 node selection: --include "1" picks only node1.
            out = install(["--include", "1"])
            check("install with --include 1 exits 0",
                  out.returncode == 0, out.stdout + out.stderr)
            check("rotate.sh installed (v3.4) and executable",
                  os.path.isfile("/opt/sub-merge-agent/rotate.sh")
                  and os.access("/opt/sub-merge-agent/rotate.sh", os.X_OK),
                  "rotate.sh: %s" % os.path.exists("/opt/sub-merge-agent/rotate.sh"))
            check("uninstall-agent.sh installed (v3.5) and executable",
                  os.path.isfile("/opt/sub-merge-agent/uninstall-agent.sh")
                  and os.access("/opt/sub-merge-agent/uninstall-agent.sh", os.X_OK),
                  "uninstall-agent.sh: %s" % os.path.exists("/opt/sub-merge-agent/uninstall-agent.sh"))
            check("include file holds only the picked name",
                  open(include_path).read() == "node1\n",
                  open(include_path).read() if os.path.exists(include_path) else "(missing)")
            check("register reports only the picked node",
                  "只并入已选的 1 个节点" in out.stdout, out.stdout)
            check("merger registry stores include [node1]",
                  reg_include() == ["node1"], reg_include())
            check("merged total drops to 1 with the selection",
                  status_total() == 1, status_total())

            # --- re-run with no --include (non-TTY): keeps the pick.
            out = install([])
            check("re-run without --include keeps the selection",
                  open(include_path).read() == "node1\n"
                  and reg_include() == ["node1"]
                  and status_total() == 1,
                  (open(include_path).read(), reg_include(), status_total()))

            # --- --include "1-2" (range) picks both nodes back.
            out = install(["--include", "1-2"])
            check("install with --include 1-2 exits 0",
                  out.returncode == 0, out.stdout + out.stderr)
            check("range include file holds both names",
                  open(include_path).read() == "node1\nnode2\n",
                  open(include_path).read())
            check("merged total back to 2 with the range",
                  status_total() == 2, status_total())

            # --- --include all clears the selection (empty file).
            out = install(["--include", "all"])
            check("install with --include all exits 0",
                  out.returncode == 0, out.stdout + out.stderr)
            check("include file is empty after --include all",
                  os.path.exists(include_path)
                  and open(include_path).read() == "",
                  open(include_path).read() if os.path.exists(include_path) else "(missing)")
            check("merger registry include cleared",
                  reg_include() == [], reg_include())
            check("merged total stays 2 after clearing",
                  status_total() == 2, status_total())
        finally:
            merger.terminate()
            try:
                merger.wait(timeout=5)
            except Exception:
                pass
        sub_srv.shutdown()
    finally:
        # --- cleanup, restore any pre-existing agent conf
        for p in ["/etc/sing-box/install.env", "/etc/sing-box/installer.sh"]:
            try:
                os.unlink(p)
            except OSError:
                pass
        try:
            os.rmdir("/etc/sing-box")
        except OSError:
            pass
        shutil.rmtree("/opt/sub-merge-agent", ignore_errors=True)
        for p in ["/etc/systemd/system/sub-merge-agent.service",
                  "/etc/systemd/system/sub-merge-agent.timer"]:
            try:
                os.unlink(p)
            except OSError:
                pass
        if old_conf is not None:
            with open(conf_path, "w") as f:
                f.write(old_conf)
        else:
            try:
                os.unlink(conf_path)
            except OSError:
                pass
        if old_include is not None:
            with open(include_path, "w") as f:
                f.write(old_include)
        else:
            try:
                os.unlink(include_path)
            except OSError:
                pass
        shutil.rmtree(tmp, ignore_errors=True)

    print("install-agent: %d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
