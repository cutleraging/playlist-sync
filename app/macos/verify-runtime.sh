#!/bin/bash

# Exercise the codecs used by yt-dlp, rather than accepting a version banner.
# In particular, WebP artwork must be convertible to PNG before M4A embedding.
set -euo pipefail

if [ "$#" -ne 1 ]; then
    echo "Usage: $0 RUNTIME_DIRECTORY" >&2
    exit 2
fi

RUNTIME_DIRECTORY="$1"
CHECK_DIRECTORY="$(mktemp -d "${TMPDIR:-/private/tmp}/playlist-sync-codecs.XXXXXX")"
trap 'rm -rf "$CHECK_DIRECTORY"' EXIT

check_conversion() {
    local description="$1"
    shift
    if ! "$RUNTIME_DIRECTORY/bin/ffmpeg" -hide_banner -loglevel error -nostdin "$@" 2>"$CHECK_DIRECTORY/error.txt"; then
        echo "Bundled FFmpeg cannot $description." >&2
        cat "$CHECK_DIRECTORY/error.txt" >&2
        exit 1
    fi
}

check_conversion "encode PNG artwork required by YouTube downloads" \
    -f lavfi -i "color=blue:size=32x32" -frames:v 1 "$CHECK_DIRECTORY/cover.png"
check_conversion "decode PNG artwork" \
    -i "$CHECK_DIRECTORY/cover.png" -frames:v 1 -f null -
check_conversion "encode the 256 kbps AAC-LC finishing profile" \
    -f lavfi -i "sine=frequency=440:duration=0.2" -ar 48000 -ac 2 \
    -c:a aac -profile:a aac_low -b:a 256k "$CHECK_DIRECTORY/audio.m4a"
aac_info="$("$RUNTIME_DIRECTORY/bin/ffprobe" -v error -show_entries stream=codec_name,profile \
    -of default=noprint_wrappers=1 "$CHECK_DIRECTORY/audio.m4a")"
if [[ "$aac_info" != *"codec_name=aac"* || "$aac_info" != *"profile=LC"* ]]; then
    echo "Bundled FFmpeg did not produce AAC-LC." >&2
    exit 1
fi
check_conversion "decode the finished M4A" -i "$CHECK_DIRECTORY/audio.m4a" -f null -
check_conversion "encode a 24-bit FLAC fixture for legacy audio checks" \
    -f lavfi -i "sine=frequency=440:duration=0.2" -c:a flac -sample_fmt s32 \
    -bits_per_raw_sample 24 "$CHECK_DIRECTORY/audio.flac"
flac_info="$("$RUNTIME_DIRECTORY/bin/ffprobe" -v error -show_entries stream=codec_name,bits_per_raw_sample \
    -of default=noprint_wrappers=1 "$CHECK_DIRECTORY/audio.flac")"
if [[ "$flac_info" != *"codec_name=flac"* || "$flac_info" != *"bits_per_raw_sample=24"* ]]; then
    echo "Bundled FFmpeg did not produce 24-bit FLAC." >&2
    exit 1
fi
check_conversion "decode legacy FLAC audio" -i "$CHECK_DIRECTORY/audio.flac" -f null -
check_conversion "measure audio QC loudness and true peaks" \
    -i "$CHECK_DIRECTORY/audio.flac" -af "loudnorm=I=-16:TP=-2:LRA=50" -f null -
check_conversion "prepare reviewed clipping repairs" \
    -i "$CHECK_DIRECTORY/audio.flac" -af "adeclip=method=save" -f null -
check_conversion "prepare reviewed click repairs" \
    -i "$CHECK_DIRECTORY/audio.flac" -af "adeclick=method=save" -f null -
echo "Bundled audio and artwork conversion checks passed."
