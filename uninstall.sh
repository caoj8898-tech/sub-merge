#!/bin/bash
# sub-merge uninstall.sh — remove the merger from THIS host (v3.4).
# Shared by menu.sh option 4 (after a y/N confirmation) and
# install.sh --uninstall (the flag itself is the confirmation).
# Non-interactive: it never prompts; the caller confirms first.
#
# Removes: the sub-merge.service unit (stop + disable + delete +
# daemon-reload), /opt/sub-merge (code), /etc/sub-merge (config +
# registry), the `sub` / `sub-merge` shortcuts, and the merger's
# nginx locations from the sing-box server block (then nginx -t
# and a reload). Does NOT touch the agent: /etc/sub-merge-agent.conf,
# /etc/sub-merge-agent.include, /opt/sub-merge-agent and the agent
# service/timer stay exactly as they are, so this host keeps
# reporting to whatever merger its agent points to.
#
# Self-deletion: this script lives in /opt/sub-merge (installed by
# install.sh), so it deletes its own directory. The success message
# is printed BEFORE that deletion, and the deletion is the last
# step — bash has the rest of the script buffered (it is small),
# so it terminates cleanly; see tests/test_uninstall.py, which
# verifies exactly that in the sandbox.
#
# Env overrides (for tests): UNINSTALL_INSTALL_DIR, UNINSTALL_CONF_DIR,
# UNINSTALL_SYSTEMD_UNIT, UNINSTALL_NGINX_CONF, UNINSTALL_BIN_DIR,
# UNINSTALL_SYSTEMCTL, UNINSTALL_NGINX.
set -u
INSTALL_DIR="${UNINSTALL_INSTALL_DIR:-/opt/sub-merge}"
CONF_DIR="${UNINSTALL_CONF_DIR:-/etc/sub-merge}"
SYSTEMD_UNIT="${UNINSTALL_SYSTEMD_UNIT:-/etc/systemd/system/sub-merge.service}"
NGINX_CONF="${UNINSTALL_NGINX_CONF:-/etc/nginx/conf.d/sing-box-sub.conf}"
BIN_DIR="${UNINSTALL_BIN_DIR:-/usr/local/bin}"
SYSTEMCTL="${UNINSTALL_SYSTEMCTL:-systemctl}"
NGINX="${UNINSTALL_NGINX:-nginx}"

echo "正在卸载合并服务..."
"$SYSTEMCTL" stop sub-merge.service 2>/dev/null || true
"$SYSTEMCTL" disable sub-merge.service 2>/dev/null || true
rm -f "$SYSTEMD_UNIT"
"$SYSTEMCTL" daemon-reload 2>/dev/null || true
# The merger's nginx locations live inside the sing-box server block
# (nginx-apply.sh inserted them just before its final "}"). Delete
# from the marker to the end of the file, then put the closing brace
# back. Back up first; if nginx -t fails, restore and warn instead
# of leaving a broken config behind.
if [ -f "$NGINX_CONF" ] && grep -q "sub-merge:" "$NGINX_CONF"; then
  echo "正在清除 nginx 里的合并转发..."
  cp -n "$NGINX_CONF" "$NGINX_CONF.bak-sub-merge" 2>/dev/null || true
  sed -i '/# sub-merge:/,$d' "$NGINX_CONF"
  echo "}" >> "$NGINX_CONF"
  if "$NGINX" -t >/dev/null 2>&1; then
    "$SYSTEMCTL" reload nginx 2>/dev/null || true
    echo "nginx 转发已清除。"
  else
    cp "$NGINX_CONF.bak-sub-merge" "$NGINX_CONF" 2>/dev/null || true
    echo "警告：nginx 配置检查失败，合并转发没清干净，请手动检查 $NGINX_CONF。"
  fi
fi
rm -rf "$CONF_DIR"
# Success message BEFORE deleting /opt/sub-merge (which contains
# this script and menu.sh): print it now, delete last, then exit.
# UNINSTALL_ALL=1 (menu option 5 / install.sh --uninstall-all):
# the agent was already removed just before this, so say so —
# the stock message ("agent 不受影响") would be wrong there.
if [ "${UNINSTALL_ALL:-0}" = "1" ]; then
  echo "合并服务和 agent 都已卸载。"
else
  echo "合并服务已卸载。agent（如果装了）不受影响，仍会向它指向的合并服务上报。"
fi
rm -rf "$INSTALL_DIR"
rm -f "$BIN_DIR/sub" "$BIN_DIR/sub-merge"
exit 0
