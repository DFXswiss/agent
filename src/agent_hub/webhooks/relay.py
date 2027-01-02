"""Store first, use afterwards: the relay of the stored GitHub deliveries to the readers of today (ADR-1937 4.5).

`POST /v1/github/webhooks` only verifies, stores the delivery whole (`store.store_raw`) and answers; nothing that uses a
delivery runs in its request. The job `webhooks.relay` (`agent_hub.webhooks.jobs`) hands each stored delivery on after
that commit, in the order of arrival, from the relay's position (`hub.github_delivery_relay`):

- a delivery of `deliveries.EVENTS` goes into the feed of the platform devices (`store.record`, its routed fields sealed
  as ADR-798 A1.3a says, `received_at` the delivery's own time of arrival) and, when it is new there, to the hub's
  pull reader (`agent_hub.pulls.handoff.hand_off_safely`, with the feed's `seq` as before), then to the covered
  repositories (`agent_hub.pulls.covered.delivery`, ADR-4518), in a savepoint of its own that no failure leaves;
- a delivery that came through an `app` hook (the hook's kind, read with the row, `store.NEXT_RAW`) is fed like any
  other but never handed to the pull reader while `APP_HOOK_HANDOFF` is off (ADR-2032 S2, until S5): that is counted
  (`store.HANDOFF_SKIPPED`, reason `app_hook`) and the position moves on as for every delivery;
- every other event is stored and handed to no reader of today (ADR-1937 section 4.2; using it is step 2); only its
  signs of the default branch's ancestry are kept, as for an event of `deliveries.EVENTS` (`_signs`, `handoff.signs`:
  a `repository` delivery of a repository created again names another GitHub ID), except for an `app` hook while
  `APP_HOOK_HANDOFF` is off (ADR-695 addendum of 2026-12-30, follow-up of #4526, point S3);
- a `repository` delivery of the actions `archived` and `unarchived` also changes the covered repository at once
  (`_told`, `agent_hub.pulls.covered.delivery.repository_told`, ADR-4518), under the same condition as the signs: its
  state, and the stored row of the repositories outside the figures, in the step's transaction; at the end of the
  pass, after its last delivery is handed on, the figures of each such organization are settled once and its browsers
  get the frame `pulls` (`_tell`);
- after the commit the reads the hand-off asked for go into the reader's dirty queue (`handoff.enqueue`), and every
  active platform device gets the content-free hint `github_events` once per `HINT_EVERY` relayed feed rows and at the
  end of a pass;
- while the switch `github_write_echo` is on, the echo of the hub's own writes (`agent_hub.github_echo`, ADR-2032 S1b)
  takes every relayed step: the arrival of a delivery of `deliveries.EVENTS` is built inside the step's transaction
  from the payload the step parses anyway (`_arrival`, guarded: a failure is counted by the echo and the arrival is
  None), and handed to the echo with the step's `seq` and time after the commit and after the reads went into the
  dirty queue; the pass's end decides the writes whose echo did not come, on the relay's frontier, so a relay that
  falls behind (a full pass, or another relay at work, `BUSY`) makes no write `missing`; a pass that finds nothing
  more (`Idle`) hands the echo the relay's position its one read found (`store.next_step`), and a position past the
  echo's last `seq` means another process relayed deliveries (`unseen`). Each call of the echo is guarded (`_echo`):
  no failure of it reaches the step, the queue or the pass. In memory, without a statement of its own.
- while the switch `pull_page_link` is on (read at the pass's start), a `pull_request` delivery of the actions `opened`
  and `edited` that is handed to the pull reader is also noted for the job `pulls.page_link` (PR-2319,
  `agent_hub.pulls.page_link.PENDING`), in memory, without a statement, guarded (`_note`): the job puts the address of
  the pull request's page first in its text when it is not.
- after its commit every relayed delivery the relay trusts (`trusted`: none of an `app` hook while `APP_HOOK_HANDOFF` is
  off), whatever its event, is named to the Git mirror's signal in one call (`agent_hub.gitmirror.signal.note`,
  ADR-4717): it signals a covered repository whose refs changed from a thread of its own; in memory, without a
  statement, and nothing of it reaches the step.
- after its commit a delivery about an installation itself, or about a new, deleted, renamed or transferred repository
  (`deliveries.changes_installation`), of either hook, wakes the job `pulls.linked` to ask GitHub again at once what the
  installations reach and may do (`agent_hub.pulls.linked.installation_told`): the delivery is only the occasion,
  GitHub's answer decides. Its `seq` is kept with the position (`installation_seq`), which every pass reads anyway: a
  process that sees a newer one than it was told of (`SEEN`) asks as well, so no ask is lost when the process that
  relayed the delivery stops before it, or is the old one of a rollout. Of the
  `repository` deliveries the relay does not trust only the first asks at once, those that follow it share one ask
  (`Step.spaced`), also in a process that only finds them relayed (`_seen`).

One delivery is one transaction: the feed row, the hand-off and the move of the position commit together, so each
stored delivery is handed on exactly once. A relay holds the try lock `store.RELAY_LOCK` and never waits for another
one (no statement of it waits for a lock another relay holds). The pull reader's hand-off keeps its own savepoint
(`hand_off_safely`: a failure there is rolled back alone and counted `handoff_failed`, and the reader's reconciliation
covers it). Any other failure of a step - the feed row, a database or hub state such as the platform key, the
position - is logged (`webhooks.relay seq= failed`) and rolls the whole step back: the position stays, the pass ends
with the job's error, and the next pass hands that delivery on again. The feed has no reconciliation, so the relay
never skips a delivery; a failed reader never loses a stored one (ADR-1937 section 4.5), and a relay that stays stuck
shows as the job's errors and, for an owner with open pull requests, after 30 minutes as the alert
`agent-hub-github-hook-silent` (the feed's last delivery of its hook).

A pass relays at most `PASS_LIMIT` deliveries. The job begins a pass when a delivery is committed (the store
transaction's announcement wakes it, `agent_hub.webhooks.jobs`) and, as the safety net for a lost announcement, every
`PASS_SECONDS`. A full pass begins the next one itself at once (`run_job`), so more stored deliveries than one pass
relays never wait for the timer. A delivery that is relayed late is
late for the readers only: the stored row, the answer to GitHub and its 10 seconds do not depend on it.

**A lost announcement is logged** (`run_job`, `WATCH`, CONTRIBUTING.md, the hard rule of events, point 6). A delivery
that only the timed pass handed on, with no announcement of a committed delivery before it or right behind it, reached
the readers by the timer: each one is logged as a defect of the event path, by its `seq` (`LOST`).
"""

