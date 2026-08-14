#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

PYTHON_BIN=""
for candidate in python3.13 python3.12 python3.11 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    PYTHON_BIN="$candidate"
    break
  fi
done

if [[ -z "$PYTHON_BIN" ]]; then
  echo "未找到 Python 3。请先安装 Python 3.11 或 3.12。" >&2
  exit 1
fi

"$PYTHON_BIN" -m venv .venv
.venv/bin/python -m pip install --upgrade pip wheel
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v

if [[ ! -f config.yaml ]]; then
  cp config.example.yaml config.yaml
fi

echo
echo "安装完成。"
echo
echo "Codex 中可输入："
echo '  $fund-copilot 选3只适合长期定投的宽基指数基金，中等风险，准备持有5年'
echo "（若 /skills 中暂未出现，请重启 Codex。）"
echo
echo "Claude Code 中可输入（经 install.sh 安装后）："
echo '  /fund-copilot 选3只适合长期定投的宽基指数基金，中等风险，准备持有5年'
echo "或直接用自然语言提出选基金请求。"
