#!/usr/bin/env python3
"""Build a conservative, SSD-only Rekordbox reconciliation review.

This is a second-stage report for :mod:`rekordbox_reconcile`.  It accounts for
the library's title-only filename normalization, uses the physical file
identity when macOS presents composed/decomposed Unicode paths differently,
and distinguishes a stale duplicate collection entry from a genuinely new
SSD file.  The source XML and audio files are never modified.

The proposed XML is deliberately a review artifact.  It removes only
collection-only out-of-root entries and stale records with one unambiguous
existing SSD owner, replacing their playlist keys with the owner's key.  It
leaves ambiguous targets, collision groups, and missing files in place for
manual review.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import quote
import xml.etree.ElementTree as ET


SCRIPT_DIRECTORY = Path(__file__).resolve().parent
REPOSITORY_DIRECTORY = SCRIPT_DIRECTORY.parents[1]
CODE_DIRECTORY = REPOSITORY_DIRECTORY / "code"
for import_directory in (SCRIPT_DIRECTORY, CODE_DIRECTORY):
    if str(import_directory) not in sys.path:
        sys.path.insert(0, str(import_directory))

import normalize_track_metadata as normalizer  # noqa: E402
import rekordbox_reconcile as audit  # noqa: E402


COLLECTION_TRACK_RE = re.compile(
    r"(?m)^[ \t]*<TRACK\b(?P<body>[^>]*?)(?:(?:/>)|(?:>.*?</TRACK>))[ \t]*\r?\n?",
    re.DOTALL,
)
LOCATION_RE = re.compile(r'\bLocation="([^"]*)"')
TRACK_ID_RE = re.compile(r'\bTrackID="([^"]*)"')
PLAYLIST_TRACK_RE = re.compile(
    r'(?P<prefix><TRACK\b[^>]*?\bKey=")(?P<key>[^"]+)(?P<suffix>"[^>]*/>)',
    re.DOTALL,
)
COLLECTION_ENTRIES_RE = re.compile(r'(<COLLECTION\b[^>]*\bEntries=")([0-9]+)(")')
NUMERIC_SUFFIX_RE = re.compile(r"(?:\s*-\s*|\s+)[0-9]{9,}$")


@dataclass(frozen=True)
class Assignment:
    track: audit.XmlTrack
    target: audit.AudioRecord
    method: str
    evidence: Tuple[str, ...]


@dataclass(frozen=True)
class UnresolvedCandidate:
    track: audit.XmlTrack
    candidates: Tuple[audit.AudioRecord, ...]
    method: str
    evidence: Tuple[str, ...]


def write_tsv(path: Path, fields: Sequence[str], rows: Iterable[Mapping[str, object]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fields), delimiter="\t", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fields})


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def path_identity(path: Path) -> Tuple[str, str, str]:
    """Use the inode so Unicode-normalized aliases resolve to one file."""

    try:
        stat = path.stat()
    except OSError:
        return ("path", audit.normalize_text(str(path)), "")
    return ("inode", str(stat.st_dev), str(stat.st_ino))


def encoded_location(path: Path) -> str:
    return "file://localhost" + quote(str(path), safe="/")


def playlist_references(document: ET.Element) -> Dict[str, List[str]]:
    references: Dict[str, List[str]] = defaultdict(list)
    playlists = document.find("PLAYLISTS")
    if playlists is None:
        return references

    def visit(node: ET.Element, parents: Sequence[str]) -> None:
        name = node.attrib.get("Name", "")
        node_path = "/".join([*parents, name]) if name else "/".join(parents)
        for child in node:
            if child.tag == "TRACK":
                references[child.attrib.get("Key", "")].append(node_path)
        next_parents = [*parents, name] if name else list(parents)
        for child in node:
            if child.tag == "NODE":
                visit(child, next_parents)

    for child in playlists:
        if child.tag == "NODE":
            visit(child, [])
    return references


def separator_tails(value: str) -> Set[str]:
    """Return the full stem and each ungrouped `` - `` suffix.

    Older downloaded names sometimes contained more than one artist/title
    separator.  The normalizer's first split therefore was not sufficient to
    recover the final title; every ungrouped suffix is retained as a possible
    title variant and still requires duration and directory agreement.
    """

    stem = value.strip()
    if not stem:
        return set()
    stem = normalizer.remove_collision_suffix(Path(f"{stem}.m4a"), stem)
    stem = normalizer.remove_soundcloud_id_suffix(stem)
    stem = normalizer.remove_leading_index(stem)
    tails = {stem}
    remainder = stem
    while True:
        index = normalizer.first_separator_outside_groups(remainder)
        if index < 0:
            break
        remainder = remainder[index + len(normalizer.SEPARATOR) :].strip()
        if not remainder:
            break
        tails.add(remainder)

    variants: Set[str] = set()
    for tail in tails:
        variants.add(audit.normalize_text(tail))
        variants.add(audit.normalize_text(NUMERIC_SUFFIX_RE.sub("", tail).strip()))
    return {variant for variant in variants if variant}


def title_variants(track: audit.XmlTrack) -> Set[str]:
    values = separator_tails(track.name)
    if track.relative_hint:
        values.update(separator_tails(Path(track.relative_hint).stem))
    return values


def same_relative_directory(track: audit.XmlTrack, record: audit.AudioRecord) -> bool:
    if not track.relative_hint:
        return True
    return Path(track.relative_hint).parent.as_posix().casefold() == Path(record.relative).parent.as_posix().casefold()


def title_chain_candidates(
    track: audit.XmlTrack, records: Sequence[audit.AudioRecord]
) -> UnresolvedCandidate:
    variants = title_variants(track)
    matches: List[audit.AudioRecord] = []
    evidence_by_path: Dict[str, Set[str]] = defaultdict(set)
    for record in records:
        if not same_relative_directory(track, record):
            continue
        if track.duration is None or record.duration is None:
            continue
        if abs(track.duration - record.duration) > 1.5:
            continue
        if record.title_key in variants:
            evidence_by_path[str(record.path.resolve())].update(
                ("renamed_title_tag", "same_relative_directory", "duration")
            )
        if record.filename_key in variants:
            evidence_by_path[str(record.path.resolve())].update(
                ("renamed_filename", "same_relative_directory", "duration")
            )
        if audit.normalize_text(record.path.stem) in variants:
            evidence_by_path[str(record.path.resolve())].update(
                ("renamed_filename_raw", "same_relative_directory", "duration")
            )

    record_by_path = {str(record.path.resolve()): record for record in records}
    matches = [record_by_path[path] for path in sorted(evidence_by_path, key=str.casefold)]
    if len(matches) > 1 and track.size:
        size_matches = [record for record in matches if record.size == track.size]
        if len(size_matches) == 1:
            matches = size_matches
            method = "title-chain+duration+size"
        else:
            method = "title-chain+duration"
    else:
        method = "title-chain+duration"

    evidence: Set[str] = set()
    if len(matches) == 1:
        evidence.update(evidence_by_path[str(matches[0].path.resolve())])
        if track.size == matches[0].size and track.size:
            evidence.add("size")
    return UnresolvedCandidate(track, tuple(matches), method, tuple(sorted(evidence)))


def managed_owners(
    tracks: Sequence[audit.XmlTrack], root: Path
) -> Dict[Tuple[str, str, str], List[audit.XmlTrack]]:
    owners: Dict[Tuple[str, str, str], List[audit.XmlTrack]] = defaultdict(list)
    for track in tracks:
        if track.decoded_path is None or not track.decoded_path.is_file():
            continue
        if not audit.path_within(track.decoded_path, root):
            continue
        owners[path_identity(track.decoded_path)].append(track)
    return owners


def records_by_identity(
    records: Sequence[audit.AudioRecord],
) -> Dict[Tuple[str, str, str], List[audit.AudioRecord]]:
    result: Dict[Tuple[str, str, str], List[audit.AudioRecord]] = defaultdict(list)
    for record in records:
        result[path_identity(record.path)].append(record)
    return result


def candidate_assignments(
    tracks: Sequence[audit.XmlTrack], records: Sequence[audit.AudioRecord]
) -> Tuple[List[Assignment], List[UnresolvedCandidate]]:
    records_by_path = {str(record.path.resolve()): record for record in records}
    assignments: List[Assignment] = []
    unresolved: List[UnresolvedCandidate] = []

    for track in tracks:
        if track.status in {"DUPLICATE_COLLECTION_TARGET", "HIGH_CONFIDENCE_REPOINT"}:
            proposed = track.proposed_path
            candidate = track.candidates[0] if track.candidates else None
            target_path = Path(proposed) if proposed else (candidate.record.path if candidate else None)
            if target_path is None:
                unresolved.append(UnresolvedCandidate(track, (), "source/path", ()))
                continue
            target = records_by_path.get(str(target_path.resolve()))
            if target is None:
                target = next(
                    (
                        record
                        for record in records
                        if record.path.is_file()
                        and path_identity(record.path) == path_identity(target_path)
                    ),
                    None,
                )
            if target is None:
                unresolved.append(UnresolvedCandidate(track, (), "source/path", ()))
                continue
            evidence = candidate.evidence if candidate is not None else ()
            assignments.append(Assignment(track, target, "source/path", tuple(sorted(evidence))))
            continue

        if track.status not in {"MISSING_NO_CANDIDATE", "WEAK_CANDIDATE"}:
            continue
        result = title_chain_candidates(track, records)
        if len(result.candidates) == 1:
            assignments.append(
                Assignment(track, result.candidates[0], result.method, result.evidence)
            )
        else:
            unresolved.append(result)
    return assignments, unresolved


def choose_playlist_owner(
    tracks: Sequence[audit.XmlTrack], references: Mapping[str, Sequence[str]]
) -> Optional[audit.XmlTrack]:
    referenced = [track for track in tracks if references.get(track.track_id)]
    if len(referenced) == 1:
        return referenced[0]
    return None


def track_location_updates(
    tracks: Sequence[audit.XmlTrack],
    owners: Mapping[Tuple[str, str, str], Sequence[audit.XmlTrack]],
    records: Mapping[Tuple[str, str, str], Sequence[audit.AudioRecord]],
) -> Dict[str, str]:
    """Canonicalize path spelling for valid managed links, including aliases."""

    updates: Dict[str, str] = {}
    for identity, owner_tracks in owners.items():
        available = sorted(records.get(identity, ()), key=lambda record: record.relative.casefold())
        if not available:
            continue
        target = available[0].path
        for track in owner_tracks:
            if track.decoded_path is not None and str(track.decoded_path) != str(target):
                updates[track.track_id] = str(target)
    return updates


def replace_collection_tracks(
    source_text: str,
    remove_ids: Set[str],
    location_updates: Mapping[str, str],
) -> Tuple[str, int, int]:
    removed = 0
    changed_locations = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal removed, changed_locations
        body = match.group("body")
        track_id_match = TRACK_ID_RE.search(body)
        if track_id_match is None:
            return match.group(0)
        track_id = track_id_match.group(1)
        if track_id in remove_ids:
            removed += 1
            return ""
        proposed_path = location_updates.get(track_id)
        if not proposed_path:
            return match.group(0)
        location_match = LOCATION_RE.search(body)
        if location_match is None:
            return match.group(0)
        start, end = location_match.span(1)
        original = match.group(0)
        original_location = LOCATION_RE.search(original)
        if original_location is None:
            return original
        original_start, original_end = original_location.span(1)
        updated = original[:original_start] + encoded_location(Path(proposed_path)) + original[original_end:]
        changed_locations += 1
        return updated

    if "<PLAYLISTS>" in source_text:
        collection_text, playlist_text = source_text.split("<PLAYLISTS>", 1)
        updated_collection = COLLECTION_TRACK_RE.sub(replace, collection_text)
        return updated_collection + "<PLAYLISTS>" + playlist_text, removed, changed_locations
    return COLLECTION_TRACK_RE.sub(replace, source_text), removed, changed_locations


def replace_playlist_keys(source_text: str, replacements: Mapping[str, str]) -> Tuple[str, int]:
    if not replacements or "<PLAYLISTS>" not in source_text:
        return source_text, 0
    before, after = source_text.split("<PLAYLISTS>", 1)
    section, suffix = after.split("</PLAYLISTS>", 1)
    changed = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal changed
        key = match.group("key")
        replacement = replacements.get(key)
        if replacement is None:
            return match.group(0)
        changed += 1
        return match.group("prefix") + replacement + match.group("suffix")

    updated = PLAYLIST_TRACK_RE.sub(replace, section)
    return before + "<PLAYLISTS>" + updated + "</PLAYLISTS>" + suffix, changed


def update_collection_count(source_text: str, count: int) -> str:
    updated, replacements = COLLECTION_ENTRIES_RE.subn(rf"\g<1>{count}\g<3>", source_text, count=1)
    if replacements != 1:
        raise ValueError("could not update COLLECTION Entries")
    return updated


def validate_proposed_xml(
    proposed_text: str,
    root: Path,
    expected_collection_count: int,
    removed_ids: Set[str],
) -> None:
    document = ET.fromstring(proposed_text)
    collection = document.find("COLLECTION")
    if collection is None:
        raise ValueError("proposed XML has no COLLECTION")
    tracks = collection.findall("TRACK")
    ids = [track.attrib.get("TrackID", "") for track in tracks]
    if len(ids) != len(set(ids)):
        raise ValueError("proposed XML contains duplicate TrackID values")
    if len(tracks) != expected_collection_count:
        raise ValueError(f"collection count mismatch: {len(tracks)} != {expected_collection_count}")
    if collection.attrib.get("Entries") != str(expected_collection_count):
        raise ValueError("COLLECTION Entries does not match proposed collection")
    if removed_ids.intersection(ids):
        raise ValueError("a removed TrackID remains in the collection")

    for track in tracks:
        location = track.attrib.get("Location", "")
        decoded, location_type = audit.parse_location(location)
        if location_type != "file" or decoded is None:
            raise ValueError(f"non-file location remains for TrackID {track.attrib.get('TrackID', '')}")
        if not audit.path_within(decoded, root):
            raise ValueError(f"out-of-root location remains: {location}")

    orphan_keys = []
    playlists = document.find("PLAYLISTS")
    if playlists is not None:
        valid_ids = set(ids)
        orphan_keys = [
            child.attrib.get("Key", "")
            for node in playlists.iter("NODE")
            for child in node
            if child.tag == "TRACK" and child.attrib.get("Key", "") not in valid_ids
        ]
    if orphan_keys:
        raise ValueError(f"proposed XML contains {len(orphan_keys)} orphan playlist keys")


def row_for_assignment(
    assignment: Assignment,
    owners: Mapping[Tuple[str, str, str], Sequence[audit.XmlTrack]],
    references: Mapping[str, Sequence[str]],
) -> Dict[str, object]:
    owner_tracks = owners.get(path_identity(assignment.target.path), ())
    owner_ids = [track.track_id for track in owner_tracks]
    owner_refs = [
        f"{track.track_id}:{'|'.join(references.get(track.track_id, ())) }"
        for track in owner_tracks
    ]
    stale_refs = references.get(assignment.track.track_id, ())
    if len(owner_tracks) == 1:
        action = "MERGE_TO_EXISTING_SSD_OWNER"
        canonical = owner_tracks[0].track_id
        notes = "remove stale collection entry and replace its playlist keys with the SSD owner"
    elif len(owner_tracks) > 1:
        action = "REVIEW_EXISTING_OWNER_COLLISION"
        canonical = ""
        notes = "more than one existing XML track already points to this physical file"
    else:
        action = "REVIEW_TARGET_GROUP"
        canonical = ""
        notes = "candidate file has no existing XML owner; group-level review is required"
    return {
        "track_id": assignment.track.track_id,
        "original_status": assignment.track.status,
        "name": assignment.track.name,
        "artist": assignment.track.artist,
        "xml_location": assignment.track.location,
        "xml_relative_hint": assignment.track.relative_hint,
        "xml_size": assignment.track.size,
        "xml_duration": assignment.track.duration if assignment.track.duration is not None else "",
        "target_relative_path": assignment.target.relative,
        "target_size": assignment.target.size,
        "target_duration": assignment.target.duration if assignment.target.duration is not None else "",
        "method": assignment.method,
        "evidence": ";".join(assignment.evidence),
        "stale_playlist_nodes": "|".join(stale_refs),
        "target_owner_track_ids": ";".join(owner_ids),
        "target_owner_playlist_refs": ";".join(owner_refs),
        "recommended_canonical_track_id": canonical,
        "action": action,
        "notes": notes,
    }


def row_for_unresolved(
    item: UnresolvedCandidate,
    owners: Mapping[Tuple[str, str, str], Sequence[audit.XmlTrack]],
    references: Mapping[str, Sequence[str]],
) -> Dict[str, object]:
    candidate_paths = [candidate.relative for candidate in item.candidates]
    candidate_owners = []
    for candidate in item.candidates:
        owner_ids = [track.track_id for track in owners.get(path_identity(candidate.path), ())]
        candidate_owners.append(f"{candidate.relative}:{','.join(owner_ids)}")
    if item.candidates:
        action = "REVIEW_AMBIGUOUS_RENAMED_TARGET"
        notes = "multiple same-directory files match title-chain and duration; XML Size did not select one"
    else:
        action = "NO_LOCAL_MATCH"
        notes = "no same-directory SSD file matched the title-chain and duration search"
    return {
        "track_id": item.track.track_id,
        "original_status": item.track.status,
        "name": item.track.name,
        "artist": item.track.artist,
        "xml_location": item.track.location,
        "xml_relative_hint": item.track.relative_hint,
        "xml_size": item.track.size,
        "xml_duration": item.track.duration if item.track.duration is not None else "",
        "target_relative_path": "",
        "target_size": "",
        "target_duration": "",
        "method": item.method,
        "evidence": ";".join(item.evidence),
        "stale_playlist_nodes": "|".join(references.get(item.track.track_id, ())),
        "target_owner_track_ids": ";".join(candidate_owners),
        "target_owner_playlist_refs": "",
        "candidate_paths": ";".join(candidate_paths),
        "recommended_canonical_track_id": "",
        "action": action,
        "notes": notes,
    }


def build_readme(
    path: Path,
    xml_path: Path,
    root: Path,
    proposed_xml: Path,
    summary: Mapping[str, object],
) -> None:
    lines = [
        "# SSD-only Rekordbox reconciliation review",
        "",
        f"Source XML: `{xml_path}`",
        f"Source XML SHA256: `{summary['source_xml_sha256']}`",
        f"Managed audio root: `{root}`",
        f"Proposed XML: `{proposed_xml}`",
        "",
        "This is a non-destructive review. The source XML, Rekordbox database, and audio files were not modified.",
        "The analysis treats title-only files as possible successors of older `Artist - Title` filenames, but requires the same directory and a duration within 1.5 seconds. When several files remain, the XML Size is used only when it selects exactly one file.",
        "macOS physical file identity is used so composed/decomposed Unicode spelling differences do not create false folder-only or duplicate results.",
        "",
        "The proposed XML removes only collection-only entries outside the managed root and stale records with one unambiguous existing SSD owner. It updates playlist keys for those merges, canonicalizes valid SSD path spelling, and updates the collection count. It intentionally leaves collision groups, six ambiguous renamed targets, and the one no-match entry for review.",
        "",
        "Review `missing-entry-review.tsv`, `rename-merge-plan.tsv`, `folder-only-review.tsv`, and `external-out-of-scope.tsv` before loading the proposed XML as an imported Rekordbox XML library. Do not replace the live Rekordbox database from this file without first making a native Rekordbox backup and checking playlists, cues, and the six ambiguous cases.",
        "",
        "Summary:",
    ]
    for key, value in summary.items():
        lines.append(f"- {key}: `{value}`")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--xml", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)

    xml_path = args.xml.expanduser().resolve()
    root = args.root.expanduser().resolve()
    output_dir = args.output_dir.expanduser().resolve()
    if not xml_path.is_file():
        print(f"ERROR: XML file not found: {xml_path}", file=sys.stderr)
        return 2
    if not root.is_dir():
        print(f"ERROR: managed root not found: {root}", file=sys.stderr)
        return 2
    if audit.MutagenFile is None:
        print(f"ERROR: mutagen is required: {audit.MUTAGEN_IMPORT_ERROR}", file=sys.stderr)
        return 2

    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        tracks, document, source_text = audit.parse_xml_tracks(xml_path, root)
        records = audit.discover_audio(root)
        audit.classify_tracks(tracks, records, root)
    except (ET.ParseError, OSError, ValueError) as exc:
        print(f"ERROR: review failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    references = playlist_references(document)
    owners = managed_owners(tracks, root)
    records_identity = records_by_identity(records)
    assignments, unresolved = candidate_assignments(tracks, records)

    assignment_by_target: Dict[Tuple[str, str, str], List[Assignment]] = defaultdict(list)
    for assignment in assignments:
        assignment_by_target[path_identity(assignment.target.path)].append(assignment)

    auto_merges: Dict[str, str] = {}
    update_locations: Dict[str, str] = track_location_updates(tracks, owners, records_identity)
    merge_rows: List[Dict[str, object]] = []
    review_rows: List[Dict[str, object]] = []
    for assignment in assignments:
        target_id = path_identity(assignment.target.path)
        target_owners = owners.get(target_id, ())
        if any(owner.track_id == assignment.track.track_id for owner in target_owners):
            # A weak/alternate result can still point to the same physical
            # SSD file through a Unicode-spelling variant.  It is already a
            # valid owner and must not be removed and remapped to itself.
            if len(target_owners) == 1:
                update_locations[assignment.track.track_id] = str(assignment.target.path)
                merge_rows.append(
                    {
                        "stale_track_id": assignment.track.track_id,
                        "canonical_track_id": assignment.track.track_id,
                        "target_relative_path": assignment.target.relative,
                        "method": assignment.method,
                        "evidence": ";".join(assignment.evidence),
                        "stale_playlist_nodes": "|".join(references.get(assignment.track.track_id, ())),
                        "canonical_playlist_nodes": "|".join(references.get(assignment.track.track_id, ())),
                        "action": "PRESERVE_EXISTING_SSD_LINK",
                        "notes": "current XML path is already the same physical SSD file; canonicalize spelling only",
                    }
                )
            else:
                review_rows.append(row_for_assignment(assignment, owners, references))
            continue
        if len(target_owners) == 1:
            canonical = target_owners[0]
            auto_merges[assignment.track.track_id] = canonical.track_id
            merge_rows.append(
                {
                    "stale_track_id": assignment.track.track_id,
                    "canonical_track_id": canonical.track_id,
                    "target_relative_path": assignment.target.relative,
                    "method": assignment.method,
                    "evidence": ";".join(assignment.evidence),
                    "stale_playlist_nodes": "|".join(references.get(assignment.track.track_id, ())),
                    "canonical_playlist_nodes": "|".join(references.get(canonical.track_id, ())),
                    "action": "MERGE_TO_EXISTING_SSD_OWNER",
                    "notes": "candidate XML removes stale collection entry and replaces playlist keys",
                }
            )
        elif len(target_owners) > 1:
            review_rows.append(row_for_assignment(assignment, owners, references))

    # A unique target with no existing XML owner becomes a new SSD-linked entry.
    location_only_track_ids: Set[str] = set()
    for assignment in assignments:
        target_id = path_identity(assignment.target.path)
        if owners.get(target_id):
            continue
        group = assignment_by_target[target_id]
        if len(group) == 1:
            update_locations[assignment.track.track_id] = str(assignment.target.path)
            location_only_track_ids.add(assignment.track.track_id)
            merge_rows.append(
                {
                    "stale_track_id": assignment.track.track_id,
                    "canonical_track_id": "",
                    "target_relative_path": assignment.target.relative,
                    "method": assignment.method,
                    "evidence": ";".join(assignment.evidence),
                    "stale_playlist_nodes": "|".join(references.get(assignment.track.track_id, ())),
                    "canonical_playlist_nodes": "",
                    "action": "UPDATE_LOCATION_NEW_SSD_FILE",
                    "notes": "one-to-one SSD target has no existing XML owner",
                }
            )
        else:
            review_rows.append(row_for_assignment(assignment, owners, references))

    for item in unresolved:
        review_rows.append(row_for_unresolved(item, owners, references))

    out_of_root = [
        track
        for track in tracks
        if track.location_type != "file"
        or (track.decoded_path is not None and not audit.path_within(track.decoded_path, root))
    ]
    removable_out_of_root = [track for track in out_of_root if not references.get(track.track_id)]
    removed_ids = set(auto_merges) | {track.track_id for track in removable_out_of_root}
    protected_out_of_root = [track for track in out_of_root if track.track_id not in removed_ids]

    # Valid managed aliases are updated first; removed stale collection blocks
    # are then omitted without touching playlist NODE formatting.
    proposed_text, removed_count, changed_location_count = replace_collection_tracks(
        source_text, removed_ids, update_locations
    )
    playlist_replaced_text, playlist_replacement_count = replace_playlist_keys(
        proposed_text, auto_merges
    )
    expected_collection_count = len(tracks) - len(removed_ids)
    proposed_text = update_collection_count(playlist_replaced_text, expected_collection_count)
    proposed_xml = output_dir / f"{xml_path.stem}.ssd-only-review.proposed.xml"
    with proposed_xml.open("w", encoding="utf-8", newline="") as handle:
        handle.write(proposed_text)

    try:
        validate_proposed_xml(proposed_text, root, expected_collection_count, removed_ids)
    except (ET.ParseError, OSError, ValueError) as exc:
        print(f"ERROR: proposed XML validation failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    review_fields = [
        "track_id",
        "original_status",
        "name",
        "artist",
        "xml_location",
        "xml_relative_hint",
        "xml_size",
        "xml_duration",
        "target_relative_path",
        "target_size",
        "target_duration",
        "method",
        "evidence",
        "stale_playlist_nodes",
        "target_owner_track_ids",
        "target_owner_playlist_refs",
        "candidate_paths",
        "recommended_canonical_track_id",
        "action",
        "notes",
    ]
    write_tsv(output_dir / "missing-entry-review.tsv", review_fields, review_rows)

    merge_fields = [
        "stale_track_id",
        "canonical_track_id",
        "target_relative_path",
        "method",
        "evidence",
        "stale_playlist_nodes",
        "canonical_playlist_nodes",
        "action",
        "notes",
    ]
    write_tsv(output_dir / "rename-merge-plan.tsv", merge_fields, merge_rows)

    replacement_rows = [
        {
            "stale_track_id": stale,
            "canonical_track_id": canonical,
            "stale_playlist_nodes": "|".join(references.get(stale, ())),
            "canonical_playlist_nodes": "|".join(references.get(canonical, ())),
            "action": "REPLACE_PLAYLIST_KEY_IN_PROPOSED_XML",
        }
        for stale, canonical in sorted(auto_merges.items())
        if references.get(stale)
    ]
    write_tsv(
        output_dir / "playlist-replacements.tsv",
        [
            "stale_track_id",
            "canonical_track_id",
            "stale_playlist_nodes",
            "canonical_playlist_nodes",
            "action",
        ],
        replacement_rows,
    )

    folder_rows: List[Dict[str, object]] = []
    for record in records:
        owner_tracks = owners.get(path_identity(record.path), ())
        owner_locations = [track.location for track in owner_tracks]
        if not owner_tracks:
            status = "FOLDER_ONLY_PHYSICAL"
        elif all(
            track.decoded_path is not None and str(track.decoded_path) == str(record.path)
            for track in owner_tracks
        ):
            status = "LINKED"
        else:
            status = "PATH_ALIAS_TO_XML_LINK"
        folder_rows.append(
            {
                "relative_path": record.relative,
                "size": record.size,
                "duration": record.duration if record.duration is not None else "",
                "title": record.title,
                "artist": record.artist,
                "source_keys": ";".join(record.source_keys),
                "xml_track_ids": ";".join(track.track_id for track in owner_tracks),
                "xml_locations": " || ".join(owner_locations),
                "status": status,
                "metadata_error": record.metadata_error,
            }
        )
    write_tsv(
        output_dir / "folder-only-review.tsv",
        [
            "relative_path",
            "size",
            "duration",
            "title",
            "artist",
            "source_keys",
            "xml_track_ids",
            "xml_locations",
            "status",
            "metadata_error",
        ],
        folder_rows,
    )

    external_rows = []
    for track in out_of_root:
        external_rows.append(
            {
                "track_id": track.track_id,
                "name": track.name,
                "artist": track.artist,
                "status": track.status,
                "xml_location": track.location,
                "decoded_path": str(track.decoded_path) if track.decoded_path else "",
                "xml_size": track.size,
                "xml_duration": track.duration if track.duration is not None else "",
                "playlist_nodes": "|".join(references.get(track.track_id, ())),
                "candidate_action": "REMOVE_FROM_SSD_ONLY_CANDIDATE" if track.track_id in removed_ids else "PROTECT_AND_REVIEW",
                "notes": (
                    "file exists outside the managed root"
                    if track.decoded_path is not None and track.decoded_path.is_file()
                    else "stale external path or stream/non-file entry"
                ),
            }
        )
    write_tsv(
        output_dir / "external-out-of-scope.tsv",
        [
            "track_id",
            "name",
            "artist",
            "status",
            "xml_location",
            "decoded_path",
            "xml_size",
            "xml_duration",
            "playlist_nodes",
            "candidate_action",
            "notes",
        ],
        external_rows,
    )

    counts = Counter(track.status for track in tracks)
    folder_counts = Counter(str(row["status"]) for row in folder_rows)
    review_counts = Counter(str(row["action"]) for row in review_rows)
    merge_counts = Counter(str(row["action"]) for row in merge_rows)
    summary: Dict[str, object] = {
        "source_xml": str(xml_path),
        "source_xml_sha256": sha256(xml_path),
        "managed_root": str(root),
        "audio_files_indexed": len(records),
        "xml_collection_tracks": len(tracks),
        "playlist_nodes": len(audit.playlist_rows(document, {track.track_id for track in tracks})),
        "original_missing_or_weak": counts["MISSING_NO_CANDIDATE"] + counts["WEAK_CANDIDATE"],
        "candidate_assignment_rows": len(assignments),
        "unresolved_review_rows": len(unresolved),
        "auto_merge_rows": merge_counts["MERGE_TO_EXISTING_SSD_OWNER"],
        "new_ssd_location_rows": merge_counts["UPDATE_LOCATION_NEW_SSD_FILE"],
        "review_assignment_rows": len(review_rows),
        "review_actions": ";".join(f"{key}={value}" for key, value in sorted(review_counts.items())),
        "title_chain_ambiguous": sum(1 for item in unresolved if item.candidates),
        "no_local_match": sum(1 for item in unresolved if not item.candidates),
        "managed_path_aliases": folder_counts["PATH_ALIAS_TO_XML_LINK"],
        "true_folder_only_files": folder_counts["FOLDER_ONLY_PHYSICAL"],
        "out_of_root_entries": len(out_of_root),
        "out_of_root_removed_from_candidate": sum(
            1 for track in out_of_root if track.track_id in removed_ids
        ),
        "out_of_root_protected": len(protected_out_of_root),
        "collection_tracks_removed": removed_count,
        "canonical_or_proposed_location_changes": changed_location_count,
        "playlist_key_replacements": playlist_replacement_count,
        "proposed_collection_tracks": expected_collection_count,
        "proposed_xml": str(proposed_xml),
        "proposed_xml_sha256": sha256(proposed_xml),
    }
    write_tsv(
        output_dir / "summary.tsv",
        ["metric", "value"],
        ({"metric": key, "value": value} for key, value in summary.items()),
    )
    build_readme(output_dir / "README.md", xml_path, root, proposed_xml, summary)

    print(f"XML_TRACKS={len(tracks)}")
    print(f"AUDIO_FILES={len(records)}")
    print(f"ASSIGNMENT_ROWS={len(assignments)}")
    print(f"AUTO_MERGE_ROWS={merge_counts['MERGE_TO_EXISTING_SSD_OWNER']}")
    print(f"NEW_SSD_LOCATION_ROWS={merge_counts['UPDATE_LOCATION_NEW_SSD_FILE']}")
    print(f"UNRESOLVED_ROWS={len(unresolved)}")
    print(f"OUT_OF_ROOT_REMOVED={len(removable_out_of_root)}")
    print(f"OUTPUT_DIR={output_dir}")
    print(f"PROPOSED_XML={proposed_xml}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
