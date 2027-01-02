"""U-HUB-prflow start on the record, on PostgreSQL (docs/platform/pull-request-records.md, "What follows a record
instead of a comment"; `agent_hub.prflow.start`): a clean Review 1 record starts the light checks of its head within two
minutes, also while the reader's kept facts are out of date and no build comes.

The replay is the evidence of 2026-12-24 (production at 6b468e96): six heads of four core repositories got a clean
Review 1 record, no start, and kept `assessment_pending` as their last intent. Each is replayed in every state in which
the kept facts give no assessment (`hubfacts.fresh`), with the passes of `prflow.shadow` and `prflow.dispatch` at their
real intervals and without a build in between, as while the reader has no budget or builds other pull requests first."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import checks
from agent_hub.coordinator import noted
from agent_hub.crypto.ids import uuid7
from agent_hub.mergepolicy import inputs
from agent_hub.prflow import dispatch, jobs, runs, start, store
from agent_hub.prflow import plan as planner
from agent_hub.prflow.assessors import Assessor
from agent_hub.prflow.facts import FactsAssessor
from agent_hub.prflow.live import Write, WriteRefused
from agent_hub.prflow.plan import CI_WAIT_SECONDS, LIMITED_TRIES, TRIES, Assessment
from agent_hub.records.store import Finding
from tests.platform.hub.prflow.test_dispatch import Dispatching
from tests.platform.hub.prflow.test_shadow import Pool
from tests.platform.hub.records.test_decide import FLOW, decide, kept_facts
from tests.platform.hub.records.test_store import HEAD, NUMBER, OTHER, Scene, make_scene, review

AGENT, APP = "dfxswiss/agent", "dfxswiss/app"
WALLET, FRONT = "dfxswiss/wallet-api", "dfxswiss/front-api"
CASES = {
    "agent#2531": AGENT,  # last intent 11:48:46, record 12:00:22
    "app#2377": APP,  # 11:57:08, 11:57:54
    "wallet-api#261": WALLET,  # 11:46:09, 11:47:43
    "wallet-api#262": WALLET,  # 11:46:09, 11:47:08
    "front-api#108": FRONT,  # 11:42:00, 11:44:05
    "front-api#109": FRONT,  # 11:46:09, 11:46:58
}
"""The heads without a start and their repositories; the light checks were started by hand at 12:08 UTC."""
STATES = ("current", "aged", "changed", "throttled", "moved", "failed")
"""What the kept facts are when the record comes: `current` ones, which the record's own review row makes stale; built
too long ago; older than a change of a check; current while the reader has no budget; of the head before; and current
ones beside a failed build."""
LIGHT = [".github/workflows/ci.yml"]
LISTED = frozenset({AGENT, APP})
"""The repositories `light.LIGHT` names; the others take the workflows of their trusted file."""


@pytest.fixture(autouse=True)
def _positions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts as a hub that just started: the positions of the passes live in its memory only."""
    monkeypatch.setattr(jobs, "_after", [store.FIRST])
    monkeypatch.setattr(dispatch, "RESUME", [None])
    monkeypatch.setattr(start, "BLOCKED", {})


def _scene(writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], repo: str) -> Scene:
    scene = make_scene(writer)
    owner.execute(
        "UPDATE hub.core_repo SET full_name = %s, reader = 'ok', reconcile_seconds = 60 WHERE id = %s",
        (repo, scene.repo),
    )
    return scene


def _facts(owner: psycopg.Connection[Any], scene: Scene, state: str = "current", **changes: Any) -> None:
    """The kept facts of the scene's pull request in `state`, with the trusted lifecycle of its repository."""
    lifecycle = {"enabled": True, "auto_ready": True, "required_workflows": LIGHT, "light_workflows": LIGHT}
    if state == "moved":
        changes = {"light_missing": False, "checks": "success", **changes}  # the head before had its light checks
    facts = {**json.loads(kept_facts(**changes)), "merge_policy": {"config": {"lifecycle": lifecycle}}}
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, failure,"
        " built_at, source_read_at) SELECT p.repo_id, p.number, p.org_id, %(head)s, 'develop', %(facts)s, true,"
        " %(failure)s, now() - %(age)s::interval, GREATEST(now(), p.changed_at) - %(behind)s::interval"
        " FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
        " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha, base_ref = EXCLUDED.base_ref,"
        " facts = EXCLUDED.facts, checks_read = EXCLUDED.checks_read, failure = EXCLUDED.failure,"
        " built_at = EXCLUDED.built_at, source_read_at = EXCLUDED.source_read_at",
        {
            "head": OTHER if state == "moved" else HEAD,
            "facts": json.dumps({"heavy_rows_v2": "success", **facts}),
            "failure": "moved" if state == "failed" else None,
            "age": "20 minutes" if state == "aged" else "0",
            "behind": "1 day" if state == "changed" else "0",
            "repo": scene.repo,
            "number": NUMBER,
        },
    )
    if state == "throttled":
        owner.execute(
            "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL,"
            " reader_reset_at = now() + interval '1 hour' WHERE id = %s",
            (scene.repo,),
        )


def lead(owner: psycopg.Connection[Any], scene: Scene) -> None:
    """The scene's task created the pull request, so it leads it: its reviews are ordered (`prflow.unled`)."""
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'created', 'operation', now())",
        (uuid7(), scene.org, scene.repo, NUMBER, scene.task, scene.session, uuid7()),
    )


def led(owner: psycopg.Connection[Any], scene: Scene, *, enabled: bool = True) -> None:
    """The scene's task is responsible for the pull request, and its workgroup leads its pull requests (`enabled`) or
    not (`hub.wg_hub_leads`, `store.Pull.leads`)."""
    owner.execute("UPDATE hub.core_pull SET responsible_task = %s WHERE repo_id = %s", (scene.task, scene.repo))
    owner.execute(
        "INSERT INTO hub.wg_hub_leads (wg_id, org_id, enabled, set_by, set_at) VALUES (%s, %s, %s, %s, now())"
        " ON CONFLICT (wg_id) DO UPDATE SET enabled = EXCLUDED.enabled",
        (scene.wg, scene.org, enabled, uuid7()),
    )


FRESH = hubfacts.fresh
"""The rule of the kept facts' age itself, which `Clock` asks with the time of the passes."""


class Clock:
    """The time of the passes for what else happens in a test with `own_clock`. The kept facts age by it, not by the
    database's clock, which stands still while a test lets hours pass. And the reader builds the head again on it: every
    `hubfacts.REBUILD_S`, as one that does not change, and once the delivery ledger proves more (`proves`). No build is
    kept before a pass reached its time."""

    def __init__(self) -> None:
        self.head: tuple[psycopg.Connection[Any], Scene] | None = None
        self.built_at: datetime | None = None
        self.proven_at: datetime | None = None
        self.coming: datetime | None = None

    def proves(self, owner: psycopg.Connection[Any], scene: Scene, proven_at: datetime) -> None:
        """The builds taken `WALK` after `proven_at` or later prove until then that the head has no run."""
        self.head, self.coming = (owner, scene), proven_at

    def reach(self, at: datetime, monkeypatch: pytest.MonkeyPatch) -> None:
        """A pass runs at `at`: the facts are as old as they are then, and the build due by then is kept."""

        def fresh(row: Any, _now: datetime, **named: Any) -> bool:
            return FRESH(row, at, **named)

        monkeypatch.setattr(hubfacts, "fresh", fresh)
        if self.built_at is None:
            self.built_at = at  # the facts the test began with
        further = self.coming is not None and at >= self.coming + WALK
        if further:
            self.proven_at, self.coming = self.coming, None
        if self.head is not None and (further or at - self.built_at >= timedelta(seconds=hubfacts.REBUILD_S)):
            _keep(*self.head, at, self.proven_at)
            self.built_at = at


CLOCK: Clock | None = None
"""The clock of a test with `own_clock`; None: every build is kept at once, and the database's clock tells its age."""


@pytest.fixture
def own_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(globals(), "CLOCK", Clock())


def _passes(
    pool: Pool, begin: datetime, monkeypatch: pytest.MonkeyPatch, dispatcher: Dispatching, *, first: int, last: int
) -> dict[UUID, int]:
    """The passes of both jobs from `first` to `last` seconds after `begin` at their intervals, the slowest order (the
    dispatch job before the planner's pass of the same second); each organization's first start by its second. With
    `own_clock` the reader's build that is due comes before both."""
    monkeypatch.setattr(dispatch, "DISPATCHER", [dispatcher])
    begun: dict[UUID, int] = {}
    for second in range(first, last + 1, int(dispatch.INTERVAL_SECONDS)):
        at = begin + timedelta(seconds=second)
        if CLOCK is not None:
            CLOCK.reach(at, monkeypatch)
        context = SimpleNamespace(pool=pool, clock=lambda at=at: at, config=SimpleNamespace(features=FLOW))
        dispatch.sweep(context)
        for write in dispatcher.writes:
            assert write.org is not None
            begun.setdefault(write.org, second)
        if second % int(jobs.SWEEP_INTERVAL_SECONDS) == 0:
            jobs.sweep(context)
    return begun


def _asked(owner: psycopg.Connection[Any], scene: Scene) -> list[str]:
    """The reasons of the questions recorded for the head, as `GET /v1/orgs/{org}/pr-intents` shows them."""
    rows = owner.execute(
        "SELECT detail ->> 'reason' FROM hub.core_pull_intent WHERE repo_id = %s AND kind = 'ask' ORDER BY recorded_at",
        (scene.repo,),
    ).fetchall()
    return [str(row[0]) for row in rows]


