"""The heads the hub checks, and the queue of their checks (`hub.ci_head`, `hub.ci_check`, migration
`20261230133000_hub_ci_controller`). Every function works in the caller's transaction; GitHub is never asked here.

A check waits in the queue as a row of `hub.ci_placement`, which `agent_hub.ciplace` places on a device; `follow` takes
what the device reported back into the check.

A function that changes something answers the devices to tell (`reconcile`), or None when there was nothing to do."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.capacity import ci_retry
from agent_hub.centralbuilds.store import owners
from agent_hub.cicontrol.definition import Check, Definition
from agent_hub.cistart import store as starts
from agent_hub.coordinator import light
from agent_hub.crypto.ids import uuid7
from agent_hub.db import kept
from agent_hub.measuring import settings
from agent_hub.prflow import unled
from agent_hub.pulls import result_rows, review_source

Connection = psycopg.Connection[Any]

LOCK = "SELECT pg_try_advisory_xact_lock(hashtext('hub.ci_controller'))"
RELEASE, UNBLOCKS, OTHER = 0, 1, 2
"""The order of the queue: a release, a repair of the base branch every other pull request waits for, every other."""
UNBLOCKS_LABEL = "unblocks-develop"
UNBLOCKS_TITLE = re.compile(r"(?:[0-9a-f]{8} - )?unblocks develop\b", re.IGNORECASE)
CI_LABEL = "ci"
FINAL = ("passed", "failed", "timed_out", "cancelled", "error")
STARTS_AT_ONCE = 100
NO_LINK = "transfer_failed"
"""The end of a placement that got no download link in time (`give_up_link`), one of `ci_retry.REASONS`."""
UNLINKED = "url = NULL, url_at = NULL, base_url = NULL"
"""Empties the links of a check its device claimed, that is over, or whose merge base is read again."""

OWN = (
    "(coalesce(f.facts ->> 'fork' = 'false', false) OR EXISTS (SELECT 1 FROM hub.gh_repo m JOIN hub.gh_pull g"
    " ON g.repository_id = m.id AND g.owner = m.owner AND g.number = p.number"
    " AND g.head_repository_id = g.repository_id"
    " WHERE m.full_name = r.full_name AND m.owner = split_part(r.full_name, '/', 1)))"
)
"""Whether the head is proven to lie in the repository itself, by the kept facts or by the mirror of GitHub, which
has it before the first facts are built. An unknown one counts as a fork's."""
UNLED = (
    f"{unled.IS_ONE} AND NOT EXISTS (SELECT 1 FROM hub.task rt WHERE rt.id = p.responsible_task"
    " AND rt.state <> 'closed') AND coalesce(p.base = r.default_branch, false)"
    f" AND {OWN}"
)
"""Whether the checks of the pull request wait for no Review 1, because no task leads it. Narrower than `unled.IS_ONE`:
an open task responsible for it without a link that drives it orders the review too, and the definition of the checks
comes from the base, which only the default branch proves to be reviewed."""
DEFECT = "coalesce(p.review1_result = 'defects' AND p.review1_head_sha = p.head_sha, false)"
"""Whether a Review 1 of exactly the head of `p` recorded a defect: it holds the light checks of a head that is owed no
review as well."""
PULLS = {
    records: (
        "SELECT r.org_id, r.id, r.full_name, p.number, p.head_sha, p.base, p.head, p.title, p.labels, p.draft,"
        " p.responsible_task, b.head_sha,"
        f" coalesce(p.review1_result = 'no_defect' AND {review_source.held(1, records)}, false)"
        f" OR ({result_rows.KEPT} AND NOT {DEFECT}), {starts.RELEASE},"
        f" {UNLED}"
        " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'open'"
        " JOIN hub.core_branch b ON b.repo_id = r.id AND b.name = p.base AND b.unlisted_at IS NULL"
        " LEFT JOIN hub.core_branch o ON o.repo_id = r.id AND o.name = p.head AND o.unlisted_at IS NULL"
        " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
        " WHERE r.full_name = ANY(%s::text[]) AND r.unlisted_at IS NULL AND r.coordinated"
    )
    for records in (False, True)
}
"""The open pull requests of the repositories whose checks the platform runs, by the switch `records_decide`. A head
whose whole change is result rows of test runs counts as reviewed: it is owed no review (`result_rows.KEPT`), unless a
Review 1 given at that head all the same recorded a defect (`DEFECT`). The last column is `UNLED`."""
OF_ONE = " AND r.id = %s AND p.number = %s"
"""`PULLS` for one pull request."""
SETTLES = (
    f"SELECT extract(epoch FROM min(p.created_at) + interval '{unled.SETTLE.total_seconds():.0f} seconds' - now())"
    "::float8 FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id AND p.state = 'open'"
    " WHERE r.full_name = ANY(%s::text[]) AND r.unlisted_at IS NULL AND r.coordinated"
    f" AND p.created_at > now() - interval '{unled.SETTLE.total_seconds():.0f} seconds' AND {unled.NO_TASK}"
)
"""The seconds until the next pull request without a task is old enough to count as one no task leads."""


