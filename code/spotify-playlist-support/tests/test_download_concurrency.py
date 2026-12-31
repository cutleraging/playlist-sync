"""Deterministic feedback tests; no network requests or wall-clock thresholds."""
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from download_concurrency import AdaptiveDownloadConcurrency, audio_processing_slots


class AdaptiveConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.controller = AdaptiveDownloadConcurrency(12, lambda: self.now)

    def window(self, rate):
        count = max(self.controller.MIN_WINDOW_TRACKS, self.controller.limit * 2)
        for _ in range(count):
            self.now += 1 / rate
            self.controller.observe("downloaded")

    def test_improving_throughput_ramps_one_worker_at_a_time_to_the_ceiling(self):
        self.assertEqual(self.controller.limit, 3)
        for expected in range(4, 13):
            self.window(0.1 * 1.25 ** (expected - 4))
            self.assertEqual(self.controller.limit, expected)
        self.window(1.0)
        self.assertLessEqual(self.controller.limit, 12)

    def test_audio_or_bandwidth_plateau_returns_to_the_lower_count(self):
        self.window(0.1)
        self.assertEqual(self.controller.limit, 4)
        self.window(0.1)
        self.assertEqual(self.controller.limit, 4)
        self.window(0.1)
        self.assertEqual(self.controller.limit, 3)
        self.now += 30
        self.controller.observe("downloaded")
        self.assertEqual(self.controller.limit, 3)

    def test_slowdown_reverses_the_probe_without_waiting_for_another_window(self):
        self.window(0.1)
        self.window(0.05)
        self.assertEqual(self.controller.limit, 3)

    def test_rate_limit_halves_admission_and_cooldown_excludes_idle_time(self):
        self.window(0.1)
        self.controller.observe("failed", "ERROR: HTTP Error 429: Too Many Requests")
        self.assertEqual(self.controller.limit, 2)
        self.now += 20
        self.controller.observe("downloaded")
        self.assertEqual(self.controller.limit, 2)
        self.now += 11
        self.controller.observe("downloaded")  # Begins a fresh sample.
        self.window(0.1)
        self.assertEqual(self.controller.limit, 3)

    def test_transient_failures_never_reduce_admission_below_one(self):
        for message in ["Connection reset", "timed out", "HTTP Error 503"]:
            self.controller.observe("failed", message)
        self.assertEqual(self.controller.limit, 1)

    def test_unavailable_songs_and_audio_errors_do_not_trigger_network_backoff(self):
        for message in ["DRM protected", "Private video", "Could not reach the loudness target"]:
            self.controller.observe("failed", message)
        self.assertEqual(self.controller.limit, 3)

    def test_skips_and_unsaturated_queue_tails_do_not_increase_admission(self):
        for _ in range(100):
            self.now += 10
            self.controller.observe("skipped")
            self.controller.observe("downloaded", saturated=False)
        self.assertEqual(self.controller.limit, 3)

    def test_short_bursts_do_not_grow_the_pool(self):
        for _ in range(20):
            self.now += 0.1
            self.controller.observe("downloaded")
        self.assertEqual(self.controller.limit, 3)

    def test_small_ceiling_and_invalid_ceilings(self):
        self.assertEqual(AdaptiveDownloadConcurrency(1).limit, 1)
        for value in [0, 25, True]:
            with self.assertRaises(ValueError):
                AdaptiveDownloadConcurrency(value)


class AudioBudgetTests(unittest.TestCase):
    def test_cpu_and_memory_each_bound_the_audio_budget(self):
        gib = 1024 ** 3
        for cpus, memory, slots in ((14, 24, 12), (32, 64, 12), (24, 8, 6), (2, 4, 1)):
            with self.subTest(cpus=cpus, memory=memory):
                with (patch("download_concurrency.os.process_cpu_count", return_value=cpus, create=True),
                      patch("download_concurrency._physical_memory_bytes", return_value=memory * gib)):
                    self.assertEqual(audio_processing_slots(), slots)
