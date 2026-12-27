"""How long prompts wait for their delivery on each device (the order of 2026-12-26: a saturated runner gets no new
sessions while others are free).

On 2026-12-26 one device served 128 sessions with a runner process at its limit of one core: a session that was ready
got its first prompt after 4 minutes 38 seconds, while the same prompt on a free device took under 5 seconds. The load
score of the device was 57, because the machine itself was free, so the placement gave it 36 further sessions. No figure
a device reports shows this; the hub sees it itself, from its own rows, without asking the device.

**What waits.** A prompt waits for a session on a connected device (heartbeat within the online window) that could take
it now, since the later of the session's state and the prompt's arrival at the hub (`watchdog.delivering_since`):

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
suspended for model quota whose wait was lifted while its organization's credit is used up (`watchdog.QUOTA_PAUSED`, as
the watchdog judges it: the reason outlives the wait), one held back for a move (`prompts.HELD_FOR_MOVE`) and an
interrupted one.

**When.** The job `scheduler.delivery` measures every `INTERVAL_SECONDS` (`measure`) and keeps the result in the hub
process (`STATE`, one process serves the hub; nothing is stored, like `agent_hub.health.restarts.STATE`), so a placement
reads it without a statement. A result older than `FRESH_SECONDS` says nothing: every device then counts as not
delayed, as before the first measurement.

**Two consequences:**

1. **A delayed device takes no new work while another one can** (`agent_hub.scheduler.core`, point 9, reason
   `delayed(<n>)`): `DELAYED_THRESHOLD` or more prompts wait there longer than `SLOW_SECONDS`. One session whose agent
   hangs is no delay of the runner, so it never takes the device out. The device takes work again by itself with the
   first measurement after its queue shrank. A device that is the only one is never stopped by it.
2. **An alarm** (`lines`): the hub's textfile names per device how many prompts wait longer than `SLOW_SECONDS` and how
   long the oldest of them waits, on which the alert rule `agent-hub-device-prompts-late` fires. The textfile is
   written once a minute and the rule needs two minutes, so it names the largest figures of the last `ALARM_SECONDS`
   (`State.worst`): a delay between two writes is not lost.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import psycopg

from agent_hub.sessions.derive import INTERRUPTED_SQL

Connection = psycopg.Connection[Any]
INTERVAL_SECONDS = 15.0
"""The interval of the job, one heartbeat interval as the scheduler's sweep."""
SLOW_SECONDS = 10
"""A prompt that waits longer than this counts: a free device delivers in under 5 seconds (2026-12-26)."""
DELAYED_THRESHOLD = 3
"""Prompts waiting longer than `SLOW_SECONDS` from which a device takes no new work while another device can."""
FRESH_SECONDS = 45
"""How long a measurement counts for the placement: three intervals of the job."""
ALARM_SECONDS = 240
"""How long a measurement counts for the alarm: four writes of the textfile, whose rule fires after two minutes."""
READY_SQL = (
    "SELECT s.device_id::text, s.id::text, s.depth, s.state, n.received_at,"
    " CASE WHEN {paused} THEN s.org_id::text END FROM hub.device_presence p"
    " JOIN hub.session s ON s.device_id = p.device_id AND s.state NOT IN ('stopped', 'failed')"
    " CROSS JOIN LATERAL (SELECT t.received_at FROM hub.session_transition t WHERE t.session_id = s.id"
    " ORDER BY t.seq DESC LIMIT 1) n"
    " WHERE p.disconnected_at IS NULL AND p.last_heartbeat_at > %(after)s"
    " AND (s.state = 'prompt_delivering' OR (s.state IN ('idle', 'suspended') AND s.depth = 0))"
    " AND NOT {holds} AND NOT {waits} AND NOT {moving} AND NOT {interrupted}"
    " AND n.received_at < %(slow)s ORDER BY s.device_id, s.id"
)
"""The sessions of the connected devices that could take a prompt now and have been able to for longer than
`SLOW_SECONDS` (module docstring): device, session, depth, state, since when, and the organization of one
suspended for model quota, whose credit `measure` still has to ask. Its cost follows the live sessions (the
partial index `session_device_open`, the primary key of `hub.session_transition`), never the history."""


