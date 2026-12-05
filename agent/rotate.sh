#!/bin/bash
# sub-merge agent rotate.sh — rotate THIS server's sing-box node
# credentials (v3.4, one-click rotate all). Run by register.sh when
# the merger answers a report with {"rotate": true} (menu option 3
# on the merger host flagged this server), or by hand.
#
# Mirrors menu.sh rotate_all Phase A exactly: new WIZ_UUID via
# make_uuid + new TROJAN_PASSWORD via make_password 18, rewrite
# every installed protocol's inbound, validate the config, regenerate
# the subscription, then a FULL restart of sing-box (a SIGHUP reload
# does NOT apply new inbound credentials — the running server keeps
# the old ones, seen 2026-12-05), then re-register so the merger
# sees the new UUID for this name and clears the rotate flag.
# Customers (customers.env) are preserved; only the admin
# credentials change. The Trojan password value is NEVER printed.
#
# Env overrides (for tests): ROTATE_INSTALL_ENV, ROTATE_INSTALLER,
# ROTATE_REGISTER_SH, ROTATE_SYSTEMCTL.
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
INSTALL_ENV="${ROTATE_INSTALL_ENV:-/etc/sing-box/install.env}"
INSTALLER="${ROTATE_INSTALLER:-/etc/sing-box/installer.sh}"
REGISTER_SH="${ROTATE_REGISTER_SH:-$DIR/register.sh}"
SYSTEMCTL="${ROTATE_SYSTEMCTL:-systemctl}"

[ -f "$INSTALLER" ] || {
  echo "rotate: 没有找到 sing-box 安装脚本 $INSTALLER，换不了凭证。"
  exit 1
}
copy="/tmp/sub-merge-rotate.sh"
cp "$INSTALLER" "$copy" || { echo "rotate: 复制安装脚本失败。"; exit 1; }
# Strip the final `main "$@"` line so sourcing does not open the
# interactive menu (single backslash: the double-backslash form
# does NOT match and leaves main in place).
sed -i '/^main "\$@"$/d' "$copy"
echo "正在生成新凭证..."
if ! bash -c 'source "$1"; set +e; load_install_env || exit 1; OLD_UUID="$WIZ_UUID"; echo "旧 UUID: $OLD_UUID"; WIZ_UUID="$(make_uuid)"; echo "新 UUID: $WIZ_UUID"; TROJAN_PASSWORD="$(make_password 18)"; echo "Trojan 密码：已轮换（新密码不打印）"; save_install_env; printf "正在重写节点配置... "; for i in "${SELECTED_IDX[@]}"; do write_inbound "$i" "${PORT_FOR[$i]}" "$WIZ_UUID" "$WIZ_NODE_NAME" || exit 1; done; save_install_env; echo "ok"; write_nginx_conf 2>/dev/null || true; if [ "${WIZ_SUBSCRIBE:-no}" != "no" ]; then start_nginx_safe 2>/dev/null || true; fi; check_config || { echo "配置检查失败，凭证已写入但服务没重启。"; exit 1; }; export_list >/dev/null 2>&1 || exit 1' _ "$copy"; then
  rm -f "$copy"
  echo "rotate: 节点凭证轮换失败。"
  exit 1
fi
rm -f "$copy"
printf '正在重启 sing-box... '
if "$SYSTEMCTL" restart sing-box >/dev/null 2>&1; then
  echo "ok"
else
  echo "重启失败，sing-box 可能已停，手动检查：systemctl status sing-box"
  exit 1
fi
# Re-report the new subscription URL (new UUID) to the merger.
# This is what clears the rotate flag there (it sees the same name
# with a different UUID). The agent timer retries in 5 minutes if
# this fails, so a register failure is not a rotation failure.
if [ -x "$REGISTER_SH" ]; then
  printf '正在重新上报... '
  if bash "$REGISTER_SH" >/dev/null 2>&1; then
    echo "ok"
  else
    echo "失败 —— agent 下次 5 分钟上报时会自己重试。"
  fi
fi
echo "凭证已轮换，旧节点已失效。"
