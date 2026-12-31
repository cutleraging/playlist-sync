#!/bin/bash
set -euo pipefail
REPOSITORY="$(cd "$(dirname "$0")/../../.." && pwd -P)"
TEST_DIRECTORY="$(mktemp -d "${TMPDIR:-/private/tmp}/playlist-sync-product-test.XXXXXX")"
trap 'rm -rf "$TEST_DIRECTORY"' EXIT
export PRODUCT_TEST_ROOT="$TEST_DIRECTORY/state"
export PRODUCT_RUNTIME="${PRODUCT_RUNTIME:-$REPOSITORY/build/macos/Playlist Sync.app/Contents/Resources/runtime}"
export PRODUCT_DOWNLOADER="$TEST_DIRECTORY/fake-yt-dlp"
export PRODUCT_REPOSITORY="$REPOSITORY"
export PRODUCT_DIRECTORY="$TEST_DIRECTORY"
export DRM_DISCOVERY_ENABLED=0
export YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED=0
export NORMALIZE_TRACK_METADATA=1
CONTENTS="$TEST_DIRECTORY/Product Tests.app/Contents"
mkdir -p "$CONTENTS/MacOS" "$CONTENTS/Resources/web" "$CONTENTS/Resources/code" "$PRODUCT_TEST_ROOT/calls"
cp "$REPOSITORY/app/web/"*.js "$REPOSITORY/app/web/"*.css "$REPOSITORY/app/web/"*.html "$CONTENTS/Resources/web/"
cp "$REPOSITORY/code/"*.py "$REPOSITORY/code/"*.sh "$CONTENTS/Resources/code/"
ln -s "$PRODUCT_RUNTIME" "$CONTENTS/Resources/runtime"
"$PRODUCT_RUNTIME/bin/ffmpeg" -hide_banner -loglevel error -f lavfi \
    -i 'anoisesrc=color=pink:seed=17:duration=8:sample_rate=44100' -af volume=0.1 -ac 2 -c:a aac "$PRODUCT_TEST_ROOT/source.m4a"
