#!/usr/bin/env bash
# 端到端演示：先启动服务（docker compose up --build 或本地 uvicorn），再运行本脚本。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${ROOT_DIR}"
BASE_URL="${BASE_URL:-http://127.0.0.1:8000}" exec python3 "${SCRIPT_DIR}/demo.py" "${BASE_URL}"
