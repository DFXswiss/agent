"""The job of the merge executor (ADR-1660 sections 4 and 7): `merging.execute` every 10 seconds, first after 30
seconds, runs one pass of `executor.run_pass`. While the feature `merge_executor` of `features.json` is off it does
nothing.

With it on, the hub's start has put the assessor in place (`agent_hub.mergepolicy.engine.install`, ADR-1688), and the
first pass wires the writer once (`wire`): when the hub's start put the shared credential provider of the one App of
DFX Agent in place (`context.github_tokens`, a `policy.TokenSource`, task #2218) the writer is
`github_writer.AppWriter` with it; without it the writer stays fail-closed (`policy.Unconfigured`) and the executor
claims nothing. There is no other way to a token: no variable of a separate App, no installation-wide token.
"""

from __future__ import annotations

import logging
from typing import Any, cast

from agent_hub.features import MERGE_EXECUTOR
from agent_hub.jobs import Job
from agent_hub.merging import executor, policy
from agent_hub.merging.github_writer import AppWriter

LOG = logging.getLogger("agent_hub.merging")
INTERVAL_SECONDS = 10.0
DELAY_SECONDS = 30.0


class _Wired:
    """Whether this process wired the executor's writer already (one wiring per process)."""

    done = False


def tokens_of(context: Any) -> policy.TokenSource | None:
    """The hub's shared credential provider (module docstring), None while the hub's start has none, and always None
    outside production, where no real DFX credential may be used (`policy.real_dfx`)."""
    if not policy.real_dfx():
        return None
    return cast(policy.TokenSource | None, getattr(context, "github_tokens", None))


def wire(context: Any) -> bool:
    """Set the writer on the shared credential provider (module docstring), keeping the assessor in place; whether the
    hub has one. Outside production the merge path is off: the writer is the `policy.Simulator`, a test double that is
    never available to the executor and never contacts GitHub."""
    if not policy.real_dfx():
        policy.configure(assessor=policy.current(), writer_=policy.Simulator())
        LOG.info("merging.execute wired the simulator: %s has no real DFX access", policy.environment())
        return False
    tokens = tokens_of(context)
    if tokens is None:
        return False
    policy.configure(assessor=policy.current(), writer_=AppWriter(tokens))
    LOG.info("merging.execute wired the shared provider")
    return True


def execute(context: Any) -> int:
    """One pass; the number of requests moved (logged when there were some), 0 while the feature is off."""
    if not context.config.features.enabled(MERGE_EXECUTOR):
        return 0
    if not _Wired.done:
        wire(context)
        _Wired.done = True
    moved = executor.run_pass(context.pool, context.clock)
    if moved:
        LOG.info("merging.execute moved=%d", moved)
    return moved


JOBS = (Job("merging.execute", INTERVAL_SECONDS, execute, initial_delay_seconds=DELAY_SECONDS),)
