#!/usr/bin/env python3
"""Find and download reviewed replacements for unavailable YouTube tracks.

The normal synchronization records the direct YouTube URL (when yt-dlp
exposes the video ID), title, and error in ``youtube_unavailable.txt``.  The
``discover`` command searches YouTube first for likely alternate uploads,
then uses SoundCloud and Bandcamp as fallbacks when YouTube has no credible
duration-matched candidate.  It writes a human-editable TSV.  The
``download`` command only processes rows explicitly marked APPROVED.

This module intentionally follows the existing SoundCloud DRM replacement
workflow while keeping the two review files independent.  Only Python's
standard library is used; yt-dlp remains the source of truth for service
search metadata, URL validation, duration checks, and downloads.
"""

from __future__ import annotations

from soundcloud_quality import SOUNDCLOUD_QUALITY_TEMPLATE

import argparse
import csv
import html
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.error import URLError
from urllib.parse import parse_qs, quote_plus, unquote, urlparse
from urllib.request import Request

from drm_replacements import (
    service_cookie_options,
    APPROVED_VALUES,
    automatic_approval,
    YOUTUBE_HOSTS,
    default_log_directory,
    default_target_directory,
    duration_metrics,
    env_float,
    env_int,
    env_value,
    first_text,
    format_number,
    hostname,
    is_http_url,
    normalize_downloads,
    parse_duration,
    parse_json_records,
    repository_root,
    resolve_run_directory,
    resolve_yt_dlp,
    run_tool,
    safe_playlist_name,
    source_title_and_artist,
    stream_download,
    timestamp_token,
    token_similarity,
    write_log,
    common_metadata_args,
    DirectoryLock,
    js_runtimes,
    metadata_http_opener,
    remote_components,
    valid_netscape_cookie_file,
)


REVIEW_FIELDS = [
    "approval",
    "playlist",
    "youtube_url",
    "youtube_title",
    "youtube_artist",
    "youtube_duration_seconds",
    "youtube_error",
    "search_query",
    "youtube_candidate_url",
    "youtube_candidate_title",
    "youtube_candidate_artist",
    "youtube_candidate_duration_seconds",
    "youtube_candidate_duration_delta_seconds",
    "youtube_candidate_duration_ratio",
    "youtube_candidate_duration_check",
    "youtube_candidate_match_score",
    "replacement_service",
    "replacement_url",
    "replacement_title",
    "replacement_artist",
    "replacement_duration_seconds",
    "replacement_duration_delta_seconds",
    "replacement_duration_ratio",
    "replacement_duration_check",
    "replacement_match_score",
    "soundcloud_url",
    "soundcloud_title",
    "soundcloud_artist",
    "soundcloud_duration_seconds",
    "soundcloud_duration_delta_seconds",
    "soundcloud_duration_ratio",
    "soundcloud_duration_check",
    "soundcloud_match_score",
    "bandcamp_url",
    "bandcamp_title",
    "bandcamp_artist",
    "bandcamp_duration_seconds",
    "bandcamp_duration_delta_seconds",
    "bandcamp_duration_ratio",
    "bandcamp_duration_check",
    "bandcamp_match_score",
    "alternative_youtube_urls",
    "alternative_soundcloud_urls",
    "alternative_bandcamp_urls",
    "notes",
]

