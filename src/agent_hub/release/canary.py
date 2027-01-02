"""The canary task of a production rollout (ADR-1821 section 13): one ordinary task of an approving person proves on
one named runner device, closed for the release, that a task still makes a signed commit there.

**Created after the approval.** `POST /v1/tasks` with `release_request` creates the task (`require`, `attach`): only a
person whose stored approval of this open or ordered request counts now, one canary per request. The release page
sends it right after the approval, warns before it when no model access (`access`) is there, and reads which requests
have a canary already (`created`). The hub never reads the task's instruction. It waits without a device; the hold of
`agent_hub.scheduler.canary` keeps it off every device.

**The agent that created it** (ADR-5312 section 7, ADR-4749 section 7). A canary an agent with full access created
stores that agent (`attach`), and it counts only while that agent is not revoked (`NOT_OF_REVOKED`, the condition of
`agents.production.not_of_revoked`): the command binds none of a revoked agent, the hold places it on no device, and
the job ends it with `agent_revoked`, before a device or on one, and closes its task. The revocation ends it by its one
update of `hub.agent`; a canary a person created themselves names no agent.

**Bound by the rollout.** `agent-hub release canary <device> <commit> <request>` (`run`) names the device and the
release commit, once the request's merge made exactly this commit and exactly this request closed the device, one of
the platform's own (`rollout.FOREIGN`). A newer request that took the pause over holds it: the canary starts no more.
The scheduler then places the task there, with the session, the commit path and the model access of every task. A
repeated call answers the same canary; another device or commit is refused. The task stays with this device: when the
device fails, the canary fails, and the hub gives the task to no other one (owner decision of 2026-12-25).

**The head of the branch** (`read_heads`, the job `release.facts`): every pass reads the head of `BRANCH`, its parents
and GitHub's state of its signature for the organizations with a waiting canary, whatever the canary does, and keeps
them on its row with the time the read began, or the code of a failed read. Nothing else asks GitHub: the binding and
the result use the kept head alone, and a missing or old one holds them until the next read (rule E-93).

**The result** (`settle`, the same job, from the database alone): the task's session succeeded with `github.commit` and
`github.push` on exactly the bound device, and the head read after that is a new commit on top of the head kept at the
binding, whose signature GitHub reports as valid. The hub does not see which commit an operation made (its result is
sealed), so the new head of the fixed branch after the push stands for it.

**The end without a run.** A canary that never had a device ends, and its task is closed, when the request is void, its
merge was refused for a reason after which the request takes no approval again (`review.RENEWABLE`), the rollout opened
a device of the request again (`stop`, called by `release reopen`), its session or task was ended, no rollout named a
device within the longest validity of a release text (`text.MAX_VALIDITY`, section 3), or the named device took no
session within `RUN_MAX` of the binding. A canary of a revoked agent ends the same way (above).

**Every end closes the task** in the same transaction, passed, failed or without a run: that ends the hold, so the task
is tied to a device at most until then, and nothing is left the hub could move (rule E-78).

**Lock order.** The global audit lock comes before the canary's row at every writer that appends an audit row (`run`,
`_one`, `release reopen`), as before the task rows (`agent_hub.sessions.taskstate`, module docstring): no transaction
waits for the audit lock while it holds a canary's row.

Every change writes one `pr.release_approval` audit row (`canary_*`) without the instruction, a text or a key.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import combinations, defaults, production
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK, AuditRow, append_audit
from agent_hub.auth.approval_keys import COUNTS
from agent_hub.billing import credit
from agent_hub.config import HubConfig
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.features import ADMIN_PRIVATE_ACCESSES, MULTI_AGENT
from agent_hub.merging.policy import TokenSource
from agent_hub.orgs.logs import platform_state
from agent_hub.release import approvals, facts, gate, review, rollout
from agent_hub.release.rollout import Outcome
from agent_hub.release.text import MAX_VALIDITY
from agent_hub.scheduler import load, reach
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import HUB, audit, close_task, lock_task

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.release")
BRANCH = facts.CANARY_BRANCH
VALID = "VALID"
UNCHECKED = frozenset({"GPGVERIFY_ERROR", "GPGVERIFY_UNAVAILABLE", "OCSP_ERROR", "OCSP_PENDING"})
"""GitHub's states of a signature it could not check yet (`facts.Head.signature`)."""
RUN_MAX = timedelta(hours=1)
"""How long a bound canary may take from the binding to its verified commit."""
IDLE_GRACE = timedelta(minutes=5)
"""How long the session may rest without an open operation, and after the push GitHub may show the old head or a
signature it has not checked, before the canary counts as failed."""
PER_PASS = 20
"""The most canaries one pass looks at (one per release in practice)."""
OWN_KEY = "SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary"