def test_the_heads_of_2026_12_24_get_their_start_within_two_minutes(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red on the old state for every head in every state: without fresh facts the record planned nothing and no pass
    did later, and a start planned on current facts was deferred, since the record's own review row made them stale."""
    now = datetime.now(UTC)
    scenes = {(case, state): _scene(writer, owner, repo) for case, repo in CASES.items() for state in STATES}
    for (_case, state), scene in scenes.items():
        _facts(owner, scene, state)
        decide(writer, review(scene, at=now), FLOW, now=now)
    dispatcher = Dispatching(listed=LISTED)
    begun = _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=120)
    late = sorted(" ".join(name) for name, scene in scenes.items() if scene.org not in begun)
    assert late == []
    assert len(dispatcher.writes) == len(scenes)  # each head once, however many passes follow
    assert {(write.kind, write.head_sha) for write in dispatcher.writes} == {("ci_dispatch", HEAD)}
    assert [_asked(owner, scene) for scene in scenes.values()] == [[] for _ in scenes]


def test_a_record_stored_while_the_hub_restarts_gets_its_start_from_the_next_process(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record is committed and its process planned nothing (it ended, or ran the code from before); the new process
    knows only the rows: its first passes plan and carry out the start, although no facts are built again."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, WALLET)
    _facts(owner, scene, "aged")
    with monkeypatch.context() as ending:
        ending.setattr(jobs, "plan_record", lambda *_args, **_kwargs: jobs.RecordPlan("none"))
        decide(writer, review(scene, at=now), FLOW, now=now)
    begun = _passes(hub_pool, now, monkeypatch, Dispatching(listed=LISTED), first=30, last=120)
    assert list(begun) == [scene.org]


def test_a_head_whose_record_brought_no_start_is_shown_as_an_error_after_two_minutes(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without any facts of the pull request the hub cannot tell a fork from an own branch, and without the provider it
    cannot send: neither starts anything, and after two minutes the question `light_not_started` says so, once. The
    start follows as soon as it can."""
    now = datetime.now(UTC)
    unread, unsent = _scene(writer, owner, AGENT), _scene(writer, owner, FRONT)
    _facts(owner, unsent)
    for scene in (unread, unsent):
        decide(writer, review(scene, at=now), FLOW, now=now)
    held = Dispatching("no_provider", listed=LISTED)
    assert _passes(hub_pool, now, monkeypatch, held, first=0, last=60) == {}
    assert (_asked(owner, unread), _asked(owner, unsent)) == ([], [])  # not yet two minutes
    assert _passes(hub_pool, now, monkeypatch, held, first=120, last=300) == {}
    assert (_asked(owner, unread), _asked(owner, unsent)) == (["light_not_started"], ["light_not_started"])
    _facts(owner, unread, "aged")
    begun = _passes(hub_pool, now, monkeypatch, Dispatching(listed=LISTED), first=300, last=420)
    assert set(begun) == {unread.org, unsent.org}


def test_nothing_starts_and_nothing_is_an_error_where_no_start_belongs(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Out-of-date facts start nothing the fresh ones would not: a fork's head, a person's hold, light checks that ran
    already on the head, a merge blocker, a head without a change, and a repository whose light checks the platform
    runs itself."""
    now = datetime.now(UTC)
    fork, held, ran, blocked, empty = (_scene(writer, owner, AGENT) for _ in range(5))
    platform = _scene(writer, owner, "dfxswiss/backend")
    owner.execute("UPDATE hub.core_repo SET alias = 'api' WHERE id = %s", (platform.repo,))  # its chain is by alias
    _facts(owner, fork, "aged", fork=True)
    _facts(owner, held, "aged", draft_hold="held")
    _facts(owner, ran, "aged", light_missing=False)
    _facts(owner, blocked, "aged")
    _facts(owner, empty, "aged", no_change_yet=True)
    _facts(owner, platform, "aged")
    for scene in (fork, held, ran, empty, platform):
        decide(writer, review(scene, at=now), FLOW, now=now)
    decide(writer, review(blocked, Finding("merge_blocker", "security"), at=now), FLOW, now=now)
    assert _passes(hub_pool, now, monkeypatch, Dispatching(listed=LISTED), first=0, last=240) == {}
    assert [_asked(owner, scene) for scene in (fork, held, ran, blocked, empty, platform)] == [[]] * 6


UNREAD: dict[str, tuple[str, str]] = {
    "runs unread": ("aged", 'facts = facts || \'{"light_missing": false, "light_unread": true}\''),
    "checks unread": ("aged", "facts = facts || '{\"light_missing\": false}', checks_read = false"),
    "fresh, runs unread": ("current", 'facts = facts || \'{"light_missing": false, "light_unread": true}\''),
    "earlier head without configuration": ("moved", 'facts = facts || \'{"merge_policy": {"config": null}}\''),
}
"""Kept facts whose build could not read what the start needs: their state and what the build kept instead."""


def _unread(owner: psycopg.Connection[Any], scene: Scene, name: str) -> None:
    state, changed = UNREAD[name]
    _facts(owner, scene, state)
    owner.execute(f"UPDATE hub.core_pull_facts SET {changed} WHERE repo_id = %s".encode(), (scene.repo,))


@pytest.mark.parametrize("name", list(UNREAD))
def test_unread_facts_are_unknown_and_never_mean_that_no_start_belongs(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    """Nothing starts on a guess, the missing start is an error after two minutes, and it follows once the facts read;
    a start planned before the unread build waits for the next one instead of ending `stale`."""
    now = datetime.now(UTC)
    unplanned, planned = _scene(writer, owner, AGENT), _scene(writer, owner, AGENT)
    _facts(owner, planned)
    decide(writer, review(planned, at=now), FLOW, now=now)
    assert _dispatches(owner) == 1
    with monkeypatch.context() as ending:
        ending.setattr(jobs, "plan_record", lambda *_args, **_kwargs: jobs.RecordPlan("none"))
        decide(writer, review(unplanned, at=now), FLOW, now=now)
    scenes = (unplanned, planned)
    for scene in scenes:
        _unread(owner, scene, name)
    dispatcher = Dispatching(listed=LISTED)
    assert _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=60) == {}
    assert [_asked(owner, scene) for scene in scenes] == [[], []]
    assert _passes(hub_pool, now, monkeypatch, dispatcher, first=90, last=120) == {}
    assert [_asked(owner, scene) for scene in scenes] == [["light_not_started"], ["light_not_started"]]
    for scene in scenes:
        _facts(owner, scene, "aged")
    assert set(_passes(hub_pool, now, monkeypatch, dispatcher, first=150, last=240)) == {s.org for s in scenes}


def test_the_two_minutes_run_from_when_a_start_became_possible(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person's hold ends five minutes after the record. The pass that plans the start then asks nothing, nor does a
    pass within two minutes of it; the same holds while the facts of the head do not say whether a start is needed."""
    now = datetime.now(UTC)
    known, unknown = _scene(writer, owner, AGENT), _scene(writer, owner, AGENT)
    scenes = (known, unknown)
    for scene in scenes:
        _facts(owner, scene, "aged", draft_hold="held")
        decide(writer, review(scene, at=now), FLOW, now=now)
    held = Dispatching("no_provider", listed=LISTED)
    _passes(hub_pool, now, monkeypatch, held, first=0, last=300)
    assert _dispatches(owner) == 0
    _facts(owner, known, "aged")
    _unread(owner, unknown, "runs unread")
    _passes(hub_pool, now, monkeypatch, held, first=360, last=360)
    assert _dispatches(owner) == 1
    assert [_asked(owner, scene) for scene in scenes] == [[], []]
    _passes(hub_pool, now, monkeypatch, held, first=420, last=420)
    # the last pass that saw the hold was at 300 s; the known head's start was planned at 360 s
    assert [_asked(owner, scene) for scene in scenes] == [[], ["light_not_started"]]
    _passes(hub_pool, now, monkeypatch, held, first=480, last=480)
    assert [_asked(owner, scene) for scene in scenes] == [["light_not_started"], ["light_not_started"]]


def test_a_reopened_pull_request_gets_its_two_minutes_anew(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    decide(writer, review(scene, at=now), FLOW, now=now)
    reopened = now + timedelta(minutes=5)
    owner.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
        " VALUES (gen_random_uuid(), %s, %s, %s, %s, 'reopened', 'open', 'reconcile')",
        (scene.org, scene.repo, NUMBER, reopened),
    )
    pull, chain = _pull(owner, scene), jobs.chains()[AGENT]
    assert pull.view.cycle == 1
    late = reopened + timedelta(seconds=start.START_SECONDS)
    assert start.overdue(owner, pull, chain, None, late - timedelta(seconds=1)) is None
    assert start.overdue(owner, pull, chain, None, late) is not None


@pytest.mark.parametrize(
    ("outcomes", "missing"),
    [
        ((), True),
        (("claimed",), False),  # the call may have been sent; a run that never comes is the planner's recovery
        (("claimed", "done"), False),
        (("claimed", "refused:github_422"), True),
        (("claimed", "failed"), True),
        (("stale",), True),
    ],
)
def test_only_a_start_that_may_have_been_sent_counts_as_carried_out(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], outcomes: tuple[str, ...], missing: bool
) -> None:
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    for outcome in outcomes:
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) SELECT gen_random_uuid(), org_id,"
            " key, %s, %s FROM hub.core_pull_intent WHERE repo_id = %s AND kind = 'ci_dispatch'",
            (outcome, now, scene.repo),
        )
    late = now + timedelta(seconds=start.START_SECONDS)
    found = start.overdue(owner, _pull(owner, scene), jobs.chains()[AGENT], None, late)
    assert (found is not None) is missing


def test_the_heads_seen_without_a_start_are_forgotten_after_two_minutes() -> None:
    now = datetime.now(UTC)
    old, new = (UUID(int=1), 1, HEAD), (UUID(int=1), 2, HEAD)
    start.BLOCKED.update({old: now - timedelta(seconds=start.START_SECONDS), new: now})
    start.forget(now)
    assert list(start.BLOCKED) == [new]


def _pull(owner: psycopg.Connection[Any], scene: Scene) -> store.Pull:
    pull = store.read_pull(owner, scene.repo, NUMBER)
    assert pull is not None
    return pull


def test_a_pull_request_is_led_only_while_the_workgroup_of_its_responsible_task_leads(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """`store.Pull.leads` (the owner's order of 2026-12-28, `hub.wg_hub_leads`): the setting of the workgroup of the
    pull request's responsible task; a pull request without a responsible task is not led, whatever any workgroup
    says."""
    scene = _scene(writer, owner, AGENT)
    owner.execute("UPDATE hub.core_pull SET responsible_task = NULL WHERE repo_id = %s", (scene.repo,))
    owner.execute(
        "INSERT INTO hub.wg_hub_leads (wg_id, org_id, enabled, set_by, set_at) VALUES (%s, %s, true, %s, now())",
        (scene.wg, scene.org, uuid7()),
    )
    assert _pull(owner, scene).leads is False  # no responsible task
    led(owner, scene)
    assert _pull(owner, scene).leads is True
    led(owner, scene, enabled=False)
    assert _pull(owner, scene).leads is False
    led(owner, scene)
    owner.execute("UPDATE hub.task SET wg_id = %s WHERE id = %s", (uuid7(), scene.task))
    assert _pull(owner, scene).leads is False  # its task's workgroup has no row: off


def test_the_kept_facts_answer_only_what_cannot_go_out_of_date(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """`start.kept`: no assessment without facts, for another base, or while they do not say that it is no fork's; the
    facts of an earlier head name only what the lifecycle requires; a hold ends with the newer record of the head; and
    a run the reader saw is never started again."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    pull = _pull(owner, scene)
    assert start.kept(owner, pull) is None
    assert start.on_kept(owner, pull) == (pull, None)
    _facts(owner, scene, fork=None)
    assert start.kept(owner, pull) is None
    _facts(owner, scene, "moved")
    corrected, found = start.on_kept(owner, _pull(owner, scene))
    assert (corrected.view.fork, found and found.light, found and found.head_sha) == (False, "missing", HEAD)
    seen = start.kept(owner, replace(pull, light_seen=True))
    assert seen is not None
    assert seen.light == "pending"
    other_base = replace(pull, view=replace(pull.view, base="staging"))
    assert start.kept(owner, other_base) is None
    held_at = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    _facts(owner, scene, draft_hold="held", draft_held_at=held_at)
    holding = start.kept(owner, pull)
    assert holding is not None
    assert holding.holds == ("draft_hold:held",)
    decide(writer, review(scene, at=now), FLOW, now=now)
    released = start.kept(owner, pull)
    assert released is not None
    assert (released.holds, released.review1) == ((), "clean")
    assert (released.ready_allowed, released.merge_allowed, released.unchanged) == (False, False, False)
    _facts(owner, scene, "aged", no_change_yet=True)
    empty = start.kept(owner, pull)
    assert empty is not None
    assert empty.unchanged is True
    _facts(owner, scene, "moved", no_change_yet=True)  # of an earlier head: it says nothing of this one
    moved = start.kept(owner, pull)
    assert moved is not None
    assert moved.unchanged is False


def test_the_kept_facts_of_a_head_of_result_rows_alone_owe_no_review(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """`start.kept`: a head whose whole change is result rows of test runs reads as reviewed without a record, so its
    light checks start; only by the facts of exactly that head."""
    rows_only = "UPDATE hub.core_pull_facts SET facts = facts || '{\"rows_only\": true}'::jsonb WHERE repo_id = %s"
    scene = _scene(writer, owner, AGENT)
    lead(owner, scene)
    _facts(owner, scene)
    owed = start.kept(owner, _pull(owner, scene))
    assert owed is not None
    assert owed.review1 == "missing"
    owner.execute(rows_only, (scene.repo,))
    found = start.kept(owner, _pull(owner, scene))
    assert found is not None
    assert (found.review1, found.review2) == ("clean", "clean")
    _facts(owner, scene, "moved")
    owner.execute(rows_only, (scene.repo,))
    earlier = start.kept(owner, _pull(owner, scene))
    assert earlier is not None
    assert earlier.review1 == "missing"


def test_the_kept_facts_of_a_failed_build_exempt_no_head_from_its_review(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """`start.kept`: after a failed build the row still holds the facts of the build before, which say nothing of what
    the head changes now, so they exempt it from no review (as `result_rows.KEPT` asks).

    Red on the old state: the head read as reviewed, and its light checks started without a Review 1."""
    rows_only = "UPDATE hub.core_pull_facts SET facts = facts || '{\"rows_only\": true}'::jsonb WHERE repo_id = %s"
    scene = _scene(writer, owner, AGENT)
    lead(owner, scene)
    _facts(owner, scene, "failed")
    owner.execute(rows_only, (scene.repo,))
    failed = start.kept(owner, _pull(owner, scene))
    assert failed is not None
    assert (failed.review1, failed.review2) == ("missing", "missing")
    owner.execute("UPDATE hub.core_pull_facts SET failure = NULL WHERE repo_id = %s", (scene.repo,))
    built = start.kept(owner, _pull(owner, scene))
    assert built is not None
    assert (built.review1, built.review2) == ("clean", "clean")


@pytest.mark.parametrize(
    ("policy", "light"),
    [
        (None, "unreadable"),
        ({}, "unreadable"),
        ({"config": None}, "unreadable"),
        ({"config": {"lifecycle": {}}}, "unreadable"),  # out of form
        ({"config": {}}, "not_required"),  # the repository has no trusted file
        ({"config": {"lifecycle": None}}, "not_required"),
        ({"config": {"lifecycle": {"required_workflows": []}}}, "not_required"),
        ({"config": {"lifecycle": {"required_workflows": LIGHT}}}, "missing"),
        ({"config": {"lifecycle": {"required_workflows": [], "conditional_workflows": [
            {"workflow": LIGHT[0], "base_branches": ["develop"], "labels_any": []}]}}}, "missing"),
        ({"config": {"lifecycle": {"required_workflows": [], "conditional_workflows": [
            {"workflow": LIGHT[0], "base_branches": ["main"], "labels_any": ["web"]}]}}}, "missing"),
        ({"config": {"lifecycle": {"required_workflows": [], "conditional_workflows": [
            {"workflow": LIGHT[0], "base_branches": ["main"], "labels_any": ["other"]}]}}}, "not_required"),
    ],
)  # fmt: skip
def test_facts_of_an_earlier_head_name_what_the_base_requires_or_nothing_at_all(policy: Any, light: str) -> None:
    pull: Any = SimpleNamespace(light_seen=False, view=SimpleNamespace(base="develop", labels=("web",)))
    assert start._light((OTHER, HEAD), {inputs.KEY: policy}, pull) == light


def test_a_missing_start_is_an_error_only_where_a_start_belongs(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """`start.overdue`: not before two minutes, not without a record, for a conflict, a run seen, an assessment that
    holds, a branch off its route or a long-lived one; in a reopened cycle it is a question of its own."""
    now = datetime.now(UTC)
    late = now + timedelta(seconds=start.START_SECONDS)
    chain = jobs.chains()[AGENT]
    scene = _scene(writer, owner, AGENT)
    pull = _pull(owner, scene)
    assert start.overdue(owner, pull, chain, None, late) is None  # no record
    decide(writer, review(scene, at=now), FLOW, now=now)
    assert start.overdue(owner, pull, chain, None, late - timedelta(seconds=1)) is None
    first = start.overdue(owner, pull, chain, None, late)
    again = start.overdue(owner, replace(pull, view=replace(pull.view, cycle=1)), chain, None, late)
    assert first is not None
    assert again is not None
    assert (first.kind, first.detail["reason"], first.head_sha) == ("ask", start.NOT_STARTED, HEAD)
    assert first.key != again.key
    assert start.overdue(owner, replace(pull, light_seen=True), chain, None, late) is None
    changes: dict[str, Any]
    for changes in ({"conflict": True}, {"state": "closed"}, {"head_ref": "staging"}, {"base": "feature/y"}):
        view: Any = replace(pull.view, **changes)
        assert start.overdue(owner, replace(pull, view=view), chain, None, late) is None, changes
    _facts(owner, scene)
    found = start.kept(owner, pull)
    assert found is not None
    assert start.overdue(owner, pull, chain, found, late) is None  # the conflict and the others above were just seen
    start.BLOCKED.clear()
    assert start.overdue(owner, pull, chain, found, late) is not None
    for changes in ({"review1": "missing"}, {"light": "passed"}, {"holds": ("draft_hold:held",)}, {"unchanged": True}):
        other: Any = replace(found, **changes)
        assert start.overdue(owner, pull, chain, other, late) is None, changes


REFUSED: dict[str, Any] = {"checks": "failure", "red_checks": True}
"""The facts of a head that ignores a row of the test runs for its own task (`agent_hub.automerge.ignores`)."""


def _refused(owner: psycopg.Connection[Any], scene: Scene, *missing: str, **changes: Any) -> None:
    """The build of #3760 at 768e2763d and #3762 at a988033ca (2026-12-28): an ignored row is refused, so the facts
    say that a check failed, while the required workflows `missing` have no run of the head at all."""
    _facts(owner, scene, **{**REFUSED, **changes})
    more = {
        checks.LIGHT_ALONE: {"red": True, "checks": "failure", "rows": "failure"},
        checks.LIFECYCLE_OPEN: {"missing": [*missing, "check"], "running": [], "read": True},
        "check_details": {"not_started": [], "helpers": [], "time_limit": [], "ignores": [["web", "ignore_own_task"]]},
    }
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s", (json.dumps(more), scene.repo)
    )


def _outcomes(owner: psycopg.Connection[Any], scene: Scene) -> list[str]:
    rows = owner.execute(
        "SELECT r.outcome FROM hub.core_pull_intent i JOIN hub.core_pull_intent_run r ON r.org_id = i.org_id"
        " AND r.key = i.key WHERE i.repo_id = %s AND i.kind = 'ci_dispatch' ORDER BY r.ran_at, r.outcome",
        (scene.repo,),
    ).fetchall()
    return [str(row[0]) for row in rows]


def _canceller(owner: psycopg.Connection[Any], scene: Scene) -> None:
    """The one check run of every such head: the canceller's skipped `nothing to run`."""
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, read_at) VALUES (%s, %s, %s, %s, 'check_run', 'ci cancel', 'cancel older runs / nothing to run',"
        " 'completed', 'skipped', 77, now())",
        (uuid7(), scene.org, scene.repo, HEAD),
    )


@pytest.mark.parametrize("refused", ["before the record", "after the record"])
def test_a_red_fact_that_is_no_light_check_never_ends_the_start_of_a_head_without_a_light_run(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    refused: str,
) -> None:
    """#3760 and #3762 on 2026-12-28: the start is planned in the transaction of the record, whose own row makes the
    facts stale, and carried out on the fresh ones of the next build. The only check run is the canceller's skipped
    one. Red before: the start ended `stale`, and the fix of checks that never ran followed instead."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    _canceller(owner, scene)
    if refused == "before the record":
        _refused(owner, scene, *LIGHT)
    else:
        _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    assert _dispatches(owner) == 1  # planned with the record
    _refused(owner, scene, *LIGHT)  # the build that follows the record
    dispatcher = Dispatching(listed=LISTED)
    assert list(_passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=120)) == [scene.org]
    assert [(write.kind, write.head_sha) for write in dispatcher.writes] == [("ci_dispatch", HEAD)]
    assert "stale" not in _outcomes(owner, scene)
    assert _asked(owner, scene) == []


def test_a_head_that_lost_its_starts_gets_the_next_one_without_a_person(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hub from before ended the start `stale`: the first pass plans the next one, which goes out."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    owner.execute(
        "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) SELECT gen_random_uuid(), org_id,"
        " key, 'stale', %s FROM hub.core_pull_intent WHERE repo_id = %s AND kind = 'ci_dispatch'",
        (now, scene.repo),
    )
    _refused(owner, scene, *LIGHT)
    dispatcher = Dispatching(listed=LISTED)
    assert list(_passes(hub_pool, now, monkeypatch, dispatcher, first=30, last=240)) == [scene.org]
    assert _dispatches(owner) == 2
    assert len(dispatcher.writes) == 1


def test_starts_that_ended_stale_use_up_nothing(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #3780. Red before: after `TRIES` starts the hub had dropped itself the question `ci_lost` followed,
    and the head got no start for ever."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    for number in range(TRIES + 1):
        at = now + timedelta(hours=number)
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) SELECT gen_random_uuid(),"
            " i.org_id, i.key, 'stale', %s FROM hub.core_pull_intent i WHERE i.repo_id = %s AND i.kind = 'ci_dispatch'"
            " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run r WHERE r.org_id = i.org_id AND r.key = i.key)",
            (at, scene.repo),
        )
        later = at + timedelta(minutes=31)
        jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda at=later: at, config=SimpleNamespace(features=FLOW)))
        assert _dispatches(owner) == number + 2
    dispatcher = Dispatching(listed=LISTED)
    last = now + timedelta(hours=TRIES, minutes=31)
    assert list(_passes(hub_pool, last, monkeypatch, dispatcher, first=0, last=60)) == [scene.org]
    assert "ci_lost" not in _asked(owner, scene)


@pytest.mark.parametrize("case", ["ran", "missing", "unknown", "ran and not required", "running in older facts"])
def test_a_start_leaves_out_the_workflow_that_already_ran(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    """Review 2 of #3780: one of two light workflows has its run, the other one none, and a row is refused. Red before:
    the start sent both, so one ran twice, and after #3801 still when the lifecycle does not require it. `unknown`: the
    facts name the workflow neither missing nor run, because GitHub only skipped it or a label required it after they
    were built. Red before: the start left it out, so it never ran. `running in older facts` (Review 2 of #3852): facts
    built before they named every run (`ran`) name it running. Red before: it was started a second time."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, WALLET)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    other = ".github/workflows/other.yml"
    names = [*LIGHT, other]
    required = LIGHT if case == "ran and not required" else names
    both = {"enabled": True, "auto_ready": True, "required_workflows": required, "light_workflows": names}
    missing = names if case == "missing" else LIGHT
    ran, running = case.startswith("ran"), case.startswith("running")
    _refused(owner, scene, *missing)
    details = {"not_started": [], "helpers": [], "time_limit": [], "ignores": [["web", "ignore_own_task"]]}
    more = {
        inputs.KEY: {"config": {"lifecycle": both}},
        "check_details": {**details, "light": {"red": False, "checks": "pending"}},
        checks.LIFECYCLE_OPEN: {
            "missing": [*missing, "check"],
            "running": [other] if running else [],
            "read": True,
            **({"ran": [other]} if ran else {}),
        },
    }
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s", (json.dumps(more), scene.repo)
    )
    dispatcher = Dispatching(listed=LISTED)
    assert list(_passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=120)) == [scene.org]
    assert [write.begun for write in dispatcher.writes] == [("other.yml",) if ran or running else ()]


def test_a_head_that_moved_shortly_before_its_record_gets_its_own_start(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#3762: the push 0b354467b -> a988033ca. The facts are still those of the head before when the record comes, and
    the next build refuses the row the push ignored."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene, "moved")
    decide(writer, review(scene, at=now), FLOW, now=now)
    assert _dispatches(owner) == 1
    _refused(owner, scene, *LIGHT)
    dispatcher = Dispatching(listed=LISTED)
    assert list(_passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=240)) == [scene.org]
    assert [write.head_sha for write in dispatcher.writes] == [HEAD]


def test_a_refused_row_does_not_hide_a_start_that_never_came(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Red before: the failed state read as "no start belongs", so `light_not_started` was never recorded."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    _refused(owner, scene, *LIGHT)
    held = Dispatching("no_provider", listed=LISTED)
    assert _passes(hub_pool, now, monkeypatch, held, first=0, last=180) == {}
    assert _asked(owner, scene) == ["light_not_started"]


def test_only_a_head_without_any_light_run_is_missing_beside_a_red_fact(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """A light check that ran and failed stays failed: a run the reader saw, one of several workflows that ran, runs
    that did not read, and a repository whose light checks the platform runs itself."""
    scene = _scene(writer, owner, AGENT)

    def light(pull: store.Pull) -> str | None:
        found = FactsAssessor(records=True).assess(owner, pull)
        assert found is None or (found.merge_allowed, found.ready_allowed) == (False, False)
        return None if found is None else found.light

    _refused(owner, scene, *LIGHT)
    pull = _pull(owner, scene)
    assert light(pull) == "missing"
    assert light(replace(pull, light_seen=True)) == "failed"
    assert light(replace(pull, view=replace(pull.view, repo="DFXswiss/backend"))) == "failed"
    _refused(owner, scene)  # its workflow has a run; only the check is missing
    assert light(pull) == "failed"
    _refused(owner, scene, *LIGHT, light_missing=False)
    assert light(pull) == "failed"
    for name, value in (
        (checks.LIFECYCLE_OPEN, {"missing": LIGHT, "running": [], "read": False}),
        (checks.LIFECYCLE_OPEN, None),
        (inputs.KEY, None),
        (inputs.KEY, {"config": {}}),
        (inputs.KEY, {"config": {"lifecycle": {}}}),
        (inputs.KEY, {"config": {"lifecycle": {"required_workflows": [*LIGHT, ".github/workflows/other.yml"]}}}),
    ):
        _refused(owner, scene, *LIGHT)
        owner.execute(
            "UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s",
            (json.dumps({name: value}), scene.repo),
        )
        assert light(pull) == "failed", (name, value)


def test_a_failing_start_leaves_the_rest_of_the_pass(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A statement of the start that fails is rolled back to its savepoint: the pass still records what it planned, and
    the next pass plans the start."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, FRONT)
    _facts(owner, scene, "aged")

    def failing(connection: Any, _pull: Any) -> Any:
        connection.execute("SELECT 1 / 0")

    context = SimpleNamespace(pool=hub_pool, clock=lambda: now, config=SimpleNamespace(features=FLOW))
    with monkeypatch.context() as broken:
        broken.setattr(start, "on_kept", failing)
        decide(writer, review(scene, at=now), FLOW, now=now)
        counted = jobs.sweep(context)
    assert (counted.get("planned"), counted.get("failed")) == (1, None)
    assert _dispatches(owner) == 0
    jobs.sweep(context)
    assert _dispatches(owner) == 1


def test_the_waiting_starts_are_planned_before_the_cycle_reaches_them(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With more open pull requests than one pass takes, a head that waits for its start is in the next pass, wherever
    the cycle stands; once its start is planned it waits no more."""
    now = datetime.now(UTC)
    monkeypatch.setattr(jobs, "SWEEP_LIMIT", 1)
    scenes = [_scene(writer, owner, FRONT) for _ in range(3)]
    waiting = max(scenes, key=lambda scene: scene.repo)  # the last one of the cycle
    _facts(owner, waiting, "aged")
    with monkeypatch.context() as ending:
        ending.setattr(jobs, "plan_record", lambda *_args, **_kwargs: jobs.RecordPlan("none"))
        decide(writer, review(waiting, at=now), FLOW, now=now)
    assert store.unstarted(owner, 5) == [(waiting.repo, NUMBER)]
    jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda: now, config=SimpleNamespace(features=FLOW)))
    assert _dispatches(owner) == 1
    assert store.unstarted(owner, 5) == []


def _dispatches(owner: psycopg.Connection[Any]) -> int:
    row = owner.execute("SELECT count(*) FROM hub.core_pull_intent WHERE kind = 'ci_dispatch'").fetchone()
    assert row is not None
    return int(row[0])


def test_off_a_record_s_head_is_planned_as_before(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool
) -> None:
    """While `records_decide` is off no pass starts anything on out-of-date facts."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene, "aged")
    decide(writer, review(scene, at=now), FLOW, now=now)
    before = _dispatches(owner)
    owner.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", (OTHER, scene.repo))
    off = features.Switches("local", frozenset({features.HUB_PR_ORCHESTRATION}))
    context = SimpleNamespace(pool=hub_pool, clock=lambda: now, config=SimpleNamespace(features=off))
    jobs.sweep(context)
    assert _dispatches(owner) == before


@pytest.mark.parametrize("repo", [AGENT, WALLET])
def test_a_run_its_time_limit_ended_is_started_exactly_once_more(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    repo: str,
) -> None:
    """The start on kept facts and the second start after a time limit (`plan.TIME_LIMIT`, while the workgroup of the
    responsible task leads its pull requests, `hub.wg_hub_leads`) together: the second start waits while the facts are
    out of date instead of being spent as stale, goes out once with the next fresh facts, and no later pass starts the
    head again, on fresh facts or on kept ones."""
    on = features.Switches("local", frozenset({features.RECORDS_DECIDE, features.HUB_PR_ORCHESTRATION}))
    monkeypatch.setitem(globals(), "FLOW", on)  # the passes of this module read it
    now = datetime.now(UTC)
    scene = _scene(writer, owner, repo)
    led(owner, scene)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), on, now=now)
    dispatcher = Dispatching(listed=LISTED)

    def sent() -> list[tuple[str, Any]]:
        return [(write.kind, write.detail.get("reason")) for write in dispatcher.writes]

    def red(state: str) -> None:
        _facts(owner, scene, state, checks="failure", red_checks=True, light_missing=False)
        owner.execute(
            "UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s",
            (json.dumps({"check_details": {"not_started": [], "helpers": [], "time_limit": [41]}}), scene.repo),
        )

    _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=60)
    assert sent() == [("ci_dispatch", None)]
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, 'check_run', 'unit', 'completed', 'cancelled', 41, now())",
        (uuid7(), scene.org, scene.repo, HEAD),
    )
    red("current")
    at = now + timedelta(seconds=120)
    jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda: at, config=SimpleNamespace(features=on)))
    for state in ("aged", "changed", "throttled", "moved"):
        red(state)  # the second start is planned, and the facts went out of date before it was sent
        _passes(hub_pool, now, monkeypatch, dispatcher, first=150, last=240)
        assert sent() == [("ci_dispatch", None)], state
    owner.execute(
        "UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60, reader_reset_at = NULL WHERE id = %s",
        (scene.repo,),
    )
    red("current")
    _passes(hub_pool, now, monkeypatch, dispatcher, first=270, last=1500)
    for state in ("aged", "moved"):
        red(state)
        _passes(hub_pool, now, monkeypatch, dispatcher, first=1530, last=2400)
    assert sent() == [("ci_dispatch", None), ("ci_recover", "time_limit")]


OTHER_RUN = ".github/workflows/other.yml"


@pytest.mark.parametrize("ended", ["time_limit", "runner"])
@pytest.mark.parametrize(
    ("named", "begun"),
    [
        ({"running": [OTHER_RUN]}, ("other.yml",)),
        ({"passed": [OTHER_RUN]}, ("other.yml",)),
        ({"first_loss": True}, ()),
        ({}, ()),
    ],
    ids=["the other still runs", "the other passed", "both were lost", "older facts"],
)
def test_a_second_start_leaves_out_the_workflow_that_passed_or_still_runs(  # noqa: PLR0917 - fixtures and parameters
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    named: dict[str, Any],
    begun: tuple[str, ...],
    ended: str,
) -> None:
    """The time limit or its runner ended one of two light workflows. Red before for the one that still runs: the second
    start sent both, so it ran twice (`CONTRIBUTING.md` allows only the ended run). Where both were lost, and by facts
    built before they named the others (`check_details.PASSED`, `RUNNING`), every workflow is sent."""
    on = features.Switches("local", frozenset({features.RECORDS_DECIDE, features.HUB_PR_ORCHESTRATION}))
    monkeypatch.setitem(globals(), "FLOW", on)  # the passes of this module read it
    now = datetime.now(UTC)
    scene = _scene(writer, owner, WALLET)
    led(owner, scene)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), on, now=now)
    dispatcher = Dispatching(listed=LISTED)
    _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=60)
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, 'check_run', 'unit', 'completed', 'cancelled', 41, now())",
        (uuid7(), scene.org, scene.repo, HEAD),
    )
    _facts(owner, scene, checks="failure", red_checks=True, light_missing=False)
    details: dict[str, Any] = {"not_started": [], "helpers": [], "time_limit": [], ended: [41], **named}
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s",
        (json.dumps({"check_details": details}), scene.repo),
    )
    at = now + timedelta(seconds=120)
    jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda: at, config=SimpleNamespace(features=on)))
    _passes(hub_pool, now, monkeypatch, dispatcher, first=150, last=300)
    assert [(write.kind, write.begun) for write in dispatcher.writes] == [("ci_dispatch", ()), ("ci_recover", begun)]


