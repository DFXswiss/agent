"""Custom fields and labels of the agent tool without a hub (ADR-455 sections 2 and 3): the checks of the definitions,
the newest definitions, values and labels from opened events, the typed parsing of `--field`, the view of `task show`
and the refusal of an older hub."""

from __future__ import annotations

from typing import Any

import pytest

from agent_platform import customfields as cf
from agent_platform import labels
from agent_platform.errors import PlatformError
from agent_runner.crypto.ids import uuid7

F1, F2, F3, O1, O2, L1, L2 = (uuid7() for _ in range(7))


def _reason(error: pytest.ExceptionInfo[PlatformError]) -> object:
    return error.value.fields.get("reason")


def _refused(reason: str, call: Any, *args: Any) -> None:
    with pytest.raises(PlatformError) as error:
        call(*args)
    assert _reason(error) == reason, (reason, args)


PHASE: dict[str, Any] = {
    "id": F3,
    "name": "Phase",
    "type": "single",
    "options": [{"id": O1, "label": "Analyse"}, {"id": O2, "label": "Fix", "archived": True}],
}
SEVERITY: dict[str, Any] = {"id": F1, "name": "Severity", "type": "integer", "min": 1, "max": 10}
KEY: dict[str, Any] = {"id": F2, "name": "ID", "type": "text", "unique": True}


def test_checked_field_accepts_every_type() -> None:
    assert cf.checked_field(SEVERITY) == SEVERITY
    assert cf.checked_field(KEY) == KEY
    assert cf.checked_field(PHASE) == PHASE
    multi = {"id": F1, "name": "Areas", "type": "multi", "options": [{"id": O1, "label": "Web"}], "archived": True}
    assert cf.checked_field(multi) == multi
    for kind in ("date", "bool", "text", "integer"):
        assert cf.checked_field({"id": F1, "name": "X", "type": kind}) == {"id": F1, "name": "X", "type": kind}
    # flags that are not true are left out
    assert cf.checked_field({**KEY, "unique": False, "archived": False}) == {"id": F2, "name": "ID", "type": "text"}


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("x", "field_invalid"),
        ({"id": "nope", "name": "X", "type": "text"}, "field_invalid"),
        ({"id": F1, "name": "", "type": "text"}, "field_name_invalid"),
        ({"id": F1, "name": "   ", "type": "text"}, "field_name_invalid"),
        ({"id": F1, "name": "x" * 61, "type": "text"}, "field_name_invalid"),
        ({"id": F1, "name": "a\nb", "type": "text"}, "field_name_invalid"),
        ({"id": F1, "name": "X", "type": "money"}, "field_type_invalid"),
        ({"id": F1, "name": "X", "type": "text", "min": 1}, "field_range_invalid"),
        ({"id": F1, "name": "X", "type": "integer", "min": "1"}, "field_range_invalid"),
        ({"id": F1, "name": "X", "type": "integer", "max": True}, "field_range_invalid"),
        ({"id": F1, "name": "X", "type": "integer", "min": 2**60}, "field_range_invalid"),
        ({"id": F1, "name": "X", "type": "integer", "min": 5, "max": 4}, "field_range_invalid"),
        ({"id": F1, "name": "X", "type": "text", "options": []}, "options_invalid"),
        ({"id": F1, "name": "X", "type": "single"}, "options_invalid"),
        ({"id": F1, "name": "X", "type": "multi", "options": [{"id": O1, "label": "A"}] * 101}, "options_invalid"),
        ({"id": F1, "name": "X", "type": "single", "options": ["a"]}, "option_invalid"),
        ({"id": F1, "name": "X", "type": "single", "options": [{"id": "x", "label": "A"}]}, "option_invalid"),
        ({"id": F1, "name": "X", "type": "single", "options": [{"id": O1, "label": " "}]}, "option_invalid"),
        ({"id": F1, "name": "X", "type": "single", "options": [{"id": O1, "label": 3}]}, "option_invalid"),
        (
            {"id": F1, "name": "X", "type": "single", "options": [{"id": O1, "label": "A"}, {"id": O2, "label": "a"}]},
            "option_duplicate",
        ),
        (
            {"id": F1, "name": "X", "type": "single", "options": [{"id": O1, "label": "A"}, {"id": O1, "label": "B"}]},
            "option_duplicate",
        ),
        ({"id": F1, "name": "X", "type": "integer", "unique": True}, "unique_invalid"),
    ],
)
def test_checked_field_refuses(field: object, reason: str) -> None:
    _refused(reason, cf.checked_field, field)


