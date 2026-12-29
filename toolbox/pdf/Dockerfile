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
FROM ${JAVA_BASE_IMAGE}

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

# uid=10002, gid=10001（与 toolbox-api 同组，经 /spool 交换任务）
RUN groupadd --system --gid 10001 toolbox \
    && useradd --system --uid 10002 --gid 10001 --no-create-home --home-dir /tmp toolbox-pdf \
    && install -d -m 0755 -o toolbox-pdf -g toolbox /opt/stirling /opt/stirling/configs /srv/toolbox-pdf

COPY settings.yml /opt/stirling/configs/settings.yml
COPY logback-console.xml /opt/stirling/configs/logback-console.xml
COPY adapter.py /srv/toolbox-pdf/adapter.py
COPY entrypoint.sh /srv/toolbox-pdf/entrypoint.sh
# 离线打包好的 Stirling-PDF v0.46.2 最小 JAR（构建前由离线包准备脚本放入 vendor/）
COPY vendor/Stirling-PDF-0.46.2.jar /opt/stirling/Stirling-PDF.jar

RUN chmod 0755 /srv/toolbox-pdf/entrypoint.sh

WORKDIR /srv/toolbox-pdf
USER 10002:10001
ENTRYPOINT ["/srv/toolbox-pdf/entrypoint.sh"]
