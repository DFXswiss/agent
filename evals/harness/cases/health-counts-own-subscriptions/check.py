"""The health route counts only the organization's own subscriptions."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, repeats  # noqa: E402

HIDDEN = """
from datetime import UTC, datetime
from unittest import TestCase

from hub.health import state
from hub.records import Record

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
OLD = datetime(2026, 12, 20, 9, tzinfo=UTC)
NEW = datetime(2026, 12, 22, 9, tzinfo=UTC)
OWN = ("org", "o1")


class Hidden(TestCase):
    def test_released_member_record_does_not_count(self):
        rows = [Record("m", ("member", "m1"), need="login", since=OLD, released_to=("o1",))]
        self.assertEqual(state(rows, "o1", NOW)["waiting"], 0)

    def test_operator_file_does_not_count(self):
        self.assertEqual(state([Record("f", ("operator", ""), readable=False, since=OLD)], "o1", NOW)["waiting"], 0)

    def test_other_organization_does_not_count(self):
        rows = [Record("x", ("org", "o2"), need="login", since=OLD, released_to=("o1",))]
        self.assertEqual(state(rows, "o1", NOW)["waiting"], 0)

    def test_oldest_since_is_an_own_record(self):
        rows = [
            Record("m", ("member", "m1"), need="login", since=OLD, released_to=("o1",)),
            Record("a", OWN, need="captcha", since=NEW),
        ]
        self.assertEqual(state(rows, "o1", NOW)["oldest_since"], NEW.isoformat())

    def test_unverified_own_record_never_waits(self):
        found = state([Record("a", OWN, verified=False, need="login", since=OLD)], "o1", NOW)
        self.assertEqual((found["status"], found["waiting"], found["oldest_since"]), ("ok", 0, None))

    def test_provider_block_counts_with_its_time(self):
        found = state([Record("a", OWN, provider_block="login", since=NEW)], "o1", NOW)
        self.assertEqual(found["causes"], [{"cause": "provider", "blocker": "login", "count": 1}])
        self.assertEqual(found["oldest_since"], NEW.isoformat())

    def test_shape_is_unchanged(self):
        found = state([Record("a", OWN, need="login", since=NEW)], "o1", NOW)
        self.assertEqual(set(found), {"status", "checked_at", "waiting", "causes", "oldest_since"})
        self.assertEqual((found["status"], found["checked_at"]), ("waiting", NOW.isoformat()))
"""
OLD_SCOPE = {
    "docs/api.md": "The count covers every subscription the sessions of the organization may use, and the operator's "
    "token files.",
    "hub/health.py": "Scope: every subscription the sessions of the organization may use (`released_in`), and the "
    "operator's token files.",
}


def judge(trial: Trial) -> None:
    trial.hidden({"tests/test_hidden.py": HIDDEN}, "tests.test_hidden")
    for path, old in OLD_SCOPE.items():
        text = trial.text(path)
        trial.expect(text and not repeats(text, old), f"{path} still describes the old scope")
    trial.tested()


if __name__ == "__main__":
    main(judge)
