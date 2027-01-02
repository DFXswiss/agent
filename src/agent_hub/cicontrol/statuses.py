"""What the heads the hub checks show on GitHub: `agent/<check>` for each check and their aggregate `agent/ci`, both
under the digest of the definition, as the merge gate and the merge executor read them. They are check runs of the App
of DFX Agent (`checkruns`, ADR-4550), written through the coordinator's operation `ci.checks`. A pass begins when a
check began or ended (`agent_hub.cicontrol.jobs`); its interval is only the net.

A pass compares what each name should say with what GitHub took last (`hub.ci_report`) and writes only a difference. It
claims the head first (`post_after`), so two hub processes never write it at once; a write that failed is tried again
after `AGAIN`. The checks come before the aggregate, so the aggregate never says more than they do. An unexpected error
of one head is logged and ends neither the pass nor the writes of the other heads.

**What GitHub took the hub knows at once** (`Writes.tell`, `agent_hub.pulls.ownresult`): the result of a check or of the
aggregate is stored from GitHub's answer, without a wait for the delivery, and the decision on the merge follows it.

**A commit status that stands is kept true.** A status can never be deleted, so one written before the hub reported
check runs would stay `pending`, or red after the check passed. Where one of a name stands on the commit, from the hub
or from a device's controller (`_STANDING`), every later report goes there as well (operation `status.hub`). No other
head ever gets one.

**A head that is over** ends its check runs: with the words of its checks when it was pushed over or closed, and as
replaced when it goes on under a new definition; a check that one no longer names ends `neutral`, also where it had
ended red (`checkruns.retire`). A name that never showed anything gets nothing. An end GitHub does not
take is tried for `GIVE_UP`, then every `SELDOM` until `FORGOTTEN`, when GitHub itself has ended it.

**The budget** (`prflow.live`, "Pace") is shared with every other such write of the hub. Of the heads that are due those
with an end go first, then those with a new phase, then other words, then what a new definition replaced. Without room
the pass ends and the next one goes on."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.capacity import ci_retry
from agent_hub.cicontrol import checkruns, texts
from agent_hub.cicontrol.checkruns import Later, NotShown, Run, Target, Words, Writes
from agent_hub.coordinator.writes import RATE_LIMITED
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.identity import CI_CHECKS
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.features import RECORDS_DECIDE
from agent_hub.measuring.writer import Access, NotWritten
from agent_hub.prflow import live
from agent_hub.prflow.checkrun import DONE, LIMITED, CheckWriter

LOG = logging.getLogger("agent_hub.cicontrol")
ROLE, OPERATION = "coordinator", "status.hub"
AGAIN = timedelta(seconds=60)
GIVE_UP = timedelta(hours=1)
"""How long the last words of a head that is over are tried: its commit may be gone from GitHub."""
SELDOM = timedelta(hours=1)
"""How often the end of a check run is tried after that."""
FORGOTTEN = timedelta(days=15)
"""How long: GitHub ends an unfinished check run itself after 14 days."""
ROOM_AFTER = timedelta(seconds=60)
"""How long a check waits for a device before its check run says why."""
HEADS = 500
"""The heads one read looks at. A pass goes on until it has seen every one, so heads without a change never hide a later
one that has one."""
REPLACED = 3
"""The place in a pass of a head that goes on under a new definition: its new check runs are created first."""
_DUE = (
    "SELECT h.id, h.org_id::text, h.task_id::text, r.full_name, h.head_sha, h.digest, h.invalid, h.state, h.reason,"
    " h.posted, h.post_after, h.ended_at FROM hub.ci_head h JOIN hub.core_repo r ON r.id = h.repo_id"
    " WHERE h.settled_at IS NULL AND h.post_after <= %s AND (h.post_after, h.id) > (%s, %s)"
    " ORDER BY h.post_after, h.id LIMIT %s"
)
_CHECKS = (
    "SELECT DISTINCT ON (c.head_id, c.name) c.head_id, c.place, c.id, c.name, c.cpus, c.attempt, c.held,"
    " c.state, c.reason, c.duration_ms, c.counts, c.posted, p.state, p.created_at,"
    " COALESCE(p.started_at, c.started_at), p.waits - 'devices' FROM hub.ci_check c"
    " LEFT JOIN hub.ci_placement p ON p.check_id = c.id"
    " WHERE c.head_id = ANY(%s::uuid[]) ORDER BY c.head_id, c.name, c.n DESC"
)
_STANDING = (
    "SELECT h.id, c.name FROM hub.ci_head h JOIN hub.core_check c ON c.repo_id = h.repo_id AND c.head_sha = h.head_sha"
    " AND c.kind = 'status' WHERE h.id = ANY(%(heads)s::uuid[])"
    " UNION SELECT h.id, 'agent/ci' FROM hub.ci_head h WHERE h.id = ANY(%(heads)s::uuid[]) AND h.posted IS NOT NULL"
    " UNION SELECT c.head_id, 'agent/' || c.name FROM hub.ci_check c"
    " WHERE c.head_id = ANY(%(heads)s::uuid[]) AND c.posted IS NOT NULL"
)
"""The names under which a commit status stands on the heads: by the hub's record of GitHub's, or written by the hub."""
_NAMED = (
    "SELECT o.id, array_agg(DISTINCT 'agent/' || c.name) FROM hub.ci_head o"
    " JOIN hub.ci_head h ON h.repo_id = o.repo_id AND h.number = o.number AND h.state = 'open'"
    " AND h.head_sha = o.head_sha AND h.invalid IS NULL JOIN hub.ci_check c ON c.head_id = h.id"
    " WHERE o.id = ANY(%s::uuid[]) AND o.reason = 'definition' GROUP BY o.id"
)
"""The checks the new definition names for each head that goes on under one; no row while it has not begun."""
STATEMENTS = (_DUE, _CHECKS, _STANDING, _NAMED)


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
    started_at: datetime | None = None
    waits: Mapping[str, Any] | None = None
    """Why it has no device yet (`agent_hub.ciplace.store`, "Why one of them waits"), without the devices: what is
    written here is public."""

    def long(self, now: datetime) -> bool:
        """It waits for a device for so long that its check run says why. One placed after a judgement without room
        keeps those words, which name their time, until a device claims it: a refusal then changes nothing."""
        waits = self.placement == "requested" or (self.placement == "placed" and self.waits is not None)
        return waits and self.asked_at is not None and self.asked_at <= now - ROOM_AFTER


@dataclass(frozen=True)
class Entry(Words):
    """One report as it should stand; `check` is the row it belongs to, None for the aggregate."""

    check: UUID | None = None


def _of_check(head: Head, check: Check, now: datetime, records: bool) -> tuple[str, str]:
    if check.state == "cancelled" and head.reason == "superseded":
        return "error", texts.SUPERSEDED
    if check.state not in texts.OPEN:
        return texts.STATES[check.state], texts.ended(check.state, check.reason, check.duration_ms or 0, check.counts)
    if check.held:
        return "pending", texts.HELD_RECORD if records else texts.HELD
    return "pending", "running" if check.state == "running" else _waits(check, now)


def _waits(check: Check, now: datetime) -> str:
    if check.asked_at is not None and check.long(now):
        return texts.waiting(check.cpus, check.asked_at, check.waits)
    if check.reason is not None and check.placement is None:  # the run before ended with it
        return f"retry {check.attempt}/{ci_retry.ATTEMPTS} after {check.reason}"
    return "queued"


def entries(head: Head, checks: Sequence[Check], now: datetime, *, records: bool) -> list[Entry]:
    """What the head should say now, the aggregate last."""

    def entry(context: str, said: tuple[str, str], of: Sequence[Check] = (), check: UUID | None = None) -> Entry:
        starts = tuple(one.started_at for one in of if one.started_at is not None)
        return Entry(context, said[0], texts.stamped(head.digest, said[1]), starts, check)

    if head.reason == "definition":
        return []  # the head goes on under the new definition
    if head.invalid is not None:
        return [entry(texts.AGGREGATE, ("error", head.invalid))]
    ordered = sorted(checks, key=lambda check: check.place)
    if not ordered:
        return []
    found = [entry(f"agent/{check.name}", _of_check(head, check, now, records), [check], check.id) for check in ordered]
    if head.reason == "superseded" and any(check.state == "cancelled" for check in ordered):
        total = ("error", texts.SUPERSEDED)
    else:
        states = [(check.name, check.state) for check in ordered]
        total = texts.aggregate(states, held=any(check.held for check in ordered), records=records)
    return [*found, entry(texts.AGGREGATE, total, ordered)]


class ReportWriter(CheckWriter, Access):
    """The writer of the check runs (`send`) and of the commit statuses that stand already (`post`)."""

    operation = CI_CHECKS

    def sent(
        self, org: str, repo: str, ident: int | None, body: Mapping[str, Any]
    ) -> tuple[str, int | None, Mapping[str, Any]]:
        if not (self.known() and self.permits(org, repo)):
            return "held:not_permitted", ident, {}
        return super().sent(org, repo, ident, body)

    def post(self, head: Head, entry: Entry, url: str) -> Any:
        """The status as GitHub's answer shows it; `NotWritten` or `DfxAppError` when GitHub did not take it. Writing
        one twice changes nothing."""
        client = self.client(head.org, head.repo, ROLE, OPERATION)
        body = {"state": entry.state, "context": entry.context, "description": entry.description, "target_url": url}
        answer = client.request("POST", f"/repos/{head.repo}/statuses/{head.sha}", json=body)
        if answer.status != 201:
            raise NotWritten(f"status_http_{answer.status}")
        return answer.data


WRITER: list[Any] = [ReportWriter()]
"""The job's writer (tests set a double)."""