@dataclass(frozen=True)
class Pull:
    org: UUID
    repo_id: UUID
    repo: str
    number: int
    sha: str
    base: str
    head: str
    title: str
    labels: tuple[str, ...]
    draft: bool
    task: UUID | None
    base_sha: str | None
    reviewed: bool
    release: bool
    unled: bool

    @property
    def key(self) -> tuple[UUID, int]:
        return self.repo_id, self.number

    @property
    def cleared(self) -> bool:
        """Its light checks may run: its Review 1 is clean or its change owes none (`PULLS`), or it is a release that
        is ready or carries the label, or no task leads it, so nobody orders a Review 1 (ADR-1921, amendment of
        2027-01-01)."""
        if self.release:
            return not self.draft or CI_LABEL in self.labels
        return self.reviewed or self.unled

    @property
    def waived(self) -> bool:
        """Its checks may run only because no task leads it. That holds while the hub leads the checks, never while a
        device's controller does, which keeps the Review 1 hold (point 6 of the amendment)."""
        return self.cleared and not self.release and not self.reviewed

    @property
    def basis(self) -> str:
        """On what ground the checks of a head taken now are booked, in the words of the audit."""
        return "repository_task" if self.release or self.task is None else "pull_request"

    @property
    def priority(self) -> int:
        if self.release:
            return RELEASE
        return UNBLOCKS if UNBLOCKS_LABEL in self.labels or UNBLOCKS_TITLE.match(self.title) else OTHER


@dataclass(frozen=True)
class Head:
    """An open row of `hub.ci_head`."""

    id: UUID
    repo_id: UUID
    number: int
    sha: str
    base: str
    digest: str
    wg: UUID

    @property
    def key(self) -> tuple[UUID, int]:
        return self.repo_id, self.number


@dataclass(frozen=True)
class Bearer:
    """The session that pays for the VMs of a head, its task and its workgroup."""

    wg: UUID
    task: UUID
    session: UUID


def locked(connection: Connection) -> bool:
    """One hub process at a time changes the heads and the queue; another one leaves its pass."""
    return cast(tuple[bool], connection.execute(LOCK).fetchone())[0]


def _pull(row: tuple[Any, ...]) -> Pull:
    return Pull(*[*row[:8], tuple(row[8] or ()), *row[9:]])


def pulls(connection: Connection, records: bool) -> list[Pull]:
    rows = connection.execute(PULLS[records] + " ORDER BY r.id, p.number", (list(light.PLATFORM),)).fetchall()
    return [_pull(row) for row in rows]


def pull(connection: Connection, records: bool, key: tuple[UUID, int]) -> Pull | None:
    """One of `pulls` as it stands now; None when it is open no longer."""
    row = connection.execute(PULLS[records] + OF_ONE, (list(light.PLATFORM), *key)).fetchone()
    return None if row is None else _pull(row)


def settles(connection: Connection) -> float | None:
    """In how many seconds the next pull request may turn into one no task leads; None when none is that young."""
    return cast(tuple[float | None], connection.execute(SETTLES, (list(light.PLATFORM),)).fetchone())[0]


def open_heads(connection: Connection) -> list[Head]:
    rows = connection.execute(
        "SELECT id, repo_id, number, head_sha, base, digest, wg_id FROM hub.ci_head WHERE state = 'open' ORDER BY id"
    ).fetchall()
    return [Head(*row) for row in rows]


