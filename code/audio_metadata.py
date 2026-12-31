"""Read and write M4A/FLAC metadata through the existing MP4-shaped tag interface."""
from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path
from typing import Any

from mutagen import File, MutagenError
from mutagen.flac import FLAC, Picture
from mutagen.mp4 import MP4, MP4Cover

FLAC_TAGS = {"©nam": "title", "©ART": "artist", "aART": "albumartist", "©alb": "album",
             "©day": "date", "©gen": "genre", "©wrt": "composer", "cprt": "copyright",
             "©cmt": "comment", "purl": "purl", "tmpo": "bpm", "©grp": "grouping",
             "©lyr": "lyrics", "desc": "description"}
FREEFORM_PREFIX = "----:com.apple.iTunes:"


def write_audio_metadata(path: Path, tags: dict[str, Any]) -> None:
    """Update tags without decoding audio or discarding unrelated existing tags."""
    if path.suffix.casefold() != ".flac":
        audio = MP4(path)
        if audio.tags is None:
            audio.add_tags()
        audio.update(tags)
    else:
        audio = FLAC(path)
        for key, value in tags.items():
            if key in FLAC_TAGS:
                audio[FLAC_TAGS[key]] = _values(value)
            elif key.startswith(FREEFORM_PREFIX):
                audio[key[len(FREEFORM_PREFIX):]] = _values(value)
            elif key in {"trkn", "disk"} and value:
                number, total = value[0]
                field = "tracknumber" if key == "trkn" else "discnumber"
                audio[field] = [str(number) + (f"/{total}" if total else "")]
            elif key == "covr" and value:
                cover = value[0]
                picture = Picture()
                picture.type = 3
                picture.mime = "image/png" if cover.imageformat == MP4Cover.FORMAT_PNG else "image/jpeg"
                picture.data = bytes(cover)
                # Replace front covers only; preserve other embedded pictures.
                others = [item for item in audio.pictures if item.type != 3]
                audio.clear_pictures()
                for item in [*others, picture]:
                    audio.add_picture(item)
    audio.save()


def download_tags(metadata: dict[str, Any], artwork: Path | None, ffmpeg: str) -> tuple[dict[str, Any], list[str]]:
    """Apply extractor metadata to the final container, keeping input bytes intact."""
    tags: dict[str, Any] = {}
    for key, names in {"©nam": ("track", "title"), "©ART": ("artist", "artists", "creator", "uploader"),
                       "©alb": ("album",), "aART": ("album_artist",),
                       "©day": ("release_date", "upload_date"), "©gen": ("genre",),
                       "©cmt": ("webpage_url", "original_url")}.items():
        for name in names:
            value = metadata.get(name)
            if (isinstance(value, str) or isinstance(value, list)) and value:
                values = _values(value)
                if values:
                    tags[key] = values
                    break
    identifier = str(metadata.get("id") or "")
    extractor = str(metadata.get("extractor_key") or "").casefold()
    if identifier and "youtube" in extractor:
        tags["purl"] = ["https://www.youtube.com/watch?v=" + identifier]
    elif identifier.isdigit() and "soundcloud" in extractor:
        tags["purl"] = ["https://api-v2.soundcloud.com/tracks/" + identifier]
    for key, name in (("trkn", "track_number"), ("disk", "disc_number")):
        if type(metadata.get(name)) is int and metadata[name] > 0:
            tags[key] = [(metadata[name], 0)]
    warnings = []
    if artwork and artwork.is_file() and not artwork.is_symlink() and artwork.stat().st_size < 8 * 1024 * 1024:
        mime = "image/png" if artwork.suffix.casefold() == ".png" else "image/jpeg" if artwork.suffix.casefold() in {".jpg", ".jpeg"} else "image/unknown"
        try:
            tags["covr"] = [_cover(artwork.read_bytes(), mime, ffmpeg)]
        except (ValueError, OSError, subprocess.SubprocessError):
            warnings.append("Downloaded artwork could not be converted; the audio is retained.")
    return tags, warnings


