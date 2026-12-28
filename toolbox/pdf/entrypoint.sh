#!/bin/sh
set -eu

SPOOL_DIR="${TOOLBOX_SPOOL_DIR:-/spool}"
JVM_TMP="${SPOOL_DIR}/work/jvm-tmp"
mkdir -p "${SPOOL_DIR}/in" "${SPOOL_DIR}/work" "${SPOOL_DIR}/ready" "${SPOOL_DIR}/ipc" "${JVM_TMP}"

# Stirling-PDF 仅绑定回环地址 127.0.0.1:8080，临时目录计入专用内存盘
# 显式关闭 MetricsFilter、MetricsAggregatorService、遥测、更新检查与外部网络行为
java \
  -Xms256m \
  -Xmx1536m \
  -Djava.io.tmpdir="${JVM_TMP}" \
  -Dserver.address=127.0.0.1 \
  -Dserver.port=8080 \
  -Dmetrics.enabled=false \
  -Dmanagement.metrics.enable.all=false \
  -Dspring.task.scheduling.enabled=false \
  -Dsystem.enableAnalytics=false \
  -Dsystem.showUpdate=false \
  -Dsecurity.enableLogin=false \
  -jar /opt/stirling/Stirling-PDF.jar \
  --spring.config.additional-location=file:/opt/stirling/configs/settings.yml &
JAVA_PID=$!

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
