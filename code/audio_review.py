"""Stored QC details and explicitly reviewed, local-only repair candidates."""
from __future__ import annotations

import array
import base64
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import audio_processing as audio
from audio_metadata import read_mp4_metadata
from audio_qc import read_report, cancelled, source_audit
from content_dedup import AUDIO_SUFFIXES
from desktop_platform import atomic_json, playlist_directory


def locate(library: Path, playlists: list[dict[str, Any]], inventory: dict[str, Any], selection: dict[str, Any]) -> Path:
    playlist = next((p for p in playlists if p["id"] == selection.get("playlistID")), None)
    if playlist is None: raise ValueError("Choose an existing playlist.")
    directory = playlist_directory(library, playlist["name"])
    if selection.get("trackID"):
        row = next((r for r in inventory.get("playlists", {}).get(playlist["id"], {}).get("tracks", []) if r["id"] == selection["trackID"]), None)
        if not row or not row.get("localPath"): raise ValueError("This song has no identified local audio file.")
        path = library / row["localPath"]
    else:
        identifier = selection.get("reportID", "")
        if not re.fullmatch(r"[a-f0-9]{64}", str(identifier)): raise ValueError("Choose a current audio QC report.")
        path = None
        for item in directory.iterdir():
            if item.suffix.lower() not in AUDIO_SUFFIXES or item.name.startswith(".") or item.is_symlink() or not item.is_file(): continue
            try:
                report = read_report(item)
            except (ValueError, OSError, RuntimeError):
                continue
            if report and report.get("report_id", report.get("source_sha256")) == identifier:
                path = item; break
        if path is None: raise ValueError("The audio for this report is no longer present.")
    if path.is_symlink() or not path.is_file() or path.resolve().parent != directory.resolve():
        raise ValueError("Audio QC requires a regular file in the selected playlist folder.")
    return path



def catalog(directory: Path) -> dict[str, Any]:
    entries = []
    for item in sorted(directory.iterdir()):
        if item.name.startswith(".") or item.is_symlink() or not item.is_file() or item.suffix.lower() not in AUDIO_SUFFIXES: continue
        try:
            report = read_report(item)
            if report and report.get("qc_version") == 1:
                entries.append(dict(title=item.stem, reportID=report.get("report_id", report["source_sha256"]),
                                    outputStatus=report.get("output_status", "check_only"), needsReview=report.get("needs_review", False)))
        except (ValueError, OSError, RuntimeError):
            continue
    return dict(operation="catalog", report=dict(status="catalog", entries=entries,
                message="Stored reports for newly checked downloads. Older files remain unverified and are not scanned automatically."))

def scan_folder(directory: Path, ffmpeg: str, stop: Path) -> dict[str, Any]:
    """Measure local files without changing the media or creating repair candidates."""
    from content_dedup import iter_audio_files
    from audio_qc import scan_pcm_isolated

    directory = directory.resolve()
    entries = []
    for item in iter_audio_files(directory):
        cancelled(stop)
        title = item.relative_to(directory).as_posix()
        try:
            measured = audio.analyze_audio(item, ffmpeg, stop=stop)
            diagnostics = scan_pcm_isolated(item, measured, ffmpeg, stop)
            findings = diagnostics["findings"][:24]
            warnings = [f"{sum(diagnostics['counts'].values())} passages or channel conditions flagged for review."] if diagnostics["counts"] else []
            entries.append(dict(title=title, outputStatus="scanned", needsReview=bool(warnings),
                measurements=dict(profile="original", input=measured, output=measured, output_status="check_only",
                    processing_gain_db=0, source_diagnostics={**diagnostics, "findings": [
                        {**finding, "repairable": False} for finding in findings],
                        "omitted_findings": sum(diagnostics["counts"].values()) - len(findings)},
                    source_quality={"verification_scope": "Local file measurement. The original source stream is unknown."},
                    warnings=warnings)))
        except InterruptedError:
            raise
        except (OSError, RuntimeError, ValueError):
            entries.append(dict(title=title, outputStatus="unreadable", needsReview=True,
                                measurements=dict(status="legacy", message="The file could not be decoded completely.")))
    return dict(operation="scanFolder", report=dict(status="catalog", title=directory.name, entries=entries,
                message="Read-only scan of audio files in the selected folder and its subfolders."))