@pytest.mark.parametrize(
    "later",
    [{"passed": LIGHT, "first_loss": True}, {"retried": LIGHT, "first_loss": True}, {"passed": LIGHT}],
    ids=["its first loss", "its first loss beside a lost second run", "it was started again already"],
)
def test_a_workflow_that_still_ran_at_the_second_start_and_is_lost_later_is_started_once_more(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    later: dict[str, Any],
) -> None:
    """The second start leaves out the workflow that still runs; later its runner is lost as well. Red before: the
    head's one second start was spent, so that workflow stayed behind. It is started once, without the other one, whose
    second run passed meanwhile or was lost without a suite that ties it to its check (`check_details.RETRIED`; red
    before: that one got a third run), and no later pass starts either of them again."""
    on = features.Switches("local", frozenset({features.RECORDS_DECIDE, features.HUB_PR_ORCHESTRATION}))
    monkeypatch.setitem(globals(), "FLOW", on)  # the passes of this module read it
    now = datetime.now(UTC)
    scene = _scene(writer, owner, WALLET)
    led(owner, scene)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), on, now=now)
    dispatcher = Dispatching(listed=LISTED)
    _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=60)
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, 'check_run', 'unit', 'completed', 'cancelled', 41, now())",
        (uuid7(), scene.org, scene.repo, HEAD),
    )

    def lost(check: int, **named: Any) -> None:
        """The facts of the head whose one red check run `check` lost its runner, proven an hour from now."""
        owner.execute("UPDATE hub.core_check SET github_id = %s WHERE repo_id = %s", (check, scene.repo))
        _facts(owner, scene, checks="failure", red_checks=True, light_missing=False)
        details: dict[str, Any] = {"not_started": [], "helpers": [], "time_limit": [], "runner": [check], **named}
        owner.execute(
            "UPDATE hub.core_pull_facts SET facts = facts || %s, proven_at = %s WHERE repo_id = %s",
            (json.dumps({"check_details": details}), now + timedelta(hours=1), scene.repo),
        )

    lost(41, running=[OTHER_RUN], first_loss=True)
    at = now + timedelta(seconds=120)
    jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda: at, config=SimpleNamespace(features=on)))
    _passes(hub_pool, now, monkeypatch, dispatcher, first=150, last=150)
    started = [("ci_dispatch", ()), ("ci_recover", ("other.yml",))]
    assert [(write.kind, write.begun) for write in dispatcher.writes] == started
    lost(42, **later)
    _passes(hub_pool, now, monkeypatch, dispatcher, first=1200, last=3000)
    further = [("ci_recover", ("ci.yml",))] if "first_loss" in later else []
    assert [(write.kind, write.begun) for write in dispatcher.writes] == [*started, *further]