SOUNDCLOUD_HOSTS = {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"}


@dataclass
class UnavailableTrack:
    playlist: str
    youtube_url: str
    failed_title: str
    error: str
    source_url: str = ""
    title: str = ""
    artist: str = ""
    duration: Optional[float] = None
    notes: List[str] = field(default_factory=list)


@dataclass
class ReplacementCandidate:
    service: str
    url: str
    title: str
    artist: str
    duration: Optional[float]
    title_score: float
    artist_score: float
    match_score: float
    duration_check: str
    duration_delta: Optional[float]
    duration_ratio: Optional[float]


def strip_html(value: str) -> str:
    value = re.sub(r"<[^>]+>", " ", value, flags=re.DOTALL)
    return re.sub(r"\s+", " ", html.unescape(value)).strip()


def is_soundcloud_url(value: str) -> bool:
    return is_http_url(value) and hostname(value) in SOUNDCLOUD_HOSTS


def is_soundcloud_direct_url(value: str) -> bool:
    return is_soundcloud_url(value) and "/sets/" not in urlparse(value).path.casefold()


def is_bandcamp_url(value: str) -> bool:
    if not is_http_url(value):
        return False
    host = hostname(value)
    path = urlparse(value).path.casefold()
    return (host == "bandcamp.com" or host.endswith(".bandcamp.com")) and (
        "/track/" in path or "/album/" in path
    )


def is_youtube_direct_url(value: str) -> bool:
    return bool(youtube_url_from_value(value))


def youtube_url_from_error(error: str) -> str:
    match = re.search(r"\[youtube\]\s+([A-Za-z0-9_-]{11}):", error)
    if match:
        return f"https://www.youtube.com/watch?v={match.group(1)}"
    return ""


def youtube_url_from_value(value: str) -> str:
    if not is_http_url(value) or hostname(value) not in YOUTUBE_HOSTS or not youtube_video_id(value):
        return ""
    return value


def youtube_video_id(value: str) -> str:
    if not is_http_url(value) or hostname(value) not in YOUTUBE_HOSTS:
        return ""
    parsed = urlparse(value)
    if parsed.hostname == "youtu.be":
        return parsed.path.strip("/").split("/")[0]
    return parse_qs(parsed.query).get("v", [""])[0]


def record_video_id(record: Dict[str, object]) -> str:
    for key in ("id", "display_id", "video_id"):
        value = first_text(record, key)
        if value:
            return value
    for key in ("webpage_url", "original_url", "url"):
        value = first_text(record, key)
        video_id = youtube_video_id(value)
        if video_id:
            return video_id
    return ""


def read_unavailable_queue(path: Path) -> List[UnavailableTrack]:
    rows: List[UnavailableTrack] = []
    if not path.is_file():
        return rows
    with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
        reader = csv.reader(handle, delimiter="\t")
        for row in reader:
            if not row or all(not cell.strip() for cell in row):
                continue
            if row[0].strip().casefold() in {"playlist", "playlist_name"}:
                continue
            if len(row) >= 5:
                playlist, failed_title, youtube_url, source_url, error = (cell.strip() for cell in row[:5])
            elif len(row) >= 4:
                playlist, failed_title, source_url, error = (cell.strip() for cell in row[:4])
                youtube_url = youtube_url_from_value(source_url) or youtube_url_from_error(error)
            else:
                continue
            youtube_url = youtube_url_from_value(youtube_url) or youtube_url_from_error(error)
            title = failed_title if failed_title and not is_http_url(failed_title) else ""
            if title.casefold() == playlist.casefold():
                title = ""
            track = UnavailableTrack(
                playlist=playlist,
                youtube_url=youtube_url,
                failed_title=failed_title,
                error=error,
                source_url=source_url,
                title=title,
            )
            if not title:
                track.notes.append("failure log did not include a track title")
            rows.append(track)

    unique: List[UnavailableTrack] = []
    seen: Set[Tuple[str, str, str]] = set()
    for track in rows:
        key = (track.playlist, track.youtube_url, track.failed_title)
        if key in seen:
            continue
        seen.add(key)
        unique.append(track)
    return unique


def youtube_cookie_options(
    cookie_snapshot: Optional[Path] = None,
    cookie_browser: Optional[str] = None,
) -> List[str]:
    if cookie_snapshot is not None:
        return ["--cookies", str(cookie_snapshot)]
    cookie_file = os.environ.get("YOUTUBE_COOKIE_FILE", "")
    if cookie_file and valid_netscape_cookie_file(Path(cookie_file)):
        return ["--cookies", cookie_file]
    browser = os.environ.get("YOUTUBE_COOKIE_BROWSER", "chrome") if cookie_browser is None else cookie_browser
    return ["--cookies-from-browser", browser] if browser else []


def youtube_metadata_args(yt_dlp: str, url: str) -> List[str]:
    args = common_metadata_args(yt_dlp)
    args += metadata_retry_options()
    args += ["--no-playlist", "--dump-json"]
    args += youtube_cookie_options()
    args.append(url)
    return args


def youtube_playlist_metadata_args(yt_dlp: str, url: str) -> List[str]:
    args = common_metadata_args(yt_dlp)
    args += metadata_retry_options()
    args += ["--flat-playlist", "--dump-json"]
    args += youtube_cookie_options()
    args.append(url)
    return args


def youtube_search_args(yt_dlp: str, query: str, result_count: int) -> List[str]:
    args = common_metadata_args(yt_dlp)
    args += metadata_retry_options()
    args += ["--flat-playlist", "--dump-json"]
    args += youtube_cookie_options()
    args.append(f"ytsearch{result_count}:{query}")
    return args


def soundcloud_search_args(yt_dlp: str, query: str, result_count: int) -> List[str]:
    args = common_metadata_args(yt_dlp)
    args += service_cookie_options("SOUNDCLOUD")
    args += metadata_retry_options()
    args += ["--flat-playlist", "--dump-json", f"scsearch{result_count}:{query}"]
    authorization = env_value("SOUNDCLOUD_AUTHORIZATION", "")
    if authorization:
        args += ["--add-header", f"Authorization: {authorization}"]
    return args


def service_detail_args(
    yt_dlp: str,
    url: str,
    service: str,
    cookie_snapshot: Optional[Path] = None,
    cookie_browser: Optional[str] = None,
) -> List[str]:
    args = common_metadata_args(yt_dlp)
    args += metadata_retry_options()
    args += ["--no-playlist", "--dump-json"]
    if service == "youtube":
        args += youtube_cookie_options(cookie_snapshot, cookie_browser)
    if service == "soundcloud":
        args += service_cookie_options("SOUNDCLOUD")
        authorization = env_value("SOUNDCLOUD_AUTHORIZATION", "")
        if authorization:
            args += ["--add-header", f"Authorization: {authorization}"]
    args.append(url)
    return args


def metadata_retry_options() -> List[str]:
    """Return conservative yt-dlp request retry and pacing options.

    SoundCloud can return transient 403 responses when many metadata requests
    are made in a burst.  These options apply to discovery and validation;
    the outer validation loop below provides a second, bounded retry layer.
    """

    sleep_requests = env_float("YOUTUBE_REPLACEMENT_SLEEP_REQUESTS", 5.0)
    args = [
        "--retries",
        str(env_int("YOUTUBE_REPLACEMENT_METADATA_RETRIES", 5)),
        "--retry-sleep",
        env_value("YOUTUBE_REPLACEMENT_METADATA_RETRY_SLEEP", "http:exp=2:60"),
    ]
    if sleep_requests > 0:
        args += ["--sleep-requests", format_number(sleep_requests)]
    return args


def candidate_url(record: Dict[str, object], service: str) -> str:
    for key in ("webpage_url", "original_url", "url"):
        value = first_text(record, key)
        if service == "youtube" and is_youtube_direct_url(value):
            return value
        if service == "soundcloud" and is_soundcloud_direct_url(value):
            return value
        if service == "bandcamp" and is_bandcamp_url(value):
            return value
    if service == "youtube":
        video_id = record_video_id(record)
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
            return f"https://www.youtube.com/watch?v={video_id}"
    return ""


def candidate_from_record(
    record: Dict[str, object],
    service: str,
    source: UnavailableTrack,
    tolerance_seconds: float,
    tolerance_ratio: float,
    fallback_url: str = "",
    fallback_title: str = "",
    fallback_artist: str = "",
) -> Optional[ReplacementCandidate]:
    url = candidate_url(record, service) or fallback_url
    if not url:
        return None
    title, artist = source_title_and_artist(record)
    title = title or fallback_title
    artist = artist or fallback_artist
    duration = parse_duration(record.get("duration"))
    title_score = token_similarity(source.title, title) if source.title and title else 0.5
    artist_score = token_similarity(source.artist, artist) if source.artist and artist else 0.5
    duration_check, duration_delta, duration_ratio, duration_score = duration_metrics(
        source.duration, duration, tolerance_seconds, tolerance_ratio
    )
    match_score = (0.55 * title_score) + (0.35 * duration_score) + (0.10 * artist_score)
    return ReplacementCandidate(
        service,
        url,
        title,
        artist,
        duration,
        title_score,
        artist_score,
        match_score,
        duration_check,
        duration_delta,
        duration_ratio,
    )


def search_soundcloud(
    source: UnavailableTrack,
    yt_dlp: str,
    query: str,
    result_count: int,
    timeout_seconds: int,
    tolerance_seconds: float,
    tolerance_ratio: float,
    log_path: Path,
) -> Tuple[List[ReplacementCandidate], List[str]]:
    result = run_tool(
        soundcloud_search_args(yt_dlp, query, result_count),
        timeout_seconds,
        log_path,
        f"SoundCloud search for {source.youtube_url or source.failed_title}: {query}",
    )
    candidates: List[ReplacementCandidate] = []
    seen_urls: Set[str] = set()
    for record in parse_json_records(result.stdout):
        candidate = candidate_from_record(
            record,
            "soundcloud",
            source,
            tolerance_seconds,
            tolerance_ratio,
        )
        if candidate is None or candidate.url in seen_urls:
            continue
        seen_urls.add(candidate.url)
        candidates.append(candidate)
    candidates.sort(key=lambda item: (-item.match_score, item.url))
    notes: List[str] = []
    if result.returncode != 0 or not candidates:
        notes.append("SoundCloud search returned no usable metadata")
    return candidates, notes


def search_youtube(
    source: UnavailableTrack,
    yt_dlp: str,
    query: str,
    result_count: int,
    timeout_seconds: int,
    tolerance_seconds: float,
    tolerance_ratio: float,
    log_path: Path,
) -> Tuple[List[ReplacementCandidate], List[str]]:
    result = run_tool(
        youtube_search_args(yt_dlp, query, result_count),
        timeout_seconds,
        log_path,
        f"YouTube search for {source.youtube_url or source.failed_title}: {query}",
    )
    source_id = youtube_video_id(source.youtube_url)
    candidates: List[ReplacementCandidate] = []
    seen_urls: Set[str] = set()
    for record in parse_json_records(result.stdout):
        candidate = candidate_from_record(
            record,
            "youtube",
            source,
            tolerance_seconds,
            tolerance_ratio,
        )
        if candidate is None:
            continue
        candidate_id = youtube_video_id(candidate.url)
        if source_id and candidate_id == source_id:
            continue
        if candidate.url in seen_urls:
            continue
        seen_urls.add(candidate.url)
        candidates.append(candidate)
    candidates.sort(key=lambda item: (-item.match_score, item.url))
    notes: List[str] = []
    if result.returncode != 0 or not candidates:
        notes.append("YouTube search returned no usable metadata")
    return candidates, notes


def bandcamp_search_page(query: str, timeout_seconds: int, log_path: Path) -> str:
    url = f"https://bandcamp.com/search?q={quote_plus(query)}&item_type=t"
    request = Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (compatible; YouTube replacement metadata lookup)"},
    )
    try:
        proxy = env_value("YT_DLP_PROXY", "")
        response_context = metadata_http_opener(proxy).open(request, timeout=timeout_seconds)
        with response_context as response:
            return response.read().decode("utf-8", errors="replace")
    except (OSError, URLError, ValueError) as exc:
        write_log(log_path, f"Bandcamp search failed for {query}: {exc}")
        return ""


