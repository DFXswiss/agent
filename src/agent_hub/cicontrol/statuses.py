"""The commit statuses of the heads the hub checks: `agent/<check>` for each check and their aggregate `agent/ci`, both
under the digest of the definition, as the merge gate and the merge executor read them. They are written with the App of
DFX Agent through the coordinator's operation `status.hub` (ADR-1759).

A pass compares what each status should say with what GitHub took last (`posted`) and writes only a difference. It
claims the head first (`post_after`), so two hub processes never write it at once; a write that failed is tried again
after `AGAIN`. The checks come before the aggregate, so the aggregate never says more than they do."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.capacity import ci_retry
from agent_hub.cicontrol import texts
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.features import RECORDS_DECIDE
from agent_hub.measuring.writer import Access, NotWritten

LOG = logging.getLogger("agent_hub.cicontrol")
ROLE, OPERATION = "coordinator", "status.hub"
AGAIN = timedelta(seconds=60)
GIVE_UP = timedelta(hours=1)
"""How long the last words of a head that is over are tried: its commit may be gone from GitHub."""
ROOM_AFTER = timedelta(seconds=60)
"""How long a check waits for a device before its status says so."""
HEADS = 500
"""The heads one read looks at. A pass goes on until it has seen every one, so heads without a change never hide a later
one that has one."""
_DUE = (
    "SELECT h.id, h.org_id::text, h.task_id::text, r.full_name, h.head_sha, h.digest, h.invalid, h.state, h.reason,"
    " h.posted, h.post_after, h.ended_at FROM hub.ci_head h JOIN hub.core_repo r ON r.id = h.repo_id"
    " WHERE h.settled_at IS NULL AND h.post_after <= %s AND (h.post_after, h.id) > (%s, %s)"
    " ORDER BY h.post_after, h.id LIMIT %s"
)
_CHECKS = (
    "SELECT DISTINCT ON (c.head_id, c.name) c.head_id, c.place, c.id, c.name, c.cpus, c.attempt, c.held,"
    " c.state, c.reason, c.duration_ms, c.counts, c.posted, p.state, p.created_at FROM hub.ci_check c"
    " LEFT JOIN hub.ci_placement p ON p.check_id = c.id"
    " WHERE c.head_id = ANY(%s::uuid[]) ORDER BY c.head_id, c.name, c.n DESC"
)


@dataclass(frozen=True)
class Head:
    id: UUID
    org: str
    task: str
    repo: str
    sha: str
    digest: str
    invalid: str | None
    state: str
    reason: str | None
    posted: str | None
    post_after: datetime
    ended_at: datetime | None


@dataclass(frozen=True)
class Check:
    place: int
    id: UUID
    name: str
    cpus: int
    attempt: int
    held: bool
    state: str
    reason: str | None
    duration_ms: int | None
    counts: Any
    posted: str | None
    placement: str | None
    asked_at: datetime | None


@dataclass(frozen=True)
class Entry:
    """One status as it should stand; `check` is the row it belongs to, None for the aggregate."""

    context: str
    state: str
    description: str
    check: UUID | None = None

    @property
    def text(self) -> str:
        """What `posted` keeps of it."""
        return f"{self.state} {self.description}"


def _of_check(head: Head, check: Check, now: datetime, records: bool) -> tuple[str, str]:
    if check.state == "cancelled" and head.reason == "superseded":
        return "error", texts.SUPERSEDED
    if check.state not in texts.OPEN:
        return texts.STATES[check.state], texts.ended(check.state, check.reason, check.duration_ms or 0, check.counts)
    if check.held:
        return "pending", texts.HELD_RECORD if records else texts.HELD
    return "pending", "running" if check.state == "running" else _waits(check, now)


def _waits(check: Check, now: datetime) -> str:
    if check.placement == "requested" and check.asked_at is not None and check.asked_at <= now - ROOM_AFTER:
        return texts.no_room(check.cpus, check.asked_at)
    if check.reason is not None and check.placement is None:  # the run before ended with it
        return f"retry {check.attempt}/{ci_retry.ATTEMPTS} after {check.reason}"
    return "queued"


def entries(head: Head, checks: Sequence[Check], now: datetime, *, records: bool) -> list[Entry]:
    """The statuses the head should have now, the aggregate last."""

    def entry(context: str, state: str, text: str, check: UUID | None = None) -> Entry:
        return Entry(context, state, texts.stamped(head.digest, text), check)

    if head.reason == "definition":
        return []  # the head goes on under the new definition
    if head.invalid is not None:
        return [entry(texts.AGGREGATE, "error", head.invalid)]
    ordered = sorted(checks, key=lambda check: check.place)
    if not ordered:
        return []
    found = [entry(f"agent/{check.name}", *_of_check(head, check, now, records), check.id) for check in ordered]
    if head.reason == "superseded" and any(check.state == "cancelled" for check in ordered):
        total = ("error", texts.SUPERSEDED)
    else:
        states = [(check.name, check.state) for check in ordered]
        total = texts.aggregate(states, held=any(check.held for check in ordered), records=records)
    return [*found, entry(texts.AGGREGATE, *total)]


class StatusWriter(Access):
    def post(self, head: Head, entry: Entry, url: str) -> None:
        """`NotWritten` or `DfxAppError` when GitHub did not take the status; writing one twice changes nothing."""
        client = self.client(head.org, head.repo, ROLE, OPERATION)
        body = {"state": entry.state, "context": entry.context, "description": entry.description, "target_url": url}
        answer = client.request("POST", f"/repos/{head.repo}/statuses/{head.sha}", json=body)
        if answer.status != 201:
            raise NotWritten(f"status_http_{answer.status}")


WRITER: list[Any] = [StatusWriter()]
"""The job's writer (tests set a double)."""


