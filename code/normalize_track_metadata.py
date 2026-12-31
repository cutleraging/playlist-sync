#!/usr/bin/env python3
"""Normalize downloaded M4A/FLAC names and the embedded title/artist tags.

The downloader receives many titles in the form ``Artist - Track``.  This
utility makes the filename contain only the track title, stores the split
artist and title in the audio tags, and never overwrites an existing file.  It
defaults to a dry run; use ``--apply`` to make changes.  Every run writes a
JSON-lines manifest so the planned names and previous tags remain auditable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import uuid
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

try:
    from mutagen import MutagenError
    from mutagen.mp4 import MP4
except ImportError as exc:  # pragma: no cover - exercised by a clear CLI error
    MP4 = None  # type: ignore
    MUTAGEN_IMPORT_ERROR = exc
else:
    MUTAGEN_IMPORT_ERROR = None


SEPARATOR = " - "
AUDIO_SUFFIXES = {".m4a", ".flac"}
COLLISION_SUFFIX = re.compile(r"^(?P<title>.+) \((?P<number>[2-9][0-9]*)\)$")
EXCLUDED_ROOT_DIRECTORIES = {".migration-backups", ".playlist-archives", ".spotify-staging", "code", "logs", "rekordbox"}
SOUNDCLOUD_ID_SUFFIX = re.compile(r"\s+\[[0-9]{6,}\]$")
STATE_FILENAME = "normalized_paths.json"
UPLOAD_LABEL = re.compile(
    r"^(?:(?:official\s+)?(?:music\s+)?(?:audio|video|lyrics?(?:\s+video)?|visuali[sz]er)"
    r"(?:\s+(?:hd|hq|[248]k|\d{3,4}p(?:\d{2})?))*|official|hd|hq|[248]k|\d{3,4}p(?:\d{2})?)$",
    re.IGNORECASE,
)
TITLE_GROUP = re.compile(r"\([^()]*\)|\[[^\[\]]*\]|\{[^{}]*\}")


@dataclass
class TrackPlan:
    source: Path
    target: Path
    title: str
    artist: str
    split_from_filename: bool
    old_title: str = ""
    old_artist: str = ""
    error: str = ""
    status: str = "planned"
    sidecar_status: str = "not-applicable"
    notes: List[str] = field(default_factory=list)


def text_value(value: object) -> str:
    """Return the first MP4 tag value as readable text."""

    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value or "")


def first_tag(tags: object, key: str) -> str:
    if not tags:
        return ""
    return text_value(tags.get(key, ""))  # type: ignore[union-attr]


def relative_path(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def discover_tracks(root: Path) -> List[Path]:
    """Find library M4A/FLAC files, excluding sidecars and migration backups."""

    tracks = []
    for path in root.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        if path.name.startswith("._") or path.suffix.lower() not in AUDIO_SUFFIXES:
            continue
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        if relative.parts and relative.parts[0] in EXCLUDED_ROOT_DIRECTORIES:
            continue
        if any(part.startswith(".playlist-sync-") or part == ".incomplete-downloads" for part in relative.parts):
            continue
        pending = path.parent / ".playlist-sync-audio" / (hashlib.sha256(path.name.encode("utf-8")).hexdigest() + ".pending")
        if pending.exists():
            continue
        tracks.append(path)
    return sorted(tracks, key=lambda item: item.as_posix().casefold())


def state_path(root: Path) -> Path:
    return root / "logs" / "metadata-normalization" / STATE_FILENAME


def load_state(root: Path) -> Dict[str, Dict[str, int]]:
    path = state_path(root)
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {
        str(key): item
        for key, item in value.items()
        if isinstance(item, dict)
        and isinstance(item.get("size"), int)
        and isinstance(item.get("mtime_ns"), int)
    }


def state_matches(root: Path, path: Path, state: Dict[str, Dict[str, int]]) -> bool:
    record = state.get(relative_path(root, path))
    if not record:
        return False
    try:
        stat = path.stat()
    except OSError:
        return False
    return stat.st_size == record["size"] and stat.st_mtime_ns == record["mtime_ns"]


def save_state(root: Path, plans: Sequence[TrackPlan], use_targets: bool = True) -> Path:
    destination = state_path(root)
    previous = load_state(root)
    state: Dict[str, Dict[str, int]] = {
        relative: record
        for relative, record in previous.items()
        if (root / relative).is_file()
    }
    for plan in plans:
        if plan.error:
            continue
        final_path = plan.target if use_targets and plan.source != plan.target else plan.source
        if not final_path.is_file():
            continue
        stat = final_path.stat()
        state[relative_path(root, final_path)] = {
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, destination)
    return destination


def read_mp4_tags(path: Path) -> Tuple[str, str]:
    if MP4 is None:  # pragma: no cover - guarded by main
        raise RuntimeError(f"mutagen is unavailable: {MUTAGEN_IMPORT_ERROR}")
    from audio_metadata import read_mp4_metadata
    tags, _ = read_mp4_metadata(path, "ffmpeg")
    return first_tag(tags, "©nam"), first_tag(tags, "©ART")


def first_separator_outside_groups(stem: str) -> int:
    """Find the first `` - `` that is not inside brackets or parentheses."""

    matching = {")": "(", "]": "[", "}": "{"
    }
    opening = set("([{")
    stack: List[str] = []
    for index in range(len(stem) - len(SEPARATOR) + 1):
        character = stem[index]
        if character in opening:
            stack.append(character)
        elif character in matching and stack and stack[-1] == matching[character]:
            stack.pop()
        if stem.startswith(SEPARATOR, index) and not stack:
            return index
    return -1


def remove_collision_suffix(path: Path, stem: str) -> str:
    """Remove a generated `` (2)`` suffix when the unsuffixed target exists."""

    match = COLLISION_SUFFIX.match(stem)
    if not match:
        return stem
    unsuffixed = path.with_name(f"{match.group('title')}{path.suffix}")
    return match.group("title") if unsuffixed.is_file() else stem


def remove_leading_index(stem: str) -> str:
    """Drop common playlist numbering without altering artists such as ``2Pac``."""

    for pattern in (
        r"^\s*\d{1,3}\s*-\s+",
        r"^\s*\d{1,3}\s*\.\s+",
        r"^\s*\d{1,3}\s*\)\s+",
        r"^\s*0\d{1,2}\s+(?=[A-Za-z])",
    ):
        updated = re.sub(pattern, "", stem, count=1)
        if updated != stem:
            return updated.strip()
    return stem


def remove_soundcloud_id_suffix(stem: str) -> str:
    """Remove yt-dlp's numeric SoundCloud ID suffix from a title."""

    return SOUNDCLOUD_ID_SUFFIX.sub("", stem).strip()


