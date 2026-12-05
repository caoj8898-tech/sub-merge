#!/usr/bin/env python3
"""End-to-end test of menu.sh (v3.2 management menu).

The menu runs on the merger host: 1 rotates the client TOKEN
(register token untouched, service restarted, nginx re-applied,
new merged link + the same terminal QR install.sh prints),
2 shows /status via the Unix socket, 0 exits.

The test runs the real menu.sh with a fake systemctl, fake curl,
a fake nginx-apply.sh, a pre-seeded config and the REAL sub_merge.py
(copied into the fake install dir, so the QR is the real encoder),
all behind MENU_* env overrides — nothing touches a real install.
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
# Canned /status JSON mirroring a real three-server merge (DD 3/3,
# CC 3 nodes with 2 selected, Oracle 4/4) — the menu's status view
# and --format-status must render it as Chinese, like the web page.
CANNED_STATUS = {
    "version": "v3.2 (2026.12.05)", "total": 9,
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
                    "exit 0\n" % tmp)
        with open(os.path.join(fakebin, "curl"), "w") as f:
            f.write("#!/bin/bash\necho \"$@\" >> %s/curl.log\n"
                    "echo '%s'\n"
                    "exit 0\n" % (tmp, json.dumps(CANNED_STATUS, ensure_ascii=False)))
        for name in ("systemctl", "curl"):
            os.chmod(os.path.join(fakebin, name), 0o755)

        # Fake install dir: the REAL sub_merge.py (QR encoder) plus a
        # fake nginx-apply.sh that just logs its arguments.
        fake_install = os.path.join(tmp, "install")
        os.makedirs(fake_install)
        shutil.copy(os.path.join(ROOT, "sub_merge.py"),
                    os.path.join(fake_install, "sub_merge.py"))
        with open(os.path.join(fake_install, "nginx-apply.sh"), "w") as f:
            f.write("#!/bin/bash\necho \"$@\" >> %s/nginx.log\n"
                    "exit 0\n" % tmp)
        os.chmod(os.path.join(fake_install, "nginx-apply.sh"), 0o755)

        conf_path = os.path.join(tmp, "config.json")
        env_path = os.path.join(tmp, "install.env")
        with open(env_path, "w") as f:
            f.write("WIZ_ARGO_DOMAIN=test.example.com\n"
                    "WIZ_SERVER_ADDR=203.0.113.59\n"
                    "WIZ_NGINX_PORT=35410\n")

        def seed_config():
            with open(conf_path, "w") as f:
                json.dump({"token": OLD_TOKEN,
                           "register_token": REGISTER_TOKEN,
                           "sources": [{"url": "https://example.com/x/sub",
                                        "name": "Keep"}],
                           "listen": "unix:/run/sub-merge/sub-merge.sock"}, f)

        def run_menu(stdin_text, conf=conf_path):
            env = dict(os.environ,
                       PATH=fakebin + ":" + os.environ["PATH"],
                       MENU_CONF=conf,
                       MENU_INSTALL_DIR=fake_install,
                       MENU_SOCK="/run/sub-merge/test.sock",
                       MENU_INSTALL_ENV=env_path)
            return subprocess.run(["bash", os.path.join(ROOT, "menu.sh")],
                                  input=stdin_text, capture_output=True,
                                  text=True, env=env, timeout=60)

        # --- 1. rotate, then exit
        seed_config()
        out = run_menu("1\n0\n")
        text = out.stdout + out.stderr
        check("menu exits 0 after rotate + exit", out.returncode == 0,
              text[-2000:])
        with open(conf_path) as f:
            cfg = json.load(f)
        new_token = cfg.get("token", "")
        check("config token changed, register token untouched",
              new_token != OLD_TOKEN
              and cfg.get("register_token") == REGISTER_TOKEN, str(cfg))
        check("new token is 32 letters+digits (same format as _random_token)",
              re.fullmatch(r"[A-Za-z0-9]{32}", new_token) is not None,
              new_token)
        check("other config fields preserved",
              cfg.get("sources") == [{"url": "https://example.com/x/sub",
                                      "name": "Keep"}]
              and cfg.get("listen") == "unix:/run/sub-merge/sub-merge.sock",
              str(cfg))
        with open(os.path.join(tmp, "systemctl.log")) as f:
            syscalls = f.read()
        check("service was restarted",
              "restart sub-merge.service" in syscalls, syscalls)
        with open(os.path.join(tmp, "nginx.log")) as f:
            ngx = f.read()
        check("nginx-apply called with the NEW token + register token",
              new_token in ngx and REGISTER_TOKEN in ngx, ngx)
        check("service restart reported ok",
              "正在重启合并服务... ok" in text, text[-2000:])
        check("nginx re-apply reported ok",
              "正在重新刷 nginx 转发... ok" in text, text[-2000:])
        check("new merged link printed",
              ("https://test.example.com/%s/sub" % new_token) in text
              and "#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85" in text,
              text[-2000:])
        check("terminal QR printed under the new link (same rendering as install)",
              "\x1b[30;107m" in text, text[-500:])
        check("old-link-dead note printed",
              "旧链接已失效" in text, text[-2000:])
        check("register token noted as untouched",
              "上报密码没动" in text, text[-2000:])

        # --- 2. status, then exit: Chinese like the web page, not JSON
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

        # --- 3. invalid choice re-prompts, then exit works
        out = run_menu("9\n0\n")
        text = out.stdout + out.stderr
        check("invalid choice rejected, menu survives",
              "没有这个选项" in text and out.returncode == 0, text[-2000:])
        check("menu option lines are bold yellow",
              all(any(ln.startswith("\x1b[1;33m") and ln.endswith("\x1b[0m")
                      and frag in ln for ln in text.splitlines())
                  for frag in ("1. 换订阅密码", "2. 查看合并状态", "0. 退出")),
              text[-2000:])

        # --- 4. rotate with no config: clear error, menu survives
        out = run_menu("1\n0\n", conf=os.path.join(tmp, "no-such-config.json"))
        text = out.stdout + out.stderr
        check("missing config gives a clear error, menu survives",
              "没装合并服务" in text and out.returncode == 0, text[-2000:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("menu: %d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
