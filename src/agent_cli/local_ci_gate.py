"""The hub's local CI records of a head in the shape of the author's local CI reports
(docs/platform/pull-request-records.md, "The local CI record", switch `records_decide` of the hub).

While the hub's switch `records_decide` is on, the local CI record alone counts for a pull request of a listed
coordinated core repository: the report's comment is not posted, and a reader that judges the author's report - the
approval gate of the platform, which carries the guard's judgment (`agent_runner.github.approval_gate`) - reads the
records of the head from the hub (`agent_runner.github.a38_local_ci`) and passes them to `a38_guard.assess_pull`
(`Records`). This module decides nothing: it writes each record as the report comment its run would have posted
(`as_comments`), and the guard judges those exactly as it judges report comments - its selection of the newest
qualifying report (`a38_guard.select_gate_report`), the report gate (`a38.verify_report` and the report's facts) and the
order to Review 1 (`a38_guard.report_review_order_reason`).

A record keeps no job name, no command and no prose (the hub stores no command). Per job it keeps the digest of the
job's definition the run executed (`job_digest`: the runner that registered the report computed it from the report's
machine block, which names the job's ID, name, command and time limit as the trusted policy of the run gave them). The
report written here names the trusted policy's name and command of a job exactly when the record's digest is the digest
of that policy job, and `MISMATCH` as name and command otherwise, so `a38.verify_report` refuses that job ("name does
not match policy", "command does not match policy") as it refuses a report whose run executed another definition. The
time limit is the policy's exact one when the digests are equal and the record's milliseconds are that limit rounded
(`millis`), else the record's own, which `a38.verify_report` then refuses; the duration is the exact decimal of the
record's milliseconds (`seconds`), which the runner rounded in the direction of the run's own comparison with its limit
(`agent_runner.operations.local_ci_record.duration_ms`). So the order to Review 1 is judged at the record's
resolution of whole milliseconds: it still refuses only a run that surely started before the review and never one that
started after it, and a run whose latest possible start lies less than one millisecond before the review is not
refused (`duration_ms`). The run's time is the
record's `ran_at`, the comment's time as well; its author the pull request's author, whose place the session takes whose
task has a link of the pull request (`agent_hub.operations.local_ci_records`). The changed paths the report names are
the guard's own inventory of the pull request, since a record keeps only the reason of an omission. A read that failed
(`Records.unread`) gives no report: fail closed, with `UNREAD` as the reason.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from . import a38

OMITTED = {
    "markdown": "markdown-only change set",
    "readme": "README-only change set",
    "guard_docs": "guard-docs change set",
}
"""The record's codes of an omission as the report names them (`agent_cli.local_ci.OMITTED_REASONS`)."""
NONE_RECORDED = "no local CI record of this head"
UNREAD = "local CI records unreadable: {why}"
MISMATCH = "definition digest does not match policy"
"""The name and command of a job whose digest is not the digest of the trusted policy's job (module docstring)."""
RECORDED = "%Y-%m-%dT%H:%M:%SZ"
"""The form of a report's `recorded_at` and a comment's `created_at`."""


@dataclass(frozen=True)
class Job:
    """One job of a local CI record: its ID, result, exit code, duration and time limit in milliseconds and the digest
    of its definition (`job_digest`)."""

    id: str
    result: str
    exit_code: int
    duration_ms: int
    timeout_ms: int
    digest: str


@dataclass(frozen=True)
class Record:
    """One local CI record of the head: the time its run recorded (`ran_at`, UTC), the base it names, whether the
    report says the repository is private, why it omitted its jobs (`OMITTED`, None for none) and its jobs."""

    ran_at: datetime
    base_sha: str
    private: bool
    omitted: str | None
    jobs: tuple[Job, ...]


@dataclass(frozen=True)
class Records:
    """The hub's local CI records of the head, newest run first; `unread` names why they could not be read while the
    records decide (nothing counts then)."""

    records: tuple[Record, ...] = ()
    unread: str | None = None


