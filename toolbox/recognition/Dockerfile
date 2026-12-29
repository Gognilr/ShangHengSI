# 商衡 SI 匿名工具箱专用识别与文档输出服务镜像（TB2-03-R1）
# 构建上下文：仓库根目录（仅精准拷贝 6 个无业务依赖的同源解析纯模块 + toolbox/recognition/）
#   联网从头构建：docker build -t shangheng-toolbox-recognition:dev --target runtime -f toolbox/recognition/Dockerfile .
#   离线复用基础层：docker build --network=none -t shangheng-toolbox-recognition:dev --target runtime-offline -f toolbox/recognition/Dockerfile .
#
# 隔离约束：
# - 不装主站 FastAPI/SQLAlchemy/psycopg/NER/Embedding/翻译模型/LibreOffice/Tesseract；
# - 仅安装锁定版本的 RapidOCR 3.10.0（PP-OCRv6 small + v2.0 方向分类，Apache-2.0）、
#   pdfplumber/pypdfium2/opencv-python-headless/python-docx/openpyxl 及开源中文字体 fonts-wqy-microhei；
# - 构建期严格校验 deploy/models.yaml 登记的 3 个 ONNX 模型 SHA-256，运行期 network_mode: none。
ARG OFFLINE_RECOGNITION_BASE=shangheng-toolbox-recognition:base-offline
FROM python:3.12.15-slim-trixie AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/tmp \
    LANG=C.UTF-8 \
    TZ=Asia/Shanghai \
    OCR_TUNING=on \
    OCR_THREADS=2

# libglib2.0-0：opencv-python-headless 运行库
# fonts-wqy-microhei：Apache-2.0 / GPL-3.0+ with font exception，用于可搜索 PDF 隐形中文 CID 字体层
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libglib2.0-0 \
        fonts-wqy-microhei \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/toolbox-recognition

COPY toolbox/recognition/requirements.txt ./requirements.txt
RUN pip install --no-deps -r requirements.txt \
    && pip check

# 仅拷贝 6 个无主站业务依赖的同源纯解析模块至 parsing_core/（不拷贝 backend 整树）
RUN mkdir -p ./parsing_core && touch ./parsing_core/__init__.py
COPY backend/app/parsing/model.py \
     backend/app/parsing/clause_no.py \
     backend/app/parsing/ocr.py \
     backend/app/parsing/ocr_table.py \
     backend/app/parsing/image.py \
     backend/app/parsing/pdf.py \
     ./parsing_core/

# 拷贝识别引擎自身包至 recognition/
RUN mkdir -p ./recognition
COPY toolbox/recognition/__init__.py \
     toolbox/recognition/parsing_bridge.py \
     toolbox/recognition/searchable_pdf.py \
     toolbox/recognition/exporters.py \
     toolbox/recognition/pipeline.py \
     toolbox/recognition/worker.py \
     ./recognition/

# 构建期强制校验 RapidOCR 模型 SHA-256 与离线中文字体
RUN python -c "from recognition import parsing_bridge, searchable_pdf; rep = parsing_bridge.verify_ocr_models(); assert len(rep) == 3; assert searchable_pdf.resolve_cjk_font_path().is_file(); print('OCR models verified:', list(rep.keys()))"

# uid 10004、gid 10004（独立分区 /spool/ocr 权限 2770，与 API gid 10004 共享）
RUN groupadd --system --gid 10004 toolbox-ocr \
    && useradd --system --uid 10004 --gid 10004 --no-create-home --home-dir /tmp toolbox-ocr

USER 10004:10004
CMD ["python", "-m", "recognition.worker"]

# 离线构建目标：复用本机已验证依赖层（同 requirements.txt 与 ONNX 模型），零联网更新代码与账号
FROM ${OFFLINE_RECOGNITION_BASE} AS runtime-offline
USER root
WORKDIR /srv/toolbox-recognition
RUN rm -rf ./parsing_core ./recognition \
    && mkdir -p ./parsing_core ./recognition \
    && touch ./parsing_core/__init__.py
COPY toolbox/recognition/requirements.txt ./requirements.txt
COPY backend/app/parsing/model.py \
     backend/app/parsing/clause_no.py \
     backend/app/parsing/ocr.py \
     backend/app/parsing/ocr_table.py \
     backend/app/parsing/image.py \
     backend/app/parsing/pdf.py \
     ./parsing_core/
COPY toolbox/recognition/__init__.py \
     toolbox/recognition/parsing_bridge.py \
     toolbox/recognition/searchable_pdf.py \
     toolbox/recognition/exporters.py \
     toolbox/recognition/pipeline.py \
     toolbox/recognition/worker.py \
     ./recognition/
RUN pip check \
    && python -c "from recognition import parsing_bridge, searchable_pdf; rep = parsing_bridge.verify_ocr_models(); assert len(rep) == 3; assert searchable_pdf.resolve_cjk_font_path().is_file(); print('OCR models verified:', list(rep.keys()))" \
    && (getent group 10004 >/dev/null || groupadd --system --gid 10004 toolbox-ocr) \
    && (id -u toolbox-ocr >/dev/null 2>&1 && usermod -g 10004 toolbox-ocr || useradd --system --uid 10004 --gid 10004 --no-create-home --home-dir /tmp toolbox-ocr)
USER 10004:10004
CMD ["python", "-m", "recognition.worker"]
