#!/bin/bash
# sub-merge v3.2 menu — management menu for the merger host.
# Installed to /opt/sub-merge/menu.sh by install.sh, with a `sub`
# shortcut in /usr/local/bin. Run it ON the merger host (DD):
#   sub
#
# Menu (user request 2026-12-05 14:09 CST, mockup confirmed;
# option 1 changed 2026-12-05 14:40 CST from 换订阅密码 to 换UUID,
# mockup confirmed, QR kept):
#   1. 换UUID — rotates THIS host's sing-box node credential UUID
#      (WIZ_UUID in /etc/sing-box/install.env) using the installer's
#      own functions: rewrite all inbounds, restart sing-box,
#      regenerate the subscription + nginx, re-apply the merger's
#      nginx locations (write_nginx_conf wipes them), re-register
#      the agent. The merged link does NOT change (TOKEN untouched);
#      the client just refreshes the subscription. Old nodes stop
#      working at once (the server rejects the old UUID), which is
#      the security effect the subscription-password rotation could
#      not give. Prints the old/new UUID, the unchanged merged link
#      and the same terminal QR install.sh prints.
#   2. 查看合并状态 — /status via the Unix socket.
#   0. 退出
#
# Env overrides (for tests): MENU_CONF, MENU_INSTALL_DIR, MENU_SOCK,
# MENU_INSTALL_ENV, MENU_INSTALLER, MENU_REGISTER_SH.
# No --qr-text / --rotate flag: the menu is the interface;
# install.sh stays the installer.
set -u
CONF="${MENU_CONF:-/etc/sub-merge/config.json}"
INSTALL_DIR="${MENU_INSTALL_DIR:-/opt/sub-merge}"
SOCK="${MENU_SOCK:-/run/sub-merge/sub-merge.sock}"
INSTALL_ENV="${MENU_INSTALL_ENV:-/etc/sing-box/install.env}"
INSTALLER="${MENU_INSTALLER:-/etc/sing-box/installer.sh}"
REGISTER_SH="${MENU_REGISTER_SH:-/opt/sub-merge-agent/register.sh}"

# Read one key from the merger config (same pattern as install.sh).
cfg_val() {
  python3 -c "import json; print(json.load(open('$CONF'))['$1'])" 2>/dev/null
}

# Where does the merged link live? Same derivation as install.sh:
# the Argo tunnel domain if there is one, else the server IP.
merger_host() {
  local domain ip
  domain="$(grep -E '^WIZ_ARGO_DOMAIN=' "$INSTALL_ENV" 2>/dev/null | cut -d= -f2- || echo "")"
  domain="${domain%\"}"; domain="${domain#\"}"
  domain="${domain%\'}"; domain="${domain#\'}"
  if [ -n "$domain" ]; then printf 'https://%s' "$domain"; return 0; fi
  ip="$(grep -E '^WIZ_SERVER_ADDR=' "$INSTALL_ENV" 2>/dev/null | cut -d= -f2- || hostname -I 2>/dev/null | awk '{print $1}')"
  ip="${ip%\"}"; ip="${ip#\"}"; ip="${ip%\'}"; ip="${ip#\'}"
  printf 'http://%s' "$ip"
}

# write_nginx_conf rewrites the whole sing-box nginx config and wipes
# the merger's locations out of it (same as install-agent.sh's
# refresh). On the merger host, put them straight back with the
# shared helper, using the CURRENT token/register token from the
# config (a UUID rotation does not change them). Safe to call on
# success or failure; a non-merger host has no config/helper and
# this is a no-op.
restore_merger_nginx() {
  local tok reg
  [ -f "$CONF" ] && [ -x "$INSTALL_DIR/nginx-apply.sh" ] || return 0
  tok="$(cfg_val token)" || return 0
  reg="$(cfg_val register_token)" || return 0
  [ -n "$tok" ] && [ -n "$reg" ] && [ "$tok" != "CHANGE-ME" ] || return 0
  printf '正在重新刷 nginx 转发... '
  if bash "$INSTALL_DIR/nginx-apply.sh" "$tok" "$reg" >/dev/null; then
    echo "ok（合并服务转发已恢复）"
  else
    echo "失败 —— 手动跑：bash $INSTALL_DIR/nginx-apply.sh <TOKEN> <REGISTER_TOKEN>"
    return 1
  fi
}

