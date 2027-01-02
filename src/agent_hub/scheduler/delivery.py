"""How long prompts wait for their delivery on each device (the order of 2026-12-26: a saturated runner gets no new
sessions while others are free).

On 2026-12-26 one device served 128 sessions with a runner process at its limit of one core: a session that was ready
got its first prompt after 4 minutes 38 seconds, while the same prompt on a free device took under 5 seconds. The load
score of the device was 57, because the machine itself was free, so the placement gave it 36 further sessions. No figure
a device reports shows this; the hub sees it itself, from its own rows, without asking the device.

**What waits.** A prompt waits for a session on a connected device (heartbeat within the online window) that could take
it now, since the later of the session's state and the prompt's arrival at the hub (`watchdog.delivering_since`), and
not before its device connected, a hold of the session ended or its mark for a move was answered (`_BEGAN`):

- a session in `prompt_delivering`: its start is done and its first prompt is on its way. A main session needs a prompt
  of the queue that is still undelivered (`agent_hub.sessions.prompts.routing_of`); one that started without a first
  prompt waits at its terminal for a person and does not count (`watchdog.at_terminal`). A child always has its first
  instruction;
- an `idle` or `suspended` main session with an undelivered prompt of the queue: the runner delivers it, or begins the
  resume, at once. The one exception it does not report: a suspended session that may not leave its own full VM waits
  there for room (`agent_runner.prompts.resume`). It counts as well, since its prompt waits on that device all the same,
  and the runner's log names the full VM.

Not counted: a `working` session (its next prompt waits for the end of the turn, on purpose), a `resuming` one (the
runner took the prompt up, its VM starts), one that holds its prompts on purpose, in whatever state (credit, budget,
model quota: `watchdog.HOLDS_SQL`; an access order that waits, also an urgency hold: `watchdog.ORDER_WAITS`), one
suspended for model quota whose wait was lifted while its organization's credit is used up (`_paused_sql`: the reason
outlives the wait, and only a session that costs credit waits for it), one held back for a move
(`prompts.HELD_FOR_MOVE`) and an interrupted one.

**Reports that run behind.** A session whose start the hub has not heard of yet waits for no prompt, so the rows above
miss a device whose reports reach the hub late: on 2027-01-01 such reports were 1 to 2 hours old, many starts stood in
`requested` and `vm_ready`, and the placement kept choosing the devices they were on. Such a start really waits, since
the device creates the session in its VM only once the hub took the report of the VM. The hub sees the delay in the
newest transition of the device's open sessions: its hub time less its device time
(`agent_hub.failover.watchdog.report_lag`). `behind` names every connected device whose reports run more than
`BEHIND_SECONDS` behind.

**Reports that do not come at all.** That delay is known only from a report that came. A device whose outbox stands
still has none within 20 minutes, and would count as on time just then. Its heartbeat does not pass the outbox and
names the state of every open session: one it names further on than the hub reads proves a report the device wrote
and the hub does not hold (`watchdog.unheard`). The job keeps when it first saw that, and the time since then is a
delay the report has at least; the larger of the two delays counts. A device that has nothing to report names its
sessions as the hub reads them, so its silence is no delay. Neither is a report the hub refused: a later sample of the
device came through the same outbox (`watchdog.Unheard.waits`); when the outbox stands still after such a sample, the
time counts from the first heartbeat after it that names the session further on. A new hub process begins to look
anew, from what the heartbeats hold then: the newest frame that names a session further on, or the last one that named
it `working`, which may be up to two hours old. So it finds such a device `BEHIND_SECONDS` after its first measurement
at the latest, and at once where the last frame that named a session `working` is that old and the hub holds no
report since. A device a measurement does not find connected keeps its count for the next one that does
(`watchdog.UNHEARD_KEPT_SECONDS`), and counts for nothing meanwhile. Such a device is never left out for it: like
every delayed one it comes last, and takes the work when no other device can.

**When.** The job `scheduler.delivery` measures every `INTERVAL_SECONDS` (`measure`, `behind`) and keeps the result in
the hub process (`STATE`, one process serves the hub; nothing is stored, like `agent_hub.health.restarts.STATE`), so a
placement reads it without a statement. A result older than `FRESH_SECONDS` says nothing: every device then counts as
not delayed, as before the first measurement.

**Two consequences:**

1. **A delayed device takes no new work while another one can** (`agent_hub.scheduler.core`, point 9, reason
   `delayed(<n>)`): `DELAYED_THRESHOLD` or more prompts wait there longer than `SLOW_SECONDS`. One session whose agent
   hangs is no delay of the runner, so it never takes the device out. The same holds for a device whose reports run
   behind (`behind`, reason `behind(<seconds>s)`). The device takes work again by itself with the first measurement
   after its queue shrank and its reports are on time. A device that is the only one is never stopped by it.
2. **An alarm** (`lines`): the hub's textfile names per device how many prompts wait longer than `SLOW_SECONDS` and how
   long the oldest of them waits, on which the alert rule `agent-hub-device-prompts-late` fires. The textfile is
   written once a minute and the rule needs two minutes, so it names the largest figures of the last `ALARM_SECONDS`
   (`State.worst`): a delay between two writes is not lost. It also counts the prompts that waited longer than
   `SLOW_SECONDS` and were taken up between two measurements (`delivered`), also when their session ended or was
   paused right after (each step keeps since when its session could have taken the prompt, `READY_SINCE_SQL`); the
   placement does not, since nothing waits
   for them any more.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import psycopg

from agent_hub.sessions.derive import INTERRUPTED_SQL

if TYPE_CHECKING:
    from agent_hub.failover import watchdog
    from agent_hub.sessions import prompts

Connection = psycopg.Connection[Any]
NONE_UNHEARD: Mapping[str, watchdog.Unheard] = MappingProxyType({})
"""No report is missing (`behind`)."""
INTERVAL_SECONDS = 15.0
"""The interval of the job, one heartbeat interval as the scheduler's sweep."""
SLOW_SECONDS = 10
"""A prompt that waits longer than this counts: a free device delivers in under 5 seconds (2026-12-26)."""
DELAYED_THRESHOLD = 3
"""Prompts waiting longer than `SLOW_SECONDS` from which a device takes no new work while another device can."""
BEHIND_SECONDS = 300
"""How far the reports of a device may run behind before it takes no new work while another device can: above the 136
seconds in which nine of ten starts of the slowest devices had their VM on 2027-01-01, so a short burst of reports
takes no device out."""
FRESH_SECONDS = 45
"""How long a measurement counts for the placement: three intervals of the job."""
ALARM_SECONDS = 240
"""How long a measurement counts for the alarm: four writes of the textfile, whose rule fires after two minutes."""
OVERLAP_SECONDS = 5
"""How far `delivered` reads back behind the last measurement: a transition received before it may commit after it."""
CHARGED_SQL = (
    "(COALESCE(s.model_access, '') = 'platform'"
    " OR EXISTS (SELECT 1 FROM hub.device d WHERE d.id = s.device_id AND d.kind = 'platform'))"
)
"""SQL over `hub.session s`: the session costs the credit of its organization, so used up credit holds it - every one
on a platform device, and one with platform access on an organization's own (the runner's rule,
`agent_runner.billing.pause.charged`)."""
_PAID_SINCE = "CASE WHEN {paused} THEN (SELECT {refilled} FROM hub.credit_account a WHERE a.org_id = s.org_id) END"
"""SQL over `hub.session s`: when the used up credit of its organization was last filled up again, for a session
suspended for model quota that waits for that as well (`_paused_sql`). The account keeps that time from the
moment of the change (`billing.credit`, `refilled_sql`), whoever changed the balance; the history of the credits cannot
tell it (Reviews 2 of #3290)."""
_BEGAN = (
    "GREATEST(n.received_at, p.connected_at, s.wait_at, s.release_closed_at,"
    " (SELECT o.decided_at FROM hub.session_access o WHERE o.session_id = s.id),"
    f" {_PAID_SINCE})"
)
"""SQL over `hub.session s`, its newest transition `n` and `hub.device_presence p`: since when the session could take a
prompt - the latest of its state, the connection of its device, the last change of its wait, its access order, the end
of its mark for a move and the end of its used up credit. None of these times is a delay of the runner."""
READY_SQL = (
    f"SELECT s.device_id::text, s.id::text, s.depth, s.state, {_BEGAN} FROM hub.device_presence p"
    " JOIN hub.session s ON s.device_id = p.device_id AND s.state NOT IN ('stopped', 'failed')"
    " CROSS JOIN LATERAL (SELECT t.received_at FROM hub.session_transition t WHERE t.session_id = s.id"
    " ORDER BY t.seq DESC LIMIT 1) n"
    " WHERE p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s"
    " AND (s.state = 'prompt_delivering' OR (s.state IN ('idle', 'suspended') AND s.depth = 0))"
    " AND NOT {holds} AND NOT {waits} AND NOT {moving} AND NOT {interrupted} AND NOT ({paused} AND {unpaid})"
    f" AND {_BEGAN} < %(slow)s ORDER BY s.device_id, s.id"
)
"""The sessions of the connected devices that could take a prompt now and have been able to for longer than
`SLOW_SECONDS` (module docstring): device, session, depth, state and since when. The credit and when it was filled
up are read in this one statement, so a credit that comes meanwhile is either not there yet or bounds the wait
(Review 2 of #3481). Its cost follows the live sessions (the
partial index `session_device_open`, the primary key of `hub.session_transition`), never the history."""
READY_SINCE_SQL = (
    "CASE WHEN k.state IN ('working', 'resuming') AND {counted}"
    " AND (s.state = 'prompt_delivering' OR (s.state IN ('idle', 'suspended') AND s.depth = 0))"
    " AND NOT {holds} AND NOT {waits} AND NOT {moving} AND NOT {interrupted}"
    " AND NOT ({paused} AND {unpaid}) THEN GREATEST("
    "(SELECT y.received_at FROM hub.session_transition y WHERE y.session_id = s.id ORDER BY y.seq DESC LIMIT 1),"
    " s.wait_at, s.release_closed_at,"
    " (SELECT o.decided_at FROM hub.session_access o WHERE o.session_id = s.id),"
    " (SELECT p.connected_at FROM hub.device_presence p WHERE p.device_id = s.device_id),"
    f" {_PAID_SINCE}) END"
)
"""SQL over a step `k` (`state`, `reason`) and the row `s` of its session as it was before it: since when the session
could have taken the prompt with which this step may begin (`hub.session_transition.ready_since`), NULL for a step that
begins with none: another state, a turn no prompt began (`prompts.UNCOUNTED_TURNS`), a session that held its prompts
until then, one suspended for model quota that costs credit also while that of its organization is used up at the
step (a monitor run wakes it all the same).
The hub stores it with the step (`agent_hub.sessions.transitions`), since the step or a later one overwrites
what it is made of: a session that ends or is paused again takes the end of its last hold with it (Review 2 of
#3212)."""
TAKEN_SQL = (
    "SELECT s.device_id::text, s.id::text, s.depth, t.state, t.received_at, t.ready_since"
    " FROM hub.session_transition t JOIN hub.session s ON s.id = t.session_id"
    " JOIN hub.device_presence p ON p.device_id = s.device_id"
    " WHERE t.ready_since IS NOT NULL AND t.received_at > %(since)s AND t.received_at - t.ready_since > %(late)s"
    " AND p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s"
    " ORDER BY s.device_id, s.id, t.seq DESC"
)
"""The steps since `since` with which a session of a connected device may have taken a prompt up (`working`, or
`resuming` for one in a stopped VM) after it could have for longer than `SLOW_SECONDS`, also of a session that ended
since: device, session, depth, the step's state and time, and since when it could have been. Whether a step of a main
session took a prompt says `_taken_up`. Its cost follows the steps of these seconds, never the sessions nor their
history (the partial index `session_transition_ready`)."""


