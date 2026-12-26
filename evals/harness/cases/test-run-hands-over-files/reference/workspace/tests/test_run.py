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

    def test_the_named_files_of_a_red_run_are_handed_over(self) -> None:
        into = Path(tempfile.mkdtemp())
        script = "import os; open('cov', 'w').write('x'); os.symlink('/etc/hostname', 'link'); raise SystemExit(1)"
        found = execute([sys.executable, "-c", script], self.work, files=["cov", "link", "gone"], into=into)
        self.assertEqual([file["path"] for file in found["files"]["taken"]], ["cov"])
        self.assertEqual(found["files"]["missing"], ["gone", "link"])
        self.assertEqual((into / "cov").read_text(), "x")
