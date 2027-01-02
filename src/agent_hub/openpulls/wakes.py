"""Whether a wake of the guard helps, what it names, and how often it is given (ADR-1517 section 10).

**The next step** (`known`). The hub already works out who acts next on every open pull request and stores it every few
seconds (`hub.core_pull_shown`, `agent_hub.coordinator.nextstore`). The guard reads that row by its key instead of
deciding again, and only where it still describes the pull request: the time of the newest change it was worked out from
is the one the pull request has now. While the row is outdated the guard orders nothing (`Known.outdated`), for at most
`store.GUARD_AFTER` since its passes see no present row: then, and without any row, nothing is known, and the guard
orders as it did before, with the general text. Beside it the guard reads two facts of exactly the head that the row
does not name: the state of the rows of its heavy runs (`agent_hub.automerge.rules.checks.ROWS`) and when its oldest
unfinished check run began.

**Its name** (`step`): one word of `STEPS`, the first open fact in the order the work has. What needs a new head comes
first, since that head needs everything after it again; then Review 1, the light checks, the heavy runs, their rows and
Review 2, as the repository's rules order them. The order keeps the word (`hub.core_pull_order.next_step`), the notice
says it in words (`agent_hub.notices.pull.NEXT`).

**Who has it** (`holder`): `PERSON` when only a person can take it - the merge of a release into `main`, the merge of a
head no rule lets the hub merge - and `RUNS` while something runs for the pull request or the hub leads it: an
operation, a review, a merge in the queue, or a result the next step itself waits for (`_AWAITED`): the start of the
light checks, their results, the hub's judgement of its rows, GitHub's merge state. A session can do nothing about the
first, and is not disturbed for the second (KONZEPT E-106: a wait is no work). What runs longer than
`store.REPEAT_AFTER` counts as lost (`began`). The merge of a finished head may be held by a condition the row names
(`hub.core_pull_shown.merge_hold`): one the hub meets by itself (`HUB_HOLDS`) runs as well, one only a person ends
(`PERSON_HOLDS`) is the person's, and every other one is the session's, whose notice names it
(`agent_hub.notices.pull`).

**Before it is handed** (`offer`). A device may take a notice long after it was ordered. So the same judgement is asked
again when the notice is listed (`agent_hub.notices.pull.listed`, which writes nothing: `look`) and by every pass of the
guard (`store`, "Retired"). The order no longer holds (`OBSOLETE`) once another step is open than the one it names, a
person has the next step, or something runs for it. It is only kept back for the moment (`WITHHELD`) while the stored
step is outdated (`unread`), and while the end of the work waits again for an order of that end (`_END`): every push to
the base brings that wait, and the same step follows it. Where the hub knows no present step, the order stands.

**Since when it runs** (`seen`). A check run says when it began. Every other wait is dated by the guard itself: the row
`hub.core_pull_wait` of the pull request keeps the head, what is awaited there (`awaited`) and when a pass first saw
exactly that. Only another head or another awaited thing moves that time, and a wait that ended and comes back starts
anew. The row then says since when nothing is awaited any more (`FREE`), which the silence of a device asks for. It also
keeps how long that held before the last wait or outdated moment (`offered_seconds`), so short waits add up instead of
starting the time on offer anew: for the newest notice alone (`ordered`) and up to `GUARD_AFTER`, which is all anyone
asks for. A first wait has no row before it, so the time on offer before that one is not counted.
No pass looks at a closed pull request, so one that was opened again since starts anew as well. Every pass asks
for it, also while the task works or its turn just ended. No other time of the hub serves: a push to the base moves
the newest change of the pull request (`hub.core_pull.changed_at`) and the times of the field `work` that come from it,
and the task's last turn says nothing of a step that began just now. Since every push to the base
also sends a finished head back to GitHub's merge state, the end of the work - that state, Ready and the merge by the
hub - is one wait (`_END`).

**Review 2 of another model** (`Known.again`; `store.review2_due`). Such a head has a Review 2 the merge refuses for its
model, so its missing step is `review2_missing`. What comes before Review 2 (`BEFORE_REVIEW2`) is still named first.

**Whose** (`store.Pull.own`). All of this holds only for pull requests the platform's App opened, or the confirmed own
GitHub account of a merge owner of the organization (`agent_hub.automerge.owners.AUTHOR`, the audited setting
`hub.org_merge_owner`). One of any other author keeps the rules it had: a notice or start every `store.REPEAT_AFTER`,
with the general text and no limit.

**How often** (`given`). A state is the open step of a pull request since the task last got somewhere: since the newest
input of a person to the task, or since the task last pushed work of its own (`_progress`), whichever is later. A head
somebody else moved, a rebase, and a push that brings nothing but a merge of the base start no new state: they change
nothing of the open step. A rebase moves the branch itself, so a push after it is work, and so is a push after a merge
of the base once the task made more than the one commit of that merge since its head before. The guard gives `MAX_WAKES`
wakes per state, and `MAX_TOTAL` over all steps since that time, so steps that take turns do not wake the task for ever.
A notice counts once a session got it; one no device took woke nobody. Only an order that keeps a step counts, `UNKNOWN`
where the hub knew none: one without was given before this rule, or for a pull request that was not an own one then, and
its hourly repeats must not use up the wakes of this rule. Then the guard records the order `limit` once,
with the step nobody took. While that is the newest order of the pull request, the attention record of the idle task is
`blocked/pulls_unfinished` (`limited`, `agent_hub.attention.store`), so a person sees it. The reminders of a conflict
outside the core repositories, which the conflict watch gives, end at the same numbers and are shown the same way
(`used_up`, `reminded_out`).

**A silent device** (`silent`). A notice the device of the session did not take says nothing about the agent, so it is
no `limit`: the guard records the order `unheard` once per silence, with the time the silence began (`silent_since`),
and the attention record is `blocked/pulls_unheard` since that time: whether the agent still works is unknown. The
silence begins with the latest of the first notice it did not take since it last took one (`untaken_since`, over every
head: a head somebody else moves does not make the device less silent), the end of the session's own wait, the end of
its last turn (`turn_ended`) and the last time the pull request was opened again (`reopened`): while it is closed, its
notice is not on offer; and never before the hub stopped leading the pull request (`store._lead_ended`). It is
recorded only once the notice of the present head was on offer for `store.GUARD_AFTER`, so a device that is back takes
that one first; where waits kept the notice back (`offer`), the times between them count together (`Known.free`). It
ends once the session works again or the notice was handed; a device that is silent again after such a turn is recorded
again. The record shows only an order of the present head.

This module imports nothing of the guard, since the attention record reads `limited` and `silent`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.automerge.rules import checks
from agent_hub.dfx_app import display
from agent_hub.pulls.unchanged import unchanged

Connection = psycopg.Connection[Any]
GUARD_AFTER = timedelta(minutes=10)
"""How long a main session's turn or the session itself may have ended before the hub acts (`store`, rule 4), and how
long an outdated next step holds an order back (`unread`)."""
REPEAT_AFTER = timedelta(hours=1)
"""How long after the newest notice or start of a head the guard orders the next one (`store`, "Again"), and how long
something may run before it counts as lost (`runs`)."""
MAX_WAKES = 2
"""The wakes of one state (module docstring), as many as the supervision's (`agent_hub.supervision.rules.MAX_WAKES`)."""
MAX_TOTAL = 6
"""The wakes of a task for one pull request over all of its steps until it gets somewhere (module docstring)."""
LIMIT, UNHEARD = "limit", "unheard"
"""The kinds of the orders that record that the wakes of a state are used up, and that no device took a notice."""
WORK = ("created", "pushed")
"""The roles of a task's link that bring work of its own to the pull request."""
MERGED = "resolved_conflicts"
BASE_TAKEN = (MERGED, "rebased")
"""The roles that only take the base in: `github.merge_base`, whose merge a push publishes, and `github.rebase`, which
moves the branch itself."""
PERSON, RUNS = "person", "runs"
NO_CHANGE, MERGE = "no_change", "merge"
HEAVY_RUNS, HEAVY_ROWS = "heavy_runs", "heavy_rows"
"""The steps `agent_hub.pulls.shown.BLOCKERS` has no word for: a due heavy run has no row yet, and the rows of the heavy
runs do not pass."""
_CHECKS_RED, _CHECKS_NONE, _CHECKS_RUNNING = "checks_red", "checks_none", "checks_running"
_MERGE_STATE = "merge_state"
_REVIEW2, _REVIEW2_DEFECTS = "review2_missing", "review2_defects"
CONFLICT = "conflict"
"""The step of a pull request in conflict with its base, which has a prompt of its own (`store`, "A conflict that was
told")."""
_ORDER = (
    "superseded",
    CONFLICT,
    "review1_defects",
    _REVIEW2_DEFECTS,
    _CHECKS_RED,
    "review1_missing",
    _CHECKS_NONE,
    _CHECKS_RUNNING,
    HEAVY_RUNS,
    HEAVY_ROWS,
    _REVIEW2,
    _MERGE_STATE,
    "draft",
    "release",
)
"""The open facts in the order in which they are worked on (module docstring)."""
STEPS = (NO_CHANGE, *_ORDER, MERGE)
"""Every word of `hub.core_pull_order.next_step`: a head without a change, the first open fact, or the merge itself."""
UNKNOWN = "unknown"
"""The word an order of an own pull request keeps instead while the hub knows no next step: it names none, and marks an
order of this rule (module docstring, "How often")."""
HUB_HOLDS = ("same_commit", "fresh_facts", "assessor", "same_policy", "base_idle")
"""The conditions of the merge the hub meets by itself (the entries of `agent_hub.mergepolicy.tree.PLACES`): it has yet
to judge the head, to read or assess it again, or carries out another merge into the base."""
PERSON_HOLDS = ("no_freeze",)
"""The conditions of the merge only a person ends: the merge freeze of the base."""
BEFORE_REVIEW2 = frozenset(STEPS[: STEPS.index(_REVIEW2)])
"""The steps that come before Review 2, so a notice that asks for a new one names them first."""
_RUNNING = ("running", "ordered", "waiting")
"""The kinds of the field `work` behind which something runs (`agent_hub.coordinator.nextstep.KINDS`)."""
_AWAITED = (_CHECKS_NONE, _CHECKS_RUNNING, _MERGE_STATE)
"""The steps that are a wait for a result, whatever the field `work` says; the light checks start by themselves."""
HELD = ("release", MERGE)
"""The steps at which only the merge is open, so a condition may hold it (`Known.hold`)."""
_END = frozenset(STEPS[STEPS.index(_MERGE_STATE) :])
"""The steps after the last work on the head, whose waits are one (module docstring, "Since when it runs")."""
FREE = "free"
"""The word of `hub.core_pull_wait.awaited` after a wait ended: `since` is when a pass first saw nothing awaited."""


