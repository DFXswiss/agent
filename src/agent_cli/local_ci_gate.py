"""The A38 guard's report gate on the local CI records of a head (docs/platform/pull-request-records.md, "The local CI
record", switch `records_decide` of the hub).

While the hub's switch `records_decide` is on, the local CI record alone counts for a pull request of a listed
coordinated core repository: the report's comment is not posted, and a reader that judges the author's report - the
approval gate of the platform, which carries the guard's judgment (`agent_runner.github.approval_gate`) - reads the
records of the head from the hub (`agent_runner.github.a38_local_ci`) and passes them to `a38_guard.assess_pull`
(`Records`). This module judges them as `a38.verify_report` and the report's facts judge a comment, on the facts a
record keeps:

- the report says the repository is private exactly when it is;
- the run did not record a time more than five minutes in the future (`a38._check_recorded_at`);
- its job IDs are exactly the required IDs of the trusted policy, each once;
- per job: its time limit is the policy's, and it passed (result `pass`, exit code 0, within the policy's limit), or
  it is `not_applicable` with exit code 0 and an omission that authorizes it (`readme` for a job of
  `readme_only_omit`, `markdown` for every job);
- the base it names is the pull request's base (or another base the snapshot allows, `PullSnapshot.report_bases`);
- an omission is named exactly when a job is `not_applicable`, and the change set GitHub lists is one of that kind
  (`a38._accepted_omit_reasons`, the independent confirmation of the omission).

A record keeps no job name, no command and no prose (the hub stores no command): the job's ID binds its name and
command in the trusted policy, which the device that ran the jobs read (`agent a38 run`). `choose` takes the newest
record of the head that meets the gate, as the guard takes the newest qualifying author report; the records of a head
are stored only for a session whose task has a link of the pull request (`agent_hub.operations.local_ci_records`), which
takes the place of the author's account. A read that failed (`Records.unread`) counts no record: fail closed.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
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
MISMATCH = "report outcome does not match the pull request"


@dataclass(frozen=True)
class Job:
    """One job of a local CI record."""

    id: str
    result: str
    exit_code: int
    duration_ms: int
    timeout_ms: int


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


def _ms(seconds: object) -> int | None:
    """A policy's time limit in whole milliseconds, as the runner names a record's (`round`), None when it is none."""
    if isinstance(seconds, bool) or not isinstance(seconds, int | float) or not math.isfinite(seconds):
        return None
    return round(float(seconds) * 1000)


def _job_reasons(
    ident: str, policy_job: Mapping[str, Any], job: Job, *, omit: set[str], omitted: str | None
) -> list[str]:
    """The reasons of one required job (module docstring); empty when it meets the gate."""
    reasons: list[str] = []
    limit = _ms(policy_job.get("timeout_s"))
    if limit is None or job.timeout_ms != limit:
        reasons.append(f"{ident}: timeout_s does not match policy")
    if job.result == "not_applicable":
        authorized = omitted == "markdown" or (omitted == "readme" and ident in omit)
        if not authorized:
            reasons.append(f"{ident}: not_applicable is not authorized")
        elif job.exit_code != 0:
            reasons.append(f"{ident}: exit_code is {job.exit_code}")
        return reasons
    if job.result != "pass":
        reasons.append(f"{ident}: result is {job.result}")
    if job.exit_code != 0:
        reasons.append(f"{ident}: exit_code is {job.exit_code}")
    if limit is not None and job.duration_ms > limit:
        reasons.append(f"{ident}: duration_s exceeds policy timeout")
    return reasons


def _outcome_reasons(record: Record, *, bases: Sequence[str], changed_paths: Sequence[str] | None) -> list[str]:
    """The base and the omission of the record against the pull request (module docstring)."""
    reasons: list[str] = []
    if record.base_sha not in bases:
        reasons.append(MISMATCH)
    not_applicable = any(job.result == "not_applicable" for job in record.jobs)
    if not not_applicable:
        if record.omitted is not None:
            reasons.append("report states an omission without not_applicable")
        return reasons
    accepted = a38._accepted_omit_reasons(changed_paths) if changed_paths is not None else frozenset()
    if record.omitted is None or OMITTED.get(record.omitted) not in accepted:
        reasons.append("report omission does not match the change set")
    return reasons


def record_reasons(
    record: Record,
    policy: Mapping[str, Any],
    *,
    private: bool,
    bases: Sequence[str],
    changed_paths: Sequence[str] | None,
    now: datetime | None = None,
) -> list[str]:
    """Why `record` is no report the gate accepts for the pull request (module docstring); empty when it is one.
    `bases`: the pull request's base and every other base the snapshot allows."""
    try:
        required = a38._policy_required_ids(policy)
        by_id = a38._policy_jobs_by_id(policy)
    except a38.A38Error as error:
        return [str(error)]
    reasons: list[str] = []
    if record.private is not private:
        reasons.append("private does not match expected")
    if record.ran_at > (now or datetime.now(UTC)) + a38.FUTURE_SKEW:
        reasons.append("recorded_at is more than 5 minutes in the future")
    ids = [job.id for job in record.jobs]
    if sorted(ids) != sorted(required) or len(set(ids)) != len(ids):
        reasons.append("required ids do not match policy")
    jobs = {job.id: job for job in record.jobs}
    omit = set(policy.get("readme_only_omit") or [])
    for ident in required:
        job = jobs.get(ident)
        if job is None:
            reasons.append(f"{ident}: missing run")
            continue
        reasons.extend(_job_reasons(ident, by_id[ident], job, omit=omit, omitted=record.omitted))
    reasons.extend(_outcome_reasons(record, bases=bases, changed_paths=changed_paths))
    return reasons


def choose(
    found: Records,
    policy: Mapping[str, Any],
    *,
    private: bool,
    bases: Sequence[str],
    changed_paths: Sequence[str] | None,
    now: datetime | None = None,
) -> tuple[Record | None, list[str]]:
    """The newest record that meets the gate with no reasons; else None with the reasons of the newest record, or why
    there is none (`NONE_RECORDED`, `UNREAD`)."""
    if found.unread is not None:
        return None, [UNREAD.format(why=found.unread)]
    newest: list[str] | None = None
    for record in found.records:
        reasons = record_reasons(record, policy, private=private, bases=bases, changed_paths=changed_paths, now=now)
        if not reasons:
            return record, []
        if newest is None:
            newest = reasons
    return None, newest or [NONE_RECORDED]


def latest_start(record: Record) -> float | None:
    """The latest time the record's run can have started (seconds since the epoch): its end, truncated to the second,
    plus one second minus its longest job (`a38_guard.report_review_order_reason`); None for a duration that is no
    time."""
    longest = max((job.duration_ms for job in record.jobs), default=0) / 1000
    if not math.isfinite(longest) or longest < 0:
        return None
    return record.ran_at.timestamp() + 1.0 - longest