_REQUEST = "SELECT id, state FROM hub.release_request WHERE wg_id = %s AND request_id = %s FOR UPDATE"
_APPROVED = (
    "SELECT a.fingerprint, a.agent_id FROM hub.release_approval a WHERE a.release_id = %s AND a.person_id = %s"
    f" AND {COUNTS}"
)
"""The approvals of the person for the release whose key is still active: their own, or the one their agent with full
access gave with its own key (ADR-5312), which is the person's approval for the canary as well."""
_OF_REQUEST = (
    "SELECT c.task_id FROM hub.release_canary c JOIN hub.release_request r ON r.id = c.release_id"
    " WHERE r.request_id = %s ORDER BY c.created_at DESC LIMIT 1"
)
_CREATED = (
    "SELECT r.request_id FROM hub.release_request r JOIN hub.release_canary c ON c.release_id = r.id"
    " WHERE r.wg_id = %s AND r.request_id = ANY(%s) ORDER BY r.request_id"
)
NOT_OF_REVOKED = production.not_of_revoked("c.agent_id")
"""The canary `c` counts: a person created it themselves, or the agent that created it is not revoked (module
docstring). `agent_hub.scheduler.canary.HOLD` holds the same condition."""
_ROW = (
    "SELECT c.task_id, c.release_id, c.org_id, c.wg_id, c.state, c.reason, c.device_id, c.commit_sha, c.bound_at,"
    " c.base_sha, c.seen_sha, c.seen_parents, c.seen_signature, c.read_at, c.stopped_at, c.created_at, r.request_id,"
    f" r.number, r.state, m.state, m.merge_sha, m.reason, {NOT_OF_REVOKED}"
    " FROM hub.release_canary c JOIN hub.release_request r ON r.id = c.release_id"
    " LEFT JOIN hub.merge_request m ON m.id = r.merge_request_id WHERE c.task_id = %s FOR UPDATE OF c"
)
_WAITING = "SELECT task_id FROM hub.release_canary WHERE state = 'waiting' ORDER BY created_at, task_id LIMIT %s"
_ORGS = "SELECT DISTINCT org_id FROM hub.release_canary WHERE state = 'waiting' ORDER BY org_id LIMIT %s"
_KEEP = (
    "UPDATE hub.release_canary SET seen_sha = %(sha)s, seen_parents = %(parents)s, seen_signature = %(signature)s,"
    " read_at = %(now)s, read_error = NULL, error_at = NULL WHERE org_id = %(org)s AND state = 'waiting'"
)
_FAILED = (
    "UPDATE hub.release_canary SET read_error = %(code)s, error_at = %(now)s"
    " WHERE org_id = %(org)s AND state = 'waiting'"
)
_SESSION = (
    "SELECT s.id, s.device_id, s.state, coalesce((SELECT max(t.received_at) FROM hub.session_transition t"
    " WHERE t.session_id = s.id), s.created_at) FROM hub.session s WHERE s.task_id = %s AND s.depth = 0"
    " ORDER BY s.created_at, s.id"
)
_MADE = (
    "SELECT max(o.finished_at) FILTER (WHERE o.type = 'github.commit' AND o.state = 'succeeded'),"
    " max(o.finished_at) FILTER (WHERE o.type = 'github.push' AND o.state = 'succeeded'),"
    " count(*) FILTER (WHERE o.state IN ('received', 'accepted', 'executing'))"
    " FROM hub.operation o WHERE o.session_id = %s AND o.device_id = %s"
)
_CLOSED_BY = "SELECT placement_paused_release, runner_commit, kind FROM hub.device WHERE id = %s AND state <> 'removed'"
_STOP = (
    "UPDATE hub.release_canary c SET stopped_at = %(now)s, updated_at = %(now)s FROM hub.release_request r"
    " WHERE r.id = c.release_id AND r.request_id = %(request)s AND c.state = 'waiting' AND c.stopped_at IS NULL"
    " AND NOT EXISTS (SELECT 1 FROM hub.session s WHERE s.task_id = c.task_id AND s.device_id IS NOT NULL)"
)