def test_checked_definitions() -> None:
    assert cf.checked_definitions([SEVERITY, KEY]) == [SEVERITY, KEY]
    _refused("field_name_taken", cf.checked_definitions, [SEVERITY, {**KEY, "name": "severity"}])
    _refused("field_invalid", cf.checked_definitions, [SEVERITY, {**KEY, "id": F1}])
    _refused("fields_too_many", cf.checked_definitions, [{**KEY, "id": uuid7(), "name": f"F{n}"} for n in range(51)])
    assert cf.stored_definitions({"fields": [SEVERITY]}) == [SEVERITY]
    assert cf.stored_definitions({"fields": "x"}) is None
    assert cf.stored_definitions({"fields": [{"id": "x"}]}) is None


def test_newest_definitions_and_values() -> None:
    topic = uuid7()
    events = [
        {"ref": topic, "body": {"fields": [SEVERITY]}},
        None,
        {"ref": topic, "locked": True},
        {"ref": topic, "body": {"fields": "broken"}},
        {"ref": topic, "body": {"fields": [SEVERITY, KEY]}},
    ]
    assert cf.newest_definitions(events) == {topic: [SEVERITY, KEY]}
    task, other = uuid7(), uuid7()
    stored = [
        {"task": task, "body": {"values": {F1: 3}, "labels": [L1]}},
        None,
        {"task": task, "body": {"values": {"x": 1}}},
        {"task": task, "body": {"values": [], "labels": []}},
        {"task": other, "locked": True},
        {"task": task, "body": {"values": {}, "labels": ["no"]}},
    ]
    assert cf.newest_values(stored) == {task: cf.Stored({F1: 3}, [L1]), other: cf.Stored({}, [], locked=True)}
    assert cf.stored_values({"values": {}, "labels": []}) == cf.EMPTY
    # both keys are required (`body_task_fields`)
    assert cf.stored_values({"values": {}}) is None
    assert cf.stored_values({"labels": []}) is None
    too_many = {uuid7(): 1 for _ in range(cf.VALUES_MAX + 1)}
    _refused("values_too_many", cf.write, None, ("o", "w", "t"), too_many, [])


def test_find_field_and_option() -> None:
    assert cf.find_field([SEVERITY, KEY], " severity ")["id"] == F1
    assert cf.find_field([SEVERITY, KEY], F2)["id"] == F2
    _refused("field_unknown", cf.find_field, [SEVERITY], "Nope")
    assert cf.find_option(PHASE, "analyse")["id"] == O1
    assert cf.find_option(PHASE, O2)["id"] == O2
    _refused("option_unknown", cf.find_option, PHASE, "Other")
    _refused("option_unknown", cf.find_option, SEVERITY, "1")


def test_new_and_changed_fields() -> None:
    made = cf.new_field(cf.FieldSpec(name=" Phase ", type="single", options=(" A ", "B")))
    assert (made["name"], [option["label"] for option in made["options"]]) == ("Phase", ["A", "B"])
    number = cf.new_field(cf.FieldSpec(name="N", type="integer", min=1, max=3))
    assert (number["min"], number["max"]) == (1, 3)
    assert cf.new_field(cf.FieldSpec(name="K", type="text", unique=True))["unique"] is True
    assert cf.new_field(cf.FieldSpec(name="P", type="single"))["options"] == []  # options may follow later
    _refused("field_range_invalid", cf.new_field, cf.FieldSpec(name="T", type="text", min=1))

    changed = cf.changed_field(
        PHASE,
        cf.FieldChange(
            name=" Stage ",
            add_options=("New",),
            rename_options=(f"{O1}=Analysis",),
            archive_options=("analysis",),
            unarchive_options=("fix",),
            archived=True,
        ),
    )
    assert changed["name"] == "Stage"
    assert changed["archived"] is True
    assert [(o["label"], o.get("archived", False)) for o in changed["options"]] == [
        ("Analysis", True),
        ("Fix", False),
        ("New", False),
    ]
    assert "archived" not in cf.changed_field(changed, cf.FieldChange(archived=False))
    bounds = cf.changed_field(SEVERITY, cf.FieldChange(min="", max="5"))
    assert (bounds.get("min"), bounds["max"], "options" in bounds) == (None, 5, False)
    _refused("nothing_to_change", cf.changed_field, SEVERITY, cf.FieldChange())
    _refused("field_range_invalid", cf.changed_field, SEVERITY, cf.FieldChange(min="one"))
    _refused("option_invalid", cf.changed_field, PHASE, cf.FieldChange(rename_options=("no-equals",)))
    _refused("option_unknown", cf.changed_field, PHASE, cf.FieldChange(archive_options=("missing",)))


