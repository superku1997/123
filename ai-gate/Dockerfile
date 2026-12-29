# AI 代码审查闸门 —— 服务器部署镜像
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    GATE_HOST=0.0.0.0 \
    GATE_PORT=9400 \
    TZ=Asia/Shanghai \
    GIT_DEPLOY_KEY=/run/secrets/git_deploy_key

# git / ssh 客户端 + tzdata（容器默认 UTC，装时区数据让日志时间也是本地时间）
# 预置 github.com 主机指纹，避免首次 clone 卡在 yes/no 交互
RUN apt-get update \
 && apt-get install -y --no-install-recommends git openssh-client ca-certificates tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /root/.ssh \
 && ssh-keyscan -t ed25519,rsa github.com >> /root/.ssh/known_hosts 2>/dev/null \
 && chmod 600 /root/.ssh/known_hosts

WORKDIR /app
COPY requirements.txt ./
RUN pip install -r requirements.txt
COPY . .
RUN chmod +x /app/deploy/entrypoint.sh

EXPOSE 9400

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:9400/health', timeout=3)"

# 任务队列是进程内线程池 + tasks.json 索引，必须单进程（-w 1）：
# 多进程会各自恢复同一批待执行任务，导致同一提交被审多遍。
# 进程内并发由 GATE_WORKERS 控制（默认 2），gunicorn 的 threads 只负责处理 HTTP。
ENTRYPOINT ["/app/deploy/entrypoint.sh"]
CMD ["gunicorn", "-b", "0.0.0.0:9400", "-k", "gthread", "-w", "1", "--threads", "8", "--timeout", "600", "--access-logfile", "-", "--error-logfile", "-", "app:app"]
