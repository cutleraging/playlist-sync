"""Read-only build preflights and an explicit package-resource allowlist."""

from __future__ import annotations

import argparse
import sys
import sysconfig
from pathlib import Path
from typing import Sequence


WEB_FILES = ("index.html", "app.js", "styles.css")
RUNTIME_FILES = ("ffmpeg.exe", "ffprobe.exe", "qjs.exe", "runtime-lock.json", "runtime-manifest.json",
                 "FFmpeg-LICENSE.txt", "FFmpeg-README.txt", "QuickJS-LICENSE.txt")
SUPPORTED_PYTHON_VERSIONS = {(3, 12), (3, 13)}
EXPECTED_PACKAGER_PLATFORM = "Windows-64bit-intel"


def validate_python(version: Sequence[int], implementation: str, target_platform: str,
                    free_threaded: bool = False) -> None:
    # Gate the interpreter ABI, not the physical CPU: x64 Python on Windows 11
    # ARM64 under emulation remains an x64 build process. Native ARM64 Python
    # would select different wheels/bootloaders and is not this package target.
    if (tuple(version[:2]) not in SUPPORTED_PYTHON_VERSIONS or implementation != "cpython"
            or target_platform != "win-amd64" or free_threaded):
        raise ValueError("Use standard GIL-enabled CPython 3.12 or 3.13 for Windows x64 (win-amd64). ARM64, 32-bit, and free-threaded interpreters are not this package target.")


def validate_packager(target_platform: str) -> None:
    if target_platform != EXPECTED_PACKAGER_PLATFORM:
        raise ValueError(f"PyInstaller selected {target_platform}; this package requires {EXPECTED_PACKAGER_PLATFORM}. Stop and inspect the interpreter/bootloader instead of mixing architectures.")


def package_data(root: Path, runtime: Path) -> list[tuple[str, str]]:
    """Never copy a whole source/runtime directory or Finder metadata into a ZIP."""
    result: list[tuple[str, str]] = []
    for directory, names, destination in ((root / "app/web", WEB_FILES, "web"),
                                           (runtime, RUNTIME_FILES, "runtime")):
        for name in names:
            source = directory / name
            if not source.is_file() or source.is_symlink():
                raise ValueError(f"Missing or redirected package input: {source}")
            result.append((str(source), destination))
    docs = runtime / "ffmpeg-doc"
    if not docs.is_dir() or docs.is_symlink():
        raise ValueError("The staged runtime must include its ffmpeg-doc directory.")
    for source in sorted(docs.rglob("*")):
        relative = source.relative_to(docs)
        if any(part.startswith("._") or part == ".DS_Store" for part in relative.parts):
            continue
        if source.is_symlink():
            raise ValueError(f"Redirected documentation input: {source}")
        if source.is_file():
            result.append((str(source), str(Path("runtime/ffmpeg-doc") / relative.parent)))
    return result


def python_license_data(prefix: Path) -> list[tuple[str, str]]:
    # The embedded interpreter is redistributed too; do not assume its license
    # is included by a library's dist-info or by PyInstaller's bootloader.
    for name in ("LICENSE.txt", "LICENSE"):
        source = prefix / name
        if source.is_file() and not source.is_symlink():
            return [(str(source), "licenses/Python")]
    raise ValueError("The selected Python distribution is missing its LICENSE.txt/LICENSE; include its matching PSF license before packaging.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-python", action="store_true", required=True)
    parser.add_argument("--check-packager", action="store_true")
    args = parser.parse_args()
    validate_python(sys.version_info, sys.implementation.name, sysconfig.get_platform(),
                    bool(sysconfig.get_config_var("Py_GIL_DISABLED")))
    print("PASS: standard CPython 3.12/3.13 Windows x64 build interpreter")
    if args.check_packager:
        import PyInstaller
        validate_packager(PyInstaller.PLATFORM)
        print(f"PASS: PyInstaller bootloader target {PyInstaller.PLATFORM}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(2)
