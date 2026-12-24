"""The release record of a `github.comment` (docs/platform/pull-request-records.md, "What a record is", kind `release`;
check H3f (release) of `agent_hub.operations.register`, beside the review record of
`agent_hub.operations.review_records`).

The session that prepared a release posts what it prepared - the release review of the release pull request's head or
its security review - as a comment today. It records it by naming the parameter `release_record` of that
`github.comment` (head, type, outcome, count of findings); its runner names those facts in clear beside the sealed
parameters (`release_record` of the registration, `contracts/api/device-operations.request.json`), only toward a hub
that publishes `limits.release_record` true, which it does while `pull_records` and the kind's own switch
`pull_records_release` are on. The comment's text stays the sealed half: the parameters of the operation, which the hub
never reads.

The states of the owner's decision of 2026-12-23 (one hard switch, no comparison), with the kind's switch:

- `pull_records` or `pull_records_release` off: the field is ignored (a runner does not even send it) and the comment
  is posted exactly as before.
- both on, `records_decide` off: the hub stores the record and the comment is still posted
  (`{accepted: true, post: true}`).
- all three on: the record alone counts (`{accepted: true, post: false}`): the device posts no comment and the
  operation's result says so. The records people write by hand on GitHub and a repository's own release gate stay
  untouched.

The checks, in this order, before anything is written (ADR-1191: one statement by key or one bounded probe each, no
call to GitHub):

- the repository is no listed, coordinated core repository of the task's organization (`review_records.REPO`):
  `not_core`;
- the facts break the closed lists and limits (`agent_hub.records.store.check`): `release_facts`;
- the hub keeps no row of the pull request (`PULL`, key `core_pull_repo_id_number_key`): `not_kept`, or `not_synced`
  while the record alone counts (`records_decide` on as well);
- the pull request is no release pull request (`hub.core_pull.release`, its head branch is a release branch):
  `not_release`;
- the head is not the head the hub keeps for it: `stale_head`;
- the session's task has no link of the pull request (`hub.core_pull_task`, any role): `not_preparer`;
- a release record of the same type exists for the head (`store.release_recorded`, `pull_record_release`):
  `release_recorded`.

`not_core` and `not_kept` refuse nothing: the hub has nowhere to store the record, the comment is posted as before and
the answer names the reason (`{refused}` with an accepted comment). While the record alone counts, a listed coordinated
core repository whose pull request the hub has not read yet would post the comment the record replaces, so that case
is `not_synced` instead: refused, nothing posted, and the session repeats the comment once the hub keeps the pull
request (`agent_runner.operations.release_record.REFUSED_SENTENCES`). Every other reason refuses the registration
(`rejected` with `params_invalid`), after the dedupe slot, so the same comment repeated under a new operation ID is a
`duplicate`. `PULL` holds the pull request's row to the end of the registration, after the task's row, as
`review_records.PULL_HELD` does. The record's base is the base branch the hub keeps for the pull request, never one the
session names.

The decision is a `review_records.Decision` of the field `release_record`, so the registration refuses, stores, keeps
and answers it on the one path of every kind ("One path for every kind" of `agent_hub.operations.review_records`):
`accepted_as` is `ALONE` while the record alone counts (`agent_hub.records.kinds.decides`). Its outcome is kept in the
detail `release_record` of the registration's audit row (`agent_hub.operations.steps.audit_step`) and a repetition
answers exactly that (`review_records.ANSWERS`).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import psycopg
from pydantic import Field, StringConstraints

from agent_hub.auth.fields import Strict
from agent_hub.features import Switches
from agent_hub.operations import review_records
from agent_hub.records import kinds, lists, store

Connection = psycopg.Connection[Any]
TYPE = "github.comment"
KIND = "release"
FIELD = review_records.RELEASE_FIELD
ALONE = review_records.RELEASE_ALONE
"""`outcome` of a registration that stored its record while the record alone counts: the comment is not posted."""
NOT_SYNCED = "not_synced"
"""`not_kept` while the record alone counts (module docstring): refused, nothing posted; the session repeats it."""
REASONS = (
    "not_core",
    "release_facts",
    "not_kept",
    NOT_SYNCED,
    "not_release",
    "stale_head",
    "not_preparer",
    "release_recorded",
)
"""Every reason the check names (module docstring), in the order they are checked (`not_synced` in the place of
`not_kept` while the record alone counts)."""
ACCEPTING = review_records.ACCEPTING
"""The reasons that store no record and refuse nothing: the comment is posted (module docstring)."""

PULL = (
    "SELECT p.head_sha, p.release, p.base, EXISTS (SELECT 1 FROM hub.core_pull_task ct WHERE ct.repo_id = p.repo_id"
    " AND ct.number = p.number AND ct.task_id = %(task)s)"
    " FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.org_id = %(org)s"
    " FOR NO KEY UPDATE OF p"
)
"""The kept head of the pull request, whether it is a release pull request, its base and whether the session's task
has a link of it (key `core_pull_repo_id_number_key`, then the links by `core_pull_task_pull`), the row held to the end
of the registration."""


class ReleaseFacts(Strict):
    """`release_record` of a registration of `github.comment` (module docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]
    number: Annotated[int, Field(ge=1, le=2**31 - 1)]
    head_sha: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]
    type: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z_]{0,31}$")]
    outcome: Annotated[str, StringConstraints(pattern=r"^[a-z]{1,8}$")]
    findings: Annotated[int, Field(ge=0, le=lists.MAX_RELEASE_FINDINGS)]