def ready_since_sql() -> str:
    """`READY_SINCE_SQL` with its conditions, those of `READY_SQL`."""
    from agent_hub.billing import credit  # noqa: PLC0415 - as in `measure`

    return _ready_since_sql(credit.start_micro())


@functools.cache
def _ready_since_sql(start: int) -> str:
    from agent_hub.billing import credit  # noqa: PLC0415 - as in `measure`
    from agent_hub.failover import watchdog  # noqa: PLC0415 - the failover area imports the scheduler
    from agent_hub.sessions import prompts  # noqa: PLC0415 - the sessions area imports the scheduler

    return READY_SINCE_SQL.format(
        counted=f"NOT COALESCE(k.reason, '') = ANY({_array(prompts.UNCOUNTED_TURNS)})",
        holds=watchdog.HOLDS_SQL.replace("%s", _array(watchdog.HOLDING_REASONS)),
        waits=watchdog.ORDER_WAITS,
        moving=prompts.HELD_FOR_MOVE,
        interrupted=INTERRUPTED_SQL,
        paused=_paused_sql(),
        unpaid=credit.exhausted_sql("s.org_id", "k.received_at", start),
        refilled=credit.refilled_sql(start),
    )


def _paused_sql() -> str:
    """SQL over `hub.session s`: suspended for model quota and held by used up credit as well, never NULL - a session
    suspended for want of prompts has no reason (Review 1 of #3481)."""
    from agent_hub.failover import watchdog  # noqa: PLC0415 - the failover area imports the scheduler

    return f"(COALESCE({watchdog.QUOTA_PAUSED}, false) AND {CHARGED_SQL})"


