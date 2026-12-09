#!/usr/bin/env bash
# 仅独立安装，不启用、授权或启动任何服务，不创建信任根。与普通发布包安装/升级完全分开。
set -Eeuo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
die() { printf '%s\n' "$*" >&2; exit 1; }
[[ $# == 1 && ( $1 == --check || $1 == --install ) ]] || die '用法：sudo bash install_upgrade_agent.sh --check|--install'
[[ $EUID == 0 ]] || die '仅宿主管理员可安装。'
base=/data/apps/aireview
src=$base/ops-agent
lib=/usr/lib/aireview-upgrade
unit=aireview-upgrade.service
trust() {
    local p=$1 perm
    [[ ! -L "$p" && "$(stat -c %u -- "$p")" == 0 ]] || die '目录、文件必须由 root 持有且不能为符号链接。'
    perm=$(stat -c %a -- "$p")
    (( (8#$perm & 0022) == 0 )) || die '安装源、目标及其父目录不可对组或其他人开放写入。'
}
[[ $(realpath -e -- "${BASH_SOURCE[0]}") == "$src/install_upgrade_agent.sh" ]] || die '仅可从已核验的固定安装目录运行。'
for d in /data /data/apps "$base" "$src" "$base/scripts" /etc/aireview /etc/aireview/release-trust /usr/lib /etc/systemd/system; do
    [[ -d $d ]] || die '缺少固定目录，请先按手册准备宿主。'; trust "$d"
done
for f in "$src"/{ops_agent.py,upgrade_agent.py,release_package.py,install_upgrade_agent.sh,aireview-upgrade.service} "$base"/scripts/{lib,upgrade}.sh /etc/aireview/release-trust/release-signing.pub; do
    [[ -f "$f" ]] || die '缺少已核验的升级源码或独立公钥。'; trust "$f"
done
[[ -d /run/systemd/system && -x /usr/bin/docker && -x /usr/bin/python3 && -S /var/run/docker.sock ]] || die '需要本机 systemd 与 Docker。'
/usr/bin/python3 -I -c 'from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey' || die '请从已批准的 Ubuntu 离线源准备 python3-cryptography。'
[[ $(stat -Lc %u:%G:%a /var/run/docker.sock) == 0:docker:660 && $(getent group aireview | cut -d: -f3) == 10001 ]] || die '宿主 Docker socket 或应用组不符合前提。'
uid=$(id -u aireview-ops)
[[ "$uid" != 0 && "$uid" != 10001 && $(getent passwd aireview-ops | cut -d: -f7) == /usr/sbin/nologin ]] || die '需先安装专用的低权限 O-02 服务账号。'
for p in "$lib" "/etc/systemd/system/$unit" /data/aireview-updates "$lib"/{ops_agent.py,upgrade_agent.py,release_package.py,lib.sh,upgrade.sh}; do
    if [[ -e "$p" || -L "$p" ]]; then trust "$p"; fi
done
[[ ! -e /data/aireview-updates || $(stat -c %a /data/aireview-updates) == 700 ]] || die '宿主隔离暂存目录须为 0700。'
if [[ $1 == --check ]]; then echo '前置检查通过；未修改宿主。'; exit 0; fi
systemctl is-active --quiet "$unit" && die '请在批准的维护窗口先停止升级执行器；安装程序不会中断执行。'
install -d -o root -g root -m 0700 /data/aireview-updates
install -d -o root -g root -m 0755 "$lib"
install -o root -g root -m 0644 "$src"/{ops_agent.py,upgrade_agent.py,release_package.py} "$lib"
install -o root -g root -m 0644 "$base"/scripts/{lib,upgrade}.sh "$lib"
install -o root -g root -m 0644 "$src/$unit" "/etc/systemd/system/$unit"
systemctl daemon-reload
printf '%s\n' '源码与 unit 已安装；未生成授权标志、未启用或启动服务。'
