"""Bounded desktop downloader settings; never accept raw command-line options."""
from __future__ import annotations

import os
from typing import Any, Sequence

MAX_DOWNLOAD_WORKERS = 24
AAC_TARGET_KBPS = 256
# Extractors report an estimated average for nominal 256 kbps streams.
AAC_SOURCE_MIN_KBPS = 248
AAC_SOURCE_MAX_KBPS = 264

LOUDNESS_TARGET = -10
TRUE_PEAK_CEILING = -2.0


def valid_peak_ceiling(value: Any) -> bool:
    return (type(value) in {int, float} and -6 <= value <= -0.5
            and value * 2 == round(value * 2))


DEFAULTS = dict(parallelDownloads=3, autoParallelDownloads=False, audioProfile="loudness", targetLoudness=LOUDNESS_TARGET,
                peakCeiling=TRUE_PEAK_CEILING, audioSettingsVersion=1,
                audioQCVersion=1, cleanSongNames=True, downloadRetries=5, concurrentFragments=1,
                sleepInterval=2, socketTimeout=30, rateLimitKbps=0)
BOUNDS = dict(parallelDownloads=(1, MAX_DOWNLOAD_WORKERS), downloadRetries=(0, 20), concurrentFragments=(1, 4),
              sleepInterval=(0, 30), socketTimeout=(5, 120), rateLimitKbps=(0, 100000))


def migrate_preferences(values: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    result = {**DEFAULTS, **values}
    version = values.get("audioQCVersion")
    migrated = not isinstance(version, int) or isinstance(version, bool) or version < 1
    if migrated and result["audioProfile"] == "balanced": result["audioProfile"] = "loudness"
    result["audioQCVersion"] = 1
    settings_version = values.get("audioSettingsVersion")
    if type(settings_version) is not int or settings_version < 1:
        if result["targetLoudness"] == -16:
            result["targetLoudness"] = LOUDNESS_TARGET
        result["audioSettingsVersion"] = 1
        migrated = True
    if result["autoParallelDownloads"] is True and result["parallelDownloads"] == 12:
        result["parallelDownloads"] = MAX_DOWNLOAD_WORKERS
        migrated = True
    return result, migrated


def validated_preferences(values: dict[str, Any]) -> dict[str, Any]:
    result = {**DEFAULTS, **values}
    result["audioQCVersion"] = 1
    result["audioSettingsVersion"] = 1
    for key, (minimum, maximum) in BOUNDS.items():
        if type(result[key]) is not int or not minimum <= result[key] <= maximum:
            raise ValueError(f"Choose a supported value for {key}.")
    if type(result["autoParallelDownloads"]) is not bool or type(result["cleanSongNames"]) is not bool or result["audioProfile"] not in {"balanced", "loudness", "original"} or type(result["targetLoudness"]) is not int or not -24 <= result["targetLoudness"] <= -6 or not valid_peak_ceiling(result["peakCeiling"]):
        raise ValueError("Choose supported naming and audio settings.")
    return {key: result[key] for key in DEFAULTS}


def preferences_environment(values: dict[str, Any]) -> dict[str, str]:
    settings = validated_preferences(values)
    keys = dict(parallelDownloads="APP_DOWNLOAD_WORKERS", audioProfile="APP_AUDIO_PROFILE",
                targetLoudness="APP_TARGET_LUFS", peakCeiling="APP_PEAK_CEILING_DBTP", downloadRetries="DOWNLOAD_RETRIES",
                concurrentFragments="CONCURRENT_FRAGMENTS", sleepInterval="DOWNLOAD_SLEEP_INTERVAL",
                socketTimeout="DOWNLOAD_SOCKET_TIMEOUT", rateLimitKbps="DOWNLOAD_RATE_LIMIT_KBPS")
    result = {variable: str(settings[key]) for key, variable in keys.items()}
    result["FRAGMENT_RETRIES"] = str(settings["downloadRetries"])
    result["NORMALIZE_TRACK_METADATA"] = "1" if settings["cleanSongNames"] else "0"
    result["APP_AUTO_DOWNLOAD_WORKERS"] = "1" if settings["autoParallelDownloads"] else "0"
    return result


def managed_download_arguments(arguments: Sequence[str]) -> list[str]:
    """Use the same bounded controls for normal and reviewed track downloads."""
    result = list(arguments)
    options = [("--retries", "DOWNLOAD_RETRIES"), ("--fragment-retries", "FRAGMENT_RETRIES"),
               ("--concurrent-fragments", "CONCURRENT_FRAGMENTS"),
               ("--sleep-interval", "DOWNLOAD_SLEEP_INTERVAL"), ("--socket-timeout", "DOWNLOAD_SOCKET_TIMEOUT")]
    for flag, variable in options:
        value = os.environ.get(variable)
        if value is None:
            continue
        if flag in result:
            result[result.index(flag) + 1] = value
        else:
            result[0:0] = [flag, value]
    rate = os.environ.get("DOWNLOAD_RATE_LIMIT_KBPS")
    if rate and rate != "0":
        result[0:0] = ["--limit-rate", f"{rate}K"]
    # Silently dropping an unavailable HLS fragment can publish an incomplete song.
    if os.environ.get("APP_AUDIO_PROFILE"):
        result.insert(0, "--abort-on-unavailable-fragments")
    return result
