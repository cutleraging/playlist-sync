#!/bin/bash

set -uo pipefail

SCRIPT_DIRECTORY="$(cd "$(dirname "$0")" && pwd -P)"
PYTHON_BIN="${PYTHON_BIN:-python3}"

exec "$PYTHON_BIN" -B "$SCRIPT_DIRECTORY/youtube_replacements.py" discover "$@"
