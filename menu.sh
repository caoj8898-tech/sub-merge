#!/bin/bash
# sub-merge v3.9 menu — management menu for the merger host.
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
#      NOTE: this only rotates THIS host. CC's and Oracle's old
#      nodes survive it (their credentials live on their own
#      servers) — use option 3 to rotate all of them together.
#   2. 查看合并状态 — /status via the Unix socket.
#   3. 一键换全部服务器凭证 (v3.4) — option 1 for this host, then
#      flags every OTHER registered source (CC, Oracle) for rotation
#      in the merger's registry; each agent sees {"rotate": true}
#      on its next report (within ~5 minutes), rotates locally
#      (agent/rotate.sh) and re-reports with a new UUID, which
#      clears the flag. After that, every server's old nodes and
#      the old link are dead. The other agents must be on v3.4
#      (re-install the agent once) for the flag to take effect.
#   4. 卸载合并服务 (v3.4) — removes the merger from this host
#      (service, /opt/sub-merge, /etc/sub-merge, `sub` shortcut,
#      the merger's nginx locations). The agent is NOT touched.
#   5. 卸载全部（合并器+agent） (v3.5) — removes BOTH the agent
#      and the merger from this host. Agent first (its unregister
#      POST needs the merger still running), then the merger
#      (option 4's logic, exec'd). After that this host stops
#      serving the merged subscription and stops reporting its
#      own nodes. A host with only one of the two installed just
#      removes that one and does not error.
#   6. 换注册密钥 (v3.8) — rotates the REGISTER_TOKEN itself. The
#      old token keeps working for 24 hours so the three agents
#      can pick up the new one on their next report (within
#      ~5 minutes each updates its own /etc/sub-merge-agent.conf);
#      after 24h the old token is refused outright. The merger is
#      restarted and the nginx locations are re-applied with both
#      tokens, so old-token agents can still reach it through the
#      tunnel during the grace window. New agent installs must use
#      the new token (printed at the end).
#   0. 退出
#
# Env overrides (for tests): MENU_CONF, MENU_INSTALL_DIR, MENU_SOCK,
# MENU_INSTALL_ENV, MENU_INSTALLER, MENU_REGISTER_SH,
# MENU_AGENT_UNINSTALL_SH.
# No --qr-text / --rotate flag: the menu is the interface;
# install.sh stays the installer.
set -u
CONF="${MENU_CONF:-/etc/sub-merge/config.json}"
INSTALL_DIR="${MENU_INSTALL_DIR:-/opt/sub-merge}"
SOCK="${MENU_SOCK:-/run/sub-merge/sub-merge.sock}"
INSTALL_ENV="${MENU_INSTALL_ENV:-/etc/sing-box/install.env}"
INSTALLER="${MENU_INSTALLER:-/etc/sing-box/installer.sh}"
REGISTER_SH="${MENU_REGISTER_SH:-/opt/sub-merge-agent/register.sh}"
AGENT_UNINSTALL_SH="${MENU_AGENT_UNINSTALL_SH:-/opt/sub-merge-agent/uninstall-agent.sh}"
SYSTEMCTL="${MENU_SYSTEMCTL:-systemctl}"

# Read one key from the merger config (same pattern as install.sh).
cfg_val() {
  python3 -c "import json; print(json.load(open('$CONF'))['$1'])" 2>/dev/null
}

# Where does the merged link live? Shared derivation (v3.4):
# merger-url.sh, installed by install.sh next to this menu.
# Priority: config "listen" tcp:port -> http://<IP>:<port>;
# tunnel domain -> https://<domain>; else http://<IP>:<nginx-port>
# (default 8080, omitted only for 80). See merger-url.sh.
merger_host() {
  MERGER_URL_CONF="$CONF" MERGER_URL_INSTALL_ENV="$INSTALL_ENV" \
    bash "$INSTALL_DIR/merger-url.sh" 2>/dev/null
}

