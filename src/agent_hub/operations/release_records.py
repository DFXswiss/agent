"""The release record of a `github.comment` (docs/platform/pull-request-records.md, "How a release is recorded", kind
`release`; check H3f (release) of `agent_hub.operations.register`, beside the review record of
`agent_hub.operations.review_records`).

A person starts the release review and the security review of a release pull request's head on its page
(`agent_hub.release.review_page`). The main session of the task that click created gives its result by naming the
parameter `release_record` of a `github.comment` (head, type, outcome, count of findings); its runner names those facts
in clear beside the sealed parameters (`release_record` of the registration,
`contracts/api/device-operations.request.json`), only toward a hub that publishes `limits.release_record` true, which
it does while `pull_records` and the kind's own switch `pull_records_release` are on (`taken`). The text stays the
sealed half: the parameters of the operation, which the hub never reads.

**The task of a started review** (`agent_hub.release.review_runs.of_task`, whatever became of it, every session of it).
Its text is the report of a review, which never reaches GitHub: every `github.comment` of the task is stored as the
review's result or refused, whatever the switches say. In this order:

- the registration names no `release_record`, or the hub takes none: `record_required`;
- it is not of the main session, or names another repository, number, head or type than the task was started for:
  `not_started`;
- the review has its result or was ended: `release_recorded`;
- the facts break the closed lists and limits (`agent_hub.records.store.release_valid`): `release_facts`.

Otherwise the record is stored for the head the review was started for, also when the pull request's head moved since
(the page then shows it as outdated, and the next security review builds on it), the review gets its result in the same
transaction (`review_records.record`, `review_runs.finish`), and the comment is not posted
(`{accepted: true, post: false}`), also while `records_decide` is off.

**No dedupe slot.** The slot of a `github.comment` knows only its repository, number and text, so the same words of
two reviews - of another head or type, or of the review after a failed one - would make the second a `duplicate`
whose record nobody stored. A comment of a started review neither asks nor takes a slot (`Decision.slotless`): the
review has one result (`release_recorded`), and a repetition of the same operation answers as everywhere.

**Every repository.** The hub sees the repository of a comment only in the facts of a record: the parameters are
sealed, and a plain registration names none. So it cannot tell a comment on another repository's pull request from
one on the reviewed release, and refuses both, also after the review ended.

**Every other task** stores no release record: nobody started a review with it. While `taken` holds, a registration
that names one is checked in this order (ADR-1191: one statement by key each, no call to GitHub), otherwise the field
is ignored and the comment posted as without it:

- the repository is no listed, coordinated core repository of the task's organization (`review_records.REPO`):
  `not_core`;
- the facts break the lists and limits: `release_facts`;
- the hub keeps no row of the pull request (`PULL`, key `core_pull_repo_id_number_key`): `not_kept`, or `not_synced`
  while the record alone counts (`records_decide` on as well);
- the pull request is no release pull request (`hub.core_pull.release`): `not_release`;
- the head is not the head the hub keeps for it: `stale_head`;
- otherwise `not_started`.

`not_core` and `not_kept` refuse nothing here: the comment is posted as before and the answer names the reason
(`{refused}` with an accepted comment). Every other reason refuses the registration (`rejected` with `params_invalid`),
after the dedupe slot, so the same comment repeated under a new operation ID is a `duplicate`.

The runner passes a reason its version does not know on in general words
(`agent_runner.operations.release_record.message`).

The decision is a `review_records.Decision` of the field `release_record`, so the registration refuses, stores, keeps
and answers it on the one path of every kind ("One path for every kind" of `agent_hub.operations.review_records`). Its
outcome is kept in the detail `release_record` of the registration's audit row
(`agent_hub.operations.steps.audit_step`) and a repetition answers exactly that (`review_records.ANSWERS`).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import psycopg
from pydantic import Field, StringConstraints

from agent_hub.auth.fields import Strict
from agent_hub.features import Switches
from agent_hub.operations import review_records
from agent_hub.records import kinds, lists, store
from agent_hub.release import review_runs

Connection = psycopg.Connection[Any]
TYPE = "github.comment"
KIND = "release"
FIELD = review_records.RELEASE_FIELD
ALONE = review_records.RELEASE_ALONE
"""`outcome` of a registration that stored its record while the record alone counts: the comment is not posted."""
NOT_SYNCED = "not_synced"
"""`not_kept` while the record alone counts (module docstring): refused, nothing posted; the session repeats it."""
REASONS = (
    "record_required",
    "not_core",
    "release_facts",
    "not_kept",
    NOT_SYNCED,
    "not_release",
    "stale_head",
    "not_started",
    "release_recorded",
)
"""Every reason the check names (module docstring)."""
RETIRED = ("not_preparer",)
"""Reasons an audit row of an earlier hub may keep, which a repetition of its registration still answers."""
ACCEPTING = review_records.ACCEPTING
"""The reasons that store no record and refuse nothing: the comment is posted (module docstring)."""

PULL = (
    "SELECT p.head_sha, p.release FROM hub.core_pull p"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.org_id = %(org)s"
)
"""The kept head of the pull request and whether it is a release pull request (key `core_pull_repo_id_number_key`)."""


class ReleaseFacts(Strict):
    """`release_record` of a registration of `github.comment` (module docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]
    number: Annotated[int, Field(ge=1, le=2**31 - 1)]
    head_sha: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]
    type: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z_]{0,31}$")]
    outcome: Annotated[str, StringConstraints(pattern=r"^[a-z]{1,8}$")]
    findings: Annotated[int, Field(ge=0, le=lists.MAX_RELEASE_FINDINGS)]


