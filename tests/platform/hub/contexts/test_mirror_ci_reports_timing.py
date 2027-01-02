"""E-87 (ADR-4550, ADR-1191): the read of a CI controller from the hub's mirror (`agent_hub.ghmirror.cireports`) answers
every single call within the maximum in the hub's process, and its statement stays within it, on a real PostgreSQL.

Measured as `test_mirror_session_checks_timing` does, over its tables (`VOLUME`: the checks of a large organization's
other commits and 100,000 deliveries the hub never stored). The commit read has more check runs and statuses of the App
than one answer names, beside as many of others; the second one has none. The `POST` names a report GitHub refused, and
50 creations beside 100,000 kept ones: heard of, granted, answered again, granted for another report and spent. Marked
`timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import gc

import pytest

from agent_hub.dfx_app import display
from agent_hub.ghmirror import cireports
from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_core_pull_task import core_org, fresh_budget, ops
from tests.platform.hub.contexts.test_mirror_ci_reports import Reports, creation, scene
from tests.platform.hub.contexts.test_mirror_session_checks_timing import TABLES, VOLUME
from tests.platform.hub.contexts.test_mirror_session_read import NAME
from tests.platform.hub.ghmirror.support import HEAD, NEXT_HEAD
from tests.platform.hub.quiet import quiet

__all__ = ["core_org", "fresh_budget", "ops", "scene"]  # the fixtures of the modules they come from
CALLS, WARM = 200, 5
OWN = 400
"""The check runs and the statuses the App has on the commit, and as many of another App and account."""
REPORTED = """
INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, app_slug, status, conclusion,
  fact_digest, seq, as_of, written_at, source, owner)
SELECT 9000000 + k, 7, %(sha)s, 'agent/check-' || mod(k, 40), 9000000, CASE WHEN k <= %(own)s THEN %(app)s ELSE 778 END,
  'invented', 'completed', 'success', sha256('f'), 1, now(), now(), 'delivery', 'invented-org'
  FROM generate_series(1, 2 * %(own)s) k;
INSERT INTO hub.gh_status (id, repository_id, sha, context, state, creator_login, seq, as_of, written_at, source, owner)
SELECT 9000000 + k, 7, %(sha)s, 'agent/check-' || mod(k, 40), 'success',
  CASE WHEN k <= %(own)s THEN %(login)s ELSE 'someone' END, 1, now(), now(), 'delivery', 'invented-org'
  FROM generate_series(1, 2 * %(own)s) k
"""
ASKED = 25
"""Rounds of five questions with `CREATIONS_MAX` creations each."""
CREATED = """
INSERT INTO hub.ci_creation (id, org_id, device_id, repo, head_sha, name, sent_at, attempts, attempted_at, granted)
SELECT gen_random_uuid(), %(org)s, %(device)s, %(repo)s, %(sha)s, 'agent/check-' || mod(k, 40), now(), 2, now(), 2
  FROM generate_series(1, 100000) k
"""
"""The creations kept from before: the hub deletes none (E-66)."""


def _refused(scene: Reports, timer: Timer) -> list[tuple[str, float]]:
    """The question about a report GitHub refused, which a controller asks before each further write of the name
    (#4953); the calls that took too long."""
    refused, late = {"name": "agent/check-1", "report": "success"}, []
    for sha, runs in ((HEAD, cireports.RUNS_MAX), (NEXT_HEAD, 0)):
        for index in range(WARM + CALLS):
            if index == WARM:
                gc.collect()
                del timer.seen[:]
            told = scene.post(head_sha=sha, refused=refused).json()
            assert told["refused"] == {**refused, "decision": "status", "reason": "github_refused"}
        print("timing ci-reports refused", runs, "ms", [round(value, 1) for value in figures(timer.seen)])
        late += [(sha, value) for value in timer.seen if value >= BOUND_SECONDS]
    return late


@pytest.mark.timing
def test_the_read_of_a_ci_controller_and_its_statement_stay_below_the_maximum(
    scene: Reports, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    for statement in VOLUME.split(";"):
        scene.write(statement)
    app_id, slug = display.app()
    named = {"sha": HEAD, "own": OWN, "app": app_id, "login": f"{slug}[bot]"}
    for statement in REPORTED.split(";"):
        scene.owner.execute(statement.encode(), named)
    quiet(migrated_db, *(f"hub.{table}" for table in TABLES))
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(scene.ops.hub.app.middleware_stack)
    monkeypatch.setattr(scene.ops.hub.app, "middleware_stack", timer)
    late: list[tuple[str, float]] = []
    for sha, runs, current in ((HEAD, cireports.RUNS_MAX, False), (NEXT_HEAD, 0, True)):
        for index in range(WARM + CALLS):
            if index == WARM:
                gc.collect()
                del timer.seen[:]
            answer = scene.ask(sha)
            assert (len(answer["check_runs"]), answer["current"]) == (runs, current)
        print("timing ci-reports", runs, "ms max/p99/median", [round(value, 1) for value in figures(timer.seen)])
        late += [(sha, value) for value in timer.seen if value >= BOUND_SECONDS]
    late += _refused(scene, timer)
    # the question with as many creations as one may name: each is new, then granted once more, then answered alone
    device = scene.ops.device.id
    kept = {"org": scene.ops.scene.org, "device": device, "sha": HEAD, "repo": NAME.lower()}
    scene.owner.execute(CREATED.encode(), kept)
    quiet(migrated_db, "hub.ci_creation")
    scene.write("UPDATE hub.gh_position SET checks_since = 1 WHERE name = 'projector'")
    for sha, runs in ((HEAD, cireports.RUNS_MAX), (NEXT_HEAD, 0)):
        for index in range(WARM + ASKED):
            if index == WARM:
                gc.collect()
                del timer.seen[:]
            asked = [creation(name="agent/none") for _ in range(cireports.CREATIONS_MAX)]
            told = [scene.post(*asked, head_sha=sha)]
            scene.write("UPDATE hub.ci_creation SET attempted_at = attempted_at - interval '1 hour' WHERE attempts = 1")
            told += [scene.post(*asked, head_sha=sha) for _ in range(2)]
            told.append(scene.post(*({**one, "report": "success"} for one in asked), head_sha=sha))
            told.append(scene.post(*({**one, "attempts": 2} for one in asked), head_sha=sha))
            decisions = [{one["decision"] for one in answer.json()["creations"]} for answer in told]
            assert decisions == [{"wait"}, {"create"}, {"create"}, {"create"}, {"wait"}]
        print("timing ci-reports post", runs, "ms", [round(value, 1) for value in figures(timer.seen)])
        late += [(sha, value) for value in timer.seen if value >= BOUND_SECONDS]
    statements = [item for item in figures_now.snapshot().statements if "ci-reports" in item.owner]
    for item in sorted(statements, key=lambda found: -found.largest)[:4]:
        print("timing statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:60])
    assert [item for item in statements if "gh_position" in item.shape.text or "replay_until" in item.shape.text]
    assert late == []
    assert [(item.shape.text[:80], item.largest) for item in statements if item.largest >= BOUND_SECONDS] == []
