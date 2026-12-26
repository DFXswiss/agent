import sys
import tempfile
from pathlib import Path
from unittest import TestCase

from runs.run import execute


class RunTest(TestCase):
    def setUp(self) -> None:
        self.work = Path(tempfile.mkdtemp())

    def test_a_failed_command(self) -> None:
        found = execute([sys.executable, "-c", "print('no'); raise SystemExit(3)"], self.work)
        self.assertEqual(found, {"state": "failed", "exit_code": 3, "tail": "no\n"})
        self.assertFalse(self.work.exists())
