"""The saved filters of the query language with the agent tool on the real hub (ADR-906 section 6; work package
WM-10): `task filter ...` and `task search --filter`, the filters other clients wrote, the checks of what the tool reads
back, and the commands with the hub's switch off. A file of its own beside `test_query_realhub.py`, whose scene and
helpers it shares: together they held more measured seconds than one part of the job `realhub` may
(`REALHUB_SECONDS` of `scripts/affected_tests.py`)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from random import Random
from typing import Any

import pytest

from agent_hub import features
from agent_platform import sessions, tasksearch
from agent_platform.account import Account
from agent_platform.customfields import posted
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.eventio import seal
from agent_platform.state import Home
from agent_runner.crypto.log.state import ORG
from tests.platform import feature_switches
from tests.platform.hub.conftest import HubDatabase

from .support import Person, RealHub, real_hub, run_ok
from .test_query_realhub import _capture, _invite, _refused, _scene, _search, _setup, _titles

DEEP_FILTER = "0193a000-0000-7000-8000-000000000305"
OFF = {
    "ok": False,
    "error": "hub_refused",
    "reason": "work_management_off",
    "next": NEXT_FOR_REASON[("hub_refused", "work_management_off")],
}


@pytest.fixture
def real_off(migrated_db: HubDatabase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[RealHub]:
    """The real hub with every feature off, work management included (`feature_switches.all_off`, whatever the shipped
    file says)."""
    monkeypatch.setattr(features, "switches", feature_switches.all_off)
    with real_hub(migrated_db, tmp_path) as served:
        yield served


def test_saved_filters(real: RealHub) -> None:
    ada, org, wg, _tasks = _scene(real)
    bob = _invite(real, ada, org, wg, "Bob")
    query = "assignee = currentUser() AND status != completed ORDER BY priority DESC"
    saved = run_ok(ada.tool, "task", "filter", "save", "--org", org, "--name", " My open tasks ", "--query", query)
    ref = saved["filter_id"]
    assert (saved["name"], saved["shared"], saved["query"]) == ("My open tasks", False, query)
    assert run_ok(ada.tool, "task", "filter", "list", "--org", org)["filters"] == [
        {
            "filter_id": ref,
            "name": "My open tasks",
            "shared": False,
            "query": query,
            "owner_id": saved_owner(ada),
            "mine": True,
        }
    ]
    # private: listed for its owner only; shared: for every member, who runs it with their own "me"
    assert run_ok(bob.tool, "task", "filter", "list", "--org", org)["filters"] == []
    assert _refused(bob, "task", "search", "--org", org, "--filter", "My open tasks")["reason"] == "filter_unknown"
    shared = run_ok(ada.tool, "task", "filter", "share", "--org", org, "--filter", "my OPEN tasks")
    assert shared["shared"] is True
    listed = run_ok(bob.tool, "task", "filter", "list", "--org", org)["filters"]
    assert [(row["name"], row["mine"]) for row in listed] == [("My open tasks", False)]
    assert len(run_ok(ada.tool, "task", "search", "--org", org, "--filter", ref)["tasks"]) == 2
    assert run_ok(bob.tool, "task", "search", "--wg", wg, "--filter", "My open tasks")["tasks"] == []
    # only the owner changes it
    for argv in (("rename", "--name", "Mine"), ("share", "--private"), ("delete",)):
        refused = _refused(bob, "task", "filter", argv[0], "--org", org, "--filter", ref, *argv[1:])
        assert refused["reason"] == "filter_not_owned"
    # a new version keeps its query when none is given and stays shared;
    # a name of another of one's own filters is taken (any case)
    again = run_ok(ada.tool, "task", "filter", "save", "--org", org, "--name", "My open tasks", "--filter", ref)
    assert (again["filter_id"], again["query"], again["shared"]) == (ref, query, True)
    changed = run_ok(
        ada.tool,
        "task",
        "filter",
        "save",
        "--org",
        org,
        "--name",
        "Urgent",
        "--filter",
        ref,
        "--query",
        "priority = urgent",
    )
    assert (changed["name"], changed["query"]) == ("Urgent", "priority = urgent")
    second = run_ok(ada.tool, "task", "filter", "save", "--org", org, "--name", "Second", "--query", "", "--shared")
    taken_names: tuple[tuple[str, ...], ...] = (
        ("save", "--name", "urgent", "--query", "status = todo"),
        ("rename", "--filter", str(second["filter_id"]), "--name", "URGENT"),
    )
    for taking in taken_names:
        taken = _refused(ada, "task", "filter", taking[0], "--org", org, *taking[1:])
        assert taken["reason"] == "filter_name_taken"
        assert taken["next"] == NEXT_FOR_REASON[("invalid_argument", "filter_name_taken")]
    renamed = run_ok(ada.tool, "task", "filter", "rename", "--org", org, "--filter", "Second", "--name", "second")
    assert renamed["name"] == "second"  # a change of case only is the same name
    assert (
        run_ok(ada.tool, "task", "filter", "rename", "--org", org, "--filter", "second", "--name", "Third")["name"]
        == "Third"
    )
    private = run_ok(ada.tool, "task", "filter", "share", "--org", org, "--filter", "Third", "--private")
    assert private["shared"] is False
    # Bob's own filter of the same name as a shared one of Ada: his own wins for him
    run_ok(bob.tool, "task", "filter", "save", "--org", org, "--name", "urgent", "--query", "priority = high")
    assert run_ok(bob.tool, "task", "search", "--org", org, "--filter", "URGENT")["query"] == "priority = high"
    # refusals of a save: no query for a new filter, a text that is no query, a name out of form
    assert _refused(ada, "task", "filter", "save", "--org", org, "--name", "New")["reason"] == "query_missing"
    no_query = _refused(ada, "task", "filter", "save", "--org", org, "--name", "New", "--query", "status = nope")
    assert (no_query["reason"], no_query["problem"]) == ("query_invalid", "value_unknown")
    for name in ("", "x" * 101):
        assert (
            _refused(ada, "task", "filter", "save", "--org", org, "--name", name, "--query", "")["reason"]
            == "filter_name_invalid"
        )
        assert (
            _refused(ada, "task", "filter", "rename", "--org", org, "--filter", ref, "--name", name)["reason"]
            == "filter_name_invalid"
        )
    # removed from the lists by a mark in a new version; nothing is deleted at the hub (KONZEPT E-66)
    before = _stored(real, org)
    deleted = run_ok(ada.tool, "task", "filter", "delete", "--org", org, "--filter", "Urgent")
    assert (deleted["org_id"], deleted["filter_id"], deleted["deleted"]) == (org, ref, True)
    assert [row["name"] for row in run_ok(ada.tool, "task", "filter", "list", "--org", org)["filters"]] == ["Third"]
    assert [row["name"] for row in run_ok(bob.tool, "task", "filter", "list", "--org", org)["filters"]] == ["urgent"]
    assert _refused(ada, "task", "search", "--org", org, "--filter", ref)["reason"] == "filter_unknown"
    assert _stored(real, org) == before + 1


def saved_owner(who: Person) -> str:
    """The author of a person's events: its agent (it signs with its own key, ADR-082)."""
    return who.agent_id


