from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "code"))
sys.path.insert(0, str(ROOT / "app/windows"))

import app_playlist_runner as runner
import desktop_platform as platform
import desktop_sync
import drm_replacements
import normalize_track_metadata as normalizer
import youtube_replacements
import credentials
import host


def playlist(name="Café & Jazz", url="https://music.youtube.com/playlist?list=PLtest"):
    return dict(id="fixture", name=name, url=url, service=platform.detect_service(url), title="Jazz")


class PlatformTests(unittest.TestCase):
    def test_source_titles_produce_safe_default_folder_names(self):
        self.assertEqual(platform.default_folder_name("Late / hours: "), "Late - hours")
        self.assertEqual(platform.default_folder_name("CON"), "Playlist - CON")
        self.assertLessEqual(len(platform.default_folder_name("🎵" * 100).encode()), 180)
    def test_windows_names_reject_devices_separators_and_metadata_paths(self):
        for name in ("CON", "aux.txt", "CON .txt", "LPT9", "COM¹", "..", ".playlist-archives", "a/b", "a\\b", "foo:", "x?", "trailing.", "trailing ", "logs", "a\n"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                platform.validate_name(name)
        self.assertEqual(platform.validate_name("Café & Jazz"), "Café & Jazz")

    def test_service_validation_rejects_single_tracks_and_deceptive_hosts(self):
        for url in ("https://youtube.com.evil.test/playlist?list=x", "http://youtube.com/playlist?list=x",
                    "https://youtube.com/watch?v=x", "https://soundcloud.com/user/track",
                    "https://user:password@youtube.com/playlist?list=x", "file:///C:/music"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                platform.detect_service(url)
        self.assertEqual(platform.detect_service("https://soundcloud.com/user/sets/jazz"), "SoundCloud")

    def test_archive_identity_survives_readd_but_changes_for_folder_and_source(self):
        first = playlist()
        self.assertEqual(platform.archive_name(first), platform.archive_name(dict(first, id="another-id")))
        self.assertNotEqual(platform.archive_name(first), platform.archive_name(dict(first, name="Other")))
        self.assertNotEqual(platform.archive_name(first), platform.archive_name(dict(first, url=first["url"] + "2")))

    def test_new_library_never_inherits_previous_library_skips(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertNotEqual(platform.library_state(root, root / "A"), platform.library_state(root, root / "B"))

    def test_os_lock_blocks_another_writer_and_releases_without_deleting_inode(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "music/.playlist-sync.lock"
            with platform.exclusive_lock(path):
                with self.assertRaises(RuntimeError):
                    with platform.exclusive_lock(path):
                        self.fail("Second writer entered")
            with platform.exclusive_lock(path):
                self.assertTrue(path.exists())

    def test_archive_merge_is_unique_and_preserves_existing_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            first, second = Path(directory) / "first", Path(directory) / "second"
            first.write_text("youtube a\nyoutube a\n", encoding="utf-8")
            second.write_text("youtube a\nsoundcloud 2\n", encoding="utf-8")
            platform.merge_archives(first, second)
            self.assertEqual(set(first.read_text().splitlines()), {"youtube a", "soundcloud 2"})
            self.assertEqual(len(first.read_text().splitlines()), 2)

    @unittest.skipIf(os.name == "nt", "Symlink creation can require Windows developer privileges")
    def test_playlist_symlink_cannot_escape_library(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "library").mkdir()
            (root / "elsewhere").mkdir()
            (root / "library/Jazz").symlink_to(root / "elsewhere", target_is_directory=True)
            with self.assertRaises(ValueError):
                platform.playlist_directory(root / "library", "Jazz")


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.library = self.root / "Music with spaces 音楽"
        self.library.mkdir()
        self.state = self.root / "state"
        self.stop = self.root / "stop"
        self.events = []
        self.normalizations = []
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {"YT_DLP_REAL_BIN": "test-downloader"}).start()
        self.emit = patch.object(runner, "emit", side_effect=lambda event, **details: self.events.append(dict(event=event, **details))).start()
        self.entries = [dict(id="video_one", ie_key="Youtube", title="Artist - Same", url="https://www.youtube.com/watch?v=video_one"),
                        dict(id="video_two", ie_key="Youtube", title="Artist - Same", url="https://www.youtube.com/watch?v=video_two")]
        patch.object(runner, "load_playlist_entries", return_value=(0, self.entries)).start()
        patch.object(runner, "recover_cached_artwork", return_value=0).start()
        patch.object(normalizer, "main", side_effect=lambda args: self.normalizations.append(args) or 0).start()
        patch.object(desktop_sync, "discover_replacements").start()

    def _download(self, binary, args, on_transfer_finished=None):
        archive = Path(runner.value_after(args, "--download-archive"))
        key = args[-1].split("v=")[-1]
        with archive.open("a", encoding="utf-8") as handle:
            handle.write("youtube " + key + "\n")
        return 0, ""

    def test_real_downloader_keeps_long_absolute_output_inside_playlist(self):
        import yt_dlp

        source = playlist(name="Public Fixture")
        library = self.library / ("Long music library " * 5).strip()
        target = platform.playlist_directory(library, source["name"])
        arguments = desktop_sync.download_arguments(source, library, self.state)
        parsed = yt_dlp.parse_options(arguments[:-1])
        with yt_dlp.YoutubeDL(dict(parsed.ydl_opts, quiet=True)) as downloader:
            rendered = Path(downloader.prepare_filename(dict(
                id="aqz-KE-bpKQ", title="Big Buck Bunny", ext="m4a")))
        self.assertEqual(rendered.parent, target)
        self.assertEqual(rendered.name, "Big Buck Bunny [aqz-KE-bpKQ].m4a")

    def test_repeat_sync_skips_completed_ids_without_duplicate_archive_entries(self):
        with patch.object(runner, "download_track", side_effect=self._download) as download, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(desktop_sync.sync([playlist()], self.library, self.state, self.stop), 0)
            self.assertEqual(download.call_count, 2)
            self.events.clear()
            self.assertEqual(desktop_sync.sync([playlist()], self.library, self.state, self.stop), 0)
            self.assertEqual(download.call_count, 2)
        finished = [e for e in self.events if e["event"] == "trackFinished"]
        self.assertEqual([e["status"] for e in finished], ["skipped", "skipped"])
        self.assertEqual(len((self.state / "logs/archive.txt").read_text().splitlines()), 2)
        latest = Path((self.state / "logs/runs/latest_run.txt").read_text())
        self.assertEqual((latest / "errors.tsv").read_text(), "")
        self.assertTrue(any(value.startswith("--source-id=") for value in self.normalizations[0]))

    def test_stop_finishes_current_track_finalizes_metadata_and_resumes_next(self):
        def stop_after_download(binary, args, on_transfer_finished=None):
            result = self._download(binary, args)
            self.stop.touch()
            return result
        with patch.object(runner, "download_track", side_effect=stop_after_download) as download, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(desktop_sync.sync([playlist()], self.library, self.state, self.stop), 130)
            self.assertEqual(download.call_count, 1)
            self.assertEqual(len(self.normalizations), 1)
        self.stop.unlink()
        with patch.object(runner, "download_track", side_effect=self._download) as download, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(desktop_sync.sync([playlist()], self.library, self.state, self.stop), 0)
            self.assertEqual(download.call_count, 1)

    def test_network_failures_never_trigger_replacement_search_queues(self):
        with patch.object(runner, "download_track", return_value=(1, "ERROR: Connection timed out")), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(desktop_sync.sync([playlist()], self.library, self.state, self.stop), 1)
        latest = Path((self.state / "logs/runs/latest_run.txt").read_text())
        self.assertFalse((latest / "youtube_unavailable.txt").exists())
        self.assertFalse((latest / "drm_protected.tsv").exists())
        self.assertEqual(len((latest / "errors.tsv").read_text().splitlines()), 2)

    def test_unavailable_queue_matches_the_existing_discovery_reader_contract(self):
        with patch.object(runner, "download_track", return_value=(1, "ERROR: Video unavailable")), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(desktop_sync.sync([playlist()], self.library, self.state, self.stop), 1)
        latest = Path((self.state / "logs/runs/latest_run.txt").read_text())
        rows = youtube_replacements.read_unavailable_queue(latest / "youtube_unavailable.txt")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].youtube_url, self.entries[0]["url"])

    def test_drm_failure_preserves_source_metadata_and_requires_human_approval(self):
        source = playlist(url="https://soundcloud.com/user/sets/jazz")
        self.entries[:] = [dict(id="12345678", ie_key="Soundcloud", title="Artist - Song", uploader="Artist", duration=100,
                                url="https://soundcloud.com/user/song")]
        with patch.object(runner, "download_track", return_value=(1, "ERROR: This track is DRM protected")), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(desktop_sync.sync([source], self.library, self.state, self.stop), 1)
        latest = Path((self.state / "logs/runs/latest_run.txt").read_text())
        self.assertIn("12345678", (latest / "drm_protected.tsv").read_text())
        self.assertEqual(drm_replacements.automatic_approval("PASS", "https://youtube.com/watch?v=x"), "PENDING")

    def test_output_is_unique_per_source_and_never_uses_a_shell(self):
        args = desktop_sync.download_arguments(playlist(), self.library, self.state)
        self.assertIn("%(title).100s [%(id)s]", runner.value_after(args, "--output"))
        self.assertIn("--windows-filenames", args)
        self.assertIn("--no-overwrites", args)
        self.assertIn("--ignore-config", args)
        self.assertEqual(Path(runner.value_after(args, "--output")).parent, self.library / playlist()["name"])

    def test_source_aware_reuse_materializes_real_audio_without_a_second_download(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("FFmpeg is needed to create the tiny source-aware reuse fixture")
        from mutagen.mp4 import MP4
        source_folder = self.library / "Previous folder"
        source_folder.mkdir()
        source = source_folder / "Song.m4a"
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.1",
                        "-c:a", "aac", str(source)], check=True, capture_output=True)
        audio = MP4(source)
        audio["©nam"] = ["Song"]
        audio["©cmt"] = [self.entries[0]["url"]]
        audio.save()
        self.entries[:] = self.entries[:1]
        with patch.object(runner, "download_track") as download, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(desktop_sync.sync([playlist()], self.library, self.state, self.stop), 0)
        download.assert_not_called()
        destination = self.library / playlist()["name"] / "Song.m4a"
        self.assertEqual(source.read_bytes(), destination.read_bytes())
        self.assertTrue(any(e.get("status") == "skipped" for e in self.events))


class StateAndReviewTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.support = self.root / "profile"
        self.support.mkdir()
        self.bridge = host.Bridge(self.support, self.root, self.root / "worker.exe")
        self.library = self.root / "Music"
        self.library.mkdir()
        self.bridge._model["libraryPath"] = str(self.library)

    def test_stale_active_run_recovers_without_losing_approvals(self):
        self.bridge._model["run"]["active"] = True
        self.bridge._model["replacements"] = [dict(selectedForSync=True, status="failed")]
        self.bridge._save()
        restored = host.Bridge(self.support, self.root, self.root / "worker.exe")
        self.assertEqual(restored._model["run"]["status"], "stopped")
        self.assertTrue(restored._model["replacements"][0]["selectedForSync"])

    def test_library_switch_keeps_approvals_and_run_status_with_their_library(self):
        self.bridge._model["replacements"] = [dict(id="one", selectedForSync=True, status="pending")]
        self.bridge._model["run"]["status"] = "success"
        alternate = self.root / "Other Music"; alternate.mkdir()
        self.bridge._select_library(alternate)
        self.assertEqual(self.bridge._model["replacements"], [])
        self.assertEqual(self.bridge._model["run"]["status"], "ready")
        self.bridge._select_library(self.library)
        self.assertTrue(self.bridge._model["replacements"][0]["selectedForSync"])
        self.assertEqual(self.bridge._model["run"]["status"], "success")

    def test_failed_preference_save_restores_previous_values(self):
        previous = self.bridge._model["preferences"].copy()
        with patch.object(self.bridge, "_save", side_effect=OSError("fixture disk full")):
            self.bridge.dispatch(dict(action="savePreferences", parallelDownloads=4, audioProfile="loudness", targetLoudness=-18))
        self.assertEqual(self.bridge._model["preferences"], previous)

    def test_twenty_four_workers_persist_and_reach_the_worker(self):
        self.bridge.dispatch(dict(action="savePreferences",parallelDownloads=24,audioProfile="balanced",targetLoudness=-16))
        self.assertEqual(self.bridge._environment()["APP_DOWNLOAD_WORKERS"],"24")
        restored=host.Bridge(self.support,self.root,self.root/"worker.exe")
        self.assertEqual(restored._model["preferences"]["parallelDownloads"],24)
        self.bridge.dispatch(dict(action="savePreferences",parallelDownloads=25,audioProfile="balanced",targetLoudness=-16))
        self.assertEqual(self.bridge._model["preferences"]["parallelDownloads"],24)

    def test_auto_mode_persists_and_reaches_the_worker(self):
        self.bridge.dispatch(dict(action="savePreferences",parallelDownloads=24,autoParallelDownloads=True,audioProfile="balanced",targetLoudness=-16))
        self.assertEqual(self.bridge._environment()["APP_AUTO_DOWNLOAD_WORKERS"],"1")
        restored=host.Bridge(self.support,self.root,self.root/"worker.exe")
        self.assertTrue(restored._model["preferences"]["autoParallelDownloads"])
        self.bridge._consume('APP_EVENT\t'+json.dumps(dict(event="queueProgress",playlist="Fixture",completed=1,total=10,
            downloadWorkers=4,maxDownloadWorkers=24, audioProcessingSlots=10,adaptiveDownloads=True)))
        self.assertEqual(self.bridge._model["run"]["downloadWorkers"],4)
        self.assertTrue(self.bridge._model["run"]["adaptiveDownloads"])
        self.assertEqual(self.bridge._model["run"]["audioProcessingSlots"], 10)

    def test_cleanup_and_downloader_preferences_persist_and_reach_the_worker(self):
        self.bridge.dispatch(dict(action="savePreferences",parallelDownloads=2,audioProfile="balanced",targetLoudness=-16,
                                  cleanSongNames=False,downloadRetries=7,concurrentFragments=2,sleepInterval=3,socketTimeout=45,rateLimitKbps=512))
        environment=self.bridge._environment()
        self.assertEqual(environment["NORMALIZE_TRACK_METADATA"],"0")
        self.assertEqual(environment["DOWNLOAD_RETRIES"],"7")
        self.assertEqual(environment["DOWNLOAD_RATE_LIMIT_KBPS"],"512")
        self.bridge.dispatch(dict(action="setPlaylistSort",sort="added"))
        restored=host.Bridge(self.support,self.root,self.root/"worker.exe")
        self.assertFalse(restored._model["preferences"]["cleanSongNames"])
        self.assertEqual(restored._model["playlistSort"],"added")

    def test_unknown_reviews_keep_distinct_ids_and_do_not_recreate_an_empty_manual_proposal(self):
        state=self.root/'review-state';run=state/'logs/runs/fixture';run.mkdir(parents=True)
        (state/'logs/runs/latest_run.txt').write_text(str(run))
        with (run/'drm_replacements.tsv').open('w',newline='') as handle:
            writer=csv.DictWriter(handle,fieldnames=['playlist','soundcloud_id','soundcloud_title','soundcloud_url','youtube_url'],delimiter='\t');writer.writeheader()
            for key in ['111','222']:writer.writerow(dict(playlist='Test',soundcloud_id=key))
        self.bridge._collect_reviews(state)
        self.assertEqual(len(self.bridge._model['replacements']),2)
        self.bridge._model['replacements'][0]['candidateURL']='https://youtube.com/watch?v=abcdefghijk'
        self.bridge._collect_reviews(state)
        self.assertEqual(len(self.bridge._model['replacements']),2)

    def test_manual_link_requires_direct_source_and_clears_prior_approval(self):
        item=dict(id="missing",kind="drm",status="pending",candidateURL="",selectedForSync=True,fields={},headers=[])
        self.bridge._model["replacements"]=[item]
        self.bridge.dispatch(dict(action="saveReplacementLink",id="missing",url="https://youtube.com/playlist?list=x"))
        self.assertEqual(self.bridge._model["replacements"][0]["candidateURL"],"")
        self.bridge.dispatch(dict(action="saveReplacementLink",id="missing",url="https://youtube.com/watch?v=abcdefghijk",title="Known song"))
        saved=self.bridge._model["replacements"][0]
        self.assertEqual(saved["fields"]["soundcloud_title"],"Known song")
        self.assertFalse(saved["selectedForSync"])
        self.assertIn("youtube_url",saved["headers"])

    def test_filtered_select_all_preserves_hidden_approvals_and_unresolved_can_be_dismissed(self):
        self.bridge._model["replacements"]=[dict(id=id,status="pending",candidateURL="https://youtube.com/watch?v=abcdefghijk" if id!="missing" else "",selectedForSync=False) for id in ["shown","hidden","missing"]]
        self.bridge.dispatch(dict(action="setAllReplacementApprovals",approved=True,ids=["shown"]))
        self.assertTrue(self.bridge._model["replacements"][0]["selectedForSync"])
        self.assertFalse(self.bridge._model["replacements"][1]["selectedForSync"])
        self.bridge.dispatch(dict(action="declineReplacement",id="missing"))
        self.assertEqual(self.bridge._model["replacements"][2]["status"],"declined")

    def test_approval_never_starts_download_and_decline_clears_it(self):
        self.bridge._model["replacements"] = [dict(id="candidate", candidateURL="https://youtube.com/watch?v=x", status="pending", selectedForSync=False)]
        with patch.object(self.bridge, "_run") as run:
            self.bridge.dispatch(dict(action="setReplacementApproval", id="candidate", approved=True))
            self.assertTrue(self.bridge._model["replacements"][0]["selectedForSync"])
            run.assert_not_called()
            self.bridge.dispatch(dict(action="declineReplacement", id="candidate"))
            self.assertFalse(self.bridge._model["replacements"][0]["selectedForSync"])

    def test_no_approved_replacements_cannot_start(self):
        with self.assertRaises(ValueError):
            self.bridge._start("syncApprovedReplacements", None)

    def test_exit_zero_without_verified_audio_keeps_replacement_checked_for_retry(self):
        candidate = dict(id="one", kind="youtube", playlist="Jazz", candidateURL="https://youtube.com/watch?v=x",
                         status="pending", selectedForSync=True, headers=["playlist", "approval"], fields=dict(playlist="Jazz", approval="PENDING"))
        self.bridge._model["replacements"] = [candidate]
        state = self.bridge._state_directory()
        state.mkdir(parents=True)
        with patch.object(self.bridge, "_stream", return_value=0):
            self.assertEqual(self.bridge._run_approved([candidate], state, {}), 1)
        self.assertEqual(candidate["status"], "failed")
        self.assertTrue(candidate["selectedForSync"])
        self.assertEqual(self.bridge._model["run"]["downloaded"], 0)
        self.assertEqual(self.bridge._model["run"]["playlistStatuses"]["Jazz"], "needs attention")
        self.bridge._refresh_metrics()
        self.assertEqual(self.bridge._model["run"]["failed"], 1)
        self.assertIn("Jazz", self.bridge._model["run"]["issues"][0])

    def test_replacement_completion_requires_playable_matching_source_audio(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("FFmpeg is needed for the replacement verification fixture")
        from mutagen.mp4 import MP4
        directory = self.library / "Jazz"
        directory.mkdir()
        audio_path = directory / "Song.m4a"
        subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.1",
                        "-c:a", "aac", str(audio_path)], check=True, capture_output=True)
        candidate = dict(playlist="Jazz", candidateURL="https://www.youtube.com/watch?v=fixture")
        self.assertFalse(self.bridge._has_replacement_audio(candidate))
        audio = MP4(audio_path)
        audio["©cmt"] = [candidate["candidateURL"]]
        audio.save()
        self.assertTrue(self.bridge._has_replacement_audio(candidate))
        self.assertFalse(self.bridge._has_replacement_audio(dict(candidate, candidateURL="https://www.youtube.com/watch?v=other")))

    def test_unrelated_damaged_audio_does_not_verify_a_replacement_or_abort_review(self):
        directory = self.library / "Jazz"
        directory.mkdir()
        (directory / "Damaged.m4a").write_bytes(b"not an audio file")
        self.assertFalse(self.bridge._has_replacement_audio(dict(playlist="Jazz", candidateURL="https://youtube.com/watch?v=x")))

    def test_only_selected_replacement_is_written_approved_and_failures_stay_selected(self):
        candidate = dict(id="one", kind="youtube", playlist="Jazz", candidateURL="https://youtube.com/watch?v=x",
                         status="pending", selectedForSync=True,
                         headers=["playlist", "approval", "replacement_url"],
                         fields=dict(playlist="Jazz", approval="PENDING", replacement_url="https://youtube.com/watch?v=x"))
        self.bridge._model["replacements"] = [candidate, dict(candidate, id="two", selectedForSync=False)]
        state = self.bridge._state_directory()
        state.mkdir(parents=True)
        calls = []
        def stream(arguments, environment, log):
            calls.append(arguments)
            text = (state / "approved.tsv").read_text()
            self.assertIn("APPROVED", text)
            self.assertEqual(len(text.splitlines()), 2)
            return 1
        with patch.object(self.bridge, "_stream", side_effect=stream):
            self.assertEqual(self.bridge._run_approved([candidate], state, {}), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.bridge._model["replacements"][0]["status"], "failed")
        self.assertTrue(self.bridge._model["replacements"][0]["selectedForSync"])
        self.assertEqual(self.bridge._model["replacements"][1]["status"], "pending")

    def test_rename_moves_music_and_preserves_source_archive(self):
        original = playlist()
        self.bridge._model["playlists"] = [original]
        source = self.library / original["name"]
        source.mkdir()
        (source / "track.m4a").write_bytes(b"keep")
        archives = self.bridge._state_directory() / ".playlist-archives"
        archives.mkdir(parents=True)
        (archives / platform.archive_name(original)).write_text("youtube fixture\n")
        response = subprocess.CompletedProcess([], 0, json.dumps(dict(title="Source title", entries=[])), "")
        with patch.object(credentials, "environment", side_effect=lambda path, environment: contextlib.nullcontext(environment)), patch.object(subprocess, "run", return_value=response):
            self.bridge._save_playlist(dict(id=original["id"], name="Renamed", url=original["url"], requestID="request"))
        self.assertFalse(source.exists())
        self.assertEqual((self.library / "Renamed/track.m4a").read_bytes(), b"keep")
        updated = self.bridge._model["playlists"][0]
        self.assertEqual((archives / platform.archive_name(updated)).read_text(), "youtube fixture\n")
        self.assertEqual(updated["title"], "Source title")

    def test_default_folder_uses_the_source_title(self):
        response = subprocess.CompletedProcess([], 0, json.dumps(dict(title="Late / hours", entries=[])), "")
        with patch.object(credentials, "environment", side_effect=lambda path, environment: contextlib.nullcontext(environment)), patch.object(subprocess, "run", return_value=response):
            self.bridge._save_playlist(dict(id="", name="", url=playlist()["url"], requestID="default"))
        self.assertEqual(self.bridge._model["playlists"][0]["name"], "Late - hours")

    def test_cancelled_metadata_cannot_save_after_cancel_or_block_ui_state(self):
        import threading
        started, release = threading.Event(), threading.Event()
        def metadata(*args, **kwargs):
            started.set()
            release.wait(3)
            return subprocess.CompletedProcess([], 0, json.dumps(dict(title="Late hours", entries=[])), "")
        with patch.object(credentials, "environment", side_effect=lambda path, environment: contextlib.nullcontext(environment)), patch.object(subprocess, "run", side_effect=metadata):
            thread = threading.Thread(target=self.bridge.dispatch, args=(dict(action="savePlaylist", id="", name="Pending", url=playlist()["url"], requestID="pending"),))
            thread.start()
            try:
                self.assertTrue(started.wait(2))
                self.bridge.dispatch(dict(action="cancelPlaylistSave", requestID="pending"))
                self.bridge.dispatch(dict(action="getState"))
                self.assertIsNone(self.bridge._playlist_request_id)
            finally:
                release.set(); thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.bridge._model["playlists"], [])

    def test_remove_keeps_audio_and_archive(self):
        self.bridge._model["playlists"] = [playlist()]
        folder = self.library / playlist()["name"]
        folder.mkdir()
        (folder / "song.m4a").write_bytes(b"keep")
        archive = self.bridge._state_directory() / ".playlist-archives" / platform.archive_name(playlist())
        archive.parent.mkdir(parents=True)
        archive.write_text("youtube video_one\n")
        class Window:
            def create_confirmation_dialog(self, *args): return True
            def evaluate_js(self, value): return None
        self.bridge._window = Window()
        self.bridge.dispatch(dict(action="removePlaylist", id="fixture"))
        self.assertEqual(self.bridge._model["playlists"], [])
        self.assertEqual((folder / "song.m4a").read_bytes(), b"keep")
        self.assertTrue(archive.exists())

    def test_failed_settings_save_rolls_back_playlist_folder_rename(self):
        original = playlist()
        self.bridge._model["playlists"] = [original]
        source = self.library / original["name"]
        source.mkdir()
        (source / "track.m4a").write_bytes(b"keep")
        response = subprocess.CompletedProcess([], 0, json.dumps(dict(title="Jazz", entries=[])), "")
        with patch.object(credentials, "environment", side_effect=lambda path, environment: contextlib.nullcontext(environment)), patch.object(subprocess, "run", return_value=response), patch.object(self.bridge, "_save", side_effect=OSError("fixture disk full")):
            with self.assertRaises(OSError):
                self.bridge._save_playlist(dict(id=original["id"], name="Renamed", url=original["url"], requestID="request"))
        self.assertEqual((source / "track.m4a").read_bytes(), b"keep")
        self.assertFalse((self.library / "Renamed").exists())
        self.assertEqual(self.bridge._model["playlists"][0]["name"], original["name"])

    def test_progress_counts_failure_without_claiming_download(self):
        self.bridge._consume('APP_EVENT\t' + json.dumps(dict(event="trackFinished", playlist="Jazz", title="Song", status="failed", index=1, total=2, message="DRM")))
        self.assertEqual(self.bridge._model["run"]["failed"], 1)
        self.assertEqual(self.bridge._model["run"]["downloaded"], 0)
        self.assertEqual(self.bridge._model["run"]["progress"], 50)

    def test_finished_run_never_leaves_a_playlist_syncing(self):
        source = playlist(name="Jazz")
        def stream(*args):
            self.bridge._consume('APP_EVENT\t' + json.dumps(dict(event="playlistStart", playlist="Jazz", total=1)))
            return 1
        with patch.object(credentials, "environment", side_effect=lambda path, env: contextlib.nullcontext(env)), patch.object(self.bridge, "_stream", side_effect=stream):
            self.bridge._run([source], None, self.bridge._state_directory())
        self.assertFalse(self.bridge._model["run"]["active"])
        self.assertNotEqual(self.bridge._model["run"]["playlistStatuses"]["Jazz"], "syncing")

    def test_reload_repairs_inactive_playlist_statuses(self):
        self.bridge._model["run"].update(active=False, status="success", playlistStatuses={"Jazz": "syncing", "Bass": "waiting"})
        self.bridge._save()
        restored = host.Bridge(self.support, self.root, self.root / "worker.exe")
        self.assertEqual(restored._model["run"]["playlistStatuses"], {"Jazz": "complete", "Bass": "not started"})

    def test_retries_replace_failures_and_keep_playlist_context(self):
        event = dict(event="trackFinished", playlist="Jazz", trackKey="youtube x", title="Song", status="failed", index=1, total=1, message="HTTP 403 https://example.com/?token=PRIVATE")
        self.bridge._consume('APP_EVENT\t' + json.dumps(event))
        self.assertIn("Jazz · Song", self.bridge._model["run"]["issues"][0])
        self.assertNotIn("PRIVATE", self.bridge._model["run"]["issues"][0])
        event["status"] = "downloaded"
        self.bridge._consume('APP_EVENT\t' + json.dumps(event))
        self.assertEqual(self.bridge._model["run"]["issues"], [])
        self.assertEqual(self.bridge._model["run"]["failed"], 0)
        self.assertEqual(self.bridge._model["run"]["downloaded"], 1)

    def test_main_window_account_status_contains_only_verification_summary(self):
        response = dict(status="signedIn", message="Confirmed", checkedAt="2026-10-16T12:00:00Z",
                        accountName="Fixture listener", plan="Go+", planVerified=True, cookie="DO_NOT_EXPOSE")
        self.bridge._model["accountStatus"]["soundcloud"] = dict(source="cookies")
        with patch.object(self.bridge, "_capture", return_value=subprocess.CompletedProcess([], 0, json.dumps(response), "")):
            self.bridge._test_account("soundcloud")
        with patch.object(self.bridge, "_call") as call:
            self.bridge._publish()
        payload = call.call_args.args[1]
        self.assertEqual(payload["accounts"]["soundcloud"]["verification"]["plan"], "Go+")
        self.assertNotIn("DO_NOT_EXPOSE", json.dumps(payload))

    def test_temporary_cookies_are_deleted_and_public_mode_clears_inherited_paths(self):
        with patch.object(credentials, "load", return_value={"youtube": "# Netscape HTTP Cookie File\n"}):
            with credentials.environment(self.support / "accounts.bin", {"SOUNDCLOUD_COOKIE_FILE": "inherited"}) as environment:
                path = Path(environment["YOUTUBE_COOKIE_FILE"])
                self.assertTrue(path.exists())
                self.assertNotIn("SOUNDCLOUD_COOKIE_FILE", environment)
                self.assertEqual(environment["YOUTUBE_COOKIE_BROWSER"], "")
            self.assertFalse(path.exists())

    def test_cookie_import_drops_other_services_and_preserves_httponly_domains(self):
        text = ("# Netscape HTTP Cookie File\n"
                ".soundcloud.com\tTRUE\t/\tTRUE\t0\toauth_token\tsc-fixture\n"
                ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tyt-fixture\n"
                "#HttpOnly_.google.com\tTRUE\t/\tTRUE\t0\tSID\tgoogle-fixture\n"
                ".evil-youtube.com\tTRUE\t/\tTRUE\t0\tSID\tforeign-fixture\n")
        filtered = credentials.filter_cookies(text, "youtube")
        self.assertIn("#HttpOnly_.google.com", filtered)
        self.assertNotIn("sc-fixture", filtered)
        self.assertNotIn("foreign-fixture", filtered)
        with self.assertRaises(ValueError):
            credentials.filter_cookies("# Netscape HTTP Cookie File\n", "soundcloud")

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI must be verified on Windows")
    def test_real_dpapi_round_trip_and_tamper_rejection(self):
        plaintext = b"secret-cookie-fixture"
        encrypted = credentials.protect(plaintext)
        self.assertNotIn(plaintext, encrypted)
        self.assertEqual(credentials.protect(encrypted, decrypt=True), plaintext)
        with self.assertRaises(OSError):
            credentials.protect(encrypted[:10], decrypt=True)