def details(path: Path) -> dict[str, Any]:
    report = read_report(path)
    if not report or report.get("qc_version") != 1:
        return dict(status="legacy", title=path.stem, message="Previously downloaded; current QC and source quality are unverified. Existing files are not scanned automatically.")
    digest = audio.encoded_audio_fingerprint(path) if path.suffix.lower() in {".flac", ".m4a"} else audio._fingerprint(path)
    if digest != report.get("output_audio_sha256"):
        raise ValueError("The audio changed after its last check. Its QC evidence is stale.")
    if report.get("source_stream") and report.get("input"):
        # Classify saved evidence with the current rules without rescanning audio.
        quality = source_audit(report["source_stream"], report["input"])
        previous_warnings = (report.get("source_quality") or {}).get("warnings", [])
        warnings = [warning for warning in report.get("warnings", []) if warning not in previous_warnings]
        report = {**report, "source_quality": quality, "warnings": [*warnings, *quality["warnings"]]}
    keys = ("checked_at", "qc_version", "policy", "profile", "target_lufs", "input", "output", "source_quality", "source_diagnostics", "output_diagnostics", "warnings", "repair_history", "output_status", "processing_gain_db", "processing_peak_ceiling_dbtp", "needs_review", "encoding_lossless", "eq_db", "source_sha256", "encoding_target_bitrate", "audio_stream_copied")
    repair_from_output = not (report.get("original_file") or report.get("original_path"))
    return {**{key: report.get(key) for key in keys}, "title": path.stem, "status": "checked",
            "repair_from_output": repair_from_output}


def original(path: Path, report: dict[str, Any]) -> Path:
    name = report.get("original_file") or Path(report.get("original_path", "")).name
    if not name:
        return path
    if Path(name).name != name: raise ValueError("The original source reference is invalid.")
    root = path.parent / ".playlist-sync-originals"
    source = root / name
    if root.is_symlink() or source.is_symlink() or not source.is_file() or audio._fingerprint(source) != report["source_sha256"]:
        raise ValueError("The original source is missing or changed. The current library file is kept.")
    return source


