#!/usr/bin/env bash
set -Eeuo pipefail
# 联机路径只可调用宿主安装的固定脚本与函数，不能执行暂存包内的 shell。
if [[ $# != 1 || $1 != --controlled ]]; then
  printf '%s\n' '旧 SSH 解包升级入口已停用。请通过已签名包预检与受控执行器提交；快照须人工确认，应用备份不可跳过。' >&2
  exit 78
fi
[[ $(realpath -e -- "${BASH_SOURCE[0]}") == /usr/lib/aireview-upgrade/upgrade.sh ]] || exit 78
ROOT="$(pwd -P)"
[[ $ROOT =~ ^/data/aireview-updates/([a-f0-9]{32})/release$ ]] || exit 78
job_id=${BASH_REMATCH[1]}
source /usr/lib/aireview-upgrade/lib.sh
target=/data/apps/aireview
stage=前置检查
trap 'die "升级在${stage}阶段失败；未自动回退，旧镜像仍保留。请检查服务状态，请核对备份点和迁移状态，由负责人裁决恢复。"' ERR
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
/usr/bin/python3 -I -B /usr/lib/aireview-upgrade/upgrade_agent.py gate "$job_id" || exit $?
stage="升级前备份"
bash "$target/scripts/backup_now.sh" --wait </dev/null || die "升级前备份失败，未继续升级"
stage="预载已验签镜像"
load_release_images "$version" "$profiles"
stage="验证有效站点配置"
config_plan="$(/usr/bin/python3 -I -B /usr/lib/aireview-upgrade/upgrade_agent.py config-plan "$job_id")" || exit $?
binds=(-v "$target/Caddyfile:/etc/caddy/Caddyfile:ro" -v "$target/caddy:/etc/caddy/fragments:ro")
while IFS= read -r rel; do
  [[ -n "$rel" ]] || continue
  case "$rel" in
    Caddyfile) binds[1]="$ROOT/Caddyfile:/etc/caddy/Caddyfile:ro";;
    caddy/*) binds+=(-v "$ROOT/$rel:/etc/caddy/fragments/${rel#caddy/}:ro");;
    *) die '未知配置项，保持现场不动';;
  esac
done <<< "$config_plan"
ca_mode=development
[[ ! -s "$target/secrets/ca/root.crt" ]] || ca_mode=custom
ROOT="$target"
site="$(env_get SITE_ADDRESS)"; port="$(env_get HTTPS_PORT)"; audio="$(env_get MAX_AUDIO_MB)"
ROOT="$package_root"
[[ ${audio:-500} =~ ^[0-9]{1,6}$ ]] || die '音频配置无效'
docker run --rm --pull never --network none --read-only --tmpfs /data --tmpfs /config --tmpfs /tmp   "${binds[@]}" -v "$target/secrets/ca:/run/site-ca:ro" -v "$target/certs:/etc/caddy/certs:ro"   -e "SITE_ADDRESS=${site:-localhost}" -e "HTTPS_PORT=${port:-443}" -e "CADDY_CA_MODE=$ca_mode"   -e "MAX_AUDIO_BODY_MB=$((10#${audio:-500}+20))" --entrypoint caddy "aireview-web:$version"   validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null 2>&1 || die '候选配置校验失败，原站点未切换'
stage="受控停机"
/usr/bin/python3 -I -B /usr/lib/aireview-upgrade/upgrade_agent.py quiesce "$job_id" || exit $?
/usr/bin/python3 -I -B /usr/lib/aireview-upgrade/upgrade_agent.py config-apply "$job_id" || exit $?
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
info "应用已启动，等待业务核验：$old_version → $version。旧镜像已保留。"
