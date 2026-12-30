# 商衡 SI 匿名工具箱专用 Office 转换服务镜像（TB2-02-R1）
# 构建上下文：仓库根目录（仅精准拷贝同源纯校验核心 backend/app/tasks/office_check_core.py 与 toolbox/office/worker.py）
#   联网从头构建：docker build -t shangheng-toolbox-office:dev --target runtime -f toolbox/office/Dockerfile .
#   离线复用基础层：docker build --network=none -t shangheng-toolbox-office:dev --target runtime-offline -f toolbox/office/Dockerfile .
#
# 隔离约束：
# - 仅面向匿名工具箱额外安装 Impress（PPT/PPTX 转 PDF）与可分发中文字体；
# - 不装 ffmpeg、不装 Java、不装 python3-uno，不拷贝主站 backend 整树；
# - 运行期 network_mode: none、只读根、非 root（10003:10003），仅挂独立分区 /spool/office。
ARG OFFLINE_OFFICE_BASE=shangheng-toolbox-office:base-offline
FROM python:3.12.15-slim-trixie AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    LANG=C.UTF-8 \
    TZ=Asia/Shanghai

# 锁定 Debian trixie 官方安全更新版本（记入 TB2Q-04）
ARG LO_VERSION=4:26.8.3.1-0+deb13u1
# 可分发中文字体与西文度量兼容字体（Debian trixie 官方源）：
# - fonts-noto-cjk: SIL OFL 1.1（思源黑体/宋体简体中文，覆盖 GB18030 常用汉字）
# - fonts-wqy-microhei: Apache-2.0 / GPL-3.0+ with font exception（文泉驿微米黑，与测试环境一致）
# - fonts-liberation: SIL OFL 1.1（度量兼容 Arial / Times New Roman / Courier New）
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        fontconfig \
        fonts-noto-cjk \
        fonts-wqy-microhei \
        fonts-liberation \
        libreoffice-writer-nogui=${LO_VERSION} \
        libreoffice-calc-nogui=${LO_VERSION} \
        libreoffice-impress-nogui=${LO_VERSION} \
    && fc-cache -fv \
    && rm -rf /var/lib/apt/lists/*

# 独立 uid/gid 10003:10003（API 进程通过附加组 10003 访问 /spool/office 分区）
RUN groupadd --system --gid 10003 toolbox-office \
    && useradd --system --uid 10003 --gid 10003 --no-create-home --home-dir /tmp toolbox-office

WORKDIR /srv/toolbox-office
COPY backend/app/tasks/office_check_core.py ./office_check_core.py
COPY toolbox/office/worker.py ./worker.py
# LibreOffice 管道要求可写 /tmp。串行 worker 仅在领取任务后建立目标链接。
RUN chown -R 10003:10003 /srv/toolbox-office \
    && rmdir /tmp && ln -s /spool/office/.lo-tmp /tmp
USER 10003:10003
CMD ["python", "/srv/toolbox-office/worker.py"]

# 离线构建目标：复用本机已验证 LibreOffice 与字体基础层，零联网更新代码与 10003:10003 权限
FROM ${OFFLINE_OFFICE_BASE} AS runtime-offline
USER root
WORKDIR /srv/toolbox-office
RUN (getent group 10003 >/dev/null || groupadd --system --gid 10003 toolbox-office) \
    && usermod -g 10003 toolbox-office \
    && rm -f /srv/toolbox-office/worker.py /srv/toolbox-office/office_check_core.py
COPY backend/app/tasks/office_check_core.py ./office_check_core.py
COPY toolbox/office/worker.py ./worker.py
RUN chown -R 10003:10003 /srv/toolbox-office \
    && rmdir /tmp && ln -s /spool/office/.lo-tmp /tmp
USER 10003:10003
CMD ["python", "/srv/toolbox-office/worker.py"]
