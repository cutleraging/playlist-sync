"""Small platform boundary shared by the Windows host and portable runner."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, urlsplit


RESERVED_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    f"{prefix}{number}" for prefix in ("COM", "LPT") for number in "123456789¹²³"
}


def validate_name(name: str) -> str:
    if not isinstance(name, str) or not name or len(name) > 80:
        raise ValueError("Use a folder name between 1 and 80 characters.")
    if name != name.strip() or name.endswith(".") or name.startswith("."):
        raise ValueError("Folder names cannot start with a dot or end with a dot or space.")
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.split(".")[0].rstrip(" ").upper() in RESERVED_NAMES:
        raise ValueError("Choose a Windows-compatible folder name without reserved characters or device names.")
    if name.casefold() in {"logs", "code", "rekordbox"}:
        raise ValueError("Choose another folder name; this name is used for app data.")
    return name


def default_folder_name(title: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", unicodedata.normalize("NFC", title))
    name = " ".join(name.split()).strip(" .-")[:80]
    while len(name.encode("utf-8")) > 180:
        name = name[:-1]
    name = name or "Playlist"
    if name.split(".")[0].rstrip(" ").upper() in RESERVED_NAMES or name.casefold() in {"logs", "code", "rekordbox"}:
        name = "Playlist - " + name
    name = name[:80]
    while len(name.encode("utf-8")) > 180:
        name = name[:-1]
    return validate_name(name)


def detect_service(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.username or parts.password or parts.port:
        raise ValueError("Use a full HTTPS playlist link from SoundCloud or YouTube.")
    host = (parts.hostname or "").lower()
    if host in {"open.spotify.com", "www.open.spotify.com"}:
        from spotify_playlist import canonical_playlist_url
        canonical_playlist_url(url)
        return "Spotify"
    if host in {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}:
        if parts.path != "/playlist" or not parse_qs(parts.query).get("list", [""])[0]:
            raise ValueError("Use a YouTube playlist link containing a list ID.")
        return "YouTube Music" if host == "music.youtube.com" else "YouTube"
    if host in {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"}:
        components = parts.path.strip("/").split("/")
        if len(components) == 3 and components[1] == "sets" and all(components):
            return "SoundCloud"
    raise ValueError("Use a Spotify, SoundCloud, YouTube, or YouTube Music playlist link.")


def playlist_directory(library: Path, name: str) -> Path:
    if os.name != "nt" and os.environ.get("APP_LIBRARY_JOB") == "1":
        # Existing Mac playlist folders may contain characters Windows forbids.
        # Preserve their paths while retaining native separator/traversal checks.
        if not name or name in {".", ".."} or re.search(r'[/\\\x00-\x1f]', name):
            raise ValueError("Choose a playlist folder name without separators or control characters.")
    else:
        validate_name(name)
    destination = library / name
    # Symlinks/junctions must never redirect a configured playlist out of its library.
    if destination.is_symlink() or destination.resolve().parent != library.resolve():
        raise ValueError("The playlist folder must be directly inside the music folder.")
    return destination


def archive_name(playlist: dict[str, Any]) -> str:
    identity = "\0".join(str(playlist[key]).casefold() if key == "name" else str(playlist[key])
                          for key in ("service", "name", "url"))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest() + ".txt"


def library_state(support: Path, library: Path) -> Path:
    identity = os.path.normcase(str(library.resolve()))
    return support / "libraries" / hashlib.sha256(identity.encode("utf-8")).hexdigest()


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def merge_archives(destination: Path, *sources: Path) -> None:
    lines: set[str] = set()
    for path in (destination, *sources):
        if path.is_file():
            lines.update(line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".tmp")
    temporary.write_text("".join(line + "\n" for line in sorted(lines)), encoding="utf-8")
    temporary.replace(destination)


def subprocess_options() -> dict[str, Any]:
    # The worker has console semantics for pipes but never flashes a console window.
    return {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}


@contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    """An OS-held lock releases after crashes; never delete a live lock's inode."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError("Playlist Sync is already using this profile or music folder.") from error
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