def parse_bandcamp_search_results(html_text: str, limit: int) -> List[Tuple[str, str, str]]:
    """Extract title/artist/link triples from Bandcamp's search HTML.

    Bandcamp has changed the surrounding result markup over time, so this
    intentionally anchors on direct track links and uses nearby ``by`` text
    only as an artist hint. yt-dlp detail lookup fills in missing metadata.
    """

    pattern = re.compile(
        r"<a\b[^>]*href=[\"'](https?://[^\"']+\.bandcamp\.com/(?:track|album)/[^\"']+)[\"'][^>]*>(.*?)</a>",
        flags=re.IGNORECASE | re.DOTALL,
    )
    results: List[Tuple[str, str, str]] = []
    seen: Set[str] = set()
    for match in pattern.finditer(html_text):
        url = unquote(html.unescape(match.group(1))).strip()
        if not is_bandcamp_url(url) or url in seen:
            continue
        title = strip_html(match.group(2))
        context_start = max(0, match.start() - 1800)
        context_end = min(len(html_text), match.end() + 1800)
        context = html_text[context_start:context_end]
        artist = ""
        artist_match = re.search(
            r"\bby\s*(?:<[^>]+>\s*)?(?:<a\b[^>]*>)?([^<\r\n]+)",
            context,
            flags=re.IGNORECASE,
        )
        if artist_match:
            artist = strip_html(artist_match.group(1))
        results.append((url, title, artist))
        seen.add(url)
        if len(results) >= limit:
            break
    return results


def search_bandcamp(
    source: UnavailableTrack,
    yt_dlp: str,
    query: str,
    result_count: int,
    timeout_seconds: int,
    tolerance_seconds: float,
    tolerance_ratio: float,
    log_path: Path,
) -> Tuple[List[ReplacementCandidate], List[str]]:
    page = bandcamp_search_page(query, timeout_seconds, log_path)
    if not page:
        return [], ["Bandcamp search returned no page"]
    raw_results = parse_bandcamp_search_results(page, result_count)
    candidates: List[ReplacementCandidate] = []
    seen_urls: Set[str] = set()
    for url, title, artist in raw_results:
        detail_result = run_tool(
            service_detail_args(yt_dlp, url, "bandcamp"),
            timeout_seconds,
            log_path,
            f"Bandcamp metadata for {url}",
        )
        detail_records = parse_json_records(detail_result.stdout)
        if detail_records:
            candidate = candidate_from_record(
                detail_records[0],
                "bandcamp",
                source,
                tolerance_seconds,
                tolerance_ratio,
                fallback_url=url,
                fallback_title=title,
                fallback_artist=artist,
            )
        else:
            candidate = candidate_from_record(
                {},
                "bandcamp",
                source,
                tolerance_seconds,
                tolerance_ratio,
                fallback_url=url,
                fallback_title=title,
                fallback_artist=artist,
            )
        if candidate is None or candidate.url in seen_urls:
            continue
        seen_urls.add(candidate.url)
        candidates.append(candidate)
    candidates.sort(key=lambda item: (-item.match_score, item.url))
    notes: List[str] = []
    if not candidates:
        notes.append("Bandcamp search returned no usable track links")
    return candidates, notes


