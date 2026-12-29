# 商衡 SI 匿名工具箱 API 镜像（完全独立于主站 backend）
FROM python:3.12.15-slim-trixie AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai

WORKDIR /srv/toolbox

FROM base AS runtime
COPY requirements.txt ./
RUN pip install -r requirements.txt && pip check \
    && groupadd --system --gid 10001 toolbox \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --home-dir /tmp toolbox

COPY . ./api
USER 10001:10001
EXPOSE 8000
# 必须单进程运行：内存队列与配额调度在单进程内严格串行；设 umask 0007 保证与 pdf 容器同组可读写 /spool
CMD ["sh", "-c", "umask 0007 && exec uvicorn api.app:app --host 0.0.0.0 --port 8000 --workers 1 --no-access-log --log-level warning"]
