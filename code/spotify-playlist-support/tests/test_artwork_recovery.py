import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from mutagen.mp4 import MP4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from unittest.mock import patch
from types import SimpleNamespace
import app_playlist_runner as runner
from app_playlist_runner import recover_cached_artwork
from download_artwork import DownloadArtwork, ARTWORK_CACHE, OUTPUT_MARKER
import json


class ArtworkRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.ffmpeg = os.environ.get("TEST_FFMPEG_LOCATION") or shutil.which("ffmpeg")
        if not self.ffmpeg:
            self.skipTest("FFmpeg is required for the artwork integration test")
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.audio = self.root / "Saved track.m4a"
        subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                        "-i", "sine=frequency=440:duration=0.2", "-c:a", "aac", str(self.audio)], check=True)
        # A PNG sidecar exercises the same recovery/embedding path without
        # depending on a WebP encoder, which the app only needs to decode.
        subprocess.run([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                        "-i", "color=blue:size=32x32", "-frames:v", "1", str(self.audio.with_suffix(".png"))], check=True)
        audio = MP4(self.audio)
        audio["\xa9nam"] = ["Saved track"]
        audio["\xa9cmt"] = ["https://www.youtube.com/watch?v=saved-track"]
        audio.save()
        self.arguments = ["--output", str(self.root / "%(title)s.%(ext)s"), "--embed-thumbnail"]
        self.previous_ffmpeg = os.environ.get("FFMPEG_LOCATION")
        os.environ["FFMPEG_LOCATION"] = self.ffmpeg
        self.addCleanup(self.restore_environment)

    def restore_environment(self):
        if self.previous_ffmpeg is None:
            os.environ.pop("FFMPEG_LOCATION", None)
        else:
            os.environ["FFMPEG_LOCATION"] = self.previous_ffmpeg

    def audio_stream(self):
        return subprocess.check_output([self.ffmpeg, "-hide_banner", "-loglevel", "error", "-i", str(self.audio),
                                        "-map", "0:a:0", "-c:a", "copy", "-f", "adts", "-"])

    def test_recovery_preserves_audio_source_tags_and_existing_covers(self):
        original_audio = self.audio_stream()
        self.assertEqual(recover_cached_artwork(self.arguments), 1)
        repaired = MP4(self.audio)
        self.assertTrue(repaired.get("covr"))
        self.assertEqual(repaired["\xa9nam"], ["Saved track"])
        self.assertEqual(repaired["\xa9cmt"], ["https://www.youtube.com/watch?v=saved-track"])
        self.assertEqual(self.audio_stream(), original_audio)
        self.assertEqual(recover_cached_artwork(self.arguments), 0)
        self.assertEqual(MP4(self.audio)["covr"], repaired["covr"])
        self.assertFalse(list(self.root.glob(".artwork-recovery-*")))

    def test_failed_conversion_preserves_the_original_file(self):
        original = self.audio.read_bytes()
        os.environ["FFMPEG_LOCATION"] = "/usr/bin/false"
        with self.assertRaisesRegex(RuntimeError, "Could not recover artwork"):
            recover_cached_artwork(self.arguments)
        self.assertEqual(self.audio.read_bytes(), original)
        self.assertFalse(list(self.root.glob(".artwork-recovery-*")))

    def test_no_sidecar_does_not_modify_audio(self):
        self.audio.with_suffix(".png").unlink()
        original = self.audio.read_bytes()
        self.assertEqual(recover_cached_artwork(self.arguments), 0)
        self.assertEqual(self.audio.read_bytes(), original)

    def test_appledouble_files_are_not_audio(self):
        (self.root / "._Saved track.m4a").write_bytes(b"Finder metadata")
        (self.root / "._Saved track.png").write_bytes(b"Finder metadata")
        self.assertEqual(recover_cached_artwork(self.arguments), 1)
        self.assertTrue(MP4(self.audio).get("covr"))

    def test_partial_audio_is_preserved_before_retrying_its_cached_source(self):
        self.audio.write_bytes(b"incomplete M4A")
        cached_source = self.audio.with_suffix(".webm")
        cached_source.write_bytes(b"cached download")
        self.assertEqual(recover_cached_artwork(self.arguments), 0)
        self.assertFalse(self.audio.exists())
        self.assertEqual((self.root / ".incomplete-downloads" / self.audio.name).read_bytes(), b"incomplete M4A")
        self.assertEqual(cached_source.read_bytes(), b"cached download")

    def test_unreadable_audio_without_a_cached_source_is_left_intact(self):
        self.audio.write_bytes(b"incomplete M4A")
        self.assertEqual(recover_cached_artwork(self.arguments), 0)
        self.assertEqual(self.audio.read_bytes(), b"incomplete M4A")

    def test_failed_track_removes_its_new_orphan_thumbnail(self):
        orphan = self.root / "Failed track.webp"
        unrelated = self.root / "My artwork.webp"
        unrelated.write_bytes(b"existing artwork")
        def failed_download(command, **kwargs):
            thumbnail_template = next((value[len("thumbnail:"):] for value in command if value.startswith("thumbnail:")), None)
            generated = Path(thumbnail_template).parent / "failed.webp" if thumbnail_template else orphan
            generated.write_bytes(b"generated thumbnail")
            return SimpleNamespace(stdout=["ERROR: Requested format is not available\n"], wait=lambda: 1)
        track = runner.track_info(dict(id="failed", ie_key="Youtube", title="Failed track",
                                       url="https://www.youtube.com/watch?v=failed"), 1)
        with patch.object(runner.subprocess, "Popen", side_effect=failed_download), patch.object(runner, "emit"):
            self.assertEqual(runner.process_track("fixture", self.arguments, None, set(), set(), "Jazz", track, 1, 1), "failed")
        self.assertFalse(orphan.exists(), "failed downloads must remove newly generated orphan thumbnails")
        self.assertEqual(unrelated.read_bytes(), b"existing artwork")

    def test_failed_embedding_retains_recoverable_artwork_only_in_its_cache(self):
        png = self.audio.with_suffix(".png")
        with DownloadArtwork(self.arguments) as artwork:
            staging = Path(artwork.temporary.name)
            (staging / "saved.png").write_bytes(png.read_bytes())
            png.unlink()
            artwork.consume(OUTPUT_MARKER + json.dumps(str(self.audio)))
            artwork.finish(1)
        self.assertFalse(staging.exists())
        cache = self.root / ARTWORK_CACHE / (self.audio.name + ".png")
        self.assertTrue(cache.is_file())
        self.assertFalse(png.exists())
        self.assertEqual(recover_cached_artwork(self.arguments), 1)
        self.assertTrue(MP4(self.audio).get("covr"))
        self.assertFalse(cache.exists())

    def test_early_failure_cleans_intermediate_thumbnail_beside_audio(self):
        new_image = self.root / "Failed.webp"
        existing_image = self.root / "Failed.jpg"
        existing_image.write_bytes(b"user cover")
        with DownloadArtwork(self.arguments) as artwork:
            new_image.write_bytes(b"intermediate thumbnail")
            artwork.consume(OUTPUT_MARKER + json.dumps(str(self.root / "Failed.webm")))
            artwork.finish(1)
        self.assertFalse(new_image.exists())
        self.assertEqual(existing_image.read_bytes(), b"user cover")

    def test_normalization_keeps_retry_artwork_paired_with_audio(self):
        import normalize_track_metadata
        image_bytes = self.audio.with_suffix(".png").read_bytes()
        self.audio.with_suffix(".png").unlink()
        original = self.root / "Artist - Final title.m4a"
        self.audio.rename(original)
        cache = self.root / ARTWORK_CACHE
        cache.mkdir()
        cached_image = cache / (original.name + ".png")
        cached_image.write_bytes(image_bytes)
        self.assertEqual(normalize_track_metadata.main(["--root",str(self.root),"--apply","--quiet","--report-dir",str(self.root/"report")]), 0)
        self.assertFalse(cached_image.exists())
        self.audio = self.root / "Final title.m4a"
        self.assertTrue((cache / (self.audio.name + ".png")).is_file())
        self.assertEqual(recover_cached_artwork(self.arguments), 1)
        self.assertTrue(MP4(self.audio).get("covr"))

    def test_thumbnail_without_audio_is_discarded(self):
        with DownloadArtwork(self.arguments) as artwork:
            staging = Path(artwork.temporary.name)
            (staging / "failed.webp").write_bytes(b"thumbnail")
            artwork.consume(OUTPUT_MARKER + json.dumps(str(self.root / "Failed.webm")))
            artwork.finish(1)
        self.assertFalse(staging.exists())
        self.assertFalse((self.root / ARTWORK_CACHE).exists())

    def test_error_event_redacts_signed_links_and_credentials(self):
        message = 'HTTP 403 https://media.example/track?token=PRIVATE Cookie: SESSION_PRIVATE'
        safe = runner.safe_error_message(message)
        self.assertIn('HTTP 403', safe)
        self.assertNotIn('PRIVATE', safe)

    @unittest.skipUnless(os.environ.get("TEST_YTDLP_BIN"), "Set TEST_YTDLP_BIN to exercise the packaged downloader")
    def test_real_downloader_cleans_thumbnail_when_media_download_fails(self):
        info = self.root / "fixture.json"
        info.write_text(json.dumps(dict(id="failed", title="Failed", ext="m4a", extractor="generic",
            extractor_key="Generic", url=(self.root / "missing.m4a").as_uri(),
            webpage_url=(self.root / "missing.m4a").as_uri(), thumbnail=self.audio.with_suffix(".png").as_uri())))
        code, _ = runner.download_track(os.environ["TEST_YTDLP_BIN"], [*self.arguments, "--ignore-config",
            "--enable-file-urls", "--load-info-json", str(info), "--extract-audio", "--audio-format", "m4a",
            "--ffmpeg-location", self.ffmpeg])
        self.assertNotEqual(code, 0)
        self.assertFalse((self.root / "Failed.png").exists())
        self.assertTrue(self.audio.with_suffix(".png").is_file())


if __name__ == "__main__":
    unittest.main()
