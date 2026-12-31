#!/usr/bin/env python3
"""Find and download reviewed YouTube replacements for SoundCloud DRM tracks.

The normal synchronization records SoundCloud DRM failures in a small TSV
queue.  The ``discover`` command resolves those IDs through the source
playlist, searches YouTube, and writes a human-editable review file.  The
``download`` command only processes rows explicitly marked APPROVED.

yt-dlp remains the source of truth for playlist metadata, YouTube search
results, URL validation, and media downloads. ``mutagen`` is used to finalize
replacement title/artist tags from the reviewed SoundCloud metadata.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from html import unescape
from urllib.error import URLError
from urllib.request import HTTPSHandler, OpenerDirector, ProxyHandler, Request, build_opener
from urllib.parse import parse_qs, urlparse

try:
    from mutagen.mp4 import MP4
except ImportError as exc:  # pragma: no cover - exercised by a clear CLI error
    MP4 = None  # type: ignore[assignment,misc]
    MUTAGEN_IMPORT_ERROR = exc
else:
    MUTAGEN_IMPORT_ERROR = None

REVIEW_FIELDS = [
    "approval",
    "playlist",
    "soundcloud_id",
    "soundcloud_title",
    "soundcloud_artist",
    "soundcloud_url",
    "soundcloud_duration_seconds",
    "youtube_url",
    "youtube_title",
    "youtube_uploader",
    "youtube_duration_seconds",
    "duration_delta_seconds",
    "duration_ratio",
    "duration_check",
    "title_match_score",
    "artist_match_score",
    "match_score",
    "search_query",
    "alternative_youtube_urls",
    "notes",
]

APPROVED_VALUES = {"approved", "approve", "yes", "y", "download"}


def metadata_http_opener(proxy_url: str = "") -> OpenerDirector:
    """Build a verified HTTPS opener using the packaged CA bundle when present."""
    ca_bundle = os.environ.get("SSL_CERT_FILE", "").strip()
    if not ca_bundle:
        try:
            import certifi
        except ImportError:
            tls_context = ssl.create_default_context()
        else:
            ca_bundle = certifi.where()
            tls_context = ssl.create_default_context(cafile=ca_bundle)
    else:
        tls_context = ssl.create_default_context(cafile=ca_bundle)

    handlers = []
    if proxy_url:
        handlers.append(ProxyHandler({"http": proxy_url, "https": proxy_url}))
    handlers.append(HTTPSHandler(context=tls_context))
    return build_opener(*handlers)


def automatic_approval(duration_check: str, replacement_url: str) -> str:
    """Approve only a concrete replacement whose discovery duration check passed."""
    if os.environ.get("REQUIRE_EXPLICIT_APPROVAL", "").strip().casefold() in {"1", "true", "yes"}:
        return "PENDING"
    if replacement_url.strip() and duration_check.strip().upper() == "PASS":
        return "APPROVED"
    return "PENDING"


YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "music.youtube.com",
    "m.youtube.com",
    "youtu.be",
}
SOUNDCLOUD_HOSTS = {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"}
MATCH_STOPWORDS = {
    "audio",
    "full",
    "hd",
    "lyrics",
    "official",
    "records",
    "video",
    "visualizer",
}


@dataclass
class ToolResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


@dataclass
class SourceTrack:
    playlist: str
    soundcloud_id: str
    playlist_url: str
    title: str = ""
    artist: str = ""
    url: str = ""
    duration: Optional[float] = None
    notes: List[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.notes is None:
            self.notes = []


@dataclass
class Candidate:
    url: str
    title: str
    uploader: str
    duration: Optional[float]
    title_score: float
    artist_score: float
    match_score: float
    duration_check: str
    duration_delta: Optional[float]
    duration_ratio: Optional[float]


def env_value(name: str, default: str) -> str:
    value = os.environ.get(name, "")
    return value if value != "" else default


def env_int(name: str, default: int) -> int:
    value = os.environ.get(name, "")
    if value == "":
        return default
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc
    if parsed < 1:
        raise ValueError(f"{name} must be positive")
    return parsed


def env_float(name: str, default: float) -> float:
    value = os.environ.get(name, "")
    if value == "":
        return default
    try:
        parsed = float(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if parsed < 0:
        raise ValueError(f"{name} must be non-negative")
    return parsed


def repository_root() -> Path:
    return Path(__file__).resolve().parents[1]


def default_target_directory() -> Path:
    return Path(env_value("TARGET_DIRECTORY", str(repository_root()))).expanduser().resolve()


def default_log_directory(target_directory: Path) -> Path:
    return Path(env_value("LOG_DIRECTORY", str(target_directory / "logs"))).expanduser().resolve()


def resolve_yt_dlp() -> str:
    configured = env_value("YT_DLP_BIN", "yt-dlp")
    if os.path.sep in configured:
        if not os.path.isfile(configured) or not os.access(configured, os.X_OK):
            raise RuntimeError(f"yt-dlp executable not found or not executable: {configured}")
        return configured
    resolved = shutil_which(configured)
    if resolved is None:
        raise RuntimeError(f"yt-dlp not found: {configured}")
    return resolved


def shutil_which(command: str) -> Optional[str]:
    """Small stdlib-only equivalent of shutil.which for predictable tests."""

    path_value = os.environ.get("PATH", os.defpath)
    for directory in path_value.split(os.pathsep):
        candidate = Path(directory or ".") / command
        if candidate.is_file() and os.access(str(candidate), os.X_OK):
            return str(candidate)
    return None


def js_runtimes() -> str:
    """Enable a usable JavaScript runtime for YouTube challenge solving."""

    configured = os.environ.get("YT_DLP_JS_RUNTIMES", "").strip()
    if configured:
        return configured
    return "node" if shutil_which("node") else ""


def remote_components() -> str:
    """Allow yt-dlp to fetch EJS when its installed package lacks the solver."""

    if os.environ.get("APP_NO_REMOTE_COMPONENTS") == "1":
        return ""
    configured = os.environ.get("YT_DLP_REMOTE_COMPONENTS", "").strip()
    return configured or "ejs:github"


def timestamp_token() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + f"-{os.getpid()}"


def write_log(log_path: Path, message: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(f"{timestamp}: {message}\n")
    print(message)


def parse_json_records(stdout: str) -> List[Dict[str, object]]:
    """Parse yt-dlp JSON lines and flatten an occasional single playlist JSON."""

    records: List[Dict[str, object]] = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(value, dict):
            continue
        entries = value.get("entries")
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict):
                    records.append(entry)
        else:
            records.append(value)
    return records


def run_tool(
    command: Sequence[str],
    timeout_seconds: int,
    log_path: Path,
    label: str,
) -> ToolResult:
    try:
        timeout = timeout_seconds if timeout_seconds > 0 else None
        completed = subprocess.run(
            list(command),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except subprocess.TimeoutExpired as exc:
        stderr = str(exc.stderr or "")
        write_log(log_path, f"{label} timed out after {timeout_seconds}s: {stderr[-1000:]}")
        return ToolResult(124, str(exc.stdout or ""), stderr, timed_out=True)
    if completed.returncode != 0:
        detail = completed.stderr.strip().replace("\n", " | ")
        if detail:
            write_log(log_path, f"{label} failed (status {completed.returncode}): {detail[-2000:]}")
        else:
            write_log(log_path, f"{label} failed (status {completed.returncode})")
    return ToolResult(completed.returncode, completed.stdout, completed.stderr)


def common_metadata_args(yt_dlp: str) -> List[str]:
    args = [
        yt_dlp,
        "--ignore-errors",
        "--no-abort-on-error",
        "--no-warnings",
        "--skip-download",
    ]
    if os.environ.get("APP_NO_YTDLP_CONFIG") == "1":
        args.append("--ignore-config")
    if os.environ.get("DOWNLOAD_SOCKET_TIMEOUT"):
        args += ["--socket-timeout", os.environ["DOWNLOAD_SOCKET_TIMEOUT"]]
    proxy = os.environ.get("YT_DLP_PROXY", "")
    if proxy:
        args += ["--proxy", proxy]
    runtime_setting = js_runtimes()
    if runtime_setting:
        args += ["--js-runtimes", runtime_setting]
    component_setting = remote_components()
    if component_setting:
        args += ["--remote-components", component_setting]
    return args


def valid_netscape_cookie_file(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return False
    if any(line.startswith("# Netscape HTTP Cookie File") for line in lines):
        return True
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        if len(line.split("\t")) >= 7:
            return True
        return False
    return False


def service_cookie_options(prefix: str) -> List[str]:
    cookie_file = os.environ.get(f"{prefix}_COOKIE_FILE", "")
    if cookie_file and valid_netscape_cookie_file(Path(cookie_file)):
        return ["--cookies", cookie_file]
    browser = os.environ.get(f"{prefix}_COOKIE_BROWSER", "")
    return ["--cookies-from-browser", browser] if browser else []


def youtube_search_args(yt_dlp: str, query: str, result_count: int) -> List[str]:
    args = common_metadata_args(yt_dlp)
    args += service_cookie_options("YOUTUBE")
    args += ["--flat-playlist", "--dump-json", f"ytsearch{result_count}:{query}"]
    return args


def source_playlist_args(yt_dlp: str, playlist_url: str) -> List[str]:
    args = common_metadata_args(yt_dlp)
    args += service_cookie_options("SOUNDCLOUD")
    args += ["--flat-playlist", "--dump-json", playlist_url]
    authorization = os.environ.get("SOUNDCLOUD_AUTHORIZATION", "")
    if authorization:
        args += ["--add-header", f"Authorization: {authorization}"]
    return args


def source_detail_args(yt_dlp: str, track_url: str) -> List[str]:
    args = common_metadata_args(yt_dlp)
    args += service_cookie_options("SOUNDCLOUD")
    args += ["--ignore-no-formats-error", "--no-playlist", "--dump-json", track_url]
    authorization = os.environ.get("SOUNDCLOUD_AUTHORIZATION", "")
    if authorization:
        args += ["--add-header", f"Authorization: {authorization}"]
    return args


def parse_iso_duration(value: str) -> Optional[float]:
    match = re.fullmatch(
        r"P(?:\d+D)?T(?:(?P<hours>\d+(?:\.\d+)?)H)?(?:(?P<minutes>\d+(?:\.\d+)?)M)?(?:(?P<seconds>\d+(?:\.\d+)?)S)?",
        value.strip().upper(),
    )
    if not match:
        return None
    hours = float(match.group("hours") or 0)
    minutes = float(match.group("minutes") or 0)
    seconds = float(match.group("seconds") or 0)
    duration = (hours * 3600) + (minutes * 60) + seconds
    return duration if duration > 0 else None


def html_attributes(tag: str) -> Dict[str, str]:
    return {
        key.casefold(): unescape(value)
        for key, value in re.findall(r"([:\w-]+)\s*=\s*[\"']([^\"']*)[\"']", tag)
    }


def public_soundcloud_metadata(
    track_url: str,
    timeout_seconds: int,
    log_path: Path,
) -> Tuple[str, str, Optional[float]]:
    """Read public HTML metadata when yt-dlp stops at SoundCloud DRM formats."""

    request = Request(
        track_url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; DRM replacement metadata lookup)"},
    )
    try:
        proxy = os.environ.get("YT_DLP_PROXY", "")
        response_context = metadata_http_opener(proxy).open(request, timeout=timeout_seconds)
        with response_context as response:
            html = response.read().decode("utf-8", errors="replace")
    except (OSError, URLError, ValueError) as exc:
        write_log(log_path, f"Public SoundCloud metadata fallback failed for {track_url}: {exc}")
        return "", "", None

    title = ""
    artist = ""
    duration: Optional[float] = None
    for tag in re.findall(r"<meta\b[^>]*>", html, flags=re.IGNORECASE):
        attributes = html_attributes(tag)
        marker = attributes.get("property", attributes.get("itemprop", "")).casefold()
        if marker == "og:title" and not title:
            title = attributes.get("content", "").strip()
        elif marker == "duration" and duration is None:
            duration = parse_iso_duration(attributes.get("content", ""))
        elif marker in {"name", "author"} and not artist:
            artist = attributes.get("content", "").strip()

    if not title:
        title_match = re.search(r'<[^>]+itemprop=["\']name["\'][^>]*>(.*?)</', html, flags=re.IGNORECASE | re.DOTALL)
        if title_match:
            title = unescape(re.sub(r"<[^>]+>", "", title_match.group(1))).strip()
    if duration is None:
        duration_match = re.search(r'itemprop=["\']duration["\'][^>]+content=["\']([^"\']+)', html, flags=re.IGNORECASE)
        if duration_match:
            duration = parse_iso_duration(duration_match.group(1))

    embedded_title = re.search(r'"title"\s*:\s*("(?:\\.|[^"\\])*")', html)
    if not title and embedded_title:
        try:
            title = str(json.loads(embedded_title.group(1))).strip()
        except json.JSONDecodeError:
            pass
    embedded_artist = re.search(r'"(?:username|displayArtist)"\s*:\s*("(?:\\.|[^"\\])*")', html)
    if not artist and embedded_artist:
        try:
            artist = str(json.loads(embedded_artist.group(1))).strip()
        except json.JSONDecodeError:
            pass
    embedded_duration = re.search(r'"duration"\s*:\s*(\d+(?:\.\d+)?)', html)
    if duration is None and embedded_duration:
        duration = parse_duration(float(embedded_duration.group(1)) / 1000.0)
    return title, artist, duration


def first_text(record: Dict[str, object], *keys: str) -> str:
    for key in keys:
        value = record.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, (int, float)):
            return str(value)
    return ""


def parse_duration(value: object) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or parsed <= 0:
        return None
    return parsed


def parse_id(record: Dict[str, object]) -> str:
    return first_text(record, "id", "display_id", "track_id")


def is_http_url(value: str) -> bool:
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def hostname(value: str) -> str:
    try:
        return (urlparse(value).hostname or "").casefold()
    except ValueError:
        return ""


def is_soundcloud_url(value: str) -> bool:
    if not is_http_url(value):
        return False
    return hostname(value) in SOUNDCLOUD_HOSTS


def is_soundcloud_direct_url(value: str) -> bool:
    if not is_soundcloud_url(value):
        return False
    return "/sets/" not in urlparse(value).path.lower()


def youtube_url_from_record(record: Dict[str, object]) -> str:
    for key in ("webpage_url", "original_url", "url"):
        value = first_text(record, key)
        if is_http_url(value):
            host = hostname(value)
            if host in YOUTUBE_HOSTS:
                return value
    video_id = first_text(record, "id", "display_id")
    if video_id:
        return f"https://www.youtube.com/watch?v={video_id}"
    return ""


def youtube_video_id(value: str) -> str:
    parsed = urlparse(value)
    if hostname(value) == "youtu.be":
        candidate = parsed.path.strip("/").split("/", 1)[0]
    else:
        candidate = parse_qs(parsed.query).get("v", [""])[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
        raise ValueError(f"unable to resolve a YouTube video ID from {value}")
    return candidate


def replacement_stem(title: str, fallback: str) -> str:
    value = unicodedata.normalize("NFKC", title).strip()
    value = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]', "_", value)
    value = re.sub(r"\s+", " ", value).strip(" .")
    if os.name == "nt":
        from desktop_platform import RESERVED_NAMES
        if value.split(".")[0].rstrip(" ").upper() in RESERVED_NAMES:
            value = "_" + value
        value = value[:120]
    return value or fallback


def tag_text(value: object) -> str:
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    return str(value or "").strip()


def mp4_tag(path: Path, key: str) -> str:
    if MP4 is None:
        raise RuntimeError(f"mutagen is unavailable: {MUTAGEN_IMPORT_ERROR}")
    from audio_metadata import read_mp4_metadata
    tags, _ = read_mp4_metadata(path, "ffmpeg")
    return tag_text(tags.get(key, ""))


def set_replacement_tags(path: Path, title: str, artist: str) -> None:
    if MP4 is None:
        raise RuntimeError(f"mutagen is unavailable: {MUTAGEN_IMPORT_ERROR}")
    from audio_metadata import write_audio_metadata
    tags = {}
    tags["©nam"] = [title]
    if artist:
        tags["©ART"] = [artist]
    write_audio_metadata(path, tags)


def find_replacement_audio(target: Path, youtube_url: str) -> Optional[Path]:
    for path in sorted(target.iterdir(), key=lambda item: item.as_posix().casefold()):
        if path.suffix.casefold() not in {".m4a", ".flac"}:
            continue
        if path.name.startswith("._"):
            continue
        try:
            if mp4_tag(path, "©cmt") == youtube_url:
                return path
        except (OSError, RuntimeError):
            continue
    return None


def allocate_replacement_target(target: Path, title: str, source: Path) -> Path:
    desired = target / f"{replacement_stem(title, source.stem)}{source.suffix}"
    if desired == source:
        return desired
    candidate = desired
    suffix = 2
    while candidate.exists():
        candidate = desired.with_name(f"{desired.stem} ({suffix}){desired.suffix}")
        suffix += 1
    return candidate


def finalize_replacement_file(
    target: Path,
    youtube_url: str,
    video_id: str,
    source_title: str,
    source_artist: str,
) -> Path:
    temporary = target / f".drm-{video_id}.m4a"
    source = temporary if temporary.is_file() else find_replacement_audio(target, youtube_url)
    if source is None:
        raise RuntimeError(f"download completed but no audio file was found for {youtube_url}")

    title = source_title.strip() or video_id
    set_replacement_tags(source, title, source_artist.strip())
    destination = allocate_replacement_target(target, title, source)
    if destination != source:
        source.rename(destination)
    return destination


def find_source_entry(records: Iterable[Dict[str, object]], soundcloud_id: str) -> Optional[Dict[str, object]]:
    wanted = str(soundcloud_id).strip()
    for record in records:
        record_id = parse_id(record)
        if record_id == wanted:
            return record
        for key in ("webpage_url", "original_url", "url"):
            value = first_text(record, key)
            if value and wanted and wanted in value:
                return record
    return None


def normalize_for_match(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    value = re.sub(r"[^\w]+", " ", value, flags=re.UNICODE)
    tokens = [token for token in value.split() if token not in MATCH_STOPWORDS]
    return " ".join(tokens)


def token_similarity(left: str, right: str) -> float:
    left_norm = normalize_for_match(left)
    right_norm = normalize_for_match(right)
    if not left_norm or not right_norm:
        return 0.0
    sequence_score = SequenceMatcher(None, left_norm, right_norm).ratio()
    left_tokens = set(left_norm.split())
    right_tokens = set(right_norm.split())
    overlap = len(left_tokens & right_tokens) / max(len(left_tokens | right_tokens), 1)
    return (0.65 * sequence_score) + (0.35 * overlap)


def duration_metrics(
    source_duration: Optional[float],
    youtube_duration: Optional[float],
    tolerance_seconds: float,
    tolerance_ratio: float,
) -> Tuple[str, Optional[float], Optional[float], float]:
    if source_duration is None or youtube_duration is None:
        return "UNKNOWN", None, None, 0.5
    delta = abs(youtube_duration - source_duration)
    ratio = youtube_duration / source_duration if source_duration else None
    allowed_delta = max(tolerance_seconds, source_duration * tolerance_ratio)
    check = "PASS" if delta <= allowed_delta else "WARN"
    similarity = max(0.0, 1.0 - (delta / max(source_duration, 1.0)))
    return check, delta, ratio, similarity


def format_number(value: Optional[float], decimals: int = 1) -> str:
    if value is None:
        return ""
    if abs(value - round(value)) < 0.05:
        return str(int(round(value)))
    return f"{value:.{decimals}f}"


def source_title_and_artist(record: Dict[str, object]) -> Tuple[str, str]:
    title = first_text(record, "title", "track")
    artist = first_text(record, "artist", "uploader", "creator", "channel")
    artist_value = record.get("artist")
    if isinstance(artist_value, dict):
        artist = first_text(artist_value, "name", "username")
    return title, artist


def resolve_source_track(
    playlist: str,
    soundcloud_id: str,
    playlist_url: str,
    yt_dlp: str,
    timeout_seconds: int,
    log_path: Path,
    playlist_records: Optional[Sequence[Dict[str, object]]] = None,
    fallback_title: str = "",
    fallback_artist: str = "",
    fallback_duration: Optional[float] = None,
) -> SourceTrack:
    track = SourceTrack(
        playlist,
        soundcloud_id,
        playlist_url,
        title=fallback_title.strip(),
        artist=fallback_artist.strip(),
        url=playlist_url if is_soundcloud_direct_url(playlist_url) else "",
        duration=fallback_duration,
    )
    if not is_http_url(playlist_url):
        track.notes.append("invalid SoundCloud source URL")
        return track

    if playlist_records is None:
        result = run_tool(
            source_playlist_args(yt_dlp, playlist_url),
            timeout_seconds,
            log_path,
            f"SoundCloud metadata for {playlist} ({soundcloud_id})",
        )
        records = parse_json_records(result.stdout)
    else:
        records = list(playlist_records)
    entry = find_source_entry(records, soundcloud_id)
    if entry is None and not track.title and soundcloud_id.isdigit():
        # A flat playlist can omit a blocked song. yt-dlp supports SoundCloud's
        # numeric API URL, and metadata-only extraction can retain its title
        # even when no downloadable format is offered. No media is requested.
        detail_result = run_tool(source_detail_args(yt_dlp, f"https://api-v2.soundcloud.com/tracks/{soundcloud_id}"),
                                 timeout_seconds, log_path, f"SoundCloud identity lookup for {soundcloud_id}")
        entry = find_source_entry(parse_json_records(detail_result.stdout), soundcloud_id)
    if entry is None:
        if track.title or track.artist or track.duration is not None:
            track.notes.append(
                "SoundCloud metadata unavailable because the track is DRM protected; "
                "using metadata supplied by the DRM queue"
            )
            return track
        track.notes.append("SoundCloud track was not resolved from the playlist metadata")
        return track

    resolved_title, resolved_artist = source_title_and_artist(entry)
    track.title = resolved_title or track.title
    track.artist = resolved_artist or track.artist
    track.duration = parse_duration(entry.get("duration")) or track.duration
    candidate_url = first_text(entry, "webpage_url", "original_url", "url")
    if is_soundcloud_direct_url(candidate_url):
        track.url = candidate_url
    elif is_soundcloud_direct_url(first_text(entry, "webpage_url")):
        track.url = first_text(entry, "webpage_url")
    else:
        track.url = playlist_url
        track.notes.append("direct SoundCloud track URL was not exposed; playlist URL retained")

    if track.url and is_soundcloud_direct_url(track.url) and (track.duration is None or not track.title):
        detail_result = run_tool(
            source_detail_args(yt_dlp, track.url),
            timeout_seconds,
            log_path,
            f"SoundCloud track metadata for {soundcloud_id}",
        )
        detail_records = parse_json_records(detail_result.stdout)
        if detail_records:
            detail = detail_records[0]
            detail_title, detail_artist = source_title_and_artist(detail)
            track.title = track.title or detail_title
            track.artist = track.artist or detail_artist
            track.duration = parse_duration(detail.get("duration"))

    if track.url and is_soundcloud_direct_url(track.url) and (track.duration is None or not track.title):
        page_title, page_artist, page_duration = public_soundcloud_metadata(
            track.url,
            timeout_seconds,
            log_path,
        )
        track.title = track.title or page_title
        track.artist = track.artist or page_artist
        track.duration = track.duration or page_duration

    if not track.title:
        track.notes.append("SoundCloud title unavailable")
    if track.duration is None:
        track.notes.append("SoundCloud duration unavailable")
    return track


def search_candidates(
    track: SourceTrack,
    yt_dlp: str,
    result_count: int,
    timeout_seconds: int,
    tolerance_seconds: float,
    tolerance_ratio: float,
    log_path: Path,
) -> Tuple[str, List[Candidate], List[str]]:
    if not track.title:
        return "", [], ["Track title unavailable; identify this song before choosing a replacement"]
    query_parts = [part for part in (track.artist, track.title) if part]
    query = " - ".join(query_parts) if query_parts else f"SoundCloud track {track.soundcloud_id}"
    result = run_tool(
        youtube_search_args(yt_dlp, query, result_count),
        timeout_seconds,
        log_path,
        f"YouTube search for {track.soundcloud_id}: {query}",
    )
    records = parse_json_records(result.stdout)
    candidates: List[Candidate] = []
    seen_urls: Set[str] = set()
    for record in records:
        url = youtube_url_from_record(record)
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        title = first_text(record, "title", "track")
        uploader = first_text(record, "uploader", "channel", "creator")
        duration = parse_duration(record.get("duration"))
        title_score = token_similarity(" ".join(query_parts), title)
        artist_score = token_similarity(track.artist, uploader) if track.artist and uploader else 0.5
        check, delta, ratio, duration_score = duration_metrics(
            track.duration, duration, tolerance_seconds, tolerance_ratio
        )
        match_score = (0.55 * title_score) + (0.35 * duration_score) + (0.10 * artist_score)
        candidates.append(
            Candidate(url, title, uploader, duration, title_score, artist_score, match_score, check, delta, ratio)
        )
    candidates.sort(key=lambda item: (-item.match_score, item.url))
    notes: List[str] = []
    if result.returncode != 0 or not records:
        notes.append("YouTube search returned no usable metadata")
    return query, candidates, notes


def read_drm_queue(path: Path) -> List[Tuple[str, str, str, str, str, Optional[float]]]:
    rows: List[Tuple[str, str, str, str, str, Optional[float]]] = []
    if not path.is_file():
        return rows
    with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
        reader = csv.reader(handle, delimiter="\t")
        for row in reader:
            if not row or all(not cell.strip() for cell in row):
                continue
            if row[0].strip().casefold() in {"playlist", "playlist_name"}:
                continue
            if len(row) < 3:
                continue
            playlist, soundcloud_id, source_url = (cell.strip() for cell in row[:3])
            if playlist and soundcloud_id and source_url:
                source_title = row[3].strip() if len(row) > 3 else ""
                source_artist = row[4].strip() if len(row) > 4 else ""
                source_duration = parse_duration(row[5]) if len(row) > 5 else None
                rows.append(
                    (
                        playlist,
                        soundcloud_id,
                        source_url,
                        source_title,
                        source_artist,
                        source_duration,
                    )
                )
    unique: List[Tuple[str, str, str, str, str, Optional[float]]] = []
    seen: Set[Tuple[str, str]] = set()
    for row in rows:
        key = (row[0], row[1])
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return unique


def write_instructions(path: Path, review_path: Path, downloader: Path, tolerance_seconds: float, tolerance_ratio: float) -> None:
    text = f"""DRM replacement review instructions