AGENT_REVOKED = "agent_revoked"
"""The reason of a canary that ended because the agent that created it is revoked."""
SENTENCES = {
    AGENT_REVOKED: "The agent that created the canary is revoked, so the canary does not run.",
    "release_void": "The release request became void before the canary ran.",
    "merge_refused": "The release was not merged, so the canary did not run.",
    "rollout_stopped": "The rollout opened a device again before the canary ran.",
    "expired": "The canary waited too long for its rollout and was ended.",
    "not_placed": "The device took no session of the canary in time.",
    "task_ended": "The canary task was ended before it ran.",
    "session_failed": "The session of the canary failed on the device.",
    "session_ended": "The session of the canary ended without a commit.",
    "moved": "The hub moved the canary to another device.",
    "no_commit": "The session of the canary made no commit.",
    "no_new_head": "GitHub shows no new commit on the canary branch after the push.",
    "unread": "The hub could not read the canary branch from GitHub after the push.",
    "unverified": "GitHub does not report the canary's commit as verified.",
    "wrong_parent": "The new commit on the canary branch does not follow the one before the canary.",
    "too_slow": "The canary made no verified commit in time.",
}
"""One sentence for each reason of a canary that failed or ended (`agent-hub release canary`, exit 1)."""


@dataclass(frozen=True)
class Canary:
    """One row of `hub.release_canary` with its request and merge request (`_ROW`)."""

    task: UUID
    release: UUID
    org: UUID
    wg: UUID
    state: str
    reason: str | None
    device: UUID | None
    commit: str | None
    bound_at: datetime | None
    base: str | None
    """The head of the canary branch at the binding; None for no such branch."""
    seen: str | None
    parents: list[str] | None
    signature: str | None
    """The head of the canary branch the job read last (`read_heads`), None for no such branch."""
    read_at: datetime | None
    """When that read began; None before the first one."""
    stopped_at: datetime | None
    created_at: datetime
    request: str
    number: int
    request_state: str
    merge_state: str | None
    merge_sha: str | None
    merge_reason: str | None
    counts: bool = True
    """`NOT_OF_REVOKED`: no agent created it, or that agent is not revoked."""


def _locked(connection: Connection, task: UUID) -> Canary | None:
    """The canary of a task with its row locked."""
    row = connection.execute(_ROW, (task,)).fetchone()
    return None if row is None else Canary(*row)


def _audit(connection: Connection, found: Canary, event: str, now: datetime, *, user: UUID | None = None) -> None:
    """One `pr.release_approval` row of the canary: its event, the pull request, the request's state, the reason of its
    end and the approvals that count; the bound device as the row's device."""
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub" if user is None else "user",
            actor_id=user,
            action=approvals.AUDIT,
            result="ok",
            org_id=found.org,
            wg_id=found.wg,
            task_id=found.task,
            device_id=found.device,
            target_kind="release_request",
            target_id=str(found.release),
            detail={
                "event": event,
                "pull": found.number,
                "state": found.request_state,
                "reason": found.reason,
                "count": approvals.counting(connection, [found.release])[found.release],
            },
        ),
    )


