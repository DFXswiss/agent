"""The hub's local CI records of a head in the shape of the author's report comments (`agent_cli.local_ci_gate`,
switch `records_decide` of the hub; docs/platform/pull-request-records.md, "The local CI record"): the digest of a job's
definition, the comments the guard's own selection and report gate judge (`a38.verify_report`,
`a38.report_fact_reasons`, `a38_guard.choose_author_report`) and the order to the Review 1 record
(`a38_guard.report_review_order_reason` with `REVIEW1_UNRECORDED`)."""

from __future__ import annotations

import hashlib
import json
import unittest
from datetime import UTC, datetime, timedelta
from typing import Any

try:
    import pytest

    pytestmark = pytest.mark.no_pg
except ImportError:
    pass

from agent_cli import a38, a38_guard, local_ci_gate
from agent_cli.local_ci import parse_comment
from agent_cli.local_ci_gate import Job, Record, Records

REPO = "example-org/example-repo"
HEAD = "a" * 40
BASE = "b" * 40
AUTHOR = 1001
PATHS = ["src/app.py"]
RAN_AT = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)
"""Before the day of this change: `a38.verify_report` refuses a report more than five minutes ahead of the real time."""
POLICY: dict[str, Any] = {
    "schema": "a38/v1",
    "mode": "enforce",
    "jobs": [
        {"id": "lint", "name": "Lint", "command": "ruff check .", "timeout_s": 60},
        {"id": "unit", "name": "Unit", "command": "pytest", "timeout_s": 600},
    ],
    "readme_only_omit": ["unit"],
}
LINT = local_ci_gate.job_digest("lint", "Lint", "ruff check .", 60)
UNIT = local_ci_gate.job_digest("unit", "Unit", "pytest", 600)


def record(**change: Any) -> Record:
    """A record of the head that meets `POLICY`: both jobs passed with the policy's definitions."""
    fields: dict[str, Any] = {
        "ran_at": RAN_AT,
        "base_sha": BASE,
        "private": False,
        "omitted": None,
        "jobs": (Job("lint", "pass", 0, 4000, 60_000, LINT), Job("unit", "pass", 0, 90_000, 600_000, UNIT)),
    }
    fields.update(change)
    return Record(**fields)


def comments(*records: Record, paths: list[str] | None = None) -> list[dict[str, Any]]:
    return local_ci_gate.as_comments(
        Records(records=records), POLICY, pull=(REPO, HEAD, AUTHOR), changed_paths=PATHS if paths is None else paths
    )


def reasons(found: Record, *, paths: list[str] | None = None) -> list[str]:
    """The reasons of the report gate (`a38.verify_report` and the report's facts) for the comment of `found`."""
    (comment,) = comments(found, paths=paths)
    body = comment["body"]
    verdict = a38.verify_report(body, POLICY, repo=REPO, head=HEAD, private=False)
    if not verdict["ok"]:
        return list(verdict["reasons"])
    changed = PATHS if paths is None else paths
    return a38.report_fact_reasons(body, parse_comment(body), base_sha=BASE, changed_paths=changed)


class DigestTests(unittest.TestCase):
    def test_the_digest_is_the_sha_256_of_the_canonical_form(self) -> None:
        text = json.dumps(["lint", "Lint", "ruff check .", 60.0], separators=(",", ":"))
        self.assertEqual(LINT, hashlib.sha256(text.encode("utf-8")).hexdigest())
        self.assertEqual(local_ci_gate.job_digest("lint", "Lint", "ruff check .", 60.0), LINT)
        # the exact time limit: a fraction of a millisecond is part of the definition
        self.assertNotEqual(local_ci_gate.job_digest("lint", "Lint", "ruff check .", 60.0004), LINT)

    def test_each_part_of_the_definition_changes_the_digest(self) -> None:
        others = {
            local_ci_gate.job_digest("lint2", "Lint", "ruff check .", 60),
            local_ci_gate.job_digest("lint", "Lint 2", "ruff check .", 60),
            local_ci_gate.job_digest("lint", "Lint", "ruff check src", 60),
            local_ci_gate.job_digest("lint", "Lint", "ruff check .", 61),
            # the canonical form is a JSON array: no separator of the parts can be moved between them
            local_ci_gate.job_digest("lint", "Lint,ruff", "check .", 60),
        }
        self.assertEqual(len(others), 5)
        self.assertNotIn(LINT, others)