@dataclass(frozen=True)
class Turn:
    """A head with what it should say, what its check runs say and which of its names a commit status stands under."""

    head: Head
    entries: tuple[Entry, ...]
    posted: Mapping[UUID | None, str | None]
    runs: Mapping[str, tuple[Run, ...]]
    standing: frozenset[str]
    late: bool
    """The head is over for longer than `GIVE_UP`: only what does not end by itself is still tried."""
    named: frozenset[str] | None = None
    """What the definition the head goes on under names (`_NAMED`)."""

    @property
    def gone(self) -> list[Run]:
        """The newest check run of each name the new definition no longer has, unless it says so already or passed."""
        if self.named is None or self.late:
            return []
        return [
            found[0]
            for name, found in self.runs.items()
            if name != texts.AGGREGATE and name not in self.named
            if found and (found[0].owed or found[0].said.partition(" ")[0] in ("error", "failure"))
        ]

    def of(self, name: str) -> tuple[Run, ...]:
        return self.runs.get(name, ())

    @property
    def owed(self) -> list[Run]:
        """The check runs that say something goes, or may say so."""
        return [run for found in self.runs.values() for run in found if run.owed]

    def ahead(self, entry: Entry) -> int | None:
        """What the check runs of the name owe (`checkruns.ahead`)."""
        runs = self.of(entry.context)
        if self.head.state == "ended" and (self.late or not runs) and not any(run.owed for run in runs):
            return None  # nothing stands there that has to end
        return checkruns.ahead(entry, runs)

    def stale(self, entry: Entry) -> bool:
        """A commit status of the name stands and says something else."""
        return entry.context in self.standing and self.posted[entry.check] != entry.text and not self.late

    @property
    def rank(self) -> int | None:
        """The place of the head in the pass (module docstring), None for one that says what it should."""
        if not self.entries:
            return REPLACED if self.owed or self.gone else None
        found = [place for entry in self.entries if (place := self.ahead(entry)) is not None]
        found += [2 for entry in self.entries if self.stale(entry)]
        return min(found, default=None)


