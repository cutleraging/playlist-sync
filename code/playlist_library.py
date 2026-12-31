"""Library-specific song inventories and read-only source playlist checks.

Only explicit download jobs call desktop_sync. Metadata checks never enter its
media, reuse, recovery, normalization, or archive-writing paths.
"""
from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from mutagen import MutagenError
from typing import Any

import app_playlist_runner as runner
import content_dedup
import desktop_sync
import spotify_catalog
from desktop_platform import atomic_json, exclusive_lock, playlist_directory

VERSION = 1
CHECK_TIMEOUT = 180


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_inventory(state: Path) -> dict[str, Any]:
    path = state / "playlist-library.json"
    if not path.exists():
        return {"version": VERSION, "playlists": {}, "files": {}}
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("version") != VERSION or not isinstance(value.get("playlists"), dict):
        raise ValueError("This song inventory needs a newer app. Your music has not changed.")
    return value


def source_keys(entry: dict[str, Any], service: str) -> list[str]:
    return content_dedup._entry_keys(entry, service)


def source_matches(track: dict[str, Any], review: dict[str, Any]) -> bool:
    if review.get("trackID") == track["id"]:
        return True
    identifier = str(review.get("sourceID") or "")
    return bool(identifier and identifier == track.get("sourceID")) or bool(
        set(track.get("keys", [])).intersection(content_dedup.source_keys(urls=[review.get("originalURL", "")]))
    )


def _metadata_json(command: list[str], stop: Path, deadline: float) -> dict[str, Any]:
    # Files avoid pipe deadlock for large playlists and keep credentials out of
    # UI/log messages. Cancellation is checked while the downloader runs.
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdout=output, stderr=errors)
        try:
            while process.poll() is None:
                if stop.exists():
                    raise InterruptedError("Update check canceled. The previous song list is kept.")
                if time.monotonic() >= deadline:
                    raise TimeoutError("This playlist check timed out. The previous song list is kept.")
                time.sleep(0.1)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        errors.seek(0)
        diagnostic = errors.read().decode("utf-8", errors="replace")
        if process.returncode or "ERROR:" in diagnostic:
            raise ValueError(runner.playlist_error_message(diagnostic))
        output.seek(0)
        value = json.load(output)
    if not isinstance(value, dict):
        raise ValueError("The service returned unreadable playlist metadata. The previous list is kept.")
    return value


def playlist_sources(playlist: dict[str, Any]) -> list[dict[str, str]]:
    sources = playlist.get("sources") or [{"url": playlist["url"], "service": playlist["service"]}]
    if not isinstance(sources, list) or not 1 <= len(sources) <= 50:
        raise ValueError("Use between 1 and 50 playlist links.")
    from desktop_platform import detect_service
    result = []
    for source in sources:
        if detect_service(source["url"]) != source["service"]:
            raise ValueError("The source service does not match its playlist link.")
        if source not in result:
            result.append({"url": source["url"], "service": source["service"]})
    return result


def combined_entries(playlist: dict[str, Any], library: Path, state: Path, stop: Path) -> list[dict[str, Any]]:
    entries, seen = [], set()
    for source in playlist_sources(playlist):
        for entry in metadata_entries({**playlist, **source}, library, state, stop):
            keys = source_keys(entry, source["service"])
            # Merge overlap across sources; anonymous unavailable rows stay distinct.
            if keys and seen.intersection(keys):
                continue
            seen.update(keys)
            entries.append({**entry, "_playlistURL": source["url"], "_playlistService": source["service"]})
    return entries


