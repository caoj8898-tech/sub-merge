#!/usr/bin/env python3
"""End-to-end test of install.sh's printed agent one-liner (v3.2).

The merger install must print the agent install as a COMPLETE
one-liner — download + merger URL + register token already filled
in, nothing left to type or replace by hand. The old form printed
`bash agent/install-agent.sh ... [--name <name>]`, which needed the
folder uploaded first AND a placeholder filled in (a placeholder
was once pasted literally).

The test runs the real install.sh (fake systemctl, fake curl, no
--nginx / --register-self) with a pre-seeded config carrying known
tokens, then asserts the printed line is the full one-liner with
those exact values and no placeholder survives anywhere in the
output.

Writes to real system paths (/etc/sub-merge/, /opt/sub-merge/,
/etc/systemd/system/sub-merge.service, /usr/local/bin/sub,
and $DIR/config.json which install.sh creates from the example)
and refuses to run when a real merger install is present.
Restores everything afterwards.
Usage: python3 tests/test_install_merger.py
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN = "tok-test-12345678"
REGISTER_TOKEN = "reg-test-87654321"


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
        print("SKIP: needs root (writes /etc/sub-merge, /opt/sub-merge)")
        return 0
    for p in ("/etc/sub-merge", "/opt/sub-merge",
              "/etc/systemd/system/sub-merge.service",
              "/usr/local/bin/sub", "/usr/local/bin/sub-merge"):
        if os.path.exists(p) or os.path.islink(p):
            print("SKIP: a real merger install exists at %s; refusing to touch it" % p)
            return 0

    tmp = tempfile.mkdtemp(prefix="submerge-install-merger-test-")
    dir_config = os.path.join(ROOT, "config.json")
    dir_config_existed = os.path.exists(dir_config)
    if dir_config_existed:
        with open(dir_config) as f:
            dir_config_old = f.read()
    try:
        # --- fake systemctl + curl in PATH
        fakebin = os.path.join(tmp, "fakebin")
        os.makedirs(fakebin)
        with open(os.path.join(fakebin, "systemctl"), "w") as f:
            f.write("#!/bin/bash\necho \"systemctl $@\" >> %s/systemctl.log\n"
                    "exit 0\n" % tmp)
        with open(os.path.join(fakebin, "curl"), "w") as f:
            f.write("#!/bin/bash\n"
                    "echo '{\"version\":\"v3.2 (2026.12.05)\",\"total\":0,\"sources\":[]}'\n"
                    "exit 0\n")
        for name in ("systemctl", "curl"):
            os.chmod(os.path.join(fakebin, name), 0o755)

        # --- pre-seeded config with known tokens (install.sh never
        # overwrites an existing /etc/sub-merge/config.json, so the
        # printed one-liner must carry exactly these values).
        os.makedirs("/etc/sub-merge", exist_ok=True)
        with open("/etc/sub-merge/config.json", "w") as f:
            json.dump({"token": TOKEN, "register_token": REGISTER_TOKEN,
                       "sources": [],
                       "listen": "unix:/run/sub-merge/sub-merge.sock"}, f)
        with open("/etc/sub-merge/registry.json", "w") as f:
            json.dump({"sources": []}, f)

        env = dict(os.environ, PATH=fakebin + ":" + os.environ["PATH"])
        out = subprocess.run(["bash", "install.sh"], cwd=ROOT,
                             capture_output=True, text=True, env=env,
                             timeout=60)
        text = out.stdout + out.stderr
        check("install.sh exits 0", out.returncode == 0, text[-2000:])

        # The printed agent line, complete on ONE line. It is wrapped
        # in bold yellow (\x1b[1;33m ... \x1b[0m) like the SAVE THESE
        # block, so strip ANSI codes before checking its content.
        agent_lines = [ln for ln in text.splitlines()
                       if "bash agent/install-agent.sh" in ln]
        check("exactly one agent install line is printed",
              len(agent_lines) == 1, text[-2000:])
        line = agent_lines[0] if agent_lines else ""
        plain = re.sub(r"\x1b\[[0-9;]*m", "", line)
        check("agent line is the full one-liner (download + install)",
              plain.startswith("rm -rf /tmp/sub-merge-main && curl -fsSL "
                              "https://github.com/caoj8898-tech/sub-merge/archive/"
                              "refs/heads/main.tar.gz | tar xz -C /tmp && "
                              "cd /tmp/sub-merge-main && "
                              "bash agent/install-agent.sh"),
              line)
        check("agent line carries the real merger URL + register token + --name CC",
              "--merger-url http" in plain
              and ("--register-token %s --name CC" % REGISTER_TOKEN) in plain,
              line)
        check("agent line is bold yellow like the SAVE THESE block",
              line.startswith("\x1b[1;33m") and line.endswith("\x1b[0m"),
              line)
        header_lines = [ln for ln in text.splitlines()
                        if "在其他服务器上装 agent" in ln]
        check("header line is bold green, command stays yellow",
              len(header_lines) == 1
              and header_lines[0].startswith("\x1b[1;32m")
              and header_lines[0].endswith("\x1b[0m"),
              header_lines)
        check("notes below the command are Chinese, not English",
              "各服务器每 5 分钟上报一次" in text
              and "查看已注册的服务器" in text
              and "Servers report every 5 minutes" not in text
              and "Check what is registered" not in text,
              text[-2000:])
        check("the four note lines are bold green",
              all(any(ln.startswith("\x1b[1;32m") and ln.endswith("\x1b[0m")
                      and frag in ln for ln in text.splitlines())
                  for frag in ("这行是给 CC 的", "各服务器每 5 分钟上报一次",
                               "查看已注册的服务器", "管理菜单")),
              text[-2000:])
        check("output explains the Oracle variant",
              "--name Oracle" in text, text[-2000:])
        check("no placeholder survives in the output",
              "[--name <name>]" not in text and "<token above>" not in text
              and "REGISTER_TOKEN" not in text, text[-2000:])
        with open(os.path.join(tmp, "systemctl.log")) as f:
            syscalls = f.read()
        check("service was restarted (not just enabled)",
              "restart sub-merge.service" in syscalls, syscalls)
        check("local check shows Chinese status, not raw JSON",
              "合并节点总数：0" in text and "还没有服务器注册进来" in text
              and '"total":0' not in text, text[-2000:])
        check("menu installed with a `sub` shortcut, old name removed",
              os.path.isfile("/opt/sub-merge/menu.sh")
              and os.path.islink("/usr/local/bin/sub")
              and os.readlink("/usr/local/bin/sub") == "/opt/sub-merge/menu.sh"
              and not os.path.lexists("/usr/local/bin/sub-merge"),
              "menu.sh: %s, link: %s, old link: %s" % (
                  os.path.exists("/opt/sub-merge/menu.sh"),
                  os.readlink("/usr/local/bin/sub")
                  if os.path.islink("/usr/local/bin/sub") else None,
                  os.path.lexists("/usr/local/bin/sub-merge")))
        check("install output mentions the menu shortcut",
              "敲 sub " in text and "换全部凭证" in text, text[-2000:])
    finally:
        shutil.rmtree("/etc/sub-merge", ignore_errors=True)
        shutil.rmtree("/opt/sub-merge", ignore_errors=True)
        try:
            os.unlink("/etc/systemd/system/sub-merge.service")
        except FileNotFoundError:
            pass
        try:
            os.unlink("/usr/local/bin/sub")
        except FileNotFoundError:
            pass
        try:
            os.unlink("/usr/local/bin/sub-merge")
        except FileNotFoundError:
            pass
        if dir_config_existed:
            with open(dir_config, "w") as f:
                f.write(dir_config_old)
        elif os.path.exists(dir_config):
            os.unlink(dir_config)
        shutil.rmtree(tmp, ignore_errors=True)
    print("install-merger: %d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