python3 -B - <<'PY'
import json, os
from pathlib import Path
root = Path(os.environ['PRODUCT_TEST_ROOT'])
from mutagen.mp4 import MP4, MP4Cover
import base64
source = MP4(root / 'source.m4a')
source['covr'] = [MP4Cover(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII='), imageformat=MP4Cover.FORMAT_PNG)]
source.save()
entries = [dict(id='trackone001', title='Artist A – Morning [Official Audio]', ie_key='Youtube'),
           dict(id='tracktwo002', title='Artist B - Morning (Extended Mix) [Official Video]', ie_key='Youtube'),
           dict(id='trackend003', title='Artist C - Morning [4K]', ie_key='Youtube')]
for entry in entries: entry['webpage_url'] = 'https://www.youtube.com/watch?v=' + entry['id']
(root / 'entries.json').write_text(json.dumps(entries))
(root / 'fail.flag').touch()
repository = Path(os.environ['PRODUCT_REPOSITORY'])
source = (repository / 'app/macos/PlaylistSyncApp.swift').read_text()
source = source.replace('@main\nprivate struct PlaylistSyncMain', 'private struct PlaylistSyncMain')
source = source.replace('let root = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]', 'let root = URL(fileURLWithPath: ProcessInfo.processInfo.environment["PRODUCT_TEST_ROOT"]!)')
(Path(os.environ['PRODUCT_DIRECTORY']) / 'ProductWorkflow.swift').write_text(source + '\n' + (repository / 'app/macos/tests/ProductWorkflowTests.swift').read_text())
fake = Path(os.environ['PRODUCT_DOWNLOADER'])
fake.write_text('''#!/usr/bin/env python3
import json, os, shutil, sys, time
from pathlib import Path
from mutagen.mp4 import MP4
root = Path(os.environ['PRODUCT_TEST_ROOT'])
args = sys.argv[1:]
if '--version' in args: print('2026.08.19'); raise SystemExit(0)
entries = json.loads((root / 'entries.json').read_text())
candidate = dict(id='reviewcand1', title='Replacement song', duration=8, ie_key='Youtube', webpage_url='https://www.youtube.com/watch?v=reviewcand1')
if '--dump-single-json' in args:
    if '/watch?v=' in args[-1]:
        identifier = args[-1].split('v=')[-1]
        print(json.dumps(next(item for item in entries + [candidate] if item['id'] == identifier))); raise SystemExit(0)
    listed = entries[:2] if any('PLfixture' in arg for arg in args) else entries[1:] if any('PLsecond' in arg for arg in args) else entries
    print(json.dumps(dict(title='Late hours', entries=listed))); raise SystemExit(0)
if '--dump-json' in args:
    for entry in entries: print(json.dumps(entry))
    raise SystemExit(0)
identifier = args[-1].split('v=')[-1]
entry = next(item for item in entries + [candidate] if item['id'] == identifier)
record = dict(start=time.monotonic())
log = root / 'calls' / (identifier + '.json'); log.write_text(json.dumps(record))
time.sleep(0.4)
if identifier == 'trackend003' and (root / 'fail.flag').exists():
    print('ERROR: Connection timed out', file=sys.stderr); raise SystemExit(1)
template = args[args.index('--output') + 1]
output = Path(template.replace('%(title)s', entry['title']).replace('%(ext)s', 'm4a').replace('%(id)s', identifier))
home = next((Path(value[5:]) for value in args if value.startswith("home:")), Path.cwd())
output = home / output
output.parent.mkdir(parents=True, exist_ok=True)
shutil.copyfile(root / 'source.m4a', output)
tags = MP4(output); tags['\\xa9nam'] = [entry['title']]; tags['\\xa9cmt'] = [args[-1]]; tags.save()
with open(args[args.index('--download-archive') + 1], 'a') as handle: handle.write('youtube ' + identifier + '\\n')
print('APP_FINAL_OUTPUT\\t' + json.dumps(str(output)))
print('[download] 100.0% of 1MiB')
record['end'] = time.monotonic(); log.write_text(json.dumps(record))
''')
fake.chmod(0o755)
PY
PYTHONHOME="$PRODUCT_RUNTIME/Python.framework/Versions/Current" "$PRODUCT_RUNTIME/bin/python3" -B - <<'PY'
import array, math, os, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(os.environ['PRODUCT_REPOSITORY']) / 'code'))
from audio_processing import process_audio

root = Path(os.environ['PRODUCT_TEST_ROOT'])
fixture = root / 'qc-fixture'; fixture.mkdir()
ffmpeg = str(Path(os.environ['PRODUCT_RUNTIME']) / 'bin/ffmpeg')
samples = array.array('f')
for n in range(48000*3):
    value = .1 * math.sin(2*math.pi*997*n/48000)
    samples.extend([.95 if n == 48000 else value, value])
source = fixture / 'Review fixture.wav'
subprocess.run([ffmpeg, '-v', 'error', '-f', 'f32le', '-ar', '48000', '-ac', '2', '-i', 'pipe:0',
                '-c:a', 'pcm_f32le', str(source)], input=samples.tobytes(), check=True)
report = process_audio(source, ffmpeg=ffmpeg, download_metadata={'id':'repairfixture','extractor_key':'Youtube'})
(root / 'qc-report-id.txt').write_text(report['report_id'])
PY
swiftc -parse-as-library -module-cache-path /private/tmp/playlist-sync-perf-module-cache \
    -framework AppKit -framework WebKit -framework Security \
    "$TEST_DIRECTORY/ProductWorkflow.swift" "$REPOSITORY/app/macos/PlaylistValidation.swift" \
    "$REPOSITORY/app/macos/AccountAuthentication.swift" "$REPOSITORY/app/macos/AccountSettingsEditor.swift" \
    "$REPOSITORY/app/macos/RunMetrics.swift" -o "$CONTENTS/MacOS/Product Tests"
"$CONTENTS/MacOS/Product Tests"
