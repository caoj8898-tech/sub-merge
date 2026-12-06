#!/bin/bash
# sub-merge agent/uninstall-agent.sh — remove the agent from THIS host (v3.5).
# Run by agent/install-agent.sh --uninstall (the flag itself is the
# confirmation — no prompt), by menu.sh option 5 (uninstall all:
# agent first, then the merger), and by install.sh --uninstall-all.
# Non-interactive: it never prompts; the caller confirms first.
#
# Removes: the sub-merge-agent.timer/service units (stop + disable +
# delete + daemon-reload), /opt/sub-merge-agent (register.sh,
# rotate.sh, this script), /etc/sub-merge-agent.conf and
# /etc/sub-merge-agent.include. Before removing anything, it
# best-effort unregisters this host from the merger (POST {"url": ...}
# to $MERGER_URL/$REGISTER_TOKEN/unregister) so the source leaves
# the merged subscription immediately instead of going stale after
# 900s. A failed unregister never blocks the uninstall. Does NOT
# touch the merger: /opt/sub-merge, /etc/sub-merge, sub-merge.service
# and /usr/local/bin/sub stay exactly as they are, so a host with
# both agent and merger keeps serving the merged subscription.
#
# Env overrides (for tests): AGENT_CONF, AGENT_INCLUDE_FILE,
# AGENT_INSTALL_DIR, AGENT_SYSTEMD_DIR, AGENT_SYSTEMCTL, AGENT_CURL,
# SB_INSTALL_ENV. (AGENT_CONF / AGENT_INCLUDE_FILE / SB_INSTALL_ENV
# are register.sh's names too, so `register.sh build-url` — used
# for the unregister — picks them up from the same environment.)
set -u
CONF="${AGENT_CONF:-/etc/sub-merge-agent.conf}"
INCLUDE="${AGENT_INCLUDE_FILE:-/etc/sub-merge-agent.include}"
INSTALL_DIR="${AGENT_INSTALL_DIR:-/opt/sub-merge-agent}"
SYSTEMD_DIR="${AGENT_SYSTEMD_DIR:-/etc/systemd/system}"
SYSTEMCTL="${AGENT_SYSTEMCTL:-systemctl}"
CURL="${AGENT_CURL:-curl}"
SB_INSTALL_ENV="${SB_INSTALL_ENV:-/etc/sing-box/install.env}"

echo "正在卸载 agent..."
# 1. Best-effort unregister from the merger, so this host's source
# leaves the merged subscription right away. The merger is still
# running at this point (menu option 5 / install.sh --uninstall-all
# run the agent uninstall BEFORE the merger uninstall, for exactly
# this reason). If the unregister fails — merger unreachable, bad
# token, no subscription URL to report — the source just goes stale
# after 900s; it never blocks the uninstall.
if [ -f "$CONF" ]; then
  # shellcheck disable=SC1090
  . "$CONF"  # MERGER_URL, REGISTER_TOKEN, NAME, PREFIX
  if [ -n "${MERGER_URL:-}" ] && [ -n "${REGISTER_TOKEN:-}" ] \
      && [ -x "$INSTALL_DIR/register.sh" ]; then
    _url="$(SB_INSTALL_ENV="$SB_INSTALL_ENV" AGENT_CONF="$CONF" \
      bash "$INSTALL_DIR/register.sh" build-url 2>/dev/null)" || _url=""
    if [ -n "$_url" ]; then
      _merger="${MERGER_URL%/}"
      # Minimal JSON escaping for the URL (plain URL: no quotes or
      # backslashes in practice, but escape them anyway).
      _esc="${_url//\\/\\\\}"; _esc="${_esc//\"/\\\"}"
      # v3.8: token in the X-Register-Token header, not the URL
      # (same change as register.sh; the merger still accepts the
      # old /<TOKEN>/unregister form).
      if "$CURL" -fsS --max-time 10 -X POST \
          -H 'Content-Type: application/json' \
          -H "X-Register-Token: $REGISTER_TOKEN" \
          -d "{\"url\":\"$_esc\"}" \
          "$_merger/unregister" >/dev/null 2>&1; then
        echo "已从合并服务注销本机（源立即离开总订阅）。"
      else
        echo "注销上报没成功（合并服务可能够不着），源会在 15 分钟没上报后自动掉线，继续卸载。"
      fi
    else
      echo "拼不出本机订阅链接，跳过注销（源会在 15 分钟没上报后自动掉线）。"
    fi
  else
    echo "没有合并服务地址或上报密码，跳过注销（源会在 15 分钟没上报后自动掉线）。"
  fi
else
  echo "没有 agent 配置（$CONF 不存在），跳过注销。"
fi
# 2. Stop + disable the timer and the service (ignore errors: a
# half-installed agent may have neither).
"$SYSTEMCTL" stop sub-merge-agent.timer 2>/dev/null || true
"$SYSTEMCTL" stop sub-merge-agent.service 2>/dev/null || true
"$SYSTEMCTL" disable sub-merge-agent.timer 2>/dev/null || true
"$SYSTEMCTL" disable sub-merge-agent.service 2>/dev/null || true
# 3. Remove the units, reload systemd.
rm -f "$SYSTEMD_DIR/sub-merge-agent.service" "$SYSTEMD_DIR/sub-merge-agent.timer"
"$SYSTEMCTL" daemon-reload 2>/dev/null || true
# 4. Remove the agent code.
rm -rf "$INSTALL_DIR"
# 5. Remove the agent config + node selection.
rm -f "$CONF" "$INCLUDE"
echo "agent 已卸载。合并服务（如果装在这台上）不受影响。"
exit 0
