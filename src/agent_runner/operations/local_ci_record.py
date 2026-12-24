"""The clear facts of a local CI record the runner names for the hub, and the hub's answer it passes on
(docs/platform/pull-request-records.md, "The local CI record").

The session that ran the tests posts its local CI report with `github.comment` (`agent a38 run`, marker
`DFX-LOCAL-CI:v1`); the parameters are sealed for the hub. This device decides nothing about a record (rule E-76): it
reads the report's machine block with the guard's own parser (`agent_cli.local_ci.parse_comment`) and names its facts in
clear beside the sealed parameters, and the hub checks and stores them (`agent_hub.operations.local_ci_records`, check
H3g).

- `field(op_type, params, enabled=...)`: `local_ci_record` of the registration of a `github.comment` whose body is a
  local CI report of schema `dfx-local-ci/v2` (the schema that names the base) of the same repository, only towards a
  hub that takes it (`hub_takes`, `limits.api` `HUB_API` and `limits.local_ci_record` true); empty otherwise. The
  facts: the repository and number of the comment, the report's head and base, the time it recorded (`ran_at`), whether
  it says the repository is private, why it omitted its jobs (`OMITTED`) and per job its ID, result, exit code,
  duration and time limit in milliseconds and the digest of the job's definition the run executed
  (`agent_cli.local_ci_gate.job_digest` of the ID, name, command and exact time limit in seconds the report names) -
  never a command, a job's name or a file. A report the parser refuses, of
  schema `dfx-local-ci/v1`, of another repository, with more than `MAX_JOBS` jobs or a time out of the bounds of the
  hub's columns names only `{repo, number, unreadable: true}` (`UNREADABLE`), so the hub knows that the comment is a
  report.
- `parse(value)`: the hub's answer `local_ci_record` to an accepted registration - `{accepted: true}` (the record is
  stored, the comment is posted), `{accepted: true, post: false}` (`alone`: the hub's switch `records_decide` is on and
  the record alone counts, so the comment is not posted) or `{refused: <reason>}` (the comment stands, the hub stored no
  record); any reason of the form `review_record.REASON_RE`. While only `pull_records` is on no reason of H3g refuses
  the comment; while `records_decide` is on a rejected answer (`params_invalid`) names the reason (`parse_refused`),
  whose sentence the session reads (`refusal`).
- `kept(stored, reason, alone=...)` / `result(checked)`: what of an accepted answer the pipeline keeps with the checks,
  and the field `local_ci_record` the comment's result names from it (`agent_runner.github.comments`), so the session
  reads whether its record was stored and, with `posted: false`, that no comment was posted. `alone(checked)`: whether
  the executor posts nothing.

This device decides nothing about the switch: it posts no comment only when the hub's answer says so.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any

from agent_runner.operations import record_kinds, review_record

TYPE = "github.comment"
KIND = "local_ci"
"""The kind of record (`record_kinds.KINDS`)."""
DATA = "local_ci_record"
"""The key of the facts in the registration and of the hub's answer."""
HUB_API = 13
"""`limits.api` of a hub that takes `local_ci_record`."""
MARKER = "<!-- DFX-LOCAL-CI:v1 -->"
"""The report's begin marker (`agent_cli.local_ci.BEGIN_MARK`), looked for before the parser is loaded."""
SCHEMA = "dfx-local-ci/v2"
MAX_JOBS = 32
"""The most jobs of a record (`agent_hub.records.lists.MAX_JOBS`)."""
MILLIS_MAX = 2**31 - 1
"""The longest duration or time limit in milliseconds the hub keeps (`agent_hub.records.lists.MAX_JOB_MS`)."""
EXIT_BOUND = 2**31
"""Exit codes lie in `[-EXIT_BOUND, EXIT_BOUND)`: an `integer` of the hub."""
OMITTED = {
    "markdown-only change set": "markdown",
    "README-only change set": "readme",
    "guard-docs change set": "guard_docs",
}
"""The report's reasons of an omission (`agent_cli.local_ci.OMITTED_REASONS`) as the codes the hub keeps."""

