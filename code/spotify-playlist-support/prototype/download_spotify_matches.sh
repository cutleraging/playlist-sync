#!/bin/bash

set -uo pipefail
SCRIPT_DIRECTORY="$(cd "$(dirname "$0")" && pwd -P)" || exit 1
exec "$SCRIPT_DIRECTORY/../../download_spotify_matches.sh" "$@"