@pytest.mark.parametrize("began", [False, True], ids=["no run began", "a run began late"])
def test_a_further_start_planned_before_the_upgrade_waits_for_the_proof_of_the_whole_wait(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    began: bool,
) -> None:
    """A hub from before #5601 planned the further start on facts proven for `runs.KNOWN_AFTER` alone, and it is still
    pending when the new one starts. Red before: the new hub sent it on the same facts, beside a run that began later in
    the wait. It goes out once the facts prove the whole wait, and never where they then show that run."""
    on = features.Switches("local", frozenset({features.RECORDS_DECIDE, features.HUB_PR_ORCHESTRATION}))
    monkeypatch.setitem(globals(), "FLOW", on)  # the passes of this module read it
    now = datetime.now(UTC)
    scene = _scene(writer, owner, WALLET)
    led(owner, scene)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), on, now=now)
    dispatcher = Dispatching(listed=LISTED)
    _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=60)
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, 'check_run', 'unit', 'completed', 'cancelled', 41, now())",
        (uuid7(), scene.org, scene.repo, HEAD),
    )

    def lost(check: int, proven: int, **named: Any) -> None:
        """The facts of the head whose one red check run `check` lost its runner, proven `proven` seconds from now."""
        owner.execute("UPDATE hub.core_check SET github_id = %s WHERE repo_id = %s", (check, scene.repo))
        _facts(owner, scene, checks="failure", red_checks=True, light_missing=False)
        details: dict[str, Any] = {"not_started": [], "helpers": [], "time_limit": [], "runner": [check], **named}
        owner.execute(
            "UPDATE hub.core_pull_facts SET facts = facts || %s, proven_at = %s WHERE repo_id = %s",
            (json.dumps({"check_details": details}), now + timedelta(seconds=proven), scene.repo),
        )

    def sweep(second: int) -> None:
        at = now + timedelta(seconds=second)
        jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda: at, config=SimpleNamespace(features=on)))

    lost(41, 120, running=[OTHER_RUN], first_loss=True)
    sweep(120)
    _passes(hub_pool, now, monkeypatch, dispatcher, first=150, last=150)
    started = [("ci_dispatch", ()), ("ci_recover", ("other.yml",))]
    assert [(write.kind, write.begun) for write in dispatcher.writes] == started
    lost(42, 330, passed=LIGHT, first_loss=True)
    with monkeypatch.context() as older:
        older.setattr(planner, "further_from", lambda before: before + runs.KNOWN_AFTER)
        sweep(150 + CI_WAIT_SECONDS)
    pending = owner.execute(
        "SELECT count(*) FROM hub.core_pull_intent WHERE repo_id = %s AND detail ? 'proven_at'", (scene.repo,)
    ).fetchone()
    assert pending == (1,)  # the older hub planned it
    _passes(hub_pool, now, monkeypatch, dispatcher, first=780, last=1200)
    assert [(write.kind, write.begun) for write in dispatcher.writes] == started
    lost(42, 1200, passed=LIGHT, **({} if began else {"first_loss": True}))
    _passes(hub_pool, now, monkeypatch, dispatcher, first=1230, last=3000)
    further = [] if began else [("ci_recover", ("ci.yml",))]
    assert [(write.kind, write.begun) for write in dispatcher.writes] == [*started, *further]


