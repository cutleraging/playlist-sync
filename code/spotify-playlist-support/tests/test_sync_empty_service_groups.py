import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class EmptyServiceGroupTests(unittest.TestCase):
    def test_reused_track_does_not_duplicate_playlist_archive_entries(self):
        repository = Path(__file__).resolve().parents[3]
        script = repository / "code" / "sync_v4.sh"

        with tempfile.TemporaryDirectory(prefix="playlist-sync-reused-archive-") as temporary:
            root = Path(temporary)
            target = root / "library"
            config = root / "playlists.tsv"
            fake_ytdlp = root / "fake-yt-dlp"
            playlist_audio = target / "playlists" / "QA only" / "QA Track.m4a"
            playlist_archive = target / ".playlist-archives" / "soundcloud__qa_only.txt"
            index = target / "logs" / "content-dedup" / "content-index.jsonl"
            playlist_audio.parent.mkdir(parents=True)
            playlist_audio.write_bytes(b"reused audio fixture")
            playlist_archive.parent.mkdir(parents=True)
            playlist_archive.write_text("soundcloud qa-track\n", encoding="utf-8")
            index.parent.mkdir(parents=True)
            file_stat = playlist_audio.stat()
            index.write_text(
                json.dumps(
                    {
                        "path": "playlists/QA only/QA Track.m4a",
                        "size": file_stat.st_size,
                        "mtime_ns": file_stat.st_mtime_ns,
                        "title": "QA Track",
                        "artist": "",
                        "keys": ["soundcloud:id:qa-track"],
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            config.write_text(
                "service\tplaylist_name\tplaylist_url\n"
                "soundcloud\tQA only\thttps://soundcloud.com/example/sets/qa-only\n",
                encoding="utf-8",
            )
            fake_ytdlp.write_text(
                "#!/bin/bash\n"
                "set -uo pipefail\n"
                "if [ \"${1:-}\" = \"--version\" ]; then printf '2026.09.29\\n'; exit 0; fi\n"
                "for argument in \"$@\"; do\n"
                "    if [ \"$argument\" = \"--dump-json\" ]; then\n"
                "        printf '%s\\n' '{\"id\":\"qa-track\",\"title\":\"QA Track\",\"webpage_url\":\"https://soundcloud.com/example/qa-track\",\"extractor_key\":\"Soundcloud\"}'\n"
                "        exit 0\n"
                "    fi\n"
                "done\n"
                "exit 0\n"
            )
            fake_ytdlp.chmod(0o755)

            environment = os.environ.copy()
            environment.update(
                {
                    "TARGET_DIRECTORY": str(target),
                    "LOG_DIRECTORY": str(target / "logs"),
                    "RUNS_DIRECTORY": str(target / "logs" / "runs"),
                    "PLAYLIST_DIRECTORY": str(target / "playlists"),
                    "PLAYLIST_ARCHIVE_DIRECTORY": str(target / ".playlist-archives"),
                    "ARCHIVE_FILE": str(target / "logs" / "archive.txt"),
                    "CONTENT_INDEX_FILE": str(index),
                    "PLAYLIST_CONFIG_FILE": str(config),
                    "YT_DLP_BIN": str(fake_ytdlp),
                    "SPOTDL_BIN": "/usr/bin/true",
                    "APP_YTDLP_WRAPPER": "",
                    "NORMALIZE_TRACK_METADATA": "0",
                    "CONTENT_DEDUP_ENABLED": "1",
                    "DRM_DISCOVERY_ENABLED": "0",
                    "YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED": "0",
                    "YOUTUBE_FRESH_COOKIE_RETRIES": "0",
                    "YOUTUBE_COOKIE_BROWSER": "",
                    "MAX_PARALLEL": "1",
                    "SOUNDCLOUD_MAX_PARALLEL": "1",
                    "YOUTUBE_MUSIC_MAX_PARALLEL": "1",
                    "SPOTIFY_MAX_PARALLEL": "1",
                }
            )

            result = subprocess.run(
                ["/bin/bash", str(script), "--config", str(config)],
                cwd=repository,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )

            self.assertEqual(result.returncode, 0, msg=f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")
            archive_lines = playlist_archive.read_text(encoding="utf-8").splitlines()
            self.assertEqual(archive_lines.count("soundcloud qa-track"), 1)

    def test_soundcloud_download_embeds_artwork_without_forced_thumbnail_conversion(self):
        repository = Path(__file__).resolve().parents[3]
        script = repository / "code" / "sync_v4.sh"

        with tempfile.TemporaryDirectory(prefix="playlist-sync-thumbnail-args-") as temporary:
            root = Path(temporary)
            target = root / "library"
            config = root / "playlists.tsv"
            fake_ytdlp = root / "fake-yt-dlp"
            recorded_arguments = root / "yt-dlp-arguments.txt"
            config.write_text(
                "service\tplaylist_name\tplaylist_url\n"
                "soundcloud\tQA only\thttps://soundcloud.com/example/sets/qa-only\n",
                encoding="utf-8",
            )
            fake_ytdlp.write_text(
                "#!/bin/bash\n"
                "set -uo pipefail\n"
                "if [ \"${1:-}\" = \"--version\" ]; then printf '2026.09.29\\n'; exit 0; fi\n"
                "printf '%s\\n' \"$@\" >> \"$FIXTURE_ARGUMENTS\"\n"
                "output=\"\"\n"
                "previous=\"\"\n"
                "for argument in \"$@\"; do\n"
                "    if [ \"$previous\" = \"--output\" ]; then output=\"$argument\"; fi\n"
                "    previous=\"$argument\"\n"
                "done\n"
                "output=\"${output//\\%(title\\)s/QA Track}\"\n"
                "output=\"${output//\\%(ext\\)s/m4a}\"\n"
                "mkdir -p \"$(dirname \"$output\")\"\n"
                "printf 'fixture audio' > \"$output\"\n"
                "printf '[track] QA Track || https://soundcloud.com/example/track\\n'\n"
            )
            fake_ytdlp.chmod(0o755)

            environment = os.environ.copy()
            environment.update(
                {
                    "TARGET_DIRECTORY": str(target),
                    "LOG_DIRECTORY": str(target / "logs"),
                    "RUNS_DIRECTORY": str(target / "logs" / "runs"),
                    "PLAYLIST_DIRECTORY": str(target / "playlists"),
                    "PLAYLIST_ARCHIVE_DIRECTORY": str(target / ".playlist-archives"),
                    "ARCHIVE_FILE": str(target / "logs" / "archive.txt"),
                    "PLAYLIST_CONFIG_FILE": str(config),
                    "YT_DLP_BIN": str(fake_ytdlp),
                    "SPOTDL_BIN": "/usr/bin/true",
                    "FIXTURE_ARGUMENTS": str(recorded_arguments),
                    "APP_YTDLP_WRAPPER": "",
                    "NORMALIZE_TRACK_METADATA": "0",
                    "CONTENT_DEDUP_ENABLED": "0",
                    "DRM_DISCOVERY_ENABLED": "0",
                    "YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED": "0",
                    "YOUTUBE_FRESH_COOKIE_RETRIES": "0",
                    "YOUTUBE_COOKIE_BROWSER": "",
                    "MAX_PARALLEL": "1",
                    "SOUNDCLOUD_MAX_PARALLEL": "1",
                    "YOUTUBE_MUSIC_MAX_PARALLEL": "1",
                    "SPOTIFY_MAX_PARALLEL": "1",
                }
            )

            result = subprocess.run(
                ["/bin/bash", str(script), "--config", str(config)],
                cwd=repository,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )

            self.assertEqual(result.returncode, 0, msg=f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")
            self.assertTrue((target / "playlists" / "QA only" / "QA Track.m4a").is_file())
            arguments = recorded_arguments.read_text(encoding="utf-8").splitlines()
            self.assertIn("--embed-thumbnail", arguments)
            self.assertNotIn("--convert-thumbnails", arguments)

    def test_sync_all_continues_when_a_service_has_no_playlists(self):
        repository = Path(__file__).resolve().parents[3]
        script = repository / "code" / "sync_v4.sh"

        with tempfile.TemporaryDirectory(prefix="playlist-sync-empty-service-") as temporary:
            root = Path(temporary)
            target = root / "library"
            config = root / "playlists.tsv"
            config.write_text(
                "service\tplaylist_name\tplaylist_url\n"
                "youtube-music\tQA only\thttps://music.youtube.com/playlist?list=PLTEST\n",
                encoding="utf-8",
            )

            environment = os.environ.copy()
            environment.update(
                {
                    "TARGET_DIRECTORY": str(target),
                    "LOG_DIRECTORY": str(target / "logs"),
                    "RUNS_DIRECTORY": str(target / "logs" / "runs"),
                    "PLAYLIST_DIRECTORY": str(target / "playlists"),
                    "PLAYLIST_ARCHIVE_DIRECTORY": str(target / ".playlist-archives"),
                    "ARCHIVE_FILE": str(target / "logs" / "archive.txt"),
                    "PLAYLIST_CONFIG_FILE": str(config),
                    "YT_DLP_BIN": "/usr/bin/true",
                    "SPOTDL_BIN": "/usr/bin/true",
                    "NORMALIZE_TRACK_METADATA": "0",
                    "CONTENT_DEDUP_ENABLED": "0",
                    "DRM_DISCOVERY_ENABLED": "0",
                    "YOUTUBE_REPLACEMENT_DISCOVERY_ENABLED": "0",
                    "YOUTUBE_FRESH_COOKIE_RETRIES": "0",
                    "YOUTUBE_COOKIE_BROWSER": "",
                    "MAX_PARALLEL": "1",
                    "SOUNDCLOUD_MAX_PARALLEL": "1",
                    "YOUTUBE_MUSIC_MAX_PARALLEL": "1",
                    "SPOTIFY_MAX_PARALLEL": "1",
                }
            )

            result = subprocess.run(
                ["/bin/bash", str(script), "--config", str(config)],
                cwd=repository,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )

            self.assertEqual(result.returncode, 0, msg=f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}")
            latest_run = Path(environment["RUNS_DIRECTORY"]) / "latest_run.txt"
            run_directory = Path(latest_run.read_text(encoding="utf-8").strip())
            run_log = (run_directory / "full_log.txt").read_text(encoding="utf-8")
            self.assertIn("Starting YouTube Music downloads", run_log)
            self.assertIn("Synchronizing YouTube Music playlist: QA only", run_log)
            self.assertIn("Finished YouTube Music playlist: QA only", run_log)


if __name__ == "__main__":
    unittest.main()