def test_parse_value_of_every_type() -> None:
    date = {"id": F1, "name": "Due", "type": "date"}
    flag = {"id": F1, "name": "Active", "type": "bool"}
    multi = {**PHASE, "type": "multi"}
    assert cf.parse_value(SEVERITY, " 7 ") == 7
    assert cf.parse_value(SEVERITY, "") is None
    assert cf.parse_value(KEY, " SEC-001 ") == "SEC-001"
    assert cf.parse_value(PHASE, "ANALYSE") == O1
    assert cf.parse_value(multi, "analyse; Analyse;") == [O1]
    assert cf.parse_value(date, "2026-12-02") == "2026-12-02"
    assert [cf.parse_value(flag, word) for word in ("Ja", "nein", "TRUE", "no", "yes", "false")] == [
        True,
        False,
        True,
        False,
        True,
        False,
    ]
    for field, text, reason in (
        (SEVERITY, "eleven", "value_invalid"),
        (SEVERITY, "11", "value_invalid"),
        (SEVERITY, "0", "value_invalid"),
        (PHASE, "Fix", "option_archived"),
        (PHASE, "Other", "option_unknown"),
        (date, "2026-02-30", "value_invalid"),
        (date, "02.12.2026", "value_invalid"),
        (flag, "maybe", "value_invalid"),
        (KEY, "x" * 1001, "value_invalid"),
        ({**KEY, "archived": True}, "SEC-1", "field_archived"),
    ):
        _refused(reason, cf.parse_value, field, text)


def test_fits_and_display() -> None:
    assert cf.fits(SEVERITY, 10)
    assert not cf.fits(SEVERITY, 11)
    assert not cf.fits(SEVERITY, True)
    assert cf.fits({**SEVERITY, "min": None, "max": None}, -5)
    assert cf.fits(PHASE, O2)
    assert not cf.fits(PHASE, "x")
    assert not cf.fits(PHASE, [O1])
    assert cf.fits({**PHASE, "type": "multi"}, [O1, O2])
    assert not cf.fits({**PHASE, "type": "multi"}, O1)
    assert not cf.fits(KEY, 3)
    assert not cf.fits({"type": "date"}, 3)
    assert not cf.fits({"type": "bool"}, "yes")
    assert cf.display(PHASE, O1) == "Analyse"
    assert cf.display({**PHASE, "type": "multi"}, [O1, "gone"]) == ["Analyse", "gone"]
    assert cf.display(PHASE, 3) == 3
    assert cf.display(None, "x") == "x"
    assert cf.display(SEVERITY, 3) == 3
    assert cf.yes_no("ja") is True
    assert cf.yes_no("x") is None


def test_assignments_and_labels() -> None:
    assert cf.assignments(["Severity=3", " ID = a=b", "Phase="]) == [("Severity", "3"), ("ID", " a=b"), ("Phase", "")]
    for wrong in (["Severity"], ["=3"]):
        _refused("field_invalid", cf.assignments, wrong)
    current = {F1: 3, F3: O1}
    assert cf.assigned([SEVERITY, KEY, PHASE], current, ["severity=5", "Phase=", "ID=SEC-1"]) == {F1: 5, F2: "SEC-1"}
    assert cf.with_labels([L1], [L2, L1], [L1]) == [L2]
    _refused("labels_too_many", cf.with_labels, [], [uuid7() for _ in range(21)], [])
    assert cf.unique_values([SEVERITY, KEY], {F1: 3, F2: " Sec-1 "}) == {F2: "sec-1"}