# write_nginx_conf rewrites the whole sing-box nginx config and wipes
# the merger's locations out of it (same as install-agent.sh's
# refresh). On the merger host, put them straight back with the
# shared helper, using the CURRENT token/register token from the
# config (a UUID rotation does not change them). Safe to call on
# success or failure; a non-merger host has no config/helper and
# this is a no-op.
restore_merger_nginx() {
  local tok reg prev
  [ -f "$CONF" ] && [ -x "$INSTALL_DIR/nginx-apply.sh" ] || return 0
  tok="$(cfg_val token)" || return 0
  reg="$(cfg_val register_token)" || return 0
  [ -n "$tok" ] && [ -n "$reg" ] && [ "$tok" != "CHANGE-ME" ] || return 0
  # v3.8: a rotated-away register token (menu option 6) keeps its
  # nginx locations during its grace window, so old-token agents
  # can still reach the merger through the tunnel until they pick
  # up the new token. Missing key (never rotated) just means no
  # third argument.
  prev="$(cfg_val previous_register_token 2>/dev/null)" || prev=""
  printf '正在重新刷 nginx 转发... '
  if [ -n "$prev" ] && [ "$prev" != "$reg" ]; then
    _rc=0; bash "$INSTALL_DIR/nginx-apply.sh" "$tok" "$reg" "$prev" >/dev/null || _rc=$?
  else
    _rc=0; bash "$INSTALL_DIR/nginx-apply.sh" "$tok" "$reg" >/dev/null || _rc=$?
  fi
  if [ "$_rc" = "0" ]; then
    echo "ok（合并服务转发已恢复）"
  else
    echo "失败 —— 手动跑：bash $INSTALL_DIR/nginx-apply.sh <TOKEN> <REGISTER_TOKEN>"
    return 1
  fi
}

# Rewrite the merger config's token (all other keys preserved),
# atomically. The token is the merged link's password; the merger
# reads it at startup, so a change needs a service restart.
# v3.8: values pass via argv, never interpolated into the python
# one-liner (a token with a quote in it used to break the quoting
# and could inject code); the config is forced 0600 after writing.
set_cfg_token() {
  python3 - "$CONF" "$1" <<'PYEOF' 2>/dev/null
import json, os, sys
path, token = sys.argv[1], sys.argv[2]
c = json.load(open(path))
c["token"] = token
with open(path, "w") as f:
    json.dump(c, f, indent=2)
os.chmod(path, 0o600)
PYEOF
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

# Option 3 (v3.4): rotate this host AND every other registered
# server, in one menu action. This host goes through rotate_all
# (new UUID + Trojan password + TOKEN, new link + QR). The others
# are flagged in the merger's registry via --request-rotate-all:
# each agent sees {"rotate": true} on its next report (within
# ~5 minutes), rotates locally (agent/rotate.sh) and re-reports
# with a new UUID, which clears its flag. The other agents must be
# on v3.4 (re-install the agent once) for the flag to take effect;
# an old agent without rotate.sh just logs a warning and the flag
# stays set until it is upgraded.
rotate_all_servers() {
  local uuid flagged
  [ -f "$CONF" ] || {
    echo "没有找到 $CONF —— 这台机器还没装合并服务，先跑 install.sh。"
    return 1
  }
  echo "一键换全部服务器凭证：先换本机（DD）的 UUID、Trojan 密码和订阅密码，"
  echo "再让 CC、Oracle 在下次上报（5 分钟内）时自动轮换自己的凭证。"
  echo "换完之后，所有服务器的旧节点和旧总链接全部失效。"
  printf "确认吗？(y/N) "
  read -r ans || return 1
  case "$ans" in
    y|Y) ;;
    *) echo "已取消。"; return 0 ;;
  esac
  # Capture the UUID BEFORE rotate_all changes it: the registry
  # still has this host under this UUID, so --request-rotate-all
  # can resolve this host's NAME and exclude it. The NEW UUID is
  # only in the registry once the re-register inside rotate_all
  # lands — relying on it would flag this host again if that
  # re-register was slow. (The old entry, same name, stays in the
  # registry until pruned — excluding by name is what keeps DD
  # from being flagged again.)
  uuid="$(grep -E '^WIZ_UUID=' "$INSTALL_ENV" 2>/dev/null | cut -d= -f2- | tr -d "\"'")"
  if [ -z "$uuid" ]; then
    echo "读不到本机 UUID，CC、Oracle 没有被标记轮换。"
    return 1
  fi
  rotate_all || return 1
  printf '正在标记其他服务器轮换... '
  if flagged="$(python3 "$INSTALL_DIR/sub_merge.py" --config "$CONF" --request-rotate-all "$uuid" 2>&1)"; then
    echo "$flagged"
  else
    echo "失败 —— CC、Oracle 没有被标记，下次上报不会轮换。"
    echo "$flagged"
    return 1
  fi
  echo "本机已换好。CC、Oracle 会在下次上报（5 分钟内）时自动轮换凭证并重新上报，旧节点随之失效。"
}

