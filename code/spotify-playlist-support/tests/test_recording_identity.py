"""Recording-code evidence must improve selection without inventing identity."""
import contextlib
import copy
import io
import json
import subprocess
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "code"))
import recording_identity as identity
import spotify_catalog as catalog
import playlist_library

CODE = "GBARL8700052"
OTHER = "USAT21601138"
MBID = "8f3471b5-7e6a-48da-86a9-c1c07a0f47ae"
SOURCE = "https://open.spotify.com/track/1Ojc3QD0dfJ5HG8uzLsfTg"
TARGET = "Om61naQC8is"


def entry():
    return dict(id="1Ojc3QD0dfJ5HG8uzLsfTg", spotify_track_id="1Ojc3QD0dfJ5HG8uzLsfTg", spotify_url=SOURCE,
                title="Never Gonna Give You Up", artist="Rick Astley", album="Whenever You Need Somebody",
                duration=213, explicit=False, ie_key="Spotify", webpage_url=SOURCE)


def song(identifier=TARGET, **values):
    return {**dict(videoId=identifier, title="Never Gonna Give You Up", artists=[dict(name="Rick Astley")],
                   duration_seconds=213, isExplicit=False), **values}


def recording():
    return dict(id=MBID, title="Never Gonna Give You Up", video=False, isrcs=[CODE, OTHER], relations=[
        {"target-type": "url", "type": "free streaming", "attributes": [], "url": {"resource": SOURCE}},
        {"target-type": "url", "type": "free streaming", "attributes": [], "url": {"resource": "https://music.youtube.com/watch?v=" + TARGET}},
        {"target-type": "url", "type": "free streaming", "attributes": ["video"], "url": {"resource": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}},
    ])