@dataclass(frozen=True)
class Known:
    """The stored next step of an open pull request (module docstring)."""

    actor: str
    """Who acts next (`agent_hub.pulls.shown.NEXT`)."""
    kind: str
    """The kind of its field `work`."""
    blockers: Sequence[str] = ()
    unchanged: bool = False
    """The head adds nothing to its base."""
    rows: str | None = None
    """The state of the rows of the heavy runs of exactly the head (`checks.rows_state`), None without kept facts."""
    light_red: bool = True
    """A check of the head beside the one of those rows failed (`checks.LIGHT_ALONE`); true where nobody says so."""
    running_since: datetime | None = None
    """When the oldest check run of the head that has not ended began, None without one that names its start."""
    by: str | None = None
    """The ID of the session or operation its field `work` names, None where the hub, GitHub or nobody has the step."""
    waited: datetime | None = None
    """When a pass of the guard first saw what the next step waits for now (`seen`), None while nothing is awaited."""
    free: datetime | None = None
    """When a pass of the guard first saw that what the next step waited for had ended (`FREE`), moved back by the time
    the newest notice was on offer before (`offered_seconds`); None while it waits and where no wait ended."""
    outdated: datetime | None = None
    """Since when the passes of the guard see no present row of it (`seen`), None while the row is present."""
    again: bool = False
    """The merge refuses the head's Review 2 for its model (`agent_hub.openpulls.store.review2_due`)."""
    hold: str | None = None
    """The condition that holds the merge of a finished head (`hub.core_pull_shown.merge_hold`), None without one."""

    @property
    def lacks(self) -> frozenset[str]:
        """The words of `_ORDER` that hold."""
        found = set(self.blockers)
        if self.again:  # it does not block the merge by its defects, and a new one is missing
            found = (found - {_REVIEW2_DEFECTS}) | {_REVIEW2}
        if self.rows == "failure" and not self.light_red:
            found.discard(_CHECKS_RED)  # the red check is the one of the rows
        if self.rows == checks.OPEN:
            found.add(HEAVY_RUNS)
        elif self.rows not in (None, "success"):
            found.add(HEAVY_ROWS)
        return frozenset(found)


