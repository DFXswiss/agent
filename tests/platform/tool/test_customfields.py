"""Custom fields and labels of the agent tool without a hub (ADR-455 sections 2 and 3): the checks of the definitions,
the newest definitions, values and labels from opened events, the typed parsing of `--field`, the view of `task show`
and the refusal of an older hub."""

from __future__ import annotations

import unicodedata
from types import SimpleNamespace
from typing import Any

import pytest

from agent_platform import customfields as cf
from agent_platform import labels, sessions
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.reader import Tail
from agent_runner.crypto.ids import uuid7

F1, F2, F3, O1, O2, O3, L1, L2 = (uuid7() for _ in range(8))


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
        (
            {
                "id": F1,
                "name": "X",
                "type": "multi",
                "options": [{"id": uuid7(), "label": f"O{n}"} for n in range(cf.OPTIONS_MAX + 1)],
            },
            "options_invalid",
        ),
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


def test_checked_field_takes_exactly_the_most_options() -> None:
    options = [{"id": uuid7(), "label": f"O{n}"} for n in range(cf.OPTIONS_MAX)]
    field = {"id": F1, "name": "X", "type": "multi", "options": options}
    assert len(cf.checked_field(field)["options"]) == cf.OPTIONS_MAX


def test_a_body_outside_the_contract_is_not_taken() -> None:
    """A key outside the contract or a flag that is no boolean: a writer building on such a body would drop or change
    it, so the reader takes it as not fitting (ADR-455 section 2, the web's readers alike)."""
    _refused("field_invalid", cf.checked_field, {**KEY, "color": "red"})
    _refused("field_invalid", cf.checked_field, {**KEY, "archived": "yes"})
    _refused("unique_invalid", cf.checked_field, {**KEY, "unique": 1})
    _refused("option_invalid", cf.checked_field, {**PHASE, "options": [{"id": O1, "label": "A", "x": 1}]})
    _refused("option_invalid", cf.checked_field, {**PHASE, "options": [{"id": O1, "label": "A", "archived": 1}]})
    archived = cf.checked_field({**PHASE, "options": [{"id": O1, "label": "A", "archived": True}]})
    assert archived["options"] == [{"id": O1, "label": "A", "archived": True}]
    assert cf.stored_definitions({"fields": [SEVERITY], "x": 1}) is None
    assert cf.stored_values({"values": {}, "labels": [], "x": 1}) is None
    assert labels.stored_label({"name": "Bug", "color": "red"}) == {"name": "Bug", "color": "red", "archived": False}
    assert labels.stored_label({"name": "Bug"}) == {"name": "Bug", "color": None, "archived": False}
    for body in (
        {"name": "Bug", "x": 1},
        {"name": "Bug", "archived": "no"},
        {"name": "Bug", "color": "teal"},
        {"name": "Bug", "color": None},
        {"name": 3},
    ):
        assert labels.stored_label(body) is None, body


def test_text_searches_compare_in_nfkc() -> None:
    """A custom text filter and the search of the dashboard (also a view's search, and an older view's title filter)
    compare as every title search does (ADR-455 section 2): NFKC, lower case, trimmed."""
    assert cf.matches_rule({"text": "ﬁx"}, "Fix the keys")
    wide = "".join(unicodedata.lookup(f"FULLWIDTH LATIN CAPITAL LETTER {letter}") for letter in "SEC")
    assert cf.matches_rule({"text": f" {wide} "}, "sec-001")
    assert not cf.matches_rule({"text": "fix"}, 3)
    assert sessions.search_text("Fix") in sessions.search_text("ﬁx the KEYS")
    assert sessions.search_text("fix") not in sessions.search_text("other")


