# 商衡 SI 匿名工具箱 API 镜像（完全独立于主站 backend）
# 构建上下文：仓库根目录（仅精准拷贝 toolbox/api 与同源纯校验核心 backend/app/tasks/office_check_core.py）
#   联网从头构建：docker build -t shangheng-toolbox-api:dev --target runtime -f toolbox/api/Dockerfile .
#   离线复用基础层：docker build --network=none -t shangheng-toolbox-api:dev --target runtime-offline -f toolbox/api/Dockerfile .
ARG OFFLINE_API_BASE=shangheng-toolbox-api:base-offline
FROM python:3.12.15-slim-trixie AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai

WORKDIR /srv/toolbox

FROM base AS runtime
COPY toolbox/api/requirements.txt ./
RUN pip install -r requirements.txt && pip check \
    && groupadd --system --gid 10001 toolbox \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /tmp toolbox

COPY toolbox/api ./api
COPY backend/app/tasks/office_check_core.py ./api/office_check_core.py
RUN chown -R 10001:10001 /srv/toolbox/api
USER 10001:10001
EXPOSE 8000
# 必须单进程运行：内存队列与配额调度在单进程内严格串行；设 umask 0007 保证同组可读写各自引擎分区
CMD ["sh", "-c", "umask 0007 && exec uvicorn api.app:app --host 0.0.0.0 --port 8000 --workers 1 --no-access-log --log-level warning"]

# 离线构建目标：复用本机已验证依赖层（同 requirements.txt），零联网更新代码并复检 pip check
FROM ${OFFLINE_API_BASE} AS runtime-offline
USER root
WORKDIR /srv/toolbox
RUN rm -rf /srv/toolbox/api
COPY toolbox/api/requirements.txt ./
COPY toolbox/api ./api
COPY backend/app/tasks/office_check_core.py ./api/office_check_core.py
RUN pip check && chown -R 10001:10001 /srv/toolbox/api
USER 10001:10001
EXPOSE 8000
CMD ["sh", "-c", "umask 0007 && exec uvicorn api.app:app --host 0.0.0.0 --port 8000 --workers 1 --no-access-log --log-level warning"]