from __future__ import annotations

import functools
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub import github_echo
from agent_hub.automerge import standing
from agent_hub.db.pool import transaction
from agent_hub.features import GITHUB_WRITE_ECHO, PULL_PAGE_LINK
from agent_hub.gitmirror import signal
from agent_hub.jobs import wake as wake_job
from agent_hub.jobs import wakes as job_wakes
from agent_hub.pulls import frames, handoff, linked, page_link
from agent_hub.pulls.covered import created
from agent_hub.pulls.covered import delivery as covered
from agent_hub.records import contained
from agent_hub.stream.bus import RELAY_JOB
from agent_hub.stream.publish import hint
from agent_hub.webhooks import deliveries, store

LOG = logging.getLogger("agent_hub.webhooks")
HINT = "github_events"
PASS_SECONDS = 1.0
PASS_LIMIT = 500
"""Deliveries one pass relays at most; GitHub sent up to 76,049 a day (about one a second) in the week of 2026-12-15."""
HINT_EVERY = 50
"""Relayed feed rows after which the platform devices are hinted within a pass (and once at its end)."""
APP_HOOK_HANDOFF = False
"""Whether a delivery that came through an `app` hook (ADR-1937 section 4.3, ADR-2032 S2) is handed to the pull reader.

Off until package S5 of ADR-2032: such a delivery is accepted for an installation a public organization of the platform
bound by its own unverified choice (`store.BOUND_LOCK`), and the pull reader writes what it is handed into the rows
of every organization whose list names the repository, which that organization's members read
(`agent_hub.pulls.handoff.listed_repos`). So the relay stores it, feeds it to the platform devices' sealed feed like
every delivery, counts the left-out hand-off (`store.HANDOFF_SKIPPED`, reason `app_hook`) and moves on; the deliveries
stay stored for the mirror's later projection and replay (S3). S5 lifts this - one change of this constant with its
tests - once `gh_installation` holds GitHub's own installation facts instead of the self-declared binding. The
deliveries of an `owner` hook are handed on as before."""


