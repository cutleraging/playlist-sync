from __future__ import annotations

import json
import contextlib
import io
import os
import shutil
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "app/windows"))
import verify_package
import package_zip


def write_pe(path: Path, architecture=0x8664):
    data = bytearray(512)
    data[:2] = b"MZ"
    data[0x3C:0x40] = struct.pack("<I", 0x80)
    data[0x80:0x86] = b"PE\0\0" + struct.pack("<H", architecture)
    path.write_bytes(data)


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        for relative in ("Playlist Sync.exe", "playlist-sync-worker.exe", "README.txt", "THIRD-PARTY.md", "build-requirements.txt",
                         "_internal/web/index.html", "_internal/web/app.js", "_internal/web/styles.css",
                         "_internal/runtime/ffmpeg.exe", "_internal/runtime/ffprobe.exe", "_internal/runtime/qjs.exe",
                         "_internal/runtime/FFmpeg-LICENSE.txt", "_internal/runtime/QuickJS-LICENSE.txt", "_internal/licenses/Python/LICENSE.txt"):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix == ".exe": write_pe(path)
            else: path.write_text("fixture", encoding="utf-8")
        import hashlib
        lock = dict(quickjs=dict(sha256=hashlib.sha256((self.root / "_internal/runtime/qjs.exe").read_bytes()).hexdigest()))
        (self.root / "_internal/runtime/runtime-lock.json").write_text(json.dumps(lock), encoding="utf-8")
        manifest = {name: hashlib.sha256((self.root / "_internal/runtime" / name).read_bytes()).hexdigest()
                    for name in ("ffmpeg.exe", "ffprobe.exe", "qjs.exe")}
        (self.root / "_internal/runtime/runtime-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    def test_structure_does_not_claim_windows_runtime_or_gui_coverage(self):
        report = verify_package.inspect(self.root)
        self.assertEqual(report["structure"], "passed")
        self.assertEqual(report["offline_tools"], "not run")
        self.assertEqual(report["gui"], "not tested")

    def test_zip_verification_accepts_a_noncanonical_temporary_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            archive = directory / "package.zip"
            with zipfile.ZipFile(archive, "w") as output:
                for path in self.root.rglob("*"):
                    if path.is_file():
                        output.write(path, "Playlist Sync/" + path.relative_to(self.root).as_posix())
            destination = directory / "extracted"
            (destination / "child").mkdir(parents=True)
            alias = destination / "child" / ".."
            with patch.object(sys, "argv", ["verify_package.py", "--zip", str(archive)]), \
                 patch.object(verify_package.tempfile, "TemporaryDirectory", return_value=contextlib.nullcontext(str(alias))), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(verify_package.main(), 0)

    def test_zip_verification_with_a_real_temporary_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "package.zip"
            with zipfile.ZipFile(archive, "w") as output:
                for path in self.root.rglob("*"):
                    if path.is_file():
                        output.write(path, "Playlist Sync/" + path.relative_to(self.root).as_posix())
            with patch.object(sys, "argv", ["verify_package.py", "--zip", str(archive)]), \
                 contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(verify_package.main(), 0)

    def test_zip_verification_still_rejects_parent_traversal(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            archive = directory / "unsafe.zip"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr("../escape.txt", "must not escape")
            destination = directory / "extracted"
            destination.mkdir()
            with patch.object(sys, "argv", ["verify_package.py", "--zip", str(archive)]), \
                 patch.object(verify_package.tempfile, "TemporaryDirectory", return_value=contextlib.nullcontext(str(destination))):
                with self.assertRaisesRegex(ValueError, "Unsafe ZIP member"):
                    verify_package.main()
            self.assertFalse((directory / "escape.txt").exists())

    def test_portable_zip_roundtrip_preserves_unicode_and_spaces(self):
        relative = Path("_internal") / "space and é" / "resource.txt"
        source = self.root / relative
        source.parent.mkdir()
        source.write_text("archive fixture", encoding="utf-8")
        with tempfile.TemporaryDirectory() as temporary:
            destination = Path(temporary) / "app.zip"
            package_zip.create_archive(self.root, destination)
            with zipfile.ZipFile(destination) as archive:
                names = archive.namelist()
                self.assertTrue(all("\\" not in name and not name.startswith("/") for name in names))
                self.assertEqual(archive.read(self.root.name + "/" + relative.as_posix()).decode("utf-8"), "archive fixture")
                extracted = Path(temporary) / "extracted"
                archive.extractall(extracted)
            self.assertEqual(verify_package.inspect(extracted / self.root.name)["structure"], "passed")

    def test_zip_destination_cannot_be_inside_its_package(self):
        with self.assertRaisesRegex(ValueError, "outside"):
            package_zip.create_archive(self.root, self.root / "recursive.zip")

    @unittest.skipUnless(os.name == "nt", "requires Windows open-file deletion semantics")
    def test_zip_verification_reports_a_locked_temporary_file_without_failing(self):
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "package.zip"
            with zipfile.ZipFile(archive, "w") as output:
                for path in self.root.rglob("*"):
                    if path.is_file():
                        output.write(path, "Playlist Sync/" + path.relative_to(self.root).as_posix())
            original = verify_package.inspect
            opened = {}
            def inspect_then_hold(directory, run_tools):
                report = original(directory, run_tools)
                opened["root"] = directory.parent
                opened["handle"] = (directory / "_internal/runtime/ffmpeg.exe").open("rb")
                return report
            captured = io.StringIO()
            try:
                with patch.object(sys, "argv", ["verify_package.py", "--zip", str(archive)]), \
                     patch.object(verify_package, "inspect", side_effect=inspect_then_hold), \
                     contextlib.redirect_stdout(captured):
                    self.assertEqual(verify_package.main(), 0)
                report = json.loads(captured.getvalue())
                self.assertEqual(report["structure"], "passed")
                self.assertEqual(report["temporary_cleanup"], "retained files")
            finally:
                if "handle" in opened:
                    opened["handle"].close()
                    shutil.rmtree(opened["root"])

    def test_rejects_wrong_architecture_and_missing_runtime(self):
        write_pe(self.root / "Playlist Sync.exe", 0xAA64)
        with self.assertRaisesRegex(ValueError, "x64"):
            verify_package.inspect(self.root)
        write_pe(self.root / "Playlist Sync.exe")
        (self.root / "_internal/runtime/ffprobe.exe").unlink()
        with self.assertRaises(OSError):
            verify_package.inspect(self.root)

    def test_rejects_private_state_and_appledouble_sidecars(self):
        for filename in ("accounts.bin", "settings.json", "._README.txt", "song.m4a"):
            with self.subTest(filename=filename):
                path = self.root / filename
                path.write_bytes(b"fixture")
                with self.assertRaisesRegex(ValueError, "Private state"):
                    verify_package.inspect(self.root)
                path.unlink()

    def test_rejects_changed_quickjs_checksum(self):
        (self.root / "_internal/runtime/qjs.exe").write_bytes((self.root / "_internal/runtime/qjs.exe").read_bytes() + b"changed")
        with self.assertRaisesRegex(ValueError, "qjs.exe"):
            verify_package.inspect(self.root)

    def test_rejects_a_package_without_its_embedded_python_license(self):
        (self.root / "_internal/licenses/Python/LICENSE.txt").unlink()
        with self.assertRaisesRegex(ValueError, "Python license"):
            verify_package.inspect(self.root)

    @unittest.skipIf(os.name == "nt", "This probe checks refusal to execute Windows binaries on a Mac/Linux host")
    def test_refuses_runtime_probes_off_windows(self):
        with self.assertRaisesRegex(RuntimeError, "Windows is required"):
            verify_package.inspect(self.root, run_tools=True)


if __name__ == "__main__":
    unittest.main()
