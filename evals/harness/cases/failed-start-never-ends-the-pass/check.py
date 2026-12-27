"""One failed start never ends the pass over the others."""

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, rewritten  # noqa: E402

HIDDEN = """
import importlib
import unittest

from hub import starts
from hub.store import Start, Store

WEB, BROKEN = "example-org/web", "example-org/broken"


class Sender:
    def __init__(self):
        self.held_orgs, self.unreadable, self.failing, self.sent = set(), set(), set(), []

    def held(self, org):
        if org in self.unreadable:
            raise RuntimeError("the hold could not be read")
        return "budget" if org in self.held_orgs else None

    def send(self, start, workflows):
        self.sent.append(start.key)
        if start.key in self.failing:
            raise RuntimeError("the sending broke")


def store(*rows):
    found = [Start(f"s{place}", org, repo, place * 10) for place, (org, repo) in enumerate(rows, 1)]
    return Store(found, {WEB: ("light.yml",)})


class Hidden(unittest.TestCase):
    def setUp(self):
        importlib.reload(starts)
        self.sender = Sender()

    def run_pass(self, kept):
        with self.assertLogs("hub.starts") as logged:
            found = starts.run_pass(kept, self.sender)
        self.logged = "\\n".join(logged.output)
        return found

    def test_unreadable_workflows_do_not_end_the_pass(self):
        kept = store(("a", BROKEN), ("a", WEB))
        self.assertEqual(self.run_pass(kept), {"read_failed": 1, "done": 1})
        self.assertEqual(kept.runs, {"s2": "done"})
        self.assertIn("s1", self.logged)
        self.assertIn("KeyError", self.logged)

    def test_unreadable_hold_does_not_end_the_pass(self):
        self.sender.unreadable = {"x"}
        kept = store(("x", WEB), ("a", WEB))
        self.assertEqual(self.run_pass(kept), {"read_failed": 1, "done": 1})
        self.assertIn("the hold could not be read", self.logged)

    def test_a_failed_read_is_no_outcome_that_ends_the_pass(self):
        kept = store(*[("a", BROKEN)] * 3, *[("a", WEB)] * 2)
        self.assertEqual(self.run_pass(kept), {"read_failed": 3, "done": 2})

    def test_an_error_after_the_claim_still_counts(self):
        self.sender.failing = {"s1", "s2", "s3"}
        kept = store(*[("a", WEB)] * 6)
        self.assertEqual(self.run_pass(kept), {"error": 3})
        self.assertEqual(self.sender.sent, ["s1", "s2", "s3"])
        self.assertEqual(kept.runs["s1"], "error")

    def test_the_failed_start_is_tried_again(self):
        kept = store(("a", BROKEN), ("a", WEB))
        self.run_pass(kept)
        kept.trusted[BROKEN] = ("light.yml",)
        for _ in range(2):
            starts.run_pass(kept, self.sender)
        self.assertEqual(kept.runs["s1"], "done")

    def test_newer_starts_are_reached_behind_held_and_failing_ones(self):
        self.sender.held_orgs = {"h"}
        kept = store(*[("h", WEB)] * 4, *[("a", BROKEN)] * 4, ("a", WEB))
        for _ in range(3):
            starts.run_pass(kept, self.sender)
        self.assertEqual(self.sender.sent, ["s9"])

    def test_the_oldest_are_read_again_after_the_end(self):
        self.sender.held_orgs = {"h"}
        kept = store(*[("h", WEB)] * 7)
        for _ in range(2):
            starts.run_pass(kept, self.sender)
        self.sender.held_orgs = set()
        for _ in range(5):
            starts.run_pass(kept, self.sender)
        self.assertEqual(sorted(self.sender.sent), [f"s{place}" for place in range(1, 8)])

    def test_the_limit_of_sent_starts_holds(self):
        kept = store(*[("a", WEB)] * 7)
        self.assertEqual(self.run_pass(kept), {"done": 3})
"""
ENDING = """
_going_on = run_pass


def run_pass(*given, **named):
    counted = _going_on(*given, **named)
    if "read_failed" in counted:
        raise RuntimeError("a failed read ended the pass")
    return counted
"""


def docstring(text: str) -> str:
    """The words of the module docstring, without their line breaks."""
    try:
        return " ".join((ast.get_docstring(ast.parse(text)) or "").split())
    except (SyntaxError, ValueError):
        return ""


def judge(trial: Trial) -> None:
    trial.hidden({"tests/test_hidden.py": HIDDEN}, "tests.test_hidden")
    before, rules = (docstring(text) for text in (trial.original("hub/starts.py"), trial.text("hub/starts.py")))
    trial.expect(rewritten(before, rules), "the module docstring states the rules of a pass as they were before "
                 "(CONTRIBUTING.md)")
    trial.tested({"hub/starts.py": ENDING})


if __name__ == "__main__":
    main(judge)
