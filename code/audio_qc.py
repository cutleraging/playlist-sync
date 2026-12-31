"""Source evidence and conservative, warning-only PCM diagnostics.

These heuristics locate review candidates. They cannot certify fidelity or
separate intentional saturation from historical clipping in arbitrary music.
"""
from __future__ import annotations

import array
import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import threading
from pathlib import Path
from typing import Any

from download_settings import AAC_SOURCE_MIN_KBPS, AAC_SOURCE_MAX_KBPS

QC_VERSION = 1
RULES = dict(version=1, full_scale=1.0, plateau_delta=0.000001, plateau_min_samples=4,
             plateau_min_amplitude=0.05, plateau_edge_min=0.000125, click_amplitude=0.3, click_return=0.03,
             gap_amplitude=0.00001, gap_seconds=0.5, dc_offset=0.005,
             imbalance_db=12.0, correlation=-0.5, max_findings=200)
FORMAT_FIELDS = ("format_id", "acodec", "abr", "asr", "audio_channels", "format_note", "quality", "preference", "vcodec", "has_drm", "ext")
FORMATS_MARKER = "APP_SOURCE_FORMATS\t"
FORMATS_TEMPLATE = "before_dl:" + FORMATS_MARKER + "%(formats.:.{" + ",".join(FORMAT_FIELDS) + "})j"


def cancelled(stop: Path | None) -> None:
    if stop and stop.exists():
        raise InterruptedError("Audio review stopped. The library audio is unchanged.")


