"""Exercise the portable worker as a subprocess; this is not Windows GUI QA."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


@unittest.skipUnless(os.name == "posix", "POSIX fixture executable; native Windows probes run from verify_package.py")
class WorkerFlowTests(unittest.TestCase):
    def test_real_worker_normalizes_collision_names_preserves_tags_and_skips_repeat(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("FFmpeg is needed for the tiny offline AAC fixture")
        from mutagen.mp4 import MP4, MP4Cover
        with tempfile.TemporaryDirectory(prefix="playlist-sync-worker-flow-") as temporary:
            root = Path(temporary)
            library = root / "Music Café 音楽"
            library.mkdir()
            template = root / "template.m4a"
            image = root / "cover.png"
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.1",
                            "-c:a", "aac", str(template)], check=True, capture_output=True)
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=16x16",
                            "-frames:v", "1", str(image)], check=True, capture_output=True)
            audio = MP4(template)
            audio["covr"] = [MP4Cover(image.read_bytes(), imageformat=MP4Cover.FORMAT_PNG)]
            audio.save()
            fake = root / "fake-downloader"
            fake.write_text(textwrap.dedent('''\
                #!/usr/bin/env python3
                import json, os, shutil, sys
                from pathlib import Path
                from mutagen.mp4 import MP4
                args = sys.argv[1:]
                if '--dump-single-json' in args:
                    print(json.dumps({'title':'Café playlist', 'entries':[
                        {'id':identifier, 'ie_key':'Youtube', 'title':'Artist - Track',
                         'url':'https://www.youtube.com/watch?v=' + identifier}
                        for identifier in ('fixture0001','fixture0002')]}))
                    raise SystemExit(0)
                identifier = args[-1].split('v=')[-1]
                output = args[args.index('--output') + 1] % {'title':'Artist - Track','id':identifier,'ext':'m4a'}
                shutil.copyfile(os.environ['FIXTURE_AUDIO'], output)
                audio = MP4(output)
                audio['©nam'] = ['Artist - Track']
                audio['©ART'] = ['Artist']
                audio['©cmt'] = [args[-1]]
                audio.save()
                with open(args[args.index('--download-archive') + 1], 'a') as handle:
                    handle.write('youtube ' + identifier + '\\n')
                with open(os.environ['FIXTURE_CALLS'], 'a') as handle:
                    handle.write(identifier + '\\n')
                print('Fixture complete')
            '''), encoding="utf-8")
            fake.chmod(0o755)
            state = root / "state"
            job = root / "job.json"
            job.write_text(json.dumps(dict(library=str(library), state=str(state), stop=str(root / "stop"), playlists=[
                dict(name="Jazz", service="YouTube Music", url="https://music.youtube.com/playlist?list=PLfixture")])), encoding="utf-8")
            environment = dict(os.environ, YT_DLP_REAL_BIN=str(fake), FIXTURE_AUDIO=str(template),
                               FIXTURE_CALLS=str(root / "calls"), APP_NO_YTDLP_CONFIG="1")
            command = [sys.executable, "-B", str(ROOT / "app/windows/worker.py"), "--desktop-sync", "--job", str(job)]
            first = subprocess.run(command, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
            events = [json.loads(line.split("\t", 1)[1]) for line in first.stdout.splitlines() if line.startswith("APP_EVENT\t")]
            self.assertEqual([e["status"] for e in events if e["event"] == "trackFinished"], ["downloaded", "downloaded"])
            self.assertEqual(sorted(p.name for p in (library / "Jazz").glob("*.m4a")), ["Track (2).m4a", "Track.m4a"])
            for path in (library / "Jazz").glob("*.m4a"):
                audio = MP4(path)
                self.assertEqual(audio["©nam"], ["Track"])
                self.assertEqual(audio["©ART"], ["Artist"])
                self.assertTrue(audio.get("covr"))
            second = subprocess.run(command, env=environment, capture_output=True, text=True, encoding="utf-8", timeout=30)
            self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
            events = [json.loads(line.split("\t", 1)[1]) for line in second.stdout.splitlines() if line.startswith("APP_EVENT\t")]
            self.assertEqual([e["status"] for e in events if e["event"] == "trackFinished"], ["skipped", "skipped"])
            self.assertEqual((root / "calls").read_text().splitlines(), ["fixture0001", "fixture0002"])
            self.assertEqual(len((state / "logs/archive.txt").read_text().splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