def test_checked_definitions() -> None:
    assert cf.checked_definitions([SEVERITY, KEY]) == [SEVERITY, KEY]
    _refused("field_name_taken", cf.checked_definitions, [SEVERITY, {**KEY, "name": "severity"}])
    _refused("field_invalid", cf.checked_definitions, [SEVERITY, {**KEY, "id": F1}])
    _refused("fields_too_many", cf.checked_definitions, [{**KEY, "id": uuid7(), "name": f"F{n}"} for n in range(51)])

    # at most TOPIC_OPTIONS_MAX options in all fields of a topic (a writer's rule; a reader takes what the contract
    # allows)
    def choice(n: int, count: int) -> dict[str, Any]:
        options = [{"id": uuid7(), "label": f"O{item}"} for item in range(count)]
        return {"id": uuid7(), "name": f"C{n}", "type": "multi", "options": options}

    full = [choice(n, cf.OPTIONS_MAX) for n in range(cf.TOPIC_OPTIONS_MAX // cf.OPTIONS_MAX)]
    assert len(cf.checked_definitions(full)) == len(full)
    over = [*full, choice(len(full), 1)]
    _refused("options_too_many", cf.checked_definitions, over)
    assert len(cf.checked_definitions(over, strict=False)) == len(over)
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
    assert cf.stored_values({"values": {F1: 3}, "labels": [L1]}) == cf.Stored({F1: 3}, [L1])
    assert cf.stored_values({"values": {"x": 1}, "labels": []}) is None
    assert cf.stored_values({"values": {}, "labels": ["no"]}) is None
    assert cf.stored_values({"values": [], "labels": []}) is None
    assert cf.stored_values({"values": {}, "labels": []}) == cf.EMPTY
    # both keys are required (`body_task_fields`)
    assert cf.stored_values({"values": {}}) is None
    assert cf.stored_values({"labels": []}) is None
    # the value forms of the contract: integer, text (an option ID, a text, a date), option IDs, boolean
    every_form = {F1: 3, F2: "SEC-1", F3: [O1, O2], O1: True, O2: -(2**53 - 1)}
    assert cf.stored_values({"values": every_form, "labels": []}) == cf.Stored(every_form, [])
    most_options = [uuid7() for _ in range(cf.OPTIONS_MAX)]
    for right in ("x" * cf.TEXT_MAX, most_options):
        assert cf.stored_values({"values": {F1: right}, "labels": []}) == cf.Stored({F1: right}, [])
    too_long, too_many_options = "x" * (cf.TEXT_MAX + 1), [*most_options, uuid7()]
    for wrong in (2**53, 1.5, None, {"a": 1}, "", "a\nb", too_long, ["x"], too_many_options, [{"id": O1}]):
        assert cf.stored_values({"values": {F1: wrong}, "labels": []}) is None, wrong
    assert cf.stored_values({"values": {uuid7(): 1 for _ in range(cf.VALUES_MAX + 1)}, "labels": []}) is None
    assert cf.stored_values({"values": {}, "labels": [uuid7() for _ in range(cf.LABELS_MAX + 1)]}) is None
    # a malformed value never breaks the view or a filter
    assert cf.display({**PHASE, "type": "multi"}, [O1, 3]) == ["Analyse", 3]
    assert not cf.matches_rule({"options": [O1]}, [{"id": O1}])
    too_many = {uuid7(): 1 for _ in range(cf.VALUES_MAX + 1)}
    _refused("values_too_many", cf.write, None, ("o", "w", "t"), too_many, [])


TA, TB, TC, TD = (uuid7() for _ in range(4))
STORED_EVENTS: list[dict[str, Any]] = [
    {"scope_seq": 1, "task": TA, "body": {"values": {F1: 1}, "labels": []}},
    {"scope_seq": 2, "task": TB, "body": {"values": {F1: 2}, "labels": [L1]}},
    {"scope_seq": 3, "task": TA, "body": {"values": {F1: 3}, "labels": []}},
    {"scope_seq": 4, "task": TC, "locked": True},
    {"scope_seq": 5, "task": TB, "bad": True},  # does not verify
    {"scope_seq": 6, "task": TD, "body": {"values": {}}},  # does not fit
]


def _values_hub(monkeypatch: pytest.MonkeyPatch, reads: list[tuple[object, object]]) -> cf.Values:
    """`Values` over `STORED_EVENTS`, newest first a page of `VALUES_PAGE` at a time, as `reader.newest_events`."""

    def newest(_account: Any, _wg: str, query: dict[str, str], count: int, before: int | None = None) -> Tail:
        reads.append((query.get("task"), before))
        cursor = 10**9 if before is None else before
        matching = [e for e in STORED_EVENTS if e["scope_seq"] < cursor and query.get("task") in (None, e["task"])]
        page = matching[-count:]
        return Tail(page, page[0]["scope_seq"] if len(matching) > len(page) else None)

    monkeypatch.setattr(cf, "newest_events", newest)
    monkeypatch.setattr(cf, "open_item", lambda _a, _o, _s, item, ring: None if item.get("bad") else item)
    monkeypatch.setattr(cf, "VALUES_PAGE", 1)
    return cf.Values(SimpleNamespace(keys=lambda _org: {}), "org", "wg")  # type: ignore[arg-type]


def test_values_are_read_only_as_far_as_needed(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-086: a few tasks are read each on its own, newest first; more are read from the newest event of the
    workgroup back until every asked task has its newest one; beyond the bound the rest one by one. A newest one that
    does not fit makes the task locked-like (`INVALID`), never one of its older ones."""
    reads: list[tuple[object, object]] = []
    values = _values_hub(monkeypatch, reads)
    locked = cf.Stored({}, [], locked=True)
    assert values.of([TA, TB, TD]) == {TA: cf.Stored({F1: 3}, []), TB: locked, TD: cf.INVALID}
    # A: its newest at once; B: the newest does not verify - locked (as the web), never its older set
    assert reads == [(TA, None), (TB, None), (TD, None)]
    # a list reads in bulk: pages of the workgroup, never a request per task
    bulk_reads: list[tuple[object, object]] = []
    bulk = _values_hub(monkeypatch, bulk_reads)
    bulk.bulk = True
    assert bulk.of([TA]) == {TA: cf.Stored({F1: 3}, [])}
    assert {task for task, _before in bulk_reads} == {None}
    monkeypatch.setattr(cf, "PER_TASK", 1)
    scanned = _values_hub(monkeypatch, [])
    found = scanned.of([TA, TB, TC, "other"])
    assert found == {
        TA: cf.Stored({F1: 3}, []),
        TB: cf.Stored({F1: 2}, [L1]),
        TC: cf.Stored({}, [], True),
        "other": cf.EMPTY,
    }
    assert (scanned.done, scanned.read) == (True, 6)
    assert scanned.of(["later"]) == {"later": cf.EMPTY}  # read to the start already: nothing more to read
    assert scanned.read == 6
    # beyond the bound no cut-off: the tasks still needed are read one by one
    monkeypatch.setattr(cf, "READ_MAX", 2)
    bounded_reads: list[tuple[object, object]] = []
    bounded = _values_hub(monkeypatch, bounded_reads).of([TA, TB, "other"])
    assert bounded == {TA: cf.Stored({F1: 3}, []), TB: cf.Stored({F1: 2}, [L1]), "other": cf.EMPTY}
    assert bounded_reads[:2] == [(None, None), (None, 6)]
    assert [task for task, _before in bounded_reads[2:]] == [TA, TB, TB, "other"]

    def older(*_args: Any, **_kwargs: Any) -> Tail:
        raise PlatformError("hub_refused", hub_error="request_invalid", status=400)

    monkeypatch.setattr(cf, "newest_events", older)
    old = cf.Values(SimpleNamespace(keys=lambda _org: {}, before_write=False), "org", "wg")  # type: ignore[arg-type]
    assert old.of([TA]) == {TA: cf.EMPTY}
    assert old.of([TA, TB, TC]) == {TA: cf.EMPTY, TB: cf.EMPTY, TC: cf.EMPTY}
    # the re-read before a write: `hub_outdated`, never "no values" a write would build on
    writing = cf.Values(SimpleNamespace(keys=lambda _org: {}, before_write=True), "org", "wg")  # type: ignore[arg-type]
    _refused("hub_outdated", writing.of, [TA])

    def failing(*_args: Any, **_kwargs: Any) -> Tail:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(cf, "newest_events", failing)
    with pytest.raises(PlatformError):
        cf.Values(SimpleNamespace(keys=lambda _org: {}), "org", "wg").of([TA])  # type: ignore[arg-type]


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
    # one bound form in both clients (the web's `INTEGER_BOUND`): ASCII digits with an optional sign, nothing `int()`
    # takes beyond it
    for good, expected in (("12", 12), ("-5", -5), ("+7", 7)):
        assert cf.changed_field(SEVERITY, cf.FieldChange(min=good))["min"] == expected
    for bad in (" 12 ", "1_000", "\u0661\u0662", "\uff11\uff12", "1.0", "1e3", "0x10", "-", "12a"):
        _refused("field_range_invalid", cf.changed_field, SEVERITY, cf.FieldChange(min=bad))
        # `topic field add` takes its bounds in the same one form (never `int()` of argparse)
        _refused("field_range_invalid", cf.new_bound, bad)
    given_bounds: tuple[tuple[str | None, int | None], ...] = (("12", 12), ("-5", -5), ("+7", 7), (None, None))
    for text, bound in given_bounds:
        assert cf.new_bound(text) == bound
    _refused("field_range_invalid", cf.new_bound, "")  # nothing to remove on a new field
    given = SimpleNamespace(
        name="X", type="integer", min="1", max=" 12 ", option=None, unique=False, org="o", topic="t"
    )
    _refused("field_range_invalid", cf._add, None, given, None)  # before anything is read or written
    # a bound or the uniqueness of a field of another type: refused, also as a clearing (no unchanged event posted)
    _refused("field_range_invalid", cf.changed_field, KEY, cf.FieldChange(min=""))
    _refused("field_range_invalid", cf.changed_field, PHASE, cf.FieldChange(max="3"))
    _refused("unique_invalid", cf.changed_field, SEVERITY, cf.FieldChange(unique=False))
    assert "unique" not in cf.changed_field(KEY, cf.FieldChange(unique=False))
    _refused("option_invalid", cf.changed_field, PHASE, cf.FieldChange(rename_options=("no-equals",)))
    _refused("option_unknown", cf.changed_field, PHASE, cf.FieldChange(archive_options=("missing",)))


def test_parse_value_of_every_type() -> None:
    date = {"id": F1, "name": "Due", "type": "date"}
    flag = {"id": F1, "name": "Active", "type": "bool"}
    multi = {**PHASE, "type": "multi"}
    assert cf.parse_value(SEVERITY, " 7 ") == 7
    assert cf.parse_value(SEVERITY, "") is None
    assert cf.parse_value(KEY, " SEC-001 ") == "SEC-001"
    assert cf.parse_value(KEY, "x" * cf.TEXT_MAX) == "x" * cf.TEXT_MAX  # exactly the most; one more is refused below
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
        (KEY, "x" * (cf.TEXT_MAX + 1), "value_invalid"),
        ({**KEY, "archived": True}, "SEC-1", "field_archived"),
        (SEVERITY, "3.5", "value_invalid"),
    ):
        _refused(reason, cf.parse_value, field, text)
    # an archived field may be cleared (only a new value is refused); `;` alone clears a multiple choice
    assert cf.parse_value({**KEY, "archived": True}, " ") is None
    # an archived field keeps only the value the task holds: a text that does not parse, or another value, is refused
    _refused("field_archived", cf.parse_value, {**PHASE, "archived": True}, "Other", O1)
    _refused("field_archived", cf.parse_value, {**KEY, "archived": True}, "NEW", "OLD")
    assert cf.parse_value({**KEY, "archived": True}, " OLD ", "OLD") == "OLD"
    assert cf.parse_value({**multi, "archived": True}, ";") is None
    assert cf.parse_value(multi, " ; ") is None
    # a spreadsheet's 5.0 is the integer 5
    assert cf.parse_value(SEVERITY, "5.0") == 5
    assert cf.integer_of(" -3 ") == -3
    assert cf.integer_of("+7") == 7
    # the web's one form of an integer: ASCII digits with a sign, never Python's other forms
    for text in ("1_000", "1e3", "٣", "5.5", "", "--1", "0x10"):
        _refused("value_invalid", cf.integer_of, text)
    # an archived option the task holds stays a choice (as in the web's editor), but is never chosen anew
    _refused("option_archived", cf.parse_value, PHASE, "Fix")
    assert cf.parse_value(PHASE, "Fix", O2) == O2
    several = {**PHASE, "type": "multi"}
    assert cf.parse_value(several, "Analyse;Fix", [O2]) == [O1, O2]
    _refused("option_archived", cf.parse_value, several, "Fix", [O1])
    assert cf.assignment([PHASE], ["Phase=Fix"], {F3: O2}) == {F3: O2}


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
    changes = cf.assignment([SEVERITY, KEY, PHASE], ["severity=4", "Phase=", "ID=SEC-1", "Severity=5"])
    assert changes == {F1: 5, F3: None, F2: "SEC-1"}  # a field named twice: the last one counts
    assert cf.applied(current, changes) == {F1: 5, F2: "SEC-1"}
    # one rule of case in both clients (ADR-455 section 2): trimmed, `lower()`, never `casefold()`
    assert cf.folded(" STRASSE ") == "strasse" != cf.folded("straße")
    assert cf.unique_values([KEY], {F2: "straße"}) != cf.unique_values([KEY], {F2: "STRASSE"})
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
    assert [row["not_unique"] for row in shown] == [False] * 4
    assert [row["not_unique"] for row in cf.view(defined, None, stored, {F2})] == [False, True, False]
    # not checked: null for a unique field of the task's topic, false for the others
    unchecked = cf.view({topic: [SEVERITY, KEY]}, topic, cf.Stored({F2: "SEC-1"}, []), None)
    assert [(row["name"], row["not_unique"]) for row in unchecked] == [("Severity", False), ("ID", None)]
    assert cf.view(defined, None, cf.EMPTY) == []
    assert cf.view(defined, topic, cf.Stored({}, [], locked=True)) == [
        {"field_id": None, "name": None, "value": "locked", "locked": True}
    ]
    # an archived field of the topic is shown only while the task holds a value of it, marked archived
    held = cf.view(defined, topic, cf.Stored({gone["id"]: "OLD-1"}, []))
    assert [(row["name"], row["value"], row["archived"], row["other_topic"]) for row in held] == [
        ("Severity", None, False, False),
        ("Phase", None, False, False),
        ("Old", "OLD-1", True, False),
    ]


def _held(task: str, values: dict[str, Any]) -> tuple[str, dict[str, Any], cf.Stored]:
    return "wg", {"task_id": task}, cf.Stored(values, [])


def test_unique_texts_among_the_tasks_of_a_topic() -> None:
    tasks = [_held("a", {F2: "SEC-1"}), _held("b", {F2: " sec-1"}), _held("c", {F2: "SEC-2"}), _held("d", {})]
    assert cf.taken(tasks, [KEY], ("a", {F2: "SEC-1"})) == {F2}
    assert cf.taken(tasks, [KEY], ("c", {F2: "SEC-2"})) == set()
    assert cf.taken(tasks, [KEY], ("d", {})) == set()
    assert cf.duplicated(tasks, [KEY, SEVERITY]) == {"a", "b"}
    # another task's values cannot be opened: it may hold the text, so the check cannot be made
    locked = [*tasks, ("wg", {"task_id": "e"}, cf.Stored({}, [], locked=True))]
    _refused("unique_unchecked", cf.taken, locked, [KEY], ("c", {F2: "SEC-2"}))
    # the task's own locked values, or no unique text written, need no check
    assert cf.taken(locked, [KEY], ("e", {F2: "SEC-3"})) == set()
    assert cf.taken(locked, [KEY, SEVERITY], ("c", {F1: 3})) == set()


def test_check_unique_asks_only_for_a_unique_text(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def scan(_account: Any, _org: str, topic: str) -> list[Any]:
        asked.append(topic)
        return [_held("b", {F2: "sec-1"})]

    monkeypatch.setattr(cf, "topic_tasks", scan)
    # no unique text written: the hub is not asked, nothing is refused
    cf.check_unique(None, "org", "topic", [KEY, SEVERITY], ("a", {F1: 3}))  # type: ignore[arg-type]
    assert asked == []
    # a unique text no other task holds: asked once, accepted
    cf.check_unique(None, "org", "topic", [KEY], ("a", {F2: "SEC-2"}))  # type: ignore[arg-type]
    assert asked == ["topic"]
    _refused("unique_taken", cf.check_unique, None, "org", "topic", [KEY], ("a", {F2: "SEC-1"}))
    monkeypatch.setattr(cf, "topic_tasks", lambda *_args: [("wg", {"task_id": "b"}, cf.Stored({}, [], locked=True))])
    _refused("unique_unchecked", cf.check_unique, None, "org", "topic", [KEY], ("a", {F2: "SEC-2"}))


def test_filters_on_field_values() -> None:
    date = {"id": F3, "name": "Due", "type": "date"}
    flag = {"id": F3, "name": "Active", "type": "bool"}
    match = cf.matches_rule
    assert match({"min": 1, "max": 3}, 3)
    assert not match({"min": 4}, 3)
    assert not match({"max": 3}, "3")
    assert match({"from": "2026-01-01", "to": "2026-12-31"}, "2026-06-01")
    assert not match({"from": "2026-01-01"}, "2025-12-31")
    assert not match({"to": "2026-01-01"}, 3)
    assert match({"options": [O1]}, [O2, O1])
    assert not match({"options": [O1]}, None)
    assert match({"bool": "empty"}, None)
    assert not match({"bool": "empty"}, False)
    assert match({"bool": "no"}, False)
    assert match({"text": "SEC"}, "sec-001")
    assert not match({"text": "x"}, 3)
    assert match({"is": "sec-1"}, "SEC-1")
    assert not match({"is": "sec"}, "SEC-1")
    assert match({"absent": True}, None)
    assert not match({"absent": True}, 0)
    assert cf.field_named([SEVERITY, KEY], "severity")["id"] == F1
    _refused("field_unknown", cf.field_named, [SEVERITY], "Nope")
    _refused("field_ambiguous", cf.field_named, [SEVERITY, {**SEVERITY, "id": F3}], "Severity")
    assert cf.list_rules([SEVERITY, KEY, PHASE], ["Severity>=3", "severity<=5", "ID=sec-1", "Phase=Fix"]) == {
        F1: {"min": 3, "max": 5},
        F2: {"is": "sec-1"},
        F3: {"options": [O2]},
    }
    assert cf.list_rules([SEVERITY], ["Severity=4"]) == {F1: {"min": 4, "max": 4}}
    assert cf.list_rules([SEVERITY], ["Severity="]) == {F1: {"absent": True}}
    bounds = cf.list_rules([date], ["Due>=2026-01-01", "Due<=2026-02-01"])
    assert bounds == {F3: {"from": "2026-01-01", "to": "2026-02-01"}}
    assert cf.list_rules([date], ["Due=2026-01-01"]) == {F3: {"from": "2026-01-01", "to": "2026-01-01"}}
    assert cf.list_rules([flag], ["Active=ja"]) == {F3: {"bool": "yes"}}
    assert cf.list_rules([flag], ["Active=nein"]) == {F3: {"bool": "no"}}
    for given, fields_of, reason in (
        (["Severity"], [SEVERITY], "field_filter_invalid"),
        ([" =3"], [SEVERITY], "field_filter_invalid"),
        (["ID>=a"], [KEY], "field_filter_invalid"),
        (["Severity>="], [SEVERITY], "field_filter_invalid"),
        (["Severity=x"], [SEVERITY], "value_invalid"),
        (["Due=soon"], [date], "field_filter_invalid"),
        (["Active=maybe"], [flag], "field_filter_invalid"),
        (["Phase=Other"], [PHASE], "option_unknown"),
    ):
        _refused(reason, cf.list_rules, fields_of, given)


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
    reader = SimpleNamespace(before_write=False)
    assert cf.new_kind_events(reader, "s", {"kinds": cf.FIELDS_KIND}) == []  # type: ignore[arg-type]
    # the re-read right before a write never takes the refusal for "no data": the write would build on nothing
    writer = SimpleNamespace(before_write=True)
    with pytest.raises(PlatformError) as error:
        cf.new_kind_events(writer, "s", {"kinds": cf.FIELDS_KIND})  # type: ignore[arg-type]
    assert error.value.to_json()["reason"] == "hub_outdated"

    def unknown_values(*_args: Any) -> Any:
        raise PlatformError("hub_refused", hub_error="request_invalid", status=400)

    monkeypatch.setattr(cf, "newest_events", unknown_values)
    values = cf.Values.__new__(cf.Values)
    values.account = reader  # type: ignore[assignment]
    values.wg = "w"
    assert values._page({"kinds": cf.VALUES_KIND}, None).items == []
    values.account = writer  # type: ignore[assignment]
    with pytest.raises(PlatformError) as error:
        values._page({"kinds": cf.VALUES_KIND}, None)
    assert error.value.to_json()["reason"] == "hub_outdated"

    def failing(_account: Any, _scope: str, _query: Any) -> list[Any]:
        raise PlatformError("hub_unreachable")

    monkeypatch.setattr(cf, "scope_events", failing)
    with pytest.raises(PlatformError) as error:
        cf.new_kind_events(reader, "s", {"kinds": cf.FIELDS_KIND})  # type: ignore[arg-type]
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
    # the newest verified event of a label decides whether it may be changed
    assert labels.unusable(events) == set()
    assert labels.unusable([*events, {"ref": L1, "locked": True}, {"ref": L2, "body": {"name": ""}}]) == {L1, L2}


def test_a_locked_label_is_not_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    newest: list[dict[str, Any]] = [{"ref": L1, "body": {"name": "security"}}, {"ref": L1, "locked": True}]
    account = Account.__new__(Account)
    reads: list[bool] = []

    def opened(*_args: Any) -> list[dict[str, Any]]:
        reads.append(account.before_write)
        return newest

    monkeypatch.setattr(labels, "_opened", opened)
    _refused("label_locked", lambda: labels.label_edit(account, uuid7(), "security", color="red"))
    # create and edit read the labels again right before the write, past the command's read cache
    monkeypatch.setattr(labels, "_post", lambda *_args: {})
    labels.label_create(account, uuid7(), "ops")
    assert reads == [True, True]
    assert not account.before_write


# a definition another client wrote that the contract allows, but this tool's writer would refuse
LENIENT: list[dict[str, Any]] = [
    {"id": F1, "name": " ", "type": "integer", "min": 5, "max": 1},
    {"id": F2, "name": "Phase", "type": "single", "options": [{"id": O1, "label": "A"}, {"id": O1, "label": "a"}]},
    {"id": F3, "name": "phase", "type": "text"},
]


def test_the_reader_is_as_lenient_as_the_contract() -> None:
    _refused("field_name_invalid", cf.checked_definitions, LENIENT)
    assert cf.stored_definitions({"fields": LENIENT}) == LENIENT
    topic = uuid7()
    events = [{"ref": topic, "body": {"fields": [SEVERITY]}}, {"ref": topic, "body": {"fields": LENIENT}}]
    assert cf.newest_definitions(events) == {topic: LENIENT}


def test_a_writer_builds_on_the_newest_definitions(monkeypatch: pytest.MonkeyPatch) -> None:
    topic, other = uuid7(), uuid7()
    older = {"ref": topic, "body": {"fields": [SEVERITY]}}
    assert cf.latest_definitions([older, None, {"ref": other, "locked": True}]) == {topic: [SEVERITY], other: None}
    assert cf.latest_definitions([older, {"ref": topic, "body": {"fields": "x"}}]) == {topic: None}
    opened: list[Any] = [older]
    monkeypatch.setattr(cf, "_opened_definitions", lambda *_args: opened)
    assert cf.writable_definitions(None, "o", topic) == [SEVERITY]  # type: ignore[arg-type]
    assert cf.writable_definitions(None, "o", other) == []  # type: ignore[arg-type]
    opened.append({"ref": topic, "locked": True})
    _refused("definitions_locked", cf.writable_definitions, None, "o", topic)
    assert cf.definitions(None, "o") == {topic: [SEVERITY]}  # type: ignore[arg-type]


TOPIC = uuid7()


class DefinitionsClient:
    """A hub client answering the definitions of `TOPIC`, one answer per request that reaches it (the last one again
    for any further request)."""

    def __init__(self, reads: list[list[dict[str, Any]]]) -> None:
        self.reads, self.gets = reads, 0

    def call(self, _method: str, _path: str, _body: object | None = None) -> dict[str, Any]:
        self.gets += 1
        fields = self.reads[min(self.gets, len(self.reads)) - 1]
        return {"items": [{"ref": TOPIC, "body": {"fields": fields}}]}


def _definitions_hub(monkeypatch: pytest.MonkeyPatch, reads: list[list[dict[str, Any]]]) -> tuple[Any, list[Any]]:
    """A real `Account` (its read cache, `cached_reads` and `fresh_reads`) over `DefinitionsClient`; the posted
    bodies are recorded."""
    account: Any = object.__new__(Account)
    account._reads = None
    account.client = DefinitionsClient(reads)
    monkeypatch.setattr(account, "keys", lambda _org: None)
    monkeypatch.setattr(cf, "new_kind_events", lambda acct, _org, _query: acct.call("GET", "/definitions")["items"])
    monkeypatch.setattr(cf, "open_item", lambda *args, **_kwargs: args[3])
    posted: list[Any] = []
    monkeypatch.setattr(cf, "_topic_name", lambda *_args: "Security")
    monkeypatch.setattr(cf, "seal", lambda *args, **_kwargs: args[4])
    monkeypatch.setattr(cf, "posted", lambda _account, event: posted.append(event["fields"]))
    return account, posted


def test_a_change_of_definitions_keeps_a_concurrent_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """`topic field edit|add` read the newest definitions again right before writing - past the command's read cache,
    so the hub answers it - and apply only their own change to them, by IDs: a field or option another writer added
    in between stays."""
    org, topic = uuid7(), TOPIC
    concurrent = {**PHASE, "options": [*PHASE["options"], {"id": O3, "label": "Review"}]}
    account, posted = _definitions_hub(monkeypatch, [[SEVERITY, PHASE], [SEVERITY, concurrent, KEY]])
    change = cf.FieldChange(rename_options=("Analyse=Analysis",))
    with account.cached_reads():  # as the command runs (`Account.reading`)
        edited = cf.field_edit(account, org, topic, "Phase", change)
    assert account.client.gets == 2  # the re-read reached the hub
    assert [option["label"] for option in edited["field"]["options"]] == ["Analysis", "Fix", "Review"]
    renamed = [{"id": O1, "label": "Analysis"}, *concurrent["options"][1:]]
    assert posted == [[SEVERITY, {**concurrent, "options": renamed}, KEY]]
    # the field was removed in between (only by a broken writer): nothing is posted
    account, posted = _definitions_hub(monkeypatch, [[SEVERITY, PHASE], [SEVERITY]])
    with account.cached_reads():
        _refused("field_unknown", cf.field_edit, account, org, topic, "Phase", change)
    assert posted == []
    # a new field is added to the definitions read again
    account, posted = _definitions_hub(monkeypatch, [[SEVERITY, KEY]])
    added = cf.field_add(account, org, topic, cf.FieldSpec(name="Due", type="date"))
    assert [field["name"] for field in posted[0]] == ["Severity", "ID", "Due"]
    assert added["field"]["name"] == "Due"


def test_an_older_hub_refuses_the_writes_on_their_reread(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hub that refuses to read a kind of ADR-455 (`request_invalid`) on the re-read right before a write: `topic
    field add`, `task edit` (`write_fresh`) and `label create` are `hub_outdated` and post nothing - never a write on
    "no data"."""
    from agent_platform import tickets  # noqa: PLC0415 - only this test

    def older(*_args: Any, **_kwargs: Any) -> Any:
        raise PlatformError("hub_refused", hub_error="request_invalid", status=400)

    posts: list[Any] = []
    monkeypatch.setattr(cf, "scope_events", older)
    monkeypatch.setattr(cf, "newest_events", older)
    monkeypatch.setattr(cf, "_topic_name", lambda *_args: "Security")
    monkeypatch.setattr(cf, "posted", lambda _account, event: posts.append(event))
    monkeypatch.setattr(cf, "write", lambda *args: posts.append(args))
    monkeypatch.setattr(labels, "_post", lambda *args: posts.append(args))
    account = Account.__new__(Account)
    monkeypatch.setattr(account, "keys", lambda _org: {})
    org = uuid7()
    custom = SimpleNamespace(assigned={F1: 3}, added=[], removed=[])
    writes: list[Any] = [
        lambda: cf.field_add(account, org, TOPIC, cf.FieldSpec(name="Due", type="date")),
        lambda: tickets.write_fresh(account, (org, "wg", uuid7()), custom),  # type: ignore[arg-type]
        lambda: labels.label_create(account, org, "ops"),
    ]
    for write in writes:
        _refused("hub_outdated", write)
    assert posts == []
    assert not account.before_write


def test_unique_on_and_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """`topic field edit --unique|--not-unique`: only a text field may be unique (the web's switch)."""
    org, topic = uuid7(), TOPIC
    plain = {**KEY, "id": F3, "name": "Code"}
    del plain["unique"]
    account, _posted = _definitions_hub(monkeypatch, [[SEVERITY, plain]])
    on = cf.field_edit(account, org, topic, "Code", cf.FieldChange(unique=True))
    assert on["field"]["unique"] is True
    account, posted = _definitions_hub(monkeypatch, [[SEVERITY, KEY]])
    off = cf.field_edit(account, org, topic, "ID", cf.FieldChange(unique=False))
    assert "unique" not in off["field"]
    assert posted == [[SEVERITY, {key: value for key, value in KEY.items() if key != "unique"}]]
    account, posted = _definitions_hub(monkeypatch, [[SEVERITY, KEY]])
    _refused("unique_invalid", cf.field_edit, account, org, topic, "Severity", cf.FieldChange(unique=True))
    assert posted == []


def test_the_definitions_are_read_in_the_organization(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Any] = []

    def events(_account: Any, _org: str, query: Any) -> list[Any]:
        asked.append(query)
        return ["item"]

    monkeypatch.setattr(cf, "new_kind_events", events)
    monkeypatch.setattr(cf, "open_item", lambda *_args, **_kwargs: {"ref": "t", "body": {"fields": []}})
    account = SimpleNamespace(keys=lambda _org: "ring")
    assert cf._opened_definitions(account, "o", "t") == [{"ref": "t", "body": {"fields": []}}]  # type: ignore[arg-type]
    cf._opened_definitions(account, "o", None)  # type: ignore[arg-type]
    assert asked == [{"kinds": cf.FIELDS_KIND, "ref": "t"}, {"kinds": cf.FIELDS_KIND}]
