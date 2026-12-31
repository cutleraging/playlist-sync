from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build_support


class BuildSupportTests(unittest.TestCase):
    def test_embedded_python_license_is_required_and_explicitly_collected(self):
        with tempfile.TemporaryDirectory() as temporary:
            prefix = Path(temporary)
            with self.assertRaises(ValueError):
                build_support.python_license_data(prefix)
            (prefix / "LICENSE.txt").write_text("PSF license fixture", encoding="utf-8")
            self.assertEqual(build_support.python_license_data(prefix), [(str(prefix / "LICENSE.txt"), "licenses/Python")])

    def test_accepts_only_the_requested_windows_x64_interpreter(self):
        build_support.validate_python((3, 12, 10), "cpython", "win-amd64")
        build_support.validate_python((3, 13, 16), "cpython", "win-amd64")
        for version, implementation, platform in (
            ((3, 12, 10), "cpython", "win-arm64"),
            ((3, 13, 16), "cpython", "win-arm64"),
            ((3, 12, 10), "cpython", "win32"),
            ((3, 12, 10), "cpython", "macosx-11.0-arm64"),
            ((3, 14, 0), "cpython", "win-amd64"),
            ((3, 12, 0), "pypy", "win-amd64"),
        ):
            with self.subTest(platform=platform, version=version), self.assertRaises(ValueError):
                build_support.validate_python(version, implementation, platform)

    def test_free_threaded_python_is_not_silently_accepted_as_the_standard_abi(self):
        with self.assertRaises(ValueError):
            build_support.validate_python((3, 13, 16), "cpython", "win-amd64", free_threaded=True)

    def test_x64_packager_target_must_match_even_on_an_arm64_windows_host(self):
        build_support.validate_packager("Windows-64bit-intel")
        for target in ("Windows-64bit-arm", "Windows-32bit-intel", "Darwin-64bit"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                build_support.validate_packager(target)

    def test_resource_allowlist_omits_mac_sidecars_and_unrelated_runtime_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            web, runtime = root / "app/web", root / "runtime"
            web.mkdir(parents=True)
            runtime.mkdir()
            for directory, names in ((web, build_support.WEB_FILES), (runtime, build_support.RUNTIME_FILES)):
                for name in names:
                    (directory / name).write_text("fixture", encoding="utf-8")
                    (directory / ("._" + name)).write_text("Finder metadata", encoding="utf-8")
                (directory / ".DS_Store").write_bytes(b"metadata")
            (runtime / "unrelated-cookies.txt").write_text("must not be copied", encoding="utf-8")
            docs = runtime / "ffmpeg-doc"
            docs.mkdir()
            (docs / "manual.html").write_text("documentation", encoding="utf-8")
            (docs / "._manual.html").write_bytes(b"metadata")
            result = build_support.package_data(root, runtime)
            names = {Path(source).name for source, destination in result}
            self.assertEqual(names, set(build_support.WEB_FILES + build_support.RUNTIME_FILES + ("manual.html",)))
            self.assertTrue(all(not Path(source).name.startswith("._") for source, destination in result))
            (runtime / "QuickJS-LICENSE.txt").unlink()
            with self.assertRaises(ValueError):
                build_support.package_data(root, runtime)


if __name__ == "__main__":
    unittest.main()