def _array(words: Sequence[str]) -> str:
    """The words of the platform's own closed lists as an SQL array."""
    return "ARRAY[" + ", ".join(f"'{word}'" for word in words) + "]"


@dataclass(frozen=True)
class Waits:
    """The prompts of one device that wait longer than `SLOW_SECONDS`: how many, and how long the oldest one waits."""

    count: int
    oldest_seconds: float


@dataclass(frozen=True)
class Measured:
    """One measurement: the hub's time, the devices with a prompt that waits too long, those where one was delivered
    too late since the measurement before (`delivered`, for the alarm alone), the seconds the reports of a device run
    behind (`behind`, for the placement alone), and the reports the devices owe the hub, by session (`unheard`, for the
    next measurement)."""

    at: datetime
    waits: Mapping[str, Waits]
    delivered: Mapping[str, Waits] = field(default_factory=dict)
    behind: Mapping[str, float] = field(default_factory=dict)
    unheard: Mapping[str, watchdog.Unheard] = field(default_factory=dict)

    def fresh(self, now: datetime) -> bool:
        """The measurement still counts at `now` (`FRESH_SECONDS`)."""
        return now - self.at <= timedelta(seconds=FRESH_SECONDS)


class State:
    """The measurements of this hub process within `ALARM_SECONDS` (module docstring, "When")."""

    def __init__(self) -> None:
        self._recent: tuple[Measured, ...] = ()

    def keep(self, found: Measured | None) -> None:
        """Add the newest measurement (None forgets all). The tuple is replaced as one object, so a reader on another
        thread sees the old one or the new one."""
        since = None if found is None else found.at - timedelta(seconds=ALARM_SECONDS)
        kept = () if since is None else tuple(item for item in self._recent if item.at >= since)
        self._recent = () if found is None else (*kept, found)

    def waits(self, now: datetime) -> Mapping[str, Waits]:
        """The waits per device while the newest measurement is fresh, else none."""
        recent = self._recent
        return recent[-1].waits if recent and recent[-1].fresh(now) else {}

    def worst(self, now: datetime) -> dict[str, Waits]:
        """Per device the largest count and the longest wait measured within the last `ALARM_SECONDS` (the alarm); the
        count of one measurement holds the prompts that waited and those delivered late since the one before."""
        found: dict[str, Waits] = {}
        for item in self._recent:
            if item.at < now - timedelta(seconds=ALARM_SECONDS):
                continue
            for device in {**item.waits, **item.delivered}:
                late = [waits for waits in (item.waits.get(device), item.delivered.get(device)) if waits is not None]
                before = found.get(device, late[0])
                oldest = max(before.oldest_seconds, *(waits.oldest_seconds for waits in late))
                found[device] = Waits(max(before.count, sum(waits.count for waits in late)), oldest)
        return found

    def since(self, now: datetime) -> datetime:
        """From when on a measurement at `now` reads the late deliveries: the last measurement less `OVERLAP_SECONDS`,
        at most `ALARM_SECONDS` back; in a new process one interval back."""
        recent = self._recent
        last = recent[-1].at if recent else now - timedelta(seconds=INTERVAL_SECONDS)
        return max(last - timedelta(seconds=OVERLAP_SECONDS), now - timedelta(seconds=ALARM_SECONDS))

    def counts(self, now: datetime) -> dict[str, int]:
        """How many prompts wait too long per device (`Candidate.prompts_waiting`)."""
        return {device: found.count for device, found in self.waits(now).items()}

    def behind(self, now: datetime) -> Mapping[str, float]:
        """How many seconds the reports of each device run behind (`Candidate.reports_behind`) while the newest
        measurement is fresh, else none."""
        recent = self._recent
        return recent[-1].behind if recent and recent[-1].fresh(now) else {}

    def unheard(self) -> Mapping[str, watchdog.Unheard]:
        """The reports the devices owed the hub at the newest measurement, however old: since when a report is missing
        stays true until it comes (`watchdog.unheard`)."""
        recent = self._recent
        return recent[-1].unheard if recent else {}


