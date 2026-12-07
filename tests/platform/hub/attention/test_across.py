"""U-HUB-attention (across orgs, HOME-TOTALS, rule E-58): `GET /v1/me/attention/summary` and `GET /v1/me/tasks/counts`
sum the counters of every org the caller is an active member of, so the web client and the agent tool show the hub's
numbers instead of adding them up (03-api.md section 4.6).

The scene of `test_the_summary_across_orgs_is_the_shared_fixture` is the one behind the committed fixture
`contracts/fixtures/api/me-attention-summary.response/valid/two-orgs.json`, which the web client's Vitest test renders
and the agent tool's test prints: one value for the same data everywhere.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.attention import read
from agent_hub.orgs.logs import member_orgs
from agent_hub.tasks.routes import EXCLUDED_MAX, WG_MAX
from tests.platform.contracts.harness import CONTRACTS
from tests.platform.hub.attention.support import Situation
from tests.platform.hub.orgs.support import new_id

SHARED = CONTRACTS / "fixtures/api/me-attention-summary.response/valid/two-orgs.json"
NO_ORG = CONTRACTS / "fixtures/api/me-attention-summary.response/valid/no-org.json"
NOT_CONTRACT = {"contract": False}


def _load(path: Any) -> dict[str, Any]:
    return dict(json.loads(path.read_text()))


def _scene(situation: Situation) -> str:
    """The data of the shared fixture: the desk's org (older) with a stuck task and one nobody started, and a newer
    org of the writer with two questions, a running task and one closed today. Returns the newer org."""
    scene, wg, writer = situation.scene, situation.desk.wg, situation.scene.writer.id
    now = situation.hub.clock()
    for kind, since in ((("blocked", "session_failed"), now), (("done", "unstarted"), now - timedelta(days=3))):
        situation.insert_record(situation.insert_task(wg, writer), wg, writer, kind, since)
    situation.hub.clock.advance(60)
    newer = scene.world.private_org(scene.writer)
    org, own = newer.id, newer.default_wg
    now = situation.hub.clock()
    kinds = [("needs_decision", "question"), ("needs_decision", "question"), ("working", "working"), ("done", "closed")]
    for kind in kinds:
        task = situation.insert_task(own, writer, org=org)
        situation.insert_record(task, own, writer, kind, now - timedelta(minutes=5), org=org)
    return str(org)


def test_the_summary_across_orgs_is_the_shared_fixture(situation: Situation) -> None:
    newer = _scene(situation)
    expected = _load(SHARED)
    ids = {expected["orgs"][0]["org_id"]: newer, expected["orgs"][1]["org_id"]: situation.desk.org}
    for entry in expected["orgs"]:
        entry["org_id"] = ids[entry["org_id"]]
    writer = situation.scene.writer.browser
    answer = writer.get("/v1/me/attention/summary").json()
    assert answer == expected
    # each entry is the org's own summary; total is their sum, open_total the sum of the situations
    for entry in answer["orgs"]:
        assert writer.get(f"/v1/orgs/{entry['org_id']}/attention/summary").json() == entry["summary"]
    assert set(answer["total"]) == set(read.SUMMARY_FIELDS)
    # the counters follow `since` like the per-org summary
    later = writer.get("/v1/me/attention/summary", params={"since": "2099-01-01T00:00:00.000Z"}).json()
    assert (later["total"]["done_since"], later["total"]["closed_since"], later["total"]["open_total"]) == (0, 0, 5)


def test_the_summary_across_orgs_counts_only_readable_workgroups_and_memberships(situation: Situation) -> None:
    _scene(situation)
    reader = situation.scene.reader.browser
    answer = reader.get("/v1/me/attention/summary").json()
    assert [entry["org_id"] for entry in answer["orgs"]] == [situation.desk.org]
    assert answer["total"] == answer["orgs"][0]["summary"]
    assert (answer["total"]["open_stuck"], answer["total"]["open_total"]) == (1, 2)
    lonely = situation.scene.world.user()
    assert lonely.browser.get("/v1/me/attention/summary").json() == _load(NO_ORG)


def test_a_malformed_since_of_the_summary_across_orgs_is_refused(situation: Situation) -> None:
    response = situation.scene.reader.browser.get(
        "/v1/me/attention/summary", params={"since": "today"}, extensions=NOT_CONTRACT
    )
    assert response.status_code == 400
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/since"]}}


def _counts(actor: Any, path: str, **params: Any) -> dict[str, Any]:
    response = actor.browser.get(path, params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_the_dashboard_counts_across_orgs_are_the_sum_of_each_org(situation: Situation) -> None:
    newer = _scene(situation)
    writer = situation.scene.writer
    for params in ({}, {"situation": "answer"}, {"state": "working", "urgency": "normal"}, {"status": "completed"}):
        each = [_counts(writer, f"/v1/orgs/{org}/tasks/counts", **params) for org in (newer, situation.desk.org)]
        across = _counts(writer, "/v1/me/tasks/counts", **params)
        assert across["total"] == sum(item["total"] for item in each)
        for group in ("by_status", "by_urgency", "by_overview", "by_situation"):
            assert across[group] == {name: sum(item[group][name] for item in each) for name in across[group]}
    assert _counts(writer, "/v1/me/tasks/counts")["total"] == 6
    assert _counts(situation.scene.reader, "/v1/me/tasks/counts")["total"] == 2
    assert _counts(situation.scene.world.user(), "/v1/me/tasks/counts")["total"] == 0


def test_the_dashboard_counts_across_orgs_leave_out_the_excluded_orgs(situation: Situation) -> None:
    """A client that does not show some orgs names them (`exclude_org`, repeated): the hub counts the other memberships;
    an excluded org the caller is no member of changes nothing."""
    newer = _scene(situation)
    writer = situation.scene.writer
    desk = _counts(writer, f"/v1/orgs/{situation.desk.org}/tasks/counts", status="todo")
    assert _counts(writer, "/v1/me/tasks/counts", exclude_org=[newer], status="todo") == desk
    assert _counts(writer, "/v1/me/tasks/counts", exclude_org=[situation.desk.org, new_id()])["total"] == 4
    assert _counts(writer, "/v1/me/tasks/counts", exclude_org=[new_id()])["total"] == 6
    assert _counts(writer, "/v1/me/tasks/counts", exclude_org=[newer, situation.desk.org])["total"] == 0


def test_the_dashboard_counts_of_chosen_workgroups_across_orgs(situation: Situation) -> None:
    """The workgroups a saved view chose (`wg`, repeated; ADR-455 section 6), of one or several orgs: the hub counts
    exactly these, the sum of each one's org route; one the caller cannot read is not found."""
    newer = _scene(situation)
    writer, desk = situation.scene.writer, situation.desk
    with situation.hub.pool.connection() as connection:
        row = connection.execute("SELECT default_wg FROM hub.org WHERE id = %s", (newer,)).fetchone()
    assert row is not None
    own = str(row[0])
    places = ((desk.org, desk.wg), (newer, own))
    for params in ({}, {"situation": "answer"}, {"status": "todo"}):
        each = [_counts(writer, f"/v1/orgs/{org}/tasks/counts", wg=wg, **params) for org, wg in places]
        both = _counts(writer, "/v1/me/tasks/counts", wg=[wg for _org, wg in places], **params)
        assert both["total"] == sum(item["total"] for item in each)
        for group in ("by_status", "by_urgency", "by_overview", "by_situation"):
            assert both[group] == {name: sum(item[group][name] for item in each) for name in both[group]}
    assert _counts(writer, "/v1/me/tasks/counts", wg=[own])["total"] == 4
    assert _counts(writer, "/v1/me/tasks/counts", wg=[desk.wg])["total"] == 2
    for chosen in ([own], [desk.wg, own], [new_id()]):
        response = situation.scene.reader.browser.get(
            "/v1/me/tasks/counts", params={"wg": chosen}, extensions=NOT_CONTRACT
        )
        assert response.status_code == 404, response.text