SENTENCES: Mapping[str, str] = {
    "not_core": "The hub keeps no row of the pull requests of this repository, so it stored no local CI record.",
    "ci_facts": "The report's facts are outside the bounds of a local CI record, so the hub stored none.",
    "not_kept": "The hub keeps no row of this pull request yet, so it stored no local CI record.",
    "stale_head": "The report names another head than the one the hub keeps, so it stored no local CI record.",
    "not_linked": "This session's task has no link of this pull request, so the hub stored no local CI record.",
    "local_ci_recorded": "A local CI record of this run exists for this head already.",
}
"""The hub's reasons of H3g with their sentences; while only `pull_records` is on, the comment is posted in each."""
UNKNOWN_SENTENCE = "The hub stored no local CI record of this report."
ALONE_SENTENCE = "The local CI record alone counts for this repository, so the report was not posted."
"""Added to the sentence of a refusal while the hub's switch `records_decide` is on (`refusal`)."""
ALONE = {"accepted": True, "post": False}
"""The hub's answer of a record stored while the record alone counts."""


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `local_ci_record` in a registration: `limits.api` `HUB_API` or more and `limits.local_ci_record`
    exactly true, which the hub publishes while it stores local CI records (`record_kinds.stored`)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    if not isinstance(value, int) or isinstance(value, bool) or value < HUB_API:
        return False
    return record_kinds.stored(desired, KIND)


def duration_ms(duration_s: float, timeout_s: float) -> int | None:
    """The duration in whole milliseconds, rounded in the direction of the run's own comparison with its time limit;
    None beyond the hub's bound.

    The report built from the record (`agent_cli.local_ci_gate`) names the policy's exact limit and the duration
    rebuilt from these milliseconds (`local_ci_gate.seconds`), and `a38.verify_report` refuses a duration above the
    limit. For a duration d within its limit l (d <= l) the record keeps floor(d), for one beyond it (d > l)
    ceil(d), so floor(d) <= d <= l and ceil(d) >= d > l: the rebuilt duration is within the limit exactly for a run
    within it and beyond it exactly for a real overrun, whatever the fraction of a millisecond is. Both sides are
    exact decimals of the values' text (`Decimal(str(value))`), so no float product tips the comparison or the
    rounding, and the rebuilt seconds are the exact decimal of the milliseconds as well; rounding to the nearest float
    keeps the order of exact decimals.

    A local CI record keeps durations in whole milliseconds, and the order to Review 1
    (`agent_cli.a38_guard.report_review_order_reason`, the latest possible start `recorded_at` plus one second minus
    the longest duration) is judged at that resolution. The rule stays true: it refuses only a run that surely started
    before the review, and a run that started after it is never refused, because a duration rounded down only moves the
    latest possible start later, by less than one millisecond. The one consequence: a run whose latest possible start
    lies less than one millisecond before the review is not refused; that is the record's resolution. A finer unit
    would only move the same boundary, and a stricter one would refuse a valid run. Rounded up, the start moves
    earlier, which never admits a run the report alone would refuse."""
    exact, limit = Decimal(str(duration_s)), Decimal(str(timeout_s))
    if not exact.is_finite() or not limit.is_finite():
        return None
    rounding = ROUND_CEILING if exact > limit else ROUND_FLOOR
    value = int((exact * 1000).to_integral_value(rounding=rounding))
    return value if 0 <= value <= MILLIS_MAX else None


def _timeout_ms(timeout_s: float) -> int | None:
    """The time limit in whole milliseconds (`agent_cli.local_ci_gate.millis`, the form the reader checks the record's
    milliseconds against), None beyond the hub's bound."""
    from agent_cli import local_ci_gate  # noqa: PLC0415 - only a report loads the guard's code

    if not Decimal(str(timeout_s)).is_finite():
        return None
    value = local_ci_gate.millis(timeout_s)
    return value if 0 <= value <= MILLIS_MAX else None


def _jobs(report: Any) -> list[dict[str, Any]] | None:
    """The report's jobs as the registration names them, each with the digest of the definition the run executed
    (`agent_cli.local_ci_gate.job_digest` of its ID, name, command and exact time limit in seconds, the one canonical
    form the judging side compares with the trusted policy); None when one is out of the hub's bounds."""
    from agent_cli import local_ci_gate  # noqa: PLC0415 - only a report loads the guard's code

    jobs: list[dict[str, Any]] = []
    for run in report.runs:
        duration, timeout = duration_ms(run.duration_s, run.timeout_s), _timeout_ms(run.timeout_s)
        if duration is None or timeout is None or timeout < 1 or not -EXIT_BOUND <= run.exit_code < EXIT_BOUND:
            return None
        jobs.append(
            {
                "id": run.id,
                "result": run.result,
                "exit_code": run.exit_code,
                "duration_ms": duration,
                "timeout_ms": timeout,
                "digest": local_ci_gate.job_digest(run.id, run.name, run.command, run.timeout_s),
            }
        )
    return jobs


