#!/usr/bin/env bash
# 每次启动 Codespaces 时在后台运行工作台。服务只监听本机，由 Codespaces 转发 8092 端口，默认只有创建者能打开。
set -euo pipefail
cd "$(dirname "$0")/.."
url="http://127.0.0.1:8092"
if [ -n "${CODESPACE_NAME:-}" ]; then
  # 页面从转发域名打开。转发会把 Host 和 Origin 改写成 http://localhost:8092，同时带上 X-Forwarded-Proto: https；
  # Gunicorn 默认采信本机发来的这个头，会把来源判成不一致而拒绝提问，所以这里不采信。
  # 同时登记转发域名，转发不改写 Host 时也能通过跨站校验。
  export FORWARDED_ALLOW_IPS=""
  url="https://${CODESPACE_NAME}-8092.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}"
  export DATAMIND_PUBLIC_ORIGIN="$url"
fi
.venv/bin/python scripts/service.py start
[ "${DATAMIND_SAMPLE_LANG:-}" != en ] || url="$url/?lang=en"
echo "DataMind: $url"