This file was generated after a SoundCloud DRM failure. Rows with a proposed URL
and duration_check=PASS are automatically marked APPROVED. Rows with UNKNOWN or
any non-PASS check remain PENDING for manual review. The sync does not download
replacement rows automatically.

1. For rows that remain PENDING, confirm that soundcloud_url is the intended
   original track.
2. For those pending rows, check youtube_url, title, uploader, and duration.
   Replace youtube_url if the proposed result is wrong. You may leave the other
   YouTube metadata columns as discovery-time notes.
3. Review the rows that remain PENDING, especially UNKNOWN or non-PASS duration
   checks. Correct youtube_url or leave the row PENDING if the replacement is
   not the same recording. You may mark a corrected row APPROVED after review.
   Use REJECTED for rows that should not be downloaded.
4. Run:

   bash {downloader} --file {review_path}

The discovery duration check is PASS when the absolute difference is no greater
than max({format_number(tolerance_seconds)} seconds, {tolerance_ratio:.3f} * SoundCloud duration).
PASS is the automatic approval criterion, not proof that the recordings are
identical. The approved downloader re-fetches the edited YouTube URL metadata
before it downloads and records any final duration mismatch in its run log.
"""
    path.write_text(text, encoding="utf-8")


def discover(args: argparse.Namespace) -> int:
    target_directory = default_target_directory()
    log_directory = default_log_directory(target_directory)
    run_dir = resolve_run_directory(args.run_dir, log_directory)
    queue_path = run_dir / "drm_protected.tsv"
    output_path = (args.output or run_dir / "drm_replacements.tsv").expanduser().resolve()
    log_path = run_dir / "drm_discovery.log"
    input_rows = read_drm_queue(queue_path)
    if not input_rows:
        write_log(log_path, f"No DRM-protected SoundCloud tracks found in {queue_path}")
        return 0
    if output_path.exists() and not args.force:
        write_log(log_path, f"Review file already exists; refusing to overwrite: {output_path}")
        return 1

    try:
        yt_dlp = args.yt_dlp or resolve_yt_dlp()
        result_count = args.search_results or env_int("DRM_SEARCH_RESULTS", 5)
        timeout_seconds = args.timeout_seconds or env_int("DRM_METADATA_TIMEOUT_SECONDS", 120)
        tolerance_seconds = (
            args.duration_tolerance_seconds
            if args.duration_tolerance_seconds is not None
            else env_float("DRM_DURATION_TOLERANCE_SECONDS", 15.0)
        )
        tolerance_ratio = (
            args.duration_tolerance_ratio
            if args.duration_tolerance_ratio is not None
            else env_float("DRM_DURATION_TOLERANCE_RATIO", 0.05)
        )
    except (RuntimeError, ValueError) as exc:
        write_log(log_path, str(exc))
        return 1

    write_log(log_path, f"Preparing {len(input_rows)} DRM replacement proposals")
    review_rows: List[Dict[str, str]] = []
    playlist_cache: Dict[str, List[Dict[str, object]]] = {}
    had_problem = False
    for (
        playlist,
        soundcloud_id,
        playlist_url,
        fallback_title,
        fallback_artist,
        fallback_duration,
    ) in input_rows:
        if playlist_url not in playlist_cache:
            if not fallback_title:
                playlist_result = run_tool(
                    source_playlist_args(yt_dlp, playlist_url),
                    timeout_seconds,
                    log_path,
                    f"SoundCloud playlist metadata for {playlist_url}",
                )
                playlist_cache[playlist_url] = parse_json_records(playlist_result.stdout)
        source = resolve_source_track(
            playlist,
            soundcloud_id,
            playlist_url,
            yt_dlp,
            timeout_seconds,
            log_path,
            playlist_records=playlist_cache.get(playlist_url, []),
            fallback_title=fallback_title,
            fallback_artist=fallback_artist,
            fallback_duration=fallback_duration,
        )
        query, candidates, search_notes = search_candidates(
            source,
            yt_dlp,
            result_count,
            timeout_seconds,
            tolerance_seconds,
            tolerance_ratio,
            log_path,
        )
        notes = list(source.notes) + search_notes
        if not candidates:
            had_problem = True
            notes.append("manual YouTube URL required before approval")
            best = None
        else:
            best = candidates[0]
        if best is None:
            duration_check = "UNKNOWN"
            duration_delta = ""
            duration_ratio = ""
            title_score = ""
            artist_score = ""
            match_score = ""
            youtube_url = ""
            youtube_title = ""
            youtube_uploader = ""
            youtube_duration = ""
        else:
            duration_check = best.duration_check
            duration_delta = format_number(best.duration_delta)
            duration_ratio = format_number(best.duration_ratio, 3)
            title_score = f"{best.title_score:.3f}"
            artist_score = f"{best.artist_score:.3f}"
            match_score = f"{best.match_score:.3f}"
            youtube_url = best.url
            youtube_title = best.title
            youtube_uploader = best.uploader
            youtube_duration = format_number(best.duration)
            if best.duration_check == "WARN":
                notes.append("proposed YouTube duration differs beyond the configured tolerance")
        if not source.url or not is_soundcloud_direct_url(source.url):
            had_problem = True
        if not candidates:
            had_problem = True
        alternatives = "; ".join(candidate.url for candidate in candidates[1:])
        approval = automatic_approval(duration_check, youtube_url)
        review_rows.append(
            {
                "approval": approval,
                "playlist": playlist,
                "soundcloud_id": soundcloud_id,
                "soundcloud_title": source.title,
                "soundcloud_artist": source.artist,
                "soundcloud_url": source.url or playlist_url,
                "soundcloud_duration_seconds": format_number(source.duration),
                "youtube_url": youtube_url,
                "youtube_title": youtube_title,
                "youtube_uploader": youtube_uploader,
                "youtube_duration_seconds": youtube_duration,
                "duration_delta_seconds": duration_delta,
                "duration_ratio": duration_ratio,
                "duration_check": duration_check,
                "title_match_score": title_score,
                "artist_match_score": artist_score,
                "match_score": match_score,
                "search_query": query,
                "alternative_youtube_urls": alternatives,
                "notes": "; ".join(dict.fromkeys(note for note in notes if note)),
            }
        )
        write_log(
            log_path,
            f"Proposal {playlist} / {soundcloud_id}: "
            f"source={source.url or 'unresolved'} youtube={youtube_url or 'none'} "
            f"duration_check={duration_check}",
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=REVIEW_FIELDS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(review_rows)
    instruction_path = output_path.with_name("drm_replacements_instructions.txt")
    write_instructions(
        instruction_path,
        output_path,
        Path(__file__).resolve().with_name("download_drm_replacements.sh"),
        tolerance_seconds,
        tolerance_ratio,
    )
    write_log(log_path, f"Review file written: {output_path}")
    write_log(log_path, f"Instructions written: {instruction_path}")
    return 1 if had_problem else 0


def resolve_run_directory(value: Optional[Path], log_directory: Path) -> Path:
    if value is not None:
        return value.expanduser().resolve()
    latest_path = log_directory / "runs" / "latest_run.txt"
    if not latest_path.is_file():
        raise RuntimeError(f"latest run pointer not found: {latest_path}")
    run_value = latest_path.read_text(encoding="utf-8", errors="replace").strip()
    if not run_value:
        raise RuntimeError(f"latest run pointer is empty: {latest_path}")
    return Path(run_value).expanduser().resolve()


def safe_playlist_name(value: str) -> bool:
    return bool(value) and value not in {".", ".."} and "/" not in value and "\\" not in value and not any(
        ord(character) < 32 for character in value
    )


def is_youtube_url(value: str) -> bool:
    return is_http_url(value) and hostname(value) in YOUTUBE_HOSTS


def read_review_rows(path: Path) -> List[Dict[str, str]]:
    with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if not reader.fieldnames or "approval" not in reader.fieldnames:
            raise RuntimeError(f"review file is missing the approval column: {path}")
        return [{key: (value or "").strip() for key, value in row.items()} for row in reader]


def format_duration_warning(source_duration: Optional[float], youtube_duration: Optional[float], tolerance_seconds: float, tolerance_ratio: float) -> str:
    check, delta, ratio, _ = duration_metrics(
        source_duration, youtube_duration, tolerance_seconds, tolerance_ratio
    )
    if check == "UNKNOWN":
        return "UNKNOWN"
    return f"{check} delta={format_number(delta)}s ratio={format_number(ratio, 3)}"


def youtube_metadata_args(yt_dlp: str, url: str) -> List[str]:
    args = common_metadata_args(yt_dlp)
    args += service_cookie_options("YOUTUBE")
    args += ["--no-playlist", "--dump-json", url]
    return args


def download_args(
    yt_dlp: str,
    target: Path,
    archive: Path,
    url: str,
    video_id: str,
    cookie_snapshot: Optional[Path],
    cookie_browser: str,
) -> List[str]:
    output_template = str(target / f".drm-{video_id}.%(ext)s")
    args = [
        yt_dlp,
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
        "--replace-in-metadata",
        "title",
        r"\s+\[[0-9]{6,}\]$",
        "",
        "--embed-thumbnail",
        "--newline",
        "--retries",
        env_value("DOWNLOAD_RETRIES", "10"),
        "--fragment-retries",
        env_value("FRAGMENT_RETRIES", "10"),
        "--file-access-retries",
        env_value("FILE_ACCESS_RETRIES", "3"),
        "--concurrent-fragments",
        env_value("CONCURRENT_FRAGMENTS", "1"),
        "--retry-sleep",
        "http:exp=1:30",
        "--sleep-interval",
        env_value("DOWNLOAD_SLEEP_INTERVAL", "2"),
        "--geo-bypass",
        "--download-archive",
        str(archive),
        "--print",
        "before_dl:[track] %(title)s || %(webpage_url)s",
        "--output",
        output_template,
    ]
    if os.name == "nt":
        # Trimming an absolute template can cut through its parent directory.
        args.append("--windows-filenames")
    if os.environ.get("APP_NO_YTDLP_CONFIG") == "1":
        args.append("--ignore-config")
    proxy = os.environ.get("YT_DLP_PROXY", "")
    if proxy:
        args += ["--proxy", proxy]
    runtime_setting = js_runtimes()
    if runtime_setting:
        args += ["--js-runtimes", runtime_setting]
    component_setting = remote_components()
    if component_setting:
        args += ["--remote-components", component_setting]
    if cookie_snapshot is not None:
        args += ["--cookies", str(cookie_snapshot)]
    elif cookie_browser:
        args += ["--cookies-from-browser", cookie_browser]
    args.append(url)
    return args


class DirectoryLock:
    """A macOS-compatible directory lock matching sync_v4.sh's lock style."""

    def __init__(self, path: Path, timeout_seconds: int) -> None:
        self.path = path
        self.timeout_seconds = timeout_seconds
        self.acquired = False

    def __enter__(self) -> "DirectoryLock":
        start = time.monotonic()
        while True:
            try:
                self.path.mkdir(parents=False)
                (self.path / "pid").write_text(f"{os.getpid()}\n", encoding="utf-8")
                self.acquired = True
                return self
            except FileExistsError:
                owner = ""
                pid_file = self.path / "pid"
                if pid_file.is_file():
                    owner = pid_file.read_text(encoding="utf-8", errors="replace").strip()
                try:
                    owner_pid = int(owner)
                except ValueError:
                    owner_pid = 0
                if owner_pid and not process_alive(owner_pid):
                    try:
                        pid_file.unlink()
                    except FileNotFoundError:
                        pass
                    try:
                        self.path.rmdir()
                    except OSError:
                        pass
                    continue
                if time.monotonic() - start >= self.timeout_seconds:
                    raise RuntimeError(f"timed out waiting for sync lock: {self.path}")
                time.sleep(1)

    def __exit__(self, exc_type: object, exc_value: object, traceback: object) -> None:
        if not self.acquired:
            return
        try:
            (self.path / "pid").unlink()
        except FileNotFoundError:
            pass
        try:
            self.path.rmdir()
        except OSError:
            pass


