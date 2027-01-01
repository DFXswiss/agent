"""ADR-1688 through the hub's pull reader and a real PostgreSQL: while the switch `merge_executor` is on, a build keeps
the inputs of the merge assessment beside auto-merge's facts (`agent_hub.mergepolicy.inputs`, key `merge_policy`),
which auto-merge's decision does not read; off, nothing is added. A pull request a live merge request of the hub's
merge executor names is due for a build also when no candidate link names it (`hubfacts._REQUESTED`).

Red on the old state: the reader kept no state of the checks a base's rulesets require, and built no facts for a pull
request only a merge request named."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub.automerge import buildhours, hubfacts
from agent_hub.crypto.ids import uuid7
from agent_hub.features import MERGE_EXECUTOR, Switches
from agent_hub.mergepolicy import engine
from agent_hub.mergepolicy import inputs as merge_inputs
from agent_hub.merging.policy import Pinned
from tests.platform.hub.automerge import support
from tests.platform.hub.automerge.test_decision import setting
from tests.platform.hub.automerge.test_hubfacts_lifecycle import HEAD, Scene, built, scene
from tests.platform.hub.measured import measured as figure
from tests.platform.hub.seeding import seeding

__all__ = ["scene"]

KEPT = {"config": {"a38": {"exclude": ["staging", "main"]}}, "release_gate": "none"}


def kept_facts(scene: Scene) -> dict[str, Any]:
    [found] = scene.desk.rows("SELECT facts FROM hub.core_pull_facts WHERE repo_id = %s", str(scene.repo.id))
    return dict(found[0])


@pytest.fixture
def stub_inputs(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """`with_inputs` answers `KEPT`, with a missing gate where the setting names one, and records the repository it was
    asked for."""
    asked: list[str] = []

    async def with_inputs(_read: Any, repo: str, found: hubfacts.Built, *, gated: Any = ()) -> hubfacts.Built:
        asked.append(repo)
        gate = {"release_gate": "missing"} if gated else {}
        return replace(found, facts={**found.facts, merge_inputs.KEY: {**KEPT, **gate}})

    monkeypatch.setattr(merge_inputs, "with_inputs", with_inputs)
    return asked


def test_with_the_executor_on_a_build_keeps_the_inputs_beside_the_facts(scene: Scene, stub_inputs: list[str]) -> None:
    scene.context.config = type(scene.context.config)(features=Switches("dev", frozenset({MERGE_EXECUTOR})))
    scene.run(built())
    assert stub_inputs == ["invented-org/invented-core"]
    assert kept_facts(scene)[merge_inputs.KEY] == KEPT
    found = scene.decided()  # auto-merge decides on its own facts as before
    assert (found["state"], found["reason"]) == ("waiting", "executor_unavailable"), found


def test_a_build_takes_the_release_gate_of_the_setting_along(scene: Scene, stub_inputs: list[str]) -> None:
    """The rule `release_gate` of `hub.core_merge_rule` (ADR-1153, amendment of 2026-12-27) reaches the build, and is
    one of the inputs whose change builds again in place of a renewal (`hubfacts._inputs`)."""
    scene.context.config = type(scene.context.config)(features=Switches("dev", frozenset({MERGE_EXECUTOR})))
    support.merge_rule(scene.desk, "invented-org/invented-core", "release_gate", base="main")
    scene.run(built())
    assert stub_inputs == ["invented-org/invented-core"]
    assert kept_facts(scene)[merge_inputs.KEY]["release_gate"] == "missing"
    pull: Any = SimpleNamespace(coordinated=True, conflicted=False)
    job = hubfacts._Job(pull, scene.desk.org, False, (), scene.desk.hub.clock())  # type: ignore[arg-type]
    without, ruled = (hubfacts._inputs(scene.context, item) for item in (job, replace(job, gated=("main",))))
    assert without != ruled


@pytest.mark.parametrize("base", [None, "develop", "next"])
def test_a_build_takes_the_setting_of_the_rows_along(scene: Scene, base: str | None) -> None:
    """The field `verified_rows` of a merge rule (ADR-3478, amendment of 2026-12-28), of any base of the repository,
    reaches the build of its pull request, and a change of it builds again in place of a renewal."""
    if base is not None:
        support.merge_rule(scene.desk, "invented-org/invented-core", base=base)
        scene.desk.execute("UPDATE hub.core_merge_rule SET verified_rows = true")
    scene.run(built())
    assert scene.verified == [base is not None]
    pull: Any = SimpleNamespace(coordinated=True, conflicted=False)
    job = hubfacts._Job(pull, scene.desk.org, False, (), scene.desk.hub.clock())  # type: ignore[arg-type]
    without, ruled = (hubfacts._inputs(scene.context, item) for item in (job, replace(job, verified_rows=True)))
    assert without != ruled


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
    # a build keeps its head, base and facts with whether the checks were read (`core_pull_facts_check`)
    scene.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT p.repo_id, p.number, %s, %s, p.base, '{}'::jsonb, true, %s, %s FROM hub.core_pull p"
        " WHERE p.repo_id = %s AND p.number = %s",
        scene.desk.org,
        HEAD,
        now - timedelta(minutes=1),
        now - timedelta(minutes=1),
        str(scene.repo.id),
        other,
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


MANY = 360
"""Open pull requests in the incident of 2026-12-22 (360 of 367 kept facts rows were of open pull requests)."""


def _many(scene: Scene, count: int = MANY) -> None:
    """`count` more open pull requests of the scene's link, each a candidate (an involvement row of the link and a task
    link of its own number) without kept facts - all changed."""
    ids = [str(uuid7()) for _ in range(count)]
    with seeding(scene.desk.hub.pool) as connection:  # the test's own bulk rows, off the hub's timed pool
        connection.execute(
            "WITH src AS (SELECT ct.id FROM hub.core_pull_task ct"
            " WHERE ct.repo_id = %(repo)s AND ct.number = %(number)s LIMIT 1),"
            " gen AS (SELECT g.id, g.n FROM unnest(%(ids)s::uuid[]) WITH ORDINALITY AS g(id, n)),"
            " a AS (INSERT INTO hub.pr_involvement SELECT (jsonb_populate_record(NULL::hub.pr_involvement,"
            " to_jsonb(i) || jsonb_build_object('id', gen.id))).* FROM hub.pr_involvement i JOIN src ON i.id = src.id"
            " CROSS JOIN gen RETURNING 1),"
            " b AS (INSERT INTO hub.core_pull_task SELECT (jsonb_populate_record(NULL::hub.core_pull_task,"
            " to_jsonb(t) || jsonb_build_object('id', gen.id, 'number', t.number + gen.n))).* FROM hub.core_pull_task t"
            " JOIN src ON t.id = src.id CROSS JOIN gen RETURNING 1),"
            " c AS (INSERT INTO hub.core_pull SELECT (jsonb_populate_record(NULL::hub.core_pull,"
            " to_jsonb(p) || jsonb_build_object('id', gen.id, 'number', p.number + gen.n))).* FROM hub.core_pull p"
            " CROSS JOIN gen WHERE p.repo_id = %(repo)s AND p.number = %(number)s RETURNING 1)"
            " SELECT (SELECT count(*) FROM a), (SELECT count(*) FROM b), (SELECT count(*) FROM c)",
            {"repo": str(scene.repo.id), "number": support.NUMBER, "ids": ids},
        )


FINISHED = {
    "review1_on_head": True,
    "review1_result": "no_defect",
    "review2_on_head": True,
    "review2_result": "no_defect",
    "ci": "success",
    "draft": False,
    "mergeable": "clean",
}
"""The reader's row of a pull request that may be finished (`hubfacts._FINISHED`)."""


