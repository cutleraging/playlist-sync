"""Metadata-only enrichment for sparse SoundCloud playlist entries.

The flat set extractor preserves membership but omits track details. Fetch the
track API in bounded batches; do not resolve formats, manifests, or audio URLs.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any, Callable


def hydrate_soundcloud(entries: list[dict[str, Any]],
                       fetch: Callable[[list[str]], list[dict[str, Any]]]) -> list[dict[str, Any]]:
    identifiers = list(dict.fromkeys(str(row.get("id") or "") for row in entries if str(row.get("id") or "").isdigit()))
    metadata: dict[str, dict[str, Any]] = {}
    for start in range(0, len(identifiers), 50):
        batch = identifiers[start:start + 50]
        response = fetch(batch)
        if not isinstance(response, list):
            raise ValueError("The service returned unreadable song metadata. The previous list is kept.")
        for item in response:
            if not isinstance(item, dict):
                raise ValueError("The service returned unreadable song metadata. The previous list is kept.")
            identifier = str(item.get("id") or "")
            if identifier not in batch or identifier in metadata:
                raise ValueError("The service returned conflicting song metadata. The previous list is kept.")
            metadata[identifier] = item
    result = []
    for entry in entries:
        identifier = str(entry.get("id") or "")
        item = metadata.get(identifier)
        row = dict(entry)
        if item is None:
            row["availability"] = "unavailable"
        else:
            # Copy a narrow metadata allowlist. In particular, never persist
            # media transcodings, signed rendition URLs, or request headers.
            user = item.get("user") if isinstance(item.get("user"), dict) else {}
            publisher = item.get("publisher_metadata") if isinstance(item.get("publisher_metadata"), dict) else {}
            row["title"] = str(item.get("title") or "")
            row["artist"] = str(publisher.get("artist") or user.get("username") or "")
            row["uploader"] = str(user.get("username") or "")
            url = item.get("permalink_url")
            if isinstance(url, str) and url.startswith("https://soundcloud.com/"):
                row["webpage_url"] = url
            image = item.get("artwork_url") or user.get("avatar_url")
            if isinstance(image, str) and image.startswith("https://"):
                row["thumbnail"] = image
            duration = item.get("duration")
            if isinstance(duration, (int, float)) and math.isfinite(duration) and duration >= 0:
                row["duration"] = duration / 1000
            if item.get("policy") == "BLOCK":
                row["availability"] = "unavailable"
        result.append(row)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("options", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    from yt_dlp import YoutubeDL, parse_options
    from yt_dlp.extractor.soundcloud import SoundcloudIE
    options = args.options[1:] if args.options[:1] == ["--"] else args.options
    settings = parse_options(options).ydl_opts
    settings.update(skip_download=True, extract_flat=True, quiet=True, noprogress=True)
    # Send diagnostics to stderr, keeping stdout a single metadata object.
    class Logger:
        def debug(self, message):
            pass
        def warning(self, message):
            print(message, file=sys.stderr)
        def error(self, message):
            print(message, file=sys.stderr)
    settings["logger"] = Logger()
    entries = json.loads(args.input.read_text(encoding="utf-8"))
    with YoutubeDL(settings) as downloader:
        extractor = SoundcloudIE(downloader)
        extractor.initialize()
        def fetch(ids):
            return extractor._call_api(extractor._API_V2_BASE + "tracks", "playlist",
                                       "Reading song metadata", query={"ids": ",".join(ids)},
                                       headers=extractor._HEADERS)
        enriched = hydrate_soundcloud(entries, fetch)
    print(json.dumps({"entries": enriched}, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        # Detailed HTTP exceptions can contain credentials. The outer worker
        # reports the failed check without copying private API data to state.
        print("ERROR: SoundCloud song metadata could not be read. Check the account session and retry.", file=sys.stderr)
        raise SystemExit(1)