STATE = State()
"""The measurement the placement and the textfile read."""


def _pending(connection: Connection, mains: Mapping[str, Sequence[str]]) -> dict[str, datetime]:
    """When the hub received the oldest undelivered prompt of each main session of `mains` (sessions by device); a
    session without one is missing. Read per device, as `GET /v1/device/state` reads it, so each statement stays within
    its maximum (ADR-1191) however many devices are connected."""
    from agent_hub.sessions import prompts  # noqa: PLC0415 - the sessions area imports the scheduler

    return {
        session: routed.pending[0].received_at
        for sessions in mains.values()
        for session, routed in prompts.routing_of(connection, sessions).items()
        if routed.pending and session in sessions
    }


def measure(connection: Connection, now: datetime, online_after: datetime) -> dict[str, Waits]:
    """The devices on which prompts wait longer than `SLOW_SECONDS` at the hub's time `now` (module docstring);
    `online_after`: a device counts as connected with a heartbeat after it (`agent_hub.scheduler.load.online_after`)."""
    from agent_hub.billing import credit  # noqa: PLC0415 - as below
    from agent_hub.failover import watchdog  # noqa: PLC0415 - the failover area imports the scheduler
    from agent_hub.sessions import prompts  # noqa: PLC0415 - as above

    start = credit.start_micro()
    query = READY_SQL.format(
        holds=watchdog.HOLDS_SQL.replace("%s", "%(holding)s"),
        waits=watchdog.ORDER_WAITS,
        paused=_paused_sql(),
        unpaid=credit.exhausted_sql("s.org_id", "%(now)s", start),
        refilled=credit.refilled_sql(start),
        moving=prompts.HELD_FOR_MOVE,
        interrupted=INTERRUPTED_SQL,
    )
    slow = now - timedelta(seconds=SLOW_SECONDS)
    rows = connection.execute(
        query, {"now": now, "after": online_after, "slow": slow, "holding": list(watchdog.HOLDING_REASONS)}
    ).fetchall()
    mains: dict[str, list[str]] = {}
    for device, session, depth, _state, _since in rows:
        if depth == 0:
            mains.setdefault(device, []).append(session)
    pending = _pending(connection, mains)
    begins: dict[str, list[datetime]] = {}
    for device, session, depth, state, since in rows:
        waited = pending.get(session)
        if depth == 0 and (waited is None or watchdog.at_terminal(state, depth, waited)):
            continue
        began = watchdog.delivering_since(since, waited)
        if began < slow:
            begins.setdefault(device, []).append(began)
    return {device: Waits(len(found), round((now - min(found)).total_seconds(), 3)) for device, found in begins.items()}


