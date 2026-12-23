#!/usr/bin/env bash
# 启动 NAS 媒体管理器（首次自动创建 .venv 并安装依赖）
set -e
cd "$(dirname "$0")/.."
if [[ ! -x .venv/bin/python ]]; then uv venv --python 3.12 .venv; fi
uv pip install --python .venv/bin/python -q PySide6 requests beautifulsoup4
export PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"
exec .venv/bin/python -m nas_media_manager.app
