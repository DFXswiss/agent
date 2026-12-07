"""The largest ticket bodies the contract allows stay below the ciphertext limit (docs/platform/decisions/TICKETS.md
decision 2): `topic.fields` and `task.fields` are built at every bound of `events/objects.json` (and the clients'
total of options of a topic), with every character the worst case for the body JSON - `\\u0001`, 6 bytes - and sealed
size (body JSON + AEAD tag) compared with `max_ct_bytes` of `events/kinds.json`."""

from __future__ import annotations

from typing import Any

from agent_platform import customfields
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