def behind(
    connection: Connection,
    now: datetime,
    online_after: datetime,
    unheard: Mapping[str, watchdog.Unheard] = NONE_UNHEARD,
) -> dict[str, float]:
    """The connected devices whose reports run more than `BEHIND_SECONDS` behind at the hub's time `now`, each with the
    seconds: the larger of the delay of its newest report (`watchdog.report_lags`) and of the time a report of `unheard`
    is missing (`watchdog.unheard_lags`), both capped there."""
    from agent_hub.failover import watchdog  # noqa: PLC0415 - the failover area imports the scheduler

    lags = watchdog.report_lags(connection, now, online_after)
    for device, missing in watchdog.unheard_lags(unheard, now).items():
        lags[device] = max(lags.get(device, missing), missing)
    return {device: lag.total_seconds() for device, lag in lags.items() if lag.total_seconds() > BEHIND_SECONDS}


def _taken_up(queue: prompts.Routed, state: str, at: datetime) -> prompts.Prompt | None:
    """The prompt of the queue the step `state` at `at` took up, None for a step that took none: a turn that began
    without one, or a stopped VM that started for a wake alone. A `working` step took the prompt it delivered
    (`Routed.steps`); a `resuming` one the oldest that had arrived and was not delivered yet, since its turn begins only
    once the VM runs."""
    from agent_hub.sessions.prompts import STEP_SKEW  # noqa: PLC0415 - the sessions area imports the scheduler

    steps = list(zip(queue.delivered, queue.steps, strict=True))
    if state == "working":
        return next((prompt for prompt, step in steps if step == at), None)
    waiting = [*(prompt for prompt, step in steps if step is not None and step >= at), *queue.pending]
    return next((prompt for prompt in waiting if prompt.received_at <= at + STEP_SKEW), None)