def metadata_entries(playlist: dict[str, Any], library: Path, state: Path,
                     stop: Path, timeout: float = CHECK_TIMEOUT) -> list[dict[str, Any]]:
    if playlist["service"] == "Spotify":
        value = _metadata_json(spotify_catalog.helper_command("--playlist-url", playlist["url"]),
                               stop, time.monotonic() + timeout)
        entries = value.get("entries")
        if not isinstance(entries, list) or value.get("playlist_count") != len(entries) or any(not isinstance(item, dict) for item in entries):
            raise ValueError("Spotify returned an incomplete playlist. The previous song list is kept.")
        return entries
    arguments = desktop_sync.download_arguments(playlist, library, state)
    from download_settings import managed_download_arguments
    arguments = managed_download_arguments(arguments)
    command = runner.metadata_command(os.environ["YT_DLP_REAL_BIN"], playlist["url"], arguments)
    command[1:1] = ["--skip-download", "--ignore-config"]
    deadline = time.monotonic() + timeout
    value = _metadata_json(command, stop, deadline)
    entries = value.get("entries")
    if not isinstance(entries, list) or any(not isinstance(item, dict) for item in entries):
        raise ValueError("The service returned an incomplete playlist. The previous song list is kept.")
    count = value.get("playlist_count")
    if isinstance(count, int) and count != len(entries):
        raise ValueError("The service returned only part of this playlist. The previous song list is kept.")
    if playlist["service"] == "SoundCloud" and entries:
        # Keep enrichment inside the same deadline/cancellation boundary. The
        # helper uses the existing account and request options for API metadata
        # only; it cannot enumerate formats, download media, or write archives.
        with tempfile.TemporaryDirectory(prefix="playlist-metadata-") as temporary:
            payload = Path(temporary) / "entries.json"
            payload.write_text(json.dumps(entries), encoding="utf-8")
            helper = Path(__file__).with_name("source_metadata.py")
            value = _metadata_json([sys.executable, "-B", str(helper), "--input", str(payload),
                                    "--", *command[1:]], stop, deadline)
            enriched = value.get("entries")
            if not isinstance(enriched, list) or len(enriched) != len(entries) or any(
                    not isinstance(item, dict) or item.get("id") != original.get("id")
                    for original, item in zip(entries, enriched)):
                raise ValueError("The service returned conflicting song metadata. The previous list is kept.")
            entries = enriched
    if stop.exists():
        raise InterruptedError("Update check canceled. The previous song list is kept.")
    return entries


def update_membership(previous: dict[str, Any], entries: list[dict[str, Any]],
                      playlist: dict[str, Any]) -> dict[str, Any]:
    same_source = previous.get("url") == playlist["url"] or bool(previous.get("sources"))
    old = {row["id"]: row for row in previous.get("tracks", [])} if same_source else {}
    occurrences: dict[str, int] = {}
    tracks = []
    for index, entry in enumerate(entries):
        # Retain only fields needed by the source downloader. Headers and
        # extractor runtime data must never enter persistent inventory state.
        entry = {key: entry[key] for key in ("id", "title", "webpage_url", "original_url", "url", "ie_key", "extractor_key", "artist", "uploader", "creator", "duration", "availability", "thumbnail", "thumbnails", "_playlistURL", "_playlistService", "spotify_track_id", "spotify_url", "album", "explicit", "spotify_issue", "isrcs", "isrc_source") if key in entry}
        entry_service = entry.get("_playlistService", playlist["service"])
        service = "Spotify" if entry_service == "Spotify" else "Soundcloud" if entry_service == "SoundCloud" else "Youtube"
        entry.setdefault("ie_key", service)
        keys = source_keys(entry, entry_service)
        # Anonymous placeholders cannot safely be correlated across checks.
        key = keys[0] if keys else "unknown:" + uuid.uuid4().hex
        occurrences[key] = occurrences.get(key, 0) + 1
        identity = key + "#" + str(occurrences[key])
        prior = old.get(identity, {})
        if entry_service == "Spotify":
            cached = prior.get("entry", {}).get("youtube_match")
            if cached and cached.get("match_fingerprint") == spotify_catalog.fingerprint(entry):
                entry["youtube_match"] = cached
                entry["candidate_url"] = cached["webpage_url"]
                keys = source_keys(entry, entry_service)
        image = entry.get("thumbnail") or next((item.get("url") for item in reversed(entry.get("thumbnails") or []) if isinstance(item, dict) and item.get("url")), "")
        url = runner.entry_url(entry)
        source_title = str(entry.get("title") or "")
        unavailable = source_title.casefold() in {"[private video]", "[deleted video]", "[unavailable video]"} or not url or entry.get("availability") in {"unavailable", "private", "needs_auth", "drm"}
        row = {**prior, "id": identity, "key": key, "keys": keys,
               "sourceID": str(entry.get("id") or ""), "url": url,
               "title": source_title or ("Unavailable track · " + str(entry.get("id") or index + 1)),
               "artist": str(entry.get("artist") or entry.get("uploader") or entry.get("creator") or ""),
               "artworkURL": image if str(image).startswith("https://") else "", "duration": entry.get("duration"),
               "entry": entry, "present": True,
               "matchMethod": entry.get("youtube_match", {}).get("match_method", ""),
               "matchISRCs": entry.get("youtube_match", {}).get("matched_isrcs", []),
               "matchEvidenceURL": entry.get("youtube_match", {}).get("evidence_url", ""),
               "isNew": bool(prior.get("isNew") or (same_source and previous.get("checkedAt") and not prior)),
               "sourceIssue": entry.get("spotify_issue") or ("The source lists this song as unavailable." if unavailable else "")}
        tracks.append(row)
    current = {row["id"] for row in tracks}
    # Retain historical rows; reconciliation below keeps removed downloads in
    # their own group and never deletes music when membership changes.
    historical = {row["id"]: row for row in previous.get("tracks", [])}
    for identity, row in historical.items():
        if identity not in current:
            if not row.get("keys") and not row.get("localPath") and not row.get("reviewIDs"):
                continue
            tracks.append({**row, "present": False})
    return {"url": playlist["url"], "sources": playlist.get("sources"), "tracks": tracks, "checkedAt": now(), "checkError": ""}


