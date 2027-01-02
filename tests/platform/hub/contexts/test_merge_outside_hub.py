"""U-HUB-merge outside the core repositories (#2558; docs/platform/pull-request-records.md, "The hub acts outside the
core repositories"; `agent_hub.records.outside_merge`) on a real PostgreSQL:

- with the switch `pull_records_outside_hub` on (with `pull_records`, `pull_records_all_repositories` and
  `merge_executor`), a pull request whose build of its head the assessment of the core repositories passes is asked of
  the one merge executor once per head (origin `records_outside`, the hub as the actor);
- a head without any check is never asked and keeps `no_checks`; a missing Review 2, a release base, a conflict, a
  repository outside the installation's reach or listed by the organization keep their reason and ask nothing;
- a head in no class is asked only under an authorization that lifts the class (`conditions`, which takes
  `Conditions.self_merge` of #2550 when the base branch has it);
- the executor's assessment of such a request is that same assessment on the row (`assessed`), routed there by the
  hub's assessor, and the executor reads the row's head, base and state (`requests.OUTSIDE_PULL`);
- the merge writer admits such a repository only while the switch is on (`access`);
- the reader's build keeps the facts of the builder of the core repositories on the row once per change, within its
  hour's budget, and its failure beside the last build;
- an auto-merge `off` of any link of the pull request holds it (`requests.OUTSIDE_OFF`), whatever its task, workgroup
  or key epoch, until a person takes it back, and the executor asks the same again before its write;
- with `pull_records_outside_hub` or `merge_executor` off the job and the build read and write nothing;
- in a repository without a trusted `.github/pr-guard.json` - no pr-guard configuration at all, as such a repository
  really has - the records stand in for the guard and the hub asks the merge into `develop` (#2687); a file that exists
  but does not read or judge, a base `main`, `master` or `staging` and any base but an allowed one hold the head, and
  the assessments of the core repositories and of a person's order never take that stand-in."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import sys
import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub import features, github_access
from agent_hub.audit.chain import AUDIT_LOCK, wait_audit_lock
from agent_hub.automerge import hubfacts
from agent_hub.automerge import store as automerge
from agent_hub.automerge.conditions import Conditions, method_of
from agent_hub.contexts import linkstates
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.mergepolicy import assess as merge_assess
from agent_hub.mergepolicy import engine
from agent_hub.mergepolicy import inputs as merge_inputs
from agent_hub.mergepolicy.inputs import config_subset
from agent_hub.mergepolicy.profile import profile_of
from agent_hub.merging import executor, requests
from agent_hub.merging.policy import FACTS_PENDING, OUTSIDE, Pinned, Written
from agent_hub.operations import limits
from agent_hub.pulls import frames, handoff
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.records import outside_ci, outside_follow, outside_hold, outside_merge, outside_read, store
from tests.platform.feature_switches import without
from tests.platform.hub import person_waits
from tests.platform.hub.contexts import test_pr_watch_pull as watch_pull
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.contexts.test_pr_involvement import ask, done, involve
from tests.platform.hub.contexts.test_ready_outside_hub import (
    ANSWER,
    CLEAN,
    HUB_OFF,
    NUMBER,
    Installation,
    by_admin,
    context,
    installed,
    kept,
    read,
)
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, overview
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.mergepolicy.corpus import NOW, feature_facts
from tests.platform.hub.mergepolicy.test_engine import APP, stored
from tests.platform.hub.mergepolicy.test_engine import request as core_request
from tests.platform.hub.mergepolicy.test_engine import row as core_row
from tests.platform.hub.merging.support import Engine, Writer
from tests.platform.hub.operations.support import Ops, tag
from tests.platform.hub.operations.test_review_records import ACCEPTED, told, verdict
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org"]  # the fixture of the module it comes from

BASE = "develop"
OTHER = NUMBER + 1
"""The number of a second pull request of `REPO` (`_second`)."""
READ: dict[str, Any] = {
    **CLEAN,
    "draft": False,
    "head_ref": "feature/outside",
    "default_branch": APP.default_branch,
    "base_ref": BASE,
    "guard_file": False,
}
"""The hub's read of a pull request ready for its merge (`outside_merge.BUILD_DUE`), into `BASE`, in a repository
without the A38 guard (no trusted `.github/pr-guard.json`)."""
NO_FILE: dict[str, Any] = {}
"""The pr-guard configuration the build keeps of a repository without the file (`merge_inputs.config_subset`): none."""
APP_FILE = config_subset(APP.config())
"""The pr-guard configuration of a repository with a trusted file."""
ON = features.Switches("local", frozenset(features.FEATURES))
EXECUTOR_OFF = without(features.MERGE_EXECUTOR)


def guardless(**changes: Any) -> Any:
    """The facts the builder keeps of a finished head in a repository without the A38 guard: the head has no guard
    status at all (`rules.policy.guard_of` answers `missing` from `status`), with `changes`."""
    return feature_facts(APP, **{"guard": "missing", "guard_source": "status", **changes})


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


@pytest.fixture(autouse=True)
def core(ops: Ops, core_org: CoreOrg) -> None:
    """The installation acts for the core organization alone, whose sessions name the pull requests of their links
    (`agent_hub.pulls.linked.name`): from them the hub knows who created one (`agent_hub.automerge.admins.OUTSIDE`)."""
    core_org(ops.scene.org)


def built(ops: Ops, facts: Any = None, *, base: str = BASE, age: float = 0.0, config: Any = NO_FILE) -> None:
    """The reader's build of the row's head (`outside_merge.KEEP`) with the pr-guard configuration `config` (None: the
    file did not read), `age` seconds before the hub's time."""
    found = guardless() if facts is None else facts
    ops.desk.execute(
        "UPDATE hub.pull_record_pull SET merge_head = %s, merge_base = %s, merge_facts = %s, merge_failure = NULL,"
        " merge_built_at = %s",
        HEAD,
        base,
        Jsonb(stored(found, config=config)),
        ops.hub.clock() - timedelta(seconds=age),
    )


def ready(
    ops: Ops, facts: Any = None, *, review2: bool = True, base: str = BASE, seen: Any = None, config: Any = NO_FILE
) -> None:
    """`REPO#544` at `HEAD` with a clean Review 1 (and Review 2) record, the hub's read `seen` and a build."""
    kept(ops, review2=review2)
    read(ops, READ if seen is None else seen)
    built(ops, facts, base=base, config=config)


def judged(ops: Ops) -> tuple[Any, tuple[str, ...]]:
    """The assessment of the row of `REPO#544` (`outside_merge.judged`) and its failing rules."""
    with ops.hub.pool.connection() as connection:
        row = connection.execute(outside_merge.ROW, (UUID(str(ops.desk.org)), REPO.lower(), NUMBER)).fetchone()
    return outside_merge.judged(row, REPO.lower(), ops.hub.clock())


def merged(ops: Ops, scope: Any = None) -> dict[str, int]:
    """What the job `records.outside_follow` settles, then one pass of the job `records.outside_merge`."""
    found = Installation(ops.desk.org) if scope is None else scope
    outside_follow.settle(ops.hub.pool, UUID(str(ops.desk.org)))
    return outside_merge.run_pass(ops.hub.pool, ops.hub.clock(), found)


def asked(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT origin, actor_kind, repo, number, base, head_sha, state FROM hub.merge_request"
    )
    return found


def marks(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows("SELECT merge_asked, merge_failure FROM hub.pull_record_pull")
    return found


def holds_audited(ops: Ops) -> list[tuple[Any, ...]]:
    """The reason and who can merge of each hold audited `pr.merge_held` on the row, by the hub."""
    rows = audit_rows(ops.desk, outside_merge.AUDIT)
    row = str(ops.desk.rows("SELECT id FROM hub.pull_record_pull WHERE number = %s", NUMBER)[0][0])
    assert {(kind, target, detail["number"]) for kind, _actor, target, detail in rows} <= {("hub", row, NUMBER)}
    return [(detail["reason"], detail["merged_by"]) for *_who, detail in rows]


def shown(ops: Ops) -> tuple[Any, Any] | None:
    """The hold the first page of the records names (`store.Outside.api`): its reason and who can merge."""
    org = UUID(str(ops.desk.org))
    with ops.hub.pool.connection() as connection:
        row = store.outside_of(connection, org, REPO.lower(), NUMBER)
        assert row is not None
        hold = row.api(holds=True)["hold"]
    return None if hold is None else (hold["reason"], hold["merged_by"])


def pinned(ops: Ops) -> Pinned:
    """The request of the merge executor for `REPO#544` at `HEAD` (`executor.pinned`)."""
    ident = "01a2a7f8-0000-7000-8000-000000000001"
    found = Pinned(ident, REPO.lower(), NUMBER, BASE, HEAD, engine.VERSION, 0, OUTSIDE, False, str(ops.desk.org))
    return found


def holding(_connection: Any, _request: Pinned) -> str | None:
    """The workgroup's kept criteria, holding."""
    return None


def test_a_finished_pull_request_is_asked_of_the_merge_executor_once_per_head(ops: Ops) -> None:
    ready(ops)
    assert merged(ops) == {"asked": 1}
    assert asked(ops) == [(OUTSIDE, "hub", REPO.lower(), NUMBER, BASE, HEAD, "queued")]
    assert marks(ops) == [(HEAD, None)]
    assert merged(ops) == {}
    assert len(asked(ops)) == 1


def test_a_head_without_any_check_is_never_asked_and_keeps_no_checks(ops: Ops) -> None:
    ready(ops, guardless(checks="none"), seen={**READ, "checks": "none"})
    assert merged(ops) == {"no_checks": 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, "held:no_checks")]
    assert merged(ops) == {}


RUNS = "on:\n  pull_request:\n    branches: [develop, main, master, staging, 'feature/**']\njobs: {}\n"
"""A workflow that runs for a pull request into `BASE` and into every other base of these tests."""


class Answers:
    """The reader's client (`GitHubApp`), answering `data`. `ci` is what GitHub says of the checks of the repository:
    `applies` (a workflow runs for the pull request), `none` (no workflow file), `off` (one would run, and Actions is
    off), `unread` (the setting does not read) or `throttled` (a rate limit). `earlier`: the state of each earlier pull
    request it is asked for; `issues`: what GitHub says it did not read of `data`."""

    def __init__(self, data: dict[str, Any], *, ci: str = "applies", earlier: str = "MERGED", issues: Any = ()) -> None:
        self.data, self.ci, self.earlier, self.issues = data, ci, earlier, issues

    async def graphql(self, query: str, _variables: dict[str, Any]) -> SimpleNamespace:
        if query == outside_ci.QUERY:
            blob = {"name": "ci.yml", "type": "blob", "object": {"text": RUNS, "isTruncated": False}}
            tree = None if self.ci == "none" else {"entries": [blob]}
            named = {"headCommit": {"oid": HEAD}, "baseRef": {"name": BASE}, "defaultBranchRef": {"name": BASE}}
            return SimpleNamespace(data={"repository": {**named, "head": tree, "base": tree, "main": tree}}, issues=())
        if "pullRequest(number: $number)" not in query:
            found = {part.split(":")[0]: {"state": self.earlier} for part in query.split() if part.startswith("p5")}
            return SimpleNamespace(data={"repository": found}, issues=())
        return SimpleNamespace(data=self.data, issues=self.issues)

    async def rest(self, path: str, _params: dict[str, Any]) -> SimpleNamespace:
        assert path == f"/repos/{REPO.lower()}/actions/workflows"
        return SimpleNamespace(data={"total_count": 0, "workflows": []})

    async def actions_enabled(self, _repo: str) -> bool:
        if self.ci == "unread":
            raise GitHubAppError("forbidden", message="dfx_app permission_missing")
        if self.ci == "throttled":
            raise GitHubAppError("throttled")
        return self.ci != "off"


@pytest.fixture(autouse=True)
def forgotten() -> None:
    """No verdict of another test is known (`outside_ci.MEMO`)."""
    outside_ci.MEMO.kept.clear()


def reads(
    ops: Ops,
    checks: str | None,
    *,
    switches: Any = ON,
    ci: str = "applies",
    earlier: str = "MERGED",
    guard: Any = None,
    issues: Any = (),
    **pull: Any,
) -> None:
    """The next read of the hub as a pass of the reader makes it: GitHub names `checks` at the head (None: no check),
    with `pull` of the pull request changed, `guard` the trusted guard file and `ci`, `earlier` and `issues` of
    `Answers`. No build."""
    ops.hub.clock.advance(2 * outside_read.QUIET_SECONDS)
    rollup = None if checks is None else {"state": checks}
    named = {"isDraft": False, "baseRefName": BASE, "headRefName": "feature/outside", "isCrossRepository": False}
    commits = {"nodes": [{"commit": {"oid": HEAD, "statusCheckRollup": rollup}}]}
    data = {
        "repository": {
            "guard": guard,
            "defaultBranchRef": {"name": BASE},
            "pullRequest": {**ANSWER["repository"]["pullRequest"], **named, "commits": commits, **pull},
        }
    }
    call = outside_read.read_due(
        context(ops, switches),
        Answers(data, ci=ci, earlier=earlier, issues=issues),
        Installation(ops.desk.org),
        outside_read.Budget(),
        after=outside_merge.unchecked,
    )
    assert asyncio.run(call) == int(switches is not HUB_OFF)


def test_the_read_says_that_a_finished_head_without_any_check_is_not_merged(
    ops: Ops, builder: list[Any], frames_sent: list[str]
) -> None:
    """Review 2 of #4766: only green checks start a build, so without one nothing ever named the reason. No build is
    seeded here: the read alone holds the head, once, tells the open page and asks nothing."""
    kept(ops)
    reads(ops, None)
    assert shown(ops) == ("no_checks", "hub")
    assert frames_sent == [str(ops.desk.org)]
    assert build(ops) == 0
    assert merged(ops) == {}
    reads(ops, None)
    assert (shown(ops), frames_sent) == (("no_checks", "hub"), [str(ops.desk.org)])
    assert holds_audited(ops) == [("no_checks", "hub")]
    assert asked(ops) == []