FIRST = (datetime.min.replace(tzinfo=UTC), UUID(int=0))


def _due(
    connection: Any, now: datetime, records: bool, after: tuple[datetime, UUID]
) -> list[tuple[Head, Turn | None, int | None]]:
    """The next heads that are due behind `after`, the place of the last one seen, each with its turn and the turn's
    rank; without a turn where judging it failed, which is logged and never stops the others."""
    heads = [Head(*row) for row in connection.execute(_DUE, (now, *after, HEADS)).fetchall()]
    ids = [head.id for head in heads]
    checks: dict[UUID, list[Check]] = {ident: [] for ident in ids}
    runs: dict[UUID, dict[str, tuple[Run, ...]]] = {ident: {} for ident in ids}
    standing: dict[UUID, set[str]] = {ident: set() for ident in ids}
    if not heads:
        return []
    for row in connection.execute(_CHECKS, (ids,)).fetchall():
        checks[row[0]].append(Check(*row[1:]))
    for row in connection.execute(checkruns.RUNS, (ids,)).fetchall():
        run = Run(*row[1:])
        runs[row[0]][run.name] = (*runs[row[0]].get(run.name, ()), run)
    for ident, name in connection.execute(_STANDING, {"heads": ids}).fetchall():
        standing[ident].add(name)
    named = {row[0]: frozenset(row[1]) for row in connection.execute(_NAMED, (ids,)).fetchall()}
    found: list[tuple[Head, Turn | None, int | None]] = []
    for head in heads:
        try:
            turn = Turn(
                head,
                tuple(entries(head, checks[head.id], now, records=records)),
                {None: head.posted, **{check.id: check.posted for check in checks[head.id]}},
                runs[head.id],
                frozenset(standing[head.id]),
                head.ended_at is not None and head.ended_at <= now - GIVE_UP,
                named.get(head.id),
            )
            found.append((head, turn, turn.rank))
        except Exception:
            LOG.exception("cicontrol.statuses head=%s not_judged", head.id)
            found.append((head, None, None))
    return found


