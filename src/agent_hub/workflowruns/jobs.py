"""The job `workflowruns.send` (`agent_hub.workflowruns`): every `INTERVAL_SECONDS` it sends the queued requests, the
oldest first, each at most once.

1. A claim older than `STUCK` was left by a hub that stopped after the call or before it recorded the outcome: it ends
   `unsettled` `no_outcome` and is never sent again (`SETTLE`).
2. Each queued request (`QUEUED`, in pages of `LIMIT`, until `LIMIT` of them did more than wait) is held by its primary
   key without waiting (`HELD`) and judged once more as at the request (`store.judge`), because the branch, the review,
   the user's right and the slot may have changed meanwhile: `refused` with the reason (`rights_lost` for a lost right,
   `run_changed` for a run with a newer attempt, `no_open_pull` when the branch belongs to another pull request than the
   one the request names, `led_by_other` when another orchestrator leads that one by now, `expired` after
   `store.OPEN_FOR`; a re-run outside the list, kept in a table of its own, as `outside.judged` judges it, whose claim
   also keeps the attempt it follows when the request did not know it). While the hub cannot write in the
   repository (`sender.Sender.held`: no writer for the organization, or GitHub's answer does not decide on the
   repository yet) the request waits, and the next pages of the pass leave out the other requests of that repository
   which have not expired: however many wait, they never hold a request of another repository (ADR-2842), and a pass
   reads at most one page of waiting requests per repository. Otherwise the claim is committed before the call.
3. Outside every transaction the write (`sender.Sender.send`). Once it holds its token, right before the call to
   GitHub, the whole judgement of step 2 runs once more on the claimed row (`_gone`), since the token may have taken its
   time: the right, the repository, the pull request with its review and lead, the exact attempt of a re-run and the
   slot, which the claimed request itself does not hold. What no longer applies ends `refused` with the reason of
   step 2, and nothing is sent. Another transaction records the end on the claimed row. When the writer answers
   `sender.WAITING` (GitHub's answer no longer decides on the repository, nothing was sent), that transaction gives the
   claim back instead (`RELEASE`): the request is `queued` again and waits as in step 2, without an audit row.

Every end is audited with the user and the agent that asked; of the hub's own re-run of a red branch (ADR-4983), which
has neither, with the hub. One of these that ends `refused` or `unsettled` wakes the job of the repairs after the
commit.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import redrepair
from agent_hub.agents.fullaccess import has_full
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.jobs import Job
from agent_hub.orchestration import gate
from agent_hub.orchestration.holder import Holder
from agent_hub.orchestration.store import Target as Led

from . import catalog, outside, routes, store, target
from .sender import REFUSED, UNSETTLED, WAITING, Order, Outcome, Sender

LOG = logging.getLogger("agent_hub.workflowruns")
INTERVAL_SECONDS = 5.0
LIMIT = 20
STUCK = timedelta(minutes=15)
"""How long a claim may stay without an outcome, as `agent_hub.records.outside_write.STUCK`: far beyond the bounded
call."""
TABLES = {False: "hub.workflow_run_request", True: outside.TABLE}
"""Where the requests stand: those of the coordinated repositories, and those outside the list (True)."""
_QUEUED = " UNION ALL ".join(
    f"(SELECT id, org_id, repo, created_at, {str(beyond).lower()} AS beyond FROM {table} WHERE state = 'queued'"
    " AND (created_at, id) > (%(after)s, %(last)s) AND NOT (created_at > %(open)s AND (org_id, repo) IN"
    " (SELECT w.org_id, w.repo FROM unnest(%(orgs)s::uuid[], %(repos)s::text[]) AS w (org_id, repo)))"
    " ORDER BY created_at, id LIMIT %(limit)s)"
    for beyond, table in TABLES.items()
)
QUEUED = (
    f"SELECT q.id, q.org_id, q.repo, q.created_at, q.beyond FROM ({_QUEUED}) AS q"
    " ORDER BY q.created_at, q.id LIMIT %(limit)s"
)
"""The next page of queued requests of both tables after a position (`after`, `last`), without those of the repositories
found waiting (`orgs` and `repos`, pair by pair) that were asked after `open` and so have not expired: a walk of the
partial indexes `workflow_run_request_queued` and `workflow_run_outside_queued`."""
FIRST = (datetime.min.replace(tzinfo=UTC), UUID(int=0))
"""The position before every request."""
HELD = {
    beyond: f"SELECT {columns} FROM {TABLES[beyond]} WHERE id = %s AND state = 'queued' FOR NO KEY UPDATE SKIP LOCKED"
    for beyond, columns in ((False, f"{store.COLUMNS}, false"), (True, outside.COLUMNS))
}
CLAIM = "UPDATE hub.workflow_run_request SET state = 'claimed', claimed_at = %s, head_sha = %s WHERE id = %s"
CLAIM_OUTSIDE = f"UPDATE {outside.TABLE} SET state = 'claimed', claimed_at = %s, run_attempt = %s WHERE id = %s"
"""The claim of a re-run outside the list, with the attempt it follows (`outside.Rerun.attempt`)."""
RELEASE = {
    beyond: f"UPDATE {table} SET state = 'queued', claimed_at = NULL WHERE id = %s AND state = 'claimed'"
    for beyond, table in TABLES.items()
}
"""A claim whose write sent nothing and may still be sent (`sender.WAITING`)."""
END = (
    "UPDATE hub.workflow_run_request SET state = %s, reason = %s, made_run_id = %s, ended_at = %s"
    " WHERE id = %s AND state = %s"
    " RETURNING id"
)
END_OUTSIDE = (
    f"UPDATE {outside.TABLE} SET state = %s, reason = %s, ended_at = %s WHERE id = %s AND state = %s RETURNING id"
)
SETTLE = {
    beyond: f"UPDATE {table} SET state = 'unsettled', reason = 'no_outcome', ended_at = %(now)s WHERE id IN"
    f" (SELECT id FROM {table} WHERE state = 'claimed' AND claimed_at < %(before)s"
    " ORDER BY claimed_at, id LIMIT %(limit)s FOR NO KEY UPDATE SKIP LOCKED) RETURNING id, org_id, "
    f"{'%(rerun)s::text' if beyond else 'action'}, actor_id, agent_id"
    for beyond, table in TABLES.items()
}
SENDER: list[Any] = [Sender()]
"""The writer of the passes (tests set a double)."""


def _end(connection: Any, row: Any, outcome: Outcome, now: datetime, *, before: str) -> str:
    """End the request with `outcome` when it is still `before`, with its audit row; its state."""
    state, reason, made = outcome
    if row[23]:
        ended = connection.execute(END_OUTSIDE, (state, reason, now, row[0], before)).fetchone()
    else:
        ended = connection.execute(END, (state, reason, made, now, row[0], before)).fetchone()
    if ended is not None:
        store.audit(
            connection,
            org=row[1],
            user=row[12],
            agent=row[13],
            event=state,
            action=row[3],
            reason=reason,
            request=row[0],
            now=now,
        )
    return state


def _followed(user: UUID | None, state: str) -> None:
    """After the commit of an end: the hub's own re-run of a red branch, which no `user` asked for, went nowhere, so the
    job that waits for it orders the repair now (`agent_hub.redrepair`, E-105)."""
    if user is None and state in (REFUSED, UNSETTLED):
        redrepair.announce()


def _led(connection: Any, row: Any, number: int | None, now: datetime) -> bool:
    """Whether another orchestrator of the user leads the pull request than the one that asked, as `gate.check` judges
    the request; a request of no orchestrator is held by nobody, and neither is one of an agent that has full access
    by now (ADR-4749 D13, ADR-5431; the person was told when it asked)."""
    if row[22] is None or number is None:
        return False
    lead = gate.lead_of_pull(connection, row[12], Led.pull(row[2], number), now)
    if lead is None or lead.holder == Holder(row[21], row[22]):
        return False
    return row[13] is None or not has_full(connection, row[13], row[12])


def _changed(connection: Any, row: Any, aim: target.Target, run: store.Run | None, now: datetime) -> str | None:
    """Why a target that is still permitted is not the one the request was made for, None when it is."""
    if run is not None and run.attempt != row[10]:
        return "run_changed"
    if aim.number != row[6]:
        return "no_open_pull"
    return "led_by_other" if _led(connection, row, aim.number, now) else None


def _judged(connection: Any, row: Any, now: datetime, switches: store.Switches) -> Order | outside.Rerun | str:
    """The order of a held request that still applies, else the reason it does not (step 2)."""
    if row[17] <= now - store.OPEN_FOR:
        return "expired"
    if row[23]:
        return outside.judged(connection, row, attempt=row[10])
    rerun = row[3] == catalog.RERUN
    try:
        entry, aim, run = store.judge(
            connection,
            row[12],
            row[1],
            target.repository(connection, row[1], row[2]),
            action=row[3],
            workflow=None if rerun else row[4],
            branch=None if rerun else row[5],
            run_id=row[9],
            failed_only=bool(row[11]),
            switches=switches,
            now=now,
            without=row[0],
        )
    except target.Refused as refusal:
        return refusal.reason
    except HubError:  # the right or the repository is gone since the request
        return "rights_lost"
    changed = _changed(connection, row, aim, run, now)
    return Order(row[1], entry, aim, row[9], bool(row[11])) if changed is None else changed


def _gone(
    connection: Any, row: Any, order: Order | outside.Rerun, now: datetime, switches: store.Switches
) -> str | None:
    """Why the claimed `order` no longer applies, None while it does: step 2 once more, and the same repository at
    GitHub (its ID) and the same base and head of the pull request as claimed: the inputs of the write name both.
    develop, staging and main have no base and carry no review of a head, and a re-run outside the list names nothing
    but its run."""
    again = _judged(connection, row, now, switches)
    if isinstance(again, str):
        return again
    if isinstance(again, outside.Rerun) or isinstance(order, outside.Rerun):
        return None
    if again.target.repository != order.target.repository:
        return "rights_lost"
    if again.target.base != order.target.base:
        return "base_mismatch"
    moved = again.target.number is not None and again.target.head_sha != order.target.head_sha
    return "not_the_head" if moved else None


def _claim(
    connection: Any, ident: UUID, now: datetime, switches: store.Switches, sender: Any, *, beyond: bool
) -> tuple[str, Any, Any]:
    """Step 2 for one request: the name it is counted by, the held row when it was claimed or ended, and its order when
    it was claimed; `beyond`: it is one outside the list."""
    row = connection.execute(HELD[beyond], (ident,)).fetchone()
    if row is None:
        return "locked", None, None
    if sender.held(row[1], row[2]) is not None and row[17] > now - store.OPEN_FOR:
        return WAITING, None, None
    order = _judged(connection, row, now, switches)
    if isinstance(order, str):
        return _end(connection, row, Outcome(REFUSED, order), now, before="queued"), row, None
    if isinstance(order, outside.Rerun):
        connection.execute(CLAIM_OUTSIDE, (now, order.attempt, ident))
        return "claimed", (*row[:10], order.attempt, *row[11:]), order
    connection.execute(CLAIM, (now, order.target.head_sha, ident))
    return "claimed", row, order


def _one(
    pool: Any, ident: UUID, clock: Callable[[], datetime], switches: store.Switches, sender: Any, *, beyond: bool
) -> str:
    """Steps 2 and 3 for one request; the name it is counted by."""
    now = clock()

    def still() -> str | None:
        with transaction(pool) as connection:
            return _gone(connection, row, order, clock(), switches)

    try:
        with transaction(pool) as connection:
            name, row, order = _claim(connection, ident, now, switches, sender, beyond=beyond)
        if order is None:
            if row is not None:
                _followed(row[12], name)
            return name
        try:
            outcome = sender.send(order, still)
        except Exception:  # an error the writer did not name may have come after the call: never sent again
            LOG.exception("workflowruns.send request=%s: the write failed", ident)
            outcome = Outcome(UNSETTLED, "failed")
        with transaction(pool) as connection:
            if outcome.state == WAITING:
                connection.execute(RELEASE[beyond], (ident,))
                return WAITING
            ended = _end(connection, row, outcome, clock(), before="claimed")
        _followed(row[12], ended)
        return ended
    except Exception:  # one request's failure never stops the others; a claim is never sent again
        LOG.exception("workflowruns.send request=%s failed", ident)
        return "error"


def _settle(pool: Any, now: datetime) -> int:
    """Step 1: the claims without an outcome; their count."""
    values = {"now": now, "before": now - STUCK, "limit": LIMIT, "rerun": catalog.RERUN}
    with transaction(pool) as connection:
        rows = [row for settle in SETTLE.values() for row in connection.execute(settle, values).fetchall()]
        for ident, org, action, user, agent in rows:
            store.audit(
                connection,
                org=org,
                user=user,
                agent=agent,
                event=UNSETTLED,
                action=action,
                reason="no_outcome",
                request=ident,
                now=now,
            )
    for _ident, _org, _action, user, _agent in rows:
        _followed(user, UNSETTLED)
    return len(rows)


def _page(pool: Any, after: tuple[datetime, UUID], waiting: set[tuple[UUID, str]], now: datetime) -> list[Any]:
    """The next page of queued requests of a pass (`QUEUED`)."""
    pairs = sorted(waiting)
    values = {"after": after[0], "last": after[1], "open": now - store.OPEN_FOR, "limit": LIMIT}
    with transaction(pool) as connection:
        found: list[Any] = connection.execute(
            QUEUED, {**values, "orgs": [org for org, _ in pairs], "repos": [repo for _, repo in pairs]}
        ).fetchall()
    return found


def run_pass(pool: Any, now: datetime, switches: store.Switches, sender: Any) -> dict[str, int]:
    """One pass (module docstring) begun at `now`; the count of each outcome. The calls of a pass take time, so each
    request is judged at the time it is taken."""
    begun = time.monotonic()

    def clock() -> datetime:
        return now + timedelta(seconds=time.monotonic() - begun)

    settled = _settle(pool, now)
    counted = {UNSETTLED: settled} if settled else {}
    after, handled, waiting = FIRST, 0, set[tuple[UUID, str]]()
    while handled < LIMIT:
        rows = _page(pool, after, waiting, clock())
        for ident, org, repo, created, beyond in rows:
            name = _one(pool, ident, clock, switches, sender, beyond=beyond)
            counted[name] = counted.get(name, 0) + 1
            after = (created, ident)
            if name == WAITING:
                waiting.add((org, repo))
                continue
            handled += 1
            if handled >= LIMIT:
                break
        if len(rows) < LIMIT:
            break
    if counted:
        LOG.info("workflowruns.send %s", " ".join(f"{name}={count}" for name, count in sorted(counted.items())))
    return counted


def sweep(context: Any) -> dict[str, int]:
    """The job: one pass."""
    return run_pass(context.pool, context.clock(), routes.switches(context.config.features), SENDER[0])


JOBS = (Job("workflowruns.send", INTERVAL_SECONDS, sweep, initial_delay_seconds=INTERVAL_SECONDS),)
