#!/usr/bin/env python3
"""Finalize the reviewed SSD-only Rekordbox XML merge.

The input review directory is produced by ``rekordbox_ssd_review.py``.  This
step applies the explicit human decisions for the remaining collision groups,
removes the unresolved missing entries, and writes a new XML artifact.  The
original export and all media files remain untouched.
"""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set
import xml.etree.ElementTree as ET


SCRIPT_DIRECTORY = Path(__file__).resolve().parent
if str(SCRIPT_DIRECTORY) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIRECTORY))

import rekordbox_reconcile as audit  # noqa: E402
import rekordbox_ssd_review as review  # noqa: E402


# The canonical choices preserve the richer cue analysis when one duplicate
# has a substantially denser beat grid; otherwise the playlist-linked entry
# is retained.  All of these files are the same physical SSD target confirmed
# by the review report.
MANUAL_MERGES: Dict[str, str] = {
    "82579303": "51105186",  # Spearhead: 51105186 has the richer beat grid.
    "101899705": "233258566",  # #1s HIP HOP: 233258566 has the richer beat grid.
    "101308336": "220954235",  # Axel F: retain the playlist-linked entry.
    "49424552": "142221107",  # 140 BPM: retain the playlist-linked entry.
    "145414191": "97670972",  # Hawt: retain the playlist-linked entry.
    "217270671": "155489682",  # Eyes on Fire: preserve the richer beat grid.
    "103376660": "155489682",  # Eyes on Fire stale external record.
    "23529160": "86077845",  # DRUGS: preserve the richer beat grid.
    "27481570": "86077845",  # DRUGS stale missing record.
}

MANUAL_CANONICAL_PATHS: Dict[str, str] = {
    "51105186": "Drum and Bass/Spearhead Records (3).m4a",
    "233258566": "Throwback/#1s HIP HOP.m4a",
    "220954235": "Acapella/Axel F (Acapella - Vocals only).m4a",
    "142221107": "Acapella/140 BPM.m4a",
    "97670972": "Glass Cafe Round 2/Hawt.m4a",
    "155489682": "Chill Bass/Eyes On Fire (Zeds Dead Remix).m4a",
    "86077845": "Trap/DRUGS.m4a",
}


def read_tsv(path: Path) -> List[Dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle, delimiter="\t"))


def write_tsv(path: Path, fields: Sequence[str], rows: Iterable[Mapping[str, object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fields), delimiter="\t", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fields})


def ensure_target_files(root: Path) -> Dict[str, str]:
    updates: Dict[str, str] = {}
    for track_id, relative in MANUAL_CANONICAL_PATHS.items():
        target = (root / relative).resolve()
        if not audit.path_within(target, root) or not target.is_file():
            raise ValueError(f"manual target is not an existing managed file: {relative}")
        updates[track_id] = str(target)
    return updates


def existing_collection_ids(xml_text: str) -> Set[str]:
    document = ET.fromstring(xml_text)
    collection = document.find("COLLECTION")
    if collection is None:
        raise ValueError("XML has no COLLECTION")
    return {track.attrib.get("TrackID", "") for track in collection.findall("TRACK")}


