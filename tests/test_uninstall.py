#!/usr/bin/env python3
"""v3.4 tests: the merger uninstall (uninstall.sh, menu option 4,
install.sh --uninstall).

The uninstall removes the merger from a host: the sub-merge.service
unit (stop + disable + delete + daemon-reload), /opt/sub-merge
(code), /etc/sub-merge (config + registry), the `sub` / `sub-merge`
shortcuts, and the merger's nginx locations from the sing-box server
block (then nginx -t and a reload). It does NOT touch the agent:
 /etc/sub-merge-agent.conf, /opt/sub-merge-agent and the agent
service/timer stay exactly as they are.

The uninstall script lives in /opt/sub-merge, so it deletes its
own directory: the success message is printed BEFORE that deletion,
and the deletion is the last step — the script must print its
message and terminate cleanly (exit 0) even though its own file
is gone by then.

Runs against a fake root (temp dir) via the UNINSTALL_* env
overrides — no real system paths are touched.
Run: python3 tests/test_uninstall.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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

    def build_fake_root(tmp):
        """A fake merger install + a fake agent install, all under tmp."""
        fake = {}
        fake["install"] = os.path.join(tmp, "opt", "sub-merge")
        fake["conf"] = os.path.join(tmp, "etc", "sub-merge")
        fake["unit"] = os.path.join(tmp, "etc", "systemd", "system",
                                    "sub-merge.service")
        fake["bin"] = os.path.join(tmp, "usr", "local", "bin")
        fake["ngx"] = os.path.join(tmp, "etc", "nginx", "conf.d",
                                   "sing-box-sub.conf")
        fake["agent_conf"] = os.path.join(tmp, "etc", "sub-merge-agent.conf")
        fake["agent_dir"] = os.path.join(tmp, "opt", "sub-merge-agent")
        fake["agent_unit"] = os.path.join(tmp, "etc", "systemd", "system",
                                          "sub-merge-agent.service")
        for d in (fake["install"], fake["conf"],
                  os.path.dirname(fake["unit"]), fake["bin"],
                  os.path.dirname(fake["ngx"]), fake["agent_dir"]):
            os.makedirs(d, exist_ok=True)
        for name in ("menu.sh", "sub_merge.py", "nginx-apply.sh",
                     "merger-url.sh", "uninstall.sh"):
            shutil.copy(os.path.join(ROOT, name),
                        os.path.join(fake["install"], name))
        with open(os.path.join(fake["conf"], "config.json"), "w") as f:
            json.dump({"token": "tok", "register_token": "reg",
                       "sources": []}, f)
        with open(os.path.join(fake["conf"], "registry.json"), "w") as f:
            json.dump({"sources": []}, f)
        with open(fake["unit"], "w") as f:
            f.write("[Unit]\n")
        os.symlink(os.path.join(fake["install"], "menu.sh"),
                   os.path.join(fake["bin"], "sub"))
        with open(fake["ngx"], "w") as f:
            f.write("server {\n    listen 8080 ssl;\n"
                    "    location / {\n"
                    "        proxy_pass http://127.0.0.1:8080;\n    }\n"
                    "    # sub-merge: proxy through the existing Argo tunnel.\n"
                    "    location = /tok123/sub {\n"
                    "        proxy_pass http://unix:/run/sub-merge/sub-merge.sock;\n"
                    "    }\n}\n")
        with open(fake["agent_conf"], "w") as f:
            f.write('MERGER_URL="https://dd.corg.cc.cd"\n'
                    'REGISTER_TOKEN="reg"\nNAME="CC"\nPREFIX=""\n')
        with open(os.path.join(fake["agent_dir"], "register.sh"), "w") as f:
            f.write("#!/bin/bash\necho agent\n")
        with open(fake["agent_unit"], "w") as f:
            f.write("[Unit]\n")
        return fake

    def fakebin(tmp):
        d = os.path.join(tmp, "fakebin")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "systemctl"), "w") as f:
            f.write("#!/bin/bash\necho \"systemctl $@\" >> %s/systemctl.log\n"
                    "exit 0\n" % tmp)
        with open(os.path.join(d, "nginx"), "w") as f:
            f.write("#!/bin/bash\necho \"nginx $@\" >> %s/nginx.log\n"
                    "exit 0\n" % tmp)
        with open(os.path.join(d, "curl"), "w") as f:
            f.write("#!/bin/bash\n"
                    "echo '{\"version\":\"v3.4 (2026.12.05)\",\"total\":0,\"sources\":[]}'\n"
                    "exit 0\n")
        for name in ("systemctl", "nginx", "curl"):
            os.chmod(os.path.join(d, name), 0o755)
        return d

    def uninstall_env(tmp, fake):
        return dict(os.environ,
                    PATH=fakebin(tmp) + ":" + os.environ["PATH"],
                    UNINSTALL_INSTALL_DIR=fake["install"],
                    UNINSTALL_CONF_DIR=fake["conf"],
                    UNINSTALL_SYSTEMD_UNIT=fake["unit"],
                    UNINSTALL_NGINX_CONF=fake["ngx"],
                    UNINSTALL_BIN_DIR=fake["bin"],
                    UNINSTALL_SYSTEMCTL="systemctl",
                    UNINSTALL_NGINX="nginx")

    def read_log(tmp, name):
        p = os.path.join(tmp, name)
        return open(p).read() if os.path.exists(p) else ""

    def merger_gone(fake):
        return (not os.path.exists(fake["install"])
                and not os.path.exists(fake["conf"])
                and not os.path.exists(fake["unit"])
                and not os.path.lexists(os.path.join(fake["bin"], "sub")))

    def agent_intact(fake):
        return (os.path.exists(fake["agent_conf"])
                and os.path.exists(os.path.join(fake["agent_dir"], "register.sh"))
                and os.path.exists(fake["agent_unit"]))

    def nginx_clean(fake):
        with open(fake["ngx"]) as f:
            text = f.read()
        return ("sub-merge:" not in text and text.rstrip().endswith("}")
                and "location /" in text)

    # --- 1. uninstall.sh directly: exit 0, message printed, merger
    # gone, nginx block removed, agent untouched.
    tmp = tempfile.mkdtemp(prefix="submerge-uninstall-")
    try:
        fake = build_fake_root(tmp)
        env = uninstall_env(tmp, fake)
        out = subprocess.run(["bash", os.path.join(fake["install"], "uninstall.sh")],
                             capture_output=True, text=True, env=env, timeout=60)
        text = out.stdout + out.stderr
        check("uninstall.sh exits 0 and prints the success message",
              out.returncode == 0 and "合并服务已卸载" in text, text[-2000:])
        check("merger files removed (install dir, conf dir, unit, sub link)",
              merger_gone(fake), str(fake))
        check("agent files untouched",
              agent_intact(fake), str(fake))
        check("nginx sub-merge block removed, server block intact",
              nginx_clean(fake), open(fake["ngx"]).read())
        syscalls = read_log(tmp, "systemctl.log")
        check("systemctl stopped + disabled + daemon-reloaded + reloaded nginx",
              "stop sub-merge.service" in syscalls
              and "disable sub-merge.service" in syscalls
              and "daemon-reload" in syscalls
              and "reload nginx" in syscalls, syscalls)
        check("nginx -t ran", "nginx -t" in read_log(tmp, "nginx.log"),
              read_log(tmp, "nginx.log"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # --- 2. menu option 4 with "n": cancels, removes nothing, menu survives.
    tmp = tempfile.mkdtemp(prefix="submerge-uninstall-menu-")
    try:
        fake = build_fake_root(tmp)
        env = dict(uninstall_env(tmp, fake),
                   MENU_CONF=os.path.join(fake["conf"], "config.json"),
                   MENU_INSTALL_DIR=fake["install"],
                   MENU_SOCK="/run/sub-merge/test.sock",
                   MENU_INSTALL_ENV=os.path.join(tmp, "install.env"),
                   MENU_INSTALLER="/nonexistent/installer.sh",
                   MENU_REGISTER_SH="/nonexistent/register.sh")
        with open(os.path.join(tmp, "install.env"), "w") as f:
            f.write("WIZ_UUID='aaaaaaaa-1111-2222-3333-444444444444'\n")
        out = subprocess.run(["bash", os.path.join(ROOT, "menu.sh")],
                             input="4\nn\n0\n", capture_output=True, text=True,
                             env=env, timeout=60)
        text = out.stdout + out.stderr
        check("menu option 4 with 'n' cancels and removes nothing",
              out.returncode == 0 and "已取消" in text
              and os.path.exists(fake["install"])
              and os.path.exists(fake["conf"])
              and os.path.exists(fake["unit"])
              and os.path.lexists(os.path.join(fake["bin"], "sub")),
              text[-2000:])
        check("menu option 4 with 'n' leaves the agent alone",
              agent_intact(fake), text[-2000:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # --- 3. menu option 4 with "y": removes the merger (exec
    # uninstall.sh), menu exits, agent untouched.
    tmp = tempfile.mkdtemp(prefix="submerge-uninstall-menu-y-")
    try:
        fake = build_fake_root(tmp)
        env = dict(uninstall_env(tmp, fake),
                   MENU_CONF=os.path.join(fake["conf"], "config.json"),
                   MENU_INSTALL_DIR=fake["install"],
                   MENU_SOCK="/run/sub-merge/test.sock",
                   MENU_INSTALL_ENV=os.path.join(tmp, "install.env"),
                   MENU_INSTALLER="/nonexistent/installer.sh",
                   MENU_REGISTER_SH="/nonexistent/register.sh")
        with open(os.path.join(tmp, "install.env"), "w") as f:
            f.write("WIZ_UUID='aaaaaaaa-1111-2222-3333-444444444444'\n")
        out = subprocess.run(["bash", os.path.join(ROOT, "menu.sh")],
                             input="4\ny\n", capture_output=True, text=True,
                             env=env, timeout=60)
        text = out.stdout + out.stderr
        check("menu option 4 with 'y' removes the merger and exits 0",
              out.returncode == 0 and "合并服务已卸载" in text
              and merger_gone(fake), text[-2000:])
        check("menu option 4 with 'y' leaves the agent alone",
              agent_intact(fake), text[-2000:])
        check("menu option 4 with 'y' cleans the nginx block",
              nginx_clean(fake), open(fake["ngx"]).read())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # --- 4. install.sh --uninstall: same removal, non-interactive.
    tmp = tempfile.mkdtemp(prefix="submerge-uninstall-install-")
    try:
        fake = build_fake_root(tmp)
        env = uninstall_env(tmp, fake)
        out = subprocess.run(["bash", os.path.join(ROOT, "install.sh"),
                              "--uninstall"],
                             capture_output=True, text=True, env=env,
                             timeout=60)
        text = out.stdout + out.stderr
        check("install.sh --uninstall exits 0 and prints the success message",
              out.returncode == 0 and "合并服务已卸载" in text, text[-2000:])
        check("install.sh --uninstall removes the merger files",
              merger_gone(fake), text[-2000:])
        check("install.sh --uninstall leaves the agent alone",
              agent_intact(fake), text[-2000:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("uninstall: %d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