def bearers(connection: Connection, found: Iterable[Pull]) -> dict[tuple[UUID, int], Bearer]:
    """Who bears the checks of each pull request: its responsible task; for a release without one, and for one no
    task leads, the fixed task of the organization's measuring runs. One that nobody bears is left out and gets no
    check."""
    fixed: dict[UUID, UUID | None] = {}
    tasks: dict[tuple[UUID, int], str] = {}
    for pull in found:
        task = pull.task
        if task is None and (pull.release or pull.unled):
            if pull.org not in fixed:
                setting = settings.read(connection, pull.org)
                fixed[pull.org] = None if setting is None else setting.task_id
            task = fixed[pull.org]
        if task is not None:
            tasks[pull.key] = str(task)
    known = owners(connection, tasks.values())
    return {
        key: Bearer(UUID(known[task]["wg_id"]), UUID(task), UUID(known[task]["session_id"]))
        for key, task in tasks.items()
        if task in known
    }


# -- the audit ---------------------------------------------------------------------------------------------------------


def _audit(connection: Connection, head: UUID, now: datetime, detail: Mapping[str, Any], check: UUID | None) -> None:
    """One `ci.job` row; its target is the opaque ID of the head, or of a check of it. Its basis is the one the head was
    taken on, whoever is responsible for the pull request by now. A head from before the column
    (`20270101171500_ci_head_basis`) has it in the row of its acceptance; only without that one the pull request as it
    stands decides."""
    taken = f"ci:{head.hex[-24:]}"
    row = connection.execute(
        "SELECT h.org_id, h.wg_id, h.task_id, h.session_id, coalesce(h.basis, (SELECT a.detail ->> 'basis'"
        " FROM hub.audit a WHERE a.org_id = h.org_id AND a.target_id = %s AND a.action = 'ci.job'"
        " ORDER BY (- a.seq) DESC LIMIT 1), CASE WHEN h.priority = %s"
        " OR p.responsible_task IS NULL THEN 'repository_task' ELSE 'pull_request' END)"
        " FROM hub.ci_head h LEFT JOIN hub.core_pull p ON p.repo_id = h.repo_id AND p.number = h.number"
        " WHERE h.id = %s",
        (taken, RELEASE, head),
    ).fetchone()
    org, wg, task, session, basis = cast(tuple[Any, ...], row)
    target = taken + ("" if check is None else f":{check.hex[-8:]}")
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action="ci.job",
            result="ok",
            org_id=org,
            wg_id=wg,
            task_id=task,
            session_id=session,
            target_kind="ci_job",
            target_id=target,
            detail={"event": "pull_request", "basis": basis, **detail},
        ),
    )


def _audit_end(connection: Connection, head: UUID, check: UUID, end: End, *, cpus: int, now: datetime) -> None:
    detail = {
        "stage": "ended",
        "reason": end.reason,
        "result": end.state,
        "cpus": cpus,
        "duration_ms": end.duration_ms,
        "workvm_id": end.workvm,
    }
    named = {key: value for key, value in (("job_id", end.job), ("check_id", end.log)) if value is not None}
    _audit(connection, head, now, {**detail, **named}, check)


# -- the heads ---------------------------------------------------------------------------------------------------------


def _insert(
    connection: Connection, head: UUID, org: UUID, check: Check, place: int, *, n: int, held: bool, now: datetime
) -> None:
    connection.execute(
        "INSERT INTO hub.ci_check (id, head_id, org_id, name, place, command, cwd, cpus, timeout_seconds, n,"
        " attempt, held, state, not_before, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 1, %s, 'queued', %s, %s)",
        (
            uuid7(int(now.timestamp() * 1000)),
            head,
            org,
            check.name,
            place,
            check.command,
            check.cwd,
            check.cpus,
            check.timeout_seconds,
            n,
            held,
            now,
            now,
        ),
    )


