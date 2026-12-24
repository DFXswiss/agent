"""Daemon tasks of the GitHub area (ADR-027 section 4 `<area>/tasks.py:TASKS`): the audit of the operator's approved
users at each start (`github.operator_audit`, KOR-47; it ends after one run), the feed of GitHub's webhooks
(`github.events`, ADR-798 A1), the reports of the GitHub budgets to the hub (`github.budgets`, ADR-1051) and the
conflict watch (`github_pr_watch`): each tick waits `events.TICK_S` after the previous tick ended (the first after the
start; once a `push` or `pull_request` event asks for a round, `events.KEEPER_MIN_S` after the event instead), then
runs the round of the central conflict watch (`github.watch`, ADR-608; its failure is logged and ends only that
round; while the hub's switch `keeper_event_scope` is on, a round an event woke before the full round is due reads
only the repositories the events named, `events.keeper_pause`); nothing while the device is not enrolled (no
deliverer); a failing tick is logged and the loop goes on. The branch keeper's own round, which ran beside it as the
task `github_branch_keeper`, left the runner with ADR-1316 work package P9a: the hub detects a conflict and instructs
the session (D-4, ADR-1088), the watch tells the watching sessions. The check of the sessions' turn ends for a moved
target branch (ADR-497), which ran after the watch's round, left the runner with ADR-1316 P9b: the guest applies the
hub's rule and the hub decides (`agent_hub.movedtarget`). The hub's orders "fix merge conflicts" are fetched and handed
by their own task (`github.autofix.run`, ADR-1088)."""

from __future__ import annotations

from typing import Any

from agent_runner.github import approval_gate, autofix, budgets, events, watch
from agent_runner.github.operator_audit import audit
from agent_runner.prompts.deliver import deliverer_for
from agent_runner.registry import TaskSpec


async def _watch(context: Any, deliverer: Any, scope: frozenset[str] | None = None) -> None:
    """The watch's round, of the repositories `scope` names or a full one (None); its failure is logged and ends only
    that round."""
    try:
        await watch.run_once(deliverer, scope)
    except Exception as exc:
        context.log.write(f"runner.github watch_tick_failed error={type(exc).__name__}\n")
        context.log.flush()


async def run_watch(context: Any) -> None:
    while not context.stopping.is_set():
        scope = await events.keeper_pause(context, events.TICK_S)
        try:
            deliverer = deliverer_for(context)
            if deliverer is not None:
                await _watch(context, deliverer, scope)
        except Exception as exc:
            context.log.write(f"runner.github watch_round_failed error={type(exc).__name__}\n")
            context.log.flush()


TASKS = [
    TaskSpec("github_operator_users", audit),
    TaskSpec("github_pr_watch", run_watch),  # ADR-608; the keeper left with ADR-1316 P9a, ADR-497's check with P9b
    TaskSpec("github_events", events.run),
    TaskSpec("github_budgets", budgets.run),  # ADR-1051: the budgets to the hub, its shared view back
    TaskSpec("github_approval_gate", approval_gate.run),  # ADR-871: off unless the policy's switch is on here
    TaskSpec("github_fix_orders", autofix.run),  # ADR-1088: hands the hub's fix orders, reads no GitHub
]