_KNOWN = (
    "SELECT s.next, s.work ->> 'kind', s.blockers, "
    + unchanged("p")
    + f", k.facts -> '{checks.ROWS}', k.facts -> '{checks.LIGHT_ALONE}' -> 'red',"
    " (SELECT min(c.started_at) FROM hub.core_check c"
    " WHERE c.repo_id = p.repo_id AND c.head_sha = p.head_sha AND c.kind = 'check_run' AND c.status <> 'completed'"
    f" AND NOT (c.status = 'queued' AND starts_with(c.name, '{display.OWN_PREFIX}'))),"
    " s.work -> 'by' ->> 'id', s.changed_at = coalesce(p.changed_at, p.read_at), p.org_id, p.head_sha,"
    " w.head_sha, w.awaited, w.since, w.outdated_since, s.merge_hold ->> 'kind',"
    " EXISTS (SELECT 1 FROM hub.core_pull_change h WHERE h.repo_id = p.repo_id AND h.number = p.number"
    " AND h.kind = 'reopened' AND h.at > LEAST(w.since, w.outdated_since)), s.pull_id, w.offered_seconds"
    " FROM hub.core_pull_shown s JOIN hub.core_pull p ON p.id = s.pull_id"
    " LEFT JOIN hub.core_pull_facts k ON k.repo_id = p.repo_id AND k.number = p.number AND k.head_sha = p.head_sha"
    " LEFT JOIN hub.core_pull_wait w ON w.pull_id = p.id WHERE s.pull_id = ANY(%s)"
)
"""By the primary keys of the four rows, the unique key of `hub.core_check` for the check runs of the head
(`agent_hub.coordinator.store.CHECK_RUNS` says which of them run), and the index `core_pull_change_cycle` for whether
the pull request was opened again since the kept wait began."""
_KEEP = (
    "INSERT INTO hub.core_pull_wait (pull_id, org_id, head_sha, awaited, since, outdated_since, offered_seconds)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (pull_id) DO UPDATE SET head_sha = EXCLUDED.head_sha,"
    " awaited = EXCLUDED.awaited, since = EXCLUDED.since, outdated_since = EXCLUDED.outdated_since,"
    " offered_seconds = EXCLUDED.offered_seconds"
)
_ORDERED = (
    f"UPDATE hub.core_pull_wait SET since = CASE WHEN awaited = '{FREE}' THEN %s ELSE since END, offered_seconds = 0"
    f" WHERE pull_id = %s AND (awaited = '{FREE}' OR offered_seconds > 0)"
)
Kept = tuple[str, str | None, datetime | None, datetime | None, int]
"""The head, what is awaited there, since when, since when no present row was seen, and for how many seconds the newest
notice was on offer before (`hub.core_pull_wait`)."""