# Option 6 (v3.8): rotate the REGISTER_TOKEN itself. The old
# token keeps working for 24 hours (REGISTER_TOKEN_GRACE_SECONDS
# in sub_merge.py) so the three agents can pick it up on their
# next report — each one rewrites its own /etc/sub-merge-agent.conf
# when the merger hands it the new token in the register response,
# and re-reports with it within ~5 minutes. After 24h the old
# token is refused outright. The merger is restarted (it reads its
# tokens at startup) and the nginx locations are re-applied with
# both tokens, so old-token agents can still reach it through the
# tunnel during the grace window. The merged link (TOKEN) and all
# node credentials are untouched by this option.
rotate_register_token() {
  local old_token new_token now ans
  [ -f "$CONF" ] || {
    echo "没有找到 $CONF —— 这台机器还没装合并服务，先跑 install.sh。"
    return 1
  }
  old_token="$(cfg_val register_token)" || old_token=""
  [ -n "$old_token" ] && [ "$old_token" != "CHANGE-ME" ] || {
    echo "读不到注册密钥，换不了。"
    return 1
  }
  echo "换注册密钥：生成新的 REGISTER_TOKEN，旧密钥在 24 小时内仍可用，"
  echo "三台 agent 会在下次上报（5 分钟内）时自动拿到新密钥并更新自己的配置。"
  echo "24 小时后旧密钥彻底失效。总链接和节点凭证不受影响。"
  printf "确认吗？(y/N) "
  read -r ans || return 1
  case "$ans" in
    y|Y) ;;
    *) echo "已取消。"; return 0 ;;
  esac
  new_token="$(tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 32)"
  [ -n "$new_token" ] || {
    echo "生成新密钥失败。"
    return 1
  }
  now="$(date +%s)"
  # Values pass via argv, never interpolated into the python code
  # (same rule as set_cfg_token); the config is forced 0600.
  if ! python3 - "$CONF" "$old_token" "$new_token" "$now" <<'PYEOF' 2>/dev/null
import json, os, sys
path, old, new, now = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
c = json.load(open(path))
c["previous_register_token"] = old
c["register_token"] = new
c["register_token_rotated_at"] = int(now)
with open(path, "w") as f:
    json.dump(c, f, indent=2)
os.chmod(path, 0o600)
PYEOF
  then
    echo "写配置失败，注册密钥没换。"
    return 1
  fi
  printf '正在重启合并服务... '
  if "$SYSTEMCTL" restart sub-merge.service >/dev/null 2>&1; then
    echo "ok"
  else
    echo "失败 —— 合并服务没起来，注册密钥没换成。"
    return 1
  fi
  restore_merger_nginx || return 1
  echo -e "\033[1;33m新注册密钥：$new_token\033[0m"
  echo "（旧密钥 24 小时内仍可用；agent 下次上报时自动更新，之后旧密钥失效。）"
  echo "新装 agent 请用新密钥：bash agent/install-agent.sh --merger-url <合并服务地址> --register-token $new_token"
}

