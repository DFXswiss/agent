"""The largest ticket bodies the contract allows stay below the ciphertext limit (docs/platform/decisions/TICKETS.md
decision 2): `topic.fields`, `task.fields`, `view.profile` and `filter.profile` are built at every bound of
`events/objects.json` (and the clients' total of options of a topic), with every character the worst case for the
body JSON - `\\u0001`, 6 bytes - and the sealed size (body JSON + AEAD tag) compared with `max_ct_bytes` of
`events/kinds.json`."""

from __future__ import annotations

from typing import Any

from agent_platform import customfields, tasksearch, viewcheck
from agent_runner.crypto.encoding import body_json
from tests.platform.contracts.harness import CONTRACTS, Contracts, load_json

AEAD_TAG_BYTES = 16
MARGIN = 0.8
"""The largest body stays below this share of the limit."""
WORST = "\x01"
"""The character whose body JSON is longest: `\\u0001`, 6 bytes (a 4-byte UTF-8 character is shorter)."""
INTEGER = -(2**53 - 1)
OBJECTS = load_json(CONTRACTS / "events" / "objects.json")["$defs"]


def _uuid(index: int) -> str:
    return f"0193f1a0-0000-7000-8000-{index:012x}"


def _limit(kind: str) -> int:
    rows = load_json(CONTRACTS / "events" / "kinds.json")["kinds"]
    limit: int = next(row["max_ct_bytes"] for row in rows if row["kind"] == kind)
    return limit


def _bound(name: str, *path: str | int) -> int:
    node: Any = OBJECTS[name]
    for key in path:
        node = node[key]
    return int(node)


def _sealed(body: object) -> int:
    return len(body_json(body)) + AEAD_TAG_BYTES


def largest_topic_fields() -> dict[str, Any]:
    fields_max = _bound("body_topic_fields", "properties", "fields", "maxItems")
    options_max = _bound("ticket_field_choice", "properties", "options", "maxItems")
    left = customfields.TOPIC_OPTIONS_MAX
    fields = []
    for index in range(fields_max):
        count = min(options_max, left)
        left -= count
        options = [
            {"id": _uuid(10_000 + index * 100 + item), "label": WORST * 60, "archived": False} for item in range(count)
        ]
        fields.append({"id": _uuid(index), "name": WORST * 60, "type": "single", "options": options, "archived": False})
    return {"fields": fields}


def largest_task_fields() -> dict[str, Any]:
    values_max = _bound("body_task_fields", "properties", "values", "maxProperties")
    labels_max = _bound("body_task_fields", "properties", "labels", "maxItems")
    ids_max = _bound("ticket_field_value", "anyOf", 2, "maxItems")
    text = WORST * customfields.TEXT_MAX
    longest = max([text, [_uuid(20_000 + item) for item in range(ids_max)], INTEGER], key=lambda v: len(body_json(v)))
    return {
        "values": {_uuid(index): longest for index in range(values_max)},
        "labels": [_uuid(30_000 + item) for item in range(labels_max)],
    }


def test_the_bounds_are_the_clients_bounds() -> None:
    assert _bound("body_topic_fields", "properties", "fields", "maxItems") == customfields.FIELDS_MAX
    assert _bound("ticket_field_choice", "properties", "options", "maxItems") == customfields.OPTIONS_MAX
    assert _bound("body_task_fields", "properties", "values", "maxProperties") == customfields.VALUES_MAX
    assert _bound("ticket_field_value", "anyOf", 2, "maxItems") == customfields.OPTIONS_MAX
    assert OBJECTS["ticket_field_value"]["anyOf"][1]["pattern"].endswith(f"{{1,{customfields.TEXT_MAX}}}$")
    assert customfields.OPTIONS_MAX <= customfields.TOPIC_OPTIONS_MAX


def test_the_largest_topic_fields_stays_below_the_limit(contracts: Contracts) -> None:
    body = largest_topic_fields()
    contracts.validate("events/topic.fields.json", body)
    customfields.checked_definitions(body["fields"], strict=False)
    assert sum(len(field["options"]) for field in body["fields"]) == customfields.TOPIC_OPTIONS_MAX
    assert _sealed(body) <= _limit("topic.fields") * MARGIN, _sealed(body)


def test_the_largest_task_fields_stays_below_the_limit(contracts: Contracts) -> None:
    body = largest_task_fields()
    contracts.validate("events/task.fields.json", body)
    assert _sealed(body) <= _limit("task.fields") * MARGIN, _sealed(body)


def test_one_more_is_refused(contracts: Contracts) -> None:
    topic = largest_topic_fields()
    topic["fields"][0]["options"].append({"id": _uuid(99_999), "label": "x"})
    assert contracts.errors("events/topic.fields.json", topic)
    task = largest_task_fields()
    task["values"][_uuid(99_999)] = True
    assert contracts.errors("events/task.fields.json", task)
    task = largest_task_fields()
    task["values"][_uuid(0)] = WORST * (customfields.TEXT_MAX + 1)
    assert contracts.errors("events/task.fields.json", task)


def _strings(name: str, key: str) -> int:
    return int(OBJECTS[name]["properties"][key]["pattern"].rsplit(",", 1)[1].split("}")[0])


