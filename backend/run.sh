#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
exec .venv/bin/uvicorn jarvis_voice.server:app --host "${JARVIS_HOST:-0.0.0.0}" --port "${JARVIS_PORT:-8765}"