@pytest.mark.parametrize("checks", ["PENDING", "FAILURE", "SUCCESS"])
def test_the_hold_without_checks_ends_with_the_read_that_finds_one(ops: Ops, builder: list[Any], checks: str) -> None:
    kept(ops)
    reads(ops, None)
    reads(ops, checks)
    assert shown(ops) is None
    assert builds(ops) == [(None, None, None, False)]
    assert merged(ops) == {}  # nothing is asked without a build
    reads(ops, "SUCCESS")
    assert build(ops) == 1
    assert merged(ops) == {"asked": 1}


@pytest.mark.parametrize(
    ("change", "who"),
    [
        ({"isCrossRepository": True}, "person"),
        ({"baseRefName": "main"}, "person"),
        ({"baseRefName": "feature/other"}, "person"),
        ({"headRefName": "staging"}, "person"),
        ({"headRefName": "feature/other"}, "hub"),
        ({"headRefName": "fix/#12+a@b"}, "hub"),
        ({"headRefName": "fix/#12+a@b", "isCrossRepository": True}, "person"),
    ],
    ids=["fork", "release-base", "other-base", "path", "feature", "own-branch-out-of-form", "fork-out-of-form"],
)
def test_who_merges_a_head_without_checks_comes_from_the_read(ops: Ops, change: dict[str, Any], who: str) -> None:
    kept(ops)
    reads(ops, None, **change)
    assert shown(ops) == ("no_checks", who)


def test_an_off_leaves_a_head_without_checks_to_a_person(ops: Ops) -> None:
    kept(ops)
    set_to(ops, created_link(ops), "off")
    reads(ops, None)
    assert shown(ops) == ("no_checks", "person")
    person_sets(ops, created_link(ops), "inherit")
    assert shown(ops) == ("no_checks", "hub")


@pytest.mark.parametrize(
    "change",
    [{"isDraft": True}, {"mergeable": "CONFLICTING"}, {"state": "CLOSED"}, {"baseRefName": "a b"}],
    ids=["draft", "conflict", "closed", "unread-base"],
)
def test_a_head_that_lacks_more_than_a_check_is_not_held_for_it(ops: Ops, change: dict[str, Any]) -> None:
    kept(ops)
    reads(ops, None, **change)
    assert builds(ops) == [(None, None, None, False)]
    reads(ops, None)
    assert shown(ops) == ("no_checks", "hub")
    reads(ops, None, **change)
    assert shown(ops) is None


def test_a_head_without_checks_waits_for_its_reviews_first(ops: Ops) -> None:
    kept(ops, review2=False)
    reads(ops, None)
    assert shown(ops) is None


def test_a_mergeability_github_still_computes_ends_no_hold(ops: Ops) -> None:
    """Else each such read would end the hold and the next one audit it again."""
    kept(ops)
    for mergeable in ("MERGEABLE", "UNKNOWN", "MERGEABLE"):
        reads(ops, None, mergeable=mergeable)
        assert shown(ops) == ("no_checks", "hub")
    assert holds_audited(ops) == [("no_checks", "hub")]


@pytest.mark.parametrize(
    ("checks", "change"), [("PENDING", {}), ("SUCCESS", {}), ("FAILURE", {}), (None, {"isDraft": True})]
)
def test_a_check_or_a_draft_ends_the_hold_while_github_computes_the_mergeability(
    ops: Ops, checks: str | None, change: dict[str, Any]
) -> None:
    """Review 1 of #5207: the end waited for a known mergeability, so the page named `no_checks` beside a check."""
    kept(ops)
    reads(ops, None)
    reads(ops, checks, mergeable="UNKNOWN", **change)
    assert shown(ops) is None


def test_a_retargeted_head_without_checks_keeps_its_hold_at_the_new_base(ops: Ops) -> None:
    kept(ops)
    reads(ops, None)
    reads(ops, None, baseRefName="main")
    assert shown(ops) == ("no_checks", "person")
    assert builds(ops) == [(HEAD, "main", "held:no_checks", True)]


@pytest.mark.parametrize("switches", [HUB_OFF, EXECUTOR_OFF], ids=["hub-off", "executor-off"])
def test_with_a_switch_off_no_read_holds_a_head_without_checks(ops: Ops, switches: Any) -> None:
    kept(ops)
    reads(ops, None, switches=switches)
    assert builds(ops) == [(None, None, None, False)]


@pytest.mark.parametrize(
    ("facts", "review2", "base", "reason"),
    [
        (None, False, BASE, "review2"),
        (None, True, "main", "release_base"),
        (None, True, "staging", "release_base"),
        (None, True, "master", "release_base"),
        (guardless(mergeable=False), True, BASE, "not_mergeable"),
        (guardless(changes_requested=True), True, BASE, "changes_requested"),
        # what only a person merges is named alone, never before a rule a person waits for as well
        (guardless(protected=True), True, BASE, "protected_path"),
        (guardless(protected=True, fork=True), True, BASE, "fork"),
        (guardless(protected=True, fork=True, wording=False), True, BASE, "pr_text"),
    ],
)
def test_a_head_the_conditions_hold_back_keeps_its_reason_and_asks_nothing(
    ops: Ops, facts: Any, review2: bool, base: str, reason: str
) -> None:
    ready(ops, facts, review2=review2, base=base)
    assert merged(ops) == {reason: 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, f"held:{reason}")]


def test_the_wait_for_a_person_holds_the_merge_until_a_person_ended_it(ops: Ops) -> None:
    """ADR-695, addendum of 2026-12-25: the wait is a row of the hub, and its end alone lets the hub ask."""
    ready(ops)
    person_waits.wait(ops.desk, table="pull_record_pull", number=NUMBER)
    assert merged(ops) == {"waits_for": 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, "held:waits_for")]
    built(ops)
    assert merged(ops) == {"waits_for": 1}  # a new build ends no wait
    person_waits.end(ops.desk, table="pull_record_pull", number=NUMBER)
    built(ops)
    assert merged(ops) == {"asked": 1}


def created_link(ops: Ops) -> tuple[str, int, str]:
    """The key of the link the creation of `REPO#544` made, which its device named."""
    [(wg, epoch, link_tag)] = ops.desk.rows(
        "SELECT l.wg_id::text, l.epoch, l.tag FROM hub.pr_link l JOIN hub.pr_link_pull n USING (wg_id, epoch, tag)"
        " WHERE n.repo = %s AND n.number = %s",
        REPO.lower(),
        NUMBER,
    )
    return str(wg), int(epoch), str(link_tag)


def set_to(ops: Ops, key: tuple[str, int, str], value: str) -> None:
    """The auto-merge setting of a link, as its row keeps it."""
    ops.desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, '{}', %s, now()) ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET setting = %s",
        *key,
        value,
        ops.scene.writer.id,
        value,
    )


def another_link(ops: Ops, task: str, *, number: int | None = NUMBER, wg: str | None = None) -> tuple[str, int, str]:
    """A link of `task` under another key epoch, named as the pull request `number` of `REPO` (None: without a name)."""
    key = (created_link(ops)[0] if wg is None else wg, 2, tag(new_id()))
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, %s, %s, %s, %s, now())",
        *key,
        task,
        new_id(),
    )
    if number is not None:
        ops.desk.execute(
            "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'device', now())",
            *key,
            ops.desk.org,
            REPO.lower(),
            number,
        )
    return key


def person_sets(ops: Ops, key: tuple[str, int, str], value: str) -> dict[str, Any]:
    """A person's setting of the link (`automerge.store.set_link`); the link's answer."""
    with ops.hub.pool.connection() as connection, connection.transaction():
        return automerge.set_link(
            connection,
            UUID(str(ops.scene.writer.id)),
            UUID(key[0]),
            key[1],
            key[2],
            setting=value,
            conditions=None,
            now=ops.hub.clock(),
        )


def setting_of(ops: Ops, key: tuple[str, int, str]) -> str:
    [(found,)] = ops.desk.rows(
        "SELECT setting FROM hub.pr_link_auto_merge WHERE wg_id = %s AND epoch = %s AND tag = %s", *key
    )
    return str(found)


def test_an_off_of_the_only_link_holds_the_merge_until_a_person_takes_it_back(ops: Ops, builder: list[Any]) -> None:
    """Red before: a setting row outside the core list keeps no pull request, so nothing found the `off`."""
    ready(ops)
    key = created_link(ops)
    set_to(ops, key, "off")
    assert merged(ops) == {"opt_out": 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, "held:opt_out")]
    assert shown(ops) == ("opt_out", "person")
    assert holds_audited(ops) == [("opt_out", "person")]
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    assert build(ops) == 0  # while it stands, its age makes no build due
    person_sets(ops, key, "inherit")
    assert build(ops) == 1
    assert merged(ops) == {"asked": 1}


@pytest.mark.parametrize("named", [True, False], ids=["named", "unnamed"])
def test_the_hold_ends_with_the_setting_that_takes_the_last_off_back(ops: Ops, named: bool) -> None:
    """Review 2 of #4723: the page said that a person must merge until a build of the hour's budget came. Now the
    setting ends the hold itself, and the build that is still fresh is asked without another one."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    key = created_link(ops) if named else another_link(ops, task, number=None)
    set_to(ops, key, "off")
    assert merged(ops) == {"opt_out": 1}
    assert build(ops, budget=0) == 0
    person_sets(ops, key, "inherit")
    assert (marks(ops), shown(ops)) == ([(None, None)], None)
    assert merged(ops) == {"asked": 1}


def test_a_setting_that_leaves_another_off_ends_no_hold(ops: Ops) -> None:
    ready(ops)
    key = created_link(ops)  # before the other link has the same name
    set_to(ops, another_link(ops, ops.session()[0], wg=new_id()), "off")
    assert merged(ops) == {"opt_out": 1}
    person_sets(ops, key, "inherit")
    assert shown(ops) == ("opt_out", "person")
    assert merged(ops) == {}
    assert marks(ops) == [(None, "held:opt_out")]


@pytest.mark.parametrize("ended_by", ["merged", "named"])
def test_the_job_ends_a_hold_that_no_setting_ended(ops: Ops, ended_by: str) -> None:
    """The last `off` may also end by a name of another pull request or with its link: the next pass of the job ends
    the hold, with no build."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    key = another_link(ops, task, number=None)
    set_to(ops, key, "off")
    assert merged(ops) == {"opt_out": 1}
    if ended_by == "merged":
        ops.desk.execute(
            "UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now() WHERE epoch = 2"
        )
    else:
        ops.desk.execute(
            "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_by, named_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'member', %s, now())",
            *key,
            ops.desk.org,
            REPO.lower(),
            OTHER,
            ops.scene.writer.id,
        )
    assert merged(ops) == {"asked": 1}


def test_a_hold_no_off_holds_any_more_ends_also_while_the_checks_run_again(ops: Ops) -> None:
    """Review 2 of #4791: the last `off` ended after the checks turned pending, so the row was not ready for its merge,
    its hold stayed and the page went on to say that a person must merge."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    set_to(ops, another_link(ops, task, number=None), "off")
    assert merged(ops) == {"opt_out": 1}
    read(ops, {**READ, "checks": "pending"})
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)  # no fresh build is left that the same pass could judge
    ops.desk.execute("UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now()")
    assert shown(ops) == ("opt_out", "person")
    assert merged(ops) == {}
    assert (marks(ops), shown(ops)) == ([(None, None)], None)


@pytest.mark.parametrize("by", ["setting", "job"])
def test_the_open_page_hears_at_once_that_the_hold_ended(ops: Ops, monkeypatch: pytest.MonkeyPatch, by: str) -> None:
    """KONZEPT E-105: the end of the hold is a change the open page shows, whoever ends it; a setting that ends none
    sends nothing."""
    ready(ops)
    key = created_link(ops)
    set_to(ops, key, "off")
    assert merged(ops) == {"opt_out": 1}
    frames_sent: list[str] = []
    monkeypatch.setattr(frames, "send", lambda orgs: frames_sent.extend(str(org) for org in orgs))
    monkeypatch.setattr(linkstates, "store_later", lambda *_args, **_kwargs: None)  # the lists send the same frame
    path = f"/v1/workgroups/{key[0]}/pr-links/{key[1]}/{key[2]}/auto-merge"
    if by == "setting":
        assert ops.scene.writer.browser.put(path, json={"setting": "inherit"}).status_code == 200
        assert frames_sent == [str(ops.desk.org)]
        assert ops.scene.writer.browser.put(path, json={"setting": "inherit"}).status_code == 200
    else:
        set_to(ops, key, "inherit")
        ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
        assert merged(ops) == {}
    assert frames_sent == [str(ops.desk.org)]


@pytest.fixture
def frames_sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The organizations told with the frame `pulls` by the writers themselves (the lists send the same one later)."""
    sent: list[str] = []
    monkeypatch.setattr(frames, "send", lambda orgs: sent.extend(str(org) for org in orgs))
    monkeypatch.setattr(linkstates, "store_later", lambda *_args, **_kwargs: None)
    return sent


@pytest.mark.parametrize("named", [True, False], ids=["named", "unnamed"])
def test_who_can_merge_a_held_build_follows_the_setting_of_any_link(
    ops: Ops, frames_sent: list[str], named: bool
) -> None:
    """Review 1 of #4788: the page went on to say that the hub merges it after a person had set a link `off`. The
    setting writes it again in its own transaction, both ways, and tells the open page."""
    ready(ops, guardless(wording=False))
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    key = created_link(ops) if named else another_link(ops, task, number=None)
    assert merged(ops) == {"pr_text": 1}
    assert shown(ops) == ("pr_text", "hub")
    path = f"/v1/workgroups/{key[0]}/pr-links/{key[1]}/{key[2]}/auto-merge"
    for setting, merger in (("off", "person"), ("inherit", "hub")):
        frames_sent.clear()
        assert ops.scene.writer.browser.put(path, json={"setting": setting}).status_code == 200
        assert shown(ops) == ("pr_text", merger)
        assert frames_sent == [str(ops.desk.org)]
    frames_sent.clear()
    assert ops.scene.writer.browser.put(path, json={"setting": "inherit"}).status_code == 200
    assert frames_sent == []
    assert holds_audited(ops) == [("pr_text", "hub")]  # the reason is the same hold, audited once


