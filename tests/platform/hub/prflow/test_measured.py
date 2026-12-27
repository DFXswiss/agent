"""The pull request with the results of a measuring run in the flow (`agent_hub.prflow.measured`, ADR-2852), on
PostgreSQL: its light checks start and are re-run without a review, and nothing of the flow that needs a model is ever
planned."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_hub import features
from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import dispatch, jobs, live, start, store
from agent_hub.prflow.facts import FactsAssessor
from agent_hub.prflow.plan import Assessment
from tests.platform.hub.prflow import test_live as writes
from tests.platform.hub.prflow.test_dispatch import Dispatching
from tests.platform.hub.prflow.test_record_start import AGENT, APP, LIGHT, LISTED, _facts, _passes, _scene, lead
from tests.platform.hub.prflow.test_shadow import Pool
from tests.platform.hub.records.test_decide import FLOW
from tests.platform.hub.records.test_store import HEAD, NUMBER, OTHER, Scene

WRITING = features.Switches("local", FLOW.on | {features.HUB_PR_LIVE})
"""The switches of the flow while the hub also carries out its writes."""
RED: dict[str, Any] = {"light_missing": False, "checks": "failure", "red_checks": True}
"""The kept facts of a head whose light checks failed."""
RUN_OF: dict[str, dict[str, Any]] = {"own": {}, "head": {"commit": OTHER}, "number": {"number": NUMBER + 1}}
"""The measuring run of the pull request itself, of another commit of it, and of another pull request."""


@pytest.fixture(autouse=True)
def _positions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts as a hub that just started."""
    monkeypatch.setattr(jobs, "_after", [store.FIRST])
    monkeypatch.setattr(dispatch, "RESUME", [None])
    monkeypatch.setattr(start, "BLOCKED", {})


def _run(owner: psycopg.Connection[Any], scene: Scene, *, number: int = NUMBER, commit: str = HEAD) -> None:
    """A finished measuring run that ended with this pull request at this commit."""
    owner.execute(
        "INSERT INTO hub.measuring_run (id, org_id, repo_id, head, lists, night, state, commit_sha, number, created_at,"
        " ended_at) VALUES (%s, %s, %s, %s, %s, '2026-12-27', 'done', %s, %s, now(), now())",
        (uuid7(), scene.org, scene.repo, "d" * 40, ["e" * 40, "f" * 40], commit, number),
    )


def _kinds(owner: psycopg.Connection[Any], scene: Scene) -> set[str]:
    rows = owner.execute("SELECT kind FROM hub.core_pull_intent WHERE repo_id = %s", (scene.repo,)).fetchall()
    return {row[0] for row in rows}


@pytest.mark.parametrize("state", ["current", "aged", "changed", "throttled"])
def test_its_light_checks_start_without_a_review(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
) -> None:
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    lead(owner, scene)
    _facts(owner, scene, state)
    _run(owner, scene)
    dispatcher = Dispatching(listed=LISTED)
    assert set(_passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=180)) == {scene.org}
    assert [(write.kind, write.head_sha) for write in dispatcher.writes] == [("ci_dispatch", HEAD)]
    assert _kinds(owner, scene) <= {"ci_dispatch", "status"}


@pytest.mark.parametrize("other", ["head", "number", "none"])
def test_any_other_pull_request_waits_for_its_review(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    other: str,
) -> None:
    """A commit somebody pushed onto the pull request ends the exemption, and so does another number."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    lead(owner, scene)
    _facts(owner, scene)
    if other != "none":
        _run(owner, scene, **({"commit": OTHER} if other == "head" else {"number": NUMBER + 1}))
    assert _passes(hub_pool, now, monkeypatch, Dispatching(listed=LISTED), first=0, last=180) == {}
    assert "ci_dispatch" not in _kinds(owner, scene)


def test_green_checks_bring_no_ready_and_no_merge(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person merges it, although nothing of the flow is left to wait for."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    lead(owner, scene)
    _facts(owner, scene, light_missing=False, checks="success")
    _run(owner, scene)
    assert _passes(hub_pool, now, monkeypatch, Dispatching(listed=LISTED), first=0, last=180) == {}
    assert _kinds(owner, scene) <= {"status"}


def _red_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """The mirror holds one failed run of the light workflow the repository's trusted file names."""
    writes._kept(monkeypatch, writes._run(1, "completed", "failure", workflow_file=LIGHT[0]))


def test_its_red_light_checks_are_re_run_without_a_review(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass that plans the re-run and the one that carries it out judge the head alike, and it goes out once."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, APP)
    lead(owner, scene)
    _facts(owner, scene, **RED)
    _run(owner, scene)
    _red_run(monkeypatch)
    recording = writes.Recording()
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters({scene.org: recording})])
    monkeypatch.setattr(live, "PACE", [live.Pace()])
    context = SimpleNamespace(pool=hub_pool, clock=lambda: now, config=SimpleNamespace(features=WRITING))
    for _ in range(2):
        jobs.sweep(context)
        live.sweep(context)
    assert [(write.kind, write.runs) for write in recording.writes if write.kind != "status"] == [("ci_rerun", (1,))]
    assert _kinds(owner, scene) == {"ci_rerun", "status"}


@pytest.mark.parametrize("kind", ["ci_dispatch", "ci_recover", "ci_rerun"])
@pytest.mark.parametrize(
    ("whose", "outcome"), [("own", "done"), ("head", "stale"), ("number", "stale"), ("none", "stale")]
)
def test_a_recorded_write_of_the_light_checks_needs_a_review_of_every_other_pull_request(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    *,
    kind: str,
    whose: str,
    outcome: str,
) -> None:
    """Right before the write, on the hub's own facts of a head without any review."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, APP)
    lead(owner, scene)
    _facts(owner, scene, **(RED if kind == "ci_rerun" else {}))
    if whose != "none":
        _run(owner, scene, **RUN_OF[whose])
    _red_run(monkeypatch)
    writes._intent(owner, scene.repo, kind, now - writes.EARLIER, org=scene.org)
    recording = writes.Recording()
    writers = live.OrgWriters({scene.org: recording})
    assert live.run_pass(hub_pool, now, writers, FactsAssessor(records=True)) == {outcome: 1}
    assert [write.kind for write in recording.writes] == [kind] * (outcome == "done")


@pytest.mark.parametrize(
    ("kind", "found"),
    [
        ("ci_approve", replace(writes.RELEASING, review1="missing", review2="missing", fork_approval_allowed=False)),
        ("ci_approve", replace(writes.RELEASING, holds=("draft_hold:held",))),
        ("ci_rerun", replace(writes.RED, review1="missing", holds=("draft_hold:held",))),
        ("ci_rerun", replace(writes.RED, review1="missing", light_rerunnable=False)),
        ("ci_dispatch", replace(writes.ALLOWING, review1="missing", light="pending")),
    ],
)
def test_only_the_review_is_waived_right_before_a_write(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    *,
    kind: str,
    found: Assessment,
) -> None:
    """Every other condition holds for the measuring pull request too, above all the approval of a held run."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, APP)
    lead(owner, scene)
    _facts(owner, scene)
    _run(owner, scene)
    _red_run(monkeypatch)
    writes._intent(owner, scene.repo, kind, now - writes.EARLIER, org=scene.org)
    recording = writes.Recording()
    writers = live.OrgWriters({scene.org: recording})
    assert live.run_pass(hub_pool, now, writers, writes.Assessing(found)) == {"stale": 1}
    assert recording.writes == []
