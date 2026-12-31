#!/usr/bin/env python3
"""Create a Rekordbox XML copy whose file locations include playlists/."""

from __future__ import annotations

import argparse
import hashlib
import re
from pathlib import Path
from typing import Optional, Sequence
from urllib.parse import quote
import xml.etree.ElementTree as ET


LOCATION_RE = re.compile(r'(?P<prefix>\bLocation=")(?P<location>[^"]*)(?P<suffix>")')


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def relocate(text: str, old_root: Path, new_root: Path) -> tuple[str, int]:
    old_prefix = "file://localhost" + quote(str(old_root.resolve()), safe="/") + "/"
    new_prefix = "file://localhost" + quote(str(new_root.resolve()), safe="/") + "/"
    changed = 0

    def update(match: re.Match[str]) -> str:
        nonlocal changed
        location = match.group("location")
        if not location.startswith(old_prefix):
            return match.group(0)
        changed += 1
        return f"{match.group('prefix')}{new_prefix}{location[len(old_prefix):]}{match.group('suffix')}"

    return LOCATION_RE.sub(update, text), changed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Relocate Rekordbox XML file locations into playlists/.")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--old-root", type=Path, required=True)
    parser.add_argument("--new-root", type=Path, required=True)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    source = args.input.expanduser().resolve()
    output = args.output.expanduser().resolve()
    old_root = args.old_root.expanduser().resolve()
    new_root = args.new_root.expanduser().resolve()
    if source == output:
        raise SystemExit("refusing to overwrite the input XML")
    text = source.read_text(encoding="utf-8")
    updated, changed = relocate(text, old_root, new_root)
    ET.fromstring(updated)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(updated, encoding="utf-8")
    print(f"LOCATIONS_UPDATED={changed}")
    print(f"SOURCE_SHA256={sha256(source)}")
    print(f"OUTPUT_SHA256={sha256(output)}")
    print(f"OUTPUT={output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