def test_who_can_merge_a_held_build_follows_the_role_of_its_person(ops: Ops, frames_sent: list[str]) -> None:
    """Review 1 of #4788: the role counts with the entry that gives it, and the open page is told; a change the hub
    wrote no entry for is taken over by the next pass of the job."""
    task, _session = kept(ops, admin=False)
    read(ops, READ)
    built(ops, guardless(wording=False))
    assert merged(ops) == {"pr_text": 1}
    assert shown(ops) == ("pr_text", "person")
    frames_sent.clear()
    draft, admin = ops.scene.draft, ops.scene.admin
    draft.add("role", admin, subject=ops.scene.writer.id, role="admin")
    answer = draft.post(admin)
    assert answer.status_code == 200, answer.text
    assert shown(ops) == ("pr_text", "hub")
    assert frames_sent == [str(ops.desk.org)]
    by_admin(ops, task, admin=False)
    assert shown(ops) == ("pr_text", "hub")
    assert merged(ops) == {}
    assert shown(ops) == ("pr_text", "person")
    assert frames_sent == [str(ops.desk.org)] * 2


def test_an_entry_that_changes_no_admin_tells_nobody(ops: Ops, frames_sent: list[str]) -> None:
    ready(ops, guardless(wording=False))
    assert merged(ops) == {"pr_text": 1}
    frames_sent.clear()
    draft, admin = ops.scene.draft, ops.scene.admin
    draft.add("grant", admin, subject=ops.scene.reader.id, wg=ops.scene.wg, access="write")
    answer = draft.post(admin)
    assert answer.status_code == 200, answer.text
    assert (shown(ops), frames_sent) == (("pr_text", "hub"), [])


def test_what_only_a_person_merges_stays_with_a_person_after_any_setting(ops: Ops) -> None:
    """A protected path is no matter of a link or a role: no setting hands such a pull request to the hub."""
    ready(ops, guardless(protected=True))
    assert merged(ops) == {"protected_path": 1}
    for setting in ("off", "inherit"):
        person_sets(ops, created_link(ops), setting)
        assert shown(ops) == ("protected_path", "person")


@pytest.mark.parametrize("off", ["older", "newer"])
@pytest.mark.parametrize("named", [True, False], ids=["named", "unnamed"])
def test_an_off_of_any_link_holds_the_whole_pull_request(ops: Ops, off: str, named: bool) -> None:
    """Two links of one task to one pull request under two key epochs, `off` on one and `inherit` on the other: it
    holds whichever has it, also while the hub has no name of the second link."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    newer, older = created_link(ops), another_link(ops, task, number=NUMBER if named else None)
    set_to(ops, older, "off" if off == "older" else "inherit")
    set_to(ops, newer, "off" if off == "newer" else "inherit")
    assert merged(ops) == {"opt_out": 1}
    assert asked(ops) == []
    with ops.hub.pool.connection() as connection:
        links = automerge.links(connection, [older, newer])
    assert links[older if off == "older" else newer].setting == "off"
    if named:  # each link of the pull request shows the setting that holds
        assert {link.setting for link in links.values()} == {"off"}


@pytest.mark.parametrize(
    ("bound", "outcome"),
    [
        ("other_task", "opt_out"),
        ("other_workgroup", "opt_out"),
        ("same_group", "opt_out"),
        ("closed", "opt_out"),
        ("merged", "asked"),
        ("other_pull", "asked"),
        ("strangers", "asked"),
    ],
)
def test_which_links_hold_the_pull_request(ops: Ops, bound: str, outcome: str) -> None:
    """An `off` holds from every task and workgroup, from an unnamed link marked same, and from one booked `closed`
    (it may be reopened); not from a `merged` one, one of another pull request, or an unnamed one of a stranger."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    stranger, _session = ops.session()
    named = {"same_group": None, "strangers": None, "other_pull": OTHER}.get(bound, NUMBER)
    owner_task = stranger if bound in ("other_task", "same_group", "strangers") else task
    key = another_link(ops, owner_task, number=named, wg=new_id() if bound == "other_workgroup" else None)
    set_to(ops, key, "off")
    if bound == "same_group":
        _wg, epoch, link_tag = created_link(ops)
        ops.desk.execute("UPDATE hub.pr_link SET same_epoch = %s, same_tag = %s WHERE epoch = 2", epoch, link_tag)
    if bound in ("closed", "merged"):
        ops.desk.execute(
            "UPDATE hub.pr_link SET outcome = %s, outcome_at = now(), outcome_seen_at = now() WHERE epoch = 2", bound
        )
    assert merged(ops) == {outcome: 1}


@pytest.mark.parametrize("known_by", [*(role for role in requests.OWNING_ROLES if role != "created"), "record"])
def test_the_off_of_an_unnamed_link_holds_from_every_task_known_to_have_worked_on_it(ops: Ops, known_by: str) -> None:
    """Review 1 of #4723: the row names only the task that registered it last, so an earlier one is found by its working
    role under a named link (a conflict it resolved or a person's order among them) or by its record of the pull
    request."""
    ready(ops)
    earlier, _session = ops.session()
    unnamed = another_link(ops, earlier, number=None)
    set_to(ops, unnamed, "off")
    if known_by != "record":
        by_person = known_by == "asked"
        ops.desk.execute(
            "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, user_id, role, sealed, at,"
            " created_at) SELECT %s, wg_id, epoch, tag, %s, %s, %s, %s, sealed, at, created_at FROM hub.pr_involvement"
            " WHERE role = 'created' LIMIT 1",
            new_id(),
            earlier,
            None if by_person else new_id(),
            ops.scene.writer.id if by_person else None,
            known_by,
        )
    else:
        ops.desk.execute(
            "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at,"
            " run, passes, models, blockers, todos, hints) SELECT %s, org_id, wg_id, pull_id, number, kind, %s, %s, %s,"
            " at, run, passes, models, blockers, todos, hints FROM hub.pull_record WHERE run = 1 LIMIT 1",
            new_id(),
            "0" * 40,
            new_id(),
            earlier,
        )
    assert merged(ops) == {"opt_out": 1}
    assert asked(ops) == []
    person_sets(ops, unnamed, "inherit")  # the setting ends the hold itself, whatever made the link one of its own
    assert shown(ops) is None


def tied(ops: Ops, key: tuple[str, int, str], task: str, full_name: str, number: int) -> str:
    """The link `key` of `task` is tied to the pull request `number` of `full_name`, a repository the organization
    listed once: an involvement row with a task link, as an operation writes it. The repository's ID."""
    repo, involvement = new_id(), new_id()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at) VALUES (%s, %s, %s, now(), now())",
        repo,
        ops.desk.org,
        full_name,
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT %s, %s, %s, %s, task_id, session_id, 'pushed', sealed, at, created_at FROM hub.pr_involvement"
        " WHERE role = 'created' LIMIT 1",
        involvement,
        *key,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pushed', 'operation', now())",
        involvement,
        ops.desk.org,
        repo,
        number,
        task,
        new_id(),
        new_id(),
    )
    return repo


@pytest.mark.parametrize(
    ("full_name", "number", "outcome"),
    [("example-org/another-core", NUMBER, "asked"), (REPO.lower(), OTHER, "asked"), (REPO.lower(), NUMBER, "opt_out")],
    ids=["another-repository", "another-number", "this-one-listed-once"],
)
def test_a_link_tied_to_another_core_pull_request_holds_it_and_not_the_one_it_is_named_as(
    ops: Ops, full_name: str, number: int, outcome: str
) -> None:
    """Review 1 of #4723: what the link's task did ties it to a core pull request, so a wrong name does not carry its
    `off` to this one, neither for the merge nor for what the other links show. A tie to this very pull request, from
    when the organization listed the repository, keeps the `off`."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    own, wrong = created_link(ops), another_link(ops, task)
    repo = tied(ops, wrong, task, full_name, number)
    set_to(ops, wrong, "off")
    assert ops.desk.rows("SELECT repo_id::text, number FROM hub.pr_link_auto_merge WHERE epoch = 2") == [(repo, number)]
    with ops.hub.pool.connection() as connection:
        shows = automerge.links(connection, [own])[own].setting
    assert shows == ("off" if outcome == "opt_out" else "inherit")
    assert merged(ops) == {outcome: 1}
    # a person's `inherit` of the other link takes back exactly the `off` that holds this pull request
    person_sets(ops, own, "inherit")
    assert setting_of(ops, wrong) == ("inherit" if outcome == "opt_out" else "off")
    assert merged(ops) == ({"asked": 1} if outcome == "opt_out" else {})


def test_a_persons_inherit_takes_back_no_off_of_a_group_tied_to_another_pull_request(ops: Ops) -> None:
    """Review 1 of #4791: one link of a group marked same is named as this pull request, another one is tied to a core
    pull request, so the group's unnamed `off` may be that one's; the `inherit` of a third link leaves it."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    own = created_link(ops)
    named, elsewhere, unnamed = (another_link(ops, task, number=name, wg=own[0]) for name in (NUMBER, NUMBER, None))
    for key in (elsewhere, unnamed):
        marked(ops, key, named)
    for key in (named, unnamed):
        set_to(ops, key, "off")
    tied(ops, elsewhere, task, "example-org/another-core", NUMBER)
    person_sets(ops, own, "inherit")
    assert [setting_of(ops, key) for key in (named, unnamed)] == ["inherit", "off"]


@pytest.mark.parametrize(("apart", "stays"), [(True, "off"), (False, "inherit")], ids=["two-pulls", "one-pull"])
def test_a_group_without_a_name_tied_to_different_pull_requests_keeps_the_off_of_its_untied_link(
    ops: Ops, apart: bool, stays: str
) -> None:
    """Review 1 of #4791: no link of the group has a name, two are tied to different core pull requests, so the third
    one may be either; a person's word for one of them took back its `off`."""
    ready(ops)
    task, _session = ops.session()
    first, second, untied = (another_link(ops, task, number=None) for _ in range(3))
    for key in (second, untied):
        marked(ops, key, first)
    tied(ops, first, task, "example-org/first-core", NUMBER)
    if apart:
        tied(ops, second, task, "example-org/second-core", NUMBER)
    set_to(ops, untied, "off")
    person_sets(ops, first, "inherit")
    assert setting_of(ops, untied) == stays


def test_an_unnamed_link_tied_to_this_very_pull_request_holds_it(ops: Ops) -> None:
    """Review 1 of #4791: the executor refused the merge for such an `off` from when the organization listed the
    repository, while the job had asked for it, so the head's one ask was gone and the page named no reason."""
    ready(ops)
    stranger, _session = ops.session()
    unnamed = another_link(ops, stranger, number=None)
    tied(ops, unnamed, stranger, REPO.lower(), NUMBER)
    set_to(ops, unnamed, "off")
    assert merged(ops) == {"opt_out": 1}
    assert asked(ops) == []
    assert shown(ops) == ("opt_out", "person")
    person_sets(ops, created_link(ops), "inherit")  # the word for the pull request reaches what is tied to it
    assert setting_of(ops, unnamed) == "inherit"
    assert shown(ops) is None
    assert merged(ops) == {"asked": 1}


@pytest.mark.parametrize("by", ["named", "tied"])
def test_an_off_marked_same_with_a_tied_link_holds_and_is_taken_back_with_the_pull_request(ops: Ops, by: str) -> None:
    """Review 1 of #4956: neither link of the group has a name, one is tied to this pull request from when the
    organization listed the repository, so the other one's `off` is this pull request's as well."""
    ready(ops)
    stranger, _session = ops.session()
    named, first, unnamed = created_link(ops), *(another_link(ops, stranger, number=None) for _ in range(2))
    marked(ops, unnamed, first)
    tied(ops, first, stranger, REPO.lower(), NUMBER)
    set_to(ops, unnamed, "off")
    assert merged(ops) == {"opt_out": 1}
    assert asked(ops) == []
    with ops.hub.pool.connection() as connection:
        links = automerge.links(connection, [named, first, unnamed])
    assert {link.setting for link in links.values()} == {"off"}
    person_sets(ops, named if by == "named" else first, "inherit")
    assert setting_of(ops, unnamed) == "inherit"
    assert shown(ops) is None
    assert merged(ops) == {"asked": 1}


@pytest.mark.parametrize("watched", [True, False], ids=["watched", "unwatched"])
def test_a_tie_by_the_watch_row_of_a_link_counts_like_one_by_its_involvement(ops: Ops, watched: bool) -> None:
    """The second source of `held.TIE`: the watch row names the pull request and the task of the link worked on it."""
    ready(ops)
    stranger, _session = ops.session()
    other, first, unnamed = (another_link(ops, stranger, number=None) for _ in range(3))
    marked(ops, unnamed, first)
    repo = tied(ops, other, stranger, REPO.lower(), NUMBER)
    set_to(ops, unnamed, "off")
    if watched:
        ops.desk.execute(
            "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
            " VALUES (%s, %s, %s, 'clean', now(), now(), %s, %s)",
            *first,
            repo,
            NUMBER,
        )
    assert merged(ops) == {"opt_out" if watched else "asked": 1}