@dataclass(frozen=True)
class Step:
    """One relayed delivery: its stored `seq`, whether it reached the feed, the reads the hand-off asked for, what the
    echo of the hub's own writes takes of it (None while that switch is off, `_arrival`) and when the route stored
    it."""

    seq: int
    fed: bool
    reads: list[handoff.Read] = field(default_factory=list)
    arrival: github_echo.Arrival | None = None
    received_at: datetime | None = None
    told: list[UUID] = field(default_factory=list)
    """The organizations of which a covered repository changed its state with this delivery (`_told`): their browsers
    are told after the commit (`_tell`)."""
    named: tuple[str, str | None, str | None] | None = None
    """The delivery's event, action and repository, for the signal to the Git mirror; None for one that is not
    `trusted`."""
    installation: tuple[tuple[str, str, str], ...] | None = None
    """What it tells of an installation of the App (`deliveries.installation_tells`), None for a delivery that changes
    none (`deliveries.changes_installation`); also of one that is not `trusted`: it only has the hub ask GitHub itself
    (`agent_hub.pulls.linked.installation_told`)."""
    before: int = 0
    """The newest delivery before it that told of an installation (`store.next_step`, `_seen`)."""
    spaced: bool = False
    """Whether the asks of GitHub for what `installation` tells are spaced (`linked.Spacing`): those for a `repository`
    delivery that is not `trusted`, since whoever bound an installation can make and rename repositories as often as
    they like."""


def trusted(stored: store.Stored) -> bool:
    """Whether the hub acts on a delivery: one of an `owner` hook, whose signature proves that it speaks for the owner
    it names, and one of an `app` hook only once `APP_HOOK_HANDOFF` is on (that constant's reason)."""
    return stored.kind != store.APP or APP_HOOK_HANDOFF


def _arrival(stored: store.Stored, payload: dict[str, Any]) -> github_echo.Arrival | None:
    """The delivery's arrival for the echo while its switch is on (module docstring); None off, and None on any failure,
    which the echo counts and logs: the step goes on as without the echo."""
    if not github_echo.ECHO.on:
        return None
    try:
        action, repo = deliveries.action_of(payload), deliveries.repo_of(payload)
        return github_echo.arrival_of(stored.event, action, repo, payload, stored.received_at)
    except Exception as error:
        github_echo.ECHO.failed("arrival", error)
        return None


def _echo(stage: str, call: Callable[[], None]) -> None:
    """One call of the echo (module docstring), guarded: a failure is counted and logged, never raised."""
    try:
        call()
    except Exception as error:
        github_echo.ECHO.failed(stage, error)


def _payload(body: bytes) -> dict[str, Any] | None:
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def _hand_on(
    connection: Any,
    stored: store.Stored,
    now: datetime,
    *,
    count_contained: bool = False,
    told: list[UUID] | None = None,
) -> tuple[bool, list[handoff.Read], github_echo.Arrival | None]:
    """Feed and hand-off of one stored delivery (module docstring), in the caller's savepoint; with the delivery's
    arrival for the echo of the hub's own writes while its switch is on (ADR-2032 S1b), whether it reached the feed or
    not. `count_contained`: the switch `task_todos` (`handoff.write_pull`). `told` takes the organizations of which a
    covered repository changed its state (`_told`)."""
    standing.said(stored.event, stored.body)  # before the feed's own events, which these are not (ADR-2939)
    if stored.event not in deliveries.EVENTS:
        doubted: tuple[UUID, ...] = ()
        if trusted(stored):  # its signs all the same (`_signs`)
            doubted = _signs(connection, stored, now)
            if told is not None:
                told += _told(connection, stored, now)
        return False, handoff.Reads(doubted=doubted), None
    payload = _payload(stored.body)
    if payload is None:  # the request stored only a JSON object; a row of another writer is handed to nobody
        return False, [], None
    arrival = _arrival(stored, payload)
    found = deliveries.extract(stored.event, payload)
    seq = store.record(connection, stored.delivery_id, stored.hook_id, found, stored.received_at)
    if seq is None:  # its delivery ID is in the feed already (stored there before this table existed)
        return False, [], arrival
    if not trusted(stored):  # stored and fed, never read by the pull reader before S5
        store.count(connection, store.HANDOFF_SKIPPED, store.APP_HOOK, now)
        return True, [], arrival
    _note(stored, payload, now)
    reads = handoff.hand_off_safely(
        connection, stored.event, payload, seq, now, count_contained=count_contained, received=stored.received_at
    )
    covered.from_delivery_safely(connection, stored.event, payload, seq, now)
    return True, reads, arrival