def clean_song_name(value: str) -> str:
    """Remove explicit upload labels; retain musical versions and casing.

    Never infer missing artists, title-case words, strip arbitrary brackets,
    or remove terms such as Live/Remix/Edit/Remaster. A group is disposable
    only when its entire contents match a known upload/format label.
    """
    original = value.strip()
    cleaned = unicodedata.normalize("NFC", original)
    cleaned = re.sub(r"[\u200b\ufeff]", "", cleaned)
    cleaned = re.sub(r"\s+[–—−]\s+", SEPARATOR, cleaned)
    cleaned = TITLE_GROUP.sub(lambda match: "" if UPLOAD_LABEL.fullmatch(match.group()[1:-1].strip()) else match.group(), cleaned)
    # Unbracketed labels need an explicit trailing separator to avoid deleting
    # legitimate titles such as 'Official Audio' or 'These Lyrics'.
    tail = re.search(r"\s+(?:\||-)\s+([^|]+)$", cleaned)
    if tail and UPLOAD_LABEL.fullmatch(tail.group(1).strip()):
        cleaned = cleaned[:tail.start()]
    cleaned = re.sub(r"\s+(?:[248]K|\d{3,4}p(?:\d{2})?)$", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = re.sub(r"(?:\s+[-|·]\s*)+$", "", cleaned).strip()
    return cleaned or original


def tag_source_ids(path: Path) -> List[str]:
    """Use source URL tags to identify downloader suffixes, including on Mac."""
    from content_dedup import source_keys
    try:
        from audio_metadata import read_mp4_metadata
        tags, _ = read_mp4_metadata(path, "ffmpeg")
    except (OSError, ValueError, MutagenError):
        # This is an optional identity hint. Required title/artist reading is
        # validated separately, so a missing hint must not invalidate a plan.
        return []
    urls = []
    for key in ("©cmt", "purl"):
        urls.extend(re.findall(r'https?://[^\s<>"\']+', first_tag(tags, key)))
    return [key.split(":id:", 1)[1] for key in source_keys(urls=urls) if ":id:" in key]


def parse_name(
    path: Path, old_artist: str, already_normalized: bool = False,
    source_ids: Sequence[str] = (),
) -> Tuple[str, str, bool]:
    """Split on the first ungrouped artist/title separator."""

    stem = remove_collision_suffix(path, path.stem.strip())
    # The portable downloader appends IDs to avoid same-title overwrites. Only
    # strip IDs supplied by this playlist's metadata; keep arbitrary title brackets.
    for source_id in source_ids:
        suffix = f" [{source_id}]"
        if stem.endswith(suffix):
            stem = stem[:-len(suffix)].rstrip()
            break
    stem = clean_song_name(remove_soundcloud_id_suffix(stem))
    if already_normalized:
        return old_artist.strip(), stem, False
    stem = remove_leading_index(stem)
    separator_index = first_separator_outside_groups(stem)
    if separator_index >= 0:
        artist = stem[:separator_index]
        title = stem[separator_index + len(SEPARATOR):]
        return artist.strip(), title.strip(), True
    return old_artist.strip(), stem, False


def load_plans(
    root: Path, tracks: Iterable[Path], normalized_state: Optional[Dict[str, Dict[str, int]]] = None,
    source_ids: Sequence[str] = (),
) -> List[TrackPlan]:
    plans: List[TrackPlan] = []
    normalized_state = normalized_state or {}
    for source in tracks:
        try:
            old_title, old_artist = read_mp4_tags(source)
            artist, title, split_from_filename = parse_name(
                source, old_artist, state_matches(root, source, normalized_state),
                tuple(source_ids) + tuple(tag_source_ids(source))
            )
            if not title:
                raise ValueError("empty track title after parsing filename")
            filename_title = title
            if os.name == "nt":
                from desktop_platform import RESERVED_NAMES
                filename_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title).rstrip(" .")
                if filename_title.split(".")[0].rstrip(" ").upper() in RESERVED_NAMES:
                    filename_title = "_" + filename_title
                filename_title = filename_title[:120] or "Track"
            target = source.with_name(f"{filename_title}{source.suffix}")
            # A trailing space before the extension is an existing filename
            # quirk, not an artist/title change; avoid creating a double dot.
            if source.stem != source.stem.strip() and target.stem == source.stem.strip():
                target = source
            plans.append(
                TrackPlan(
                    source=source,
                    target=target,
                    title=title,
                    artist=artist,
                    split_from_filename=split_from_filename,
                    old_title=old_title,
                    old_artist=old_artist,
                )
            )
        except Exception as exc:  # keep one damaged file from stopping the library
            plans.append(
                TrackPlan(
                    source=source,
                    target=source,
                    title=source.stem,
                    artist="",
                    split_from_filename=SEPARATOR in source.stem,
                    error=f"{type(exc).__name__}: {exc}",
                    status="skipped-invalid",
                )
            )
    return plans