@pytest.mark.parametrize("number", [NUMBER, OTHER])
def test_a_lone_link_tied_only_by_its_watch_row_shows_the_off_of_its_pull_request(ops: Ops, number: int) -> None:
    """Review 2 of #4999: no name, no mark and no involvement row of its own, only the watch row and its task say which
    pull request the link is, so it showed `inherit` while the `off` of the named link held the merge."""
    ready(ops)
    stranger, _session = ops.session()
    other, lone = (another_link(ops, stranger, number=None) for _ in range(2))
    repo = tied(ops, other, stranger, REPO.lower(), number)
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
        " VALUES (%s, %s, %s, 'clean', now(), now(), %s, %s)",
        *lone,
        repo,
        number,
    )
    set_to(ops, created_link(ops), "off")
    with ops.hub.pool.connection() as connection:
        shows = automerge.links(connection, [lone])[lone].setting
    assert shows == ("off" if number == NUMBER else "inherit")
    assert merged(ops) == {"opt_out": 1}


def watch_tied(ops: Ops, key: tuple[str, int, str], task: str, number: int) -> None:
    """Only the watch row of the link `key` of `task` and the task's work say that it is the pull request `number` of
    `REPO`, which the organization listed once; another link of the task did that work."""
    repo = tied(ops, another_link(ops, task, number=None, wg=key[0]), task, REPO.lower(), number)
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
        " VALUES (%s, %s, %s, 'clean', now(), now(), %s, %s)",
        *key,
        repo,
        number,
    )


@pytest.mark.parametrize(
    ("name", "number", "outcome"), [(OTHER, NUMBER, "opt_out"), (NUMBER, OTHER, "asked")], ids=["this-one", "another"]
)
def test_an_off_holds_the_pull_request_the_watch_row_of_its_link_names_whatever_its_name_says(
    ops: Ops, name: int, number: int, outcome: str
) -> None:
    """Review 2 of #5264: the tie by a watch row goes before the name, as one by an involvement row does. The `off` was
    lost for the pull request the link is tied to, and held the one it is only named as."""
    ready(ops)
    stranger, _session = ops.session()
    own = created_link(ops)
    wrong = another_link(ops, stranger, number=name, wg=own[0])
    watch_tied(ops, wrong, stranger, number)
    set_to(ops, wrong, "off")
    with ops.hub.pool.connection() as connection:
        shows = automerge.links(connection, [own])[own].setting
    assert shows == ("off" if outcome == "opt_out" else "inherit")
    assert merged(ops) == {outcome: 1}
    if outcome == "opt_out":
        outside_follow.settle(ops.hub.pool, UUID(str(ops.desk.org)))
        assert shown(ops) == ("opt_out", "person")  # `requests.RELEASE` finds the same `off`
    person_sets(ops, own, "inherit")
    assert setting_of(ops, wrong) == ("inherit" if outcome == "opt_out" else "off")
    assert merged(ops) == ({"asked": 1} if outcome == "opt_out" else {})


@pytest.mark.parametrize("by", ["a task of both", "a mark"])
def test_an_unnamed_off_its_watch_row_ties_to_another_pull_request_lets_this_one_go(ops: Ops, by: str) -> None:
    """Review 2 of #5367: only as long as nothing says which pull request the link is, its `off` holds every one of its
    task and of its group. Its watch row ties it to another one now, so the hold here ends, and a build after it holds
    nothing either."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    own = created_link(ops)
    owner_task = task if by == "a task of both" else ops.session()[0]
    unnamed = another_link(ops, owner_task, number=None, wg=own[0])
    if by == "a mark":
        marked(ops, unnamed, own)
    set_to(ops, unnamed, "off")
    assert merged(ops) == {"opt_out": 1}
    watch_tied(ops, unnamed, owner_task, OTHER)
    outside_follow.settle(ops.hub.pool, UUID(str(ops.desk.org)))
    assert shown(ops) is None
    assert merged(ops) == {"asked": 1}
    assert setting_of(ops, unnamed) == "off"


def test_a_persons_inherit_reaches_the_pull_request_the_watch_row_names_and_not_the_one_of_the_name(ops: Ops) -> None:
    """Review 2 of #5264: the word for a link named as one pull request and tied to another took back the `off` of a
    third link of the name, and left the one of the pull request the link is."""
    ready(ops)
    stranger, _session = ops.session()
    own = created_link(ops)
    wrong, beside = (another_link(ops, stranger, number=OTHER) for _ in range(2))
    watch_tied(ops, wrong, stranger, NUMBER)
    for key in (own, beside):
        set_to(ops, key, "off")
    person_sets(ops, wrong, "inherit")
    assert [setting_of(ops, key) for key in (own, beside)] == ["inherit", "off"]


def test_an_off_marked_same_with_a_link_tied_to_another_pull_request_holds_nothing_here(ops: Ops) -> None:
    ready(ops)
    stranger, _session = ops.session()
    first, unnamed = (another_link(ops, stranger, number=None) for _ in range(2))
    marked(ops, unnamed, first)
    tied(ops, first, stranger, REPO.lower(), OTHER)
    set_to(ops, unnamed, "off")
    person_sets(ops, created_link(ops), "inherit")
    assert setting_of(ops, unnamed) == "off"
    assert merged(ops) == {"asked": 1}


def test_a_persons_word_for_a_tied_link_without_a_name_reaches_the_named_ones(ops: Ops) -> None:
    """The tie names the pull request of a link whose group has no name (`requests.LINK_PULL`)."""
    ready(ops)
    stranger, _session = ops.session()
    named, unnamed = created_link(ops), another_link(ops, stranger, number=None)
    tied(ops, unnamed, stranger, REPO.lower(), NUMBER)
    set_to(ops, named, "off")
    assert merged(ops) == {"opt_out": 1}
    person_sets(ops, unnamed, "inherit")
    assert (setting_of(ops, named), shown(ops)) == ("inherit", None)


def test_a_head_asked_before_stays_with_a_person_after_its_last_off(ops: Ops) -> None:
    """Review 1 of #4791: the hub asks once per head, so the end of the `off` leaves such a head to a person; the page
    showed no hold until a build of the hour's budget said so again."""
    ready(ops)
    key = created_link(ops)
    set_to(ops, key, "off")
    assert merged(ops) == {"opt_out": 1}
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_asked = merge_head, merge_by = 'person'")
    person_sets(ops, key, "inherit")
    assert marks(ops) == [(HEAD, "held:asked")]
    assert shown(ops) == ("asked", "person")
    assert merged(ops) == {}
    assert asked(ops) == []


@pytest.fixture
def followed(ops: Ops, frames_sent: list[str], monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The job `records.outside_follow` runs as soon as a writer wakes it; the frames `pulls` it sent."""

    def wake(name: str) -> None:
        assert name == outside_hold.FOLLOW_JOB
        outside_follow.settle(ops.hub.pool, UUID(str(ops.desk.org)))

    monkeypatch.setattr(outside_hold, "wake_job", wake)
    return frames_sent


@pytest.mark.parametrize("ended_by", ["name", "merged", "removed"])
def test_the_page_hears_at_once_of_a_hold_that_no_setting_ended(ops: Ops, followed: list[str], ended_by: str) -> None:
    """Review 1 of #4791 (KONZEPT E-105): the end of the last `off` by a name, a merged or a removed link waited for the
    next pass, up to ten seconds."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    wg, epoch, link_tag = key = created_link(ops) if ended_by == "merged" else another_link(ops, task, number=None)
    set_to(ops, key, "off")
    assert merged(ops) == {"opt_out": 1}
    followed.clear()
    browser = ops.scene.writer.browser
    if ended_by == "name":
        item = {"epoch": epoch, "tag": link_tag, "repo": REPO, "number": OTHER}
        answer = browser.post(f"/v1/workgroups/{wg}/pr-links/pulls", json={"items": [item]})
    elif ended_by == "removed":
        ops.desk.execute(
            "UPDATE hub.pr_link SET session_id = NULL, linked_by = %s WHERE epoch = 2", ops.scene.writer.id
        )
        answer = browser.delete(f"/v1/workgroups/{wg}/pr-links/{epoch}/{link_tag}")
    else:
        [(session,)] = ops.desk.rows("SELECT session_id::text FROM hub.pr_link WHERE tag = %s", link_tag)
        ops.hub.clock.advance(1)
        report = {"session_id": session, "epoch": epoch, "tag": link_tag, "outcome": "merged"}
        items = [{**report, "at": format_time(ops.hub.clock())}]
        answer = ops.fleet.client(ops.device).post("/v1/device/pr-outcomes", json={"items": items})
    assert answer.status_code == 200, answer.text
    assert shown(ops) is None
    assert followed == [str(ops.desk.org)]


@pytest.mark.parametrize("ended_by", ["report", "title"])
def test_the_page_hears_at_once_that_a_watch_row_ties_an_off_to_another_pull_request(
    checkpoints: Checkpoints, ops: Ops, followed: list[str], monkeypatch: pytest.MonkeyPatch, ended_by: str
) -> None:
    """Review 1 of #5441 (KONZEPT E-105): the tie of an unnamed `off` to another pull request ended the hold here only
    with the next pass, up to ten seconds later. It is complete with the report that names the pull request or with the
    title that names the task, whichever comes last."""
    monkeypatch.setattr(linkstates, "MOVED", threading.Event())
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    wg, epoch, link_tag = key = another_link(ops, task, number=None)
    set_to(ops, key, "off")
    assert merged(ops) == {"opt_out": 1}
    repo = watch_pull.core_repo(checkpoints, "example-org/another-core")
    pull = {"repo": "example-org/another-core", "number": watch_pull.NUMBER}
    item = {"wg_id": wg, "epoch": epoch, "tag": link_tag, "state": "clean", "conflict_key": None, "pull": pull}
    if ended_by == "report":
        watch_pull.tied(checkpoints, repo, task)
    followed.clear()
    answer = ops.fleet.client(ops.device).post("/v1/device/pr-watch", json={"items": [item]})
    assert answer.status_code == 200, answer.text
    assert answer.json()["items"][0]["found"]
    if ended_by == "title":
        assert (shown(ops), followed) == (("opt_out", "person"), [])
        watch_pull.tied(checkpoints, repo, task)
        handoff.enqueue(handoff.Reads((), moved=True))  # as after the delivery that wrote this tie
    assert shown(ops) is None
    assert followed == [str(ops.desk.org)]


def test_the_page_hears_at_once_that_a_person_asked_a_task_with_an_off(ops: Ops, followed: list[str]) -> None:
    """Review 1 of #4956: a person asks another task to work on the pull request, whose unnamed link is set `off`, so a
    person merges it from then on."""
    ready(ops, guardless(wording=False))
    stranger, _session = ops.session()
    set_to(ops, another_link(ops, stranger, number=None), "off")
    assert merged(ops) == {"pr_text": 1}
    assert shown(ops) == ("pr_text", "hub")
    followed.clear()
    _wg, epoch, link_tag = created_link(ops)
    assert ask(ops, stranger, epoch=epoch, tag=link_tag)[0] == 201
    assert shown(ops) == ("pr_text", "person")
    assert followed == [str(ops.desk.org)]


@pytest.mark.parametrize("by", ["mark", "record"])
def test_the_page_hears_at_once_that_an_off_became_this_pull_requests(ops: Ops, followed: list[str], by: str) -> None:
    """Review 1 of #4791: a mark or a record of its task makes the `off` of an unnamed link hold this pull request, so a
    person merges it from then on."""
    hold = "pr_text" if by == "mark" else "review2"  # the record is the Review 2 that is still missing
    ready(ops, guardless(wording=by != "mark"), review2=by == "mark")
    stranger, session = ops.session()
    wg, epoch, link_tag = key = another_link(ops, stranger, number=None)
    set_to(ops, key, "off")
    assert merged(ops) == {hold: 1}
    assert shown(ops) == (hold, "hub")
    followed.clear()
    if by == "mark":
        _wg, named_epoch, named_tag = created_link(ops)
        places = [{"epoch": epoch, "tag": link_tag}, {"epoch": named_epoch, "tag": named_tag}]
        answer = ops.scene.writer.browser.post(f"/v1/workgroups/{wg}/pr-links/same", json={"places": places})
        assert answer.status_code == 200, answer.text
    else:
        recorded = ops.register(verdict(ops, session, repo=REPO, number=NUMBER, run=2, findings=[])).json()
        assert told(recorded) == ACCEPTED
    assert shown(ops) == (hold, "person")
    assert followed == [str(ops.desk.org)]


def test_holds_beyond_the_limit_of_one_statement_end_at_once(ops: Ops, frames_sent: list[str]) -> None:
    """Review 1 of #4791: what one statement left waited for the next pass; now one transaction follows the other."""
    ready(ops)
    key = created_link(ops)
    set_to(ops, key, "off")
    assert merged(ops) == {"opt_out": 1}
    more = requests.RELEASE_ROWS + 10
    ops.desk.execute(
        "INSERT INTO hub.pull_record_pull SELECT (jsonb_populate_record(p, jsonb_build_object("
        "'id', gen_random_uuid(), 'number', p.number + n))).* FROM hub.pull_record_pull p, generate_series(1, %s) n",
        more,
    )
    set_to(ops, key, "inherit")
    frames_sent.clear()
    done = outside_follow.settle(ops.hub.pool, UUID(str(ops.desk.org)))
    assert (len(set(done.ended)), done.left) == (more + 1, frozenset())
    assert set(marks(ops)) == {(None, None)}
    assert frames_sent == [str(ops.desk.org)] * 2


def test_in_a_listed_repository_only_the_named_links_of_the_old_row_hold(ops: Ops) -> None:
    """Review 1 of #4723: the row of a repository listed later stays, and an unnamed `off` of its task may be another
    pull request's; a named one is this pull request's and still holds."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    set_to(ops, another_link(ops, task, number=None), "off")
    pull = {"org": UUID(str(ops.desk.org)), "repo": REPO.lower(), "number": NUMBER}

    def held() -> bool:
        with ops.hub.pool.connection() as connection:
            [(found,)] = connection.execute(f"SELECT {requests.PULL_OFF}", pull).fetchall()
        return bool(found)

    assert held()
    overview(ops)
    assert not held()
    set_to(ops, created_link(ops), "off")
    assert held()


def test_a_persons_inherit_of_an_unnamed_link_frees_the_named_one_marked_same(ops: Ops) -> None:
    """Review 1 of #4723: the link without a name is that of the link it is marked same with."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    named, unnamed = created_link(ops), another_link(ops, task, number=None)
    ops.desk.execute("UPDATE hub.pr_link SET same_epoch = %s, same_tag = %s WHERE epoch = 2", *named[1:])
    set_to(ops, named, "off")
    assert merged(ops) == {"opt_out": 1}
    person_sets(ops, unnamed, "inherit")
    assert setting_of(ops, named) == "inherit"


def marked(ops: Ops, key: tuple[str, int, str], root: tuple[str, int, str]) -> None:
    """The link `key` is marked same with the link `root`."""
    ops.desk.execute(
        "UPDATE hub.pr_link SET same_epoch = %s, same_tag = %s WHERE wg_id = %s AND epoch = %s AND tag = %s",
        *root[1:],
        *key,
    )


def test_a_persons_inherit_of_a_link_with_contradicting_names_frees_no_other_pull_request(ops: Ops) -> None:
    """Review 2 of #4723, its merge blocker: an unnamed link marked same with two links named as different pull requests
    is neither for certain. Before, `inherit` on it took back the `off` of both, also of a link of the second one that
    is no part of the group and that a person had stopped on purpose."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    first = created_link(ops)
    unnamed, second = another_link(ops, task, number=None), another_link(ops, task, number=OTHER)
    beside, apart = another_link(ops, task, number=None), another_link(ops, task, number=OTHER)
    for key in (unnamed, second, beside):
        marked(ops, key, first)
    offs = (first, second, beside, apart)
    for key in offs:
        set_to(ops, key, "off")
    person_sets(ops, unnamed, "inherit")
    assert [setting_of(ops, key) for key in offs] == ["off"] * 4
    # the word for a link with a name of its own reaches the links of that name, not the group's unnamed ones
    person_sets(ops, second, "inherit")
    assert [setting_of(ops, key) for key in offs] == ["off", "inherit", "off", "inherit"]


@pytest.mark.parametrize("off", ["named", "unnamed"])
def test_a_link_marked_same_under_another_epoch_shows_the_off_that_holds(ops: Ops, off: str) -> None:
    """Review 2 of #4723: the hub held the pull request while its other link still showed `inherit`; where the names of
    the group contradict each other, an unnamed link shows its own setting."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    named, unnamed = created_link(ops), another_link(ops, task, number=None)
    marked(ops, unnamed, named)
    set_to(ops, named, "off" if off == "named" else "inherit")
    set_to(ops, unnamed, "off" if off == "unnamed" else "inherit")

    def shows() -> list[str]:
        with ops.hub.pool.connection() as connection:
            links = automerge.links(connection, [named, unnamed])
        return [links[named].setting, links[unnamed].setting]

    assert shows() == ["off", "off"]
    assert merged(ops) == {"opt_out": 1}
    marked(ops, another_link(ops, task, number=OTHER), named)
    assert shows() == (["off", "inherit"] if off == "named" else ["off", "off"])


def test_a_persons_inherit_takes_back_the_off_of_every_link_of_the_pull_request(ops: Ops) -> None:
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    newer, older = created_link(ops), another_link(ops, task)
    set_to(ops, older, "off")
    assert merged(ops) == {"opt_out": 1}
    assert person_sets(ops, newer, "inherit")["setting"] == "inherit"
    assert setting_of(ops, older) == "inherit"
    built(ops)
    assert merged(ops) == {"asked": 1}


def test_the_off_of_an_unnamed_link_stays_until_a_person_sets_that_link(ops: Ops) -> None:
    """It may be another pull request's of the task, so the setting of a second link does not free that one."""
    ready(ops)
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    unnamed = another_link(ops, task, number=None)
    set_to(ops, unnamed, "off")
    person_sets(ops, created_link(ops), "inherit")
    assert setting_of(ops, unnamed) == "off"
    assert merged(ops) == {"opt_out": 1}
    person_sets(ops, unnamed, "inherit")
    built(ops)
    assert merged(ops) == {"asked": 1}


def test_the_executor_refuses_a_queued_request_once_any_link_is_set_off(ops: Ops) -> None:
    """Asked again right before the write: an `off` set after the hub asked for the merge."""
    ready(ops)
    assert merged(ops) == {"asked": 1}
    request = ops.desk.rows(f"SELECT {requests.COLUMNS} FROM hub.merge_request")[0]
    with ops.hub.pool.connection() as connection:
        assert executor._authority(connection, request, ops.hub.clock()) is None
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    set_to(ops, another_link(ops, task), "off")
    with ops.hub.pool.connection() as connection:
        assert executor._authority(connection, request, ops.hub.clock()) == "opt_out"


@dataclasses.dataclass
class Sending(Writer):
    """A writer that calls the request's check right before each send, as `github_writer.AppWriter._call` does: the
    first answer is a 401, so it renews its token and sends again. `during` acts before the send `at`."""

    at: int = 0
    sent: int = 0

    def merge(self, request: Pinned, method: str) -> Written:
        assert request.check is not None
        for turn in range(2):
            if turn == self.at and self.during is not None:
                self.during()
            request.check()
            self.sent += 1
        return super().merge(request, method)


@pytest.mark.parametrize("at", [0, 1, None], ids=["first-token", "renewed-token", "never"])
def test_an_off_set_while_the_writer_gets_its_token_sends_nothing_more(ops: Ops, at: int | None) -> None:
    """Review 2 of #4723: the last check ran before the writer asked its token, so an `off` committed meanwhile, or
    while the token was renewed after a 401, was not seen and the merge was sent."""
    ready(ops)
    assert merged(ops) == {"asked": 1}
    [(version,)] = ops.desk.rows("SELECT policy_version FROM hub.merge_request")
    key = created_link(ops)
    writer = Sending(at=at or 0, during=None if at is None else lambda: set_to(ops, key, "off"))
    executor.run_pass(ops.hub.pool, ops.hub.clock, assessor=Engine(version_now=version), writer=writer)
    assert writer.sent == (2 if at is None else at)
    ended = ("merged", None) if at is None else ("refused", "opt_out")
    assert ops.desk.rows("SELECT state, reason FROM hub.merge_request") == [ended]


def test_a_repository_outside_the_installations_reach_or_listed_asks_nothing(ops: Ops) -> None:
    ready(ops)
    assert merged(ops, Installation(ops.desk.org, reached=False)) == {"out_of_scope": 1}
    built(ops)
    overview(ops)  # listed by the organization for the overview: its pull requests are no longer outside
    assert merged(ops) == {"out_of_scope": 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, "held:out_of_scope")]


