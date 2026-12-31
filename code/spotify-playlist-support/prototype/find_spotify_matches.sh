#!/bin/bash

set -uo pipefail
SCRIPT_DIRECTORY="$(cd "$(dirname "$0")" && pwd -P)" || exit 1
exec "$SCRIPT_DIRECTORY/../../find_spotify_matches.sh" "$@"