def test_view_of_a_task() -> None:
    topic, other = uuid7(), uuid7()
    gone = {**KEY, "id": uuid7(), "name": "Old", "archived": True}
    defined: dict[str, list[dict[str, Any]]] = {topic: [SEVERITY, PHASE, gone], other: [KEY]}
    stored = cf.Stored({F1: 11, F2: "SEC-1", "01930000-0000-7000-8000-000000000001": 1}, [])
    shown = cf.view(defined, topic, stored)
    assert [(row["name"], row["value"], row["fits"], row["other_topic"]) for row in shown] == [
        ("Severity", 11, False, False),
        ("Phase", None, True, False),
        ("ID", "SEC-1", True, True),
        (None, 1, False, True),
    ]
    assert cf.view(defined, None, cf.EMPTY) == []
    assert cf.view(defined, topic, cf.Stored({}, [], locked=True)) == [
        {"field_id": None, "name": None, "value": "locked", "locked": True}
    ]


def test_an_older_hub_refuses_the_new_kinds(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_account: Any, _event: Any) -> int:
        raise PlatformError("hub_refused", hub_error="kind_not_allowed", status=400)

    monkeypatch.setattr(cf, "post_event", refuse)
    with pytest.raises(PlatformError) as error:
        cf.posted(None, {})  # type: ignore[arg-type]
    assert error.value.to_json()["reason"] == "hub_outdated"
    assert "does not support this yet" in str(error.value.to_json()["next"])

    def other(_account: Any, _event: Any) -> int:
        raise PlatformError("hub_refused", hub_error="forbidden", status=403)

    monkeypatch.setattr(cf, "post_event", other)
    with pytest.raises(PlatformError) as error:
        cf.posted(None, {})  # type: ignore[arg-type]
    assert error.value.fields["hub_error"] == "forbidden"

    # reading: an older hub refuses the unknown kind in the query, which means none
    def unknown_kind(_account: Any, _scope: str, _query: Any) -> list[Any]:
        raise PlatformError("hub_refused", hub_error="request_invalid", status=400)

    monkeypatch.setattr(cf, "scope_events", unknown_kind)
    assert cf.new_kind_events(None, "s", {"kinds": cf.FIELDS_KIND}) == []  # type: ignore[arg-type]

    def failing(_account: Any, _scope: str, _query: Any) -> list[Any]:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(cf, "scope_events", failing)
    with pytest.raises(PlatformError) as error:
        cf.new_kind_events(None, "s", {"kinds": cf.FIELDS_KIND})  # type: ignore[arg-type]
    assert error.value.code == "hub_unreachable"


def test_labels_without_a_hub() -> None:
    events = [
        {"ref": L1, "body": {"name": "security", "color": "red"}},
        None,
        {"ref": L2, "locked": True},
        {"ref": L2, "body": {"name": "x", "color": "teal"}},
        {"ref": L2, "body": {"name": "a\nb"}},
        {"ref": L2, "body": {"name": "ops", "archived": True}},
    ]
    found = labels.newest_labels(events)
    assert found == {
        L1: {"name": "security", "color": "red", "archived": False},
        L2: {"name": "ops", "color": None, "archived": True},
    }
    assert labels.resolve(found, "SECURITY") == L1
    assert labels.resolve(found, L2) == L2
    _refused("label_archived", lambda: labels.resolve(found, "ops", offered=True))
    _refused("label_unknown", lambda: labels.resolve(found, "nope"))
    assert labels.named(found, [L1, "gone"]) == [
        {"label_id": L1, "name": "security", "color": "red", "archived": False},
        {"label_id": "gone", "name": None, "color": None, "archived": False},
    ]
    assert labels._checked_name(found, " Security ", L1) == "Security"
    _refused("label_taken", labels._checked_name, found, "OPS")
    _refused("label_invalid", labels._checked_name, found, "")