# Option 4 (v3.4): uninstall the merger from this host. The shared
# uninstall.sh does the work (and deletes itself along with
# /opt/sub-merge, which contains this menu), so exec it: the menu
# process becomes the uninstaller and never returns to the loop.
uninstall_merger() {
  local ans
  echo "卸载本机合并服务：停止服务、删除 /opt/sub-merge、/etc/sub-merge、/usr/local/bin/sub，并清除 nginx 里的合并转发。"
  echo "agent（如果装了）不受影响，仍会向它指向的合并服务上报。"
  printf "确认卸载吗？(y/N) "
  read -r ans || return 1
  case "$ans" in
    y|Y) ;;
    *) echo "已取消。"; return 0 ;;
  esac
  if [ -x "$INSTALL_DIR/uninstall.sh" ]; then
    exec bash "$INSTALL_DIR/uninstall.sh"
  else
    echo "没有找到 $INSTALL_DIR/uninstall.sh，卸载不了。"
    return 1
  fi
}

# Option 5 (v3.5): uninstall BOTH the agent and the merger from
# this host, in one action. Agent FIRST: its unregister POST needs
# the merger still running (the agent uninstall does that step), so
# the source leaves the merged subscription immediately. Then the
# merger, via option 4's shared uninstaller — exec'd, like option 4,
# because it deletes /opt/sub-merge (this menu) and exits.
# Either side may be missing: a host with only the agent removes
# just the agent (the merger step still runs and removes nothing),
# a host with only the merger skips the agent step with a note.
# The combined success message comes from uninstall.sh (it knows
# UNINSTALL_ALL=1 was set); it is printed before /opt/sub-merge
# is deleted, same self-deletion handling as option 4.
uninstall_all() {
  local ans
  echo "卸载全部：先卸载 agent（并从合并服务注销本机），再卸载合并服务。"
  echo "之后本机不再提供总订阅，也不再上报自己的节点。"
  printf "确认卸载全部吗？(y/N) "
  read -r ans || return 1
  case "$ans" in
    y|Y) ;;
    *) echo "已取消。"; return 0 ;;
  esac
  if [ -x "$AGENT_UNINSTALL_SH" ]; then
    echo "正在卸载 agent..."
    bash "$AGENT_UNINSTALL_SH" || echo "agent 卸载时有点问题，继续卸载合并服务。"
  else
    echo "本机没装 agent（找不到 $AGENT_UNINSTALL_SH），只卸载合并服务。"
  fi
  if [ -x "$INSTALL_DIR/uninstall.sh" ]; then
    UNINSTALL_ALL=1 exec bash "$INSTALL_DIR/uninstall.sh"
  else
    echo "没有找到 $INSTALL_DIR/uninstall.sh，合并服务卸载不了。"
    return 1
  fi
}

while true; do
  echo ""
  echo -e "\033[1;32m== sub-merge 管理菜单 ==\033[0m"
  echo -e "\033[1;33m1. 换全部凭证（旧节点、旧链接立即失效）\033[0m"
  echo -e "\033[1;33m2. 查看合并状态\033[0m"
  echo -e "\033[1;33m3. 一键换全部服务器凭证\033[0m"
  echo -e "\033[1;33m4. 卸载合并服务\033[0m"
  echo -e "\033[1;33m5. 卸载全部（合并器+agent）\033[0m"
  echo -e "\033[1;33m6. 换注册密钥（旧密钥 24 小时内仍可用）\033[0m"
  echo -e "\033[1;33m0. 退出\033[0m"
  printf "请选择："
  read -r choice || break
  case "$choice" in
    1) rotate_all ;;
    2) show_status ;;
    3) rotate_all_servers ;;
    4) uninstall_merger ;;
    5) uninstall_all ;;
    6) rotate_register_token ;;
    0) break ;;
    *) echo "没有这个选项，输 1、2、3、4、5、6 或 0。" ;;
  esac
done