def _stored(real: RealHub, org: str) -> int:
    with real.harness.pool.connection() as connection:
        found = connection.execute(
            "SELECT count(*) FROM hub.event WHERE kind = 'filter.profile' AND scope_id = %s", (org,)
        ).fetchone()
    assert found is not None
    return int(found[0])


def test_a_filter_that_does_not_fit_is_never_overwritten(real: RealHub) -> None:
    """The owner's newest event of a filter does not fit the contract (a newer client's form): the filter is shown
    as it was and refused for a change (`filter_locked`); an event of another member on its `ref` is ignored."""
    ada, org, wg, _tasks = _scene(real)
    bob = _invite(real, ada, org, wg, "Bob")
    saved = run_ok(
        ada.tool, "task", "filter", "save", "--org", org, "--name", "Kept", "--query", "status = todo", "--shared"
    )
    ref = saved["filter_id"]

    def post(who: Person, body: dict[str, Any], filter_id: str = ref) -> None:
        account = Account.open(Home.from_env(who.tool.env))
        try:
            posted(account, seal(account, org, (ORG, org), tasksearch.FILTER_KIND, body, ref=filter_id))
        finally:
            account.close()

    post(bob, {"name": "Hijacked", "shared": True, "query": ""})  # not the owner: ignored
    assert [row["name"] for row in run_ok(bob.tool, "task", "filter", "list", "--org", org)["filters"]] == ["Kept"]
    post(ada, {"name": "Kept", "shared": True, "query": "status = todo", "tree": {}})  # a key outside the contract
    listed = run_ok(ada.tool, "task", "filter", "list", "--org", org)["filters"]
    assert [(row["name"], row["query"]) for row in listed] == [("Kept", "status = todo")]
    assert (
        _refused(ada, "task", "filter", "rename", "--org", org, "--filter", ref, "--name", "New")["reason"]
        == "filter_locked"
    )
    assert len(run_ok(ada.tool, "task", "search", "--org", org, "--filter", "Kept")["tasks"]) == 4
    # a filter whose only event never fitted is no filter
    post(ada, {"name": 7}, "0193a000-0000-7000-8000-000000000301")
    assert len(run_ok(ada.tool, "task", "filter", "list", "--org", org)["filters"]) == 1
    # a stored filter that fits the contract but holds no query (another client wrote it, or a member by hand): it
    # is listed as it is, and a search with it ends with the parser's own refusal - never with a failure of the tool
    post(ada, {"name": "Cut", "shared": False, "query": "status IN"}, "0193a000-0000-7000-8000-000000000302")
    post(ada, {"name": "Odd", "shared": False, "query": "nosuch = 1"}, "0193a000-0000-7000-8000-000000000303")
    assert len(run_ok(ada.tool, "task", "filter", "list", "--org", org)["filters"]) == 3
    cut = _refused(ada, "task", "search", "--org", org, "--filter", "Cut")
    assert (cut["reason"], cut["problem"], cut["position"]) == ("query_invalid", "end", 9)
    odd = _refused(ada, "task", "search", "--org", org, "--filter", "Odd")
    assert (odd["reason"], odd["problem"], odd["field"]) == ("query_invalid", "field_unknown", "nosuch")
    typed = _refused(ada, "task", "search", "--org", org, "--query", "status IN")
    assert (typed["reason"], typed["problem"], typed["position"]) == ("query_invalid", "end", 9)
    saved_cut = _refused(ada, "task", "filter", "save", "--org", org, "--name", "New", "--query", "status NOT IN")
    assert (saved_cut["reason"], saved_cut["problem"], saved_cut["position"]) == ("query_invalid", "end", 13)
    # an instant that is no instant of the calendar, or one outside the years the hub takes, is refused by the
    # resolver - in a client part (where the evaluator would compute with it), in a hub part (which the hub would
    # refuse), when a filter is saved, and when a stored filter holds it
    for instant in ("2026-02-31T00:00:00.000Z", "9999-12-31T23:59:59.999Z", "1899-12-31T23:59:59.999Z"):
        for query in (f'title ~ zz OR created > "{instant}"', f'created > "{instant}"', f'NOT closed = "{instant}"'):
            typed = _refused(ada, "task", "search", "--org", org, "--query", query)
            assert (typed["reason"], typed["problem"]) == ("query_invalid", "value"), query
            assert typed["field"] in ("created", "closed")
            kept = _refused(ada, "task", "filter", "save", "--org", org, "--name", "Never", "--query", query)
            assert (kept["reason"], kept["problem"]) == ("query_invalid", "value"), query
    stored = 'title ~ zz OR created > "2026-02-31T00:00:00.000Z"'
    post(ada, {"name": "NoDay", "shared": False, "query": stored}, "0193a000-0000-7000-8000-000000000304")
    held = _refused(ada, "task", "search", "--org", org, "--filter", "NoDay")
    assert (held["reason"], held["problem"], held["field"]) == ("query_invalid", "value", "created")
    edge = run_ok(ada.tool, "task", "search", "--org", org, "--query", 'created <= "2999-12-31T23:59:59.999Z"')
    assert len(edge["tasks"]) == 5
    # a zone is `UTC` or a region's name: never the zone of the machine the hub runs on
    for zone in ("localtime", "posixrules", "Factory", "posix/Europe/Zurich", "US/Pacific", "Europe"):
        refused = _refused(ada, "task", "search", "--org", org, "--query", "status = todo", "--tz", zone)
        assert refused["reason"] == "tz_invalid", zone
    assert run_ok(ada.tool, "task", "search", "--org", org, "--query", "status = todo", "--tz", "Etc/GMT+12")["tz"] == (
        "Etc/GMT+12"
    )