def allocate_targets(
    plans: Sequence[TrackPlan], existing_paths: Optional[Iterable[Path]] = None
) -> None:
    """Allocate title-only names without replacing existing audio files."""

    valid = [plan for plan in plans if not plan.error]
    moving_sources = {plan.source for plan in valid if plan.target != plan.source}
    # Existing title-only tracks stay in place.  A moving source is released
    # during the two-phase rename below and may therefore be reused as a target.
    known_paths = set(existing_paths or (plan.source for plan in plans))
    occupied: Set[Path] = known_paths - moving_sources
    allocation_key = lambda path: unicodedata.normalize("NFC", str(path)).casefold()
    occupied_keys = {allocation_key(path) for path in occupied}
    for plan in sorted(valid, key=lambda item: item.source.as_posix().casefold()):
        if not plan.split_from_filename and plan.target == plan.source:
            plan.target = plan.source
            continue

        desired = plan.target
        target = desired
        suffix = 2
        while allocation_key(target) in occupied_keys:
            target = desired.with_name(f"{desired.stem} ({suffix}){desired.suffix}")
            suffix += 1
        plan.target = target
        occupied.add(target)
        occupied_keys.add(allocation_key(target))
        if target != desired:
            plan.notes.append(f"collision: preserved existing target; allocated {target.name}")