def process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def stream_download(command: Sequence[str], log_path: Path) -> int:
    from download_artwork import DownloadArtwork
    from desktop_platform import merge_archives
    # A downloader can record success before audio finishing runs. Keep its
    # archive private until artwork and measured audio checks have succeeded.
    with tempfile.TemporaryDirectory(prefix="playlist-sync-reviewed-") as temporary:
        isolated = list(command)
        destination = None
        staged = Path(temporary) / "archive.txt"
        if "--download-archive" in isolated:
            position = isolated.index("--download-archive") + 1
            destination = Path(isolated[position])
            if destination.is_file():
                shutil.copyfile(destination, staged)
            isolated[position] = str(staged)
        try:
            if os.environ.get("APP_IMMEDIATE_STOP") == "1":
                from app_playlist_runner import download_track

                log_path.parent.mkdir(parents=True, exist_ok=True)
                with log_path.open("a", encoding="utf-8") as log_handle:
                    def output(line: str) -> None:
                        print(line, flush=True)
                        log_handle.write(line + "\n")
                    result, _ = download_track(isolated[0], isolated[1:], output=output)
            else:
                with DownloadArtwork(isolated[1:]) as artwork:
                    result = _stream_download([isolated[0], *artwork.arguments], log_path, artwork)
        except InterruptedError:
            return 130
        except (OSError, RuntimeError, ValueError) as error:
            write_log(log_path, "ERROR: " + str(error))
            return 1
        if result == 0 and destination is not None:
            merge_archives(destination, staged)
        return result