def _signs(connection: Any, stored: store.Stored, now: datetime) -> tuple[UUID, ...]:
    """The signs of the default branch's ancestry a delivery of an event outside `deliveries.EVENTS` gives (ADR-695
    addendum of 2026-12-30, `handoff.signs`; follow-up of #4526, point S3): a `repository` delivery, or any other, that
    names a listed core repository with another GitHub ID than the hub keeps suspends the merge owners' proofs there,
    as one of `deliveries.EVENTS` does in its hand-off. In a savepoint of its own; an error of it fails the step, which
    the next pass relays again, so no sign is lost. A delivery of an `app` hook keeps none while `APP_HOOK_HANDOFF` is
    off, as it is handed to no reader: its installation is bound by an unverified choice (the constant's reason). The
    repositories it is a sign against (`handoff.Reads.doubted`)."""
    payload = _payload(stored.body)
    if payload is None:
        return ()
    with connection.transaction():
        return handoff.signs(connection, stored.event, payload, now, received=stored.received_at)


def _told(connection: Any, stored: store.Stored, now: datetime) -> list[UUID]:
    """What a `repository` delivery of an owner webhook says of a covered repository GitHub archived or took out of
    the archive (`covered.repository_told`, ADR-4518): the repository's state and the stored row of the repositories
    outside the figures change in this step's transaction, and the organizations of which one changed are answered.
    Guarded in a savepoint of its own (`repository_told_safely`); any other delivery changes nothing here."""
    if stored.event != "repository":
        return []
    payload = _payload(stored.body)
    if payload is None:
        return []
    return covered.repository_told_safely(connection, stored.event, payload, stored.received_at, now)


BEHIND: dict[UUID, bool] = {}
"""The organizations whose figures a pass could not settle after a `repository` delivery (`nextstore.settle_between`).
True: another settlement held them through every attempt; the job begins its next pass itself (`run_job`), which
settles them again and sends their frame (`_tell`). False: the settlement failed; the next pass settles them again,
and that is the timed one unless a delivery wakes the job, so a failure that stays is tried once a second and never
in a loop. In the process alone: the job `coordinator.next_steps` settles every organization within its own interval,
also after a restart."""


def _tell(context: Any, orgs: list[UUID]) -> None:
    """Tell the browsers of `orgs` that a covered repository changed its state, at the end of the pass that relayed the
    deliveries, so no interval of a job lies between GitHub's delivery and the page: the figures of each organization
    are settled once (`nextstore.settle_between`), however many deliveries of the pass changed it, then each gets the
    frame `pulls` of the Agent API's live connection (`agent_hub.pulls.frames`) and reads the repositories and the
    figures again. It runs after the last delivery of the pass is handed on, outside every step's transaction and
    lock, so no delivery waits for it; a pass the delivery woke holds as a rule that one delivery (`webhooks.jobs`).

    An organization whose figures another settlement held is not settled: that settlement may be older than the
    delivery. It stays in `BEHIND`, the next pass settles it again and sends its frame once more, and the job begins
    that pass itself, so the page never waits for the interval of `coordinator.next_steps` for it. Its frame is sent
    now all the same: the repository's state and the stored row of the repositories outside the figures changed.

    The job `pulls.covered_created` is woken for the delivery too: where the hub reads a repository no more, the end a
    device reported of a pull request the platform created counts from now on (`covered.created.ENDED`).

    Guarded: a failure is logged and never reaches the relay, whose steps are committed. An organization whose
    settlement failed stays in `BEHIND` for the next pass, without a pass begun for it; its frame is sent only in the
    pass that relayed its delivery, not again for a try that settled nothing."""
    told = list(orgs)
    if told:
        try:
            created.wake()
        except Exception as error:
            LOG.warning("webhooks.relay wake of the created pull requests failed (%s)", type(error).__name__)
    orgs = list(dict.fromkeys([*BEHIND, *told]))
    if not orgs:
        return
    from agent_hub.coordinator import nextstore  # noqa: PLC0415 - only this rare step needs the coordinator's store

    BEHIND.clear()
    BEHIND.update(dict.fromkeys(orgs, False))  # until settled: a failure below keeps every one for the next pass
    failed: list[UUID] = orgs
    try:
        held, failed = nextstore.settle_between(context, orgs)
    except Exception as error:
        LOG.warning("webhooks.relay figures of a repository delivery failed (%s)", type(error).__name__)
    else:
        BEHIND.clear()
        BEHIND.update({**dict.fromkeys(failed, False), **dict.fromkeys(held, True)})
    try:
        # what the page counts changed, so its chart over time follows by the same event (ADR-1516 section 17)
        frames.counted([org for org in orgs if org in told or org not in failed])
    except Exception as error:
        LOG.warning("webhooks.relay frame of a repository delivery failed (%s)", type(error).__name__)