def require(connection: Connection, user: UUID, wg: UUID, request: str) -> UUID:
    """The row ID of the release request a new task of `user` may be the canary of (module docstring), its row locked:
    `404 not_found` for a request the workgroup does not have, `409 conflict` with the reason `request_void` or `exists`
    (it has a canary), `403 forbidden` with `release_approval_required` when no approval of the person counts now."""
    row = connection.execute(_REQUEST, (wg, request)).fetchone()
    if row is None:
        raise HubError("not_found")
    if row[1] == "void":
        raise HubError("conflict", detail={"reason": "request_void"})
    release = cast(UUID, row[0])
    given = connection.execute(_APPROVED, (release, user)).fetchall()
    if not any(gate.listed(fingerprint, agent) for fingerprint, agent in given):  # with its key active: it counts
        raise HubError("forbidden", detail={"reason": "release_approval_required"})
    if connection.execute("SELECT 1 FROM hub.release_canary WHERE release_id = %s", (release,)).fetchone() is not None:
        raise HubError("conflict", detail={"reason": "exists"})
    return release


def attach(
    connection: Connection,
    release: UUID | None,
    task: UUID,
    *,
    org: UUID,
    wg: UUID,
    user: UUID,
    now: datetime,
    agent: UUID | None = None,
) -> None:
    """Make the new task the canary of the request `require` answered, in the same transaction; nothing for a task
    that is no canary (None). `agent`: the agent with full access that creates it, stored with the canary (module
    docstring); None for the person themselves."""
    if release is None:
        return
    connection.execute(
        "INSERT INTO hub.release_canary (task_id, release_id, org_id, wg_id, person_id, state, created_at, updated_at,"
        " agent_id) VALUES (%s, %s, %s, %s, %s, 'waiting', %s, %s, %s)",
        (task, release, org, wg, user, now, now, agent),
    )
    _audit(connection, cast(Canary, _locked(connection, task)), "canary_created", now, user=user)


def request_of(connection: Connection, task: UUID) -> str | None:
    """The release request a stored task is the canary of; None for every other task."""
    row = connection.execute(
        "SELECT r.request_id FROM hub.release_canary c JOIN hub.release_request r ON r.id = c.release_id"
        " WHERE c.task_id = %s",
        (task,),
    ).fetchone()
    return None if row is None else str(row[0])


def access(connection: Connection, config: HubConfig, user: UUID, *, org: UUID, wg: UUID, now: datetime) -> bool:
    """Whether the canary `user` would create in the workgroup `wg` of `org` now has a model access to run on. It runs
    what every new task without a choice of its own runs (`agents.defaults.within`: the workgroup's default, else the
    person's current access), of either agent program: a subscription the placement counts for that program
    (`reach.subscriptions`; the released ones of the operator's pool too - the grant of the pool alone is none), the
    person's own API key of that program, or DFX access while the organization has credit. While the
    feature `multi_agent` is off the person's access setting decides, as for every task then. An own subscription its
    provider refused or that needs a login is none, by the rule of the access walk, and without the person's setting to
    cross no DFX access takes its place (`reach.paid_barred`). It says nothing of a limit that is used up right now,
    and nothing of one device: that the access decision answers at the start."""
    admin_on = config.features.enabled(ADMIN_PRIVATE_ACCESSES)
    if config.features.enabled(MULTI_AGENT):
        pinned, _model = defaults.within(connection, wg, user, config.platform_root_key, None, admin_on=admin_on)
        walk = reach.Walk(pinned.kind, pinned)
    else:
        walk = reach.walked(connection, None, user)
    platform = platform_state(connection, config.platform_root_key) if walk.reaches() else None
    if walk.reaches():
        if reach.subscriptions(connection, org, user, walk, now=now, private=admin_on, platform=platform).owners():
            return True
    elif walk.kind == combinations.API_KEY:
        kind = reach.OWN_API_KEY if walk.program is None else walk.program.credential_kind
        return connection.execute(OWN_KEY, (user, kind)).fetchone() is not None
    if walk.kind == reach.AUTO and reach.paid_barred(connection, user, walk, org, lambda: platform, private=admin_on):
        return False
    return walk.kind in (reach.AUTO, combinations.PLATFORM) and not credit.exhausted(connection, org, now)


