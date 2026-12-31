"""Desktop Spotify catalog reads and internal YouTube Music conversion.

Spotify supplies identities and metadata only. Audio always uses a matched
YouTube URL and the normal desktop downloader. Public catalog requests and
matching run in cancellable child processes; no online playlist is created.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import sys
from pathlib import Path
from typing import Any

from spotify_playlist import canonical_playlist_url, choose_candidate, normalized_text, score_candidate, version_markers
from recording_identity import MusicBrainzIdentity, isrcs

MATCH_POLICY_VERSION = 2


def helper_command(*arguments: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--spotify-catalog", *arguments]
    return [sys.executable, "-B", str(Path(__file__).resolve()), *arguments]


def names(items: list[dict[str, Any]]) -> str:
    return ", ".join(dict.fromkeys(str(item.get("name") or item.get("profile", {}).get("name") or "")
                                 for item in items if isinstance(item, dict))).strip(", ")


def catalog_entry(item: dict[str, Any], position: int) -> dict[str, Any]:
    """Keep unavailable/local/episode occurrences instead of shortening a list."""
    data = (item.get("itemV3") or item.get("itemV2") or item.get("item") or {}).get("data") or {}
    v2 = (item.get("itemV2") or {}).get("data") or data
    identity = data.get("identityTrait") or {}
    uri = str(data.get("uri") or v2.get("uri") or item.get("uri") or "")
    identifier = uri.rsplit(":", 1)[-1] if uri.startswith("spotify:track:") else ""
    album = data.get("albumOfTrack") or v2.get("albumOfTrack") or {}
    artists = (identity.get("contributors") or data.get("artists") or v2.get("artists") or {}).get("items") or []
    artists = [artist.get("data", artist) for artist in artists]
    duration = v2.get("trackDuration") or data.get("duration") or {}
    title = str(identity.get("name") or data.get("name") or v2.get("name") or "Unavailable Spotify item")
    images = (album.get("coverArt") or {}).get("sources") or []
    issue = "" if identifier and artists and title != "Unavailable Spotify item" else "This Spotify item is unavailable, local, or is not a music track."
    return {"id": identifier, "ie_key": "Spotify",
            "webpage_url": "https://open.spotify.com/track/" + identifier if identifier else "",
            "spotify_track_id": identifier, "spotify_url": "https://open.spotify.com/track/" + identifier if identifier else "",
            "title": title, "artist": names(artists), "album": album.get("name", ""),
            "duration": duration.get("totalMilliseconds", 0) / 1000 or None,
            "isrcs": sorted(set(isrcs(data) + isrcs(v2))),
            "isrc_source": "spotify" if isrcs(data) or isrcs(v2) else "",
            "explicit": (v2.get("contentRating") or {}).get("label") == "EXPLICIT",
            "thumbnail": next((image.get("url") for image in images if image.get("url")), ""),
            "availability": "unavailable" if issue else "public", "spotify_issue": issue}


def read_playlist(url: str, limit: int | None = None, client: Any = None) -> dict[str, Any]:
    _, identifier = canonical_playlist_url(url)
    if client is None:
        from spotapi import PublicPlaylist
        client = PublicPlaylist(identifier)
    entries: list[dict[str, Any]] = []
    total = None
    revision = None
    title = "Spotify playlist"
    while total is None or len(entries) < total:
        response = client.get_playlist_info(limit=1 if limit else 100, offset=len(entries))
        playlist = (response.get("data") or {}).get("playlistV2") or {}
        content = playlist.get("content") or {}
        count, items = content.get("totalCount"), content.get("items")
        if not isinstance(count, int) or count < 0 or not isinstance(items, list):
            raise ValueError("Could not read this public Spotify playlist. Private playlists are not supported yet.")
        current_revision = playlist.get("revisionId")
        if total is not None and (count != total or revision and current_revision != revision):
            raise ValueError("The Spotify playlist changed during the check. Try again.")
        total, revision = count, current_revision
        title = str(playlist.get("name") or title)
        if limit:
            return {"_type": "playlist", "title": title, "playlist_count": total, "entries": []}
        if (not items and len(entries) < total) or len(entries) + len(items) > total:
            raise ValueError("Spotify returned only part of this playlist. The previous song list is kept.")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Spotify returned an unreadable playlist item. Try again.")
            entries.append(catalog_entry(item, len(entries) + 1))
    return {"_type": "playlist", "title": title, "playlist_count": total, "entries": entries}


def fingerprint(entry: dict[str, Any]) -> list[Any]:
    return [MATCH_POLICY_VERSION, *[entry.get(key) for key in ("spotify_track_id", "title", "artist", "album", "duration", "explicit")], isrcs(entry)]


def recording_version(title: str) -> set[str]:
    title = re.sub(r"[-_]+", " ", title)
    markers = version_markers(title)
    markers.update(re.findall(r"\b(?:demo|piano|remaster(?:ed)?|extended|radio|mono|stereo|session|alternate|unplugged)\b", title.casefold()))
    return markers


def version_details(title: str) -> set[str]:
    """Preserve named remixes/live sessions that the legacy scorer strips."""
    labels = re.findall(r"\(([^)]+)\)|\[([^]]+)\]", title)
    pieces = [left or right for left, right in labels]
    pieces.extend(title.split(" - ")[1:])
    return {word for piece in pieces if recording_version(piece)
            for word in re.findall(r"\w+", piece.casefold()) if word not in {"version", "by"}}


def match_track(entry: dict[str, Any], client: Any = None, identity_client: Any = None) -> dict[str, Any]:
    if entry.get("spotify_issue") or not entry.get("spotify_track_id"):
        return {"issue": entry.get("spotify_issue") or "This Spotify item cannot be matched."}
    if client is None:
        from functools import partial
        import requests
        from ytmusicapi import YTMusic
        session = requests.Session()
        session.request = partial(session.request, timeout=8)
        client = YTMusic(requests_session=session)
    identity = {"isrcs": isrcs(entry), "source": entry.get("isrc_source") or "spotify", "recording_ids": []}
    if identity_client is not None:
        try:
            identity = identity_client.source(entry) or identity
        except (OSError, ValueError, RuntimeError):
            pass  # Recording-code enrichment must not break metadata matching.
    source_codes = set(isrcs(identity))
    results = []
    # A code query supplies candidates only. Its search position is never
    # evidence that YouTube assigns that code to the returned recording.
    if source_codes:
        try:
            results.extend(client.search(sorted(source_codes)[0], filter="songs", limit=5, ignore_spelling=True))
        except Exception:
            pass
    query = f"{entry.get('artist', '')} {entry.get('title', '')}".strip()
    try:
        results.extend(client.search(query, filter="songs", limit=5, ignore_spelling=True))
    except Exception:
        pass
    cross_references = {}
    if identity_client is not None and source_codes:
        try:
            for reference in identity_client.candidates(identity)[:2]:
                identifier = reference.get("id", "")
                if not re.fullmatch(r"[A-Za-z0-9_-]{11}", identifier):
                    continue
                if not source_codes.intersection(isrcs(reference)):
                    continue
                cross_references[identifier] = reference
                if any(item.get("videoId") == identifier for item in results):
                    continue
                try:
                    value = client.get_song(identifier)
                    details = value.get("videoDetails") or {}
                    if details.get("videoId") != identifier or value.get("playabilityStatus", {}).get("status") != "OK":
                        continue
                    results.append({"videoId": identifier, "title": details.get("title"),
                                    "artists": [{"name": re.sub(r"\s*-\s*Topic$|VEVO$", "", details.get("author", ""), flags=re.IGNORECASE)}],
                                    "duration_seconds": int(details.get("lengthSeconds") or 0)})
                except Exception:
                    continue
        except (OSError, ValueError, RuntimeError):
            pass
    candidates, seen = [], set()
    conflicting = {item.get("videoId") for item in results if source_codes and isrcs(item)
                   and not source_codes.intersection(isrcs(item))}
    target_codes_by_id = {}
    for item in results:
        target_codes_by_id.setdefault(item.get("videoId"), set()).update(isrcs(item))
    for result in results:
        identifier = str(result.get("videoId") or "")
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", identifier) or identifier in seen or identifier in conflicting:
            continue
        seen.add(identifier)
        target_codes = target_codes_by_id.get(identifier, set())
        if source_codes and target_codes and not source_codes.intersection(target_codes):
            continue  # Explicitly conflicting codes outweigh text similarity.
        common = sorted(source_codes.intersection(target_codes))
        reference = cross_references.get(identifier, {})
        method = "isrc" if common else "musicbrainz_isrc" if reference else "metadata"
        if common and identity.get("source") == "musicbrainz":
            method = "musicbrainz_isrc"
            if not reference and identity.get("recording_ids"):
                recording_id = identity["recording_ids"][0]
                reference = {"recording_id": recording_id, "source_url": "https://musicbrainz.org/recording/" + recording_id}
        candidates.append({"url": "https://music.youtube.com/watch?v=" + identifier,
                           "title": result.get("title"), "artist": names(result.get("artists") or []),
                           "duration": result.get("duration_seconds") or result.get("duration"),
                           "isExplicit": result.get("isExplicit"), "album": (result.get("album") or {}).get("name"),
                           "match_method": method, "matched_isrcs": common or isrcs(reference),
                           "recording_id": reference.get("recording_id", ""), "evidence_url": reference.get("source_url", "")})
    # Reject alternate recordings before ranking. The legacy scorer removes
    # parenthetical text, which would otherwise tie a studio song with a demo.
    source_version = recording_version(entry.get("title", "") + " " + entry.get("album", ""))
    candidates = [candidate for candidate in candidates
                  if recording_version(str(candidate.get("title") or "") + " " + str(candidate.get("album") or "")) == source_version
                  and version_details(str(candidate.get("title") or "")) == version_details(entry.get("title", ""))
                  and (candidate.get("isExplicit") is None or candidate["isExplicit"] == entry.get("explicit", False))]
    row = {"title": str(entry.get("title") or ""), "artists": str(entry.get("artist") or ""),
           "duration_seconds": str(round(entry["duration"])) if entry.get("duration") else ""}
    exact = []
    for candidate in candidates:
        if candidate["match_method"] == "metadata":
            continue
        scored = score_candidate(row, candidate)
        # Even a recording-code cross-reference cannot excuse clearly
        # conflicting artists, versions, durations, or explicit labels.
        if (float(scored["title_score"]) >= .72 and float(scored["artist_score"]) >= .65
                and scored.get("duration_delta_seconds") and float(scored["duration_delta_seconds"]) <= max(5, (entry.get("duration") or 0) * .03)):
            exact.append((candidate, scored))
    if exact:
        candidate, chosen = max(exact, key=lambda pair: (pair[0]["match_method"] == "isrc", float(pair[1]["title_score"]) + float(pair[1]["artist_score"]),
            normalized_text(str(pair[0].get("album") or "")) == normalized_text(str(entry.get("album") or ""))))
    else:
        same_album = [candidate for candidate in candidates if entry.get("album") and candidate.get("album")
                      and normalized_text(entry["album"]) == normalized_text(candidate["album"])]
        candidates = same_album or candidates
        chosen = choose_candidate(row, candidates)
        candidate = next((value for value in candidates if chosen.get("candidate_id") and chosen["candidate_id"] in value["url"]), {})
    # The legacy matcher proposes review candidates. The desktop's explicit
    # Spotify sync request permits automatic use only with stronger evidence.
    strong = bool(exact) or (chosen.get("status") == "PENDING" and float(chosen.get("title_score") or 0) >= .90
              and float(chosen.get("artist_score") or 0) >= .80
              and bool(chosen.get("duration_delta_seconds"))
              and float(chosen["duration_delta_seconds"]) <= max(5, (entry.get("duration") or 0) * .03)
              and (candidate.get("isExplicit") is None or candidate["isExplicit"] == entry.get("explicit", False)))
    if not strong:
        return {"issue": "No reliable YouTube Music match was found. Retry or add a replacement link."}
    identifier = chosen["candidate_id"]
    return {"match": {"id": identifier, "ie_key": "Youtube", "webpage_url": "https://music.youtube.com/watch?v=" + identifier,
                      "title": entry["title"], "artist": entry.get("artist", ""), "duration": entry.get("duration"),
                      "spotify_track_id": entry["spotify_track_id"], "spotify_url": entry["spotify_url"],
                      "album": entry.get("album", ""), "match_fingerprint": fingerprint(entry),
                      "match_method": candidate.get("match_method", "metadata"),
                      "matched_isrcs": candidate.get("matched_isrcs", []),
                      "source_isrcs": sorted(source_codes), "isrc_source": identity.get("source", "") if source_codes else "",
                      "recording_id": candidate.get("recording_id", ""), "evidence_url": candidate.get("evidence_url", "")}}


def apply_metadata(target: Path, entries: list[dict[str, Any]]) -> None:
    """Tag only selected matched files, including files reused from another list."""
    from audio_metadata import read_mp4_metadata, write_audio_metadata
    import content_dedup
    by_key = {"youtube:id:" + entry["id"]: entry for entry in entries if entry.get("spotify_track_id")}
    for path in target.iterdir():
        if path.suffix.casefold() not in {".m4a", ".flac"}:
            continue
        if path.is_symlink() or path.name.startswith("._"):
            continue
        keys = content_dedup._tag_data(path)[2]
        entry = next((by_key[key] for key in keys if key in by_key), None)
        if not entry:
            continue
        audio, _ = read_mp4_metadata(path, "ffmpeg")
        audio["©nam"] = [entry["title"]]
        if entry.get("artist"):
            audio["©ART"] = [entry["artist"]]
        if entry.get("album"):
            audio["©alb"] = [entry["album"]]
        key = "----:com.apple.iTunes:SPOTIFY_URL"
        urls = list(audio.get(key, []))
        value = entry["spotify_url"].encode("utf-8")
        if value not in urls:
            urls.append(value)
        audio[key] = urls
        audio["----:com.apple.iTunes:SPOTIFY_TRACK_ID"] = [entry["spotify_track_id"].encode("utf-8")]
        audio["purl"] = [entry["webpage_url"]]
        if entry.get("matched_isrcs"):
            audio["----:com.apple.iTunes:MATCH_ISRC"] = [code.encode("ascii") for code in entry["matched_isrcs"]]
            audio["----:com.apple.iTunes:MATCH_METHOD"] = [entry.get("match_method", "metadata").encode("ascii")]
        comments = list(audio.get("©cmt", []))
        if entry["spotify_url"] not in "\n".join(comments):
            comments.append("Spotify URL: " + entry["spotify_url"])
        audio["©cmt"] = comments
        write_audio_metadata(path, audio)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--playlist-url")
    parser.add_argument("--limit", type=int, choices=[1])
    parser.add_argument("--track", type=Path)
    parser.add_argument("--isrc-cache", type=Path)
    args = parser.parse_args(arguments)
    try:
        # Dependency diagnostics must never corrupt the JSON protocol or expose
        # request headers to the UI. No account login or cookie extraction runs.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            identity_client = MusicBrainzIdentity(args.isrc_cache) if args.isrc_cache else None
            value = match_track(json.loads(args.track.read_text(encoding="utf-8")), identity_client=identity_client) if args.track else read_playlist(args.playlist_url or "", args.limit)
        print(json.dumps(value, ensure_ascii=False))
        return 0
    except ImportError:
        print("Spotify support is missing from this app's runtime. Install the updated app.", file=sys.stderr)
    except Exception:
        print("Could not read Spotify or YouTube Music. Check your connection and use a public Spotify playlist.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
