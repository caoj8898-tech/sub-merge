#!/usr/bin/env python3
"""v3.7 tests: agent/rotate.sh + register.sh's rotate trigger.

rotate.sh mirrors menu.sh rotate_all Phase A: new WIZ_UUID via
make_uuid + new TROJAN_PASSWORD via make_password 18, rewrite every
installed protocol's inbound, validate the config, regenerate the
subscription, then a FULL restart of sing-box (a SIGHUP reload does
NOT apply new inbound credentials), then re-register so the merger
sees the new UUID for this name and clears the rotate flag. The
Trojan password value is never printed.

register.sh runs rotate.sh when the merger answers a report with
{"rotate": true} (menu option 3 flagged this server); {"ok": true}
without rotate does not trigger it.

Runs the real scripts with a fake sing-box installer, fake
systemctl, fake register.sh / rotate.sh and (for the trigger) a
mock merger + mock subscription server. No real servers.
Run: python3 tests/test_rotate_agent.py
"""
import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OLD_UUID = "11111111-2222-3333-4444-555555555555"
OLD_TROJAN = "OldTrojanPass123456"
NEW_TROJAN = "NewTrojanPass123456"
UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
LINKS = ["vless://test-node-1@127.0.0.1:1#node1",
         "trojan://test-node-2@127.0.0.1:2#node2"]


