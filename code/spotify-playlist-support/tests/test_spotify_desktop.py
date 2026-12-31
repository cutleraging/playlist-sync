"""Spotify conversion through the same inventory and download interfaces as the app."""
import copy
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "code"))
import desktop_platform
import playlist_library as library
import spotify_catalog as catalog
import content_dedup

URL = "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"


def track(identifier="1111111111111111111111", title="Morning"):
    return dict(id=identifier, spotify_track_id=identifier, spotify_url="https://open.spotify.com/track/" + identifier,
                webpage_url="https://open.spotify.com/track/" + identifier, ie_key="Spotify", title=title,
                artist="Artist", album="Album", duration=180, explicit=False, availability="public", spotify_issue="")


def result(identifier="recording01", title="Morning", artist="Artist", duration=180, explicit=False):
    return dict(videoId=identifier, title=title, artists=[dict(name=artist)], duration_seconds=duration, isExplicit=explicit)


class SpotifyCatalogTests(unittest.TestCase):
    def test_playlist_urls_are_validated_before_network_access(self):
        self.assertEqual(desktop_platform.detect_service(URL + "?si=share"), "Spotify")
        for url in [URL.replace("open.spotify.com", "open.spotify.com.evil.test"), URL.replace("/playlist/", "/track/"),
                    URL.replace("https://", "https://user:password@"), URL.replace("https://", "http://"),
                    "https://open.spotify.com/playlist/invalid-id"]:
            with self.assertRaises(ValueError):
                desktop_platform.detect_service(url)

    def test_public_catalog_reads_all_pages_and_preserves_unavailable_occurrences(self):
        raw = dict(itemV2=dict(data=dict(uri="spotify:track:1111111111111111111111", name="Morning",
                   artists=dict(items=[dict(profile=dict(name="Artist"))]), trackDuration=dict(totalMilliseconds=180000))))
        def page(items, total=3, revision="a"):
            return dict(data=dict(playlistV2=dict(name="My playlist", revisionId=revision, content=dict(items=items, totalCount=total))))
        client = Mock()
        client.get_playlist_info.side_effect = [page([raw, {}]), page([raw])]
        value = catalog.read_playlist(URL, client=client)
        self.assertEqual(value["title"], "My playlist")
        self.assertEqual(len(value["entries"]), 3)
        self.assertEqual(value["entries"][0]["artist"], "Artist")
        self.assertTrue(value["entries"][1]["spotify_issue"])
        self.assertEqual(client.get_playlist_info.call_args.kwargs["offset"], 2)
        client.get_playlist_info.side_effect = [page([raw]), page([])]
        with self.assertRaisesRegex(ValueError, "only part"):
            catalog.read_playlist(URL, client=client)
        client.get_playlist_info.side_effect = [page([raw]), page([raw], revision="b")]
        with self.assertRaisesRegex(ValueError, "changed"):
            catalog.read_playlist(URL, client=client)
        client.get_playlist_info.side_effect = [page([], total=0)]
        self.assertEqual(catalog.read_playlist(URL, client=client)["entries"], [])

    def test_only_strong_music_matches_are_used_automatically(self):
        client = Mock()
        client.search.return_value = [result()]
        match = catalog.match_track(track(), client)
        self.assertEqual(match["match"]["webpage_url"], "https://music.youtube.com/watch?v=recording01")
        self.assertEqual(client.search.call_args.kwargs["filter"], "songs")
        for candidates in [[], [result(title="Morning (Live)")], [result(artist="Another artist")],
                           [result(duration=225)], [result(explicit=True)],
                           [result(), result(identifier="recording02")]]:
            client.search.return_value = candidates
            self.assertIn("issue", catalog.match_track(track(), client))
        client.search.return_value = [result(title="Morning")]
        self.assertIn("issue", catalog.match_track(track(title="Morning (Live)"), client))
        client.search.return_value = [result(), result(identifier="recording02", title="Morning (Original Piano Demo)")]
        self.assertEqual(catalog.match_track(track(), client)["match"]["id"], "recording01")
        client.search.return_value = [result(title="Morning (Second Producer Remix)")]
        self.assertIn("issue", catalog.match_track(track(title="Morning (First Producer Remix)"), client))
        client.search.return_value = [result(title="Morning")]
        self.assertIn("issue", catalog.match_track(track(title="Morning (Sped-Up)"), client))
        client.search.return_value = [dict(result(), album=dict(name="Album")), dict(result(identifier="recording02"), album=dict(name="Other"))]
        self.assertEqual(catalog.match_track(track(), client)["match"]["id"], "recording01")

    def test_mapping_identity_survives_checks_and_changes_invalidate_the_match(self):
        playlist = dict(id="p", name="Spotify", service="Spotify", url=URL)
        first = library.update_membership({}, [track()], playlist)
        match = catalog.match_track(track(), Mock(search=Mock(return_value=[result()])))['match']
        first["tracks"][0]["entry"]["youtube_match"] = match
        refreshed = library.update_membership(first, [track()], playlist)
        self.assertEqual(refreshed["tracks"][0]["id"], first["tracks"][0]["id"])
        self.assertEqual(refreshed["tracks"][0]["entry"]["youtube_match"], match)
        self.assertIn("youtube:id:recording01", refreshed["tracks"][0]["keys"])
        changed = library.update_membership(refreshed, [track(title="Morning (Live)")], playlist)
        self.assertNotIn("youtube_match", changed["tracks"][0]["entry"])
        self.assertNotIn("youtube:id:recording01", changed["tracks"][0]["keys"])