def test_a_head_in_no_class_is_asked_only_under_an_authorization_that_lifts_the_class(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready(ops, guardless(change_class="none"))
    assert merged(ops) == {"person": 1}  # no failing rule, but no authorization of the hub's own: a person merges
    assert asked(ops) == []
    # `self_merge` of #2550 lifts the class as a merge order does (`assess.assess`); the order stands for it here, so
    # the test holds on a base branch with and without #2550
    monkeypatch.setattr(outside_merge, "conditions", lambda: Conditions(merge_order=True))
    built(ops, guardless(change_class="none"))
    assert merged(ops) == {"asked": 1}


@pytest.mark.parametrize("on", [True, False], ids=["on", "off"])
def test_the_conditions_take_self_merge_of_2550_where_the_base_branch_has_it(
    monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    monkeypatch.setitem(sys.modules, outside_merge.SELF_MERGE, SimpleNamespace(on=lambda: on))
    assert outside_merge.self_merge() is on
    named = "self_merge" in Conditions.__dataclass_fields__
    changes: dict[str, Any] = {"self_merge": True} if on and named else {}
    assert outside_merge.conditions() == dataclasses.replace(Conditions(), **changes)


def test_without_the_module_of_2550_the_hub_does_not_merge_every_pull_request(monkeypatch: pytest.MonkeyPatch) -> None:
    real = importlib.import_module

    def missing(name: str, package: str | None = None) -> Any:
        # only the module of #2550 is missing: every other import (also a fixture's teardown) works as before
        if name == outside_merge.SELF_MERGE:
            raise ModuleNotFoundError(name)
        return real(name, package)

    monkeypatch.delitem(sys.modules, outside_merge.SELF_MERGE, raising=False)
    monkeypatch.setattr(importlib, "import_module", missing)
    assert outside_merge.self_merge() is False
    assert outside_merge.conditions() == Conditions()


@pytest.mark.parametrize("change_class", ["tests", "none"])
def test_a_members_pull_request_is_kept_for_a_person_until_its_person_is_an_admin(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, builder: list[Any], change_class: str
) -> None:
    """The owner's decision of 2026-12-26 holds in every repository: neither a class nor the hub's merge of every
    finished pull request merges a member's (red on the old state: both did). The kept build is not read again for its
    age while its person is a member, and is once the person is an admin."""
    monkeypatch.setattr(outside_merge, "conditions", lambda: Conditions(self_merge=True))
    task, _session = kept(ops, admin=False)
    read(ops, READ)
    built(ops, guardless(change_class=change_class))
    assert merged(ops) == {"not_admin": 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, "held:not_admin")]
    assert holds_audited(ops) == [("not_admin", "person")]
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    assert build(ops) == 0
    by_admin(ops, task)
    assert build(ops) == 1
    assert merged(ops) == {"asked": 1}


def test_a_task_of_an_admin_that_only_pushed_to_it_does_not_make_it_an_admins(
    ops: Ops, owner: psycopg.Connection[Any]
) -> None:
    """The task that created it counts, not the one that worked on it last (the row's own task)."""
    ready(ops)
    owner.execute("ALTER TABLE hub.pr_involvement DISABLE TRIGGER USER")
    owner.execute("UPDATE hub.pr_involvement SET role = 'pushed' WHERE role = 'created'")
    assert merged(ops) == {"not_admin": 1}
    assert asked(ops) == []


def _beside(ops: Ops, *, admin: bool) -> None:
    """A second creation of the pull request on another link that a member named by hand, of a task of an admin or of a
    person who is none."""
    task, person, other = new_id(), new_id(), tag("beside")
    ops.desk.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', %s, 0)",
        ops.desk.org,
        person,
        "admin" if admin else "member",
    )
    ops.desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', now(), now(), now())",
        task,
        ops.desk.org,
        ops.scene.wg,
        person,
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT %s, wg_id, epoch, %s, %s, %s, role, sealed, at, created_at FROM hub.pr_involvement"
        " WHERE role = 'created' LIMIT 1",
        new_id(),
        other,
        task,
        new_id(),
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_by, named_at)"
        " SELECT wg_id, epoch, %s, org_id, repo, number, 'member', %s, named_at FROM hub.pr_link_pull LIMIT 1",
        other,
        person,
    )


def test_a_name_a_member_gave_a_link_by_hand_proves_no_admins_creation(ops: Ops) -> None:
    """Review 1 of #2786: a member may name any pull request on an admin's link (`agent-platform pr name`), so only a
    name a device wrote proves whose it is. A member's name still counts against an admin."""
    ready(ops)
    ops.desk.execute("UPDATE hub.pr_link_pull SET source = 'member'")
    assert merged(ops) == {"not_admin": 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, "held:not_admin")]


@pytest.mark.parametrize(("admin", "outcome"), [(True, "asked"), (False, "not_admin")])
def test_a_members_name_beside_a_devices_only_counts_against_an_admin(ops: Ops, admin: bool, outcome: str) -> None:
    ready(ops)
    _beside(ops, admin=admin)
    assert merged(ops) == {outcome: 1}


def test_the_executor_assesses_a_request_of_the_origin_on_the_row(ops: Ops) -> None:
    ready(ops)
    now = ops.hub.clock()
    found = outside_merge.assessed(ops.hub.pool, pinned(ops), now, holding, ON)
    assert (found.passes, found.head_sha, found.method, found.reasons) == (
        True,
        HEAD,
        method_of(feature_facts(APP)),
        (),
    )
    [(task,)] = ops.desk.rows("SELECT task_id::text FROM hub.pull_record_pull")
    by_admin(ops, task, admin=False)  # a role that was taken counts at once, also for a request asked before
    assert outside_merge.assessed(ops.hub.pool, pinned(ops), now, holding, ON).reasons == ("not_admin",)
    by_admin(ops, task)
    assert outside_merge.assessed(ops.hub.pool, pinned(ops), now, holding, HUB_OFF).reasons == ("pull_unknown",)
    assert outside_merge.assessed(ops.hub.pool, pinned(ops), now, lambda *_: "merge_criteria", ON).reasons == (
        "merge_criteria",
    )
    built(ops, guardless(checks="none"))
    found = outside_merge.assessed(ops.hub.pool, pinned(ops), now, holding, ON)
    assert (found.passes, found.reasons, found.blockers[:1]) == (False, ("no_checks",), ("no_checks",))
    built(ops, age=hubfacts.MAX_AGE_S + 1)
    assert outside_merge.assessed(ops.hub.pool, pinned(ops), now, holding, ON).reasons == (FACTS_PENDING,)


