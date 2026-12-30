"""Exercise the public inspect command on real ZIP files, before replay starts."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
import warnings
import zipfile


class ReportZipTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "report.zip"
        self.log = "logs/live/run/game1/decisions.jsonl"

    def rejected(self, message):
        result = subprocess.run(
            [sys.executable, "-m", "tools.problem_report", "inspect", str(self.path), "--game", "1"],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn(message, result.stderr)

    def test_duplicate_log(self):
        with zipfile.ZipFile(self.path, "w") as archive, warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            archive.writestr(self.log, "{}")
            archive.writestr(self.log, "[]")
        self.rejected("duplicate ZIP member")

    def test_total_uncompressed_size(self):
        with zipfile.ZipFile(self.path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            archive.writestr(self.log, "{}")
            chunk = bytes(1024**2)
            for name in ("a", "b"):
                with archive.open(name, "w") as stream:
                    for _ in range(128):
                        stream.write(chunk)
        self.rejected("uncompressed report exceeds 256 MiB")