def _offered(before: Kept, now: datetime) -> int:
    """For how many seconds the newest notice was on offer once the state `before` ends at `now`, at most `GUARD_AFTER`:
    the kept ones and, when nothing was awaited, those since then, without the time the row was outdated."""
    _head, what, since, outdated, kept = before
    if what != FREE or since is None:
        return kept
    spent = max((outdated or now) - since, timedelta(0))
    return int(min(timedelta(seconds=kept) + spent, GUARD_AFTER).total_seconds())


def _dated(row: Sequence[Any], now: datetime) -> tuple[Known, Kept, Kept]:
    """What a row of `_KNOWN` says at `now`, the wait to keep of it, and the one that is stored. An outdated row says
    nothing of the wait, so the wait keeps its time. What was kept before the pull request was opened again counts no
    more."""
    # a head whose kept facts nobody judged by the present rule says nothing of its rows
    rows = None if row[4] is None else checks.rows_state({checks.ROWS: row[4]})
    found = Known(
        actor=str(row[0]),
        kind=str(row[1]),
        blockers=tuple(row[2]),
        unchanged=bool(row[3]),
        rows=rows,
        light_red=row[5] is not False,
        running_since=row[6],
        by=row[7],
        hold=row[15],
    )
    head = str(row[10])
    nothing: Kept = (head, None, None, None, 0)
    stored: Kept = nothing if row[11] is None else (row[11], row[12], row[13], row[14], row[18])
    before = nothing if row[16] is True else stored
    if row[8] is True:
        what = awaited(found)
        if what is None and before[1] is not None:  # whatever the head: another one is no new end of the wait
            what = FREE
        # an outdated moment keeps the notice back (`offer`), so the time on offer goes on after it
        same = before[3] is None if before[1] == what == FREE else before[:2] == (head, what)
        since = None if what is None else before[2] if same else now
        kept: Kept = (head, what, since, None, before[4] if same else _offered(before, now))
    else:
        kept = (*before[:3], before[3] or now, before[4])
    dated = kept[2] if kept[3] is None else None
    waited, free = dated, None
    if kept[1] == FREE:
        waited, free = None, None if dated is None else dated - timedelta(seconds=kept[4])
    return replace(found, waited=waited, free=free, outdated=kept[3]), kept, stored