FIRST = (datetime.min.replace(tzinfo=UTC), UUID(int=0))


def _due(connection: Any, now: datetime, after: tuple[datetime, UUID]) -> list[tuple[Head, list[Check]]]:
    """The next heads behind `after`, the place of the last one seen."""
    heads = [Head(*row) for row in connection.execute(_DUE, (now, *after, HEADS)).fetchall()]
    checks: dict[UUID, list[Check]] = {head.id: [] for head in heads}
    for row in connection.execute(_CHECKS, (list(checks),)).fetchall():
        checks[row[0]].append(Check(*row[1:]))
    return [(head, checks[head.id]) for head in heads]


def _posted(head: Head, checks: Sequence[Check]) -> dict[UUID | None, str | None]:
    return {None: head.posted, **{check.id: check.posted for check in checks}}


def _keep(connection: Any, head: Head, entry: Entry) -> None:
    if entry.check is None:
        connection.execute("UPDATE hub.ci_head SET posted = %s WHERE id = %s", (entry.text, head.id))
    else:
        connection.execute("UPDATE hub.ci_check SET posted = %s WHERE id = %s", (entry.text, entry.check))


def _settle(context: Any, head: Head) -> None:
    with transaction(context.pool) as connection:
        connection.execute("UPDATE hub.ci_head SET settled_at = %s WHERE id = %s", (context.clock(), head.id))


def _write(context: Any, head: Head, due: Sequence[Entry], now: datetime) -> int:
    """Claim the head and write its entries; the number GitHub took."""
    with transaction(context.pool) as connection:
        claimed = connection.execute(
            "UPDATE hub.ci_head SET post_after = %s WHERE id = %s AND post_after = %s RETURNING id",
            (now + AGAIN, head.id, head.post_after),
        ).fetchone()
    if claimed is None:
        return 0  # another hub process writes it, or it ended meanwhile
    url = f"{context.config.public.origin}/o/{head.org}/t/{head.task}?tab=ci&run={head.id}"
    count = 0
    for entry in due:
        try:
            WRITER[0].post(head, entry, url)
        except (NotWritten, DfxAppError) as error:
            LOG.warning("cicontrol.statuses head=%s context=%s not_written=%s", head.id, entry.context, error.code)
            return count
        with transaction(context.pool) as connection:
            _keep(connection, head, entry)
        count += 1
    with transaction(context.pool) as connection:  # a head that ended meanwhile keeps its own time
        connection.execute(
            "UPDATE hub.ci_head SET post_after = %s WHERE id = %s AND post_after = %s",
            (now, head.id, now + AGAIN),
        )
    return count


def write(context: Any) -> int:
    """One pass (module docstring); the number of statuses written."""
    now, records = context.clock(), context.config.features.enabled(RECORDS_DECIDE)
    count, after = 0, FIRST
    while True:
        with transaction(context.pool) as connection:
            due = _due(connection, now, after)
        for head, checks in due:
            posted = _posted(head, checks)
            said = entries(head, checks, now, records=records)
            wanted = [entry for entry in said if posted[entry.check] != entry.text]
            over = head.ended_at is not None and head.ended_at <= now - GIVE_UP
            if wanted and not over:
                count += _write(context, head, wanted, now)
            elif head.state == "ended":
                _settle(context, head)
        if len(due) < HEADS:
            return count
        after = due[-1][0].post_after, due[-1][0].id
