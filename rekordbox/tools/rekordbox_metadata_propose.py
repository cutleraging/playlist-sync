#!/usr/bin/env python3
"""Create a non-destructive Rekordbox XML metadata proposal from a TSV review."""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import re
from pathlib import Path
from typing import Dict, Optional, Sequence, Tuple
import xml.etree.ElementTree as ET

COLLECTION_TRACK_RE = re.compile(
    r"(?m)^[ \t]*<TRACK\b(?P<body>[^>]*?)(?:(?:/>)|(?:>.*?</TRACK>))[ \t]*\r?\n?",
    re.DOTALL,
)
TRACK_ID_RE = re.compile(r'\bTrackID="([^\"]*)"')


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_proposals(path: Path) -> Dict[str, Tuple[str, str]]:
    proposals: Dict[str, Tuple[str, str]] = {}
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle, delimiter="\t"):
            action = row.get("xml_action", "")
            if not action.startswith("UPDATE_XML_"):
                continue
            track_id = row.get("track_id", "")
            name = row.get("proposed_xml_name", "")
            artist = row.get("proposed_xml_artist", "")
            if not track_id or not name or not artist:
                raise ValueError(f"incomplete proposal for TrackID {track_id!r}")
            if track_id in proposals:
                raise ValueError(f"duplicate proposal for TrackID {track_id}")
            proposals[track_id] = (name, artist)
    return proposals


def replace_attribute(block: str, attribute: str, value: str) -> str:
    encoded = html.escape(value, quote=True)
    pattern = re.compile(rf'(\b{re.escape(attribute)}=")[^\"]*(")')
    updated, count = pattern.subn(rf"\g<1>{encoded}\g<2>", block, count=1)
    if count != 1:
        raise ValueError(f"TRACK block is missing {attribute} attribute")
    return updated


def build_proposed_xml(source_text: str, proposals: Dict[str, Tuple[str, str]]) -> Tuple[str, int]:
    playlist_marker = source_text.find("<PLAYLISTS")
    if playlist_marker < 0:
        raise ValueError("XML is missing PLAYLISTS section")
    collection_text = source_text[:playlist_marker]
    playlist_text = source_text[playlist_marker:]
    seen = set()
    changed = 0

    def replace_match(match: re.Match[str]) -> str:
        nonlocal changed
        block = match.group(0)
        track_id_match = TRACK_ID_RE.search(block)
        if track_id_match is None:
            return block
        track_id = track_id_match.group(1)
        proposal = proposals.get(track_id)
        if proposal is None:
            return block
        updated = replace_attribute(block, "Name", proposal[0])
        updated = replace_attribute(updated, "Artist", proposal[1])
        seen.add(track_id)
        changed += 1
        return updated

    updated_collection = COLLECTION_TRACK_RE.sub(replace_match, collection_text)
    missing = sorted(set(proposals) - seen)
    if missing:
        raise ValueError(f"proposal TrackIDs not found in collection: {', '.join(missing)}")
    return updated_collection + playlist_text, changed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Write a proposed Rekordbox XML metadata copy.")
    parser.add_argument("--xml", type=Path, required=True, help="validated source XML")
    parser.add_argument("--proposals", type=Path, required=True, help="title-cleanup-proposals.tsv")
    parser.add_argument("--output", type=Path, required=True, help="new proposed XML path")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    source = args.xml.expanduser().resolve()
    proposals_path = args.proposals.expanduser().resolve()
    output = args.output.expanduser().resolve()
    if not source.is_file():
        raise SystemExit(f"source XML does not exist: {source}")
    if not proposals_path.is_file():
        raise SystemExit(f"proposal table does not exist: {proposals_path}")
    if source == output:
        raise SystemExit("refusing to overwrite source XML; choose a new --output path")

    proposals = load_proposals(proposals_path)
    source_text = source.read_text(encoding="utf-8")
    proposed_text, changed = build_proposed_xml(source_text, proposals)
    ET.fromstring(proposed_text)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(proposed_text, encoding="utf-8")
    print(f"PROPOSALS={len(proposals)}")
    print(f"XML_TRACKS_UPDATED={changed}")
    print(f"SOURCE_SHA256={sha256(source)}")
    print(f"PROPOSED_SHA256={sha256(output)}")
    print(f"PROPOSED_XML={output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
