"""The query language with the agent tool on the real hub (ADR-906 section 6; work package WM-10): `task search` -
the hub part as the filter `query` of the task list and the counters, the client part over the rows the hub answers,
the time zone, the order, the grouped count, the refusals - and the saved filters `task filter …`, with the hub's
switch on and off. The tool and the API answer the same tasks for the same tree (KONZEPT E-04, E-26)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from random import Random
from typing import Any
from urllib.parse import urlencode

import pytest

from agent_hub import features
from agent_hub.tasks import days as hub_days
from agent_hub.tasks import query as hub_query
from agent_hub.tasks import read as hub_read
from agent_platform import customfields, querydays, queryplan, sessions, tasksearch, tickets
from agent_platform.account import Account
from agent_platform.customfields import posted
from agent_platform.errors import NEXT_FOR_REASON, PlatformError
from agent_platform.eventio import seal
from agent_platform.state import Home
from agent_runner.crypto.log.state import ORG
from tests.platform import feature_switches
from tests.platform.contracts.harness import ID_BASE, Contracts, StrictValidator
from tests.platform.hub.conftest import HubDatabase

from .support import Person, RealHub, pair, person, real_hub, run_ok

TREE = StrictValidator({"$ref": ID_BASE + "api/objects.json#/$defs/query_tree"}, registry=Contracts.load().registry)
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


def _setup(real: RealHub) -> tuple[Person, str, str]:
    ada = person(real, "Ada")
    pair(real, ada)
    org = str(
        run_ok(ada.tool, "org", "create", "--session-vm-cpus", "4", "--name", "Acme", "--display-name", "Ada")["org_id"]
    )
    wg = str(run_ok(ada.tool, "wg", "create", "--session-vm-cpus", "4", "--org", org, "--name", "Research")["wg_id"])
    return ada, org, wg


def _invite(real: RealHub, ada: Person, org: str, wg: str, name: str) -> Person:
    other = person(real, name)
    pair(real, other)
    invited = run_ok(ada.tool, "org", "invite", "--org", org, "--wg", f"{wg}:write")
    run_ok(other.tool, "org", "join", "--display-name", name, stdin=invited["invite_link"])
    return other


def _capture(who: Person, wg: str, title: str, *more: str) -> str:
    return str(run_ok(who.tool, "task", "capture", "--wg", wg, "--title", title, *more)["task_id"])


def _search(who: Person, org: str, query: str, *more: str) -> dict[str, Any]:
    return run_ok(who.tool, "task", "search", "--org", org, "--query", query, *more)


def _titles(found: dict[str, Any]) -> list[str]:
    return [row["title"] for row in found["tasks"]]


def _refused(who: Person, *argv: str) -> dict[str, Any]:
    code, document = who.tool.run(*argv)
    assert (code, document["ok"], document["error"]) == (1, False, "invalid_argument"), (argv, document)
    return dict(document)


def _scene(real: RealHub) -> tuple[Person, str, str, dict[str, str]]:
    """An organization with a topic, two custom fields, two labels and five tasks."""
    ada, org, wg = _setup(real)
    topic = str(run_ok(ada.tool, "topic", "create", "--org", org, "--name", "Security")["topic_id"])
    for argv in (
        ("--name", "Score", "--type", "integer"),
        ("--name", "Phase", "--type", "single", "--option", "Analysis", "--option", "Fix"),
    ):
        run_ok(ada.tool, "topic", "field", "add", "--org", org, "--topic", topic, *argv)
    run_ok(ada.tool, "label", "create", "--org", org, "--name", "security")
    run_ok(ada.tool, "label", "create", "--org", org, "--name", "ops")
    tasks = {
        "keys": _capture(
            ada,
            wg,
            "Rotate the keys",
            "--topic",
            topic,
            "--urgency",
            "urgent",
            "--assignee",
            "me",
            "--field",
            "Score=7",
            "--field",
            "Phase=Fix",
            "--label",
            "security",
            "--description",
            "Every signing key",
        ),
        "login": _capture(
            ada,
            wg,
            "Fix the login",
            "--topic",
            topic,
            "--urgency",
            "high",
            "--field",
            "Score=3",
            "--label",
            "ops",
            "--repo",
            "acme/web",
        ),
        "report": _capture(ada, wg, "Quarterly report", "--assignee", "me"),
        "old": _capture(ada, wg, "Old keys", "--urgency", "low", "--label", "security", "--label", "ops"),
        "plain": _capture(ada, wg, "zeta"),
    }
    run_ok(ada.tool, "task", "edit", "--task", tasks["old"], "--status", "completed")
    run_ok(ada.tool, "task", "link", "--task", tasks["keys"], "--to", tasks["login"], "--kind", "blocks")
    return ada, org, wg, tasks


def test_search_asks_the_hub_and_evaluates_the_rest(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    ada, org, wg, tasks = _scene(real)
    monkeypatch.setenv("TZ", "Europe/Zurich")
    # a query the hub evaluates whole: its tree holds an ID, a function and a code, and the count is the hub's
    found = _search(
        ada, org, "topic = security AND assignee = currentUser() AND status != completed ORDER BY priority DESC"
    )
    assert _titles(found) == ["Rotate the keys"]
    assert found["tz"] == "Europe/Zurich"
    assert found["plan"]["client"] is False
    assert found["plan"]["client_order"] is False
    assert not list(TREE.iter_errors(found["plan"]["hub"]))
    assert "security" not in json.dumps(found["plan"]["hub"]).lower()
    assert found["count"] == {"source": "hub", "total": 1}
    assert (found["complete"], found["read"]) == (True, 1)
    assert found["tasks"][0]["task_id"] == tasks["keys"]
    assert found["tasks"][0]["labels"]
    # the hub's order, and its count per value of a hub field
    ordered = _search(ada, org, "ORDER BY priority DESC, number ASC", "--group-by", "Status")
    assert _titles(ordered) == ["Rotate the keys", "Fix the login", "Quarterly report", "zeta", "Old keys"]
    assert ordered["count"]["total"] == 5
    assert ordered["count"]["groups"] == {
        "field": "status",
        "values": [{"value": "todo", "count": 4}, {"value": "completed", "count": 1}],
        "complete": True,
    }
    assert _titles(_search(ada, org, "ORDER BY number DESC"))[0] == "zeta"
    assert _titles(_search(ada, org, "")) == _titles(_search(ada, org, "ORDER BY updated DESC"))
    # a client part: the hub filters first, the rest is evaluated over its rows and says how far it searched
    mixed = _search(ada, org, "title ~ keys AND status = todo ORDER BY title")
    assert _titles(mixed) == ["Rotate the keys"]
    assert mixed["plan"] == {
        "hub": {"where": {"field": "status", "op": "=", "value": "todo"}},
        "client": True,
        "client_order": True,
    }
    assert mixed["count"] == {"source": "scan", "matched": 1, "scanned": 4, "locked": 0, "complete": True}
    # a query that cannot be split has no hub part: every predicate over the scan
    whole = _search(ada, org, "label = ops OR priority = urgent ORDER BY title DESC")
    assert _titles(whole) == ["Rotate the keys", "Old keys", "Fix the login"]
    assert (whole["plan"]["hub"], whole["count"]["scanned"]) == ({}, 5)
    # sealed fields, custom fields, names of the organization, a handle, a list function of the hub
    assert _titles(_search(ada, org, 'cf["Score"] >= 3 ORDER BY cf["Score"] DESC')) == [
        "Rotate the keys",
        "Fix the login",
    ]
    assert _titles(_search(ada, org, 'cf["phase"] = fix AND description ~ signing')) == ["Rotate the keys"]
    assert _titles(_search(ada, org, 'repository = "acme/web" OR text ~ zeta ORDER BY title')) == [
        "Fix the login",
        "zeta",
    ]
    assert _titles(_search(ada, org, "workgroup = research AND reporter = Ada AND number = #3")) == ["Quarterly report"]
    assert _titles(_search(ada, org, "task IN linkedTasks(#1, blocks)")) == ["Fix the login"]
    assert _titles(_search(ada, org, "title ~ login AND task IN linkedTasks(#1)")) == ["Fix the login"]
    # one workgroup, a state, the reader's day in the zone the request names
    assert len(run_ok(ada.tool, "task", "search", "--wg", wg, "--query", "created >= startOfDay()")["tasks"]) == 5
    assert len(_search(ada, org, "created >= startOfDay()", "--tz", "Pacific/Kiritimati")["tasks"]) <= 5
    assert _search(ada, org, "created < -1d")["tasks"] == []
    assert _titles(_search(ada, org, "status = completed", "--state", "closed")) == ["Old keys"]
    assert _search(ada, org, "status = completed", "--state", "idle")["count"]["total"] == 0
    in_wg = run_ok(ada.tool, "task", "search", "--wg", wg, "--query", "priority = low", "--group-by", "workgroup")
    assert in_wg["count"]["groups"]["values"] == [{"value": wg, "count": 1}]
    trimmed = _search(ada, org, "ORDER BY number", "--limit", "2", "--fields", "number,title")
    assert trimmed["tasks"] == [{"number": 1, "title": "Rotate the keys"}, {"number": 2, "title": "Fix the login"}]


def test_the_tool_and_the_api_answer_the_same_for_one_tree(real: RealHub) -> None:
    """Parity: what `task search` lists is what the hub lists for the tree the tool sent, for every caller alike (the
    hub has no default filter today; ADR-906, D-906-12)."""
    ada, org, wg, _tasks = _scene(real)
    bob = _invite(real, ada, org, wg, "Bob")
    query = "status = todo AND priority >= high ORDER BY priority DESC, number"
    by_ada, by_bob = _search(ada, org, query), _search(bob, org, query)
    assert _titles(by_ada) == _titles(by_bob) == ["Rotate the keys", "Fix the login"]
    account = Account.open(Home.from_env(bob.tool.env))
    try:
        params = urlencode({"query": json.dumps(by_bob["plan"]["hub"]), "tz": by_bob["tz"]})
        listed = account.call("GET", f"/v1/workgroups/{wg}/tasks?{params}")
        assert [row["task_id"] for row in listed["tasks"]] == [row["task_id"] for row in by_bob["tasks"]]
        where = urlencode({"query": json.dumps({"where": by_bob["plan"]["hub"]["where"]})})
        counted = account.call("GET", f"/v1/orgs/{org}/tasks/counts?{where}")
        assert counted["total"] == by_bob["count"]["total"] == 2
    finally:
        account.close()
    # "me" is the reader: the same text, another person
    assert _titles(_search(bob, org, "assignee = currentUser()")) == []
    assert len(_search(ada, org, "assignee = currentUser()")["tasks"]) == 2


def test_search_refuses_what_is_no_query(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    ada, org, _wg, _tasks = _scene(real)
    for query, problem, where in (
        ("status = AND", "keyword", {"position": 9}),
        ("status = todo ORDER", "end", {"position": 19}),
        ("nope = 1", "field_unknown", {"field": "nope"}),
        ("topic = nope", "value_unknown", {"field": "topic"}),
        ('cf["Nope"] = 1', "field_unknown", {"field": "Nope"}),
        ("title ~ x OR task IN linkedTasks(#1)", "not_evaluable", {"field": "task"}),
    ):
        refused = _refused(ada, "task", "search", "--org", org, "--query", query)
        assert (refused["reason"], refused["problem"]) == ("query_invalid", problem), refused
        assert {key: refused[key] for key in where} == where
        assert refused["next"] == NEXT_FOR_REASON[("invalid_argument", "query_invalid")]
    assert (
        _refused(ada, "task", "search", "--org", org, "--query", "", "--tz", "Mars/Olympus")["reason"] == "tz_invalid"
    )
    for group in ("created", "title", "nope"):
        assert (
            _refused(ada, "task", "search", "--org", org, "--query", "", "--group-by", group)["reason"]
            == "group_invalid"
        )
    # a field is grouped by under every name the query text reads it by: one table of names
    for written, field in (
        ("project", "topic"),
        ("Urgency", "priority"),
        ("owner", "reporter"),
        (" status ", "status"),
    ):
        grouped = _search(ada, org, "", "--group-by", written)["count"]["groups"]
        assert grouped["field"] == field, written
    assert queryplan.field_name("PROJECT") == "topic"
    assert queryplan.field_name("nope") is None
    mixed = _refused(ada, "task", "search", "--org", org, "--query", "title ~ x", "--group-by", "status")
    assert mixed["reason"] == "group_needs_hub"
    monkeypatch.setattr(tasksearch, "TREE_MAX", 60)
    assert (
        _refused(ada, "task", "search", "--org", org, "--query", "status IN (todo, inProgress)")["reason"]
        == "query_too_large"
    )
    assert _search(ada, org, "status = todo")["count"]["total"] == 4


def test_a_search_the_hub_stops_ends_with_its_own_refusal(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    """A statement of the search that the hub stops after its time (`413 quota_exceeded`, scope `query`) ends the
    search with `query_too_expensive` and its next step - on the list and on the counters; every other refusal of
    the hub comes as it is."""
    ada, org, _wg, _tasks = _scene(real)
    monkeypatch.setattr(hub_query, "STATEMENT_TIMEOUT_MS", 50)
    real_list, real_count = hub_read.list_tasks, hub_read.count_tasks

    def slow(found: Any) -> Any:
        def run(connection: Any, *args: Any, **options: Any) -> Any:
            connection.execute("SELECT pg_sleep(0.5)")
            return found(connection, *args, **options)

        return run

    expected = {
        "ok": False,
        "error": "hub_refused",
        "hub_error": "quota_exceeded",
        "status": 413,
        "reason": "query_too_expensive",
        "next": NEXT_FOR_REASON[("hub_refused", "query_too_expensive")],
    }
    monkeypatch.setattr(hub_read, "list_tasks", slow(real_list))
    assert ada.tool.run("task", "search", "--org", org, "--query", "status = todo") == (1, expected)
    monkeypatch.setattr(hub_read, "list_tasks", real_list)
    monkeypatch.setattr(hub_read, "count_tasks", slow(real_count))
    assert ada.tool.run("task", "search", "--org", org, "--query", "status = todo", "--group-by", "status") == (
        1,
        expected,
    )
    # a query with a client part asks no counter
    assert len(_search(ada, org, "title ~ keys")["tasks"]) == 2
    monkeypatch.setattr(hub_read, "count_tasks", real_count)
    assert _search(ada, org, "status = todo")["count"]["total"] == 4
    other = PlatformError("hub_refused", hub_error="quota_exceeded", status=413)
    assert tasksearch._costly(other) is other
    other.detail = {"quota": {"scope": "task", "limit": 1000, "used": 1000}}
    assert tasksearch._costly(other) is other
    other.detail = {"quota": "query"}
    assert tasksearch._costly(other) is other
    unknown = PlatformError("hub_refused", hub_error="request_invalid", status=400)
    unknown.detail = {"quota": {"scope": "query"}}
    assert tasksearch._costly(unknown) is unknown


def test_a_zone_the_hub_does_not_list_ends_with_its_next_step(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    """The machine of the tool lists a zone name the hub's zone database does not - an old name such as
    `Asia/Calcutta`, or two releases of the database -: the hub refuses `/tz`, and the search ends with `tz_invalid`
    of the hub and the step that helps, `--tz` with a current name - for `--tz` and for the zone of the machine
    alike. A name the tool's own list does not hold is refused before any request; every other refusal of the hub
    comes as it is."""
    ada, org, _wg, _tasks = _scene(real)
    listed = hub_days.zone_names()
    monkeypatch.setattr(hub_days, "zone_names", lambda: listed - {"Asia/Kolkata"})
    expected = {
        "ok": False,
        "error": "hub_refused",
        "hub_error": "request_invalid",
        "status": 400,
        "reason": "tz_invalid",
        "next": NEXT_FOR_REASON[("hub_refused", "tz_invalid")],
    }
    assert "--tz <zone>" in str(expected["next"])
    for query in ("status = todo", "title ~ keys"):
        argv = ("task", "search", "--org", org, "--query", query)
        assert ada.tool.run(*argv, "--tz", "Asia/Kolkata") == (1, expected)
        monkeypatch.setenv("TZ", "Asia/Kolkata")
        assert ada.tool.run(*argv) == (1, expected)
        monkeypatch.delenv("TZ")
        assert run_ok(ada.tool, *argv, "--tz", "Europe/Zurich")["tz"] == "Europe/Zurich"
    own = _refused(ada, "task", "search", "--org", org, "--query", "status = todo", "--tz", "Asia/Nowhere")
    assert (own["reason"], own["next"]) == ("tz_invalid", NEXT_FOR_REASON[("invalid_argument", "tz_invalid")])
    assert "--tz" in own["next"]
    other = PlatformError("hub_refused", hub_error="request_invalid", status=400)
    assert tasksearch._unlisted(other) is other
    other.detail = {"pointers": ["/query/where/value"]}
    assert tasksearch._unlisted(other) is other
    other.detail = {"pointers": ["/tz", "/query"]}
    assert tasksearch._unlisted(other) is other
    quota = PlatformError("hub_refused", hub_error="quota_exceeded", status=413)
    quota.detail = {"pointers": ["/tz"]}
    assert tasksearch._unlisted(quota) is quota


def test_a_filter_is_named_in_either_unicode_writing(real: RealHub) -> None:
    """The name of a saved filter is compared like the names inside a query - trimmed, lower case, in the normal
    form NFC (`queryplan.folded`): a name typed composed finds the filter stored decomposed, and the two writings
    are one name where a name must be free."""
    ada, org, _wg, _tasks = _scene(real)
    composed, decomposed = "J\u00f6rgs Liste", "Jo\u0308rgs LISTE"
    assert composed.lower() != decomposed.lower()
    saved = run_ok(ada.tool, "task", "filter", "save", "--org", org, "--name", decomposed, "--query", "status = todo")
    assert saved["name"] == decomposed  # stored as written
    found = run_ok(ada.tool, "task", "search", "--org", org, "--filter", composed)
    assert (found["query"], len(found["tasks"])) == ("status = todo", 4)
    taken = _refused(ada, "task", "filter", "save", "--org", org, "--name", composed, "--query", "status = todo")
    assert taken["reason"] == "filter_name_taken"
    # the other writing of its own name is no other name
    renamed = run_ok(ada.tool, "task", "filter", "rename", "--org", org, "--filter", composed, "--name", composed)
    assert (renamed["filter_id"], renamed["name"]) == (saved["filter_id"], composed)


def test_a_ticket_is_read_field_by_field_and_a_locked_event_locks_what_it_could_hold() -> None:
    """`ticket_fields`: each field of a ticket from the newest event that carries a text for it; an event under a
    key the reader lacks locks every field until a newer readable event carries a text for it; an event that does
    not verify is passed over; a field no event could carry is absent."""
    locked = queryplan.LOCKED

    def event(task: str, **body: Any) -> dict[str, Any]:
        return {"task": task, "body": body}

    older = {"task": "a", "locked": True}
    found = tasksearch.ticket_fields(
        [
            older,  # the review's case: E1 with title and description under an older key, E2 a readable title
            event("a", title="New title"),
            event("b", title="B", description="d", github_repo="o/r"),
            {"task": "b", "locked": True},  # the newest one locked: the whole ticket
            event("c", title="C", description=7, github_org=""),
            None,
            {"task": "d", "locked": True},
            event("d", title="D1", description="first"),
            {"task": "d", "locked": True},
            event("d", description="second", nope="x"),
            {"task": "e", "body": "no object"},
        ]
    )
    assert found == {
        "a": {"title": "New title", "description": locked, "github_repo": locked, "github_org": locked},
        "b": dict.fromkeys(tasksearch.TICKET_KEYS, locked),
        "c": {"title": "C", "github_org": ""},
        "d": {"title": locked, "description": "second", "github_repo": locked, "github_org": locked},
        "e": {},
    }
    assert tuple(tasksearch.TICKET_KEYS) == tickets.META_FIELDS[:2] + tickets.META_FIELDS[:1:-1]
    assert set(tasksearch.TICKET_KEYS.values()) == set(queryplan.TICKET_FIELDS)


def test_what_cannot_be_opened_is_locked_never_empty(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    """A field of a ticket that the reader cannot open passes no clause - not even `IS EMPTY` -, is ordered after
    every title, and its row says `meta_locked` instead of looking like a task without that field; the labels and
    custom fields of the task are read as they are. First the whole ticket (its newest `task.meta` is under a key
    the reader lacks), then the case of a member granted after a key rotation: the older event with title and
    description is locked and a newer readable one carries the title only - the title is read, the description,
    the repository and the GitHub organization are locked, and `text` passes only what is certain. The same for a
    task whose labels and values cannot be opened (`fields_locked`), whose ticket is read as it is."""
    ada, org, _wg, tasks = _scene(real)
    every = ["Fix the login", "Old keys", "Quarterly report", "Rotate the keys", "zeta"]
    assert sorted(_titles(_search(ada, org, "title IS NOT EMPTY"))) == every
    read_tickets = tasksearch._opened_tickets
    newer: list[dict[str, Any]] = []

    def unread(*args: Any, **kwargs: Any) -> Any:
        opened = read_tickets(*args, **kwargs)
        mine = [event for event in opened if event is not None and event["task"] == tasks["keys"]]
        if not mine:
            return opened  # another workgroup of the organization
        assert all("body" in event for event in mine)
        hidden = [
            {key: value for key, value in event.items() if key != "body"} | {"locked": True}
            if event is not None and event["task"] == tasks["keys"]
            else event
            for event in opened
        ]
        return [*hidden, *({**mine[-1], "body": body} for body in newer)]

    monkeypatch.setattr(tasksearch, "_opened_tickets", unread)
    others = [title for title in every if title != "Rotate the keys"]
    for query in (
        "title IS EMPTY",
        "description IS EMPTY AND title ~ keys AND number = 1",
        "text IS EMPTY",
        "repository IS EMPTY AND number = 1",
        "github_org IS EMPTY AND number = 1",
        "title ~ rotate",
        "text ~ signing",
        "description != x AND number = 1",
        "title NOT IN (zeta) AND number = 1",
        "title !~ zeta AND number = 1",
    ):
        assert _search(ada, org, query)["tasks"] == [], query
    assert sorted(_titles(_search(ada, org, "title IS NOT EMPTY"))) == others
    assert sorted(_titles(_search(ada, org, "text IS NOT EMPTY"))) == others
    # `NOT` is the plain negation; the labels and the custom fields of that task are not the ticket's
    negated = _search(ada, org, "NOT title IS EMPTY")
    assert (len(negated["tasks"]), negated["count"]["matched"]) == (5, 5)
    # the count says how many scanned rows a lock kept out: the one task whose answer hangs on the locked title -
    # not a row the readable fields rule out, not a listed one, and none where the query reads no locked field
    scan = {"source": "scan", "scanned": 5, "complete": True}
    for query, matched, locked in (
        ("title ~ rotate", 0, 1),
        ("title IS EMPTY", 0, 1),
        ("title IS NOT EMPTY", 4, 1),
        # its label and score are readable: ruled out by them whatever the title holds
        ('title ~ rotate AND NOT (label = security AND cf["Score"] = 7)', 0, 0),
        ('title ~ rotate OR NOT (label = security AND cf["Score"] = 7)', 4, 1),
        ('title ~ rotate OR (label = security AND cf["Score"] = 7)', 1, 0),  # listed for its label and score
        ("NOT title IS EMPTY", 5, 0),
    ):
        assert _search(ada, org, query)["count"] == {**scan, "matched": matched, "locked": locked}, query
    assert "locked" not in _search(ada, org, "number = 1")["count"]  # the hub's count: nothing was scanned for it
    held = _search(ada, org, 'label = security AND cf["Score"] = 7')["tasks"]
    assert [(row["task_id"], row["title"], row["meta_locked"], row["fields_locked"]) for row in held] == [
        (tasks["keys"], None, True, False)
    ]
    assert held[0]["labels"]
    ordered = _search(ada, org, "ORDER BY title ASC")["tasks"]
    assert [row["title"] for row in ordered] == [*others, None]
    assert [row["meta_locked"] for row in ordered] == [False, False, False, False, True]
    assert [row["title"] for row in _search(ada, org, "ORDER BY title DESC")["tasks"]] == [*reversed(others), None]
    # a query the hub evaluates whole shows the same row
    whole = _search(ada, org, "number = 1")["tasks"]
    assert [(row["title"], row["meta_locked"]) for row in whole] == [(None, True)]
    # the older event locked, a newer readable one with the title only: locked per field
    newer.append({"title": "Rotate the keys"})
    one = " AND number = 1"
    for query in (
        "description IS EMPTY",
        "description IS NOT EMPTY",
        "description ~ signing",
        "description !~ secret",
        'description != "x"',
        "description NOT IN (x)",
        "repository IS EMPTY",
        "github_org IS EMPTY",
        "text ~ signing",  # the description held it: unknown now
        "text !~ secret",
        "text != x",
        "text NOT IN (x)",
        "text IS EMPTY",
        'text = "every signing key"',
    ):
        assert _search(ada, org, query + one)["tasks"] == [], query
    for query in (
        "title ~ rotate",
        "title IS NOT EMPTY",
        'title = "rotate the keys"',
        "title !~ zeta",
        "text ~ rotate",  # a match of the readable part is certain
        'text = "rotate the keys"',
        'text IN (x, "Rotate the keys")',
        "text IS NOT EMPTY",
        "NOT text !~ secret",  # the plain negation of a clause that is not passed
        "NOT description IS EMPTY",
    ):
        found = _search(ada, org, query + one)["tasks"]
        assert [(row["title"], row["meta_locked"]) for row in found] == [("Rotate the keys", True)], query
    assert [row["title"] for row in _search(ada, org, "ORDER BY title ASC")["tasks"]] == every
    by_text = _search(ada, org, "text ~ keys")["tasks"]
    assert sorted(row["title"] for row in by_text) == ["Old keys", "Rotate the keys"]
    # a later readable description ends its lock; the repository stays locked
    newer.append({"description": "All of them"})
    assert len(_search(ada, org, "description ~ them AND text !~ secret" + one)["tasks"]) == 1
    assert _search(ada, org, "repository IS EMPTY" + one)["tasks"] == []
    monkeypatch.setattr(tasksearch, "_opened_tickets", read_tickets)
    read_values = customfields.Values.of

    def unread_fields(self: Any, wanted: Any) -> Any:
        found = read_values(self, wanted)
        return {**found, tasks["login"]: customfields.Stored({}, [], locked=True)}

    monkeypatch.setattr(customfields.Values, "of", unread_fields)
    for query in ("label IS EMPTY AND number = 2", 'cf["Score"] IS EMPTY AND number = 2', "label = ops AND number = 2"):
        assert _search(ada, org, query)["tasks"] == [], query
    shown = _search(ada, org, 'repository = "acme/web"')["tasks"]
    assert [(row["title"], row["meta_locked"], row["labels"], row["fields_locked"]) for row in shown] == [
        ("Fix the login", False, [], True)
    ]


def test_a_cut_scan_says_that_it_is_cut(real: RealHub, monkeypatch: pytest.MonkeyPatch) -> None:
    ada, org, _wg, _tasks = _scene(real)
    monkeypatch.setattr(sessions, "TASK_PAGE", 2)
    whole = _search(ada, org, "title ~ keys ORDER BY title")
    assert (_titles(whole), whole["complete"], whole["read"]) == (["Old keys", "Rotate the keys"], True, 5)
    monkeypatch.setattr(sessions, "OVERVIEW_PAGES", 2)
    cut = _search(ada, org, "title ~ e")
    assert (cut["complete"], cut["read"]) == (False, 4)
    assert cut["count"] == {
        "source": "scan",
        "matched": len(cut["tasks"]),
        "scanned": 4,
        "locked": 0,
        "complete": False,
    }


def test_an_answer_of_the_counters_out_of_form_is_not_taken() -> None:
    class Hub:
        def __init__(self, answer: dict[str, Any]) -> None:
            self.answer = answer
            self.asked: list[str] = []

        def call(self, _method: str, path: str) -> dict[str, Any]:
            self.asked.append(path)
            return self.answer

    plan = queryplan.Plan({}, None, [])
    good = Hub({"total": 3, "groups": {"field": "status", "values": [], "complete": True}})
    counted = tasksearch._hub_count(good, "o", None, plan, zone="UTC", state="idle", group="status")  # type: ignore[arg-type]
    assert counted == {"source": "hub", "total": 3, "groups": good.answer["groups"]}
    assert good.asked == ["/v1/orgs/o/tasks/counts?tz=UTC&state=idle&group=status"]
    for answer in ({"total": "3"}, {"total": True}, {"total": 3}):
        with pytest.raises(PlatformError) as refused:
            tasksearch._hub_count(Hub(answer), "o", "w", plan, zone="UTC", state=None, group="status")  # type: ignore[arg-type]
        assert refused.value.fields.get("reason") == "response_invalid"
    assert tasksearch.zone_name(None) == querydays.machine_zone()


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
