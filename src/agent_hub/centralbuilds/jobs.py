"""The job of the build loop (ADR-538 section 4c point 2, an ADR-1316 job): `centralbuilds.loop`, every
`INTERVAL_SECONDS`.

A pass reads the rules in force (`store.to_read`), reads the head of each rule's branch with the hub's read-only client
(the pull reader's: the one App's role `reader` with `AGENT_HUB_DFX_APP_*`, ADR-1759 section 7, else the reader App of
ADR-1137 with `AGENT_HUB_GITHUB_APP_*`; its own client and its own event loop in the job's worker thread, as the pull
reader keeps one) outside any transaction, then decides every next row in one transaction (`store.decide`) and tells
each executor and device whose orders changed to read its desired state (`reconcile`). Without a client every read
gives `not_configured`; a read GitHub refused or that did not reach it gives GitHub's code, message and HTTP
status (`agent_hub.pulls.github_app.GitHubAppError`) with the tightest live window of the
installation's quotas (`RateGuard.tightest`), a branch that does not exist `not_found` - each recorded for the rule and
shown, never a silent wait (ADR-1316 section 4). No head is read while no rule is in force.

A pass without a head - no rule in force, or the switch off - still decides the builds the hub keeps: their losses, the
end of a waiting or placing build of a removed rule, their retries and placements. It first asks whether there is one
(`store.unfinished`, the rules and the newest row of each); without one it ends there.

While the switch `central_builds` is off (`agent_hub.features.CENTRAL_BUILDS`) the pass orders no new build: it reads no
head, makes no build for one and starts no waiting build, which stays `waiting`. A build that runs already
(`agent_hub.centralbuilds.loop.RUNNING`) is finished by the same decisions as while the switch is on.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterable, Mapping
from typing import Any
from urllib.parse import quote
from uuid import UUID

from agent_hub import github_access
from agent_hub.centralbuilds import store
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.binding import HEAD_READ_BOUND, head_read_of
from agent_hub.features import CENTRAL_BUILDS
from agent_hub.jobs import Job
from agent_hub.pulls import etag_figures, overview
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, named
from agent_hub.pulls.reader import app_of as reader_app_of
from agent_hub.scheduler import settings
from agent_hub.stream.publish import hint

LOG = logging.getLogger("agent_hub.centralbuilds")
INTERVAL_SECONDS = 60.0
NOT_CONFIGURED = "not_configured"


class Heads:
    """The head reads of one hub process: one App client on one event loop (module docstring)."""

    def __init__(self, app: GitHubApp | None, scope: github_access.Scope | None = None, head_app: Any = None) -> None:
        self.app = app
        self.scope = scope
        """The authorized scope of the organization whose installation `app` is (ADR-1778): the client refuses the
        head of a rule's repository outside it `not_found`, so no build of it is decided; `heads_of` always sets it."""
        self.head_app = head_app
        """The client of the head read installation the same organization authorized (`github_access.head_reader_for`,
        ADR-1778 section 9), None while the switch is off or nothing is verified."""
        self.head_allowed: frozenset[str] = frozenset()
        """The repositories the head read installation may read in this pass (`head_allowed`), read at use."""
        self.loop = asyncio.new_event_loop()

    def _reader(self, repo: str, org: str | None) -> Any:
        """The client that reads the head of `repo` for a rule of organization `org`: the installation's own client
        within its scope; else the head read installation, only for a repository the same organization lists in its
        projected list (`Scope.lists`) and in its current explicit setting under a current authorization that names the
        verified installation (`head_allowed`), and that the verified head read installation reaches; else None
        (`not_found`, as any repository outside the scope)."""
        if self.scope is None or self.scope.permits(org, repo):
            return self.app
        head = self.head_app
        if head is not None and repo.lower() in self.head_allowed and self.scope.lists(org, repo) and head.covers(repo):
            return head
        return None

    async def _one(self, rule: store.RuleView, org: str | None) -> store.Read:
        if self.app is None:
            return store.Read(None, NOT_CONFIGURED)
        path = f"/repos/{rule.field('repo')}/branches/{quote(str(rule.field('branch')), safe='')}"
        repo, guard = str(rule.field("repo")), self.app.guard
        try:
            found = self._reader(repo, org)
            if found is None:
                # the rule's own organization (its task's) must hold this installation and list the repository: a
                # rule of another organization reads exactly what a repository outside the scope reads (ADR-1778)
                raise GitHubAppError(github_access.NOT_FOUND, 404)
            guard = found.guard_on(repo)  # the quota of the installation that reads it, never another one's
            answer = await found.rest(path)
        except GitHubAppError as error:
            reading = guard.tightest(time.time())
            return store.Read(
                None,
                error.code,
                error.message,
                status=error.status,
                remaining=reading.remaining,
                limit=reading.limit,
                reset=error.reset_at if error.reset_at is not None else reading.reset_at,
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
        found = Heads(named(reader_app_of(context.config), etag_figures.BUILDS), github_access.scope_of(context))
        _state["heads"] = found
    elif found.app is None and getattr(context.config, "dfx_app", None) is not None:
        found.app = named(reader_app_of(context.config), etag_figures.BUILDS)
    # the head read installation (ADR-1778 section 9): from memory, None while its switch is off
    found.head_app = named(github_access.head_reader_for(context.config, found.head_app), etag_figures.HEADS)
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


def head_allowed(connection: Any, org_id: str, app_id: int, verified: tuple[int, int] | None) -> frozenset[str]:
    """What the head read installation may read for organization `org_id` in this pass, decided at use from the
    organization's current rows (ADR-1778 section 9), never from the projected list `hub.core_repo` alone, which the
    job `pulls.sync_overview` writes after a save of the setting and which may lag it: the names of its current
    explicit overview setting (`hub.core_pull_overview`, `pulls.overview.setting`, one primary-key statement) while
    its current authorization (`dfx_app.binding.HEAD_READ_BOUND`, one keyed statement) names exactly the verified
    installation and account `verified`; empty otherwise. So a withdrawn authorization or a repository taken off the
    setting reads nothing from the next pass on, even while the projection or the next verification lags."""
    if verified is None:
        return frozenset()
    bound = head_read_of(connection.execute(HEAD_READ_BOUND, (org_id, app_id)).fetchall())
    if bound is None or bound.ambiguous or (bound.installation_id, bound.account_id) != verified:
        return frozenset()
    return frozenset(name.lower() for name in overview.setting(connection, org_id))


def read_heads(context: Any) -> dict[str, store.Read]:
    """The head of the branch of every rule in force, by rule ID, read outside any transaction (module docstring); empty
    while no rule is in force."""
    reads = heads_of(context)
    if reads.scope is not None:
        reads.scope.refresh_installed()  # GitHub's word on the installation, outside the transaction (ADR-1778)
    orgs: dict[str, str] = {}
    with transaction(context.pool) as connection:
        rules = store.to_read(connection)
        reads.head_allowed = frozenset()
        if rules and reads.scope is not None:
            reads.scope.refresh(connection)  # the organization's list, one keyed statement per pass (ADR-1778)
            orgs = task_orgs(connection, rules)
            if reads.head_app is not None:
                # the head read installation: the current setting and authorization, at use (ADR-1778 section 9)
                reads.head_allowed = head_allowed(
                    connection,
                    reads.scope.org_id,
                    reads.head_app.provider.identity.app_id,
                    reads.head_app.installation(),
                )
    return reads.read(rules, orgs) if rules else {}


def run(context: Any) -> int:
    """One pass (module docstring); the number of rows written. While the switch `central_builds` is off it orders no
    new build and only finishes the ones that run."""
    root = context.config.platform_root_key
    if root is None:
        return 0
    settings.bind(context.config)  # the refusal hold of this pass is the configured one (`store.refusal_hold`)
    ordering = context.config.features.enabled(CENTRAL_BUILDS)
    heads = read_heads(context) if ordering else {}
    with transaction(context.pool) as connection:
        if not heads and not store.unfinished(connection, ordering=ordering):
            return 0  # no head to judge and no kept build to decide
        changes = store.decide(
            connection, root, heads, context.clock(), context.config.device_online_seconds, ordering=ordering
        )
    for who in sorted(changes.told):
        hint(UUID(who), "reconcile")
    if changes.rows:
        LOG.info("centralbuilds.loop rows=%d", changes.rows)
    return changes.rows


JOBS = (Job("centralbuilds.loop", INTERVAL_SECONDS, run),)