def local_records(library: Path, previous: dict[str, Any]) -> dict[str, Any]:
    records = {}
    for path in content_dedup.iter_audio_files(library):
        stat = path.stat()
        if stat.st_size == 0:
            continue
        relative = path.relative_to(library.resolve()).as_posix()
        signature = [stat.st_size, stat.st_mtime_ns]
        old = previous.get(relative, {})
        if old.get("signature") == signature and "duration" in old:
            records[relative] = old
            continue
        title, artist, keys = content_dedup._tag_data(path)
        from mutagen import File, MutagenError
        try:
            duration = getattr(getattr(File(path), "info", None), "length", None)
        except (OSError, MutagenError, ValueError):
            duration = None
        warning = ""
        measured = {}
        from audio_qc import read_report
        try:
            measured = read_report(path) or {}
            warning = runner.safe_error_message("; ".join(str(item) for item in measured.get("warnings", []))) if measured.get("warnings") else ""
        except (OSError, ValueError, RuntimeError):
            pass
        records[relative] = {"signature": signature, "keys": keys, "title": title, "artist": artist, "duration": duration, "audioWarning": warning, "qcVersion": measured.get("qc_version", 0), "qcReportID": measured.get("report_id", measured.get("source_sha256", ""))}
    return records


def reconcile(inventory: dict[str, Any], playlists: list[dict[str, Any]], library: Path,
              state: Path, reviews: list[dict[str, Any]]) -> None:
    records = local_records(library, inventory.get("files", {}))
    inventory["files"] = records
    lookup: dict[str, list[str]] = {}
    for path, record in records.items():
        for key in record.get("keys", []):
            lookup.setdefault(key, []).append(path)
    for playlist in playlists:
        snapshot = inventory["playlists"].get(playlist["id"])
        if not snapshot:
            continue
        target = playlist_directory(library, playlist["name"]).resolve()
        archive = state / ".playlist-archives" / playlist.get("archiveName", "unused")
        history = runner.archive_keys(archive)
        for row in snapshot.get("tracks", []):
            matches = sorted({path for key in row["keys"] for path in lookup.get(key, [])})
            own = [path for path in matches if (library / path).resolve().parent == target]
            linked = [review for review in reviews if review["playlist"] == playlist["name"] and source_matches(row, review)]
            replacement_paths = []
            for review in linked:
                if review.get("status") != "downloaded":
                    continue
                for key in content_dedup.source_keys(urls=[review.get("candidateURL", "")]):
                    replacement_paths.extend(path for path in lookup.get(key, []) if (library / path).resolve().parent == target)
            found = own or sorted(set(replacement_paths))
            prior_path = row.get("localPath")
            key = runner.track_info(row["entry"].get("youtube_match") or row["entry"], 1).archive_key
            # Missing known paths are confirmed missing. An archive-only legacy
            # record cannot identify which untagged local file belongs to it.
            row["downloadState"] = "downloaded" if found else "unverified" if not row["keys"] or key in history and not prior_path and not row.get("wasIdentified") else "missing"
            row["localPath"] = found[0] if found else ""
            row["wasIdentified"] = bool(found or row.get("wasIdentified") or prior_path)
            row["replacement"] = bool(found and not own)
            row["reusable"] = bool(matches and not own)
            row["reviewIDs"] = [review["id"] for review in linked]
            row["issue"] = row.get("downloadError") or row.get("sourceIssue") or ""
            if found:
                row["isNew"] = False
                row["downloadError"] = ""
                record = records[found[0]]
                row["qcStatus"] = "checked" if record.get("qcVersion") == 1 else "legacy"
                row["qcReportID"] = record.get("qcReportID", "")
                row["issue"] = record.get("audioWarning", "")  # A valid local replacement satisfies source restrictions; audio warnings remain visible.
                row["title"] = record.get("title") or row["title"]
                row["artist"] = record.get("artist") or row["artist"]
                row["localDuration"] = record.get("duration")
                if not row.get("artworkFile") or row.get("artworkSignature") != record["signature"]:
                    cache = state / "artwork"
                    token = hashlib.sha256((found[0] + str(record["signature"])).encode()).hexdigest() + ".cover"
                    cover_path = cache / token
                    try:
                        if not cover_path.exists():
                            from audio_metadata import read_mp4_metadata
                            tags, _ = read_mp4_metadata(library / found[0], "ffmpeg")
                            covers = tags.get("covr", [])
                            if not covers:
                                from audio_qc import read_report
                                report = read_report(library / found[0]) or {}
                                name = report.get("artwork_file", "")
                                if name and Path(name).name == name:
                                    stored = (library / found[0]).parent / ".playlist-sync-audio" / name
                                    if stored.is_file() and not stored.is_symlink() and stored.stat().st_size <= 4*1024*1024:
                                        covers = [stored.read_bytes()]
                            if not covers:
                                from download_artwork import ARTWORK_CACHE, ARTWORK_EXTENSIONS
                                audio_path = library / found[0]
                                sidecars = [audio_path.parent / ARTWORK_CACHE / (audio_path.name + ext) for ext in ARTWORK_EXTENSIONS]
                                sidecars.extend(audio_path.with_suffix(ext) for ext in ARTWORK_EXTENSIONS)
                                cover = next((item for item in sidecars if not item.parent.is_symlink() and not item.is_symlink()
                                              and item.is_file() and item.stat().st_size <= 4 * 1024 * 1024), None)
                                if cover:
                                    covers = [cover.read_bytes()]
                            if covers and len(covers[0]) <= 4 * 1024 * 1024:
                                cache.mkdir(exist_ok=True)
                                cover_path.write_bytes(bytes(covers[0]))
                        row["artworkFile"] = token if cover_path.is_file() else ""
                        row["artworkSignature"] = record["signature"]
                    except (OSError, ValueError, RuntimeError, MutagenError):
                        row["artworkFile"] = ""
            elif row["downloadState"] == "unverified":
                row["issue"] = row["issue"] or "A download is recorded, but no matching local audio file was identified."
            elif any(review.get("status") in {"pending", "failed"} for review in linked):
                row["issue"] = row["issue"] or "Review the replacement or retry the original."


def emit_inventory(state: Path, inventory: dict[str, Any]) -> None:
    atomic_json(state / "playlist-library.json", inventory)
    runner.emit("libraryChanged")


def check_playlists(inventory: dict[str, Any], selected: list[dict[str, Any]],
                    library: Path, state: Path, stop: Path) -> set[str]:
    succeeded = set()
    for index, playlist in enumerate(selected):
        if stop.exists():
            break
        runner.emit("libraryChecking", playlist=playlist["name"], index=index + 1, total=len(selected))
        previous = inventory["playlists"].get(playlist["id"], {})
        try:
            entries = combined_entries(playlist, library, state, stop)
            inventory["playlists"][playlist["id"]] = update_membership(previous, entries, playlist)
            succeeded.add(playlist["id"])
        except (ValueError, OSError, TimeoutError) as error:
            inventory["playlists"][playlist["id"]] = {**previous, "checkError": runner.safe_error_message(str(error))}
        emit_inventory(state, inventory)
    return succeeded


def select_entries(snapshot: dict[str, Any], requested: set[str] | None,
                   reviews: list[dict[str, Any]], retry_original: bool = False) -> list[dict[str, Any]]:
    result = []
    seen = set()
    for row in snapshot.get("tracks", []):
        if requested is not None and row["id"] not in requested:
            continue
        if requested is None and (not row["present"] or row["downloadState"] != "missing"):
            continue
        if row["downloadState"] == "downloaded":
            continue
        approved = any(review["id"] in row.get("reviewIDs", []) and (review.get("selectedForSync") or review.get("status") == "downloaded") and review.get("candidateURL") for review in reviews)
        if approved and not retry_original:
            continue  # Native host owns the reviewed-replacement queue.
        if row["key"] in seen:
            continue
        seen.add(row["key"])
        result.append(row["entry"])
    return result