def needs_tag_update(plan: TrackPlan) -> bool:
    if plan.error:
        return False
    if plan.old_title != plan.title:
        return True
    return bool(plan.artist and plan.old_artist != plan.artist)


def sidecar_path(path: Path) -> Path:
    return path.with_name(f"._{path.name}")


def make_temp_path(path: Path, token: str, index: int) -> Path:
    return path.with_name(f".{path.name}.normalize-{token}-{index}.tmp")


def move_pairs(pairs: Sequence[Tuple[Path, Path]], token: str, label: str) -> None:
    """Move pairs through same-directory temporary names to avoid collisions."""

    staged: List[Tuple[Path, Path, Path]] = []
    try:
        for index, (source, target) in enumerate(pairs):
            temporary = make_temp_path(source, token, index)
            while temporary.exists():
                temporary = make_temp_path(source, f"{token}-{uuid.uuid4().hex[:8]}", index)
            os.replace(source, temporary)
            staged.append((source, temporary, target))
        for source, temporary, target in staged:
            os.replace(temporary, target)
    except Exception:
        # Restore anything still staged and anything already finalized.  The
        # original paths are free because every source was staged first.
        for source, temporary, target in reversed(staged):
            try:
                if temporary.exists():
                    os.replace(temporary, source)
                elif target.exists():
                    os.replace(target, source)
            except OSError:
                pass
        raise RuntimeError(f"{label} rename failed: {sys.exc_info()[1]}")


def update_tags(plan: TrackPlan) -> None:
    if MP4 is None:  # pragma: no cover - guarded by main
        raise RuntimeError(f"mutagen is unavailable: {MUTAGEN_IMPORT_ERROR}")
    from audio_metadata import write_audio_metadata
    tags = {}
    tags["©nam"] = [plan.title]
    if plan.artist:
        tags["©ART"] = [plan.artist]
    write_audio_metadata(plan.source, tags)


def manifest_record(root: Path, plan: TrackPlan) -> Dict[str, object]:
    return {
        "source": relative_path(root, plan.source),
        "target": relative_path(root, plan.target),
        "title": plan.title,
        "artist": plan.artist,
        "old_title": plan.old_title,
        "old_artist": plan.old_artist,
        "split_from_filename": plan.split_from_filename,
        "status": plan.status,
        "sidecar_status": plan.sidecar_status,
        "notes": plan.notes,
        "error": plan.error,
    }