def _page_switch(context: Any) -> None:
    """The page line's switch of this pass (`pull_page_link`); off - also for a context without the switches - notes
    nothing."""
    try:
        on = bool(context.config.features.enabled(PULL_PAGE_LINK))
    except AttributeError:
        on = False
    page_link.PENDING.switch(on)


def _note(stored: store.Stored, payload: dict[str, Any], now: datetime) -> None:
    """The page line's note of a `pull_request` delivery handed to the pull reader (PR-2319, `pulls.page_link.PENDING`,
    in memory, while its switch is on), noted at the step's `now` with the delivery's arrival; guarded: a failure is
    logged and never reaches the step. A step rolled back and relayed again notes the same `seq` again, which changes
    nothing."""
    if stored.kind not in page_link.noted_kinds():  # the one definition of what the job notes (`page_link.NOTED_ROWS`)
        return
    try:
        page_link.PENDING.note(stored.event, payload, stored.seq, now, received=stored.received_at)
    except Exception as error:
        LOG.warning("webhooks.relay seq=%d page_link note failed (%s)", stored.seq, type(error).__name__)


BUSY = Step(0, False)
"""What `relay_one` answers while another relay holds the lock: this pass hands nothing on and has not caught up."""


@dataclass(frozen=True)
class Idle:
    """What `relay_one` answers when no stored delivery waits: the relay's position it read (`store.next_step`), and the
    newest delivery up to it that told of an installation (`_seen`)."""

    position: int
    before: int = 0


@dataclass
class _Seen:
    """The newest delivery about an installation this process was told of, by its `seq`; 0 at its start."""

    seq: int = 0
    read: int | None = None
    """The relays' position this process read last; None before its first pass."""


SEEN = _Seen()


def _seen(context: Any, before: int, position: int) -> None:
    """Have the job ask GitHub when another process relayed a delivery about an installation: that one may have stopped
    before it asked, and its memory is not this one's. What the delivery told is not known here (`linked.UNSAID`). The
    first pass of a process asks for the same reason where there ever was such a delivery. The asks are spaced as the
    relaying process's own where every such delivery since the position this process knew is one whose number is not the
    hub's to bound (`store.only_spaced`, Review 2 of #5708); where that cannot be read, the ask is made at once, and
    the step goes on. `position` is the one it knows from now on."""
    if before > SEEN.seq:
        spaced = False
        if SEEN.read is not None and not APP_HOOK_HANDOFF:
            try:
                with transaction(context.pool) as connection:
                    spaced = store.only_spaced(connection, SEEN.read, before)
            except Exception as error:
                LOG.warning("webhooks.relay space of an installation delivery failed (%s)", type(error).__name__)
        SEEN.seq = before
        linked.installation_told((linked.UNSAID,), spaced=spaced)
    SEEN.read = position


