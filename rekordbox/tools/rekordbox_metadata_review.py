#!/usr/bin/env python3
"""Create a non-destructive review of audio metadata versus Rekordbox XML.

The sync normalizer is authoritative for M4A filenames and embedded title/
artist tags.  This report compares those values with the XML collection and
lists only changes that could be applied safely from readable M4A metadata.
It never changes audio files or XML.
"""

from __future__ import annotations

import argparse
import csv
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

SCRIPT_DIRECTORY = Path(__file__).resolve().parent
REPOSITORY_DIRECTORY = SCRIPT_DIRECTORY.parents[1]
CODE_DIRECTORY = REPOSITORY_DIRECTORY / "code"
for import_directory in (SCRIPT_DIRECTORY, CODE_DIRECTORY):
    if str(import_directory) not in sys.path:
        sys.path.insert(0, str(import_directory))

import normalize_track_metadata as normalizer  # noqa: E402
import rekordbox_reconcile as audit  # noqa: E402


def write_tsv(path: Path, fields: Sequence[str], rows: Iterable[Mapping[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fields), delimiter="\t", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fields})


def relative(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def collection_tracks(document: ET.Element) -> List[ET.Element]:
    collection = document.find("COLLECTION")
    return list(collection.findall("TRACK")) if collection is not None else []


def media_tags(path: Path) -> Tuple[str, str, str]:
    """Read readable audio tags using the same metadata fallback as the audit."""

    try:
        audio = audit.MutagenFile(path, easy=False)
        if audio is None:
            return "", "", "unreadable"
        tags = getattr(audio, "tags", None) or {}
        title = audit.first_text(tags.get("©nam", "")) or audit.first_text(tags.get("TIT2", ""))
        artist = audit.first_text(tags.get("©ART", "")) or audit.first_text(tags.get("TPE1", ""))
        return title, artist, "readable"
    except Exception as exc:  # pragma: no cover - decoder-specific failures
        return "", "", f"unreadable:{type(exc).__name__}"


def build_rows(root: Path, xml_path: Path) -> Tuple[List[Dict[str, object]], Counter]:
    document = ET.parse(xml_path).getroot()
    normalizer_tracks = normalizer.discover_tracks(root)
    normalizer_plans = normalizer.load_plans(
        root,
        normalizer_tracks,
        normalized_state=normalizer.load_state(root),
    )
    normalizer.allocate_targets(normalizer_plans, existing_paths=normalizer_tracks)
    plans_by_path = {plan.source.resolve(): plan for plan in normalizer_plans}

    rows: List[Dict[str, object]] = []
    counts: Counter = Counter()
    for track in collection_tracks(document):
        location = track.attrib.get("Location", "")
        path, location_kind = audit.parse_location(location)
        if path is None:
            row = {
                "track_id": track.attrib.get("TrackID", ""),
                "relative_path": "",
                "file_type": "unknown",
                "current_filename": "",
                "proposed_filename": "",
                "xml_name": track.attrib.get("Name", ""),
                "proposed_xml_name": "",
                "xml_artist": track.attrib.get("Artist", ""),
                "proposed_xml_artist": "",
                "filename_action": "MANUAL_REVIEW_INVALID_LOCATION",
                "xml_action": "MANUAL_REVIEW_INVALID_LOCATION",
                "reason": f"unparseable {location_kind} location",
            }
            rows.append(row)
            counts["invalid_location"] += 1
            continue

        path = path.resolve()
        rel = relative(root, path)
        suffix = path.suffix.lower()
        plan = plans_by_path.get(path)
        filename_target = plan.target if plan is not None else path
        filename_action = "UNCHANGED"
        if plan is not None and plan.error:
            filename_action = "MANUAL_REVIEW_NORMALIZER_ERROR"
        elif filename_target != path:
            filename_action = "RENAME_AUDIO_FILE"

        current_name = track.attrib.get("Name", "")
        current_artist = track.attrib.get("Artist", "")
        proposed_name = current_name
        proposed_artist = current_artist
        xml_action = "UNCHANGED"
        reason = ""

        if suffix == ".m4a":
            if plan is not None and plan.error:
                xml_action = "MANUAL_REVIEW_UNREADABLE_M4A"
                reason = plan.error
                counts["unreadable_m4a"] += 1
            else:
                media_title, media_artist, media_status = media_tags(path)
                if media_status != "readable" or not media_title or not media_artist:
                    xml_action = "MANUAL_REVIEW_INCOMPLETE_M4A_TAGS"
                    reason = media_status if media_status != "readable" else "missing embedded title or artist"
                    counts["incomplete_m4a_tags"] += 1
                else:
                    proposed_name = media_title
                    proposed_artist = media_artist
                    changed_name = current_name != proposed_name
                    changed_artist = current_artist != proposed_artist
                    if changed_name or changed_artist:
                        actions = []
                        if changed_name:
                            actions.append("NAME")
                            counts["xml_name_changes"] += 1
                        if changed_artist:
                            actions.append("ARTIST")
                            counts["xml_artist_changes"] += 1
                        xml_action = "UPDATE_XML_" + "+".join(actions)
                        reason = "sync normalizer metadata versus XML"
                        counts["xml_rows_with_changes"] += 1
                    else:
                        counts["unchanged_m4a"] += 1
        elif suffix == ".wav":
            xml_action = "PRESERVE_XML_WAV"
            reason = "WAV has no embedded title/artist metadata; retain existing XML metadata"
            counts["wav_preserved"] += 1
        else:
            xml_action = "MANUAL_REVIEW_UNSUPPORTED_AUDIO"
            reason = f"unsupported extension for this normalizer: {suffix}"
            counts["unsupported_audio"] += 1

        if filename_action == "RENAME_AUDIO_FILE":
            counts["audio_filename_changes"] += 1

        rows.append(
            {
                "track_id": track.attrib.get("TrackID", ""),
                "relative_path": rel,
                "file_type": suffix.lstrip(".") or "unknown",
                "current_filename": rel,
                "proposed_filename": relative(root, filename_target),
                "xml_name": current_name,
                "proposed_xml_name": proposed_name,
                "xml_artist": current_artist,
                "proposed_xml_artist": proposed_artist,
                "filename_action": filename_action,
                "xml_action": xml_action,
                "reason": reason,
            }
        )

    counts["xml_tracks"] = len(rows)
    counts["m4a_tracks"] = sum(row["file_type"] == "m4a" for row in rows)
    counts["wav_tracks"] = sum(row["file_type"] == "wav" for row in rows)
    counts["proposed_rows"] = sum(
        row["filename_action"] == "RENAME_AUDIO_FILE" or str(row["xml_action"]).startswith("UPDATE_XML_")
        for row in rows
    )
    return rows, counts


def build_parser(default_root: Path) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Review M4A metadata and Rekordbox XML names/artists.")
    parser.add_argument("--root", type=Path, default=default_root)
    parser.add_argument("--xml", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    default_root = Path(__file__).resolve().parents[1]
    parser = build_parser(default_root)
    args = parser.parse_args(argv)
    root = args.root.expanduser().resolve()
    xml_path = args.xml.expanduser().resolve()
    output_dir = args.output_dir.expanduser().resolve()
    if not root.is_dir():
        parser.error(f"library root does not exist: {root}")
    if not xml_path.is_file():
        parser.error(f"XML file does not exist: {xml_path}")

    rows, counts = build_rows(root, xml_path)
    fields = [
        "track_id",
        "relative_path",
        "file_type",
        "current_filename",
        "proposed_filename",
        "xml_name",
        "proposed_xml_name",
        "xml_artist",
        "proposed_xml_artist",
        "filename_action",
        "xml_action",
        "reason",
    ]
    proposal_rows = [
        row
        for row in rows
        if row["filename_action"] == "RENAME_AUDIO_FILE"
        or str(row["xml_action"]).startswith("UPDATE_XML_")
    ]
    exception_rows = [
        row
        for row in rows
        if str(row["xml_action"]).startswith("MANUAL_REVIEW_")
        or row["xml_action"] == "PRESERVE_XML_WAV"
    ]
    write_tsv(output_dir / "title-cleanup-proposals.tsv", fields, proposal_rows)
    write_tsv(output_dir / "title-cleanup-exceptions.tsv", fields, exception_rows)
    write_tsv(output_dir / "title-cleanup-audit.tsv", fields, rows)

    summary_rows = [{"metric": key, "value": counts[key]} for key in sorted(counts)]
    write_tsv(output_dir / "summary.tsv", ["metric", "value"], summary_rows)
    print(f"XML_TRACKS={counts['xml_tracks']}")
    print(f"M4A_TRACKS={counts['m4a_tracks']}")
    print(f"WAV_TRACKS={counts['wav_tracks']}")
    print(f"AUDIO_FILENAME_CHANGES={counts['audio_filename_changes']}")
    print(f"XML_ROWS_WITH_PROPOSED_CHANGES={counts['xml_rows_with_changes']}")
    print(f"UNREADABLE_M4A={counts['unreadable_m4a']}")
    print(f"WAV_PRESERVED={counts['wav_preserved']}")
    print(f"OUTPUT_DIR={output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