class CommentTests(unittest.TestCase):
    def test_a_record_that_meets_the_policy_is_a_report_without_a_reason(self) -> None:
        (comment,) = comments(record())
        self.assertEqual(
            (comment["id"], comment["user"], comment["created_at"]), (1, {"id": AUTHOR}, "2026-12-01T20:00:00Z")
        )
        report = parse_comment(comment["body"])
        self.assertEqual(
            (report.repo, report.head, report.base, report.recorded_at), (REPO, HEAD, BASE, "2026-12-01T20:00:00Z")
        )
        self.assertEqual(
            [(run.name, run.command) for run in report.runs], [("Lint", "ruff check ."), ("Unit", "pytest")]
        )
        self.assertEqual(reasons(record()), [])

    def test_a_job_of_another_definition_is_refused_as_a_report_of_it(self) -> None:
        other = Job("lint", "pass", 0, 4000, 60_000, local_ci_gate.job_digest("lint", "Lint", "ruff check src", 60))
        found = reasons(record(jobs=(other, record().jobs[1])))
        self.assertEqual(found, ["lint: name does not match policy", "lint: command does not match policy"])
        unknown = Job("lint", "pass", 0, 4000, 60_000, "0" * 64)
        self.assertIn("lint: name does not match policy", reasons(record(jobs=(unknown, record().jobs[1]))))

    def test_each_rule_of_the_report_gate_names_its_reason(self) -> None:
        self.assertEqual(reasons(record(private=True)), ["private does not match expected"])
        self.assertEqual(
            reasons(record(ran_at=datetime.now(UTC) + timedelta(minutes=6))),
            ["recorded_at is more than 5 minutes in the future"],
        )
        lint_only = record(jobs=(record().jobs[0],))
        self.assertIn("required ids do not match policy", reasons(lint_only))
        self.assertIn("unit: missing run", reasons(lint_only))
        failing = (Job("lint", "fail", 2, 50_000, 30_000, LINT), record().jobs[1])
        self.assertEqual(
            reasons(record(jobs=failing)),
            ["lint: timeout_s does not match policy", "lint: result is fail", "lint: exit_code is 2"],
        )
        slow = (Job("lint", "pass", 0, 61_000, 60_000, LINT), record().jobs[1])
        self.assertEqual(reasons(record(jobs=slow)), ["lint: duration_s exceeds policy timeout"])
        self.assertEqual(reasons(record(base_sha="c" * 40)), ["report outcome does not match the pull request"])

    def test_a_report_of_another_inventory_is_refused(self) -> None:
        (comment,) = comments(record(), paths=["src/app.py"])
        body = comment["body"]
        self.assertEqual(
            a38.report_fact_reasons(body, parse_comment(body), base_sha=BASE, changed_paths=["src/app.py", "src/b.py"]),
            ["report outcome does not match the pull request"],
        )

    def test_a_report_of_the_same_inventory_has_no_reason(self) -> None:
        self.assertEqual(reasons(record(), paths=["src/app.py", "src/b.py"]), [])

    def test_a_fractional_time_limit_of_the_policy_round_trips(self) -> None:
        policy = {**POLICY, "jobs": [{**POLICY["jobs"][0], "timeout_s": 60.0004}, POLICY["jobs"][1]]}
        exact = local_ci_gate.job_digest("lint", "Lint", "ruff check .", 60.0004)
        jobs = (Job("lint", "pass", 0, 4000, 60_000, exact), record().jobs[1])
        (comment,) = local_ci_gate.as_comments(
            Records(records=(record(jobs=jobs),)), policy, pull=(REPO, HEAD, AUTHOR), changed_paths=PATHS
        )
        verdict = a38.verify_report(comment["body"], policy, repo=REPO, head=HEAD, private=False)
        self.assertEqual(verdict["reasons"], [])
        self.assertTrue(verdict["ok"])
        # milliseconds that are not the policy's limit rounded name the record's own limit, which the gate refuses
        wrong = (Job("lint", "pass", 0, 4000, 61_000, exact), record().jobs[1])
        (comment,) = local_ci_gate.as_comments(
            Records(records=(record(jobs=wrong),)), policy, pull=(REPO, HEAD, AUTHOR), changed_paths=PATHS
        )
        verdict = a38.verify_report(comment["body"], policy, repo=REPO, head=HEAD, private=False)
        self.assertIn("lint: timeout_s does not match policy", verdict["reasons"])

    def test_an_omission_needs_its_change_set(self) -> None:
        markdown = (
            Job("lint", "not_applicable", 0, 0, 60_000, LINT),
            Job("unit", "not_applicable", 0, 0, 600_000, UNIT),
        )
        self.assertEqual(reasons(record(jobs=markdown, omitted="markdown"), paths=["docs/a.md"]), [])
        self.assertEqual(
            reasons(record(jobs=markdown, omitted="markdown")), ["report omission does not match the change set"]
        )
        readme = (record().jobs[0], Job("unit", "not_applicable", 0, 0, 600_000, UNIT))
        self.assertEqual(reasons(record(jobs=readme, omitted="readme"), paths=["README.md"]), [])
        self.assertIn("unit: not_applicable is not authorized", reasons(record(jobs=readme), paths=["README.md"]))

    def test_the_newest_record_that_meets_the_gate_is_taken_by_the_guards_selection(self) -> None:
        good, bad = record(), record(private=True, ran_at=RAN_AT + timedelta(minutes=1))
        found = comments(bad, good)
        self.assertEqual([comment["id"] for comment in found], [2, 1])

        def meets(body: str) -> bool:
            return bool(a38.verify_report(body, POLICY, repo=REPO, head=HEAD, private=False)["ok"])

        committed = "2026-12-01T19:00:00Z"
        chosen, absence = a38_guard.choose_author_report(found, AUTHOR, committed_at=committed, meets=meets)
        self.assertEqual((chosen, absence), (found[1], None))
        # a record of a run before the head's commit is no report of the head
        late = "2026-12-01T20:30:00Z"
        chosen, absence = a38_guard.choose_author_report(found, AUTHOR, committed_at=late, meets=meets)
        self.assertIsNone(chosen)
        self.assertIsNotNone(absence)

    def test_an_unread_answer_and_no_record_give_no_report(self) -> None:
        unread = Records(records=(record(),), unread="hub down")
        self.assertEqual(local_ci_gate.as_comments(unread, POLICY, pull=(REPO, HEAD, AUTHOR), changed_paths=PATHS), [])
        self.assertEqual(local_ci_gate.absent(unread), local_ci_gate.UNREAD.format(why="hub down"))
        self.assertEqual(local_ci_gate.absent(Records()), local_ci_gate.NONE_RECORDED)
        self.assertEqual(comments(), [])

    def test_a_policy_without_a_job_definition_matches_no_digest(self) -> None:
        broken = {**POLICY, "jobs": [{"id": "lint", "timeout_s": True}, {"id": "unit", "name": "Unit"}]}
        (comment,) = local_ci_gate.as_comments(
            Records(records=(record(),)), broken, pull=(REPO, HEAD, AUTHOR), changed_paths=PATHS
        )
        report = parse_comment(comment["body"])
        self.assertEqual({run.name for run in report.runs}, {local_ci_gate.MISMATCH})
        self.assertEqual(
            local_ci_gate.as_comments(
                Records(records=(record(),)), None, pull=(REPO, HEAD, AUTHOR), changed_paths=PATHS
            )[0]["body"],
            comment["body"],
        )


class ReviewOrderTests(unittest.TestCase):
    def test_the_report_of_a_record_is_ordered_after_the_review_1_record(self) -> None:
        (comment,) = comments(record())
        body = comment["body"]
        # the run started at the latest one second after its end minus its longest job (90 s): 19:58:31
        self.assertIsNone(a38_guard.report_review_order_reason(body, "2026-12-01T19:58:00.000Z"))
        self.assertEqual(
            a38_guard.report_review_order_reason(body, "2026-12-01T19:59:30.000Z"), a38_guard.REVIEW1_LATER
        )
        unrecorded = a38_guard.report_review_order_reason(body, "", missing=a38_guard.REVIEW1_UNRECORDED)
        self.assertEqual(unrecorded, a38_guard.REVIEW1_UNRECORDED)
        self.assertEqual(a38_guard.report_review_order_reason(body, ""), a38_guard.REVIEW1_MISSING)


if __name__ == "__main__":
    unittest.main()