def open_head(
    connection: Connection, pull: Pull, bearer: Bearer, definition: Definition, now: datetime
) -> list[str] | None:
    """Take the head under the definition and queue its checks."""
    ident = UUID(uuid7(int(now.timestamp() * 1000)))
    made = connection.execute(
        "INSERT INTO hub.ci_head (id, org_id, repo_id, number, head_sha, base, digest, wg_id, task_id, session_id,"
        " priority, basis, invalid, state, post_after, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'open', %s, %s)"
        " ON CONFLICT (repo_id, number) WHERE state = 'open' DO NOTHING",
        (
            ident,
            pull.org,
            pull.repo_id,
            pull.number,
            pull.sha,
            pull.base,
            definition.digest,
            bearer.wg,
            bearer.task,
            bearer.session,
            pull.priority,
            pull.basis,
            definition.invalid and definition.invalid[:140],
            now,
            now,
        ),
    )
    if made.rowcount == 0:
        return None  # another pass took it
    for place, check in enumerate(definition.checks):
        _insert(connection, ident, pull.org, check, place, n=1, held=not pull.cleared, now=now)
    if definition.checks:
        accepted = {"stage": "accepted", "reason": None, "result": None, "duration_ms": None, "workvm_id": None}
        _audit(connection, ident, now, accepted, None)
    return []


def end_head(connection: Connection, head: UUID, reason: str, now: datetime) -> list[str] | None:
    """End an open head with its checks: `superseded`, `closed`, or `definition` for other checks or another base branch
    of the same commit."""
    over = connection.execute(
        "UPDATE hub.ci_head SET state = 'ended', reason = %s, ended_at = %s, post_after = %s"
        " WHERE id = %s AND state = 'open'",
        (reason, now, now, head),
    )
    if over.rowcount == 0:
        return None
    told = "stopped" if reason == "definition" else reason  # what a device knows (`hub.ci_placement.cancel`)
    # locked first: no claim or refusal of a device comes in between the two updates
    connection.execute(
        "SELECT p.id FROM hub.ci_placement p JOIN hub.ci_check c ON c.id = p.check_id"
        " WHERE c.head_id = %s ORDER BY p.id FOR UPDATE OF p",
        (head,),
    )
    waiting = connection.execute(
        "UPDATE hub.ci_placement p SET state = 'ended', cancel = %s, reason = 'cancelled', ended_at = %s"
        " FROM hub.ci_check c WHERE c.head_id = %s AND p.check_id = c.id AND p.state IN ('requested', 'placed')"
        " RETURNING p.target_id::text",
        (told, now, head),
    ).fetchall()
    running = connection.execute(
        "UPDATE hub.ci_placement p SET cancel = %s FROM hub.ci_check c WHERE c.head_id = %s AND p.check_id = c.id"
        " AND p.state = 'running' AND p.cancel IS NULL RETURNING p.target_id::text",
        (told, head),
    ).fetchall()
    ended = connection.execute(
        f"UPDATE hub.ci_check SET state = 'cancelled', reason = %s, ended_at = %s, {UNLINKED}"
        " WHERE head_id = %s AND state IN ('queued', 'running') RETURNING id, cpus, started_at",
        (reason, now, head),
    ).fetchall()
    for check, cpus, started in ended:
        if started is not None:
            took = int((now - started).total_seconds() * 1000)
            _audit_end(connection, head, check, End("cancelled", reason, duration_ms=took), cpus=cpus, now=now)
    return [row[0] for row in (*running, *waiting) if row[0] is not None]


def clear(connection: Connection, head: UUID) -> list[str] | None:
    """The Review 1 of the head is there, or it needs none (`Pull.cleared`): its checks wait for it no longer."""
    done = connection.execute("UPDATE hub.ci_check SET held = false WHERE head_id = %s AND held", (head,))
    return [] if done.rowcount else None


# -- the queue ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class End:
    """How a check ended."""

    state: str
    reason: str | None = None
    exit_code: int | None = None
    duration_ms: int = 0
    counts: Mapping[str, Any] | None = None
    workvm: str | None = None
    job: str | None = None
    log: str | None = None


