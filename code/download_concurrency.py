"""Resource budgets and adaptive transfer admission for desktop sync."""
from __future__ import annotations

import os
import time
from typing import Callable

from download_settings import MAX_DOWNLOAD_WORKERS

TRANSIENT_FAILURE_MARKERS = (
    "http error 429", "too many requests", "rate limit", "http error 503",
    "http error 403",
    "timed out", "connection timeout", "connection reset", "connection refused",
    "failed to resolve", "temporary failure in name resolution",
    "network is unreachable", "failed to establish a new connection",
)


def _physical_memory_bytes() -> int:
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        return pages * page_size if pages > 0 and page_size > 0 else 0
    except (AttributeError, OSError, ValueError):
        if os.name == "nt":
            import ctypes

            kib = ctypes.c_ulonglong()
            if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kib)):
                return kib.value * 1024
        return 0


def audio_processing_slots() -> int:
    """Budget finishing jobs from the CPU and installed RAM reported by the OS."""
    cpus = (getattr(os, "process_cpu_count", os.cpu_count)() or os.cpu_count() or 2)
    # Keep two logical CPUs available for transfers and other work.
    cpu_budget = max(1, cpus - 2)
    gib = 1024 ** 3
    memory = _physical_memory_bytes()
    # Reserve 2 GiB, then budget a conservative GiB per concurrent finisher.
    ram_budget = max(1, (memory - 2 * gib) // gib) if memory else 2
    return min(12, cpu_budget, ram_budget)


class AdaptiveDownloadConcurrency:
    """Probe one extra worker; retain it only when goodput improves.

    Count successful transfers before finishing starts. Windows need both
    enough transfers and enough elapsed time to avoid reacting to short bursts.
    This is a heuristic, not an estimate of bandwidth or an optimal limit.
    """

    MIN_WINDOW_SECONDS = 10.0
    MIN_WINDOW_TRACKS = 6
    ERROR_COOLDOWN_SECONDS = 30.0
    PROBE_COOLDOWN_SECONDS = 60.0

    def __init__(self, maximum: int, clock: Callable[[], float] = time.monotonic) -> None:
        if type(maximum) is not int or not 1 <= maximum <= MAX_DOWNLOAD_WORKERS:
            raise ValueError("Invalid automatic download ceiling.")
        self.maximum = maximum
        self.limit = min(3, maximum)
        self._clock = clock
        self._started = clock()
        self._successes = 0
        self._baseline_rate = 0.0
        self._best_limit = self.limit
        self._flat_windows = 0
        self._cooldown_until = 0.0
        self._cooling = False

    def _reset_window(self, now: float) -> None:
        self._started = now
        self._successes = 0

    def _cooldown(self, now: float, seconds: float) -> None:
        self._cooldown_until = now + seconds
        self._cooling = True
        self._baseline_rate = 0.0
        self._best_limit = self.limit
        self._flat_windows = 0
        self._reset_window(now)

    def observe(self, status: str, message: str = "", *, saturated: bool = True) -> None:
        now = self._clock()
        if status == "failed" and any(marker in message.casefold() for marker in TRANSIENT_FAILURE_MARKERS):
            self.limit = max(1, self.limit // 2)
            self._cooldown(now, self.ERROR_COOLDOWN_SECONDS)
            return
        if now < self._cooldown_until:
            return
        if self._cooling:
            # Start a fresh sample after the cooldown, excluding the idle gap.
            self._cooling = False
            self._reset_window(now)
            return
        if not saturated:
            self._reset_window(now)
            return
        if status != "downloaded":
            return
        self._successes += 1
        elapsed = now - self._started
        if self._successes < max(self.MIN_WINDOW_TRACKS, self.limit * 2) or elapsed < self.MIN_WINDOW_SECONDS:
            return
        rate = self._successes / elapsed
        if not self._baseline_rate or rate > self._baseline_rate * 1.05:
            self._baseline_rate = rate
            self._best_limit = self.limit
            self._flat_windows = 0
            self.limit = min(self.maximum, self.limit + 1)
        elif rate < self._baseline_rate * 0.85:
            self.limit = min(self._best_limit, max(1, self.limit - 1))
            self._cooldown(now, self.PROBE_COOLDOWN_SECONDS)
        else:
            self._flat_windows += 1
            if self._flat_windows >= 2:
                self.limit = self._best_limit
                self._cooldown(now, self.PROBE_COOLDOWN_SECONDS)
        self._reset_window(now)
