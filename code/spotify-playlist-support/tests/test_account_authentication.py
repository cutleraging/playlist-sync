import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

CODE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CODE))
import app_playlist_runner
import drm_replacements
import youtube_replacements


class AccountAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.sc = self.root / "soundcloud.txt"
        self.yt = self.root / "youtube.txt"
        self.sc.write_text("# Netscape HTTP Cookie File\n.soundcloud.com\tTRUE\t/\tTRUE\t0\toauth_token\tSC_FIXTURE\n")
        self.yt.write_text("# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tYT_FIXTURE\n")
        self.auth = {"SOUNDCLOUD_COOKIE_FILE": str(self.sc), "YOUTUBE_COOKIE_FILE": str(self.yt),
                     "SOUNDCLOUD_COOKIE_BROWSER": "", "YOUTUBE_COOKIE_BROWSER": "", "SOUNDCLOUD_AUTHORIZATION": ""}

    def assert_cookie(self, args, expected, forbidden):
        self.assertIn("--cookies", args)
        self.assertEqual(args[args.index("--cookies") + 1], str(expected))
        self.assertNotIn(str(forbidden), args)

    def test_playlist_scan_retains_file_and_browser_authentication(self):
        for option, value in [("--cookies", str(self.yt)), ("--cookies-from-browser", "firefox")]:
            args = ["--audio-format", "m4a", option, value, "https://www.youtube.com/playlist?list=fixture"]
            result = app_playlist_runner.metadata_command("yt-dlp", args[-1], args)
            self.assertEqual(result[result.index(option) + 1], value)
            self.assertEqual(app_playlist_runner.download_arguments(args)[-3:-1], [option, value])

    def test_discovery_and_replacement_downloads_use_only_the_service_session(self):
        with patch.dict(os.environ, self.auth):
            sc_args = [drm_replacements.source_playlist_args("yt-dlp", "https://soundcloud.com/a/sets/b"),
                       drm_replacements.source_detail_args("yt-dlp", "https://soundcloud.com/a/b"),
                       youtube_replacements.soundcloud_search_args("yt-dlp", "fixture", 1),
                       youtube_replacements.service_detail_args("yt-dlp", "https://soundcloud.com/a/b", "soundcloud"),
                       youtube_replacements.replacement_download_args("yt-dlp", self.root, self.root / "archive", "https://soundcloud.com/a/b", "soundcloud")]
            yt_args = [drm_replacements.youtube_search_args("yt-dlp", "fixture", 1),
                       drm_replacements.youtube_metadata_args("yt-dlp", "https://www.youtube.com/watch?v=fixture0000"),
                       youtube_replacements.youtube_metadata_args("yt-dlp", "https://www.youtube.com/watch?v=fixture0000"),
                       youtube_replacements.youtube_search_args("yt-dlp", "fixture", 1)]
        for args in sc_args:
            self.assert_cookie(args, self.sc, self.yt)
        for args in yt_args:
            self.assert_cookie(args, self.yt, self.sc)

    def test_shell_and_desktop_wrapper_keep_accounts_through_scan_and_download(self):
        fake = self.root / "fake-yt-dlp"
        calls = self.root / "calls.jsonl"
        fake.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if '--version' in args:
    print('fixture'); raise SystemExit(0)
url = args[-1]
sc = 'soundcloud.com' in url
if '--cookies' not in args:
    print('ERROR: missing account session'); raise SystemExit(1)
jar = Path(args[args.index('--cookies') + 1]).read_text()
if ('SC_FIXTURE' if sc else 'YT_FIXTURE') not in jar:
    print('ERROR: wrong service session'); raise SystemExit(1)
with open(os.environ['AUTH_FIXTURE_CALLS'], 'a') as handle: handle.write(json.dumps({'soundcloud':sc,'metadata':'--dump-single-json' in args}) + '\\n')
identifier = 'sc-fixture' if sc else 'ytfixture00'
if '--dump-single-json' in args:
    track_url = 'https://soundcloud.com/fixture/song' if sc else 'https://www.youtube.com/watch?v=ytfixture00'
    print(json.dumps({'entries':[{'id':identifier,'title':'Fixture track','ie_key':'Soundcloud' if sc else 'Youtube','webpage_url':track_url}]}))
else:
    archive = Path(args[args.index('--download-archive')+1]); archive.parent.mkdir(parents=True,exist_ok=True)
    with archive.open('a') as handle: handle.write(('soundcloud' if sc else 'youtube')+' '+identifier+'\\n')
    print('[download] 100%')
''')
        fake.chmod(0o755)
        config = self.root / "playlists.tsv"
        config.write_text("service\tplaylist_name\tplaylist_url\nsoundcloud\tSC fixture\thttps://soundcloud.com/fixture/sets/test\nyoutube-music\tYT fixture\thttps://music.youtube.com/playlist?list=fixture\n")
        env = os.environ.copy()
        env.update(self.auth)
        env.update({"TARGET_DIRECTORY": str(self.root), "PLAYLIST_DIRECTORY": str(self.root / "music"),
                    "LOG_DIRECTORY": str(self.root / "logs"), "RUNS_DIRECTORY": str(self.root / "logs/runs"),
                    "PLAYLIST_ARCHIVE_DIRECTORY": str(self.root / "archives"), "ARCHIVE_FILE": str(self.root / "archive"),
                    "YT_DLP_BIN": str(fake), "APP_YTDLP_WRAPPER": str(CODE / "app_playlist_runner.py"),
                    "PYTHON_BIN": sys.executable, "AUTH_FIXTURE_CALLS": str(calls),
                    "YOUTUBE_MUSIC_COOKIE_FILE": str(self.yt), "MAX_PARALLEL": "1", "CONTENT_DEDUP_ENABLED": "0",
                    "NORMALIZE_TRACK_METADATA": "0", "DRM_DISCOVERY_ENABLED": "0", "YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED": "0",
                    "YOUTUBE_FRESH_COOKIE_RETRIES": "0", "APP_NO_YTDLP_CONFIG": "1"})
        result = subprocess.run(["bash", str(CODE / "sync_v4.sh"), "--config", str(config)], env=env, text=True, capture_output=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        records = [json.loads(line) for line in calls.read_text().splitlines()]
        for service in [True, False]:
            self.assertTrue(any(r['soundcloud'] == service and r['metadata'] for r in records))
            self.assertTrue(any(r['soundcloud'] == service and not r['metadata'] for r in records))


if __name__ == "__main__":
    unittest.main()
