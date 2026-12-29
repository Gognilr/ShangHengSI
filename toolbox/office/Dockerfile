# 商衡 SI 匿名工具箱专用 Office 转换服务镜像（TB2-02）
# 与主站 converter 共享同一 Debian trixie + LibreOffice 25.2.3 版本基线，但独立构建与运行：
# - 仅面向匿名工具箱额外安装 Impress（PPT/PPTX 转 PDF）与可分发中文字体；
# - 不装 ffmpeg、不装 Java、不装 python3-uno；
# - 运行期 network_mode: none、只读根、非 root（uid=10003, gid=10001），仅挂匿名内存盘 /spool。
#
# 离线交付说明：在可联网构建机执行 `docker build -t shangheng-toolbox-office:dev toolbox/office` 后，
# 通过 `docker save` 导出镜像与 SHA-256 摘要随发布包离线导入内网。
FROM python:3.12.15-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    LANG=C.UTF-8 \
    TZ=Asia/Shanghai

# 锁定 Debian trixie 官方安全更新版本（原 4:25.2.3-2+deb13u9 已被 trixie-security 替换为 4:26.8.3.1-0+deb13u1，记入 TB2Q-04）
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

# uid 10003、gid 10001（与 toolbox-api 的 uid 10001 同组，经 /spool/office 交换任务）
RUN groupadd --system --gid 10001 toolbox \
    && useradd --system --uid 10003 --gid 10001 --no-create-home --home-dir /tmp toolbox-office

WORKDIR /srv/toolbox-office
COPY worker.py ./
USER 10003:10001
CMD ["python", "/srv/toolbox-office/worker.py"]