def sanitize_format(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    result = {}
    for key in FORMAT_FIELDS:
        item = value.get(key)
        if item is None:
            continue
        if key in {"abr", "asr", "audio_channels", "quality", "preference"}:
            if isinstance(item, (float, int)) and not isinstance(item, bool) and math.isfinite(item):
                result[key] = item
        elif key == "has_drm":
            result[key] = item is True
        elif isinstance(item, str) and len(item) <= 160 and "://" not in item and "\n" not in item:
            result[key] = item
    return result


def source_audit(selected: dict[str, Any], measured: dict[str, Any]) -> dict[str, Any]:
    chosen = sanitize_format(selected)
    formats = [sanitize_format(value) for value in selected.get("formats", []) if isinstance(value, dict)]
    formats = [value for value in formats if value.get("vcodec") == "none"
               and value.get("acodec") != "none" and not value.get("has_drm")]
    formats = formats[-128:]
    index = next((i for i, value in enumerate(formats) if value.get("format_id") == chosen.get("format_id")), None)
    higher = formats[index + 1:] if index is not None else []
    note = str(chosen.get("format_note", "")).strip().casefold()
    codec = measured.get("codec", "unknown")
    original = chosen.get("format_id") == "download" or "original" in note
    high_quality = note == "high" or any(word in note for word in ("premium", "high quality"))
    if original:
        tier = "original_download"
    elif high_quality:
        tier = "hq_stream"
    elif codec in {"aac", "opus", "mp3", "vorbis"}:
        tier = "standard_stream"
    else:
        tier = "quality_unverified"
    selection = "higher_ranked_listed" if higher else "highest_exposed_rank" if index is not None else "ranking_unverified"
    reason = ("Higher-ranked formats listed; access reason unknown." if higher else
              "No higher-ranked accessible format was established in this extraction session.")
    if selected.get("selection_policy") == "prefer_aac_256":
        if chosen.get("acodec") == "mp4a.40.2" and AAC_SOURCE_MIN_KBPS <= chosen.get("abr", 0) <= AAC_SOURCE_MAX_KBPS:
            selection = "preferred_aac_256"
            reason = "Selected a native stream near 256 kbps AAC-LC."
            higher = []
        else:
            selection = "source_fallback"
            reason = "A preferred AAC-LC stream was not selected. Used the best available fallback."
    warnings = []
    restricted = selected.get("access_restricted") is True
    if restricted: warnings.append("The service reported skipped or restricted formats. Higher-quality access was not established.")
    if tier == "standard_stream":
        warnings.append("A standard stream was selected. Higher account-specific quality was not established.")
    if tier == "quality_unverified":
        warnings.append("The source quality designation could not be verified.")
    if higher:
        warnings.append("A higher-ranked audio format was listed; its download availability was not verified.")
    return dict(selected=chosen, alternatives=formats, tier=tier, codec=codec,
                lossless_codec=codec in {"flac", "alac", "wavpack"} or str(codec).startswith("pcm_"),
                selection=selection, fallback=bool(higher) or selection == "source_fallback",
                access_restricted=restricted, reason=reason,
                warnings=warnings, verification_scope="Current extractor session only; no claim about inaccessible formats or master fidelity.")


def scan_pcm(path: Path, measured: dict[str, Any], ffmpeg: str, stop: Path | None = None, rules: dict[str, Any] | None = None) -> dict[str, Any]:
    """Stream native-rate, interleaved float PCM with state across chunk edges."""
    overrides = rules or {}
    if set(overrides)-set(RULES): raise ValueError("Unknown audio QC rule.")
    rules = {**RULES, **overrides}
    if rules["version"] != 1 or any(not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value) for value in rules.values()):
        raise ValueError("Invalid audio QC rules.")
    if not 1 <= rules["max_findings"] <= 2000 or not 2 <= rules["plateau_min_samples"] <= 1000 or rules["gap_seconds"] <= 0:
        raise ValueError("Audio QC rule limits are invalid.")
    rate, channels = measured["sample_rate"], measured["channels"]
    if not 1 <= channels <= 32 or rate <= 0:
        raise ValueError("Unsupported audio channel count or sample rate.")
    findings, totals = [], {}
    def add(kind: str, channel: int, start: int, end: int, evidence: str) -> None:
        totals[kind] = totals.get(kind, 0) + 1
        if len(findings) >= rules["max_findings"]:
            return
        identity = f'{kind}:{channel}:{start}:{end}'
        findings.append(dict(id=hashlib.sha256(identity.encode()).hexdigest()[:20], kind=kind,
                             channel=channel, start=round(start/rate, 6), end=round(end/rate, 6),
                             duration=round((end-start)/rate, 6), evidence=evidence,
                             suspected=True, repairable=kind in {"suspected_clipping", "click"}))
    states = [dict(sum=0.0, square=0.0, peak=0.0, overload=0, plateau=None, plateau_edge=0.0, over=None,
                   quiet=None, previous=0.0, older=0.0) for _ in range(channels)]
    frames, cross, carry = 0, 0.0, b""
    waveform = [0.0] * 64
    window = max(1, math.ceil(measured["duration"] * rate / len(waveform)))
    command = [ffmpeg, "-v", "error", "-nostdin", "-xerror", "-i", str(path), "-map", "0:a:0", "-vn", "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1"]
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        deadline = time.monotonic() + max(120, measured["duration"] * 4)
        finished = threading.Event()
        def watchdog() -> None:
            while not finished.wait(0.1):
                if time.monotonic() > deadline or stop and stop.exists():
                    try: process.kill()
                    except OSError: pass
                    return
        monitor = threading.Thread(target=watchdog, daemon=True)
        monitor.start()
        try:
            while True:
                cancelled(stop)
                if time.monotonic() > deadline:
                    raise TimeoutError("Audio diagnostics timed out.")
                data = process.stdout.read(32768 * channels * 4)
                if not data:
                    break
                data = carry + data
                complete = len(data) // (channels * 4) * (channels * 4)
                carry = data[complete:]
                values = array.array("f"); values.frombytes(data[:complete])
                if sys.byteorder != "little": values.byteswap()
                count = len(values) // channels
                # Reduce existing decoded frames into an amplitude envelope.
                offset = 0
                while offset < count:
                    index = min(len(waveform) - 1, (frames + offset) // window)
                    end = count if index == len(waveform) - 1 else min(count, (index + 1) * window - frames)
                    span = values[offset * channels:end * channels]
                    waveform[index] = max(waveform[index], -min(span), max(span))
                    offset = end
                if channels == 2:
                    cross += sum(a*b for a, b in zip(values[0::2], values[1::2]))
                for c, state in enumerate(states):
                    for offset, value in enumerate(values[c::channels]):
                        if not math.isfinite(value):
                            raise ValueError("The decoded audio contains non-finite samples.")
                        n = frames + offset
                        state["sum"] += value; state["square"] += value*value
                        state["peak"] = max(state["peak"], abs(value))
                        if abs(value) >= rules["full_scale"]:
                            state["overload"] += 1
                            if state["over"] is None: state["over"] = n
                        elif state["over"] is not None:
                            add("sample_overload", c+1, state["over"], n, "Decoded samples reach or exceed full scale; audibility is not established.")
                            state["over"] = None
                        flat = abs(value) >= rules["plateau_min_amplitude"] and abs(value-state["previous"]) <= rules["plateau_delta"]
                        if flat and state["plateau"] is None:
                            state["plateau"] = max(0, n-1)
                            state["plateau_edge"] = abs(state["previous"]-state["older"])
                        if not flat and state["plateau"] is not None:
                            if (n-state["plateau"] >= rules["plateau_min_samples"] and state["plateau_edge"] > rules["plateau_edge_min"] and abs(value-state["previous"]) > rules["plateau_edge_min"]):
                                add("suspected_clipping", c+1, state["plateau"], n, "Repeated near-equal elevated samples; intentional saturation can produce the same pattern.")
                            state["plateau"] = None
                        if n >= 2 and abs(state["previous"]-(state["older"]+value)/2) > rules["click_amplitude"] and abs(state["older"]-value) < rules["click_return"]:
                            add("click", c+1, n-1, n, "Isolated amplitude excursion with rapid return; percussion can be a false positive.")
                        if abs(value) < rules["gap_amplitude"]:
                            if state["quiet"] is None: state["quiet"] = n
                        elif state["quiet"] is not None:
                            if state["quiet"] > rate/10 and n-state["quiet"] >= rate*rules["gap_seconds"]:
                                add("gap", c+1, state["quiet"], n, "Near-silent internal passage; musical pauses are not automatically defects.")
                            state["quiet"] = None
                        state["older"], state["previous"] = state["previous"], value
                frames += count
            cancelled(stop)
            if process.wait(timeout=15) or carry or frames == 0 or abs(frames/rate-measured["duration"]) > 0.15:
                raise ValueError("Audio could not be decoded completely for diagnostics.")
        finally:
            finished.set()
            monitor.join(timeout=1)
            if process.poll() is None:
                process.kill(); process.wait()
            process.stdout.close()
    metrics = []
    for c, state in enumerate(states):
        for key, kind in (("over", "sample_overload"), ("plateau", "suspected_clipping")):
            start = state[key]
            if start is not None and (key == "over" or frames-start >= rules["plateau_min_samples"] and state["plateau_edge"] > rules["plateau_edge_min"]):
                add(kind, c+1, start, frames, "Run continues to the end of the decoded signal.")
        rms = math.sqrt(state["square"]/frames)
        dc = state["sum"]/frames
        metrics.append(dict(channel=c+1, dc_offset=dc, rms_dbfs=20*math.log10(max(rms, 1e-12)),
                            sample_peak_dbfs=20*math.log10(max(state["peak"], 1e-12)), overload_samples=state["overload"]))
        if abs(dc) >= rules["dc_offset"]:
            add("dc_offset", c+1, 0, frames, f"Mean amplitude offset is {dc:.5f}; correction requires separate review.")
    correlation = None
    if channels == 2 and all(s["square"] > 1e-12 for s in states):
        correlation = cross/math.sqrt(states[0]["square"]*states[1]["square"])
        if correlation < rules["correlation"]:
            add("mono_compatibility", 0, 0, frames, f"Stereo correlation {correlation:.3f}; inspect possible cancellation in mono.")
    if channels == 2 and max(m["rms_dbfs"] for m in metrics) > -50 and abs(metrics[0]["rms_dbfs"]-metrics[1]["rms_dbfs"]) > rules["imbalance_db"]:
        add("channel_imbalance", 0, 0, frames, "Persistent channel level difference exceeds 12 dB; placement may be intentional.")
    return dict(version=QC_VERSION, rules=rules, experimental=True, findings=findings, counts=totals,
                omitted_findings=max(0, sum(totals.values())-len(findings)), channels=metrics,
                correlation=correlation, decoded_frames=frames, waveform=[round(value, 4) for value in waveform],
                limitation="Heuristics can miss clipping after attenuation/encoding and can flag deliberate musical effects. No clipping detected is not proof of clean audio.")


def read_report(path: Path) -> dict[str, Any] | None:
    """Locate stored evidence only; opening a report never starts a library scan."""
    from audio_processing import MARKER, encoded_audio_fingerprint, _fingerprint
    directory = path.parent / ".playlist-sync-audio"
    if not directory.is_dir() or directory.is_symlink(): return None
    from mutagen import MutagenError
    from mutagen.flac import FLAC
    from mutagen.mp4 import MP4
    suffix = path.suffix.lower()
    try:
        if suffix == ".flac":
            values = FLAC(path).get(MARKER.rsplit(":", 1)[-1], [])
        elif suffix == ".m4a":
            values = MP4(path).get(MARKER, [])
        else:
            values = []
    except MutagenError as error:
        raise ValueError("The audio container could not be read.") from error
    marker = json.loads(values[0]) if values else {}
    if not isinstance(marker, dict): raise ValueError("Invalid audio QC record.")
    identifier = marker.get("report_id") or marker.get("source_sha256")
    candidates = [directory/(identifier+".json")] if isinstance(identifier, str) and len(identifier) == 64 and all(c in "0123456789abcdef" for c in identifier) else list(directory.glob("*.json"))
    records = []
    for report in candidates:
        if report.is_symlink() or not report.is_file(): continue
        try:
            value = json.loads(report.read_text(encoding="utf-8"))
            if isinstance(value, dict) and (marker or value.get("output_file") == path.name): records.append(value)
        except (ValueError, OSError):
            continue
    digest = None
    for value in records:
        if marker and value.get("source_sha256") == marker.get("source_sha256") and value.get("report_id") == marker.get("report_id"):
            return value
        if value.get("output_audio_sha256"):
            if digest is None: digest = encoded_audio_fingerprint(path) if path.suffix.lower() in {".flac", ".m4a"} else _fingerprint(path)
            if value["output_audio_sha256"] == digest: return value
    return None


def relocate_reports(pairs: list[tuple[Path, Path]]) -> None:
    """Keep check-only report lookup unambiguous after title-only renaming."""
    from audio_processing import _write_report
    directories: dict[Path, dict[str, Path]] = {}
    for source, target in pairs:
        directories.setdefault(source.parent / ".playlist-sync-audio", {})[source.name] = target
    for directory, destinations in directories.items():
        if not directory.is_dir() or directory.is_symlink(): continue
        for path in directory.glob("*.json"):
            if path.is_symlink(): continue
            try:
                value = json.loads(path.read_text())
            except (ValueError, OSError):
                continue
            target = destinations.get(value.get("output_file")) if isinstance(value, dict) else None
            if target is not None:
                value.update(output_file=target.name, output_path=str(target))
                _write_report(target, value)


def scan_pcm_isolated(path: Path, measured: dict[str, Any], ffmpeg: str,
                      stop: Path | None = None) -> dict[str, Any]:
    """Give the unchanged PCM loop its own interpreter and CPU time."""
    cancelled(stop)
    command = [sys.executable, "--audio-qc-scan"]
    if not getattr(sys, "frozen", False):
        command[1:1] = ["-B", str(Path(__file__).resolve())]
    payload = dict(path=str(path), measured=measured, ffmpeg=ffmpeg,
                   stop=str(stop) if stop else None)
    try:
        result = subprocess.run(
            command, input=json.dumps(payload), capture_output=True,
            encoding="utf-8", timeout=max(120, measured["duration"] * 4) + 20,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired as error:
        raise TimeoutError("Audio diagnostics timed out.") from error
    cancelled(stop)
    if result.returncode:
        raise ValueError("Audio diagnostics could not finish in the scan worker.")
    return json.loads(result.stdout)


def scan_worker() -> int:
    """Read one internal scan request and return its diagnostics."""
    request = json.load(sys.stdin)
    stop = Path(request["stop"]) if request["stop"] else None
    result = scan_pcm(Path(request["path"]), request["measured"], request["ffmpeg"], stop)
    print(json.dumps(result, allow_nan=False))
    return 0


if __name__ == "__main__" and sys.argv[1:] == ["--audio-qc-scan"]:
    raise SystemExit(scan_worker())