def largest_view_profile() -> dict[str, Any]:
    body = OBJECTS["body_view_profile"]["properties"]
    filters = OBJECTS["view_filters"]["properties"]
    field_filter = OBJECTS["view_field_filter"]["properties"]
    columns = [f"field:{_uuid(40_000 + index)}" for index in range(body["columns"]["maxItems"])]
    titles = [f"field:{_uuid(41_000 + index)}" for index in range(body["titles"]["maxProperties"])]
    widths = [f"field:{_uuid(42_000 + index)}" for index in range(body["widths"]["maxProperties"])]
    number = {"min": 2**53 - 1, "max": 2**53 - 1}
    days = {"from": "2026-12-31", "to": "2026-12-31"}
    one_filter = {
        "min": INTEGER,
        "max": INTEGER,
        "from": "2026-12-31",
        "to": "2026-12-31",
        "options": [_uuid(43_000 + item) for item in range(field_filter["options"]["maxItems"])],
        "bool": "empty",
        "text": WORST * int(field_filter["text"]["pattern"].rsplit(",", 1)[1].split("}")[0]),
    }
    return {
        "name": WORST * _strings("body_view_profile", "name"),
        "shared": False,
        "mode": "table",
        "filters": {
            "number": number,
            "created": days,
            "activity": days,
            "orgs": [_uuid(44_000 + item) for item in range(filters["orgs"]["maxItems"])],
            "workgroups": [_uuid(45_000 + item) for item in range(filters["workgroups"]["maxItems"])],
            "state": "scheduling",
            "overview": "no_agent",
            "status": "inProgress",
            "urgency": "normal",
            "assignee": _uuid(46_000),
            "topic": _uuid(46_001),
            "github_org": "a" * 39,
            "github_repo": "a" * 39 + "/" + "a" * 100,
            "labels": [_uuid(47_000 + item) for item in range(filters["labels"]["maxItems"])],
            "fields": {_uuid(48_000 + index): one_filter for index in range(filters["fields"]["maxProperties"])},
            "mine": False,
            "search": WORST * _strings("view_filters", "search"),
            "title": WORST * _strings("view_filters", "title"),
            "not_unique": True,
        },
        "columns": columns,
        "sort": {"column": columns[0], "direction": "desc"},
        "widths": dict.fromkeys(widths, 2000),
        "deleted": False,
        "titles": dict.fromkeys(titles, WORST * 60),
        "group_by": f"field:{_uuid(49_000)}",
        "collapsed": [_uuid(50_000 + item) for item in range(body["collapsed"]["maxItems"])],
    }


def test_the_view_bounds_are_the_clients_bounds() -> None:
    assert OBJECTS["view_filters"]["properties"]["fields"]["maxProperties"] == viewcheck.FIELDS_MAX
    assert OBJECTS["view_field_filter"]["properties"]["options"]["maxItems"] == viewcheck.OPTIONS_MAX
    assert OBJECTS["view_field_filter"]["properties"]["text"]["pattern"].endswith("{1,200}$")
    assert viewcheck.FILTER_TEXT_RE.fullmatch("x" * 200) is not None
    assert viewcheck.FILTER_TEXT_RE.fullmatch("x" * 201) is None


def test_the_largest_view_profile_stays_below_the_limit(contracts: Contracts) -> None:
    body = largest_view_profile()
    contracts.validate("events/view.profile.json", body)
    assert viewcheck.body_problem(body) is None
    assert _sealed(body) <= _limit("view.profile") * MARGIN, _sealed(body)


def largest_filter_profile() -> dict[str, Any]:
    """A saved filter (ADR-906 section 6) at the bounds of its name and of its query text."""
    query = OBJECTS["body_filter_profile"]["properties"]["query"]["maxLength"]
    return {
        "name": WORST * _strings("body_filter_profile", "name"),
        "shared": False,
        "query": WORST * query,
        "deleted": False,
    }


def test_the_largest_filter_profile_stays_below_the_limit(contracts: Contracts) -> None:
    body = largest_filter_profile()
    contracts.validate("events/filter.profile.json", body)
    assert (len(body["name"]), len(body["query"])) == (100, tasksearch.QUERY_MAX)
    # the contract's pattern of a name is the client's rule of its form (a pattern cannot say \"characters only\")
    stated = OBJECTS["body_filter_profile"]["properties"]["name"]
    assert stated["pattern"] == f"^{tasksearch.NAME_RE.pattern}$"
    assert "half of a surrogate pair" in stated["description"]
    assert tasksearch.stored_filter(body) == body
    assert _sealed(body) <= _limit("filter.profile") * MARGIN, _sealed(body)
    longer = {**body, "query": body["query"] + WORST}
    assert contracts.errors("events/filter.profile.json", longer)
    assert tasksearch.stored_filter(longer) is None
    assert contracts.errors("events/filter.profile.json", {**body, "name": body["name"] + WORST})


def test_one_more_view_filter_is_refused(contracts: Contracts) -> None:
    view = largest_view_profile()
    view["filters"]["fields"][_uuid(99_999)] = {"bool": "yes"}
    assert contracts.errors("events/view.profile.json", view)
    assert viewcheck.body_problem(view) == "filters.fields"
    view = largest_view_profile()
    first = next(iter(view["filters"]["fields"]))
    view["filters"]["fields"][first] = {"text": WORST * 201}
    assert contracts.errors("events/view.profile.json", view)
    assert viewcheck.body_problem(view) == "filters.fields"
