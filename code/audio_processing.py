"""Measured audio finishing for desktop downloads.

Balanced tone uses a restrained pink-spectrum reference across broad bands.
It is a listening preference, not a claim to repair a master or recover lost
fidelity. Each encoding attempt starts from the same input.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import time
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from audio_metadata import read_mp4_metadata, download_tags, write_audio_metadata, remove_playback_gain

from download_concurrency import audio_processing_slots
from download_settings import (AAC_TARGET_KBPS, AAC_SOURCE_MIN_KBPS, AAC_SOURCE_MAX_KBPS,
                               LOUDNESS_TARGET, TRUE_PEAK_CEILING, valid_peak_ceiling)

MARKER = "----:com.apple.iTunes:PLAYLIST_SYNC_AUDIO"
CHECK_ONLY_TAGS = ("©nam", "©ART", "aART", "©alb", "©day", "©gen", "purl")
PIPELINE_VERSION = 8
AAC_BITRATE = AAC_TARGET_KBPS * 1000
AAC_RATES = {44100, 48000}
AUDIO_PROCESSING_SLOTS = audio_processing_slots()
DSP_CAPACITY = threading.BoundedSemaphore(AUDIO_PROCESSING_SLOTS)
PUBLICATION_LOCK = threading.Lock()


class AudioProcessingError(RuntimeError):
    pass


def _tool(value: str, name: str) -> str:
    path = Path(value)
    if path.is_dir():
        return str(path / (name + (".exe" if os.name == "nt" else "")))
    if name == "ffmpeg":
        return value
    if path.name in {"ffmpeg", "ffmpeg.exe"}:
        return str(path.with_name(name + path.suffix))
    return name


def _run(arguments: list[str], timeout: float = 600, stop: Path | None = None) -> str:
    from audio_qc import cancelled
    cancelled(stop)
    try:
        with subprocess.Popen(arguments, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace",
                              creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0) as process:
            deadline = time.monotonic() + timeout
            try:
                while True:
                    cancelled(stop)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(arguments, timeout)
                    try:
                        output, _ = process.communicate(timeout=min(remaining, 0.2) if stop else remaining)
                        break
                    except subprocess.TimeoutExpired:
                        if not stop:
                            raise
            finally:
                if process.poll() is None:
                    process.kill()
    except InterruptedError:
        raise
    except (OSError, subprocess.TimeoutExpired) as error:
        raise AudioProcessingError("Audio checks could not finish. The original download is kept.") from error
    if process.returncode:
        raise AudioProcessingError("Audio could not be decoded or processed completely. The original download is kept.")
    return output


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def club_measurements(text: str, duration: float, channels: int) -> dict[str, Any]:
    # FFmpeg's short-term meter emits 100 ms blocks. Keep the peak in each
    # display bin and retain the exact start of the loudest 3-second window.
    timeline: list[float | None] = [None] * min(120, max(1, math.ceil(duration)))
    loudest = start = None
    for match in re.finditer(r"pts_time:([\d.eE+-]+)\s*\nlavfi\.r128\.S=([^\s]+)", text):
        timestamp, level = map(_finite, match.groups())
        if timestamp is None or level is None or timestamp < 2.9 - 1e-6 or level < -100:
            continue
        time_start = max(0.0, timestamp - 2.9)
        index = min(len(timeline) - 1, int(time_start / duration * len(timeline)))
        if timeline[index] is None or level > timeline[index]:
            timeline[index] = level
        if loudest is None or level > loudest:
            loudest, start = level, round(time_start, 3)
    rms = {name: _finite(level) for name, level in re.findall(
        r"astats@(full|bass|mono)[^\n]*RMS level dB:\s*(\S+)", text)}
    full, bass, mono = (rms.get(key) for key in ("full", "bass", "mono"))
    measurable_bass = bass is not None and bass >= -100
    return dict(short_term_peak_lufs=loudest, short_term_start_seconds=start,
                short_term_timeline_lufs=timeline if loudest is not None else [],
                bass_energy_percent=round(100 * 10 ** ((bass - full) / 10), 2)
                if measurable_bass and full is not None and full >= -100 else None,
                bass_mono_change_db=round(mono - bass, 2)
                if channels == 2 and measurable_bass and mono is not None else None,
                bass_mono_cancelled=channels == 2 and measurable_bass and "mono" in rms and mono is None)


def analyze_audio(path: Path, ffmpeg: str = "ffmpeg", eq_filter: str = "", target: float = -16, *, stop: Path | None = None) -> dict[str, Any]:
    path = Path(path)
    probe = json.loads(_run([_tool(ffmpeg, "ffprobe"), "-v", "error", "-select_streams", "a:0",
                             "-show_streams", "-show_format", "-of", "json", str(path)], stop=stop))
    streams = probe.get("streams", [])
    if not streams:
        raise AudioProcessingError("No readable audio stream was found. The original file is kept.")
    stream = streams[0]
    duration = _finite(stream.get("duration") or probe.get("format", {}).get("duration"))
    if duration is None or duration <= 0:
        raise AudioProcessingError("The audio duration could not be verified. The original file is kept.")
    prefix = (eq_filter + ",") if eq_filter else ""
    channels = int(stream.get("channels") or 0)
    rms = "measure_perchannel=none:measure_overall=RMS_level"
    graph = (f"[0:a:0]{prefix}asplit=6[loud][low][mid][high][short][energy];"
             f"[loud]loudnorm=I={target}:TP=-2:LRA=50:print_format=json[meter];"
             "[low]highpass=f=40,lowpass=f=200,volumedetect@bass[b];"
             "[mid]highpass=f=200,lowpass=f=4000,volumedetect@mid[m];"
             "[high]highpass=f=4000,lowpass=f=16000,volumedetect@high[h];"
             "[short]asetpts=N/SR/TB,ebur128=metadata=1,"
             "ametadata=print:key=lavfi.r128.S:file=-[shortstats];"
             f"[energy]aformat=sample_fmts=dblp,asplit[full][sub];[full]astats@full={rms}[fullstats];"
             "[sub]highpass=f=30,lowpass=f=120")
    outputs = ["[meter]", "[b]", "[m]", "[h]", "[shortstats]", "[fullstats]", "[bassstats]"]
    if channels == 2:
        graph += (f",asplit[sub_stereo][sub_mono];[sub_stereo]astats@bass={rms}[bassstats];"
                  f"[sub_mono]pan=mono|c0=0.5*c0+0.5*c1,astats@mono={rms}[monostats]")
        outputs.append("[monostats]")
    else:
        graph += f",astats@bass={rms}[bassstats]"
    text = _run([_tool(ffmpeg, "ffmpeg"), "-hide_banner", "-nostats", "-nostdin", "-xerror",
                 "-threads", "2", "-i", str(path), "-filter_complex_threads", "1", "-filter_complex", graph,
                 *[arg for label in outputs for arg in ("-map", label)], "-f", "null", "-"],
                timeout=max(120, duration * 4), stop=stop)
    match = re.search(r'\{\s*"input_i"[\s\S]*?\}', text)
    if match is None:
        raise AudioProcessingError("Loudness could not be measured. The original download is kept.")
    loudness = json.loads(match.group())
    bands = {name: _finite(value) for name, value in re.findall(
        r"volumedetect@(bass|mid|high)[^\n]*mean_volume:\s*([-\w.]+)\s*dB", text)}
    integrated, peak = _finite(loudness.get("input_i")), _finite(loudness.get("input_tp"))
    return dict(codec=stream.get("codec_name", "unknown"), codec_profile=stream.get("profile", ""), sample_rate=int(stream.get("sample_rate") or 0),
                channels=channels, duration=duration,
                bit_depth=int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample") or 0),
                channel_layout=stream.get("channel_layout", ""),
                bitrate=int(stream.get("bit_rate") or probe.get("format", {}).get("bit_rate") or 0),
                integrated_lufs=integrated, true_peak_dbtp=peak,
                peak_headroom_db=-peak if peak is not None else None,
                plr_db=round(peak - integrated, 2) if peak is not None and integrated is not None else None,
                loudness_range_lu=_finite(loudness.get("input_lra")), bands_db=bands, measurement=loudness,
                **club_measurements(text, duration, channels))


def tonal_correction(measured: dict[str, Any]) -> dict[str, float]:
    bands = measured["bands_db"]
    middle = bands.get("mid")
    gains = {"bass": 0.0, "high": 0.0}
    if middle is None or middle < -60:
        return gains
    # Equal energy per octave is an explicit reference, not a mastering rule.
    # Apply only 35% of a broad imbalance and never more than 2 dB per shelf.
    for name, low, high in [("bass", 40, 200), ("high", 4000, 16000)]:
        level = bands.get(name)
        if level is None or level < -60:
            continue
        reference = 10 * math.log10(math.log2(high / low) / math.log2(4000 / 200))
        difference = reference - (level - middle)
        if abs(difference) > 3:
            gains[name] = round(max(-2.0, min(2.0, difference * 0.35)), 2)
    return gains


def _fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def encoded_audio_fingerprint(path: Path) -> str:
    """Hash audio payloads independently of title/artwork tag changes."""
    if path.suffix.casefold() == ".flac":
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            if handle.read(4) != b"fLaC":
                raise AudioProcessingError("The FLAC container is unreadable. The file is kept.")
            while True:
                header = handle.read(4)
                if len(header) != 4:
                    raise AudioProcessingError("The FLAC metadata is incomplete. The file is kept.")
                length = int.from_bytes(header[1:], "big")
                block = handle.read(length)
                if len(block) != length:
                    raise AudioProcessingError("The FLAC metadata is incomplete. The file is kept.")
                if (header[0] & 0x7f) == 0:
                    digest.update(block)  # STREAMINFO is audio identity, not an editable tag.
                if header[0] & 0x80:
                    break
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    digest = hashlib.sha256()
    found = False
    length = path.stat().st_size
    with path.open("rb") as handle:
        while handle.tell() < length:
            start = handle.tell()
            header = handle.read(8)
            if len(header) != 8:
                raise AudioProcessingError("The audio container is incomplete. The file is kept.")
            size, kind = struct.unpack(">I4s", header)
            header_size = 8
            if size == 1:
                extended = handle.read(8)
                if len(extended) != 8:
                    raise AudioProcessingError("The audio container is incomplete. The file is kept.")
                size = struct.unpack(">Q", extended)[0]; header_size = 16
            elif size == 0:
                size = length - start
            if size < header_size or start + size > length:
                raise AudioProcessingError("The audio container is damaged. The file is kept.")
            if kind == b"mdat":
                found = True
                remaining = size - header_size
                while remaining:
                    chunk = handle.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise AudioProcessingError("The audio stream is incomplete. The file is kept.")
                    digest.update(chunk); remaining -= len(chunk)
            else:
                handle.seek(start + size)
    if not found:
        raise AudioProcessingError("No encoded audio payload was found. The file is kept.")
    return digest.hexdigest()


def _private_directory(path: Path) -> None:
    if path.is_symlink():
        raise AudioProcessingError("The audio backup folder must not be a link.")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def _write_report(path: Path, result: dict[str, Any]) -> None:
    directory = path.parent / ".playlist-sync-audio"
    _private_directory(directory)
    identifier = result.get("report_id", result["source_sha256"])
    if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{64}", identifier):
        raise AudioProcessingError("The audio report identity is invalid.")
    destination = directory / (identifier + ".json")
    if destination.is_symlink():
        raise AudioProcessingError("The audio report path must not be a link.")
    descriptor, staged = tempfile.mkstemp(prefix=".report-", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staged, destination)
    finally:
        if os.path.exists(staged):
            os.unlink(staged)



def render_audio(source: Path, staged: Path, profile: str, target: float, ffmpeg: str, *,
                 stop: Path | None = None, repair: bool = False,
                 before: dict[str, Any] | None = None,
                 peak_ceiling: float = TRUE_PEAK_CEILING) -> dict[str, Any]:
    """Keep a compatible stream when possible and verify the decoded result."""
    before = before if before is not None else analyze_audio(source, ffmpeg=ffmpeg, target=target, stop=stop)
    check_only = profile == "original" and not repair
    silent = before["integrated_lufs"] is None or before["integrated_lufs"] < -60
    rate = before["sample_rate"]
    if rate not in AAC_RATES:
        rate = 48000 if rate % 48000 == 0 else 44100
    channels = min(before["channels"], 2)
    gains = tonal_correction(before) if profile == "balanced" and not silent else {"bass": 0.0, "high": 0.0}
    eq = ",".join(f"{name}=g={gain}:f={frequency}" for name, gain, frequency in
                  [("bass", gains["bass"], 160), ("treble", gains["high"], 5000)] if gain)
    prepared = analyze_audio(source, ffmpeg=ffmpeg, eq_filter=eq, target=target, stop=stop) if eq else before
    peak = prepared["true_peak_dbtp"]
    if not check_only and not silent and peak is None:
        raise AudioProcessingError("Source peak headroom could not be measured. The input is kept.")
    requested = 0.0 if silent or profile == "original" else target-prepared["integrated_lufs"]
    cap = peak_ceiling - 0.05 - peak if peak is not None else 0.0
    gain = 0.0 if check_only else min(requested, cap)
    attempts = 0
    compatible = (before["codec"] == "aac" and before["codec_profile"] == "LC"
                  and AAC_SOURCE_MIN_KBPS <= before["bitrate"] / 1000 <= AAC_SOURCE_MAX_KBPS
                  and before["sample_rate"] == rate and before["channels"] == channels)
    levels_met = check_only or (peak is not None and peak <= peak_ceiling and
                                (silent or abs(before["integrated_lufs"]-target) <= 0.8))
    if compatible and not eq and levels_met:
        if source.suffix.lower() == ".m4a":
            shutil.copyfile(source, staged)
        else:
            _run([_tool(ffmpeg, "ffmpeg"), "-v", "error", "-nostdin", "-y", "-i", str(source),
                  "-map", "0:a:0", "-map_metadata", "-1", "-c:a", "copy", str(staged)], stop=stop)
        after = analyze_audio(staged, ffmpeg=ffmpeg, target=target, stop=stop)
        gain = 0.0
    else:
        for attempt in range(8):
            graph = (eq+"," if eq else "") + f"volume={gain:.9f}dB"
            _run([_tool(ffmpeg, "ffmpeg"), "-hide_banner", "-nostats", "-nostdin", "-y", "-xerror",
                  "-threads", "2", "-i", str(source), "-map", "0:a:0", "-vn", "-map_metadata", "-1",
                  "-filter_threads", "1", "-af", graph, "-ar", str(rate), "-ac", str(channels),
                  "-c:a", "aac", "-profile:a", "aac_low", "-b:a", str(AAC_BITRATE), str(staged)],
                 timeout=max(120, before["duration"]*4), stop=stop)
            attempts = attempt+1
            after = analyze_audio(staged, ffmpeg=ffmpeg, target=target, stop=stop)
            if check_only:
                break
            level, actual_peak = after["integrated_lufs"], after["true_peak_dbtp"]
            if not silent and (level is None or actual_peak is None):
                raise AudioProcessingError("The finished audio levels could not be measured. The original is kept.")
            if actual_peak is not None and actual_peak > peak_ceiling:
                cap = min(cap, gain + peak_ceiling - actual_peak - 0.15)
                gain = cap
                continue
            if silent: break
            if profile != "original" and level > target+0.8:
                gain -= level-target
                continue
            if profile != "original" and level < target-0.8 and gain < cap-0.01:
                gain = min(cap, gain+target-level)
                continue
            break
        else:
            raise AudioProcessingError("The finished audio levels could not be verified. The original is kept.")
    if (after["codec"] != "aac" or after["codec_profile"] != "LC" or
            abs(after["duration"]-before["duration"]) > 0.15 or after["channels"] != channels or
            after["sample_rate"] != rate or not 0 < after["bitrate"] <= 320_000):
        raise AudioProcessingError("The AAC output format or timing could not be verified. The input is kept.")
    if not check_only and (
            (after["true_peak_dbtp"] is not None and after["true_peak_dbtp"] > peak_ceiling)
            or (not silent and (after["true_peak_dbtp"] is None or after["integrated_lufs"] is None
                               or profile != "original" and after["integrated_lufs"] > target+0.8))):
        raise AudioProcessingError("The finished audio exceeded its level limits. The original is kept.")
    return dict(output=after, eq_db=gains, normalization="none" if silent or check_only else "linear",
                processing_gain_db=gain, processing_gain_offset_db=0.0, peak_control="none",
                encoding_attempts=attempts, output_status="check_only" if check_only else "silent" if silent else
                "repair_only" if profile == "original" else "headroom_limited" if after["integrated_lufs"] < target-0.8 else "matched",
                processing_peak_ceiling_dbtp=peak_ceiling)

def process_audio(path: Path, profile: str = "loudness", target_lufs: float = LOUDNESS_TARGET,
                  ffmpeg: str = "ffmpeg", source_stream: dict[str, Any] | None = None,
                  download_metadata: dict[str, Any] | None = None, artwork: Path | None = None,
                  render_source: Path | None = None, repair_history: list[dict[str, Any]] | None = None,
                  stop: Path | None = None, on_waveform=None, *,
                  peak_ceiling: float = TRUE_PEAK_CEILING) -> dict[str, Any]:
    if profile not in {"balanced", "loudness", "original"} or not math.isfinite(target_lufs) or not -24 <= target_lufs <= -6 or not valid_peak_ceiling(peak_ceiling):
        raise ValueError("Choose a supported audio profile and loudness target.")
    path = Path(path).absolute()
    if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
        raise AudioProcessingError("Audio processing requires a regular downloaded file.")
    destination = path if path.suffix.casefold() == ".m4a" else path.with_suffix(".m4a")
    if destination != path:
        number = 2
        while destination.exists() or destination.is_symlink():
            destination = path.with_name(f"{path.stem} ({number}).m4a")
            number += 1
    directory = path.parent / ".playlist-sync-audio"
    _private_directory(directory)
    pending = directory / (hashlib.sha256(path.name.encode("utf-8")).hexdigest() + ".pending")
    if pending.is_symlink():
        raise AudioProcessingError("The audio processing record must not be a link.")
    pending.write_text(path.name, encoding="utf-8")
    target_pending = directory / (hashlib.sha256(destination.name.encode("utf-8")).hexdigest() + ".pending")
    if target_pending.is_symlink():
        raise AudioProcessingError("The destination processing record must not be a link.")
    target_pending.write_text(destination.name, encoding="utf-8")
    try:
        with DSP_CAPACITY:
            result = _process_audio(path, profile, target_lufs, ffmpeg, source_stream, destination,
                                    download_metadata, artwork, render_source, repair_history, stop, on_waveform, peak_ceiling)
    except Exception as error:
        if isinstance(error, (ValueError, InterruptedError)) or render_source is not None:
            pending.unlink(missing_ok=True)
            target_pending.unlink(missing_ok=True)
        raise
    pending.unlink(missing_ok=True)
    target_pending.unlink(missing_ok=True)
    return result


def _process_audio(path: Path, profile: str, target: float, ffmpeg: str,
                   source_stream: dict[str, Any] | None, destination: Path,
                   download_metadata: dict[str, Any] | None, artwork: Path | None,
                   render_source: Path | None = None, repair_history: list[dict[str, Any]] | None = None,
                   stop: Path | None = None, on_waveform=None,
                   peak_ceiling: float = TRUE_PEAK_CEILING) -> dict[str, Any]:
    publication_fingerprint = _fingerprint(path)
    try:
        tags, metadata_warnings = read_mp4_metadata(path, _tool(ffmpeg, "ffmpeg"))
        previous = json.loads(bytes(tags[MARKER][0]).decode()) if MARKER in tags else None
        if previous is not None and not isinstance(previous, dict):
            raise ValueError("Invalid processing record")
        if previous:
            identifier = previous.get("report_id", previous.get("source_sha256", ""))
            if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{64}", identifier):
                previous = None
            else:
                local = path.parent / ".playlist-sync-audio" / (identifier+".json")
                # Upstream originals can contain our tags. Only locally stored,
                # matching evidence can authorize reuse of prior processing.
                if not local.is_file() or local.is_symlink():
                    previous = None
                else:
                    record = json.loads(local.read_text())
                    if record.get("encoded_sha256") != previous.get("encoded_sha256"):
                        raise ValueError("Processing evidence does not match")
    except Exception as error:
        raise AudioProcessingError("The downloaded audio or processing record is unreadable. The file is kept.") from error
    if render_source is not None and previous is None:
        from audio_qc import read_report
        previous = read_report(path)
        if previous:
            expected = previous.get("output_audio_sha256")
            current = encoded_audio_fingerprint(path) if path.suffix.lower() in {".flac", ".m4a"} else _fingerprint(path)
            if not expected or current != expected:
                raise AudioProcessingError("The checked audio changed. Prepare a new repair candidate.")
    if render_source is None and previous and previous.get("encoded_sha256"):
        if encoded_audio_fingerprint(path) != previous["encoded_sha256"]:
            raise AudioProcessingError("The audio changed after its last check. Inspect this track before retrying.")
        if previous.get("pipeline") == PIPELINE_VERSION:
            if (previous.get("profile") != profile or previous.get("target_lufs") != target
                    or profile != "original" and previous.get("processing_peak_ceiling_dbtp") != peak_ceiling):
                raise ValueError("This track is already finished. Audio settings apply to future downloads.")
            return {**record, "status": "already_processed", "output_path": str(path)}
        raise ValueError("This track is already finished. Audio settings apply to future downloads.")
    if download_metadata or artwork:
        extra, extra_warnings = download_tags(download_metadata or {}, artwork, _tool(ffmpeg, "ffmpeg"))
        tags.update(extra)
        metadata_warnings.extend(extra_warnings)
    if previous and previous.get("output_status") == "check_only" and render_source is not None:
        from mutagen.mp4 import MP4Cover
        saved = previous.get("check_only_tags", {})
        tags.update({key: saved[key] for key in CHECK_ONLY_TAGS if key in saved})
        name = previous.get("artwork_file", "")
        cover = path.parent / ".playlist-sync-audio" / name
        if name and Path(name).name == name and cover.is_file() and not cover.is_symlink() and cover.stat().st_size < 8*1024*1024:
            data = cover.read_bytes()
            tags["covr"] = [MP4Cover(data, imageformat=MP4Cover.FORMAT_PNG if data.startswith(b"\x89PNG") else MP4Cover.FORMAT_JPEG)]
    source = path
    before = analyze_audio(source, ffmpeg=ffmpeg, target=target, stop=stop)
    source_stream = source_stream or (previous.get("source_stream", {}) if previous else {})
    digest = _fingerprint(source)
    warnings = metadata_warnings
    source_bitrate = _finite(source_stream.get("abr"))
    if source_bitrate and source_bitrate < 128:
        warnings.append(f"Selected source reports {source_bitrate:g} kbps; processing cannot restore lost detail.")
    elif not source_bitrate and before["bitrate"] and before["bitrate"] < 128000:
        warnings.append("Downloaded file has a low bitrate; source fidelity is not established by bitrate alone.")
    if before["sample_rate"] < 32000:
        warnings.append("Low source sample rate.")
    if before["channels"] == 1:
        warnings.append("Mono source.")
    if before["true_peak_dbtp"] is not None and before["true_peak_dbtp"] >= 0:
        warnings.append("Source peaks reach or exceed full scale; existing distortion may remain.")
    result = dict(pipeline=PIPELINE_VERSION, profile=profile, target_lufs=target,
                  source_sha256=digest, input=before, output=before, eq_db={"bass": 0.0, "high": 0.0},
                  warnings=warnings, status="analyzed", normalization="none", source_stream=source_stream,
                  output_path=str(destination))
    identity = {key: str((download_metadata or (previous or {}).get("source_identity", {})).get(key, ""))[:160] for key in ("id", "extractor_key")}
    report_id = (previous or {}).get("report_id") or hashlib.sha256((digest+"|"+(identity["extractor_key"]+":"+identity["id"] if identity["id"] else source.name)).encode()).hexdigest()
    if not isinstance(report_id, str) or not re.fullmatch(r"[a-f0-9]{64}", report_id):
        raise AudioProcessingError("The audio report identity is invalid. The current file is kept.")
    from audio_qc import scan_pcm, scan_pcm_isolated, source_audit, QC_VERSION
    diagnostics = scan_pcm_isolated if AUDIO_PROCESSING_SLOTS > 1 else scan_pcm
    result.update(qc_version=QC_VERSION, checked_at=datetime.now(timezone.utc).isoformat(), policy="constant-gain-aac-v2", source_file=source.name,
                  source_checked=True, report_id=report_id, source_identity=identity, source_quality=source_audit(source_stream, before),
                  source_diagnostics=diagnostics(source, before, _tool(ffmpeg, "ffmpeg"), stop=stop),
                  repair_history=repair_history if repair_history is not None else (previous or {}).get("repair_history", []))
    if on_waveform:
        on_waveform(result["source_diagnostics"].get("waveform", []))
    warnings.extend(result["source_quality"]["warnings"])
    if result["source_diagnostics"]["findings"]:
        warnings.append("Source diagnostics found passages for listening review; findings are experimental.")
    silent = before["integrated_lufs"] is None or before["integrated_lufs"] < -60
    if render_source is not None and previous:
        for key in ("input", "source_file", "source_sha256", "source_diagnostics", "source_quality"):
            if key in previous:
                result[key] = previous[key]
    work = Path(render_source) if render_source is not None else source
    required_space = math.ceil(before["duration"] * AAC_BITRATE / 8 * 1.2) + 16 * 1024 * 1024
    if shutil.disk_usage(path.parent).free < required_space:
        raise AudioProcessingError("Not enough free disk space for the finished song. Free space and retry.")
    with tempfile.TemporaryDirectory(prefix=".audio-finish-", dir=path.parent) as temporary:
        staged = Path(temporary) / "finished.m4a"
        result.update(render_audio(work, staged, profile, target, ffmpeg, stop=stop,
                                   repair=render_source is not None, before=before if work == source else None,
                                   peak_ceiling=peak_ceiling))
        after = result["output"]
        status = "analyzed" if result["output_status"] == "check_only" else "processed"
        result.update(status="silent" if silent else status, output_file=destination.name,
                      output_diagnostics=diagnostics(staged, after, _tool(ffmpeg, "ffmpeg"), stop=stop))
        if before["sample_rate"] != after["sample_rate"]:
            warnings.append(f"Audio was resampled to {after['sample_rate']} Hz for deck playback.")
        if before["channels"] != after["channels"]:
            warnings.append("Multichannel audio was mixed to stereo for deck playback.")
        if silent and result["output_status"] != "check_only":
            warnings.append("Unmeasurable or extremely quiet audio; loudness gain skipped, peak headroom still checked.")
        if result["output_status"] == "check_only" and after["true_peak_dbtp"] is not None and after["true_peak_dbtp"] >= 0:
            warnings.append("Output peaks reach or exceed full scale. Check only leaves loudness unchanged.")
        if result["output_status"] == "headroom_limited":
            warnings.append("Output is quieter than the requested target to preserve dynamics and peak headroom.")
        result["needs_review"] = bool(warnings or result["output_diagnostics"]["findings"])
        result.update(encoding_codec="aac", encoding_profile="LC", encoding_target_bitrate=AAC_BITRATE,
                      encoding_lossless=False, audio_stream_copied=result["encoding_attempts"] == 0)
        result["encoded_sha256"] = encoded_audio_fingerprint(staged)
        result["output_audio_sha256"] = result["encoded_sha256"]
        finished = {key: value for key, value in tags.items() if key != MARKER}
        if result["output_status"] != "check_only":
            finished = {key: value for key, value in finished.items() if not any(token in key.casefold() for token in
                        ("replaygain", "itunnorm", "r128_track_gain", "r128_album_gain"))}
            remove_playback_gain(staged)
        # Songs may be shared. Embed only relative source identity and measured
        # results, never the user's absolute library or backup paths.
        marker = {key: value for key, value in result.items() if key != "output_path"}
        finished[MARKER] = [json.dumps(marker, allow_nan=False).encode()]
        write_audio_metadata(staged, finished)
        with staged.open("rb+") as committed:
            os.fsync(committed.fileno())
        # Record first; a reporting/disk failure cannot publish an unchecked file.
        from audio_qc import cancelled
        with PUBLICATION_LOCK:
            cancelled(stop)
            if _fingerprint(path) != publication_fingerprint:
                raise AudioProcessingError("The library audio changed during processing. The current file is kept.")
            report_file = path.parent / ".playlist-sync-audio" / (result["report_id"]+".json")
            old_report = json.loads(report_file.read_text()) if report_file.is_file() and not report_file.is_symlink() else None
            try:
                _write_report(path, result)
                if destination != path and (destination.exists() or destination.is_symlink()):
                    raise AudioProcessingError("The finished song path became occupied. Retry the download.")
                os.replace(staged, destination)
                if destination != path:
                    try:
                        path.unlink()
                    except OSError:
                        destination.unlink()
                        raise
            except Exception:
                if old_report is not None: _write_report(path, old_report)
                elif report_file.is_file() and not report_file.is_symlink(): report_file.unlink()
                raise
    return result