@pytest.mark.parametrize("change", ["off", "unled"])
def test_a_second_start_planned_while_the_hub_led_is_stale_once_it_no_longer_leads(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """The second start after a time limit (`plan.TIME_LIMIT`) is planned while the workgroup of the responsible task
    leads; between the plan and the claim the setting goes off (`off`) or the pull request loses its responsible task
    (`unled`): the claim's check reads the pull request again and drops the start as stale (`live._revalidated`), on
    fresh facts as well. Only that start: the first start went out before."""
    on = features.Switches("local", frozenset({features.RECORDS_DECIDE, features.HUB_PR_ORCHESTRATION}))
    monkeypatch.setitem(globals(), "FLOW", on)  # the passes of this module read it
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    led(owner, scene)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), on, now=now)
    dispatcher = Dispatching(listed=LISTED)
    _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=60)
    assert [write.kind for write in dispatcher.writes] == ["ci_dispatch"]
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, 'check_run', 'unit', 'completed', 'cancelled', 41, now())",
        (uuid7(), scene.org, scene.repo, HEAD),
    )
    _facts(owner, scene, checks="failure", red_checks=True, light_missing=False)
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s",
        (json.dumps({"check_details": {"not_started": [], "helpers": [], "time_limit": [41]}}), scene.repo),
    )
    at = now + timedelta(seconds=120)
    jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda: at, config=SimpleNamespace(features=on)))
    planned = owner.execute(
        "SELECT count(*) FROM hub.core_pull_intent WHERE repo_id = %s AND kind = 'ci_recover'"
        " AND detail ->> 'reason' = 'time_limit'",
        (scene.repo,),
    ).fetchone()
    assert planned == (1,)  # planned while the hub led
    if change == "off":
        led(owner, scene, enabled=False)
    else:
        owner.execute("UPDATE hub.core_pull SET responsible_task = NULL WHERE repo_id = %s", (scene.repo,))
    _passes(hub_pool, now, monkeypatch, dispatcher, first=150, last=1500)
    assert [write.kind for write in dispatcher.writes] == ["ci_dispatch"]