def source_metadata(
    track: UnavailableTrack,
    yt_dlp: str,
    timeout_seconds: int,
    log_path: Path,
    playlist_records: Optional[Sequence[Dict[str, object]]] = None,
) -> None:
    wanted_id = youtube_video_id(track.youtube_url)
    if playlist_records and wanted_id:
        for record in playlist_records:
            if record_video_id(record) != wanted_id:
                continue
            title, artist = source_title_and_artist(record)
            track.title = title or track.title
            track.artist = artist or track.artist
            track.duration = parse_duration(record.get("duration")) or track.duration
            break

    if track.youtube_url and (not track.title or track.duration is None):
        result = run_tool(
            youtube_metadata_args(yt_dlp, track.youtube_url),
            timeout_seconds,
            log_path,
            f"YouTube metadata for unavailable {track.youtube_url}",
        )
        records = parse_json_records(result.stdout)
        if records:
            title, artist = source_title_and_artist(records[0])
            track.title = title or track.title
            track.artist = artist or track.artist
            track.duration = parse_duration(records[0].get("duration")) or track.duration
    else:
        if not track.youtube_url:
            track.notes.append("direct YouTube URL could not be recovered from the failure log")
    if track.title:
        track.notes = [
            note for note in track.notes if note != "failure log did not include a track title"
        ]
    if not track.title:
        track.notes.append("YouTube title unavailable; review the failed title from the sync log")
    if track.duration is None:
        track.notes.append("YouTube duration unavailable; replacement duration check may be UNKNOWN")


def candidate_summary(
    candidate: Optional[ReplacementCandidate],
) -> Dict[str, str]:
    if candidate is None:
        return {
            "url": "",
            "title": "",
            "artist": "",
            "duration_seconds": "",
            "duration_delta_seconds": "",
            "duration_ratio": "",
            "duration_check": "UNKNOWN",
            "match_score": "",
        }
    return {
        "url": candidate.url,
        "title": candidate.title,
        "artist": candidate.artist,
        "duration_seconds": format_number(candidate.duration),
        "duration_delta_seconds": format_number(candidate.duration_delta),
        "duration_ratio": format_number(candidate.duration_ratio, 3),
        "duration_check": candidate.duration_check,
        "match_score": f"{candidate.match_score:.3f}",
    }


def preferred_candidate(
    candidates: Sequence[ReplacementCandidate],
) -> Optional[ReplacementCandidate]:
    if not candidates:
        return None
    return sorted(
        candidates,
        key=lambda item: (
            0 if item.duration_check == "PASS" else 1,
            -item.match_score,
            item.service,
            item.url,
        ),
    )[0]


def write_instructions(
    path: Path,
    review_path: Path,
    downloader: Path,
    tolerance_seconds: float,
    tolerance_ratio: float,
) -> None:
    text = f"""YouTube replacement review instructions

This file was generated after YouTube tracks remained unavailable after the
fresh-cookie retry. Rows with a proposed replacement URL and
replacement_duration_check=PASS are automatically marked APPROVED. Rows with
UNKNOWN or any non-PASS check remain PENDING for manual review. The sync does
not download replacement rows automatically.

1. For rows that remain PENDING, confirm youtube_url and youtube_title identify
   the intended original track.
2. For those pending rows, review youtube_candidate_url and its title, uploader,
   and duration fields, then review the proposed replacement_url and
   replacement_service. YouTube is searched first; a YouTube candidate with a PASS
   duration check is preferred. SoundCloud and Bandcamp candidates are shown as fallbacks when
   YouTube has no credible duration-matched result.
3. The duration check is PASS when the absolute difference is no greater than
   max({format_number(tolerance_seconds)} seconds, {tolerance_ratio:.3f} * YouTube duration).
4. Correct replacement_service and replacement_url if the proposed link is
   wrong. Use youtube, soundcloud, or bandcamp and update the visible title or
   duration fields if helpful to the review record.
5. Review the rows that remain PENDING, especially UNKNOWN or non-PASS duration
   checks. Correct replacement_service or replacement_url when needed. You may
   mark a corrected row APPROVED after review; use REJECTED for rows that should
   not be downloaded.
6. Run:

   bash {downloader} --file {review_path}

PASS is the automatic approval criterion, not proof that the recordings are
identical. The approved downloader re-fetches the edited replacement URL metadata,
repeats the duration check, downloads into the original playlist folder, and records
the result in its run log.
"""
    path.write_text(text, encoding="utf-8")


