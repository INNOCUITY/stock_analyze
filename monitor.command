#!/bin/zsh
set -eu
cd "${0:A:h}"
if [[ ! -x .venv/bin/python ]]; then
  print "请先按 README 准备本机 Python 虚拟环境。"
  exit 1
fi
print "按个人配置联网采集和分诊，可能产生模型费用。按 Ctrl+C 停止，结果见 runs/pipeline/latest.html。"
.venv/bin/python -Bu desk.py stream watch