class Refusing(Dispatching):
    """A dispatcher whose first writes end with `answers`, in their order; every later one is sent."""

    def __init__(self, *answers: WriteRefused) -> None:
        super().__init__(listed=LISTED)
        self.answers = list(answers)

    def write(self, write: Write) -> None:
        if self.answers:
            raise self.answers.pop(0)
        super().write(write)


def _unsent(code: str = "throttled") -> WriteRefused:
    return WriteRefused(code, unsent=True, limited=code == "throttled")


def test_a_second_start_github_refused_is_followed_by_the_further_one_only_after_the_wait_for_its_run(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GitHub refuses the second start of a lost workflow for a reason that does not pass by itself, so its workflow
    stays lost for the first time. Red before: the further start sent it two minutes later; it follows once no run
    came for `plan.CI_WAIT_SECONDS`, as the recovery of a start without a run, and it is the last one."""
    on = features.Switches("local", frozenset({features.RECORDS_DECIDE, features.HUB_PR_ORCHESTRATION}))
    monkeypatch.setitem(globals(), "FLOW", on)  # the passes of this module read it
    now = datetime.now(UTC)
    scene = _scene(writer, owner, WALLET)
    led(owner, scene)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), on, now=now)
    dispatcher = Refusing()
    _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=60)
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, 'check_run', 'unit', 'completed', 'cancelled', 41, now())",
        (uuid7(), scene.org, scene.repo, HEAD),
    )
    _facts(owner, scene, checks="failure", red_checks=True, light_missing=False)
    details = {"not_started": [], "helpers": [], "time_limit": [], "runner": [41], "first_loss": True}
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || %s, proven_at = %s WHERE repo_id = %s",
        (json.dumps({"check_details": details}), now + timedelta(hours=1), scene.repo),
    )
    at = now + timedelta(seconds=120)
    jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda: at, config=SimpleNamespace(features=on)))
    dispatcher.answers.append(WriteRefused("github_422"))
    _passes(hub_pool, now, monkeypatch, dispatcher, first=150, last=150)
    assert dispatcher.answers == []  # the second start was sent and refused
    waited = 150 + CI_WAIT_SECONDS
    _passes(hub_pool, now, monkeypatch, dispatcher, first=180, last=waited - 30)
    assert [write.kind for write in dispatcher.writes] == ["ci_dispatch"]
    _passes(hub_pool, now, monkeypatch, dispatcher, first=waited, last=3000)
    assert [write.kind for write in dispatcher.writes] == ["ci_dispatch", "ci_recover"]


@pytest.mark.parametrize("repo", [AGENT, WALLET])
def test_a_start_the_rate_limit_held_is_sent_once_the_limit_ended(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    repo: str,
) -> None:
    """#3218 of DFXswiss/agent on 2026-12-27: the clean record came while the hub waited out GitHub's rate limit, and
    the head stayed without light checks until a person started them. Red before: the start was spent, and in that
    repository, whose retries are a person's (`light.manual_retry`), nothing recovered it."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, repo)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    dispatcher = Refusing(_unsent(), _unsent("timeout"))
    begun = _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=600)
    assert list(begun) == [scene.org]
    assert begun[scene.org] >= 180  # one minute after the first refusal, two after the second (`plan.unsent_wait`)
    assert [(write.kind, write.head_sha) for write in dispatcher.writes] == [("ci_dispatch", HEAD)]
    assert _dispatches(owner) == 3
    outcomes = owner.execute("SELECT outcome FROM hub.core_pull_intent_run WHERE outcome LIKE 'refused%'").fetchall()
    assert sorted(row[0] for row in outcomes) == ["refused:unsent_throttled", "refused:unsent_timeout"]


def _quota() -> WriteRefused:
    """GitHub itself answered the start with its rate limit."""
    return WriteRefused("github_403", limited=True, declined=True)


def _kinds(owner: psycopg.Connection[Any]) -> dict[str, int]:
    """How many starts of the light checks were recorded, by their kind."""
    rows = owner.execute(
        "SELECT kind, count(*) FROM hub.core_pull_intent WHERE kind IN ('ci_dispatch', 'ci_recover') GROUP BY kind"
    ).fetchall()
    return {str(row[0]): int(row[1]) for row in rows}


