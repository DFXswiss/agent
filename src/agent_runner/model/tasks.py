"""Daemon tasks of the model area.

`model_fallback` (KOR-50, ADR-081 section 4, ADR-818 section 6): every `fallback.TICK_S` the run of the reconcile
step of the same name (`model.fallback.run_once`), so a pause and a refused access are carried on within seconds;
then the due continuations of turns a model rate limit ended (`model.retry.run_once`, FIX-02). It does nothing while
the device is not enrolled (no deliverer); a failing round of either is logged and the loop goes on. With it end the
reads of refused logins (`model.refused_login`), which no daemon task of their own runs.

`operator_subscriptions` (ADR-090 section 3; 05-runner.md section 10.2): every `TICK_S` the sessions bound to an entry
of the organization's pool - a further subscription - are renewed (`model.gateways.refresh`), so a renewed short-lived
token reaches the session's gateway within seconds. No session is moved to another entry by it: that is the hub's
order. A renewal with an unchanged record version changes nothing (the stamp compares it). The task ends at once on a
device without an identity. A failing round is logged and the loop goes on.

Daemon task `usage_merge` (KOR-35): every second the merged usage items that are due go to the outbox
(`model.merge.run`).
"""

from __future__ import annotations

from typing import Any

from agent_runner.model import fallback, merge, operator, refused_login, retry
from agent_runner.model.gateways import RENEWED, live_sessions, refresh, running_service
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.registry import TaskSpec

TICK_S = 2.0


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.model {text}\n")
    context.log.flush()


async def tick(context: Any) -> None:
    service = running_service(context)
    if service is None:
        return
    env = service.env
    sessions = await live_sessions(env, set(service.tasks), RENEWED)
    for session in sessions:
        if await operator.bound(context, session.id) is None:
            continue
        try:
            await refresh(env, session)
        except Exception as exc:
            _line(context, f"operator_refresh_failed session_id={session.id} error={type(exc).__name__}")


async def run(context: Any) -> None:
    if getattr(context, "identity", None) is None:
        return
    while not context.stopping.is_set():
        try:
            await tick(context)
        except Exception as exc:
            _line(context, f"operator_tick_failed error={type(exc).__name__}")
        await context.host.sleep(TICK_S)


async def run_fallback(context: Any) -> None:
    try:
        while not context.stopping.is_set():
            for name, step in (("model_fallback", fallback.run_once), ("model_retry", retry.run_once)):
                try:
                    deliverer = deliverer_for(context)
                    if deliverer is not None:
                        await step(deliverer)
                except Exception as exc:
                    _line(context, f"{name}_tick_failed error={type(exc).__name__}")
            await context.host.sleep(fallback.TICK_S)
    finally:
        await refused_login.end(context)


TASKS = [
    TaskSpec("operator_subscriptions", run),
    TaskSpec("model_fallback", run_fallback),
    TaskSpec("usage_merge", merge.run),
]
