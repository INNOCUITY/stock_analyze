#!/bin/zsh
# Call only after the local file has approved source names and CNY/1M input/output rates.
set -eu
cd "$(dirname "$0")"
interpreter=python3
if [[ -x .venv/bin/python ]]; then interpreter=.venv/bin/python; fi
[[ -f config.local.json ]] || { echo "请按 README 配置 config.local.json"; exit 2; }
read "DEEPSEEK_MODEL?DeepSeek 模型 ID  "
read -rs "DEEPSEEK_API_KEY?DeepSeek API key  "
echo
read "KIMI_MODEL?Kimi 模型 ID  "
read -rs "KIMI_API_KEY?Kimi API key  "
echo
read "GPT_MODEL?GPT 模型 ID  "
read -rs "GPT_API_KEY?GPT API key  "
echo
export DEEPSEEK_MODEL KIMI_MODEL GPT_MODEL DEEPSEEK_API_KEY KIMI_API_KEY GPT_API_KEY
exec "$interpreter" -B desk.py run --models --config config.local.json "$@"
