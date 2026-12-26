"""The counted GitHub requests of one build of the facts (ADR-2032: the hub's own requests; `hubfacts.build_due` with
the real rule modules, a real PostgreSQL and a GitHub that answers a conditional request of an unchanged answer `304`).

One draft with a running check is built three times: first, again after `REBUILD_S` with nothing changed, and after the
delivery that ends the check. `BEFORE` counts the reads as they were - every list from GitHub, the files of the pull
request read by every build -, `AFTER` with the checks of the hub's own rows (`agent_hub.automerge.heldchecks`) and the
files of the comparison of two SHAs (`AppRead._pull_files`). Both ways give the same facts at every step. The rest holds
the rules of both: which pull request and which rows may answer, and which answer falls back to GitHub's list."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import heldchecks, hubfacts
from agent_hub.automerge.rules import migrations
from agent_hub.crypto.ids import uuid7
from agent_hub.features import GITHUB_MIRROR, GITHUB_MIRROR_CHECKS_MODEL, OFF, Switches
from agent_hub.ghmirror import ci
from agent_hub.pulls.github_app import GitHubAppError, KeptAnswers, RestAnswer, carries_code
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge import test_hubfacts_device_parity as parity
from tests.platform.hub.automerge.test_decision import ready
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.ghmirror import test_checks as mirror
from tests.platform.hub.ghmirror.support import Sent

REPO, HEAD, BASE = parity.REPO, parity.HEAD, parity.BASE
STORED = REPO.lower()
"""The repository's name as the hub stores it, which the builds put into their paths."""
NUMBER = support.NUMBER
OTHER = "e" * 40
FILES = f"/repos/{REPO}/pulls/{NUMBER}/files"
PULL = f"/repos/{REPO}/pulls/{NUMBER}"
COMPARE = f"/repos/{REPO}/compare/{BASE}...{HEAD}"
WORKFLOW = ".github/workflows/ci.yml"
CONFIG = {
    **parity.CONFIG,
    "lifecycle": {
        "enabled": True,
        "required_workflows": [WORKFLOW],
        "required_checks": {WORKFLOW: ["lint"]},
    },
}
FILE = {"filename": "src/app.py", "status": "modified", "sha": OTHER, "additions": 3, "deletions": 1, "changes": 4}
ON = Switches("dev", frozenset({GITHUB_MIRROR, GITHUB_MIRROR_CHECKS_MODEL}))
OWNER = {
    "repository": {
        "id": mirror.REPO_ID,
        "name": "app",
        "full_name": REPO,
        "owner": {"login": REPO.partition("/")[0], "id": 70, "type": "Organization"},
    },
    "organization": {"login": REPO.partition("/")[0], "id": 70},
}


def draft(**changes: Any) -> dict[str, Any]:
    return parity.pull(number=NUMBER, draft=True, changed_files=1, additions=3, deletions=1, **changes)


@dataclass
class GitHub:
    """The world of the parity tests behind the reader's App client: an answer equal to the last one of its address
    costs nothing (`304`), unless it carries code, which no client asks for conditionally; every other answer, a
    missing one included, is `counted`."""

    world: parity.World
    counted: list[str] = field(default_factory=list)
    known: dict[tuple[str, str], str] = field(default_factory=dict)

    async def rest(self, path: str, params: Any = None, *, keep: bool = True) -> RestAnswer:
        path = path.replace(f"/repos/{STORED}", f"/repos/{REPO}", 1)
        key = (path, str(sorted((params or {}).items())))
        try:
            try:
                data = self.world.get(path, params)
            except parity.Missing:
                if path not in self.world.lists and parity._query(path, params) not in self.world.lists:
                    if not path.endswith(("/comments", "/timeline", "/actions/runs", "/check-runs")):
                        raise
                data = self.world.items(path, params, None)
        except parity.Missing:
            self.counted.append(path)
            raise GitHubAppError("not_found", 404) from None
        except parity.Broken:
            self.counted.append(path)
            raise GitHubAppError("unavailable", 502) from None
        text = json.dumps(data, sort_keys=True)
        if carries_code(path) or self.known.get(key) != text:
            self.counted.append(path)
        self.known[key] = text
        return RestAnswer(data)

    def spent(self) -> list[str]:
        found, self.counted = self.counted, []
        return found


def world(*runs: dict[str, Any], flows: tuple[dict[str, Any], ...] = ()) -> parity.World:
    """GitHub with the draft whose head has these check runs and workflow runs (the objects of the deliveries)."""
    found = parity.world()
    found.answers = {
        **{path.replace(f"/pulls/{parity.NUMBER}", f"/pulls/{NUMBER}"): value for path, value in found.answers.items()},
        PULL: draft(),
        COMPARE: {"status": "ahead", "files": [{**FILE, "patch": "@@ -1 +1 @@"}]},
    }
    found.lists = {
        path.replace(f"/pulls/{parity.NUMBER}/", f"/pulls/{NUMBER}/"): value for path, value in found.lists.items()
    }
    found.lists[FILES] = [{**FILE, "patch": "@@ -1 +1 @@"}]
    found.lists[f"/repos/{REPO}/commits/{HEAD}/check-runs"] = [item["check_run"] for item in runs]
    found.lists[f"/repos/{REPO}/actions/runs?head_sha={HEAD}"] = [item["workflow_run"] for item in flows]
    found.lists[f"/repos/{REPO}/commits/{HEAD}/statuses"] = []
    found.answers[f"/repos/{REPO}/commits/{HEAD}/status"] = {"sha": HEAD, "statuses": [], "total_count": 0}
    found.files[(".github/pr-guard.json", "main")] = json.dumps(CONFIG)
    return found