def _post(who: Person, org: str, body: dict[str, Any], filter_id: str) -> None:
    """A `filter.profile` event as another client would write it: any body, sealed and posted."""
    account = Account.open(Home.from_env(who.tool.env))
    try:
        posted(account, seal(account, org, (ORG, org), tasksearch.FILTER_KIND, body, ref=filter_id))
    finally:
        account.close()


def test_a_name_names_ones_own_filter_before_a_shared_one(real: RealHub) -> None:
    """`--filter <name>`: the user's own filter of a name wins over a shared one of another member; a name that only
    shared filters of others have, and several of them, names none - the refusal names their IDs, and each is run
    by its ID."""
    ada, org, wg, _tasks = _scene(real)
    bob = _invite(real, ada, org, wg, "Bob")
    hers = run_ok(
        ada.tool, "task", "filter", "save", "--org", org, "--name", "Urgent", "--query", "priority = urgent", "--shared"
    )
    ref = hers["filter_id"]
    own = run_ok(bob.tool, "task", "filter", "save", "--org", org, "--name", "urgent", "--query", "priority = high")
    assert run_ok(bob.tool, "task", "search", "--org", org, "--filter", "URGENT")["query"] == "priority = high"
    assert run_ok(ada.tool, "task", "search", "--org", org, "--filter", "URGENT")["query"] == "priority = urgent"
    assert run_ok(bob.tool, "task", "search", "--org", org, "--filter", ref)["query"] == "priority = urgent"
    # the owner's commands name the own one as well: Bob renames his, not hers
    assert (
        run_ok(bob.tool, "task", "filter", "share", "--org", org, "--filter", "urgent")["filter_id"] == own["filter_id"]
    )
    cid = _invite(real, ada, org, wg, "Cid")
    ambiguous = _refused(cid, "task", "search", "--org", org, "--filter", "urgent")
    assert (ambiguous["reason"], ambiguous["filters"]) == ("filter_ambiguous", sorted([ref, own["filter_id"]]))
    assert ambiguous["next"] == NEXT_FOR_REASON[("invalid_argument", "filter_ambiguous")]
    assert run_ok(cid.tool, "task", "search", "--org", org, "--filter", own["filter_id"])["query"] == "priority = high"
    assert run_ok(ada.tool, "task", "search", "--org", org, "--filter", "urgent")["query"] == "priority = urgent"
    assert _refused(cid, "task", "search", "--org", org, "--filter", "nope")["reason"] == "filter_unknown"
    # one's own two of a name cannot be saved, but another client can write them: then the name names none either
    _post(cid, org, {"name": "Twin", "shared": False, "query": ""}, "0193a000-0000-7000-8000-000000000311")
    _post(cid, org, {"name": "twin", "shared": False, "query": ""}, "0193a000-0000-7000-8000-000000000312")
    twins = _refused(cid, "task", "search", "--org", org, "--filter", "TWIN")
    assert (twins["reason"], len(twins["filters"])) == ("filter_ambiguous", 2)
    # a text of the form of an ID is looked up as an ID only: a filter named after an ID is not run by that text
    ghost = "0193a000-0000-7000-8000-000000000399"
    named = run_ok(
        bob.tool, "task", "filter", "save", "--org", org, "--name", ghost, "--query", "priority = low", "--shared"
    )
    for text in (ghost, ghost.upper(), f" {ghost} "):
        assert _refused(ada, "task", "search", "--org", org, "--filter", text)["reason"] == "filter_unknown"
    assert run_ok(ada.tool, "task", "search", "--org", org, "--filter", named["filter_id"])["query"] == "priority = low"
    assert run_ok(ada.tool, "task", "search", "--org", org, "--filter", ref.upper())["query"] == "priority = urgent"