def repair_pcm(source: Path, findings: list[dict[str, Any]], work: Path, ffmpeg: str, stop: Path | None) -> Path:
    """Reconstruct selected channel intervals only, with 10 ms boundary blends."""
    before = audio.analyze_audio(source, ffmpeg=ffmpeg)
    rate, channels = before["sample_rate"], before["channels"]
    estimate = int(before["duration"]*rate*channels*4*2.5)+32*1024**2
    if shutil.disk_usage(work).free < estimate: raise ValueError("Not enough free space for the repair preview; library audio is unchanged.")
    raw = work / "repaired.pcm"
    wav = work / "repaired.wav"
    audio._run([ffmpeg, "-v", "error", "-nostdin", "-y", "-xerror", "-i", str(source), "-map", "0:a:0", "-c:a", "pcm_f32le", "-f", "f32le", str(raw)], timeout=max(120, before["duration"]*4))
    frame_count = raw.stat().st_size // (4*channels)
    for finding in sorted(findings, key=lambda item: (item["start"], item["channel"], item["kind"])):
        cancelled(stop)
        channel = finding["channel"]-1
        if not 0 <= channel < channels or finding["kind"] not in {"suspected_clipping", "click"}: raise ValueError("This finding does not support repair.")
        first = max(0, int((finding["start"]-0.055)*rate))
        last = min(frame_count, math.ceil((finding["end"]+0.055)*rate))
        if last <= first or (last-first)/rate > 30: raise ValueError("Select a repair passage shorter than 30 seconds.")
        filter_name = "adeclip" if finding["kind"] == "suspected_clipping" else "adeclick"
        command = [ffmpeg, "-v", "error", "-nostdin", "-xerror", "-i", str(source), "-ss", str(first/rate), "-t", str((last-first)/rate), "-map", "0:a:0", "-af", f"pan=mono|c0=c{channel},{filter_name}=method=save", "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1"]
        replacement = subprocess.run(command, capture_output=True, timeout=120,
                                     creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if replacement.returncode: raise ValueError("FFmpeg could not prepare this repair; the library file is unchanged.")
        samples = array.array("f"); samples.frombytes(replacement.stdout)
        if sys.byteorder != "little": samples.byteswap()
        if abs(len(samples)-(last-first)) > 1: raise ValueError("Repair timing did not match the selected passage.")
        count = min(len(samples), last-first)
        with raw.open("r+b") as handle:
            handle.seek(first*channels*4)
            values = array.array("f"); values.frombytes(handle.read(count*channels*4))
            if sys.byteorder != "little": values.byteswap()
            ramp = max(1, int(rate*0.01))
            for n in range(count):
                weight = min(1.0, n/ramp, (count-1-n)/ramp)
                i = n*channels+channel
                values[i] = values[i]*(1-weight)+samples[n]*weight
            if sys.byteorder != "little": values.byteswap()
            handle.seek(first*channels*4); handle.write(values.tobytes())
    cancelled(stop)
    layout = ["-channel_layout", before["channel_layout"]] if before.get("channel_layout") else []
    audio._run([ffmpeg, "-v", "error", "-nostdin", "-y", "-f", "f32le", "-ar", str(rate), "-ac", str(channels), *layout, "-i", str(raw), "-c:a", "pcm_f32le", str(wav)], timeout=max(120, before["duration"]*4))
    raw.unlink()
    return wav


def folder(path: Path, token: str | None = None) -> Path:
    root = path.parent / ".playlist-sync-repairs"
    audio._private_directory(root)
    token = token or uuid.uuid4().hex
    if not re.fullmatch(r"[a-f0-9]{32}", token): raise ValueError("Invalid repair candidate.")
    work = root/token
    if work.is_symlink(): raise ValueError("A repair directory cannot be a link.")
    return work


def validate(path: Path, token: str) -> tuple[Path, dict[str, Any], dict[str, Any]]:
    work = folder(path, token)
    manifest = work/"manifest.json"
    if manifest.is_symlink() or not manifest.is_file(): raise ValueError("This repair candidate is no longer available.")
    value = json.loads(manifest.read_text())
    report = read_report(path)
    if not report or report.get("source_sha256") != value.get("source_sha256") or audio._fingerprint(path) != value.get("current_sha256"):
        raise ValueError("The library file changed. Discard this candidate and prepare a new preview.")
    original(path, report)
    candidate = work / value.get("candidate_file", "candidate.flac")
    if candidate.name not in {"candidate.m4a", "candidate.flac"} or candidate.parent != work or candidate.is_symlink() or not candidate.is_file() or audio._fingerprint(candidate) != value.get("candidate_sha256"):
        raise ValueError("The repair candidate changed. Discard it and create another.")
    return work, value, report


def preview(path: Path, token: str, start: float, ffmpeg: str, stop: Path | None) -> dict[str, Any]:
    work, manifest, report = validate(path, token)
    candidate_path = work / manifest.get("candidate_file", "candidate.flac")
    duration = report["output"]["duration"]
    if not math.isfinite(start): raise ValueError("Choose a finite preview time.")
    start = max(0, min(start, max(0, duration-0.1)))
    # Measure the same stereo downmix used for audition, including its peaks.
    reference = audio.analyze_audio(path, ffmpeg=ffmpeg, eq_filter="aformat=channel_layouts=stereo")
    candidate = audio.analyze_audio(candidate_path, ffmpeg=ffmpeg, eq_filter="aformat=channel_layouts=stereo")
    levels = [m["integrated_lufs"] for m in (reference, candidate)]
    if any(v is None for v in levels): raise ValueError("Preview loudness could not be measured.")
    level = min(-20.0, *levels)
    for measured in (reference, candidate):
        if measured["true_peak_dbtp"] is not None:
            level = min(level, measured["integrated_lufs"]-measured["true_peak_dbtp"]-2)
    urls = []
    for source, measured in ((path, reference), (candidate_path, candidate)):
        cancelled(stop)
        command = [ffmpeg, "-v", "error", "-nostdin", "-i", str(source), "-ss", str(start), "-t", "8", "-map", "0:a:0", "-af", f"aformat=channel_layouts=stereo,volume={level-measured['integrated_lufs']:.9f}dB", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", "-f", "wav", "pipe:1"]
        result = subprocess.run(command, capture_output=True, timeout=90,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if result.returncode or len(result.stdout) > 1600000: raise ValueError("Audio preview could not be prepared.")
        urls.append("data:audio/wav;base64,"+base64.b64encode(result.stdout).decode("ascii"))
    return dict(token=token, current=urls[0], candidate=urls[1], start=start, duration=duration,
                preview_seconds=8, preview_lufs=level, message="Matched full-track loudness; stereo audition only. Repair benefit requires listening review.")


def handle(path: Path, request: dict[str, Any], ffmpeg: str, stop: Path | None = None) -> dict[str, Any]:
    operation = request.get("operation", "details")
    cancelled(stop)
    if operation == "details": return dict(operation=operation, report=details(path))
    if operation == "prepare":
        view = details(path)
        if view["status"] != "checked": raise ValueError("This file has no current QC findings to repair.")
        report = read_report(path)
        diagnostics = report["output_diagnostics"] if view["repair_from_output"] else report["source_diagnostics"]
        finding = next((f for f in diagnostics["findings"] if f["id"] == request.get("findingID") and f.get("repairable")), None)
        if not finding: raise ValueError("Choose a clipping or click finding from this report.")
        work = folder(path); audio._private_directory(work)
        try:
            history = list(report.get("repair_history") or [])
            if any(f["id"] == finding["id"] for f in history): raise ValueError("This finding already has an accepted repair.")
            history.append(finding)
            source = original(path, report)
            snapshot = audio._fingerprint(path)
            with audio.DSP_CAPACITY:
                wav = repair_pcm(source, [finding] if view["repair_from_output"] else history, work, ffmpeg, stop)
                audio.render_audio(wav, work/"candidate.m4a", report["profile"], report["target_lufs"],
                                   ffmpeg, stop=stop, repair=True,
                                   peak_ceiling=report.get("processing_peak_ceiling_dbtp") or audio.TRUE_PEAK_CEILING)
            cancelled(stop)
            if audio._fingerprint(path) != snapshot: raise ValueError("The library file changed during preview preparation.")
            atomic_json(work/"manifest.json", dict(source_sha256=report["source_sha256"], current_sha256=snapshot,
                candidate_file="candidate.m4a", candidate_sha256=audio._fingerprint(work/"candidate.m4a"), history=history, created=time.time()))
            wav.unlink(missing_ok=True)
            return dict(operation=operation, **preview(path, work.name, max(0, finding["start"]-2), ffmpeg, stop))
        except BaseException:
            shutil.rmtree(work); raise
    token = str(request.get("token", ""))
    if operation == "discard":
        work = folder(path, token)
        if work.is_dir(): shutil.rmtree(work)
        return dict(operation=operation, message="Repair candidate discarded. Library audio is unchanged.")
    work, manifest, report = validate(path, token)
    if operation == "preview":
        with audio.DSP_CAPACITY:
            return dict(operation=operation, **preview(path, token, float(request.get("start", 0)), ffmpeg, stop))
    if operation == "apply":
        if manifest.get("candidate_file") != "candidate.m4a":
            raise ValueError("Create a new preview to review the AAC repair before applying it.")
        with audio.DSP_CAPACITY:
            source = original(path, report)
            history = manifest["history"]
            wav = repair_pcm(source, history[-1:] if source == path else history, work, ffmpeg, stop)
        cancelled(stop)
        validate(path, token)
        result = audio.process_audio(path, profile=report["profile"], target_lufs=report["target_lufs"], ffmpeg=ffmpeg,
                                     render_source=wav, repair_history=manifest["history"], stop=stop,
                                     peak_ceiling=report.get("processing_peak_ceiling_dbtp") or audio.TRUE_PEAK_CEILING)
        shutil.rmtree(work)
        return dict(operation=operation, report=details(Path(result["output_path"])), message="Reviewed repair applied.")
    raise ValueError("Unknown audio QC action.")