def _row(scene: Scene, number: int, **columns: Any) -> None:
    """Set columns of the reader's row of `number` (the trigger moves `changed_at` as it does for the reader)."""
    sets = ", ".join(f"{name} = %({name})s" for name in columns)
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            f"UPDATE hub.core_pull SET {sets} WHERE repo_id = %(repo)s AND number = %(number)s",
            {**columns, "repo": str(scene.repo.id), "number": number},
        )


def _kept(
    scene: Scene,
    number: int,
    *,
    built: Any,
    changed: bool,
    facts: str = "{}",
    failure: str | None = None,
    rows: bool = True,
) -> None:
    """Kept facts of `number`, built at `built` for its current head, read before (`changed`) or after the reader's
    newest change of its row; a `failure` is a build of another head that failed after that change. `rows`
    false: a build of a release before ADR-3478 named the state of the rows in its facts. Facts keep the head, the base
    and whether the checks were read together (`core_pull_facts_check`)."""
    with scene.desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, failure,"
            " built_at, source_read_at) SELECT p.repo_id, p.number, p.org_id,"
            " CASE WHEN %(failure)s::text IS NULL THEN p.head_sha ELSE repeat('d', 40) END, p.base, %(facts)s::jsonb,"
            " true, %(failure)s, CASE WHEN %(failure)s::text IS NULL THEN %(built)s"
            " ELSE GREATEST(p.read_at, p.changed_at, %(built)s) + interval '1 second' END,"
            " p.changed_at + CASE WHEN %(changed)s THEN interval '-1 second' ELSE interval '1 second' END"
            " FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = %(number)s",
            {
                "failure": failure,
                "facts": json.dumps({**({"heavy_rows_v2": "success"} if rows else {}), **json.loads(facts)}),
                "built": built,
                "changed": changed,
                "repo": str(scene.repo.id),
                "number": number,
            },
        )


