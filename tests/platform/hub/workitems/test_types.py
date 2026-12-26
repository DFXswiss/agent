"""U-HUB-workitems (ADR-906 section 2; work package WM-03): the built-in and own issue types of an organization and
the types a topic offers - their routes, rights, bounds, audit rows and the switch."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.workitems import codes, store
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workitems.support import audited, capture, fields, offer, own_type, refusal, topic, typed

OFF_CONTRACT: dict[str, Any] = {"extensions": {"contract": False}}
LONG = "9" * 4400  # beyond the 4300 digits Python's int() converts


def test_the_closed_lists_equal_the_migration_and_the_contract() -> None:
    """The icon codes, the colour names and the type codes of `agent_hub.workitems.codes` are the checks of the
    migration and the enums of `contracts/common.json`."""
    import json  # noqa: PLC0415
    from pathlib import Path  # noqa: PLC0415

    root = Path(__file__).parents[4]
    common = json.loads((root / "contracts" / "common.json").read_text())["$defs"]
    assert tuple(common["issue_icon"]["enum"]) == codes.ICONS
    assert tuple(common["label_color"]["enum"]) == codes.COLORS
    assert tuple(common["issue_type"]["enum"]) == codes.TYPES
    assert tuple(common["issue_level"]["enum"]) == codes.LEVELS
    migration = (root / "src/agent_hub/db/migrations/20261212172315_issue_types.sql").read_text()
    assert "'" + "', '".join(codes.TYPES) + "'" in migration
    assert all(f"'{icon}'" in migration for icon in codes.ICONS)


def test_the_types_of_an_organization(desk: Desk) -> None:
    org, admin, reader = desk.org, desk.scene.admin.browser, desk.scene.reader.browser
    listed = reader.get(f"/v1/orgs/{org}/issue-types").json()
    assert listed["built_in"] == [
        {"issue_type": "epic", "level": "epic", "icon": "epic"},
        {"issue_type": "story", "level": "standard", "icon": "story"},
        {"issue_type": "task", "level": "standard", "icon": "task"},
        {"issue_type": "bug", "level": "standard", "icon": "bug"},
        {"issue_type": "subtask", "level": "subtask", "icon": "subtask"},
    ]
    assert (listed["types"], listed["icons"], listed["colors"]) == ([], list(codes.ICONS), list(codes.COLORS))
    first = own_type(desk, "epic", "design", color="purple")
    second = own_type(desk)
    found = reader.get(f"/v1/orgs/{org}/issue-types").json()["types"]
    assert [row["type_id"] for row in found] == [second, first]
    assert {key: found[1][key] for key in ("level", "icon", "color", "archived_at")} == {
        "level": "epic",
        "icon": "design",
        "color": "purple",
        "archived_at": None,
    }
    # a new icon and colour of a stored type; its level never changes
    changed = admin.put(f"/v1/orgs/{org}/issue-types/{first}", json={"level": "epic", "icon": "risk", "color": None})
    assert (changed.json()["type"]["icon"], changed.json()["type"]["color"]) == ("risk", None)
    moved = admin.put(f"/v1/orgs/{org}/issue-types/{first}", json={"level": "standard", "icon": "risk"})
    assert refusal(moved) == (400, "request_invalid", {"pointers": ["/level"]})
    # the same values again change nothing
    assert admin.put(f"/v1/orgs/{org}/issue-types/{first}", json={"level": "epic", "icon": "risk"}).status_code == 200
    rows = audited(desk, "issue_type.put")
    assert [(row[2], row[3]) for row in rows] == [
        (first, {"level": "epic", "icon": "design", "color": "purple", "created": True}),
        (second, {"level": "standard", "icon": "feature", "color": None, "created": True}),
        (first, {"level": "epic", "icon": "risk", "color": None, "created": False}),
    ]
    assert {row[1] for row in rows} == {desk.scene.admin.id}


def test_the_own_types_in_pages_with_their_total(desk: Desk) -> None:
    org, admin, reader = desk.org, desk.scene.admin.browser, desk.scene.reader.browser
    path = f"/v1/orgs/{org}/issue-types"
    assert reader.get(path).json()["total"] == 0
    first, second, third = own_type(desk), own_type(desk), own_type(desk)
    whole = reader.get(path).json()
    assert ([row["type_id"] for row in whole["types"]], whole["total"]) == ([third, second, first], 3)
    page = reader.get(path, params={"limit": "2"}).json()
    assert ([row["type_id"] for row in page["types"]], page["total"]) == ([third, second], 3)
    assert (page["built_in"], page["icons"], page["colors"]) == (whole["built_in"], whole["icons"], whole["colors"])
    rest = reader.get(path, params={"limit": "2", "before": second}).json()
    assert ([row["type_id"] for row in rest["types"]], rest["total"]) == ([first], 3)
    assert admin.post(f"{path}/{second}/archive", json={}).status_code == 200
    assert reader.get(path, params={"limit": "1"}).json()["total"] == 2
    assert reader.get(path, params={"limit": "1", "archived": "true"}).json()["total"] == 3
    for before in ("x", ""):
        malformed = reader.get(path, params={"before": before}, **OFF_CONTRACT)
        assert refusal(malformed) == (400, "request_invalid", {"pointers": ["/before"]}), before
    for limit in ("0", "101", "x", "", LONG):
        refused = reader.get(path, params={"limit": limit}, **OFF_CONTRACT)
        assert refusal(refused)[:2] == (400, "request_invalid"), limit[:12]


def test_the_first_types_of_a_topic(desk: Desk) -> None:
    subject, reader = topic(desk), desk.scene.reader.browser
    path = f"/v1/orgs/{desk.org}/topics/{subject}/types"
    whole = reader.get(path).json()["topic"]
    first = reader.get(path, params={"limit": "2"}).json()["topic"]
    assert first == {**whole, "types": whole["types"][:2]}  # the numbers stay those of the whole list
    assert offer(desk, subject, [{"issue_type": "bug"}, {"issue_type": "task", "hidden": True}]).status_code == 200
    listed = reader.get(path, params={"limit": "1"}).json()["topic"]
    assert (len(listed["types"]), listed["offered"], listed["hidden"]) == (1, 1, 1)
    for limit in ("0", "101", "x", "", LONG):
        refused = reader.get(path, params={"limit": limit}, **OFF_CONTRACT)
        assert refusal(refused)[:2] == (400, "request_invalid"), limit[:12]


@pytest.mark.parametrize(
    ("body", "pointers"),
    [
        ({"level": "theme", "icon": "epic"}, ["/level"]),
        ({"level": "epic", "icon": "rocket"}, ["/icon"]),
        ({"level": "epic", "icon": "epic", "color": "teal"}, ["/color"]),
        ({"level": "x", "icon": "y", "color": "z"}, ["/level", "/icon", "/color"]),
    ],
)
def test_a_type_takes_only_the_closed_lists(desk: Desk, body: dict[str, Any], pointers: list[str]) -> None:
    response = desk.scene.admin.browser.put(f"/v1/orgs/{desk.org}/issue-types/{new_id()}", json=body, **OFF_CONTRACT)
    assert refusal(response) == (400, "request_invalid", {"pointers": pointers})


def test_only_an_admin_configures_and_only_members_read(desk: Desk) -> None:
    scene, org = desk.scene, desk.org
    kept = own_type(desk)
    for actor in (scene.writer, scene.reader):
        put = actor.browser.put(f"/v1/orgs/{org}/issue-types/{new_id()}", json={"level": "epic", "icon": "epic"})
        assert refusal(put)[:2] == (403, "forbidden")
        archive = actor.browser.post(f"/v1/orgs/{org}/issue-types/{kept}/archive", json={})
        assert refusal(archive)[:2] == (403, "forbidden")
        assert refusal(offer(desk, topic(desk), [{"issue_type": "bug"}], actor))[:2] == (403, "forbidden")
    for path in (f"/v1/orgs/{org}/issue-types", f"/v1/orgs/{org}/topics/{topic(desk)}/types"):
        assert refusal(scene.stranger.browser.get(path))[:2] == (404, "not_found")
    # an ID that is no UUIDv7 creates nothing; an ID of another organization's type is a conflict of IDs
    assert (
        scene.admin.browser.put(
            f"/v1/orgs/{org}/issue-types/00000000-0000-4000-8000-000000000000", json={"level": "epic", "icon": "epic"}
        ).status_code
        == 404
    )


def test_a_list_that_offers_only_archived_types_offers_like_no_list(desk: Desk) -> None:
    """ADR-906 section 2: archiving never leaves a topic offering nothing - a list whose every offered entry is an own
    type archived since offers what a topic without a list offers (the five built-in types and the live own types)."""
    org, admin = desk.org, desk.scene.admin.browser
    only, other = own_type(desk), own_type(desk)
    subject = topic(desk)
    assert offer(desk, subject, [{"issue_type": "custom", "type_id": only}]).status_code == 200
    task = capture(desk)
    assert fields(desk, task, {"topic_id": subject}).status_code == 200
    assert refusal(typed(desk, task, "bug")) == (400, "request_invalid", {"pointers": ["/issue_type"]})
    assert admin.post(f"/v1/orgs/{org}/issue-types/{only}/archive", json={}).status_code == 200
    assert typed(desk, task, "bug").status_code == 200
    assert typed(desk, task, "custom", type_id=other).status_code == 200
    # the archived type itself is offered no more
    assert refusal(typed(desk, capture(desk), "custom", type_id=only, topic_id=subject))[:2] == (400, "request_invalid")


def test_archived_types_stay_on_their_tasks_and_bound_the_organization(desk: Desk, monkeypatch: Any) -> None:
    org, admin, reader = desk.org, desk.scene.admin.browser, desk.scene.reader.browser
    kept = own_type(desk)
    task = capture(desk)
    assert typed(desk, task, "custom", type_id=kept).status_code == 200
    archived = admin.post(f"/v1/orgs/{org}/issue-types/{kept}/archive", json={})
    assert archived.json()["type"]["archived_at"] is not None
    assert admin.post(f"/v1/orgs/{org}/issue-types/{kept}/archive", json={}).status_code == 200
    assert reader.get(f"/v1/orgs/{org}/issue-types").json()["types"] == []
    assert [row["type_id"] for row in reader.get(f"/v1/orgs/{org}/issue-types?archived=true").json()["types"]] == [kept]
    # the task keeps it; another task cannot take it
    assert desk.rows("SELECT type_id FROM hub.task WHERE id = %s", task)[0][0].hex == kept.replace("-", "")
    other = capture(desk)
    assert refusal(typed(desk, other, "custom", type_id=kept)) == (400, "request_invalid", {"pointers": ["/type_id"]})
    # the live and the stored bound
    monkeypatch.setattr(store, "LIVE_TYPES", 1)
    monkeypatch.setattr(store, "STORED_TYPES", 2)
    assert admin.post(f"/v1/orgs/{org}/issue-types/{kept}/unarchive", json={}).status_code == 200
    full = admin.put(f"/v1/orgs/{org}/issue-types/{new_id()}", json={"level": "epic", "icon": "epic"})
    assert refusal(full) == (413, "quota_exceeded", {"quota": {"scope": "org", "limit": 1, "used": 1}})
    assert admin.post(f"/v1/orgs/{org}/issue-types/{kept}/archive", json={}).status_code == 200
    own_type(desk)
    monkeypatch.setattr(store, "LIVE_TYPES", 5)
    stored_full = admin.put(f"/v1/orgs/{org}/issue-types/{new_id()}", json={"level": "epic", "icon": "epic"})
    assert refusal(stored_full) == (413, "quota_exceeded", {"quota": {"scope": "org", "limit": 2, "used": 2}})
    monkeypatch.setattr(store, "LIVE_TYPES", 1)
    back = admin.post(f"/v1/orgs/{org}/issue-types/{kept}/unarchive", json={})
    assert refusal(back) == (413, "quota_exceeded", {"quota": {"scope": "org", "limit": 1, "used": 1}})
    assert [row[2] for row in audited(desk, "issue_type.archive")] == [kept, kept]
    assert [row[2] for row in audited(desk, "issue_type.unarchive")] == [kept]
    assert refusal(admin.post(f"/v1/orgs/{org}/issue-types/{new_id()}/archive", json={}))[:2] == (404, "not_found")


def test_the_types_a_topic_offers(desk: Desk) -> None:
    org, reader = desk.org, desk.scene.reader.browser
    subject = topic(desk)
    built_in = [{"issue_type": code, "type_id": None, "hidden": False} for code in codes.BUILT_IN]
    assert reader.get(f"/v1/orgs/{org}/topics/{subject}/types").json() == {
        "topic": {"topic_id": subject, "listed": False, "types": built_in, "offered": 5, "hidden": 0, "version": 0}
    }
    kept = own_type(desk)
    answer = offer(desk, subject, [{"issue_type": "bug"}, {"issue_type": "custom", "type_id": kept}])
    assert answer.json()["topic"] == {
        "topic_id": subject,
        "listed": True,
        "types": [
            {"issue_type": "bug", "type_id": None, "hidden": False},
            {"issue_type": "custom", "type_id": kept, "hidden": False},
        ],
        "offered": 2,
        "hidden": 0,
        "version": 1,
    }
    # a task of the topic takes an offered type only; a type it holds stays
    task = capture(desk)
    assert fields(desk, task, {"topic_id": subject}).status_code == 200
    assert refusal(typed(desk, task, "story")) == (400, "request_invalid", {"pointers": ["/issue_type"]})
    assert typed(desk, task, "bug").status_code == 200
    # a stored entry is never left out; hidden, it is offered no more and stays on its tasks
    left_out = offer(desk, subject, [{"issue_type": "bug"}])
    assert refusal(left_out) == (400, "request_invalid", {"pointers": ["/types"]})
    hidden = offer(desk, subject, [{"issue_type": "custom", "type_id": kept}, {"issue_type": "bug", "hidden": True}])
    assert (hidden.json()["topic"]["offered"], hidden.json()["topic"]["hidden"]) == (1, 1)
    assert fields(desk, task, {"urgency": "high"}).status_code == 200
    assert refusal(typed(desk, capture(desk), "bug", topic_id=subject))[:2] == (400, "request_invalid")
    # every entry once, at least one offered, codes and own types of the organization only
    for entries, pointer in (
        ([{"issue_type": "custom", "type_id": kept}, {"issue_type": "custom", "type_id": kept}], "/types/1"),
        ([{"issue_type": "custom", "type_id": kept, "hidden": True}, {"issue_type": "bug", "hidden": True}], "/types"),
        ([{"issue_type": "custom", "type_id": new_id()}, {"issue_type": "bug"}], "/types/0/type_id"),
        ([{"issue_type": "custom"}, {"issue_type": "bug"}], "/types/0"),
        ([{"issue_type": "bug", "type_id": kept}], "/types/0"),
    ):
        assert refusal(offer(desk, subject, entries)) == (400, "request_invalid", {"pointers": [pointer]}), entries
    # the same list again changes nothing
    same: list[dict[str, Any]] = [{"issue_type": "custom", "type_id": kept}, {"issue_type": "bug", "hidden": True}]
    assert offer(desk, subject, same).status_code == 200
    assert [row[3] for row in audited(desk, "topic.types")] == [
        {"offered": 2, "hidden": 0},
        {"offered": 1, "hidden": 1},
    ]
    assert refusal(offer(desk, new_id(), same))[:2] == (404, "not_found")


@switched_off
def test_switched_off_the_routes_and_fields_are_unknown(desk: Desk) -> None:
    """Off (ADR-906 section 11): every route of the area is answered like a path the hub never had, the four task
    fields like a key the route never had (pointing at the field), the two kinds like a kind the hub does not have."""
    org, admin, task = desk.org, desk.scene.admin.browser, capture(desk)
    values = {"org": org, "type_id": new_id(), "topic": new_id(), "number": "1"}
    routes = (
        ("GET", "/v1/orgs/{org}/issue-types"),
        ("PUT", "/v1/orgs/{org}/issue-types/{type_id}"),
        ("POST", "/v1/orgs/{org}/issue-types/{type_id}/archive"),
        ("POST", "/v1/orgs/{org}/issue-types/{type_id}/unarchive"),
        ("GET", "/v1/orgs/{org}/topics/{topic}/types"),
        ("PUT", "/v1/orgs/{org}/topics/{topic}/types"),
        ("POST", "/v1/orgs/{org}/topics/{topic}/keys/start"),
        ("GET", "/v1/orgs/{org}/topics/{topic}/keys/{number}"),
    )
    for method, template in routes:
        path = template.format(**values)
        for body in (None, {}, {"level": "epic", "icon": "epic"}):
            found = admin.request(method, path, json=body, **OFF_CONTRACT)
            never = admin.request(method, path.replace("/v1/", "/v1/nope-", 1), json=body, **OFF_CONTRACT)
            assert (found.status_code, found.content) == (never.status_code, never.content), (method, path)
            assert found.status_code == 404
    for key, value in (("issue_type", "bug"), ("type_id", new_id()), ("parent_id", task), ("color", "red")):
        found = fields(desk, task, {key: value}, **OFF_CONTRACT)
        assert found.json() == {"error": "request_invalid", "detail": {"pointers": [f"/{key}"]}}
    scene = desk.scene
    for kind in ("type.profile", "topic.key"):
        found = scene.post(scene.admin, scene.org_event(scene.admin, kind, ref=new_id()), **OFF_CONTRACT)
        never = scene.post(scene.admin, scene.org_event(scene.admin, "nope.kind", ref=new_id()), **OFF_CONTRACT)
        assert (found.status_code, found.content) == (never.status_code, never.content)
        read = scene.reader.browser.get(f"/v1/scopes/{org}/events?kinds={kind}", **OFF_CONTRACT)
        unknown = scene.reader.browser.get(f"/v1/scopes/{org}/events?kinds=nope.kind", **OFF_CONTRACT)
        assert (read.status_code, read.content) == (unknown.status_code, unknown.content)
    # the row carries none of the new fields, and the reader object is not answered
    answer = desk.scene.reader.browser.get(f"/v1/tasks/{task}").json()
    assert not {"issue_type", "type_id", "parent_id", "color", "epic_id", "key"} & set(answer["task"])
    assert "reader" not in answer


def test_the_two_kinds_are_written_by_an_admin(desk: Desk) -> None:
    scene = desk.scene
    for kind in ("type.profile", "topic.key"):
        taken = scene.post(scene.admin, scene.org_event(scene.admin, kind, ref=new_id()))
        assert taken.status_code == 200, taken.text
        refused = scene.post(scene.writer, scene.org_event(scene.writer, kind, ref=new_id()))
        assert refused.json() == {"error": "author_not_writer"}, (kind, refused.text)