def test_the_dashboard_counts_across_more_than_a_hundred_orgs(situation: Situation) -> None:
    """A client that shows every org of the user names none: the hub counts every membership, also beyond the bound
    of `exclude_org` (`GET /v1/me` lists up to 1000 orgs)."""
    _scene(situation)
    writer = situation.scene.writer
    copies = _more_orgs(situation, writer.id, EXCLUDED_MAX + 1)
    with situation.hub.pool.connection() as connection:
        assert len(member_orgs(connection, writer.id)) == copies + 2
    assert _counts(writer, "/v1/me/tasks/counts")["total"] == 6


def _more_orgs(situation: Situation, user: str, count: int) -> int:
    """`count` further orgs of `user` without tasks: copies of the desk's org row and of the user's membership in it."""
    for _ in range(count):
        org = new_id()
        situation.desk.execute(
            "INSERT INTO hub.org SELECT (jsonb_populate_record(NULL::hub.org, to_jsonb(o) || jsonb_build_object("
            "'id', %s::uuid, 'default_wg', %s::uuid))).* FROM hub.org o WHERE o.id = %s",
            org,
            new_id(),
            situation.desk.org,
        )
        situation.desk.execute(
            "INSERT INTO hub.org_member SELECT (jsonb_populate_record(NULL::hub.org_member, to_jsonb(m) ||"
            " jsonb_build_object('org_id', %s::uuid))).* FROM hub.org_member m WHERE m.org_id = %s"
            " AND m.principal_id = %s",
            org,
            situation.desk.org,
            user,
        )
    return count


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"state": "asleep"}, "/state"),
        ({"situation": "closed"}, "/situation"),
        ({"assignee": "x"}, "/assignee"),
        ({"exclude_org": ["x"]}, "/exclude_org"),
        ({"exclude_org": [new_id() for _ in range(101)]}, "/exclude_org"),
        ({"wg": ["x"]}, "/wg"),
        ({"wg": [new_id() for _ in range(WG_MAX + 1)]}, "/wg"),
        ({"wg": [new_id()], "exclude_org": [new_id()]}, "/wg"),
    ],
)
def test_malformed_dashboard_counts_across_orgs_are_refused(
    situation: Situation, params: dict[str, Any], pointer: str
) -> None:
    response = situation.scene.reader.browser.get("/v1/me/tasks/counts", params=params, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["detail"] == {"pointers": [pointer]}
