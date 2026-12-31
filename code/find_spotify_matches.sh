#!/bin/bash

set -uo pipefail

SCRIPT_DIRECTORY="$(cd "$(dirname "$0")" && pwd -P)" || exit 1
PYTHON_BIN="${PYTHON_BIN:-python3}"

usage() {
    echo "Usage: $0 --run-dir DIR --playlist-name NAME --playlist-url URL --output FILE --mapping-file FILE --summary FILE [options]"
    echo "Options: --spotdl BIN --yt-dlp BIN --candidate-file FILE --metadata-file FILE --no-resolve --preload"
}

if [ "$#" -eq 0 ]; then
    usage
    exit 1
fi

exec "$PYTHON_BIN" -B "$SCRIPT_DIRECTORY/spotify_playlist.py" discover "$@"
