#!/usr/bin/env bash
set -Eeuo pipefail
# 联机路径只可调用宿主安装的固定脚本与函数，不能执行暂存包内的 shell。
controlled=0
if [[ $# == 1 && $1 == --controlled ]]; then
  [[ $(realpath -e -- "${BASH_SOURCE[0]}") == /usr/lib/aireview-upgrade/upgrade.sh ]] || exit 1
  ROOT="$(pwd -P)"
  [[ $ROOT =~ ^/data/aireview-updates/([a-f0-9]{32})/release$ ]] || exit 1
  job_id=${BASH_REMATCH[1]}
  source /usr/lib/aireview-upgrade/lib.sh
  controlled=1
  shift
else
  ROOT="$(cd "$(dirname "$0")/.." && pwd)"
  source "$ROOT/scripts/lib.sh"
fi

target=/data/apps/aireview skip_backup=0 stage="前置检查"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --target)
      [ "$#" -ge 2 ] && [ -n "$2" ] && [[ "$2" != --* ]] || die '--target 缺少参数值'
      target="$2"; shift 2 ;;
    --skip-backup) skip_backup=1; shift ;;
    --yes) ASSUME_YES=1; shift ;;
    -h|--help) info '用法：sudo ./scripts/upgrade.sh [--target /data/apps/aireview] [--skip-backup] [--yes]'; exit 0 ;;
    *) die "未知参数 $1" ;;
  esac
done
trap 'die "升级在${stage}阶段失败；未自动回退，旧镜像仍保留。请检查服务状态，用 PVE 快照恢复到升级前。"' ERR
require_root
require_cmd docker sha256sum findmnt cp cmp awk mktemp
docker compose version >/dev/null 2>&1 || die "需要 Docker Compose v2"
[ -d "$target" ] || die "目标目录不存在"
target="$(cd "$target" && pwd -P)"
[ "$target" != "$(cd "$ROOT" && pwd -P)" ] || die "请在新发布包目录运行升级，不能使用目标安装目录"
[ -f "$target/.env" ] && [ -f "$target/secrets/master_key" ] || die "目标目录尚未安装系统"
package_root="$ROOT"
ROOT="$target"
backup_dir="$(resolve_path "$(env_get BACKUP_HOST_DIR)")"
old_version="$(env_get APP_VERSION)"
profiles="$(env_get COMPOSE_PROFILES)"
ROOT="$package_root"
check_storage "$target" "$backup_dir"
check_release
version="$(release_version)"
[ "$version" != "$old_version" ] || die "新版本号与已安装版本相同"
# 增量包（V33-A-02）：在快照确认与备份之前核对沿用的镜像，缺失即停。
check_reused_images
# 签名包中 Caddy 差异不再只是事后提示；先停在检查点，绝不导入镜像或替换文件。
if (( controlled )); then
  /usr/bin/python3 -I -B /usr/lib/aireview-upgrade/upgrade_agent.py gate "$job_id" || exit $?
else
  shopt -s nullglob
  pending=("$target"/caddy/*.new)
  if [[ -e "$target/Caddyfile.new" || -L "$target/Caddyfile.new" || ${#pending[@]} != 0 ]]; then
    info '存在待核对的 Caddy .new 文件；未修改服务，先人工处理。'; exit 78
  fi
  for file in "$ROOT/Caddyfile" "$ROOT"/caddy/*; do
    [[ -f "$file" ]] || continue
    cmp -s -- "$file" "$target/${file#"$ROOT/"}" || {
      info 'Caddy 配置不同；请先在获准维护窗口核对、合并候选配置，未执行升级。'; exit 78; }
  done
fi
if (( controlled )); then
  # 快照和窗口分别在短效、绑定同一作业的两次确认中核实；备份仍为强制。
  :
else
  confirm '升级前请先在 PVE 中为虚拟机创建快照。已创建请输入：已创建快照' '已创建快照'
fi
stage="升级前备份"
if [ "$skip_backup" -eq 0 ]; then
  bash "$target/scripts/backup_now.sh" --wait </dev/null || die "升级前备份失败，未继续升级；请检查 worker 与备份记录"
else
  info '已指定 --skip-backup，跳过升级前备份。'
fi
if (( controlled )); then
  # 备份结束后才封锁在途作业并停止应用与工作进程，数据库保持运行直至 Compose 切换。
  /usr/bin/python3 -I -B /usr/lib/aireview-upgrade/upgrade_agent.py quiesce "$job_id" || exit $?
fi
stage="导入镜像"
load_release_images "$version" "$profiles"
stage="更新部署文件"
cp "$ROOT/docker-compose.yml" "$ROOT/VERSION" "$ROOT/.env.example" "$target/"
cp -R "$ROOT/scripts/." "$target/scripts/"
if [ -d "$ROOT/docs" ]; then mkdir -p "$target/docs"; cp -R "$ROOT/docs/." "$target/docs/"; fi
# 模型清单与镜像中的模型一一对应，不允许现场修改，随版本整体替换（V31Q-113）。
cp "$ROOT/models.yaml" "$target/"
mkdir -p "$target/model-manifests"
cp -R "$ROOT/model-manifests/." "$target/model-manifests/"
if [ -d "$ROOT/licenses" ]; then mkdir -p "$target/licenses"; cp -R "$ROOT/licenses/." "$target/licenses/"; fi
ROOT="$target"
env_set APP_VERSION "$version"
stage="启动新版本"
compose up -d --no-build --pull never </dev/null
wait_healthy app 300
info "升级完成：$old_version → $version。旧镜像已保留。"