def _end_of(state: str, reason: str | None, result: Mapping[str, Any] | None) -> End:
    """The end of the check from its ended placement: the device's result, or why there is none."""
    if state == "gone":
        return End("error", reason)
    if result is None:
        return End("cancelled", reason)
    return End(
        state=str(result["state"]),
        reason=result.get("reason"),
        exit_code=result.get("exit_code"),
        duration_ms=int(result.get("duration_ms") or 0),
        counts=result.get("counts"),
        workvm=result.get("workvm_id"),
        job=result.get("job_id"),
        log=result.get("check_id"),
    )


def pause(end: End, attempt: int) -> timedelta | None:
    """How long a check waits for its next run after an infrastructure fault (`capacity.ci_retry`), None for an end that
    stands. A run that does not count (`ci_retry.UNCOUNTED`) is repeated however often it happens."""
    if end.state != "error" or end.reason not in ci_retry.REASONS:
        return None
    if attempt >= ci_retry.ATTEMPTS and end.reason not in ci_retry.UNCOUNTED:
        return None
    return timedelta(seconds=ci_retry.BACKOFF_S[min(attempt, len(ci_retry.BACKOFF_S)) - 1])


MOVED = (
    "SELECT c.id, c.head_id, c.attempt, c.cpus, p.state, p.reason, p.result, p.started_at"
    " FROM hub.ci_head h JOIN hub.ci_check c ON c.head_id = h.id AND c.state IN ('queued', 'running')"
    " JOIN hub.ci_placement p ON p.check_id = c.id"
    " WHERE h.state = 'open' AND (p.state IN ('ended', 'gone') OR (p.state = 'running') <> (c.state = 'running'))"
    " ORDER BY c.id"
)
"""The checks whose placement went on: claimed, given back to the queue or over."""
AGAIN = (
    "INSERT INTO hub.ci_check (id, head_id, org_id, name, place, command, cwd, cpus, timeout_seconds, n,"
    " attempt, held, state, reason, not_before, created_at) SELECT %s, head_id, org_id, name, place, command,"
    " cwd, cpus, timeout_seconds, n + 1, attempt + %s, held, 'queued', %s, %s, %s FROM hub.ci_check WHERE id = %s"
)
"""The next run of a check a fault of the platform ended, with the reason of the run before, or of one that waited
beside a former merge base (`_renew_base`)."""


def follow(connection: Connection, now: datetime) -> list[str] | None:
    """Take the state of the placements into the checks; an infrastructure fault queues the check again."""
    rows = connection.execute(MOVED).fetchall()
    for check, head, attempt, cpus, placement, reason, result, started in rows:
        if placement == "running":
            connection.execute(
                f"UPDATE hub.ci_check SET state = 'running', started_at = %s, {UNLINKED} WHERE id = %s",
                (started, check),
            )
            continue
        if placement in ("requested", "placed"):  # its device refused it after the claim: nothing ran
            connection.execute(
                f"UPDATE hub.ci_check SET state = 'queued', started_at = NULL, {UNLINKED} WHERE id = %s",
                (check,),
            )
            continue
        end = _end_of(placement, reason, result)
        connection.execute(
            "UPDATE hub.ci_check SET state = %s, reason = %s, exit_code = %s, duration_ms = %s, counts = %s,"
            f" started_at = COALESCE(%s, started_at), ended_at = %s, {UNLINKED} WHERE id = %s",
            (
                end.state,
                end.reason,
                end.exit_code,
                end.duration_ms,
                None if end.counts is None else Jsonb(dict(end.counts)),
                started,
                now,
                check,
            ),
        )
        _audit_end(connection, head, check, end, cpus=cpus, now=now)
        wait = pause(end, attempt)
        if wait is not None:
            ident = uuid7(int(now.timestamp() * 1000))
            counted = int(end.reason not in ci_retry.UNCOUNTED)
            connection.execute(AGAIN, (ident, counted, end.reason, now + wait, now, check))
    return [] if rows else None


RUNNABLE = (
    "SELECT h.id, c.id, h.session_id, h.wg_id, c.cpus, h.priority"
    " FROM hub.ci_head h JOIN hub.ci_check c ON c.head_id = h.id AND c.state = 'queued'"
    " WHERE h.state = 'open' AND NOT c.held AND c.not_before <= %(now)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.ci_placement p WHERE p.check_id = c.id)"
    " ORDER BY h.priority, c.created_at, c.place, c.id"
)
"""The checks that may run and are not in the queue yet."""
QUEUE = (
    "INSERT INTO hub.ci_placement (id, check_id, session_id, wg_id, cpus, priority, state, created_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, 'requested', %s) ON CONFLICT DO NOTHING"
)


