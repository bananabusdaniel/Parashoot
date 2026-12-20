#!/bin/bash
# Developer-only explicit installation. The packaged app may include its own worker.
set -euo pipefail
umask 077
case "${1:-}" in
  kokoro) package="kokoro-onnx==0.6.1" ;;
  qwen) package="mlx-audio==0.6.12" ;;
  *) echo "Usage: bash scripts/install-model.sh kokoro|qwen" >&2; exit 2 ;;
esac
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
  echo "Use an Apple Silicon Mac with a native Python 3.12 environment." >&2; exit 1
fi
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
STATE="${PARASHOOT_STATE_DIR:-$HOME/Library/Application Support/ParaShoot}"
PY="${PARASHOOT_PYTHON:-python3.12}"
"$PY" -c 'import sys, platform; assert platform.machine()=="arm64" and (3,11) <= sys.version_info[:2] <= (3,13), "Use arm64 Python 3.11 to 3.13"'
ENV="$STATE/runtimes/$1"
if [[ -L "$STATE" || -L "$STATE/runtimes" || -L "$ENV" ]]; then
  echo "Choose a non-symlinked ParaShoot data folder." >&2; exit 1
fi
if [[ ! -d "$ENV" ]]; then "$PY" -m venv "$ENV"; fi
if [[ "$1" == qwen ]]; then
  "$ENV/bin/python" -I "$ROOT/packaging/qwen_tools.py"
fi
"$ENV/bin/python" -I -m pip install --disable-pip-version-check "$package" certifi
"$ENV/bin/python" "$ROOT/service/model_assets.py" "$1" --state-dir "$STATE"
printf 'Installed %s. Use the app to select the voice and warm the model.\n' "$1"