def created(connection: Connection, wg: UUID, requests: list[str]) -> list[str]:
    """Which of the release requests `requests` of the workgroup have their canary, whatever became of it."""
    rows = connection.execute(_CREATED, (wg, requests)).fetchall()
    return [str(row[0]) for row in rows]


def stop(connection: Connection, request: str, now: datetime) -> None:
    """The rollout of `request` opened a device again: a canary of it that had no device yet runs no more (the hold
    refuses it from this commit on, `settle` ends it)."""
    connection.execute(_STOP, {"request": request, "now": now})


def _refusal(
    connection: Connection, found: Canary, device: UUID, commit: str, now: datetime, *, online: int
) -> Outcome | None:
    """Why `run` cannot bind the canary to the device now; None when it can."""
    if found.request_state != "ordered" or found.merge_state != "merged" or found.merge_sha != commit:
        return Outcome(False, "The merge of this release request did not make this commit.")
    row = connection.execute(_CLOSED_BY, (device,)).fetchone()
    if row is None:
        return rollout.UNKNOWN
    serving = {item.device_id for item in load.candidates(connection, found.wg, now, online)}
    unread = found.read_at is None or found.read_at < now - facts.MAX_AGE
    checks = (
        (rollout.FOREIGN, row[2] != rollout.PLATFORM),
        (Outcome(False, "This release request did not close the device."), row[0] != found.request),
        (Outcome(False, "The runner of the device does not run this release."), row[1] != commit),
        (Outcome(False, "The device does not serve the workgroup of the canary task."), str(device) not in serving),
        (Outcome(False, "The hub has no current read of the canary branch yet.", running=True), unread),
    )
    return next((answer for answer, holds in checks if holds), None)


def _state(found: Canary, device: UUID, commit: str) -> Outcome | None:
    """The answer for a canary that ended or is bound already; None for one that still has to be bound."""
    if found.device is not None and (found.device, found.commit) != (device, commit):
        return Outcome(False, "The canary of this release request runs on another device or commit.")
    if found.state == "passed":
        return Outcome(True, "The device made a commit that GitHub reports as verified.")
    if found.state != "waiting":
        return Outcome(False, SENTENCES[cast(str, found.reason)])
    if not found.counts or found.stopped_at is not None:  # bound or not: the job ends it
        return Outcome(False, SENTENCES["rollout_stopped" if found.counts else AGENT_REVOKED])
    if found.device is None:
        return None
    return Outcome(False, "The canary has not finished yet.", running=True)


def run(connection: Connection, device: UUID, commit: str, request: str, *, now: datetime, online: int) -> Outcome:
    """`agent-hub release canary` (module docstring): bind the canary to the device, or answer what became of it."""
    row = connection.execute(_OF_REQUEST, (request,)).fetchone()
    if row is None:
        return Outcome(False, "No canary task was created for this release request.")
    connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))  # before the row (module docstring, lock order)
    found = cast(Canary, _locked(connection, row[0]))  # no canary is ever deleted (rule E-66)
    known = _state(found, device, commit)
    if known is not None:
        return known
    refused = _refusal(connection, found, device, commit, now, online=online)
    if refused is not None:
        return refused
    connection.execute(
        "UPDATE hub.release_canary SET device_id = %s, commit_sha = %s, bound_at = %s, base_sha = seen_sha,"
        " updated_at = %s WHERE task_id = %s",
        (device, commit, now, now, found.task),
    )
    _audit(connection, cast(Canary, _locked(connection, found.task)), "canary_bound", now)
    return Outcome(False, "The canary may start on the device now.", running=True)