class RecordingIdentityTests(unittest.TestCase):
    def test_only_valid_recording_codes_are_normalized(self):
        self.assertEqual(identity.normalize_isrc("ISRC gb-arl-87-00052"), CODE)
        for value in ["GBARL870005", "12ARL8700052", "GBARL8A00052", "GBARL8700052 fake", "https://example.test/" + CODE, None]:
            self.assertEqual(identity.normalize_isrc(value), "")
        self.assertEqual(identity.isrcs({"external_ids": {"isrc": CODE}, "isrcs": [CODE, "bad", OTHER]}), sorted([CODE, OTHER]))

    def test_equal_codes_resolve_ambiguous_text_and_conflicting_codes_are_excluded(self):
        source = {**entry(), "isrcs": [CODE]}
        right = song(isrc=CODE)
        wrong = song("recording02", isrc=OTHER)
        result = catalog.match_track(source, Mock(search=Mock(return_value=[wrong, right])))
        self.assertEqual(result["match"]["id"], TARGET)
        self.assertEqual(result["match"]["match_method"], "isrc")
        self.assertEqual(result["match"]["matched_isrcs"], [CODE])
        result = catalog.match_track(source, Mock(search=Mock(return_value=[wrong])))
        self.assertIn("issue", result)
        # A code conflict must not disappear when a duplicate search response
        # for the same video happens to omit its code.
        result = catalog.match_track(source, Mock(search=Mock(return_value=[song(), song(isrc=OTHER)])))
        self.assertIn("issue", result)

    def test_code_search_result_alone_is_not_an_isrc_match(self):
        source = {**entry(), "isrcs": [CODE]}
        client = Mock(search=Mock(return_value=[song()]))
        result = catalog.match_track(source, client)["match"]
        self.assertEqual(client.search.call_args_list[0].args[0], CODE)
        self.assertEqual(result["match_method"], "metadata")
        self.assertEqual(result["matched_isrcs"], [])
        self.assertIn("issue", catalog.match_track(source, Mock(search=Mock(return_value=[song(title="Another song")]))))

    def test_equal_codes_do_not_override_recording_conflicts(self):
        source = {**entry(), "isrcs": [CODE]}
        for key, value in [("title", "Never Gonna Give You Up (Live)"), ("duration_seconds", 400),
                           ("artists", [{"name": "Another artist"}]), ("isExplicit", True)]:
            candidate = song(isrc=CODE); candidate[key] = value
            self.assertIn("issue", catalog.match_track(source, Mock(search=Mock(return_value=[candidate]))), key)

    def test_exact_musicbrainz_source_relation_carries_all_codes_and_excludes_video_links(self):
        with tempfile.TemporaryDirectory() as temporary:
            resolver = identity.MusicBrainzIdentity(Path(temporary))
            def response(endpoint, **params):
                if endpoint == "url":
                    return {"resource": SOURCE, "relations": [{"target-type": "recording", "recording": {"id": MBID, "video": False}}]}
                return recording()
            with patch.object(resolver, "request", side_effect=response):
                source = resolver.source(entry())
                self.assertEqual(source["isrcs"], sorted([CODE, OTHER]))
                candidates = resolver.candidates(source)
            self.assertEqual([candidate["id"] for candidate in candidates], [TARGET])
            self.assertEqual(candidates[0]["recording_id"], MBID)
            self.assertEqual(candidates[0]["isrcs"], sorted([CODE, OTHER]))
            ambiguous = {"resource": SOURCE, "relations": [{"target-type": "recording", "recording": {"id": identifier, "video": False}}
                        for identifier in [MBID, "a7ee1c44-42d2-4b49-8c3d-72fc691819e7"]]}
            with patch.object(resolver, "request", return_value=ambiguous):
                self.assertEqual(resolver.source(entry()), {})

    def test_cross_reference_uses_actual_target_metadata_and_has_a_distinct_evidence_label(self):
        resolver = Mock()
        resolver.source.return_value = {"isrcs": [CODE, OTHER], "source": "musicbrainz", "recording_ids": [MBID]}
        resolver.candidates.return_value = [{"id": TARGET, "isrcs": [CODE, OTHER], "recording_id": MBID,
                                             "source_url": "https://musicbrainz.org/recording/" + MBID}]
        client = Mock(search=Mock(return_value=[]))
        client.get_song.return_value = {"playabilityStatus": {"status": "OK"}, "videoDetails": {
            "videoId": TARGET, "title": "Never Gonna Give You Up", "author": "Rick Astley - Topic", "lengthSeconds": "213"}}
        match = catalog.match_track(entry(), client, resolver)["match"]
        self.assertEqual(match["match_method"], "musicbrainz_isrc")
        self.assertEqual(match["recording_id"], MBID)
        self.assertEqual(match["source_isrcs"], sorted([CODE, OTHER]))
        client.get_song.return_value["videoDetails"]["videoId"] = "recording02"
        self.assertIn("issue", catalog.match_track(entry(), client, resolver))
        client.search.return_value = [song(isrc=CODE)]
        self.assertEqual(catalog.match_track(entry(), client, resolver)["match"]["match_method"], "musicbrainz_isrc",
                         "Codes inferred from a source cross-reference must keep their provenance label")

    def test_catalog_codes_are_persisted_and_changed_codes_invalidate_cached_mappings(self):
        raw = {"itemV2": {"data": {"uri": "spotify:track:1Ojc3QD0dfJ5HG8uzLsfTg", "name": "Never Gonna Give You Up",
               "artists": {"items": [{"profile": {"name": "Rick Astley"}}]}, "external_ids": {"isrc": CODE},
               "trackDuration": {"totalMilliseconds": 213000}}}}
        self.assertEqual(catalog.catalog_entry(raw, 1)["isrcs"], [CODE])
        playlist = dict(id="p", name="Test", url="https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M", service="Spotify")
        source = {**entry(), "isrcs": [CODE]}
        snapshot = playlist_library.update_membership({}, [source], playlist)
        snapshot["tracks"][0]["entry"]["youtube_match"] = catalog.match_track(source, Mock(search=Mock(return_value=[song(isrc=CODE)])))["match"]
        refreshed = playlist_library.update_membership(snapshot, [source], playlist)
        self.assertEqual(refreshed["tracks"][0]["matchMethod"], "isrc")
        changed = playlist_library.update_membership(refreshed, [{**source, "isrcs": [OTHER]}], playlist)
        self.assertNotIn("youtube_match", changed["tracks"][0]["entry"])
        self.assertEqual(changed["tracks"][0]["matchISRCs"], [])

    def test_lookup_cache_paces_new_requests_and_backs_off_on_service_errors(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            def response(*args, **kwargs):
                return contextlib.closing(io.BytesIO(json.dumps({"id": MBID, "video": False}).encode()))
            with patch.object(identity, "urlopen", side_effect=response) as network, patch.object(identity.time, "sleep") as pause:
                identity.MusicBrainzIdentity(directory).request("recording/" + MBID)
                identity.MusicBrainzIdentity(directory).request("recording/" + MBID)
                self.assertEqual(network.call_count, 1)
                identity.MusicBrainzIdentity(directory).request("url", resource=SOURCE)
                self.assertGreater(pause.call_args.args[0], 1.0)
        with tempfile.TemporaryDirectory() as temporary:
            resolver = identity.MusicBrainzIdentity(Path(temporary))
            with patch.object(identity, "urlopen", side_effect=HTTPError("https://musicbrainz.org", 429, "Rate limit", {}, None)) as network:
                self.assertEqual(resolver.request("url", resource=SOURCE), {})
                self.assertEqual(resolver.request("recording/" + MBID), {})
                self.assertEqual(network.call_count, 1)

    def test_identity_service_failure_preserves_metadata_fallback(self):
        resolver = Mock(source=Mock(side_effect=OSError("Offline")))
        match = catalog.match_track(entry(), Mock(search=Mock(return_value=[song()])), resolver)["match"]
        self.assertEqual(match["match_method"], "metadata")
        self.assertEqual(match["matched_isrcs"], [])

    def test_conversion_saves_code_evidence_and_reuses_it_on_membership_refresh(self):
        source = {**entry(), "isrcs": [CODE]}
        playlist = dict(id="p", name="Test", url="https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M", service="Spotify")
        snapshot = playlist_library.update_membership({}, [source], playlist)
        inventory = {"version": 1, "playlists": {"p": snapshot}, "files": {}}
        match = catalog.match_track(source, Mock(search=Mock(return_value=[song(isrc=CODE)])))
        # This is the per-song Download path: an old saved mapping exists and
        # no preceding Check/Sync refresh has invalidated its policy yet.
        stale = copy.deepcopy(match["match"])
        stale.update(match_method="metadata", matched_isrcs=[], match_fingerprint=list(catalog.fingerprint(source))[1:-1])
        snapshot["tracks"][0]["entry"]["youtube_match"] = stale
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch.object(playlist_library, "_metadata_json", return_value=match) as helper, contextlib.redirect_stdout(io.StringIO()):
                converted, failed = playlist_library.convert_spotify([snapshot["tracks"][0]["entry"]], snapshot, playlist, inventory, root, root / "stop")
            self.assertEqual(failed, 0)
            self.assertIn("--isrc-cache", helper.call_args.args[0])
            self.assertEqual(helper.call_count, 1, "Individual Download must recheck pre-ISRC cached matches")
            self.assertEqual(converted[0]["match_method"], "isrc")
            saved = playlist_library.load_inventory(root)["playlists"]["p"]
            self.assertEqual(saved["tracks"][0]["matchISRCs"], [CODE])
            refreshed = playlist_library.update_membership(saved, [source], playlist)
            self.assertEqual(refreshed["tracks"][0]["matchMethod"], "isrc")
            # The old metadata-only policy must not suppress a fresh check.
            refreshed["tracks"][0]["entry"]["youtube_match"]["match_fingerprint"] = list(catalog.fingerprint(source))[1:-1]
            self.assertNotIn("youtube_match", playlist_library.update_membership(refreshed, [source], playlist)["tracks"][0]["entry"])

    def test_downloaded_files_keep_recording_evidence_separate_from_platform_codes(self):
        from mutagen.mp4 import MP4
        ffmpeg = ROOT / "build/spotify-runtime/bin/ffmpeg"
        if not ffmpeg.is_file():
            self.skipTest("Bundled FFmpeg unavailable")
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary); audio_path = target / "Known.m4a"
            subprocess.run([str(ffmpeg), "-v", "error", "-f", "lavfi", "-i", "sine=duration=0.1", "-c:a", "aac", str(audio_path)], check=True)
            audio = MP4(audio_path); audio["purl"] = ["https://music.youtube.com/watch?v=" + TARGET]; audio.save()
            converted = {**entry(), "id": TARGET, "webpage_url": "https://music.youtube.com/watch?v=" + TARGET,
                         "matched_isrcs": [CODE, OTHER], "match_method": "musicbrainz_isrc"}
            catalog.apply_metadata(target, [converted])
            audio = MP4(audio_path)
            self.assertEqual([bytes(code).decode() for code in audio["----:com.apple.iTunes:MATCH_ISRC"]], [CODE, OTHER])
            self.assertEqual(bytes(audio["----:com.apple.iTunes:MATCH_METHOD"][0]).decode(), "musicbrainz_isrc")
            self.assertNotIn("----:com.apple.iTunes:ISRC", audio, "A cross-reference must not invent the platform's assigned code")


if __name__ == "__main__":
    unittest.main()