def test_a_text_of_the_form_of_an_id_names_a_filter_by_its_id_only() -> None:
    """`find_filter`: an ID is looked up among the IDs and nowhere else - also when a listed filter, the user's own
    or a shared one, carries that ID as its name; every other text is a name."""
    first, second, ghost = (f"0193a000-0000-7000-8000-00000000039{digit}" for digit in "123")
    found = {
        first: {"name": second, "mine": False},  # named after the ID of the second filter
        second: {"name": "Mine", "mine": True},
        "0193a000-0000-7000-8000-000000000394": {"name": ghost, "mine": True},  # named after an ID of no filter
    }
    assert tasksearch.find_filter(found, first) == first
    assert tasksearch.find_filter(found, second) == second  # the ID, not the filter that carries it as its name
    assert tasksearch.find_filter(found, second.upper()) == second
    assert tasksearch.find_filter(found, "mine") == second
    for text in (ghost, ghost.upper(), f"\t{ghost} "):
        with pytest.raises(PlatformError) as refused:
            tasksearch.find_filter(found, text)
        assert refused.value.fields["reason"] == "filter_unknown"
    # a text that is no ID stays a name, also one that only looks like the start of one
    assert tasksearch.find_filter({first: {"name": ghost[:-1], "mine": True}}, ghost[:-1]) == first


