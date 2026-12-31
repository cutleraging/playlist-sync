#!/bin/bash
set -euo pipefail

REPOSITORY="$(cd "$(dirname "$0")/../../.." && pwd -P)"
TEST_DIRECTORY="$(mktemp -d "${TMPDIR:-/private/tmp}/playlist-sync-review-test.XXXXXX")"
cleanup() {
    if [ "${KEEP_REVIEW_TEST_WORKSPACE:-0}" = "1" ]; then
        printf 'Review test workspace: %s\n' "$TEST_DIRECTORY"
    else
        rm -rf "$TEST_DIRECTORY"
    fi
}
trap cleanup EXIT
export REVIEW_TEST_ROOT="$TEST_DIRECTORY/state"
export REVIEW_PYTHON="$(command -v python3)"
export REVIEW_YTDLP="$TEST_DIRECTORY/fake-yt-dlp"
export REVIEW_CALLS="$TEST_DIRECTORY/calls.jsonl"
export REVIEW_RELEASE="$TEST_DIRECTORY/release"
export REVIEW_AUDIO="$TEST_DIRECTORY/audio.m4a"
export REVIEW_REPOSITORY="$REPOSITORY"
export REVIEW_TEST_DIRECTORY="$TEST_DIRECTORY"
export YOUTUBE_REPLACEMENT_METADATA_RETRIES=1
APP_DIRECTORY="$TEST_DIRECTORY/Review Tests.app/Contents"
mkdir -p "$APP_DIRECTORY/MacOS" "$APP_DIRECTORY/Resources/code"
cp "$REPOSITORY/code/"*.py "$REPOSITORY/code/"*.sh "$APP_DIRECTORY/Resources/code/"
"${REVIEW_FFMPEG:-ffmpeg}" -hide_banner -loglevel error -f lavfi \
    -i "sine=frequency=440:duration=0.2" -c:a aac "$REVIEW_AUDIO"
python3 -B - <<'PY'
import os
from pathlib import Path
root = Path(os.environ['REVIEW_TEST_DIRECTORY'])
source = (Path(os.environ['REVIEW_REPOSITORY']) / 'app/macos/PlaylistSyncApp.swift').read_text()
source = source.replace('@main\nprivate struct PlaylistSyncMain', 'private struct PlaylistSyncMain')
source = source.replace('let root = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]', 'let root = URL(fileURLWithPath: ProcessInfo.processInfo.environment["REVIEW_TEST_ROOT"]!)')
tests = (Path(os.environ['REVIEW_REPOSITORY']) / 'app/macos/tests/ReviewWorkflowTests.swift').read_text()
(root / 'ReviewWorkflow.swift').write_text(source + '\n' + tests)
fake = Path(os.environ['REVIEW_YTDLP'])
fake.write_text('''#!/usr/bin/env python3
import json, os, shutil, sys
from pathlib import Path
from mutagen.mp4 import MP4
args = sys.argv[1:]
with open(os.environ['REVIEW_CALLS'], 'a') as handle: handle.write(json.dumps(args) + '\\n')
if 'failure0000' in args[-1] and not Path(os.environ['REVIEW_RELEASE']).exists():
    print('ERROR: fixture candidate unavailable', file=sys.stderr)
    raise SystemExit(1)
if '--dump-json' in args or '--dump-single-json' in args:
    print(json.dumps({'id': args[-1].split('=')[-1], 'title': 'Fixture candidate', 'duration': 0.2, 'webpage_url': args[-1]}))
    raise SystemExit(0)
identifier = args[-1].split('=')[-1]
output = args[args.index('--output') + 1].replace('%(title)s', 'Fixture candidate').replace('%(ext)s', 'm4a').replace('%(id)s', identifier)
home = next((Path(value[5:]) for value in args if value.startswith("home:")), Path.cwd())
output = str(home / output)
Path(output).parent.mkdir(parents=True, exist_ok=True)
shutil.copyfile(os.environ['REVIEW_AUDIO'], output)
audio = MP4(output)
audio['\\xa9nam'] = ['Fixture candidate']
audio['\\xa9cmt'] = [args[-1]]
audio.save()
with open(args[args.index('--download-archive') + 1], 'a') as handle: handle.write('youtube ' + identifier + '\\n')
print('[download] fixture complete')
print('APP_FINAL_OUTPUT\\t' + json.dumps(output))
''')
fake.chmod(0o755)
PY
swiftc -parse-as-library -module-cache-path "$TEST_DIRECTORY/module-cache" \
    -framework AppKit -framework WebKit -framework Security \
    "$TEST_DIRECTORY/ReviewWorkflow.swift" \
    "$REPOSITORY/app/macos/PlaylistValidation.swift" \
    "$REPOSITORY/app/macos/AccountAuthentication.swift" \
    "$REPOSITORY/app/macos/AccountSettingsEditor.swift" \
    "$REPOSITORY/app/macos/RunMetrics.swift" \
    -o "$APP_DIRECTORY/MacOS/Review Tests"
"$APP_DIRECTORY/MacOS/Review Tests"
