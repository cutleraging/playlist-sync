#!/bin/bash

set -uo pipefail

SCRIPT_DIRECTORY="$(cd "$(dirname "$0")" && pwd -P)" || exit 1
output=""
previous=""
for argument in "$@"; do
    if [ "$previous" = "--save-file" ]; then
        output="$argument"
    fi
    previous="$argument"
done
[ -n "$output" ] || exit 2
cp "$SCRIPT_DIRECTORY/fixtures/spotify_metadata.json" "$output"