def queue(connection: Connection, now: datetime, heads: set[UUID]) -> list[str] | None:
    """Put the checks that may run into the queue of `agent_hub.ciplace`, and their heads into `heads`."""
    rows = connection.execute(RUNNABLE, {"now": now}).fetchall()
    for head, *row in rows:
        connection.execute(QUEUE, (uuid7(int(now.timestamp() * 1000)), *row, now))
        heads.add(head)
    return [] if rows else None


# -- the starts --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Start:
    """An open start of a head (`agent_hub.cistart.store`)."""

    id: UUID
    wg: UUID
    checks: tuple[str, ...]
    automatic: bool
    rerun: bool
    past_review: bool
    by_admin: bool
    org: UUID
    repo: str
    key: tuple[UUID, int]
    sha: str


def open_starts(connection: Connection, now: datetime) -> list[Start]:
    rows = connection.execute(
        "SELECT s.id, s.wg_id, s.checks, s.actor_id IS NULL, s.rerun, s.past_review, s.by_admin, s.org_id, s.repo,"
        " r.id, s.number, s.head_sha FROM hub.ci_start s JOIN hub.core_repo r ON r.org_id = s.org_id"
        " AND r.full_name = s.repo AND r.unlisted_at IS NULL AND r.coordinated"
        " WHERE s.state = 'open' AND s.created_at > %s AND s.repo = ANY(%s::text[])"
        " ORDER BY s.created_at, s.id LIMIT %s",
        (now - timedelta(seconds=starts.OPEN_FOR_S), list(light.PLATFORM), STARTS_AT_ONCE),
    ).fetchall()
    return [Start(*[*row[:2], tuple(row[2]), *row[3:9], (row[9], row[10]), row[11]]) for row in rows]


def _newest(connection: Connection, head: UUID) -> dict[str, tuple[Any, ...]]:
    """The newest run of each check of the head: its ID, number, state and whether it is held."""
    rows = connection.execute(
        "SELECT DISTINCT ON (name) name, id, n, state, held FROM hub.ci_check WHERE head_id = %s ORDER BY name, n DESC",
        (head,),
    ).fetchall()
    return {row[0]: row[1:] for row in rows}


def _refusal(start: Start, head: Head, definition: Definition) -> str | None:
    if not start.automatic and (not start.checks or None in map(definition.named, start.checks)):
        return "unknown_check"  # also a heavy check, and a start without a name, which meant every heavy one
    if (start.rerun or start.past_review or start.by_admin) and start.wg != head.wg:
        return "other_workgroup"
    return None


def take(
    connection: Connection, start: Start, head: Head, definition: Definition, *, cleared: bool, now: datetime
) -> list[str] | None:
    """Carry out the start on its head and end it: `taken`, or `refused` with the reason. A check that waits or runs
    already is not started twice; a rerun runs a finished one again whatever its end was, any other start only one that
    did not get to an end of its own. Nothing when another pass ended the head: the start waits for the next one."""
    if head.id not in {item.id for item in open_heads(connection)}:
        return None
    reason = _refusal(start, head, definition)
    if not starts.end_by_hub(connection, start.id, reason, now):
        return None
    if reason is not None:
        return []
    newest, again = _newest(connection, head.id), False
    for place, check in enumerate(definition.checks):
        if not start.automatic and check.name not in start.checks:
            continue
        ident, n, state, held = newest.get(check.name, (None, 0, None, False))
        if state in ("queued", "running"):
            if held and start.past_review:
                connection.execute("UPDATE hub.ci_check SET held = false WHERE id = %s", (ident,))
            continue
        if start.rerun or state in (None, "error", "cancelled"):
            held = not cleared and not start.past_review
            _insert(connection, head.id, start.org, check, place, n=n + 1, held=held, now=now)
            again = True
    return _renew_base(connection, head.id, now) if again else []