def test_a_text_nested_deeper_than_the_language_is_refused_wherever_it_comes_from(real: RealHub) -> None:
    """Functions in functions and brackets beyond the bounds of the language: the parser's refusal at the place
    where the bound is passed - typed, saved, and in a shared filter another member wrote, for every member who
    runs it. Never a failure of the tool."""
    ada, org, wg, _tasks = _scene(real)
    bob = _invite(real, ada, org, wg, "Bob")
    for deep, position in (("status = " + "f(" * 400 + ")" * 400, 13), ("(" * 4000, 8), ("a IN f(g(h()))", 9)):
        typed = _refused(ada, "task", "search", "--org", org, "--query", deep)
        assert (typed["reason"], typed["problem"], typed["position"]) == ("query_invalid", "too_deep", position)
        kept = _refused(ada, "task", "filter", "save", "--org", org, "--name", "Never", "--query", deep)
        assert (kept["reason"], kept["problem"], kept["position"]) == ("query_invalid", "too_deep", position)
    _post(bob, org, {"name": "Deep", "shared": True, "query": "status = " + "f(" * 400 + ")" * 400}, DEEP_FILTER)
    assert "Deep" in [row["name"] for row in run_ok(ada.tool, "task", "filter", "list", "--org", org)["filters"]]
    for who in (ada, bob):
        held = _refused(who, "task", "search", "--org", org, "--filter", "Deep")
        assert (held["reason"], held["problem"], held["position"]) == ("query_invalid", "too_deep", 13)
    # the grammar's own forms that the parser did not take before: a bare name of a custom field
    assert _titles(_search(ada, org, "cf[Phase] = Fix")) == ["Rotate the keys"]
    assert _titles(_search(ada, org, 'cf[score] >= 3 ORDER BY cf["Score"] DESC')) == [
        "Rotate the keys",
        "Fix the login",
    ]


def test_a_stored_filter_fits_the_contract_or_is_none() -> None:
    good = {"name": "A", "shared": False, "query": "status = todo"}
    assert tasksearch.stored_filter(good) == {**good, "deleted": False}
    assert tasksearch.stored_filter({**good, "deleted": True})["deleted"] is True  # type: ignore[index]
    for body in (
        {**good, "extra": 1},
        {**good, "name": "two\nlines"},
        {**good, "name": 7},
        {**good, "shared": "yes"},
        {**good, "query": 7},
        {**good, "query": "x" * 4001},
        {**good, "deleted": 1},
        {"name": "A", "shared": False},
    ):
        assert tasksearch.stored_filter(body) is None, body
    # half of a surrogate pair (a JSON escape of a stored body can hold one) is no text a filter could be sealed with
    assert tasksearch.stored_filter({**good, "name": "A\ud800"}) is None
    assert tasksearch.stored_filter({**good, "query": 'title ~ "\udc00"'}) is None
    with pytest.raises(PlatformError) as refused_name:
        tasksearch._checked_name("A\ud800")
    assert refused_name.value.fields.get("reason") == "filter_name_invalid"
    assert tasksearch._checked_name(" A\U0001f600 ") == "A\U0001f600"
    events = [
        None,
        {"ref": "r", "author": "a", "body": good},
        {"ref": "r", "author": "b", "body": {**good, "name": "B"}},
        {"ref": "r", "author": "a", "locked": True},
    ]
    found = tasksearch.newest_filters(events, lambda author, owner: author == owner)
    assert found == {"r": {"owner_id": "a", **good, "deleted": False, "locked": True}}


FUZZ_BODY: tuple[Any, ...] = (
    None, True, False, 0, 7, 2.5, "", "A", "status = todo", "two\nlines", "x" * 101, "x" * 4001, [], {}, ["A"],
    {"a": 1},
)  # fmt: skip