def relay_one(connection: Any, now: datetime, *, count_contained: bool = False) -> Step | Idle:
    """Hand on the next stored delivery in the caller's transaction; `Idle` with the position when none waits, `BUSY`
    when another relay runs. `count_contained`: the switch `task_todos` (`_hand_on`)."""
    if not store.relay_lock(connection):
        return BUSY
    position, before, stored = store.next_step(connection)
    if stored is None:
        return Idle(position, before)
    told: list[UUID] = []
    installed = deliveries.changes_installation(stored.event, stored.action)
    try:
        fed, reads, arrival = _hand_on(connection, stored, now, count_contained=count_contained, told=told)
        store.advance(connection, stored.seq, now, installation=installed)
    except Exception as exc:  # the step rolls back whole: the position stays, the next pass hands it on again
        LOG.warning("webhooks.relay seq=%d event=%s failed (%s)", stored.seq, stored.event, type(exc).__name__)
        raise
    named = (stored.event, stored.action, stored.repo) if trusted(stored) else None
    installation = deliveries.installation_tells(stored.event, _payload(stored.body) or {}) if installed else None
    spaced = named is None and stored.event == "repository"
    return Step(stored.seq, fed, reads, arrival, stored.received_at, told, named, installation, before, spaced)


def _platform_devices(connection: Any) -> list[UUID]:
    rows = connection.execute("SELECT id FROM hub.device WHERE kind = 'platform' AND state = 'active'").fetchall()
    return [UUID(str(row[0])) for row in rows]


def _hint(context: Any) -> None:
    with transaction(context.pool) as connection:
        devices = _platform_devices(connection)
    for device in devices:
        hint(device, HINT)


def drain(
    context: Any,
    limit: int = PASS_LIMIT,
    clock: Callable[[], datetime] | None = None,
    handed: list[int] | None = None,
    busy: list[bool] | None = None,
) -> int:
    """One pass of the relay (module docstring): the deliveries it handed on. The echo of the hub's own writes takes the
    switch `github_write_echo` at the pass's start, each relayed step after its commit and its reads, and the pass's
    end, in memory, without a statement and guarded (`_echo`, `agent_hub.github_echo`, ADR-2032 S1b). `handed` takes
    the `seq` of each delivery the pass handed on, also of a pass a later step failed (`run_job`); `busy` takes an
    entry when the pass ended because another relay was at work (`BUSY`), so it left a delivery it did not judge."""
    now_of = clock or context.clock
    _echo("switch", lambda: github_echo.ECHO.switch(context.config.features.enabled(GITHUB_WRITE_ECHO)))
    _page_switch(context)
    counted = contained.on(getattr(getattr(context, "config", None), "features", None))  # none: off, as `_page_switch`
    relayed = unhinted = 0
    position: int | None = None
    told: dict[UUID, None] = {}  # the organizations to tell at the pass's end, each once, in the order of arrival
    try:
        while relayed < limit:
            with transaction(context.pool) as connection:
                step = relay_one(connection, now_of(), count_contained=counted)
            if isinstance(step, Idle):
                position = step.position
                _seen(context, step.before, step.position)
                break
            if step is BUSY:
                if busy is not None:
                    busy.append(True)
                break
            relayed += 1
            if handed is not None:
                handed.append(step.seq)
            handoff.enqueue(step.reads)
            if step.named is not None:
                signal.note(context, *step.named)
            _seen(context, step.before, step.seq)
            if step.installation is not None:
                SEEN.seq = max(SEEN.seq, step.seq)
                linked.installation_told(step.installation, spaced=step.spaced)
            told.update(dict.fromkeys(step.told))
            _echo("arrived", functools.partial(github_echo.ECHO.arrived, step.seq, step.received_at, step.arrival))
            unhinted += step.fed
            if unhinted >= HINT_EVERY:
                _hint(context)
                unhinted = 0
        if unhinted:
            _hint(context)
        now = now_of()
        _echo("judge", lambda: github_echo.ECHO.judge(now, position is not None, position))
    finally:
        # last, also when a later step failed: no delivery of the pass waits for the figures of another one
        _tell(context, list(told))
    return relayed


