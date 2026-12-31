"""Song-name cleanup must remove upload clutter without losing versions."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import normalize_track_metadata as names
from mutagen.mp4 import MP4


class SongNameTests(unittest.TestCase):
    def test_common_upload_labels_are_removed_but_musical_details_survive(self):
        examples = [
            ("Artist - Song [Official Audio]", "Artist", "Song"),
            ("Artist – Song (Official Music Video) [4K]", "Artist", "Song"),
            ("Artist — Song (Extended Mix) [Official Video]", "Artist", "Song (Extended Mix)"),
            ("Artist - Song (Live at Wembley 1986) [1080p]", "Artist", "Song (Live at Wembley 1986)"),
            ("Artist - Song (Acoustic Version) | Official Audio", "Artist", "Song (Acoustic Version)"),
            ("Artist - Song (2011 Remaster) (HD)", "Artist", "Song (2011 Remaster)"),
            ("Artist feat. Guest - Song (Radio Edit) [Lyrics]", "Artist feat. Guest", "Song (Radio Edit)"),
            ("Björk - Jóga [Official Video]", "Björk", "Jóga"),
            ("Artist - Song [Club Remix]", "Artist", "Song [Club Remix]"),
            ("2Pac - Changes (Official Video)", "2Pac", "Changes"),
            ("Artist - Song [1999]", "Artist", "Song [1999]"),
            ("Artist - Song (Official Live Video)", "Artist", "Song (Official Live Video)"),
        ]
        for raw, artist, title in examples:
            with self.subTest(raw=raw):
                actual_artist, actual_title, _ = names.parse_name(Path(raw + ".m4a"), "")
                self.assertEqual((actual_artist, actual_title), (artist, title))

    def test_title_case_and_hyphens_are_not_guessed(self):
        for title in ["AC-DC", "i love you", "DNA.", "Official Audio", "Live Forever", "Song (Part II - Arrival)"]:
            with self.subTest(title=title):
                self.assertEqual(names.parse_name(Path(title + ".m4a"), "Artist", True)[1], title)

    def test_cleanup_does_not_create_an_empty_title(self):
        for title in ["[Official Audio]", "(HD)", "[4K]"]:
            self.assertTrue(names.parse_name(Path(title + ".m4a"), "")[1])

    def test_collision_allocation_accounts_for_case_and_unicode(self):
        root = Path("/fixture")
        existing = root / "Song.m4a"
        moving = root / "Artist - song [Official Audio].m4a"
        plan = names.TrackPlan(moving, root / "song.m4a", "song", "Artist", True)
        names.allocate_targets([plan], existing_paths=[existing, moving])
        self.assertEqual(plan.target.name, "song (2).m4a")

    def test_real_files_have_dry_run_preview_preserved_versions_and_audit_trail(self):
        ffmpeg = os.environ.get("TEST_FFMPEG_LOCATION") or shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("FFmpeg is required for the metadata integration test")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "Artist - Song (Club Remix) [Official Audio] [fixture].m4a"
            subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=duration=0.2", "-c:a", "aac", str(path)], check=True)
            tags = MP4(path); tags["\xa9nam"] = [path.stem]; tags["\xa9cmt"] = ["https://www.youtube.com/watch?v=fixture"]; tags.save()
            original = path.read_bytes()
            report = root / "logs/preview"
            self.assertEqual(names.main(["--root", str(root), "--report-dir", str(report), "--quiet"]), 0)
            self.assertEqual(path.read_bytes(), original)
            record = json.loads((report / "manifest.jsonl").read_text().splitlines()[0])
            self.assertTrue(record["target"].endswith("Song (Club Remix).m4a"))
            self.assertEqual(names.main(["--root", str(root), "--apply", "--report-dir", str(root / "logs/applied"), "--quiet"]), 0)
            cleaned = root / "Song (Club Remix).m4a"
            self.assertTrue(cleaned.is_file())
            self.assertEqual(MP4(cleaned)["\xa9nam"], ["Song (Club Remix)"])
            self.assertEqual(MP4(cleaned)["\xa9ART"], ["Artist"])
            self.assertEqual(MP4(cleaned)["\xa9cmt"], ["https://www.youtube.com/watch?v=fixture"])
            once = cleaned.read_bytes()
            self.assertEqual(names.main(["--root", str(root), "--apply", "--quiet"]), 0)
            self.assertEqual(cleaned.read_bytes(), once)
