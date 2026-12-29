# 商衡 SI 匿名工具箱 PDF 独立断网 sidecar（固定 Stirling-PDF v0.46.2）
#
# 离线构建说明：
# 1. 在授权联网构建环境准备 Stirling-PDF v0.46.2 最小 JAR（不随仓库提交大二进制）：
#    放置到 toolbox/pdf/vendor/Stirling-PDF-0.46.2.jar 并核对 SHA-256。
# 2. 构建镜像：
#    docker build -t shangheng-toolbox-pdf:dev toolbox/pdf
#
# 运行时强制 network_mode: none、read_only: true、非 root（10002:10001），
# 仅通过共享内存盘 /spool 与 toolbox-api 交换文件，口令仅经 /spool/ipc/secret.sock 内存传递。
ARG JAVA_BASE_IMAGE=eclipse-temurin:21-jre-noble
ARG OFFLINE_PDF_BASE=shangheng-toolbox-pdf:base-offline
FROM ${JAVA_BASE_IMAGE} AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    LANG=C.UTF-8 \
    TZ=Asia/Shanghai \
    TOOLBOX_SPOOL_DIR=/spool \
    STIRLING_BASE_URL=http://127.0.0.1:8080 \
    CONFIG_DIR=/opt/stirling/configs

# 仅安装运行 adapter.py 所需的 python3、轻量流压缩工具 qpdf 与中文水印/渲染字体，不装 LibreOffice、OCR 或网络工具
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        python3 \
        qpdf \
        fontconfig \
        fonts-wqy-microhei \
        fonts-noto-cjk \
    && fc-cache -f \
    && rm -rf /var/lib/apt/lists/*

# uid=10002, gid=10002（独立 PDF 分区组，API 通过 group_add=10002 跨区交接，与 Office/OCR 严格隔离）
RUN groupadd --system --gid 10002 toolbox-pdf \
    && useradd --system --uid 10002 --gid 10002 --no-create-home --home-dir /tmp toolbox-pdf \
    && install -d -m 0755 -o toolbox-pdf -g toolbox-pdf /opt/stirling /opt/stirling/configs /srv/toolbox-pdf

COPY settings.yml /opt/stirling/configs/settings.yml
COPY logback-console.xml /opt/stirling/configs/logback-console.xml
COPY adapter.py /srv/toolbox-pdf/adapter.py
COPY entrypoint.sh /srv/toolbox-pdf/entrypoint.sh
# 离线打包好的 Stirling-PDF v0.46.2 最小 JAR（构建前由离线包准备脚本放入 vendor/）
COPY vendor/Stirling-PDF-0.46.2.jar /opt/stirling/Stirling-PDF.jar

RUN chmod 0755 /srv/toolbox-pdf/entrypoint.sh

WORKDIR /srv/toolbox-pdf
USER 10002:10002
ENTRYPOINT ["/srv/toolbox-pdf/entrypoint.sh"]

# 离线构建目标：复用本机已验证运行层（同 JRE/python3/qpdf/字体/同版 JAR），零联网更新脚本、配置与 10002 隔离组
FROM ${OFFLINE_PDF_BASE} AS runtime-offline
USER root
RUN (getent group 10002 >/dev/null || groupadd --system --gid 10002 toolbox-pdf) \
    && usermod -g 10002 toolbox-pdf \
    && chown -R 10002:10002 /opt/stirling /srv/toolbox-pdf
COPY settings.yml /opt/stirling/configs/settings.yml
COPY logback-console.xml /opt/stirling/configs/logback-console.xml
COPY adapter.py /srv/toolbox-pdf/adapter.py
COPY entrypoint.sh /srv/toolbox-pdf/entrypoint.sh
RUN chmod 0755 /srv/toolbox-pdf/entrypoint.sh \
    && chown 10002:10002 /opt/stirling/configs/settings.yml /opt/stirling/configs/logback-console.xml /srv/toolbox-pdf/adapter.py /srv/toolbox-pdf/entrypoint.sh
WORKDIR /srv/toolbox-pdf
USER 10002:10002
ENTRYPOINT ["/srv/toolbox-pdf/entrypoint.sh"]
