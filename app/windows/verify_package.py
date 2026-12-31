"""Inspect a Windows package on any host; execute its probes only on Windows."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


def pe_architecture(path: Path) -> int:
    with path.open("rb") as handle:
        if handle.read(2) != b"MZ":
            raise ValueError(f"Not a Windows executable: {path.name}")
        handle.seek(0x3C)
        offset = struct.unpack("<I", handle.read(4))[0]
        handle.seek(offset)
        if handle.read(4) != b"PE\0\0":
            raise ValueError(f"Invalid PE header: {path.name}")
        return struct.unpack("<H", handle.read(2))[0]


def inspect(directory: Path, run_tools: bool = False) -> dict:
    required = ["Playlist Sync.exe", "playlist-sync-worker.exe", "README.txt", "THIRD-PARTY.md",
                "build-requirements.txt", "_internal/web/index.html", "_internal/web/app.js",
                "_internal/web/styles.css", "_internal/runtime/runtime-lock.json", "_internal/runtime/runtime-manifest.json",
                "_internal/runtime/FFmpeg-LICENSE.txt", "_internal/runtime/QuickJS-LICENSE.txt"]
    executables = [directory / "Playlist Sync.exe", directory / "playlist-sync-worker.exe"] + [
        directory / "_internal" / "runtime" / name for name in ("ffmpeg.exe", "ffprobe.exe", "qjs.exe")]
    for relative in required:
        if not (directory / relative).is_file():
            raise ValueError(f"Package is missing {relative}")
    if not any((directory / "_internal/licenses/Python" / name).is_file() for name in ("LICENSE.txt", "LICENSE")):
        raise ValueError("Package is missing the embedded Python license.")
    for path in executables:
        if pe_architecture(path) != 0x8664:
            raise ValueError(f"Expected an x64 PE executable: {path.name}")
    forbidden = {"settings.json", "accounts.bin", "job.json", ".ds_store", "playlists.tsv"}
    for path in directory.rglob("*"):
        if path.name.lower() in forbidden or path.name.startswith("._") or path.suffix.lower() in {".m4a", ".flac", ".mp3", ".cookies"}:
            raise ValueError(f"Private state or unrelated file in package: {path.name}")
    lock = json.loads((directory / "_internal/runtime/runtime-lock.json").read_text(encoding="utf-8"))
    manifest = json.loads((directory / "_internal/runtime/runtime-manifest.json").read_text(encoding="utf-8-sig"))
    for path in executables[2:]:
        if hashlib.sha256(path.read_bytes()).hexdigest() != manifest.get(path.name):
            raise ValueError(f"Bundled tool differs from its verified staging manifest: {path.name}")
    if hashlib.sha256(executables[-1].read_bytes()).hexdigest() != lock["quickjs"]["sha256"]:
        raise ValueError("Bundled QuickJS does not match the pinned release.")
    report = dict(architecture="x64", structure="passed", offline_tools="not run", gui="not tested", services="not tested")
    if run_tools:
        if os.name != "nt":
            raise RuntimeError("Windows is required to execute the package probes.")
        for command in ([str(executables[1]), "--self-test"], [str(executables[1]), "--version"],
                        [str(executables[2]), "-version"], [str(executables[3]), "-version"],
                        [str(executables[4]), "-e", "if (1+1 !== 2) throw Error('probe')"]):
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
            if result.returncode:
                raise RuntimeError(f"Offline tool probe failed: {Path(command[0]).name}")
        # Verify PNG conversion and actual AAC output; this caught a Mac packaging regression.
        with tempfile.TemporaryDirectory(prefix="playlist-sync-media-check-") as temporary:
            output = Path(temporary) / "probe.m4a"
            command = [str(executables[2]), "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=0.1",
                       "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "256k", str(output)]
            subprocess.run(command, check=True, capture_output=True, timeout=30)
            probe = subprocess.run([str(executables[3]), "-v", "error", "-show_streams", "-of", "json", str(output)],
                                   check=True, capture_output=True, timeout=30)
            stream = json.loads(probe.stdout)["streams"][0]
            if stream["codec_name"] != "aac" or stream.get("profile") != "LC":
                raise RuntimeError("Packaged FFmpeg did not produce AAC-LC.")
            # Exercise the frozen worker and its nested PCM process, not just
            # the codec. The only input is the generated tone above.
            before = hashlib.sha256(output.read_bytes()).digest()
            job = Path(temporary) / "job.json"
            job.write_text(json.dumps(dict(mode="audioQC", library=temporary,
                state=str(Path(temporary) / "state"), stop=str(Path(temporary) / "stop"),
                playlists=[], qc=dict(operation="scanFolder"))), encoding="utf-8")
            scan = subprocess.run([str(executables[1]), "--audio-qc", "--job", str(job)],
                env=dict(os.environ, FFMPEG_LOCATION=str(executables[2].parent)),
                capture_output=True, encoding="utf-8", timeout=90, check=True)
            events = [json.loads(line.split("\t", 1)[1]) for line in scan.stdout.splitlines()
                      if line.startswith("APP_EVENT\t")]
            entries = [item for event in events if event.get("event") == "audioQC"
                       for item in event.get("report", {}).get("entries", [])]
            if (len(entries) != 1 or entries[0].get("outputStatus") != "scanned"
                    or hashlib.sha256(output.read_bytes()).digest() != before):
                raise RuntimeError("Packaged audio QC did not scan the AAC fixture read-only.")
            report["audio_qc"] = "passed on Windows"
            lossless = Path(temporary) / "probe.flac"
            subprocess.run([str(executables[2]), "-v", "error", "-f", "lavfi", "-i",
                            "sine=frequency=440:duration=0.1", "-c:a", "flac", "-sample_fmt", "s32",
                            "-bits_per_raw_sample", "24", str(lossless)], check=True, capture_output=True, timeout=30)
            probe = subprocess.run([str(executables[3]), "-v", "error", "-show_streams", "-of", "json", str(lossless)],
                                   check=True, capture_output=True, timeout=30)
            stream = json.loads(probe.stdout)["streams"][0]
            if stream["codec_name"] != "flac" or int(stream.get("bits_per_raw_sample", 0)) != 24:
                raise RuntimeError("Packaged FFmpeg did not produce 24-bit FLAC.")
            subprocess.run([str(executables[2]), "-v", "error", "-i", str(lossless), "-f", "null", "-"],
                           check=True, capture_output=True, timeout=30)
            subprocess.run([str(executables[2]), "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=16x16",
                            "-frames:v", "1", str(Path(temporary) / "probe.png")], check=True, capture_output=True, timeout=30)
        report["offline_tools"] = "passed on Windows"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--directory", type=Path)
    source.add_argument("--zip", type=Path)
    parser.add_argument("--run-tools", action="store_true", help="explicitly execute offline probes; requires Windows")
    args = parser.parse_args()
    if args.zip:
        # Windows may retain a lock on an executable after a probe exits. Keep
        # any such temporary files rather than turn successful verification
        # into a cleanup failure. Inspection and probe errors still propagate.
        cleanup_options = {"ignore_cleanup_errors": True} if os.name == "nt" else {}
        with tempfile.TemporaryDirectory(prefix="playlist-sync-package-check-", **cleanup_options) as temporary:
            # Resolve the root too: Windows TEMP can contain an 8.3 user alias,
            # and macOS temporary paths can traverse a filesystem symlink.
            root = Path(temporary).resolve()
            with zipfile.ZipFile(args.zip) as archive:
                if archive.testzip():
                    raise ValueError("ZIP integrity check failed.")
                for member in archive.infolist():
                    if (root / member.filename).resolve().is_relative_to(root) is False:
                        raise ValueError("Unsafe ZIP member path.")
                archive.extractall(root)
            report = inspect(root / "Playlist Sync", args.run_tools)
        report["temporary_cleanup"] = "retained files" if root.exists() else "removed"
    else:
        report = inspect(args.directory, args.run_tools)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
