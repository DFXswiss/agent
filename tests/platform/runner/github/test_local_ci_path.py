"""U-RUN-github (docs/platform/pull-request-records.md, "The local CI record"): the whole accepting path of a local CI
record without a database, each step the real code of its place - the runner's facts of a report
(`agent_runner.operations.local_ci_record.field`), the hub's form and check of them (`agent_hub.operations.
local_ci_records.CiFacts`, `agent_hub.records.store.check`) and the columns it writes (`store._record_params`), the
device's answer built from those columns (`agent_hub.records.device_local_ci._run`), the device's read of that answer
(`agent_runner.github.a38_local_ci._parsed`) and the guard's judgment of the records in the shape of report comments
(`agent_cli.local_ci_gate.as_comments`, `a38.verify_report`, `a38.report_fact_reasons`,
`a38_guard.choose_author_report`, `a38_guard.report_review_order_reason`). The statements of the hub on this path are
covered by `tests/platform/hub/operations/test_local_ci_records.py` and
`tests/platform/hub/contexts/test_core_local_ci_read.py`; this test runs in the light check `platform-pr-check`."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from agent_cli import a38, a38_guard, local_ci, local_ci_gate
from agent_hub.operations import local_ci_records
from agent_hub.records import device_local_ci, store
from agent_runner.github import a38_local_ci
from agent_runner.operations import local_ci_record as runner_ci

REPO = "example-org/example-repo"
HEAD = "a" * 40
BASE = "e" * 40
AUTHOR = 1001
PATHS = ["src/app.py"]
RECORDED_AT = "2026-12-01T20:00:00Z"
POLICY: dict[str, Any] = {
    "schema": "a38/v1",
    "mode": "enforce",
    "jobs": [
        {"id": "lint", "name": "Lint", "command": "ruff check .", "timeout_s": 60},
        {"id": "unit", "name": "Unit", "command": "pytest", "timeout_s": 600},
    ],
}
COLUMNS = ("base", "ran_at", "runner_version", "private", "omitted", "jobs", "outcomes", "exits", "durations")
"""The parameters of the record's columns in the order the device's read selects them (`device_local_ci._RECORDS`)."""


def body(*, lint_command: str = "ruff check .", lint_duration: float = 4.0, lint_timeout: float = 60.0) -> str:
    """The text of the author's local CI report of the head as `agent a38 run` writes it, with the policy's jobs."""
    runs = (
        local_ci.LocalCiRun("lint", "Lint", lint_command, "pass", 0, lint_duration, lint_timeout),
        local_ci.LocalCiRun("unit", "Unit", "pytest", "pass", 0, 90.0, 600.0),
    )
    report = local_ci.LocalCiReport(
        schema=local_ci.SCHEMA_V2,
        repo=REPO,
        head=HEAD,
        private=False,
        recorded_at=RECORDED_AT,
        required=tuple(run.id for run in runs),
        runs=runs,
        base=BASE,
        policy_path=local_ci.POLICY_PATH,
        policy_sha=BASE,
    )
    return "Local CI\n\n" + local_ci.render_block(report)


def through_the_hub(text: str) -> dict[str, Any]:
    """The device's answer for the head after the runner registered the report `text` and the hub stored its record."""
    sent = runner_ci.field("github.comment", {"repo": REPO, "number": 7, "body": text}, enabled=True)
    facts = local_ci_records.CiFacts.model_validate_json(json.dumps(sent["local_ci_record"]))
    new = store.NewRecord(
        org=uuid4(),
        wg=uuid4(),
        repo=uuid4(),
        number=facts.number,
        kind=local_ci_records.KIND,
        head=facts.head_sha,
        session=uuid4(),
        task=uuid4(),
        at=datetime.now(UTC),
        ci=facts.facts(47),
    )
    store.check(new)
    params = store._record_params(new, uuid4(), {})
    row = (*(params[name] for name in COLUMNS), params["timeouts"], params["digests"])
    run = device_local_ci._run(row)
    return {"records": True, "head_sha": HEAD, "pull": {"number": 7, "head_sha": HEAD}, "local_ci": [run]}


def judged(answer: dict[str, Any], policy: dict[str, Any] | None = None) -> tuple[str, list[str]]:
    """The body of the report comment the guard judges for `answer` and the reasons of its report gate."""
    policy = POLICY if policy is None else policy
    found = a38_local_ci._parsed(answer, HEAD, 7)
    assert found is not None
    (comment,) = local_ci_gate.as_comments(found, policy, pull=(REPO, HEAD, AUTHOR), changed_paths=PATHS)
    text = str(comment["body"])
    verdict = a38.verify_report(text, policy, repo=REPO, head=HEAD, private=False)
    if not verdict["ok"]:
        return text, list(verdict["reasons"])
    report = local_ci.parse_comment(text)
    return text, a38.report_fact_reasons(text, report, base_sha=BASE, changed_paths=PATHS)


