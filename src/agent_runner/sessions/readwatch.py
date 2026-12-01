"""Alarm of slow platform calls of a session (HOT-46).

A session waits for every forwarded call it journals - its reads (`platform.query`), its work VM and browser calls
(`workvm.call`), its operation requests (`operation.request`) and the relays of an orchestrator (`hub.relay`): the
guest gives up after the tool's wait (10 s plus `wait_seconds` for a read, 20 s for an operation) and the session
sees `timeout` or a `pending` that is no longer true. `ReadWatch` (one per daemon, `watch_for(holder)`) measures two
things and raises the alarm when either is above `ALARM_S`:

- **pickup** (`picked`): the age of the guest's record when the runner takes it, from the record's `ts` (the guest's
  clock at the call) to the runner's wall clock - the time the call waited before anything of the runner looked at it;
- **answer** (`answered`): from the record's `ts` to the answer of a read, less the `wait_seconds` the session asked
  the runner to wait (a read that waits as asked is not slow).

The alarm is the fact line `runner.alert read_slow session_id=<id> kind=<record kind> stage=<pickup|answer>
seconds=<s>` for every slow call, the counter `slow` (metric `agent_runner_device_reads_slow_total`, Grafana rule
`agent-runner-reads-slow`) and, at most once per session in `REPEAT_S`, the outbox audit `runner.alert` `{alert:
"read_slow", value: <whole seconds>}` with the session as target. The audit is written in the background on the read
lane, so the measured call never waits for it. A record time that is not a contract time, or lies in the future of the
runner's clock, counts as 0 s.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

ALARM_S = 30.0
REPEAT_S = 600.0
ALERT = "read_slow"
MEMORY = 4096
"""Sessions whose last audit time is kept (the oldest is forgotten first)."""
ATTRIBUTE = "read_watch"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%f%z"


def age(ts: str, wall: float) -> float:
    """Seconds from the record time `ts` (contracts `time`) to `wall`; 0 for a malformed or future time."""
    try:
        at = datetime.strptime(ts.replace("Z", "+0000"), TIME_FORMAT).timestamp()
    except ValueError:
        return 0.0
    return max(0.0, wall - at)


class ReadWatch:
    """The slow calls of one daemon (module docstring)."""

    def __init__(self) -> None:
        self.slow = 0
        self.audited: dict[str, float] = {}
        self.tasks: set[asyncio.Task[None]] = set()

    def picked(self, env: Any, session: Any, *, kind: str, ts: str) -> None:
        """A forwarded call of `session` (record `kind`, time `ts`) was taken by the runner now."""
        self._observe(env, session, kind=kind, stage="pickup", seconds=age(ts, env.wall()))

    def answered(self, env: Any, session: Any, *, kind: str, ts: str, waited: float) -> None:
        """A forwarded read was answered now; `waited` is the wait the session asked for."""
        self._observe(env, session, kind=kind, stage="answer", seconds=age(ts, env.wall()) - waited)

    def _observe(self, env: Any, session: Any, *, kind: str, stage: str, seconds: float) -> None:
        if seconds <= ALARM_S:
            return
        self.slow += 1
        env.log(f"runner.alert {ALERT} session_id={session.id} kind={kind} stage={stage} seconds={seconds:.1f}")
        now = env.clock()
        last = self.audited.get(session.id)
        if last is not None and now - last < REPEAT_S:
            return
        self.audited.pop(session.id, None)
        self.audited[session.id] = now
        while len(self.audited) > MEMORY:
            del self.audited[next(iter(self.audited))]
        task = asyncio.ensure_future(self._audit(env, session, int(seconds)))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    @staticmethod
    async def _audit(env: Any, session: Any, seconds: int) -> None:
        alert = {
            "action": "runner.alert",
            "result": "failed",
            "task_id": session.task_id,
            "session_id": session.id,
            "target_kind": "session",
            "target_id": session.id,
            "detail": {"alert": ALERT, "value": seconds},
        }
        try:
            async with env.read_transaction() as conn:
                await env.outbox.enqueue(conn, "audit", alert)
        except Exception as exc:  # the fact line of the alarm stays
            env.log(f"runner.alert {ALERT}_unrecorded session_id={session.id} error={type(exc).__name__}")


def watch_for(env: Any) -> ReadWatch:
    """The daemon's `ReadWatch`, kept on the daemon context of a session environment (on the environment without
    one)."""
    context = getattr(env, "context", None)
    holder = context if context is not None else env
    found = getattr(holder, ATTRIBUTE, None)
    if isinstance(found, ReadWatch):
        return found
    watch = ReadWatch()
    setattr(holder, ATTRIBUTE, watch)
    return watch
