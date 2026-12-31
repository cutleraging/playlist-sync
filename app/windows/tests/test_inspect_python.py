from __future__ import annotations

import json
import subprocess
import sys
import unittest
from pathlib import Path


class InterpreterInventoryTests(unittest.TestCase):
    def test_report_identifies_actual_host_without_claiming_a_windows_build(self):
        script = Path(__file__).resolve().parents[1] / "inspect_python.py"
        result = subprocess.run([sys.executable, "-I", "-B", str(script)], capture_output=True,
                                text=True, encoding="utf-8", check=True)
        report = json.loads(result.stdout)
        self.assertEqual(report["implementation"], sys.implementation.name)
        self.assertEqual(report["version"], sys.version.split()[0])
        self.assertIn("platform", report)
        self.assertIsInstance(report["freeThreaded"], bool)
        self.assertIn("pyinstaller", report["packages"])
        self.assertIn("pythonnet", report["packages"])
        self.assertNotIn("buildSucceeded", report)


if __name__ == "__main__":
    unittest.main()