@pytest.mark.parametrize("repo", [AGENT, APP, WALLET])
def test_a_start_github_refused_for_its_rate_limit_is_sent_once_the_quota_is_back(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    repo: str,
) -> None:
    """41 of 52 refused starts of 2026-12-27 never brought checks. Red before: the start was spent."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, repo)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    dispatcher = Refusing(_quota())
    begun = _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=600)
    assert list(begun) == [scene.org]
    assert begun[scene.org] >= 60  # `plan.unsent_wait`; the provider holds it longer where it knows the reset
    assert [(write.kind, write.head_sha) for write in dispatcher.writes] == [("ci_dispatch", HEAD)]
    assert _kinds(owner) == {"ci_dispatch": 2}
    kept = owner.execute("SELECT outcome FROM hub.core_pull_intent_run WHERE outcome LIKE 'refused%'").fetchall()
    assert [row[0] for row in kept] == ["refused:limited_github_403"]


@pytest.mark.usefixtures("own_clock")
@pytest.mark.parametrize("repo", [AGENT, APP])
def test_starts_the_rate_limit_keeps_refusing_end_after_a_bounded_number(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    repo: str,
) -> None:
    """The first start and `plan.LIMITED_TRIES` more, over more than the hour of GitHub's quota; then what follows a
    start that did not help: the one recovery, and the question to a person. The delivery ledger stays `WALK` behind,
    so the proof follows the passes."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, repo)
    decide(writer, review(scene, at=now), FLOW, now=now)
    _facts(owner, scene)
    dispatcher = Refusing(*(_quota() for _ in range(30)))
    _built(owner, scene, now)
    assert _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=3600) == {}
    assert _kinds(owner) == {"ci_dispatch": LIMITED_TRIES}
    for first in range(3630, 7200, 600):
        _built(owner, scene, now + timedelta(seconds=first) - WALK)
        assert _passes(hub_pool, now, monkeypatch, dispatcher, first=first, last=first + 570) == {}
    assert _kinds(owner) == {"ci_dispatch": LIMITED_TRIES + 1, "ci_recover": 1}
    assert len(dispatcher.answers) == 30 - LIMITED_TRIES - 2
    assert "ci_lost" in _asked(owner, scene)


WALK = timedelta(minutes=10)
"""How far the delivery ledger is behind the build after a long outage, whose list it compares over several passes."""


def _built(owner: psycopg.Connection[Any], scene: Scene, proven_at: datetime) -> None:
    """The next build of the head's facts: it proves until `proven_at` that the head has no run and was taken `WALK`
    later. With `own_clock` it is kept by the first pass from then on, else at once."""
    if CLOCK is None:
        _keep(owner, scene, proven_at + WALK, proven_at)
    else:
        CLOCK.proves(owner, scene, proven_at)


def _keep(owner: psycopg.Connection[Any], scene: Scene, taken: datetime, proven_at: datetime | None) -> None:
    """A build taken at `taken` as the reader keeps it: it found the same facts, and the row of the pull request names
    the time of its own newest change, as `hubfacts.due` reads it."""
    row = owner.execute(
        "SELECT f.facts, GREATEST(p.read_at, p.changed_at) FROM hub.core_pull p JOIN hub.core_pull_facts f"
        " ON f.repo_id = p.repo_id AND f.number = p.number WHERE p.repo_id = %s AND p.number = %s",
        (scene.repo, NUMBER),
    ).fetchone()
    assert row is not None
    due = hubfacts.Due(scene.repo, NUMBER, AGENT, row[1])
    built = hubfacts.Built(HEAD, "develop", row[0], hubfacts.Checked(read=True))
    assert hubfacts.keep(owner, scene.org, due, taken, built=built, failure=None, proven_at=proven_at)


def _one_of_two(owner: psycopg.Connection[Any], scene: Scene, missing: str, ran: str) -> None:
    """The facts of a head whose required light workflow `missing` has no run, while `ran` has one."""
    names = [missing, ran]
    both = {"enabled": True, "auto_ready": True, "required_workflows": names, "light_workflows": names}
    more = {
        inputs.KEY: {"config": {"lifecycle": both}},
        checks.LIFECYCLE_OPEN: {"missing": [missing], "running": [], "read": True, "ran": [ran]},
    }
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s", (json.dumps(more), scene.repo)
    )


@pytest.mark.usefixtures("own_clock")
def test_a_build_counts_only_once_its_time_has_come(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The build that proves enough is taken `WALK` after what it proves, later than the wait for the recovery ends:
    nothing is planned on it before, and the older facts the head has until then prove nothing. Red with a build kept
    before the passes began: the recovery came with the first pass after that wait."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    dispatcher = Refusing(WriteRefused("github_502"))
    _built(owner, scene, now + runs.KNOWN_AFTER)
    taken = int((runs.KNOWN_AFTER + WALK).total_seconds())
    assert taken > 600 + int(jobs.SWEEP_INTERVAL_SECONDS)  # `plan.CI_WAIT_SECONDS`
    assert _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=taken - 30) == {}
    assert _kinds(owner) == {"ci_dispatch": 1}
    begun = _passes(hub_pool, now, monkeypatch, dispatcher, first=taken, last=taken + 180)
    assert list(begun) == [scene.org]
    assert _kinds(owner) == {"ci_dispatch": 1, "ci_recover": 1}


@pytest.mark.usefixtures("own_clock")
@pytest.mark.parametrize("partly", [False, True])
@pytest.mark.parametrize("lost", ["github_502", "timeout", "killed"])
def test_a_start_that_brought_no_run_is_recovered_once_where_retries_are_a_person_s(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    *,
    lost: str,
    partly: bool,
) -> None:
    """GitHub answered the start with a failure or not at all, or the hub was stopped after the claim (`killed`: it
    stands without an outcome). The pull request changes no more, and only the reader's builds go on. The first one that
    proves no run after the start brings one recovery, which leaves out the workflow that has its run (`partly`); lost
    as well, the first one that proves no run after the recovery brings the question `ci_lost`, and nothing else is ever
    started. One that proves a second less may miss a run whose delivery was lost and leads to neither, however late it
    was taken (`WALK`): red before, when the time of the build less a fixed one passed for the proof."""
    now, second = datetime.now(UTC), timedelta(seconds=1)
    proof = runs.KNOWN_AFTER
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    dispatcher = Refusing(*([] if lost == "killed" else [WriteRefused(lost)]))
    if lost == "killed":
        owner.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at) SELECT gen_random_uuid(), org_id,"
            " key, 'claimed', %s FROM hub.core_pull_intent WHERE repo_id = %s AND kind = 'ci_dispatch'",
            (now, scene.repo),
        )
    if partly:
        _one_of_two(owner, scene, LIGHT[0], ".github/workflows/other.yml")
    for built, first, last in ((second, 0, 900), (proof - second, 930, 1020)):
        _built(owner, scene, now + built)
        assert _passes(hub_pool, now, monkeypatch, dispatcher, first=first, last=last) == {}
        assert (_kinds(owner), "ci_lost" in _asked(owner, scene)) == ({"ci_dispatch": 1}, False)
    _built(owner, scene, now + proof)
    begun = _passes(hub_pool, now, monkeypatch, dispatcher, first=1050, last=1200)
    assert list(begun) == [scene.org]
    [sent] = dispatcher.writes
    assert (sent.kind, sent.detail["no_run"], sent.begun) == ("ci_recover", "true", ("other.yml",) if partly else ())
    again = now + timedelta(seconds=begun[scene.org])
    _built(owner, scene, again + proof - second)
    _passes(hub_pool, now, monkeypatch, dispatcher, first=1230, last=2400)  # past the wait for the recovery
    assert "ci_lost" not in _asked(owner, scene)
    _built(owner, scene, again + proof)
    # the coordinator's step is woken once, when another connection can read the question already: after the commit
    told: list[int] = []
    monkeypatch.setattr(noted, "NOTED", noted.Noted())
    monkeypatch.setattr(noted, "wake", lambda *_, **__: told.append(_asked(owner, scene).count("ci_lost")))
    _passes(hub_pool, now, monkeypatch, dispatcher, first=2430, last=4200)
    assert (told, noted.NOTED.take()) == ([1], ([(scene.repo, NUMBER)], []))
    assert _asked(owner, scene).count("ci_lost") == 1
    assert _kinds(owner) == {"ci_dispatch": 1, "ci_recover": 1}
    assert len(dispatcher.writes) == 1


class Between:
    """An assessor after whose answer `change` runs once, before the start chooses its workflows."""

    def __init__(self, plain: Assessor, change: list[Callable[[], None]]) -> None:
        self.plain = plain
        self.change = change

    def assess(self, connection: Any, pull: store.Pull) -> Assessment | None:
        found = self.plain.assess(connection, pull)
        if self.change:
            self.change.pop()()
        return found


