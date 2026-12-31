#!/usr/bin/env python3
"""Move the managed library into playlists/, logs/, and rekordbox/ safely."""

from __future__ import annotations

import csv
import shutil
from pathlib import Path
from typing import Iterable, List, Sequence, Tuple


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
SUPPORT_DIRECTORIES = {
    ".migration-backups",
    ".playlist-archives",
    "code",
    "logs",
    "playlists",
    "rekordbox",
    "spotify",
}


def contains_audio(path: Path) -> bool:
    return any(
        candidate.is_file()
        and not candidate.is_symlink()
        and not candidate.name.startswith("._")
        and candidate.suffix.casefold() in AUDIO_SUFFIXES
        for candidate in path.rglob("*")
    )


def ensure_absent(paths: Iterable[Path]) -> None:
    conflicts = [str(path) for path in paths if path.exists()]
    if conflicts:
        raise RuntimeError("refusing to overwrite existing destinations: " + ", ".join(conflicts))


def move(source: Path, destination: Path, manifest: List[Tuple[str, str, str]]) -> None:
    if not source.exists():
        raise RuntimeError(f"required source is missing: {source}")
    ensure_absent([destination])
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(source), str(destination))
    manifest.append(("move", str(source), str(destination)))


def move_if_present(source: Path, destination: Path, manifest: List[Tuple[str, str, str]]) -> None:
    if source.exists():
        move(source, destination, manifest)


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    playlists = root / "playlists"
    rekordbox = root / "rekordbox"
    manifest: List[Tuple[str, str, str]] = []

    song_directories = [
        path
        for path in sorted(root.iterdir(), key=lambda item: item.name.casefold())
        if path.is_dir() and not path.name.startswith(".") and path.name not in SUPPORT_DIRECTORIES and contains_audio(path)
    ]
    playlists.mkdir(parents=True, exist_ok=True)
    rekordbox.mkdir(parents=True, exist_ok=True)
    (rekordbox / "source").mkdir(parents=True, exist_ok=True)
    (rekordbox / "exports").mkdir(parents=True, exist_ok=True)
    (rekordbox / "reports").mkdir(parents=True, exist_ok=True)
    (rekordbox / "metadata-cleanup").mkdir(parents=True, exist_ok=True)
    (rekordbox / "tools").mkdir(parents=True, exist_ok=True)

    for directory in song_directories:
        move(directory, playlists / directory.name, manifest)
        move_if_present(root / f"._{directory.name}", playlists / f"._{directory.name}", manifest)

    move(root / "260805_collection.xml", rekordbox / "source" / "260805_collection.xml", manifest)
    move(root / "logs" / "rekordbox-reconciliation", rekordbox / "reports" / "rekordbox-reconciliation", manifest)
    for report_name in ("title-only-audit-20260805", "title-cleanup-review-20260805"):
        move(
            root / "logs" / "metadata-normalization" / report_name,
            rekordbox / "metadata-cleanup" / report_name,
            manifest,
        )

    move_if_present(
        root / "logs" / "._rekordbox-reconciliation",
        rekordbox / "reports" / "._rekordbox-reconciliation",
        manifest,
    )
    for report_name in ("title-only-audit-20260805", "title-cleanup-review-20260805"):
        move_if_present(
            root / "logs" / "metadata-normalization" / f"._{report_name}",
            rekordbox / "metadata-cleanup" / f"._{report_name}",
            manifest,
        )

    for tool_name in (
        "rekordbox_finalize_merge.py",
        "rekordbox_metadata_propose.py",
        "rekordbox_metadata_review.py",
        "rekordbox_reconcile.py",
        "rekordbox_relocate_xml.py",
        "rekordbox_ssd_review.py",
    ):
        move_if_present(root / "code" / tool_name, rekordbox / "tools" / tool_name, manifest)

    for filename in ("archive.txt", "youtube_cookies.txt"):
        move(root / filename, root / "logs" / filename, manifest)
        move_if_present(root / f"._{filename}", root / "logs" / f"._{filename}", manifest)

    manifest_path = rekordbox / "organization-manifest.tsv"
    with manifest_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(("action", "source", "destination"))
        writer.writerows(manifest)
    print(f"SONG_DIRECTORIES_MOVED={len(song_directories)}")
    print(f"REKORDBOX_AND_SUPPORT_MOVES={len(manifest) - len(song_directories)}")
    print(f"MANIFEST={manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