def job_digest(ident: str, name: str, command: str, timeout_s: float) -> str:
    """The digest of one job's definition: SHA-256 in lower-case hex of its canonical form, the compact JSON array
    `[id, name, command, time limit in seconds]` in UTF-8, the time limit as the exact JSON float the policy and the
    report name (`60` and `60.0` are one form, `60.0004` stays `60.0004`). The one definition of the form: the runner
    that registers a report computes it from the report's machine block (`agent_runner.operations.local_ci_record`),
    and `as_comments` from the trusted policy."""
    text = json.dumps([ident, name, command, float(timeout_s)], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def millis(seconds: float) -> int:
    """A time limit in whole milliseconds, rounded half to even on the exact decimal of the value's text, so no float
    product tips it; the runner keeps it in the record and the reader checks the record against the policy with it."""
    return int((Decimal(str(seconds)) * 1000).to_integral_value(rounding=ROUND_HALF_EVEN))


def seconds(value_ms: int) -> float:
    """Whole milliseconds of a record as seconds: the nearest float to their exact decimal."""
    return float(Decimal(value_ms) / 1000)


def _trusted(job: Mapping[str, Any]) -> tuple[str, str, float, str] | None:
    """The name, command, time limit in seconds and digest of one job of the trusted policy; None for a job without
    them."""
    ident, name, command, limit = job.get("id"), job.get("name"), job.get("command"), job.get("timeout_s")
    if not isinstance(ident, str) or not isinstance(name, str) or not isinstance(command, str):
        return None
    if isinstance(limit, bool) or not isinstance(limit, int | float) or not math.isfinite(limit):
        return None
    return name, command, float(limit), job_digest(ident, name, command, float(limit))


def _run(job: Job, trusted: Mapping[str, tuple[str, str, float, str]]) -> dict[str, Any]:
    """One run of the report's machine block (`a38._run_entry`): the policy's name and command when the digests are
    equal, else `MISMATCH`. The time limit is the policy's exact one when the digests are equal and the record's
    milliseconds are that limit rounded, else the record's own milliseconds, which `a38.verify_report` then compares
    with the policy."""
    found = trusted.get(job.id)
    matched = found is not None and found[3] == job.digest
    name, command = (found[0], found[1]) if found is not None and matched else (MISMATCH, MISMATCH)
    exact = found is not None and matched and millis(found[2]) == job.timeout_ms
    return a38._run_entry(
        ident=job.id,
        name=name,
        command=command,
        result=job.result,
        exit_code=job.exit_code,
        duration_s=seconds(job.duration_ms),
        timeout_s=found[2] if found is not None and exact else seconds(job.timeout_ms),
    )


def _body(
    record: Record, trusted: Mapping[str, tuple[str, str, float, str]], pull: tuple[str, str], changed: Any
) -> str:
    """The report comment of one record (module docstring); `pull` is `(repository, head)`."""
    repo, head = pull
    omit = OMITTED.get(record.omitted or "")
    payload = a38._build_report_dict(
        repo=repo,
        head=head,
        private=record.private,
        recorded_at=record.ran_at.strftime(RECORDED),
        required=[job.id for job in record.jobs],
        runs=[_run(job, trusted) for job in record.jobs],
        base=record.base_sha,
        changed_paths=changed,
        omit_reason=omit,
        readme_only=record.omitted == "readme",
        markdown_only=record.omitted == "markdown",
    )
    return a38.report_text(payload, base_sha=record.base_sha, changed_paths=changed, omit_reason=omit)


def as_comments(
    found: Records,
    policy: Mapping[str, Any] | None,
    *,
    pull: tuple[str, str, int],
    changed_paths: Sequence[str] | None,
) -> list[dict[str, Any]]:
    """The records of `found` as the report comments of the pull request's author (module docstring), newest first;
    `pull` is `(repository, head, author's account ID)`. Nothing for a read that failed (`Records.unread`) and for a
    record that cannot be written as a report (the guard's parser refuses it), so it gives no report."""
    if found.unread is not None:
        return []
    jobs = policy.get("jobs") if isinstance(policy, Mapping) else None
    trusted: dict[str, tuple[str, str, float, str]] = {}
    for job in jobs if isinstance(jobs, list) else []:
        definition = _trusted(job) if isinstance(job, Mapping) else None
        if definition is not None:
            trusted[str(job["id"])] = definition
    repo, head, author = pull
    changed = list(changed_paths) if changed_paths is not None else None
    comments: list[dict[str, Any]] = []
    for index, record in enumerate(found.records):
        try:
            body = _body(record, trusted, (repo, head), changed)
        except (a38.A38Error, ValueError):
            continue  # a record the report's parser refuses is no report
        comments.append(
            {
                "id": len(found.records) - index,
                "user": {"id": author},
                "body": body,
                "created_at": record.ran_at.strftime(RECORDED),
            }
        )
    return comments


def absent(found: Records) -> str:
    """Why no record of `found` is a report the guard takes: `UNREAD` for a read that failed, else `NONE_RECORDED`."""
    return NONE_RECORDED if found.unread is None else UNREAD.format(why=found.unread)
