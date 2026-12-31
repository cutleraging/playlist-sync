#!/usr/bin/env python3
"""Deterministic fixture tests for the Spotify review-gated workflow."""

from __future__ import annotations

import argparse
import csv
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


FEATURE_DIRECTORY = Path(__file__).resolve().parents[1]
REPOSITORY_DIRECTORY = FEATURE_DIRECTORY.parents[1]
CODE_DIRECTORY = REPOSITORY_DIRECTORY / "code"
TEST_OUTPUT_DIRECTORY = FEATURE_DIRECTORY / "test-output"
sys.path.insert(0, str(CODE_DIRECTORY))

import content_dedup  # noqa: E402
import spotify_playlist  # noqa: E402


class SpotifyPlaylistTests(unittest.TestCase):
    def setUp(self) -> None:
        TEST_OUTPUT_DIRECTORY.mkdir(parents=True, exist_ok=True)
        self.temp_directory = tempfile.TemporaryDirectory(prefix="fixture-", dir=str(TEST_OUTPUT_DIRECTORY))
        self.root = Path(self.temp_directory.name)
        self.run_directory = self.root / "run"
        self.mapping_file = self.root / ".playlist-archives" / "spotify__Spotify_Test.mappings.tsv"
        self.manifest_file = self.run_directory / "spotify_matches.tsv"
        self.summary_file = self.run_directory / "spotify.summary.tsv"

    def tearDown(self) -> None:
        self.temp_directory.cleanup()

    def command(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(CODE_DIRECTORY)
        return subprocess.run(
            [sys.executable, "-B", str(CODE_DIRECTORY / "spotify_playlist.py"), *arguments],
            cwd=str(REPOSITORY_DIRECTORY),
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def discover(self) -> None:
        result = self.command(
            "discover",
            "--playlist-name",
            "Spotify Test",
            "--playlist-url",
            "https://open.spotify.com/playlist/37i9dQZF1EXAMPLE123456",
            "--run-dir",
            str(self.run_directory),
            "--output",
            str(self.manifest_file),
            "--mapping-file",
            str(self.mapping_file),
            "--summary",
            str(self.summary_file),
            "--spotdl",
            str(FEATURE_DIRECTORY / "tests/fake_spotdl.sh"),
            "--yt-dlp",
            str(FEATURE_DIRECTORY / "tests/fake_yt_dlp.sh"),
            "--no-resolve",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @staticmethod
    def read_rows(path: Path) -> list[dict[str, str]]:
        with path.open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle, delimiter="\t"))

    def test_discovery_is_review_gated_and_explicit(self) -> None:
        self.discover()
        manifest = self.read_rows(self.manifest_file)
        mapping = self.read_rows(self.mapping_file)
        statuses = {row["spotify_track_id"]: row["status"] for row in mapping}
        self.assertEqual(len(manifest), 6)
        self.assertEqual(statuses["1111111111111111111111"], "PENDING")
        self.assertEqual(statuses["2222222222222222222222"], "AMBIGUOUS_CANDIDATE")
        self.assertEqual(statuses["3333333333333333333333"], "UNSUPPORTED_LOCAL")
        self.assertEqual(statuses["4444444444444444444444"], "UNSUPPORTED_EPISODE")
        self.assertEqual(statuses["5555555555555555555555"], "UNAVAILABLE_SPOTIFY")
        self.assertEqual(sum(row["status"] == "DUPLICATE" for row in manifest), 1)
        summary = {row["category"]: int(row["count"]) for row in self.read_rows(self.summary_file)}
        self.assertEqual(summary["Pending review"], 1)
        self.assertEqual(summary["Ambiguous candidate"], 1)
        self.assertEqual(summary["Unsupported local track or episode"], 2)
        self.assertEqual(summary["Unavailable Spotify item"], 1)
        self.assertEqual(summary["Successfully downloaded"], 0)

    def test_spotdl_args_are_forwarded_before_save_operation(self) -> None:
        output = self.root / "metadata.spotdl"
        completed = subprocess.CompletedProcess([], 0, "", "")
        with patch.dict(os.environ, {"SPOTDL_ARGS": "--user-auth --headless"}), patch.object(
            spotify_playlist.subprocess,
            "run",
            return_value=completed,
        ) as run:
            status, stdout, stderr = spotify_playlist.invoke_metadata_tool(
                "/private/tmp/spotdl",
                "https://open.spotify.com/playlist/37i9dQZF1EXAMPLE123456",
                output,
                False,
                10,
            )
        self.assertEqual((status, stdout, stderr), (0, "", ""))
        self.assertEqual(
            run.call_args.args[0],
            [
                "/private/tmp/spotdl",
                "--user-auth",
                "--headless",
                "save",
                "https://open.spotify.com/playlist/37i9dQZF1EXAMPLE123456",
                "--save-file",
                str(output),
            ],
        )

    def test_spotdl_timeout_is_not_misclassified_as_authentication(self) -> None:
        with patch.object(
            spotify_playlist.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(["spotdl", "save"], 10),
        ):
            status, stdout, stderr = spotify_playlist.invoke_metadata_tool(
                "/private/tmp/spotdl",
                "https://open.spotify.com/playlist/37i9dQZF1EXAMPLE123456",
                self.root / "metadata.spotdl",
                False,
                10,
            )
        self.assertEqual(status, 1)
        self.assertEqual(stdout, "")
        self.assertEqual(stderr, "spotDL metadata command timed out after 10 seconds")
        self.assertFalse(spotify_playlist.is_authentication_error(stderr))
        self.assertTrue(spotify_playlist.is_authentication_error("SpotifyOAuth: login required"))

    def test_approved_download_embeds_art_without_forced_thumbnail_conversion(self) -> None:
        staging = self.root / "staging"
        staging.mkdir()
        args = argparse.Namespace(
            yt_dlp="/private/tmp/yt-dlp",
            download_retries=1,
            fragment_retries=1,
            file_access_retries=1,
            timeout_seconds=10,
            proxy="",
            js_runtimes="",
            remote_components="",
            youtube_cookie_file=None,
            youtube_cookie_browser="",
        )
        row = {
            "candidate_url": "https://www.youtube.com/watch?v=approved",
            "candidate_service": "youtube",
        }
        with patch.object(
            spotify_playlist.subprocess,
            "run",
            return_value=subprocess.CompletedProcess([], 0, "", ""),
        ) as run:
            status, _output = spotify_playlist.run_yt_dlp(
                row, args, staging, self.root / "archive.txt"
            )

        self.assertEqual(status, 0)
        arguments = run.call_args.args[0]
        self.assertIn("--embed-thumbnail", arguments)
        self.assertNotIn("--convert-thumbnails", arguments)

    def approve_normal_mapping(self) -> dict[str, str]:
        rows = self.read_rows(self.mapping_file)
        normal = next(row for row in rows if row["spotify_track_id"] == "1111111111111111111111")
        normal["status"] = "APPROVED"
        spotify_playlist.atomic_write_tsv(self.mapping_file, rows)
        return normal

    def test_approved_download_preserves_provenance_and_is_idempotent(self) -> None:
        self.discover()
        self.approve_normal_mapping()
        archive_file = self.root / ".playlist-archives" / "spotify__Spotify_Test.txt"
        result = self.command(
            "download",
            "--file",
            str(self.mapping_file),
            "--target-directory",
            str(self.root),
            "--playlist-name",
            "Spotify Test",
            "--archive-file",
            str(archive_file),
            "--summary",
            str(self.summary_file),
            "--run-dir",
            str(self.run_directory),
            "--yt-dlp",
            str(FEATURE_DIRECTORY / "tests/fake_yt_dlp.sh"),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        audio = self.root / "Spotify Test" / "Normal Track.m4a"
        self.assertTrue(audio.is_file())
        tags = content_dedup.MP4(audio).tags or {}
        self.assertEqual(tags.get("©nam"), ["Normal Track"])
        self.assertEqual(tags.get("©ART"), ["Artist One, Feature Artist"])
        self.assertIn("Spotify URL: https://open.spotify.com/track/1111111111111111111111", tags.get("©cmt", [""])[0])
        self.assertEqual(tags.get("purl"), ["https://www.youtube.com/watch?v=dQw4w9XcQ1A"])
        archive_text = archive_file.read_text(encoding="utf-8")
        self.assertIn("youtube dQw4w9XcQ1A", archive_text)
        self.assertNotIn("spotify 1111111111111111111111", archive_text)

        second = self.command(
            "download",
            "--file",
            str(self.mapping_file),
            "--target-directory",
            str(self.root),
            "--playlist-name",
            "Spotify Test",
            "--archive-file",
            str(archive_file),
            "--summary",
            str(self.summary_file),
            "--run-dir",
            str(self.run_directory),
            "--yt-dlp",
            str(FEATURE_DIRECTORY / "tests/fake_yt_dlp.sh"),
        )
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(
            len([path for path in (self.root / "Spotify Test").glob("*.m4a") if not path.name.startswith("._")]),
            1,
        )
        summary = {row["category"]: int(row["count"]) for row in self.read_rows(self.summary_file)}
        self.assertGreaterEqual(summary["Already present or reused"], 1)

    def test_shell_download_wrapper_runs_metadata_normalizer(self) -> None:
        self.discover()
        self.approve_normal_mapping()
        archive_file = self.root / ".playlist-archives" / "spotify__Spotify_Test.txt"
        result = subprocess.run(
            [
                "bash",
                str(CODE_DIRECTORY / "download_spotify_matches.sh"),
                "--file",
                str(self.mapping_file),
                "--target-directory",
                str(self.root),
                "--playlist-name",
                "Spotify Test",
                "--archive-file",
                str(archive_file),
                "--summary",
                str(self.summary_file),
                "--run-dir",
                str(self.run_directory),
                "--yt-dlp",
                str(FEATURE_DIRECTORY / "tests/fake_yt_dlp.sh"),
            ],
            cwd=str(REPOSITORY_DIRECTORY),
            env={**os.environ, "NORMALIZE_TRACK_METADATA": "1"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.run_directory / "metadata-normalization" / "manifest.jsonl").is_file())
        self.assertTrue((self.root / "Spotify Test" / "Normal Track.m4a").is_file())

    def test_spotify_key_reuses_an_approved_file_in_another_playlist(self) -> None:
        spotify_entry = {
            "id": "1111111111111111111111",
            "url": "https://open.spotify.com/track/1111111111111111111111",
            "candidate_url": "https://www.youtube.com/watch?v=dQw4w9XcQ1A",
            "candidate_service": "youtube",
            "candidate_id": "dQw4w9XcQ1A",
        }
        self.assertIn("spotify:id:1111111111111111111111", content_dedup._entry_keys(spotify_entry, "spotify"))
        self.assertIn("youtube:id:dQw4w9XcQ1A", content_dedup._entry_keys(spotify_entry, "spotify"))
        self.assertEqual(content_dedup.archive_line("spotify", "", "1111111111111111111111"), "")
        self.discover()
        self.approve_normal_mapping()
        archive_file = self.root / ".playlist-archives" / "spotify__Spotify_Test.txt"
        first = self.command(
            "download",
            "--file",
            str(self.mapping_file),
            "--target-directory",
            str(self.root),
            "--playlist-name",
            "Spotify Test",
            "--archive-file",
            str(archive_file),
            "--summary",
            str(self.summary_file),
            "--run-dir",
            str(self.run_directory),
            "--yt-dlp",
            str(FEATURE_DIRECTORY / "tests/fake_yt_dlp.sh"),
        )
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        index_file = self.root / "content-index.jsonl"
        self.assertEqual(content_dedup.main(["build", "--root", str(self.root), "--index", str(index_file)]), 0)
        self.assertIn(
            "spotify:id:1111111111111111111111",
            index_file.read_text(encoding="utf-8"),
        )

        second_mapping = self.root / ".playlist-archives" / "spotify__Spotify_Copy.mappings.tsv"
        rows = self.read_rows(self.mapping_file)
        normal = next(row for row in rows if row["spotify_track_id"] == "1111111111111111111111")
        normal["playlist_name"] = "Spotify Copy"
        normal["result_relative_path"] = ""
        spotify_playlist.atomic_write_tsv(second_mapping, [normal])
        second_summary = self.run_directory / "spotify-copy.summary.tsv"
        spotify_playlist.write_summary(second_summary, spotify_playlist.summary_counts())
        second_archive = self.root / ".playlist-archives" / "spotify__Spotify_Copy.txt"
        result = self.command(
            "download",
            "--file",
            str(second_mapping),
            "--target-directory",
            str(self.root),
            "--playlist-name",
            "Spotify Copy",
            "--archive-file",
            str(second_archive),
            "--summary",
            str(second_summary),
            "--run-dir",
            str(self.run_directory),
            "--content-index",
            str(index_file),
            "--yt-dlp",
            str(FEATURE_DIRECTORY / "tests/fake_yt_dlp.sh"),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((self.root / "Spotify Copy" / "Normal Track.m4a").is_file())
        self.assertEqual(
            len([path for path in (self.root / "Spotify Copy").glob("*.m4a") if not path.name.startswith("._")]),
            1,
        )
        self.assertIn("youtube dQw4w9XcQ1A", second_archive.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
