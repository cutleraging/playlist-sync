"""SoundCloud inventory enrichment uses track metadata, never media streams."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from source_metadata import hydrate_soundcloud


class SourceMetadataTests(unittest.TestCase):
    def test_sparse_membership_gets_metadata_without_losing_order_or_repeats(self):
        entries = [{"id": key, "url": f"https://api-v2.soundcloud.com/tracks/{key}", "ie_key": "Soundcloud"}
                   for key in ("2", "1", "2", "3")]
        requests = []
        def api(ids):
            requests.append(ids)
            return [{"id": 1, "title": "Blocked song", "policy": "BLOCK", "duration": 2000},
                    {"id": 2, "title": "Known song", "duration": 125000,
                     "publisher_metadata": {"artist": "Known artist"}, "user": {"username": "Uploader"},
                     "permalink_url": "https://soundcloud.com/artist/song", "artwork_url": "https://art.example/cover.jpg",
                     "media": {"transcodings": [{"url": "https://secret.example/signed-media"}]}}]
        result = hydrate_soundcloud(entries, api)
        self.assertEqual([row["id"] for row in result], ["2", "1", "2", "3"])
        self.assertEqual(requests, [["2", "1", "3"]])
        self.assertEqual(result[0]["title"], "Known song")
        self.assertEqual(result[0]["artist"], "Known artist")
        self.assertEqual(result[0]["duration"], 125)
        self.assertEqual(result[0]["thumbnail"], "https://art.example/cover.jpg")
        self.assertEqual(result[1]["availability"], "unavailable")
        self.assertEqual(result[3]["availability"], "unavailable")
        self.assertNotIn("media", result[0])
        self.assertNotIn("signed-media", str(result))
        self.assertNotIn("title", entries[0], "input inventory must remain untouched until success")

    def test_batches_are_bounded_and_a_failed_batch_never_returns_partial_metadata(self):
        entries = [{"id": str(i)} for i in range(121)]
        calls = []
        def api(ids):
            calls.append(ids)
            if len(calls) == 3:
                raise RuntimeError("request failed")
            return [{"id": key, "title": key} for key in ids]
        with self.assertRaisesRegex(RuntimeError, "request failed"):
            hydrate_soundcloud(entries, api)
        self.assertEqual([len(ids) for ids in calls], [50, 50, 21])
        self.assertTrue(all("title" not in entry for entry in entries))

    def test_malformed_or_conflicting_service_responses_are_rejected(self):
        for response in ({"items": []}, [{"id": 99}], [{"id": 1}, {"id": 1}]):
            with self.subTest(response=response), self.assertRaises(ValueError):
                hydrate_soundcloud([{"id": "1"}], lambda ids: response)
