"""A session's notice record (docs/platform/pull-request-records.md, "Closing and notice records"; check H3h of
`agent_hub.operations.register`), behind the switches `pull_records` and `pull_records_notice` (`kinds.level`).

The parameters of `github.update_issue` and `github.update_pull_request` are sealed for the hub. A session that closes a
pull request (`state` closed) or records a person-wait (a label `waits-for:<login>`) names its reason in the optional
parameter `notice`; its runner names the clear facts beside the sealed parameters (`notice_record` of the registration,
`contracts/api/device-operations.request.json`, only toward a hub of `limits.api` 13 or later): the repository as
`owner/name`, the number, whether the update closes the pull request and the login of the label. The hub never reads
the sealed parameters, so the notice's text stays the session's sealed half.

While `pull_records` or `pull_records_notice` is off the hub ignores the field. While both are on, `decide` checks it
after the local checks, in this order, before anything is written (ADR-1191: one statement by key or one bounded index
range each, no call to GitHub), with the statements of `review_records`:

- the repository is no listed, coordinated core repository of the task's organization (`review_records.REPO`):
  `not_core`;
- the facts name what the executor does not carry out (`carried_out`: `github.update_issue` closes and names no
  login, since on a pull request it changes only the state; `github.update_pull_request` closes nothing and names the
  login of its `waits-for:` label), or codes and login break the catalog (`hub_records.check`): `notice_facts`;
- the hub keeps no row of the pull request (`review_records.PULL_HELD`): `not_kept`;
- the session's task has no link of the pull request (`hub.core_pull_task`): `not_worker`.

`not_core` and `not_kept` (`ACCEPTING`) refuse nothing: the update goes on and answers the reason
(`notice_record: {refused}`). `notice_facts` and `not_worker` refuse the registration with `params_invalid`. An accepted
registration stores the record in its transaction (`record`, `hub_records.notice`): the head is the one the hub keeps
for the pull request, the codes `closed` and/or `waits_for` with the login. A repetition under the same operation is
answered from the registration's audit row (`notice_record` of its detail); a second update under a new operation is a
second notice of its own, as a second comment was (the dedupe slot of the runner holds a repetition of the same
parameters). Nothing else follows from the record: no reader decided on the comment either.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import psycopg
from pydantic import Field, StringConstraints

from agent_hub.auth.fields import Strict
from agent_hub.features import Switches
from agent_hub.records import hub_records, kinds

from . import review_records

Connection = psycopg.Connection[Any]
TYPES = review_records.NOTICE_TYPES
FIELD = review_records.NOTICE_FIELD
ISSUE_TYPE = "github.update_issue"
"""The type whose notice records a close; the other type of `TYPES` records a person-wait (`carried_out`)."""
REASONS = ("not_core", "notice_facts", "not_kept", "not_worker")
"""Every reason H3h names (module docstring), in the order they are checked."""
ACCEPTING = ("not_core", "not_kept")
"""The reasons that store no record and refuse nothing: the update is accepted (module docstring)."""


class NoticeFacts(Strict):
    """`notice_record` of a registration of `github.update_issue` or `github.update_pull_request` (module
    docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]
    number: Annotated[int, Field(ge=1, le=2**31 - 1)]
    closes: bool
    waits_for: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")] | None = None

    def codes(self) -> list[str]:
        """The codes of the record: `closed` and/or `waits_for` (`agent_hub.records.lists.SESSION_NOTICE_CODES`)."""
        return [code for code, named in (("closed", self.closes), ("waits_for", self.waits_for)) if named]


def decide_for(
    connection: Connection,
    operation_type: str,
    facts: NoticeFacts | None,
    *,
    switches: Switches,
    org: UUID,
    task: UUID,
    session: UUID,
    now: datetime,
) -> review_records.Decision | None:
    """The decision of check H3h (module docstring), None for every other type, for a registration without
    `notice_record` and while `pull_records` or `pull_records_notice` is off (`kinds.stored`)."""
    if operation_type not in TYPES or facts is None or not kinds.stored(switches, "notice"):
        return None
    return decide(connection, operation_type, facts, org=org, task=task, session=session, now=now)


def carried_out(operation_type: str, facts: NoticeFacts) -> bool:
    """The facts name exactly what the executor of `operation_type` carries out: `github.update_issue` on a pull
    request's number changes only its state (`agent_runner.github.issues.PULL_FIELDS`), so its notice records the
    close and no login; `github.update_pull_request` never closes, so its notice records the `waits-for:` login."""
    if operation_type == ISSUE_TYPE:
        return facts.closes and facts.waits_for is None
    return not facts.closes and facts.waits_for is not None


def decide(
    connection: Connection,
    operation_type: str,
    facts: NoticeFacts,
    *,
    org: UUID,
    task: UUID,
    session: UUID,
    now: datetime,
) -> review_records.Decision:
    """The decision of check H3h (module docstring) on the facts of a registration of `operation_type` of `TYPES`
    while `pull_records` and `pull_records_notice` are on (`decide_for`). An accepted one carries the record it stores
    (`Decision.notice`)."""
    repo = connection.execute(review_records.REPO, {"org": org, "repo": facts.repo}).fetchone()
    if repo is None:
        return review_records.Decision(reason="not_core", field=FIELD)
    codes = facts.codes()
    fitting = carried_out(operation_type, facts)
    if not fitting or hub_records.check("notice", session=True, codes=codes, login=facts.waits_for) is not None:
        return review_records.Decision(reason="notice_facts", field=FIELD)
    params = {"org": org, "repo": repo[0], "number": facts.number, "task": task}
    pull = connection.execute(review_records.PULL_HELD, params).fetchone()
    if pull is None:
        return review_records.Decision(reason="not_kept", field=FIELD)
    if not pull[1]:
        return review_records.Decision(reason="not_worker", field=FIELD)
    notice = hub_records.SessionNotice(
        task=task,
        repo=repo[0],
        number=facts.number,
        head=str(pull[0]),
        session=session,
        codes=tuple(codes),
        login=facts.waits_for,
        at=now,
    )
    return review_records.Decision(field=FIELD, notice=notice)
