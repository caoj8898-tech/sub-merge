#!/usr/bin/env python3
"""v3.7 tests for merger-url.sh: the shared merger-URL derivation.

Priority: (1) config "listen" is tcp:host:port -> the merger is
reached directly on that port, http://<SERVER_IP>:<port>;
(2) a tunnel domain is set (WIZ_ARGO_DOMAIN) -> https://<domain>;
(3) otherwise (Unix socket + nginx, IP-only) ->
http://<SERVER_IP>:<nginx-port>, where the nginx port is
WIZ_NGINX_PORT from install.env (default 8080 when unset/empty),
omitted only when it is 80. The plain http://<IP> form (no port)
was the v3.3 bug: nginx listens on WIZ_NGINX_PORT, not port 80,
so the printed link, status URL, QR code and agent one-liner all
failed to connect.

Runs merger-url.sh as a subprocess with MERGER_URL_CONF /
MERGER_URL_INSTALL_ENV pointing at temp files — no real system
paths. Run: python3 tests/test_merger_url.py
"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(env_conf, env_text, cfg=None):
    tmp = tempfile.mkdtemp(prefix="submerge-merger-url-")
    env_path = os.path.join(tmp, "install.env")
    with open(env_path, "w") as f:
        f.write(env_text)
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w") as f:
        json.dump(cfg if cfg is not None else {
            "token": "t", "register_token": "r",
            "listen": "unix:/run/sub-merge/sub-merge.sock",
            "sources": []}, f)
    env = dict(os.environ, MERGER_URL_CONF=cfg_path,
               MERGER_URL_INSTALL_ENV=env_path)
    out = subprocess.run(["bash", os.path.join(ROOT, "merger-url.sh")],
                         capture_output=True, text=True, env=env, timeout=30)
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    return out.returncode, out.stdout.strip()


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

    # 1. IP-only, WIZ_NGINX_PORT unset -> default 8080.
    rc, url = run(None,
                  "WIZ_ARGO_DOMAIN=\nWIZ_SERVER_ADDR=203.0.113.59\n")
    check("IP-only, no nginx port -> http://IP:8080 (default)",
          rc == 0 and url == "http://203.0.113.59:8080", "%s %s" % (rc, url))

    # 2. IP-only, WIZ_NGINX_PORT=80 -> no port (default HTTP port).
    rc, url = run(None,
                  "WIZ_ARGO_DOMAIN=\nWIZ_SERVER_ADDR=203.0.113.59\n"
                  "WIZ_NGINX_PORT=80\n")
    check("IP-only, nginx port 80 -> http://IP (no port)",
          rc == 0 and url == "http://203.0.113.59", "%s %s" % (rc, url))

    # 3. IP-only, WIZ_NGINX_PORT=8443 -> that port.
    rc, url = run(None,
                  "WIZ_ARGO_DOMAIN=\nWIZ_SERVER_ADDR=203.0.113.59\n"
                  "WIZ_NGINX_PORT=8443\n")
    check("IP-only, nginx port 8443 -> http://IP:8443",
          rc == 0 and url == "http://203.0.113.59:8443", "%s %s" % (rc, url))

    # 4. Tunnel domain set -> https://domain, no port, unchanged
    # even when a nginx port is also configured.
    rc, url = run(None,
                  "WIZ_ARGO_DOMAIN=dd.corg.cc.cd\n"
                  "WIZ_SERVER_ADDR=203.0.113.59\nWIZ_NGINX_PORT=8080\n")
    check("tunnel domain set -> https://domain (no port)",
          rc == 0 and url == "https://dd.corg.cc.cd", "%s %s" % (rc, url))

    # 5. Config listen is TCP -> direct TCP URL on that port, even
    # when a tunnel domain is also set (TCP mode wins: the merger
    # is not served by nginx at all).
    rc, url = run(None,
                  "WIZ_ARGO_DOMAIN=dd.corg.cc.cd\n"
                  "WIZ_SERVER_ADDR=203.0.113.59\nWIZ_NGINX_PORT=8080\n",
                  cfg={"token": "t", "register_token": "r",
                       "listen": "tcp:0.0.0.0:18080", "sources": []})
    check("TCP listen 18080 -> http://IP:18080 (beats domain)",
          rc == 0 and url == "http://203.0.113.59:18080", "%s %s" % (rc, url))

    # 6. TCP listen on port 80 -> no port.
    rc, url = run(None,
                  "WIZ_ARGO_DOMAIN=\nWIZ_SERVER_ADDR=203.0.113.59\n",
                  cfg={"token": "t", "register_token": "r",
                       "listen": "tcp:0.0.0.0:80", "sources": []})
    check("TCP listen port 80 -> http://IP (no port)",
          rc == 0 and url == "http://203.0.113.59", "%s %s" % (rc, url))

    # 7. Quoted install.env values are stripped (they are quoted
    # in the real file, e.g. WIZ_ARGO_DOMAIN='dd.corg.cc.cd').
    rc, url = run(None,
                  "WIZ_ARGO_DOMAIN='dd.corg.cc.cd'\n"
                  "WIZ_SERVER_ADDR='203.0.113.59'\nWIZ_NGINX_PORT='8080'\n")
    check("quoted install.env values are stripped",
          rc == 0 and url == "https://dd.corg.cc.cd", "%s %s" % (rc, url))

    # 8. No domain and no server address at all -> exit 1, no URL.
    # (hostname -I may still find an address in some sandboxes, so
    # this only asserts the failure mode when nothing is found: run
    # with an empty install.env and a config that is not TCP.)
    rc, url = run(None, "")
    # Accept either a real IP (hostname -I found one) or a clean
    # failure; never a bare http:// with no host.
    check("no address at all -> no bare http:// URL",
          url != "http://" and not url.startswith("http:///"),
          "%s %s" % (rc, url))

    print("merger-url: %d passed, %d failed" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
