#!/bin/bash

set -uo pipefail

output=""
previous=""
for argument in "$@"; do
    if [ "$previous" = "--output" ]; then
        output="$argument"
    fi
    previous="$argument"
done

case " $* " in
    *" --dump-json "*)
        printf '%s\n' '{"id":"dQw4w9XcQ1A","title":"Normal Track","uploader":"Artist One","duration":180,"webpage_url":"https://www.youtube.com/watch?v=dQw4w9XcQ1A"}'
        exit 0
        ;;
esac

[ -n "$output" ] || exit 2
output="${output//\%(title\)s/Normal Track}"
output="${output//\%(ext\)s/m4a}"
mkdir -p "$(dirname "$output")"

# The test only needs a downloader-shaped output. The production helper still
# applies the final Spotify tags when the source is a valid M4A.
if command -v ffmpeg >/dev/null 2>&1; then
    ffmpeg -loglevel error -y -f lavfi -i anullsrc=r=8000:cl=mono -t 0.1 -c:a aac "$output" >/dev/null 2>&1 || touch "$output"
else
    touch "$output"
fi
