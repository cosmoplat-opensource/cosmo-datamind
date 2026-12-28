#!/usr/bin/env bash
# 浏览器试用环境(GitHub Codespaces)首次创建时安装依赖。
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m venv .venv
.venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt
