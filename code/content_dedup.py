#!/usr/bin/env python3
"""Index downloaded audio and materialize source-aware genre copies.

The sync keeps real files in every requested genre folder, but avoids a second
network download when the same YouTube, SoundCloud, or reviewed Spotify mapping
already exists.
The index records both source keys and SHA-256 content hashes.  Source keys
come from yt-dlp flat-playlist JSON or embedded MP4 comments; hashes are used
for auditability and do not cause title-only matches to be treated as equal.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, MutableMapping, Optional, Sequence, Tuple
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

try:
    from mutagen.mp4 import MP4
except ImportError:  # pragma: no cover - filename/hash fallback remains usable
    MP4 = None  # type: ignore[assignment,misc]


AUDIO_SUFFIXES = {
    ".aac",
    ".aif",
    ".aiff",
    ".flac",
    ".m4a",
    ".m4v",
    ".mp3",
    ".ogg",
    ".opus",
    ".wav",
}
EXCLUDED_ROOT_DIRECTORIES = {".git", ".migration-backups", ".playlist-archives", ".spotify-staging", "code", "logs", "rekordbox"}
URL_RE = re.compile(r"^https?://", re.IGNORECASE)

Record = Dict[str, object]


def _first_value(value: object) -> str:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value or "").strip()


def _normal_service(value: str) -> str:
    lowered = str(value or "").strip().casefold().replace("_", " ")
    if "soundcloud" in lowered:
        return "soundcloud"
    if "spotify" in lowered:
        return "spotify"
    if "youtube" in lowered or lowered in {"yt", "ytmusic", "music"}:
        return "youtube"
    return ""


def _normal_url(value: str) -> str:
    """Normalize a track URL while preserving its meaningful path/query."""

    value = str(value or "").strip()
    if not URL_RE.match(value):
        return ""
    parts = urlsplit(value)
    host = parts.netloc.casefold()
    if host.startswith("www."):
        host = host[4:]
    path = unquote(parts.path).rstrip("/")
    query = parse_qs(parts.query, keep_blank_values=False)
    if host in {"youtube.com", "music.youtube.com", "m.youtube.com", "youtu.be"}:
        video_id = ""
        if host == "youtu.be":
            video_id = path.lstrip("/").split("/", 1)[0]
        else:
            video_id = (query.get("v") or [""])[0]
            if not video_id:
                match = re.search(r"/(?:shorts|embed|live)/([^/]+)", path)
                if match:
                    video_id = match.group(1)
        if video_id:
            return f"youtube:id:{video_id}"
        return ""
    if host == "open.spotify.com":
        match = re.fullmatch(r"/track/([A-Za-z0-9]{6,64})", path)
        if match:
            return f"spotify:id:{match.group(1)}"
        return ""
    if host == "soundcloud.com" or host.endswith(".soundcloud.com"):
        if host in {"api.soundcloud.com", "api-v2.soundcloud.com"}:
            match = re.fullmatch(r"/tracks/(\d+)", path)
            if match:
                return f"soundcloud:id:{match.group(1)}"
        normalized = urlunsplit(("https", host, path, "", ""))
        return f"soundcloud:url:{normalized}"
    return ""


def source_keys(
    service: str = "",
    extractor: str = "",
    video_id: str = "",
    urls: Iterable[str] = (),
) -> List[str]:
    """Return stable source keys for a plan entry or embedded tag set."""

    keys: List[str] = []
    service_name = _normal_service(service) or _normal_service(extractor)
    values = [str(url).strip() for url in urls if str(url).strip()]
    for value in values:
        if value.startswith("spotify:track:"):
            track_id = value.rsplit(":", 1)[-1]
            if re.fullmatch(r"[A-Za-z0-9]{6,64}", track_id):
                key = f"spotify:id:{track_id}"
                if key not in keys:
                    keys.append(key)
    for url in values:
        key = _normal_url(url)
        if key:
            if not service_name:
                service_name = key.split(":", 1)[0]
            if key not in keys:
                keys.append(key)
    if service_name and str(video_id or "").strip():
        key = f"{service_name}:id:{str(video_id).strip()}"
        if key not in keys:
            keys.insert(0, key)
    return keys


def archive_line(service: str, extractor: str, video_id: str) -> str:
    service_name = _normal_service(service) or _normal_service(extractor)
    video_id = str(video_id or "").strip()
    if service_name == "spotify":
        return ""
    if service_name and video_id:
        return f"{service_name} {video_id}"
    return ""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _relative(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _within(path: Path, directory: Path) -> bool:
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except ValueError:
        return False


def iter_audio_files(root: Path, directories: Optional[Sequence[Path]] = None) -> Iterable[Path]:
    roots = list(directories) if directories else [root]
    for scan_root in roots:
        if not scan_root.is_dir():
            continue
        for path in scan_root.rglob("*"):
            if not path.is_file() or path.is_symlink() or path.name.startswith("._"):
                continue
            if path.suffix.casefold() not in AUDIO_SUFFIXES:
                continue
            try:
                relative = path.resolve().relative_to(root.resolve())
            except ValueError:
                continue
            if relative.parts and relative.parts[0] in EXCLUDED_ROOT_DIRECTORIES:
                continue
            if any(part.startswith(".playlist-sync-") or part == ".incomplete-downloads" for part in relative.parts):
                continue
            pending = path.parent / ".playlist-sync-audio" / (hashlib.sha256(path.name.encode("utf-8")).hexdigest() + ".pending")
            if pending.exists():
                continue
            yield path.resolve()


def _tag_data(path: Path) -> Tuple[str, str, List[str]]:
    if MP4 is None: return path.stem, "", []
    if path.suffix.casefold() not in {".m4a", ".flac"}:
        if not (path.parent / ".playlist-sync-audio").is_dir(): return path.stem, "", []
    try:
        from audio_metadata import read_mp4_metadata
        tags, _ = read_mp4_metadata(path, "ffmpeg")
    except Exception:
        return path.stem, "", []
    title = _first_value(tags.get("©nam", "")) or path.stem
    artist = _first_value(tags.get("©ART", ""))
    comments: List[str] = []
    for key in ("©cmt", "purl", "----:com.apple.iTunes:SPOTIFY_URL", "----:com.apple.iTunes:SPOTIFY_TRACK_ID"):
        value = _first_value(tags.get(key, ""))
        if value:
            comments.append(value)
    urls: List[str] = []
    for comment in comments:
        urls.extend(re.findall(r"(?:https?://[^\s]+|spotify:track:[A-Za-z0-9]{6,64})", comment))
    keys = source_keys(urls=urls)
    if not keys and (path.parent / ".playlist-sync-audio").is_dir():
        try:
            from audio_qc import read_report
            report = read_report(path) or {}
            identity = report.get("source_identity", {})
            keys = source_keys(extractor=identity.get("extractor_key", ""), video_id=identity.get("id", ""))
        except (OSError, ValueError, RuntimeError):
            pass
    return title, artist, keys


def make_record(root: Path, path: Path, previous: Optional[Record] = None) -> Record:
    stat = path.stat()
    relative = _relative(root, path)
    current_mtime = int(getattr(stat, "st_mtime_ns", int(stat.st_mtime * 1e9)))
    if previous:
        if int(previous.get("size", -1) or -1) == int(stat.st_size) and int(
            previous.get("mtime_ns", -1) or -1
        ) == current_mtime:
            return previous
    title, artist, keys = _tag_data(path)
    # Source keys are the fast path. Hash files without a reliable source URL
    # so content identity still covers older or hand-edited media.
    digest = _sha256(path) if not keys else ""
    return {
        "path": relative,
        "size": int(stat.st_size),
        "mtime_ns": current_mtime,
        "sha256": digest,
        "title": title,
        "artist": artist,
        "keys": sorted(set(keys)),
    }


def load_records(index_path: Path) -> Dict[str, Record]:
    records: Dict[str, Record] = {}
    if not index_path.is_file():
        return records
    with index_path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(record, dict):
                continue
            path = str(record.get("path", "")).strip()
            if path:
                records[path] = record
    return records


def write_records(index_path: Path, records: Mapping[str, Record]) -> None:
    index_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{index_path.name}.", suffix=".tmp", dir=str(index_path.parent)
    )
    os.close(fd)
    temporary_path = Path(temporary_name)
    try:
        with temporary_path.open("w", encoding="utf-8") as handle:
            for path in sorted(records, key=str.casefold):
                handle.write(json.dumps(records[path], ensure_ascii=False, sort_keys=True) + "\n")
        os.replace(temporary_path, index_path)
    finally:
        temporary_path.unlink(missing_ok=True)


def build_records(
    root: Path,
    directories: Optional[Sequence[Path]] = None,
    previous: Optional[Mapping[str, Record]] = None,
) -> Dict[str, Record]:
    records: Dict[str, Record] = {}
    seen: set[str] = set()
    for path in sorted(iter_audio_files(root, directories), key=lambda item: item.as_posix().casefold()):
        relative = _relative(root, path)
        if relative in seen:
            continue
        seen.add(relative)
        try:
            records[relative] = make_record(root, path, (previous or {}).get(relative))
        except OSError:
            continue
    return records


def source_lookup(records: Mapping[str, Record]) -> Dict[str, List[Record]]:
    lookup: Dict[str, List[Record]] = defaultdict(list)
    for record in records.values():
        for key in record.get("keys", []) or []:
            if key:
                lookup[str(key)].append(record)
    return lookup


def _entry_url(entry: Mapping[str, object]) -> str:
    for key in ("webpage_url", "original_url", "url"):
        value = str(entry.get(key, "") or "").strip()
        if URL_RE.match(value):
            return value
    return ""


def _entry_keys(entry: Mapping[str, object], service: str) -> List[str]:
    urls = [
        _entry_url(entry),
        str(entry.get("spotify_url", "") or ""),
        str(entry.get("candidate_url", "") or ""),
        str(entry.get("actual_source_url", "") or ""),
    ]
    entry_service = service
    entry_id = str(entry.get("id", "") or "")
    if _normal_service(service) == "spotify":
        entry_id = str(entry.get("spotify_track_id", "") or entry_id)
    return source_keys(
        service=entry_service,
        extractor=str(entry.get("extractor_key", entry.get("ie_key", "")) or ""),
        video_id=entry_id,
        urls=urls,
    )


def read_plan_entries(path: Path) -> List[Mapping[str, object]]:
    entries: List[Mapping[str, object]] = []
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line or not line.startswith("{"):
                continue
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict) and (value.get("id") or value.get("url")):
                entries.append(value)
    return entries


def _allocate_target(target: Path) -> Path:
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    counter = 2
    while True:
        candidate = target.with_name(f"{stem} ({counter}){suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def copy_if_needed(source: Path, target: Path, source_hash: str) -> Tuple[Path, str]:
    if source.resolve() == target.resolve():
        return target, "present"
    if target.is_file():
        try:
            if not source_hash:
                source_hash = _sha256(source)
            if _sha256(target) == source_hash:
                return target, "present"
        except OSError:
            pass
    target = _allocate_target(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary_fd, temporary_name = tempfile.mkstemp(prefix=".content-copy-", dir=str(target.parent))
    os.close(temporary_fd)
    temporary = Path(temporary_name)
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target, "materialized"


def build_command(args: argparse.Namespace) -> int:
    root = args.root.expanduser().resolve()
    if not root.is_dir():
        print(f"error: library root does not exist: {root}", file=sys.stderr)
        return 2
    index_path = args.index.expanduser().resolve()
    previous = load_records(index_path)
    records = build_records(root, previous=previous)
    write_records(index_path, records)
    key_count = sum(len(record.get("keys", []) or []) for record in records.values())
    print(f"Indexed {len(records)} audio files and {key_count} source keys")
    return 0


def refresh_command(args: argparse.Namespace) -> int:
    root = args.root.expanduser().resolve()
    index = args.index.expanduser().resolve()
    directories = [path.expanduser().resolve() for path in args.directory]
    records = load_records(index)
    prefixes = []
    for directory in directories:
        try:
            prefixes.append(directory.relative_to(root).as_posix().rstrip("/") + "/")
        except ValueError:
            continue
    for relative in list(records):
        if any(relative == prefix[:-1] or relative.startswith(prefix) for prefix in prefixes):
            records.pop(relative, None)
    refreshed = 0
    for directory in directories:
        refreshed_records = build_records(root, [directory], previous=records)
        records.update(refreshed_records)
        refreshed += len(refreshed_records)
    write_records(index, records)
    print(f"Refreshed {refreshed} files; index now has {len(records)} records")
    return 0


def prepare_command(args: argparse.Namespace) -> int:
    root = args.root.expanduser().resolve()
    index_path = args.index.expanduser().resolve()
    target = args.target_dir.expanduser().resolve()
    records = load_records(index_path)
    lookup = source_lookup(records)
    entries = read_plan_entries(args.entries.expanduser().resolve())
    target.mkdir(parents=True, exist_ok=True)
    output_plan = args.output_plan.expanduser().resolve()
    archive_lines: set[str] = set()
    statuses: Counter[str] = Counter()
    seen_keys: set[str] = set()
    output_plan.parent.mkdir(parents=True, exist_ok=True)
    log_path = args.log.expanduser().resolve()
    log_path.parent.mkdir(parents=True, exist_ok=True)
    errors: List[str] = []
    with output_plan.open("w", encoding="utf-8") as plan_handle, log_path.open("w", encoding="utf-8") as log_handle:
        log_handle.write("status\tservice\tplaylist\ttitle\tsource\ttarget\terror\n")
        for entry_number, entry in enumerate(entries, start=1):
            title = str(entry.get("title", "") or entry.get("id", "") or "").strip()
            keys = _entry_keys(entry, args.service)
            primary_key = keys[0] if keys else f"entry:{entry_number}"
            archive_service = args.service
            archive_id = str(entry.get("id", "") or "")
            if _normal_service(args.service) == "spotify":
                archive_service = str(
                    entry.get("actual_source_service", "")
                    or entry.get("candidate_service", "")
                    or entry.get("source_service", "")
                    or ""
                )
                archive_id = str(
                    entry.get("actual_source_id", "")
                    or entry.get("candidate_id", "")
                    or entry.get("source_id", "")
                    or ""
                )
            line = archive_line(
                archive_service,
                str(entry.get("extractor_key", entry.get("ie_key", "")) or ""),
                archive_id,
            )
            result: Dict[str, object] = {
                "entry_number": entry_number,
                "title": title,
                "id": str(entry.get("id", "") or ""),
                "url": _entry_url(entry),
                "keys": keys,
                "archive_line": line,
                "status": "download",
                "target": "",
                "source": "",
                "error": "",
            }
            if primary_key in seen_keys:
                result["status"] = "duplicate-entry"
            else:
                seen_keys.update(keys or [primary_key])
                matches: List[Record] = []
                for key in keys:
                    matches.extend(lookup.get(key, []))
                unique_matches = {str(record.get("path")): record for record in matches}
                matches = [unique_matches[key] for key in sorted(unique_matches)]
                existing_in_target = [
                    record for record in matches
                    if _within(root / str(record.get("path", "")), target)
                    and (root / str(record.get("path", ""))).is_file()
                ]
                chosen = (existing_in_target or matches)
                if chosen:
                    source_record = chosen[0]
                    source = root / str(source_record.get("path", ""))
                    destination = target / source.name
                    try:
                        if not _within(source, root) or not source.is_file():
                            raise OSError(f"indexed source is missing or outside the library root: {source}")
                        destination, status = copy_if_needed(
                            source, destination, str(source_record.get("sha256", ""))
                        )
                    except (OSError, shutil.Error) as exc:
                        result["status"] = "error"
                        result["error"] = str(exc)
                        errors.append(f"{source} -> {target}: {exc}")
                    else:
                        result["status"] = status
                        result["source"] = _relative(root, source)
                        result["target"] = _relative(root, destination)
                        if line:
                            archive_lines.add(line)
            statuses[str(result["status"])] += 1
            log_values = (
                result.get("status", ""),
                args.service,
                args.playlist,
                title,
                result.get("source", ""),
                result.get("target", ""),
                result.get("error", ""),
            )
            log_handle.write("\t".join(str(value).replace("\t", " ").replace("\n", " ") for value in log_values) + "\n")
            plan_handle.write(json.dumps(result, ensure_ascii=False, sort_keys=True) + "\n")
    args.archive_out.expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
    args.archive_out.expanduser().resolve().write_text(
        "".join(f"{line}\n" for line in sorted(archive_lines)), encoding="utf-8"
    )
    print(
        "Prepared "
        + str(len(entries))
        + " playlist entries: "
        + ", ".join(f"{key}={value}" for key, value in sorted(statuses.items()))
    )
    if errors:
        for error in errors:
            print(f"error: cannot materialize {error}", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Index source-aware audio copies for playlist synchronization.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    build = subparsers.add_parser("build", help="scan the library and write a complete index")
    build.add_argument("--root", type=Path, required=True)
    build.add_argument("--index", type=Path, required=True)
    build.set_defaults(handler=build_command)

    refresh = subparsers.add_parser("refresh", help="replace index records for one or more directories")
    refresh.add_argument("--root", type=Path, required=True)
    refresh.add_argument("--index", type=Path, required=True)
    refresh.add_argument("--directory", type=Path, action="append", required=True)
    refresh.set_defaults(handler=refresh_command)

    prepare = subparsers.add_parser("prepare", help="materialize reusable entries from flat-playlist JSON")
    prepare.add_argument("--root", type=Path, required=True)
    prepare.add_argument("--index", type=Path, required=True)
    prepare.add_argument("--entries", type=Path, required=True)
    prepare.add_argument("--target-dir", type=Path, required=True)
    prepare.add_argument("--service", required=True)
    prepare.add_argument("--playlist", required=True)
    prepare.add_argument("--output-plan", type=Path, required=True)
    prepare.add_argument("--archive-out", type=Path, required=True)
    prepare.add_argument("--log", type=Path, required=True)
    prepare.set_defaults(handler=prepare_command)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