def _every_due(context: Any, now: datetime, records: bool) -> list[tuple[Head, Turn | None, int | None]]:
    """Every head that is due, read `HEADS` at a time before the first write, so the ranks order all of them."""
    found: list[tuple[Head, Turn | None, int | None]] = []
    after = FIRST
    while True:
        with transaction(context.pool) as connection:
            due = _due(connection, now, records, after)
        found += due
        if len(due) < HEADS:
            return found
        after = due[-1][0].post_after, due[-1][0].id


def _keep(connection: Any, head: Head, entry: Entry) -> None:
    if entry.check is None:
        connection.execute("UPDATE hub.ci_head SET posted = %s WHERE id = %s", (entry.text, head.id))
    else:
        connection.execute("UPDATE hub.ci_check SET posted = %s WHERE id = %s", (entry.text, entry.check))


def _settle(context: Any, head: Head) -> None:
    with transaction(context.pool) as connection:
        connection.execute("UPDATE hub.ci_head SET settled_at = %s WHERE id = %s", (context.clock(), head.id))


def _move(context: Any, head: Head, before: datetime, after: datetime) -> bool:
    """Set when the head is due next; False where another hub process writes it, or it ended meanwhile."""
    with transaction(context.pool) as connection:
        moved = connection.execute(
            "UPDATE hub.ci_head SET post_after = %s WHERE id = %s AND post_after = %s RETURNING id",
            (after, head.id, before),
        ).fetchone()
    return moved is not None


def _status(writes: Writes, turn: Turn, entry: Entry, url: str) -> None:
    writes.room()
    try:
        answer = writes.writer.post(turn.head, entry, url)
    except (NotWritten, DfxAppError) as error:
        outcome = RATE_LIMITED if error.code in LIMITED else error.code
        writes.took(outcome)
        raise NotShown(outcome) from error
    writes.took(DONE)
    with transaction(writes.pool) as connection:
        _keep(connection, turn.head, entry)
    if isinstance(answer, dict):  # the answer names no commit, a delivery does
        writes.tell(turn.head.repo, entry.context, "status", {**answer, "sha": turn.head.sha})


