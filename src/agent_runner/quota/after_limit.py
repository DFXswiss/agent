"""The quota of a subscription access is read at once after the provider limited it (KOR-50, ADR-081 section 2;
KONZEPT E-73, ADR-818 sections 6 and 10).

**Measurement only.** The hub keeps the limits and decides where a session runs; this device measures until the
measuring moves to the hub (ADR-538 P2). After a `429` the hub wants the windows of that subscription now, not at
the next poll up to `POLL_S` later: a full window tells it until when the subscription is used up. So the read is
brought forward - and nothing else happens here: no access is marked, no session is moved, no order is touched. The
hub acts on the reading it is sent (`agent_hub.models.outbox.quota_read`).

`observe(env, status, key)` is called by the `usage` journal handler for every record of a session on a subscription
access (`key`: `operator:sub-<record ID>`, `key_of`) except one the gateway answered itself (`gateway_refusal`: its
`429` of the daily budget is no limit of the provider):

- a successful record (`2xx`) ends the repeats for the access;
- the access is the one that served this very request (`model.served.of_request`), for either agent program:
  a session may have moved to another subscription before its record comes here, so what it runs on now says nothing. A
  record whose subscription is not known changes nothing;
- a `429` starts `measure(context, key)` in a task of its own (never inside the journal's transaction).

`measure` asks the poller that measures the access on this device to read it now (`hasten`) and runs one round of
the task `quota` at once (`quota.tasks.Round`), so the read, its items (`quota`, with the need
and the account the polls report) and its log lines are those of the regular poll:

- the owner's own subscription: `subscription.SubscriptionPoller`, a further subscription the organization shares:
  `further.FurtherPoller`, one of the second program: `program_quota.ProgramQuotaPoller` - each only on the device the
  hub named for the owner (`quota_poll_owners`: the hub takes the `quota` item of that device alone).
  An access no poller of this device measures is not read here: its measuring device polls it;
- **limits of the read**: at most one per access per `CHECK_S`; never before the wait the usage endpoint demanded
  after its own `429` (`max(Retry-After, 300 s)`, kept by each poller) - a refused `hasten` reads nothing;
- **repeats**: Claude Code ends its turn after one refused request, so the next `429` may only come with the next
  prompt. A read the endpoint did not answer is therefore asked for again by `recheck` (every round of the task
  `quota`) once per `CHECK_S`, until a poller got an answer for the access (`settled`) or `REPEAT_S` passed since
  the first `429`.

Tokens stay inside the pollers. `end(context)` ends the running tasks, those of `after_login` as well, when the task
`quota` ends; `settle(context)` waits for them (tests).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Protocol

from agent_runner.model import limits

ATTRIBUTE = "quota_after_limit"
ROUND = "quota_round"
LIMITED = 429
CHECK_S = 60.0
"""At most one read per access in this time."""
REPEAT_S = limits.PROBE_S
"""An unanswered read is asked for again until this time passed since the first `429`."""
FURTHER = "sub-"


class Poller(Protocol):
    """What a quota poller offers for one access it measures (`name`: owner or record ID)."""

    def hasten(self, name: str, now: float) -> bool:
        """Make the access due now; False when the poller does not measure it or a wait of the endpoint holds."""

    def settled(self, name: str) -> float:
        """The time of the last read the endpoint answered (`-inf` without one)."""


@dataclass
class Watch:
    """Per daemon: the time each access was last asked for, the first `429` of each access whose read is not
    answered yet, and the running tasks."""

    asked_at: dict[str, float] = field(default_factory=dict)
    pending: dict[str, float] = field(default_factory=dict)
    tasks: set[asyncio.Task[None]] = field(default_factory=set)


def watch_for(context: Any) -> Watch:
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Watch):
        return found
    created = Watch()
    setattr(context, ATTRIBUTE, created)
    return created


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.quota {text}\n")
    context.log.flush()


def key_of(record: str | None) -> str | None:
    """The access key of the subscription record that served a request (`model.served.of_request`), None without one."""
    return None if record is None else limits.operator_key(FURTHER + record)


def observe(env: Any, status: object, key: str | None) -> None:
    """One `usage` record of a session on the access `key` (module docstring)."""
    context = env.context
    if context is None or key is None or isinstance(status, bool) or not isinstance(status, int):
        return
    if 200 <= status < 300:
        watch_for(context).pending.pop(key, None)
    elif status == LIMITED and key.startswith(limits.OPERATOR):
        schedule(context, measure(context, key))


def schedule(context: Any, work: Any) -> None:
    found = watch_for(context)
    task: asyncio.Task[None] = asyncio.ensure_future(work)
    found.tasks.add(task)

    def done(finished: asyncio.Task[None]) -> None:
        found.tasks.discard(finished)
        if not finished.cancelled() and finished.exception() is not None:
            _line(context, f"read_after_limit_failed error={type(finished.exception()).__name__}")

    task.add_done_callback(done)


async def end(context: Any) -> None:
    """Cancel the running tasks and wait for them: a round ends at once, unless its request for a renewal is under way,
    which is carried to its end first (`renewal.to_end`). The supervisor knows none of these tasks, so the task `quota`
    waits for them within the time of the stop (`quota.tasks.run`)."""
    running = watch_for(context).tasks
    while running:
        tasks = list(running)
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)


async def settle(context: Any) -> None:
    """Wait until no task runs."""
    found = watch_for(context)
    while found.tasks:
        await asyncio.gather(*list(found.tasks), return_exceptions=True)


def poller_of(found: Any, key: str) -> tuple[Poller | None, str]:
    """The poller of the round `found` that measures the access `key`, and the name it knows the access by."""
    name = key[len(limits.OPERATOR) :]
    if name.startswith(FURTHER):
        record = name[len(FURTHER) :]
        owner = found.subscriptions.owner_of(record)
        if owner is not None:
            return found.subscriptions, owner  # a primary record this poller knows by its owner
        program = found.program()
        return (program if record in program.records else found.further()), record
    return None, name  # a token file is no subscription (ADR-538): nothing measures it


def answered(found: Any, key: str, since: float) -> bool:
    """A poller of the round `found` got an answer of the usage endpoint for `key` at or after `since`."""
    poller, name = poller_of(found, key)
    return poller is not None and poller.settled(name) >= since


def ask(context: Any, key: str, now: float) -> bool:
    """Bring the next read of `key` forward when its limits allow one (module docstring); True when a poller of
    this device reads it in its next round."""
    found = getattr(context, ROUND, None)
    watch = watch_for(context)
    if found is None or now - watch.asked_at.get(key, float("-inf")) < CHECK_S:
        return False
    poller, name = poller_of(found, key)
    if poller is None or not poller.hasten(name, now):
        return False
    watch.asked_at[key] = now
    return True


async def measure(context: Any, key: str) -> None:
    """The read after a `429` of `key` (module docstring)."""
    found = getattr(context, ROUND, None)
    if found is None:  # the task `quota` does not run (a device that is not enrolled): nothing measures here
        return
    now: float = found.wall()
    pending = watch_for(context).pending
    since = pending.get(key)
    if since is None or answered(found, key, since):
        pending[key] = now  # the first `429` since the last answered read
    if ask(context, key, now):
        _line(context, f"read_after_limit key={key}")
        await found.run()


def recheck(context: Any, now: float) -> None:
    """Ask again for the reads the usage endpoint did not answer (module docstring); the round that calls this
    reads them."""
    found = getattr(context, ROUND, None)
    watch = watch_for(context)
    for key, since in list(watch.pending.items()):
        if found is None or now - since >= REPEAT_S or answered(found, key, since):
            del watch.pending[key]
        else:
            ask(context, key, now)
