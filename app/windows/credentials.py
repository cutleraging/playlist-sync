"""Protect imported cookie exports with current-user Windows DPAPI."""

from __future__ import annotations

import ctypes
import json
import os
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Iterator


class DataBlob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_ulong), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def filter_cookies(text: str, service: str) -> str:
    if service not in {"youtube", "soundcloud"}:
        raise ValueError("Choose YouTube or SoundCloud.")
    if not text.startswith(("# Netscape HTTP Cookie File", "# HTTP Cookie File")):
        raise ValueError("Choose a Netscape-format cookies.txt export.")
    allowed = ("soundcloud.com",) if service == "soundcloud" else ("youtube.com", "google.com", "youtu.be")
    rows = ["# Netscape HTTP Cookie File"]
    for line in text.splitlines():
        if not line or (line.startswith("#") and not line.startswith("#HttpOnly_")):
            continue
        fields = line.split("\t")
        if len(fields) != 7 or not fields[4].lstrip("-").isdigit():
            continue
        domain = fields[0].removeprefix("#HttpOnly_").strip(".").lower()
        if any(domain == host or domain.endswith("." + host) for host in allowed):
            rows.append(line)
    if len(rows) == 1:
        raise ValueError("This export contains no cookies for the selected service. Export again while signed in.")
    return "\n".join(rows) + "\n"


def protect(value: bytes, decrypt: bool = False) -> bytes:
    if os.name != "nt":
        raise RuntimeError("Account storage requires Windows DPAPI.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    buffer = ctypes.create_string_buffer(value)
    source = DataBlob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = DataBlob()
    function = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    function.argtypes = [ctypes.POINTER(DataBlob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(DataBlob)]
    function.restype = ctypes.c_int
    # CRYPTPROTECT_UI_FORBIDDEN; no machine-wide flag, so only this user can decrypt.
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel32.LocalFree(output.data)


def load(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    value = json.loads(protect(path.read_bytes(), decrypt=True).decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("The saved account file is unreadable. Import cookies again.")
    return value


def save(path: Path, accounts: dict[str, str]) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(protect(json.dumps(accounts).encode("utf-8")))
    temporary.replace(path)


@contextmanager
def environment(path: Path, parent: dict[str, str]) -> Iterator[dict[str, str]]:
    accounts = load(path)
    with TemporaryDirectory(prefix="playlist-sync-cookies-") as directory:
        # TemporaryDirectory inherits the current user's private Windows temp ACL.
        result = dict(parent)
        for service in ("youtube", "soundcloud"):
            prefix = service.upper()
            result[prefix + "_COOKIE_BROWSER"] = ""
            result.pop(prefix + "_COOKIE_FILE", None)
            if accounts.get(service):
                cookie_path = Path(directory) / (service + ".txt")
                cookie_path.write_text(accounts[service], encoding="utf-8")
                result[prefix + "_COOKIE_FILE"] = str(cookie_path)
        yield result
