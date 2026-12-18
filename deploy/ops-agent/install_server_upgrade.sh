#!/usr/bin/env bash
# 一键安装并启动内网服务器升级执行器（无签名/无 PVE 门禁）。
set -Eeuo pipefail
[ "$(id -u)" -eq 0 ] || { echo "请用 sudo 运行" >&2; exit 1; }

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
DEPLOY_DIR="${AIREVIEW_DEPLOY_DIR:-/data/apps/aireview}"
LIB_DIR="/usr/lib/aireview-server-upgrade"
UNIT="aireview-server-upgrade.service"

mkdir -p "$DEPLOY_DIR/server-staging" "$DEPLOY_DIR/.ops-socket" /data/aireview-updates "$LIB_DIR"
chmod 755 "$DEPLOY_DIR/server-staging" "$DEPLOY_DIR/.ops-socket" "$LIB_DIR"
chmod 700 /data/aireview-updates

install -o root -g root -m 0755 "$SCRIPT_DIR/server_upgrade_runner.py" "$LIB_DIR/server_upgrade_runner.py"
install -o root -g root -m 0644 "$SCRIPT_DIR/$UNIT" "/etc/systemd/system/$UNIT"

systemctl daemon-reload
systemctl enable --now "$UNIT"
sleep 1
systemctl is-active --quiet "$UNIT"
echo "已安装并启动 $UNIT；请将服务器发布包放入 $DEPLOY_DIR/server-staging/ 后在网页设置页确认升级。"
