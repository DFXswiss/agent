"""The pull request with the results of a measuring run in the flow (`agent_hub.prflow.measured`, ADR-2852), on
PostgreSQL: its light checks start and are re-run without a review, and nothing of the flow that needs a model is ever
planned."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_hub import features
from agent_hub.automerge import hubfacts
from agent_hub.crypto.ids import uuid7
from agent_hub.prflow import dispatch, jobs, live, measured, start, store
from agent_hub.prflow.facts import FactsAssessor
from agent_hub.prflow.plan import Assessment
from tests.platform.hub.prflow import test_live as writes
from tests.platform.hub.prflow.test_dispatch import Dispatching
from tests.platform.hub.prflow.test_record_start import (
    AGENT,
    APP,
    LIGHT,
    LISTED,
    WALLET,
    _asked,
    _facts,
    _passes,
    _pull,
    _scene,
    lead,
)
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


def test_a_head_without_facts_is_built_reported_and_then_started(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """DFXswiss/wallet-api#398 on 2026-12-30: no task, no review, no facts. Red before: no build was due, so nothing
    started, and nothing said so."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, WALLET)
    _run(owner, scene)
    assert (scene.repo, NUMBER) in [(pull.repo_id, pull.number) for pull in hubfacts.due(owner, now)]
    dispatcher = Dispatching(listed=LISTED)
    assert _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=60) == {}
    assert _asked(owner, scene) == []  # not yet two minutes
    assert _passes(hub_pool, now, monkeypatch, dispatcher, first=120, last=300) == {}
    assert _asked(owner, scene) == [start.NOT_STARTED]  # once, however many passes follow
    _facts(owner, scene)
    assert list(_passes(hub_pool, now, monkeypatch, dispatcher, first=300, last=420)) == [scene.org]
    assert [(write.kind, write.head_sha) for write in dispatcher.writes] == [("ci_dispatch", HEAD)]


def test_a_planned_start_that_cannot_leave_the_hub_is_reported(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    scene = _scene(writer, owner, WALLET)
    _facts(owner, scene)
    _run(owner, scene)
    held = Dispatching("no_provider", listed=LISTED)
    assert _passes(hub_pool, now, monkeypatch, held, first=0, last=240) == {}
    assert _asked(owner, scene) == [start.NOT_STARTED]
    assert start.NOT_STARTED in measured.ASKS


def test_nothing_is_reported_where_no_start_is_missing(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A start that was sent, light checks that ran, and a pull request that a commit of somebody else moved on."""
    now = datetime.now(UTC)
    sent, ran, other = (_scene(writer, owner, WALLET) for _ in range(3))
    _facts(owner, sent)
    _facts(owner, ran, light_missing=False, checks="success")
    for scene in (sent, ran):
        _run(owner, scene)
    _run(owner, other, commit=OTHER)
    begun = _passes(hub_pool, now, monkeypatch, Dispatching(listed=LISTED), first=0, last=300)
    assert list(begun) == [sent.org]
    assert [_asked(owner, scene) for scene in (sent, ran, other)] == [[], [], []]


def test_the_two_minutes_run_anew_from_the_hub_s_newer_commit(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """The hub writes its commit anew when the pull request conflicts, long after the run ended."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, WALLET)
    _run(owner, scene)
    moved = now + timedelta(hours=5)
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " VALUES (%s, %s, %s, %s, %s, 'head', %s, %s, 'reconcile')",
        (uuid7(), scene.org, scene.repo, NUMBER, moved, OTHER, HEAD),
    )
    pull, chain = _pull(owner, scene), jobs.chains()[WALLET]
    late = moved + timedelta(seconds=start.START_SECONDS)
    assert start.overdue(owner, pull, chain, None, late - timedelta(seconds=1)) is None
    assert start.overdue(owner, pull, chain, None, late) is not None


def test_a_head_without_a_start_is_planned_before_the_cycle_reaches_it(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    monkeypatch.setattr(jobs, "SWEEP_LIMIT", 1)
    scenes = [_scene(writer, owner, WALLET) for _ in range(3)]
    waiting = max(scenes, key=lambda scene: scene.repo)  # the last one of the cycle
    _facts(owner, waiting)
    _run(owner, waiting)
    assert store.unstarted(owner, 5) == [(waiting.repo, NUMBER)]
    jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda: now, config=SimpleNamespace(features=FLOW)))
    assert "ci_dispatch" in _kinds(owner, waiting)
    assert store.unstarted(owner, 5) == []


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