rotate_uuid() {
  local copy="/tmp/sub-merge-rotate-uuid.sh"
  local host token link
  [ -f "$CONF" ] || {
    echo "没有找到 $CONF —— 这台机器还没装合并服务，先跑 install.sh。"
    return 1
  }
  [ -f "$INSTALLER" ] || {
    echo "没有找到 sing-box 安装脚本 $INSTALLER，换不了 UUID。"
    return 1
  }
  echo "正在生成新 UUID..."
  cp "$INSTALLER" "$copy" || { echo "复制安装脚本失败。"; return 1; }
  # Strip the final `main "$@"` line so sourcing does not open the
  # interactive menu (single backslash: the double-backslash form
  # does NOT match and leaves main in place).
  sed -i '/^main "\$@"$/d' "$copy"
  # Same post-change path a port change takes (change_start_port +
  # apply_ports_post), with UUID-appropriate labels: rewrite every
  # installed protocol's inbound with the new UUID, validate the
  # config BEFORE restarting sing-box, then regenerate the
  # subscription. Customers (customers.env) are preserved by
  # write_inbound; only the admin UUID changes.
  # BUGFIX (2026-12-05): a SIGHUP reload does NOT apply the new
  # inbound UUID — the running server keeps the old one (old nodes
  # keep working, new nodes time out). A full restart is required,
  # and its exit code is checked: if the restart fails the rotation
  # aborts before the subscription is regenerated.
  if ! bash -c 'source "$1"; set +e; load_install_env || exit 1; OLD_UUID="$WIZ_UUID"; echo "旧 UUID: $OLD_UUID"; WIZ_UUID="$(make_uuid)"; echo "新 UUID: $WIZ_UUID"; save_install_env; printf "正在重写节点配置... "; for i in "${SELECTED_IDX[@]}"; do write_inbound "$i" "${PORT_FOR[$i]}" "$WIZ_UUID" "$WIZ_NODE_NAME" || exit 1; done; save_install_env; echo "ok"; write_nginx_conf 2>/dev/null || true; if [ "${WIZ_SUBSCRIBE:-no}" != "no" ]; then start_nginx_safe 2>/dev/null || true; fi; if check_config; then printf "正在重启 sing-box... "; if svc restart sing-box; then sync_firewall; echo "ok"; else echo "重启失败，sing-box 可能已停，手动检查：systemctl status sing-box"; exit 1; fi; else echo "配置检查失败，UUID 已写入但服务没重启。"; exit 1; fi; export_list >/dev/null 2>&1 || exit 1' _ "$copy"; then
    rm -f "$copy"
    echo "UUID 轮换失败，订阅没变。"
    restore_merger_nginx
    return 1
  fi
  rm -f "$copy"
  restore_merger_nginx || return 1
  if [ -x "$REGISTER_SH" ]; then
    printf '正在重新上报... '
    if bash "$REGISTER_SH" >/dev/null 2>&1; then
      echo "ok"
    else
      echo "失败 —— agent 下次 5 分钟上报时会自己重试。"
    fi
  fi
  host="$(merger_host)"
  token="$(cfg_val token)" || {
    echo "读不出 $CONF 里的 token，链接打不出来 —— 订阅本身已经换好 UUID 了。"
    return 1
  }
  link="$host/$token/sub#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85"
  echo -e "\033[1;33m总链接没变：$link\033[0m"
  echo -e "\033[1;33m扫码添加订阅（备注名：合并订阅）：\033[0m"
  python3 "$INSTALL_DIR/sub_merge.py" --qr-text "$link" || echo "（二维码生成失败，用上面的链接添加）"
  echo "（手机上刷新一下订阅就行，旧节点会超时连不上，不用重新添加。）"
}

show_status() {
  local token body
  token="$(cfg_val token)" || {
    echo "读不出 $CONF 里的 token。"
    return 1
  }
  body="$(curl -fsS --unix-socket "$SOCK" "http://localhost/${token}/status" 2>/dev/null)" || {
    echo "状态查不到 —— 合并服务没在跑？看 systemctl status sub-merge。"
    return 1
  }
  printf '%s' "$body" | python3 "$INSTALL_DIR/sub_merge.py" --format-status \
    || { echo "状态返回的不是 JSON，原始内容：$body"; return 1; }
}

while true; do
  echo ""
  echo -e "\033[1;32m== sub-merge 管理菜单 ==\033[0m"
  echo -e "\033[1;33m1. 换UUID（旧节点立即失效，刷新订阅即可）\033[0m"
  echo -e "\033[1;33m2. 查看合并状态\033[0m"
  echo -e "\033[1;33m0. 退出\033[0m"
  printf "请选择："
  read -r choice || break
  case "$choice" in
    1) rotate_uuid ;;
    2) show_status ;;
    0) break ;;
    *) echo "没有这个选项，输 1、2 或 0。" ;;
  esac
done