class FilenameTests(unittest.TestCase):
    def test_reviewed_download_renderers_preserve_long_absolute_parent(self):
        import yt_dlp

        target = ROOT / ("Long music library " * 5).strip() / "Public Fixture"
        archive = ROOT / "fixture-archive.txt"
        with patch.dict(os.environ, {"OUTPUT_TEMPLATE": "%(title)s.%(ext)s", "YT_DLP_JS_RUNTIMES": "quickjs:fixture"}):
            with patch.object(youtube_replacements, "os", SimpleNamespace(name="nt", environ=os.environ)):
                youtube = youtube_replacements.replacement_download_args(
                    "yt-dlp", target, archive, "https://youtube.com/watch?v=x", "youtube")
            with patch.object(drm_replacements, "os", SimpleNamespace(name="nt", environ=os.environ)):
                drm = drm_replacements.download_args(
                    "yt-dlp", target, archive, "https://youtube.com/watch?v=x", "fixture", None, "")
        for arguments in (youtube, drm):
            with self.subTest(command=arguments):
                options = ["--output", runner.value_after(arguments, "--output"), "--windows-filenames"]
                if "--trim-filenames" in arguments:
                    options.extend(("--trim-filenames", runner.value_after(arguments, "--trim-filenames")))
                parsed = yt_dlp.parse_options(options)
                with yt_dlp.YoutubeDL(dict(parsed.ydl_opts, quiet=True)) as downloader:
                    rendered = Path(downloader.prepare_filename(dict(id="fixture", title="Song", ext="m4a")))
                self.assertEqual(rendered.parent, target)

    def test_windows_reviewed_candidates_use_unique_staging_names(self):
        with patch.object(youtube_replacements, "os", SimpleNamespace(name="nt", environ=os.environ)), patch.dict(os.environ, {"OUTPUT_TEMPLATE": "%(title)s.%(ext)s"}):
            arguments = youtube_replacements.replacement_download_args("yt-dlp", Path("Music"), Path("archive"), "https://youtube.com/watch?v=x", "youtube")
        self.assertIn("[%(id)s]", runner.value_after(arguments, "--output"))

    def test_review_normalizer_receives_metadata_ids_for_title_only_finalization(self):
        result = drm_replacements.ToolResult(0, "", "")
        with patch.object(drm_replacements, "run_tool", return_value=result) as run:
            self.assertTrue(drm_replacements.normalize_downloads(Path("Music"), Path("report"), Path("log"), source_ids=["-fixture"]))
        self.assertIn("--source-id=-fixture", run.call_args.args[0])

    def test_windows_normalization_escapes_device_names_without_changing_title_tags(self):
        source = Path("Artist - CON.m4a")
        with patch.object(normalizer, "read_mp4_tags", return_value=("Artist - CON", "Artist")), patch.object(normalizer, "os", SimpleNamespace(name="nt")):
            plans = normalizer.load_plans(Path("."), [source])
        self.assertEqual(plans[0].target.name, "_CON.m4a")
        self.assertEqual(plans[0].title, "CON")

    def test_packaged_runtime_can_require_bundled_solver_without_fetching_code(self):
        with patch.dict(os.environ, {"APP_NO_REMOTE_COMPONENTS": "1"}):
            self.assertEqual(drm_replacements.remote_components(), "")

    def test_known_ids_are_removed_without_stripping_title_annotations(self):
        artist, title, split = normalizer.parse_name(Path("Artist - Song [Live] [video_one].m4a"), "", source_ids=["video_one"])
        self.assertEqual((artist, title, split), ("Artist", "Song [Live]", True))
        self.assertEqual(normalizer.parse_name(Path("Song [Live].m4a"), "", source_ids=["video_one"])[1], "Song [Live]")

    def test_colliding_source_ids_allocate_two_title_only_names(self):
        paths = [Path("Song [one].m4a"), Path("Song [two].m4a")]
        plans = [normalizer.TrackPlan(source=path, target=Path("Song.m4a"), title="Song", artist="", split_from_filename=False) for path in paths]
        normalizer.allocate_targets(plans, paths)
        self.assertEqual({str(p.target) for p in plans}, {"Song.m4a", "Song (2).m4a"})


if __name__ == "__main__":
    unittest.main()
