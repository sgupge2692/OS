#!/bin/bash
# Downloads Watcher の互換ラッパー。
# 実装は Python (services/downloads_watcher.py) に移行した。
#
# 使い方:
#   services/downloads_watcher/downloads_watcher.sh            # 常駐
#   services/downloads_watcher/downloads_watcher.sh --once     # 1回だけ
#   services/downloads_watcher/downloads_watcher.sh --dry-run

set -eu

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO"

if [ -x "$REPO/.venv/bin/python" ]; then
    PYTHON_BIN="$REPO/.venv/bin/python"
else
    PYTHON_BIN="$(command -v python3)"
fi

exec "$PYTHON_BIN" -m ryotaos watcher run "$@"
