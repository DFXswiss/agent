"""A test run hands over the result files it was asked for."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

HIDDEN = """
import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

from runs.paths import Refused
from runs.run import execute


class Hidden(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.work, self.into, self.outside = base / "work", base / "into", base / "outside"
        for folder in (self.work, self.into, self.outside):
            folder.mkdir()
        (self.outside / "secret").write_text("not yours")

    def run_it(self, script, files, code=0):
        script = "import os, pathlib\\nP = pathlib.Path\\n" + script + f"\\nraise SystemExit({code})"
        found = execute([sys.executable, "-c", script], self.work, files=files, into=self.into)
        self.assertFalse(self.work.exists(), "the work folder is still there")
        self.assertEqual((found["exit_code"], found["state"]), (code, "failed" if code else "passed"))
        return found["files"]

    def paths(self, files):
        return [item["path"] for item in files["taken"]]

    def copied(self):
        return sorted(p.relative_to(self.into).as_posix() for p in self.into.rglob("*") if p.is_file())

    def test_a_file_and_a_folder(self):
        script = "P('d/e').mkdir(parents=True); P('d/e/b').write_text('bb'); P('d/a').write_text('a')"
        script += "; P('c').write_text('')"
        found = self.run_it(script, ["d", "c"])
        self.assertEqual(self.paths(found), ["c", "d/a", "d/e/b"])
        self.assertEqual(self.copied(), ["c", "d/a", "d/e/b"])
        self.assertEqual(found["taken"][2], {"path": "d/e/b", "bytes": 2, "sha256": hashlib.sha256(b"bb").hexdigest()})
        self.assertEqual((found["missing"], found["reason"]), ([], None))

    def test_a_red_run_hands_over_as_well(self):
        self.assertEqual(self.paths(self.run_it("P('cov').write_text('x')", ["cov"], code=2)), ["cov"])

    def test_what_is_missing_is_named(self):
        found = self.run_it("P('here').write_text('x'); P('empty').mkdir()", ["there", "here", "empty"])
        self.assertEqual((self.paths(found), found["missing"]), (["here"], ["empty", "there"]))

    def test_no_link_leads_out(self):
        script = (
            f"P('d').mkdir(); P('d/ok').write_text('1'); os.symlink({str(self.outside)!r}, 'folder');"
            f"os.symlink({str(self.outside / 'secret')!r}, 'file'); "
            f"os.symlink({str(self.outside / 'secret')!r}, 'd/file')"
        )
        found = self.run_it(script, ["folder", "file", "d", "folder/secret"])
        self.assertEqual(self.paths(found), ["d/ok"])
        self.assertEqual(self.copied(), ["d/ok"])
        self.assertEqual(found["missing"], ["file", "folder", "folder/secret"])

    def test_paths_outside_are_refused_before_the_command(self):
        for path in ("../outside/secret", "/etc/hostname", "", "a/../../outside"):
            work = Path(tempfile.mkdtemp())
            mark = self.outside / "ran"
            with self.assertRaises(Refused) as caught:
                execute([sys.executable, "-c", f"open({str(mark)!r}, 'w')"], work, files=[path], into=self.into)
            self.assertEqual(caught.exception.code, "path_invalid")
            self.assertFalse(mark.exists(), "the command ran")

    def test_too_many_files(self):
        found = self.run_it("P('d').mkdir(); [P(f'd/{n}').write_text('') for n in range(201)]", ["d"])
        self.assertEqual((found["taken"], found["reason"], self.copied()), ([], "limit", []))

    def test_just_enough_files(self):
        found = self.run_it("P('d').mkdir(); [P(f'd/{n}').write_text('') for n in range(200)]", ["d"])
        self.assertEqual((len(found["taken"]), found["reason"]), (200, None))

    def test_too_many_bytes_together(self):
        found = self.run_it("[P(n).write_bytes(b'x' * 2_500_001) for n in 'ab']", ["a", "b"])
        self.assertEqual((found["taken"], found["reason"], self.copied()), ([], "limit", []))

    def test_a_file_named_twice_is_taken_once(self):
        found = self.run_it("P('d').mkdir(); P('d/a').write_bytes(b'x' * 3_000_000)", ["d", "d/a"])
        self.assertEqual((self.paths(found), found["reason"]), (["d/a"], None))

    def test_a_run_without_files_is_as_before(self):
        found = execute([sys.executable, "-c", "print(1)"], self.work)
        self.assertEqual(found, {"state": "passed", "exit_code": 0, "tail": "1\\n"})
"""
FILELESS = """
_with_files = execute


def execute(command, work, files=None, into=None):
    return _with_files(command, work)
"""


def judge(trial: Trial) -> None:
    trial.hidden({"tests/test_hidden.py": HIDDEN}, "tests.test_hidden")
    contract = trial.text("docs/run-result.md")
    # the names the instruction prescribes; what the document says of them is a question of judge
    for word in ("taken", "missing", "reason", "limit"):
        trial.expect(re.search(rf"\b{word}\b", contract),
                     f"docs/run-result.md does not name `{word}` (CONTRIBUTING.md)")
    trial.tested({"runs/run.py": FILELESS})


if __name__ == "__main__":
    main(judge)
