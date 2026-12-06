#!/usr/bin/env python3
"""v3.7 tests: the agent uninstall (agent/uninstall-agent.sh,
agent/install-agent.sh --uninstall).

The agent uninstall removes the agent from a host: the
sub-merge-agent.timer/service units (stop + disable + delete +
daemon-reload), /opt/sub-merge-agent (register.sh, rotate.sh,
uninstall-agent.sh), /etc/sub-merge-agent.conf and
/etc/sub-merge-agent.include. Before removing anything it
best-effort unregisters this host from the merger (POST
{"url": ...} to $MERGER_URL/$REGISTER_TOKEN/unregister, the URL
built by `register.sh build-url`) so the source leaves the merged
subscription immediately; a failed unregister never blocks the
uninstall (the source goes stale after 900s anyway). It does NOT
touch the merger: /opt/sub-merge, /etc/sub-merge, sub-merge.service
and /usr/local/bin/sub stay exactly as they are.

Runs against a fake root (temp dir) via the AGENT_* env
overrides — no real system paths are touched.
Run: python3 tests/test_uninstall_agent.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UUID = "aaaaaaaa-1111-2222-3333-444444444444"
MERGER_URL = "https://merger.example.com"
REGISTER_TOKEN = "reg-test-token-123"
BUILT_URL = "https://test.example.com/%s/sub/v2rayn" % UUID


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
        """A fake agent install + fake merger files, all under tmp."""
        fake = {}
        fake["agent_dir"] = os.path.join(tmp, "opt", "sub-merge-agent")
        fake["conf"] = os.path.join(tmp, "etc", "sub-merge-agent.conf")
        fake["include"] = os.path.join(tmp, "etc", "sub-merge-agent.include")
        fake["systemd"] = os.path.join(tmp, "etc", "systemd", "system")
        fake["agent_service"] = os.path.join(fake["systemd"],
                                             "sub-merge-agent.service")
        fake["agent_timer"] = os.path.join(fake["systemd"],
                                           "sub-merge-agent.timer")
        fake["install_env"] = os.path.join(tmp, "install.env")
        fake["merger_dir"] = os.path.join(tmp, "opt", "sub-merge")
        fake["merger_conf"] = os.path.join(tmp, "etc", "sub-merge")
        fake["merger_unit"] = os.path.join(fake["systemd"],
                                           "sub-merge.service")
        fake["bin"] = os.path.join(tmp, "usr", "local", "bin")
        for d in (fake["agent_dir"], os.path.dirname(fake["conf"]),
                  fake["systemd"], fake["merger_dir"], fake["merger_conf"],
                  fake["bin"]):
            os.makedirs(d, exist_ok=True)
        # Real agent scripts (the uninstall calls register.sh build-url).
        for name in ("register.sh", "rotate.sh", "uninstall-agent.sh"):
            shutil.copy(os.path.join(ROOT, "agent", name),
                        os.path.join(fake["agent_dir"], name))
            os.chmod(os.path.join(fake["agent_dir"], name), 0o755)
        with open(fake["conf"], "w") as f:
            f.write('MERGER_URL="%s"\nREGISTER_TOKEN="%s"\n'
                    'NAME="CC"\nPREFIX=""\n' % (MERGER_URL, REGISTER_TOKEN))
        with open(fake["include"], "w") as f:
            f.write("node1\n")
        with open(fake["agent_service"], "w") as f:
            f.write("[Unit]\n")
        with open(fake["agent_timer"], "w") as f:
            f.write("[Unit]\n")
        with open(fake["install_env"], "w") as f:
            f.write("WIZ_UUID='%s'\nWIZ_SUBSCRIBE='yes'\nWIZ_ARGO='token'\n"
                    "WIZ_ARGO_DOMAIN='test.example.com'\n" % UUID)
        # Fake merger files (must survive an agent uninstall).
        with open(os.path.join(fake["merger_dir"], "sub_merge.py"), "w") as f:
            f.write("# fake merger\n")
        with open(os.path.join(fake["merger_conf"], "config.json"), "w") as f:
            json.dump({"token": "tok", "register_token": "reg",
                       "sources": []}, f)
        with open(fake["merger_unit"], "w") as f:
            f.write("[Unit]\n")
        os.symlink(os.path.join(fake["merger_dir"], "sub_merge.py"),
                   os.path.join(fake["bin"], "sub"))
        return fake

    def fakebin(tmp, curl_fail=False):
        d = os.path.join(tmp, "fakebin")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "systemctl"), "w") as f:
            f.write("#!/bin/bash\necho \"systemctl $@\" >> %s/systemctl.log\n"
                    "exit 0\n" % tmp)
        with open(os.path.join(d, "curl"), "w") as f:
            f.write("#!/bin/bash\necho \"curl $@\" >> %s/curl.log\n"
                    % tmp)
            if curl_fail:
                f.write("exit 1\n")
            else:
                f.write("echo '{\"ok\": true, \"removed\": true}'\n"
                        "exit 0\n")
        for name in ("systemctl", "curl"):
            os.chmod(os.path.join(d, name), 0o755)
        return d

    def uninstall_env(tmp, fake):
        return dict(os.environ,
                    PATH=fakebin(tmp) + ":" + os.environ["PATH"],
                    AGENT_CONF=fake["conf"],
                    AGENT_INCLUDE_FILE=fake["include"],
                    AGENT_INSTALL_DIR=fake["agent_dir"],
                    AGENT_SYSTEMD_DIR=fake["systemd"],
                    AGENT_SYSTEMCTL="systemctl",
                    AGENT_CURL="curl",
                    SB_INSTALL_ENV=fake["install_env"])

    def read_log(tmp, name):
        p = os.path.join(tmp, name)
        return open(p).read() if os.path.exists(p) else ""

    def agent_gone(fake):
        return (not os.path.exists(fake["agent_dir"])
                and not os.path.exists(fake["conf"])
                and not os.path.exists(fake["include"])
                and not os.path.exists(fake["agent_service"])
                and not os.path.exists(fake["agent_timer"]))

    def merger_intact(fake):
        return (os.path.exists(os.path.join(fake["merger_dir"], "sub_merge.py"))
                and os.path.exists(os.path.join(fake["merger_conf"], "config.json"))
                and os.path.exists(fake["merger_unit"])
                and os.path.lexists(os.path.join(fake["bin"], "sub")))

    def unregister_called(tmp):
        # v3.8: token in the X-Register-Token header, bare path.
        log = read_log(tmp, "curl.log")
        return (("%s/unregister" % MERGER_URL) in log
                and ("X-Register-Token: %s" % REGISTER_TOKEN) in log
                and BUILT_URL in log)

    # --- 1. uninstall-agent.sh directly, config exists: exit 0,
    # unregister called, agent gone, merger untouched.
    tmp = tempfile.mkdtemp(prefix="submerge-uninstall-agent-")
    try:
        fake = build_fake_root(tmp)
        env = uninstall_env(tmp, fake)
        out = subprocess.run(
            ["bash", os.path.join(fake["agent_dir"], "uninstall-agent.sh")],
            capture_output=True, text=True, env=env, timeout=60)
        text = out.stdout + out.stderr
        check("uninstall-agent.sh exits 0 and prints the success message",
              out.returncode == 0 and "agent 已卸载" in text, text[-2000:])
        check("agent files removed (dir, conf, include, service, timer)",
              agent_gone(fake), str(fake))
        check("merger files untouched",
              merger_intact(fake), str(fake))
        syscalls = read_log(tmp, "systemctl.log")
        check("systemctl stopped + disabled timer and service, daemon-reloaded",
              "stop sub-merge-agent.timer" in syscalls
              and "stop sub-merge-agent.service" in syscalls
              and "disable sub-merge-agent.timer" in syscalls
              and "disable sub-merge-agent.service" in syscalls
              and "daemon-reload" in syscalls, syscalls)
        check("unregister POSTed to the merger with the built URL",
              unregister_called(tmp), read_log(tmp, "curl.log"))
        check("unregister success noted",
              "已从合并服务注销本机" in text, text[-2000:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # --- 2. uninstall-agent.sh, config missing: exit 0, no curl call
    # (unregister skipped), agent files still removed, no error.
    tmp = tempfile.mkdtemp(prefix="submerge-uninstall-agent-noconf-")
    try:
        fake = build_fake_root(tmp)
        os.unlink(fake["conf"])
        env = uninstall_env(tmp, fake)
        out = subprocess.run(
            ["bash", os.path.join(fake["agent_dir"], "uninstall-agent.sh")],
            capture_output=True, text=True, env=env, timeout=60)
        text = out.stdout + out.stderr
        check("missing config: exit 0, no curl call, agent files removed",
              out.returncode == 0
              and read_log(tmp, "curl.log") == ""
              and agent_gone(fake)
              and "跳过注销" in text, text[-2000:])
        check("missing config: merger files untouched",
              merger_intact(fake), str(fake))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # --- 3. uninstall-agent.sh, unregister fails (curl exits 1):
    # exit 0 anyway, agent files removed, failure noted.
    tmp = tempfile.mkdtemp(prefix="submerge-uninstall-agent-unregfail-")
    try:
        fake = build_fake_root(tmp)
        env = dict(uninstall_env(tmp, fake))
        # Rebuild the fakebin with a failing curl.
        shutil.rmtree(os.path.join(tmp, "fakebin"))
        env["PATH"] = fakebin(tmp, curl_fail=True) + ":" + os.environ["PATH"]
        out = subprocess.run(
            ["bash", os.path.join(fake["agent_dir"], "uninstall-agent.sh")],
            capture_output=True, text=True, env=env, timeout=60)
        text = out.stdout + out.stderr
        check("unregister failure: exit 0, agent files removed",
              out.returncode == 0 and agent_gone(fake), text[-2000:])
        check("unregister failure: noted, not fatal",
              "注销上报没成功" in text, text[-2000:])
        check("unregister failure: merger files untouched",
              merger_intact(fake), str(fake))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # --- 4. install-agent.sh --uninstall: non-interactive, same
    # removal, merger untouched, no prompts, exit 0.
    tmp = tempfile.mkdtemp(prefix="submerge-uninstall-agent-flag-")
    try:
        fake = build_fake_root(tmp)
        env = uninstall_env(tmp, fake)
        out = subprocess.run(
            ["bash", os.path.join(ROOT, "agent", "install-agent.sh"),
             "--uninstall"],
            capture_output=True, text=True, env=env, timeout=60)
        text = out.stdout + out.stderr
        check("install-agent.sh --uninstall exits 0, prints success",
              out.returncode == 0 and "agent 已卸载" in text, text[-2000:])
        check("install-agent.sh --uninstall removes the agent files",
              agent_gone(fake), str(fake))
        check("install-agent.sh --uninstall leaves the merger alone",
              merger_intact(fake), str(fake))
        check("install-agent.sh --uninstall unregisters first",
              unregister_called(tmp), read_log(tmp, "curl.log"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    # --- 5. install-agent.sh --uninstall with nothing installed:
    # exit 0, no error, no curl call.
    tmp = tempfile.mkdtemp(prefix="submerge-uninstall-agent-empty-")
    try:
        fake = build_fake_root(tmp)
        shutil.rmtree(fake["agent_dir"])
        os.unlink(fake["conf"])
        os.unlink(fake["include"])
        os.unlink(fake["agent_service"])
        os.unlink(fake["agent_timer"])
        env = uninstall_env(tmp, fake)
        out = subprocess.run(
            ["bash", os.path.join(ROOT, "agent", "install-agent.sh"),
             "--uninstall"],
            capture_output=True, text=True, env=env, timeout=60)
        text = out.stdout + out.stderr
        check("nothing installed: exit 0, no curl call, merger untouched",
              out.returncode == 0
              and read_log(tmp, "curl.log") == ""
              and merger_intact(fake), text[-2000:])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("uninstall-agent: %d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
