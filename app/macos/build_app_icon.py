#!/usr/bin/env python3
"""Build a macOS ICNS file from the generated 1024-pixel Playlist Sync icon."""

from __future__ import annotations

import argparse
import struct
import subprocess
import tempfile
from pathlib import Path


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def png_dimensions(data: bytes, label: str) -> tuple[int, int]:
    if len(data) < 24 or data[:8] != PNG_SIGNATURE or data[12:16] != b"IHDR":
        raise ValueError(f"Not a valid PNG image: {label}")
    return struct.unpack(">II", data[16:24])


def resized_png(source: Path, size: int, directory: Path) -> bytes:
    destination = directory / f"icon-{size}.png"
    command = [
        "/usr/bin/sips",
        "-s",
        "format",
        "png",
        "-z",
        str(size),
        str(size),
        str(source),
        "--out",
        str(destination),
    ]
    subprocess.run(
        command,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    data = destination.read_bytes()
    if png_dimensions(data, str(destination)) != (size, size):
        raise ValueError(f"Unexpected resized icon dimensions for {size}px")
    return data


def create_icns(source: Path, destination: Path, renderer: Path | None = None) -> None:
    source_data = source.read_bytes()
    if png_dimensions(source_data, str(source)) != (1024, 1024):
        raise ValueError("The source app icon must be a 1024 by 1024 PNG.")

    with tempfile.TemporaryDirectory(prefix="playlist-sync-icon-") as temporary_directory:
        directory = Path(temporary_directory)
        iconset = directory / "PlaylistSync.iconset"
        iconset.mkdir()
        for base in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                size = base * scale
                output = iconset / f"icon_{base}x{base}{'@2x' if scale == 2 else ''}.png"
                if renderer is not None and base <= 32:
                    subprocess.run([str(renderer), "--small", str(size), str(output)], check=True)
                else:
                    output.write_bytes(source_data if size == 1024 else resized_png(source, size, directory))
                if png_dimensions(output.read_bytes(), str(output)) != (size, size):
                    raise ValueError("Unexpected app icon dimensions")
        destination.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["/usr/bin/iconutil", "--convert", "icns", "--output", str(destination), str(iconset)], check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_png", type=Path)
    parser.add_argument("output_icns", type=Path)
    parser.add_argument("--renderer", type=Path)
    arguments = parser.parse_args()
    create_icns(arguments.source_png, arguments.output_icns, arguments.renderer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
