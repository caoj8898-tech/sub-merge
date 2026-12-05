#!/usr/bin/env python3
"""End-to-end test of menu.sh (v3.7 management menu).

The menu runs on the merger host: 1 rotates ALL credentials at
once — THIS host's sing-box node credential UUID + Trojan password
(inbounds rewritten, sing-box restarted, subscription + nginx
regenerated) AND the merged link's TOKEN (config rewritten, merger
restarted, nginx re-applied, agent re-registered) — then prints
the NEW merged link and the same terminal QR install.sh prints;
2 shows /status via the Unix socket; 3 rotates this host AND flags
every other registered source (CC, Oracle) for rotation, so they
auto-rotate on their next report (within ~5 minutes); 4 uninstalls
the merger from this host (agent untouched); 0 exits.

The test runs the real menu.sh with a fake systemctl, fake curl,
a fake nginx-apply.sh, a fake sing-box installer (the function
interface rotate_all sources), a fake agent register.sh, a
pre-seeded config and the REAL sub_merge.py (copied into the fake
install dir, so the QR is the real encoder), all behind MENU_*
env overrides — nothing touches a real install.
Usage: python3 tests/test_menu.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OLD_TOKEN = "tok-old-11111111"
REGISTER_TOKEN = "reg-test-22222222"
OLD_UUID = "11111111-2222-3333-4444-555555555555"
OLD_TROJAN = "OldTrojanPass123456"
NEW_TROJAN = "NewTrojanPass123456"
UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
TOKEN_RE = r"[A-Za-z0-9]{32}"
# Canned /status JSON mirroring a real three-server merge (DD 3/3,
# CC 3 nodes with 2 selected, Oracle 4/4) — the menu's status view
# and --format-status must render it as Chinese, like the web page.
CANNED_STATUS = {
    "version": "v3.7 (2026.12.05)", "total": 9,
    "sources": [
        {"name": "DD", "prefix": "DD", "derived_from": "prefix",
         "source": "registered", "hostname": "dedirock-923281648",
         "last_seen_age": 67, "ok": True, "count": 3, "kept": 3,
         "error": "", "include": [], "missing": []},
        {"name": "CC", "prefix": "CC", "derived_from": "name",
         "source": "registered", "hostname": "corg",
         "last_seen_age": 129, "ok": True, "count": 3, "kept": 2,
         "error": "", "include": ["<J> VLESS-WS-TLS", "<J> Trojan-WS"],
         "missing": []},
        {"name": "Oracle", "prefix": "Oracle", "derived_from": "name",
         "source": "registered", "hostname": "oracle",
         "last_seen_age": 45, "ok": True, "count": 4, "kept": 4,
         "error": "", "include": [], "missing": []},
    ]}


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

    tmp = tempfile.mkdtemp(prefix="submerge-menu-test-")
    try:
        fakebin = os.path.join(tmp, "fakebin")
        os.makedirs(fakebin)
        with open(os.path.join(fakebin, "systemctl"), "w") as f:
            f.write("#!/bin/bash\necho \"systemctl $@\" >> %s/systemctl.log\n"
                    "if [ -f %s/systemctl-fail ]; then exit 1; fi\n"
                    "exit 0\n" % (tmp, tmp))
        with open(os.path.join(fakebin, "curl"), "w") as f:
            f.write("#!/bin/bash\necho \"$@\" >> %s/curl.log\n"
                    "echo '%s'\n"
                    "exit 0\n" % (tmp, json.dumps(CANNED_STATUS, ensure_ascii=False)))
        for name in ("systemctl", "curl"):
            os.chmod(os.path.join(fakebin, name), 0o755)

        # Fake install dir: the REAL sub_merge.py (QR encoder) and
        # the REAL merger-url.sh (the menu's merger_host() calls it),
        # plus the REAL uninstall.sh (menu option 4 execs it), and a
        # fake nginx-apply.sh that just logs its arguments.
        fake_install = os.path.join(tmp, "install")
        os.makedirs(fake_install)
        shutil.copy(os.path.join(ROOT, "sub_merge.py"),
                    os.path.join(fake_install, "sub_merge.py"))
        shutil.copy(os.path.join(ROOT, "merger-url.sh"),
                    os.path.join(fake_install, "merger-url.sh"))
        shutil.copy(os.path.join(ROOT, "uninstall.sh"),
                    os.path.join(fake_install, "uninstall.sh"))
        with open(os.path.join(fake_install, "nginx-apply.sh"), "w") as f:
            f.write("#!/bin/bash\necho \"$@\" >> %s/nginx.log\n"
                    "exit 0\n" % tmp)
        os.chmod(os.path.join(fake_install, "nginx-apply.sh"), 0o755)

        conf_path = os.path.join(tmp, "config.json")
        env_path = os.path.join(tmp, "install.env")
        installer_path = os.path.join(tmp, "installer.sh")
        register_path = os.path.join(tmp, "register.sh")

        # Fake sing-box installer: only the function interface
        # rotate_all sources (load/save env, make_uuid, make_password,
        # write_inbound, write_nginx_conf, start_nginx_safe,
        # check_config, svc, sync_firewall, export_list), with every
        # call logged so the test can see what the menu did. It ends
        # with a real `main "$@"` line: if menu.sh failed to strip
        # it, sourcing would run main and the log would show MAIN RAN.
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

        # Fake agent register.sh: logs the install.env UUID it sees,
        # proving it ran after the rotation with the new UUID.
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

        def seed_config():
            with open(conf_path, "w") as f:
                json.dump({"token": OLD_TOKEN,
                           "register_token": REGISTER_TOKEN,
                           "sources": [{"url": "https://example.com/x/sub",
                                        "name": "Keep"}],
                           "listen": "unix:/run/sub-merge/sub-merge.sock"}, f)

        def read_log(name):
            p = os.path.join(tmp, name)
            return open(p).read() if os.path.exists(p) else ""

        def run_menu(stdin_text, conf=conf_path,
                     installer=installer_path, register=register_path):
            env = dict(os.environ,
                       PATH=fakebin + ":" + os.environ["PATH"],
                       MENU_CONF=conf,
                       MENU_INSTALL_DIR=fake_install,
                       MENU_SOCK="/run/sub-merge/test.sock",
                       MENU_INSTALL_ENV=env_path,
                       MENU_INSTALLER=installer,
                       MENU_REGISTER_SH=register)
            return subprocess.run(["bash", os.path.join(ROOT, "menu.sh")],
                                  input=stdin_text, capture_output=True,
                                  text=True, env=env, timeout=60)

        def env_val(key):
            with open(env_path) as f:
                for ln in f:
                    if ln.startswith(key + "="):
                        return ln.strip().split("=", 1)[1].strip("'\"")
            return ""

        def env_uuid():
            return env_val("WIZ_UUID")

        def cfg_token():
            with open(conf_path) as f:
                return json.load(f).get("token")

        # --- 1. rotate all credentials, then exit
        seed_env()
        seed_config()
        out = run_menu("1\n0\n")
        text = out.stdout + out.stderr
        check("menu exits 0 after rotate + exit", out.returncode == 0,
              text[-2000:])
        new_uuid = env_uuid()
        check("install.env UUID changed to a new valid UUID",
              re.fullmatch(UUID_RE, new_uuid) is not None
              and new_uuid != OLD_UUID, new_uuid)
        new_trojan = env_val("TROJAN_PASSWORD")
        check("install.env Trojan password changed to the new one",
              new_trojan == NEW_TROJAN and new_trojan != OLD_TROJAN,
              new_trojan)
        with open(conf_path) as f:
            cfg = json.load(f)
        new_token = cfg.get("token")
        check("merger config token rotated to a new 32-char token",
              re.fullmatch(TOKEN_RE, new_token or "") is not None
              and new_token != OLD_TOKEN
              and new_token != REGISTER_TOKEN, str(new_token))
        check("merger config register token untouched",
              cfg.get("register_token") == REGISTER_TOKEN, str(cfg))
        check("other config fields preserved",
              cfg.get("sources") == [{"url": "https://example.com/x/sub",
                                      "name": "Keep"}]
              and cfg.get("listen") == "unix:/run/sub-merge/sub-merge.sock",
              str(cfg))
        wi = read_log("write-inbound.log")
        wi_lines = [ln.split() for ln in wi.strip().splitlines()] if wi.strip() else []
        check("write_inbound called once per installed protocol, with the new UUID",
              sorted(ln[0] for ln in wi_lines) == ["0", "7", "8"]
              and all(ln[2] == new_uuid for ln in wi_lines), wi)
        check("sing-box was restarted (not reloaded) after a config check",
              "svc restart sing-box" in read_log("svc.log")
              and "svc reload sing-box" not in read_log("svc.log"),
              read_log("svc.log"))
        check("subscription regenerated (export_list ran)",
              os.path.exists(os.path.join(tmp, "export-list.ran")),
              read_log("export.log"))
        check("merger nginx re-applied with the NEW token + register token",
              new_token in read_log("nginx.log")
              and REGISTER_TOKEN in read_log("nginx.log")
              and OLD_TOKEN not in read_log("nginx.log"),
              read_log("nginx.log"))
        check("merger service restarted for the new token",
              "restart sub-merge.service" in read_log("systemctl.log"),
              read_log("systemctl.log"))
        check("agent re-registered with the new UUID",
              ("register %s" % new_uuid) in read_log("register.log"),
              read_log("register.log"))
        check("old and new UUID printed, Trojan rotation noted (no password value)",
              ("旧 UUID: %s" % OLD_UUID) in text
              and ("新 UUID: %s" % new_uuid) in text
              and "Trojan 密码：已轮换" in text
              and NEW_TROJAN not in text and OLD_TROJAN not in text,
              text[-2000:])
        check("rotation steps reported ok",
              "正在重写节点配置... ok" in text
              and "正在重启 sing-box... ok" in text
              and "正在重启合并服务... ok" in text
              and "正在重新刷 nginx 转发... ok" in text
              and "正在重新上报... ok" in text, text[-2000:])
        check("NEW merged link printed (new token, old token gone)",
              ("新总链接：https://test.example.com/%s/sub" % new_token) in text
              and "#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85" in text
              and OLD_TOKEN not in text,
              text[-2000:])
        check("terminal QR printed under the new link",
              "扫码添加订阅" in text and "\x1b[30;107m" in text, text[-500:])
        check("old-link-and-nodes-dead note printed",
              "旧链接、旧节点全部失效" in text, text[-2000:])
        check("installer main line was stripped (main never ran)",
              "MAIN RAN" not in read_log("main.log"), read_log("main.log"))

        # --- 2. rotate with no config: clear error, menu survives, UUID untouched
        seed_env()
        out = run_menu("1\n0\n", conf=os.path.join(tmp, "no-such-config.json"))
        text = out.stdout + out.stderr
        check("missing config gives a clear error, menu survives, UUID untouched",
              "没装合并服务" in text and out.returncode == 0
              and env_uuid() == OLD_UUID, text[-2000:])

        # --- 3. rotate with no installer: clear error, UUID untouched, no re-register
        seed_env()
        seed_config()
        before = read_log("register.log")
        out = run_menu("1\n0\n", installer="/nonexistent/installer.sh")
        text = out.stdout + out.stderr
        check("missing installer gives a clear error, UUID untouched, no re-register",
              "没有找到 sing-box 安装脚本" in text and out.returncode == 0
              and env_uuid() == OLD_UUID
              and read_log("register.log") == before, text[-2000:])

        # --- 4. rotate with a failing config check: error, no re-register,
        # no token rotation, no merger restart, but the merger nginx
        # locations are still restored
        seed_env()
        seed_config()
        open(os.path.join(tmp, "check-fail"), "w").close()
        before_ngx = read_log("nginx.log")
        before_sys = read_log("systemctl.log")
        out = run_menu("1\n0\n")
        text = out.stdout + out.stderr
        check("failing config check aborts the rotation without re-registering",
              ("配置检查失败" in text or "节点凭证轮换失败" in text)
              and out.returncode == 0
              and "register %s" % env_uuid() not in read_log("register.log"),
              text[-2000:])
        check("failing config check leaves the token and merger untouched",
              cfg_token() == OLD_TOKEN
              and read_log("systemctl.log") == before_sys, read_log("systemctl.log"))
        check("merger nginx restored even on rotation failure",
              len(read_log("nginx.log")) > len(before_ngx)
              and OLD_TOKEN in read_log("nginx.log"), read_log("nginx.log"))
        os.unlink(os.path.join(tmp, "check-fail"))

        # --- 4b. rotate with a failing restart: the rotation aborts
        # before the subscription is regenerated or re-registered,
        # but the merger nginx locations are still restored. This is
        # the 2026-12-05 DD bug: a SIGHUP reload silently left the
        # old UUID running, so a restart is required and its exit
        # code must be checked.
        seed_env()
        seed_config()
        for name in ("export-list.ran",):
            p = os.path.join(tmp, name)
            if os.path.exists(p):
                os.unlink(p)
        before_reg = read_log("register.log")
        before_ngx = read_log("nginx.log")
        before_sys = read_log("systemctl.log")
        open(os.path.join(tmp, "svc-fail"), "w").close()
        out = run_menu("1\n0\n")
        text = out.stdout + out.stderr
        check("failing restart aborts before regenerating or re-registering",
              "重启失败" in text
              and not os.path.exists(os.path.join(tmp, "export-list.ran"))
              and read_log("register.log") == before_reg,
              text[-2000:])
        check("failing restart leaves the token and merger untouched",
              cfg_token() == OLD_TOKEN
              and read_log("systemctl.log") == before_sys, read_log("systemctl.log"))
        check("merger nginx restored even on restart failure",
              len(read_log("nginx.log")) > len(before_ngx)
              and OLD_TOKEN in read_log("nginx.log"), read_log("nginx.log"))
        os.unlink(os.path.join(tmp, "svc-fail"))

        # --- 4c. rotate with a failing merger restart: the node
        # credentials are already new (phase A succeeded), but the
        # token is reverted to the old one so the running merger and
        # the nginx locations agree; the old link then serves the
        # new nodes and the failure is reported, not hidden.
        seed_env()
        seed_config()
        before_ngx = read_log("nginx.log")
        open(os.path.join(tmp, "systemctl-fail"), "w").close()
        out = run_menu("1\n0\n")
        text = out.stdout + out.stderr
        check("failing merger restart reverts the token, keeps the new node credentials",
              "订阅密码没换成" in text
              and cfg_token() == OLD_TOKEN
              and env_uuid() != OLD_UUID
              and env_val("TROJAN_PASSWORD") == NEW_TROJAN,
              text[-2000:] + "\n" + str(cfg_token()))
        check("merger nginx restored with the old token after revert",
              len(read_log("nginx.log")) > len(before_ngx)
              and OLD_TOKEN in read_log("nginx.log"), read_log("nginx.log"))
        check("agent still re-registered after the token revert",
              ("register %s" % env_uuid()) in read_log("register.log"),
              read_log("register.log"))
        os.unlink(os.path.join(tmp, "systemctl-fail"))

        # --- 5. status, then exit: Chinese like the web page, not JSON
        seed_config()
        out = run_menu("2\n0\n")
        text = out.stdout + out.stderr
        check("status shows Chinese like the web page",
              "sub-merge 合并订阅状态" in text
              and "合并节点总数：9" in text
              and "已注册服务器：3 台" in text
              and "[DD] DD：3 个节点，上次上报 67 秒前" in text
              and "[CC] CC：已选 2 / 共 3 个节点，上次上报 129 秒前" in text
              and "[Oracle] Oracle：4 个节点，上次上报 45 秒前" in text,
              text[-2000:])
        check("status shows no raw JSON keys",
              '"total"' not in text and "last_seen_age" not in text
              and '"sources"' not in text, text[-2000:])
        with open(os.path.join(tmp, "curl.log")) as f:
            curls = f.read()
        check("status fetched via Unix socket with the token path",
              "--unix-socket" in curls
              and ("/%s/status" % OLD_TOKEN) in curls, curls)

        # --- direct --format-status: stdin JSON -> Chinese text
        fmt = subprocess.run(
            [sys.executable, os.path.join(ROOT, "sub_merge.py"),
             "--format-status"],
            input=json.dumps(CANNED_STATUS, ensure_ascii=False),
            capture_output=True, text=True, timeout=30)
        check("--format-status prints the web page's Chinese lines",
              fmt.returncode == 0
              and "[DD] DD：3 个节点，上次上报 67 秒前" in fmt.stdout
              and "[CC] CC：已选 2 / 共 3 个节点，上次上报 129 秒前" in fmt.stdout,
              fmt.stdout + fmt.stderr)
        fmt = subprocess.run(
            [sys.executable, os.path.join(ROOT, "sub_merge.py"),
             "--format-status"],
            input="not json", capture_output=True, text=True, timeout=30)
        check("--format-status rejects garbage stdin",
              fmt.returncode != 0, fmt.stdout + fmt.stderr)
        fmt = subprocess.run(
            [sys.executable, os.path.join(ROOT, "sub_merge.py"),
             "--format-status"],
            input="{}", capture_output=True, text=True, timeout=30)
        check("--format-status rejects a non-status dict",
              fmt.returncode != 0, fmt.stdout + fmt.stderr)

        # --- 6. invalid choice re-prompts, then exit works
        out = run_menu("9\n0\n")
        text = out.stdout + out.stderr
        check("invalid choice rejected, menu survives",
              "没有这个选项" in text and out.returncode == 0, text[-2000:])
        check("menu option lines are bold yellow, options 1-5 and 0 present",
              all(any(ln.startswith("\x1b[1;33m") and ln.endswith("\x1b[0m")
                      and frag in ln for ln in text.splitlines())
                  for frag in ("1. 换全部凭证", "2. 查看合并状态",
                               "3. 一键换全部服务器凭证", "4. 卸载合并服务",
                               "5. 卸载全部（合并器+agent）", "0. 退出")),
              text[-2000:])
        check("old option labels gone (no 换UUID / 换订阅密码 option)",
              "1. 换UUID" not in text and "1. 换订阅密码" not in text,
              text[-2000:])

        # --- 7. IP-only merger: no tunnel domain -> the new link
        # carries the nginx port (http://IP:8080/...).
        # Rewrite env_path (the fake installer sources this same
        # file) with no WIZ_ARGO_DOMAIN and WIZ_NGINX_PORT=8080,
        # then run option 1 and check the printed link.
        with open(env_path, "w") as f:
            f.write("WIZ_UUID='%s'\n"
                    "TROJAN_PASSWORD=<redacted>\n"
                    "WIZ_NODE_NAME='<J>'\n"
                    "WIZ_SUBSCRIBE='yes'\n"
                    "WIZ_SERVER_ADDR=203.0.113.59\n"
                    "WIZ_NGINX_PORT=8080\n" % OLD_UUID)
        seed_config()
        out = run_menu("1\n0\n")
        text = out.stdout + out.stderr
        ip_token = cfg_token()
        check("IP-only merger: new link carries the nginx port (http://IP:8080)",
              out.returncode == 0
              and ("新总链接：http://203.0.113.59:8080/%s/sub" % ip_token) in text
              and "test.example.com" not in text,
              text[-2000:])

        # --- 8/9. option 3 (one-click rotate all). Seed a registry
        # with DD (this host, under the env's UUID), CC and Oracle.
        def seed_registry():
            with open(os.path.join(tmp, "registry.json"), "w") as f:
                json.dump({"sources": [
                    {"server_id": "uuid:%s" % OLD_UUID, "name": "DD",
                     "uuid": OLD_UUID, "url": "https://dd.example.com/sub",
                     "last_seen": 0, "total_nodes": 3},
                    {"server_id": "uuid:bbbbbbbb-1111-2222-3333-444444444444",
                     "name": "CC",
                     "uuid": "bbbbbbbb-1111-2222-3333-444444444444",
                     "url": "https://cc.example.com/sub",
                     "last_seen": 0, "total_nodes": 3},
                    {"server_id": "uuid:cccccccc-1111-2222-3333-444444444444",
                     "name": "Oracle",
                     "uuid": "cccccccc-1111-2222-3333-444444444444",
                     "url": "https://oracle.example.com/sub",
                     "last_seen": 0, "total_nodes": 4}],
                    "rotate_pending": []}, f)

        def read_registry():
            with open(os.path.join(tmp, "registry.json")) as f:
                return json.load(f)

        # --- 8. option 3 with "n": cancels, rotates nothing,
        # flags nothing.
        seed_env()
        seed_config()
        seed_registry()
        out = run_menu("3\nn\n0\n")
        text = out.stdout + out.stderr
        check("option 3 with 'n' cancels and rotates nothing",
              out.returncode == 0 and "已取消" in text
              and env_uuid() == OLD_UUID and cfg_token() == OLD_TOKEN,
              text[-2000:])
        check("option 3 with 'n' flags nothing",
              read_registry().get("rotate_pending") == [],
              str(read_registry()))

        # --- 9. option 3 with "y": rotates this host (UUID +
        # Trojan + TOKEN) and flags CC + Oracle (not DD).
        seed_env()
        seed_config()
        seed_registry()
        out = run_menu("3\ny\n0\n")
        text = out.stdout + out.stderr
        check("option 3 rotates this host's UUID + Trojan + TOKEN",
              out.returncode == 0
              and re.fullmatch(UUID_RE, env_uuid()) is not None
              and env_uuid() != OLD_UUID
              and re.fullmatch(TOKEN_RE, cfg_token() or "") is not None
              and cfg_token() != OLD_TOKEN,
              text[-2000:])
        reg = read_registry()
        check("option 3 flags CC + Oracle, not DD",
              sorted(reg.get("rotate_pending") or []) == ["CC", "Oracle"],
              str(reg))
        check("option 3 prints the flagged names and the 5-minute note",
              "rotate requested for: CC, Oracle" in text
              and "本机已换好" in text and "5 分钟内" in text,
              text[-2000:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("menu: %d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