def seen(connection: Connection, pull_id: UUID, now: datetime) -> Known | None:
    """The stored next step of the pull request with the facts beside it, None without one; and what it waits for, or
    that its row is outdated, dated by the first pass that saw it (module docstring, "Since when it runs"). Only a pass
    that sees something else than the one before writes. The caller holds the pull request's turn (`store.step`), so no
    older pass writes after a newer one."""
    row = connection.execute(_KNOWN, ([pull_id],)).fetchone()
    if row is None:
        return None
    found, kept, stored = _dated(row, now)
    if kept[1:] != stored[1:] or (kept[1] not in (None, FREE) and kept[0] != stored[0]):
        connection.execute(_KEEP, (pull_id, row[9], *kept))
    return found


def ordered(connection: Connection, pull_id: UUID, now: datetime) -> None:
    """A new notice of the pull request is on offer from `now` on: what an earlier one had of that time counts no more
    (module docstring, "Since when it runs"). By the primary key, once per order."""
    connection.execute(_ORDERED, (now, pull_id))


def look(connection: Connection, pulls: Mapping[UUID, datetime]) -> dict[UUID, Known]:
    """What `seen` would answer for the pull requests, each at its time, in one statement and without a write; a wait
    no pass saw yet begins at that time. None of them without a stored next step is in the answer."""
    if not pulls:
        return {}
    rows = connection.execute(_KNOWN, (list(pulls),)).fetchall()
    return {row[17]: _dated(row, pulls[row[17]])[0] for row in rows}


def step(found: Known | None) -> str | None:
    """The word of the next step (`STEPS`), None when nothing is known."""
    if found is None:
        return None
    if found.unchanged and "superseded" not in found.blockers:
        return NO_CHANGE
    return next((fact for fact in _ORDER if fact in found.lacks), MERGE)


def holder(found: Known | None) -> str | None:
    """Who has the next step instead of a session of the task (module docstring), None when a session has it."""
    if found is None:
        return None
    if found.actor == PERSON or found.kind == "owner":
        return PERSON
    word = step(found)
    if word in HELD and found.hold in PERSON_HOLDS:
        return PERSON
    awaited = (
        word in _AWAITED
        or (word == HEAVY_ROWS and found.rows == "pending")
        or (word in HELD and found.hold in HUB_HOLDS)
    )
    return RUNS if awaited or found.kind in _RUNNING else None


def awaited(found: Known) -> str | None:
    """What holds the next step instead of a session (`RUNS`), as one word for `hub.core_pull_wait.awaited`, None when
    nothing does: the ID of the session or operation that works on it, else the step whose result is awaited, all steps
    of `_END` as one. A push to the base changes none of them while the same thing is awaited."""
    if holder(found) != RUNS:
        return None
    if found.by is not None and found.kind in _RUNNING:
        return found.by
    word = step(found)
    return MERGE if word in _END else word


def began(found: Known | None) -> datetime | None:
    """Since when what holds the next step runs (module docstring, "Since when it runs"): the check run from its own
    start, everything else - checks that did not start or name no start, the merge state, a review, an operation, the
    hub's own step - since the first pass that saw it."""
    if found is None:
        return None
    # a session or an operation that works while checks run as well is not measured by them
    works = found.by is not None and found.kind in _RUNNING
    if found.running_since is not None and step(found) == _CHECKS_RUNNING and not works:
        return found.running_since
    return found.waited


def unread(found: Known | None, now: datetime) -> datetime | None:
    """Until when an order waits for the stored next step, None when it does not. While that step is outdated since less
    than `GUARD_AFTER` the hub works it out again within seconds, so an order now would name no step, or wake a session
    for one that a person has or that runs. One that stays outdated holds no order back any longer."""
    since = None if found is None else found.outdated
    return since + GUARD_AFTER if since is not None and since > now - GUARD_AFTER else None


