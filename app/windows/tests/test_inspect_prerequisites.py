"""Native inventory smoke tests; explicitly skipped on non-Windows hosts."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path


@unittest.skipUnless(sys.platform == "win32", "requires Windows registry and PowerShell")
class PrerequisiteInventoryTests(unittest.TestCase):
    def test_inventory_reports_each_registry_view_even_when_keys_are_missing(self):
        shell = shutil.which("powershell.exe")
        self.assertIsNotNone(shell, "Windows PowerShell must be available")
        script = Path(__file__).resolve().parents[1] / "inspect-prerequisites.ps1"
        result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-File", str(script)],
                                capture_output=True, text=True, check=True, timeout=45)
        report = json.loads(result.stdout)
        for field, count in (("frameworkRegistry", 2), ("webview2Registry", 4)):
            rows = report[field]
            self.assertEqual(len(rows), count)
            self.assertEqual({r["view"] for r in rows}, {"Registry32", "Registry64"})
            for row in rows:
                self.assertIn(row["status"], {"found", "missingKey", "missingValue", "readError"})
                if row["status"] == "readError":
                    self.assertTrue(row["error"])
        self.assertIsNone(report["selectedPython"])
        self.assertIn(report["pythonFileScanStatus"],
                      {"candidatesListed", "noFilesInStandardLocations", "readError"})

    def test_manual_probe_always_prints_labels_and_completion(self):
        script = Path(__file__).resolve().parents[1] / "inspect-prerequisites-manual.ps1"
        result = subprocess.run([shutil.which("powershell.exe"), "-NoProfile", "-NonInteractive",
                                 "-File", str(script)], capture_output=True, text=True,
                                check=True, timeout=45)
        for label in ("PYTHON registry", "WEBVIEW2", ".NET 4 Full"):
            self.assertIn(label, result.stdout)
        self.assertIn("64-bit view", result.stdout)
        self.assertIn("32-bit view", result.stdout)
        self.assertIn("=== END: read-only inventory", result.stdout)


if __name__ == "__main__":
    unittest.main()
