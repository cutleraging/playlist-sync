#!/usr/bin/env python3
"""Run one playlist a track at a time for the desktop app.

The app uses this wrapper only for the actual download pass. The normal sync
runner still performs its flat-playlist deduplication preflight and all normal
finalization. A stop file is checked between tracks, so a current file can
finish before the next track is withheld.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import ExitStack
from concurrent.futures import ThreadPoolExecutor
from queue import SimpleQueue
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlparse

from soundcloud_quality import SOUNDCLOUD_QUALITY_TEMPLATE
from download_settings import MAX_DOWNLOAD_WORKERS
from download_concurrency import AdaptiveDownloadConcurrency
from download_artwork import ARTWORK_CACHE, ARTWORK_EXTENSIONS, DownloadArtwork
from sync_events import emit, write_line


NETWORK_FAILURE_MARKERS = (
    "failed to resolve",
    "temporary failure in name resolution",
    "nodename nor servname",
    "name or service not known",
    "network is unreachable",
    "connection timed out",
    "connection timeout",
    "timed out",
    "connection reset",
    "failed to establish a new connection",
    "max retries exceeded with url",
    "connection refused",
    "could not connect to server",
    "couldn't connect to server",
)

TRACK_CONTEXT = threading.local()
PROGRESS_PATTERN = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")


def run_capture(command: Sequence[str]) -> Tuple[int, str]:
    completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                               encoding="utf-8", errors="replace",
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    return completed.returncode, completed.stdout


def archive_keys(path: Optional[Path]) -> Set[Tuple[str, str]]:
    if not path or not path.is_file():
        return set()
    keys: Set[Tuple[str, str]] = set()
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            fields = line.strip().split(maxsplit=1)
            if len(fields) == 2:
                keys.add((fields[0].casefold(), fields[1]))
    return keys


def value_after(arguments: Sequence[str], option: str) -> Optional[str]:
    for index, argument in enumerate(arguments[:-1]):
        if argument == option:
            return arguments[index + 1]
    return None


def is_http_url(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(("http://", "https://"))


def entry_url(entry: Dict[str, Any]) -> str:
    for key in ("webpage_url", "original_url", "url"):
        value = entry.get(key)
        if is_http_url(value):
            return str(value)

    entry_id = str(entry.get("id") or "").strip()
    extractor = str(entry.get("ie_key") or entry.get("extractor_key") or "").casefold()
    if entry_id and "youtube" in extractor:
        return "https://www.youtube.com/watch?v=" + entry_id
    return ""


def metadata_command(real_bin: str, url: str, arguments: Sequence[str]) -> List[str]:
    command = [real_bin, "--flat-playlist", "--dump-single-json", "--no-warnings", "--yes-playlist"]
    if "--ignore-config" in arguments or os.environ.get("APP_NO_YTDLP_CONFIG") == "1":
        command.append("--ignore-config")
    passthrough = {"--proxy", "--user-agent", "--add-header", "--js-runtimes", "--remote-components", "--cookies", "--cookies-from-browser", "--socket-timeout", "--retries"}
    index = 0
    while index < len(arguments):
        token = arguments[index]
        if token in passthrough and index + 1 < len(arguments):
            command.extend((token, arguments[index + 1]))
            index += 2
            continue
        index += 1
    command.append(url)
    return command


def download_arguments(arguments: Sequence[str]) -> List[str]:
    # The final argument is the playlist URL. The normal runner constructs an
    # argv array, so options and user-provided values stay separate arguments.
    result = list(arguments[:-1])
    result = [arg for arg in result if arg != "--yes-playlist"]
    result.extend(("--no-playlist",))
    return result


def report_lines(text: str) -> None:
    for line in text.splitlines():
        print(line, flush=True)


def safe_error_message(message: str) -> str:
    """Keep useful failure text in the UI without signed links or credentials."""
    result = re.sub(r"https?://[^\s<>\"']+", "[link]", message, flags=re.IGNORECASE)
    result = re.sub(r"(?:authorization|cookie|set-cookie)\s*:\s*[^\r\n]+", "[credentials redacted]", result, flags=re.IGNORECASE)
    result = re.sub(r"\b(?:access_token|refresh_token|oauth_token|token|password|client_secret)\s*[=:]\s*[^\s,;]+", "[credential redacted]", result, flags=re.IGNORECASE)
    return result[:2000]


def playlist_error_message(output: str) -> str:
    normalized_output = output.casefold()
    if any(marker in normalized_output for marker in NETWORK_FAILURE_MARKERS):
        return "Could not reach the music service. Check your internet connection and try again."
    return "Could not read this playlist. Check the link and your account session in Accounts."


def recover_cached_artwork(arguments: Sequence[str], allowed_paths: Optional[Set[Path]] = None) -> int:
    """Finish files left behind by a failed thumbnail postprocessor.

    Run before archive skips: deduplication can recognize a tagged M4A even
    when artwork embedding failed. Preserve existing covers and audio streams.
    """
    template = value_after(arguments, "--output")
    if not template or "--embed-thumbnail" not in arguments:
        return 0
    directory = Path(template).expanduser().parent
    if not directory.is_dir():
        return 0
    from mutagen import MutagenError
    from audio_metadata import read_mp4_metadata, write_audio_metadata
    from mutagen.mp4 import MP4Cover

    ffmpeg = os.environ.get("FFMPEG_LOCATION", "ffmpeg")
    if Path(ffmpeg).is_dir():
        ffmpeg = str(Path(ffmpeg) / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg"))
    recovered = 0
    for audio_path in sorted(directory.iterdir()):
        if audio_path.suffix.casefold() not in {".m4a", ".flac"}:
            continue
        if allowed_paths is not None and audio_path.resolve() not in allowed_paths:
            continue
        if audio_path.name.startswith(".") or audio_path.is_symlink():
            continue
        # Only cached image/audio pairs are incomplete-postprocessing evidence.
        candidates = [directory / ARTWORK_CACHE / (audio_path.name + ext) for ext in ARTWORK_EXTENSIONS]
        candidates += [audio_path.with_suffix(ext) for ext in ARTWORK_EXTENSIONS]
        thumbnail = next((path for path in candidates if path.is_file() and not path.is_symlink()
                          and not path.parent.is_symlink() and path.stat().st_size), None)
        if thumbnail is None:
            continue
        try:
            audio, _ = read_mp4_metadata(audio_path, ffmpeg)
        except MutagenError:
            # A full disk can leave an invalid M4A beside its downloaded
            # source. Keep the partial file recoverable so yt-dlp can finish
            # conversion from that source on this pass without overwriting it.
            cached_source = next((audio_path.with_suffix(ext) for ext in (".webm", ".opus", ".mp3", ".ogg")
                                  if audio_path.with_suffix(ext).is_file() and audio_path.with_suffix(ext).stat().st_size), None)
            if cached_source is not None:
                backup_directory = directory / ".incomplete-downloads"
                backup_directory.mkdir(exist_ok=True)
                backup = backup_directory / audio_path.name
                suffix = 1
                while backup.exists():
                    backup = backup_directory / f"{audio_path.stem}.{suffix}{audio_path.suffix}"
                    suffix += 1
                audio_path.rename(backup)
                print(f"Preserved incomplete audio at {backup}; retrying its cached source.", flush=True)
            else:
                print(f"Unreadable cached audio needs another download: {audio_path.name}", flush=True)
            continue
        if audio.get("covr"):
            continue
        with tempfile.TemporaryDirectory(prefix=".artwork-recovery-", dir=directory) as temporary:
            work = Path(temporary)
            cover = work / "cover.png"
            result = subprocess.run(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-i", str(thumbnail),
                 "-frames:v", "1", str(cover)],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", check=False,
                encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            if result.returncode != 0:
                raise RuntimeError(f"Could not recover artwork for {audio_path.name}: {result.stdout.strip()}")
            staged = work / audio_path.name
            shutil.copy2(audio_path, staged)
            write_audio_metadata(staged, {"covr": [MP4Cover(cover.read_bytes(), imageformat=MP4Cover.FORMAT_PNG)]})
            staged.replace(audio_path)
        thumbnail.unlink()
        recovered += 1
        print(f"Recovered cached artwork: {audio_path.name}", flush=True)
    return recovered


@dataclass(frozen=True)
class TrackInfo:
    url: str
    title: str
    track_key: str
    archive_key: Optional[Tuple[str, str]]
    metadata: Dict[str, Any] = field(default_factory=dict)


def track_info(entry: Dict[str, Any], index: int) -> TrackInfo:
    from normalize_track_metadata import clean_song_name
    url = entry_url(entry)
    entry_id = str(entry.get("id") or "").strip()
    extractor = str(entry.get("ie_key") or entry.get("extractor_key") or "").casefold().removesuffix("ie")
    title = str(entry.get("title") or entry_id or "Unknown track")
    if os.environ.get("NORMALIZE_TRACK_METADATA", "1") == "1":
        title = clean_song_name(title)
    track_key = f"{extractor}:{entry_id}" if entry_id else (f"url:{url}" if url else f"index:{index}")
    archive_key = (extractor, entry_id) if entry_id else None
    metadata = dict(sourceID=entry_id, sourceURL=url, sourceTitle=str(entry.get("title") or ""),
                    sourceArtist=str(entry.get("artist") or entry.get("uploader") or entry.get("creator") or ""),
                    sourceDuration=entry.get("duration"))
    return TrackInfo(url=url, title=title, track_key=track_key, archive_key=archive_key, metadata=metadata)


def finish_track(
    playlist_name: str,
    track: TrackInfo,
    status: str,
    index: int,
    total: int,
    message: Optional[str] = None,
) -> None:
    details: Dict[str, Any] = {
        **track.metadata,
        "playlist": playlist_name,
        "trackKey": track.track_key,
        "title": track.title,
        "status": status,
        "index": index,
        "total": total,
    }
    if message:
        from download_failures import describe_error
        details["diagnostic"] = safe_error_message(message)
        details["message"] = describe_error(message)
    emit("trackFinished", **details)


def load_playlist_entries(
    real_bin: str,
    playlist_url: str,
    arguments: Sequence[str],
    playlist_name: str,
) -> Tuple[int, List[Dict[str, Any]]]:
    code, output = run_capture(metadata_command(real_bin, playlist_url, arguments))
    if code != 0:
        report_lines(output)
        print("Desktop sync could not read playlist entries; no tracks were started.", file=sys.stderr, flush=True)
        from download_failures import category, describe_error
        message = describe_error(output) if category(output) != "other" else playlist_error_message(output)
        emit("playlistError", playlist=playlist_name, message=message, diagnostic=safe_error_message(output))
        return code or 1, []

    try:
        playlist = json.loads(output)
    except json.JSONDecodeError:
        print("yt-dlp returned unreadable playlist metadata.", file=sys.stderr, flush=True)
        emit("playlistError", playlist=playlist_name, message=playlist_error_message(output))
        return 1, []

    entries = playlist.get("entries", []) if isinstance(playlist, dict) else []
    return 0, [entry for entry in entries if isinstance(entry, dict)]


def download_track(
    real_bin: str, arguments: Sequence[str],
    on_transfer_finished: Optional[Callable[[Optional[int], str], None]] = None,
    *, output: Callable[[str], None] | None = None,
) -> Tuple[int, str]:
    with DownloadArtwork(arguments) as artwork, ExitStack() as cleanup:
        artwork.context = getattr(TRACK_CONTEXT, "track", None) or {}
        if artwork.stop and artwork.directory and "--output" in artwork.arguments:
            if artwork.stop.exists():
                raise InterruptedError("Download stopped.")
            check_download_space(artwork.directory, artwork.stop)
            directory = cleanup.enter_context(tempfile.TemporaryDirectory(prefix=".playlist-sync-transfer-", dir=artwork.directory))
            position = artwork.arguments.index("--output") + 1
            artwork.arguments[position] = Path(artwork.arguments[position]).name
            artwork.arguments[:0] = ["--paths", f"home:{artwork.directory}", "--paths", f"temp:{directory}"]
            artwork.transfer_directory = Path(directory)
        result, message = (_download_track(real_bin, artwork, output=output) if output
                           else _download_track(real_bin, artwork))
        if on_transfer_finished:
            if artwork.transfer_throttle:
                on_transfer_finished(1, artwork.transfer_throttle)
            else:
                on_transfer_finished(result, message)
        return result, message


def check_download_space(directory: Path, stop: Path) -> None:
    for path, reserve in ((directory, 256), (Path(tempfile.gettempdir()), 64), (stop.parent, 64)):
        try:
            if shutil.disk_usage(path).free >= reserve * 1024**2:
                continue
            reason = f"{path} has less than {reserve} MiB available"
        except OSError:
            reason = f"the app could no longer check available space at {path}"
        # One worker reports the shared stop. Keep the first stop reason.
        try:
            with stop.open("x", encoding="utf-8") as handle:
                handle.write("disk-space\n")
            emit("libraryError", message=f"Downloads stopped because {reason}.")
        except FileExistsError:
            pass
        raise InterruptedError("Download stopped.")


def _download_track(real_bin: str, artwork: DownloadArtwork, *, output: Callable[[str], None] = write_line) -> Tuple[int, str]:
    isolated = bool(artwork.transfer_directory) and os.name != "nt"
    options = {"start_new_session": True} if isolated else {}
    process = subprocess.Popen(
        [real_bin, *artwork.arguments],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        **options,
    )
    finished = threading.Event()
    monitor = None
    if artwork.transfer_directory:
        def watch() -> None:
            while not finished.wait(0.15):
                try:
                    if not artwork.stop.exists():
                        check_download_space(artwork.directory, artwork.stop)
                        continue
                except OSError:
                    pass
                try:
                    if isolated:
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                except ProcessLookupError:
                    pass
                return
        monitor = threading.Thread(target=watch, daemon=True)
        monitor.start()
    error_line = ""
    session_rejected = False
    if process.stdout is not None:
        last_progress = 0.0
        try:
            for line in process.stdout:
                stripped = line.rstrip("\r\n")
                if (stripped.startswith("WARNING: [soundcloud]") and "provided authorization token is invalid" in stripped.casefold()) or (stripped.startswith("WARNING: [youtube]") and any(marker in stripped.casefold() for marker in ("cookies are no longer valid", "account cookies have expired", "account cookies are invalid"))):
                    # This warning occurs during extractor login, before any
                    # media request. A silent guest fallback can select lower
                    # quality than the user's original/Go+ entitlement.
                    session_rejected = True
                    service = "SoundCloud" if "[soundcloud]" in stripped else "YouTube"
                    error_line = f"ERROR: {service} rejected the account session. Sign in again in Account login and retry; public audio was not substituted."
                    output(error_line)
                    if process.poll() is None:
                        process.terminate()
                        try:
                            process.wait(timeout=2)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                    break
                lowered = stripped.casefold()
                if stripped.startswith(("WARNING:", "ERROR:")) and any(
                    marker in lowered for marker in ("http error 429", "too many requests", "rate limit")
                ):
                    artwork.transfer_throttle = stripped
                if artwork.consume(stripped):
                    continue
                if stripped.startswith("ERROR:"):
                    error_line = stripped
                match = PROGRESS_PATTERN.search(stripped)
                context = getattr(TRACK_CONTEXT, "track", None)
                if match and context:
                    percent = min(100.0, max(0.0, float(match.group(1))))
                    now = time.monotonic()
                    if percent == 100 or now - last_progress >= 0.25:
                        emit("trackProgress", **context, progress=percent)
                        last_progress = now
                output(stripped)
        finally:
            close = getattr(process.stdout, "close", None)
            if close:
                close()
    returncode = process.wait()
    finished.set()
    if monitor:
        monitor.join()
        if artwork.stop.exists() and returncode != 0:
            raise InterruptedError("Download stopped.")
    if session_rejected:
        returncode = 1
    artwork.finish(returncode)
    return returncode, error_line


def process_track(
    real_bin: str,
    arguments: Sequence[str],
    archive_path: Optional[Path],
    base_archive: Set[Tuple[str, str]],
    seen: Set[Tuple[str, str]],
    playlist_name: str,
    track: TrackInfo,
    index: int,
    total: int,
    on_failure: Optional[Callable[[TrackInfo, str], None]] = None,
    on_transfer_finished: Optional[Callable[[Optional[int], str], None]] = None,
) -> str:
    key = track.archive_key
    if not track.url:
        finish_track(playlist_name, track, "failed", index, total, "No direct track link was returned.")
        return "failed"
    if key and (key in base_archive or key in seen):
        finish_track(playlist_name, track, "skipped", index, total)
        return "skipped"
    if key:
        seen.add(key)

    emit("trackStarted", playlist=playlist_name, trackKey=track.track_key, title=track.title, index=index, total=total)
    host = (urlparse(track.url).hostname or "").lower()
    quality_arguments = ["--print", SOUNDCLOUD_QUALITY_TEMPLATE] if host == "soundcloud.com" or host.endswith(".soundcloud.com") else []
    TRACK_CONTEXT.track = dict(playlist=playlist_name, trackKey=track.track_key, title=track.title,
                              sourceURL=track.url)
    try:
        track_arguments = [*arguments, *quality_arguments, track.url]
        if on_transfer_finished is None:
            result, error_line = download_track(real_bin, track_arguments)
        else:
            result, error_line = download_track(real_bin, track_arguments, on_transfer_finished)
    finally:
        TRACK_CONTEXT.track = None
    updated_archive = archive_keys(archive_path)
    if result == 0 and key and key in updated_archive:
        status = "downloaded"
    elif result == 0 and key and key in base_archive:
        status = "skipped"
    elif result == 0 and not error_line:
        status = "downloaded"
    else:
        message = error_line or f"Downloader exited with status {result}."
        if on_failure is not None:
            on_failure(track, message)
        finish_track(
            playlist_name,
            track,
            "failed",
            index,
            total,
            message,
        )
        return "failed"

    finish_track(playlist_name, track, status, index, total)
    return status


def stop_requested(stop_file: Optional[Path], playlist_name: str, index: int, total: int) -> bool:
    if not stop_file or not stop_file.exists():
        return False
    emit("playlistStopped", playlist=playlist_name, index=index - 1, total=total)
    print("Desktop sync stopped after the current track.", flush=True)
    return True


def download_workers() -> int:
    try:
        workers = int(os.environ.get("APP_DOWNLOAD_WORKERS", "1"))
    except ValueError as error:
        raise ValueError(f"Choose between 1 and {MAX_DOWNLOAD_WORKERS} simultaneous downloads.") from error
    if not 1 <= workers <= MAX_DOWNLOAD_WORKERS:
        raise ValueError(f"Choose between 1 and {MAX_DOWNLOAD_WORKERS} simultaneous downloads.")
    return workers


def queue_priorities() -> dict[str, list[str]]:
    path = os.environ.get("APP_PRIORITY_FILE")
    if path:
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {}


def run_entries(
    real_bin: str, arguments: Sequence[str], archive_path: Optional[Path],
    entries: List[Dict[str, Any]], playlist_name: str, stop_file: Optional[Path],
    workers: int, on_failure: Optional[Callable[[TrackInfo, str, int], None]] = None,
    *, adaptive: Optional[bool] = None,
) -> Tuple[Dict[str, int], bool]:
    """Bound in-flight work, isolate worker writes, and drain cleanly on Stop.

    Playlist discovery/reuse/final normalization remain serial under the
    caller's library lock. Only independent track downloads run concurrently.
    No worker can append to another worker's archive. Only the coordinator
    publishes archive updates, and failed attempts never enter that archive.
    """
    if type(workers) is not int or not 1 <= workers <= MAX_DOWNLOAD_WORKERS:
        raise ValueError(f"Choose between 1 and {MAX_DOWNLOAD_WORKERS} simultaneous downloads.")
    if adaptive is None:
        mode = os.environ.get("APP_AUTO_DOWNLOAD_WORKERS", "0")
        if mode not in {"0", "1"}:
            raise ValueError("Choose automatic or fixed download concurrency.")
        adaptive = mode == "1"
    if type(adaptive) is not bool:
        raise ValueError("Choose automatic or fixed download concurrency.")
    controller = AdaptiveDownloadConcurrency(workers) if adaptive else None
    total = len(entries)
    base_archive = archive_keys(archive_path)
    seen: Set[str] = set()
    counts = {"downloaded": 0, "skipped": 0, "failed": 0}
    pending = list(reversed(list(enumerate(entries, start=1))))
    previous_priority: list[str] = []
    exhausted = False
    stopped = False
    audio_slots = 0
    if os.environ.get("APP_AUDIO_PROFILE"):
        from audio_processing import AUDIO_PROCESSING_SLOTS
        audio_slots = AUDIO_PROCESSING_SLOTS
    # A small ready queue keeps the finisher fed when downloads come in bursts.
    in_flight_limit = workers + 2 * audio_slots
    events = SimpleQueue()

    def progress() -> None:
        emit("queueProgress", playlist=playlist_name, completed=sum(counts.values()), total=total,
             downloadWorkers=controller.limit if controller else workers,
             maxDownloadWorkers=workers, adaptiveDownloads=adaptive,
             audioProcessingSlots=audio_slots, **counts)

    def download(index: int, track: TrackInfo, work: Path) -> Tuple[str, Path, List[str]]:
        worker_archive = work / f"{index}.txt"
        worker_args = list(arguments)
        if archive_path is not None:
            position = worker_args.index("--download-archive")
            worker_args[position + 1] = str(worker_archive)
        # The normalizer restores title-only final names after all workers
        # finish. IDs prevent same-title sources from racing before that step.
        if workers > 1 and "--output" in worker_args:
            position = worker_args.index("--output") + 1
            if "%(id)" not in Path(worker_args[position]).name:
                worker_args[position] = worker_args[position].replace(".%(ext)s", " [%(id)s].%(ext)s")
        failures: List[str] = []
        transfer_reported = False

        def transfer_finished(result: Optional[int], message: str) -> None:
            nonlocal transfer_reported
            transfer_reported = True
            events.put(("transfer", (result, message)))

        try:
            if workers > 1 and "--cookies" in worker_args:
                # yt-dlp saves its cookie jar on exit. Each parallel process
                # needs a private copy so it cannot truncate another's session.
                position = worker_args.index("--cookies") + 1
                worker_cookies = work / f"{index}.cookies.txt"
                shutil.copyfile(worker_args[position], worker_cookies)
                worker_cookies.chmod(0o600)
                worker_args[position] = str(worker_cookies)
            status = process_track(real_bin, worker_args, worker_archive, base_archive,
                                   set(), playlist_name, track, index, total,
                                   on_failure=lambda _track, message: failures.append(message),
                                   on_transfer_finished=transfer_finished)
        except InterruptedError:
            finish_track(playlist_name, track, "stopped", index, total)
            status = "stopped"
        except (OSError, RuntimeError, ValueError) as error:
            failures.append(str(error))
            finish_track(playlist_name, track, "failed", index, total, str(error))
            status = "failed"
        finally:
            if not transfer_reported:
                transfer_finished(None, "")
        return status, worker_archive, failures

    with tempfile.TemporaryDirectory(prefix="playlist-sync-queue-") as temporary:
        with ThreadPoolExecutor(max_workers=in_flight_limit, thread_name_prefix="playlist-song") as executor:
            active = {}
            transfers = 0
            progress()
            while active or not exhausted:
                if stop_file and stop_file.exists():
                    stopped = True
                    exhausted = True
                while (not exhausted and len(active) < in_flight_limit
                       and transfers < (controller.limit if controller else workers)):
                    if stop_file and stop_file.exists():
                        stopped = True
                        exhausted = True
                        break
                    if not pending:
                        exhausted = True
                        break
                    priority = queue_priorities().get(playlist_name, [])
                    if priority != previous_priority:
                        rank = {source_id: position for position, source_id in enumerate(priority)}
                        pending.sort(key=lambda item: (rank.get(str(item[1].get("id")), len(rank)), item[0]), reverse=True)
                        previous_priority = priority
                    index, entry = pending.pop()
                    track = track_info(entry, index)
                    if track.track_key in seen or (track.archive_key and track.archive_key in base_archive):
                        finish_track(playlist_name, track, "skipped", index, total)
                        counts["skipped"] += 1
                        progress()
                        continue
                    seen.add(track.track_key)
                    future = executor.submit(download, index, track, Path(temporary))
                    active[future] = (index, track)
                    transfers += 1
                    future.add_done_callback(lambda done: events.put(("finished", done)))
                if not active:
                    break
                event, payload = events.get()
                if event == "transfer":
                    saturated = transfers >= (controller.limit if controller else workers) and not exhausted
                    transfers -= 1
                    result, message = payload
                    if controller and result is not None:
                        previous_limit = controller.limit
                        controller.observe("downloaded" if result == 0 else "failed", message,
                                           saturated=saturated)
                        if controller.limit != previous_limit:
                            progress()
                    continue
                future = payload
                index, track = active.pop(future)
                status, worker_archive, failures = future.result()
                if status == "downloaded" and archive_path and worker_archive.is_file():
                    # Atomic replacement keeps the last accepted archive
                    # intact if writing a merged archive fails.
                    lines = set(archive_path.read_text(encoding="utf-8").splitlines()) if archive_path.is_file() else set()
                    lines.update(worker_archive.read_text(encoding="utf-8").splitlines())
                    archive_path.parent.mkdir(parents=True, exist_ok=True)
                    descriptor, staged = tempfile.mkstemp(prefix=".archive-", dir=archive_path.parent)
                    try:
                        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                            handle.write("".join(line + "\n" for line in sorted(lines) if line.strip()))
                            handle.flush()
                            os.fsync(handle.fileno())
                        os.replace(staged, archive_path)
                    finally:
                        if os.path.exists(staged):
                            os.unlink(staged)
                if status != "stopped":
                    counts[status] += 1
                if on_failure:
                    for message in failures:
                        on_failure(track, message, index)
                progress()
    if stopped:
        emit("playlistStopped", playlist=playlist_name, total=total, completed=sum(counts.values()))
    return counts, stopped


def main(argv: Sequence[str]) -> int:
    real_bin = os.environ.get("YT_DLP_REAL_BIN", "").strip()
    playlist_name = os.environ.get("APP_PLAYLIST_NAME", "").strip()
    stop_value = os.environ.get("SYNC_STOP_FILE", "")
    stop_file = Path(stop_value) if stop_value else None
    if not real_bin:
        print("Desktop runner is missing the yt-dlp executable path.", file=sys.stderr, flush=True)
        return 2
    if len(argv) < 2 or not is_http_url(argv[-1]) or "--audio-format" not in argv:
        return subprocess.call([real_bin, *argv[1:]])

    arguments = list(argv[1:])
    playlist_url = argv[-1]
    archive_value = value_after(arguments, "--download-archive")
    archive_path = Path(archive_value).expanduser() if archive_value else None
    try:
        recover_cached_artwork(arguments)
    except (OSError, RuntimeError, ValueError) as error:
        print(str(error), file=sys.stderr, flush=True)
        emit("playlistError", playlist=playlist_name, message=str(error))
        return 1
    code, entries = load_playlist_entries(real_bin, playlist_url, arguments, playlist_name)
    if code:
        return code

    total = len(entries)
    base_arguments = download_arguments(arguments)
    emit("playlistStart", playlist=playlist_name, total=total)
    counts, stopped = run_entries(real_bin, base_arguments, archive_path, entries,
                                  playlist_name, stop_file, download_workers())
    if stopped:
        return 130

    emit("playlistFinished", playlist=playlist_name, total=total, **counts)
    return 1 if counts["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
