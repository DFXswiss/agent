"""`subscriptions summary`, the line of `subscriptions list` and `subscriptions history` against the hub double
(SUB-SUMMARY, ADR-091 sections 3b-3d): the tool prints the figures of the hub as they are - the same the page shows -,
sends only what the hub cannot know (the records that do not verify, the keys of the names) and sorts as the control
"Sorted by" of the page does.

The double serves the shared fixture `contracts/fixtures/api/subscriptions-summary.response/valid/fixed-readings.json`,
an answer of the real hub for fixed readings (`tests/platform/hub/models/test_subscription_summary.py`);
`subscriptions-summary.shown.json` beside that test is what the page and the tool must show of it, and the web test
checks the page against the same file."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from agent_platform import subaddresses, subsummary

from .conftest import Tool
from .fakes.account_views import grant_inviter, platform_entry
from .fakes.onelist import FORMS
from .fakes.subscriptions import add, state_of
from .fakes.subscriptions import second as second_login
from .hubfake import HubFake, Json, User
from .summary_stubs import (
    ANSWER,
    FILE,
    FIXTURES,
    NAMED,
    ORG,
    POOL,
    PRIMARY,
    SKIPPED,
    _settle,
    added,
    assert_hub_order,
    beside,
    hold,
    operator,
    seed,
)
from .test_subscriptions import body, sealed

SHOWN: Json = json.loads(
    (Path(__file__).resolve().parents[1] / "hub" / "models" / "subscriptions-summary.shown.json").read_text()
)
NOW = datetime(2026, 12, 2, 12, 7, tzinfo=UTC)
ADDRESS = "team@example.com"
"""The address every record of the stubs names (`body`): the one name of each (owner order of 2026-12-23)."""


def _file(label: str) -> str:
    """The one name of the token file `operator:<label>`, as the page titles it (`file`)."""
    return str(subaddresses.missing("file", f"operator:{label}", label=label)["title"])


def _row(key: str, title: str, missing: str | None = None, *, provider: str = "claude", **extra: Any) -> Json:
    """A subscription of the summary as 11-agent-access.md names it: its `provider` (SUB-PROVIDER), `title`,
    `address_missing` when it shows no address, and `name`, the same text as `title`, kept for earlier readers."""
    reason = {} if missing is None else {"address_missing": missing}
    return {"id": key, "provider": provider, "name": title, "title": title, **reason, **extra}


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> None:
    assert subsummary.now_ms() > 1_700_000_000_000
    monkeypatch.setattr(subsummary, "now_ms", lambda: int(NOW.timestamp() * 1000))
    state_of(hub).announce = True


@pytest.mark.parametrize("fable", [False, True])
def test_the_tool_shows_exactly_what_the_page_shows(tool: Tool, hub: HubFake, account: User, fable: bool) -> None:
    seed(hub, account)
    code, found = tool.run("subscriptions", "summary", *(["--fable"] if fable else []))
    assert code == 0, found
    shown = SHOWN["variants"]["fable" if fable else "general"]
    assert [
        {
            "category": category["category"],
            "subscriptions": category["subscriptions"],
            "usable": category["usable"],
            "counted": category["counted"],
            "net": category["net_free"],
            "next_release": category["next_release"],
        }
        for category in found["categories"]
    ] == shown["sections"]
    nets = {item["key"]: item["net_free"] for category in found["categories"] for item in category["accounts"]}
    assert nets == {item["key"]: item["net"] for item in shown["accounts"]}
    # every subscription names its provider (SUB-PROVIDER), the one of the hub's item
    providers = {item["key"]: item["provider"] for category in found["categories"] for item in category["accounts"]}
    items = ANSWER["fable" if fable else "general"]["subscriptions"]
    assert providers == {item["key"]: item["provider"] for item in items} == dict.fromkeys(nets, "claude")
    assert (found["at"], found["fable"], found["sort"]) == (ANSWER["at"], fable, "name")
    assert "never compute" in found["note"]


def test_the_query_names_only_the_keys_of_the_names_never_a_verdict_of_the_tool(
    tool: Tool, hub: HubFake, account: User
) -> None:
    seed(hub, account)
    operator(hub, account)
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    [query] = state_of(hub).summary_queries
    # the hub decides itself which records verify (owner rule 2026-12-10): the tool sends no verdict
    assert "skip" not in query
    names = dict(item.split(":") for item in query["names"].split(","))
    # the primary record by its own sealed name; never the name of one that does not verify
    assert names[PRIMARY] == subsummary.name_key("main")
    assert names[NAMED] == subsummary.name_key("SEAT-A")
    assert SKIPPED not in names
    assert "unloaded" not in query


def test_the_query_holds_the_names_the_hub_takes_with_200_records_of_each_provider() -> None:
    """The hub takes 200 names; a token file is the first provider's, so a name of the second provider's or of a provider
    this version does not know is never sent."""
    entries = [
        {"id": f"{provider}-{n}", "provider": provider, "primary": False, "name": f"Seat {n}", "status": "logged_in"}
        for provider in ("claude", "openai", "further")
        for n in range(200)
    ]
    names = subsummary.query(entries, names=True)["names"].split(",")
    assert [name.split(":")[0] for name in names] == [f"claude-{n}" for n in range(200)]


def test_no_key_of_a_name_without_token_files(tool: Tool, hub: HubFake, account: User) -> None:
    """Only the holder of the role `operator` with a granted organization has token files the hub could match: nobody
    else sends the key of a name (it would tell the hub a guessable name for nothing)."""
    seed(hub, account)
    grant_inviter(hub, account.id, "operator")  # the role, but no organization granted
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    assert state_of(hub).summary_queries[-1] == {}
    # an organization is granted, but the user is not one of its members: the hub lists no token file either
    platform_entry(hub, type="org_operator_subscriptions", org=ORG, granted=True)
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    assert state_of(hub).summary_queries[-1] == {}


def _order(found: Json) -> list[str]:
    return [item["key"] for item in found["categories"][0]["accounts"]]


def test_a_subscription_of_another_owner_is_named_by_its_label_and_counted(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """ADR-703: the hub's summary counts the subscriptions of other owners the user's sessions may use (source
    `shared`); the tool names each by its label of `subscriptions list`, never by an owner, marks it `shared`, sorts it
    by its key; the hub counts every one (ADR-788 section 2 l), so nothing says a cut."""
    seed(hub, account)
    other = "0193002d-0000-7000-8000-00000000b0b0"
    answer = json.loads(json.dumps(ANSWER))
    for variant in (answer["general"], answer["fable"]):
        template = next(item for item in variant["subscriptions"] if item["key"] == POOL)
        variant["subscriptions"].append({**template, "key": other, "source": "shared"})
        workspace = variant["sections"][0]
        part = next(item for item in workspace["subscriptions"] if item["key"] == POOL)
        workspace["subscriptions"].append({**part, "key": other})
        workspace["groups"][0]["subscriptions"].append({**part, "key": other})
    state_of(hub).summary = answer
    state_of(hub).shared = []
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    accounts = {item["key"]: item for category in found["categories"] for item in category["accounts"]}
    # owner order of 2026-12-23: by its address (here one the list does not hold: that fact with its ID), never by an
    # owner; an own record by its address
    assert (accounts[other]["name"], accounts[other]["shared"]) == (
        f"Subscription {other} is no longer in your list - it was removed or is no longer shared with you.",
        True,
    )
    assert (accounts[POOL]["name"], accounts[POOL]["shared"]) == ("team@example.com", False)
    assert accounts[other]["net_free"] == accounts[POOL]["net_free"]
    assert "shared_truncated" not in found
    assert found["categories"][0]["subscriptions"] == len(ANSWER["general"]["sections"][0]["subscriptions"]) + 1
    # as the page lists them: the own ones in the chosen order, then apart the ones of other owners (the orders of
    # `web/tests/ui/subscriptions-parity.test.tsx`); a shared one has no name and sorts by its key among them
    assert _order(found) == [PRIMARY, SKIPPED, NAMED, "operator:seat-b", POOL, other]
    assert subsummary._sort_name(answer["general"]["subscriptions"][-1], {}) == other
    code, found = tool.run("subscriptions", "summary", "--sort", "least-free")
    assert _order(found) == ["operator:seat-b", POOL, NAMED, PRIMARY, SKIPPED, other]
    code, found = tool.run("subscriptions", "summary", "--sort", "usable-again")
    assert _order(found) == [PRIMARY, NAMED, POOL, "operator:seat-b", SKIPPED, other]
    # an older hub's `shared_truncated` is not passed on by `summary` and `history` either
    state_of(hub).raw_list = {"subscriptions": [], "shared": [], "shared_truncated": True}
    code, found = tool.run("subscriptions", "summary")
    assert (code, "shared_truncated" in found) == (0, False)
    code, found = tool.run("subscriptions", "history", "--range", "1h")
    assert (code, "shared_truncated" in found) == (0, False)


def test_the_lines_of_the_page(tool: Tool, hub: HubFake, account: User) -> None:
    """The fixture beside the list the hub sends with it (`beside`): the measured readings of its records and the
    role `operator` that lets it list the token file `operator:seat-b`."""
    seed(hub, account)
    answer = json.loads(json.dumps(ANSWER))
    state_of(hub).summary = answer
    beside(hub, account, answer)
    assert_hub_order(answer, hub, account)
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    workspace, view, asking = found["lines"]
    # the figure "Action needed" of the page: the hub names none in the fixture
    assert asking == "Action needed: 0"
    general = ANSWER["general"]
    section = general["sections"][0]
    assert workspace.startswith(
        f"DFX Workspace: {len(section['subscriptions'])} subscriptions, usable now: {section['usable']} of"
        f" {section['counted']}, net {subsummary.percent(section['headline']['free_percent'])} free, next release"
        f" {section['next_release']}, 1 not verifiable"
    )
    # "Look" (33.5 %) and the record the hub verifies whatever a client could open (70 %, owner rule 2026-12-10)
    assert view.startswith("View only: 2 subscriptions, net 51.8% free")
    names = {item["key"]: item["name"] for category in found["categories"] for item in category["accounts"]}
    # every subscription by its address (owner order of 2026-12-23); one that does not verify says that its address
    # cannot be read
    assert names[PRIMARY] == "team@example.com"
    assert names[SKIPPED].startswith(
        f"Address cannot be read: the subscription does not verify (subscription {SKIPPED}"
    )
    assert names["operator:seat-b"] == _file("seat-b")
    first = found["categories"][0]
    assert first["free_again"] == general["preview"]["lines"][0]["milestones"]
    primary = next(item for item in first["accounts"] if item["key"] == PRIMARY)
    assert [window["window"] for window in primary["windows"]] == ["five_hour", "seven_day"]


def test_sorted_by_name_the_own_subscription_first(tool: Tool, hub: HubFake, account: User) -> None:
    seed(hub, account)
    code, found = tool.run("subscriptions", "summary", "--sort", "name")
    assert code == 0, found
    # own sessions first, then by the name in lower case, as the page: the one that does not verify (a5) by its key,
    # seat-a, the token file seat-b by its label, Zeta
    assert _order(found) == [PRIMARY, SKIPPED, NAMED, "operator:seat-b", POOL]


@pytest.mark.parametrize(
    ("sort", "order"),
    [
        # 0 % (Zeta and seat-b, one rank: by name), 40 % (seat-a), 42 % (own sessions), no figure (by key)
        ("least-free", ["operator:seat-b", POOL, NAMED, PRIMARY, SKIPPED]),
        # usable now (one rank: own sessions first), usable again in 1 h (Zeta), in 2 h (seat-b), no figure
        ("usable-again", [PRIMARY, NAMED, POOL, "operator:seat-b", SKIPPED]),
    ],
)
def test_sorted_by_a_figure_by_the_rank_of_the_hub_and_on_a_tie_by_name(
    tool: Tool, hub: HubFake, account: User, sort: str, order: list[str]
) -> None:
    seed(hub, account)
    code, found = tool.run("subscriptions", "summary", "--sort", sort)
    assert code == 0, found
    assert _order(found) == order
    assert found["sort"] == sort


def test_alphabetical_compares_code_points_as_the_page() -> None:
    """U+FF76 comes before U+1F600 by code point (UTF-16 code units would put the emoji first): the page sorts the
    same pair the same way."""
    smile, kana = "0193002d-0000-7000-8000-0000000000b1", "0193002d-0000-7000-8000-0000000000b2"
    items = [{"key": key, "source": "record", "verdict": "verified"} for key in (smile, kana)]
    entries = {smile: {"id": smile, "name": "\U0001f600 smile"}, kana: {"id": kana, "name": "ｶ kana"}}
    variant: Json = {"subscriptions": items, "orders": {"least_free": [], "usable_again": []}}
    assert subsummary._order([smile, kana], variant, "name", entries) == [kana, smile]


def test_an_unknown_order_is_refused(tool: Tool, hub: HubFake, account: User) -> None:
    seed(hub, account)
    code, found = tool.run("subscriptions", "summary", "--sort", "newest")
    assert code != 0
    assert (found["error"], found.get("reason")) == ("invalid_argument", "sort")


def test_the_list_carries_the_line_of_every_category_and_the_one_of_action_needed(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """The fixture beside the list the hub sends with it (`beside`), as in `test_the_lines_of_the_page`."""
    seed(hub, account)
    answer = json.loads(json.dumps(ANSWER))
    state_of(hub).summary = answer
    beside(hub, account, answer)
    assert_hub_order(answer, hub, account)
    code, found = tool.run("subscriptions", "list")
    assert code == 0, found
    assert [line.split(":")[0] for line in found["summary"]] == ["DFX Workspace", "View only", "Action needed"]


def test_without_any_subscription_nothing_is_counted(tool: Tool, hub: HubFake, account: User) -> None:
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    assert (found["lines"], found["categories"]) == ([], [])


@pytest.mark.parametrize(
    "broken",
    [
        {"at": "x"},
        {"at": "x", "general": {}, "fable": {}},
    ],
)
def test_a_malformed_answer_is_refused(tool: Tool, hub: HubFake, account: User, broken: Json) -> None:
    state_of(hub).summary = broken
    code, found = tool.run("subscriptions", "summary")
    assert code != 0
    assert (found["error"], found["reason"]) == ("hub_refused", "response_invalid")


def test_the_course_and_its_preview_are_the_hubs(tool: Tool, hub: HubFake, account: User) -> None:
    seed(hub, account)
    code, found = tool.run("subscriptions", "history", "--preview")
    assert code == 0, found
    query = state_of(hub).summary_queries[-1]
    # the window of the web: 24 hours in 5-minute steps, ending with the step that holds now
    assert (query["since"], query["until"], query["step"]) == (
        "2026-12-01T12:10:00.000Z",
        "2026-12-02T12:10:00.000Z",
        "300",
    )
    course = ANSWER["general"]["history"]
    [workspace, view] = found["lines"]
    assert (workspace["category"], workspace["provider"], workspace["name"]) == ("workspace", "claude", "Claude")
    assert workspace["points"] == [
        {"at": at, "free_percent": value} for at, value in zip(course["x"], course["lines"][0]["values"], strict=True)
    ]
    assert view["category"] == "view"
    preview = ANSWER["general"]["preview"]
    assert (found["preview"]["from"], found["preview"]["until"]) == (preview["from"], preview["to"])
    assert found["preview"]["lines"][0]["milestones"] == preview["lines"][0]["milestones"]
    assert found["preview"]["lines"][1]["milestones"] == (preview["lines"][1]["milestones"] or [])
    assert [line["held"] for line in found["preview"]["lines"]] == [line.get("held", []) for line in preview["lines"]]
    code, fable = tool.run("subscriptions", "history", "--range", "7d", "--fable")
    assert code == 0, fable
    assert state_of(hub).summary_queries[-1]["step"] == "1800"
    assert fable["lines"][0]["points"][0]["free_percent"] == ANSWER["fable"]["history"]["lines"][0]["values"][0]
    assert "preview" not in fable


def test_the_subscriptions_that_do_not_recover_are_the_hubs(tool: Tool, hub: HubFake, account: User) -> None:
    """The hub's `held` of a line (ADR-091 section 3d as of 2026-12-12) ends the category's line of `summary`, is its
    `not_recovering`, and comes with the line of `history --preview`.

    Deliberately not paired with the list (`beside`, `assert_hub_order`): an answer of a hub of 2026-12-12, whose
    `held` names only counts, without keys and without rows shaped as held (`hold`); the test checks only that the tool
    passes those counts on, and the older hub without `held` at its end."""
    seed(hub, account)
    held = [{"reason": "blocked", "count": 3}, {"reason": "unknown_release", "count": 1}]
    answer = json.loads(json.dumps(ANSWER))
    for name in ("general", "fable"):
        answer[name]["preview"]["lines"][0]["held"] = held
    state_of(hub).summary = answer
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    workspace, view = found["categories"]
    assert (workspace["category"], workspace["not_recovering"], view["not_recovering"]) == ("workspace", held, [])
    assert found["lines"][0].endswith(
        ", not recovering without an action (left out of the preview): 3 refused by the provider (a new login),"
        " 1 not usable without a known end"
    )
    assert "not recovering" not in found["lines"][1]
    code, found = tool.run("subscriptions", "history", "--preview")
    assert code == 0, found
    assert [line["held"] for line in found["preview"]["lines"]] == [held, []]
    # an older hub names no `held`: none, in `summary` and in `history --preview`
    for name in ("general", "fable"):
        for line in answer[name]["preview"]["lines"]:
            del line["held"]
    state_of(hub).summary = answer
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    assert [category["not_recovering"] for category in found["categories"]] == [[], []]
    code, found = tool.run("subscriptions", "history", "--preview")
    assert code == 0, found
    assert [line["held"] for line in found["preview"]["lines"]] == [[], []]


def test_the_stub_of_a_held_subscription_keeps_the_hubs_totals() -> None:
    """`_settle` gives every section of the shared fixture the figures the real hub computed for it, so a stub of
    `hold` keeps the sections as the hub would send them."""
    answer = json.loads(json.dumps(ANSWER))
    for variant in (answer["general"], answer["fable"]):
        for section in variant["sections"]:
            _settle(variant, section)
    assert answer == ANSWER


def test_the_subscriptions_behind_a_reason_are_named_with_the_login_of_an_own_one(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """2026-12-14: the hub names the subscriptions behind every reason of `held` by their keys; the tool names each as
    its list does - a record by its name, a token file by its label, a shared one by its label and never by its owner,
    the primary one as `own sessions` - in the hub's order, in `not_recovering`, at the end of the line and in
    `history --preview`, and gives the command that logs one in again exactly where `subscriptions list` gives it."""
    seed(hub, account)
    other = "0193002d-0000-7000-8000-00000000b0b0"
    # in the hub's order of the rows: the records (in the fixture a3, a2, a1), the token file, the shared one - neither
    # alphabetical nor by key, so the test proves the tool keeps the hub's order
    blocked = [NAMED, POOL, PRIMARY, "operator:seat-b", other]
    # the provider refuses seat-a (the hub's need: a login); the primary one too, which is also a `duplicate` (its
    # `next` removes it); the device of Zeta stored a need without a blocker, which wins over the block: renewing
    needs, since = state_of(hub).needs, "2026-12-14T08:00:00.000Z"
    needs[NAMED] = needs[PRIMARY] = {"cause": "provider_refused", "blocker": "manual", "since": since}
    needs[POOL] = {"cause": "token_refused", "blocker": None, "since": since}
    state_of(hub).duplicates.add(PRIMARY)
    answer = json.loads(json.dumps(ANSWER))
    for key in blocked:
        hold(answer, key, source="shared" if key == other else "record", category="workspace")
    hold(answer, FILE, source="operator", category="workspace")  # a token file: no entry of the list, no command
    for name in ("general", "fable"):
        line = answer[name]["preview"]["lines"][0]
        # every counted subscription of "DFX Workspace" is held: its preview reaches no mark (`milestones`)
        line["milestones"] = [{"mark": mark, "at": None} for mark in (50, 75, 100)]
        line["held"] = [
            {"reason": "blocked", "count": 5, "subscriptions": blocked},
            {"reason": "unknown_release", "count": 1, "subscriptions": [FILE]},
        ]
    assert [row["key"] for row in answer["general"]["subscriptions"]][-3:] == ["operator:seat-b", FILE, other]
    state_of(hub).summary = answer
    beside(hub, account, answer)  # the shared row is under `shared` of the list too, usable through the pool
    # the hub names seat-a and the primary one as asking their owner - not Zeta (renewing), the token files (readable)
    # or the shared one
    assert_hub_order(answer, hub, account)
    assert answer["owner_requests"]["subscriptions"] == [NAMED, PRIMARY]
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    entries = {item["id"]: item for item in listed["subscriptions"]}
    assert (entries[POOL]["status"], "next" in entries[POOL]) == ("renewing", False)
    assert entries[PRIMARY]["next"] == f"agent-platform subscriptions remove --id {PRIMARY}"
    assert [item["id"] for group in listed["shared"] for item in group["subscriptions"]] == [other]
    # the shared one of the pool without a stored address: the hub's reason with its ID and the step that works
    shared_entry = listed["shared"][0]["subscriptions"][0]
    unstored = shared_entry["title"]
    assert (shared_entry["address_missing"], other in unstored) == ("outside", True)
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    shown = [
        {
            "reason": "blocked",
            "count": 5,
            "subscriptions": [
                # every subscription by its address (owner order of 2026-12-23; the records of this world all name
                # the same one), another owner's without a stored address by that fact with its ID
                _row(NAMED, ADDRESS, next=f"agent-platform subscriptions login --id {NAMED}"),
                _row(POOL, ADDRESS),
                _row(PRIMARY, ADDRESS),
                # a token file by the sentence of the page that names its label (`file`)
                _row("operator:seat-b", _file("seat-b"), "file"),
                _row(other, unstored, "outside"),
            ],
        },
        # not usable without a known end: a token file has no entry of `subscriptions list`, so no command
        {"reason": "unknown_release", "count": 1, "subscriptions": [_row(FILE, _file("seat-c"), "file")]},
    ]
    assert [category["not_recovering"] for category in found["categories"]] == [shown, []]
    # Zeta's week is used up and resets at 13:00, after the block's "now": the hub names that its release, the next
    # release of DFX Workspace (`subscription_state`, `totals`)
    assert found["lines"][0] == (
        "DFX Workspace: 7 subscriptions, usable now: 0 of 6, net 0% free, next release 2026-11-21T13:00:00.123Z,"
        " 1 not verifiable, not recovering without an action (left out of the preview): 5 refused by the provider"
        f" (a new login: {ADDRESS}, {ADDRESS}, {ADDRESS}, {_file('seat-b')}, {unstored}), 1 not usable without a"
        f" known end ({_file('seat-c')})"
    )
    assert "not recovering" not in found["lines"][1]
    assert found["lines"][-1] == f"Action needed: 2 ({ADDRESS}, {ADDRESS})"
    code, found = tool.run("subscriptions", "history", "--preview")
    assert code == 0, found
    assert [line["held"] for line in found["preview"]["lines"]] == [shown, []]
    # keys that are not a list of texts: a malformed answer, in `summary` and in `history --preview`
    for broken in ("x", [1]):
        for name in ("general", "fable"):
            answer[name]["preview"]["lines"][0]["held"] = [{"reason": "blocked", "count": 1, "subscriptions": broken}]
        for argv in (("summary",), ("history", "--preview")):
            code, found = tool.run("subscriptions", *argv)
            assert (code != 0, found["error"], found["reason"]) == (True, "hub_refused", "response_invalid"), argv


def test_a_held_subscription_gets_the_login_exactly_where_the_list_asks_for_it(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """The list's rule decides alone: a held record whose entry of `subscriptions list` asks for a login
    (`login_needed`, `check_needed`) gets the same command in `summary`, in both variants; one the platform renews
    (`renewing`) and the primary one get none.

    As the hub can send it: a record the provider refuses always has a need (`need_of`: its device's stored one, else
    `provider_refused`), so it is `login_needed`, `check_needed` or `renewing`, and held as `blocked` in both variants.
    Further records without a use are "View only"; the primary one is in "DFX Workspace"."""
    seed(hub, account)
    since = "2026-12-14T08:00:00.000Z"
    records = {
        "login_needed": add(hub, account.id, sealed(hub, account, body(name="L"), record_id=added(1))),
        "check_needed": add(hub, account.id, sealed(hub, account, body(name="C"), record_id=added(2))),
        "renewing": add(hub, account.id, sealed(hub, account, body(name="R"), record_id=added(3))),
    }
    needs = state_of(hub).needs
    needs[records["login_needed"]] = {"cause": "provider_refused", "blocker": "manual", "since": since}
    needs[records["check_needed"]] = {"cause": "token_expired", "blocker": "human_check", "since": since}
    needs[records["renewing"]] = {"cause": "token_refused", "blocker": None, "since": since}
    # the primary one needs a login as well, but `subscriptions list` gives it no login command: none here either
    needs[PRIMARY] = {"cause": "provider_refused", "blocker": "manual", "since": since}
    answer = json.loads(json.dumps(ANSWER))
    hold(answer, PRIMARY, category="workspace")
    for key in records.values():
        hold(answer, key)
    # in the hub's order: the newest change first, so the record added last leads
    refused = [row["key"] for row in answer["general"]["subscriptions"] if row["key"] in records.values()]
    assert refused == list(reversed(records.values()))
    for name in ("general", "fable"):
        lines = answer[name]["preview"]["lines"]
        lines[0]["held"] = [{"reason": "blocked", "count": 1, "subscriptions": [PRIMARY]}]
        lines[1]["held"] = [{"reason": "blocked", "count": len(refused), "subscriptions": refused}]
    state_of(hub).summary = answer
    beside(hub, account, answer)
    # the hub names the ones whose need names a blocker - never the renewing one
    assert_hub_order(answer, hub, account)
    asking = [records["check_needed"], records["login_needed"], PRIMARY]
    assert answer["owner_requests"]["subscriptions"] == asking
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    statuses = {item["id"]: item["status"] for item in listed["subscriptions"]}
    assert {status: statuses[key] for status, key in records.items()} == {status: status for status in records}
    assert statuses[PRIMARY] == "login_needed"
    login = {"login_needed", "check_needed"}
    expected = {
        PRIMARY: None,
        **{key: subsummary.login_command(key) if status in login else None for status, key in records.items()},
    }
    for argv in ((), ("--fable",)):
        code, found = tool.run("subscriptions", "summary", *argv)
        assert code == 0, found
        parts = [
            part
            for category in found["categories"]
            for item in category["not_recovering"]
            for part in item["subscriptions"]
        ]
        assert {part["id"]: part.get("next") for part in parts} == expected, argv
        assert found["lines"][-1] == f"Action needed: 3 ({ADDRESS}, {ADDRESS}, {ADDRESS})"


def test_the_subscriptions_that_need_an_action_are_the_hubs_with_the_lists_login(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """SUB-REFUSED: the hub names the subscriptions that ask the caller to act (`owner_requests`, the figure "Action
    needed" and the list "Waiting for your login or check" of the page) once for both variants. The tool gives the hub's
    `count` as it is and names each subscription as `not_recovering` does, in the hub's order, with the login command
    exactly where `subscriptions list` gives it, and ends its lines - and the list's `summary` - with the line "Action
    needed".

    As the hub can send it: the keys are the verified own records whose need names a blocker (`owner_keys`, in the order
    of the rows): the further ones the provider refused (login) or that wait for a check, and the primary one the
    provider refused - never the renewing one, the shared refused one or the one that does not verify."""
    seed(hub, account)
    since = "2026-12-14T08:00:00.000Z"
    records = {
        "L": add(hub, account.id, sealed(hub, account, body(name="L"), record_id=added(1))),
        "C": add(hub, account.id, sealed(hub, account, body(name="C"), record_id=added(2))),
        "R": add(hub, account.id, sealed(hub, account, body(name="R"), record_id=added(3))),
    }
    needs = state_of(hub).needs
    needs[records["L"]] = {"cause": "provider_refused", "blocker": "manual", "since": since}
    needs[records["C"]] = {"cause": "token_expired", "blocker": "human_check", "since": since}
    needs[records["R"]] = {"cause": "token_refused", "blocker": None, "since": since}
    needs[PRIMARY] = {"cause": "provider_refused", "blocker": "manual", "since": since}
    other = "0193002d-0000-7000-8000-00000000b0b0"
    answer = json.loads(json.dumps(ANSWER))
    hold(answer, PRIMARY, category="workspace")
    hold(answer, other, source="shared", category="workspace")
    for key in records.values():
        hold(answer, key)
    rows = [row["key"] for row in answer["general"]["subscriptions"]]
    asking = [key for key in rows if key in {records["L"], records["C"], PRIMARY}]
    refused = [key for key in rows if key in records.values()]
    for name in ("general", "fable"):
        lines = answer[name]["preview"]["lines"]
        lines[0]["held"] = [{"reason": "blocked", "count": 2, "subscriptions": [PRIMARY, other]}]
        lines[1]["held"] = [{"reason": "blocked", "count": len(refused), "subscriptions": refused}]
    state_of(hub).summary = answer
    beside(hub, account, answer)
    assert_hub_order(answer, hub, account)
    assert answer["owner_requests"] == {"count": len(asking), "subscriptions": asking}
    # every subscription by its address (owner order of 2026-12-23)
    names = {records["L"]: ADDRESS, records["C"]: ADDRESS, PRIMARY: ADDRESS}
    shown = [
        _row(
            key,
            names[key],
            # the primary one logs in in its credentials: `subscriptions list` gives it no login command
            **({} if key == PRIMARY else {"next": subsummary.login_command(key)}),
        )
        for key in asking
    ]
    line = f"Action needed: 3 ({', '.join(names[key] for key in asking)})"
    for argv in ((), ("--fable",)):
        code, found = tool.run("subscriptions", "summary", *argv)
        assert code == 0, found
        assert found["owner_requests"] == {"count": 3, "subscriptions": shown}, argv
        assert found["lines"][-1] == line
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    assert listed["summary"][-1] == line
    # an older hub sends none: no `owner_requests` and no line of it
    del answer["owner_requests"]
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    assert "owner_requests" not in found
    assert not any(text.startswith("Action needed") for text in found["lines"])
    # a malformed field is a malformed answer
    for broken in (
        "x",
        {"count": 1},
        # a truth value is no number, also where it would equal the number of the keys
        {"count": True, "subscriptions": [records["L"]]},
        {"count": 1, "subscriptions": "x"},
        {"count": 1, "subscriptions": [1]},
        # a count that is not the number of the keys
        {"count": 2, "subscriptions": [records["L"]]},
    ):
        answer["owner_requests"] = broken
        code, found = tool.run("subscriptions", "summary")
        assert (code != 0, found["error"], found["reason"]) == (True, "hub_refused", "response_invalid"), broken


def test_an_unreadable_token_file_that_needs_an_action_is_named_by_its_label() -> None:
    """A token file that cannot be read asks its operator (`owner_keys`): the tool names it as the page titles it - the
    sentence that names its label (`file`) - and gives no command, as it has no entry of `subscriptions list`."""
    key = "operator:seat-b"
    item: dict[str, Any] = {"key": key, "source": "operator", "provider": "claude", "verdict": "verified"}
    found = subsummary._owner_requests({"owner_requests": {"count": 1, "subscriptions": [key]}}, {key: item}, {})
    assert found == {"count": 1, "subscriptions": [_row(key, _file("seat-b"), "file")]}
    assert subsummary._asking_line(found) == f"Action needed: 1 ({_file('seat-b')})"
    assert subsummary._owner_requests({}, {}, {}) is None


def test_a_held_record_the_hub_would_not_hold_follows_the_list_rule_as_well(
    tool: Tool, hub: HubFake, account: User
) -> None:
    """Robustness only: the hub never holds an own further record that is `relogin`, `not_logged_in` or `logged_in` -
    held as `blocked` it always has a need (`need_of`), and without a block no limit leaves it not usable without a
    known end (`further_state`; a used-up week of Fable recovers at its latest reset, `outlook`). Should an answer name
    one all the same, the tool still follows the list's rule: the login command for `relogin` and `not_logged_in`, none
    for `logged_in`."""
    seed(hub, account)
    records = {
        "relogin": add(
            hub,
            account.id,
            sealed(hub, account, body(token=None, name="A", relogin="renewal_refused"), record_id=added(1)),
        ),
        "not_logged_in": add(hub, account.id, sealed(hub, account, body(token=None, name="O"), record_id=added(2))),
        "logged_in": add(hub, account.id, sealed(hub, account, body(name="G"), record_id=added(3))),
    }
    answer = json.loads(json.dumps(ANSWER))
    for key in records.values():
        hold(answer, key)
    keys = [row["key"] for row in answer["general"]["subscriptions"] if row["key"] in records.values()]
    for name in ("general", "fable"):
        answer[name]["preview"]["lines"][1]["held"] = [{"reason": "unknown_release", "count": 3, "subscriptions": keys}]
    state_of(hub).summary = answer
    beside(hub, account, answer)
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    statuses = {item["id"]: item["status"] for item in listed["subscriptions"]}
    assert {status: statuses[key] for status, key in records.items()} == {status: status for status in records}
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    [item] = found["categories"][1]["not_recovering"]
    assert {part["id"]: part.get("next") for part in item["subscriptions"]} == {
        records["relogin"]: subsummary.login_command(records["relogin"]),
        records["not_logged_in"]: subsummary.login_command(records["not_logged_in"]),
        records["logged_in"]: None,
    }


def test_a_held_key_the_hub_would_not_send_is_still_named_safely() -> None:
    """Robustness only: the hub holds only a verified subscription of its own list with a figure (`held_of`, `outlook`),
    so it never sends one that does not verify or a key outside `subscriptions[]`; the tool still names such a key
    without failing and never gives it a command."""
    key = "0193002d-0000-7000-8000-0000000000c1"
    refused: dict[str, Any] = {"key": key, "source": "record", "verdict": "unverifiable"}
    # its item names no provider: the one of its entry in the list is taken
    listed: dict[str, Any] = {"id": key, "provider": "claude", "primary": False, "status": "unverifiable"}
    unreadable = f"Address cannot be read: the subscription does not verify (subscription {key}) - log it in again."
    assert subsummary._held_one(key, {key: refused}, {key: listed}) == _row(key, unreadable, "unverifiable")
    # never a placeholder (owner order of 2026-12-23): one without an address says so with its ID
    unstored = subsummary._held_one(key, {}, {})
    assert unstored["title"].startswith(f"No address stored (subscription {key})")
    assert (unstored["name"], unstored["address_missing"]) == (unstored["title"], "none")
    # neither an item nor an entry names its provider: none is guessed
    assert unstored["provider"] is None


def test_only_the_login_command_of_the_listed_entry_is_taken() -> None:
    """`next` of a held subscription is the login command of its entry only: another command of the entry (a
    `duplicate` one's removal) or an entry without one gives none; a record the tool did not list is named like an
    unlisted record."""
    key = "0193002d-0000-7000-8000-0000000000c1"
    item: dict[str, Any] = {"key": key, "source": "record", "provider": "claude", "verdict": "verified"}
    login = subsummary.login_command(key)
    assert login == f"agent-platform subscriptions login --id {key}"
    listed: dict[str, Any] = {
        "id": key,
        "primary": False,
        "status": "login_needed",
        "name": "Own",
        "email": "own@example.com",
        "next": login,
    }
    assert subsummary._held_one(key, {key: item}, {key: listed}) == _row(key, "own@example.com", next=login)
    removal = {**listed, "next": f"agent-platform subscriptions remove --id {key}"}
    assert subsummary._held_one(key, {key: item}, {key: removal}) == _row(key, "own@example.com")
    other = {**listed, "next": subsummary.login_command("0193002d-0000-7000-8000-0000000000c2")}
    assert subsummary._held_one(key, {key: item}, {key: other}) == _row(key, "own@example.com")
    assert subsummary._held_one(key, {key: item}, {})["name"].startswith(f"No address stored (subscription {key})")


def test_a_reason_the_tool_does_not_know_is_named_as_the_hub_names_it() -> None:
    """A reason of a newer hub without a text of the tool is printed as the hub names it, never dropped."""
    section: Json = {
        "category": "workspace",
        "subscriptions": [],
        "groups": [],
        "counted": 0,
        "usable": 0,
        "headline": None,
        "next_release": None,
        "unverifiable": 0,
    }
    held = [{"reason": "blocked", "count": 1}, {"reason": "some_new_reason", "count": 2}]
    assert subsummary._sentence(section, [], held) == (
        "DFX Workspace: 0 subscriptions, no figure, not recovering without an action (left out of the preview):"
        " 1 refused by the provider (a new login), 2 some_new_reason"
    )
    # with the subscriptions behind it: their names in brackets
    named = [{"reason": "some_new_reason", "count": 2, "subscriptions": [{"name": "a"}, {"name": "b"}]}]
    assert subsummary._sentence(section, [], named).endswith(": 2 some_new_reason (a, b)")


def test_a_course_is_refused_for_an_unknown_range_or_without_it(tool: Tool, hub: HubFake, account: User) -> None:
    code, found = tool.run("subscriptions", "history", "--range", "2d")
    assert (code != 0, found["error"], found.get("reason")) == (True, "invalid_argument", "range")
    state_of(hub).summary = {**ANSWER, "general": {**ANSWER["general"], "history": None}}
    code, found = tool.run("subscriptions", "history")
    assert (code != 0, found["error"], found["reason"]) == (True, "hub_refused", "response_invalid")


def _ordered(name: str) -> Json:
    return {"id": name * 22, "state": "waiting"}


def test_the_figures_are_asked_for_again_until_the_hub_has_made_them(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SUB-SUMMARY-ORDER: an answer with an `order` holds no figures yet; the tool asks again with that order and the
    same query, with the one of the newest answer (the hub started a new one), and prints the figures once they are
    there."""
    seed(hub, account)
    pauses: list[float] = []
    monkeypatch.setattr(subsummary, "SLEEP", pauses.append)
    state_of(hub).summary = _page([7.5], None, 4)
    state_of(hub).summary_orders = [_ordered("a"), _ordered("a"), _ordered("b")]
    code, found = tool.run("subscriptions", "history")
    assert code == 0, found
    assert found["lines"][0]["points"][0]["free_percent"] == 7.5
    first, *rest = state_of(hub).summary_queries[-4:]
    assert "order" not in first
    assert rest == [{**first, "order": name * 22} for name in ("a", "a", "b")]
    assert pauses == list(subsummary.ORDER_PAUSES[:3])


def test_figures_the_hub_does_not_make_in_time_are_reported(
    tool: Tool, hub: HubFake, account: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(hub, account)
    monkeypatch.setattr(subsummary, "SLEEP", lambda _seconds: None)
    monkeypatch.setattr(subsummary, "ORDER_ASKS", 7)
    state_of(hub).summary_orders = [_ordered("a")] * 8
    code, found = tool.run("subscriptions", "summary")
    assert (code != 0, found["error"], found["reason"]) == (True, "hub_refused", "summary_waiting")
    assert state_of(hub).summary_orders == []


@pytest.mark.parametrize("order", ["x", None, {"state": "waiting"}, {"id": 5, "state": "waiting"}])
def test_a_malformed_order_is_refused(tool: Tool, hub: HubFake, account: User, order: Any) -> None:
    seed(hub, account)
    state_of(hub).summary_orders = [order]
    code, found = tool.run("subscriptions", "summary")
    assert (code != 0, found["error"], found["reason"]) == (True, "hub_refused", "response_invalid")


CURSOR = "Qm9vdGgtY3Vyc29yLXRlc3"


def _page(values: list[float], following: str | None, counted: int, *, restarted: bool = False) -> Json:
    """The fixture's answer as one page of its course (SUB-COURSE-PAGED): the first line of the course with `values`,
    `history_page` with the cursor of the next page (`following`) and the subscriptions counted so far of 4."""
    answer: Json = json.loads(json.dumps(ANSWER))
    for name in ("general", "fable"):
        line = answer[name]["history"]["lines"][0]
        line["values"] = values[: len(line["values"])] + line["values"][len(values) :]
    answer["history_page"] = {"next": following, "counted": counted, "total": 4, "restarted": restarted}
    return answer


def test_the_course_is_read_page_after_page_and_printed_once_complete(tool: Tool, hub: HubFake, account: User) -> None:
    """`history` follows `history_page.next` as `cursor` with the same span and prints the course of the last page,
    the one of every subscription; an earlier page's course is never printed."""
    seed(hub, account)
    first, last = _page([1.0], f"{CURSOR}.2", 2), _page([7.5], None, 4)
    state_of(hub).summary = first
    state_of(hub).summary_pages = {f"{CURSOR}.2": last}
    code, found = tool.run("subscriptions", "history")
    assert code == 0, found
    queries = state_of(hub).summary_queries
    assert "cursor" not in queries[-2]
    assert queries[-1] == {**queries[-2], "cursor": f"{CURSOR}.2"}
    assert found["lines"][0]["points"][0]["free_percent"] == 7.5
    # an older hub sends the whole course in one answer, without `history_page`; null says the same
    state_of(hub).summary_pages = {}
    older = {key: value for key, value in last.items() if key != "history_page"}
    for answer in (older, {**older, "history_page": None}):
        state_of(hub).summary = answer
        code, found = tool.run("subscriptions", "history")
        assert code == 0, found
        assert "note" not in found
        assert "cursor" not in state_of(hub).summary_queries[-1]
        assert found["lines"][0]["points"][0]["free_percent"] == 7.5


def test_a_course_the_hub_still_prepares_carries_a_note(tool: Tool, hub: HubFake, account: User) -> None:
    """`history_page.prepared` false (SUB-COURSE-PREPARED): the course is printed with `note`, and without it again once
    the hub has prepared it."""
    seed(hub, account)
    page = _page([7.5], None, 4)
    for prepared in (False, True):
        page["history_page"]["prepared"] = prepared
        state_of(hub).summary = page
        code, found = tool.run("subscriptions", "history")
        assert code == 0, found
        assert found.get("note") == (None if prepared else subsummary.UNPREPARED)
        assert found["lines"][0]["points"][0]["free_percent"] == 7.5


def test_a_course_that_keeps_starting_again_is_refused(tool: Tool, hub: HubFake, account: User) -> None:
    """Every page starts the course again (the subscriptions change between the pages): after `RESTARTS` the tool
    reports `course_changing` instead of a course; one restart less still ends with the complete course."""
    seed(hub, account)
    pages = {f"{CURSOR}.{n}": _page([1.0], f"{CURSOR}.{n + 1}", 2, restarted=True) for n in range(10)}
    state_of(hub).summary = _page([1.0], f"{CURSOR}.0", 2)
    state_of(hub).summary_pages = pages
    code, found = tool.run("subscriptions", "history")
    assert (code != 0, found["error"], found["reason"]) == (True, "hub_refused", "course_changing")
    cursors = [query.get("cursor") for query in state_of(hub).summary_queries]
    assert cursors[-(subsummary.RESTARTS + 2) :] == [None, *(f"{CURSOR}.{n}" for n in range(subsummary.RESTARTS + 1))]
    pages[f"{CURSOR}.{subsummary.RESTARTS - 1}"] = _page([3.0], None, 4, restarted=True)
    code, found = tool.run("subscriptions", "history")
    assert code == 0, found
    assert found["lines"][0]["points"][0]["free_percent"] == 3.0


@pytest.mark.parametrize(
    "page",
    [
        "x",
        {"next": None, "counted": 4, "total": 4},
        {"next": None, "counted": 4, "total": 4, "restarted": "no"},
        {"next": 5, "counted": 4, "total": 4, "restarted": False},
        {"next": None, "counted": 4, "total": 4, "restarted": False, "prepared": 1},
    ],
)
def test_a_malformed_page_of_the_course_is_refused(tool: Tool, hub: HubFake, account: User, page: Any) -> None:
    seed(hub, account)
    state_of(hub).summary = {**ANSWER, "history_page": page}
    code, found = tool.run("subscriptions", "history")
    assert (code != 0, found["error"], found["reason"]) == (True, "hub_refused", "response_invalid")


def test_a_share_as_the_page_writes_it() -> None:
    cases: list[tuple[float, str]] = [(33.25, "33.3%"), (33.24, "33.2%"), (100.0, "100%"), (0.04, "0%"), (12.0, "12%")]
    assert [subsummary.percent(value) for value, _text in cases] == [text for _value, text in cases]


def test_a_line_without_a_figure_or_a_time_it_is_free_again() -> None:
    section: Json = {
        "category": "workspace",
        "subscriptions": [],
        "groups": [],
        "counted": 0,
        "usable": 0,
        "headline": None,
        "next_release": None,
        "unverifiable": 0,
    }
    marks = [{"mark": mark, "at": None} for mark in (50, 75, 100)]
    assert subsummary._sentence(section, marks) == "DFX Workspace: 0 subscriptions, no figure"
    # the subscriptions that do not recover without an action end the line (the hub's `held`, ADR-091 section 3d)
    held = [{"reason": "blocked", "count": 3}, {"reason": "unknown_release", "count": 1}]
    assert subsummary._sentence(section, marks, held) == (
        "DFX Workspace: 0 subscriptions, no figure, not recovering without an action (left out of the preview):"
        " 3 refused by the provider (a new login), 1 not usable without a known end"
    )
    line: Json = {"category": "workspace", "provider": "claude", "held": held}
    variant: Json = {"preview": {"lines": [line, {"category": "view", "provider": "claude"}]}}
    [workspace] = subsummary._preview_lines(variant, "workspace")
    [view] = subsummary._preview_lines(variant, "view")
    shown = [subsummary._preview_line(found, {}, {}) for found in (workspace, view)]
    assert [(found["not_recovering"], found["free_again"]) for found in shown] == [(held, []), ([], [])]
    # a variant without a preview, or a preview without lines: no lines, so no milestones and none held, never an error
    bares: list[Json] = [{}, {"preview": {}}]
    for bare in bares:
        assert subsummary._preview_lines(bare, "workspace") == []
        assert (subsummary._per_line([], "free_again"), subsummary._per_line([], "not_recovering")) == ([], [])


@pytest.mark.parametrize("held", [True, False], ids=["listed", "not-listed"])
@pytest.mark.parametrize("form", FORMS)
def test_a_category_with_a_line_per_provider_shows_every_line_by_its_provider(
    tool: Tool, hub: HubFake, account: User, form: str, held: bool
) -> None:
    """While the hub has `multi_agent` on a category has a line of the preview per provider (the second agent
    program's own login beside the first program's subscriptions, `valid/second-program.json`). Every line counts:
    a blocked login of the second program is in `not_recovering` and in the category's line, named by its provider,
    and `free_again` holds every line's milestones, each with its provider - never the first line alone beside a
    `net_free` over both. The tool computes nothing: every item is the hub's. Its answer is the same from a hub before
    the one list (PR-3381), which names that login's source `program`."""
    state_of(hub).older = form == "older-hub"
    answer = json.loads((FIXTURES / "valid" / "second-program.json").read_text())
    general = answer["general"]
    claude, second = general["preview"]["lines"]
    assert (claude["provider"], second["provider"]) == ("claude", "openai")
    program = next(item["key"] for item in general["subscriptions"] if item["source"] == "program")
    blocked = {"reason": "blocked", "count": 1, "subscriptions": [program]}
    general["preview"]["lines"][1] = {**second, "held": [blocked]}
    state_of(hub).summary = {**answer, "fable": general}
    if held:
        second_login(hub, account, {"relogin": "logged_out", "email": "gpt@example.com"}, record_id=program)
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    [workspace] = found["categories"]
    # its address comes from the opened own login (owner order of 2026-12-23), as that of every own subscription; one
    # the list does not hold (removed in between) says why there is none; the login that ends it is the list's `next`
    named = (
        _row(program, "gpt@example.com", provider="openai", next=subsummary.login_command(program))
        if held
        else _row(program, subaddresses.missing("none", program)["title"], "none", provider="openai")
    )
    # every subscription of the category names its own provider beside the other program's (SUB-PROVIDER)
    shown = {item["key"]: item["provider"] for item in workspace["accounts"]}
    assert shown == {item["key"]: item["provider"] for item in general["subscriptions"]}
    assert (shown[program], set(shown.values())) == ("openai", {"claude", "openai"})
    assert workspace["not_recovering"] == [
        {"reason": "blocked", "count": 1, "subscriptions": [named], "provider": "openai"}
    ]
    assert workspace["free_again"] == [
        *({**mark, "provider": "claude"} for mark in claude["milestones"]),
        *({**mark, "provider": "openai"} for mark in second["milestones"]),
    ]
    assert [(line["provider"], line["name"]) for line in workspace["preview_lines"]] == [
        ("claude", "Claude"),
        ("openai", "ChatGPT"),
    ]
    assert workspace["preview_lines"][1]["not_recovering"] == [
        {"reason": "blocked", "count": 1, "subscriptions": [named]}
    ]
    assert workspace["preview_lines"][0]["not_recovering"] == []
    # the count of the category is told apart per provider
    claude_ones, second_ones = (len(group["subscriptions"]) for group in general["sections"][0]["groups"])
    counted = f"{claude_ones + second_ones} subscriptions ({claude_ones} Claude + {second_ones} ChatGPT)"
    assert workspace["line"].startswith(f"DFX Workspace: {counted}")
    # the line names each provider before what is its own
    assert (
        "ChatGPT: not recovering without an action (left out of the preview): 1 refused by the provider"
        in (workspace["line"])
    )
    assert "Claude: free again without further use: " in workspace["line"]
    assert workspace["net_free_percent"] == general["sections"][0]["headline"]["free_percent"]


def test_the_entries_by_their_address_or_why_they_show_none() -> None:
    item: dict[str, Any] = {"key": POOL, "source": "record", "verdict": "verified"}
    assert subsummary._naming(item, {POOL: {"email": "a@example.com", "name": "A"}}) == {"title": "a@example.com"}
    # never a placeholder (owner order of 2026-12-23): the reason as a field of its own beside the title
    assert subsummary._naming(item, {}) == subaddresses.missing("none", POOL)
    # a row of the summary carries both (11-agent-access.md), and `name` with the title for earlier readers
    unstored = subaddresses.missing("none", POOL)
    assert subsummary._named_fields(item, {}) == {"name": unstored["title"], **unstored}
    assert subsummary._named_fields(item, {POOL: {"email": "a@example.com"}}) == {
        "name": "a@example.com",
        "title": "a@example.com",
    }
    # the hub's reason of another owner's subscription is carried as it is, never folded into the text
    shared = {"key": POOL, "source": "shared", "verdict": "verified"}
    outside = subaddresses.missing("outside", POOL)
    assert subsummary._named_fields(shared, {POOL: outside}) == {"name": outside["title"], **outside}


def test_the_reason_of_a_title_reaches_the_rows_of_summary_and_history() -> None:
    """The titles handed to `overview` and `history` are namings (`naming_of`): a title with its reason keeps the reason
    as `address_missing` on the row, a title with an address clears a reason the entry carried before."""
    shared = {"key": POOL, "source": "shared", "verdict": "verified"}
    outside = subaddresses.missing("outside", POOL)
    by_id = subsummary._titled({}, {POOL: outside})
    assert subsummary._named_fields(shared, by_id) == {"name": outside["title"], **outside}
    by_id = subsummary._titled({POOL: {"id": POOL, **outside}}, {POOL: {"title": "b@example.com"}})
    assert subsummary._named_fields(shared, by_id) == {"name": "b@example.com", "title": "b@example.com"}
    stored = {"id": POOL, "title": "a@example.com", "address_fallback": subaddresses.TOKEN_UNREADABLE}
    by_id = subsummary._titled({POOL: stored}, {POOL: {"title": "b@example.com"}})
    assert subsummary._named_fields(shared, by_id) == {"name": "b@example.com", "title": "b@example.com"}
    # Review 2 of #2748: the reason of a stored address reaches the row and, where only a line names it, the line; a
    # login of the second provider, whose token cannot be decoded, is a row like any other own one
    login = {"id": POOL, "title": "kept@example.com", "address_fallback": subaddresses.TOKEN_UNREADABLE}
    item = {"key": POOL, "source": "record", "verdict": "verified"}
    row = {"name": "kept@example.com", "title": "kept@example.com", "address_fallback": "token_unreadable"}
    assert subsummary._named_fields(item, {POOL: login}) == row
    line = "kept@example.com [address_fallback: token_unreadable]"
    assert subsummary._asking_line({"count": 1, "subscriptions": [row]}) == f"Action needed: 1 ({line})"
    held = {"reason": "blocked", "count": 1, "subscriptions": [row]}
    assert subsummary._held_text(held) == f"1 refused by the provider (a new login: {line})"


@pytest.mark.parametrize("provider", ["claude", "openai"])
def test_an_own_subscription_is_named_by_its_opened_record_whatever_its_provider(provider: str) -> None:
    """An own row of the summary (source `record`): by the address of its opened record (owner order of 2026-12-23),
    else that it names none, with its ID and the repair; one the hub does not verify is never named by its claims."""
    item: dict[str, Any] = {"key": POOL, "source": "record", "provider": provider, "verdict": "verified"}
    assert subsummary._naming(item, {POOL: {"title": "gpt@example.com"}}) == {"title": "gpt@example.com"}
    assert subsummary._naming(item, {}) == subaddresses.missing("none", POOL)
    assert subsummary._naming({**item, "verdict": "unverifiable"}, {}) == subaddresses.missing("unverifiable", POOL)
