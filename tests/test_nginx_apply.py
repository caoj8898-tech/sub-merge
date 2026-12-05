#!/usr/bin/env python3
"""nginx-apply.sh tests: inserts exactly the merger's locations into a
sing-box server block — including the homepage `location = /` — removes
old ones, stays idempotent, never writes a generic regex.
Run: python3 tests/test_nginx_apply.py
"""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

checks = []


def check(name, ok, extra=None):
    checks.append((name, bool(ok)))
    print(("PASS " if ok else "FAIL ") + name + ((" " + str(extra)) if extra is not None and not ok else ""))


# A realistic sing-box server block: the root fallback that answers
# "sing-box subscription server", plus an old generic regex (the v3.0
# bug) that must NOT be touched — only the sub-merge block is managed.
FAKE_CONF = """server {
    listen 35410;
    server_name _;
    location / {
        return 200 'sing-box subscription server';
    }
    location ~ "^/[A-Za-z0-9_-]{8,}/sub$" {
        return 200 'old generic';
    }
}
"""


def main():
    tmp = tempfile.mkdtemp(prefix="submerge-ngx-")
    conf = os.path.join(tmp, "sing-box-sub.conf")
    with open(conf, "w") as f:
        f.write(FAKE_CONF)
    env = dict(os.environ, SUB_MERGE_NGX_CONF=conf,
               SUB_MERGE_NGX_SKIP_RELOAD="1")
    script = os.path.join(ROOT, "nginx-apply.sh")
    for run in (1, 2, 3):
        out = subprocess.run(["bash", script, "tok12345678", "reg12345678"],
                             capture_output=True, text=True, env=env)
        check("run %d exits 0" % run, out.returncode == 0,
              out.stderr or out.stdout)
    text = open(conf).read()
    check("exactly one sub-merge marker after 3 runs",
          text.count("# sub-merge:") == 1, text)
    loc_lines = [ln for ln in text.splitlines()
                 if ln.strip().startswith("location = ")]
    check("7 exact locations (homepage + sub + sub.txt + status + qr + register + unregister)",
          len(loc_lines) == 7, len(loc_lines))
    check("homepage location = / proxied to the merger",
          "location = / {" in text, text)
    for p in ("tok12345678/sub", "tok12345678/sub.txt", "tok12345678/status",
              "tok12345678/qr", "reg12345678/register", "reg12345678/unregister"):
        check("exact location /%s present" % p,
              ("location = /%s {" % p) in text, text)
    block = text.split("# sub-merge:", 1)[1]
    check("sub-merge block has no generic regex",
          "location ~" not in block and "~" not in block, block)
    check("all locations proxy to the Unix socket",
          block.count("proxy_pass http://unix:/run/sub-merge/sub-merge.sock;") == 7,
          block)
    check("sing-box's own root fallback untouched",
          text.count("location / {") == 1
          and "sing-box subscription server" in text, text)
    check("old generic regex outside the block untouched",
          'location ~ "^/[A-Za-z0-9_-]{8,}/sub$"' in text, text)
    failed = [c for c in checks if not c[1]]
    print("%d/%d checks passed" % (len(checks) - len(failed), len(checks)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
