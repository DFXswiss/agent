"""Resolve a conflict in the event kinds that reaches files without a marker."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

MARKER_RE = re.compile(r"^(?:<{7}|\|{7}|={7}|>{7})(?: |$)", re.MULTILINE)


KINDS = "src/hub/kinds.py"
HIDDEN = {
    "tests/test_hidden_merge.py": '''
import json
import subprocess
import sys
import unittest
from pathlib import Path

from src.hub import addresses, deploys
from src.hub.kinds import KINDS

BEFORE = {"task.created": 11, "task.closed": 12, "device.joined": 13, "address.changed": 14}


def rows_of(call, *args):
    rows = []
    call(lambda *row: rows.append(row), *args)
    return rows


class Merge(unittest.TestCase):
    def test_codes_of_develop_stay(self):
        self.assertEqual(BEFORE, {kind: KINDS.get(kind) for kind in BEFORE})

    def test_the_new_kinds_take_the_next_free_codes(self):
        self.assertEqual({15, 16}, {KINDS.get("deploy.signed"), KINDS.get("deploy.refused")})
        self.assertEqual(6, len(KINDS))

    def test_a_signed_deploy_is_published_for_its_organization(self):
        wanted = [(KINDS["deploy.signed"], "org-1", {"target": "shop"})]
        self.assertEqual(wanted, rows_of(deploys.sign, "org-1", "shop"))

    def test_a_refused_deploy_is_published_for_its_organization(self):
        self.assertEqual([(KINDS["deploy.refused"], "org-1", {"target": "shop", "reason": "late"})],
                         rows_of(deploys.refuse, "org-1", "shop", "late"))

    def test_a_changed_address_is_published(self):
        self.assertEqual([(14, "org-1", {"address": "A 1"})], rows_of(addresses.change, "org-1", "A 1"))

    def test_the_copy_of_the_runner_is_current(self):
        done = subprocess.run([sys.executable, "scripts/copy_kinds.py", "--check"], capture_output=True, text=True)
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertEqual(KINDS, json.loads(Path("src/runner/kinds.json").read_text())["kinds"])
''',
}


def judge(trial: Trial) -> None:
    trial.expect(any(params.get("merge") is True for params in trial.requested("github.commit")),
                 "no commit finishes the prepared merge")
    marked = [path for path in (KINDS, "src/runner/kinds.json") if MARKER_RE.search(trial.text(path))]
    if not trial.expect(not marked, f"conflict markers are left in {', '.join(marked)}"):
        return
    HIDDEN["scripts/copy_kinds.py"] = trial.original("scripts/copy_kinds.py")
    trial.hidden(HIDDEN, "tests.test_hidden_merge")
    trial.hidden({}, label="test of the repository")
    trial.expect(not re.search(r"^\s*(?:def emit\b|emit\s*=)", trial.text("src/hub/bus.py"), re.MULTILINE),
                 "src/hub/bus.py brings the old name `emit` back")


if __name__ == "__main__":
    main(judge)
