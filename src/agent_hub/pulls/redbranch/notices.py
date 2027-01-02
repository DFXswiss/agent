"""The two notices of a red phase (ADR-4979): `branch.red` when a listed branch turns red, `branch.green` when it is
green again, each once per phase.

- **Once**: `store` calls `opened`, `changed` and `closed` in the transaction that opens, changes or ends the phase. A
  notice is one row of `hub.core_branch_notice` with the key (phase, side), written there together with the rows of its
  people in `hub.notification` and its audit row `branch.notice`. So no restart and no second job tells it again, and a
  phase that is over before its first notice was sent sends both, in their order.
- **Nothing** goes out for a new commit or another cause of an open phase; the page shows these. A phase with no cause
  but a cancelled run is `held`: it is told when another cause joins, and its end is told to nobody if it never was. A
  branch the hub no longer follows is not green, so that end is told to nobody either, and neither is the end of a phase
  that was red before the notices came (it has no row).
- **Who**: every admin of the organization, and the responsible person of each pull request the causes name
  (`hub.core_pull.responsible_task`, `agent_hub.tasks.people.PERSON_SQL`). Only active members, who alone may open the
  page of the branches, and nobody who switched the preference `branches` off. The green again goes to those the red was
  told to, by the same two rules at that moment.
- **Sent**: once the rows are committed the job calls `deliver`, which gives them to the browsers in a transaction of
  its own for each notice, and every sweep calls it for what is left. The frames go out with the commit that writes the
  notice as `sent` (`agent_hub.notifications.rules.tell_rows`), so a process that stops has done both or neither. After
  `ATTEMPTS` tries a notice ends as `failed` with a second audit row; its rows stay in the list of each person. The
  notices of one branch go out in the order they were written (`place`), each once the one before it is sent or has
  failed.
- **By one hub at a time**: a try is counted and committed first (`_CLAIM`), so one whose process ends counts as well.
  Then the row stays locked from the look whether the try is still this one (`_MINE`) until its end is written. A hub
  that was held up in between finds its try taken over and neither sends nor writes anything. One round tries each
  notice once: one that failed waits for a later round, however long the try took.
- **Left behind**: a pass knows the notices it wrote itself (`collecting`) and sends them at once. Any other one that
  nobody tried it leaves for `OWN`, because its writer does the same. One that is there longer is a defect of that way
  and is logged. One that waited for an earlier notice of its branch is sent in the round that ended the earlier one, so
  its time counts from then (`free_at`), whichever hub that was.
- **No notice falls between two hubs**: who sends a notice has the turn of its branch (`_ORDER`) until its end is
  committed. Who writes one needs no turn, so nothing holds back the phase it comes with. An end that began before the
  writer's commit may not see the new notice. So the writer's round first asks whether the turn is free (`_TURNS`). If
  it is, every such end is committed and the round finds the earlier notice ended, and every later end finds the new
  one. If it is not, the job asks again soon.
- **Nobody waits for that turn**: another hub may hold it for as long as it waits for the lock of the audit chain. A
  sender that does not get it gives its try back (`_BACK`) before it sent anything, so it uses up none, and the job does
  it again soon. The notice stays the first of its branch, and a later one still waits for it.

`store` calls the three before it writes its own audit row: the first audit row of a transaction takes the lock of the
whole chain, and no read for a notice runs while it is held.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta
from typing import Any, NamedTuple
from uuid import UUID

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.db.pool import transaction
from agent_hub.notifications import preferences, rules
from agent_hub.pulls.notification_kinds import BRANCH_GREEN, BRANCH_RED, PREFERENCE
from agent_hub.tasks.people import PERSON_SQL

LOG = logging.getLogger("agent_hub.pulls")
AUDIT_ACTION = "branch.notice"
RED, GREEN = "red", "green"
KIND = {RED: BRANCH_RED, GREEN: BRANCH_GREEN}
ATTEMPTS = 5
AGAIN = timedelta(seconds=30)
"""How long a try to send a notice is left alone before another one."""
OWN = timedelta(seconds=10)
"""How long a notice nobody tried is left to the pass that wrote it, or that ended the one before it."""
Key = tuple[UUID, str]
"""A notice: its phase and its side."""
_WRITTEN: ContextVar[set[Key] | None] = ContextVar("red_branch_notices_written", default=None)

_ABOUT = (
    "SELECT e.id, e.org_id, r.id, b.id, coalesce(r.full_name, ''), b.name, array_agg(DISTINCT c.kind),"
    " bool_and(c.reason = 'cancelled') FROM hub.core_branch_red e JOIN hub.core_branch b ON b.id = e.branch_id"
    " JOIN hub.core_repo r ON r.id = b.repo_id JOIN hub.core_branch_red_cause c ON c.red_id = e.id"
    " WHERE e.id = %(red)s AND (%(every)s OR c.ended_at IS NULL) GROUP BY e.id, r.id, b.id"
)
"""A red phase with the kinds of its open causes, or with `every` of all it had."""
_MEMBERS = (
    "SELECT m.principal_id FROM hub.org_member m WHERE m.org_id = %(org)s AND m.kind = 'user' AND m.removed_seq IS NULL"
)
_RESPONSIBLE = (
    _MEMBERS + " AND (m.role = 'admin' OR m.principal_id IN (SELECT " + PERSON_SQL + " FROM hub.core_branch_red_cause c"
    " JOIN hub.core_pull p ON p.repo_id = %(repo)s AND p.number = ANY(c.pulls)"
    " JOIN hub.task t ON t.id = p.responsible_task WHERE c.red_id = %(red)s AND c.ended_at IS NULL))"
)
_STILL = _MEMBERS + " AND m.principal_id = ANY(%(told)s::uuid[])"
_HOLD = (
    "INSERT INTO hub.core_branch_notice (red_id, side, org_id, at, state) VALUES (%s, 'red', %s, %s, 'held')"
    " ON CONFLICT DO NOTHING"
)
_LOCK = "pg_catalog.pg_try_advisory_xact_lock(pg_catalog.hashtextextended('core_branch_notice:' || {}, 0))"
"""The turn of a branch, for the transaction. It answers at once whether the transaction has it."""
_ORDER = "SELECT " + _LOCK.format("%s::uuid")
"""One transaction at a time sends a notice of a branch and writes its end (`_turn`). It comes after the row of the
notice and before the lock of the audit chain."""
_TURNS = (
    "WITH k AS MATERIALIZED (SELECT o.red_id, o.side, e.branch_id FROM hub.core_branch_notice o"
    " JOIN hub.core_branch_red e ON e.id = o.red_id WHERE o.state = 'open'"
    " AND (o.red_id, o.side) IN (SELECT * FROM unnest(%(reds)s::uuid[], %(sides)s::text[]))),"
    " b AS MATERIALIZED (SELECT DISTINCT branch_id FROM k),"
    " t AS MATERIALIZED (SELECT branch_id, " + _LOCK.format("branch_id") + " AS free FROM b)"
    " SELECT k.red_id, k.side FROM k JOIN t ON t.branch_id = k.branch_id WHERE NOT t.free"
)
"""Those of the open notices `reds`, `sides` whose branch another transaction has the turn of. `MATERIALIZED` has each
branch asked once, whatever the plan. The turns that were free end with this transaction."""
_TAKE = (
    "INSERT INTO hub.core_branch_notice AS n (red_id, side, org_id, at, ref, told, state)"
    " VALUES (%(red)s, %(side)s, %(org)s, %(at)s, %(ref)s, %(told)s::uuid[], %(state)s)"
    " ON CONFLICT (red_id, side) DO UPDATE SET at = EXCLUDED.at, ref = EXCLUDED.ref, told = EXCLUDED.told,"
    " state = EXCLUDED.state WHERE n.state = 'held' RETURNING n.red_id"
)
"""The one right to tell a side of a phase: no row comes back where it was told before."""
_CLAIM = (
    "WITH d AS MATERIALIZED (SELECT o.red_id, o.side, e.branch_id FROM hub.core_branch_notice o"
    " JOIN hub.core_branch_red e ON e.id = o.red_id WHERE o.state = 'open'"
    " AND (o.tried_at <= %(before)s OR o.tried_at IS NULL"
    " AND (coalesce(o.free_at, o.at) <= %(left)s"
    " OR (o.red_id, o.side) IN (SELECT * FROM unnest(%(reds)s::uuid[], %(sides)s::text[]))))"
    " AND (o.red_id, o.side) NOT IN (SELECT * FROM unnest(%(tried_reds)s::uuid[], %(tried_sides)s::text[]))"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_branch_notice p"
    " JOIN hub.core_branch_red q ON q.id = p.red_id WHERE p.state = 'open' AND q.branch_id = e.branch_id"
    " AND p.place < o.place) ORDER BY o.place LIMIT 1 FOR UPDATE OF o SKIP LOCKED)"
    " UPDATE hub.core_branch_notice n SET attempts = least(n.attempts + 1, %(last)s), tried_at = %(now)s FROM d"
    " WHERE n.red_id = d.red_id AND n.side = d.side"
    " RETURNING n.red_id, n.org_id, d.branch_id, n.side, n.ref, cardinality(n.told), n.attempts, n.tried_at"
)
"""Take the oldest open notice that is the first of its branch. A later one of the branch waits until it is sent or
given up, so the last a person hears of a branch is how it stands. One nobody tried is taken when the pass wrote it
itself or this round ended the one before it (`reds`, `sides`), or when it could go longer than `OWN`. One this round
tried already (`tried_reds`, `tried_sides`) is not taken again.
`MATERIALIZED` has the one notice chosen once: a plan may run a plain subquery anew for each row it joins, and each run
then takes the next notice."""
_MINE = (
    "SELECT 1 FROM hub.core_branch_notice WHERE red_id = %s AND side = %s AND state = 'open' AND attempts = %s"
    " AND tried_at = %s FOR UPDATE SKIP LOCKED"
)
"""Lock the notice while the try is still the one taken; no row once another hub took it over."""
_BACK = (
    "UPDATE hub.core_branch_notice SET attempts = attempts - 1, tried_at = NULL, free_at = %s"
    " WHERE red_id = %s AND side = %s"
)
"""Give a try back that sent nothing because another transaction had the turn of the branch. It reads as one nobody
tried, whose time counts from now: another hub leaves it to this one for `OWN`."""
_FREE = (
    "UPDATE hub.core_branch_notice n SET free_at = %s FROM (SELECT o.red_id, o.side FROM hub.core_branch_notice o"
    " JOIN hub.core_branch_red e ON e.id = o.red_id WHERE o.state = 'open' AND e.branch_id = %s"
    " ORDER BY o.place LIMIT 1) f WHERE n.red_id = f.red_id AND n.side = f.side AND n.tried_at IS NULL"
    " RETURNING n.red_id, n.side"
)
"""The next notice of a branch waits no more, once the one before it is no longer open; which one that is."""


class TurnTaken(Exception):
    """Another transaction has the turn of the branch at this moment: nothing was sent, and the caller does it again
    soon (`agent_hub.pulls.redbranch.jobs`)."""


class About(NamedTuple):
    """What a notice says: its phase, organization, repository and branch, and the kinds of cause."""

    red: UUID
    org: UUID
    repo: UUID
    branch: UUID
    full_name: str
    name: str
    causes: list[str]
    cancelled: bool

    @property
    def ref(self) -> str:
        """The reference of its rows (`agent_hub.pulls.notification_kinds`)."""
        return f"{self.red}:{','.join(self.causes)}:{self.full_name}:{self.name[:255]}"


class Open(NamedTuple):
    """A notice taken to be sent, with the number and the time of this try."""

    red: UUID
    org: UUID
    branch: UUID
    side: str
    ref: str
    told: int
    attempts: int
    tried_at: datetime


# --- in the transaction of the phase ---


@contextmanager
def collecting() -> Iterator[set[Key]]:
    """The notices written in the block, for the pass to send them as its own (`deliver`) once they are committed. Put
    it around the transaction: what an error rolls back leaves the block with that error."""
    written: set[Key] = set()
    token = _WRITTEN.set(written)
    try:
        yield written
    finally:
        _WRITTEN.reset(token)


def _about(connection: Any, red: UUID, *, every: bool = False) -> About:
    return About(*connection.execute(_ABOUT, {"red": red, "every": every}).fetchone())


def _audit(
    connection: Any, about: tuple[UUID, UUID, UUID], side: str, reason: str, *, causes: str, told: int, now: datetime
) -> None:
    """One audit row of a notice; `about` is its phase, organization and branch."""
    red, org, branch = about
    detail: dict[str, str | int | bool | None] = {
        "side": side,
        "reason": reason,
        "red_id": str(red),
        "causes": causes,
        "recipients": told,
    }
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="hub",
            action=AUDIT_ACTION,
            result="failed" if reason == "undelivered" else "ok",
            org_id=org,
            target_kind="core_branch",
            target_id=str(branch),
            detail=detail,
        ),
    )


def _tell(connection: Any, side: str, about: About, people: Collection[UUID], reason: str, *, now: datetime) -> None:
    """Write the notice for those of `people` who did not switch it off, unless this side was told before. It asks for
    no turn: the lock `store.step` has on the branch keeps a second writer out, and `deliver` sees to an end that may
    have missed the notice."""
    told = sorted(set(people) - preferences.switched_off(connection, people, PREFERENCE))
    row = {"red": about.red, "side": side, "org": about.org, "at": now, "ref": about.ref, "told": told}
    if connection.execute(_TAKE, row | {"state": "open" if told else "none"}).fetchone() is None:
        return
    written = _WRITTEN.get()
    if written is not None:
        written.add((about.red, side))
    rules.branch_rule(connection, KIND[side], told, now, org_id=about.org, ref=about.ref)
    phase = (about.red, about.org, about.branch)
    _audit(connection, phase, side, reason, causes=",".join(about.causes), told=len(told), now=now)


def _red(connection: Any, about: About, reason: str, now: datetime) -> None:
    asked = {"org": about.org, "repo": about.repo, "red": about.red}
    people = [row[0] for row in connection.execute(_RESPONSIBLE, asked).fetchall()]
    _tell(connection, RED, about, people, reason, now=now)


def opened(connection: Any, red: UUID, now: datetime) -> None:
    """A red phase opened with its causes."""
    about = _about(connection, red)
    if about.cancelled:
        connection.execute(_HOLD, (red, about.org, now))
    else:
        _red(connection, about, "turned_red", now)


def changed(connection: Any, red: UUID, now: datetime) -> None:
    """The causes of an open phase changed: only one that was held may be told now."""
    held = "SELECT 1 FROM hub.core_branch_notice WHERE red_id = %s AND side = 'red' AND state = 'held'"
    if connection.execute(held, (red,)).fetchone() is None:
        return
    about = _about(connection, red)
    if not about.cancelled:
        _red(connection, about, "cause_joined", now)


def closed(connection: Any, red: UUID, now: datetime) -> None:
    """The branch is green again: told to those the red was told to."""
    asked = "SELECT told FROM hub.core_branch_notice WHERE red_id = %s AND side = 'red'"
    found = connection.execute(asked, (red,)).fetchone()
    if found is None or not found[0]:
        return
    about = _about(connection, red, every=True)
    people = [row[0] for row in connection.execute(_STILL, {"org": about.org, "told": found[0]}).fetchall()]
    _tell(connection, GREEN, about, people, "checks_green", now=now)


# --- after its commit ---


def _turn(connection: Any, branch: UUID) -> bool:
    """Take the turn of the branch for the transaction (`_ORDER`); False, at once, while another one has it."""
    return bool(connection.execute(_ORDER, (branch,)).fetchone()[0])


def _unsure(pool: Any, own: Collection[Key]) -> set[Key]:
    """Those of the notices `own` that an end may not have seen which is not committed yet (`_TURNS`). Its transaction
    is over before the first claim, which so reads what every other end wrote. Without `own` it asks nothing."""
    if not own:
        return set()
    asked = {"reds": [red for red, _side in own], "sides": [side for _red, side in own]}
    with transaction(pool) as connection:
        return {(red, side) for red, side in connection.execute(_TURNS, asked).fetchall()}


def _sent(connection: Any, notice: Open) -> bool:
    """Hand the frames of a notice to the transaction that holds its lock, whose commit sends them: to the browsers at
    every hub process, and never without the notice being `sent`. The rows were committed before this transaction began,
    so it counts what is unread itself (`rules.with_counts`), and no hub that delivers a frame waits for a connection
    to count. In a savepoint, so what fails here sends nothing and leaves the transaction whole."""
    try:
        with connection.transaction():
            rows = rules.branch_rows(connection, KIND[notice.side], notice.ref)
            rules.tell_rows(connection, rules.with_counts(connection, rows))
    except Exception:
        LOG.exception("pulls.red_branches red=%s side=%s notice not sent", notice.red, notice.side)
        return False
    return True


def _taken(pool: Any, clock: Callable[[], datetime], own: Collection[Key], tried: Collection[Key]) -> Open | None:
    """The next notice to try, its try counted and committed (`_CLAIM`). The try begins once the pool gave a
    connection: the wait for one is no part of the time another hub leaves it alone."""
    asked: dict[str, Any] = {"last": ATTEMPTS + 1}
    asked |= {"reds": [red for red, _side in own], "sides": [side for _red, side in own]}
    asked |= {"tried_reds": [red for red, _side in tried], "tried_sides": [side for _red, side in tried]}
    with transaction(pool) as connection:
        now = clock()
        asked |= {"now": now, "before": now - AGAIN, "left": now - OWN}
        found = connection.execute(_CLAIM, asked).fetchone()
    return None if found is None else Open(*found)


def _try(pool: Any, notice: Open, clock: Callable[[], datetime]) -> Key | None:
    """Send a notice and write how that ended, under one lock of its row; the notice of the branch that waited for it
    and may go now. Before the last try one that failed stays open. `TurnTaken`, with the try given back, while another
    transaction has the turn of the branch: that is asked before anything is sent."""
    with transaction(pool) as connection:
        mine = (notice.red, notice.side, notice.attempts, notice.tried_at)
        if connection.execute(_MINE, mine).fetchone() is None:
            LOG.warning("pulls.red_branches red=%s side=%s try taken over", notice.red, notice.side)
            return None
        turn = _turn(connection, notice.branch)
        if turn:
            sent = notice.attempts <= ATTEMPTS and _sent(connection, notice)
            if not sent and notice.attempts < ATTEMPTS:
                return None
            freed = _end(connection, notice, sent=sent, now=clock())
        else:
            connection.execute(_BACK, (clock(), notice.red, notice.side))
    if not turn:  # behind the commit that gave the try back
        raise TurnTaken
    if not sent:
        LOG.error("pulls.red_branches red=%s side=%s notice given up", notice.red, notice.side)
    return freed


def _end(connection: Any, notice: Open, *, sent: bool, now: datetime) -> Key | None:
    """Write how the last try of a notice ended, under the turn of its branch; the notice that waited for it."""
    connection.execute(
        "UPDATE hub.core_branch_notice SET state = %s WHERE red_id = %s AND side = %s",
        ("sent" if sent else "failed", notice.red, notice.side),
    )
    freed = connection.execute(_FREE, (now, notice.branch)).fetchone()
    if not sent:
        phase = (notice.red, notice.org, notice.branch)
        causes = notice.ref.split(":")[1]
        _audit(connection, phase, notice.side, "undelivered", causes=causes, told=notice.told, now=now)
    return None if freed is None else (freed[0], freed[1])


def deliver(pool: Any, clock: Callable[[], datetime], own: Collection[Key] = ()) -> set[Key]:
    """Send the open notices one by one (`_CLAIM`): those the pass wrote itself (`own`), those whose last try is over,
    and those left behind, and behind each the one that waited for it (`_try`). Each is tried once, in a time of its
    own, however long the ones before it took. One whose end cannot be written is logged and holds up its own branch
    alone.

    The notices it stepped back from (`TurnTaken`), and those of `own` it did not try while another transaction had the
    turn of their branch (`_unsure`): the caller asks again soon, with them among its `own`."""
    mine, tried, held = set(own), set[Key](), set[Key]()
    unsure = _unsure(pool, mine)
    while (notice := _taken(pool, clock, mine, tried)) is not None:
        key = (notice.red, notice.side)
        tried.add(key)
        if notice.attempts == 1 and key not in mine:
            LOG.warning("pulls.red_branches red=%s side=%s notice found by the sweep", *key)
        try:
            freed = _try(pool, notice, clock)
        except TurnTaken:
            held.add(key)
            continue
        except Exception:
            LOG.exception("pulls.red_branches red=%s side=%s end of a try not written", *key)
            continue
        if freed is not None:
            mine.add(freed)
    return held | (unsure - tried)