def test_a_recovery_sends_nothing_when_its_missing_workflow_appears_while_it_is_judged(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recovery is judged on facts that name one of two workflows without a run, and a build that found its run is
    kept before the start reads which ones ran. Red before: those facts name none missing, so it started both again."""
    now, other = datetime.now(UTC), ".github/workflows/other.yml"
    proof = runs.KNOWN_AFTER
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    dispatcher = Refusing(WriteRefused("github_502"))
    _one_of_two(owner, scene, LIGHT[0], other)
    _built(owner, scene, now + timedelta(seconds=1))
    assert _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=900) == {}
    _built(owner, scene, now + proof)

    def appears() -> None:
        ran = {"missing": [], "running": [LIGHT[0]], "read": True, "ran": [other, LIGHT[0]]}
        more = {checks.LIFECYCLE_OPEN: ran, "light_missing": False, "checks": "pending"}
        owner.execute(
            "UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s", (json.dumps(more), scene.repo)
        )
        _built(owner, scene, now + proof + timedelta(seconds=1))

    change, deciding = [appears], dispatch._deciding
    monkeypatch.setattr(dispatch, "_deciding", lambda row: Between(deciding(row), change))
    assert _passes(hub_pool, now, monkeypatch, dispatcher, first=1050, last=1200) == {}
    assert (change, dispatcher.writes) == ([], [])  # the facts changed during the check, and nothing was sent
    ended = owner.execute(
        "SELECT r.outcome FROM hub.core_pull_intent i JOIN hub.core_pull_intent_run r ON r.key = i.key"
        " WHERE i.repo_id = %s AND i.kind = 'ci_recover'",
        (scene.repo,),
    ).fetchall()
    assert [row[0] for row in ended] == ["stale"]  # the next pass judged it on the new facts


@pytest.mark.parametrize("weaker", [timedelta(seconds=-1), timedelta(0), timedelta(seconds=59)])
def test_a_recovery_waits_while_a_mirror_answer_proves_less_than_it_was_planned_on(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    weaker: timedelta,
) -> None:
    """The recovery is planned on a build that asked GitHub and saw the run of one of two workflows. Before it is
    claimed, a later build the mirror answered replaces it: it proves only an earlier time, also one that is enough for
    the start (`weaker`, from `runs.KNOWN_AFTER` on), and lacks that run. Nothing is sent until a build proves as much
    again. Red before: the recovery started both workflows, one of them beside its run."""
    now, other = datetime.now(UTC), ".github/workflows/other.yml"
    seen = now + runs.KNOWN_AFTER + timedelta(seconds=60)
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    dispatcher = Refusing(WriteRefused("github_502"))
    _one_of_two(owner, scene, LIGHT[0], other)
    _built(owner, scene, now + timedelta(seconds=1))
    assert _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=900) == {}
    _built(owner, scene, seen)  # GitHub itself was asked
    at = now + timedelta(seconds=960)
    jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda: at, config=SimpleNamespace(features=FLOW)))
    assert _kinds(owner) == {"ci_dispatch": 1, "ci_recover": 1}  # planned, not claimed yet
    lacks = {checks.LIFECYCLE_OPEN: {"missing": [LIGHT[0], other], "running": [], "read": True, "ran": []}}
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s", (json.dumps(lacks), scene.repo)
    )
    _keep(owner, scene, seen + WALK + timedelta(seconds=30), now + runs.KNOWN_AFTER + weaker)
    assert _passes(hub_pool, now, monkeypatch, dispatcher, first=990, last=1200) == {}
    ended = owner.execute(
        "SELECT r.outcome FROM hub.core_pull_intent i JOIN hub.core_pull_intent_run r ON r.key = i.key"
        " WHERE i.repo_id = %s AND i.kind = 'ci_recover'",
        (scene.repo,),
    ).fetchall()
    assert (ended, _kinds(owner)) == ([], {"ci_dispatch": 1, "ci_recover": 1})  # put off, not spent
    _one_of_two(owner, scene, LIGHT[0], other)
    _keep(owner, scene, seen + WALK + timedelta(seconds=60), seen)
    assert list(_passes(hub_pool, now, monkeypatch, dispatcher, first=1230, last=1290)) == [scene.org]
    assert [(write.kind, write.begun) for write in dispatcher.writes] == [("ci_recover", ("other.yml",))]


def test_a_second_start_sends_nothing_when_another_run_appears_while_it_is_judged(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second start after a time limit is judged on facts whose only red run the limit ended, and a build that found
    another run is kept before the write is chosen. Red before: the second start compared no builds, so it sent every
    workflow beside that run."""
    on = features.Switches("local", frozenset({features.RECORDS_DECIDE, features.HUB_PR_ORCHESTRATION}))
    monkeypatch.setitem(globals(), "FLOW", on)  # the passes of this module read it
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    led(owner, scene)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), on, now=now)
    dispatcher = Dispatching(listed=LISTED)
    _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=60)
    owner.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " VALUES (%s, %s, %s, %s, 'check_run', 'unit', 'completed', 'cancelled', 41, now())",
        (uuid7(), scene.org, scene.repo, HEAD),
    )
    _facts(owner, scene, checks="failure", red_checks=True, light_missing=False)
    owner.execute(
        "UPDATE hub.core_pull_facts SET facts = facts || %s WHERE repo_id = %s",
        (json.dumps({"check_details": {"not_started": [], "helpers": [], "time_limit": [41]}}), scene.repo),
    )
    at = now + timedelta(seconds=120)
    jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda: at, config=SimpleNamespace(features=on)))
    assert _kinds(owner) == {"ci_dispatch": 1, "ci_recover": 1}  # the second start is planned

    def appears() -> None:
        _facts(owner, scene, checks="pending", light_missing=False)

    change, deciding = [appears], dispatch._deciding
    monkeypatch.setattr(dispatch, "_deciding", lambda row: Between(deciding(row), change))
    _passes(hub_pool, now, monkeypatch, dispatcher, first=150, last=270)
    assert change == []  # the facts changed during the check
    assert [write.kind for write in dispatcher.writes] == ["ci_dispatch"]
    ended = owner.execute(
        "SELECT r.outcome FROM hub.core_pull_intent i JOIN hub.core_pull_intent_run r ON r.key = i.key"
        " WHERE i.repo_id = %s AND i.kind = 'ci_recover'",
        (scene.repo,),
    ).fetchall()
    assert [row[0] for row in ended] == ["stale"]  # the next pass judged it on the new facts


@pytest.mark.parametrize("repo", [AGENT, APP])
def test_a_refusal_by_the_rate_limit_after_starts_that_expired_is_sent_once_the_quota_is_back(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    repo: str,
) -> None:
    """The hub sent nothing for a day, and the quota was used up at the last of `plan.TRIES`. Red before: the refusal
    took that one, and neither a start nor a recovery nor the question followed."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, repo)
    decide(writer, review(scene, at=now), FLOW, now=now)
    _facts(owner, scene)
    last = _expired(hub_pool, now, TRIES)
    assert _dispatches(owner) == TRIES
    begun = _passes(hub_pool, last, monkeypatch, Refusing(_quota()), first=30, last=240)
    assert set(begun) == {scene.org}
    assert _kinds(owner) == {"ci_dispatch": TRIES + 1}
    assert "ci_lost" not in _asked(owner, scene)


def _expired(pool: Pool, begin: datetime, times: int) -> datetime:
    """`times` passes from `begin` on without the job that sends the starts, each after the start of the one before
    expired; when the last one ran."""
    step = store.LIVE_WINDOW + timedelta(minutes=1)
    for number in range(times):
        at = begin + number * step
        jobs.sweep(SimpleNamespace(pool=pool, clock=lambda at=at: at, config=SimpleNamespace(features=FLOW)))
    return begin + (times - 1) * step


@pytest.mark.parametrize("led", [True, False])
@pytest.mark.parametrize("state", ["current", "aged"])
def test_the_question_follows_once_every_start_expired(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool, *, led: bool, state: str
) -> None:
    """Also for a pull request no task leads and without a review (`prflow.unled`), and on facts that are never built
    again. Red before: silence."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, APP)
    if led:
        lead(owner, scene)
        decide(writer, review(scene, at=now), FLOW, now=now)
    _facts(owner, scene, state)
    last = _expired(hub_pool, now, TRIES)
    assert "ci_lost" not in _asked(owner, scene)
    _expired(hub_pool, last, 3)
    assert _kinds(owner) == {"ci_dispatch": TRIES}
    assert _asked(owner, scene).count("ci_lost") == 1


def test_two_hub_processes_send_a_repeated_start_once(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], hub_pool: Pool
) -> None:
    """One process was refused and holds its starts until the reset, the other one never learned of the limit."""
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    limited, other = Refusing(_quota()), Dispatching(listed=LISTED)
    for second in range(0, 1801, 30):
        at = now + timedelta(seconds=second)
        for process in (limited, other):
            dispatch.RESUME[0] = None
            dispatch.run_pass(hub_pool, at, process)
            jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda at=at: at, config=SimpleNamespace(features=FLOW)))
        limited.holding = "throttled" if second < 900 else None
    assert [write.head_sha for write in (*limited.writes, *other.writes)] == [HEAD]
    assert _kinds(owner) == {"ci_dispatch": 2}


@pytest.mark.parametrize("change", ["head_sha = %(other)s", "state = 'closed', closed_at = now()"])
def test_a_head_left_or_closed_meanwhile_gets_no_repeated_start(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Both when the next start is not planned yet and when it is planned and waits for its pass. A task leads the pull
    request, so the light checks of the new head wait for its Review 1 (`prflow.unled`)."""
    now = datetime.now(UTC)
    for planned in (False, True):
        scene = _scene(writer, owner, AGENT)
        lead(owner, scene)
        _facts(owner, scene)
        decide(writer, review(scene, at=now), FLOW, now=now)
        dispatcher = Refusing(_quota())
        _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=30)
        before = _dispatches(owner)
        if planned:
            at = now + timedelta(seconds=90)
            jobs.sweep(SimpleNamespace(pool=hub_pool, clock=lambda at=at: at, config=SimpleNamespace(features=FLOW)))
            assert _dispatches(owner) == before + 1
        statement = f"UPDATE hub.core_pull SET {change} WHERE repo_id = %(repo)s"
        owner.execute(statement.encode(), {"other": OTHER, "repo": scene.repo})
        assert _passes(hub_pool, now, monkeypatch, dispatcher, first=120, last=900) == {}
        assert _dispatches(owner) == before + planned


@pytest.mark.parametrize("code", ["github_422", "github_403", "timeout"])
def test_a_start_that_may_have_reached_github_is_never_sent_again(
    writer: psycopg.Connection[Any],
    owner: psycopg.Connection[Any],
    hub_pool: Pool,
    monkeypatch: pytest.MonkeyPatch,
    code: str,
) -> None:
    now = datetime.now(UTC)
    scene = _scene(writer, owner, AGENT)
    _facts(owner, scene)
    decide(writer, review(scene, at=now), FLOW, now=now)
    dispatcher = Refusing(WriteRefused(code))
    assert _passes(hub_pool, now, monkeypatch, dispatcher, first=0, last=1500) == {}
    assert _dispatches(owner) == 1
