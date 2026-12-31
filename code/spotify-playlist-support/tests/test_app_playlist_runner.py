import json
import os
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

import certifi


RUNNER = Path(__file__).resolve().parents[2] / "app_playlist_runner.py"
sys.path.insert(0, str(RUNNER.parent))
import drm_replacements
import youtube_replacements


class AppPlaylistRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.fake_ytdlp = self.root / "fake-yt-dlp"
        self.calls = self.root / "calls.txt"
        self.arguments = self.root / "arguments.jsonl"
        self.archive = self.root / "archive.txt"
        self.output = self.root / "music"
        self.stop_file = self.root / "stop.flag"
        self.release_file = self.root / "release.flag"
        self.playlist_url = "https://www.youtube.com/playlist?list=fixture"
        self.entries = [
            {"id": "first", "title": "First Track", "ie_key": "Youtube", "webpage_url": "https://www.youtube.com/watch?v=first"},
            {"id": "second", "title": "Second Track", "ie_key": "Youtube", "webpage_url": "https://www.youtube.com/watch?v=second"},
        ]
        self.fake_ytdlp.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, sys, time\n"
            "args = sys.argv[1:]\n"
            "with open(os.environ['FIXTURE_ARGUMENTS'], 'a', encoding='utf-8') as handle: handle.write(json.dumps(args) + '\\n')\n"
            "if '--dump-single-json' in args:\n"
            "    failure = os.environ.get('FIXTURE_METADATA_FAILURE', '')\n"
            "    if failure:\n"
            "        print('ERROR: fixture playlist is private' if failure == '1' else failure)\n"
            "        raise SystemExit(1)\n"
            "    print(json.dumps({'entries': json.loads(os.environ['FIXTURE_ENTRIES'])}))\n"
            "    raise SystemExit(0)\n"
            "url = args[-1]\n"
            "with open(os.environ['FIXTURE_CALLS'], 'a', encoding='utf-8') as handle: handle.write(url + '\\n')\n"
            "if 'first' in url and os.environ.get('FIXTURE_GATE'):\n"
            "    while not os.path.exists(os.environ['FIXTURE_RELEASE']): time.sleep(0.01)\n"
            "archive = args[args.index('--download-archive') + 1]\n"
            "identifier = url.rsplit('=', 1)[-1]\n"
            "with open(archive, 'a', encoding='utf-8') as handle: handle.write('youtube ' + identifier + '\\n')\n"
            "template = args[args.index('--output') + 1]\n"
            "os.makedirs(os.path.dirname(template), exist_ok=True)\n"
            "open(os.path.join(os.path.dirname(template), identifier + '.m4a'), 'wb').close()\n"
            "print('[download] 100.0% of 1.0MiB at 1.0MiB/s')\n"
        )
        self.fake_ytdlp.chmod(0o755)
        self.archive.write_text("youtube existing\n", encoding="utf-8")

    def tearDown(self):
        self.release_file.touch(exist_ok=True)
        self.temporary.cleanup()

    def environment(self, gated=False):
        environment = os.environ.copy()
        environment.update(
            {
                "YT_DLP_REAL_BIN": str(self.fake_ytdlp),
                "APP_PLAYLIST_NAME": "Fixture playlist",
                "SYNC_STOP_FILE": str(self.stop_file),
                "FIXTURE_ENTRIES": json.dumps(self.entries),
                "FIXTURE_CALLS": str(self.calls),
                "FIXTURE_ARGUMENTS": str(self.arguments),
                "FIXTURE_GATE": "1" if gated else "",
                "FIXTURE_RELEASE": str(self.release_file),
                "FIXTURE_METADATA_FAILURE": "",
            }
        )
        return environment

    def command(self):
        return [
            str(RUNNER),
            "yt-dlp",
            "--audio-format",
            "m4a",
            "--download-archive",
            str(self.archive),
            "--output",
            str(self.output / "%(title)s.%(ext)s"),
            "--js-runtimes",
            "quickjs:/bundled/qjs",
            "--ignore-config",
            "--yes-playlist",
            self.playlist_url,
        ]

    def app_events(self, output):
        return [
            json.loads(line.removeprefix("APP_EVENT\t"))
            for line in output.splitlines()
            if line.startswith("APP_EVENT\t")
        ]

    def test_existing_tracks_skip_and_new_tracks_create_files(self):
        self.entries.insert(
            0,
            {"id": "existing", "title": "Already Here", "ie_key": "Youtube", "webpage_url": "https://www.youtube.com/watch?v=existing"},
        )
        result = subprocess.run(self.command(), env=self.environment(), capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(self.calls.read_text(encoding="utf-8").splitlines(), ["https://www.youtube.com/watch?v=first", "https://www.youtube.com/watch?v=second"])
        self.assertTrue((self.output / "first.m4a").is_file())
        self.assertTrue((self.output / "second.m4a").is_file())
        invocations = [json.loads(line) for line in self.arguments.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(invocations), 3)
        for arguments in invocations:
            self.assertIn("--ignore-config", arguments)
            runtime_index = arguments.index("--js-runtimes")
            self.assertEqual(arguments[runtime_index + 1], "quickjs:/bundled/qjs")
        statuses = [event["status"] for event in self.app_events(result.stdout) if event["event"] == "trackFinished"]
        self.assertEqual(statuses, ["skipped", "downloaded", "downloaded"])
        finished_tracks = [event for event in self.app_events(result.stdout) if event["event"] == "trackFinished"]
        self.assertEqual([event["trackKey"] for event in finished_tracks], ["youtube:existing", "youtube:first", "youtube:second"])

    def test_track_key_uses_url_when_extractor_id_is_missing(self):
        self.entries = [{"title": "Link only", "webpage_url": "https://www.youtube.com/watch?v=link-only"}]
        result = subprocess.run(self.command(), env=self.environment(), capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        events = self.app_events(result.stdout)
        finished = [event for event in events if event["event"] == "trackFinished"]
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0]["trackKey"], "url:https://www.youtube.com/watch?v=link-only")

    def test_track_without_direct_url_emits_one_failure(self) -> None:
        self.entries = [{"id": "no-link", "title": "Unavailable link"}]
        result = subprocess.run(self.command(), env=self.environment(), capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
        finished = [event for event in self.app_events(result.stdout) if event["event"] == "trackFinished"]
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0]["status"], "failed")

    def test_unreadable_private_playlist_fails_before_any_track_starts(self):
        environment = self.environment()
        environment["FIXTURE_METADATA_FAILURE"] = "1"

        result = subprocess.run(self.command(), env=environment, capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, 1)
        self.assertFalse(self.calls.exists())
        events = self.app_events(result.stdout)
        self.assertFalse(any(event["event"] == "trackStarted" for event in events))
        self.assertTrue(any(event.get("message", "").startswith("Could not read this playlist") for event in events))

    def test_unreachable_playlist_reports_network_error_instead_of_privacy_error(self):
        environment = self.environment()
        environment["FIXTURE_METADATA_FAILURE"] = (
            "ERROR: [soundcloud] example: Failed to resolve 'api-v2.soundcloud.com' "
            "([Errno 8] nodename nor servname provided)"
        )

        result = subprocess.run(self.command(), env=environment, capture_output=True, text=True, check=False)

        self.assertEqual(result.returncode, 1)
        events = self.app_events(result.stdout)
        playlist_error = next(event for event in events if event["event"] == "playlistError")
        self.assertEqual(
            playlist_error["message"],
            "Could not reach the music service. Check your internet connection and try again.",
        )
        self.assertFalse(any(event["event"] == "trackStarted" for event in events))

    def test_stop_finishes_active_track_and_does_not_start_the_next(self):
        process = subprocess.Popen(self.command(), env=self.environment(gated=True), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (not self.calls.exists() or not self.calls.read_text(encoding="utf-8").strip()):
            time.sleep(0.01)
        self.assertTrue(self.calls.exists() and self.calls.read_text(encoding="utf-8").strip(), "first track never started")
        self.stop_file.touch()
        self.release_file.touch()
        stdout, _ = process.communicate(timeout=5)

        self.assertEqual(process.returncode, 130, stdout)
        self.assertEqual(self.calls.read_text(encoding="utf-8").splitlines(), ["https://www.youtube.com/watch?v=first"])
        self.assertTrue((self.output / "first.m4a").is_file())
        events = self.app_events(stdout)
        self.assertIn("downloaded", [event.get("status") for event in events if event["event"] == "trackFinished"])
        self.assertTrue(any(event["event"] == "playlistStopped" for event in events))

    def test_resume_after_stop_skips_finished_track_and_downloads_remaining_track(self):
        process = subprocess.Popen(self.command(), env=self.environment(gated=True), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (not self.calls.exists() or not self.calls.read_text(encoding="utf-8").strip()):
            time.sleep(0.01)
        self.assertTrue(self.calls.exists() and self.calls.read_text(encoding="utf-8").strip(), "first track never started")
        self.stop_file.touch()
        self.release_file.touch()
        stopped_output, _ = process.communicate(timeout=5)

        self.assertEqual(process.returncode, 130, stopped_output)
        self.assertTrue((self.output / "first.m4a").is_file())
        self.assertFalse((self.output / "second.m4a").exists())
        self.stop_file.unlink()

        resumed = subprocess.run(self.command(), env=self.environment(), capture_output=True, text=True, check=False)

        self.assertEqual(resumed.returncode, 0, resumed.stderr + resumed.stdout)
        self.assertTrue((self.output / "first.m4a").is_file())
        self.assertTrue((self.output / "second.m4a").is_file())
        self.assertEqual(
            self.calls.read_text(encoding="utf-8").splitlines(),
            ["https://www.youtube.com/watch?v=first", "https://www.youtube.com/watch?v=second"],
        )
        finished = [event for event in self.app_events(resumed.stdout) if event["event"] == "trackFinished"]
        self.assertEqual([(event["trackKey"], event["status"]) for event in finished], [
            ("youtube:first", "skipped"),
            ("youtube:second", "downloaded"),
        ])
        summary = next(event for event in self.app_events(resumed.stdout) if event["event"] == "playlistFinished")
        self.assertEqual((summary["downloaded"], summary["skipped"], summary["failed"]), (1, 1, 0))

    def test_app_mode_keeps_even_confident_replacements_pending(self):
        previous = os.environ.get("REQUIRE_EXPLICIT_APPROVAL")
        os.environ["REQUIRE_EXPLICIT_APPROVAL"] = "1"
        try:
            self.assertEqual(drm_replacements.automatic_approval("PASS", "https://www.youtube.com/watch?v=candidate"), "PENDING")
        finally:
            if previous is None:
                os.environ.pop("REQUIRE_EXPLICIT_APPROVAL", None)
            else:
                os.environ["REQUIRE_EXPLICIT_APPROVAL"] = previous

    def test_metadata_lookups_use_verified_tls_opener(self):
        soundcloud_html = (
            b'<meta property="og:title" content="Original Song">'
            b'<meta itemprop="name" content="Original Artist">'
        )
        with patch.object(drm_replacements, "metadata_http_opener") as opener_factory:
            opener = Mock()
            opener.open.return_value = BytesIO(soundcloud_html)
            opener_factory.return_value = opener
            title, artist, _ = drm_replacements.public_soundcloud_metadata(
                "https://soundcloud.com/artist/song", 5, self.root / "drm.log"
            )

        opener_factory.assert_called_once_with("")
        opener.open.assert_called_once()
        self.assertEqual((title, artist), ("Original Song", "Original Artist"))

        with patch.object(youtube_replacements, "metadata_http_opener") as opener_factory:
            opener = Mock()
            opener.open.return_value = BytesIO(b"<html>Bandcamp search results</html>")
            opener_factory.return_value = opener
            result = youtube_replacements.bandcamp_search_page(
                "Original Song", 5, self.root / "youtube.log"
            )

        opener_factory.assert_called_once_with("")
        opener.open.assert_called_once()
        self.assertIn("Bandcamp search results", result)

    def test_metadata_tls_opener_uses_certifi_bundle_by_default(self):
        with patch.dict(os.environ):
            os.environ.pop("SSL_CERT_FILE", None)
            with patch.object(
                drm_replacements.ssl,
                "create_default_context",
                wraps=ssl.create_default_context,
            ) as create_context:
                opener = drm_replacements.metadata_http_opener()

        create_context.assert_called_once_with(cafile=certifi.where())
        https_handler = next(
            handler for handler in opener.handlers
            if isinstance(handler, drm_replacements.HTTPSHandler)
        )
        self.assertGreater(len(https_handler._context.get_ca_certs()), 0)

    def test_empty_browser_setting_disables_youtube_replacement_cookies(self) -> None:
        previous = os.environ.get("YOUTUBE_COOKIE_BROWSER")
        previous_config_flag = os.environ.get("APP_NO_YTDLP_CONFIG")
        os.environ["YOUTUBE_COOKIE_BROWSER"] = ""
        os.environ["APP_NO_YTDLP_CONFIG"] = "1"
        try:
            self.assertEqual(youtube_replacements.youtube_cookie_options(), [])
            arguments = youtube_replacements.youtube_metadata_args(
                "yt-dlp", "https://www.youtube.com/watch?v=public"
            )
            self.assertNotIn("--cookies-from-browser", arguments)
            self.assertIn("--ignore-config", arguments)
            download_arguments = youtube_replacements.replacement_download_args(
                "yt-dlp", self.output, self.archive, "https://www.youtube.com/watch?v=public", "youtube"
            )
            self.assertNotIn("--cookies-from-browser", download_arguments)
            self.assertIn("--ignore-config", download_arguments)

            drm_metadata_arguments = drm_replacements.common_metadata_args("yt-dlp")
            self.assertIn("--ignore-config", drm_metadata_arguments)
            drm_download_arguments = drm_replacements.download_args(
                "yt-dlp", self.output, self.archive, "https://www.youtube.com/watch?v=public",
                "public", None, ""
            )
            self.assertIn("--ignore-config", drm_download_arguments)
        finally:
            if previous is None:
                os.environ.pop("YOUTUBE_COOKIE_BROWSER", None)
            else:
                os.environ["YOUTUBE_COOKIE_BROWSER"] = previous
            if previous_config_flag is None:
                os.environ.pop("APP_NO_YTDLP_CONFIG", None)
            else:
                os.environ["APP_NO_YTDLP_CONFIG"] = previous_config_flag

    def test_replacement_downloads_embed_art_without_forced_thumbnail_conversion(self) -> None:
        drm_arguments = drm_replacements.download_args(
            "yt-dlp",
            self.output,
            self.archive,
            "https://www.youtube.com/watch?v=drm-track",
            "drm-track",
            None,
            "",
        )
        youtube_arguments = youtube_replacements.replacement_download_args(
            "yt-dlp",
            self.output,
            self.archive,
            "https://www.youtube.com/watch?v=replacement-track",
            "youtube",
        )

        for arguments in (drm_arguments, youtube_arguments):
            self.assertIn("--embed-thumbnail", arguments)
            self.assertNotIn("--convert-thumbnails", arguments)


if __name__ == "__main__":
    unittest.main()
