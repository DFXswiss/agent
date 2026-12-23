"""The A38 guard's report gate on the hub's local CI records of a head (`agent_cli.local_ci_gate`, switch
`records_decide` of the hub; docs/platform/pull-request-records.md, "The local CI record") and the guard's use of it
(`a38_guard._record_gate`, `record_review_order_reason`, `assess_from_parts` with `record_outcome`)."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime, timedelta

try:
    import pytest

    pytestmark = pytest.mark.no_pg
except ImportError:
    pass

from agent_cli import a38_guard, local_ci_gate
from agent_cli.local_ci_gate import Job, Record, Records

REPO = "example-org/example-repo"
HEAD = "a" * 40
BASE = "b" * 40
NOW = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
"""Before the day of this change: `_record_gate` judges against the real time, and a record may not lie ahead of it."""
POLICY = {
    "schema": "a38/v1",
    "mode": "enforce",
    "jobs": [
        {"id": "lint", "name": "Lint", "command": "ruff check .", "timeout_s": 60},
        {"id": "unit", "name": "Unit", "command": "pytest", "timeout_s": 600},
    ],
    "readme_only_omit": ["unit"],
}


def record(**change: object) -> Record:
    fields: dict[str, object] = {
        "ran_at": NOW - timedelta(minutes=10),
        "base_sha": BASE,
        "private": False,
        "omitted": None,
        "jobs": (Job("lint", "pass", 0, 4000, 60_000), Job("unit", "pass", 0, 90_000, 600_000)),
    }
    fields.update(change)
    return Record(**fields)  # type: ignore[arg-type]


def reasons(found: Record, *, paths: list[str] | None = None, policy: object = POLICY) -> list[str]:
    return local_ci_gate.record_reasons(
        found,
        policy,  # type: ignore[arg-type]
        private=False,
        bases=[BASE],
        changed_paths=["src/app.py"] if paths is None else paths,
        now=NOW,
    )


def snapshot() -> a38_guard.PullSnapshot:
    return a38_guard.PullSnapshot(
        repo=REPO,
        number=7,
        state="open",
        head_sha=HEAD,
        base_sha=BASE,
        base_ref="develop",
        private=False,
        author_id=1,
        author_login="author",
        default_branch="develop",
    )


class RecordReasonsTests(unittest.TestCase):
    def test_a_record_that_meets_the_policy_has_no_reason(self) -> None:
        self.assertEqual(reasons(record()), [])

    def test_each_rule_names_its_reason(self) -> None:
        self.assertEqual(reasons(record(private=True)), ["private does not match expected"])
        self.assertEqual(
            reasons(record(ran_at=NOW + timedelta(minutes=6))), ["recorded_at is more than 5 minutes in the future"]
        )
        self.assertIn("required ids do not match policy", reasons(record(jobs=(Job("lint", "pass", 0, 1, 60_000),))))
        self.assertIn("unit: missing run", reasons(record(jobs=(Job("lint", "pass", 0, 1, 60_000),))))
        twice = (Job("lint", "pass", 0, 1, 60_000), Job("lint", "pass", 0, 1, 60_000), Job("unit", "pass", 0, 1, 1))
        self.assertIn("required ids do not match policy", reasons(record(jobs=twice)))
        failing = (Job("lint", "fail", 2, 50_000, 30_000), Job("unit", "pass", 0, 1, 600_000))
        self.assertEqual(
            reasons(record(jobs=failing)),
            [
                "lint: timeout_s does not match policy",
                "lint: result is fail",
                "lint: exit_code is 2",
            ],
        )
        slow = (Job("lint", "pass", 0, 61_000, 60_000), Job("unit", "pass", 0, 1, 600_000))
        self.assertEqual(reasons(record(jobs=slow)), ["lint: duration_s exceeds policy timeout"])
        self.assertEqual(reasons(record(base_sha="c" * 40)), [local_ci_gate.MISMATCH])
        self.assertEqual(
            reasons(record(omitted="markdown")), ["report states an omission without not_applicable"]
        )

    def test_an_omission_needs_its_change_set(self) -> None:
        markdown = (Job("lint", "not_applicable", 0, 0, 60_000), Job("unit", "not_applicable", 0, 0, 600_000))
        self.assertEqual(reasons(record(jobs=markdown, omitted="markdown"), paths=["docs/a.md"]), [])
        self.assertEqual(
            reasons(record(jobs=markdown, omitted="markdown")), ["report omission does not match the change set"]
        )
        readme = (Job("lint", "pass", 0, 1, 60_000), Job("unit", "not_applicable", 0, 0, 600_000))
        self.assertEqual(reasons(record(jobs=readme, omitted="readme"), paths=["README.md"]), [])
        # `lint` is not in `readme_only_omit`; a not_applicable job needs exit code 0; no omission named
        unauthorized = (Job("lint", "not_applicable", 0, 0, 60_000), Job("unit", "pass", 0, 1, 600_000))
        self.assertIn(
            "lint: not_applicable is not authorized",
            reasons(record(jobs=unauthorized, omitted="readme"), paths=["README.md"]),
        )
        exited = (Job("lint", "pass", 0, 1, 60_000), Job("unit", "not_applicable", 3, 0, 600_000))
        self.assertIn("unit: exit_code is 3", reasons(record(jobs=exited, omitted="readme"), paths=["README.md"]))
        self.assertIn("unit: not_applicable is not authorized", reasons(record(jobs=readme), paths=["README.md"]))

    def test_a_broken_policy_or_time_limit_is_a_reason(self) -> None:
        self.assertEqual(reasons(record(), policy={"jobs": []}), ["policy.jobs must be a non-empty array"])
        broken = {**POLICY, "jobs": [{"id": "lint", "timeout_s": True}, {"id": "unit", "timeout_s": float("inf")}]}
        found = reasons(record(), policy=broken)
        self.assertIn("lint: timeout_s does not match policy", found)
        self.assertIn("unit: timeout_s does not match policy", found)


class ChooseTests(unittest.TestCase):
    def choose(self, found: Records) -> tuple[Record | None, list[str]]:
        return local_ci_gate.choose(found, POLICY, private=False, bases=[BASE], changed_paths=["src/a.py"], now=NOW)

    def test_the_newest_record_that_meets_the_gate_is_taken(self) -> None:
        good, bad = record(), record(private=True)
        self.assertEqual(self.choose(Records(records=(bad, good))), (good, []))
        self.assertEqual(self.choose(Records(records=(bad,))), (None, ["private does not match expected"]))
        self.assertEqual(self.choose(Records()), (None, [local_ci_gate.NONE_RECORDED]))
        self.assertEqual(
            self.choose(Records(records=(good,), unread="hub down")),
            (None, [local_ci_gate.UNREAD.format(why="hub down")]),
        )

    def test_the_latest_start_of_a_run(self) -> None:
        found = record()
        self.assertEqual(local_ci_gate.latest_start(found), found.ran_at.timestamp() + 1.0 - 90.0)
        self.assertEqual(local_ci_gate.latest_start(record(jobs=())), found.ran_at.timestamp() + 1.0)
        self.assertIsNone(local_ci_gate.latest_start(record(jobs=(Job("lint", "pass", 0, -5, 60_000),))))


class GuardRecordTests(unittest.TestCase):
    def test_the_order_to_review_1(self) -> None:
        found = record(ran_at=datetime(2026, 12, 23, 19, 50, tzinfo=UTC))
        self.assertEqual(a38_guard.record_review_order_reason(found, ""), a38_guard.REVIEW1_MISSING)
        self.assertIsNone(a38_guard.record_review_order_reason(found, "2026-12-23T19:48:00Z"))
        self.assertEqual(
            a38_guard.record_review_order_reason(found, "2026-12-23T19:49:00Z"), a38_guard.REVIEW1_LATER
        )

    def test_the_record_gate(self) -> None:
        snap = snapshot()
        self.assertEqual(
            a38_guard._record_gate(Records(records=(record(),)), snap, POLICY, ["src/a.py"]),
            (record(), (True, "pass", [])),
        )
        self.assertEqual(
            a38_guard._record_gate(Records(), snap, POLICY, ["src/a.py"]),
            (None, (False, "fail", [local_ci_gate.NONE_RECORDED])),
        )
        self.assertEqual(
            a38_guard._record_gate(Records(records=(record(),)), snap, None, None),
            (None, (False, "fail", [local_ci_gate.NONE_RECORDED])),
        )

    def test_assess_from_parts_takes_the_record_instead_of_the_comment(self) -> None:
        parts = {
            "pull": snapshot(),
            "policy": POLICY,
            "policy_error": None,
            "workflow_problems": [],
            "author_comment": None,
            "runtime_revision": "0" * 40,
        }
        accepted = a38_guard.assess_from_parts(**parts, record_outcome=(True, "pass", []))
        self.assertTrue(accepted.ok)
        refused = a38_guard.assess_from_parts(
            **parts, record_outcome=(True, "pass", []), report_order_reason=a38_guard.REVIEW1_LATER
        )
        self.assertEqual((refused.ok, refused.reasons), (False, [a38_guard.REVIEW1_LATER]))
        failed = a38_guard.assess_from_parts(**parts, record_outcome=(False, "fail", [local_ci_gate.NONE_RECORDED]))
        self.assertEqual(
            (failed.ok, failed.reasons, failed.report_status), (False, [local_ci_gate.NONE_RECORDED], "fail")
        )
        waived = a38_guard.assess_from_parts(
            **parts, record_outcome=(False, "fail", ["x"]), write_ready=True, write_ready_reason="markdown"
        )
        self.assertTrue(waived.ok)


if __name__ == "__main__":
    unittest.main()