def test_every_rank_of_the_builds(scene: Scene) -> None:
    """`hubfacts._RANK` (incidents of 2026-12-22 and 2026-12-24, Review 1 of #2043): a pull request taken out of draft
    whose facts are not current (1), then one without facts of its head - here none built yet - (2) and any other change
    since the build (3); only then a finished one whose facts merely aged (4), aged facts (5), and last the aged facts
    of one that cannot be merged (6). A build that failed after the last change is not due for `FAILED_RETRY_S` at all,
    however finished it is (before: due at once again, last). The changes are urgent. Red on the order of 2026-12-22:
    the finished one whose facts merely aged came before every change."""
    _many(scene, 6)
    now = scene.desk.hub.clock()
    first, readied, changed, aged, red, failed = (support.NUMBER + n for n in range(1, 7))
    for number in (readied, changed, aged):
        _row(scene, number, draft=False, ci="success", mergeable="clean")
    _row(scene, first, **FINISHED)
    _row(scene, red, draft=False, ci="failure", mergeable="clean")
    _row(scene, failed, **FINISHED)
    _kept(scene, first, built=now - timedelta(minutes=10), changed=False)
    _kept(scene, readied, built=now - timedelta(minutes=1), changed=True, facts='{"draft": true}')
    _kept(scene, changed, built=now - timedelta(minutes=1), changed=True)
    _kept(scene, aged, built=now - timedelta(minutes=10), changed=False)
    _kept(scene, red, built=now - timedelta(minutes=12), changed=False)
    _kept(scene, failed, built=now - timedelta(minutes=1), changed=False, failure="not_found")
    with scene.desk.hub.pool.connection() as connection:
        order = [pull.number for pull in hubfacts.due(connection, now, limit=20)]
        urgent = [pull.number for pull in hubfacts.due(connection, now, limit=20, urgent=True)]
    assert order == [readied, support.NUMBER, changed, first, aged, red]
    [(failed_at,)] = scene.desk.rows(
        "SELECT built_at FROM hub.core_pull_facts WHERE repo_id = %s AND number = %s", str(scene.repo.id), failed
    )
    later = failed_at + timedelta(seconds=hubfacts.FAILED_RETRY_S + 1)
    with scene.desk.hub.pool.connection() as connection:  # the failed build is due again once it is old enough
        assert failed in [pull.number for pull in hubfacts.due(connection, later, limit=20)]
    assert urgent == [readied, support.NUMBER, changed]
    overdue = failed_at + timedelta(seconds=hubfacts.OVERDUE_S + 1)
    with scene.desk.hub.pool.connection() as connection:  # tried once more on a renewal's turn, never as a change
        for renew in (False, True):
            tried = [pull.number for pull in hubfacts.due(connection, overdue, limit=20, urgent=True, renew=renew)]
            assert (failed in tried) is renew


