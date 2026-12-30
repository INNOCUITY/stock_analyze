#!/bin/zsh
set -eu
cd "${0:A:h}"
interpreter=python3
if [[ -x .venv/bin/python ]]; then interpreter=.venv/bin/python; fi
exec "$interpreter" -Bu desk.py dashboard --open "$@"