def runs(found: Known | None, now: datetime) -> datetime | None:
    """Until when something that has the next step holds an order back, `REPEAT_AFTER` after it began (`began`); None
    when nothing does."""
    since = began(found)
    if since is None or holder(found) != RUNS or since <= now - REPEAT_AFTER:
        return None
    return since + REPEAT_AFTER


STANDS, WITHHELD, OBSOLETE = "stands", "withheld", "obsolete"
"""What `offer` says of an order nobody took yet."""


def offer(found: Known | None, word: str, now: datetime) -> str:
    """Whether the order of the step `word` that no device took yet still holds (module docstring, "Before it is
    handed"). `found` has `again` for an order that names a model for Review 2."""
    if found is None:
        return STANDS
    if found.outdated is not None:
        return STANDS if unread(found, now) is None else WITHHELD
    if holder(found) == PERSON:
        return OBSOLETE
    present = step(found)
    if runs(found, now) is not None:
        return WITHHELD if word in _END and present in _END else OBSOLETE
    return STANDS if word in (UNKNOWN, present) else OBSOLETE


def _names(roles: Sequence[str]) -> str:
    return ", ".join(f"'{role}'" for role in roles)


def _progress(repo: str, number: str, task: str) -> str:
    """The SQL of the time the task last brought work of its own to the pull request (module docstring, "How often"),
    null without one: it opened it, or pushed to it. A push after a merge of the base (`MERGED`) counts only when the
    task made more than one commit since its head before (`head`), the one of the merge; the hub knows of a commit only
    that and when it was made, not its files. The three arguments are SQL expressions; by the index
    `core_pull_task_pull`, and for such a push by `operation_task`."""
    return (
        "(SELECT max(h.at) FROM (SELECT m.at, m.role, lag(m.role) OVER w AS before,"
        f" max(m.at) FILTER (WHERE m.role <> '{MERGED}')"
        " OVER (w ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS head"
        f" FROM hub.core_pull_task m WHERE m.repo_id = {repo} AND m.number = {number} AND m.task_id = {task}"
        f" AND m.role IN ({_names((*WORK, *BASE_TAKEN))}) WINDOW w AS (ORDER BY m.at, m.id)) h"
        f" WHERE h.role IN ({_names(WORK)}) AND (h.role = 'created' OR coalesce(h.before, '') <> '{MERGED}'"
        f" OR (SELECT count(*) FROM hub.operation c WHERE c.task_id = {task} AND c.type = 'github.commit'"
        " AND c.state = 'succeeded' AND c.created_at > coalesce(h.head, '-infinity'::timestamptz)"
        " AND c.created_at <= h.at) > 1))"
    )


_WOKE = "(o.next_step IS NOT NULL AND (o.kind = 'start' OR o.delivered_at IS NOT NULL))"
"""The order is one of this rule and started a turn: a new session, or a notice its session got."""


def gone(order: str) -> str:
    """The SQL condition that the order `order` (an alias of `hub.core_pull_order`) is a notice the guard retired before
    a device took it (`store`, "Retired"): it woke nobody and is on offer no more, so it counts nowhere."""
    return f"({order}.kind = 'notice' AND {order}.retired_at IS NOT NULL AND {order}.delivered_at IS NULL)"


def ordered_session(order: str) -> str:
    """The SQL of the session the order `order` (an alias of `hub.core_pull_order`) was made for, also once the guard
    retired it (`store`, "Retired")."""
    return f"coalesce({order}.session_id, {order}.retired_session)"


def used_up(state: str, total: str) -> str:
    """The SQL condition that the wakes are used up (module docstring, "How often"): `state` those of the present
    state, `total` those of every one (SQL expressions). The guard asks it of its orders (`given`), the conflict watch
    of its reminders, whose state is the conflict at one head (`agent_hub.contexts.watch`, "A conflict that stands
    still")."""
    return f"({state} >= {MAX_WAKES} OR {total} >= {MAX_TOTAL})"