# ----------------------------------------------------------------------------- the job's pass (`read_heads`, `settle`)


def read_heads(
    pool: Any, clock: Callable[[], datetime], tokens: TokenSource, *, reader: facts.Reader | None = None
) -> int:
    """Read the head of the canary branch once for each organization with a waiting canary and keep it on their rows
    (module docstring), or the code of a failed read, which leaves the last head to age out; the number of heads read.
    GitHub is read outside every transaction (E-88)."""
    if not tokens.ready():
        return 0
    with pool.connection() as connection:
        orgs = [org for (org,) in connection.execute(_ORGS, (PER_PASS,)).fetchall()]
    if not orgs:
        return 0
    found = facts.Reader(tokens) if reader is None else reader
    read = 0
    try:
        for org in orgs:
            began = clock()  # before the read, so a head read after a push is never one from before it
            try:
                head = found.read_head(str(org))
            except facts.FactError as error:
                with transaction(pool) as connection:
                    connection.execute(_FAILED, {"org": org, "code": error.code, "now": clock()})
                LOG.warning("release.canary read failed org=%s code=%s", org, error.code)
                continue
            sha, parents, signature = (None, None, None) if head is None else (head.sha, head.parents, head.signature)
            kept = {"sha": sha, "parents": None if parents is None else list(parents), "signature": signature}
            with transaction(pool) as connection:
                connection.execute(_KEEP, {**kept, "org": org, "now": began})
            read += 1
    finally:
        if reader is None:
            found.close()
    return read


@dataclass(frozen=True)
class Ran:
    """The first session of the canary that had a device, and what it did there."""

    device: UUID
    state: str
    at: datetime
    committed: datetime | None
    pushed: datetime | None
    open: int
    followed: bool
    """A later main session of the task had a device other than this one."""


def _ran(connection: Connection, task: UUID) -> tuple[Ran | None, str | None]:
    """The session of the canary that had a device (None before) and the state of the task's newest main session."""
    rows = connection.execute(_SESSION, (task,)).fetchall()
    placed = [row for row in rows if row[1] is not None]
    newest = None if not rows else str(rows[-1][2])
    if not placed:
        return None, newest
    session, device, state, at = placed[0]
    [(committed, pushed, still)] = connection.execute(_MADE, (session, device)).fetchall()
    followed = any(row[1] != device for row in placed)
    return Ran(device, str(state), at, committed, pushed, int(still), followed), newest


def _late(found: Canary, now: datetime) -> bool:
    """The canary was bound `RUN_MAX` ago or longer."""
    return found.bound_at is not None and now >= found.bound_at + RUN_MAX


def _unplaced(found: Canary, newest: str | None, now: datetime) -> str | None:
    """Why a canary that never had a device ends now; None while it may still run."""
    late = _late(found, now)
    renewable = found.merge_state == "refused" and found.merge_reason in review.RENEWABLE  # may be approved again
    checks = (
        ("rollout_stopped", found.stopped_at is not None),
        ("release_void", found.request_state == "void"),
        ("merge_refused", found.merge_state in ("refused", "failed", "cancelled") and not renewable),
        ("task_ended", newest in (None, "stopping", "stopped", "failed")),
        ("not_placed", late),
        # a named device has its `RUN_MAX`
        ("expired", found.bound_at is None and now >= found.created_at + MAX_VALIDITY),
    )
    return next((reason for reason, holds in checks if holds), None)


End = tuple[str, str | None]
"""How a canary ends: `("passed", None)`, `("failed", <reason>)` or, without a run, `("ended", <reason>)`."""


