"""Daemon task `quota` (05-runner.md sections 1.1 and 10.6): every `TICK_S` the subscription quota polling
(`subscription.SubscriptionPoller`) towards an older hub, and that of every subscription by its ID
(`further.FurtherPoller`, KOR-69) for the owners of the last desired state, the renewal of the second agent program's
subscription logins of the same owners (`program_renewal.ProgramRenewer`, owner decision of 2026-12-14) and the quota
windows of those logins (`program_quota.ProgramQuotaPoller`, only on a central executor: decision of 2026-12-22, variant
B), the spend of the platform key
(`openrouter.SpendPoller`) and, on a platform device with the operator's pool, the quotas of the operator's
subscriptions and their snapshot `operator_quota` (`operator.OperatorPoller`, `operator.report`; KOR-50, ADR-081
section 6). At its start the round writes the addresses that are due (`addresses.AddressWriter`). Each poller keeps its
own 900 s schedule per owner, key or file; a tick only checks what is due.
After a `429` of the provider on a subscription access the read of that access is brought forward and one round runs
at once (`after_limit`, `Round`): measurement only - the hub keeps the limits (ADR-818 sections 6 and 10). After a
login of a subscription one round runs at once as well (`after_login`).
A failing round is logged and the loop goes on. The task ends at once on a device that is not enrolled.

Tests set `quota_options` (`QuotaOptions`) on the context to inject the HTTP client factory.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from agent_runner.model.gateways import running_service
from agent_runner.quota import addresses, after_limit, operator, program_quota, program_renewal
from agent_runner.quota.further import FurtherPoller, owners
from agent_runner.quota.openrouter import spend_poller
from agent_runner.quota.reader import QuotaOptions, client_of
from agent_runner.quota.subscription import SubscriptionPoller
from agent_runner.registry import TaskSpec
from agent_runner.sync.runtime import runtime

TICK_S = 30.0
__all__ = ["TASKS", "TICK_S", "QuotaOptions", "run", "tick"]
OPERATOR = "quota_operator_poller"
FURTHER = "quota_further_poller"


def _line(context: Any, text: str) -> None:
    context.log.write(f"runner.quota {text}\n")
    context.log.flush()


@dataclass
class Round:
    """The rounds of one daemon: the regular one every `TICK_S` and the one a `429` of a subscription access asks
    for at once (`after_limit.measure`). One at a time: the pollers keep their schedules in memory."""

    context: Any
    subscriptions: SubscriptionPoller
    wall: Any
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def further(self) -> FurtherPoller | None:
        found = getattr(self.context, FURTHER, None)
        return found if isinstance(found, FurtherPoller) else None

    def operator(self) -> operator.OperatorPoller | None:
        found = getattr(self.context, OPERATOR, None)
        return found if isinstance(found, operator.OperatorPoller) else None

    def program(self) -> program_quota.ProgramQuotaPoller:
        return program_quota.poller(self.context)

    async def run(self, begun: Callable[[], None] | None = None) -> None:
        """One round; `begun` is called when it starts, after the round before it ended (`after_login`)."""
        async with self.lock:
            if begun is not None:
                begun()
            await tick(self.context, self.subscriptions, self.wall)


async def tick(context: Any, subscriptions: SubscriptionPoller, wall: Any) -> None:
    service = running_service(context)
    desired = None if service is None else service.env.desired
    after_limit.recheck(context, wall())  # the reads after a `429` the usage endpoint did not answer yet
    writing = addresses.writer(context)  # first: a new record has its address when its reading makes it listed
    writing.client, writing.usage_url = subscriptions.client, getattr(subscriptions, "url", "")
    await writing.tick(desired, owners(desired), wall())
    await subscriptions.tick(desired, wall())
    further = getattr(context, FURTHER, None)
    if not isinstance(further, FurtherPoller):
        further = FurtherPoller(context=context, url=getattr(subscriptions, "url", ""))
        setattr(context, FURTHER, further)
    further.client = subscriptions.client
    await further.tick(desired, wall())
    renewing = program_renewal.renewer(context)  # the second program's logins, same owners (one renewing party)
    renewing.client = subscriptions.client
    await renewing.tick(desired, wall())
    program = program_quota.poller(context)  # the windows of the same logins, after their renewal: central only
    program.client = subscriptions.client
    program.settle = renewing.usage_settled  # what each login needs, by its readings
    await program.tick(desired, wall())
    spend = spend_poller(context, wall)
    if spend is not None:
        spend.client = subscriptions.client
        await spend.tick(wall())
    found = getattr(context, OPERATOR, None)
    poller = found if isinstance(found, operator.OperatorPoller) else operator.OperatorPoller(context=context)
    setattr(context, OPERATOR, poller)
    await poller.tick(wall())
    await operator.report(context, desired, wall())


async def run(context: Any) -> None:
    sync = runtime(context)
    if sync is None:
        _line(context, "not_enrolled")
        return
    subscriptions = SubscriptionPoller(
        context=context, url=context.config.anthropic_usage_url, client=client_of(context)
    )
    rounds = Round(context=context, subscriptions=subscriptions, wall=sync.wall)
    setattr(context, after_limit.ROUND, rounds)
    while not context.stopping.is_set():
        try:
            await rounds.run()
        except Exception as exc:
            _line(context, f"tick_failed error={type(exc).__name__}")
        await context.host.sleep(TICK_S)
    further = getattr(context, FURTHER, None)
    if isinstance(further, FurtherPoller):
        await further.stop()  # the platform's own logins end with the daemon


TASKS = [TaskSpec("quota", run)]