def delivered(connection: Connection, online_after: datetime, since: datetime) -> dict[str, Waits]:
    """The devices on which a prompt taken up since `since` had waited longer than `SLOW_SECONDS` (`TAKEN_SQL`), each
    session once with its longest wait. A step of a main session counts from the arrival of the prompt it took up at the
    earliest, and not at all when it took none (`_taken_up`)."""
    from agent_hub.failover import watchdog  # noqa: PLC0415 - the failover area imports the scheduler
    from agent_hub.sessions import prompts  # noqa: PLC0415 - the sessions area imports the scheduler

    late = timedelta(seconds=SLOW_SECONDS)
    rows = connection.execute(TAKEN_SQL, {"since": since, "after": online_after, "late": late}).fetchall()
    mains: dict[str, set[str]] = {}
    for device, session, depth, *_rest in rows:
        if depth == 0:
            mains.setdefault(device, set()).add(session)
    routed: dict[str, prompts.Routed] = {}
    for sessions in mains.values():  # per device, as `_pending`
        routed.update(prompts.routing_of(connection, sorted(sessions)))
    waited: dict[str, dict[str, float]] = {}
    for device, session, depth, state, taken, began in rows:
        arrived = None
        if depth == 0:
            queue = routed.get(session)
            prompt = None if queue is None else _taken_up(queue, state, taken)
            if prompt is None:
                continue
            arrived = prompt.received_at
        waits = taken - watchdog.delivering_since(began, arrived)
        if waits > late:
            found = waited.setdefault(device, {})
            found[session] = max(found.get(session, 0.0), waits.total_seconds())
    return {device: Waits(len(found), round(max(found.values()), 3)) for device, found in waited.items()}


def lines(found: Mapping[str, Waits]) -> list[str]:
    """The two series of the hub's textfile per device (`State.worst`); a device without a late prompt has no line, so
    its series ends `ALARM_SECONDS` after the prompts arrived."""
    listed = sorted(found.items())
    return [
        "# HELP agent_hub_device_prompts_waiting Most prompts that waited too long at once, delivered late ones too.",
        "# TYPE agent_hub_device_prompts_waiting gauge",
        *(f'agent_hub_device_prompts_waiting{{device="{device}"}} {waits.count}' for device, waits in listed),
        "# HELP agent_hub_device_prompt_wait_seconds How long the oldest of them waited.",
        "# TYPE agent_hub_device_prompt_wait_seconds gauge",
        *(
            f'agent_hub_device_prompt_wait_seconds{{device="{device}"}} {waits.oldest_seconds}'
            for device, waits in listed
        ),
    ]