def test_the_hubs_assessor_routes_the_origin_to_the_row(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def assessed(*args: Any) -> str:
        seen.append(args)
        return "assessed"

    monkeypatch.setattr(outside_merge, "assessed", assessed)
    assessor = engine.HubAssessor(ops.hub.pool, ops.hub.clock, criteria_on_hub=True, criteria=holding, switches=ON)
    assert cast(Any, assessor.assess(pinned(ops))) == "assessed"
    assert [args[1].origin for args in seen] == [OUTSIDE]
    assert assessor.assess(dataclasses.replace(pinned(ops), origin="auto_merge")).reasons == ("pull_unknown",)
    assert len(seen) == 1


def test_the_executor_reads_the_head_base_and_state_of_the_row(ops: Ops) -> None:
    ready(ops)
    assert merged(ops) == {"asked": 1}
    request = ops.desk.rows(f"SELECT {requests.COLUMNS} FROM hub.merge_request")[0]
    with ops.hub.pool.connection() as connection:
        assert executor._facts(connection, request) is None
    # each change on top of the one before, in the reverse order of the executor's checks
    for change, reason in (
        ("head_sha = '" + NEWER + "'", "stale_head"),
        ("merge_base = 'release'", "base_mismatch"),
        ("state = 'closed'", "not_open"),
    ):
        ops.desk.execute(f"UPDATE hub.pull_record_pull SET {change}")
        with ops.hub.pool.connection() as connection:
            assert executor._facts(connection, request) == reason


@pytest.mark.parametrize("coordinated", [False, True], ids=["overview", "coordinated"])
def test_a_listed_repository_is_never_outside_for_the_executor(ops: Ops, coordinated: bool) -> None:
    """`PULL` and `OUTSIDE_PULL` never both answer for one repository: once the organization lists it - for the overview
    only (ADR-1516 section 2) or coordinated - a request of the origin `OUTSIDE` finds no facts, as the other modules
    outside the core leave such a repository out (`outside.listed`); `PULL` answers only for a coordinated one."""
    ready(ops)
    built(ops)
    wg = ops.desk.rows("SELECT wg_id FROM hub.pull_record_pull")[0][0]

    def pull(connection: Any, *, outside: bool) -> requests.Pull | None:
        return requests.pull(connection, org=ops.desk.org, wg=wg, repo=REPO.lower(), number=NUMBER, outside=outside)

    with ops.hub.pool.connection() as connection:
        found = pull(connection, outside=True)
    assert found is not None
    assert found.head_sha == HEAD
    if coordinated:
        repo_id = new_id()
        ops.desk.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, coordinated)"
            " VALUES (%s, %s, %s, now(), true)",
            repo_id,
            ops.desk.org,
            REPO.lower(),
        )
        # the reader's row of the coordinated repository (`hub.core_pull`), at another head than the outside row's
        ops.desk.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s,"
            " %s, 'Invented change', 'dev-one', false, 'open', %s, 'feature', %s, now(), now(), 'waiting', true,"
            " false, false, now(), 'reconcile')",
            new_id(),
            ops.desk.org,
            repo_id,
            NUMBER,
            BASE,
            NEWER,
        )
    else:
        overview(ops)
    with ops.hub.pool.connection() as connection:
        assert pull(connection, outside=True) is None
        core = pull(connection, outside=False)
    if coordinated:
        # `PULL` answers from the reader's row of the coordinated repository, never from the outside row
        assert core is not None
        assert (core.state, core.base, core.head_sha) == ("open", BASE, NEWER)
    else:
        # for an overview repository `PULL` never answers (`coordinated` false), whatever the reader keeps
        assert core is None


@pytest.mark.parametrize(("switches", "admitted"), [(ON, True), (HUB_OFF, False)], ids=["on", "off"])
def test_the_merge_writer_admits_an_outside_repository_only_while_the_switch_is_on(
    ops: Ops, switches: Any, admitted: bool
) -> None:
    permitted = outside_merge.access(installed(ops.desk.org, REPO), switches)
    assert permitted(str(ops.desk.org), REPO) is admitted
    assert permitted("01a2a7f8-0000-7000-8000-0000000000ff", REPO) is False
    assert permitted(str(ops.desk.org), "example-org/elsewhere") is False


def build(ops: Ops, switches: Any = ON, budget: int = outside_merge.HOUR_MAX, *, ci: str = "off") -> int:
    """One build pass of the reader (`outside_merge.build_due`) with `budget` builds left in the hour; `ci` is what
    GitHub says to the build of a head whose read says that it can show no check (`Answers`)."""
    call = outside_merge.build_due(
        context(ops, switches), Answers({}, ci=ci), Installation(ops.desk.org), outside_read.Budget(budget)
    )
    return asyncio.run(call)


def builds(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT merge_head, merge_base, merge_failure, merge_facts IS NOT NULL FROM hub.pull_record_pull"
    )
    return found


@pytest.fixture
def builder(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The builder of the core repositories (`hubfacts.build` with `merge_inputs.with_inputs`), answering a build of
    `HEAD`, or raising what the list holds."""
    answers: list[Any] = []

    async def build(_read: Any, _repo: str, _number: int, **_named: Any) -> hubfacts.Built:
        if answers:
            raise answers.pop()
        return hubfacts.Built(HEAD, BASE, stored(guardless(), config=NO_FILE), cast(Any, None))

    async def with_inputs(_read: Any, _repo: str, found: hubfacts.Built) -> hubfacts.Built:
        return found

    monkeypatch.setattr(hubfacts, "build", build)
    monkeypatch.setattr(merge_inputs, "with_inputs", with_inputs)
    return answers


def test_the_reader_keeps_a_build_once_per_change_within_its_hours_budget(ops: Ops, builder: list[Any]) -> None:
    kept(ops)
    read(ops, READ)
    assert build(ops, budget=0) == 0
    assert builds(ops) == [(None, None, None, False)]
    assert build(ops) == 1
    assert builds(ops) == [(HEAD, BASE, None, True)]
    assert build(ops) == 0  # built after the row's last change
    ops.hub.clock.advance(1)
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = %s", ops.hub.clock())
    builder.append(hubfacts.Unbuilt("pull_invalid"))
    ops.hub.clock.advance(1)
    assert build(ops) == 1
    assert builds(ops) == [(HEAD, BASE, "pull_invalid", True)]  # the failure beside the last build


def test_the_reader_shares_the_answers_a_sha_fixes_with_the_builds_of_the_core_list(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-370 addendum of 2026-12-26: a rebuild outside the core list asks no comparison of two SHAs again."""
    caches: list[Any] = []

    async def build_of(read: Any, _repo: str, _number: int, **_named: Any) -> hubfacts.Built:
        caches.append(read.settled_cache)
        raise hubfacts.Unbuilt("pull_invalid")

    monkeypatch.setattr(hubfacts, "build", build_of)
    kept(ops)
    read(ops, READ)
    assert build(ops) == 1
    assert [cache is hubfacts.SETTLED for cache in caches] == [True]


@pytest.mark.parametrize(
    "seen",
    [
        {**READ, "draft": True},
        {**READ, "checks": "none"},
        {**READ, "mergeable": "conflict"},
        {**READ, "head_sha": NEWER},
    ],
    ids=["draft", "no-checks", "conflict", "other-head"],
)
def test_the_reader_builds_nothing_for_a_pull_request_not_ready_for_the_merge(
    ops: Ops, builder: list[Any], seen: dict[str, Any]
) -> None:
    kept(ops)
    read(ops, seen)
    assert build(ops) == 0


def test_the_read_keeps_the_default_branch() -> None:
    repository = {**ANSWER["repository"], "defaultBranchRef": {"name": "develop"}}
    _state, facts = outside_read.facts_of({"repository": repository}, REPO, NUMBER)
    assert facts is not None
    assert facts["default_branch"] == "develop"
    unnamed = {**repository, "defaultBranchRef": {"name": "a b"}}
    _state, facts = outside_read.facts_of({"repository": unnamed}, REPO, NUMBER)
    assert facts is not None
    assert facts["default_branch"] is None


def test_the_read_keeps_the_base_and_whether_the_trusted_guard_file_exists() -> None:
    pull = {**ANSWER["repository"]["pullRequest"], "baseRefName": BASE}
    _state, facts = outside_read.facts_of({"repository": {"guard": None, "pullRequest": pull}}, REPO, NUMBER)
    assert facts is not None
    assert (facts["base_ref"], facts["guard_file"]) == (BASE, False)
    guard = {"text": '{"lifecycle": {}}', "isTruncated": False}
    unread = {"text": "{", "isTruncated": False}
    for found, exists in ((guard, True), (unread, None)):
        _state, facts = outside_read.facts_of({"repository": {"guard": found, "pullRequest": pull}}, REPO, NUMBER)
        assert facts is not None
        assert facts["guard_file"] is exists
    unnamed = {"pullRequest": {**pull, "baseRefName": "a b"}}
    _state, facts = outside_read.facts_of({"repository": unnamed}, REPO, NUMBER)
    assert facts is not None
    assert facts["base_ref"] is None


@pytest.mark.parametrize(
    ("base_ref", "reason"),
    [
        ("main", "release_base"),
        ("staging", "release_base"),
        ("master", "release_base"),
        ("feature/other", "base_moved"),
        (None, "base_unread"),
    ],
    ids=["main", "staging", "master", "other", "unread"],
)
def test_a_pull_request_retargeted_after_its_build_is_never_asked(ops: Ops, base_ref: str | None, reason: str) -> None:
    # the build names `BASE`; the hub's newer read names another base (the review findings of #2558)
    ready(ops, seen={**READ, "base_ref": base_ref})
    assert merged(ops) == {reason: 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, f"held:{reason}")]


def test_a_retarget_after_the_ask_is_refused_on_the_executors_revalidation(ops: Ops) -> None:
    ready(ops)
    assert merged(ops) == {"asked": 1}
    request = ops.desk.rows(f"SELECT {requests.COLUMNS} FROM hub.merge_request")[0]
    read(ops, {**READ, "base_ref": "main"})  # retargeted to a release base after the build and the ask
    with ops.hub.pool.connection() as connection:
        assert executor._facts(connection, request) == "base_mismatch"
    read(ops, READ)
    with ops.hub.pool.connection() as connection:
        assert executor._facts(connection, request) is None


def test_a_build_waiting_for_its_merge_keeps_the_row_busy_for_the_read(ops: Ops) -> None:
    ready(ops)
    params = outside_read.write_params((None, None, None, None, None), "open", READ, ops.hub.clock())
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = %s, head_at = %s", *(2 * [_long_ago(ops)]))
    _write(ops, params)
    assert _next_read(ops) == timedelta(seconds=outside_read.READ_SECONDS)  # a build waits: busy
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_failure = 'held:person'")
    _write(ops, params)
    assert _next_read(ops) == timedelta(seconds=outside_read.QUIET_SECONDS)  # held: quiet


def _long_ago(ops: Ops) -> Any:
    return ops.hub.clock() - timedelta(seconds=2 * outside_read.RECENT_SECONDS)


def _write(ops: Ops, params: dict[str, Any]) -> None:
    """`outside_read.WRITE` of the row with the facts it already holds, so nothing but the merge can keep it busy."""
    [(row_id, facts)] = ops.desk.rows("SELECT id, facts FROM hub.pull_record_pull")
    ops.desk.execute("UPDATE hub.pull_record_pull SET light_outcome = 'done' WHERE light_head IS NOT NULL")
    with ops.hub.pool.connection() as connection:
        connection.execute(outside_read.WRITE, {**params, "id": row_id, "facts": Jsonb(facts)})


def _next_read(ops: Ops) -> Any:
    [(due,)] = ops.desk.rows("SELECT read_due_at - read_at FROM hub.pull_record_pull")
    return due


def _second(ops: Ops) -> None:
    """`REPO#545` at `HEAD`, created by another task's session, with a clean Review 1 and Review 2 record."""
    _task, session = ops.session()
    operation = done(ops, session, "github.create_pull_request")
    pull = {"repo": REPO, "number": OTHER, "head_sha": HEAD}
    assert involve(ops, session, operation, "created", tag=tag("outside-545"), pull=pull) == (200, {"replayed": False})
    for run in (1, 2):
        recorded = ops.register(verdict(ops, session, repo=REPO, number=OTHER, run=run, findings=[])).json()
        assert told(recorded) == ACCEPTED


def test_the_reader_builds_a_row_never_built_before_the_oldest_build(ops: Ops, builder: list[Any]) -> None:
    kept(ops)
    _second(ops)
    read(ops, READ)
    now = ops.hub.clock()
    old = timedelta(seconds=hubfacts.MAX_AGE_S + 1)
    # `REPO#544`: a stale build and the older change; `REPO#545`: never built, changed just now
    ops.desk.execute(
        "UPDATE hub.pull_record_pull SET merge_head = %s, merge_base = %s, merge_facts = '{}', merge_built_at = %s,"
        " updated_at = %s WHERE number = %s",
        HEAD,
        BASE,
        now - old,
        now - 2 * old,
        NUMBER,
    )
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = %s WHERE number = %s", now, OTHER)
    assert build(ops) == 1
    built_at = dict(ops.desk.rows("SELECT number, merge_built_at FROM hub.pull_record_pull"))
    assert (built_at[NUMBER], built_at[OTHER]) == (now - old, now)
    assert build(ops) == 1  # then the oldest build
    assert dict(ops.desk.rows("SELECT number, merge_built_at FROM hub.pull_record_pull"))[NUMBER] == now


def test_a_build_held_for_good_is_built_again_only_once_the_row_changed(ops: Ops, builder: list[Any]) -> None:
    assert all(f"'{hold}'" in outside_merge.BUILD_DUE for hold in outside_merge.HELD_FOR_GOOD)
    ready(ops)
    assert merged(ops) == {"asked": 1}
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    assert build(ops) == 0  # its head is asked already: not built again for its age
    for hold in outside_merge.HELD_FOR_GOOD:
        ops.desk.execute("UPDATE hub.pull_record_pull SET merge_asked = NULL, merge_failure = %s", hold)
        assert build(ops) == 0
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_failure = 'held:review2'")
    assert build(ops) == 1  # a hold a new build may lift is built again for its age
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_failure = 'held:person'")
    assert build(ops) == 0
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = %s", ops.hub.clock())  # the row changed
    ops.hub.clock.advance(1)
    assert build(ops) == 1


