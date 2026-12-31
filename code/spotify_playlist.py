#!/usr/bin/env python3
"""Discover and download reviewed mappings for Spotify playlists.

Spotify is treated as a catalog only.  ``spotdl save`` supplies playlist
metadata; an independently hosted URL (normally returned by spotDL preload or
resolved with yt-dlp search) is the only URL passed to the audio downloader.
The TSV mapping is intentionally separate from yt-dlp's text archives so a
Spotify track ID can never be mistaken for an extractor ID.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlsplit, urlunsplit


try:
    from mutagen.mp4 import MP4, MP4Tags
except ImportError:  # pragma: no cover - download still works without tag support
    MP4 = None  # type: ignore[assignment,misc]
    MP4Tags = None  # type: ignore[assignment,misc]


MAPPING_FIELDS = [
    "status",
    "playlist_name",
    "playlist_position",
    "spotify_track_id",
    "spotify_url",
    "title",
    "artists",
    "album",
    "duration_seconds",
    "isrc",
    "candidate_service",
    "candidate_url",
    "candidate_id",
    "candidate_title",
    "candidate_artist",
    "candidate_duration_seconds",
    "title_score",
    "artist_score",
    "duration_delta_seconds",
    "decision_notes",
    "actual_source_service",
    "actual_source_id",
    "approval_time",
    "result_relative_path",
]

SUMMARY_CATEGORIES = [
    "Spotify metadata failure",
    "Authentication required or failed",
    "Unsupported local track or episode",
    "Unavailable Spotify item",
    "No audio candidate",
    "Ambiguous candidate",
    "Pending review",
    "Approved mapping download failed",
    "Successfully downloaded",
    "Already present or reused",
]

AUDIO_SUFFIXES = {".aac", ".aif", ".aiff", ".flac", ".m4a", ".mp3", ".ogg", ".opus", ".wav"}
SPOTIFY_ID_RE = re.compile(r"^[A-Za-z0-9]{6,64}$")
URL_RE = re.compile(r"^https?://", re.IGNORECASE)
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
VERSION_MARKERS = (
    "acoustic",
    "clean",
    "cover",
    "edit",
    "explicit",
    "instrumental",
    "karaoke",
    "live",
    "remix",
    "slowed",
    "sped up",
    "speed up",
)

Row = Dict[str, str]


def clean_cell(value: object) -> str:
    """Make a value safe for a tab-separated audit file."""

    if value is None:
        return ""
    return CONTROL_RE.sub(" ", str(value)).strip()


def canonical_playlist_url(value: str) -> Tuple[str, str]:
    """Validate and canonicalize a public Spotify playlist URL."""

    value = str(value or "").strip()
    parts = urlsplit(value)
    host = parts.netloc.casefold()
    if parts.scheme.casefold() != "https" or host not in {"open.spotify.com", "www.open.spotify.com"}:
        raise ValueError("Spotify playlist URL must use https://open.spotify.com/playlist/<id>")
    path_parts = [part for part in parts.path.split("/") if part]
    if len(path_parts) != 2 or path_parts[0].casefold() != "playlist" or not SPOTIFY_ID_RE.fullmatch(path_parts[1]):
        raise ValueError("Spotify playlist URL must contain a stable playlist ID")
    playlist_id = path_parts[1]
    return f"https://open.spotify.com/playlist/{playlist_id}", playlist_id


def spotify_track_url(value: str) -> Tuple[str, str]:
    """Return a canonical Spotify track URL and track ID."""

    value = str(value or "").strip()
    if value.startswith("spotify:track:"):
        track_id = value.rsplit(":", 1)[-1]
        if SPOTIFY_ID_RE.fullmatch(track_id):
            return f"https://open.spotify.com/track/{track_id}", track_id
    parts = urlsplit(value)
    if parts.scheme.casefold() != "https" or parts.netloc.casefold().removeprefix("www.") != "open.spotify.com":
        return "", ""
    path_parts = [part for part in parts.path.split("/") if part]
    if len(path_parts) != 2 or path_parts[0].casefold() != "track" or not SPOTIFY_ID_RE.fullmatch(path_parts[1]):
        return "", ""
    track_id = path_parts[1]
    return f"https://open.spotify.com/track/{track_id}", track_id


def _first(value: object) -> object:
    if isinstance(value, (list, tuple)):
        return value[0] if value else ""
    return value


def _text(value: object) -> str:
    value = _first(value)
    if isinstance(value, Mapping):
        for key in ("name", "title", "value", "id"):
            if value.get(key):
                return clean_cell(value[key])
        return ""
    return clean_cell(value)


def _get(record: Mapping[str, object], *keys: str) -> object:
    for key in keys:
        if key in record and record[key] not in (None, ""):
            return record[key]
    return ""


def _nested(record: Mapping[str, object], parent: str, *keys: str) -> object:
    value = record.get(parent)
    if isinstance(value, Mapping):
        return _get(value, *keys)
    return ""


def parse_duration(value: object) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, bool):
        return ""
    if isinstance(value, (int, float)):
        number = float(value)
        if number > 10000:
            number /= 1000.0
        return str(int(round(number))) if number >= 0 else ""
    text = str(value).strip()
    if not text:
        return ""
    if ":" in text:
        parts = text.split(":")
        try:
            seconds = 0
            for part in parts:
                seconds = seconds * 60 + int(float(part))
            return str(seconds)
        except ValueError:
            return ""
    try:
        number = float(text)
    except ValueError:
        return ""
    if number > 10000:
        number /= 1000.0
    return str(int(round(number))) if number >= 0 else ""


def artists_text(value: object) -> str:
    if isinstance(value, (list, tuple)):
        values: List[str] = []
        for item in value:
            if isinstance(item, Mapping):
                item_text = _text(_get(item, "name", "artist", "title"))
            else:
                item_text = _text(item)
            if item_text and item_text not in values:
                values.append(item_text)
        return ", ".join(values)
    return _text(value)


def flatten_metadata(value: object) -> List[Mapping[str, object]]:
    """Flatten spotDL JSON, JSONL-like wrappers, and paginated containers."""

    if isinstance(value, list):
        result: List[Mapping[str, object]] = []
        for item in value:
            result.extend(flatten_metadata(item))
        return result
    if not isinstance(value, Mapping):
        return []
    for key in ("songs", "tracks", "items", "results", "data", "pages"):
        child = value.get(key)
        if isinstance(child, (list, Mapping)):
            flattened = flatten_metadata(child)
            if flattened:
                return flattened
    if isinstance(value.get("playlist"), Mapping):
        flattened = flatten_metadata(value["playlist"])
        if flattened:
            return flattened
    if any(key in value for key in ("url", "spotify_url", "song_id", "track_id", "name", "title")):
        return [value]
    return []


def load_metadata_file(path: Path) -> List[Mapping[str, object]]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    stripped = raw.strip()
    if not stripped:
        return []
    try:
        return flatten_metadata(json.loads(stripped))
    except json.JSONDecodeError:
        pass
    lines = [line for line in raw.splitlines() if line.strip()]
    jsonl: List[Mapping[str, object]] = []
    for line in lines:
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            jsonl = []
            break
        jsonl.extend(flatten_metadata(value))
    if jsonl:
        return jsonl
    if "\t" in raw:
        reader = csv.DictReader(raw.splitlines(), delimiter="\t")
        return [dict(row) for row in reader if row]
    raise ValueError(f"spotDL metadata is not valid JSON, JSONL, or TSV: {path}")


def track_row(record: Mapping[str, object], playlist_name: str, position: int) -> Row:
    nested_track = record.get("track")
    if isinstance(nested_track, Mapping):
        combined: Dict[str, object] = dict(nested_track)
        combined.update({key: value for key, value in record.items() if key not in {"track"}})
        record = combined
    candidate = record.get("candidate")
    candidate_map = candidate if isinstance(candidate, Mapping) else {}
    spotify_value = _get(record, "spotify_url", "track_url", "spotify_uri", "uri", "url")
    spotify_url, track_id = spotify_track_url(_text(spotify_value))
    if not track_id:
        track_id = _text(_get(record, "spotify_track_id", "track_id", "song_id", "id"))
        if not SPOTIFY_ID_RE.fullmatch(track_id):
            track_id = ""
        if track_id:
            spotify_url = f"https://open.spotify.com/track/{track_id}"

    album_value = _get(record, "album", "album_name")
    album = _text(album_value)
    if isinstance(album_value, Mapping):
        album = _text(_get(album_value, "name", "title"))
    artist_value = _get(record, "artists", "artist", "artist_name", "album_artist")
    title = _text(_get(record, "title", "name", "song"))
    candidate_url = _text(
        _get(
            record,
            "candidate_url",
            "download_url",
            "audio_url",
            "source_url",
            "youtube_url",
            "soundcloud_url",
        )
        or _get(candidate_map, "url", "candidate_url", "download_url", "source_url")
    )
    raw_url = _text(_get(record, "url"))
    if not candidate_url and raw_url and URL_RE.match(raw_url) and not spotify_track_url(raw_url)[1]:
        candidate_url = raw_url
    candidate_title = _text(_get(record, "candidate_title") or _get(candidate_map, "title", "name"))
    candidate_artist = _text(_get(record, "candidate_artist") or _get(candidate_map, "artist", "artists", "uploader"))
    candidate_duration = parse_duration(
        _get(record, "candidate_duration_seconds")
        or _get(candidate_map, "duration", "duration_seconds", "duration_ms")
    )
    availability = _text(_get(record, "availability", "available", "is_playable", "playable"))
    item_type = _text(_get(record, "type", "item_type", "kind")).casefold()
    is_local = bool(_get(record, "is_local", "local")) or availability.casefold() == "local"
    is_episode = item_type in {"episode", "podcast"} or bool(_get(record, "is_episode"))
    is_available = availability.casefold() not in {"false", "0", "unavailable", "restricted", "market-restricted"}
    isrc = _text(_get(record, "isrc") or _nested(record, "external_ids", "isrc"))
    row: Row = {field: "" for field in MAPPING_FIELDS}
    row.update(
        {
            "playlist_name": clean_cell(playlist_name),
            "playlist_position": str(position),
            "spotify_track_id": track_id,
            "spotify_url": spotify_url,
            "title": title,
            "artists": artists_text(artist_value),
            "album": album,
            "duration_seconds": parse_duration(_get(record, "duration_seconds", "duration", "duration_ms")),
            "isrc": isrc,
            "candidate_url": candidate_url,
            "candidate_title": candidate_title,
            "candidate_artist": artists_text(candidate_artist),
            "candidate_duration_seconds": candidate_duration,
        }
    )
    if is_local:
        row["status"] = "UNSUPPORTED_LOCAL"
        row["decision_notes"] = "Spotify local file has no independently hosted audio source"
    elif is_episode:
        row["status"] = "UNSUPPORTED_EPISODE"
        row["decision_notes"] = "Podcast episodes are outside the music-only first release"
    elif not track_id or not title:
        row["status"] = "METADATA_FAILURE"
        row["decision_notes"] = "Missing stable Spotify track ID or title"
    elif not is_available:
        row["status"] = "UNAVAILABLE_SPOTIFY"
        row["decision_notes"] = "Spotify item is unavailable or market restricted"
    return row


def normalized_text(value: str) -> str:
    value = value.casefold()
    value = re.sub(r"\[[^]]*\]|\([^)]*\)", " ", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def version_markers(value: str) -> set[str]:
    lowered = value.casefold()
    return {marker for marker in VERSION_MARKERS if marker in lowered}


def similarity(left: str, right: str) -> float:
    left_norm, right_norm = normalized_text(left), normalized_text(right)
    if not left_norm or not right_norm:
        return 0.0
    sequence = SequenceMatcher(None, left_norm, right_norm).ratio()
    left_tokens, right_tokens = set(left_norm.split()), set(right_norm.split())
    overlap = len(left_tokens & right_tokens) / max(len(left_tokens | right_tokens), 1)
    return max(sequence, overlap)


def duration_delta(left: str, right: str) -> str:
    if not left or not right:
        return ""
    try:
        return str(abs(int(float(left)) - int(float(right))))
    except ValueError:
        return ""


def candidate_url_info(value: str) -> Tuple[str, str, str]:
    """Return service, stable source ID, and canonical direct URL."""

    value = str(value or "").strip()
    if not URL_RE.match(value):
        return "", "", ""
    parts = urlsplit(value)
    host = parts.netloc.casefold().removeprefix("www.")
    path = parts.path.rstrip("/")
    query = parse_qs(parts.query, keep_blank_values=False)
    if host in {"youtube.com", "music.youtube.com", "m.youtube.com", "youtu.be"}:
        if host == "youtu.be":
            source_id = path.lstrip("/").split("/", 1)[0]
        else:
            source_id = (query.get("v") or [""])[0]
            if not source_id:
                match = re.search(r"/(?:shorts|embed|live)/([^/]+)", path)
                source_id = match.group(1) if match else ""
        if not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", source_id or ""):
            return "", "", ""
        return "youtube", source_id, f"https://www.youtube.com/watch?v={source_id}"
    if host == "soundcloud.com" or host.endswith(".soundcloud.com"):
        if "/sets/" in path.casefold() or path.count("/") < 2:
            return "", "", ""
        source_id = path.rsplit("/", 1)[-1]
        if not source_id:
            return "", "", ""
        return "soundcloud", source_id, urlunsplit(("https", host, path, "", ""))
    if host.endswith(".bandcamp.com") and re.search(r"/(track|album)/[^/]+$", path, re.IGNORECASE):
        source_id = f"{host}{path}"
        return "bandcamp", source_id, urlunsplit(("https", host, path, "", ""))
    return "", "", ""


def score_candidate(row: Row, candidate: Mapping[str, object]) -> Row:
    candidate_url = clean_cell(
        candidate.get("candidate_url") or candidate.get("url") or candidate.get("webpage_url") or candidate.get("original_url")
    )
    service, source_id, canonical_url = candidate_url_info(candidate_url)
    candidate_title = clean_cell(candidate.get("candidate_title") or candidate.get("title") or candidate.get("name"))
    candidate_artist = artists_text(
        candidate.get("candidate_artist")
        or candidate.get("artist")
        or candidate.get("artists")
        or candidate.get("uploader")
        or candidate.get("channel")
    )
    candidate_duration = parse_duration(
        candidate.get("candidate_duration_seconds") or candidate.get("duration") or candidate.get("duration_seconds")
    )
    result = dict(row)
    result.update(
        {
            "candidate_service": service,
            "candidate_url": canonical_url,
            "candidate_id": source_id,
            "candidate_title": candidate_title,
            "candidate_artist": candidate_artist,
            "candidate_duration_seconds": candidate_duration,
            "title_score": f"{similarity(row.get('title', ''), candidate_title):.4f}",
            "artist_score": f"{similarity(row.get('artists', ''), candidate_artist):.4f}",
            "duration_delta_seconds": duration_delta(row.get("duration_seconds", ""), candidate_duration),
        }
    )
    return result


def choose_candidate(row: Row, candidates: Sequence[Mapping[str, object]]) -> Row:
    scored = [score_candidate(row, candidate) for candidate in candidates]
    scored = [item for item in scored if item.get("candidate_service") and item.get("candidate_url")]
    if not scored:
        result = dict(row)
        result["status"] = "NO_AUDIO_CANDIDATE"
        result["decision_notes"] = "No direct YouTube, SoundCloud track, or Bandcamp track/album candidate"
        return result

    def numeric(item: Row, key: str) -> float:
        try:
            return float(item.get(key, ""))
        except ValueError:
            return 0.0

    def candidate_score(item: Row) -> float:
        title_score = numeric(item, "title_score")
        artist_score = numeric(item, "artist_score")
        delta = numeric(item, "duration_delta_seconds")
        duration_score = 1.0 if not item.get("duration_delta_seconds") else max(0.0, 1.0 - delta / 30.0)
        primary_artist = row.get("artists", "").split(",", 1)[0].strip()
        candidate_artist = item.get("candidate_artist", "")
        official_hint = "topic" in candidate_artist.casefold() or similarity(primary_artist, candidate_artist) >= 0.80
        preference = 0.02 if item.get("candidate_service") == "youtube" else 0.0
        if official_hint:
            preference += 0.02
        return title_score * 0.55 + artist_score * 0.35 + duration_score * 0.10 + preference

    scored.sort(key=lambda item: (-candidate_score(item), item.get("candidate_url", "")))
    best = dict(scored[0])
    best_score = candidate_score(best)
    second_score = candidate_score(scored[1]) if len(scored) > 1 else -1.0
    mismatched_versions = version_markers(best.get("candidate_title", "")) - version_markers(best.get("title", ""))
    duration_bad = bool(best.get("duration_delta_seconds")) and numeric(best, "duration_delta_seconds") > max(
        8.0, numeric(best, "duration_seconds") * 0.05
    )
    reasons: List[str] = [f"combined_score={best_score:.3f}"]
    if mismatched_versions:
        reasons.append("version marker mismatch: " + ", ".join(sorted(mismatched_versions)))
    if duration_bad:
        reasons.append("duration outside tolerance")
    if best_score < 0.64 or numeric(best, "title_score") < 0.72 or numeric(best, "artist_score") < 0.45 or duration_bad or mismatched_versions:
        best["status"] = "AMBIGUOUS_CANDIDATE"
    elif second_score >= 0 and best_score - second_score < 0.05:
        best["status"] = "AMBIGUOUS_CANDIDATE"
        reasons.append("top candidates too close")
    else:
        best["status"] = "PENDING"
        reasons.append("candidate requires manual approval")
    best["decision_notes"] = "; ".join(reasons)
    return best


def read_json_candidates(path: Optional[Path], track_id: str, query: str) -> List[Mapping[str, object]]:
    if path is None or not path.is_file():
        return []
    raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    if isinstance(raw, Mapping):
        selected = raw.get(track_id) or raw.get(query) or raw.get("candidates") or raw.get("results") or []
    else:
        selected = raw
    return [item for item in (selected if isinstance(selected, list) else [selected]) if isinstance(item, Mapping)]


def redact_output(value: str) -> str:
    lines: List[str] = []
    for line in value.splitlines():
        lowered = line.casefold()
        if any(term in lowered for term in ("cookie", "authorization", "client_secret", "access_token", "refresh_token", "password")):
            lines.append("[redacted credential-related tool output]")
        else:
            lines.append(line[:2000])
    return "\n".join(lines)


def command_path(value: str) -> str:
    if os.path.sep in value:
        return value
    return shutil.which(value) or value


def is_authentication_error(value: str) -> bool:
    lowered = value.casefold()
    return any(
        phrase in lowered
        for phrase in (
            "oauth",
            "must be logged in",
            "login to spotify",
            "spotifyoauth",
            "authentication failed",
            "unauthorized",
            "invalid client",
            "client credentials",
            "access token has expired",
            "playlist not available or not accessible",
        )
    )


def invoke_metadata_tool(spotdl: str, playlist_url: str, output: Path, preload: bool, timeout: int) -> Tuple[int, str, str]:
    try:
        extra_args = shlex.split(os.environ.get("SPOTDL_ARGS", ""))
    except ValueError as exc:
        return 1, "", f"Invalid SPOTDL_ARGS: {exc}"
    cmd = [command_path(spotdl), *extra_args, "save", playlist_url, "--save-file", str(output)]
    if preload:
        cmd.append("--preload")
    try:
        completed = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return 1, "", f"spotDL metadata command timed out after {timeout} seconds"
    except OSError as exc:
        return 1, "", redact_output(str(exc))
    return completed.returncode, redact_output(completed.stdout), redact_output(completed.stderr)


def invoke_candidate_search(yt_dlp: str, row: Row, result_count: int, timeout: int) -> List[Mapping[str, object]]:
    query = f"{row.get('artists', '')} - {row.get('title', '')}".strip(" -")
    cmd = [command_path(yt_dlp), "--flat-playlist", "--dump-json", "--skip-download", "--no-warnings", f"ytsearch{result_count}:{query}"]
    try:
        completed = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return []
    candidates: List[Mapping[str, object]] = []
    for line in completed.stdout.splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, Mapping):
            candidates.append(value)
    return candidates


def mapping_from_row(row: Row) -> Row:
    return {field: clean_cell(row.get(field, "")) for field in MAPPING_FIELDS}


def read_mapping(path: Path, require_header: bool = False) -> List[Row]:
    if not path.is_file():
        if require_header:
            raise ValueError(f"mapping file not found: {path}")
        return []
    with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if reader.fieldnames is None:
            if require_header:
                raise ValueError(f"mapping file has no header: {path}")
            return []
        missing = {field for field in ("status", "spotify_track_id", "spotify_url") if field not in reader.fieldnames}
        if missing:
            raise ValueError(f"mapping file is missing required columns {sorted(missing)}: {path}")
        rows: List[Row] = []
        for row in reader:
            if not row:
                continue
            if None in row and any(value not in (None, "") for value in row.get(None, []) or []):
                raise ValueError(f"mapping file contains an extra tab-separated field: {path}")
            if not row.get("spotify_track_id", "").strip():
                if any(value not in (None, "") for value in row.values()):
                    raise ValueError(f"mapping file contains a row without a Spotify track ID: {path}")
                continue
            rows.append(mapping_from_row(dict(row)))
        return rows


def atomic_write_tsv(path: Path, rows: Sequence[Row]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        with temporary.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=MAPPING_FIELDS, delimiter="\t", lineterminator="\n", extrasaction="ignore")
            writer.writeheader()
            for row in rows:
                writer.writerow(mapping_from_row(row))
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def write_manifest(path: Path, rows: Sequence[Row]) -> None:
    atomic_write_tsv(path, rows)


def summary_counts() -> Dict[str, int]:
    return {category: 0 for category in SUMMARY_CATEGORIES}


def write_summary(path: Path, counts: Mapping[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        handle.write("category\tcount\n")
        for category in SUMMARY_CATEGORIES:
            handle.write(f"{category}\t{int(counts.get(category, 0))}\n")


def load_summary(path: Path) -> Dict[str, int]:
    counts = summary_counts()
    if not path.is_file():
        return counts
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        for row in reader:
            category = row.get("category", "")
            if category in counts:
                try:
                    counts[category] = int(row.get("count", "0") or 0)
                except ValueError:
                    counts[category] = 0
    return counts


def add_status_count(counts: Dict[str, int], status: str, amount: int = 1) -> None:
    category_by_status = {
        "METADATA_FAILURE": "Spotify metadata failure",
        "AUTHENTICATION_FAILED": "Authentication required or failed",
        "UNSUPPORTED_LOCAL": "Unsupported local track or episode",
        "UNSUPPORTED_EPISODE": "Unsupported local track or episode",
        "UNAVAILABLE_SPOTIFY": "Unavailable Spotify item",
        "NO_AUDIO_CANDIDATE": "No audio candidate",
        "AMBIGUOUS_CANDIDATE": "Ambiguous candidate",
        "PENDING": "Pending review",
        "APPROVED_DOWNLOAD_FAILED": "Approved mapping download failed",
        "SUCCESS": "Successfully downloaded",
        "ALREADY_PRESENT": "Already present or reused",
        "REUSED": "Already present or reused",
    }
    category = category_by_status.get(status)
    if category:
        counts[category] += amount


def catalog_fingerprint(row: Row) -> str:
    return "|".join(row.get(key, "") for key in ("spotify_track_id", "title", "artists", "album", "duration_seconds", "isrc"))


def important_catalog_same(left: Row, right: Row) -> bool:
    return catalog_fingerprint(left) == catalog_fingerprint(right)


def source_same(left: Row, right: Row) -> bool:
    return (
        left.get("candidate_service", "") == right.get("candidate_service", "")
        and left.get("candidate_id", "") == right.get("candidate_id", "")
        and left.get("candidate_url", "") == right.get("candidate_url", "")
    )


def merge_existing_mapping(current: Row, previous: Optional[Row]) -> Row:
    if previous is None:
        return current
    merged = dict(current)
    if previous.get("status") == "APPROVED" and important_catalog_same(current, previous):
        if not current.get("candidate_url") or source_same(current, previous):
            for key in MAPPING_FIELDS:
                if previous.get(key) and not current.get(key):
                    merged[key] = previous[key]
            merged["status"] = "APPROVED"
            merged["approval_time"] = previous.get("approval_time", "")
            merged["result_relative_path"] = previous.get("result_relative_path", "")
            merged["decision_notes"] = "Reused unchanged approved mapping"
            return merged
        merged["status"] = "PENDING"
        merged["result_relative_path"] = ""
        merged["approval_time"] = ""
        merged["decision_notes"] = "Resolved source changed; manual approval required again"
        return merged
    if previous.get("status") in {"PENDING", "AMBIGUOUS_CANDIDATE", "NO_AUDIO_CANDIDATE"}:
        if not current.get("candidate_url") and previous.get("candidate_url"):
            for key in MAPPING_FIELDS:
                if not merged.get(key):
                    merged[key] = previous.get(key, "")
            merged["status"] = previous.get("status", "PENDING")
            merged["decision_notes"] = "Candidate not revalidated; prior evidence retained for review"
    return merged


def discover(args: argparse.Namespace) -> int:
    summary = summary_counts()
    try:
        playlist_url, _ = canonical_playlist_url(args.playlist_url)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        add_status_count(summary, "METADATA_FAILURE")
        write_summary(args.summary, summary)
        return 2

    args.run_dir.mkdir(parents=True, exist_ok=True)
    metadata_path = args.metadata_file
    tool_stdout = ""
    tool_stderr = ""
    if metadata_path is None:
        metadata_path = args.run_dir / "spotify_metadata.spotdl"
        status, tool_stdout, tool_stderr = invoke_metadata_tool(
            args.spotdl,
            playlist_url,
            metadata_path,
            args.preload,
            args.timeout_seconds,
        )
        log_path = args.run_dir / "spotify_metadata.log"
        log_path.write_text((tool_stdout + "\n" + tool_stderr).strip() + "\n", encoding="utf-8")
        if status != 0 or not metadata_path.is_file():
            combined = (tool_stdout + "\n" + tool_stderr).casefold()
            add_status_count(summary, "AUTHENTICATION_FAILED" if is_authentication_error(combined) else "METADATA_FAILURE")
            write_summary(args.summary, summary)
            print(f"error: spotDL metadata retrieval failed; detailed log: {log_path}", file=sys.stderr)
            return 1

    try:
        records = load_metadata_file(metadata_path)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        add_status_count(summary, "METADATA_FAILURE")
        write_summary(args.summary, summary)
        print(f"error: cannot parse spotDL metadata: {exc}", file=sys.stderr)
        return 1
    if not records:
        add_status_count(summary, "METADATA_FAILURE")
        write_summary(args.summary, summary)
        print("error: spotDL metadata contained no track records", file=sys.stderr)
        return 1

    try:
        previous_rows = read_mapping(args.mapping_file) if args.mapping_file.is_file() else []
    except (OSError, ValueError) as exc:
        add_status_count(summary, "METADATA_FAILURE")
        write_summary(args.summary, summary)
        print(f"error: cannot read existing Spotify mapping state: {exc}", file=sys.stderr)
        return 1
    previous_by_id = {row.get("spotify_track_id", ""): row for row in previous_rows if row.get("spotify_track_id")}
    mapping_rows: Dict[str, Row] = {}
    manifest_rows: List[Row] = []
    positions: Dict[str, List[str]] = {}
    for position, record in enumerate(records, start=1):
        row = track_row(record, args.playlist_name, position)
        track_id = row.get("spotify_track_id", "")
        if track_id:
            positions.setdefault(track_id, []).append(str(position))
        if track_id and track_id in mapping_rows:
            duplicate = dict(mapping_rows[track_id])
            duplicate["playlist_position"] = str(position)
            duplicate["status"] = "DUPLICATE"
            duplicate["decision_notes"] = f"Duplicate playlist occurrence; primary position {mapping_rows[track_id].get('playlist_position', '')}"
            manifest_rows.append(duplicate)
            continue
        if row.get("status") == "":
            candidates: List[Mapping[str, object]] = []
            if row.get("candidate_url"):
                candidates.append(
                    {
                        "candidate_url": row.get("candidate_url", ""),
                        "candidate_title": row.get("candidate_title", ""),
                        "candidate_artist": row.get("candidate_artist", ""),
                        "candidate_duration_seconds": row.get("candidate_duration_seconds", ""),
                    }
                )
            if not candidates:
                candidates = read_json_candidates(args.candidate_file, track_id, f"{row.get('artists', '')} - {row.get('title', '')}".strip(" -"))
            if not candidates and args.resolve_candidates and args.yt_dlp:
                candidates = invoke_candidate_search(args.yt_dlp, row, args.candidate_count, args.timeout_seconds)
            row = choose_candidate(row, candidates)
        row = merge_existing_mapping(row, previous_by_id.get(track_id)) if track_id else row
        if track_id:
            mapping_rows[track_id] = row
        manifest_rows.append(dict(row))

    for old_id, old_row in previous_by_id.items():
        if old_id not in mapping_rows:
            removed = dict(old_row)
            removed["status"] = "REMOVED_FROM_PLAYLIST"
            removed["playlist_position"] = ""
            removed["decision_notes"] = "Retained mapping; Spotify item is absent from the current playlist and local media is untouched"
            mapping_rows[old_id] = removed

    for track_id, row in mapping_rows.items():
        if track_id in positions and len(positions[track_id]) > 1:
            row["decision_notes"] = (row.get("decision_notes", "") + "; " if row.get("decision_notes") else "") + "occurs at positions " + ",".join(positions[track_id])
        add_status_count(summary, row.get("status", ""))

    mapping_order = sorted(mapping_rows.values(), key=lambda row: row.get("spotify_track_id", ""))
    manifest_rows.sort(key=lambda row: (int(row.get("playlist_position", "0") or 0), row.get("spotify_track_id", ""), row.get("status", "")))
    try:
        atomic_write_tsv(args.mapping_file, mapping_order)
        write_manifest(args.output, manifest_rows)
        write_summary(args.summary, summary)
    except OSError as exc:
        print(f"error: cannot write Spotify discovery state: {exc}", file=sys.stderr)
        return 1

    pending = summary["Pending review"] + summary["Ambiguous candidate"] + summary["No audio candidate"]
    print(f"Discovered {len(records)} Spotify playlist occurrences; {pending} require review or resolution")
    print(f"Review manifest: {args.output}")
    print(f"Persistent mappings: {args.mapping_file}")
    return 0


def safe_playlist_name(value: str) -> bool:
    return bool(value) and value not in {".", ".."} and not any(char in value for char in "/\\\x00\n\r\t")


def safe_filename(title: str, fallback: str) -> str:
    value = CONTROL_RE.sub(" ", title).strip()
    value = re.sub(r"[/:*?\"<>|]", "-", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    return (value or fallback or "Spotify track")[:180]


def allocate_destination(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    counter = 2
    while True:
        candidate = path.with_name(f"{stem} ({counter}){suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def relative_path(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def write_provenance(path: Path, row: Row) -> None:
    if MP4 is None or path.suffix.casefold() != ".m4a":
        return
    try:
        media = MP4(path)
        if media.tags is None:
            media.tags = MP4Tags()
        tags = media.tags
        tags["©nam"] = [row.get("title", "")]
        if row.get("artists"):
            tags["©ART"] = [row["artists"]]
        if row.get("album"):
            tags["©alb"] = [row["album"]]
        source_url = row.get("candidate_url", "")
        spotify_url = row.get("spotify_url", "")
        if source_url:
            tags["purl"] = [source_url]
        tags["©cmt"] = [f"Spotify URL: {spotify_url}\nAudio source: {source_url}"]
        if row.get("spotify_track_id"):
            tags["----:com.apple.iTunes:SPOTIFY_TRACK_ID"] = [row["spotify_track_id"].encode("utf-8")]
        if spotify_url:
            tags["----:com.apple.iTunes:SPOTIFY_URL"] = [spotify_url.encode("utf-8")]
        media.save()
    except Exception as exc:  # pragma: no cover - corrupt source files are retained
        raise RuntimeError(f"unable to write Spotify metadata to {path.name}: {exc}") from exc


def append_unique_line(path: Path, line: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = set(path.read_text(encoding="utf-8", errors="replace").splitlines()) if path.is_file() else set()
    if line not in existing:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def archive_line(row: Row) -> str:
    service = row.get("candidate_service", "").strip().casefold()
    source_id = row.get("candidate_id", "").strip()
    if service and source_id:
        return f"{service} {source_id}"
    return ""


def content_reuse(row: Row, args: argparse.Namespace, target_dir: Path) -> Optional[Tuple[Path, str]]:
    if not args.content_index or not args.content_index.is_file():
        return None
    try:
        import content_dedup

        records = content_dedup.load_records(args.content_index)
        keys = content_dedup.source_keys(service="spotify", video_id=row.get("spotify_track_id", ""), urls=(row.get("spotify_url", ""), row.get("candidate_url", "")))
        lookup = content_dedup.source_lookup(records)
        candidates: Dict[str, Mapping[str, object]] = {}
        for key in keys:
            for record in lookup.get(key, []):
                path_text = str(record.get("path", ""))
                if path_text:
                    candidates[path_text] = record
        for path_text in sorted(candidates):
            source = (args.target_directory / path_text).resolve()
            if not source.is_file() or not within(source, args.target_directory) or within(source, target_dir):
                continue
            destination = allocate_destination(target_dir / f"{safe_filename(row.get('title', ''), row.get('spotify_track_id', ''))}{source.suffix}")
            copied, _ = content_dedup.copy_if_needed(source, destination, str(candidates[path_text].get("sha256", "")))
            return copied, path_text
    except (ImportError, OSError, ValueError):
        return None
    return None


def run_yt_dlp(row: Row, args: argparse.Namespace, staging: Path, archive: Path) -> Tuple[int, str]:
    output_template = staging / "%(title)s.%(ext)s"
    cmd = [
        command_path(args.yt_dlp),
        "--ignore-errors",
        "--no-abort-on-error",
        "--no-playlist",
        "--continue",
        "--no-overwrites",
        "--format",
        "bestaudio/best",
        "--extract-audio",
        "--audio-format",
        "m4a",
        "--audio-quality",
        "0",
        "--add-metadata",
        "--embed-thumbnail",
        "--newline",
        "--retries",
        str(args.download_retries),
        "--fragment-retries",
        str(args.fragment_retries),
        "--file-access-retries",
        str(args.file_access_retries),
        "--download-archive",
        str(archive),
        "--output",
        str(output_template),
        row["candidate_url"],
    ]
    if args.proxy:
        cmd.extend(["--proxy", args.proxy])
    if args.js_runtimes:
        cmd.extend(["--js-runtimes", args.js_runtimes])
    if args.remote_components:
        cmd.extend(["--remote-components", args.remote_components])
    source_service = row.get("candidate_service", "")
    if source_service == "youtube":
        cookie_file = args.youtube_cookie_file
        if cookie_file and cookie_file.is_file():
            private_cookie = staging / ".cookies.txt"
            shutil.copyfile(cookie_file, private_cookie)
            os.chmod(private_cookie, 0o600)
            cmd.extend(["--cookies", str(private_cookie)])
        elif args.youtube_cookie_browser:
            cmd.extend(["--cookies-from-browser", args.youtube_cookie_browser])
    try:
        completed = subprocess.run(cmd, capture_output=True, text=True, timeout=args.timeout_seconds, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, redact_output(str(exc))
    output = redact_output((completed.stdout + "\n" + completed.stderr).strip())
    return completed.returncode, output


def download(args: argparse.Namespace) -> int:
    if not safe_playlist_name(args.playlist_name):
        print("error: unsafe Spotify playlist name", file=sys.stderr)
        return 2
    try:
        rows = read_mapping(args.mapping_file, require_header=True)
    except (OSError, ValueError) as exc:
        print(f"error: cannot read Spotify mappings: {exc}", file=sys.stderr)
        return 1
    counts = load_summary(args.summary)
    args.target_directory.mkdir(parents=True, exist_ok=True)
    playlist_directory = (
        args.playlist_directory.expanduser().resolve()
        if args.playlist_directory is not None
        else Path(os.environ.get("PLAYLIST_DIRECTORY", str(args.target_directory))).expanduser().resolve()
    )
    playlist_directory.mkdir(parents=True, exist_ok=True)
    target_dir = playlist_directory / args.playlist_name
    target_dir.mkdir(parents=True, exist_ok=True)
    args.archive_file.parent.mkdir(parents=True, exist_ok=True)
    failures: List[str] = []
    changed = False
    for row in rows:
        if row.get("status") != "APPROVED":
            continue
        service, source_id, canonical_url = candidate_url_info(row.get("candidate_url", ""))
        if not service:
            row["status"] = "APPROVED_DOWNLOAD_FAILED"
            row["decision_notes"] = "Approved row has no supported direct audio candidate"
            add_status_count(counts, "APPROVED_DOWNLOAD_FAILED")
            failures.append(row.get("spotify_track_id", "unknown"))
            changed = True
            continue
        row["candidate_service"], row["candidate_id"], row["candidate_url"] = service, source_id, canonical_url
        expected_relative = row.get("result_relative_path", "")
        expected = args.target_directory / expected_relative if expected_relative else None
        if expected is not None and within(expected, args.target_directory) and expected.is_file():
            add_status_count(counts, "ALREADY_PRESENT")
            append_unique_line(args.archive_file, archive_line(row))
            continue

        reused = content_reuse(row, args, target_dir)
        if reused:
            destination, _ = reused
            try:
                write_provenance(destination, row)
            except RuntimeError as exc:
                row["decision_notes"] = str(exc)
            row["result_relative_path"] = relative_path(args.target_directory, destination)
            row["actual_source_service"] = service
            row["actual_source_id"] = source_id
            if not row.get("approval_time"):
                row["approval_time"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            add_status_count(counts, "REUSED")
            append_unique_line(args.archive_file, archive_line(row))
            changed = True
            continue

        staging = args.target_directory / ".spotify-staging" / row.get("spotify_track_id", "unknown")
        staging.mkdir(parents=True, exist_ok=True)
        status, tool_output = run_yt_dlp(row, args, staging, args.archive_file)
        audio_files = sorted(path for path in staging.iterdir() if path.is_file() and path.suffix.casefold() in AUDIO_SUFFIXES and not path.name.startswith("."))
        if status != 0 or not audio_files:
            row["status"] = "APPROVED_DOWNLOAD_FAILED"
            row["decision_notes"] = f"yt-dlp status {status}; no completed audio file" if not audio_files else f"yt-dlp status {status}"
            failures.append(row.get("spotify_track_id", "unknown"))
            add_status_count(counts, "APPROVED_DOWNLOAD_FAILED")
            changed = True
            if tool_output:
                (args.run_dir / f"spotify-download-{row.get('spotify_track_id', 'unknown')}.log").write_text(tool_output + "\n", encoding="utf-8")
            continue
        source_file = audio_files[0]
        destination = allocate_destination(target_dir / f"{safe_filename(row.get('title', ''), row.get('spotify_track_id', ''))}{source_file.suffix}")
        try:
            shutil.move(str(source_file), str(destination))
            write_provenance(destination, row)
        except (OSError, RuntimeError) as exc:
            row["status"] = "APPROVED_DOWNLOAD_FAILED"
            row["decision_notes"] = str(exc)
            failures.append(row.get("spotify_track_id", "unknown"))
            add_status_count(counts, "APPROVED_DOWNLOAD_FAILED")
            changed = True
            continue
        row["result_relative_path"] = relative_path(args.target_directory, destination)
        row["actual_source_service"] = service
        row["actual_source_id"] = source_id
        row["approval_time"] = row.get("approval_time") or datetime.now(timezone.utc).isoformat(timespec="seconds")
        add_status_count(counts, "SUCCESS")
        append_unique_line(args.archive_file, archive_line(row))
        changed = True
        shutil.rmtree(staging, ignore_errors=True)

    if changed:
        try:
            atomic_write_tsv(args.mapping_file, rows)
        except OSError as exc:
            print(f"error: cannot update Spotify mappings: {exc}", file=sys.stderr)
            return 1
    write_summary(args.summary, counts)
    if failures:
        print(f"Spotify approved downloads failed for {len(failures)} mapping(s); see {args.run_dir}", file=sys.stderr)
        return 1
    print(f"Spotify approved download pass complete: {counts['Successfully downloaded']} downloaded, {counts['Already present or reused']} already present/reused")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Review-gated Spotify playlist metadata and audio-source mappings")
    subparsers = parser.add_subparsers(dest="command", required=True)

    discover_parser = subparsers.add_parser("discover", help="save Spotify metadata and write PENDING mappings")
    discover_parser.add_argument("--playlist-name", required=True)
    discover_parser.add_argument("--playlist-url", required=True)
    discover_parser.add_argument("--run-dir", type=Path, required=True)
    discover_parser.add_argument("--output", type=Path, required=True)
    discover_parser.add_argument("--mapping-file", type=Path, required=True)
    discover_parser.add_argument("--summary", type=Path, required=True)
    discover_parser.add_argument("--spotdl", default=os.environ.get("SPOTDL_BIN", "spotdl"))
    discover_parser.add_argument("--yt-dlp", default=os.environ.get("YT_DLP_BIN", "yt-dlp"))
    discover_parser.add_argument("--candidate-file", type=Path)
    discover_parser.add_argument("--metadata-file", type=Path)
    discover_parser.add_argument("--candidate-count", type=int, default=int(os.environ.get("SPOTIFY_SEARCH_RESULTS", "5")))
    discover_parser.add_argument("--timeout-seconds", type=int, default=int(os.environ.get("SPOTIFY_METADATA_TIMEOUT_SECONDS", "300")))
    discover_parser.add_argument("--preload", action="store_true", default=os.environ.get("SPOTDL_PRELOAD", "0") == "1")
    discover_parser.add_argument("--no-resolve", dest="resolve_candidates", action="store_false")
    discover_parser.set_defaults(handler=discover, resolve_candidates=True)

    download_parser = subparsers.add_parser("download", help="download only rows explicitly marked APPROVED")
    download_parser.add_argument("--mapping-file", "--file", dest="mapping_file", type=Path, required=True)
    download_parser.add_argument("--target-directory", type=Path, required=True)
    download_parser.add_argument("--playlist-directory", type=Path)
    download_parser.add_argument("--playlist-name", required=True)
    download_parser.add_argument("--archive-file", type=Path, required=True)
    download_parser.add_argument("--summary", type=Path, required=True)
    download_parser.add_argument("--run-dir", type=Path, required=True)
    download_parser.add_argument("--content-index", type=Path)
    download_parser.add_argument("--yt-dlp", default=os.environ.get("YT_DLP_BIN", "yt-dlp"))
    download_parser.add_argument("--timeout-seconds", type=int, default=int(os.environ.get("SPOTIFY_DOWNLOAD_TIMEOUT_SECONDS", "1800")))
    download_parser.add_argument("--download-retries", type=int, default=int(os.environ.get("DOWNLOAD_RETRIES", "10")))
    download_parser.add_argument("--fragment-retries", type=int, default=int(os.environ.get("FRAGMENT_RETRIES", "10")))
    download_parser.add_argument("--file-access-retries", type=int, default=int(os.environ.get("FILE_ACCESS_RETRIES", "3")))
    download_parser.add_argument("--proxy", default=os.environ.get("YT_DLP_PROXY", ""))
    download_parser.add_argument("--js-runtimes", default=os.environ.get("YT_DLP_JS_RUNTIMES", ""))
    download_parser.add_argument("--remote-components", default=os.environ.get("YT_DLP_REMOTE_COMPONENTS", ""))
    download_parser.add_argument("--youtube-cookie-file", type=Path, default=Path(os.environ["YOUTUBE_COOKIE_FILE"]) if os.environ.get("YOUTUBE_COOKIE_FILE") else None)
    download_parser.add_argument("--youtube-cookie-browser", default=os.environ.get("YOUTUBE_COOKIE_BROWSER", "chrome"))
    download_parser.set_defaults(handler=download)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if getattr(args, "candidate_count", 1) < 1:
        print("error: candidate count must be positive", file=sys.stderr)
        return 2
    return int(args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
