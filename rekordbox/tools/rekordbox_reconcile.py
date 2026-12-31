#!/usr/bin/env python3
"""Audit a Rekordbox XML export against a managed audio directory.

The default operation is non-destructive.  It inventories the XML collection,
the playlist tree, and real audio files under the managed root, then records
conservative path matches in TSV manifests.  A proposed XML is created by
changing only high-confidence collection ``Location`` attributes; the source
XML and media files are never changed.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import re
import sys
import unicodedata
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple
from urllib.parse import parse_qs, quote, unquote, urlsplit

try:
    from mutagen import File as MutagenFile
except ImportError as exc:  # pragma: no cover - guarded by main
    MutagenFile = None  # type: ignore[assignment,misc]
    MUTAGEN_IMPORT_ERROR = exc
else:
    MUTAGEN_IMPORT_ERROR = None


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
EXCLUDED_ROOT_DIRECTORIES = {
    ".git",
    ".migration-backups",
    ".playlist-archives",
    ".spotify-staging",
    "code",
    "logs",
    "rekordbox",
}
URL_RE = re.compile(r"https?://[^\s<>\"']+|spotify:track:[A-Za-z0-9]{6,64}", re.IGNORECASE)
YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
COLLISION_SUFFIX_RE = re.compile(r"\s+\([2-9][0-9]*\)$")
TRACK_TAG_RE = re.compile(r"<TRACK\b(?P<body>[^>]*?)>", re.DOTALL)


@dataclass
class AudioRecord:
    path: Path
    relative: str
    size: int
    title: str = ""
    artist: str = ""
    duration: Optional[float] = None
    source_keys: Tuple[str, ...] = ()
    metadata_error: str = ""

    @property
    def title_key(self) -> str:
        return normalize_text(self.title)

    @property
    def artist_key(self) -> str:
        return normalize_text(self.artist)

    @property
    def filename_key(self) -> str:
        stem = COLLISION_SUFFIX_RE.sub("", self.path.stem)
        return normalize_text(stem)


@dataclass
class XmlTrack:
    track_id: str
    name: str
    artist: str
    location: str
    decoded_path: Optional[Path]
    location_type: str
    size: int
    duration: Optional[float]
    comments: str
    source_keys: Tuple[str, ...]
    relative_hint: str = ""
    candidates: List["Candidate"] = field(default_factory=list)
    status: str = ""
    proposed_path: str = ""
    decision: str = ""
    notes: str = ""

    @property
    def name_key(self) -> str:
        return normalize_text(self.name)

    @property
    def artist_key(self) -> str:
        return normalize_text(self.artist)


@dataclass
class Candidate:
    record: AudioRecord
    score: int
    evidence: Tuple[str, ...]


def first_text(value: object) -> str:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace").strip()
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    return ""


def value_texts(value: object) -> Iterable[str]:
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from value_texts(item)
        return
    if isinstance(value, bytes):
        if len(value) <= 4096:
            yield value.decode("utf-8", errors="replace")
        return
    if isinstance(value, str):
        if len(value) <= 4096:
            yield value


def normalize_text(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value or "")).casefold()
    text = "".join(character for character in text if not unicodedata.combining(character))
    text = text.replace("&", "and")
    return re.sub(r"[^a-z0-9]+", "", text)


def source_key_from_url(value: str) -> str:
    value = value.strip().rstrip(".,;:)]}>")
    if value.lower().startswith("spotify:track:"):
        return f"spotify:id:{value.rsplit(':', 1)[-1]}"
    parts = urlsplit(value)
    host = parts.netloc.casefold()
    if host.startswith("www."):
        host = host[4:]
    if host in {"youtube.com", "music.youtube.com", "m.youtube.com", "youtu.be"}:
        video_id = ""
        if host == "youtu.be":
            video_id = parts.path.lstrip("/").split("/", 1)[0]
        else:
            video_id = (parse_qs(parts.query).get("v") or [""])[0]
            if not video_id:
                match = re.search(r"/(?:shorts|embed|live)/([^/]+)", parts.path)
                video_id = match.group(1) if match else ""
        if YOUTUBE_ID_RE.fullmatch(video_id):
            return f"youtube:id:{video_id}"
    if host == "soundcloud.com" or host.endswith(".soundcloud.com"):
        path = unquote(parts.path).rstrip("/")
        return f"soundcloud:url:{host}{path}"
    return ""


def source_keys_from_texts(values: Iterable[str]) -> Tuple[str, ...]:
    keys: Set[str] = set()
    for value in values:
        for token in URL_RE.findall(value or ""):
            key = source_key_from_url(token)
            if key:
                keys.add(key)
    return tuple(sorted(keys))


def parse_location(value: str) -> Tuple[Optional[Path], str]:
    if value.startswith("file://localhost/"):
        return Path(unquote(value[len("file://localhost") :])), "file"
    if value.startswith("file://"):
        parsed = urlsplit(value)
        if parsed.scheme == "file" and parsed.path:
            return Path(unquote(parsed.path)), "file"
    if value.startswith("file://localhost"):
        return None, "non-file-location"
    return None, "non-file-location"


def relative_hint(path: Optional[Path], root: Path) -> str:
    if path is None:
        return ""
    parts = list(path.parts)
    root_name = root.name
    matching_indices = [index for index, part in enumerate(parts) if part == root_name]
    if not matching_indices:
        return ""
    suffix = parts[matching_indices[-1] + 1 :]
    return "/".join(suffix)


def path_within(path: Path, directory: Path) -> bool:
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except ValueError:
        return False


def safe_int(value: str, default: int = 0) -> int:
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return default


def safe_float(value: str) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def inspect_audio(root: Path, path: Path) -> AudioRecord:
    relative = path.relative_to(root).as_posix()
    stat = path.stat()
    record = AudioRecord(path=path, relative=relative, size=stat.st_size)
    if MutagenFile is None:
        record.metadata_error = f"mutagen unavailable: {MUTAGEN_IMPORT_ERROR}"
        return record
    try:
        audio = MutagenFile(path, easy=False)
        if audio is None:
            record.metadata_error = "unsupported or unreadable audio"
            return record
        record.duration = float(getattr(getattr(audio, "info", None), "length", 0) or 0) or None
        tags = getattr(audio, "tags", None) or {}
        record.title = first_text(tags.get("©nam", "")) or first_text(tags.get("TIT2", ""))
        record.artist = first_text(tags.get("©ART", "")) or first_text(tags.get("TPE1", ""))
        tag_values = []
        for value in tags.values():
            tag_values.extend(value_texts(value))
        record.source_keys = source_keys_from_texts(tag_values)
    except Exception as exc:  # pragma: no cover - file-specific decoder failures vary
        record.metadata_error = f"{type(exc).__name__}: {exc}"
    return record


def discover_audio(root: Path) -> List[AudioRecord]:
    records: List[AudioRecord] = []
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix().casefold()):
        if not path.is_file() or path.is_symlink() or path.name.startswith("._"):
            continue
        if path.name == ".DS_Store" or path.suffix.casefold() not in AUDIO_SUFFIXES:
            continue
        try:
            relative = path.relative_to(root)
        except ValueError:
            continue
        if relative.parts and relative.parts[0] in EXCLUDED_ROOT_DIRECTORIES:
            continue
        try:
            records.append(inspect_audio(root, path.resolve()))
        except OSError as exc:
            records.append(
                AudioRecord(
                    path=path,
                    relative=relative.as_posix(),
                    size=0,
                    metadata_error=f"{type(exc).__name__}: {exc}",
                )
            )
    return records


def parse_xml_tracks(xml_path: Path, root: Path) -> Tuple[List[XmlTrack], ET.Element, str]:
    with xml_path.open("r", encoding="utf-8", newline="") as handle:
        text = handle.read()
    document = ET.fromstring(text)
    collection = document.find("COLLECTION")
    if collection is None:
        raise ValueError("XML has no COLLECTION element")
    tracks: List[XmlTrack] = []
    for element in collection.findall("TRACK"):
        location = element.attrib.get("Location", "")
        decoded, location_type = parse_location(location)
        comments = element.attrib.get("Comments", "")
        source_values = [comments]
        if location.startswith("file://localhostsoundcloud:tracks:"):
            source_values.append(location)
        source_keys = set(source_keys_from_texts(source_values))
        soundcloud_match = re.search(r"soundcloud:tracks:([^\s]+)$", location)
        if soundcloud_match:
            source_keys.add(f"soundcloud:id:{soundcloud_match.group(1)}")
        tracks.append(
            XmlTrack(
                track_id=element.attrib.get("TrackID", ""),
                name=element.attrib.get("Name", ""),
                artist=element.attrib.get("Artist", ""),
                location=location,
                decoded_path=decoded,
                location_type=location_type,
                size=safe_int(element.attrib.get("Size", "0")),
                duration=safe_float(element.attrib.get("TotalTime", "")),
                comments=comments,
                source_keys=tuple(sorted(source_keys)),
                relative_hint=relative_hint(decoded, root),
            )
        )
    return tracks, document, text


def playlist_rows(document: ET.Element, track_ids: Set[str]) -> List[Dict[str, str]]:
    playlists = document.find("PLAYLISTS")
    if playlists is None:
        return []
    rows: List[Dict[str, str]] = []

    def visit(node: ET.Element, parents: Sequence[str]) -> None:
        name = node.attrib.get("Name", "")
        node_type = node.attrib.get("Type", "")
        node_path = "/".join([*parents, name]) if name else "/".join(parents)
        keys = [child.attrib.get("Key", "") for child in node if child.tag == "TRACK"]
        if node is not playlists:
            rows.append(
                {
                    "node_path": node_path,
                    "type": node_type,
                    "name": name,
                    "declared_entries": node.attrib.get("Entries", "") or node.attrib.get("Count", ""),
                    "observed_entries": str(len(keys)),
                    "valid_track_keys": str(sum(1 for key in keys if key in track_ids)),
                    "orphan_track_keys": str(sum(1 for key in keys if key not in track_ids)),
                }
            )
        next_parents = [*parents, name] if name else list(parents)
        for child in node:
            if child.tag == "NODE":
                visit(child, next_parents)

    for child in playlists:
        if child.tag == "NODE":
            visit(child, [])
    return rows


def build_indexes(records: Sequence[AudioRecord]) -> Mapping[str, Dict[str, List[AudioRecord]]]:
    indexes: Dict[str, Dict[str, List[AudioRecord]]] = {
        "relative": defaultdict(list),
        "source": defaultdict(list),
        "pair": defaultdict(list),
        "title": defaultdict(list),
        "filename": defaultdict(list),
    }
    for record in records:
        indexes["relative"][record.relative.casefold()].append(record)
        for source_key in record.source_keys:
            indexes["source"][source_key].append(record)
        if record.title_key and record.artist_key:
            indexes["pair"][f"{record.title_key}\x00{record.artist_key}"].append(record)
        if record.title_key:
            indexes["title"][record.title_key].append(record)
        if record.filename_key:
            indexes["filename"][record.filename_key].append(record)
    return indexes


def score_candidate(track: XmlTrack, record: AudioRecord) -> Candidate:
    score = 0
    evidence: List[str] = []
    if track.relative_hint and track.relative_hint.casefold() == record.relative.casefold():
        score += 8
        evidence.append("same_relative_path")
    if set(track.source_keys).intersection(record.source_keys):
        score += 12
        evidence.append("source_key")
    if track.size > 0 and track.size == record.size:
        score += 5
        evidence.append("size")
    duration_match = False
    if track.duration is not None and record.duration is not None:
        delta = abs(track.duration - record.duration)
        if delta <= 1.5:
            score += 3
            evidence.append("duration")
            duration_match = True
        elif delta <= 3.0:
            score += 1
            evidence.append("duration_close")
    title_match = bool(track.name_key and record.title_key and track.name_key == record.title_key)
    if title_match:
        score += 3
        evidence.append("title_tag")
    artist_match = bool(track.artist_key and record.artist_key and track.artist_key == record.artist_key)
    if artist_match:
        score += 2
        evidence.append("artist_tag")
    if track.name_key and track.name_key == record.filename_key:
        score += 2
        evidence.append("filename")
    if track.name_key and track.name_key == normalize_text(record.path.stem):
        score += 1
        evidence.append("filename_raw")
    if track.relative_hint and Path(track.relative_hint).parent.as_posix().casefold() == Path(record.relative).parent.as_posix().casefold():
        score += 1
        evidence.append("same_relative_directory")
    if duration_match and not evidence:
        evidence.append("duration")
    return Candidate(record=record, score=score, evidence=tuple(evidence))


def high_confidence(candidate: Candidate) -> bool:
    evidence = set(candidate.evidence)
    if candidate.score < 10:
        return False
    # A source URL/ID is a stronger identity signal than a title-only
    # filename.  Pair it with duration so a copied or stale tag does not
    # become an automatic relocation by itself.
    if "source_key" in evidence and "duration" in evidence:
        return True
    if "same_relative_path" in evidence and (
        ("size" in evidence and "duration" in evidence)
        or ("size" in evidence and ("title_tag" in evidence or "artist_tag" in evidence))
        or ("duration" in evidence and ("title_tag" in evidence or "artist_tag" in evidence))
    ):
        return True
    return {"title_tag", "artist_tag", "duration"}.issubset(evidence)


def candidate_records(track: XmlTrack, indexes: Mapping[str, Dict[str, List[AudioRecord]]]) -> List[Candidate]:
    records: Dict[str, AudioRecord] = {}
    if track.relative_hint:
        for record in indexes["relative"].get(track.relative_hint.casefold(), []):
            records[str(record.path)] = record
    for source_key in track.source_keys:
        for record in indexes["source"].get(source_key, []):
            records[str(record.path)] = record
    if track.name_key and track.artist_key:
        pair_key = f"{track.name_key}\x00{track.artist_key}"
        for record in indexes["pair"].get(pair_key, []):
            records[str(record.path)] = record
    if track.name_key:
        for record in indexes["title"].get(track.name_key, []):
            records[str(record.path)] = record
        for record in indexes["filename"].get(track.name_key, []):
            records[str(record.path)] = record
    return sorted((score_candidate(track, record) for record in records.values()), key=lambda item: (-item.score, item.record.relative.casefold()))


def classify_tracks(tracks: Sequence[XmlTrack], records: Sequence[AudioRecord], root: Path) -> None:
    indexes = build_indexes(records)
    record_by_path = {str(record.path): record for record in records}
    for track in tracks:
        candidates = candidate_records(track, indexes)
        track.candidates = candidates
        path = track.decoded_path.resolve() if track.decoded_path is not None else None
        exact_record = record_by_path.get(str(path)) if path is not None else None
        path_exists = path is not None and path.is_file()
        managed_path = path is not None and path_within(path, root)
        if track.location_type != "file":
            track.status = "NON_FILE_LOCATION"
            track.decision = "preserve"
            track.notes = "streaming or non-file Rekordbox location"
            continue
        if exact_record is not None and managed_path:
            track.status = "EXACT_MANAGED_PATH"
            track.decision = "preserve"
            track.notes = "XML path resolves to an audio file in the managed root"
            continue
        if path_exists and not managed_path:
            track.status = "EXTERNAL_EXISTING"
            track.decision = "preserve"
            track.notes = "external file exists; do not silently repoint it"
        elif path_exists:
            track.status = "MANAGED_PATH_UNINDEXED"
            track.decision = "review"
            track.notes = "path is under the managed root but was not indexed as supported audio"
        else:
            track.status = "MISSING_PATH"
            track.decision = "review"
            track.notes = "XML file path does not resolve"

        if not candidates:
            if track.status == "MISSING_PATH":
                track.status = "MISSING_NO_CANDIDATE"
            continue
        top = candidates[0]
        ties = [candidate for candidate in candidates if candidate.score == top.score]
        if len(ties) != 1:
            track.status = "AMBIGUOUS_CANDIDATE"
            track.decision = "review"
            track.notes = f"{len(ties)} candidates share the top score"
            continue
        if not high_confidence(top):
            track.status = "WEAK_CANDIDATE"
            track.decision = "review"
            track.notes = "candidate evidence does not meet the conservative threshold"
            continue
        candidate_path = top.record.path.resolve()
        same_path = path is not None and candidate_path == path
        if same_path:
            if managed_path:
                track.status = "EXACT_MANAGED_PATH"
                track.decision = "preserve"
                track.notes = "candidate confirms the existing managed path"
            else:
                track.status = "EXTERNAL_EXISTING"
                track.decision = "preserve"
            continue
        old_path_has_managed_anchor = bool(track.relative_hint)
        can_repoint_existing_external = path_exists and not managed_path and old_path_has_managed_anchor
        if not path_exists or can_repoint_existing_external:
            track.status = "HIGH_CONFIDENCE_REPOINT"
            track.proposed_path = str(candidate_path)
            track.decision = "propose_location_update"
            track.notes = ";".join(top.evidence)
        else:
            track.status = "HIGH_CONFIDENCE_ALTERNATE"
            track.decision = "review"
            track.notes = "a strong managed-root candidate exists, but the current file path is retained"

    exact_assignments: Dict[str, List[str]] = defaultdict(list)
    for track in tracks:
        path = track.decoded_path.resolve() if track.decoded_path is not None else None
        if path is not None and path_within(path, root) and path.is_file():
            exact_assignments[str(path)].append(track.track_id)
    for track in tracks:
        if not track.proposed_path:
            continue
        exact_assignments[track.proposed_path].append(track.track_id)
    for track in tracks:
        if not track.proposed_path:
            continue
        assigned = exact_assignments[track.proposed_path]
        if len(assigned) > 1:
            track.status = "DUPLICATE_COLLECTION_TARGET"
            track.proposed_path = ""
            track.decision = "review"
            track.notes = f"managed file would be assigned to XML tracks {','.join(assigned)}"


def encoded_location(path: Path) -> str:
    return "file://localhost" + quote(str(path), safe="/")


def make_proposed_xml(source_text: str, proposals: Mapping[str, str]) -> str:
    def replace_track(match: re.Match[str]) -> str:
        body = match.group("body")
        track_id_match = re.search(r'\bTrackID="([^"]*)"', body)
        location_match = re.search(r'\bLocation="([^"]*)"', body)
        if track_id_match is None or location_match is None:
            return match.group(0)
        proposed = proposals.get(track_id_match.group(1))
        if not proposed:
            return match.group(0)
        start, end = location_match.span(1)
        updated_body = body[:start] + encoded_location(Path(proposed)) + body[end:]
        return "<TRACK" + updated_body + ">"

    return TRACK_TAG_RE.sub(replace_track, source_text)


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


def track_row(track: XmlTrack) -> Dict[str, object]:
    top = track.candidates[0] if track.candidates else None
    return {
        "track_id": track.track_id,
        "name": track.name,
        "artist": track.artist,
        "xml_location": track.location,
        "decoded_path": str(track.decoded_path) if track.decoded_path else "",
        "location_type": track.location_type,
        "xml_size": track.size,
        "xml_duration": track.duration if track.duration is not None else "",
        "comments": track.comments,
        "source_keys": ";".join(track.source_keys),
        "relative_hint": track.relative_hint,
        "candidate_count": len(track.candidates),
        "best_candidate": top.record.relative if top else "",
        "candidate_score": top.score if top else "",
        "candidate_evidence": ";".join(top.evidence) if top else "",
        "status": track.status,
        "proposed_path": track.proposed_path,
        "proposed_location": encoded_location(Path(track.proposed_path)) if track.proposed_path else "",
        "decision": track.decision,
        "notes": track.notes,
    }


def duplicate_target_rows(tracks: Sequence[XmlTrack]) -> List[Dict[str, object]]:
    groups: Dict[str, Dict[str, object]] = {}
    for track in tracks:
        if track.status != "DUPLICATE_COLLECTION_TARGET" or not track.candidates:
            continue
        candidate = track.candidates[0]
        key = str(candidate.record.path.resolve())
        group = groups.setdefault(
            key,
            {
                "target_absolute_path": key,
                "target_relative_path": candidate.record.relative,
                "target_track_ids": [],
                "exact_collection_track_ids": [],
                "source_keys": set(),
                "xml_locations": [],
                "evidence": set(),
            },
        )
        group["target_track_ids"].append(track.track_id)  # type: ignore[union-attr]
        group["source_keys"].update(track.source_keys)  # type: ignore[union-attr]
        group["xml_locations"].append(track.location)  # type: ignore[union-attr]
        group["evidence"].update(candidate.evidence)  # type: ignore[union-attr]

    for track in tracks:
        if track.status != "EXACT_MANAGED_PATH" or track.decoded_path is None:
            continue
        key = str(track.decoded_path.resolve())
        if key in groups:
            groups[key]["exact_collection_track_ids"].append(track.track_id)  # type: ignore[union-attr]

    rows: List[Dict[str, object]] = []
    for key in sorted(groups, key=str.casefold):
        group = groups[key]
        rows.append(
            {
                "target_absolute_path": group["target_absolute_path"],
                "target_relative_path": group["target_relative_path"],
                "target_track_ids": ";".join(sorted(group["target_track_ids"])),  # type: ignore[arg-type]
                "exact_collection_track_ids": ";".join(sorted(group["exact_collection_track_ids"])),  # type: ignore[arg-type]
                "source_keys": ";".join(sorted(group["source_keys"])),  # type: ignore[arg-type]
                "xml_locations": " || ".join(group["xml_locations"]),  # type: ignore[arg-type]
                "evidence": ";".join(sorted(group["evidence"])),  # type: ignore[arg-type]
            }
        )
    return rows


def folder_rows(records: Sequence[AudioRecord], tracks: Sequence[XmlTrack], root: Path) -> List[Dict[str, object]]:
    linked: Dict[str, List[str]] = defaultdict(list)
    for track in tracks:
        if track.decoded_path is not None and track.decoded_path.is_file() and path_within(track.decoded_path, root):
            linked[str(track.decoded_path.resolve())].append(track.track_id)
        if track.proposed_path:
            linked[str(Path(track.proposed_path).resolve())].append(track.track_id)
    rows: List[Dict[str, object]] = []
    for record in records:
        ids = linked.get(str(record.path.resolve()), [])
        rows.append(
            {
                "relative_path": record.relative,
                "size": record.size,
                "duration": record.duration if record.duration is not None else "",
                "title": record.title,
                "artist": record.artist,
                "source_keys": ";".join(record.source_keys),
                "xml_track_ids": ";".join(ids),
                "status": "LINKED" if ids else "FOLDER_ONLY",
                "metadata_error": record.metadata_error,
            }
        )
    return rows


def build_summary(
    xml_path: Path,
    root: Path,
    records: Sequence[AudioRecord],
    tracks: Sequence[XmlTrack],
    playlists: Sequence[Mapping[str, str]],
    folder_data: Sequence[Mapping[str, object]],
    duplicate_groups: int,
    proposed_xml: Path,
) -> List[Tuple[str, object]]:
    counts = Counter(track.status for track in tracks)
    folder_counts = Counter(str(row.get("status", "")) for row in folder_data)
    rows: List[Tuple[str, object]] = [
        ("source_xml", str(xml_path)),
        ("source_xml_sha256", sha256(xml_path)),
        ("managed_root", str(root)),
        ("audio_files_indexed", len(records)),
        ("xml_collection_tracks", len(tracks)),
        ("playlist_nodes", len(playlists)),
        ("duplicate_target_groups", duplicate_groups),
        ("proposed_location_changes", sum(1 for track in tracks if track.proposed_path)),
        ("proposed_xml", str(proposed_xml)),
        ("proposed_xml_sha256", sha256(proposed_xml)),
        ("audio_metadata_errors", sum(1 for record in records if record.metadata_error)),
    ]
    rows.extend((f"track_status_{key}", value) for key, value in sorted(counts.items()))
    rows.extend((f"folder_status_{key}", value) for key, value in sorted(folder_counts.items()))
    return rows


def write_readme(
    path: Path,
    xml_path: Path,
    root: Path,
    proposed_xml: Path,
    tracks: Sequence[XmlTrack],
    records: Sequence[AudioRecord],
) -> None:
    changed = sum(1 for track in tracks if track.proposed_path)
    path.write_text(
        "\n".join(
            [
                "# Rekordbox reconciliation audit",
                "",
                f"Source XML: `{xml_path}`",
                f"Managed audio root: `{root}`",
                f"Indexed audio files: `{len(records)}`",
                f"Collection tracks: `{len(tracks)}`",
                f"Proposed high-confidence Location changes: `{changed}`",
                "",
                "This run is non-destructive. The source XML and media files were not modified.",
                "The proposed XML changes only collection TRACK Location attributes that met the conservative evidence threshold.",
                "Playlist NODE structure, TrackID values, cue/tempo elements, and all non-proposed attributes remain unchanged.",
                "",
                "Review `track-status.tsv` before any Rekordbox import. `folder-status.tsv` identifies managed audio files not represented by a collection track.",
                "Do not use the proposed XML as a live database replacement; load it as an imported Rekordbox XML library and verify before bringing tracks/playlists into the live library.",
                "",
                f"Proposed XML: `{proposed_xml}`",
                "",
            ]
        ),
        encoding="utf-8",
    )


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
        print(f"ERROR: audio root not found: {root}", file=sys.stderr)
        return 2
    if MutagenFile is None:
        print(f"ERROR: mutagen is required: {MUTAGEN_IMPORT_ERROR}", file=sys.stderr)
        return 2

    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        tracks, document, source_text = parse_xml_tracks(xml_path, root)
        records = discover_audio(root)
        classify_tracks(tracks, records, root)
    except (ET.ParseError, OSError, ValueError) as exc:
        print(f"ERROR: reconciliation failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    proposals = {track.track_id: track.proposed_path for track in tracks if track.proposed_path}
    proposed_xml = output_dir / f"{xml_path.stem}.proposed.xml"
    proposed_text = make_proposed_xml(source_text, proposals)
    with proposed_xml.open("w", encoding="utf-8", newline="") as handle:
        handle.write(proposed_text)

    track_fields = [
        "track_id",
        "name",
        "artist",
        "xml_location",
        "decoded_path",
        "location_type",
        "xml_size",
        "xml_duration",
        "comments",
        "source_keys",
        "relative_hint",
        "candidate_count",
        "best_candidate",
        "candidate_score",
        "candidate_evidence",
        "status",
        "proposed_path",
        "proposed_location",
        "decision",
        "notes",
    ]
    write_tsv(output_dir / "track-status.tsv", track_fields, (track_row(track) for track in tracks))

    folder_fields = [
        "relative_path",
        "size",
        "duration",
        "title",
        "artist",
        "source_keys",
        "xml_track_ids",
        "status",
        "metadata_error",
    ]
    folder_data = folder_rows(records, tracks, root)
    write_tsv(output_dir / "folder-status.tsv", folder_fields, folder_data)

    playlist_data = playlist_rows(document, {track.track_id for track in tracks})
    playlist_fields = [
        "node_path",
        "type",
        "name",
        "declared_entries",
        "observed_entries",
        "valid_track_keys",
        "orphan_track_keys",
    ]
    write_tsv(output_dir / "playlist-status.tsv", playlist_fields, playlist_data)

    duplicate_data = duplicate_target_rows(tracks)
    duplicate_fields = [
        "target_absolute_path",
        "target_relative_path",
        "target_track_ids",
        "exact_collection_track_ids",
        "source_keys",
        "xml_locations",
        "evidence",
    ]
    write_tsv(output_dir / "duplicate-targets.tsv", duplicate_fields, duplicate_data)

    summary_rows = build_summary(
        xml_path,
        root,
        records,
        tracks,
        playlist_data,
        folder_data,
        len(duplicate_data),
        proposed_xml,
    )
    write_tsv(output_dir / "summary.tsv", ["metric", "value"], ({"metric": key, "value": value} for key, value in summary_rows))
    write_readme(output_dir / "README.md", xml_path, root, proposed_xml, tracks, records)

    try:
        proposed_document = ET.parse(proposed_xml).getroot()
        proposed_tracks = proposed_document.find("COLLECTION")
        source_tracks = document.find("COLLECTION")
        if proposed_tracks is None or source_tracks is None:
            raise ValueError("proposed XML is missing COLLECTION")
        source_ids = [element.attrib.get("TrackID", "") for element in source_tracks.findall("TRACK")]
        proposed_ids = [element.attrib.get("TrackID", "") for element in proposed_tracks.findall("TRACK")]
        if proposed_ids != source_ids:
            raise ValueError("proposed XML collection track count changed")
        source_playlist_section = source_text.split("<PLAYLISTS>", 1)[1]
        proposed_text_playlist_section = proposed_text.split("<PLAYLISTS>", 1)[1]
        if proposed_text_playlist_section != source_playlist_section:
            raise ValueError("proposed XML playlist section changed")
    except (ET.ParseError, OSError, ValueError) as exc:
        print(f"ERROR: proposed XML validation failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(f"XML_TRACKS={len(tracks)}")
    print(f"AUDIO_FILES={len(records)}")
    print(f"PLAYLIST_NODES={len(playlist_data)}")
    print(f"PROPOSED_LOCATION_CHANGES={len(proposals)}")
    for status, count in sorted(Counter(track.status for track in tracks).items()):
        print(f"TRACK_STATUS_{status}={count}")
    print(f"OUTPUT_DIR={output_dir}")
    print(f"PROPOSED_XML={proposed_xml}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