class Desk:
    """The stored draft of the world, its mirror and the builds of a reader pass over the App client `GitHub`."""

    def __init__(self, checkpoints: Checkpoints) -> None:
        self.desk = checkpoints.outbox.desk
        task, session, _identity = ready(checkpoints)
        self.repo = support.core(checkpoints, task, session, tag=TAG).id
        self.desk.execute(
            "UPDATE hub.core_repo SET full_name = %s, github_id = %s WHERE id = %s",
            STORED,
            mirror.REPO_ID,
            str(self.repo),
        )
        self.desk.execute("UPDATE hub.core_pull SET draft = true WHERE repo_id = %s", str(self.repo))
        self.context = SimpleNamespace(
            pool=self.desk.hub.pool, clock=self.desk.hub.clock, config=SimpleNamespace(features=ON)
        )

    def deliver(self, *payloads: tuple[str, dict[str, Any]]) -> None:
        with self.desk.hub.pool.connection() as connection, connection.transaction():
            mirror.deliver(
                connection, [Sent(event, {**payload, **OWNER}) for event, payload in payloads], self.context.clock()
            )

    def stored(self, state: str, counts: dict[str, int]) -> None:
        """The reader stored the head's checks now, in a reconciliation without an error."""
        now = self.context.clock()
        self.desk.execute(
            "UPDATE hub.core_pull SET ci = %s, ci_counts = %s, changed_at = %s WHERE repo_id = %s",
            state,
            Jsonb(counts),
            now,
            str(self.repo),
        )
        self.reconciled(now)

    def reconciled(self, at: datetime) -> None:
        self.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s WHERE id = %s", at, str(self.repo))

    def build(self, github: GitHub) -> tuple[list[str], dict[str, Any]]:
        """One pass of builds: its counted requests and the facts it kept."""
        org = {self.repo: self.desk.org}
        assert asyncio.run(hubfacts.build_due(self.context, github, org)) == 1  # type: ignore[arg-type]
        [(facts, failure)] = self.desk.rows("SELECT facts, failure FROM hub.core_pull_facts")
        assert failure is None
        return github.spent(), dict(facts)

    def head(self, *, enabled: bool = True) -> heldchecks.Head | None:
        with self.desk.hub.pool.connection() as connection:
            return heldchecks.head_of(connection, self.repo, NUMBER, self.context.clock(), enabled=enabled)


@pytest.fixture
def stored(checkpoints: Checkpoints) -> Desk:
    return Desk(checkpoints)


RUNNING = mirror.run(1, "in_progress", 2)
DONE = mirror.run(1, "completed", 4, conclusion="success")
FLOWING = mirror.workflow_run(1, "in_progress", 2, suite=500)
FLOWED = mirror.workflow_run(1, "completed", 4, conclusion="success", suite=500)


class Older:
    """The builds as they were: every list from GitHub, and the files of the pull request read by every build."""

    def __init__(self, stored: Desk) -> None:
        self.clock = stored.context.clock
        self.cache = KeptAnswers()

    def build(self, github: GitHub) -> tuple[list[str], dict[str, Any]]:
        read = hubfacts.AppRead(github, self.clock, settled=self.cache)  # type: ignore[arg-type]
        read._pair = lambda *_: None  # type: ignore[method-assign]
        built = asyncio.run(
            hubfacts.build(read, STORED, NUMBER, protected=hubfacts_protected(), now=self.clock())
        )
        return github.spent(), json.loads(json.dumps(built.facts))


def hubfacts_protected() -> tuple[str, ...]:
    return tuple(parity.PROTECTED_PATHS)


def test_the_counted_requests_of_a_build(stored: Desk) -> None:
    old, older, new = GitHub(world()), Older(stored), GitHub(world())
    clock, spent = stored.desk.hub.clock, []

    def step(*runs: dict[str, Any], flows: tuple[dict[str, Any], ...]) -> None:
        old.world, new.world = world(*runs, flows=flows), world(*runs, flows=flows)
        was, now = older.build(old), stored.build(new)
        assert was[1] == now[1]
        spent.append((was[0], now[0]))

    stored.deliver(("workflow_run", FLOWING), ("check_run", RUNNING))
    stored.stored("pending", {"pending": 1})
    step(RUNNING, flows=(FLOWING,))
    clock.advance(hubfacts.REBUILD_UNMERGEABLE_S + 1)
    stored.reconciled(clock())
    step(RUNNING, flows=(FLOWING,))
    clock.advance(5)
    stored.deliver(("check_run", DONE), ("workflow_run", FLOWED))
    stored.stored("success", {"success": 1})
    step(DONE, flows=(FLOWED,))
    print([(len(a), len(b)) for a, b in spent], spent)
    raise AssertionError
