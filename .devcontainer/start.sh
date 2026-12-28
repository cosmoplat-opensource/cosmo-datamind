#!/usr/bin/env bash
# 每次启动 Codespaces 时在后台运行工作台。服务只监听本机，由 Codespaces 转发 8092 端口，默认只有创建者能打开。
set -euo pipefail
cd "$(dirname "$0")/.."
url="http://127.0.0.1:8092"
if [ -n "${CODESPACE_NAME:-}" ]; then
  # 页面从转发域名打开，要登记为受信来源，否则提问等写请求会被跨站校验拒绝。
  url="https://${CODESPACE_NAME}-8092.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}"
  export DATAMIND_PUBLIC_ORIGIN="$url"
fi
.venv/bin/python scripts/service.py start
[ "${DATAMIND_SAMPLE_LANG:-}" != en ] || url="$url/?lang=en"
echo "DataMind: $url"
