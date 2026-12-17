# COSMO DataMind 容器镜像。默认打开随仓提供的制造运营示例库，无需模型密钥。
#   docker build -t cosmo-datamind .
#   docker run --rm -p 127.0.0.1:8092:8092 cosmo-datamind
# 服务没有内置登录。对其他用户开放前，请在反向代理上配置身份认证和 TLS（见 INSTALL.md）。
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
RUN useradd --create-home --uid 10001 datamind && chown -R datamind /app/workdir
USER datamind

# 容器内监听所有网卡，由端口映射决定谁能访问；Host 校验仍只放行 localhost 与 127.0.0.1，
# 用其他主机名访问时请设置 DATAMIND_TRUSTED_HOSTS 或 DATAMIND_PUBLIC_ORIGIN。
ENV DATAMIND_HOST=0.0.0.0 \
    DATAMIND_PORT=8092 \
    DATAMIND_DB=/app/examples/demo_metrics.db

EXPOSE 8092
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8092/api/health', timeout=4)"
CMD ["gunicorn", "-c", "gunicorn.conf.py", "wsgi:application"]
