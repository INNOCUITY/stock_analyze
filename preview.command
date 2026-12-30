#!/bin/zsh
set -e
cd "$(dirname "$0")"
interpreter=python3
if [[ -x .venv/bin/python ]]; then interpreter=.venv/bin/python; fi
"$interpreter" -B desk.py demo
open runs/replay/latest-brief.html