def test_a_build_held_for_a_head_without_a_change_is_built_again_once_the_read_counts_one(
    ops: Ops, builder: list[Any]
) -> None:
    ready(ops, seen={**READ, "no_change_yet": True})
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_failure = 'held:no_change_yet'")
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_built_at = %s", ops.hub.clock())
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    assert build(ops) == 0
    ops.desk.execute("UPDATE hub.pull_record_pull SET facts = facts - 'no_change_yet'")
    assert build(ops) == 1


def test_a_build_held_for_an_earlier_pull_request_is_built_again_once_that_one_is_closed(
    ops: Ops, builder: list[Any]
) -> None:
    """Red before: it was built every ten minutes for as long as the earlier one was open, out of 30 builds an hour."""
    ready(ops, seen={**READ, "after_pulls": [OTHER]})
    _second(ops)
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_failure = 'held:earlier_open' WHERE number = %s", NUMBER)
    ops.desk.execute("UPDATE hub.pull_record_pull SET state = 'open' WHERE number = %s", OTHER)
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_built_at = %s WHERE number = %s", ops.hub.clock(), OTHER)
    assert build(ops) == 0
    ops.desk.execute("UPDATE hub.pull_record_pull SET state = 'closed' WHERE number = %s", OTHER)
    assert build(ops) == 1
    # a build without a hold is built again for its age, also while the earlier one is open
    ops.desk.execute("UPDATE hub.pull_record_pull SET state = 'open' WHERE number = %s", OTHER)
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_built_at = %s WHERE number = %s", ops.hub.clock(), OTHER)
    assert build(ops) == 1


@pytest.mark.parametrize(
    ("guard_file", "source"), [(False, "approval"), (True, "status"), (None, "status")], ids=["none", "file", "unread"]
)
def test_the_records_stand_in_for_the_guard_only_in_a_repository_without_it(
    ops: Ops, guard_file: bool | None, source: str
) -> None:
    ready(ops, feature_facts(APP, guard="missing", guard_source="status"), seen={**READ, "guard_file": guard_file})
    with ops.hub.pool.connection() as connection:
        row = connection.execute(outside_merge.ROW, (UUID(str(ops.desk.org)), REPO.lower(), NUMBER)).fetchone()
    found = outside_merge.facts_of(row, ops.hub.clock())
    assert found is not None
    assert (found.guard, found.guard_source) == ("missing", source)


@pytest.mark.parametrize(
    ("mark", "decided"),
    [(None, True), (hubfacts.EVIDENCE_VERSION, True), ("unidentified-creator-moved-files", False)],
    ids=["no mark", "the current version", "an older version"],
)
def test_a_build_with_another_version_of_the_judged_evidence_decides_nothing(
    ops: Ops, mark: str | None, *, decided: bool
) -> None:
    """Review 2 of #4212: the merge outside the core repositories takes a build only with the evidence the current one
    would judge (`hubfacts.evidenced`), as every deciding reader of the core repositories does. Such a repository owes
    no mark (no rule of the notice, no light checks of the platform), so a build without one decides as before."""
    ready(ops)
    if mark is not None:
        ops.desk.execute(
            "UPDATE hub.pull_record_pull SET merge_facts = merge_facts || jsonb_build_object(%s::text, %s::text)",
            hubfacts.EVIDENCE_CHECK,
            mark,
        )
    with ops.hub.pool.connection() as connection:
        row = connection.execute(outside_merge.ROW, (UUID(str(ops.desk.org)), REPO.lower(), NUMBER)).fetchone()
    assert (outside_merge.facts_of(row, ops.hub.clock(), REPO.lower()) is not None) is decided
    assert (outside_merge.facts_of(row, ops.hub.clock()) is not None) is decided


def test_a_row_out_of_scope_is_kept_without_spending_the_builds_budget(ops: Ops, builder: list[Any]) -> None:
    kept(ops)
    read(ops, READ)
    budget = outside_read.Budget(1)
    call = outside_merge.build_due(context(ops, ON), object(), Installation(ops.desk.org, reached=False), budget)
    assert asyncio.run(call) == 1
    assert builds(ops) == [(None, None, outside_read.OUT_OF_SCOPE, False)]
    assert budget.room(ops.hub.clock()) == 1


@pytest.mark.parametrize("off", [HUB_OFF, EXECUTOR_OFF], ids=["hub-off", "executor-off"])
def test_with_a_switch_off_the_job_and_the_build_read_and_write_nothing(
    ops: Ops, builder: list[Any], monkeypatch: pytest.MonkeyPatch, off: Any
) -> None:
    ready(ops)
    monkeypatch.setattr(github_access, "scope_for", lambda _config: Installation(ops.desk.org))
    assert outside_merge.sweep(context(ops, off)) == {}
    assert build(ops, off) == 0
    assert asked(ops) == []
    assert outside_merge.sweep(context(ops, ON)) == {"asked": 1}


@pytest.mark.parametrize(("switches", "ended"), [(HUB_OFF, 0), (EXECUTOR_OFF, 0), (ON, 1)], ids=["hub", "merge", "on"])
def test_the_job_that_follows_the_links_runs_behind_the_same_switches(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, switches: Any, ended: int
) -> None:
    ready(ops)
    key = created_link(ops)
    set_to(ops, key, "off")
    assert merged(ops) == {"opt_out": 1}
    set_to(ops, key, "inherit")
    monkeypatch.setattr(github_access, "scope_for", lambda _config: Installation(ops.desk.org))
    monkeypatch.setattr(outside_merge, "WATCH", outside_merge._Watch())
    assert outside_merge.follow(context(ops, switches)) == ended
    assert (shown(ops) is None) is bool(ended)
    [job] = [one for one in outside_merge.JOBS if one.name == outside_hold.FOLLOW_JOB]
    assert (job.run, job.wakeable) == (outside_merge.follow, True)


@pytest.mark.parametrize("default", ["develop", "main", "master"])
def test_without_the_guard_file_the_records_stand_in_and_the_hub_asks_the_merge(ops: Ops, default: str) -> None:
    """Red before #2687: without the file the profile was `undeclared` (or `main_direct` on `main`), the stage never
    `feature`, and the row kept `held:stage`."""
    ready(ops, guardless(base_default=default == BASE), seen={**READ, "default_branch": default})
    found, codes = judged(ops)
    assert (found.profile, found.stage, found.verdict, found.authorization, codes) == (
        "three_stage",
        "feature",
        "merge",
        "unattended",
        (),
    )
    assert (found.provenance["config"], found.provenance["profile_reason"]) == ("absent", outside_merge.STAND_IN_REASON)
    assert merged(ops) == {"asked": 1}
    assert asked(ops) == [(OUTSIDE, "hub", REPO.lower(), NUMBER, BASE, HEAD, "queued")]


@pytest.mark.parametrize(
    ("config", "guard_file", "reason"),
    [(None, None, "stage"), (NO_FILE, True, "stage"), (NO_FILE, None, "stage"), (APP_FILE, True, "guard")],
    ids=["file-unread", "file-found-later", "read-unjudged", "trusted-file"],
)
def test_a_guard_file_that_exists_or_does_not_read_or_judge_holds_the_head(
    ops: Ops, config: Any, guard_file: bool | None, reason: str
) -> None:
    ready(ops, seen={**READ, "guard_file": guard_file}, config=config)
    found, _codes = judged(ops)
    assert found.verdict not in ("merge", "person")
    assert merged(ops) == {reason: 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, f"held:{reason}")]


@pytest.mark.parametrize(
    ("other", "default", "reason"), [("release/next", BASE, "base_not_allowed"), ("trunk", "trunk", "release_base")]
)
def test_without_the_guard_file_only_an_allowed_base_is_merged(ops: Ops, other: str, default: str, reason: str) -> None:
    """The default branch of a repository without `develop` counts as a release base, whatever its name: it may be
    production."""
    seen = {**READ, "base_ref": other, "default_branch": default}
    ready(ops, guardless(base_listed=False, base_default=other == default), base=other, seen=seen)
    found, codes = judged(ops)
    assert (found.stage, found.verdict, codes[:1]) == ("feature", "blocked", (reason,))
    assert merged(ops) == {reason: 1}
    assert asked(ops) == []


def test_master_is_a_release_base_of_the_hubs_merge_outside_the_core_list() -> None:
    assert [outside_merge.released(base) for base in ("main", "Master", "staging", "develop", "feature/x")] == [
        True,
        True,
        True,
        False,
        False,
    ]
    assert outside_merge.base_refusal({"base_ref": "master"}, BASE) == "release_base"
    assert set(outside_merge.HELD_FOR_GOOD) == {
        "held:release_base",
        "held:person",
        "held:stage",
        "held:asked",
        "held:rules_release",
    }


@pytest.mark.parametrize(
    ("facts", "reason"),
    [
        (guardless(), "release_base"),
        # what only keeps the hub from merging is not named before the release base
        (guardless(protected=True, fork=True), "release_base"),
        (guardless(changes_requested=True), "changes_requested"),
        (guardless(wording=False), "pr_text"),
        (guardless(migrations="failure"), "migrations"),
        (guardless(mergeable=False, wording=False), "not_mergeable"),
    ],
    ids=["ready", "hub-only", "changes", "text", "migrations", "first"],
)
def test_a_release_base_is_named_only_once_nothing_a_person_waits_for_is_open(
    ops: Ops, facts: Any, reason: str
) -> None:
    """Red before: a base `main` was held `release_base` before the build was judged, so the status of the task said
    that only a person's merge was missing."""
    ready(ops, facts, base="main", seen={**READ, "base_ref": "main"})
    assert merged(ops) == {reason: 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, f"held:{reason}")]


@pytest.fixture
def answered(monkeypatch: pytest.MonkeyPatch, builder: list[Any]) -> dict[str, Any]:
    """The facts and the base the next builds answer (`builder`), changed by the test."""
    found: dict[str, Any] = {"facts": guardless(), "base": BASE}

    async def build_of(_read: Any, _repo: str, _number: int, **_named: Any) -> hubfacts.Built:
        return hubfacts.Built(HEAD, found["base"], stored(found["facts"], config=NO_FILE), cast(Any, None))

    monkeypatch.setattr(hubfacts, "build", build_of)
    return found


def _stale(ops: Ops) -> None:
    """The kept build is older than `hubfacts.MAX_AGE_S`."""
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)


def test_a_rebuild_holds_the_build_in_the_transaction_that_keeps_it(ops: Ops, answered: dict[str, Any]) -> None:
    """Red before: each rebuild emptied the hold until the job's next pass, and the status of the task flipped."""
    kept(ops)
    read(ops, READ)
    answered["facts"] = guardless(protected=True)
    for _build in range(2):
        assert build(ops) == 1
        assert marks(ops) == [(None, "held:protected_path")]
        assert merged(ops) == {}
        assert holds_audited(ops) == [("protected_path", "person")]  # once while the rebuild finds the same hold
        _stale(ops)
    answered["facts"] = guardless()
    assert build(ops) == 1
    assert marks(ops) == [(None, None)]  # the job asks for it
    assert merged(ops) == {"asked": 1}


def test_each_new_reason_of_a_hold_is_audited_with_who_can_merge(ops: Ops, answered: dict[str, Any]) -> None:
    """Red before: why the hub does not merge a pull request outside the core repositories was written nowhere but on
    its row, where the next build replaces it."""
    kept(ops)
    read(ops, READ)
    for facts in (guardless(wording=False), guardless(protected=True), guardless(wording=False), guardless()):
        answered["facts"] = facts
        assert build(ops) == 1
        _stale(ops)
    # the text is open again after the path: a new hold; a build that holds nothing writes nothing
    assert holds_audited(ops) == [("pr_text", "hub"), ("protected_path", "person"), ("pr_text", "hub")]


@pytest.mark.parametrize(
    ("case", "hold"),
    [
        ((guardless(wording=False), BASE, True), ("pr_text", "hub")),
        ((guardless(wording=False), "main", True), ("pr_text", "person")),
        ((guardless(wording=False), BASE, False), ("pr_text", "person")),
        ((guardless(wording=False, protected=True), BASE, True), ("pr_text", "person")),
        ((guardless(wording=False, fork=True), BASE, True), ("pr_text", "person")),
        ((guardless(), BASE, False), ("not_admin", "person")),
    ],
    ids=["hub", "release-base", "no-admin", "protected", "fork", "only-the-admin"],
)
def test_who_can_merge_does_not_follow_from_the_first_open_condition(
    ops: Ops, answered: dict[str, Any], case: tuple[Any, str, bool], hold: tuple[str, str]
) -> None:
    """Red before: with a text to repair the page and the audit named the hub also where the hub never merges."""
    facts, base, admin = case
    kept(ops, admin=admin)
    read(ops, {**READ, "base_ref": base})
    answered.update(facts=facts, base=base)
    assert build(ops) == 1
    assert shown(ops) == hold
    assert holds_audited(ops) == [hold]


@pytest.mark.parametrize(
    ("guard_file", "config", "merger"),
    [(False, NO_FILE, "person"), (True, None, "hub")],
    ids=["off-the-path", "file-unread"],
)
def test_a_pair_of_branches_off_the_path_is_left_to_a_person(
    ops: Ops, guard_file: bool, config: Any, merger: str
) -> None:
    """A profile that names the pair off its path decides it; one whose file did not read decides nothing yet."""
    ready(ops, seen={**READ, "head_ref": "staging", "guard_file": guard_file}, config=config)
    assert merged(ops) == {"stage": 1}
    assert shown(ops) == ("stage", merger)
    assert holds_audited(ops) == [("stage", merger)]


