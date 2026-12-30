#!/bin/sh
set -eu

# 与 toolbox-api (10001:10001) 共享同组 gid=10001 的 /spool，确保新建目录/文件同组可读写执行
umask 0007

SPOOL_DIR="${TOOLBOX_SPOOL_DIR:-/spool}"
# multipart、渲染和转换缓存必须留在 PDF 专区，不能借用额外的 /tmp。
JVM_TMP="${SPOOL_DIR}/jvm"
export TOOLBOX_JVM_TMP="${JVM_TMP}"
STIRLING_RUN_DIR="/tmp/stirling-run"

mkdir -p "${SPOOL_DIR}/in" "${SPOOL_DIR}/work" "${SPOOL_DIR}/ready" "${SPOOL_DIR}/ipc" \
  "${JVM_TMP}" "${STIRLING_RUN_DIR}/configs" "${STIRLING_RUN_DIR}/logs"
cp /opt/stirling/configs/settings.yml "${STIRLING_RUN_DIR}/configs/settings.yml"

# Stirling-PDF v0.46.2 相对 CWD 读写 ./configs 与 ./logs（忽略 CONFIG_DIR），
# 切至私有内存 tmpfs 目录并改用控制台 Logback，确保 read_only 容器下零磁盘写入。
# 仅绑定回环地址 127.0.0.1:8080，显式关闭登录、计量、遥测、更新检查与 URL 转 PDF。
(
  cd "${STIRLING_RUN_DIR}"
  exec java \
    -Xms256m \
    -Xmx1536m \
    -Djava.io.tmpdir="${JVM_TMP}" \
    -Dlogging.config=file:/opt/stirling/configs/logback-console.xml \
    -Dserver.address=127.0.0.1 \
    -Dserver.port=8080 \
    -Dmetrics.enabled=false \
    -Dmanagement.metrics.enable.all=false \
    -Dsystem.enableAnalytics=false \
    -Dsystem.showUpdate=false \
    -Dsystem.enableUrlToPDF=false \
    -Dsecurity.enableLogin=false \
    -jar /opt/stirling/Stirling-PDF.jar \
    --spring.config.additional-location=file:"${STIRLING_RUN_DIR}/configs/settings.yml"
) &
JAVA_PID=$!
export TOOLBOX_JVM_PID="${JAVA_PID}"

python3 /srv/toolbox-pdf/adapter.py &
ADAPTER_PID=$!

cleanup() {
  kill -TERM "${ADAPTER_PID}" "${JAVA_PID}" 2>/dev/null || true
  wait "${ADAPTER_PID}" 2>/dev/null || true
  wait "${JAVA_PID}" 2>/dev/null || true
}
trap cleanup TERM INT

# 任一子进程退出即整体退出，交由容器编排重启并触发启动清理
while kill -0 "${JAVA_PID}" 2>/dev/null && kill -0 "${ADAPTER_PID}" 2>/dev/null; do
  sleep 1
done

cleanup
exit 1