def discover(args: argparse.Namespace) -> int:
    target_directory = default_target_directory()
    log_directory = default_log_directory(target_directory)
    run_dir = resolve_run_directory(args.run_dir, log_directory)
    queue_path = run_dir / "youtube_unavailable.txt"
    output_path = (args.output or run_dir / "youtube_replacements.tsv").expanduser().resolve()
    log_path = run_dir / "youtube_replacement_discovery.log"
    input_rows = read_unavailable_queue(queue_path)
    if not input_rows:
        write_log(log_path, f"No unavailable YouTube tracks found in {queue_path}")
        return 0
    if output_path.exists() and not args.force:
        write_log(log_path, f"Review file already exists; refusing to overwrite: {output_path}")
        return 1

    try:
        yt_dlp = args.yt_dlp or resolve_yt_dlp()
        result_count = args.search_results or env_int("YOUTUBE_REPLACEMENT_SEARCH_RESULTS", 5)
        timeout_seconds = args.timeout_seconds or env_int("YOUTUBE_REPLACEMENT_METADATA_TIMEOUT_SECONDS", 120)
        tolerance_seconds = (
            args.duration_tolerance_seconds
            if args.duration_tolerance_seconds is not None
            else env_float("YOUTUBE_REPLACEMENT_DURATION_TOLERANCE_SECONDS", 15.0)
        )
        tolerance_ratio = (
            args.duration_tolerance_ratio
            if args.duration_tolerance_ratio is not None
            else env_float("YOUTUBE_REPLACEMENT_DURATION_TOLERANCE_RATIO", 0.05)
        )
    except (RuntimeError, ValueError) as exc:
        write_log(log_path, str(exc))
        return 1

    write_log(log_path, f"Preparing {len(input_rows)} YouTube replacement proposals")
    review_rows: List[Dict[str, str]] = []
    had_problem = False
    playlist_metadata_cache: Dict[str, List[Dict[str, object]]] = {}
    for track in input_rows:
        playlist_records: Optional[Sequence[Dict[str, object]]] = None
        if (
            track.source_url
            and is_http_url(track.source_url)
            and track.source_url != track.youtube_url
            and track.source_url not in playlist_metadata_cache
        ):
            playlist_result = run_tool(
                youtube_playlist_metadata_args(yt_dlp, track.source_url),
                timeout_seconds,
                log_path,
                f"YouTube playlist metadata for {track.source_url}",
            )
            playlist_metadata_cache[track.source_url] = parse_json_records(playlist_result.stdout)
        if track.source_url in playlist_metadata_cache:
            playlist_records = playlist_metadata_cache[track.source_url]
        source_metadata(track, yt_dlp, timeout_seconds, log_path, playlist_records=playlist_records)
        query_parts = [part for part in (track.artist, track.title) if part]
        query = " - ".join(query_parts)
        notes = list(track.notes)
        youtube_candidates: List[ReplacementCandidate] = []
        soundcloud_candidates: List[ReplacementCandidate] = []
        bandcamp_candidates: List[ReplacementCandidate] = []
        if query:
            youtube_candidates, youtube_notes = search_youtube(
                track,
                yt_dlp,
                query,
                result_count,
                timeout_seconds,
                tolerance_seconds,
                tolerance_ratio,
                log_path,
            )
            notes.extend(youtube_notes)
            youtube_has_pass = any(item.duration_check == "PASS" for item in youtube_candidates)
            if not youtube_has_pass:
                if youtube_candidates:
                    notes.append("No YouTube candidate passed duration check; searched fallback services")
                soundcloud_candidates, soundcloud_notes = search_soundcloud(
                    track,
                    yt_dlp,
                    query,
                    result_count,
                    timeout_seconds,
                    tolerance_seconds,
                    tolerance_ratio,
                    log_path,
                )
                bandcamp_candidates, bandcamp_notes = search_bandcamp(
                    track,
                    yt_dlp,
                    query,
                    result_count,
                    timeout_seconds,
                    tolerance_seconds,
                    tolerance_ratio,
                    log_path,
                )
                notes.extend(soundcloud_notes)
                notes.extend(bandcamp_notes)
            else:
                notes.append("YouTube candidate passed duration check; fallback services were not searched")
        else:
            notes.append("no usable title or artist for replacement search")

        youtube_best = preferred_candidate(youtube_candidates)
        fallback_best = preferred_candidate(soundcloud_candidates + bandcamp_candidates)
        best = (
            youtube_best
            if youtube_best is not None and youtube_best.duration_check == "PASS"
            else fallback_best
            if fallback_best is not None and fallback_best.duration_check == "PASS"
            else youtube_best or fallback_best
        )
        if best is None:
            had_problem = True
            notes.append("manual replacement URL required before approval")
        if not track.youtube_url:
            had_problem = True

        soundcloud_summary = candidate_summary(preferred_candidate(soundcloud_candidates))
        bandcamp_summary = candidate_summary(preferred_candidate(bandcamp_candidates))
        youtube_summary = candidate_summary(youtube_best)
        replacement_summary = candidate_summary(best)
        approval = automatic_approval(
            replacement_summary["duration_check"], replacement_summary["url"]
        )
        review_rows.append(
            {
                "approval": approval,
                "playlist": track.playlist,
                "youtube_url": track.youtube_url,
                "youtube_title": track.title,
                "youtube_artist": track.artist,
                "youtube_duration_seconds": format_number(track.duration),
                "youtube_error": track.error,
                "search_query": query,
                "youtube_candidate_url": youtube_summary["url"],
                "youtube_candidate_title": youtube_summary["title"],
                "youtube_candidate_artist": youtube_summary["artist"],
                "youtube_candidate_duration_seconds": youtube_summary["duration_seconds"],
                "youtube_candidate_duration_delta_seconds": youtube_summary["duration_delta_seconds"],
                "youtube_candidate_duration_ratio": youtube_summary["duration_ratio"],
                "youtube_candidate_duration_check": youtube_summary["duration_check"],
                "youtube_candidate_match_score": youtube_summary["match_score"],
                "replacement_service": best.service if best else "",
                "replacement_url": replacement_summary["url"],
                "replacement_title": replacement_summary["title"],
                "replacement_artist": replacement_summary["artist"],
                "replacement_duration_seconds": replacement_summary["duration_seconds"],
                "replacement_duration_delta_seconds": replacement_summary["duration_delta_seconds"],
                "replacement_duration_ratio": replacement_summary["duration_ratio"],
                "replacement_duration_check": replacement_summary["duration_check"],
                "replacement_match_score": replacement_summary["match_score"],
                "soundcloud_url": soundcloud_summary["url"],
                "soundcloud_title": soundcloud_summary["title"],
                "soundcloud_artist": soundcloud_summary["artist"],
                "soundcloud_duration_seconds": soundcloud_summary["duration_seconds"],
                "soundcloud_duration_delta_seconds": soundcloud_summary["duration_delta_seconds"],
                "soundcloud_duration_ratio": soundcloud_summary["duration_ratio"],
                "soundcloud_duration_check": soundcloud_summary["duration_check"],
                "soundcloud_match_score": soundcloud_summary["match_score"],
                "bandcamp_url": bandcamp_summary["url"],
                "bandcamp_title": bandcamp_summary["title"],
                "bandcamp_artist": bandcamp_summary["artist"],
                "bandcamp_duration_seconds": bandcamp_summary["duration_seconds"],
                "bandcamp_duration_delta_seconds": bandcamp_summary["duration_delta_seconds"],
                "bandcamp_duration_ratio": bandcamp_summary["duration_ratio"],
                "bandcamp_duration_check": bandcamp_summary["duration_check"],
                "bandcamp_match_score": bandcamp_summary["match_score"],
                "alternative_youtube_urls": "; ".join(
                    item.url for item in youtube_candidates if item.url != replacement_summary["url"]
                ),
                "alternative_soundcloud_urls": "; ".join(
                    item.url for item in soundcloud_candidates if item.url != replacement_summary["url"]
                ),
                "alternative_bandcamp_urls": "; ".join(
                    item.url for item in bandcamp_candidates if item.url != replacement_summary["url"]
                ),
                "notes": "; ".join(dict.fromkeys(note for note in notes if note)),
            }
        )
        write_log(
            log_path,
            f"Proposal {track.playlist} / {track.youtube_url or track.failed_title}: "
            f"youtube={youtube_best.url if youtube_best else 'none'} "
            f"soundcloud={soundcloud_summary['url'] or 'none'} "
            f"bandcamp={bandcamp_summary['url'] or 'none'} "
            f"proposed={replacement_summary['url'] or 'none'} "
            f"duration_check={replacement_summary['duration_check']}",
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=REVIEW_FIELDS, delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(review_rows)
    instruction_path = output_path.with_name("youtube_replacements_instructions.txt")
    write_instructions(
        instruction_path,
        output_path,
        Path(__file__).resolve().with_name("download_youtube_replacements.sh"),
        tolerance_seconds,
        tolerance_ratio,
    )
    write_log(log_path, f"Review file written: {output_path}")
    write_log(log_path, f"Instructions written: {instruction_path}")
    return 1 if had_problem else 0


def replacement_service(value: str, url: str) -> str:
    requested = value.strip().casefold()
    if requested in {"yt", "youtube"} and is_youtube_direct_url(url):
        return "youtube"
    if requested in {"sc", "soundcloud"} and is_soundcloud_direct_url(url):
        return "soundcloud"
    if requested in {"bc", "bandcamp"} and is_bandcamp_url(url):
        return "bandcamp"
    if is_youtube_direct_url(url):
        return "youtube"
    if is_soundcloud_direct_url(url):
        return "soundcloud"
    if is_bandcamp_url(url):
        return "bandcamp"
    return ""


def metadata_args(
    yt_dlp: str,
    url: str,
    service: str,
    cookie_snapshot: Optional[Path] = None,
    cookie_browser: Optional[str] = None,
) -> List[str]:
    return service_detail_args(yt_dlp, url, service, cookie_snapshot, cookie_browser)


def replacement_download_args(
    yt_dlp: str,
    target: Path,
    archive: Path,
    url: str,
    service: str,
    cookie_snapshot: Optional[Path] = None,
    cookie_browser: str = "",
) -> List[str]:
    output_template = env_value("OUTPUT_TEMPLATE", "%(title)s.%(ext)s")
    if os.name == "nt" and output_template == "%(title)s.%(ext)s":
        # Keep same-title candidates distinct until the normalizer can allocate
        # collision-safe title-only names using the verified metadata IDs.
        output_template = "%(title).100s [%(id)s].%(ext)s"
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
        env_value("YOUTUBE_REPLACEMENT_DOWNLOAD_RETRIES", env_value("DOWNLOAD_RETRIES", "10")),
        "--fragment-retries",
        env_value("YOUTUBE_REPLACEMENT_FRAGMENT_RETRIES", env_value("FRAGMENT_RETRIES", "10")),
        "--file-access-retries",
        env_value("YOUTUBE_REPLACEMENT_FILE_ACCESS_RETRIES", env_value("FILE_ACCESS_RETRIES", "3")),
        "--concurrent-fragments",
        env_value(
            "YOUTUBE_REPLACEMENT_CONCURRENT_FRAGMENTS",
            env_value("CONCURRENT_FRAGMENTS", "1"),
        ),
        "--retry-sleep",
        env_value("YOUTUBE_REPLACEMENT_DOWNLOAD_RETRY_SLEEP", "http:exp=1:30"),
        "--sleep-interval",
        env_value(
            "YOUTUBE_REPLACEMENT_DOWNLOAD_SLEEP_INTERVAL",
            env_value("DOWNLOAD_SLEEP_INTERVAL", "2"),
        ),
        "--geo-bypass",
        "--download-archive",
        str(archive),
        "--print",
        "before_dl:[track] %(title)s || %(webpage_url)s",
        "--output",
        str(target / output_template),
    ]
    if env_value("APP_NO_YTDLP_CONFIG", "0") == "1":
        args.append("--ignore-config")
    if os.name == "nt":
        # The default template bounds its title; keep the absolute parent intact.
        args.append("--windows-filenames")
    proxy = env_value("YT_DLP_PROXY", "")
    if proxy:
        args += ["--proxy", proxy]
    runtime_setting = js_runtimes()
    if runtime_setting:
        args += ["--js-runtimes", runtime_setting]
    component_setting = remote_components()
    if component_setting:
        args += ["--remote-components", component_setting]
    if service == "youtube":
        args += youtube_cookie_options(cookie_snapshot, cookie_browser)
    if service == "soundcloud":
        args += ["--print", SOUNDCLOUD_QUALITY_TEMPLATE]
        args += service_cookie_options("SOUNDCLOUD")
        authorization = env_value("SOUNDCLOUD_AUTHORIZATION", "")
        if authorization:
            args += ["--add-header", f"Authorization: {authorization}"]
    args.append(url)
    return args