def _red_facts(owner: psycopg.Connection[Any], scene: Scene, attempt: int = 1) -> None:
    """The kept facts of a head whose light run (`_red_run`) failed, with the triage a build gives it."""
    _facts(owner, scene, **RED)
    triage = {"stale": 0, "red": True, "checks": "failure", "rerun": [[1, attempt]], "going": False}
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s",
        (json.dumps({"triage": triage}), scene.repo),
    )


def _red_run(monkeypatch: pytest.MonkeyPatch, attempt: int = 1) -> None:
    """The mirror holds one failed run of the light workflow the repository's trusted file names."""
    writes._kept(monkeypatch, writes._run(1, "completed", "failure", workflow_file=LIGHT[0], attempt=attempt))


@pytest.mark.parametrize(
    ("triaged", "mirrored", "named"),
    [(1, 1, (1,)), (2, 1, ()), (1, 2, ()), (2, 2, ())],
    ids=["both the first", "the mirror is behind", "the triage is behind", "both a later one"],
)
def test_its_red_light_checks_are_re_run_without_a_review(  # noqa: PLR0917 - fixtures and parameters
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    triaged: int,
    mirrored: int,
    named: tuple[int, ...],
) -> None:
    """The pass that plans the re-run and the one that carries it out judge the head alike, and it goes out once. It
    names the run only when the triage and the mirror both show its first attempt. Red before with a mirror behind the
    triage: the write did not read the triage's attempt, so a run that had its re-run got another one."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, APP)
    lead(owner, scene)
    _red_facts(owner, scene, triaged)
    _run(owner, scene)
    _red_run(monkeypatch, mirrored)
    recording = writes.Recording()
    monkeypatch.setattr(live, "WRITER", [live.OrgWriters({scene.org: recording})])
    monkeypatch.setattr(live, "PACE", [live.Pace()])
    context = SimpleNamespace(pool=hub_pool, clock=lambda: now, config=SimpleNamespace(features=WRITING))
    for _ in range(2):
        jobs.sweep(context)
        live.sweep(context)
    assert [(write.kind, write.runs) for write in recording.writes if write.kind != "status"] == [("ci_rerun", named)]
    assert _kinds(owner, scene) == {"ci_rerun", "status"}


def test_a_failure_of_an_older_head_is_not_re_run_beside_a_plain_one(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The triage names the plain run 1 and leaves out the stale run 2 of the same light workflow. Red before: the
    write took every red first attempt the mirror holds, so both went out (ADR-1467 section 2)."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, APP)
    lead(owner, scene)
    _red_facts(owner, scene)
    _run(owner, scene)
    plain, stale = (writes._run(ident, "completed", "failure", workflow_file=LIGHT[0]) for ident in (1, 2))
    writes._kept(monkeypatch, plain, stale)
    writes._intent(owner, scene.repo, "ci_rerun", now, org=scene.org)
    recording = writes.Recording()
    writers = live.OrgWriters({scene.org: recording})
    assert live.run_pass(hub_pool, now, writers, FactsAssessor(records=True)) == {"done": 1}
    assert [(write.kind, write.runs) for write in recording.writes] == [("ci_rerun", (1,))]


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
    (_red_facts if kind == "ci_rerun" else _facts)(owner, scene)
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