class SpotifyDesktopFlowTests(unittest.TestCase):
    def test_unmatched_songs_remain_issues_without_entering_the_downloader(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary); music = root / "music"; music.mkdir()
            playlist = dict(id="p", name="Spotify", service="Spotify", url=URL, archiveName="spotify.txt")
            job = dict(mode="sync", library=str(music), state=str(root / "state"), stop=str(root / "stop"), playlists=[playlist])
            def metadata(command, stop, deadline):
                return {"issue": "No reliable YouTube Music match was found."} if "--track" in command else dict(entries=[track()], playlist_count=1)
            with patch.object(library, "_metadata_json", side_effect=metadata), patch.object(library.runner, "run_entries") as downloader, \
                 contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(library.execute(job), 1)
                downloader.assert_not_called()
            row = library.load_inventory(root / "state")["playlists"]["p"]["tracks"][0]
            self.assertIn("No reliable", row["issue"])
            self.assertEqual(row["downloadState"], "missing")
            self.assertIn('"status": "failed"', output.getvalue())

    def test_check_sync_and_repeat_use_only_matched_youtube_audio(self):
        from mutagen.mp4 import MP4
        ffmpeg = ROOT / "build/macos/Playlist Sync/Playlist Sync.app/Contents/Resources/runtime/bin/ffmpeg"
        if not ffmpeg.is_file():
            self.skipTest("Bundled FFmpeg is unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            music, state = root / "music", root / "state"
            music.mkdir(); state.mkdir()
            fixture = root / "source.m4a"
            subprocess.run([str(ffmpeg), "-v", "error", "-f", "lavfi", "-i", "sine=duration=0.2", "-c:a", "aac", str(fixture)], check=True)
            tool = root / "downloader"
            tool.write_text('''#!/usr/bin/env python3
import json, os, sys, shutil
from pathlib import Path
from mutagen.mp4 import MP4
a=sys.argv[1:]; url=a[-1]
assert url == 'https://music.youtube.com/watch?v=recording01', url
assert '--dump-single-json' not in a
target=Path(a[a.index('--output')+1].replace('%(title)s','Morning').replace('%(id)s','recording01').replace('%(ext)s','m4a'))
target.parent.mkdir(parents=True,exist_ok=True)
shutil.copyfile(os.environ['SPOTIFY_TEST_AUDIO'],target)
audio=MP4(target);audio['©nam']=['Morning'];audio['©cmt']=[url];audio.save()
with open(a[a.index('--download-archive')+1],'a') as h:h.write('youtube recording01\\n')
with open(os.environ['SPOTIFY_TEST_CALLS'],'a') as h:h.write(url+'\\n')
print('APP_FINAL_OUTPUT\\t'+json.dumps(str(target)))
''', encoding="utf-8")
            tool.chmod(0o755)
            playlist = dict(id="p", name="Spotify", service="Spotify", url=URL, archiveName="spotify.txt")
            job = dict(mode="check", library=str(music), state=str(state), stop=str(root / "stop"), playlists=[playlist])
            match = catalog.match_track(track(), Mock(search=Mock(return_value=[result()])))
            def metadata(command, stop, deadline):
                if "--track" in command:
                    return copy.deepcopy(match)
                return dict(entries=[track()], playlist_count=1)
            calls = root / "calls"
            with patch.dict(os.environ, YT_DLP_REAL_BIN=str(tool), SPOTIFY_TEST_AUDIO=str(fixture), SPOTIFY_TEST_CALLS=str(calls),
                            NORMALIZE_TRACK_METADATA="0", APP_AUDIO_PROFILE="original", FFMPEG_LOCATION=str(ffmpeg)), \
                 patch.object(library, "_metadata_json", side_effect=metadata) as reader, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(library.execute(job), 0)
                self.assertFalse(calls.exists(), "Checking Spotify must never download audio")
                self.assertFalse((state / ".playlist-archives").exists())
                self.assertEqual(library.execute({**job, "mode": "sync"}), 0)
                inventory = library.load_inventory(state)
                row = inventory["playlists"]["p"]["tracks"][0]
                self.assertEqual(row["downloadState"], "downloaded")
                audio = next((music / "Spotify").glob("*.m4a"))
                self.assertIn("spotify:id:1111111111111111111111", content_dedup._tag_data(audio)[2])
                self.assertIn("youtube:id:recording01", content_dedup._tag_data(audio)[2])
                self.assertEqual(MP4(audio)["©ART"], ["Artist"])
                self.assertEqual((state / ".playlist-archives/spotify.txt").read_text(), "youtube recording01\n")
                before = reader.call_count
                self.assertEqual(library.execute({**job, "mode": "sync"}), 0)
                self.assertEqual(reader.call_count, before + 1, "A repeat sync reads membership but reuses the mapping")
                self.assertEqual(len(calls.read_text().splitlines()), 1)
                # A missing downloaded file is retried with its saved mapping.
                audio.unlink()
                self.assertEqual(library.execute({**job, "mode": "download", "tracks": [dict(playlistID="p", trackID=row["id"])]}), 0)
                self.assertEqual(len(calls.read_text().splitlines()), 2)


if __name__ == "__main__":
    unittest.main()