def metadata_failure_is_retryable(result: object) -> bool:
    """Return false for failures that cannot be fixed by another request."""

    detail = " ".join(
        str(getattr(result, attribute, "") or "")
        for attribute in ("stdout", "stderr")
    ).casefold()
    permanent_markers = (
        "drm protected",
        "copyright",
        "video unavailable",
        "private video",
        "track is not available",
        "does not exist",
    )
    return not any(marker in detail for marker in permanent_markers)


def metadata_failure_reason(result: object, attempts: int) -> str:
    """Keep the useful service error in failed.tsv instead of hiding it."""

    detail = " ".join(
        str(getattr(result, attribute, "") or "")
        for attribute in ("stdout", "stderr")
    ).casefold()
    if "drm protected" in detail:
        return "replacement is DRM protected"
    if "copyright" in detail:
        return "replacement is unavailable due to copyright"
    if "403" in detail or "forbidden" in detail:
        return f"replacement metadata validation failed after {attempts} attempts (HTTP 403)"
    if "429" in detail or "too many requests" in detail:
        return f"replacement metadata validation failed after {attempts} attempts (HTTP 429)"
    return f"replacement metadata validation failed after {attempts} attempts"


def validate_replacement_metadata(
    yt_dlp: str,
    url: str,
    service: str,
    timeout_seconds: int,
    log_path: Path,
    cookie_snapshot: Optional[Path] = None,
    cookie_browser: Optional[str] = None,
) -> Tuple[List[Dict[str, object]], str]:
    """Validate a reviewed URL with bounded retries and exponential backoff."""

    attempts = env_int("YOUTUBE_REPLACEMENT_METADATA_ATTEMPTS", 3)
    retry_delay = env_float("YOUTUBE_REPLACEMENT_METADATA_RETRY_DELAY_SECONDS", 5.0)
    last_result: object = None
    for attempt in range(1, attempts + 1):
        last_result = run_tool(
            metadata_args(yt_dlp, url, service, cookie_snapshot, cookie_browser),
            timeout_seconds,
            log_path,
            f"Replacement metadata validation for {url} (attempt {attempt}/{attempts})",
        )
        records = parse_json_records(getattr(last_result, "stdout", ""))
        if getattr(last_result, "returncode", 1) == 0 and records:
            return records, ""
        if attempt >= attempts or not metadata_failure_is_retryable(last_result):
            break
        delay = retry_delay * (2 ** (attempt - 1))
        write_log(
            log_path,
            f"Retrying replacement metadata for {url} in {format_number(delay)}s",
        )
        if delay > 0:
            time.sleep(delay)
    return [], metadata_failure_reason(last_result, attempts)