def run_job(context: Any) -> None:
    """The job `webhooks.relay`: one pass. A full pass may have left stored deliveries behind, and the announcements of
    many deliveries are one wake-up, so it begins its next pass itself, at once and without the timer (`wake`: kept
    while this pass runs), until a pass is not full. Between two passes the runner's slot is free and the passes that
    wait for one are woken first, so the other jobs run as before. A pass that failed raises here and wakes nothing:
    its delivery is handed on again by the next announcement or the timed pass, never in a loop without a pause.

    It begins the next pass itself as well while another settlement holds the figures of an organization that are
    behind a `repository` delivery (`BEHIND`): that pass settles them again. Every such try pauses between its
    attempts (`nextstore._written`), so this is no loop without a pause either, and it ends with the settlement that
    held the figures. For a settlement that failed it begins none: the timed pass tries it again.

    The timed pass is the safety net of the announcement, and what it alone hands on is logged (`WATCH`, `_lost`)."""
    announced = job_wakes(RELAY_JOB) - WATCH.begun
    told = announced != WATCH.seen  # a committed delivery was announced since the pass before began
    _lost(told)
    timed = WATCH.started and not told and not WATCH.own and not WATCH.owed
    WATCH.seen, WATCH.own, WATCH.started = announced, False, True
    # a pass that fails leaves its delivery to the next pass: what began this one holds for that one too
    WATCH.owed = not timed
    handed: list[int] = []
    busy: list[bool] = []
    try:
        full = drain(context, handed=handed, busy=busy) >= PASS_LIMIT
    finally:  # also of a pass a later step failed: its earlier deliveries are handed on
        WATCH.late = handed if timed else []
    # another relay held the delivery this pass was begun for: when that one rolls back, a later pass hands it on,
    # and what began this pass holds for that one, as after a failure
    WATCH.owed = bool(busy) and not timed
    if full or any(BEHIND.values()):
        WATCH.begun += 1
        WATCH.own = True
        wake_job(RELAY_JOB)


LOST = (
    "webhooks.relay seq=%d handed on by the timed pass: no announcement of a committed delivery woke the relay"
    " (a defect of the event path)"
)
"""The log line of a delivery only the timed pass handed on (`_lost`)."""


@dataclass
class _Watch:
    """What the job knows of how its passes began, in the process alone. The runner counts the wakes of the job
    (`agent_hub.jobs.wakes`): those of an announced delivery (`agent_hub.stream.service`, also after a gap of the
    channel) and those of the job itself."""

    started: bool = False
    """Whether a pass of this process ran. Its first pass hands on what was stored while no process listened, which
    no announcement of this process could have told: a start of the hub, no lost event."""
    begun: int = 0
    """The passes the job began itself (`run_job`: after a full pass, or for figures that are behind)."""
    own: bool = False
    """Whether the job itself began the pass that comes next."""
    owed: bool = False
    """Whether the pass before failed, or ended because another relay was at work (`BUSY`), and was no timed one: an
    announcement, the job itself or the start of the process began it, and the delivery it did not hand on was
    announced all the same. The pass that hands it on, whenever the timer begins it, is no timed one either; it stays
    so over every pass that fails or finds the other relay at work again. A timed pass that fails or ends so leaves the
    next one timed."""
    seen: int = 0
    """The announcements before the newest pass began: one that came while that pass ran counts for it and for the
    next one too, since the pass may have read before the delivery was committed."""
    late: list[int] = field(default_factory=list)
    """The deliveries (`seq`) the newest pass handed on, when the timer alone began it: no announcement since the pass
    before, and not begun by the job itself. They are judged when the next pass begins (`_lost`)."""


WATCH = _Watch()


def _lost(told: bool) -> int:
    """Log every delivery the timed pass before handed on without an announcement (`WATCH.late`), each as a defect of
    the event path; how many. `told`: an announcement came since that pass began. Then the delivery arrived within the
    same instant as its announcement, which was on its way while the timed pass read: no event was lost, and nothing
    is logged. The announcement names no delivery, so one of a later delivery within that second counts the same; the
    judgement never names a delivery whose announcement came.

    Nothing is logged of a pass an announcement began, of one the job began itself (the rest of a full pass, figures
    that are behind), of the first pass of the process and of the pass that follows a failed one of these
    (`_Watch.owed`). By the delivery's `seq`, never by a repository's
    name."""
    late, WATCH.late = WATCH.late, []
    if told:
        return 0
    for seq in late:
        LOG.warning(LOST, seq)
    return len(late)