def b64(s):
    return base64.b64encode(s.encode()).decode()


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

    tmp = tempfile.mkdtemp(prefix="submerge-rotate-agent-")
    try:
        fakebin = os.path.join(tmp, "fakebin")
        os.makedirs(fakebin)
        with open(os.path.join(fakebin, "systemctl"), "w") as f:
            f.write("#!/bin/bash\necho \"systemctl $@\" >> %s/systemctl.log\n"
                    "if [ -f %s/systemctl-fail ]; then exit 1; fi\n"
                    "exit 0\n" % (tmp, tmp))
        os.chmod(os.path.join(fakebin, "systemctl"), 0o755)

        env_path = os.path.join(tmp, "install.env")
        installer_path = os.path.join(tmp, "installer.sh")
        register_path = os.path.join(tmp, "register.sh")

        installer_src = """#!/bin/bash
TMP="@@TMP@@"
ENV="@@ENV@@"
load_install_env() { . "$ENV"; SELECTED_IDX=(0 7 8); PORT_FOR=([0]=20001 [7]=20002 [8]=20003); return 0; }
make_uuid() { cat /proc/sys/kernel/random/uuid 2>/dev/null || echo "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"; }
make_password() { echo "@@NEWTROJAN@@"; }
save_install_env() { sed -i "s/^WIZ_UUID=.*/WIZ_UUID='$WIZ_UUID'/" "$ENV"; sed -i "s/^TROJAN_PASSWORD=.*/TROJAN_PASSWORD='$TROJAN_PASSWORD'/" "$ENV"; echo "save_install_env $WIZ_UUID $TROJAN_PASSWORD" >> "$TMP/save.log"; }
write_inbound() { echo "$1 $2 $3 $4" >> "$TMP/write-inbound.log"; }
write_nginx_conf() { echo "write_nginx_conf" >> "$TMP/nginx-conf.log"; return 0; }
start_nginx_safe() { echo "start_nginx_safe" >> "$TMP/nginx-conf.log"; return 0; }
check_config() { if [ -f "$TMP/check-fail" ]; then return 1; fi; return 0; }
svc() { echo "svc $@" >> "$TMP/svc.log"; if [ "$1" = "restart" ] && [ -f "$TMP/svc-fail" ]; then return 1; fi; return 0; }
sync_firewall() { echo "sync_firewall" >> "$TMP/svc.log"; return 0; }
export_list() { touch "$TMP/export-list.ran"; echo "export_list" >> "$TMP/export.log"; return 0; }
main() { echo "MAIN RAN" >> "$TMP/main.log"; }
main "$@"
""".replace("@@TMP@@", tmp).replace("@@ENV@@", env_path).replace("@@NEWTROJAN@@", NEW_TROJAN)
        with open(installer_path, "w") as f:
            f.write(installer_src)
        os.chmod(installer_path, 0o755)

        with open(register_path, "w") as f:
            f.write("#!/bin/bash\n"
                    "echo \"register $(grep '^WIZ_UUID=' %s | cut -d= -f2- | tr -d \"'\")\" >> %s/register.log\n"
                    "exit 0\n" % (env_path, tmp))
        os.chmod(register_path, 0o755)

        def seed_env():
            with open(env_path, "w") as f:
                f.write("WIZ_UUID='%s'\n"
                        "TROJAN_PASSWORD='%s'\n"
                        "WIZ_NODE_NAME='<J>'\n"
                        "WIZ_SUBSCRIBE='yes'\n"
                        "WIZ_ARGO_DOMAIN=test.example.com\n"
                        "WIZ_SERVER_ADDR=203.0.113.59\n"
                        "WIZ_NGINX_PORT=35410\n" % (OLD_UUID, OLD_TROJAN))

        def read_log(name):
            p = os.path.join(tmp, name)
            return open(p).read() if os.path.exists(p) else ""

        def env_val(key):
            with open(env_path) as f:
                for ln in f:
                    if ln.startswith(key + "="):
                        return ln.strip().split("=", 1)[1].strip("'\"")
            return ""

        def run_rotate():
            env = dict(os.environ,
                       PATH=fakebin + ":" + os.environ["PATH"],
                       ROTATE_INSTALL_ENV=env_path,
                       ROTATE_INSTALLER=installer_path,
                       ROTATE_REGISTER_SH=register_path,
                       ROTATE_SYSTEMCTL="systemctl")
            return subprocess.run(["bash", os.path.join(ROOT, "agent/rotate.sh")],
                                  capture_output=True, text=True, env=env,
                                  timeout=60)

        # --- 1. rotate succeeds end to end
        seed_env()
        out = run_rotate()
        text = out.stdout + out.stderr
        new_uuid = env_val("WIZ_UUID")
        check("rotate exits 0", out.returncode == 0, text[-2000:])
        check("install.env UUID changed to a new valid UUID",
              re.fullmatch(UUID_RE, new_uuid) is not None
              and new_uuid != OLD_UUID, new_uuid)
        check("install.env Trojan password changed to the new one",
              env_val("TROJAN_PASSWORD") == NEW_TROJAN
              and env_val("TROJAN_PASSWORD") != OLD_TROJAN,
              env_val("TROJAN_PASSWORD"))
        wi = read_log("write-inbound.log")
        wi_lines = [ln.split() for ln in wi.strip().splitlines()] if wi.strip() else []
        check("write_inbound called once per installed protocol, with the new UUID",
              sorted(ln[0] for ln in wi_lines) == ["0", "7", "8"]
              and all(ln[2] == new_uuid for ln in wi_lines), wi)
        check("sing-box was restarted (not reloaded) via systemctl",
              "restart sing-box" in read_log("systemctl.log")
              and "reload sing-box" not in read_log("systemctl.log")
              and "svc restart sing-box" not in read_log("svc.log"),
              read_log("systemctl.log") + read_log("svc.log"))
        check("subscription regenerated (export_list ran)",
              os.path.exists(os.path.join(tmp, "export-list.ran")),
              read_log("export.log"))
        check("agent re-registered with the new UUID",
              ("register %s" % new_uuid) in read_log("register.log"),
              read_log("register.log"))
        check("old UUID printed, new UUID NOT printed (v3.8: the new UUID goes to the journal via the timer), Trojan rotation noted (no password value)",
              ("旧 UUID: %s" % OLD_UUID) in text
              and ("新 UUID: %s" % new_uuid) not in text
              and "新 UUID:" not in text
              and "Trojan 密码：已轮换" in text
              and NEW_TROJAN not in text and OLD_TROJAN not in text,
              text[-2000:])
        check("installer main line was stripped (main never ran)",
              "MAIN RAN" not in read_log("main.log"), read_log("main.log"))

        # --- 2. rotate with a failing config check: aborts before
        # the restart or the re-register (no export_list either).
        seed_env()
        for name in ("export-list.ran",):
            p = os.path.join(tmp, name)
            if os.path.exists(p):
                os.unlink(p)
        before_sys = read_log("systemctl.log")
        before_reg = read_log("register.log")
        open(os.path.join(tmp, "check-fail"), "w").close()
        out = run_rotate()
        text = out.stdout + out.stderr
        check("failing config check aborts the rotation",
              out.returncode != 0
              and "配置检查失败" in text
              and not os.path.exists(os.path.join(tmp, "export-list.ran"))
              and read_log("systemctl.log") == before_sys
              and read_log("register.log") == before_reg,
              text[-2000:])
        os.unlink(os.path.join(tmp, "check-fail"))

        # --- 3. rotate with a failing restart: the subscription was
        # regenerated but the rotation aborts before re-registering.
        seed_env()
        before_reg = read_log("register.log")
        open(os.path.join(tmp, "systemctl-fail"), "w").close()
        out = run_rotate()
        text = out.stdout + out.stderr
        check("failing restart aborts before re-registering",
              out.returncode != 0 and "重启失败" in text
              and read_log("register.log") == before_reg,
              text[-2000:])
        check("failing restart still regenerated the subscription",
              os.path.exists(os.path.join(tmp, "export-list.ran")),
              read_log("export.log"))
        os.unlink(os.path.join(tmp, "systemctl-fail"))

        # --- 4. rotate with no installer: clear error, UUID untouched.
        seed_env()
        env = dict(os.environ,
                   PATH=fakebin + ":" + os.environ["PATH"],
                   ROTATE_INSTALL_ENV=env_path,
                   ROTATE_INSTALLER="/nonexistent/installer.sh",
                   ROTATE_REGISTER_SH=register_path,
                   ROTATE_SYSTEMCTL="systemctl")
        out = subprocess.run(["bash", os.path.join(ROOT, "agent/rotate.sh")],
                             capture_output=True, text=True, env=env,
                             timeout=60)
        check("missing installer gives a clear error, UUID untouched",
              out.returncode != 0 and "没有找到 sing-box 安装脚本" in out.stdout + out.stderr
              and env_val("WIZ_UUID") == OLD_UUID,
              out.stdout + out.stderr)

        # --- 5. register.sh rotate trigger: a mock merger answering
        # {"ok": true, "rotate": true} runs rotate.sh; {"ok": true}
        # alone does not. The mock subscription server makes the
        # local pre-check pass.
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

        class RegH(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                ln = int(self.headers.get("Content-Length") or 0)
                self.rfile.read(ln)
                if self.path.startswith("/rot/"):
                    body = b'{"ok": true, "server_id": "uuid:x", "url": "u", "last_count": 2, "rotate": true}'
                else:
                    body = b'{"ok": true, "server_id": "uuid:x", "url": "u", "last_count": 2}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        reg_srv = ThreadingHTTPServer(("127.0.0.1", 0), RegH)
        reg_port = reg_srv.server_address[1]
        threading.Thread(target=reg_srv.serve_forever, daemon=True).start()
        try:
            fake_rotate = os.path.join(tmp, "fake-rotate.sh")
            with open(fake_rotate, "w") as f:
                f.write("#!/bin/bash\necho \"ROTATE RAN\" >> %s/rotate-trigger.log\n"
                        "exit 0\n" % tmp)
            os.chmod(fake_rotate, 0o755)

            def run_register(merger_url):
                with open(env_path, "w") as f:
                    f.write("WIZ_UUID='%s'\nWIZ_SUBSCRIBE='yes'\n"
                            "WIZ_ARGO='no'\nWIZ_SERVER_ADDR='127.0.0.1'\n"
                            "WIZ_NGINX_PORT='%d'\n" % (OLD_UUID, sub_port))
                conf_path = os.path.join(tmp, "agent.conf")
                with open(conf_path, "w") as f:
                    f.write('MERGER_URL="%s"\nREGISTER_TOKEN="tok"\n'
                            'NAME="CC"\nPREFIX=""\n' % merger_url)
                env = dict(os.environ, SB_INSTALL_ENV=env_path,
                           AGENT_CONF=conf_path,
                           AGENT_INCLUDE_FILE=os.path.join(tmp, "no-include"),
                           ROTATE_SH=fake_rotate)
                return subprocess.run(
                    ["bash", os.path.join(ROOT, "agent/register.sh")],
                    capture_output=True, text=True, env=env, timeout=60)

            out = run_register("http://127.0.0.1:%d/plain" % reg_port)
            check('register {"ok": true} without rotate does not run rotate.sh',
                  out.returncode == 0
                  and not os.path.exists(os.path.join(tmp, "rotate-trigger.log")),
                  out.stdout + out.stderr)
            out = run_register("http://127.0.0.1:%d/rot" % reg_port)
            check('register {"ok": true, "rotate": true} runs rotate.sh',
                  out.returncode == 0
                  and os.path.exists(os.path.join(tmp, "rotate-trigger.log"))
                  and "ROTATE RAN" in read_log("rotate-trigger.log"),
                  out.stdout + out.stderr)
            # Missing rotate.sh: register still succeeds with a
            # warning (the flag stays set on the merger, so the
            # rotation happens once the agent is re-installed).
            if os.path.exists(os.path.join(tmp, "rotate-trigger.log")):
                os.unlink(os.path.join(tmp, "rotate-trigger.log"))
            with open(env_path, "w") as f:
                f.write("WIZ_UUID='%s'\nWIZ_SUBSCRIBE='yes'\n"
                        "WIZ_ARGO='no'\nWIZ_SERVER_ADDR='127.0.0.1'\n"
                        "WIZ_NGINX_PORT='%d'\n" % (OLD_UUID, sub_port))
            conf_path = os.path.join(tmp, "agent.conf")
            with open(conf_path, "w") as f:
                f.write('MERGER_URL="http://127.0.0.1:%d/rot"\n'
                        'REGISTER_TOKEN="tok"\nNAME="CC"\nPREFIX=""\n' % reg_port)
            env = dict(os.environ, SB_INSTALL_ENV=env_path,
                       AGENT_CONF=conf_path,
                       AGENT_INCLUDE_FILE=os.path.join(tmp, "no-include"),
                       ROTATE_SH="/nonexistent/rotate.sh")
            out = subprocess.run(
                ["bash", os.path.join(ROOT, "agent/register.sh")],
                capture_output=True, text=True, env=env, timeout=60)
            check("rotate:true with a missing rotate.sh warns but still exits 0",
                  out.returncode == 0 and "WARNING" in out.stdout + out.stderr
                  and not os.path.exists(os.path.join(tmp, "rotate-trigger.log")),
                  out.stdout + out.stderr)
        finally:
            reg_srv.shutdown()
            sub_srv.shutdown()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("rotate-agent: %d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
