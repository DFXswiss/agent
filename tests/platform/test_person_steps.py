"""The guard of the steps that ask for the person (KONZEPT E-107, ADR-4749 section 3).

A step of the hub that asks for a confirmation, a passkey or an approval of the person is open to the person's agent
with full access, or it is listed with the pull request that opens it. The source of the hub is read for every such
place (`tests/platform/hub/agents/person_steps.py`, `scan`) and the result is held equal to the inventory there, without
a database, so a new step of that kind fails here, in the light checks of its own pull request, until its author opened
it to the agent or gave it its row. A row whose place is gone fails too, so the inventory only ever says what the code
does.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import pytest

from agent_hub.agents import scope
from agent_hub.app import discovered_routers
from tests.platform.hub.agents import person_steps as steps

DECISION = steps.ROOT / "docs/platform/adr/4749-a-full-access-agent-is-never-restricted-compared-with-its-person.md"
STEP = re.compile(r"[A-D]\d{1,2}|sign-in|gate")
PULL = re.compile(r"#\d+")
TAKEN = (steps.OPEN, steps.OWN_FORM, steps.NOT_FULL, steps.SIGN_IN)
"""The states in which the agent with full access is not held back."""


@cache
def found() -> frozenset[tuple[str, str]]:
    return steps.scan()


@cache
def routes() -> frozenset[str]:
    """`METHOD /path` of every route the hub registers; a WebSocket route counts as its `GET`."""
    registered: set[str] = set()
    for _area, router in discovered_routers():
        for route in router.routes:
            path = str(getattr(route, "path", ""))
            registered |= {f"{method} {path}" for method in getattr(route, "methods", None) or {"GET"}}
    return frozenset(registered)


def test_every_place_that_asks_for_the_person_has_its_row() -> None:
    assert len(found()) > 30
    missing = steps.unlisted(found(), steps.listed())
    assert missing == [], f"{missing}: {steps.HOW_TO_LIST}"


def test_every_row_names_a_place_the_source_has() -> None:
    assert steps.unlisted(steps.listed(), found()) == []
    places = [place.where for place in steps.PLACES]
    assert len(places) == len(set(places))


SOURCES = {
    "a reason": 'def act():\n    raise HubError("forbidden", detail={"reason": "human_only"})\n',
    "a code": 'class Step:\n    def take(self):\n        return HubError("confirmation_required", detail={})\n',
    "a gesture": "async def confirm(body):\n    return recovery_code.verify_assertion(body.assertion)\n",
    "a ceremony": "def begin(pool):\n    return create_ceremony(pool, kind='approve')\n",
    "a caller": 'def act(principal):\n    if principal.kind == "agent":\n        raise HubError("forbidden")\n',
    "a browser": 'def act(principal):\n    if principal.kind != "session":\n        raise HubError("forbidden")\n',
}


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_a_new_place_without_a_row_is_found(tmp_path: Path, name: str) -> None:
    """Each way the source asks for the person today is found in a file the inventory does not know."""
    (tmp_path / "invented").mkdir()
    (tmp_path / "invented" / "routes.py").write_text(SOURCES[name], encoding="utf-8")
    new = steps.scan(tmp_path)
    assert len(new) == 1
    assert next(iter(new))[0].startswith("invented/routes.py::")
    assert len(steps.unlisted(found() | new, steps.listed())) == 1


def test_what_asks_for_nobody_is_no_place(tmp_path: Path) -> None:
    source = (
        "def act(principal):\n"
        '    if principal.kind == "device":\n'
        '        raise HubError("forbidden", detail={"reason": "archived"})\n'
        '    if principal.kind == "agent":\n'
        "        return None\n"
        '    raise HubError("not_found")\n'
    )
    (tmp_path / "routes.py").write_text(source, encoding="utf-8")
    assert steps.scan(tmp_path) == frozenset()


def test_every_name_that_could_ask_for_the_person_is_judged() -> None:
    """A code or a reason whose name speaks of the person, a passkey or a confirmation asks for the person, or the
    inventory says why it does not: a new one is found by its name."""
    judged = {*steps.PERSON_CODES, *steps.PERSON_REASONS, *steps.OTHER_NAMES}
    assert len(judged) == len(steps.PERSON_CODES) + len(steps.PERSON_REASONS) + len(steps.OTHER_NAMES)
    named = {name for name in steps.names() if steps.WORDS.search(name)}
    assert sorted(named - judged) == [], steps.HOW_TO_LIST
    assert sorted(judged - steps.names()) == []


def test_every_route_of_the_gate_has_its_row() -> None:
    """A route the request gate keeps from an agent names the pull request that opens it; one added in the code alone
    fails, and so does a row of a route the gate no longer keeps."""
    assert sorted(steps.gate_routes() - set(steps.GATE)) == [], steps.HOW_TO_LIST
    assert sorted(set(steps.GATE) - steps.gate_routes()) == []
    for route, gated in steps.GATE.items():
        assert gated.by in steps.OPENERS, route
        assert STEP.fullmatch(gated.step), route
        assert gated.person, route


def test_a_step_the_agent_proves_itself_names_who_gave_it_the_proof() -> None:
    proven = {f"{method} {path}" for method, path in scope.AGENT_PROVEN_STEPS}
    assert proven <= set(steps.GATE)
    assert {route for route, gated in steps.GATE.items() if gated.by == steps.PROVEN_BY} == proven


def test_no_open_step_is_kept_by_the_gate() -> None:
    """What the agent with full access takes (`scope.FULL_ACCESS_STEPS`) is no route of the gate, and a place in a
    state that does not hold the agent back names no route the gate keeps."""
    opened = {f"{method} {path}" for method, path in scope.FULL_ACCESS_STEPS}
    assert sorted(opened & steps.gate_routes()) == []
    for place in steps.PLACES:
        if place.state in (steps.OPEN, steps.SIGN_IN):
            assert sorted(set(place.routes) & steps.gate_routes()) == [], place.where


@pytest.mark.parametrize("place", steps.PLACES, ids=lambda place: place.where)
def test_a_place_is_open_or_names_the_pull_request_that_opens_it(place: steps.Place) -> None:
    assert place.signs
    assert place.person
    assert place.agent
    assert STEP.fullmatch(place.step)
    assert sorted(set(place.routes) - routes()) == []
    if place.state == steps.OPENS:
        assert PULL.fullmatch(place.by)
        assert place.by in steps.OPENERS
    elif place.state == steps.OPEN_WORK:
        # no confirmation and no passkey is asked for there, and the row has its written reason and what follows
        assert place.asks not in steps.FOR_THE_PERSON, steps.HOW_TO_LIST
        assert place.step in steps.WORK, "open work names its reason and what follows in WORK"
        assert re.search(rf"^- \*\*{place.step}, ", DECISION.read_text(encoding="utf-8"), re.MULTILINE)
    else:
        assert place.state in TAKEN
        assert place.by
        assert not PULL.fullmatch(place.by)


def test_what_only_the_person_can_give_always_names_its_pull_request() -> None:
    waiting = [place.where for place in steps.PLACES if place.state == steps.OPEN_WORK]
    asked = [place.where for place in steps.PLACES if place.asks in steps.FOR_THE_PERSON]
    assert sorted(set(waiting) & set(asked)) == [], steps.HOW_TO_LIST
    assert len(asked) > 20


def test_every_open_row_names_its_pull_request_or_its_reason() -> None:
    """A row beyond the hub's source names the pull request that opens it, or it is open work with a written reason and
    what follows, or a standing rule keeps it with the person and the row names that rule; a reason or a rule nothing
    refers to fails too."""
    decision = DECISION.read_text(encoding="utf-8")
    for row in steps.BEYOND:
        assert STEP.fullmatch(row.step), row
        assert re.search(rf"^- \*\*{row.step}, ", decision, re.MULTILINE), row
        assert row.what, row
        if row.by == steps.OPEN_WORK:
            assert row.step in steps.WORK, f"{row.step}: open work names its reason and what follows in WORK"
        elif row.by == steps.WITH_THE_PERSON:
            assert row.step in steps.KEPT, f"{row.step}: a step that stays with the person names its rule in KEPT"
        else:
            assert PULL.fullmatch(row.by), row
            assert row.by in steps.OPENERS, row
    waiting = {row.step for row in steps.BEYOND if row.by == steps.OPEN_WORK}
    waiting |= {place.step for place in steps.PLACES if place.state == steps.OPEN_WORK}
    assert sorted(set(steps.WORK) - waiting) == []
    for step, work in steps.WORK.items():
        assert len(work.reason.split()) > 3, step
        assert len(work.follows.split()) > 3, step
    assert sorted(set(steps.KEPT) - {row.step for row in steps.BEYOND if row.by == steps.WITH_THE_PERSON}) == []
    for step, rule in steps.KEPT.items():
        assert len(rule.split()) > 3, step
        assert not PULL.search(rule), step


def test_open_work_without_a_reason_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(steps, "WORK", {step: work for step, work in steps.WORK.items() if step != "D15"})
    with pytest.raises(AssertionError, match="D15: open work names its reason"):
        test_every_open_row_names_its_pull_request_or_its_reason()


def test_a_step_that_stays_with_the_person_without_its_rule_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(steps, "KEPT", {})
    with pytest.raises(AssertionError, match="D9: a step that stays with the person names its rule"):
        test_every_open_row_names_its_pull_request_or_its_reason()


def test_no_place_of_the_source_stays_with_the_person() -> None:
    """A step a rule keeps with the person is a row beyond the source: every place the scan finds is open, has its own
    form, or names what opens it."""
    assert [place.where for place in steps.PLACES if place.by == steps.WITH_THE_PERSON] == []


def test_every_pull_request_of_the_list_opens_a_row() -> None:
    named = {gated.by for gated in steps.GATE.values()}
    named |= {place.by for place in steps.PLACES if place.state == steps.OPENS}
    named |= {row.by for row in steps.BEYOND if PULL.fullmatch(row.by)}
    named |= {pull for work in steps.WORK.values() for pull in PULL.findall(work.reason + work.follows)}
    assert sorted(set(steps.OPENERS) - named) == []


def test_the_document_holds_the_inventory() -> None:
    text = steps.DOCUMENT.read_text(encoding="utf-8")
    assert steps.table(text, steps.PLACES_HEAD) == list(steps.place_rows())
    assert steps.table(text, steps.GATE_HEAD) == list(steps.gate_rows())
    assert steps.table(text, steps.BEYOND_HEAD) == list(steps.beyond_rows())
    assert steps.table(text, steps.WORK_HEAD) == list(steps.work_rows())
    assert steps.table(text, steps.KEPT_HEAD) == list(steps.kept_rows())
    for pull, group in steps.OPENERS.items():
        assert f"- {pull}: {group}" in text
