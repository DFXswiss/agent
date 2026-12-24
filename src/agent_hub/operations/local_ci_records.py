"""The local CI record of a `github.comment` that posts a local CI report (docs/platform/pull-request-records.md, "The
local CI record"; check H3g of `agent_hub.operations.register`), behind the switch of its kind,
`pull_records_local_ci`, together with `pull_records` (`taken`) and `records_decide` (`deciding`).

The session that ran the tests posts its local CI report with `github.comment` (`agent a38 run`, marker
`DFX-LOCAL-CI:v1`). Its runner reads the report's machine block (`agent_cli.local_ci`) and names its clear facts beside
the sealed parameters (`local_ci_record` of the registration, `contracts/api/device-operations.request.json`, only
toward a hub of `limits.api` 13 or later): the repository as `owner/name`, the number, the head and the base, the time
the run recorded, whether the repository is private, why the report omitted its jobs, and per job its ID, result, exit
code, duration, time limit and the digest of the job's definition the run executed (`agent_cli.local_ci_gate.
job_digest`, a SHA-256 of its ID, name, command and exact time limit in seconds). Never a command, a job's name or a
file: the hub stores and answers only the digest. The hub adds the runner version of the registering device as it keeps
it (`hub.device.runner_version`, read with the device's features anyway).

A report whose machine block the runner cannot read names only `{repo, number, unreadable: true}` (`Unreadable`), so
the hub knows that the comment is a report.

While `pull_records` or `pull_records_local_ci` is off the hub ignores the field: every registration is decided and
answered as before, whatever `records_decide` says. While both are on, `decide` checks the field of a registration that
passed the local checks, in this order, before anything is written (ADR-1191: one statement by key or one bounded index
range each, no call to GitHub):

- the repository is no listed, coordinated core repository of the task's organization: `not_core`;
- the report is unreadable, or the facts break the closed lists and limits of the columns
  (`agent_hub.records.store.check`): `ci_facts`;
- the hub keeps no row of the pull request: `not_kept`;
- the head is not the head the hub keeps for it: `stale_head`;
- the session's task has no link of the pull request (`hub.core_pull_task`, any role): `not_linked`;
- a local CI record of the same session and run (`ran_at`) exists for the head (`pull_record_local_ci`):
  `local_ci_recorded`.

While `records_decide` is off, every reason refuses nothing: the report's comment is the one that counts, so a record
the hub cannot store never holds the report. The comment is decided as without the field and, accepted, answers the
reason (`local_ci_record: {refused}`), so the session knows that no record was stored; an accepted one with a record
stores it (`agent_hub.operations.review_records.record`, step 5) and answers `local_ci_record: {accepted: true}`.

While `records_decide` is on as well (`deciding`), the record alone counts for a core repository: the report's
comment is never posted. An accepted registration with a record stores it and answers `local_ci_record: {accepted: true,
post: false}` (`ALONE`), and the runner posts nothing (`agent_runner.github.comments`). Every reason but `not_core`
(`ALONE_REFUSING`) refuses the registration (`rejected` with `params_invalid`, `Decision.refuses`) and answers it, so
nothing is posted and nothing is stored: a report that cannot become a record counts for nothing. `not_core` keeps the
comment, as before: the records decide only for a listed coordinated core repository. A reader takes the record
instead of the comment (`agent_hub.records.device_local_ci`).

The decision is a `Decision` of the one path of every kind (`agent_hub.operations.review_records`, field
`local_ci_record`), refused, kept and answered there; its outcome is kept in the detail `local_ci_record` of the
registration's audit row, which a repetition answers. The same report posted again under a new operation ID is the
`duplicate` of the first by the dedupe slot of `github.comment`, before anything is stored. No comparison of comment and
record exists for this kind: while the comment counts the record is in addition, and while the record counts there is no
comment.

The record is what the session ran, not what the guard counts: the guard's own rules - the job set of
`.github/a38.json` with each job's definition (its digest), the order to Review 1 - apply to the record where a reader
takes it, in the shape of the report (`agent_cli.local_ci_gate`). While the record does not decide, the report gate of
the comment (`agent_runner.github.a38_report`) runs when the comment is posted, after the registration, and a refused
comment leaves its record.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from pydantic import Field, StringConstraints

from agent_hub.auth.fields import Strict
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.operations import review_records
from agent_hub.records import kinds, lists, store

Connection = psycopg.Connection[Any]
TYPE = "github.comment"
FIELD = review_records.LOCAL_CI_FIELD
KIND = "local_ci"
REASONS = ("not_core", "ci_facts", "not_kept", "stale_head", "not_linked", "local_ci_recorded")
"""Every reason H3g names (module docstring), in the order they are checked; none refuses the comment while only
`pull_records` is on."""
ALONE_REFUSING = REASONS[1:]
"""The reasons that refuse the registration while `records_decide` is on (module docstring)."""
ALONE = review_records.LOCAL_CI_ALONE
"""`outcome` of a registration that stored its record while the record alone counts: the comment is not posted."""
RECORDED = (
    "SELECT 1 FROM hub.pull_record WHERE repo_id = %(repo)s AND number = %(number)s AND head_sha = %(head)s"
    " AND session_id = %(session)s AND ran_at = %(ran_at)s AND kind = 'local_ci'"
)
"""The local CI record of the session's run at the head, if any (`pull_record_local_ci`, one probe)."""
RAN_AT = "%Y-%m-%dT%H:%M:%SZ"
"""The form of the report's `recorded_at` (`agent_cli.local_ci.RECORDED_RE`)."""