def taken(switches: Switches) -> bool:
    """The hub decides release records (`pull_records` and `pull_records_release` on, `kinds.stored`);
    `limits.release_record` of the device state says so."""
    return kinds.stored(switches, KIND)


def decide(
    connection: Connection,
    operation_type: str,
    facts: ReleaseFacts | None,
    *,
    switches: Switches,
    org: UUID,
    task: UUID,
    session: UUID,
    main: bool,
    now: datetime,
) -> review_records.Decision | None:
    """The decision on a `github.comment` (module docstring); None for every other type, and for an ordinary task
    without `release_record` or while the hub takes none. `main`: the registering session is the task's main session."""
    if operation_type != TYPE:
        return None
    named = facts if taken(switches) else None
    run = review_runs.of_task(connection, task)
    if run is not None:
        found = replace(_started(run, named, session=session, main=main, now=now), slotless=True)
    elif named is None:
        return None
    else:
        reason = _ordinary(connection, named, org)
        if reason == "not_kept" and kinds.decides(switches, KIND):  # never posted as a comment while the record counts
            reason = NOT_SYNCED
        found = review_records.Decision(reason=reason)
    return replace(found, field=FIELD, accepted_as=ALONE)


def _started(
    run: review_runs.Run, facts: ReleaseFacts | None, *, session: UUID, main: bool, now: datetime
) -> review_records.Decision:
    """The result of the review the task was started for, or why this comment is none (module docstring)."""
    if facts is None:
        return review_records.Decision(reason="record_required")
    named = (facts.repo.lower(), facts.number, facts.head_sha, facts.type)
    if not main or named != (run.full_name, run.number, run.head, run.type):
        return review_records.Decision(reason="not_started")
    if run.state != review_runs.RUNNING:
        return review_records.Decision(reason="release_recorded")
    release = store.Release(facts.type, facts.outcome, facts.findings, run.base)
    if not store.release_valid(release):
        return review_records.Decision(reason="release_facts")
    new = store.NewRecord(
        org=run.org,
        wg=run.wg,
        repo=run.repo,
        number=run.number,
        kind=KIND,
        head=run.head,
        session=session,
        task=run.task,
        at=now,
        release=release,
    )
    return review_records.Decision(record=new, run=run)


def _ordinary(connection: Connection, facts: ReleaseFacts, org: UUID) -> str:
    """Why a task nobody started for a review stores no release record (module docstring)."""
    repo = connection.execute(review_records.REPO, {"org": org, "repo": facts.repo}).fetchone()
    if repo is None:
        return "not_core"
    if not store.release_valid(store.Release(facts.type, facts.outcome, facts.findings, "-")):
        return "release_facts"
    pull = connection.execute(PULL, {"org": org, "repo": repo[0], "number": facts.number}).fetchone()
    if pull is None:
        return "not_kept"
    if not pull[1]:
        return "not_release"
    return "stale_head" if pull[0] != facts.head_sha else "not_started"