def test_a_stored_filter_of_any_shape_is_a_filter_or_none() -> None:
    """A deterministic fuzz of what the tool reads back from a sealed `filter.profile` - written by another client
    version or by a member by hand, and never seen by the hub: bodies of any JSON shape. Each is a filter of exactly
    the contract's form or none, and the list of the newest filters is built from any of them without a failure."""
    random = Random(906)
    events: list[dict[str, Any] | None] = [None]
    fitting = 0
    for _round in range(4000):
        keys = random.sample(("name", "shared", "query", "deleted", "extra", ""), random.randint(0, 5))
        body: Any = {key: random.choice(FUZZ_BODY) for key in keys}
        if random.random() < 0.3:
            body = {"name": "A", "shared": random.choice((True, False)), "query": "status = todo", **body}
        if random.random() < 0.05:
            body = random.choice(FUZZ_BODY)
        found = tasksearch.stored_filter(body) if isinstance(body, dict) else None
        if found is not None:
            assert set(found) == {"name", "shared", "query", "deleted"}
            assert tasksearch.NAME_RE.fullmatch(found["name"]) is not None
            assert (type(found["shared"]), type(found["deleted"])) == (bool, bool)
            assert len(found["query"]) <= tasksearch.QUERY_MAX
            fitting += 1
        events.append({"ref": f"r{random.randint(0, 40)}", "author": random.choice("ab"), "body": body})
    assert 100 < fitting < 3000
    newest = tasksearch.newest_filters(events, lambda author, owner: author == owner)
    assert newest
    assert all(set(entry) == {"owner_id", "name", "shared", "query", "deleted", "locked"} for entry in newest.values())


def test_rows_of_another_shape_are_not_taken() -> None:
    """The rows the tool reads for a search are checked before they are compared: a hub value of another kind than
    its field (a hub of another version) ends the search with `response_invalid`; a missing field is no value; an
    answer without a list of tasks is refused; a cursor that is no text ends the reading, and a cursor of any text
    is handed back at most `OVERVIEW_PAGES` times."""

    class Hub:
        def __init__(self, *answers: dict[str, Any]) -> None:
            self.answers = list(answers)
            self.asked: list[str] = []

        def call(self, _method: str, path: str) -> dict[str, Any]:
            self.asked.append(path)
            return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    def rows(hub: Hub) -> tuple[list[dict[str, Any]], sessions.Reading]:
        reading = sessions.Reading()
        return tasksearch._wg_rows(hub, "w", {"tz": "UTC"}, None, reading), reading  # type: ignore[arg-type]

    good = {"task_id": "t", "wg_id": "w", "number": 1, "created_at": "2026-11-21T12:00:00.000Z", "status": "todo"}
    found, reading = rows(Hub({"tasks": [good, {"wg_id": "w"}, {"wg_id": "other", "number": "x"}, "no row", 5]}))
    assert (found, reading.read, reading.complete) == ([good, {"wg_id": "w"}], 2, True)
    for odd in (
        {**good, "number": "1"},
        {**good, "created_at": 1795262400},
        {**good, "created_at": "yesterday"},
        {**good, "status": ["todo"]},
        {**good, "attention": {"overview": 7}},
    ):
        with pytest.raises(PlatformError) as refused:
            rows(Hub({"tasks": [good, odd]}))
        assert (refused.value.code, refused.value.fields.get("reason")) == ("hub_refused", "response_invalid"), odd
    for answer in ({}, {"tasks": None}, {"tasks": {"0": good}}, {"tasks": "rows"}):
        with pytest.raises(PlatformError) as refused:
            rows(Hub(answer))
        assert refused.value.fields.get("reason") == "response_invalid"
    for following in (None, 5, ["c"], {"c": 1}, True):
        hub = Hub({"tasks": [good], "next_before": following})
        assert (len(rows(hub)[0]), len(hub.asked)) == (1, 1)
    endless = Hub({"tasks": [good], "next_before": "any text \x00"})
    found, reading = rows(endless)
    assert (len(found), len(endless.asked), reading.complete) == (sessions.OVERVIEW_PAGES,) * 2 + (False,)
    assert "before=any+text+%00" in endless.asked[1]


def test_switched_off_the_commands_end_with_the_sentence(real_off: RealHub) -> None:
    """Off: every command of the query language ends with the one refusal before any request to the feature - no
    query is sent, no filter read or written (ADR-906 section 11)."""
    ada, org, wg = _setup(real_off)
    _capture(ada, wg, "A task")
    for argv in (
        ("search", "--org", org, "--query", "status = todo"),
        ("search", "--wg", wg, "--filter", "Mine"),
        ("filter", "save", "--org", org, "--name", "Mine", "--query", ""),
        ("filter", "list", "--org", org),
        ("filter", "rename", "--org", org, "--filter", "Mine", "--name", "New"),
        ("filter", "share", "--org", org, "--filter", "Mine"),
        ("filter", "delete", "--org", org, "--filter", "Mine"),
    ):
        assert ada.tool.run("task", *argv) == (1, OFF), argv
    assert _stored(real_off, org) == 0
    # the commands that exist go on as before
    assert [row["title"] for row in run_ok(ada.tool, "task", "list", "--wg", wg)["tasks"]] == ["A task"]
