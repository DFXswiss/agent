"""Daemon task `contexts` (ADR-072 sections 4 and 8; review KOR-33 no. 2): four loops side by side, so a long upload
or a long back-fill never delays an export -

- exports: due checkpoints (`checkpoint.Checkpointer.round`), before and after them what the resting sessions prove
  (`rest.round`, ADR-4681), and the pull-request registrations (`prlinks.round`), every `POLL_S` or at once when a
  checkpoint became due or a terminal was attached or left (`ContextEnv.wake`);
- uploads: sealed objects to the hub and the cache (`Checkpointer.upload_round`), every `POLL_S` or at once when an
  object was sealed (`ContextEnv.upload_wake`);
- involvement: the operations that touched a pull request (`involvement.round`, ADR-650; after the update also the
  older ones of the store), every `POLL_S` or at once when an operation that opens or finds a pull request ended
  (`ContextEnv.involved`);
- outcomes: what became of the pull requests of this device's tasks (`outcomes.round`, HOT-53), every
  `outcomes.ROUND_S`, the first after the conflict watch's first assignment since the start, at most one
  `outcomes.ROUND_S` later (`outcomes.after_first_assignment`).

A failing pass is logged and the next one runs after the poll interval. The task ends at once on a device that is
not enrolled."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from agent_runner.contexts import involvement, outcomes, prlinks, rest
from agent_runner.contexts.checkpoint import Checkpointer
from agent_runner.contexts.env import ContextEnv, contexts_for
from agent_runner.identity import ensure_private_dir
from agent_runner.registry import TaskSpec

POLL_S = 15.0


async def _repeat(
    env: ContextEnv,
    stopping: asyncio.Event,
    wake: asyncio.Event,
    name: str,
    step: Callable[[], Awaitable[object]],
    *,
    poll: float,
) -> None:
    while not stopping.is_set():
        wake.clear()
        try:
            await step()
        except Exception as exc:
            env.line(f"{name}_failed error={type(exc).__name__}")
        waiters = [asyncio.ensure_future(stopping.wait()), asyncio.ensure_future(wake.wait())]
        await asyncio.wait(waiters, timeout=poll, return_when=asyncio.FIRST_COMPLETED)
        for waiter in waiters:
            waiter.cancel()


async def loop(
    env: ContextEnv, stopping: asyncio.Event, poll: float = POLL_S, outcome_poll: float = outcomes.ROUND_S
) -> None:
    ensure_private_dir(env.cache.root)
    worker = Checkpointer(env)

    async def exports() -> None:
        await rest.round(env)  # an attached terminal is reported before the exports, which may take long
        await worker.round()
        await rest.round(env)
        await prlinks.round(env)

    async def involved() -> None:
        await involvement.round(env)

    async def pull_outcomes() -> None:
        await outcomes.round(env)

    async def outcome_rounds() -> None:
        # the first round waits for the conflict watch's first assignment (`outcomes`, "Covered")
        await outcomes.after_first_assignment(env, stopping, outcome_poll)
        await _repeat(env, stopping, asyncio.Event(), "outcome_round", pull_outcomes, poll=outcome_poll)

    await asyncio.gather(
        _repeat(env, stopping, env.wake, "round", exports, poll=poll),
        _repeat(env, stopping, env.upload_wake, "upload_round", worker.upload_round, poll=poll),
        _repeat(env, stopping, env.involved, "involvement_round", involved, poll=poll),
        outcome_rounds(),
    )


async def run_contexts(context: Any) -> None:
    env = contexts_for(context)
    if env is None:
        context.log.write("runner.contexts not_enrolled\n")
        context.log.flush()
        return
    await loop(env, context.stopping)


TASKS = [TaskSpec("contexts", run_contexts)]
