#!/bin/bash
# Usage: run_ticket.sh <worktree> <ticket-id> <prompt-file> <editable file> [read-only files...]
L="$(cd "$(dirname "$0")" && pwd)"
W="$1"; T="$2"; P="$3"; F="$4"; shift 4
cd "$W" || exit 1
export OLLAMA_API_BASE=http://127.0.0.1:11434
unset OPENAI_API_KEY OPENAI_API_BASE OPENAI_BASE_URL LION_API_KEY
READS=()
for r in "$@"; do READS+=(--read "$r"); done
aider --model ollama_chat/qwen2.5-coder:7b --edit-format whole --no-auto-commits --yes-always \
  --no-stream --no-check-update --no-show-model-warnings --no-gitignore --analytics-disable \
  --no-pretty --map-tokens 0 --timeout 300 \
  --chat-history-file "$L/$T.history.md" --input-history-file "$L/$T.input" \
  "${READS[@]}" "$F" --message-file "$P" >"$L/$T.out" 2>&1
echo "aider exit=$?"
tail -5 "$L/$T.out"
