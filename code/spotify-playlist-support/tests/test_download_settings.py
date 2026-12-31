import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
import download_settings as settings
from download_artwork import DownloadArtwork

class DownloadSettingsTests(unittest.TestCase):
    def test_missing_settings_default_to_cleanup_enabled_and_bounded_requests(self):
        values=settings.validated_preferences({})
        self.assertTrue(values['cleanSongNames'])
        self.assertEqual(values['concurrentFragments'],1)
        env=settings.preferences_environment({**values,'cleanSongNames':False,'downloadRetries':7,'rateLimitKbps':512})
        self.assertEqual(env['NORMALIZE_TRACK_METADATA'],'0')
        self.assertEqual(env['FRAGMENT_RETRIES'],'7')
        self.assertEqual(env['DOWNLOAD_RATE_LIMIT_KBPS'],'512')

    def test_invalid_controls_never_become_arbitrary_options(self):
        for value in [{'parallelDownloads':25},{'parallelDownloads':True},{'downloadRetries':-1},{'concurrentFragments':8},{'sleepInterval':True},{'socketTimeout':0},{'rateLimitKbps':'--exec touch /tmp/no'},{'cleanSongNames':'false'}]:
            with self.assertRaises(ValueError):settings.validated_preferences(value)

    def test_club_defaults_migrate_once_and_validate_the_peak_setting(self):
        previous = {"audioQCVersion": 1, "targetLoudness": -16}
        migrated, changed = settings.migrate_preferences(previous)
        self.assertTrue(changed)
        self.assertEqual(migrated["targetLoudness"], -10)
        self.assertEqual(migrated["peakCeiling"], -2)
        saved = settings.validated_preferences({**migrated, "targetLoudness": -16, "peakCeiling": -1.5})
        self.assertEqual(settings.migrate_preferences(saved), (saved, False))
        self.assertEqual(settings.preferences_environment(saved)["APP_PEAK_CEILING_DBTP"], "-1.5")
        self.assertEqual(settings.preferences_environment({})["APP_TARGET_LUFS"], "-10")
        self.assertEqual(settings.migrate_preferences({**previous, "targetLoudness": -14})[0]["targetLoudness"], -14)
        for ceiling in (-6.5, 0, -2.1, float("nan"), True, "-2"):
            with self.subTest(ceiling=ceiling), self.assertRaises(ValueError):
                settings.validated_preferences({"peakCeiling": ceiling})

    def test_twenty_four_workers_reach_the_download_environment(self):
        self.assertEqual(settings.preferences_environment({'parallelDownloads':24})['APP_DOWNLOAD_WORKERS'],'24')

    def test_previous_auto_ceiling_migrates_without_changing_manual_counts(self):
        auto, changed = settings.migrate_preferences({
            "audioQCVersion": 1, "audioSettingsVersion": 1, "parallelDownloads": 12, "autoParallelDownloads": True,
        })
        self.assertTrue(changed)
        self.assertEqual(auto["parallelDownloads"], 24)
        manual, changed = settings.migrate_preferences({
            "audioQCVersion": 1, "audioSettingsVersion": 1, "parallelDownloads": 12, "autoParallelDownloads": False,
        })
        self.assertFalse(changed)
        self.assertEqual(manual["parallelDownloads"], 12)

    def test_auto_mode_is_optional_and_reaches_the_worker(self):
        self.assertFalse(settings.validated_preferences({})['autoParallelDownloads'])
        self.assertEqual(settings.preferences_environment({'parallelDownloads':12,'autoParallelDownloads':True})['APP_AUTO_DOWNLOAD_WORKERS'],'1')
        self.assertEqual(settings.preferences_environment({})['APP_AUTO_DOWNLOAD_WORKERS'],'0')
        with self.assertRaises(ValueError):settings.validated_preferences({'autoParallelDownloads':'yes'})

    def test_normal_and_review_wrappers_obey_controls_and_disable_cleanup(self):
        with tempfile.TemporaryDirectory() as temporary:
            args=['--output',str(Path(temporary)/'%(title)s.%(ext)s'),'--retries','10','--replace-in-metadata','title',r'\\s+\\[[0-9]+\\]$','','https://youtube.com/watch?v=abcdefghijk']
            env=settings.preferences_environment(dict(cleanSongNames=False,downloadRetries=4,concurrentFragments=2,sleepInterval=3,socketTimeout=45,rateLimitKbps=512))
            with patch.dict(os.environ,env):
                with DownloadArtwork(args) as download:
                    actual=download.arguments
                    self.assertNotIn('--replace-in-metadata',actual)
                    for flag,value in [('--retries','4'),('--fragment-retries','4'),('--concurrent-fragments','2'),('--socket-timeout','45'),('--limit-rate','512K')]:self.assertEqual(actual[actual.index(flag)+1],value)
                    self.assertIn('--abort-on-unavailable-fragments',actual)