def convert_spotify(entries: list[dict[str, Any]], snapshot: dict[str, Any],
                    playlist: dict[str, Any], inventory: dict[str, Any], state: Path, stop: Path) -> tuple[list[dict[str, Any]], int]:
    """Resolve selected songs internally; persist evidence before downloads."""
    converted, failed = [], 0
    for index, entry in enumerate(entries):
        if stop.exists():
            break
        runner.emit("phase", playlist=playlist["name"], message=f"Matching Spotify songs on YouTube Music… {index + 1} of {len(entries)}")
        match = entry.get("youtube_match")
        if match and match.get("match_fingerprint") != spotify_catalog.fingerprint(entry):
            # Individual Download can run from a saved inventory without a
            # membership check. It must also upgrade the old matching policy.
            match = None
            entry.pop("youtube_match", None)
            entry.pop("candidate_url", None)
        issue = entry.get("spotify_issue", "")
        if not match and not issue:
            with tempfile.TemporaryDirectory(prefix="spotify-match-") as temporary:
                payload = Path(temporary) / "track.json"
                payload.write_text(json.dumps(entry), encoding="utf-8")
                try:
                    result = _metadata_json(spotify_catalog.helper_command("--track", str(payload), "--isrc-cache", str(state.parent / "spotify-isrc-cache")), stop, time.monotonic() + 60)
                    match, issue = result.get("match"), result.get("issue", "")
                except (ValueError, OSError, TimeoutError) as error:
                    if stop.exists():
                        break
                    issue = runner.safe_error_message(str(error))
        if match:
            # Child output is metadata, never an arbitrary executable/download
            # URL. Validate a stable YouTube identity before saving the mapping.
            from spotify_playlist import candidate_url_info
            service, identifier, _ = candidate_url_info(str(match.get("webpage_url") or ""))
            if service != "youtube" or identifier != match.get("id") or match.get("spotify_track_id") != entry.get("spotify_track_id"):
                match, issue = None, "YouTube Music returned an invalid track match. Try again."
        for row in snapshot.get("tracks", []):
            if row["entry"].get("spotify_track_id") == entry.get("spotify_track_id") and row["entry"].get("_playlistURL") == entry.get("_playlistURL"):
                row["sourceIssue"] = issue
                if match:
                    row["entry"]["youtube_match"] = match
                    row["entry"]["candidate_url"] = match["webpage_url"]
                    row["keys"] = source_keys(row["entry"], "Spotify")
                    row["matchMethod"] = match.get("match_method", "metadata")
                    row["matchISRCs"] = match.get("matched_isrcs", [])
                    row["matchEvidenceURL"] = match.get("evidence_url", "")
                else:
                    row["entry"].pop("youtube_match", None)
                    row["entry"].pop("candidate_url", None)
                    row["keys"] = source_keys(row["entry"], "Spotify")
                    row["matchMethod"], row["matchISRCs"], row["matchEvidenceURL"] = "", [], ""
        if match:
            converted.append(match)
        else:
            failed += 1
            runner.emit("notice", message=f"{entry.get('title', 'Spotify song')}: {issue or 'No reliable YouTube Music match was found.'}")
            runner.finish_track(playlist["name"], runner.track_info(entry, index + 1), "failed", index + 1,
                                len(entries), issue or "No reliable YouTube Music match was found.")
        emit_inventory(state, inventory)
    return converted, failed


def search_replacement(row: dict[str, Any], playlist: dict[str, Any], state: Path, stop: Path) -> None:
    if not row.get("sourceID") or not row.get("url"):
        raise ValueError("This source did not identify the song. Add a replacement link manually.")
    run_dir = state / "logs/runs" / ("search-" + uuid.uuid4().hex)
    run_dir.mkdir(parents=True)
    playlist = {**playlist, "url": row["entry"].get("_playlistURL", playlist["url"]),
                "service": row["entry"].get("_playlistService", playlist["service"])}
    if playlist["service"] == "SoundCloud":
        filename, values = "drm_protected.tsv", [playlist["name"], row["sourceID"], playlist["url"], row["title"], row["artist"], row.get("duration") or ""]
    else:
        filename, values = "youtube_unavailable.txt", [playlist["name"], row["title"], row["url"], playlist["url"], row.get("issue") or "Unavailable recording"]
    with (run_dir / filename).open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle, delimiter="\t").writerow(values)
    desktop_sync.discover_replacements(run_dir, stop)
    atomic_json(state / "last-search.json", {"runDirectory": str(run_dir)})
    runner.emit("replacementSearchFinished", runDirectory=str(run_dir))


def execute(job: dict[str, Any]) -> int:
    os.environ["APP_LIBRARY_JOB"] = "1"
    library, state, stop = (Path(job[key]).expanduser().resolve() for key in ("library", "state", "stop"))
    playlists = job["playlists"]
    requested_playlists = set(job.get("playlistIDs") or [p["id"] for p in playlists])
    selected = [p for p in playlists if p["id"] in requested_playlists]
    if job["mode"] == "audioQC" and job.get("qc", {}).get("operation") == "scanFolder":
        import audio_review
        if not library.is_dir():
            raise ValueError("The selected folder is unavailable.")
        try:
            ffmpeg = audio_review.audio._tool(os.environ.get("FFMPEG_LOCATION", "ffmpeg"), "ffmpeg")
            result = audio_review.scan_folder(library, ffmpeg, stop)
            runner.emit("audioQC", **result)
            return 0
        except InterruptedError:
            runner.emit("audioQC", operation="error", message="Folder scan stopped.")
            return 130
    if not selected or len(selected) != len(requested_playlists):
        raise ValueError("Choose an existing playlist.")
    for p in playlists:
        playlist_directory(library, p["name"])
        if Path(p.get("archiveName", "unused")).name != p.get("archiveName", "unused"):
            raise ValueError("Invalid playlist archive name.")
    if not library.is_dir():
        raise ValueError("The music folder is unavailable. Reconnect its disk first.")
    state.mkdir(parents=True, exist_ok=True)
    with exclusive_lock(state / "playlist-library.lock"):
        inventory = load_inventory(state)
        reviews = job.get("reviews", [])
        mode = job["mode"]
        if mode == "audioQC":
            import audio_review
            request = job.get("qc", {})
            try:
                with exclusive_lock(library / ".playlist-sync.lock"):
                    if request.get("operation") == "catalog":
                        result = audio_review.catalog(playlist_directory(library, selected[0]["name"]))
                    else:
                        path = audio_review.locate(library, playlists, inventory, request)
                        result = audio_review.handle(path, request, audio_review.audio._tool(os.environ.get("FFMPEG_LOCATION", "ffmpeg"), "ffmpeg"), stop)
                    if request.get("operation") == "apply":
                        reconcile(inventory, playlists, library, state, reviews)
                        emit_inventory(state, inventory)
                    runner.emit("audioQC", **result)
                return 0
            except (ValueError, RuntimeError, OSError, InterruptedError, subprocess.SubprocessError, KeyError) as error:
                runner.emit("audioQC", operation="error", message=str(error))
                return 130 if isinstance(error, InterruptedError) else 1
        successful = requested_playlists
        if mode in {"check", "sync"}:
            successful = check_playlists(inventory, selected, library, state, stop)
        reconcile(inventory, playlists, library, state, reviews)
        emit_inventory(state, inventory)
        if stop.exists():
            return 130
        if mode == "check":
            return 0 if successful == requested_playlists else 1
        if mode == "reconcile":
            return 0
        requested = job.get("tracks")  # [{playlistID, trackID}], never URLs from the web view.
        if mode == "search":
            if not requested or len(requested) != 1:
                raise ValueError("Select one song to find a replacement.")
            p = next(p for p in selected if p["id"] == requested[0]["playlistID"])
            row = next(row for row in inventory["playlists"].get(p["id"], {}).get("tracks", []) if row["id"] == requested[0]["trackID"])
            search_replacement(row, p, state, stop)
            return 0
        if mode not in {"sync", "download"}:
            raise ValueError("Unknown library operation.")
        if mode == "download" and not requested:
            raise ValueError("Select at least one song.")
        jobs = []
        match_failures = 0
        for p in selected:
            if mode == "sync" and p["id"] not in successful:
                continue  # Never download from stale membership after a failed refresh.
            snapshot = inventory["playlists"].get(p["id"], {})
            ids = {item["trackID"] for item in requested if item["playlistID"] == p["id"]} if requested is not None else None
            if ids is not None and not ids.issubset({row["id"] for row in snapshot.get("tracks", [])}):
                raise ValueError("A selected song is no longer in this library inventory.")
            entries = select_entries(snapshot, ids, reviews, job.get("retryOriginal", False))
            # Sources run sequentially into the same folder/archive. Each source
            # receives only its entries and its own account options.
            for source in playlist_sources(p):
                scoped = [entry for entry in entries if entry.get("_playlistURL", p["url"]) == source["url"]]
                if scoped and source["service"] == "Spotify":
                    scoped, failed = convert_spotify(scoped, snapshot, p, inventory, state, stop)
                    match_failures += failed
                if scoped:
                    jobs.append({**p, **source, "selectedEntries": scoped})
        if stop.exists():
            return 130
        if requested and any(item["playlistID"] not in requested_playlists for item in requested):
            raise ValueError("A selected song does not belong to this job.")
        os.environ["APP_LIBRARY_JOB"] = "1"
        original_emit = runner.emit
        inventory_lock = threading.RLock()
        totals = {p["name"]: sum(len(j["selectedEntries"]) for j in jobs if j["name"] == p["name"]) for p in selected}
        remaining = {name: sum(j["name"] == name for j in jobs) for name in totals}
        completed = {name: 0 for name in totals}
        counts = {name: dict(downloaded=0, skipped=0, failed=0) for name in totals}
        def capture(event: str, **details: Any) -> None:
            name = details.get("playlist")
            if name in totals:
                if event in {"trackStarted", "trackFinished", "queueProgress"}:
                    details["total"] = totals[name]
                    for key in ("index", "completed"):
                        if key in details:
                            details[key] += completed[name]
                if event == "playlistStart":
                    if completed[name]:
                        return
                    details["total"] = totals[name]
                if event == "playlistFinished":
                    completed[name] += details.get("total", 0)
                    remaining[name] -= 1
                    for key in counts[name]:
                        counts[name][key] += details.get(key, 0)
                    if remaining[name]:
                        return
                    details.update(total=totals[name], **counts[name])
            if event == "trackFinished":
                with inventory_lock:
                    for p in selected:
                        if p["name"] != details.get("playlist"):
                            continue
                        for row in inventory["playlists"].get(p["id"], {}).get("tracks", []):
                            if runner.track_info(row["entry"].get("youtube_match") or row["entry"], 1).track_key == details.get("trackKey"):
                                row["downloadError"] = details.get("message", "") if details.get("status") == "failed" else ""
                                if details.get("status") == "failed" and row["entry"].get("spotify_track_id") and any(
                                        marker in str(details.get("diagnostic", "")).casefold()
                                        for marker in ("unavailable", "private video", "removed", "copyright")):
                                    row["entry"].pop("youtube_match", None)
                                    row["entry"].pop("candidate_url", None)
                                    row["keys"] = source_keys(row["entry"], "Spotify")
                                    row["matchMethod"], row["matchISRCs"], row["matchEvidenceURL"] = "", [], ""
                    emit_inventory(state, inventory)
            original_emit(event, **details)
        runner.emit = capture
        try:
            result = desktop_sync.sync(jobs, library, state, stop)
        finally:
            runner.emit = original_emit
            reconcile(inventory, playlists, library, state, reviews)
            emit_inventory(state, inventory)
        return result or (1 if match_failures or successful != requested_playlists else 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", required=True, type=Path)
    args = parser.parse_args()
    try:
        job = json.loads(args.job.read_text(encoding="utf-8"))
        return execute(job)
    except (OSError, ValueError, RuntimeError, KeyError, StopIteration) as error:
        runner.emit("libraryError", message=runner.safe_error_message(str(error)))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
