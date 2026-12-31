"""Keep final track failures independent of interleaved downloader console lines."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path
import re
from typing import Any

CATEGORIES = [
    ('disk_full', r'No space left on device|Errno 28|not enough free disk space', 'There is not enough free disk space. Free space, then retry; completed tracks stay saved.'),
    ('temporary_storage', r'No usable temporary directory', 'Temporary storage is unavailable. Free space on the system disk and check temporary-folder access before retrying.'),
    ('permission', r'Permission denied|Read-only file system', 'The music folder is not writable. Check folder access and retry.'),
    ('drm', r'DRM protect', 'The source is DRM protected. Review an alternative recording; account login cannot remove DRM.'),
    ('geo', r'geo.?restrict|not available from your location|not available in your country|not made this video available in your country', 'The source is unavailable in your region. Review a permitted alternative or retry from an allowed location.'),
    ('rate_limit', r'HTTP Error 429|429 Too Many', 'The service is limiting requests. Wait, reduce simultaneous downloads, and retry.'),
    ('login', r'Sign in|login required|not a bot|cookies.*(?:expired|missing)|OAuth.*(?:expired|invalid)|only available to .*members', 'The source requires a current signed-in session with access to this recording. Reconnect the service in Account login and retry.'),
    ('cookie_configuration', r'Netscape format cookies|could not find .*cookies database', 'The selected cookie source is unavailable or has the wrong format. Choose a signed-in browser or import a Netscape cookies.txt export in Account login.'),
    ('missing_playlist', r'playlist does not exist', 'This source playlist no longer exists or cannot be accessed. Check its link and account access, then edit or remove the saved playlist.'),
    ('format', r'Requested format.*not available|No video formats', 'The service offered no usable audio format. Check account access or review an alternative source.'),
    ('unavailable', r'video unavailable|private video|removed|copyright|has been deleted', 'The original recording is unavailable or removed. Review an alternative source.'),
    ('forbidden', r'HTTP Error 403|403 Forbidden', 'The service refused this request. Check account access, wait, and retry with fewer simultaneous downloads.'),
    ('tls', r'CERTIFICATE_VERIFY_FAILED|certificate verify failed', 'A secure connection could not be verified. Check the system clock and network connection before retrying.'),
    ('network', r'timed out|timeout|connection reset|failed to resolve|nodename nor servname|name or service not known|network is unreachable|connection refused|Remote end closed|HTTP Error 5\d\d', 'Could not reach the music service. Check your internet connection and try again.'),
    ('encoder', r'Encoder not found|ffmpeg.*not found|ffprobe.*not found', 'The audio tools are missing or incomplete. Use the current self-contained app package and retry.'),
    ('fragment', r'fragment.*(?:not found|unavailable|failed)|segment.*(?:unavailable|failed)', 'Part of the audio could not be downloaded. Retry the song; incomplete audio is not accepted.'),
    ('artwork', r'thumbnail|cover art', 'Artwork could not be finalized. The downloaded source is kept for retry.'),
    ('audio', r'Postprocess|Invalid data|encoded audio|loudness|audio.*(?:unreadable|changed)|ffmpeg exited', 'Audio finishing could not be verified. The source is kept; inspect the details and retry.'),
]


def category(message: str) -> str:
    return next((name for name, pattern, _ in CATEGORIES if re.search(pattern, message, re.I)), 'other')


def describe_error(message: str) -> str:
    from app_playlist_runner import safe_error_message
    return next((text for _, pattern, text in CATEGORIES if re.search(pattern, message, re.I)), safe_error_message(message))


def final_failures(contents: str) -> tuple[bool, list[dict[str, Any]]]:
    tracks: dict[str, dict] = {}
    playlist_errors: dict[str, dict] = {}
    structured = False
    for line in contents.splitlines():
        if not line.startswith('APP_EVENT\t'):
            continue
        try:
            event = json.loads(line.split('\t', 1)[1])
        except (ValueError, IndexError):
            continue
        if not isinstance(event, dict):
            continue
        if event.get('event') == 'trackFinished':
            structured = True
            tracks[str(event.get('trackKey') or event.get('sourceURL') or event.get('title'))] = event
        elif event.get('event') == 'playlistError':
            structured = True
            playlist_errors[str(event.get('playlist'))] = event
        elif event.get('event') in {'playlistStart','playlistFinished'}:
            playlist_errors.pop(str(event.get('playlist')),None)
    return structured, [row for row in tracks.values() if row.get('status') == 'failed'] + list(playlist_errors.values())


def write_reports(log: Path, service: str, playlist: str, source: str, paths: list[Path]) -> bool:
    structured, failures = final_failures(log.read_text(encoding='utf-8', errors='replace'))
    if not structured:
        return False
    error_path, failed_path, geo_path, unavailable_path, drm_path = paths
    handles = [path.open('w', encoding='utf-8', newline='') for path in paths]
    try:
        error, failed, geo, unavailable, drm = handles
        writers = [csv.writer(handle, delimiter='\t', lineterminator='\n') for handle in (geo, unavailable, drm)]
        for row in failures:
            title = str(row.get('sourceTitle') or row.get('title') or 'Unidentified track')
            url = str(row.get('sourceURL') or source)
            message = str(row.get('diagnostic') or row.get('message') or 'Download did not finish.')
            problem = category(message)
            error.write(f'Playlist: {playlist}\nService: {service}\nSong: {title}\nSource: {url}\nError: {message}\nAction: {describe_error(message)}\n\n')
            failed.write(f'{playlist} | {title} | {url} | {message}\n')
            if problem == 'geo': writers[0].writerow([playlist,title,url,message])
            if service == 'YouTube Music' and problem in {'unavailable','geo'}:
                writers[1].writerow([playlist,title,url,source,message])
            if service == 'SoundCloud' and problem == 'drm':
                writers[2].writerow([playlist,row.get('sourceID',''),url,title,row.get('sourceArtist',''),row.get('sourceDuration') or ''])
    finally:
        for handle in handles: handle.close()
    return True


def main() -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('service');parser.add_argument('playlist');parser.add_argument('source');parser.add_argument('log',type=Path)
    parser.add_argument('reports',nargs=5,type=Path)
    args=parser.parse_args()
    return 0 if write_reports(args.log,args.service,args.playlist,args.source,args.reports) else 2

if __name__=='__main__':
    raise SystemExit(main())
