"""The pull request no task leads in the flow (`agent_hub.prflow.unled`, ADR-1921, amendment of 2026-12-27), on
PostgreSQL: its light checks start without a Review 1, and nothing else of the flow changes for it."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from agent_hub.coordinator import light
from agent_hub.prflow import dispatch, jobs, live, start, store, unled
from agent_hub.prflow.facts import FactsAssessor
from agent_hub.prflow.plan import Assessment
from tests.platform.hub.prflow import test_live as writes
from tests.platform.hub.prflow.test_dispatch import Dispatching
from tests.platform.hub.prflow.test_record_start import AGENT, APP, LISTED, _facts, _passes, _scene, lead
from tests.platform.hub.prflow.test_shadow import Pool
from tests.platform.hub.records.test_store import HEAD, NUMBER, Scene

UNREVIEWED = replace(writes.ALLOWING, review1="missing", review2="missing", holds=())


@pytest.fixture(autouse=True)
def _positions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts as a hub that just started."""
    monkeypatch.setattr(jobs, "_after", [store.FIRST])
    monkeypatch.setattr(dispatch, "RESUME", [None])
    monkeypatch.setattr(start, "BLOCKED", {})


def _kinds(owner: psycopg.Connection[Any], scene: Scene) -> set[str]:
    rows = owner.execute("SELECT kind FROM hub.core_pull_intent WHERE repo_id = %s", (scene.repo,)).fetchall()
    return {row[0] for row in rows}


@pytest.mark.parametrize("repo", [AGENT, APP])
@pytest.mark.parametrize("state", ["current", "aged", "changed", "throttled", "moved"])
def test_its_light_checks_start_without_a_review(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    *,
    repo: str,
    state: str,
) -> None:
    """#3028 of DFXswiss/agent: red on the old state, which started nothing for any head of it."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, repo)
    _facts(owner, scene, state)
    dispatcher = Dispatching(listed=LISTED)
    assert set(_passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=180)) == {scene.org}
    assert [(write.kind, write.head_sha) for write in dispatcher.writes] == [("ci_dispatch", HEAD)]
    assert _kinds(owner, scene) <= {"ci_dispatch", "status"}


@pytest.mark.parametrize("case", ["led", "just opened", "fork", "conflict", "held"])
def test_every_other_pull_request_waits_for_its_review(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    kept: dict[str, dict[str, Any]] = {"fork": {"fork": True}, "held": {"draft_hold": "held"}}
    _facts(owner, scene, **kept.get(case, {}))
    if case == "led":
        lead(owner, scene)
    elif case == "just opened":
        owner.execute("UPDATE hub.core_pull SET created_at = now() WHERE repo_id = %s", (scene.repo,))
    elif case == "conflict":
        owner.execute(
            "UPDATE hub.core_pull SET mergeable = 'conflict', mergeable_current = true, mergeable_head_sha = head_sha"
            " WHERE repo_id = %s",
            (scene.repo,),
        )
    assert _passes(hub_pool, now, monkeypatch, Dispatching(listed=LISTED), first=0, last=180) == {}
    assert "ci_dispatch" not in _kinds(owner, scene)


def test_a_closed_task_leads_nothing(writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]) -> None:
    scene = _scene(writer, owner, AGENT)
    lead(owner, scene)
    found = store.read_pull(owner, scene.repo, NUMBER)
    assert found is not None
    assert not found.unled
    owner.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", (scene.task,))
    found = store.read_pull(owner, scene.repo, NUMBER)
    assert found is not None
    assert found.unled


def test_green_light_checks_bring_neither_ready_nor_a_merge(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene, light_missing=False, checks="success")
    assert _passes(hub_pool, now, monkeypatch, Dispatching(listed=LISTED), first=0, last=180) == {}
    assert not _kinds(owner, scene) & {"ready", "merge_request", "ci_dispatch"}


@pytest.mark.parametrize(("led", "outcome"), [(False, "done"), (True, "stale")])
@pytest.mark.parametrize("found", [UNREVIEWED, replace(UNREVIEWED, light="failed")])
def test_the_write_is_judged_as_its_plan_was(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    *,
    led: bool,
    outcome: str,
    found: Assessment,
) -> None:
    """Right before the write a task may have taken the pull request over: then its review decides again."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, APP)
    _facts(owner, scene)
    if led:
        lead(owner, scene)
    kind = "ci_dispatch" if found.light == "missing" else "ci_rerun"
    writes._kept(monkeypatch, writes._run(1, "completed", "failure", workflow_file=".github/workflows/ci.yml"))
    writes._intent(owner, scene.repo, kind, now - writes.EARLIER, org=scene.org)
    recording = writes.Recording()
    writers = live.OrgWriters({scene.org: recording})
    assert live.run_pass(hub_pool, now, writers, writes.Assessing(found)) == {outcome: 1}
    assert [write.kind for write in recording.writes] == [kind] * (outcome == "done")


@pytest.mark.parametrize(
    "change",
    [
        {"review1": "clean"},
        {"review1": "defects"},
        {"light": "passed"},
        {"light": "pending"},
        {"light": "not_required"},
        {"light": "unreadable"},
        {"holds": ("draft_hold:held",)},
    ],
)
def test_nothing_is_waived_where_a_review_or_a_result_exists(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], change: dict[str, Any]
) -> None:
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    pull = store.read_pull(owner, scene.repo, NUMBER)
    assert pull is not None
    waived = unled.assessed(pull.view, UNREVIEWED)
    assert (waived.review1, waived.review2) == ("clean", "missing")
    assert not waived.ready_allowed
    assert not waived.merge_allowed
    found = replace(UNREVIEWED, **change)
    assert unled.assessed(pull.view, found) is found


def test_the_platform_s_own_light_checks_wait_for_the_record(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    pull = store.read_pull(owner, scene.repo, NUMBER)
    assert pull is not None
    assert FactsAssessor(records=True).assess(owner, pull) is not None
    monkeypatch.setattr(light, "platform_runs", lambda _repo: True)
    assert not unled.waives(pull.view, UNREVIEWED)
