"""Exercise real worker scheduling, isolated archives, and graceful stopping."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import app_playlist_runner as runner


class ParallelDownloadTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.downloader = self.root / "downloader"
        self.downloader.write_text('''#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
identifier = args[-1].rsplit('=', 1)[-1]
archive = Path(args[args.index('--download-archive') + 1])
root = archive.parent
log = Path(ROOT_PATH) / (identifier + '.json')
# Wall time is shared across processes, including older macOS Python builds
# whose monotonic clock has a separate origin for each process.
log.write_text(json.dumps({'start': time.time(), 'archive': str(archive), 'arguments': args}))
if '--cookies' in args:
    Path(args[args.index('--cookies') + 1]).write_text('updated worker session')
barrier = Path(ROOT_PATH, 'barrier-width')
if barrier.exists():
    deadline = time.monotonic() + 10
    while len(list(Path(ROOT_PATH).glob('*.json'))) < int(barrier.read_text()):
        if time.monotonic() > deadline: sys.exit(2)
        time.sleep(0.01)
if identifier == 'stop': Path(ROOT_PATH, 'stop.flag').touch()
if identifier == 'raise-priority':
    Path(os.environ['APP_PRIORITY_FILE']).write_text(json.dumps({'Fixture': ['priority']}))
time.sleep(0.18)
if identifier == 'limited':
    print('ERROR: HTTP Error 429: Too Many Requests'); sys.exit(1)
if identifier == 'retried':
    print('WARNING: HTTP Error 429: Too Many Requests. Retrying ...')
with archive.open('a') as handle: handle.write('youtube ' + identifier + '\\n')
data = json.loads(log.read_text()); data['end'] = time.time(); log.write_text(json.dumps(data))
if identifier == 'failed': sys.exit(1)
print('[download] 100.0% of 1MiB')
'''.replace('ROOT_PATH', repr(str(self.root))))
        self.downloader.chmod(0o755)
        self.archive = self.root / "archive.txt"
        self.archive.write_text("youtube existing\n")

    def run_tracks(self, identifiers, workers, arguments=(), **options):
        entries = [{"id": key, "title": "Same title", "ie_key": "Youtube",
                    "webpage_url": "https://www.youtube.com/watch?v=" + key} for key in identifiers]
        return runner.run_entries(str(self.downloader), [*arguments, "--download-archive", str(self.archive),
                    "--output", str(self.root / "%(title)s.%(ext)s")], self.archive,
                    entries, "Fixture", self.root / "stop.flag", workers, **options)

    def test_workers_overlap_without_sharing_archive_or_output_identity(self):
        counts, stopped = self.run_tracks(["one", "two", "three", "existing", "one"], 2)
        self.assertEqual(counts, {"downloaded": 3, "skipped": 2, "failed": 0})
        self.assertFalse(stopped)
        records = [json.loads((self.root / (key + ".json")).read_text()) for key in ["one", "two", "three"]]
        self.assertLess(max(records[0]["start"], records[1]["start"]), min(records[0]["end"], records[1]["end"]))
        self.assertEqual(len({row["archive"] for row in records}), 3)
        for row in records:
            self.assertIn("%(id)s", row["arguments"][row["arguments"].index("--output") + 1])
        self.assertEqual(runner.archive_keys(self.archive), {("youtube", key) for key in ["existing", "one", "two", "three"]})

    def test_stop_drains_active_workers_and_leaves_queued_tracks_for_resume(self):
        counts, stopped = self.run_tracks(["stop", "active", "later", "last"], 2)
        self.assertTrue(stopped)
        self.assertEqual(counts["downloaded"], 2)
        self.assertFalse((self.root / "later.json").exists())
        self.assertFalse((self.root / "last.json").exists())
        (self.root / "stop.flag").unlink()
        counts, stopped = self.run_tracks(["stop", "active", "later", "last"], 2)
        self.assertFalse(stopped)
        self.assertEqual(counts, {"downloaded": 2, "skipped": 2, "failed": 0})

    def test_priority_change_reorders_the_next_pending_song(self):
        priorities = self.root / "priority-order.json"
        with patch.dict(os.environ, {"APP_PRIORITY_FILE": str(priorities)}):
            counts, stopped = self.run_tracks(["raise-priority", "normal", "priority"], 1)

        def started(identifier):
            return json.loads((self.root / f"{identifier}.json").read_text())["start"]

        self.assertFalse(stopped)
        self.assertEqual(counts["downloaded"], 3)
        self.assertLess(started("raise-priority"), started("priority"))
        self.assertLess(started("priority"), started("normal"))

    def test_invalid_parallelism_fails_before_launching_downloads(self):
        for workers in [0, -1, 25, True]:
            with self.assertRaises(ValueError):
                self.run_tracks(["one"], workers)
        self.assertFalse((self.root / "one.json").exists())

    def test_twenty_four_workers_overlap_with_bounded_admission_and_intact_archives(self):
        (self.root / "barrier-width").write_text("24")
        identifiers = [f"track{number}" for number in range(48)]
        counts, stopped = self.run_tracks(identifiers + ["existing", "track0"], 24)
        self.assertEqual(counts, {"downloaded": 48, "skipped": 2, "failed": 0})
        self.assertFalse(stopped)
        records = [json.loads((self.root / (key + ".json")).read_text()) for key in identifiers]
        changes = sorted([(row["start"], 1) for row in records] + [(row["end"], -1) for row in records])
        active = peak = 0
        for _, change in changes:
            active += change
            peak = max(peak, active)
        self.assertEqual(peak, 24)
        self.assertEqual(len({row["archive"] for row in records}), 48)
        self.assertTrue(all("%(id)s" in row["arguments"][row["arguments"].index("--output") + 1] for row in records))
        self.assertEqual(runner.archive_keys(self.archive), {("youtube", key) for key in ["existing", *identifiers]})

    def test_environment_accepts_new_limit_and_rejects_values_above_it(self):
        with patch.dict(os.environ, {"APP_DOWNLOAD_WORKERS": "12"}):
            self.assertEqual(runner.download_workers(), 12)
        for value in ["25", "0", "abc"]:
            with patch.dict(os.environ, {"APP_DOWNLOAD_WORKERS": value}):
                with self.assertRaises(ValueError):
                    runner.download_workers()

    def test_a_transfer_can_start_before_earlier_audio_finishes(self):
        third_started = threading.Event()

        def transfer(_binary, artwork):
            key = artwork.arguments[-1].rsplit("=", 1)[-1]
            path = Path(runner.value_after(artwork.arguments, "--download-archive"))
            path.write_text(f"youtube {key}\n")
            if key == "third":
                self.assertEqual(runner.archive_keys(self.archive), {("youtube", "existing")})
                third_started.set()
            return 0, ""

        def finish(artwork, *exception):
            if artwork.arguments[-1].rsplit("=", 1)[-1] != "third":
                self.assertTrue(third_started.wait(3), "finishing held a download slot")

        with (patch.dict(os.environ, {"APP_AUDIO_PROFILE": "balanced"}),
              patch("audio_processing.AUDIO_PROCESSING_SLOTS", 2),
              patch.object(runner, "_download_track", transfer),
              patch.object(runner.DownloadArtwork, "__exit__", finish)):
            counts, stopped = self.run_tracks(["first", "second", "third"], 2)

        self.assertFalse(stopped)
        self.assertEqual(counts["downloaded"], 3)
        self.assertEqual(runner.archive_keys(self.archive), {
            ("youtube", key) for key in ("existing", "first", "second", "third")
        })

    def test_stop_at_twelve_workers_drains_only_active_tracks_and_resumes(self):
        (self.root / "barrier-width").write_text("12")
        identifiers = ["stop", *[f"track{number}" for number in range(23)]]
        counts, stopped = self.run_tracks(identifiers, 12)
        self.assertTrue(stopped)
        self.assertEqual(counts, {"downloaded": 12, "skipped": 0, "failed": 0})
        self.assertEqual(len(list(self.root.glob("*.json"))), 12)
        (self.root / "stop.flag").unlink()
        counts, stopped = self.run_tracks(identifiers, 12)
        self.assertFalse(stopped)
        self.assertEqual(counts, {"downloaded": 12, "skipped": 12, "failed": 0})

    def test_failed_worker_does_not_publish_its_archive(self):
        counts, stopped = self.run_tracks(["failed", "one"], 12)
        self.assertEqual(counts, {"downloaded": 1, "skipped": 0, "failed": 1})
        self.assertFalse(stopped)
        self.assertEqual(runner.archive_keys(self.archive), {("youtube", "existing"), ("youtube", "one")})

    def test_parallel_workers_cannot_overwrite_the_shared_cookie_file(self):
        cookies = self.root / "session.txt"
        cookies.write_text("fixture original session")
        counts, _ = self.run_tracks(["one", "two", "three"], 12, ["--cookies", str(cookies)])
        self.assertEqual(counts["downloaded"], 3)
        self.assertEqual(cookies.read_text(), "fixture original session")
        paths = []
        for key in ["one", "two", "three"]:
            args = json.loads((self.root / (key + ".json")).read_text())["arguments"]
            paths.append(Path(args[args.index("--cookies") + 1]))
        self.assertEqual(len(set(paths)), 3)
        self.assertTrue(all(path != cookies and not path.exists() for path in paths))

    def test_missing_cookie_snapshot_fails_without_launching_a_worker(self):
        counts, _ = self.run_tracks(["one"], 12, ["--cookies", str(self.root / "missing.txt")])
        self.assertEqual(counts, {"downloaded": 0, "skipped": 0, "failed": 1})
        self.assertFalse((self.root / "one.json").exists())
        self.assertEqual(runner.archive_keys(self.archive), {("youtube", "existing")})

    def test_auto_admission_grows_and_drains_without_cancelling_tracks(self):
        class ScriptedController:
            def __init__(self, maximum):
                self.limit = 3
                self.completed = 0

            def observe(self, *args, **kwargs):
                self.completed += 1
                if self.completed == 3:
                    self.limit = 6
                elif self.completed == 6:
                    self.limit = 1

        with patch.object(runner, "AdaptiveDownloadConcurrency", ScriptedController), patch.object(runner, "emit") as events:
            counts, stopped = self.run_tracks([f"track{i}" for i in range(18)], 12, adaptive=True)
        self.assertEqual(counts, {"downloaded": 18, "skipped": 0, "failed": 0})
        self.assertFalse(stopped)
        records = [json.loads((self.root / f"track{i}.json").read_text()) for i in range(18)]
        changes = sorted([(r["start"], 1) for r in records] + [(r["end"], -1) for r in records])
        active = peak = 0
        for _, change in changes:
            active += change
            peak = max(peak, active)
        self.assertEqual(peak, 6)
        limits = [call.kwargs["downloadWorkers"] for call in events.call_args_list if call.args[0] == "queueProgress"]
        self.assertEqual(limits[0], 3)
        self.assertIn(6, limits)
        self.assertEqual(limits[-1], 1)
        self.assertEqual(len(runner.archive_keys(self.archive)), 19)

    def test_auto_backs_off_after_a_reported_rate_limit(self):
        with patch.object(runner, "emit") as events:
            counts, _ = self.run_tracks(["limited", *[f"track{i}" for i in range(8)]], 12, adaptive=True)
        self.assertEqual(counts, {"downloaded": 8, "skipped": 0, "failed": 1})
        limits = [call.kwargs["downloadWorkers"] for call in events.call_args_list if call.args[0] == "queueProgress"]
        self.assertEqual(limits[0], 3)
        self.assertIn(1, limits)
        self.assertNotIn(("youtube", "limited"), runner.archive_keys(self.archive))

    def test_auto_backs_off_when_a_rate_limited_retry_succeeds(self):
        with patch.object(runner, "emit") as events:
            counts, _ = self.run_tracks(["retried", "other"], 24, adaptive=True)
        self.assertEqual(counts["downloaded"], 2)
        limits = [call.kwargs["downloadWorkers"] for call in events.call_args_list
                  if call.args[0] == "queueProgress"]
        self.assertIn(1, limits)
        self.assertIn(("youtube", "retried"), runner.archive_keys(self.archive))

    def test_auto_stop_leaves_unstarted_songs_for_resume(self):
        counts, stopped = self.run_tracks(["stop", *[f"track{i}" for i in range(12)]], 12, adaptive=True)
        self.assertTrue(stopped)
        self.assertEqual(counts["downloaded"], 3)
        self.assertEqual(len(list(self.root.glob("*.json"))), 3)

    def test_invalid_auto_environment_fails_before_launch(self):
        with patch.dict(os.environ, {"APP_AUTO_DOWNLOAD_WORKERS": "yes"}):
            with self.assertRaises(ValueError):
                self.run_tracks(["one"], 12)
        self.assertFalse((self.root / "one.json").exists())
