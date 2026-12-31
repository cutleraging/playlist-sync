"""ISRC normalization and cached, rate-limited MusicBrainz cross-references.

Only exact source URLs or supplied recording codes establish identity. Search
text is never treated as proof that a destination recording has an ISRC.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import ssl
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from desktop_platform import atomic_json, exclusive_lock
from spotify_playlist import candidate_url_info

ISRC_PATTERN = re.compile(r"^[A-Z]{2}[A-Z0-9]{3}[0-9]{7}$")
MBID_PATTERN = re.compile(r"^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$")


def normalize_isrc(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    value = re.sub(r"^ISRC\s*:?\s*", "", value.strip(), flags=re.IGNORECASE)
    value = re.sub(r"[\s-]", "", value).upper()
    return value if ISRC_PATTERN.fullmatch(value) else ""


def isrcs(value: dict[str, Any]) -> list[str]:
    values = [value.get("isrc"), *(value.get("isrcs") if isinstance(value.get("isrcs"), list) else [])]
    for key in ("external_ids", "externalIds"):
        external = value.get(key)
        if isinstance(external, dict):
            values.append(external.get("isrc") or external.get("ISRC"))
    return sorted({code for item in values if (code := normalize_isrc(item))})


class MusicBrainzIdentity:
    def __init__(self, directory: Path):
        self.directory = directory
        self.remaining_requests = 6

    def request(self, endpoint: str, **parameters: str) -> dict[str, Any]:
        """A shared lock spaces child-process requests and guards cache writes."""
        self.directory.mkdir(parents=True, exist_ok=True)
        query = endpoint + "?" + urlencode({**parameters, "fmt": "json"})
        cache = self.directory / (hashlib.sha256(query.encode()).hexdigest() + ".json")
        with exclusive_lock(self.directory / "requests.lock"):
            if cache.is_file():
                saved = json.loads(cache.read_text(encoding="utf-8"))
                if saved.get("expires", 0) > time.time():
                    return saved.get("value", {})
            pacing = self.directory / "pacing.json"
            timing = json.loads(pacing.read_text()) if pacing.is_file() else {}
            if timing.get("backoff_until", 0) > time.time() or self.remaining_requests <= 0:
                return {}
            delay = max(0.0, min(1.1, timing.get("last_request", 0) + 1.1 - time.time()))
            time.sleep(delay)
            self.remaining_requests -= 1
            timing["last_request"] = time.time()
            atomic_json(pacing, timing)
            contact = os.environ.get("PLAYLIST_SYNC_CONTACT", "personal-use desktop music-library app")
            request = Request("https://musicbrainz.org/ws/2/" + query,
                              headers={"User-Agent": f"PlaylistSync/0.7.1 ({contact})", "Accept": "application/json"})
            try:
                # The relocatable Python runtime has no system OpenSSL CA
                # path. Use the bundled certificate roots and keep TLS checks.
                import certifi
                context = ssl.create_default_context(cafile=certifi.where())
                with urlopen(request, timeout=3, context=context) as response:
                    value = json.loads(response.read(2 * 1024 * 1024))
                if not isinstance(value, dict):
                    return {}
            except HTTPError as error:
                if error.code == 404:
                    value = {}
                else:
                    atomic_json(pacing, {**timing, "backoff_until": time.time() + 120})
                    return {}
            except (URLError, OSError, ValueError):
                atomic_json(pacing, {**timing, "backoff_until": time.time() + 120})
                return {}
            atomic_json(cache, {"expires": time.time() + (604800 if value else 86400), "value": value})
            return value

    def recording(self, identifier: str) -> dict[str, Any]:
        if not MBID_PATTERN.fullmatch(identifier):
            return {}
        value = self.request("recording/" + identifier, inc="isrcs+url-rels+artist-credits")
        return value if value.get("id") == identifier and value.get("video") is False else {}

    def source(self, entry: dict[str, Any]) -> dict[str, Any]:
        supplied = isrcs(entry)
        if supplied:
            return {"isrcs": supplied, "source": entry.get("isrc_source") or "spotify", "recording_ids": []}
        url = entry.get("spotify_url", "")
        if not re.fullmatch(r"https://open\.spotify\.com/track/[A-Za-z0-9]{6,64}", url):
            return {}
        value = self.request("url", resource=url, inc="recording-rels")
        if value.get("resource") != url:
            return {}
        identifiers = {relation.get("recording", {}).get("id") for relation in value.get("relations", [])
                       if relation.get("target-type") == "recording" and not relation.get("ended")
                       and relation.get("recording", {}).get("video") is False}
        identifiers.discard(None)
        if len(identifiers) != 1:
            return {}  # An ambiguous source must never gain an arbitrary code.
        identifier = next(iter(identifiers))
        recording = self.recording(identifier)
        # Confirm the reverse link too; a broad/malformed URL response is not
        # sufficient to assign a recording's identifiers to a Spotify track.
        linked = any(relation.get("url", {}).get("resource") == url and not relation.get("ended")
                     for relation in recording.get("relations", []))
        codes = isrcs(recording)
        return {"isrcs": codes, "source": "musicbrainz", "recording_ids": [identifier]} if linked and codes else {}

    def candidates(self, identity: dict[str, Any]) -> list[dict[str, Any]]:
        source_codes = set(isrcs(identity))
        identifiers = list(identity.get("recording_ids") or [])
        if not identifiers:
            for code in sorted(source_codes)[:2]:
                value = self.request("isrc/" + code)
                if normalize_isrc(value.get("isrc")) != code:
                    continue
                identifiers.extend(item.get("id", "") for item in value.get("recordings", []) if item.get("video") is False)
        results, seen = [], set()
        for identifier in list(dict.fromkeys(identifiers))[:3]:
            recording = self.recording(identifier)
            common = sorted(source_codes.intersection(isrcs(recording)))
            if not common:
                continue
            for relation in recording.get("relations", []):
                if relation.get("target-type") != "url" or relation.get("ended") or "video" in relation.get("attributes", []):
                    continue
                if relation.get("type") not in {"free streaming", "streaming"}:
                    continue
                url = relation.get("url", {}).get("resource", "")
                service, video_id, _ = candidate_url_info(url)
                if service != "youtube" or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id) or video_id in seen:
                    continue
                seen.add(video_id)
                results.append({"id": video_id, "isrcs": common, "recording_id": identifier,
                                "source_url": "https://musicbrainz.org/recording/" + identifier})
        return results[:5]