def _made(found: Canary, pushed: datetime, late: bool) -> End | None:
    """What the kept head of the canary branch says of the commit pushed at `pushed`; None while it says nothing yet: it
    was read before the push, or it still shows the old head or a signature GitHub has not checked (`IDLE_GRACE`)."""
    if found.read_at is None or found.read_at < pushed:
        return ("failed", "unread") if late else None
    waited = late or found.read_at >= pushed + IDLE_GRACE
    fresh = found.seen is not None and found.seen != found.base
    if not waited and (not fresh or found.signature in UNCHECKED):
        return None
    checks = (
        ("no_new_head", not fresh),
        ("unverified", found.signature != VALID),
        ("wrong_parent", found.base is not None and found.base not in (found.parents or ())),
    )
    return next((("failed", reason) for reason, holds in checks if holds), ("passed", None))


def judge(found: Canary, ran: Ran, now: datetime) -> End | None:
    """The end of a canary that had a device, from its row and its session's records alone; None while it runs."""
    if ran.device != found.device:
        return "failed", "moved"
    late = _late(found, now)
    if ran.committed is not None and ran.pushed is not None:
        return _made(found, ran.pushed, late)
    rests = ran.state in ("idle", "suspended") and not ran.open and now >= ran.at + IDLE_GRACE
    checks = (
        ("moved", ran.followed),
        ("session_failed", ran.state == "failed"),
        ("session_ended", ran.state in ("stopping", "stopped")),
        ("no_commit", rests),
        ("too_slow", late),
    )
    return next((("failed", reason) for reason, holds in checks if holds), None)


def _finish(
    connection: Connection, found: Canary, state: str, reason: str | None, now: datetime, *, head: str | None = None
) -> None:
    """Store the end of the canary with its audit row."""
    connection.execute(
        "UPDATE hub.release_canary SET state = %s, reason = %s, head_sha = %s, updated_at = %s WHERE task_id = %s",
        (state, reason, head, now, found.task),
    )
    _audit(connection, cast(Canary, _locked(connection, found.task)), f"canary_{state}", now)


def _end(connection: Connection, found: Canary, end: End, now: datetime, effects: Effects) -> None:
    """End a canary: its task is closed and held no more, in one transaction (module docstring)."""
    from agent_hub.sessions import rows  # noqa: PLC0415 - as `agent_hub.tasks.completion`
    from agent_hub.tasks.service import stop_sessions  # noqa: PLC0415 - the service imports this module

    task = lock_task(connection, found.task)
    if task is not None and task.state != "closed":
        closed = close_task(connection, task, now, HUB, effects)
        stop_sessions(connection, closed, now, HUB, effects)
        audit(connection, HUB, "task.close", closed, now, detail={"by": "hub"})
        effects.org_frame(closed.org_id, "task", rows.task_json(connection, closed.id) or {})
    state, reason = end
    _finish(connection, found, state, reason, now, head=found.seen if state == "passed" else None)


def _one(pool: Any, task: UUID, now: datetime) -> None:
    """One waiting canary in its own transaction."""
    effects = Effects()
    with transaction(pool) as connection:
        lock_task(connection, task)  # the audit lock, the task row, then the canary's (module docstring)
        found = _locked(connection, task)
        if found is None or found.state != "waiting":
            return
        ran, newest = _ran(connection, task)
        end: End | None = None
        if not found.counts:  # of a revoked agent: it takes no effect, before a device or on one
            end = ("ended" if ran is None else "failed"), AGENT_REVOKED
        elif ran is None:
            reason = _unplaced(found, newest, now)
            if reason is not None:
                end = "ended", reason
        else:
            end = judge(found, ran, now)
        if end is not None:
            _end(connection, found, end, now, effects)
    effects.flush()


def settle(pool: Any, clock: Callable[[], datetime]) -> int:
    """One pass of the job over the waiting canaries, from the database alone (module docstring); how many it looked at.
    Without a kept head none is bound and none passes, but each still ends."""
    with pool.connection() as connection:
        waiting = connection.execute(_WAITING, (PER_PASS,)).fetchall()
    for (task,) in waiting:
        _one(pool, task, clock())
    return len(waiting)