def write_report(
    report_dir: Path,
    root: Path,
    plans: Sequence[TrackPlan],
    dry_run: bool,
    mode: Optional[str] = None,
) -> Path:
    report_dir.mkdir(parents=True, exist_ok=True)
    manifest = report_dir / "manifest.jsonl"
    with manifest.open("w", encoding="utf-8") as handle:
        for plan in plans:
            handle.write(json.dumps(manifest_record(root, plan), ensure_ascii=False) + "\n")

    counts: Dict[str, int] = {}
    for plan in plans:
        counts[plan.status] = counts.get(plan.status, 0) + 1
    summary = report_dir / "summary.txt"
    with summary.open("w", encoding="utf-8") as handle:
        handle.write(f"mode={mode or ('dry-run' if dry_run else 'apply')}\n")
        handle.write(f"root={root}\n")
        for key in sorted(counts):
            handle.write(f"{key}={counts[key]}\n")
        handle.write("\nThe JSONL manifest records old and new paths and title/artist tags.\n")
    return manifest


def apply_plans(root: Path, plans: Sequence[TrackPlan], token: str) -> None:
    from audio_qc import read_report, relocate_reports
    valid = [plan for plan in plans if not plan.error]
    for plan in valid:
        if needs_tag_update(plan):
            try:
                report = read_report(plan.source) or {}
            except (ValueError, OSError, RuntimeError):
                report = {}
            if report.get("output_status") == "check_only":
                plan.status = "unchanged"
            else:
                update_tags(plan)
                plan.status = "metadata-updated"
        else:
            plan.status = "unchanged"

    rename_pairs = [
        (plan.source, plan.target)
        for plan in valid
        if plan.source != plan.target
    ]
    if rename_pairs:
        move_pairs(rename_pairs, token, "audio")
        relocate_reports(rename_pairs)
        for plan in valid:
            if plan.source != plan.target:
                plan.status = "renamed-and-metadata-updated" if plan.status == "metadata-updated" else "renamed"

    # Keep app-owned retry artwork paired with the audio's collision-safe name.
    # This hidden cache is distinct from user-provided cover art.
    from download_artwork import ARTWORK_CACHE, ARTWORK_EXTENSIONS
    artwork_pairs: List[Tuple[Path, Path]] = []
    for source, target in rename_pairs:
        cache = source.parent / ARTWORK_CACHE
        if cache.is_symlink():
            continue
        for extension in ARTWORK_EXTENSIONS:
            old_artwork = cache / (source.name + extension)
            new_artwork = cache / (target.name + extension)
            if old_artwork.is_file() and not old_artwork.is_symlink():
                artwork_pairs.append((old_artwork, new_artwork))
    artwork_sources = {source for source, _ in artwork_pairs}
    artwork_pairs = [(source, target) for source, target in artwork_pairs
                     if not target.exists() or target in artwork_sources]
    if artwork_pairs:
        move_pairs(artwork_pairs, f"{token}-artwork", "artwork")

    # AppleDouble files are Finder metadata, not audio.  Move them only when
    # the corresponding destination sidecar is not an existing static file;
    # never delete or overwrite a sidecar.
    sidecar_pairs: List[Tuple[Path, Path]] = []
    sidecar_sources: Set[Path] = set()
    for plan in valid:
        if plan.source == plan.target:
            continue
        old_sidecar = sidecar_path(plan.source)
        if old_sidecar.is_file():
            sidecar_sources.add(old_sidecar)
    for plan in valid:
        if plan.source == plan.target:
            continue
        old_sidecar = sidecar_path(plan.source)
        new_sidecar = sidecar_path(plan.target)
        if not old_sidecar.is_file():
            plan.sidecar_status = "absent"
        elif new_sidecar.exists() and new_sidecar not in sidecar_sources:
            plan.sidecar_status = "left-existing-destination"
        else:
            sidecar_pairs.append((old_sidecar, new_sidecar))
            plan.sidecar_status = "moved"
    if sidecar_pairs:
        move_pairs(sidecar_pairs, f"{token}-sidecar", "sidecar")