@pytest.mark.parametrize("known", [{"fork": True}, {"protected": True}], ids=["fork", "protected"])
def test_a_fork_or_a_protected_path_is_left_to_a_person_while_the_file_does_not_read(
    ops: Ops, known: dict[str, bool]
) -> None:
    """Red before: the stage alone was judged without the file, so the hub was named for a head of a fork."""
    ready(ops, guardless(**known), seen={**READ, "guard_file": True}, config=None)
    assert merged(ops) == {"stage": 1}
    assert shown(ops) == ("stage", "person")
    assert holds_audited(ops) == [("stage", "person")]


@pytest.mark.parametrize(("admin", "merger"), [(True, "hub"), (False, "person")], ids=["admin", "no-admin"])
@pytest.mark.parametrize("facts", [{}, {"head_at": "yesterday"}], ids=["empty", "time"])
def test_a_build_whose_facts_do_not_read_still_names_who_can_merge(
    ops: Ops, facts: dict[str, Any], admin: bool, merger: str
) -> None:
    """Red before: a time of another form is an error of its own kind, and whoever asked who can merge failed."""
    kept(ops, admin=admin)
    read(ops, READ)
    built(ops)
    whole = {**stored(guardless(), config=NO_FILE), **facts} if facts else {}
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_facts = %s, merge_failure = 'held:pr_text'", Jsonb(whole))
    org = UUID(str(ops.desk.org))
    with ops.hub.pool.connection() as connection:
        found = outside_merge.merger_at(connection, org, REPO.lower(), NUMBER, "held:pr_text")
    assert found == (merger, "hub", not admin)  # the admin is the part that follows a role (`by_person`)


def test_a_hold_the_job_kept_while_github_answered_is_audited_once(
    ops: Ops, answered: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the hold before a rebuild was read before its requests, so the one the job kept meanwhile was
    audited a second time."""
    ready(ops, guardless(wording=False))
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = %s", ops.hub.clock())
    ops.hub.clock.advance(1)
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_built_at = updated_at - interval '1 second'")
    answered["facts"] = guardless(wording=False)
    whole = hubfacts.build

    async def meanwhile(*args: Any, **named: Any) -> hubfacts.Built:
        built(ops, guardless(wording=False))
        assert merged(ops) == {"pr_text": 1}
        return await whole(*args, **named)

    monkeypatch.setattr(hubfacts, "build", meanwhile)
    assert build(ops) == 1
    assert marks(ops) == [(None, "held:pr_text")]
    assert holds_audited(ops) == [("pr_text", "hub")]


@pytest.mark.parametrize("writer", ["build", "job"])
def test_a_hold_waits_for_the_audit_lock_before_it_locks_the_row(
    ops: Ops, answered: dict[str, Any], writer: str
) -> None:
    """A registration and a refused write hold the audit lock when they write the row. Before, the build and the job
    locked the row first and then waited for the audit lock, so both waited for each other and the hold or the refusal
    could be lost."""
    answered["facts"] = guardless(wording=False)
    if writer == "job":
        ready(ops, guardless(wording=False))
    else:
        kept(ops)
        read(ops, READ)
    results: list[Any] = []
    step = threading.Thread(target=lambda: results.append(merged(ops) if writer == "job" else build(ops)))
    waiting = "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND objid = %s AND NOT granted"
    with transaction(ops.hub.pool) as registration:
        wait_audit_lock(registration)
        step.start()
        deadline = time.monotonic() + 10
        while not ops.desk.rows(waiting, AUDIT_LOCK):
            assert time.monotonic() < deadline, "the writer never waited for the audit lock"
            time.sleep(0.002)
        # refused at once where the waiting writer holds the row
        assert registration.execute("SELECT id FROM hub.pull_record_pull FOR UPDATE NOWAIT").fetchall()
    step.join(timeout=10)
    assert results == [{"pr_text": 1} if writer == "job" else 1]
    assert holds_audited(ops) == [("pr_text", "hub")]


def test_an_ask_gives_up_while_another_work_holds_the_pull_requests_queue(ops: Ops) -> None:
    """The job holds the audit lock when it asks; another request of the pull request holds its lock and then waits for
    the audit lock. Without a bound both waited for each other until PostgreSQL ended one of them."""
    ready(ops)
    results: list[Any] = []
    job = threading.Thread(target=lambda: results.append(merged(ops)), daemon=True)
    with transaction(ops.hub.pool) as cancel:
        requests._lock(cancel, UUID(str(ops.desk.org)), REPO.lower(), NUMBER)
        job.start()
        job.join(timeout=5)
        assert results == [{outside_merge.BUSY: 1}]  # it ended while the other work still holds the lock
        wait_audit_lock(cancel)
    assert asked(ops) == []
    assert marks(ops) == [(None, None)]
    assert holds_audited(ops) == []
    assert merged(ops) == {"asked": 1}


def test_an_ask_gives_up_while_the_live_request_is_being_cancelled(ops: Ops) -> None:
    """A person's cancel and the executor change the row of the live request and then wait for the audit lock; neither
    takes the lock of the pull request. The ask's insert waits for that row's end, so it is bound as well."""
    ready(ops)
    assert merged(ops) == {"asked": 1}
    # an older ask holds the pull request, and the row may be asked again
    ops.desk.execute("UPDATE hub.merge_request SET idempotency_key = 'an-older-ask-of-the-row'")
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_asked = NULL")
    results: list[Any] = []
    job = threading.Thread(target=lambda: results.append(merged(ops)), daemon=True)
    with transaction(ops.hub.pool) as cancel:
        cancel.execute(
            "UPDATE hub.merge_request SET state = 'cancelled', reason = 'cancelled', ended_at = %s", (ops.hub.clock(),)
        )
        job.start()
        job.join(timeout=5)
        assert results == [{outside_merge.BUSY: 1}]  # it ended while the cancel is still open
        wait_audit_lock(cancel)
    assert [state for *_, state in asked(ops)] == ["cancelled"]
    assert marks(ops) == [(None, None)]
    assert holds_audited(ops) == []
    assert merged(ops) == {"asked": 1}
    assert sorted(state for *_, state in asked(ops)) == ["cancelled", "queued"]


def test_a_judgement_that_fails_keeps_the_build_for_the_job(
    ops: Ops, answered: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    kept(ops)
    read(ops, READ)

    def broken(*_args: Any) -> None:
        raise RuntimeError("invented")

    with monkeypatch.context() as patched:
        patched.setattr(outside_merge, "_refusal", broken)
        assert build(ops) == 1
    assert builds(ops) == [(HEAD, BASE, None, True)]
    assert merged(ops) == {"asked": 1}


def _merge_owner(ops: Ops, task: str) -> None:
    """The person who started `task` is a merge owner of the organization (`agent_hub.automerge.owners`), named now by
    the hub's clock."""
    ops.desk.execute(
        "INSERT INTO hub.org_merge_owner (org_id, person_id, set_by, set_at)"
        " SELECT %s, owner_id, owner_id, %s FROM hub.task WHERE id = %s",
        ops.desk.org,
        ops.hub.clock(),
        task,
    )


def _pushed(ops: Ops, *, admin: bool, linked: bool = True) -> None:
    """A task of another person, an admin or a member, pushed to the pull request: through the same link, or (not
    `linked`) only its registered head names it - the row's head and task as `records.outside.note` keeps them from the
    newest registration, while no involvement row of the task stands under a link of the pull request."""
    task, person = new_id(), new_id()
    ops.desk.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq) VALUES (%s, %s, 'user', %s, 0)",
        ops.desk.org,
        person,
        "admin" if admin else "member",
    )
    ops.desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', now(), now(), now())",
        task,
        ops.desk.org,
        ops.scene.wg,
        person,
    )
    if not linked:
        ops.desk.execute("UPDATE hub.pull_record_pull SET task_id = %s", task)
        return
    ops.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT %s, wg_id, epoch, tag, %s, %s, 'pushed', sealed, at, created_at FROM hub.pr_involvement"
        " WHERE role = 'created' LIMIT 1",
        new_id(),
        task,
        new_id(),
    )


@pytest.mark.parametrize(
    "pusher",
    [None, "member", "admin", "member's head", "admin's head"],  # None: only the owner's task wrote
)
def test_an_owners_protected_path_outside_waits_as_everybody_elses(ops: Ops, pusher: str | None) -> None:
    """Review 1 of #4172 at 983641ed, finding 2: outside the core repositories the hub keeps only the newest registered
    head and its task, so it cannot prove that nobody else committed below it; the exemption never holds there
    (`owners.OUTSIDE`), and a protected path waits for a person as for everybody else (red before: the owner's task's
    registration of the present head lifted it)."""
    task, _session = kept(ops)
    read(ops, READ)
    built(ops, guardless(protected=True))
    _merge_owner(ops, task)
    if pusher is not None:
        _pushed(ops, admin=pusher.startswith("admin"), linked=not pusher.endswith("head"))
    assert merged(ops) == {"protected_path": 1}


def test_an_owners_head_held_for_a_person_is_not_built_again_for_the_naming(ops: Ops, builder: list[Any]) -> None:
    """`BUILD_DUE`: a build held for a person (`held:person`, a head in no class) is not rebuilt for its age, also once
    its creator is named a merge owner: outside the core repositories the naming lifts nothing (`owners.OUTSIDE`)."""
    task, _session = kept(ops)
    read(ops, READ)
    built(ops, guardless(change_class="none"))
    assert merged(ops) == {"person": 1}
    assert marks(ops) == [(None, "held:person")]
    ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
    assert build(ops) == 0
    ops.hub.clock.advance(1)
    _merge_owner(ops, task)
    assert build(ops) == 0


def test_an_owners_fork_stays_with_a_person_and_a_hold_after_the_naming_stays_unbuilt(
    ops: Ops, builder: list[Any]
) -> None:
    """An owner's pull request from a fork is never asked (decision D3). Red before: a build of an owner's pull request
    held for a person after the owner was named was built again every `MAX_AGE_S` for ever."""
    task, _session = kept(ops)
    read(ops, READ)
    _merge_owner(ops, task)
    ops.hub.clock.advance(1)
    built(ops, guardless(fork=True))
    assert merged(ops) == {"fork": 1}
    assert asked(ops) == []
    ops.desk.execute("UPDATE hub.pull_record_pull SET merge_failure = 'held:person'")
    for _ in range(3):
        ops.hub.clock.advance(hubfacts.MAX_AGE_S + 1)
        assert build(ops) == 0


def test_who_can_merge_an_owners_held_head_outside_is_a_person(ops: Ops) -> None:
    """`_left_to_a_person`: outside the core repositories a protected path leaves an owner's head to a person as
    everybody else's (`owners.OUTSIDE`)."""
    task, _session = kept(ops, review2=False)
    read(ops, READ)
    built(ops, guardless(protected=True))
    assert merged(ops) == {"review2": 1}
    assert shown(ops) == ("review2", "person")
    _merge_owner(ops, task)
    assert shown(ops) == ("review2", "person")


def _ended(ops: Ops) -> None:
    ops.desk.execute("UPDATE hub.merge_request SET state = 'refused', ended_at = %s", ops.hub.clock())


def test_a_head_asked_before_is_left_to_a_person_once_its_request_ended(ops: Ops, answered: dict[str, Any]) -> None:
    """Red before: after the ask no build was judged again, so a refused merge hid what is open, and after a change of
    the base the status stayed undecided. The hub still asks for a head once."""
    ready(ops)
    assert merged(ops) == {"asked": 1}
    # while the request lives nothing is held: the executor reads the build and judges it itself
    ops.hub.clock.advance(1)
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = %s", ops.hub.clock())
    ops.hub.clock.advance(1)
    answered["facts"] = guardless(changes_requested=True)
    assert build(ops) == 1
    assert marks(ops) == [(HEAD, None)]
    _stale(ops)
    assert build(ops) == 0
    _ended(ops)
    assert build(ops) == 1
    assert marks(ops) == [(HEAD, "held:changes_requested")]
    # the hub asks for a head once, so a person merges it, whatever is open now
    assert shown(ops) == ("changes_requested", "person")
    assert holds_audited(ops) == [("changes_requested", "person")]
    answered["facts"] = guardless()
    assert build(ops) == 0
    _stale(ops)
    assert build(ops) == 1
    assert marks(ops) == [(HEAD, "held:asked")]
    _stale(ops)
    assert build(ops) == 0  # held for good
    # retargeted: the build of the new base passes as well, and the head was asked before
    other = "develop-next"
    answered["base"] = other
    read(ops, {**READ, "base_ref": other})
    ops.hub.clock.advance(1)
    ops.desk.execute("UPDATE hub.pull_record_pull SET updated_at = %s", ops.hub.clock())
    ops.hub.clock.advance(1)
    assert build(ops) == 1
    assert marks(ops) == [(HEAD, "held:asked")]
    assert merged(ops) == {}
    assert len(asked(ops)) == 1


@pytest.mark.parametrize("origin", ["api", "auto_merge", "merge_order", "coordinator"])
@pytest.mark.parametrize(
    ("config", "default"),
    [(None, "develop"), (NO_FILE, "develop"), (NO_FILE, "main"), (..., "develop")],
    ids=["unread", "no-file", "no-file-main", "file"],
)
def test_core_and_person_ordered_merges_never_take_the_stand_in(origin: str, config: Any, default: str) -> None:
    """The assessment of a core pull request, also of a person's order (`api`) and a merge order, is that of the
    profile its trusted state names, as before #2687: `engine.inputs_of` names no profile, and without the file the
    stage is never `feature`."""
    found_row = core_row(stored(guardless(), config=config), origin=origin)
    inputs, _origin = engine.inputs_of((found_row[0], default, *found_row[2:]), core_request(), NOW)
    assert inputs.profile is None
    removed = merge_assess._guard_removed(inputs)
    expected = merge_assess.assess(
        dataclasses.replace(inputs, profile=profile_of(inputs.config, default, guard_removed=removed))
    )
    found = merge_assess.assess(inputs)
    assert found == expected
    if config is not ...:
        assert found.profile in ("undeclared", "main_direct")
        assert found.stage != "feature"
        assert found.verdict not in ("merge", "person")