def given_sql(*, repo: str, number: str, task: str, step: str) -> str:
    """The query of `given` for the pull request, the task and the step named by SQL expressions; by the index
    `core_pull_order_head` on repository and number, and `core_pull_task_pull` for the links. The conflict watch asks it
    of a conflict its reminder may name as well (`agent_hub.contexts.watch`, "A conflict that stands still")."""
    from agent_hub.attention.store import person_input  # noqa: PLC0415 - the attention record reads this module

    spent = used_up(f"count(*) FILTER (WHERE {_WOKE} AND o.next_step = {step})", f"count(*) FILTER (WHERE {_WOKE})")
    return (
        f"SELECT {spent}, (array_agg(o.kind ORDER BY o.ordered_at DESC, o.id DESC))[1] = 'limit'"
        f" FROM hub.core_pull_order o WHERE o.repo_id = {repo} AND o.number = {number} AND o.task_id = {task}"
        f" AND o.kind IN ('notice', 'start', 'limit') AND NOT {gone('o')}"
        f" AND o.ordered_at > COALESCE(GREATEST({person_input(task)}, {_progress(repo, number, task)}),"
        " '-infinity'::timestamptz)"
    )


def given(connection: Connection, repo_id: UUID, number: int, task_id: UUID, word: str) -> tuple[bool, bool]:
    """`(used up, limited)`: whether the task got every wake for the open step `word` (`UNKNOWN` for none the hub
    knows) in the present state or every one for the pull request, and whether the newest order of that state is the
    `limit` (module docstring)."""
    named = {"repo": repo_id, "number": number, "task": task_id, "step": word}
    query = given_sql(repo="%(repo)s", number="%(number)s", task="%(task)s", step="%(step)s")
    row = connection.execute(query, named).fetchone()
    if row is None:
        return False, False
    return bool(row[0]), row[1] is True


def reminded_out(task: str, person: str) -> str:
    """The SQL condition that the conflict watch gave up reminding the task `task` of a conflict that still stands on
    the same head of an open pull request, and that no input of a person `person` came since (as `limited`); by the
    partial index `pr_link_watch_reminded` and the key of the link."""
    return (
        "(SELECT true FROM hub.pr_link_watch rw JOIN hub.pr_link rl ON rl.wg_id = rw.wg_id AND rl.epoch = rw.epoch"
        f" AND rl.tag = rw.tag AND rl.outcome IS NULL WHERE rw.remind_limit_task = {task} AND rw.state = 'conflict'"
        " AND rw.told_key = rw.conflict_key"
        f" AND rw.remind_limit_at > COALESCE({person}, '-infinity'::timestamptz)"
        " ORDER BY rw.remind_limit_at DESC LIMIT 1) IS NOT NULL"
    )


def limited(task: str, person: str) -> str:
    """The SQL condition that the hub gave up waking the task `task` (an SQL expression) for one of its open pull
    requests and nothing happened since: the guard (`_limited`), or the conflict watch for one the guard does not cover
    (`reminded_out`)."""
    return f"({_limited(task, person)} OR {reminded_out(task, person)})"


def _limited(task: str, person: str) -> str:
    """The guard's part of `limited`: the order `limit` is the newest one of the pull request, later than the newest
    input of a person `person` (`agent_hub.attention.store.person_input`), and the task brought no work of its own
    after it (`_progress`). It asks for one row in the order of the partial index `core_pull_order_limit`, so it reads
    the task's own rows only (as the other lookups of the attention record do)."""
    return (
        "(SELECT true FROM hub.core_pull_order l JOIN hub.core_pull lp ON lp.repo_id = l.repo_id"
        f" AND lp.number = l.number AND lp.state = 'open' WHERE l.task_id = {task} AND l.kind = 'limit'"
        f" AND l.ordered_at > COALESCE({person}, '-infinity'::timestamptz)"
        " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_order n WHERE n.repo_id = l.repo_id AND n.number = l.number"
        " AND n.task_id = l.task_id AND n.kind IN ('notice', 'start', 'limit') AND n.ordered_at > l.ordered_at"
        f" AND NOT {gone('n')})"
        f" AND NOT COALESCE({_progress('l.repo_id', 'l.number', 'l.task_id')} > l.ordered_at, false)"
        " ORDER BY l.ordered_at DESC LIMIT 1) IS NOT NULL"
    )


