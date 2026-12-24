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
- with `pull_records_outside_hub` or `merge_executor` off the job and the build read and write nothing."""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import sys
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from psycopg.types.json import Jsonb

from agent_hub import features, github_access
from agent_hub.automerge import hubfacts
from agent_hub.automerge.conditions import Conditions, method_of
from agent_hub.mergepolicy import engine
from agent_hub.mergepolicy import inputs as merge_inputs
from agent_hub.merging import executor, requests
from agent_hub.merging.policy import FACTS_PENDING, OUTSIDE, Pinned
from agent_hub.operations import limits
from agent_hub.records import outside_merge, outside_read
from tests.platform.feature_switches import without
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_ready_outside_hub import (
    ANSWER,
    CLEAN,
    HUB_OFF,
    NUMBER,
    Installation,
    context,
    installed,
    kept,
    read,
)
from tests.platform.hub.contexts.test_records_outside import HEAD, NEWER, REPO, overview
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.mergepolicy.corpus import feature_facts
from tests.platform.hub.mergepolicy.test_engine import APP, stored
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id

BASE = "develop"
READ: dict[str, Any] = {**CLEAN, "draft": False, "head_ref": "feature/outside", "default_branch": APP.default_branch}
"""The hub's read of a pull request ready for its merge (`outside_merge.BUILD_DUE`)."""
ON = features.Switches("local", frozenset(features.FEATURES))
EXECUTOR_OFF = without(features.MERGE_EXECUTOR)


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


def built(ops: Ops, facts: Any = None, *, base: str = BASE, age: float = 0.0) -> None:
    """The reader's build of the row's head (`outside_merge.KEEP`), `age` seconds before the hub's time."""
    found = feature_facts(APP) if facts is None else facts
    ops.desk.execute(
        "UPDATE hub.pull_record_pull SET merge_head = %s, merge_base = %s, merge_facts = %s, merge_failure = NULL,"
        " merge_built_at = %s",
        HEAD,
        base,
        Jsonb(stored(found)),
        ops.hub.clock() - timedelta(seconds=age),
    )


def ready(ops: Ops, facts: Any = None, *, review2: bool = True, base: str = BASE, seen: Any = None) -> None:
    """`REPO#544` at `HEAD` with a clean Review 1 (and Review 2) record, the hub's read `seen` and a build."""
    kept(ops, review2=review2)
    read(ops, READ if seen is None else seen)
    built(ops, facts, base=base)


def merged(ops: Ops, scope: Any = None) -> dict[str, int]:
    """One pass of the job `records.outside_merge`."""
    found = Installation(ops.desk.org) if scope is None else scope
    return outside_merge.run_pass(ops.hub.pool, ops.hub.clock(), found)


def asked(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT origin, actor_kind, repo, number, base, head_sha, state FROM hub.merge_request"
    )
    return found


def marks(ops: Ops) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows("SELECT merge_asked, merge_failure FROM hub.pull_record_pull")
    return found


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
    ready(ops, feature_facts(APP, checks="none"), seen={**READ, "checks": "none"})
    assert merged(ops) == {"no_checks": 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, "held:no_checks")]
    assert merged(ops) == {}


@pytest.mark.parametrize(
    ("facts", "review2", "base", "reason"),
    [
        (None, False, BASE, "review2"),
        (None, True, "main", "release_base"),
        (None, True, "staging", "release_base"),
        (feature_facts(APP, mergeable=False), True, BASE, "not_mergeable"),
        (feature_facts(APP, changes_requested=True), True, BASE, "changes_requested"),
    ],
)
def test_a_head_the_conditions_hold_back_keeps_its_reason_and_asks_nothing(
    ops: Ops, facts: Any, review2: bool, base: str, reason: str
) -> None:
    ready(ops, facts, review2=review2, base=base)
    assert merged(ops) == {reason: 1}
    assert asked(ops) == []
    assert marks(ops) == [(None, f"held:{reason}")]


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
    ready(ops, feature_facts(APP, change_class="none"))
    assert merged(ops) == {"person": 1}  # no failing rule, but no authorization of the hub's own: a person merges
    assert asked(ops) == []
    # `self_merge` of #2550 lifts the class as a merge order does (`assess.assess`); the order stands for it here, so
    # the test holds on a base branch with and without #2550
    monkeypatch.setattr(outside_merge, "conditions", lambda: Conditions(merge_order=True))
    built(ops, feature_facts(APP, change_class="none"))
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
    assert outside_merge.assessed(ops.hub.pool, pinned(ops), now, holding, HUB_OFF).reasons == ("pull_unknown",)
    assert outside_merge.assessed(ops.hub.pool, pinned(ops), now, lambda *_: "merge_criteria", ON).reasons == (
        "merge_criteria",
    )
    built(ops, feature_facts(APP, checks="none"))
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
        ops.desk.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, coordinated)"
            " VALUES (%s, %s, %s, now(), true)",
            new_id(),
            ops.desk.org,
            REPO.lower(),
        )
    else:
        overview(ops)
    with ops.hub.pool.connection() as connection:
        assert pull(connection, outside=True) is None
        # no row of `hub.core_pull` is kept for it here, so `PULL` finds none either; for an overview repository it
        # never answers (`coordinated` false), whatever the reader keeps
        assert pull(connection, outside=False) is None


@pytest.mark.parametrize(("switches", "admitted"), [(ON, True), (HUB_OFF, False)], ids=["on", "off"])
def test_the_merge_writer_admits_an_outside_repository_only_while_the_switch_is_on(
    ops: Ops, switches: Any, admitted: bool
) -> None:
    permitted = outside_merge.access(installed(ops.desk.org, REPO), switches)
    assert permitted(str(ops.desk.org), REPO) is admitted
    assert permitted("01a2a7f8-0000-7000-8000-0000000000ff", REPO) is False
    assert permitted(str(ops.desk.org), "example-org/elsewhere") is False


def build(ops: Ops, switches: Any = ON, budget: int = outside_merge.HOUR_MAX) -> int:
    """One build pass of the reader (`outside_merge.build_due`) with `budget` builds left in the hour."""
    call = outside_merge.build_due(
        context(ops, switches), object(), Installation(ops.desk.org), outside_read.Budget(budget)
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
        return hubfacts.Built(HEAD, BASE, stored(feature_facts(APP)), cast(Any, None))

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
    _state, facts = outside_read.facts_of({"repository": repository})
    assert facts is not None
    assert facts["default_branch"] == "develop"
    _state, facts = outside_read.facts_of({"repository": {**repository, "defaultBranchRef": {"name": "a b"}}})
    assert facts is not None
    assert facts["default_branch"] is None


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
