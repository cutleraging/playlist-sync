"""Create a portable ZIP from an already verified Windows app directory."""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path


def create_archive(directory: Path, destination: Path) -> None:
    directory = directory.resolve(strict=True)
    destination = destination.resolve()
    if not directory.is_dir() or destination.is_relative_to(directory):
        raise ValueError("Choose an app directory and a ZIP destination outside it.")
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(directory.rglob("*")):
            if path.is_symlink():
                raise ValueError(f"Redirected package member: {path.name}")
            if path.is_file():
                # PowerShell 5 Compress-Archive emits backslashes. ZIP member
                # paths need forward slashes to extract on every supported host.
                name = directory.name + "/" + path.relative_to(directory).as_posix()
                archive.write(path, name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    create_archive(args.directory, args.destination)


if __name__ == "__main__":
    main()