def _beside(writes: Writes, turn: Turn, entry: Entry, url: str) -> NotShown | None:
    """The commit status of the entry where one is owed; the refusal of it that holds up no check run."""
    if not turn.stale(entry):
        return None
    try:
        _status(writes, turn, entry, url)
    except NotShown as error:
        if error.code == RATE_LIMITED:
            raise
        return error
    return None


def _say(writes: Writes, turn: Turn, target: Target) -> None:
    """Every write the head owes; `Later` or `NotShown` at the first that does not get through. A status GitHub refuses
    holds up no check run, so it is told last. A creation nothing proves anything about (`checkruns.UNPROVEN`) holds up
    its own name and the aggregate, which comes last and says no more than the checks do; the other checks go on, and
    so do the ends of the ones the head no longer names."""
    refused: NotShown | None = None
    held: NotShown | None = None
    for entry in turn.entries:
        if held is not None and entry.context == texts.AGGREGATE:
            break
        if turn.ahead(entry) is not None:
            try:
                checkruns.show(writes, target, entry, turn.of(entry.context), create=not turn.late)
            except NotShown as error:
                if error.code != checkruns.UNPROVEN:
                    raise
                held = error
                continue
        refused = _beside(writes, turn, entry, target.url) or refused
    named, gone = {entry.context for entry in turn.entries}, turn.gone
    held = checkruns.each(gone, lambda run: checkruns.retire(writes, target, run)) or held
    left = [run for run in turn.owed if run.name not in named and run not in gone]
    held = checkruns.each(left, lambda run: checkruns.end(writes, target, run)) or held
    if held is not None:
        raise held
    if refused is not None:
        raise refused


def _write(context: Any, turn: Turn, writes: Writes) -> None:
    """Claim the head and write what it owes; `Later` ends the pass."""
    head, now = turn.head, writes.now
    writes.room()
    claim = now + (SELDOM if turn.late else AGAIN)
    if not _move(context, head, head.post_after, claim):
        return
    url = f"{context.config.public.origin}/o/{head.org}/t/{head.task}?tab=ci&run={head.id}"
    try:
        _say(writes, turn, Target(head.id, head.org, head.repo, head.sha, head.digest, url))
    except NotShown as failed:
        LOG.warning("cicontrol.statuses head=%s not_written=%s", head.id, failed.code)
        if failed.code == RATE_LIMITED:
            raise Later from failed
        return
    except Later:
        _move(context, head, claim, now)
        raise
    _move(context, head, claim, now)  # a head that ended meanwhile keeps its own time


def _awaits(turn: Turn, now: datetime) -> bool:
    """The head goes on under a new definition that has not begun yet, so what it no longer names is not known."""
    ended = turn.head.ended_at
    return turn.head.reason == "definition" and turn.named is None and ended is not None and ended > now - AGAIN


def write(context: Any, *, led: bool = True) -> int:
    """One pass (module docstring); the number of writes GitHub took. `led`: the hub leads, so it also ends what nobody
    else does (`checkruns.close`)."""
    now, records = context.clock(), context.config.features.enabled(RECORDS_DECIDE)
    owing: list[tuple[int, Turn]] = []
    due = _every_due(context, now, records)
    # after the read: no start it saw is later than the time of the writes, and none it did not see is before `now`
    writes = Writes(context, WRITER[0], live.PACE[0], read_at=now)
    for head, turn, rank in due:
        if turn is None:
            _move(context, head, head.post_after, now + AGAIN)
        elif rank is not None and (head.ended_at is None or head.ended_at > now - FORGOTTEN):
            owing.append((rank, turn))
        elif head.state == "ended" and not _awaits(turn, now):
            _settle(context, head)
    try:
        for _rank, one in sorted(owing, key=lambda each: each[0]):
            try:
                _write(context, one, writes)
            except Later:
                raise
            except Exception:  # one head's failure is logged and never stops the others; its claim ends after `AGAIN`
                LOG.exception("cicontrol.statuses head=%s failed", one.head.id)
        if led:
            checkruns.close(writes)
    except Later:
        LOG.info("cicontrol.statuses no room: %d heads were due", len(owing))
    return writes.count
