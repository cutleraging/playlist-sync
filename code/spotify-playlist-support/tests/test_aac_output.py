"""Verify AAC export and library behaviors across compatible formats."""
from array import array
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from random import Random
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from mutagen.mp4 import MP4
import audio_processing as audio
import content_dedup
import normalize_track_metadata as names
import playlist_library
import spotify_catalog
import drm_replacements
from audio_metadata import read_mp4_metadata, write_audio_metadata


class AACOutputTests(unittest.TestCase):
    def setUp(self):
        self.ffmpeg = os.environ.get("TEST_FFMPEG_LOCATION", "ffmpeg")
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def source(self, name="Artist - Song [fixture].m4a"):
        path = self.root / name
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "anoisesrc=color=pink:seed=17:duration=2:sample_rate=48000",
                        "-af", "volume=0.1", "-ac", "2", "-c:a", "aac", str(path)],
                       check=True, capture_output=True)
        write_audio_metadata(path, {"©nam": [path.stem], "©ART": ["Artist"],
                                   "©cmt": ["https://www.youtube.com/watch?v=fixture"], "tmpo": [127]})
        return path

    def finish(self, path):
        return audio.process_audio(path, profile="loudness", ffmpeg=self.ffmpeg)

    def test_processed_audio_is_deck_compatible_and_keeps_no_backup(self):
        source = self.source()
        result = self.finish(source)
        output = Path(result["output_path"])
        self.assertEqual(output, source)
        measured = audio.analyze_audio(output, self.ffmpeg)
        self.assertEqual((measured["codec"], measured["codec_profile"], measured["sample_rate"], measured["channels"]),
                         ("aac", "LC", 48000, 2))
        self.assertEqual(result["target_lufs"], -10)
        self.assertEqual(result["output_status"], "headroom_limited")
        self.assertLess(measured["integrated_lufs"], -10.8)
        self.assertLessEqual(measured["true_peak_dbtp"], -2)
        self.assertEqual(result["encoding_target_bitrate"], 256_000)
        self.assertFalse((self.root / ".playlist-sync-originals").exists())
        self.assertFalse(result["encoding_lossless"])
        self.assertEqual(MP4(output)["tmpo"], [127])

    def test_check_only_copies_compatible_aac_packets(self):
        encoded = self.root / "native.m4a"
        rng = Random(17)
        stereo = array("f", (rng.uniform(-0.35, 0.35) for _ in range(8 * 44100 * 2)))
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "f32le", "-ar", "44100", "-ac", "2",
                        "-i", "pipe:0", "-c:a", "aac", "-b:a", "256k", str(encoded)],
                       input=stereo.tobytes(), check=True)
        frames = audio.encoded_audio_fingerprint(encoded)
        result = audio.process_audio(encoded, profile="original", ffmpeg=self.ffmpeg)
        self.assertTrue(result["audio_stream_copied"], result["input"])
        self.assertEqual(result["output_audio_sha256"], frames)
        self.assertEqual(result["output_status"], "check_only")
        self.assertFalse((self.root / ".playlist-sync-originals").exists())

    def test_source_selector_prefers_aac_and_falls_back_when_unavailable(self):
        try:
            from yt_dlp import YoutubeDL
        except ImportError:
            self.skipTest("Requires the desktop yt-dlp runtime")
        from download_artwork import DownloadArtwork

        track = {"id": "fixture", "title": "Fixture", "extractor": "youtube"}
        audio_format = {"ext": "m4a", "vcodec": "none", "url": "https://example.invalid/audio"}
        aac = {**audio_format, "format_id": "141", "acodec": "mp4a.40.2", "abr": 257.6}
        standard_aac = {**aac, "format_id": "140", "abr": 129}
        opus = {**audio_format, "format_id": "774", "ext": "webm", "acodec": "opus", "abr": 285}
        arguments = ["--format", "bestaudio/best", "--audio-format", "m4a",
                     "--output", str(self.root / "%(title)s.%(ext)s"), "https://example.invalid/playlist"]
        with patch.dict(os.environ, {"APP_AUDIO_PROFILE": "loudness"}), DownloadArtwork(arguments) as download:
            selector = download.arguments[download.arguments.index("--format") + 1]
        for available, expected in (([opus, aac, standard_aac], "141"), ([opus, standard_aac], "774")):
            with self.subTest(expected=expected), YoutubeDL({"format": selector, "quiet": True, "simulate": True}) as ydl:
                info = ydl.process_ie_result({**track, "formats": [dict(item) for item in available]}, download=False)
                self.assertEqual(info["format_id"], expected)

    def test_aac_identity_survives_spotify_tags_and_title_cleanup(self):
        result = self.finish(self.source())
        path = Path(result["output_path"])
        frames = audio.encoded_audio_fingerprint(path)
        extra = MP4(path)
        extra["----:com.apple.iTunes:CUSTOM_TAG"] = [b"keep me"]
        extra.save()
        spotify_catalog.apply_metadata(self.root, [{"id": "fixture", "title": "Song", "artist": "Artist",
            "spotify_track_id": "1234567890abcdef", "spotify_url": "https://open.spotify.com/track/1234567890abcdef",
            "webpage_url": "https://www.youtube.com/watch?v=fixture", "matched_isrcs": ["USABC1234567"]}])
        self.assertEqual(names.main(["--root", str(self.root), "--apply", "--quiet"]), 0)
        path = self.root / "Song.m4a"
        self.assertTrue(path.is_file())
        self.assertEqual(audio.encoded_audio_fingerprint(path), frames)
        tags = MP4(path)
        self.assertEqual(tags["----:com.apple.iTunes:CUSTOM_TAG"], [b"keep me"])
        self.assertEqual(tags["----:com.apple.iTunes:MATCH_ISRC"], [b"USABC1234567"])
        keys = content_dedup._tag_data(path)[2]
        self.assertIn("youtube:id:fixture", keys)
        self.assertIn("spotify:id:1234567890abcdef", keys)
        self.assertEqual(self.finish(path)["status"], "already_processed")

    def test_aac_artwork_and_warnings_are_available_to_inventory(self):
        result = self.finish(self.source())
        path = Path(result["output_path"])
        import base64
        from mutagen.mp4 import MP4Cover
        cover = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII=")
        tags, _ = read_mp4_metadata(path, self.ffmpeg)
        marker = json.loads(tags[audio.MARKER][0])
        marker["warnings"] = ["Source warning retained"]
        write_audio_metadata(path, {"covr": [MP4Cover(cover, imageformat=MP4Cover.FORMAT_PNG)],
                                   audio.MARKER: [json.dumps(marker).encode()]})
        self.assertEqual(bytes(MP4(path)["covr"][0]), cover)
        records = playlist_library.local_records(self.root, {})
        self.assertEqual(records[path.name]["audioWarning"], "; ".join(result["warnings"]))
        self.assertIn("youtube:id:fixture", records[path.name]["keys"])

    def test_destination_collision_and_encoded_audio_changes_are_safe(self):
        source = self.source()
        native = source.with_suffix(".wav")
        subprocess.run([self.ffmpeg, "-v", "error", "-i", str(source), str(native)], check=True)
        occupied = source
        occupied.write_bytes(b"unrelated existing file")
        result = self.finish(native)
        path = Path(result["output_path"])
        self.assertNotEqual(path, occupied)
        self.assertEqual(occupied.read_bytes(), b"unrelated existing file")
        damaged = bytearray(path.read_bytes())
        damaged[damaged.index(b"mdat") + 24] ^= 1
        path.write_bytes(damaged)
        with self.assertRaisesRegex(audio.AudioProcessingError, "audio changed"):
            self.finish(path)

    def test_low_disk_budget_preserves_aac_input(self):
        source = self.source()
        before = source.read_bytes()
        import shutil
        with patch.object(audio.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(10**9, 0, int(15.5 * 1024**2))):
            with self.assertRaisesRegex(audio.AudioProcessingError, "free disk space"):
                self.finish(source)
        self.assertEqual(source.read_bytes(), before)

    def test_replacement_finalization_keeps_aac_extension_and_source_identity(self):
        result = self.finish(self.source())
        output = drm_replacements.finalize_replacement_file(self.root,
            "https://www.youtube.com/watch?v=fixture", "fixture", "Replacement", "New artist")
        self.assertEqual(output.name, "Replacement.m4a")
        self.assertEqual(MP4(output)["©ART"], ["New artist"])
        self.assertIn("youtube:id:fixture", content_dedup._tag_data(output)[2])
        self.assertEqual(audio.encoded_audio_fingerprint(output), result["encoded_sha256"])
