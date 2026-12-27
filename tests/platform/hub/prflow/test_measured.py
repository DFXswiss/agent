"""The pull request with the results of a measuring run in the flow (`agent_hub.prflow.measured`, ADR-2852), on
PostgreSQL: its light checks start without a review, and nothing of the flow that needs a model is ever planned."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import dispatch, jobs, start, store
from tests.platform.hub.prflow.test_dispatch import Dispatching
from tests.platform.hub.prflow.test_record_start import AGENT, LISTED, _facts, _passes, _scene
from tests.platform.hub.prflow.test_shadow import Pool
from tests.platform.hub.records.test_store import HEAD, NUMBER, OTHER, Scene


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
    _facts(owner, scene, light_missing=False, checks="success")
    _run(owner, scene)
    assert _passes(hub_pool, now, monkeypatch, Dispatching(listed=LISTED), first=0, last=180) == {}
    assert _kinds(owner, scene) <= {"status"}
