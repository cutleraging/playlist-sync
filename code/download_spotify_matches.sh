#!/bin/bash

set -uo pipefail

SCRIPT_DIRECTORY="$(cd "$(dirname "$0")" && pwd -P)" || exit 1
PYTHON_BIN="${PYTHON_BIN:-python3}"
NORMALIZE_TRACK_METADATA="${NORMALIZE_TRACK_METADATA:-1}"

usage() {
    echo "Usage: $0 --file MAPPINGS.tsv --target-directory DIR --playlist-name NAME --archive-file FILE --summary FILE --run-dir DIR [options]"
    echo "Options: --playlist-directory DIR --yt-dlp BIN --content-index FILE --proxy URL --js-runtimes RUNTIME --remote-components COMPONENT"
}

if [ "$#" -eq 0 ]; then
    usage
    exit 1
fi

target_directory=""
run_directory=""
previous=""
for argument in "$@"; do
    case "$previous" in
        --target-directory) target_directory="$argument" ;;
        --run-dir) run_directory="$argument" ;;
    esac
    previous="$argument"
done

if [ -z "$target_directory" ] || [ -z "$run_directory" ]; then
    echo "--target-directory and --run-dir are required"
    usage
    exit 1
fi

case "$NORMALIZE_TRACK_METADATA" in
    0|1) ;;
    *) echo "NORMALIZE_TRACK_METADATA must be 0 or 1" >&2; exit 1 ;;
esac

"$PYTHON_BIN" -B "$SCRIPT_DIRECTORY/spotify_playlist.py" download "$@"
download_status=$?

if [ "$NORMALIZE_TRACK_METADATA" = "1" ]; then
    normalizer="$SCRIPT_DIRECTORY/normalize_track_metadata.py"
    report_directory="$run_directory/metadata-normalization"
    if [ -f "$normalizer" ] && command -v "$PYTHON_BIN" >/dev/null 2>&1; then
        "$PYTHON_BIN" -B "$normalizer" \
            --root "$target_directory" \
            --apply \
            --report-dir "$report_directory" \
            --quiet
        normalize_status=$?
        if [ "$normalize_status" -ne 0 ]; then
            echo "Spotify track normalization failed; inspect $report_directory" >&2
            download_status=1
        fi
    else
        echo "Spotify track normalizer is unavailable: $normalizer" >&2
        download_status=1
    fi
fi

exit "$download_status"
