"""The job of the build loop (ADR-538 section 4c point 2, an ADR-1316 job): `centralbuilds.loop`, every
`INTERVAL_SECONDS`.

A pass reads the rules in force (`store.to_read`), reads the head of each rule's branch with the hub's read-only client
(the pull reader's: the one App's role `reader` with `AGENT_HUB_DFX_APP_*`, ADR-1759 section 7, else the reader App of
ADR-1137 with `AGENT_HUB_GITHUB_APP_*`; its own client and its own event loop in the job's worker thread, as the pull
reader keeps one) outside any transaction, then decides every next row in one transaction (`store.decide`) and tells
each executor and device whose orders changed to read its desired state (`reconcile`). Without a client every read
gives `not_configured`; a read GitHub refused or that did not reach it gives GitHub's code, message and HTTP
status (`agent_hub.pulls.github_app.GitHubAppError`) with the App account's quota (`RateGuard`), a branch that does
not exist `not_found` - each recorded for the rule and shown, never a silent wait (ADR-1316 section 4). Nothing is
read while no rule is in force.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import quote
from uuid import UUID

from agent_hub import github_access
from agent_hub.centralbuilds import store
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError
from agent_hub.pulls.reader import app_of as reader_app_of
from agent_hub.scheduler import settings
from agent_hub.stream.publish import hint

LOG = logging.getLogger("agent_hub.centralbuilds")
INTERVAL_SECONDS = 60.0
NOT_CONFIGURED = "not_configured"


class Heads:
    """The head reads of one hub process: one App client on one event loop (module docstring)."""

    def __init__(self, app: GitHubApp | None, scope: github_access.Scope | None = None) -> None:
        self.app = app
        self.scope = scope
        """The authorized scope of the organization whose installation `app` is (ADR-1778): the client refuses the
        head of a rule's repository outside it `not_found`, so no build of it is decided; `heads_of` always sets it."""
        self.loop = asyncio.new_event_loop()

    async def _one(self, rule: store.RuleView, org: str | None) -> store.Read:
        if self.app is None:
            return store.Read(None, NOT_CONFIGURED)
        path = f"/repos/{rule.field('repo')}/branches/{quote(str(rule.field('branch')), safe='')}"
        try:
            if self.scope is not None and not self.scope.permits(org, str(rule.field("repo"))):
                # the rule's own organization (its task's) must hold this installation and list the repository: a
                # rule of another organization reads exactly what a repository outside the scope reads (ADR-1778)
                raise GitHubAppError(github_access.NOT_FOUND, 404)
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

    def read(self, rules: Iterable[store.RuleView], orgs: Mapping[str, str] | None = None) -> dict[str, store.Read]:
        """The head of each rule's branch, by rule ID, one read after the other; `orgs` names the organization of each
        rule's task (`task_orgs`)."""
        owned = orgs or {}

        async def every() -> dict[str, store.Read]:
            return {rule.id: await self._one(rule, owned.get(rule.id)) for rule in rules}

        return self.loop.run_until_complete(every())


_state: dict[str, Heads | None] = {"heads": None}


def heads_of(context: Any) -> Heads:
    """The head reads of this hub process, made on the first pass with the client the pull reader makes from the
    configuration (`agent_hub.pulls.reader.app_of`: the one App's role `reader` with `AGENT_HUB_DFX_APP_*`, else the
    reader App of ADR-1137) and the scope of the installation it reads with (`agent_hub.github_access`, ADR-1778);
    while the one App's key has not arrived from the secrets socket there is no client yet, and the next pass asks
    again (ADR-1759 section 7)."""
    found = _state["heads"]
    if found is None:
        found = Heads(reader_app_of(context.config), github_access.scope_of(context))
        _state["heads"] = found
    elif found.app is None and getattr(context.config, "dfx_app", None) is not None:
        found.app = reader_app_of(context.config)
    return found


TASK_ORGS = "SELECT id::text, org_id::text FROM hub.task WHERE id = ANY(%s::uuid[])"
"""The organization of each rule's fixed task (the primary key of `hub.task`, one statement per pass)."""


def task_orgs(connection: Any, rules: Iterable[store.RuleView]) -> dict[str, str]:
    """The organization of each rule's task, by rule ID (`TASK_ORGS`); a rule whose task the hub does not hold has
    none, so its repository is read by no installation (ADR-1778)."""
    tasks = {rule.id: str(rule.item["rule"].get("task")) for rule in rules if rule.item["rule"].get("task")}
    if not tasks:
        return {}
    rows = connection.execute(TASK_ORGS, (sorted(set(tasks.values())),)).fetchall()
    org_of = {str(row[0]): str(row[1]) for row in rows}
    return {rule_id: org_of[task] for rule_id, task in tasks.items() if task in org_of}


def run(context: Any) -> int:
    """One pass (module docstring); the number of rows written."""
    root = context.config.platform_root_key
    if root is None:
        return 0
    settings.bind(context.config)  # the refusal hold of this pass is the configured one (`store.refusal_hold`)
    reads = heads_of(context)
    if reads.scope is not None:
        reads.scope.refresh_installed()  # GitHub's word on the installation, outside the transaction (ADR-1778)
    orgs: dict[str, str] = {}
    with transaction(context.pool) as connection:
        rules = store.to_read(connection)
        if rules and reads.scope is not None:
            reads.scope.refresh(connection)  # the organization's list, one keyed statement per pass (ADR-1778)
            orgs = task_orgs(connection, rules)
    if not rules:
        return 0
    heads = reads.read(rules, orgs)
    with transaction(context.pool) as connection:
        changes = store.decide(connection, root, heads, context.clock(), context.config.device_online_seconds)
    for who in sorted(changes.told):
        hint(UUID(who), "reconcile")
    if changes.rows:
        LOG.info("centralbuilds.loop rows=%d", changes.rows)
    return changes.rows


JOBS = (Job("centralbuilds.loop", INTERVAL_SECONDS, run),)