def _renew_base(connection: Connection, head: UUID, now: datetime) -> list[str]:
    """The merge base of the head is read again (`agent_hub.pulls.mergebase`): its base branch may have taken in commits
    the head holds since the last read. The checks that wait get their links anew with it. The devices to tell.

    A device may have read the order of a check that has its links and not claimed it yet. That order names the former
    merge base and is claimed by the ID of its placement alone, so the placement ends and the check waits as a new run
    with one of its own (`queue`): a claim of the former order is refused. One claimed before goes on."""
    connection.execute("UPDATE hub.ci_head SET base_sha = NULL WHERE id = %s AND base_sha IS NOT NULL", (head,))
    replaced = connection.execute(
        "UPDATE hub.ci_placement p SET state = 'ended', cancel = 'superseded', reason = 'cancelled', ended_at = %s"
        " FROM hub.ci_check c WHERE c.head_id = %s AND c.state = 'queued' AND c.url IS NOT NULL AND p.check_id = c.id"
        " AND p.state IN ('requested', 'placed') RETURNING c.id, p.target_id::text",
        (now, head),
    ).fetchall()
    for check, _device in replaced:
        connection.execute(
            "UPDATE hub.ci_check SET state = 'cancelled', reason = 'superseded', ended_at = %s WHERE id = %s",
            (now, check),
        )
        connection.execute(AGAIN, (uuid7(int(now.timestamp() * 1000)), 0, None, now, now, check))
    connection.execute(f"UPDATE hub.ci_check SET {UNLINKED} WHERE head_id = %s AND url IS NOT NULL", (head,))
    return [device for _check, device in replaced if device is not None]


FORMER = (
    "SELECT DISTINCT h.id FROM hub.ci_placement p JOIN hub.ci_check c ON c.id = p.check_id AND c.state = 'queued'"
    " AND c.url IS NOT NULL AND c.base_url IS NULL JOIN hub.ci_head h ON h.id = c.head_id AND h.state = 'open'"
    " WHERE p.state IN ('placed', 'running') AND p.state = 'placed' ORDER BY h.id LIMIT %s"
)
"""The open heads with a placed check that has the link of its head alone: a hub from before the merge base kept it."""
FORMER_AT_ONCE = 10


def replace_former(connection: Connection, now: datetime) -> list[str] | None:
    """Replace the orders of a hub from before the merge base (`FORMER`). A device may still hold one, without a base
    and with the ID the check's order has now, so links that came later would let it claim the check and run it without
    the base. `agent_hub.ciplace.store.report` refuses its claim until then, and `keep_link` leaves such a check
    alone."""
    heads = connection.execute(FORMER, (FORMER_AT_ONCE,)).fetchall()
    return [device for (head,) in heads for device in _renew_base(connection, head, now)] if heads else None


def refuse(connection: Connection, start: Start, reason: str, now: datetime) -> list[str] | None:
    return [] if starts.end_by_hub(connection, start.id, reason, now) else None


# -- the downloads -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Unlinked:
    """A placed check whose device has no download link, or an old one. `base` is the merge base of the head, None until
    the hub's synchronizer read it (`agent_hub.pulls.mergebase`)."""

    check: UUID
    org: str
    repo: str
    alias: str | None
    sha: str
    base: str | None
    device: str


@dataclass(frozen=True)
class Links:
    """GitHub's short-lived download links of a head and of its merge base."""

    url: str
    base_url: str


def without_link(connection: Connection, before: datetime) -> list[Unlinked]:
    """The placed checks whose device lacks one of the two download links, or has them from before `before`. A hub from
    before the merge base kept the link of the head alone."""
    rows = connection.execute(
        "SELECT c.id, h.org_id::text, r.full_name, r.alias, h.head_sha, h.base_sha, p.target_id::text"
        " FROM hub.ci_placement p"
        " JOIN hub.ci_check c ON c.id = p.check_id JOIN hub.ci_head h ON h.id = c.head_id"
        " JOIN hub.core_repo r ON r.id = h.repo_id"
        " WHERE p.state IN ('placed', 'running') AND p.state = 'placed'"
        " AND (c.url_at IS NULL OR c.url_at <= %s OR c.base_url IS NULL) ORDER BY p.priority, p.placed_at, p.id",
        (before,),
    ).fetchall()
    return [Unlinked(*row) for row in rows]


