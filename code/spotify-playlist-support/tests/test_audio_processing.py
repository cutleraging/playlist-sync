"""Measure real encoded output rather than asserting a filter string."""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from mutagen.mp4 import MP4
import audio_processing as audio
from audio_metadata import read_mp4_metadata, write_audio_metadata


def metadata(path):
    return read_mp4_metadata(path, "ffmpeg")[0]


class AudioProcessingTests(unittest.TestCase):
    def setUp(self):
        self.ffmpeg = os.environ.get("TEST_FFMPEG_LOCATION", "ffmpeg")
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)

    def fixture(self, name, volume):
        import subprocess
        path = (self.root / name).with_suffix(".flac")
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "anoisesrc=color=pink:seed=17:duration=8:sample_rate=44100",
                        "-af", f"volume={volume}", "-ac", "2", "-c:a", "flac", "-sample_fmt", "s32", "-bits_per_raw_sample", "24", str(path)], check=True)
        write_audio_metadata(path, {"©nam": ["Fixture song"], "©cmt": ["https://www.youtube.com/watch?v=fixture"]})
        return path

    def test_club_levels_and_bass_mono_measurement(self):
        import subprocess

        def tone(name, frequency, level, polarity):
            path = self.root / name
            subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                            f"sine=f={frequency}:d=5", "-af",
                            f"volume={level},pan=stereo|c0=c0|c1={polarity}*c0",
                            "-c:a", "pcm_f32le", str(path)], check=True)
            return path

        quiet = tone("quiet.wav", 60, 0.8, 1)
        source = audio.analyze_audio(quiet, self.ffmpeg)
        self.assertGreater(source["bass_energy_percent"], 75)
        self.assertAlmostEqual(source["bass_mono_change_db"], 0, delta=0.01)
        self.assertIsNotNone(source["short_term_start_seconds"])
        self.assertTrue(any(value is not None for value in source["short_term_timeline_lufs"]))
        opposite = tone("opposite.wav", 60, 0.8, -1)
        self.assertTrue(audio.analyze_audio(opposite, self.ffmpeg)["bass_mono_cancelled"])

        # A tone with sufficient headroom can reach the target with clean headroom.
        match = audio.process_audio(tone("match.wav", 1000, 0.8, 1), ffmpeg=self.ffmpeg)
        self.assertEqual(match["output_status"], "matched")
        self.assertAlmostEqual(match["output"]["integrated_lufs"], -10, delta=0.8)
        self.assertGreater(match["processing_gain_db"], 0)
        self.assertAlmostEqual(match["input"]["plr_db"], match["output"]["plr_db"], delta=0.5)

        # A custom ceiling takes precedence even when the input was already loud.
        limited = audio.process_audio(tone("limited.wav", 60, 7, 1), target_lufs=-6,
                                      peak_ceiling=-4.5, ffmpeg=self.ffmpeg)
        self.assertEqual(limited["output_status"], "headroom_limited")
        self.assertEqual(limited["processing_peak_ceiling_dbtp"], -4.5)
        self.assertLessEqual(limited["output"]["true_peak_dbtp"], -4.5)
        self.assertLess(limited["processing_gain_db"], 0)

    def test_actual_aac_overshoot_retries_before_publication(self):
        import subprocess

        path = self.root / "aac-overshoot.wav"
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "anoisesrc=color=white:seed=8:d=3", "-af", "volume=0.3",
                        "-ac", "2", "-c:a", "pcm_f32le", str(path)], check=True)
        result = audio.process_audio(path, target_lufs=-6, ffmpeg=self.ffmpeg)
        self.assertGreater(result["encoding_attempts"], 1)
        self.assertLessEqual(result["output"]["true_peak_dbtp"], -2)
        self.assertEqual(result["output_status"], "headroom_limited")

    def test_quiet_and_loud_sources_match_the_target_after_encoding(self):
        for name, volume in [("quiet.m4a", 0.02), ("loud.m4a", 0.5)]:
            path = self.fixture(name, volume)
            result = audio.process_audio(path, profile="balanced", target_lufs=-16, ffmpeg=self.ffmpeg)
            self.assertEqual(result["status"], "processed")
            output = Path(result["output_path"])
            measured = audio.analyze_audio(output, ffmpeg=self.ffmpeg)
            self.assertAlmostEqual(measured["integrated_lufs"], -16, delta=0.8)
            self.assertLessEqual(measured["true_peak_dbtp"], -1.8)
            self.assertEqual(measured["sample_rate"], 44100)
            self.assertAlmostEqual(measured["duration"], 8, delta=0.1)
            self.assertFalse(path.exists())
            self.assertFalse((self.root / ".playlist-sync-originals").exists())
            self.assertEqual(metadata(output)["\xa9nam"], ["Fixture song"])
            self.assertEqual(metadata(output)["\xa9cmt"], ["https://www.youtube.com/watch?v=fixture"])
            self.assertTrue(all(abs(value) <= 2 for value in result["eq_db"].values()))

    def test_reprocessing_is_idempotent_and_settings_apply_to_new_tracks(self):
        source = self.fixture("song.m4a", 0.1)
        result = audio.process_audio(source, ffmpeg=self.ffmpeg)
        path = Path(result["output_path"])
        processed = path.read_bytes()
        again = audio.process_audio(path, ffmpeg=self.ffmpeg)
        self.assertEqual(again["status"], "already_processed")
        self.assertEqual(path.read_bytes(), processed)
        with self.assertRaisesRegex(ValueError, "future downloads"):
            audio.process_audio(path, profile="balanced", target_lufs=-18, ffmpeg=self.ffmpeg)

    def test_silence_and_corrupt_audio_do_not_replace_the_download(self):
        import subprocess
        path = self.root / "silence.m4a"
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                        "-t", "4", "-c:a", "aac", str(path)], check=True)
        result = audio.process_audio(path, ffmpeg=self.ffmpeg)
        self.assertEqual(result["status"], "silent")
        self.assertFalse((self.root / ".playlist-sync-originals").exists())
        self.assertEqual(result["output"]["codec"], "aac")
        invalid = self.root / "invalid.m4a"
        invalid.write_bytes(b"not an audio stream")
        with self.assertRaises(audio.AudioProcessingError):
            audio.process_audio(invalid, ffmpeg=self.ffmpeg)
        self.assertEqual(invalid.read_bytes(), b"not an audio stream")

    def test_failed_tool_and_invalid_preferences_leave_source_untouched(self):
        path = self.fixture("source.m4a", 0.1)
        digest = hashlib.sha256(path.read_bytes()).digest()
        with self.assertRaises(audio.AudioProcessingError):
            audio.process_audio(path, ffmpeg="/usr/bin/false")
        for options in [dict(profile="invalid"), dict(target_lufs=float("nan")), dict(target_lufs=-50)]:
            with self.assertRaises(ValueError):
                audio.process_audio(path, ffmpeg=self.ffmpeg, **options)
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), digest)

    def test_backups_and_failed_processing_are_excluded_from_reuse_and_renaming(self):
        import content_dedup
        import normalize_track_metadata
        path = self.fixture("source.m4a", 0.1)
        path = Path(audio.process_audio(path, ffmpeg=self.ffmpeg)["output_path"])
        self.assertEqual(list(content_dedup.iter_audio_files(self.root)), [path.resolve()])
        self.assertEqual(normalize_track_metadata.discover_tracks(self.root), [path])
        failed = self.fixture("pending.m4a", 0.1)
        with self.assertRaises(audio.AudioProcessingError):
            audio.process_audio(failed, ffmpeg="/usr/bin/false")
        self.assertNotIn(failed, list(content_dedup.iter_audio_files(self.root)))
        self.assertNotIn(failed, normalize_track_metadata.discover_tracks(self.root))

    def test_excess_bass_gets_a_bounded_measurable_correction(self):
        import subprocess
        path = self.root / "bass.m4a"
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "anoisesrc=color=pink:seed=17:duration=8:sample_rate=44100",
                        "-af", "bass=g=15:f=160,volume=0.03", "-ac", "2", "-c:a", "aac", str(path)], check=True)
        result = audio.process_audio(path, profile="balanced", ffmpeg=self.ffmpeg)
        self.assertLess(result["eq_db"]["bass"], 0)
        self.assertGreaterEqual(result["eq_db"]["bass"], -2)
        before, after = result["input"]["bands_db"], result["output"]["bands_db"]
        self.assertLess(after["bass"] - after["mid"], before["bass"] - before["mid"] - 0.5)

    def test_final_metadata_keeps_stable_soundcloud_identity_after_renaming(self):
        import content_dedup
        path = self.fixture("native-source.m4a", 0.1)
        result = audio.process_audio(path, ffmpeg=self.ffmpeg, download_metadata={
            "id": "921300793", "extractor_key": "Soundcloud", "title": "Dooby Scoo", "artist": "The Widdler",
            "webpage_url": "https://soundcloud.com/thewiddfam/the-widdler-dooby-scoo"})
        renamed = path.with_name("Dooby Scoo.m4a"); Path(result["output_path"]).rename(renamed)
        self.assertIn("soundcloud:id:921300793", content_dedup._tag_data(renamed)[2])
        self.assertEqual(metadata(renamed)["©ART"], ["The Widdler"])
        self.assertFalse((self.root / ".playlist-sync-originals").exists())

    def test_source_bitrate_is_distinct_from_the_rendered_file(self):
        path = self.fixture("low-source.m4a", 0.1)
        result = audio.process_audio(path, ffmpeg=self.ffmpeg, source_stream={"acodec": "opus", "abr": 64, "asr": 48000})
        self.assertEqual(result["source_stream"]["abr"], 64)
        self.assertGreater(result["output"]["bitrate"], 128000)
        self.assertTrue(any("Selected source reports 64 kbps" in item for item in result["warnings"]))

    def test_native_opus_is_finished_directly_with_metadata_and_artwork(self):
        import base64
        import subprocess
        from unittest.mock import patch
        from mutagen.oggopus import OggOpus
        from mutagen.flac import Picture
        native = self.root / "Artist - Native song [source].opus"
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "anoisesrc=color=pink:seed=17:duration=8:sample_rate=48000",
                        "-af", "volume=0.1", "-ac", "2", "-c:a", "opus", "-strict", "experimental", str(native)], check=True)
        cover = self.root / "cover.png"
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=blue:size=32x32", "-frames:v", "1", str(cover)], check=True)
        tags = OggOpus(native); tags["title"] = ["Native song"]; tags["artist"] = ["Artist"]
        tags["comment"] = ["https://www.youtube.com/watch?v=source"]
        picture = Picture(); picture.mime = "image/png"; picture.type = 3; picture.data = cover.read_bytes()
        tags["metadata_block_picture"] = [base64.b64encode(picture.write()).decode()]; tags.save()
        with patch.object(audio, "_run", wraps=audio._run) as commands:
            result = audio.process_audio(native, ffmpeg=self.ffmpeg)
        output = Path(result["output_path"])
        self.assertEqual(output.suffix, ".m4a")
        self.assertEqual(result["input"]["codec"], "opus")
        self.assertEqual(result["output"]["codec"], "aac")
        renders = [call for call in commands.call_args_list if "-c:a" in call.args[0]]
        self.assertTrue(renders)
        self.assertTrue(all(call.args[0][call.args[0].index("-i") + 1] == str(native) for call in renders))
        self.assertFalse((self.root / ".playlist-sync-originals").exists())
        self.assertFalse(native.exists(), "only the finished track remains")
        finished = metadata(output)
        self.assertEqual(finished["\xa9ART"], ["Artist"])
        self.assertEqual(finished["\xa9cmt"], ["https://www.youtube.com/watch?v=source"])
        self.assertEqual(bytes(finished["covr"][0]), cover.read_bytes())


    def test_original_profile_never_silently_leaves_a_processed_file(self):
        path = self.fixture("finished.m4a", 0.1)
        path = Path(audio.process_audio(path, ffmpeg=self.ffmpeg)["output_path"])
        processed = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "future downloads"):
            audio.process_audio(path, profile="original", ffmpeg=self.ffmpeg)
        self.assertEqual(path.read_bytes(), processed)

    def test_real_yt_dlp_retains_native_audio_until_verified_finishing(self):
        import contextlib
        import functools
        import http.server
        import io
        import subprocess
        import threading
        from unittest.mock import patch
        import app_playlist_runner as runner
        served = self.root / "served"; served.mkdir()
        native = served / "native.opus"
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "anoisesrc=color=pink:seed=17:duration=8:sample_rate=48000",
                        "-af", "volume=0.1", "-ac", "2", "-c:a", "opus", "-strict", "experimental", str(native)], check=True)
        class Handler(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def handle(self):
                try:
                    super().handle()
                except (BrokenPipeError, ConnectionResetError):
                    pass  # yt-dlp closes a format probe before the full GET.
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(served)))
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        downloader = self.root / "yt-dlp"
        downloader.write_text('#!/usr/bin/env python3\nimport yt_dlp\nyt_dlp.main()\n'); downloader.chmod(0o755)
        # The real SoundCloud original contains an ID3 APIC image inside WAV.
        # yt-dlp's normal metadata remux maps it as video, which WAV rejects.
        from mutagen.wave import WAVE
        from mutagen.id3 import APIC, TIT2
        import base64
        wave = served / "original.wav"
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "anoisesrc=color=pink:seed=17:duration=8:sample_rate=44100",
                        "-af", "volume=0.1", "-ac", "2", "-c:a", "pcm_s24le", str(wave)], check=True)
        tags = WAVE(wave); tags.add_tags()
        tags.tags.add(TIT2(encoding=3, text="Original song"))
        tags.tags.add(APIC(encoding=3, mime="image/png", type=3, data=base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aX1sAAAAASUVORK5CYII=")))
        tags.save()
        surround = served / "surround.m4a"
        subprocess.run([self.ffmpeg, "-v", "error", "-f", "lavfi", "-i",
                        "anoisesrc=color=pink:seed=17:duration=8:sample_rate=48000",
                        "-af", "volume=0.1", "-ac", "6", "-channel_layout", "5.1(side)",
                        "-c:a", "eac3", "-b:a", "384k", "-f", "mp4", str(surround)], check=True)
        for source in (wave, native, surround):
            output = self.root / source.stem; output.mkdir()
            url = f"http://127.0.0.1:{server.server_port}/{source.name}"
            arguments = ["--ignore-config", "--no-warnings", "--no-playlist", "--format", "bestaudio/best",
                         "--extract-audio", "--audio-format", "m4a", "--add-metadata", "--embed-thumbnail",
                         "--ffmpeg-location", self.ffmpeg, "--output", str(output / "%(title)s [%(id)s].%(ext)s"), url]
            with patch.dict(os.environ, {"APP_AUDIO_PROFILE": "balanced", "APP_TARGET_LUFS": "-16", "FFMPEG_LOCATION": self.ffmpeg}), contextlib.redirect_stdout(io.StringIO()):
                code, message = runner.download_track(str(downloader), arguments)
            self.assertEqual(code, 0, message)
            files = list(output.glob("*.m4a"))
            self.assertEqual(len(files), 1)
            finished = metadata(files[0])
            marker = __import__('json').loads(bytes(finished[audio.MARKER][0]).decode())
            self.assertEqual(marker["input"]["codec"], "opus" if source == native else "eac3" if source == surround else "pcm_s24le")
            self.assertEqual(marker["output"]["codec"], "aac")
            self.assertFalse((output / ".playlist-sync-originals").exists())
            if source.suffix != ".m4a":
                self.assertFalse(list(output.glob("*" + source.suffix)))
            self.assertIn(url, finished.get("©cmt", []), "source identity survives final metadata")
            if source == wave:
                self.assertTrue(finished.get("covr"), "the native embedded artwork survives finishing")
            if source == surround:
                self.assertEqual(marker["output"]["channels"], 2)
                self.assertEqual(marker["input"]["channels"], 6)

    def test_processing_metadata_is_portable_and_does_not_expose_library_paths(self):
        import json
        folder = self.root / "Playlist"; folder.mkdir()
        source = self.fixture("private.m4a", 0.1)
        path = folder / source.name; source.rename(path)
        path = Path(audio.process_audio(path, ffmpeg=self.ffmpeg)["output_path"])
        embedded = bytes(metadata(path)[audio.MARKER][0])
        self.assertNotIn(str(self.root).encode(), embedded)
        self.assertNotIn("original_path", json.loads(embedded))
        moved = self.root / "Renamed playlist"; folder.rename(moved)
        path = moved / path.name
        again = audio.process_audio(path, ffmpeg=self.ffmpeg)
        self.assertEqual(again["output_path"], str(path.absolute()))
        self.assertNotIn("original_path", again)

    def test_changed_audio_cannot_reuse_old_quality_measurements(self):
        path = self.fixture("changed.m4a", 0.1)
        path = Path(audio.process_audio(path, ffmpeg=self.ffmpeg)["output_path"])
        changed = bytearray(path.read_bytes())
        position = changed.index(b"mdat") + 24
        changed[position] ^= 1
        path.write_bytes(changed)
        with self.assertRaisesRegex(audio.AudioProcessingError, "audio changed"):
            audio.process_audio(path, ffmpeg=self.ffmpeg)

    def test_finishing_failure_never_commits_archive_and_retry_finishes_cached_audio(self):
        import contextlib
        import io
        from unittest.mock import patch
        import app_playlist_runner as runner
        import content_dedup
        source = self.fixture("download.m4a", 0.1)
        downloader = self.root / "downloader"
        downloader.write_text('''#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
with open(args[args.index('--download-archive') + 1], 'a') as archive:
    archive.write('youtube fixture\\n')
print('APP_FINAL_OUTPUT\\t' + json.dumps(OUTPUT_PATH))
'''.replace("OUTPUT_PATH", repr(str(source))))
        downloader.chmod(0o755)
        archive = self.root / "archive.txt"
        arguments = ["--download-archive", str(archive), "--output", str(source)]
        entries = [dict(id="fixture", title="Fixture", ie_key="Youtube", webpage_url="https://www.youtube.com/watch?v=fixture")]
        options = {"APP_AUDIO_PROFILE": "balanced", "FFMPEG_LOCATION": "/usr/bin/false"}
        with patch.dict(os.environ, options), contextlib.redirect_stdout(io.StringIO()):
            first, _ = runner.run_entries(str(downloader), arguments, archive, entries, "Test", None, 1)
        self.assertEqual(first["failed"], 1)
        self.assertEqual(runner.archive_keys(archive), set())
        self.assertNotIn(source, list(content_dedup.iter_audio_files(self.root)))
        options["FFMPEG_LOCATION"] = self.ffmpeg
        with patch.dict(os.environ, options), contextlib.redirect_stdout(io.StringIO()):
            second, _ = runner.run_entries(str(downloader), arguments, archive, entries, "Test", None, 1)
        self.assertEqual(second, dict(downloaded=1, skipped=0, failed=0))
        self.assertEqual(runner.archive_keys(archive), {("youtube", "fixture")})
        self.assertIn(source.with_suffix(".m4a").resolve(), list(content_dedup.iter_audio_files(self.root)))

    def test_missing_finished_path_is_a_failure_but_real_archive_skip_is_allowed(self):
        from unittest.mock import patch
        from download_artwork import DownloadArtwork
        arguments = ["--output", str(self.root / "%(title)s.%(ext)s"), "https://example.com/song"]
        with patch.dict(os.environ, {"APP_AUDIO_PROFILE": "balanced"}):
            with self.assertRaisesRegex(audio.AudioProcessingError, "path could not be verified"):
                with DownloadArtwork(arguments) as download:
                    download.finish(0)
            with DownloadArtwork(arguments) as download:
                download.consume("[download] song has already been recorded in the archive")
                download.finish(0)

    def test_low_disk_space_preserves_the_source_and_never_publishes_audio(self):
        from unittest.mock import patch
        import shutil
        path=self.fixture("low-space.m4a",0.1)
        original=path.read_bytes()
        with patch.object(audio.shutil,"disk_usage",return_value=shutil._ntuple_diskusage(100,99,1)):
            with self.assertRaisesRegex(audio.AudioProcessingError,"free disk space"):
                audio.process_audio(path,ffmpeg=self.ffmpeg)
        self.assertEqual(path.read_bytes(),original)
        self.assertNotIn(audio.MARKER,metadata(path))

    def test_codec_peak_overshoot_retries_from_source_until_verified(self):
        """Replay measured AAC peaks from the real Both Of Us regression.

        The full-song reproduction is kept in the QA report. This faster test
        exercises the actual encoder/publication boundary with those meter
        readings, including a safe result beyond the former retry budget.
        """
        from unittest.mock import patch
        path=self.fixture("codec-headroom.m4a",0.1)
        analyze=audio.analyze_audio;run=audio._run
        peaks=iter([-1.40,-1.37,-1.78,-2.25])
        encode_inputs=[]
        retry_filters=[]
        def meter(source,*args,**kwargs):
            measured=analyze(source,*args,**kwargs)
            if Path(source).name=='finished.m4a':
                measured['true_peak_dbtp']=next(peaks)
            return measured
        def encode(arguments,*args,**kwargs):
            if '-c:a' in arguments:
                encode_inputs.append(arguments[arguments.index('-i')+1])
                retry_filters.append(arguments[arguments.index('-af')+1])
            return run(arguments,*args,**kwargs)
        with patch.object(audio,'analyze_audio',side_effect=meter),patch.object(audio,'_run',side_effect=encode):
            result=audio.process_audio(path,profile='balanced',target_lufs=-16,ffmpeg=self.ffmpeg)
        self.assertLessEqual(result['output']['true_peak_dbtp'],-1.8)
        self.assertLessEqual(result['output']['integrated_lufs'],-15.2)
        self.assertEqual(set(encode_inputs),{str(path)},'retries must not process earlier render attempts')
        self.assertTrue(all('alimiter' not in graph and 'loudnorm' not in graph for graph in retry_filters),
                        'retries use constant gain without limiting')
        self.assertEqual(len(set(retry_filters)),4,'failed peaks must change the encoder headroom')
        self.assertFalse((self.root / '.playlist-sync-originals').exists())
        self.assertIn(audio.MARKER,metadata(Path(result["output_path"])))

    def test_peak_control_rechecks_loudness_instead_of_accepting_a_quiet_render(self):
        """Replay the real Lost In Space peak/loudness sequence at publication."""
        from unittest.mock import patch
        path = self.fixture("joint-targets.m4a", 0.1)
        analyze = audio.analyze_audio
        readings = iter([(-16.98, 0.45), (-17.62, -0.80), (-18.29, -2.64), (-16.20, -2.30)])
        def meter(source, *args, **kwargs):
            measured = analyze(source, *args, **kwargs)
            if Path(source).name == "finished.m4a":
                measured["integrated_lufs"], measured["true_peak_dbtp"] = next(readings)
            return measured
        with patch.object(audio, "analyze_audio", side_effect=meter):
            result = audio.process_audio(path, target_lufs=-16, ffmpeg=self.ffmpeg)
        self.assertEqual(result["output_status"], "headroom_limited")
        self.assertLessEqual(result["output"]["true_peak_dbtp"], -2)
        self.assertEqual(result["encoding_attempts"], 3)
        self.assertFalse((self.root / ".playlist-sync-originals").exists())
