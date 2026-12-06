#!/usr/bin/env python3
"""End-to-end test of install.sh's printed agent one-liner (v3.7).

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
output. Also covers the v3.4 IP+port URL form (no tunnel domain
-> http://IP:8080, the nginx port) and the automatic TCP fallback
(nginx unusable -> direct TCP on a free port from 18080), plus
install.sh --uninstall.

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
import stat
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
                    "# Simulate sub_merge.py generating real tokens on first\n"
                    "# start (load_config): on \"restart sub-merge.service\",\n"
                    "# replace any CHANGE-ME token/register_token in\n"
                    "# /etc/sub-merge/config.json with fixed generated\n"
                    "# values (deterministic for tests).\n"
                    "if [ \"$1\" = \"restart\" ] && [ \"$2\" = \"sub-merge.service\" ]; then\n"
                    "  python3 %s/gen-tokens.py\n"
                    "fi\n"
                    "exit 0\n" % (tmp, tmp))
        with open(os.path.join(tmp, "gen-tokens.py"), "w") as f:
            f.write("import json\n"
                    "p = '/etc/sub-merge/config.json'\n"
                    "try:\n"
                    "    c = json.load(open(p))\n"
                    "except Exception:\n"
                    "    raise SystemExit(0)\n"
                    "changed = False\n"
                    "if not c.get('token') or 'CHANGE-ME' in str(c.get('token')):\n"
                    "    c['token'] = 'gen-token-11111111'; changed = True\n"
                    "if not c.get('register_token') or 'CHANGE-ME' in str(c.get('register_token')):\n"
                    "    c['register_token'] = 'gen-reg-22222222'; changed = True\n"
                    "if changed:\n"
                    "    json.dump(c, open(p, 'w'), indent=2)\n")
        with open(os.path.join(fakebin, "curl"), "w") as f:
            f.write("#!/bin/bash\n"
                    "echo '{\"version\":\"v3.7 (2026.12.05)\",\"total\":0,\"sources\":[]}'\n"
                    "exit 0\n")
        # Fake ss, mode-controlled by tmp/ss-mode: "nginx" reports
        # nginx listening on 8080 (nginx usable); "other" reports
        # another program on 8080 (nginx NOT usable); "none" reports
        # nothing listening (nginx NOT usable). install.sh's
        # nginx_usable() and pick_free_port() both read `ss -tlnp`
        # / `ss -tln`, so one fake covers both; 18080 is free in
        # every mode (it never appears in the output).
        with open(os.path.join(fakebin, "ss"), "w") as f:
            f.write("#!/bin/bash\n"
                    "mode=\"$(cat %s/ss-mode 2>/dev/null || echo nginx)\"\n"
                    "if [ \"$mode\" = \"nginx\" ]; then\n"
                    "  echo 'LISTEN 0 4096 0.0.0.0:8080 0.0.0.0:* users:((\"nginx\",pid=123,fd=6))'\n"
                    "elif [ \"$mode\" = \"other\" ]; then\n"
                    "  echo 'LISTEN 0 4096 0.0.0.0:8080 0.0.0.0:* users:((\"python3\",pid=456,fd=6))'\n"
                    "fi\n"
                    "exit 0\n" % tmp)
        for name in ("systemctl", "curl", "ss"):
            os.chmod(os.path.join(fakebin, name), 0o755)
        with open(os.path.join(tmp, "ss-mode"), "w") as f:
            f.write("nginx\n")

        # Fake install.env (no tunnel domain, so the URL is the
        # IP+port form) and fake nginx conf (exists, so nginx can
        # be usable). WIZ_SERVER_ADDR pins the IP merger-url.sh
        # uses, so the expected URLs are deterministic.
        install_env = os.path.join(tmp, "install.env")
        with open(install_env, "w") as f:
            f.write("WIZ_SERVER_ADDR=203.0.113.59\n"
                    "WIZ_NGINX_PORT=8080\n")
        nginx_conf = os.path.join(tmp, "sing-box-sub.conf")
        with open(nginx_conf, "w") as f:
            f.write("server {\n    listen 8080 ssl;\n}\n")

        def reset_config():
            """Restore the pre-seeded config (unix listen, known tokens)."""
            with open("/etc/sub-merge/config.json", "w") as f:
                json.dump({"token": TOKEN, "register_token": REGISTER_TOKEN,
                           "sources": [],
                           "listen": "unix:/run/sub-merge/sub-merge.sock"}, f)
            try:
                os.unlink("/etc/sub-merge/release.json")
            except FileNotFoundError:
                pass

        def read_config():
            with open("/etc/sub-merge/config.json") as f:
                return json.load(f)

        def set_ss(mode):
            with open(os.path.join(tmp, "ss-mode"), "w") as f:
                f.write(mode + "\n")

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

        out = run_install()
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
              plain.startswith("rm -rf /tmp/sub-merge-main "
                              "/tmp/sub-merge-main.tar.gz && curl -fsSL "
                              "https://github.com/caoj8898-tech/sub-merge/archive/"
                              "refs/heads/main.tar.gz -o /tmp/sub-merge-main.tar.gz && "
                              "mkdir -p /tmp/sub-merge-main && tar xz -C /tmp/sub-merge-main "
                              "--strip-components=1 -f /tmp/sub-merge-main.tar.gz && "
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
        check("no pin recorded -> warning about the unverified main package",
              "没有记录发布 pin" in text and "未经校验的 main 包" in text,
              text[-2000:])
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
        check("menu hint mentions one-click rotate-all and uninstall",
              "一键换全部服务器凭证" in text and "卸载合并服务" in text
              and "卸载全部" in text,
              text[-2000:])
        # IP+port form (v3.4): no tunnel domain + nginx usable ->
        # the merger URL is http://IP:8080 (the nginx port, not a
        # bare http://IP that would fail on port 80).
        check("no-domain merger URL carries the nginx port (http://IP:8080)",
              ("--merger-url http://203.0.113.59:8080" in text
               and "合并订阅链接： http://203.0.113.59:8080/%s/sub" % TOKEN in text
               and "查看订阅状态： http://203.0.113.59:8080/%s/status" % TOKEN in text),
              text[-2000:])
        check("nginx usable -> config stays on the Unix socket (no TCP fallback)",
              read_config().get("listen") == "unix:/run/sub-merge/sub-merge.sock"
              and "直连 TCP 模式" not in text,
              str(read_config()))

        # --- TCP fallback (v3.4): nginx unusable -> direct TCP on
        # a free port from 18080, config rewritten, URL follows.
        # A. The nginx port is taken by a non-nginx program.
        set_ss("other")
        reset_config()
        out = run_install()
        text = out.stdout + out.stderr
        check("TCP fallback: port taken by a non-nginx program -> TCP 18080",
              out.returncode == 0
              and read_config().get("listen") == "tcp:0.0.0.0:18080"
              and "直连 TCP 模式" in text and "18080" in text
              and "--merger-url http://203.0.113.59:18080" in text,
              text[-2000:])
        # B. No nginx conf at all.
        set_ss("none")
        reset_config()
        out = run_install({"INSTALL_NGINX_CONF": os.path.join(tmp, "no-such.conf")})
        text = out.stdout + out.stderr
        check("TCP fallback: no nginx conf -> TCP 18080",
              out.returncode == 0
              and read_config().get("listen") == "tcp:0.0.0.0:18080"
              and "没有 nginx 配置" in text
              and "--merger-url http://203.0.113.59:18080" in text,
              text[-2000:])
        # C. nginx usable again -> back to the Unix socket path.
        set_ss("nginx")
        reset_config()
        out = run_install()
        text = out.stdout + out.stderr
        check("nginx usable again -> Unix socket path, http://IP:8080",
              out.returncode == 0
              and read_config().get("listen") == "unix:/run/sub-merge/sub-merge.sock"
              and "直连 TCP 模式" not in text
              and "--merger-url http://203.0.113.59:8080" in text,
              text[-2000:])

        # --- release pin (v3.9): install with release env records
        # the pin in /etc/sub-merge/release.json, and the printed
        # agent line installs that exact commit, verified. The pin
        # is host state, never inside the tarball it verifies.
        pin_commit = "0123456789abcdef" * 2 + "01234567"  # 40 hex
        pin_sha = "b" * 64
        reset_config()
        out = run_install({"SUB_MERGE_RELEASE_COMMIT": pin_commit,
                           "SUB_MERGE_RELEASE_SHA256": pin_sha})
        text = out.stdout + out.stderr
        check("pinned run exits 0", out.returncode == 0, text[-2000:])
        check("release pin recorded in /etc/sub-merge/release.json (0600)",
              os.path.isfile("/etc/sub-merge/release.json")
              and json.load(open("/etc/sub-merge/release.json")) == {
                  "commit": pin_commit, "sha256": pin_sha}
              and stat.S_IMODE(os.stat("/etc/sub-merge/release.json").st_mode) == 0o600,
              str(open("/etc/sub-merge/release.json").read()
                  if os.path.exists("/etc/sub-merge/release.json") else "missing"))
        agent_lines = [ln for ln in text.splitlines()
                       if "bash agent/install-agent.sh" in ln]
        line = agent_lines[0] if agent_lines else ""
        plain = re.sub(r"\x1b\[[0-9;]*m", "", line)
        check("pinned agent line downloads the fixed-commit tarball",
              ("archive/%s.tar.gz" % pin_commit) in plain
              and "/tmp/sub-merge-release.tar.gz" in plain, line)
        check("pinned agent line verifies SHA-256 before extracting",
              ("echo '%s  /tmp/sub-merge-release.tar.gz' | sha256sum -c -" % pin_sha) in plain
              and plain.index("sha256sum -c") < plain.index("tar xz"), line)
        check("pinned agent line has no main.tar.gz",
              "refs/heads/main.tar.gz" not in plain, line)
        check("pinned run notes the fixed version",
              ("固定版本 %s" % pin_commit[:12]) in text, text[-2000:])
        check("pinned run prints no unverified-package warning",
              "未经校验的 main 包" not in text, text[-2000:])

        # --set-release records the pin without reinstalling; a
        # later plain install then prints the pinned line. Bad
        # values are refused and the good pin is left alone.
        try:
            os.unlink("/etc/sub-merge/release.json")
        except FileNotFoundError:
            pass
        env_set = dict(os.environ, PATH=fakebin + ":" + os.environ["PATH"],
                       INSTALL_ENV=install_env,
                       INSTALL_NGINX_CONF=nginx_conf,
                       NGX_CONF=nginx_conf)
        out = subprocess.run(["bash", "install.sh", "--set-release",
                              pin_commit, pin_sha], cwd=ROOT,
                             capture_output=True, text=True, env=env_set,
                             timeout=60)
        text = out.stdout + out.stderr
        check("--set-release exits 0 and writes release.json",
              out.returncode == 0
              and json.load(open("/etc/sub-merge/release.json")) == {
                  "commit": pin_commit, "sha256": pin_sha},
              text[-2000:])
        out = run_install()
        text = out.stdout + out.stderr
        agent_lines = [ln for ln in text.splitlines()
                       if "bash agent/install-agent.sh" in ln]
        plain = re.sub(r"\x1b\[[0-9;]*m", "",
                       agent_lines[0] if agent_lines else "")
        check("plain re-run after --set-release prints the pinned line",
              ("archive/%s.tar.gz" % pin_commit) in plain
              and ("echo '%s  /tmp/sub-merge-release.tar.gz' | sha256sum -c -" % pin_sha) in plain,
              plain)
        out = subprocess.run(["bash", "install.sh", "--set-release",
                              "short", "0" * 64], cwd=ROOT,
                             capture_output=True, text=True, env=env_set,
                             timeout=60)
        check("--set-release refuses a short commit",
              out.returncode != 0, out.stdout + out.stderr)
        check("refused --set-release leaves the good pin alone",
              json.load(open("/etc/sub-merge/release.json")) == {
                  "commit": pin_commit, "sha256": pin_sha},
              open("/etc/sub-merge/release.json").read())

        # Invalid release env at install time: the pin is not
        # recorded, the install still succeeds, and the printed
        # line falls back to the unverified main tarball.
        try:
            os.unlink("/etc/sub-merge/release.json")
        except FileNotFoundError:
            pass
        reset_config()
        out = run_install({"SUB_MERGE_RELEASE_COMMIT": "xyz",
                           "SUB_MERGE_RELEASE_SHA256": pin_sha})
        text = out.stdout + out.stderr
        check("invalid release env: install still exits 0, pin rejected",
              out.returncode == 0 and "发布 pin 无效" in text,
              text[-2000:])
        check("invalid release env: no release.json, fallback line is unverified main",
              not os.path.exists("/etc/sub-merge/release.json")
              and "refs/heads/main.tar.gz" in text
              and "sha256sum -c" not in text,
              text[-2000:])
        reset_config()

        # --- fresh install (v3.6): no config at all -> install.sh
        # copies the example (CHANGE-ME placeholders) and the merger
        # generates the real tokens on first start. install.sh must
        # print / use the REAL tokens, not the placeholders it read
        # before the restart (v3.5 bug: printed CHANGE-ME, applied
        # nginx locations for the wrong tokens, self-register 403,
        # total stayed 0).
        try:
            os.unlink("/etc/sub-merge/config.json")
        except FileNotFoundError:
            pass
        try:
            os.unlink(dir_config)
        except FileNotFoundError:
            pass
        set_ss("nginx")
        out = subprocess.run(["bash", "install.sh", "--nginx"], cwd=ROOT,
                             capture_output=True, text=True,
                             env=dict(os.environ,
                                      PATH=fakebin + ":" + os.environ["PATH"],
                                      INSTALL_ENV=install_env,
                                      INSTALL_NGINX_CONF=nginx_conf,
                                      NGX_CONF=nginx_conf),
                             timeout=60)
        text = out.stdout + out.stderr
        check("fresh install exits 0", out.returncode == 0, text[-2000:])
        check("fresh install: no CHANGE-ME survives in the output",
              "CHANGE-ME" not in text, text[-2000:])
        check("fresh install: printed link/status/agent line carry the generated tokens",
              "--register-token gen-reg-22222222 --name CC" in text
              and "合并订阅链接： http://203.0.113.59:8080/gen-token-11111111/sub" in text
              and "查看订阅状态： http://203.0.113.59:8080/gen-token-11111111/status" in text
              and "注册密钥（仅供服务器注册用，不要放进客户端）： gen-reg-22222222" in text,
              text[-2000:])
        cfg = read_config()
        check("fresh install: config now holds the generated tokens",
              cfg.get("token") == "gen-token-11111111"
              and cfg.get("register_token") == "gen-reg-22222222",
              str(cfg))
        with open(nginx_conf) as f:
            ngx = f.read()
        check("fresh install: nginx locations use the generated tokens",
              "gen-token-11111111" in ngx
              and "gen-reg-22222222" in ngx
              and "CHANGE-ME" not in ngx,
              ngx[-2000:])
        # Restore the pre-seeded config for the uninstall test below.
        reset_config()

        # --- install.sh --uninstall (v3.4): non-interactive, removes
        # the merger; the agent is not installed here, so the check
        # is the merger files are gone.
        out = subprocess.run(["bash", "install.sh", "--uninstall"], cwd=ROOT,
                             capture_output=True, text=True,
                             env=dict(os.environ,
                                      PATH=fakebin + ":" + os.environ["PATH"],
                                      INSTALL_ENV=install_env,
                                      INSTALL_NGINX_CONF=nginx_conf,
                                      NGX_CONF=nginx_conf,
                                      UNINSTALL_NGINX_CONF=nginx_conf),
                             timeout=60)
        text = out.stdout + out.stderr
        check("install.sh --uninstall exits 0 and removes the merger",
              out.returncode == 0 and "合并服务已卸载" in text
              and not os.path.exists("/etc/sub-merge")
              and not os.path.exists("/opt/sub-merge")
              and not os.path.lexists("/usr/local/bin/sub"),
              text[-2000:])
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
