#!/bin/bash
# sub-merge v3.2 menu — management menu for the merger host.
# Installed to /opt/sub-merge/menu.sh by install.sh, with a `sub`
# shortcut in /usr/local/bin. Run it ON the merger host (DD):
#   sub
#
# Menu (user request 2026-12-05 14:09 CST, mockup confirmed):
#   1. 换订阅密码 — client TOKEN only, register token untouched.
#      Writes the new token to config, restarts the service,
#      re-applies nginx (old token's locations are removed by
#      nginx-apply.sh), prints the new merged link + the same
#      terminal QR install.sh prints. Old link stops working at
#      once; re-add the new link on the phone. All automatic.
#   2. 查看合并状态 — /status via the Unix socket.
#   0. 退出
#
# Env overrides (for tests): MENU_CONF, MENU_INSTALL_DIR, MENU_SOCK,
# MENU_INSTALL_ENV. No --qr-text / --rotate flag: the menu is the
# interface; install.sh stays the installer.
set -u
CONF="${MENU_CONF:-/etc/sub-merge/config.json}"
INSTALL_DIR="${MENU_INSTALL_DIR:-/opt/sub-merge}"
SOCK="${MENU_SOCK:-/run/sub-merge/sub-merge.sock}"
INSTALL_ENV="${MENU_INSTALL_ENV:-/etc/sing-box/install.env}"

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

rotate_token() {
  local old_token new_token reg_token host link
  [ -f "$CONF" ] || {
    echo "没有找到 $CONF —— 这台机器还没装合并服务，先跑 install.sh。"
    return 1
  }
  old_token="$(cfg_val token)" || {
    echo "读不出 $CONF 里的 token。"
    return 1
  }
  echo "正在生成新订阅密码..."
  # Same formula as sub_merge.py _random_token (24 random bytes,
  # urlsafe base64, no padding, '-' -> 'x', '_' -> 'y'): 32 chars,
  # letters + digits only. Only the token changes; every other
  # field (register_token, sources, listen) is left alone.
  new_token="$(python3 - "$CONF" "$old_token" <<'PYEOF'
import base64, json, os, sys
path, old = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8") as f:
    cfg = json.load(f)
while True:
    new = base64.urlsafe_b64encode(os.urandom(24)).decode().rstrip("=").replace("-", "x").replace("_", "y")
    if new != old:
        break
cfg["token"] = new
with open(path, "w", encoding="utf-8") as f:
    json.dump(cfg, f, indent=2)
print(new)
PYEOF
)" || { echo "写新密码失败，配置没动。"; return 1; }
  echo "已写入 $CONF（上报密码没动）"
  printf '正在重启合并服务... '
  if systemctl restart sub-merge.service; then
    echo "ok"
  else
    echo "失败 —— 新密码已写入配置，但服务没重启起来，手动跑：systemctl restart sub-merge.service"
    return 1
  fi
  reg_token="$(cfg_val register_token)" || {
    echo "读不出 $CONF 里的 register_token，nginx 没刷 —— 手动跑：bash $INSTALL_DIR/nginx-apply.sh $new_token <REGISTER_TOKEN>"
    return 1
  }
  printf '正在重新刷 nginx 转发... '
  if bash "$INSTALL_DIR/nginx-apply.sh" "$new_token" "$reg_token" >/dev/null; then
    echo "ok（旧密码的转发已删掉）"
  else
    echo "失败 —— 服务已在用新密码，但 nginx 转发还是旧的，手动跑：bash $INSTALL_DIR/nginx-apply.sh $new_token $reg_token"
    return 1
  fi
  host="$(merger_host)"
  link="$host/$new_token/sub#%E5%90%88%E5%B9%B6%E8%AE%A2%E9%98%85"
  echo -e "\033[1;33m新总链接：$link\033[0m"
  echo -e "\033[1;33m扫码添加订阅（备注名：合并订阅）：\033[0m"
  python3 "$INSTALL_DIR/sub_merge.py" --qr-text "$link" || echo "（二维码生成失败，用上面的链接添加）"
  echo "（旧链接已失效，手机上删掉旧订阅，重新加这条新的就行。）"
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
  echo -e "\033[1;33m1. 换订阅密码（旧链接立即失效，打印新总链接）\033[0m"
  echo -e "\033[1;33m2. 查看合并状态\033[0m"
  echo -e "\033[1;33m0. 退出\033[0m"
  printf "请选择："
  read -r choice || break
  case "$choice" in
    1) rotate_token ;;
    2) show_status ;;
    0) break ;;
    *) echo "没有这个选项，输 1、2 或 0。" ;;
  esac
done
