"""The job of the build loop (ADR-538 section 4c point 2, an ADR-1316 job): `centralbuilds.loop`, every
`INTERVAL_SECONDS`.

A pass reads the rules in force (`store.to_read`), reads the head of each rule's branch with the hub's read-only App
(ADR-1137: `AGENT_HUB_GITHUB_APP_*`, its own client and its own event loop in the job's worker thread, as the pull
reader keeps one) outside any transaction, then decides every next row in one transaction (`store.decide`) and tells
each executor and device whose orders changed to read its desired state (`reconcile`). Without the App variables every
read gives `not_configured`; a read GitHub refused or that did not reach it gives GitHub's code, message and HTTP
status (`agent_hub.pulls.github_app.GitHubAppError`) with the App account's quota (`RateGuard`), a branch that does
not exist `not_found` - each recorded for the rule and shown, never a silent wait (ADR-1316 section 4). Nothing is
read while no rule is in force.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from typing import Any
from urllib.parse import quote
from uuid import UUID

from agent_hub import containment
from agent_hub.centralbuilds import store
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, client_of
from agent_hub.stream.publish import hint

LOG = logging.getLogger("agent_hub.centralbuilds")
INTERVAL_SECONDS = 60.0
NOT_CONFIGURED = "not_configured"


class Heads:
    """The head reads of one hub process: one App client on one event loop (module docstring)."""

    def __init__(self, app: GitHubApp | None) -> None:
        self.app = app
        self.loop = asyncio.new_event_loop()

    async def _one(self, rule: store.RuleView) -> store.Read:
        if self.app is None:
            return store.Read(None, NOT_CONFIGURED)
        path = f"/repos/{rule.field('repo')}/branches/{quote(str(rule.field('branch')), safe='')}"
        try:
            answer = await self.app.rest(path)
        except GitHubAppError as error:
            guard = self.app.guard
            return store.Read(
                None,
                error.code,
                error.message,
                status=error.status,
                remaining=guard.remaining,
                limit=guard.limit,
                reset=error.reset_at if error.reset_at is not None else guard.reset_at,
            )
        sha = answer.data.get("commit", {}).get("sha") if isinstance(answer.data, dict) else None
        if not isinstance(sha, str) or len(sha) != 40:
            return store.Read(None, "invalid_answer")
        return store.Read(sha)

    def read(self, rules: Iterable[store.RuleView]) -> dict[str, store.Read]:
        """The head of each rule's branch, by rule ID, one read after the other."""

        async def every() -> dict[str, store.Read]:
            return {rule.id: await self._one(rule) for rule in rules}

        return self.loop.run_until_complete(every())


_state: dict[str, Heads | None] = {"heads": None}


def heads_of(context: Any) -> Heads:
    """The head reads of this hub process, made on the first pass from the App credentials of the configuration."""
    found = _state["heads"]
    if found is None:
        found = Heads(client_of(context))
        _state["heads"] = found
    return found


def run(context: Any) -> int:
    """One pass (module docstring); the number of rows written. Outside `prd` the pass returns before any read: no
    head is read, no build decided and no executor or device told of a build of a real repository (ADR-1778)."""
    if not containment.allowed(context):
        return 0
    root = context.config.platform_root_key
    if root is None:
        return 0
    with transaction(context.pool) as connection:
        rules = store.to_read(connection)
    if not rules:
        return 0
    heads = heads_of(context).read(rules)
    with transaction(context.pool) as connection:
        changes = store.decide(connection, root, heads, context.clock(), context.config.device_online_seconds)
    for who in sorted(changes.told):
        hint(UUID(who), "reconcile")
    if changes.rows:
        LOG.info("centralbuilds.loop rows=%d", changes.rows)
    return changes.rows


JOBS = (Job("centralbuilds.loop", INTERVAL_SECONDS, run),)
