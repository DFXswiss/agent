"""ADR-1688 through the hub's pull reader and a real PostgreSQL: while the switch `merge_executor` is on, a build keeps
the inputs of the merge assessment beside auto-merge's facts (`agent_hub.mergepolicy.inputs`, key `merge_policy`),
which auto-merge's decision does not read; off, nothing is added. A pull request a live merge request of the hub's
merge executor names is due for a build also when no candidate link names it (`hubfacts._REQUESTED`).

Red on the old state: the reader kept no state of the checks a base's rulesets require, and built no facts for a pull
request only a merge request named."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.automerge import hubfacts
from agent_hub.crypto.ids import uuid7
from agent_hub.features import MERGE_EXECUTOR, Switches
from agent_hub.mergepolicy import engine
from agent_hub.mergepolicy import inputs as merge_inputs
from agent_hub.merging.policy import Pinned
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_decision import setting
from tests.platform.hub.automerge.test_hubfacts_lifecycle import HEAD, Scene, built, scene

__all__ = ["scene"]

KEPT = {"config": {"a38": {"exclude": ["staging", "main"]}}, "release_gate": "none"}


def kept_facts(scene: Scene) -> dict[str, Any]:
    [found] = scene.desk.rows("SELECT facts FROM hub.core_pull_facts WHERE repo_id = %s", str(scene.repo.id))
    return dict(found[0])


@pytest.fixture
def stub_inputs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`with_inputs` answers `KEPT` and records the repository it was asked for."""
    asked: list[str] = []

    async def with_inputs(_read: Any, repo: str, found: hubfacts.Built) -> hubfacts.Built:
        asked.append(repo)
        return replace(found, facts={**found.facts, merge_inputs.KEY: KEPT})

    monkeypatch.setattr(merge_inputs, "with_inputs", with_inputs)
    return asked


def test_with_the_executor_on_a_build_keeps_the_inputs_beside_the_facts(scene: Scene, stub_inputs: list[str]) -> None:
    scene.context.config = type(scene.context.config)(features=Switches("dev", frozenset({MERGE_EXECUTOR})))
    scene.run(built())
    assert stub_inputs == ["invented-org/invented-core"]
    assert kept_facts(scene)[merge_inputs.KEY] == KEPT
    found = scene.decided()  # auto-merge decides on its own facts as before
    assert (found["state"], found["reason"]) == ("waiting", "executor_unavailable"), found


def test_the_engine_assesses_the_requested_head_on_the_kept_facts(scene: Scene, stub_inputs: list[str]) -> None:
    """The engine's one statement (`engine._ROW`) on a real database: the kept facts of the build and the inputs beside
    them decide a request of the hub's own path; a moved head and an unknown request are refused."""
    scene.desk.execute(
        "UPDATE hub.core_repo SET full_name = 'dfxswiss/app', default_branch = 'develop' WHERE id = %s",
        str(scene.repo.id),
    )
    scene.context.config = type(scene.context.config)(features=Switches("dev", frozenset({MERGE_EXECUTOR})))
    scene.run(built())
    request = _request(scene)
    # the workgroup's kept constraints held (their own check is ADR-1316 D-7's, tested with it)
    assessor = engine.HubAssessor(
        scene.desk.hub.pool, scene.desk.hub.clock, criteria_on_hub=True, criteria=lambda _connection, _request: None
    )
    pinned = Pinned(str(request), "dfxswiss/app", support.NUMBER, "develop", HEAD, engine.VERSION, 0)
    found = assessor.assess(pinned)
    assert (found.passes, found.head_sha, found.policy_version, found.reasons) == (True, HEAD, engine.VERSION, ())
    assert found.method in ("merge", "squash")
    moved = assessor.assess(replace(pinned, head_sha="d" * 40))
    assert moved.passes is False
    unknown = assessor.assess(replace(pinned, id=str(uuid7())))
    assert (unknown.passes, unknown.reasons) == (False, ("pull_unknown",))


def _request(scene: Scene) -> str:
    request = uuid7()
    scene.desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/app', %s, 'develop', %s,"
        " 'hub', 'auto_merge', 'key-00001', 'queued', now(), now())",
        request,
        scene.desk.org,
        scene.desk.wg,
        support.NUMBER,
        HEAD,
    )
    return str(request)


def test_with_the_executor_off_nothing_is_added(scene: Scene, stub_inputs: list[str]) -> None:
    scene.run(built())
    assert stub_inputs == []
    assert merge_inputs.KEY not in kept_facts(scene)


def _due(scene: Scene) -> list[int]:
    with scene.desk.hub.pool.connection() as connection:
        return [pull.number for pull in hubfacts.due(connection, scene.desk.hub.clock())]


def test_a_live_merge_request_and_a_changed_pull_request_are_built_before_facts_that_merely_aged(scene: Scene) -> None:
    """Incident of 2026-12-22: agent#2034 and #2035 were finished, the reader reported `ok`, and still the hub had no
    fresh facts of their heads - the least recently built pull request came first, so the rebuild after a Review 2
    waited behind the routine rebuild of every other candidate, and the merge requests found no facts. Red on the old
    state: with one build per pass the never-built candidate came first, before the requested one."""
    scene.desk.execute("UPDATE hub.core_repo SET full_name = 'dfxswiss/app' WHERE id = %s", str(scene.repo.id))
    other = support.NUMBER + 1
    scene.desk.execute(
        "INSERT INTO hub.core_pull SELECT (jsonb_populate_record(NULL::hub.core_pull,"
        " to_jsonb(p) || jsonb_build_object('id', %s::uuid, 'number', %s::int))).*"
        " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s",
        uuid7(),
        other,
        str(scene.repo.id),
        support.NUMBER,
    )
    now = scene.desk.hub.clock()
    # the requested pull request was built a minute ago and changed since (a Review 2 comment); the candidate has none
    scene.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, facts, built_at, source_read_at)"
        " VALUES (%s, %s, %s, %s, '{}'::jsonb, %s, %s)",
        str(scene.repo.id),
        other,
        scene.desk.org,
        HEAD,
        now - timedelta(minutes=1),
        now - timedelta(minutes=1),
    )
    scene.desk.execute(
        "UPDATE hub.core_pull SET changed_at = %s WHERE repo_id = %s AND number = %s", now, str(scene.repo.id), other
    )
    scene.desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, created_at, updated_at) VALUES (%s, %s, %s, 'dfxswiss/app', %s, 'develop', %s,"
        " 'hub', 'auto_merge', 'key-00002', 'queued', now(), now())",
        uuid7(),
        scene.desk.org,
        scene.desk.wg,
        other,
        HEAD,
    )
    with scene.desk.hub.pool.connection() as connection:
        assert [pull.number for pull in hubfacts.due(connection, now, limit=1)] == [other]
        assert [pull.number for pull in hubfacts.due(connection, now, limit=2)] == [other, support.NUMBER]


def test_a_live_merge_request_makes_its_pull_request_due(scene: Scene) -> None:
    scene.desk.execute("UPDATE hub.core_repo SET full_name = 'dfxswiss/app' WHERE id = %s", str(scene.repo.id))
    assert _due(scene) == [support.NUMBER]  # the link is a candidate
    status, body = setting(scene.checkpoints, "off")
    assert status == 200, body
    assert _due(scene) == []  # set off: no candidate, no coordinator, no request
    request = _request(scene)
    assert _due(scene) == [support.NUMBER]
    scene.desk.execute(
        "UPDATE hub.merge_request SET state = 'refused', reason = 'grant_revoked', ended_at = now() WHERE id = %s",
        request,
    )
    assert _due(scene) == []  # an ended request makes nothing due