def silent(task: str, session: str, *, present: bool = True) -> str:
    """The SQL of the time since which the device of the main session `session` of the task `task` (SQL expressions) is
    silent (module docstring, "A silent device"), null while it is not: the newest order `unheard` for the present head
    of an open pull request of the task, while the newest notice of that head to the session was not handed and the
    session began no turn since. Without `present` both count at any head. By the partial index
    `core_pull_order_unheard`, the index `core_pull_order_head` and the key of the transitions."""
    head, same = (" AND u.head_sha = up.head_sha", " AND h.head_sha = u.head_sha") if present else ("", "")
    return (
        "(SELECT u.silent_since FROM hub.core_pull_order u JOIN hub.core_pull up ON up.repo_id = u.repo_id"
        f" AND up.number = u.number AND up.state = 'open' WHERE u.task_id = {task} AND u.kind = 'unheard'"
        f" AND u.session_id = {session}{head}"
        " AND (SELECT h.delivered_at IS NULL FROM hub.core_pull_order h WHERE h.repo_id = u.repo_id"
        f" AND h.number = u.number{same} AND {ordered_session('h')} = u.session_id"
        " AND h.kind IN ('notice', 'start') ORDER BY h.ordered_at DESC, h.id DESC LIMIT 1)"
        " AND NOT COALESCE((SELECT w.received_at FROM hub.session_transition w WHERE w.session_id = u.session_id"
        " AND w.state = 'working' ORDER BY w.seq DESC LIMIT 1) > u.silent_since, false)"
        " ORDER BY u.ordered_at DESC LIMIT 1)"
    )


_SILENT = "SELECT " + silent("%(task)s", "%(session)s", present=False)
_TAKEN = "FROM hub.core_pull_order {o} WHERE {o}.repo_id = %(repo)s AND {o}.number = %(number)s"
_UNTAKEN = (
    f"SELECT min(o.ordered_at) {_TAKEN.format(o='o')} AND {ordered_session('o')} = %(session)s"
    " AND o.kind IN ('notice', 'start') AND o.delivered_at IS NULL"
    f" AND (o.retired_at IS NULL OR o.retired_at >= o.ordered_at + interval '{int(GUARD_AFTER.total_seconds())} s')"
    " AND o.ordered_at > coalesce("
    f"(SELECT max(d.delivered_at) {_TAKEN.format(o='d')} AND d.session_id = %(session)s"
    " AND d.kind IN ('notice', 'start')), '-infinity'::timestamptz)"
)
"""By the index `core_pull_order_head` on repository and number. A retired order says something of the device only when
it was on offer for `GUARD_AFTER` before (`store`, "Retired")."""
_REOPENED = (
    "SELECT h.at FROM hub.core_pull_change h WHERE h.repo_id = %s AND h.number = %s AND h.kind = 'reopened'"
    " ORDER BY h.at DESC LIMIT 1"
)
_TURN_ENDED = (
    "SELECT e.received_at FROM hub.session_transition e WHERE e.session_id = %(session)s AND e.seq > (SELECT w.seq"
    " FROM hub.session_transition w WHERE w.session_id = %(session)s AND w.state = 'working' ORDER BY w.seq DESC"
    " LIMIT 1) ORDER BY e.seq LIMIT 1"
)
"""When the hub heard of the end of the session's last turn: the first transition after the newest `working` one, by the
key of the transitions. The hub's time, as `silent` compares it: a turn a device reports late counts as heard then."""


def untaken_since(connection: Connection, repo_id: UUID, number: int, session_id: UUID) -> datetime | None:
    """When the guard ordered the first notice of the pull request, at any head, that the session's device did not take
    since it last took one; None when it took every one."""
    named = {"repo": repo_id, "number": number, "session": session_id}
    row = connection.execute(_UNTAKEN, named).fetchone()
    return None if row is None else cast(datetime | None, row[0])


def reopened(connection: Connection, repo_id: UUID, number: int) -> datetime | None:
    """When the hub last saw the pull request opened again, None when it never was; by the index
    `core_pull_change_cycle`."""
    row = connection.execute(_REOPENED, (repo_id, number)).fetchone()
    return None if row is None else cast(datetime, row[0])


def turn_ended(connection: Connection, session_id: UUID) -> datetime | None:
    """`_TURN_ENDED` of the session, None while it had no turn or its turn runs."""
    row = connection.execute(_TURN_ENDED, {"session": session_id}).fetchone()
    return None if row is None else cast(datetime, row[0])


def silent_since(connection: Connection, task_id: UUID, session_id: UUID) -> datetime | None:
    """`silent` of the session at any head, None while its device is not known to be silent."""
    row = connection.execute(_SILENT, {"task": task_id, "session": session_id}).fetchone()
    return None if row is None else cast(datetime | None, row[0])