def read_failed_replacement_urls(path: Path) -> Set[str]:
    """Read replacement URLs from a prior download run's failed.tsv."""

    with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        if not reader.fieldnames or "replacement_url" not in reader.fieldnames:
            raise RuntimeError(f"failed file is missing the replacement_url column: {path}")
        return {
            (row.get("replacement_url") or "").strip()
            for row in reader
            if (row.get("replacement_url") or "").strip()
        }


def duration_report(
    source_duration: Optional[float],
    replacement_duration: Optional[float],
    tolerance_seconds: float,
    tolerance_ratio: float,
) -> str:
    check, delta, ratio, _ = duration_metrics(
        source_duration,
        replacement_duration,
        tolerance_seconds,
        tolerance_ratio,
    )
    if check == "UNKNOWN":
        return "UNKNOWN"
    return f"{check} delta={format_number(delta)}s ratio={format_number(ratio, 3)}"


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
    review_path = (
        args.file.expanduser().resolve()
        if args.file is not None
        else resolve_run_directory(None, log_directory) / "youtube_replacements.tsv"
    )
    if not review_path.is_file():
        print(f"review file not found: {review_path}", file=sys.stderr)
        return 1
    try:
        with review_path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
            reader = csv.DictReader(handle, delimiter="\t")
            if not reader.fieldnames or "approval" not in reader.fieldnames:
                raise RuntimeError(f"review file is missing the approval column: {review_path}")
            rows = [{key: (value or "").strip() for key, value in row.items()} for row in reader]
        yt_dlp = args.yt_dlp or resolve_yt_dlp()
        retry_failed_path = (
            args.retry_failed_file.expanduser().resolve()
            if args.retry_failed_file is not None
            else None
        )
        retry_urls = (
            read_failed_replacement_urls(retry_failed_path)
            if retry_failed_path is not None
            else None
        )
        timeout_seconds = args.timeout_seconds or env_int("YOUTUBE_REPLACEMENT_METADATA_TIMEOUT_SECONDS", 120)
        tolerance_seconds = (
            args.duration_tolerance_seconds
            if args.duration_tolerance_seconds is not None
            else env_float("YOUTUBE_REPLACEMENT_DURATION_TOLERANCE_SECONDS", 15.0)
        )
        tolerance_ratio = (
            args.duration_tolerance_ratio
            if args.duration_tolerance_ratio is not None
            else env_float("YOUTUBE_REPLACEMENT_DURATION_TOLERANCE_RATIO", 0.05)
        )
        lock_timeout = env_int("SYNC_LOCK_TIMEOUT", 300)
    except (OSError, RuntimeError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    approved_rows = [row for row in rows if row.get("approval", "").casefold() in APPROVED_VALUES]
    if retry_urls is not None:
        approved_rows = [row for row in approved_rows if row.get("replacement_url", "") in retry_urls]
    if args.limit is not None:
        approved_rows = approved_rows[: args.limit]
    if not approved_rows:
        print(f"No APPROVED rows in {review_path}")
        return 0

    target_directory.mkdir(parents=True, exist_ok=True)
    playlist_directory.mkdir(parents=True, exist_ok=True)
    download_run_directory = review_path.parent / f"youtube-replacement-download-{timestamp_token()}"
    download_run_directory.mkdir(parents=True, exist_ok=False)
    log_path = download_run_directory / "download.log"
    failure_path = download_run_directory / "failed.tsv"
    summary_path = download_run_directory / "summary.txt"
    archive_path = (
        args.archive_file.expanduser().resolve()
        if args.archive_file
        else Path(
            env_value(
                "YOUTUBE_REPLACEMENT_ARCHIVE_FILE",
                str(target_directory / ".playlist-archives" / "youtube-replacements.txt"),
            )
        ).expanduser().resolve()
    )
    archive_path.parent.mkdir(parents=True, exist_ok=True)

    normalization_source_ids: List[str] = []
    successes = 0
    failures: List[Tuple[str, str, str]] = []
    write_log(log_path, f"Review file: {review_path}")
    write_log(log_path, f"Approved rows: {len(approved_rows)}")
    if retry_failed_path is not None:
        write_log(log_path, f"Retrying failed replacement URLs from: {retry_failed_path}")
    write_log(log_path, f"Replacement archive: {archive_path}")
    needs_youtube_cookies = any(
        is_youtube_direct_url(row.get("replacement_url", "")) for row in approved_rows
    )
    cookie_snapshot: Optional[Path] = None
    cookie_browser = os.environ.get("YOUTUBE_COOKIE_BROWSER", "chrome") if needs_youtube_cookies else ""
    if needs_youtube_cookies:
        cookie_file = Path(
            env_value(
                "YOUTUBE_COOKIE_FILE",
                env_value("YOUTUBE_MUSIC_COOKIE_FILE", str(log_directory / "youtube_cookies.txt")),
            )
        ).expanduser()
        if valid_netscape_cookie_file(cookie_file):
            cookie_snapshot = download_run_directory / ".youtube_cookies.txt"
            try:
                shutil.copyfile(cookie_file, cookie_snapshot)
                cookie_snapshot.chmod(0o600)
                write_log(log_path, "Using a private per-run copy of the Netscape cookie file for YouTube replacements")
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
                youtube_url = row.get("youtube_url", "")
                replacement_url = row.get("replacement_url", "")
                requested_service = row.get("replacement_service", "")
                service = replacement_service(requested_service, replacement_url)
                if not safe_playlist_name(playlist):
                    failures.append((playlist, replacement_url, "unsafe playlist name"))
                    write_log(log_path, f"Skipping unsafe playlist name: {playlist!r}")
                    continue
                if not is_http_url(youtube_url) or hostname(youtube_url) not in YOUTUBE_HOSTS:
                    failures.append((playlist, replacement_url, "youtube_url is not a supported YouTube URL"))
                    write_log(log_path, f"Skipping invalid original YouTube URL for {playlist}: {youtube_url}")
                    continue
                if not service:
                    failures.append((playlist, replacement_url, "replacement_url is not a direct YouTube, SoundCloud, or Bandcamp URL"))
                    write_log(log_path, f"Skipping invalid replacement URL for {playlist}: {replacement_url}")
                    continue
                service_aliases = {
                    "youtube": {"youtube", "yt"},
                    "soundcloud": {"soundcloud", "sc"},
                    "bandcamp": {"bandcamp", "bc"},
                }
                if requested_service and requested_service.casefold() not in service_aliases[service]:
                    failures.append((playlist, replacement_url, "replacement_service does not match replacement_url"))
                    write_log(log_path, f"Skipping mismatched replacement service for {playlist}: {requested_service} / {replacement_url}")
                    continue

                source_duration = parse_duration(row.get("youtube_duration_seconds"))
                metadata_records, metadata_failure = validate_replacement_metadata(
                    yt_dlp,
                    replacement_url,
                    service,
                    timeout_seconds,
                    log_path,
                    cookie_snapshot,
                    cookie_browser,
                )
                if metadata_failure:
                    failures.append((playlist, replacement_url, metadata_failure))
                    continue
                metadata = metadata_records[0]
                if metadata.get("id"):
                    normalization_source_ids.append(str(metadata["id"]))
                replacement_duration = parse_duration(metadata.get("duration"))
                report = duration_report(
                    source_duration,
                    replacement_duration,
                    tolerance_seconds,
                    tolerance_ratio,
                )
                write_log(
                    log_path,
                    f"Approved row {playlist}: youtube={youtube_url} replacement={replacement_url} "
                    f"service={service} | final duration check {report}",
                )
                if args.strict_duration and report != "UNKNOWN" and not report.startswith("PASS"):
                    failures.append((playlist, replacement_url, f"strict duration check failed: {report}"))
                    continue
                if args.dry_run:
                    write_log(log_path, f"DRY RUN would download {replacement_url} into {playlist_directory / playlist}")
                    successes += 1
                    continue
                target = playlist_directory / playlist
                target.mkdir(parents=True, exist_ok=True)
                status = stream_download(
                    replacement_download_args(
                        yt_dlp,
                        target,
                        archive_path,
                        replacement_url,
                        service,
                        cookie_snapshot,
                        cookie_browser,
                    ),
                    log_path,
                )
                if status == 0:
                    successes += 1
                    write_log(log_path, f"Replacement download succeeded: {playlist} | {replacement_url}")
                else:
                    failures.append((playlist, replacement_url, f"yt-dlp status {status}"))
                    write_log(log_path, f"Replacement download failed: {playlist} | {replacement_url} (status {status})")
            if not args.dry_run and successes > 0:
                if not normalize_downloads(
                    target_directory,
                    download_run_directory / "metadata-normalization",
                    log_path,
                    source_ids=normalization_source_ids if os.name == "nt" else (),
                ):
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
        writer.writerow(["playlist", "replacement_url", "reason"])
        writer.writerows(failures)
    with summary_path.open("w", encoding="utf-8") as handle:
        handle.write(f"review_file={review_path}\n")
        if retry_failed_path is not None:
            handle.write(f"retry_failed_file={retry_failed_path}\n")
        handle.write(f"approved_rows={len(approved_rows)}\n")
        handle.write(f"successful_downloads={successes}\n")
        handle.write(f"failures={len(failures)}\n")
        handle.write(f"dry_run={str(args.dry_run).lower()}\n")
        handle.write(f"strict_duration={str(args.strict_duration).lower()}\n")
    write_log(log_path, f"Replacement downloads completed. Successes={successes} Failures={len(failures)}")
    print(f"YouTube replacement download log: {log_path}")
    print(f"YouTube replacement download summary: {summary_path}")
    if failures:
        print(f"YouTube replacement failures: {failure_path}")
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Discover YouTube-first and reviewed cross-service replacements for unavailable YouTube tracks."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    discover_parser = subparsers.add_parser(
        "discover",
        help="search YouTube first, then SoundCloud/Bandcamp fallbacks, and write a review TSV",
    )
    discover_parser.add_argument("--run-dir", type=Path, help="sync_v4 run directory (default: latest run)")
    discover_parser.add_argument("--output", type=Path, help="review TSV path (default: run-dir/youtube_replacements.tsv)")
    discover_parser.add_argument("--yt-dlp", help="yt-dlp executable (default: YT_DLP_BIN or PATH)")
    discover_parser.add_argument("--search-results", type=int, help="candidates per service")
    discover_parser.add_argument("--timeout-seconds", type=int, help="metadata/search timeout per request")
    discover_parser.add_argument("--duration-tolerance-seconds", type=float, help="absolute duration tolerance")
    discover_parser.add_argument("--duration-tolerance-ratio", type=float, help="relative duration tolerance")
    discover_parser.add_argument("--force", action="store_true", help="explicitly replace an existing review TSV")
    discover_parser.set_defaults(handler=discover)

    download_parser = subparsers.add_parser("download", help="download rows marked APPROVED")
    download_parser.add_argument("--file", type=Path, help="review TSV (default: latest run's file)")
    download_parser.add_argument(
        "--retry-failed-file",
        type=Path,
        help="only retry replacement URLs listed in a prior download run's failed.tsv",
    )
    download_parser.add_argument("--archive-file", type=Path, help="replacement-only yt-dlp archive path")
    download_parser.add_argument("--target-directory", type=Path, help="library root for replacement downloads")
    download_parser.add_argument("--yt-dlp", help="yt-dlp executable (default: YT_DLP_BIN or PATH)")
    download_parser.add_argument("--timeout-seconds", type=int, help="metadata timeout per approved URL")
    download_parser.add_argument("--duration-tolerance-seconds", type=float, help="absolute duration tolerance")
    download_parser.add_argument("--duration-tolerance-ratio", type=float, help="relative duration tolerance")
    download_parser.add_argument("--strict-duration", action="store_true", help="block approved rows whose final duration check is WARN")
    download_parser.add_argument("--dry-run", action="store_true", help="validate approved rows without downloading")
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
