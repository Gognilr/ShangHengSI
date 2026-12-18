#!/usr/bin/env bash
set -Eeuo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
source "$ROOT/scripts/lib.sh"
repo="$(cd "$ROOT/.." && pwd)"
version="${1:-}"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-rc[1-9][0-9]*)?$ ]] || die '用法：build_release.sh 版本（可带 -rc1） --models 目录 [--out 目录] [--base 上一版发布包目录] [--windows-release Windows 独立发票客户端发布根目录] [--desktop-release 正式桌面客户端发布目录] [--signing-key 离线服务器 Ed25519 PEM 私钥]'
shift
out="$repo/release"
models="" base="" windows_release="" desktop_release="" signing_key=""
while [ "$#" -gt 0 ]; do
  [ "$#" -ge 2 ] || die '缺少参数值'
  case "$1" in
    --out) out="$2" ;;
    --models) [ -z "$models" ] || die '模型目录参数重复'; models="$2" ;;
    --base) [ -z "$base" ] || die '基准包参数重复'; base="$2" ;;
    --windows-release) [ -z "$windows_release" ] || die 'Windows 客户端发布目录参数重复'; windows_release="$2" ;;
    --signing-key) [ -z "$signing_key" ] || die '签名参数重复'; signing_key="$2" ;;
    --desktop-release) [ -z "$desktop_release" ] || die '正式桌面客户端发布目录参数重复'; desktop_release="$2" ;;
    *) die '未知参数' ;;
  esac
  shift 2
done
[ -n "$models" ] && [ -d "$models" ] || die '必须提供 --models 离线模型目录'
require_cmd git docker tar sha256sum