def build_parser(default_root: Path) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Make M4A/FLAC filenames title-only and update embedded title/artist tags."
    )
    parser.add_argument("--root", type=Path, default=default_root, help="library root (default: repository root)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="write a plan without changing files (default)")
    mode.add_argument("--apply", action="store_true", help="apply metadata and collision-safe renames")
    mode.add_argument(
        "--record-state",
        action="store_true",
        help="record current files as already normalized without changing them",
    )
    parser.add_argument("--limit", type=int, help="process at most this many tracks (useful for testing)")
    parser.add_argument("--report-dir", type=Path, help="directory for manifest and summary")
    parser.add_argument("--quiet", action="store_true", help="print only the final summary")
    parser.add_argument("--source-id", action="append", default=[], help="strip this known downloader ID suffix from a filename (repeatable)")
    parser.add_argument("--file", action="append", type=Path, default=[], help="process only this exact file under root (repeatable)")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    script_root = Path(__file__).resolve().parents[1]
    parser = build_parser(script_root)
    args = parser.parse_args(argv)
    root = args.root.expanduser().resolve()
    if not root.is_dir():
        parser.error(f"library root does not exist: {root}")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be a positive integer")
    if MP4 is None:
        print(f"error: mutagen is required to edit audio tags ({MUTAGEN_IMPORT_ERROR})", file=sys.stderr)
        return 2

    dry_run = not args.apply and not args.record_state
    all_tracks = discover_tracks(root)
    selected_paths = {path.expanduser().resolve() for path in args.file}
    if any(not path.is_relative_to(root) for path in selected_paths):
        parser.error("--file must be inside the selected root")
    tracks = [path for path in all_tracks if path.resolve() in selected_paths] if args.file else all_tracks
    tracks = tracks[: args.limit] if args.limit is not None else tracks
    normalized_state = load_state(root)
    plans = load_plans(root, tracks, normalized_state=normalized_state, source_ids=args.source_id)
    allocate_targets(plans, existing_paths=all_tracks)

    token = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + f"-{os.getpid()}"
    report_dir = args.report_dir.expanduser().resolve() if args.report_dir else root / "logs" / "metadata-normalization" / token

    if not args.quiet:
        print(f"Discovered {len(plans)} M4A/FLAC tracks under {root}")
    if args.record_state:
        for plan in plans:
            if not plan.error:
                plan.status = "state-recorded"
        state_file = save_state(root, plans, use_targets=False)
        for plan in plans:
            if not plan.error:
                plan.notes.append(f"state: {relative_path(root, state_file)}")
        manifest = write_report(report_dir, root, plans, dry_run=False, mode="record-state")
        print(f"Recorded {len(plans) - sum(bool(plan.error) for plan in plans)} tracks as normalized; state: {state_file}")
        print(f"Report: {manifest}")
        return 0

    if dry_run:
        if not args.quiet:
            for plan in plans:
                if plan.error or plan.source != plan.target or needs_tag_update(plan):
                    print(
                        f"PLAN {relative_path(root, plan.source)} -> {relative_path(root, plan.target)}"
                        f" | artist={plan.artist!r} | title={plan.title!r}"
                        + (f" | {plan.error}" if plan.error else "")
                    )
        for plan in plans:
            if not plan.error:
                plan.status = "would-update" if needs_tag_update(plan) else "unchanged"
                if plan.source != plan.target:
                    plan.status = "would-rename-and-update" if needs_tag_update(plan) else "would-rename"
    else:
        try:
            apply_plans(root, plans, token)
            state_file = save_state(root, plans)
            for plan in plans:
                if not plan.error:
                    plan.notes.append(f"state: {relative_path(root, state_file)}")
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            for plan in plans:
                if plan.status in {"planned", "metadata-updated"}:
                    plan.status = "failed"
                    plan.error = str(exc)
            write_report(report_dir, root, plans, dry_run=False)
            return 1

    manifest = write_report(report_dir, root, plans, dry_run)
    counts: Dict[str, int] = {}
    for plan in plans:
        counts[plan.status] = counts.get(plan.status, 0) + 1
    if args.quiet:
        print(f"Normalized {len(plans)} tracks; report: {manifest}")
    else:
        print("Summary: " + ", ".join(f"{key}={counts[key]}" for key in sorted(counts)))
        print(f"Report: {manifest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