@dataclass(frozen=True)
class Waits:
    """The prompts of one device that wait longer than `SLOW_SECONDS`: how many, and how long the oldest one waits."""

    count: int
    oldest_seconds: float


@dataclass(frozen=True)
class Measured:
    """One measurement: the hub's time and the devices with a prompt that waits too long."""

    at: datetime
    waits: Mapping[str, Waits]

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
        """Per device the largest count and the longest wait measured within the last `ALARM_SECONDS` (the alarm)."""
        found: dict[str, Waits] = {}
        for item in self._recent:
            if item.at < now - timedelta(seconds=ALARM_SECONDS):
                continue
            for device, waits in item.waits.items():
                before = found.get(device, waits)
                oldest = max(before.oldest_seconds, waits.oldest_seconds)
                found[device] = Waits(max(before.count, waits.count), oldest)
        return found

    def counts(self, now: datetime) -> dict[str, int]:
        """How many prompts wait too long per device (`Candidate.prompts_waiting`)."""
        return {device: found.count for device, found in self.waits(now).items()}


STATE = State()
"""The measurement the placement and the textfile read."""


def _pending(connection: Connection, mains: Mapping[str, Sequence[str]]) -> dict[str, datetime]:
    """When the hub received the oldest undelivered prompt of each main session of `mains` (sessions by device); a
    session without one is missing. Read per device, as `GET /v1/device/state` reads it, so each statement stays within
    100 ms (ADR-1191) however many devices are connected."""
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

    query = READY_SQL.format(
        holds=watchdog.HOLDS_SQL.replace("%s", "%(holding)s"),
        waits=watchdog.ORDER_WAITS,
        paused=watchdog.QUOTA_PAUSED,
        moving=prompts.HELD_FOR_MOVE,
        interrupted=INTERRUPTED_SQL,
    )
    slow = now - timedelta(seconds=SLOW_SECONDS)
    rows = connection.execute(
        query, {"after": online_after, "slow": slow, "holding": list(watchdog.HOLDING_REASONS)}
    ).fetchall()
    mains: dict[str, list[str]] = {}
    for device, session, depth, _state, _since, _paused in rows:
        if depth == 0:
            mains.setdefault(device, []).append(session)
    pending = _pending(connection, mains)
    paused = sorted({org for _device, session, _depth, _state, _since, org in rows if org and session in pending})
    unpaid = credit.exhausted_orgs(connection, paused, now) if paused else {}
    begins: dict[str, list[datetime]] = {}
    for device, session, depth, state, since, org in rows:
        waited = pending.get(session)
        if depth == 0 and (waited is None or watchdog.at_terminal(state, depth, waited)):
            continue
        if org and unpaid.get(org):
            continue
        began = watchdog.delivering_since(since, waited)
        if began < slow:
            begins.setdefault(device, []).append(began)
    return {device: Waits(len(found), round((now - min(found)).total_seconds(), 3)) for device, found in begins.items()}


def lines(found: Mapping[str, Waits]) -> list[str]:
    """The two series of the hub's textfile per device (`State.worst`); a device without a late prompt has no line, so
    its series ends `ALARM_SECONDS` after the prompts arrived."""
    listed = sorted(found.items())
    return [
        "# HELP agent_hub_device_prompts_waiting Most prompts that waited too long at once.",
        "# TYPE agent_hub_device_prompts_waiting gauge",
        *(f'agent_hub_device_prompts_waiting{{device="{device}"}} {waits.count}' for device, waits in listed),
        "# HELP agent_hub_device_prompt_wait_seconds How long the oldest of them waited.",
        "# TYPE agent_hub_device_prompt_wait_seconds gauge",
        *(
            f'agent_hub_device_prompt_wait_seconds{{device="{device}"}} {waits.oldest_seconds}'
            for device, waits in listed
        ),
    ]
