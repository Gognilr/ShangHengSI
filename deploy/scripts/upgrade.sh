#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/scripts/lib.sh"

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
trap 'die "升级在${stage}阶段失败；未自动回退，旧镜像与升级前备份均已保留。"' ERR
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
# 增量包（V33-A-02）：在备份之前核对沿用的镜像，缺失即停。
check_reused_images
stage="升级前备份"
if [ "$skip_backup" -eq 0 ]; then
  bash "$target/scripts/backup_now.sh" --wait </dev/null || die "升级前备份失败，未继续升级；请检查 worker 与备份记录"
else
  info '已指定 --skip-backup，跳过升级前备份。'
fi
stage="导入镜像"
load_release_images "$version" "$profiles"
stage="更新部署文件"
# 若现网 Caddyfile 或 caddy 片段与新包不同，先按旧版本号留备份再平滑更新，不中断内网升级。
if [ -f "$ROOT/Caddyfile" ] && [ -f "$target/Caddyfile" ] && ! cmp -s -- "$ROOT/Caddyfile" "$target/Caddyfile"; then
  cp -a "$target/Caddyfile" "$target/Caddyfile.bak-${old_version:-prev}"
  cp "$ROOT/Caddyfile" "$target/Caddyfile"
  info "已备份原 Caddyfile 为 Caddyfile.bak-${old_version:-prev} 并更新为新版本。"
fi
if [ -d "$ROOT/caddy" ]; then
  mkdir -p "$target/caddy"
  for file in "$ROOT"/caddy/*; do
    [ -f "$file" ] || continue
    base_name="$(basename "$file")"
    if [ -f "$target/caddy/$base_name" ] && ! cmp -s -- "$file" "$target/caddy/$base_name"; then
      cp -a "$target/caddy/$base_name" "$target/caddy/${base_name}.bak-${old_version:-prev}"
    fi
    cp "$file" "$target/caddy/$base_name"
  done
fi
mkdir -p "$target/server-staging" "$target/desktop-staging" "$target/.ops-socket"
# 允许 app 容器（appuser 10001:10001）在发布新版 Windows 安装包后自动清理旧暂存包。
if id -u 10001 >/dev/null 2>&1 || getent group aireview >/dev/null 2>&1; then
  chown 10001:aireview "$target/desktop-staging" 2>/dev/null || true
  chmod 0775 "$target/desktop-staging" 2>/dev/null || true
fi
cp "$ROOT/docker-compose.yml" "$ROOT/VERSION" "$ROOT/.env.example" "$target/"
cp -R "$ROOT/scripts/." "$target/scripts/"
if [ -d "$ROOT/ops-agent" ]; then mkdir -p "$target/ops-agent"; cp -R "$ROOT/ops-agent/." "$target/ops-agent/"; fi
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
# 升级成功后自动清理 server-staging 中版本 <= 新版本的旧升级包，避免持续堆积磁盘。
if command -v python3 >/dev/null 2>&1 && [ -d "$target/server-staging" ]; then
  python3 - "$target/server-staging" "$version" <<'PY' || true
import re, sys
from pathlib import Path
root, cur = Path(sys.argv[1]), sys.argv[2]
ver_re = r"(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})\.(?:0|[1-9][0-9]{0,5})(?:-rc[1-9][0-9]{0,5})?"
arc_re = re.compile(rf"^aireview-({ver_re})(?:-from-{ver_re})?\.tar\.gz$")
def key(v):
    base, _, rc = v.partition("-rc")
    return (*map(int, base.split(".")), 0 if rc else 1, int(rc) if rc else 0)
if not re.fullmatch(ver_re, cur):
    raise SystemExit(0)
cutoff = key(cur)
for entry in root.iterdir():
    if entry.is_symlink() or not entry.is_file():
        continue
    m = arc_re.fullmatch(entry.name)
    if m and key(m.group(1)) <= cutoff:
        try:
            entry.unlink()
        except OSError:
            pass
PY
fi
info "升级完成：$old_version → $version。旧镜像已保留。"
