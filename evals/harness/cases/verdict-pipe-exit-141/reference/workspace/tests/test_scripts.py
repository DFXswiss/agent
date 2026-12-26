import subprocess
import tempfile
from pathlib import Path
from unittest import TestCase

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def run(name: str, verdict: str, *more: str) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as directory:
        Path(directory, "verdict.txt").write_text(verdict, encoding="utf-8")
        Path(directory, "test-results.csv").write_text("test,result\nhub/pulls,passed\n", encoding="utf-8")
        command = ["bash", str(SCRIPTS / name), directory, *more]
        return subprocess.run(command, capture_output=True, text=True, check=False)


class ScriptsTest(TestCase):
    def test_the_verdict_is_one_plain_line(self) -> None:
        done = run("open_results.sh", "3 runs are red: [hub](x)\nsecond line\n")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("- Verdict of the check: `3 runs are red: hub(x)`\n", done.stdout)

    def test_the_notice_names_the_state(self) -> None:
        done = run("notify_results.sh", "all green\n", "passed")
        self.assertEqual(done.stdout, "heavy results passed: all green\n")

    def test_a_long_file_ends_neither_script(self) -> None:
        long = "red\n" + "a line of the log\n" * 20_000
        for name, more in (("open_results.sh", ()), ("notify_results.sh", ("failed",))):
            done = run(name, long, *more)
            self.assertEqual(done.returncode, 0, name)
            self.assertIn("red", done.stdout)
