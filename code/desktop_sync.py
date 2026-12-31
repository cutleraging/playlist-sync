"""Bash-free desktop sync orchestration, initially used by the Windows app.

Keep downloads in the proven one-track runner. Each invocation has isolated
environment/settings, per-library archives, and an OS lock around all writes.
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import json
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import app_playlist_runner as runner
import content_dedup
import drm_replacements
import normalize_track_metadata
import youtube_replacements
from desktop_platform import (archive_name, detect_service, exclusive_lock,
                              merge_archives, playlist_directory)


def download_arguments(playlist: dict[str, Any], library: Path, state: Path) -> list[str]:
    target = playlist_directory(library, playlist["name"])
    arguments = ["--ignore-config", "--yes-playlist", "--continue", "--no-overwrites",
                 "--format", "bestaudio/best", "--extract-audio", "--audio-format", "m4a",
                 "--audio-quality", "0", "--add-metadata", "--embed-thumbnail", "--newline",
                 # yt-dlp trims the entire absolute output stem, including
                 # directories. Limit the title in the template below instead.
                 "--windows-filenames", "--retries", "3",
                 "--fragment-retries", "3", "--socket-timeout", "20",
                 "--download-archive", str(state / ".playlist-archives" / playlist.get("archiveName", archive_name(playlist))),
                 "--output", str(target / "%(title).100s [%(id)s].%(ext)s")]
    for option, variable in (("--ffmpeg-location", "FFMPEG_LOCATION"), ("--js-runtimes", "YT_DLP_JS_RUNTIMES")):
        if os.environ.get(variable):
            arguments.extend((option, os.environ[variable]))
    if os.environ.get("APP_LIBRARY_JOB") == "1" and os.name != "nt":
        arguments.remove("--windows-filenames")
        arguments[arguments.index("--output") + 1] = str(target / "%(title)s [%(id)s].%(ext)s")
    prefix = "SOUNDCLOUD" if playlist["service"] == "SoundCloud" else "YOUTUBE"
    if os.environ.get("YT_DLP_PROXY"):
        arguments.extend(("--proxy", os.environ["YT_DLP_PROXY"]))
    arguments.extend(drm_replacements.service_cookie_options(prefix))
    if prefix == "SOUNDCLOUD" and os.environ.get("SOUNDCLOUD_AUTHORIZATION"):
        arguments.extend(("--add-header", "Authorization: " + os.environ["SOUNDCLOUD_AUTHORIZATION"]))
    arguments.append(playlist["url"])
    return arguments


def write_queue(path: Path, row: Sequence[Any]) -> None:
    with path.open("a", encoding="utf-8", newline="") as handle:
        csv.writer(handle, delimiter="\t").writerow(row)


def sync_playlist(playlist: dict[str, Any], library: Path, state: Path, run_dir: Path,
                  stop_file: Path | None) -> int:
    name, url = playlist["name"], playlist["url"]
    if playlist["service"] == "Spotify" and "selectedEntries" not in playlist:
        # Both desktop interfaces share catalog reads, conversion, and cache.
        import playlist_library
        stop = stop_file or run_dir / "unused-stop.flag"
        inventory = playlist_library.load_inventory(state)
        entries = playlist_library.combined_entries(playlist, library, state, stop)
        snapshot = playlist_library.update_membership(inventory["playlists"].get(playlist["id"], {}), entries, playlist)
        inventory["playlists"][playlist["id"]] = snapshot
        playlist_library.emit_inventory(state, inventory)
        selected, failed = playlist_library.convert_spotify([row["entry"] for row in snapshot["tracks"] if row["present"]],
            snapshot, playlist, inventory, state, stop)
        if stop.exists():
            return 130
        result = sync_playlist({**playlist, "selectedEntries": selected}, library, state, run_dir, stop_file)
        return result or (1 if failed else 0)
    arguments = download_arguments(playlist, library, state)
    target = playlist_directory(library, name)
    target.mkdir(parents=True, exist_ok=True)
    archive = Path(runner.value_after(arguments, "--download-archive"))
    archive.parent.mkdir(parents=True, exist_ok=True)
    real_bin = os.environ["YT_DLP_REAL_BIN"]
    scoped = "selectedEntries" in playlist
    code, entries = (0, playlist["selectedEntries"]) if scoped else runner.load_playlist_entries(real_bin, url, arguments, name)
    if code:
        return code
    if scoped and not entries:
        runner.emit("playlistStart", playlist=name, total=0)
        runner.emit("playlistFinished", playlist=name, total=0, downloaded=0, skipped=0, failed=0)
        return 0
    original_archive = archive
    if scoped:
        # Keep history intact. Only this job's selected identities may bypass
        # stale history after file reconciliation has established a missing file.
        archive = run_dir / (archive.stem + ".scoped.txt")
        keys = {runner.track_info(entry, index).archive_key for index, entry in enumerate(entries, 1)}
        lines = original_archive.read_text(encoding="utf-8").splitlines() if original_archive.is_file() else []
        archive.write_text("".join(line + "\n" for line in lines if tuple(line.split()) not in keys), encoding="utf-8")
        arguments[arguments.index("--download-archive") + 1] = str(archive)
    index = state / "content-index.json"
    content_dedup.write_records(index, content_dedup.build_records(library))
    entries_path = run_dir / (archive.stem + ".entries.jsonl")
    entries_path.write_text("".join(json.dumps(entry, ensure_ascii=False) + "\n" for entry in entries), encoding="utf-8")
    reused_archive = run_dir / (archive.stem + ".reused.txt")
    # Reuse only matching source identities; playlist archives remain independent.
    reuse_result = content_dedup.prepare_command(argparse.Namespace(
        root=library, index=index, entries=entries_path, target_dir=target,
        service="soundcloud" if playlist["service"] == "SoundCloud" else "youtube",
        playlist=name, output_plan=run_dir / (archive.stem + ".plan.jsonl"),
        archive_out=reused_archive, log=run_dir / (archive.stem + ".dedup.tsv")))
    if reuse_result:
        runner.emit("playlistError", playlist=name, message="Some local files could not be reused; downloads will be attempted.")
    merge_archives(archive, reused_archive)
    def selected_paths() -> set[Path]:
        keys = {key for entry in entries for key in content_dedup._entry_keys(entry, playlist["service"])}
        ids = {str(entry.get("id") or "") for entry in entries} - {""}
        paths = set()
        for path in target.iterdir():
            if path.suffix.casefold() not in {".m4a", ".flac"}:
                continue
            if path.is_symlink() or path.name.startswith("._"):
                continue
            if keys.intersection(content_dedup._tag_data(path)[2]) or any(f"[{identifier}]" in path.stem for identifier in ids):
                paths.add(path.resolve())
        return paths
    runner.recover_cached_artwork(arguments, selected_paths() if scoped else None)
    total = len(entries)
    runner.emit("playlistStart", playlist=name, total=total)
    def failed(failed_track: runner.TrackInfo, message: str, number: int) -> None:
        entry = entries[number - 1]
        write_queue(run_dir / "errors.tsv", (name, entry.get("title") or failed_track.title, failed_track.url, message))
        write_queue(run_dir / "error_log.txt", (name, entry.get("title") or failed_track.title, failed_track.url, message))
        lowered = message.casefold()
        # Network/account failures need retry or reconnection, not a replacement.
        if playlist["service"] == "SoundCloud" and "drm" in lowered:
            write_queue(run_dir / "drm_protected.tsv", (name, entry.get("id", ""), url,
                        entry.get("title", ""), entry.get("uploader", ""), entry.get("duration", "")))
        elif playlist["service"] != "SoundCloud" and any(marker in lowered for marker in
                ("video unavailable", "private video", "removed", "not available", "copyright", "geo", "blocked")):
            write_queue(run_dir / "youtube_unavailable.txt", (name, failed_track.title, failed_track.url, url, message))
    counts, stopped = runner.run_entries(real_bin, runner.download_arguments(arguments), archive,
                                         entries, name, stop_file, runner.download_workers(), failed)
    if any(entry.get("spotify_track_id") for entry in entries):
        import spotify_catalog
        spotify_catalog.apply_metadata(target, entries)
    # Apply only within this playlist. The normalizer writes its usual manifest.
    normalization_arguments = ["--root", str(target), "--apply", "--quiet",
                               "--report-dir", str(run_dir / (archive.stem + ".normalization"))]
    for entry in entries:
        if entry.get("id"):
            # YouTube IDs can start with '-'. Keep them attached to the option
            # so argparse cannot interpret a valid identity as another flag.
            normalization_arguments.append("--source-id=" + str(entry["id"]))
    paths = selected_paths() if scoped else None
    if paths:
        for path in sorted(paths):
            normalization_arguments.extend(("--file", str(path)))
    result = normalize_track_metadata.main(normalization_arguments) if os.environ.get("NORMALIZE_TRACK_METADATA", "1") == "1" and (not scoped or paths) else 0
    if result:
        runner.emit("playlistError", playlist=name, message="Some metadata could not be finalized. See the run report.")
    merge_archives(state / "logs" / "archive.txt", archive)
    if scoped:
        merge_archives(original_archive, archive)
    if stopped:
        return 130
    runner.emit("playlistFinished", playlist=name, total=total, **counts)
    return 1 if counts["failed"] or result else 0


def discover_replacements(run_dir: Path, stop_file: Path | None) -> None:
    for module, queue in ((drm_replacements, "drm_protected.tsv"),
                          (youtube_replacements, "youtube_unavailable.txt")):
        if stop_file and stop_file.exists():
            return
        if (run_dir / queue).is_file():
            runner.emit("phase", message="Finding replacement candidates for review…")
            result = module.main(["discover", "--run-dir", str(run_dir), "--yt-dlp",
                                  os.environ["YT_DLP_REAL_BIN"], "--timeout-seconds", "25",
                                  "--search-results", "3"])
            if result:
                runner.emit("notice", message="Some replacement searches could not finish. Run again to retry.")


@contextlib.contextmanager
def watch_library_space(library: Path, stop: Path | None):
    # Monitor the destination during conversion and reuse as well as transfer.
    if not stop or os.environ.get("APP_IMMEDIATE_STOP") != "1":
        yield
        return
    finished = threading.Event()

    def watch() -> None:
        while not stop.exists() and not finished.is_set():
            try:
                runner.check_download_space(library, stop)
            except OSError:
                return
            finished.wait(0.2)

    monitor = threading.Thread(target=watch, daemon=True)
    monitor.start()
    try:
        yield
    finally:
        finished.set()
        monitor.join()


def sync(playlists: list[dict[str, Any]], library: Path, state: Path, stop_file: Path | None) -> int:
    if not library.is_dir():
        raise ValueError("Choose an existing music folder before syncing.")
    # Legacy Windows jobs discover each source directly. Library jobs already
    # contain source-scoped entries and must not be expanded a second time.
    playlists = [dict(playlist, **source) for playlist in playlists
                 for source in (playlist.get("sources") if "selectedEntries" not in playlist else None)
                 or [{"url": playlist["url"], "service": playlist["service"]}]]
    for playlist in playlists:
        playlist_directory(library, playlist["name"])
        if detect_service(playlist["url"]) != playlist["service"]:
            raise ValueError("The source service does not match its playlist link.")
    legacy_lock = drm_replacements.DirectoryLock(library / ".sync.lockdir", 1) if os.environ.get("APP_LIBRARY_JOB") == "1" else contextlib.nullcontext()
    with exclusive_lock(library / ".playlist-sync.lock"), legacy_lock, watch_library_space(library, stop_file):
        run_dir = state / "logs" / "runs" / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid.uuid4().hex[:12])
        run_dir.mkdir(parents=True)
        (run_dir.parent / "latest_run.txt").write_text(str(run_dir), encoding="utf-8")
        (run_dir / "errors.tsv").touch()
        os.environ.update(TARGET_DIRECTORY=str(library), LOG_DIRECTORY=str(state / "logs"),
                          APP_NO_YTDLP_CONFIG="1", REQUIRE_EXPLICIT_APPROVAL="1",
                          OUTPUT_TEMPLATE="%(title)s.%(ext)s")
        codes = []
        pending = list(playlists)
        while pending:
            if stop_file and stop_file.exists():
                return 130
            priorities = runner.queue_priorities()
            position = next((i for i, item in enumerate(pending) if item["name"] in priorities), 0)
            playlist = pending.pop(position)
            code = sync_playlist(playlist, library, state, run_dir, stop_file)
            codes.append(code)
            if code == 130:
                return 130
        if os.environ.get("APP_LIBRARY_JOB") != "1":
            discover_replacements(run_dir, stop_file)
        return 1 if any(codes) else 0


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", type=Path, required=True)
    args = parser.parse_args(arguments)
    job = json.loads(args.job.read_text(encoding="utf-8"))
    try:
        return sync(job["playlists"], Path(job["library"]), Path(job["state"]), Path(job["stop"]))
    except (OSError, ValueError, RuntimeError) as error:
        runner.emit("playlistError", playlist="", message=str(error))
        return 1