# 只收录同一版本、清单校验通过的 OCR 安装包和便携包，沿用固定下载名。
stage_windows_packages() {
  local release="$1" destination="$2" manifest prefix client_version suffix file stable digest
  local -a setups=("$release"/windows/ShanghengInvoice_*_x64_ocr-setup.exe)
  manifest="$release/evidence/windows.sha256"
  [ -f "$manifest" ] && [ "${#setups[@]}" -eq 1 ] && [ -f "${setups[0]}" ] || die 'Windows 客户端发布目录须含唯一的 OCR 安装包及 evidence/windows.sha256'
  prefix="${setups[0]##*/}"
  client_version="${prefix#ShanghengInvoice_}"
  client_version="${client_version%_x64_ocr-setup.exe}"
  [[ "$client_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die 'Windows 客户端版本格式不正确'
  mkdir -p "$destination"
  for suffix in '_ocr-setup.exe' '_ocr-portable.zip'; do
    file="ShanghengInvoice_${client_version}_x64$suffix"
    stable="ShanghengInvoice-x64${suffix//_/-}"
    # Git Bash 的 sha256sum 默认在二进制文件名前加 *，两种写法合计也只能命中一次。
    digest="$(awk -v file="$file" '
      { sub(/\r$/, "") }
      $2 == file || $2 == ("*" file) { print (NF == 2 ? $1 : "-") }
    ' "$manifest")"
    [[ "$digest" =~ ^[[:xdigit:]]{64}$ ]] || die "Windows 客户端校验清单缺少唯一的 SHA-256：$file"
    [ -f "$release/windows/$file" ] || die "Windows 客户端文件不存在：$file"
    cp "$release/windows/$file" "$destination/$stable"
    (cd "$destination" && printf '%s  %s\n' "$digest" "$stable" | sha256sum -c -) || die "Windows 客户端文件校验失败：$file"
  done
  printf '{"version":"%s"}\n' "$client_version" > "$destination/version.json"
}

# 收录正式桌面客户端签名更新通道产物（V39-A-03），独立于发票 OCR 双包，严禁收录任何私钥。
stage_desktop_release() {
  local release="$1" destination="$2" installer digest
  [ -d "$release" ] || die "正式桌面客户端发布目录不存在：$release"
  [ -f "$release/latest.json" ] && [ -s "$release/latest.json.sig" ] || die '正式桌面客户端发布目录须含 latest.json 与非空 latest.json.sig'
  if find "$release" -maxdepth 2 -type f \( -name '*.key' -o -name '*.pem' \) | grep -q .; then
    die '正式桌面客户端发布目录禁止包含 .key 或 .pem 密钥文件'
  fi
  read -r installer digest < <("${py[@]}" -c '
import json, re, sys
m = json.load(open(sys.argv[1], encoding="utf-8"))
pkg = m.get("package") or {}
fn = pkg.get("filename", "")
sha = pkg.get("sha256", "")
if not re.fullmatch(r"ShanghengSI-[0-9]+\.[0-9]+\.[0-9]+(-rc[1-9][0-9]*)?-x64-setup\.exe", fn):
    sys.exit("invalid filename")
if not re.fullmatch(r"[0-9a-fA-F]{64}", sha):
    sys.exit("invalid sha256")
if not pkg.get("signature"):
    sys.exit("missing package signature")
print(fn, sha.lower())
' "$(host_path "$release/latest.json")" | tr -d '\r') || die 'latest.json 格式、文件名、SHA-256 或包签名不合法'
  [ -f "$release/$installer" ] || die "正式桌面客户端安装包不存在：$installer"
  mkdir -p "$destination"
  cp "$release/latest.json" "$release/latest.json.sig" "$release/$installer" "$destination/"
  (cd "$destination" && printf '%s  %s\n' "$digest" "$installer" | sha256sum -c -) || die "正式桌面客户端安装包 SHA-256 校验失败：$installer"
}

# 构建机 Python 3.11+（V33-A-01）：以能真正执行为准，Windows 应用商店的占位程序会执行失败而被跳过；PYTHON=命令 可指定。
py_ok() { "$@" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1 </dev/null; }
if [ -n "${PYTHON:-}" ]; then
  read -r -a py <<< "$PYTHON"
  py_ok "${py[@]}" || die "PYTHON 指定的命令不可用或版本低于 3.11：$PYTHON"
else
  py=()
  for candidate in python3 python 'py -3'; do
    read -r -a try <<< "$candidate"
    if command -v "${try[0]}" >/dev/null 2>&1 && py_ok "${try[@]}"; then py=("${try[@]}"); break; fi
  done
  [ "${#py[@]}" -gt 0 ] || die '找不到可用的 Python 3.11+（已试 python3、python、py -3），可用 PYTHON=命令 指定'
fi
# Git Bash 自动改写容器内绝对路径；只转换明确的宿主路径（Q-165）。
host_path() { if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s' "$1"; fi; }
export MSYS_NO_PATHCONV=1
[ -z "$(git -C "$(host_path "$repo")" status --porcelain)" ] || die '工作区不干净，请先提交或使用干净的隔离源码副本'
# 模型清单使用 YAML 的 JSON 子集，构建机只需 Python 3.11+ 标准库。
model_commands="$("${py[@]}" "$(host_path "$ROOT/scripts/prepare_models.py")" "$(host_path "$repo")" "$(host_path "$models")" | tr -d '\r')" || die '离线模型校验失败'
names=(backend web converter db)
if printf '%s\n' "$model_commands" | grep -q '^transcriber'; then names+=(transcriber); fi
if printf '%s\n' "$model_commands" | grep -q '^translator'; then names+=(translator); fi
# 增量包（V33-A-02）：按各镜像构建目录相对基准版本标签的源码差异决定重建或沿用，不按镜像 ID（构建不可复现）。
# 模型文件不进仓库，但 MANIFEST 在构建目录里，换模型必然产生差异；backend/tests 的改动也触发重建，宁多勿漏。
declare -A image_dir=([backend]=backend [web]=frontend [converter]=converter [db]=deploy/db [transcriber]=transcriber [translator]=translator)
declare -A base_id=() base_from=()
build=() reuse=() base_version=""
if [ -n "$base" ]; then
  [ -f "$base/VERSION" ] && [ -f "$base/images/images.txt" ] || die '--base 须为上一版发布包解包后的目录（含 VERSION 与 images/images.txt）'
  base_version="$(tr -d '\r\n' < "$base/VERSION")"
  [[ "$base_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+(-rc[1-9][0-9]*)?$ ]] || die '基准包 VERSION 格式不正确'
  [ "$base_version" != "$version" ] || die '新版本号与基准版本相同'
  git -C "$(host_path "$repo")" rev-parse -q --verify "refs/tags/v$base_version^{commit}" >/dev/null || die "本地缺少基准版本标签 v$base_version"
  while read -r tag id; do
    [ -n "${id:-}" ] || continue
    name="${tag#aireview-}"; name="${name%%:*}"
    base_id[$name]="$id"; base_from[$name]="$base_version"
  done < <(tr -d '\r' < "$base/images/images.txt")
  # 基准包本身是增量包时，它沿用的镜像可以继续沿用（服务器上按 ID 核对）。
  if [ -f "$base/images/reuse.txt" ]; then
    while read -r name from id; do
      [ -n "${id:-}" ] || continue
      base_id[$name]="$id"; base_from[$name]="$from"
    done < <(tr -d '\r' < "$base/images/reuse.txt")
  fi
  for name in "${names[@]}"; do
    if [ -n "${base_id[$name]:-}" ] && git -C "$(host_path "$repo")" diff --quiet "v$base_version" HEAD -- "${image_dir[$name]}"; then
      reuse+=("$name")
    else
      build+=("$name")
    fi
  done
  info "沿用 $base_version 的镜像：${reuse[*]:-无}；重建：${build[*]:-无}"
else
  build=("${names[@]}")
fi
built() { local n; for n in "${build[@]}"; do [ "$n" = "$1" ] && return 0; done; return 1; }
mkdir -p "$out"
out="$(cd "$out" && pwd)"
package_name="aireview-$version${base_version:+-from-$base_version}"
package="$out/$package_name"
[ ! -e "$package" ] && [ ! -e "$package.tar.gz" ] && [ ! -e "$package.tar.gz.sig" ] || die '输出已存在，请使用新的输出目录'
if built backend; then docker build --target runtime -t "aireview-backend:$version" "$(host_path "$repo/backend")"; fi
if built web; then docker build -t "aireview-web:$version" "$(host_path "$repo/frontend")"; fi
if built converter; then docker build -t "aireview-converter:$version" "$(host_path "$repo/converter")"; fi
if built db; then docker build -t "aireview-db:$version" "$(host_path "$ROOT/db")"; fi
if built transcriber; then docker build -t "aireview-transcriber:$version" "$(host_path "$repo/transcriber")"; fi
if built translator; then docker build -t "aireview-translator:$version" "$(host_path "$repo/translator")"; fi
# 每项按清单断网冒烟；沿用的镜像已在基准版本冒烟过，不再重复。转写在独立镜像内执行，不在 worker 加载。
while IFS=$'\t' read -r model_image smoke; do
  built "$model_image" || continue
  docker run --rm --network none -v "$(host_path "$ROOT/models.yaml"):/etc/aireview/models.yaml:ro" -e LOCAL_MODELS_FILE=/etc/aireview/models.yaml "aireview-$model_image:$version" sh -ec "$smoke"
done <<< "$model_commands"

if built backend; then
  docker run --rm --network none "aireview-backend:$version" sh -ec 'pip check; pg_dump --version | grep " 16\."; python -c "import app.main"'  # OCR 断网冒烟在上面的 models.yaml 循环中（model-check ocr --smoke）
fi
if built web; then docker run --rm --network none "aireview-web:$version" test -s /srv/frontend/index.html; fi
if built converter; then
  docker run --rm --network none --read-only --tmpfs /tmp --tmpfs /spool:uid=10002,gid=10001 --cap-drop ALL --security-opt no-new-privileges:true -v "$(host_path "$repo/backend/tests/fixtures/legacy"):/fixtures:ro" "aireview-converter:$version" sh -ec 'soffice -env:UserInstallation=file:///tmp/check --headless --convert-to docx --outdir /tmp /fixtures/contract_basic.doc >/dev/null; test -s /tmp/contract_basic.docx; echo "converter offline OK"'
fi
mkdir -p "$package/images" "$package/scripts" "$package/docs"
images=()
for name in "${build[@]}"; do images+=("aireview-$name:$version"); done
# 只有部署文件变化时没有镜像 tar，images.txt 为空。
if [ "${#images[@]}" -gt 0 ]; then
  docker save -o "$(host_path "$package/images/aireview-images-$version.tar")" "${images[@]}"
  # RepoTags[0] 可能是同一镜像的旧标签；清单须记录本次 docker save 的确切标签。
  for tag in "${images[@]}"; do
    image_id="$(docker image inspect --format '{{.Id}}' "$tag")"
    [[ "$image_id" =~ ^sha256:[0-9a-f]{64}$ ]] || die '镜像 ID 格式不正确'
    printf '%s %s\n' "$tag" "$image_id"
  done > "$package/images/images.txt"
else
  : > "$package/images/images.txt"
fi
# 每行“镜像名 基准版本 镜像 ID”；升级时按 ID 核对服务器已有该镜像，再打上新版本标签。
if [ -n "$base" ]; then
  : > "$package/images/reuse.txt"
  for name in "${reuse[@]}"; do printf '%s %s %s\n' "$name" "${base_from[$name]}" "${base_id[$name]}" >> "$package/images/reuse.txt"; done
fi
sed -e '/# build-begin/,/# build-end/d' -e 's|../transcriber/models/asr/MANIFEST.sha256|./model-manifests/asr.sha256|g' -e 's|../translator/models/mt/MANIFEST.sha256|./model-manifests/mt.sha256|g' "$ROOT/docker-compose.yml" > "$package/docker-compose.yml"
cp "$ROOT/Caddyfile" "$ROOT/.env.example" "$ROOT/models.yaml" "$package/"
mkdir -p "$package/licenses" "$package/model-manifests"
cp -R "$ROOT/licenses/models" "$package/licenses/"
cp "$repo/transcriber/models/asr/MANIFEST.sha256" "$package/model-manifests/asr.sha256"
cp "$repo/translator/models/mt/MANIFEST.sha256" "$package/model-manifests/mt.sha256"
# 未启用 asr 的构建，安装时同样默认关闭，避免请求不存在的镜像。
if ! printf '%s\n' "$model_commands" | grep -q '^transcriber'; then
  sed -i 's/^COMPOSE_PROFILES=.*/COMPOSE_PROFILES=/' "$package/.env.example"
fi
# 只列出模板与片段，绝不复制生成的下载页、证书或 secrets/。
mkdir -p "$package/caddy"
cp "$ROOT/caddy/"{development.global,development.tls,custom.global,custom.tls,start.sh,cert.html.template} "$package/caddy/"
cp "$ROOT/scripts/"{lib.sh,install.sh,upgrade.sh,backup_now.sh,restore.sh,rotate_key.sh} "$package/scripts/"
# 可选宿主执行器只打包源码和人工安装说明；常规安装/升级绝不注册或启用 systemd 单元。
mkdir -p "$package/ops-agent"
cp "$ROOT/ops-agent/"{ops_agent.py,aireview-ops.service,install_ops_agent.sh,README.md,upgrade_agent.py,aireview-upgrade.service,install_upgrade_agent.sh,server_upgrade_runner.py,aireview-server-upgrade.service,install_server_upgrade.sh} "$package/ops-agent/"
# 保持容器和可选宿主使用同一签名/归档解析器；只携带源码，不安装执行器，不附信任密钥。
cp "$repo/backend/app/ops/release_package.py" "$package/ops-agent/release_package.py"

chmod +x "$package/scripts/"*.sh
if [ -f "$repo/docs/ops/运维说明.md" ]; then cp "$repo/docs/ops/运维说明.md" "$package/docs/"; else info '警告：M8-04 运维说明尚未生成'; fi
# 复用旧执行器已允许的运维手册；前缀是签名覆盖的本版纯文本公告，不增归档权限。
if [ -f "$package/docs/运维说明.md" ]; then
  "${py[@]}" "$(host_path "$ROOT/scripts/stamp_release_note.py")" "$version" "$(host_path "$repo/backend/app/auth/release_notes.json")" "$(host_path "$package/docs/运维说明.md")"
fi
printf '%s\n' "$version" > "$package/VERSION"
if [ -n "$windows_release" ]; then stage_windows_packages "$windows_release" "$package/downloads/windows"; fi
if [ -n "$desktop_release" ]; then stage_desktop_release "$desktop_release" "$package/downloads/desktop"; fi
# 按原始字节计算摘要，并统一为服务端验包器要求的双空格格式。
(cd "$package" && find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum --binary \
  | sed 's/^\([0-9a-f]\{64\}\) \*/\1  /' > SHA256SUMS && sha256sum -c SHA256SUMS)
# M8-05：归档内属主统一为 root，避免以 root 解包时保留开发机的 uid（脚本会以 root 执行）。
tar --format=gnu -czf "$package.tar.gz" --owner=0 --group=0 --numeric-owner --mode='a-s,a-t,go-w' -C "$out" "$package_name"
if [ -n "$signing_key" ]; then
  "${py[@]}" "$(host_path "$ROOT/scripts/sign_server_release.py")" "$(host_path "$package.tar.gz")" --key "$(host_path "$signing_key")" || die '离线签名失败'
  info '已生成独立服务器签名（.tar.gz.sig）；不要上传或分发私钥'
else
  info '已生成服务器发布包（内网无需签名，可直接放入 deploy/server-staging/ 在设置页升级或通过 SSH 执行 upgrade.sh）'
fi
info "发布包完成：$package.tar.gz"