@pytest.mark.parametrize("before", ["{}", '{"heavy_rows": "success"}'])
def test_facts_of_an_earlier_build_are_due_at_once(scene: Scene, before: str) -> None:
    """Review 2 of #3595: facts that name no state of the rows of the heavy runs decide nothing (`hubfacts.fresh`), and
    neither do those of a build that judged them without the proof of the latest attempt (Review 2 of #4351), so
    they are built anew at once and not only after `REBUILD_S`, ranked as aged ones: a finished pull request first,
    every change of a head before them, and none of them urgent."""
    _many(scene, 4)
    now = scene.desk.hub.clock()
    finished, plain, changed, named = (support.NUMBER + n for n in range(1, 5))
    for number in (plain, changed):
        _row(scene, number, draft=False, ci="success", mergeable="clean")
    for number in (finished, named):
        _row(scene, number, **FINISHED)
    for number, rows in ((support.NUMBER, True), (finished, False), (plain, False), (named, True)):
        _kept(scene, number, built=now - timedelta(seconds=5), changed=False, rows=rows, facts="{}" if rows else before)
    _kept(scene, changed, built=now - timedelta(seconds=5), changed=True)
    with scene.desk.hub.pool.connection() as connection:
        due = hubfacts.due(connection, now, limit=20)
        urgent = [pull.number for pull in hubfacts.due(connection, now, limit=20, urgent=True)]
        renewed = [pull.number for pull in hubfacts.due(connection, now, limit=20, renew=True)]
    assert [(pull.number, pull.trigger) for pull in due] == [
        (changed, buildhours.CHANGED),
        (finished, buildhours.AGED),
        (plain, buildhours.AGED),
    ]
    assert renewed == [finished, changed, plain]  # on the turn of the finished ones
    assert urgent == [changed]


def test_a_finished_pull_request_among_hundreds_that_changed_is_built_first(scene: Scene) -> None:
    """Incident of 2026-12-22: 360 open pull requests, nearly all changed, about two builds a minute; agent#1980 was
    finished and its kept facts were of 13:18, before its reviews. Red on the old state: the least recently built came
    first, so the finished one - built a minute ago, changed since - was behind all 360. Now it is the first build of
    the next pass (`urgent`, before the reader's queued reads); the time of the statement - also of the take of the next
    build of a pass (`due` with `skip`) and of the measurement of what waits (`waiting`) - is printed and judged by no
    test (ADR-3753)."""
    _many(scene)
    finished = support.NUMBER + 200
    now = scene.desk.hub.clock()
    _row(scene, finished, **FINISHED)
    _kept(scene, finished, built=now - timedelta(minutes=1), changed=True)
    with scene.desk.hub.pool.connection() as connection:
        assert len(hubfacts.due(connection, now, limit=MANY + 10)) == MANY + 1  # every one is due
        assert [pull.number for pull in hubfacts.due(connection, now, limit=1)] == [finished]
        hubfacts.due(connection, now, hubfacts.URGENT_PER_PASS, urgent=True)  # warm
        started = time.perf_counter()
        urgent = hubfacts.due(connection, now, hubfacts.URGENT_PER_PASS, urgent=True)
        elapsed = time.perf_counter() - started
        taken = {(pull.repo_id, pull.number) for pull in urgent}
        hubfacts.due(connection, now, 1, repos=[scene.repo.id], urgent=True, skip=taken)  # warm
        started = time.perf_counter()
        following = hubfacts.due(connection, now, 1, repos=[scene.repo.id], urgent=True, skip=taken)
        took = time.perf_counter() - started
        hubfacts.waiting(connection, now, [scene.repo.id])  # warm
        started = time.perf_counter()
        waits = hubfacts.waiting(connection, now, [scene.repo.id])
        measured = time.perf_counter() - started
    # the changes are urgent since 2026-12-24: the one that may be finished first, then the others that changed
    assert urgent[0].number == finished
    assert len(urgent) == hubfacts.URGENT_PER_PASS
    assert len(following) == 1
    assert (following[0].repo_id, following[0].number) not in taken
    assert waits.count == MANY + 1
    # the figures are reported, never judged: the rule of the maximum response times is the measurement's alone
    # (ADR-3753), row `WORK hubfacts.due_and_waiting` of the response times
    for what, seconds in (("due urgent", elapsed), ("due skip", took), ("waiting", measured)):
        figure("hubfacts.due_and_waiting", seconds, what)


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