def _stream_download(command: Sequence[str], log_path: Path, artwork: Any) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log_handle:
        process = subprocess.Popen(
            list(command),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        assert process.stdout is not None
        for line in process.stdout:
            if artwork.consume(line.rstrip("\r\n")):
                continue
            print(line, end="")
            log_handle.write(line)
        returncode = process.wait()
        artwork.finish(returncode)
        return returncode


def normalize_downloads(target_directory: Path, report_directory: Path, log_path: Path,
                        source_ids: Sequence[str] = ()) -> bool:
    if env_value("NORMALIZE_TRACK_METADATA", "1") != "1":
        return True
    python_bin = env_value("PYTHON_BIN", "python3")
    normalizer = Path(__file__).resolve().with_name("normalize_track_metadata.py")
    command = [
        python_bin,
        "-B",
        str(normalizer),
        "--root",
        str(target_directory),
        "--apply",
        "--report-dir",
        str(report_directory),
        "--quiet",
    ]
    for source_id in source_ids:
        command.append("--source-id=" + str(source_id))
    scope_url = os.environ.get("APP_NORMALIZE_SOURCE_URL", "")
    if scope_url:
        import content_dedup
        keys = set(content_dedup.source_keys(urls=[scope_url]))
        paths = [path for path in content_dedup.iter_audio_files(target_directory)
                 if keys.intersection(content_dedup._tag_data(path)[2])]
        if not paths:
            return True
        for path in paths:
            command.extend(("--file", str(path)))
    normalization_timeout = int(os.environ.get("DRM_NORMALIZATION_TIMEOUT_SECONDS", "0") or "0")
    if normalization_timeout < 0:
        raise RuntimeError("DRM_NORMALIZATION_TIMEOUT_SECONDS must be non-negative")
    result = run_tool(command, normalization_timeout, log_path, "Track normalization")
    if result.stdout.strip():
        write_log(log_path, result.stdout.strip())
    return result.returncode == 0


def download_reviewed(args: argparse.Namespace) -> int:
    target_directory = (
        args.target_directory.expanduser().resolve()
        if args.target_directory is not None
        else default_target_directory()
    )
    log_directory = default_log_directory(target_directory)
    playlist_directory = Path(
        env_value("PLAYLIST_DIRECTORY", str(target_directory / "playlists"))
    ).expanduser().resolve()
    review_path = resolve_review_path(args.file, log_directory)
    if not review_path.is_file():
        print(f"review file not found: {review_path}", file=sys.stderr)
        return 1
    try:
        rows = read_review_rows(review_path)
        yt_dlp = args.yt_dlp or resolve_yt_dlp()
        timeout_seconds = args.timeout_seconds or env_int("DRM_METADATA_TIMEOUT_SECONDS", 120)
        tolerance_seconds = (
            args.duration_tolerance_seconds
            if args.duration_tolerance_seconds is not None
            else env_float("DRM_DURATION_TOLERANCE_SECONDS", 15.0)
        )
        tolerance_ratio = (
            args.duration_tolerance_ratio
            if args.duration_tolerance_ratio is not None
            else env_float("DRM_DURATION_TOLERANCE_RATIO", 0.05)
        )
        lock_timeout = env_int("SYNC_LOCK_TIMEOUT", 300)
    except (RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    approved_rows = [
        row for row in rows if row.get("approval", "").casefold() in APPROVED_VALUES
    ]
    if args.limit is not None:
        approved_rows = approved_rows[: args.limit]
    if not approved_rows:
        print(f"No APPROVED rows in {review_path}")
        return 0

    target_directory.mkdir(parents=True, exist_ok=True)
    playlist_directory.mkdir(parents=True, exist_ok=True)
    download_run_directory = review_path.parent / f"drm-download-{timestamp_token()}"
    download_run_directory.mkdir(parents=True, exist_ok=False)
    log_path = download_run_directory / "download.log"
    failure_path = download_run_directory / "failed.tsv"
    summary_path = download_run_directory / "summary.txt"
    archive_path = (
        Path(args.archive_file).expanduser().resolve()
        if args.archive_file
        else Path(
            env_value(
                "REPLACEMENT_ARCHIVE_FILE",
                str(target_directory / ".playlist-archives" / "drm-youtube-replacements.txt"),
            )
        ).expanduser().resolve()
    )
    archive_path.parent.mkdir(parents=True, exist_ok=True)

    successes = 0
    failures: List[Tuple[str, str, str]] = []
    write_log(log_path, f"Review file: {review_path}")
    write_log(log_path, f"Approved rows: {len(approved_rows)}")
    write_log(log_path, f"Replacement archive: {archive_path}")
    cookie_snapshot: Optional[Path] = None
    cookie_file = Path(
        env_value(
            "YOUTUBE_COOKIE_FILE",
                env_value("YOUTUBE_MUSIC_COOKIE_FILE", str(log_directory / "youtube_cookies.txt")),
        )
    ).expanduser()
    cookie_browser = os.environ.get("YOUTUBE_COOKIE_BROWSER", "chrome")
    if valid_netscape_cookie_file(cookie_file):
        cookie_snapshot = download_run_directory / ".youtube_cookies.txt"
        try:
            shutil.copyfile(cookie_file, cookie_snapshot)
            cookie_snapshot.chmod(0o600)
            write_log(log_path, "Using a private per-run copy of the Netscape cookie file")
        except OSError as exc:
            write_log(log_path, f"Unable to copy the cookie file; falling back to browser cookies: {exc}")
            try:
                cookie_snapshot.unlink()
            except FileNotFoundError:
                pass
            cookie_snapshot = None
    elif cookie_file.is_file():
        write_log(log_path, f"Ignoring invalid Netscape cookie file: {cookie_file}")
    elif cookie_browser:
        write_log(log_path, f"Cookie file not found; using cookies from browser: {cookie_browser}")
    else:
        write_log(log_path, "No YouTube cookie source configured")
    try:
        with DirectoryLock(target_directory / ".sync.lockdir", lock_timeout):
            for row in approved_rows:
                playlist = row.get("playlist", "")
                soundcloud_url = row.get("soundcloud_url", "")
                youtube_url = row.get("youtube_url", "")
                if not safe_playlist_name(playlist):
                    failures.append((playlist, youtube_url, "unsafe playlist name"))
                    write_log(log_path, f"Skipping unsafe playlist name: {playlist!r}")
                    continue
                if not is_youtube_url(youtube_url):
                    failures.append((playlist, youtube_url, "youtube_url is not a supported YouTube URL"))
                    write_log(log_path, f"Skipping invalid YouTube URL for {playlist}: {youtube_url}")
                    continue
                try:
                    video_id = youtube_video_id(youtube_url)
                except ValueError as exc:
                    failures.append((playlist, youtube_url, str(exc)))
                    write_log(log_path, f"Skipping invalid YouTube video URL for {playlist}: {exc}")
                    continue
                source_duration = parse_duration(row.get("soundcloud_duration_seconds"))
                metadata_result = run_tool(
                    youtube_metadata_args(yt_dlp, youtube_url),
                    timeout_seconds,
                    log_path,
                    f"YouTube metadata validation for {youtube_url}",
                )
                metadata_records = parse_json_records(metadata_result.stdout)
                if metadata_result.returncode != 0 or not metadata_records:
                    failures.append((playlist, youtube_url, "YouTube metadata validation failed"))
                    continue
                metadata = metadata_records[0]
                youtube_duration = parse_duration(metadata.get("duration"))
                duration_report = format_duration_warning(
                    source_duration,
                    youtube_duration,
                    tolerance_seconds,
                    tolerance_ratio,
                )
                write_log(
                    log_path,
                    f"Approved row {playlist}: source={soundcloud_url} youtube={youtube_url} | final duration check {duration_report}",
                )
                if args.strict_duration and duration_report not in {"UNKNOWN"} and not duration_report.startswith("PASS"):
                    failures.append((playlist, youtube_url, f"strict duration check failed: {duration_report}"))
                    continue
                if args.dry_run:
                    target = playlist_directory / playlist
                    write_log(log_path, f"DRY RUN would download {youtube_url} into {target}")
                    successes += 1
                    continue
                target = playlist_directory / playlist
                target.mkdir(parents=True, exist_ok=True)
                status = stream_download(
                    download_args(
                        yt_dlp,
                        target,
                        archive_path,
                        youtube_url,
                        video_id,
                        cookie_snapshot,
                        cookie_browser,
                    ),
                    log_path,
                )
                if status == 0:
                    try:
                        finalized_path = finalize_replacement_file(
                            target,
                            youtube_url,
                            video_id,
                            row.get("soundcloud_title", ""),
                            row.get("soundcloud_artist", ""),
                        )
                    except (OSError, RuntimeError) as exc:
                        failures.append((playlist, youtube_url, f"replacement finalization failed: {exc}"))
                        write_log(log_path, f"Replacement finalization failed: {playlist} | {youtube_url}: {exc}")
                    else:
                        successes += 1
                        write_log(
                            log_path,
                            f"Replacement download succeeded: {playlist} | {youtube_url} -> {finalized_path}",
                        )
                else:
                    failures.append((playlist, youtube_url, f"yt-dlp status {status}"))
                    write_log(log_path, f"Replacement download failed: {playlist} | {youtube_url} (status {status})")
            if not args.dry_run and successes > 0:
                if not normalize_downloads(target_directory, download_run_directory / "metadata-normalization", log_path):
                    failures.append(("", "", "track normalization failed"))
    except (RuntimeError, OSError) as exc:
        write_log(log_path, f"Replacement download aborted: {exc}")
        failures.append(("", "", str(exc)))
    finally:
        if cookie_snapshot is not None:
            try:
                cookie_snapshot.unlink()
            except FileNotFoundError:
                pass

    with failure_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(["playlist", "youtube_url", "reason"])
        writer.writerows(failures)
    with summary_path.open("w", encoding="utf-8") as handle:
        handle.write(f"review_file={review_path}\n")
        handle.write(f"approved_rows={len(approved_rows)}\n")
        handle.write(f"successful_downloads={successes}\n")
        handle.write(f"failures={len(failures)}\n")
        handle.write(f"dry_run={str(args.dry_run).lower()}\n")
        handle.write(f"strict_duration={str(args.strict_duration).lower()}\n")
    write_log(log_path, f"Replacement downloads completed. Successes={successes} Failures={len(failures)}")
    print(f"Replacement download log: {log_path}")
    print(f"Replacement download summary: {summary_path}")
    if failures:
        print(f"Replacement failures: {failure_path}")
        return 1
    return 0


def resolve_review_path(value: Optional[Path], log_directory: Path) -> Path:
    if value is not None:
        return value.expanduser().resolve()
    latest_path = log_directory / "runs" / "latest_run.txt"
    if not latest_path.is_file():
        raise RuntimeError(f"latest run pointer not found: {latest_path}")
    run_value = latest_path.read_text(encoding="utf-8", errors="replace").strip()
    if not run_value:
        raise RuntimeError(f"latest run pointer is empty: {latest_path}")
    return (Path(run_value).expanduser().resolve() / "drm_replacements.tsv")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Discover and download reviewed YouTube replacements for SoundCloud DRM tracks.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    discover_parser = subparsers.add_parser("discover", help="search YouTube and write a review TSV")
    discover_parser.add_argument("--run-dir", type=Path, help="sync_v4 run directory (default: latest run)")
    discover_parser.add_argument("--output", type=Path, help="review TSV path (default: run-dir/drm_replacements.tsv)")
    discover_parser.add_argument("--yt-dlp", help="yt-dlp executable (default: YT_DLP_BIN or PATH)")
    discover_parser.add_argument("--search-results", type=int, help="YouTube candidates per track")
    discover_parser.add_argument("--timeout-seconds", type=int, help="metadata/search timeout per request")
    discover_parser.add_argument("--duration-tolerance-seconds", type=float, help="absolute duration tolerance")
    discover_parser.add_argument("--duration-tolerance-ratio", type=float, help="relative duration tolerance")
    discover_parser.add_argument("--force", action="store_true", help="explicitly replace an existing review TSV")
    discover_parser.set_defaults(handler=discover)

    download_parser = subparsers.add_parser("download", help="download rows marked APPROVED")
    download_parser.add_argument("--file", type=Path, help="review TSV (default: latest run's file)")
    download_parser.add_argument("--archive-file", type=Path, help="replacement-only yt-dlp archive path")
    download_parser.add_argument("--target-directory", type=Path, help="library root for replacement downloads (default: TARGET_DIRECTORY)")
    download_parser.add_argument("--yt-dlp", help="yt-dlp executable (default: YT_DLP_BIN or PATH)")
    download_parser.add_argument("--timeout-seconds", type=int, help="metadata timeout per approved URL")
    download_parser.add_argument("--duration-tolerance-seconds", type=float, help="absolute duration tolerance")
    download_parser.add_argument("--duration-tolerance-ratio", type=float, help="relative duration tolerance")
    download_parser.add_argument("--strict-duration", action="store_true", help="block approved rows whose final duration check is WARN")
    download_parser.add_argument("--dry-run", action="store_true", help="validate approved URLs without downloading")
    download_parser.add_argument("--limit", type=int, help="process at most this many approved rows")
    download_parser.set_defaults(handler=download_reviewed)
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "limit", None) is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if getattr(args, "timeout_seconds", None) is not None and args.timeout_seconds < 1:
        parser.error("--timeout-seconds must be positive")
    if getattr(args, "search_results", None) is not None and args.search_results < 1:
        parser.error("--search-results must be positive")
    for tolerance_name in ("duration_tolerance_seconds", "duration_tolerance_ratio"):
        tolerance_value = getattr(args, tolerance_name, None)
        if tolerance_value is not None and tolerance_value < 0:
            parser.error(f"--{tolerance_name.replace('_', '-')} must be non-negative")
    try:
        return int(args.handler(args))
    except (RuntimeError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