_SHA = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]
_EXIT = Annotated[int, Field(ge=store.EXIT_MIN, le=store.EXIT_MAX)]
_MS = Annotated[int, Field(ge=0, le=lists.MAX_JOB_MS)]


class GivenJob(Strict):
    """One job of `local_ci_record`, in the report's order."""

    id: Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,62}$")]
    result: Literal["pass", "fail", "error", "timeout", "not_applicable"]
    exit_code: _EXIT
    duration_ms: _MS
    timeout_ms: _MS
    digest: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class CiFacts(Strict):
    """`local_ci_record` of a registration of `github.comment` (module docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]
    number: Annotated[int, Field(ge=1, le=2**31 - 1)]
    head_sha: _SHA
    base_sha: _SHA
    ran_at: Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")]
    private: bool
    omitted: Literal["markdown", "readme", "guard_docs"] | None = None
    jobs: Annotated[list[GivenJob], Field(max_length=lists.MAX_JOBS)]

    def facts(self, running: int | None) -> store.CiFacts:
        """The facts the hub stores, with the runner version of the registering device (`running`, None while
        unknown); `ValueError` for a time that is no date."""
        return store.CiFacts(
            base=self.base_sha,
            ran_at=datetime.strptime(self.ran_at, RAN_AT).replace(tzinfo=UTC),
            runner_version=running,
            private=self.private,
            omitted=self.omitted,
            jobs=tuple(
                store.CiJob(job.id, job.result, job.exit_code, job.duration_ms, job.timeout_ms, job.digest)
                for job in self.jobs
            ),
        )


class Unreadable(Strict):
    """`local_ci_record` of a report whose machine block the runner cannot read (module docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]
    number: Annotated[int, Field(ge=1, le=2**31 - 1)]
    unreadable: Literal[True]


def taken(switches: Switches) -> bool:
    """The hub decides local CI records: `pull_records` and the switch of the kind, `pull_records_local_ci`, are on
    (`kinds.stored`, published as `limits.local_ci_record`)."""
    return kinds.stored(switches, KIND)


def deciding(switches: Switches) -> bool:
    """The local CI record alone counts: `records_decide` is on as well as the switches of `taken` (`kinds.decides`,
    published as `limits.local_ci_decides`)."""
    return kinds.decides(switches, KIND)


def decide(
    connection: Connection,
    operation_type: str,
    facts: CiFacts | Unreadable | None,
    *,
    switches: Switches,
    org: UUID,
    wg: UUID,
    task: UUID,
    session: UUID,
    running: int | None,
    now: datetime,
) -> review_records.Decision | None:
    """The decision of check H3g (module docstring), None for every other type, for a registration without
    `local_ci_record` and while the hub does not take local CI records (`taken`)."""
    if operation_type != TYPE or facts is None or not taken(switches):
        return None
    found = _decide(connection, facts, org=org, wg=wg, task=task, session=session, running=running, now=now)
    alone = deciding(switches)
    # while the record alone counts a stored one keeps `ALONE`, and every reason but `not_core` refuses
    accepted_as = ALONE if alone else review_records.ACCEPTED
    return replace(found, accepted_as=accepted_as, refuses=alone and found.reason in ALONE_REFUSING)


def _decide(  # noqa: PLR0911 - one check, its answers in their order
    connection: Connection,
    facts: CiFacts | Unreadable,
    *,
    org: UUID,
    wg: UUID,
    task: UUID,
    session: UUID,
    running: int | None,
    now: datetime,
) -> review_records.Decision:
    repo = connection.execute(review_records.REPO, {"org": org, "repo": facts.repo}).fetchone()
    if repo is None:
        return _reason("not_core")
    if isinstance(facts, Unreadable):
        return _reason("ci_facts")
    try:
        new = store.NewRecord(
            org=org,
            wg=wg,
            repo=repo[0],
            number=facts.number,
            kind=KIND,
            head=facts.head_sha,
            session=session,
            task=task,
            at=now,
            ci=facts.facts(running),
        )
        store.check(new)
    except (HubError, ValueError):
        return _reason("ci_facts")
    params = {"org": org, "repo": repo[0], "number": facts.number, "task": task}
    pull = connection.execute(review_records.PULL_HELD, params).fetchone()
    if pull is None:
        return _reason("not_kept")
    if pull[0] != facts.head_sha:
        return _reason("stale_head")
    if not pull[1]:
        return _reason("not_linked")
    ran_at = new.ci.ran_at if new.ci is not None else None
    found = connection.execute(
        RECORDED,
        {"repo": repo[0], "number": facts.number, "head": facts.head_sha, "session": session, "ran_at": ran_at},
    ).fetchone()
    if found is not None:
        return _reason("local_ci_recorded")
    return review_records.Decision(record=new, field=FIELD)


def _reason(reason: str) -> review_records.Decision:
    return review_records.Decision(reason=reason, field=FIELD)
