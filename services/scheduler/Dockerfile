FROM python:3.11-slim AS builder

WORKDIR /build
COPY scheduler/requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com -r requirements.txt

FROM python:3.11-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends curl && \
    rm -rf /var/lib/apt/lists/*
# 不安装 docker.io CLI：日志读取通过 httpx 直连 docker.sock 的只读 GET API，
# 避免容器内获得完整 Docker 客户端（提权面）。socket 仅用于 /logs 只读查询。

WORKDIR /app
COPY --from=builder /install /usr/local
COPY shared/ /app/shared/
COPY scheduler/app/ /app/app/

EXPOSE 8006
HEALTHCHECK --interval=30s --timeout=10s --retries=3 \
  CMD curl -sf http://localhost:8006/health | grep -q '"scheduler_running": true' || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8006"]