def keep_link(connection: Connection, wanted: Unlinked, links: Links, now: datetime) -> bool:
    """Keep the links on the check while its head still has the merge base they were fetched for: a new start may have
    emptied or renewed it meanwhile (`_renew_base`), and the check then gets its links in a later pass. So it does while
    another transaction changes either row: it may be that start, before its commit. A check with the link of its head
    alone gets none: its order is replaced (`replace_former`)."""
    done = connection.execute(
        "WITH held AS MATERIALIZED (SELECT c.id FROM hub.ci_check c JOIN hub.ci_head h ON h.id = c.head_id"
        " WHERE c.id = %s AND c.state = 'queued' AND h.base_sha = %s AND (c.url IS NULL OR c.base_url IS NOT NULL)"
        " FOR NO KEY UPDATE OF c SKIP LOCKED FOR SHARE OF h SKIP LOCKED)"
        " UPDATE hub.ci_check c SET url = %s, url_at = %s, base_url = %s FROM held WHERE c.id = held.id",
        (wanted.check, wanted.base, links.url, now, links.base_url),
    )
    return done.rowcount > 0


def give_up_link(connection: Connection, check: UUID, before: datetime, now: datetime) -> str | None:
    """Release the placement of a check placed up to `before` that lacks a link; its device, or None while it may still
    wait. `follow` takes it as a fault of the platform, so the check runs again within the bounds of `ci_retry`. A check
    that has both links is never touched: its device may be about to claim it."""
    row = connection.execute(
        "UPDATE hub.ci_placement p SET state = 'gone', reason = %s, ended_at = %s FROM hub.ci_check c"
        " WHERE c.id = %s AND p.check_id = c.id AND p.state = 'placed' AND p.placed_at <= %s"
        " AND (c.url IS NULL OR c.base_url IS NULL) RETURNING p.target_id::text",
        (NO_LINK, now, check, before),
    ).fetchone()
    return None if row is None else str(row[0])


def orders_read(device: UUID) -> kept.Read:
    """The read of `device_orders`."""
    return kept.Read(
        "SELECT p.id::text, p.wg_id::text, p.cpus, p.state, p.cancel, h.id::text, h.org_id::text, h.task_id::text,"
        " h.session_id::text, c.id::text, c.name, c.command, c.cwd, c.timeout_seconds, r.full_name, h.number,"
        " h.head_sha, h.base, c.created_at,"
        " CASE WHEN p.state = 'placed' AND c.base_url IS NOT NULL THEN c.url END, p.placed_at,"
        " CASE WHEN p.state = 'placed' AND c.url IS NOT NULL THEN c.base_url END, h.base_sha"
        " FROM hub.ci_placement p"
        " JOIN hub.ci_check c ON c.id = p.check_id JOIN hub.ci_head h ON h.id = c.head_id"
        " JOIN hub.core_repo r ON r.id = h.repo_id"
        " WHERE p.target_id = %s AND p.state IN ('placed', 'running') ORDER BY p.placed_at, c.place, p.id",
        (device,),
    )


def device_orders(connection: Connection, device: UUID) -> list[dict[str, Any]]:
    """The open checks of the hub's queue placed on the device (`ci_checks` of its desired state). The links stand only
    in an order the device has not claimed yet, and only both together; `base` is the merge base of the head."""
    return [
        {
            "id": row[0],
            "wg_id": row[1],
            "cpus": row[2],
            "state": row[3],
            "cancel": row[4],
            "run": row[5],
            "owner": {"org_id": row[6], "wg_id": row[1], "task_id": row[7], "session_id": row[8]},
            "key": row[9],
            "check": {
                "name": row[10],
                "command": row[11],
                "cwd": row[12],
                "cpus": row[2],
                "timeout_seconds": row[13],
            },
            "head": {"repo": row[14], "number": row[15], "sha": row[16], "base_ref": row[17]},
            "queued_at": row[18],
            "url": row[19],
            "placed_at": row[20],
            "base": None if row[21] is None else {"sha": row[22], "url": row[21]},
        }
        for row in kept.rows(connection, orders_read(device))
    ]