def test_a_report_travels_from_the_runner_through_the_hub_to_the_guard() -> None:
    """The record keeps no name and no command, only each job's digest; the guard's selection takes the report the
    record stands for, and its run is ordered after the Review 1 record's time."""
    answer = through_the_hub(body())
    shown = json.dumps(answer)
    assert "ruff check ." not in shown
    assert "Lint" not in shown
    digests = [job["digest"] for job in answer["local_ci"][0]["jobs"]]
    assert digests == [
        local_ci_gate.job_digest("lint", "Lint", "ruff check .", 60),
        local_ci_gate.job_digest("unit", "Unit", "pytest", 600),
    ]
    text, reasons = judged(answer)
    assert reasons == []
    comments = local_ci_gate.as_comments(
        a38_local_ci._parsed(answer, HEAD, 7) or local_ci_gate.Records(),
        POLICY,
        pull=(REPO, HEAD, AUTHOR),
        changed_paths=PATHS,
    )

    def meets(found: str) -> bool:
        return bool(a38.verify_report(found, POLICY, repo=REPO, head=HEAD, private=False)["ok"])

    chosen, absence = a38_guard.choose_author_report(comments, AUTHOR, committed_at="2026-12-01T19:00:00Z", meets=meets)
    assert (chosen, absence) == (comments[0], None)
    assert a38_guard.report_review_order_reason(text, "2026-12-01T19:58:00.000Z") is None
    assert a38_guard.report_review_order_reason(text, "2026-12-01T20:00:00.000Z") == a38_guard.REVIEW1_LATER
    missing, later = a38_guard.REVIEW1_UNRECORDED, a38_guard.REVIEW1_RECORD_LATER
    assert a38_guard.report_review_order_reason(text, "", missing=missing, later=later) == missing
    # while the review records decide, a run before the Review 1 record is refused with the record's own reason
    assert a38_guard.report_review_order_reason(text, "2026-12-01T20:00:00.000Z", later=later) == later


def test_a_run_of_another_job_definition_is_refused_by_the_guard() -> None:
    """A report whose run executed another command than the trusted policy's: the hub stores only the digest, and the
    guard refuses the job as it refuses such a report comment."""
    _text, reasons = judged(through_the_hub(body(lint_command="ruff check src")))
    assert reasons == ["lint: name does not match policy", "lint: command does not match policy"]


EXCEEDS = ["lint: duration_s exceeds policy timeout"]


@pytest.mark.parametrize(
    ("duration", "limit", "stored", "expected"),
    [
        (60.00055, 60.0006, 60000, []),
        (60.00065, 60.0006, 60001, EXCEEDS),
        (60.0006, 60.0006, 60000, []),
        (60.0, 60.0, 60000, []),
        (61.0, 60.0, 61000, EXCEEDS),
    ],
)
def test_the_record_judges_the_duration_against_the_limit_as_the_report_does(
    duration: float, limit: float, stored: int, expected: list[str]
) -> None:
    """The runner rounds the duration in the direction of the run's own comparison with its limit
    (`local_ci_record.duration_ms`), so the report built from the record has the reasons of the report itself, also
    for a fraction of a millisecond on either side of a fractional limit."""
    policy = {**POLICY, "jobs": [{**POLICY["jobs"][0], "timeout_s": limit}, POLICY["jobs"][1]]}
    text = body(lint_duration=duration, lint_timeout=limit)
    alone = a38.verify_report(text, policy, repo=REPO, head=HEAD, private=False)
    assert alone["reasons"] == expected
    answer = through_the_hub(text)
    assert answer["local_ci"][0]["jobs"][0]["duration_ms"] == stored
    _text, reasons = judged(answer, policy)
    assert reasons == expected
    assert runner_ci.duration_ms(duration, limit) == stored


def test_the_order_to_review_1_is_judged_at_the_resolution_of_whole_milliseconds() -> None:
    """A record keeps durations in whole milliseconds and the order to Review 1 is judged at that resolution
    (`local_ci_record.duration_ms`): a run whose latest possible start lies less than one millisecond before the review
    is not refused from the record, though its report alone is; a run one full millisecond earlier is refused."""
    policy = {**POLICY, "jobs": [{**POLICY["jobs"][0], "timeout_s": 600}, POLICY["jobs"][1]]}
    review = "2026-12-01T19:58:31.000Z"
    alone = body(lint_duration=90.00055, lint_timeout=600.0)
    assert a38_guard.report_review_order_reason(alone, review) == a38_guard.REVIEW1_LATER
    within, reasons = judged(through_the_hub(alone), policy)
    assert reasons == []
    assert a38_guard.report_review_order_reason(within, review) is None
    earlier, reasons = judged(through_the_hub(body(lint_duration=90.00155, lint_timeout=600.0)), policy)
    assert reasons == []
    assert a38_guard.report_review_order_reason(earlier, review) == a38_guard.REVIEW1_LATER
