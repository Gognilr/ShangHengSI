#!/usr/bin/env bash
# 单独安装，不启用或重启执行器/商衡业务服务。只接受已验证的固定部署目录。
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
die() { printf '%s\n' "$*" >&2; exit 1; }
usage() { printf '%s\n' '用法：sudo bash /data/apps/aireview/ops-agent/install_ops_agent.sh --check|--install'; }
case "${1:-}" in --help|-h) usage; exit 0;; --check|--install) ;; *) usage; exit 2;; esac
[[ $# == 1 ]] || { usage; exit 2; }
mode=$1
[[ $EUID == 0 ]] || die '请由宿主管理员执行。'
DEPLOY=/data/apps/aireview
SRC=$DEPLOY/ops-agent
UNIT=aireview-ops.service
AGENT=aireview-ops
SOCKET_DIR=/run/aireview-ops
LINK=$DEPLOY/.ops-socket
DEST=/usr/lib/aireview-ops
TMP_CONF=/usr/lib/tmpfiles.d/aireview-ops.conf
[[ "$(realpath -e -- "${BASH_SOURCE[0]}")" == "$SRC/install_ops_agent.sh" ]] ||
    die '仅可从固定部署目录安装经校验的发行包。'
trusted() {
    local p=$1 perms
    [[ ! -L "$p" && "$(stat -c %u -- "$p")" == 0 ]] || die '安装源必须由 root 持有且不能是符号链接。'
    perms=$(stat -c %a -- "$p")
    (( (8#$perms & 0022) == 0 )) || die '安装源或上级目录不能向组或其他用户开放写权限。'
}
for d in /data /data/apps "$DEPLOY" "$SRC"; do [[ -d "$d" ]] || die '缺少部署目录。'; trusted "$d"; done
for f in "$DEPLOY/docker-compose.yml" "$SRC/ops_agent.py" "$SRC/$UNIT" "$SRC/install_ops_agent.sh"; do
    [[ -f "$f" ]] || die '发布包缺少必需文件。'; trusted "$f"
done
for cmd in systemctl systemd-tmpfiles install getent useradd; do
    command -v "$cmd" >/dev/null || die "缺少宿主工具：$cmd"
done
[[ -x /usr/bin/python3 && -x /usr/bin/docker && -d /run/systemd/system ]] ||
    die '需要使用 systemd 的 Ubuntu、系统 Python 及 Docker CLI。'
[[ "$(getent group aireview | cut -d: -f3)" == 10001 ]] ||
    die '需先完成商衡部署准备：aireview 组 GID 必须为 10001。'
# 宿主交互账号若恰为应用 UID，便能冒充 app 的 Unix 对端；不以放宽 peer 校验兼容此布局。
if peer=$(getent passwd 10001); then
    case "$(cut -d: -f7 <<< "$peer")" in
        /usr/sbin/nologin|/sbin/nologin|/bin/false) ;;
        *) die '宿主 UID 10001 已分配给非专用账号，拒绝启用运维通道。';;
    esac
fi
[[ -S /var/run/docker.sock && "$(stat -Lc %u:%G:%a /var/run/docker.sock)" == 0:docker:660 ]] ||
    die '仅支持受限的本机 root:docker 0660 Unix socket；不支持远程或用户映射 Docker。'
if getent passwd "$AGENT" >/dev/null; then
    acct=$(getent passwd "$AGENT")
    [[ "$(cut -d: -f7 <<< "$acct")" == /usr/sbin/nologin && "$(cut -d: -f6 <<< "$acct")" == /nonexistent &&
       "$(id -u "$AGENT")" != 0 && "$(id -u "$AGENT")" != 10001 &&
       "$(id -Gn "$AGENT")" == "$AGENT" ]] || die '已有同名账号不是专用无登录账号；未修改。'
fi
if [[ -L "$LINK" ]]; then
    [[ "$(readlink -- "$LINK")" == "$SOCKET_DIR" ]] || die '当前部署的运维接口路径指向其他位置，未修改。'
elif [[ -e "$LINK" ]]; then
    [[ -d "$LINK" ]] || die '当前部署的运维接口路径不是空目录，未修改。'
    trusted "$LINK"
    [[ -z "$(find "$LINK" -mindepth 1 -maxdepth 1 -print -quit)" ]] || die '运维接口占位目录非空，未修改。'
fi
for p in "$DEST" "$SOCKET_DIR" /var/lib/aireview-ops "$TMP_CONF" "/etc/systemd/system/$UNIT"; do
    [[ ! -L "$p" ]] || die '宿主安装目标不接受符号链接。'
done
[[ ! -e "$DEST" ]] || trusted "$DEST"
for p in "$DEST/ops_agent.py" "$TMP_CONF" "/etc/systemd/system/$UNIT"; do
    [[ ! -L "$p" ]] || die '宿主安装文件不接受符号链接。'
    [[ ! -e "$p" ]] || trusted "$p"
done
[[ $mode == --install ]] || { printf '%s\n' '前置检查通过；未修改宿主状态。'; exit 0; }
systemctl is-active --quiet "$UNIT" && die '执行器正在运行；请在获准维护窗口先停止它，安装程序不会自动停服。'
if ! getent passwd "$AGENT" >/dev/null; then
    ! getent group "$AGENT" >/dev/null || die '同名组已存在，未复用。'
    useradd --system --user-group --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin "$AGENT"
fi
# 不把任何用户永久添加到 docker 组；仅本专用 unit 进程获得该补充组。
install -d -o root -g root -m 0755 "$DEST"
install -o root -g root -m 0644 "$SRC/ops_agent.py" "$DEST/ops_agent.py"
install -o root -g root -m 0644 "$SRC/$UNIT" "/etc/systemd/system/$UNIT"
install -d -o root -g root -m 0755 /usr/lib/tmpfiles.d
# 早于 Docker 的开机目录准备；执行器停止时保留目录 inode 供只读 bind mount 重连。
printf 'd %s 0750 %s aireview -\n' "$SOCKET_DIR" "$AGENT" | install -o root -g root -m 0644 /dev/stdin "$TMP_CONF"
systemd-tmpfiles --create "$TMP_CONF"
if [[ ! -L "$LINK" ]]; then
    # 只可替换上述已确认的空占位目录，绝不递归删除。
    [[ ! -d "$LINK" ]] || rmdir -- "$LINK"
    ln -s -- "$SOCKET_DIR" "$LINK"
fi
systemctl daemon-reload
printf '%s\n' '已安装代码与单元；未启用、启动或重启任何服务。下一步由管理员按获准的测试/维护窗口执行。'