def _values(value: Any) -> list[str]:
    if hasattr(value, "text"):
        value = value.text
    if not isinstance(value, (list, tuple)):
        value = [value]
    return [item.decode("utf-8", errors="replace") if isinstance(item, bytes) else str(item) for item in value if item is not None]


def _cover(data: bytes, mime: str, ffmpeg: str) -> MP4Cover:
    if mime not in {"image/png", "image/jpeg", "image/jpg"}:
        converted = subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-i", "pipe:0", "-frames:v", "1",
                                    "-f", "image2pipe", "-c:v", "png", "pipe:1"], input=data,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if converted.returncode or not converted.stdout:
            raise ValueError("Source artwork could not be converted")
        data, mime = converted.stdout, "image/png"
    return MP4Cover(data, imageformat=MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG)


def read_mp4_metadata(path: Path, ffmpeg: str) -> tuple[dict[str, Any], list[str]]:
    if path.suffix.casefold() in {".m4a", ".mp4", ".m4b"}:
        return dict(MP4(path).tags or {}), []
    audio = File(path)
    if audio is None:
        return {}, []
    original = audio.tags or {}
    result: dict[str, Any] = {}
    if path.suffix.casefold() == ".flac":
        # Keep app processing records and Spotify identity portable across formats.
        mapped = set(FLAC_TAGS.values()) | {"tracknumber", "discnumber", "metadata_block_picture"}
        for key, values in original.items():
            if key.casefold() not in mapped:
                result[FREEFORM_PREFIX + key.upper()] = [value.encode("utf-8") for value in values]
    mappings = {
        "©nam": ("title", "TIT2"), "©ART": ("artist", "TPE1"),
        "aART": ("albumartist", "album_artist", "TPE2"), "©alb": ("album", "TALB"),
        "©day": ("date", "year", "TDRC"), "©gen": ("genre", "TCON"),
        "©wrt": ("composer", "TCOM"), "cprt": ("copyright", "TCOP"),
        "©cmt": ("comment", "description"), "purl": ("purl", "website", "url"),
        "©grp": ("grouping",), "©lyr": ("lyrics",), "desc": ("description",),
    }
    for target, candidates in mappings.items():
        for key in candidates:
            if key in original:
                values = _values(original[key])
                if values:
                    result[target] = values
                    break
    if original.get("bpm"):
        try:
            result["tmpo"] = [int(float(_values(original["bpm"])[0]))]
        except (ValueError, IndexError):
            pass
    if hasattr(original, "getall"):
        comments = original.getall("COMM")
        if comments:
            result["©cmt"] = [value for comment in comments for value in _values(comment)]
    for target, candidates in {"trkn": ("tracknumber", "TRCK"), "disk": ("discnumber", "TPOS")}.items():
        for key in candidates:
            if key in original:
                try:
                    numbers = _values(original[key])[0].split("/")
                    result[target] = [(int(numbers[0]), int(numbers[1]) if len(numbers) > 1 else 0)]
                except (ValueError, IndexError):
                    pass
                break
    pictures = list(getattr(audio, "pictures", []))
    warnings = []
    for value in original.get("metadata_block_picture", []):
        try:
            pictures.append(Picture(base64.b64decode(value)))
        except (ValueError, TypeError, MutagenError):
            warnings.append("Some source artwork could not be read; it remains in the original download.")
    if hasattr(original, "getall"):
        pictures.extend(original.getall("APIC"))
    for picture in sorted(pictures, key=lambda item: getattr(item, "type", 0) != 3):
        try:
            result["covr"] = [_cover(picture.data, picture.mime, ffmpeg)]
            break
        except (ValueError, OSError, subprocess.SubprocessError):
            warnings.append("Source artwork could not be converted.")
    return result, warnings


def remove_playback_gain(path: Path) -> None:
    """A standardized file must not apply inherited player gain a second time."""
    audio = File(path)
    if audio is None or audio.tags is None:
        return
    changed = False
    for key in list(audio.tags.keys()):
        if any(token in key.casefold() for token in ("replaygain", "itunnorm", "r128_track_gain", "r128_album_gain")):
            del audio[key]
            changed = True
    if changed:
        audio.save()