def facts_of(repo: str, number: int, body: str) -> dict[str, Any] | None:
    """The clear facts of the local CI report `body` posted on pull request `number` of `repo` (module docstring), None
    when it names none."""
    if MARKER not in body:
        return None
    from agent_cli import local_ci  # noqa: PLC0415 - only a report loads the guard's parser

    try:
        report = local_ci.parse_comment(body)
    except local_ci.LocalCiError:
        return None
    if report.schema != SCHEMA or report.base is None or report.repo.lower() != repo.lower():
        return None
    if len(report.runs) > MAX_JOBS:
        return None
    jobs = _jobs(report)
    if jobs is None:
        return None
    found: dict[str, Any] = {
        "repo": repo,
        "number": number,
        "head_sha": report.head,
        "base_sha": report.base,
        "ran_at": report.recorded_at,
        "private": report.private,
        "jobs": jobs,
    }
    if report.omitted is not None:
        found["omitted"] = OMITTED[report.omitted]
    return found


def field(op_type: str, params: Mapping[str, Any], *, enabled: bool) -> dict[str, Any]:
    """`local_ci_record` of a checked `github.comment` of a local CI report towards a hub that takes it (`enabled`;
    module docstring); empty otherwise and for every other type."""
    body = params.get("body")
    if not enabled or op_type != TYPE or not isinstance(body, str) or MARKER not in body:
        return {}
    repo, number = str(params["repo"]), int(params["number"])
    found = facts_of(repo, number, body)
    return {DATA: {"repo": repo, "number": number, "unreadable": True} if found is None else found}


def message(reason: str) -> str:
    """`local_ci_record=<reason>: <sentence>`; the generic `UNKNOWN_SENTENCE` for a reason this runner does not
    know."""
    return f"{DATA}={reason}: {SENTENCES.get(reason, UNKNOWN_SENTENCE)}"


def refusal(reason: str) -> str:
    """The sentence of a registration the hub rejected for its local CI record (`records_decide` on): `message` and
    `ALONE_SENTENCE`."""
    return f"{message(reason)} {ALONE_SENTENCE}"


def parse(value: object) -> tuple[bool, str | None]:
    """The field of an accepted answer: `(True, None)` for a stored record (also `ALONE`), `(False, reason)` for a
    comment accepted without one, `(False, None)` when the answer names none; `ValueError` otherwise
    (`review_record.parse`, the same form)."""
    if value == ALONE:
        return True, None
    return review_record.parse(value)


def parse_refused(value: object) -> str | None:
    """The reason of a rejected answer's `local_ci_record` (`{refused}`), None when absent; `ValueError` otherwise."""
    return review_record.parse_refused(value)


def kept(stored: bool, reason: str | None, *, alone: bool = False) -> dict[str, Any]:
    """What of an accepted answer of a `github.comment` the pipeline keeps with the checks (`DATA`): the stored record
    (`ALONE` when the record alone counts) or the reason the hub stored none; empty when the answer named neither."""
    if stored:
        return {DATA: dict(ALONE) if alone else {"accepted": True}}
    if reason is not None:
        return {DATA: {"refused": reason}}
    return {}


def alone(checked: Mapping[str, Any] | None) -> bool:
    """Whether the hub stored the record and the comment is not posted (`ALONE` kept, `kept`)."""
    return (checked or {}).get(DATA) == ALONE


def result(checked: Mapping[str, Any] | None) -> dict[str, Any]:
    """The field `local_ci_record` of the comment's result (`contracts/ops/objects.json` `result_github_comment`) from
    what the pipeline kept (`kept`): `{accepted: true}`, `{accepted: true, posted: false}` when the record alone
    counts, or `{refused, message}` with the session's sentence; empty when nothing was kept or the kept value is out
    of form."""
    found = (checked or {}).get(DATA)
    if alone(checked):
        return {DATA: {"accepted": True, "posted": False}}
    try:
        stored, reason = parse(found)
    except ValueError:
        return {}
    if stored:
        return {DATA: {"accepted": True}}
    if reason is not None:
        return {DATA: {"refused": reason, "message": message(reason)}}
    return {}