@dataclass(frozen=True)
class _Scope:
    """Whom the record is of: the organization, workgroup, task and session of the registration and its time."""

    org: UUID
    wg: UUID
    task: UUID
    session: UUID
    now: datetime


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
    wg: UUID,
    task: UUID,
    session: UUID,
    now: datetime,
) -> review_records.Decision | None:
    """The decision on a release record (module docstring), None for every other type, for a registration without
    `release_record` and while `pull_records` or `pull_records_release` is off; the record alone counts exactly while
    `records_decide` is on as well (`kinds.decides`)."""
    if operation_type != TYPE or facts is None or not taken(switches):
        return None
    scope = _Scope(org=org, wg=wg, task=task, session=session, now=now)
    found = _decide(connection, facts, scope)
    decides = kinds.decides(switches, KIND)
    if decides and found.reason == "not_kept":  # the record alone would count: never posted as a comment instead
        found = replace(found, reason=NOT_SYNCED)
    alone = found.record is not None and decides
    return replace(found, field=FIELD, accepted_as=ALONE if alone else review_records.ACCEPTED)


def _decide(  # noqa: PLR0911 - one check, its answers in their order
    connection: Connection, facts: ReleaseFacts, scope: _Scope
) -> review_records.Decision:
    repo = connection.execute(review_records.REPO, {"org": scope.org, "repo": facts.repo}).fetchone()
    if repo is None:
        return review_records.Decision(reason="not_core")
    params = {"org": scope.org, "repo": repo[0], "number": facts.number, "task": scope.task}
    if not _valid(facts):
        return review_records.Decision(reason="release_facts")
    pull = connection.execute(PULL, params).fetchone()
    if pull is None:
        return review_records.Decision(reason="not_kept")
    if not pull[1]:
        return review_records.Decision(reason="not_release")
    if pull[0] != facts.head_sha:
        return review_records.Decision(reason="stale_head")
    if not pull[3]:
        return review_records.Decision(reason="not_preparer")
    if store.release_recorded(connection, repo[0], facts.number, facts.head_sha, facts.type):
        return review_records.Decision(reason="release_recorded")
    new = store.NewRecord(
        org=scope.org,
        wg=scope.wg,
        repo=repo[0],
        number=facts.number,
        kind=KIND,
        head=facts.head_sha,
        session=scope.session,
        task=scope.task,
        at=scope.now,
        release=store.Release(facts.type, facts.outcome, facts.findings, _base(pull[2])),
    )
    return review_records.Decision(record=new)


def _base(found: object) -> str:
    """The base the hub keeps: `hub.core_pull.base` is NOT NULL with 1 to 255 bytes (migration
    `20261214110324_core_pulls`), the bound of `release_base`; anything else is a broken row, never stored as text."""
    if not isinstance(found, str):
        raise TypeError("hub.core_pull.base")
    return found


def _valid(facts: ReleaseFacts) -> bool:
    """The facts the session names within the closed lists and limits of the store (`store.release_valid`); the base
    is the hub's own, which fits the store's bound as `hub.core_pull.base` does."""
    return store.release_valid(store.Release(facts.type, facts.outcome, facts.findings, "-"))