def validate_all_files_exist(xml_text: str, root: Path) -> int:
    document = ET.fromstring(xml_text)
    collection = document.find("COLLECTION")
    if collection is None:
        raise ValueError("final XML has no COLLECTION")
    missing = []
    for track in collection.findall("TRACK"):
        location = track.attrib.get("Location", "")
        decoded, location_type = audit.parse_location(location)
        if location_type != "file" or decoded is None or not audit.path_within(decoded, root):
            raise ValueError(f"final XML has non-SSD location: {track.attrib.get('TrackID', '')}")
        if not decoded.is_file():
            missing.append((track.attrib.get("TrackID", ""), str(decoded)))
    if missing:
        sample = "; ".join(f"{track_id}:{path}" for track_id, path in missing[:5])
        raise ValueError(f"final XML still has {len(missing)} missing files ({sample})")
    return len(collection.findall("TRACK"))


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xml", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--review-dir", type=Path, required=True)
    parser.add_argument("--output-xml", type=Path, required=True)
    args = parser.parse_args(argv)

    xml_path = args.xml.expanduser().resolve()
    root = args.root.expanduser().resolve()
    review_dir = args.review_dir.expanduser().resolve()
    output_xml = args.output_xml.expanduser().resolve()
    review_xml = review_dir / "260805_collection.ssd-only-review.proposed.xml"
    merge_plan_path = review_dir / "rename-merge-plan.tsv"
    missing_review_path = review_dir / "missing-entry-review.tsv"
    for path in (xml_path, review_xml, merge_plan_path, missing_review_path):
        if not path.is_file():
            print(f"ERROR: required file not found: {path}", file=sys.stderr)
            return 2
    if not root.is_dir():
        print(f"ERROR: managed root not found: {root}", file=sys.stderr)
        return 2

    try:
        with review_xml.open("r", encoding="utf-8", newline="") as handle:
            proposed_text = handle.read()
        with xml_path.open("r", encoding="utf-8", newline="") as handle:
            source_text = handle.read()
        merge_rows = read_tsv(merge_plan_path)
        missing_rows = read_tsv(missing_review_path)

        # The review candidate has already applied all automatic merges and
        # strict out-of-root removals.  Only the explicit remaining collision
        # decisions are applied here.
        review_ids = {row.get("track_id", "") for row in missing_rows if row.get("track_id")}
        canonical_ids = set(MANUAL_CANONICAL_PATHS)
        extra_duplicate_ids = set(MANUAL_MERGES)
        remove_ids = (review_ids - canonical_ids) | extra_duplicate_ids
        remove_ids -= canonical_ids

        location_updates = ensure_target_files(root)
        updated_text, removed_count, changed_locations = review.replace_collection_tracks(
            proposed_text, remove_ids, location_updates
        )
        updated_text, playlist_replacements = review.replace_playlist_keys(
            updated_text, MANUAL_MERGES
        )

        current_ids = existing_collection_ids(updated_text)
        expected_count = len(current_ids)
        updated_text = review.update_collection_count(updated_text, expected_count)
        review.validate_proposed_xml(updated_text, root, expected_count, remove_ids)
        final_count = validate_all_files_exist(updated_text, root)
        if final_count != expected_count:
            raise ValueError("final collection count changed during validation")

        output_xml.parent.mkdir(parents=True, exist_ok=True)
        with output_xml.open("w", encoding="utf-8", newline="") as handle:
            handle.write(updated_text)

        source_ids = existing_collection_ids(source_text)
        final_ids = existing_collection_ids(updated_text)
        if not final_ids.issubset(source_ids):
            raise ValueError("final XML contains a TrackID absent from the source XML")

        manifest_rows = []
        for stale, canonical in sorted(MANUAL_MERGES.items()):
            manifest_rows.append(
                {
                    "stale_track_id": stale,
                    "canonical_track_id": canonical,
                    "canonical_path": MANUAL_CANONICAL_PATHS.get(canonical, ""),
                    "action": "MANUAL_MERGE",
                    "notes": "playlist keys were reassigned when present; stale collection entry removed",
                }
            )
        for row in sorted(missing_rows, key=lambda item: item.get("track_id", "")):
            track_id = row.get("track_id", "")
            if track_id in canonical_ids:
                continue
            manifest_rows.append(
                {
                    "stale_track_id": track_id,
                    "canonical_track_id": "",
                    "canonical_path": "",
                    "action": "REMOVE_MISSING_ENTRY",
                    "notes": row.get("notes", ""),
                }
            )

        manifest_path = output_xml.with_name("final-merge-manifest.tsv")
        write_tsv(
            manifest_path,
            ["stale_track_id", "canonical_track_id", "canonical_path", "action", "notes"],
            manifest_rows,
        )
        summary_path = output_xml.with_name("final-summary.tsv")
        automatic_merges = sum(row.get("action") == "MERGE_TO_EXISTING_SSD_OWNER" for row in merge_rows)
        write_tsv(
            summary_path,
            ["metric", "value"],
            [
                {"metric": "source_xml", "value": str(xml_path)},
                {"metric": "review_xml", "value": str(review_xml)},
                {"metric": "automatic_merges_already_applied", "value": automatic_merges},
                {"metric": "manual_merge_rows", "value": len(MANUAL_MERGES)},
                {"metric": "missing_review_rows_removed", "value": len(remove_ids - extra_duplicate_ids)},
                {"metric": "collection_tracks_removed_this_step", "value": removed_count},
                {"metric": "location_changes_this_step", "value": changed_locations},
                {"metric": "playlist_key_replacements_this_step", "value": playlist_replacements},
                {"metric": "final_collection_tracks", "value": final_count},
                {"metric": "final_xml", "value": str(output_xml)},
                {"metric": "final_manifest", "value": str(manifest_path)},
            ],
        )
    except (ET.ParseError, OSError, ValueError) as exc:
        print(f"ERROR: finalization failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(f"AUTOMATIC_MERGES_ALREADY_APPLIED={automatic_merges}")
    print(f"MANUAL_MERGES={len(MANUAL_MERGES)}")
    print(f"REMOVED_THIS_STEP={removed_count}")
    print(f"PLAYLIST_KEY_REPLACEMENTS_THIS_STEP={playlist_replacements}")
    print(f"FINAL_COLLECTION_TRACKS={final_count}")
    print(f"FINAL_XML={output_xml}")
    print(f"FINAL_MANIFEST={manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
