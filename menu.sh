#!/bin/bash
# sub-merge v3.3 menu — management menu for the merger host.
# Installed to /opt/sub-merge/menu.sh by install.sh, with a `sub`
# shortcut in /usr/local/bin. Run it ON the merger host (DD):
#   sub
#
# Menu (user request 2026-12-05 14:09 CST, mockup confirmed;
# option 1 changed 2026-12-05 14:40 CST from 换订阅密码 to 换UUID,
# then 2026-12-05 15:14 CST to 换全部凭证 — UUID + Trojan 密码 +
# 订阅密码一起换, mockup confirmed, QR kept):
#   1. 换全部凭证 — rotates THIS host's sing-box node credentials
#      (WIZ_UUID and TROJAN_PASSWORD in /etc/sing-box/install.env)
#      AND the merged link's TOKEN, in one go, using the
#      installer's own functions: rewrite all inbounds, restart
#      sing-box, regenerate the subscription + nginx, write the new
#      TOKEN to the config, restart the merger, re-apply the
#      merger's nginx locations, re-register the agent. Prints the
#      old/new UUID, the NEW merged link and the same terminal QR
#      install.sh prints. The old link and the old nodes all stop
#      working at once: the TOKEN only guards fetching the node
#      list, so it alone cannot kill saved nodes; the UUID kills
#      VLESS/VMess/AnyTLS/TUIC (they authenticate with it), and
#      Trojan authenticates with TROJAN_PASSWORD alone, so it needs
#      its own rotation too — a UUID-only change left DD's Trojan
#      node working (seen 2026-12-05). Customers (customers.env)
#      are preserved; only the admin credentials change.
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
SYSTEMCTL="${MENU_SYSTEMCTL:-systemctl}"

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

# Rewrite the merger config's token (all other keys preserved),
# atomically. The token is the merged link's password; the merger
# reads it at startup, so a change needs a service restart.
set_cfg_token() {
  python3 -c "import json; p='$CONF'; c=json.load(open(p)); c['token']='$1'; json.dump(c, open(p,'w'), indent=2)" 2>/dev/null
}

# Re-report this host's (new) subscription URL to the merger.
re_register() {
  if [ -x "$REGISTER_SH" ]; then
    printf '正在重新上报... '
    if bash "$REGISTER_SH" >/dev/null 2>&1; then
      echo "ok"
    else
      echo "失败 —— agent 下次 5 分钟上报时会自己重试。"
    fi
  fi
}

rotate_all() {
  local copy="/tmp/sub-merge-rotate-all.sh"
  local host old_token new_token link
  [ -f "$CONF" ] || {
    echo "没有找到 $CONF —— 这台机器还没装合并服务，先跑 install.sh。"
    return 1
  }
  [ -f "$INSTALLER" ] || {
    echo "没有找到 sing-box 安装脚本 $INSTALLER，换不了凭证。"
    return 1
  }
  old_token="$(cfg_val token)" || old_token=""
  echo "正在生成新凭证..."
  cp "$INSTALLER" "$copy" || { echo "复制安装脚本失败。"; return 1; }
  # Strip the final `main "$@"` line so sourcing does not open the
  # interactive menu (single backslash: the double-backslash form
  # does NOT match and leaves main in place).
  sed -i '/^main "\$@"$/d' "$copy"
  # Phase A — node credentials, same post-change path a port change
  # takes (change_start_port + apply_ports_post): rewrite every
  # installed protocol's inbound with the new UUID and the new
  # Trojan password, validate the config BEFORE restarting
  # sing-box, then regenerate the subscription. Customers
  # (customers.env) are preserved by write_inbound; only the
  # admin UUID and admin Trojan password change.
  # BUGFIX (2026-12-05): a SIGHUP reload does NOT apply the new
  # inbound credentials — the running server keeps the old ones
  # (old nodes keep working, new nodes time out). A full restart
  # is required, and its exit code is checked: if the restart
  # fails the rotation aborts before the subscription is
  # regenerated.
  if ! bash -c 'source "$1"; set +e; load_install_env || exit 1; OLD_UUID="$WIZ_UUID"; echo "旧 UUID: $OLD_UUID"; WIZ_UUID="$(make_uuid)"; echo "新 UUID: $WIZ_UUID"; TROJAN_PASSWORD="$(make_password 18)"; echo "Trojan 密码：已轮换（新密码不打印）"; save_install_env; printf "正在重写节点配置... "; for i in "${SELECTED_IDX[@]}"; do write_inbound "$i" "${PORT_FOR[$i]}" "$WIZ_UUID" "$WIZ_NODE_NAME" || exit 1; done; save_install_env; echo "ok"; write_nginx_conf 2>/dev/null || true; if [ "${WIZ_SUBSCRIBE:-no}" != "no" ]; then start_nginx_safe 2>/dev/null || true; fi; if check_config; then printf "正在重启 sing-box... "; if svc restart sing-box; then sync_firewall; echo "ok"; else echo "重启失败，sing-box 可能已停，手动检查：systemctl status sing-box"; exit 1; fi; else echo "配置检查失败，凭证已写入但服务没重启。"; exit 1; fi; export_list >/dev/null 2>&1 || exit 1' _ "$copy"; then
    rm -f "$copy"
    echo "节点凭证轮换失败，订阅没变。"
    restore_merger_nginx
    return 1
  fi
  rm -f "$copy"
  # Phase B — the merged link itself: a new TOKEN kills the old
  # link (the token only guards fetching the node list; the nodes
  # were already killed by phase A). Same 32-char alphanumeric
  # format as sub_merge.py's _random_token. The merger reads its
  # config at startup, so it must be restarted for the new token
  # to take effect; the nginx locations are then re-applied with
  # it. Node credentials go first: if phase A fails the link is
  # untouched; if phase B fails the nodes are already new, so the
  # old link now serves the new nodes and is reported as such.
  new_token="$(tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 32)"
  if [ -z "$new_token" ] || ! set_cfg_token "$new_token"; then
    echo "节点凭证已换好，但订阅密码没换成 —— 旧链接还能用，服务的是新节点。"
    restore_merger_nginx
    re_register
    return 1
  fi
  printf '正在重启合并服务... '
  if "$SYSTEMCTL" restart sub-merge.service >/dev/null 2>&1; then
    echo "ok"
  else
    echo "失败 —— 合并服务没起来，订阅密码没换成。"
    # Revert the config so the running merger and the nginx
    # locations agree on the OLD token (the nodes are already new,
    # so the old link now serves the new nodes).
    set_cfg_token "$old_token" 2>/dev/null
    restore_merger_nginx
    re_register
    return 1
  fi
  restore_merger_nginx || return 1
  re_register
  host="$(merger_host)"
  link="$host/$new_token/sub#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85"
  echo -e "\033[1;33m新总链接：$link\033[0m"
  echo -e "\033[1;33m扫码添加订阅（备注名：合并订阅）：\033[0m"
  python3 "$INSTALL_DIR/sub_merge.py" --qr-text "$link" || echo "（二维码生成失败，用上面的链接添加）"
  echo "（旧链接、旧节点全部失效：手机上删掉旧订阅，用新链接重新添加，刷新一次就行。）"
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
  echo -e "\033[1;33m1. 换全部凭证（旧节点、旧链接立即失效）\033[0m"
  echo -e "\033[1;33m2. 查看合并状态\033[0m"
  echo -e "\033[1;33m0. 退出\033[0m"
  printf "请选择："
  read -r choice || break
  case "$choice" in
    1) rotate_all ;;
    2) show_status ;;
    0) break ;;
    *) echo "没有这个选项，输 1、2 或 0。" ;;
  esac
done
