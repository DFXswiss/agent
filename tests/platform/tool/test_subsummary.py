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

from agent_platform import subsummary

from .conftest import Tool
from .fakes.account_views import grant_inviter, platform_entry
from .fakes.subscriptions import KIND, add, state_of
from .hubfake import HubFake, Json, User
from .test_subscriptions import _shared_row, body, reading, sealed

FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "api" / "subscriptions-summary.response"
ANSWER: Json = json.loads((FIXTURES / "valid" / "fixed-readings.json").read_text())
SHOWN: Json = json.loads(
    (Path(__file__).resolve().parents[1] / "hub" / "models" / "subscriptions-summary.shown.json").read_text()
)
PRIMARY, POOL, NAMED, VIEW, SKIPPED, UNOPENED = (f"0193002d-0000-7000-8000-0000000000a{n}" for n in range(1, 7))
NOW = datetime(2026, 12, 2, 12, 7, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch, hub: HubFake) -> None:
    monkeypatch.setattr(subsummary, "now_ms", lambda: int(NOW.timestamp() * 1000))
    state_of(hub).announce = True


ORG = "01930001-0000-7000-8000-0000000000aa"
"""An organization the user is not a member of."""


def own_org(hub: HubFake, account: User) -> str:
    """The user's own (private) organization."""
    return next(org.id for org in hub.orgs.values() if org.log.state.member(account.id) is not None)


def operator(hub: HubFake, account: User, org: str | None = None) -> None:
    """The platform log grants the user the role `operator` and an organization (the user's own by default) the
    operator's subscriptions."""
    grant_inviter(hub, account.id, "operator")
    platform_entry(hub, type="org_operator_subscriptions", org=org or own_org(hub, account), granted=True)


def seed(hub: HubFake, account: User) -> None:
    """The records of the fixture with their names; the one the hub skipped does not verify here either."""
    primary = sealed(hub, account, body(name="Main"), record_id=PRIMARY)
    hub.credentials[(account.id, KIND)] = {"record": primary, "version": 1}
    for record, name, use in (
        (POOL, "Zeta", {"pool": True, "orgs": []}),
        (NAMED, "seat-a", {"pool": False, "orgs": ["01930001-0000-7000-8000-0000000000aa"]}),
        (VIEW, "Look", {"pool": False, "orgs": []}),
        (UNOPENED, "alpha", {"pool": True, "orgs": []}),
    ):
        add(hub, account.id, sealed(hub, account, body(name=name, use=use), record_id=record))
    add(hub, account.id, sealed(hub, account, body(name="Forged"), record_id=SKIPPED, key=b"\x01" * 32))
    state_of(hub).summary = ANSWER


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
    assert (accounts[other]["name"], accounts[other]["shared"]) == ("shared-0000b0b0", True)
    assert (accounts[POOL]["name"], accounts[POOL]["shared"]) == ("Zeta", False)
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
    seed(hub, account)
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
    assert names[PRIMARY] == "own sessions"
    assert names[SKIPPED] == "not verifiable"
    assert names["operator:seat-b"] == "seat-b"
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
    seed(hub, account)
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
    `not_recovering`, and comes with the line of `history --preview`."""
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


def _settle(variant: Json, section: Json) -> None:
    """The figures of a section the tool reads, as the hub's `totals` gives them from its subscriptions: the mean of the
    counted figures (`headline`), in "DFX Workspace" how many are counted and usable, and the soonest release of one
    that is not usable (`next_release`)."""
    items = {item["key"]: item for item in variant["subscriptions"]}
    figures = [items[part["key"]]["figure"] for part in section["subscriptions"] if part["left"] is None]
    headline = None if not figures else {**section["headline"], "accounts": len(figures)}
    if headline is not None:
        headline["free_percent"] = sum(figure["free_percent"] for figure in figures) / len(figures)
    releases = [figure["at"] for figure in figures if not figure["usable"] and figure["at"] is not None]
    workspace = section["category"] == "workspace"
    section.update(
        headline=headline,
        counted=len(figures) if workspace else 0,
        usable=sum(1 for figure in figures if figure["usable"]) if workspace else 0,
        next_release=min(releases) if releases else None,
    )
    group = section["groups"][0]
    group.update({name: section[name] for name in ("headline", "counted", "usable", "next_release")})
    group["subscriptions"] = section["subscriptions"]


FILE = "operator:seat-c"
"""A token file its device reports used up without a release (`limited_files`: `exhausted`, `until` null)."""


def hold(answer: Json, key: str, *, source: str = "record", category: str = "view") -> None:
    """Shape a subscription of the hub's answer in both variants as the hub sends one it names in `held` (`held_of` over
    the rows of `subscriptions[]`; `outlook` holds only one with a figure, `_part`): verified and read, not usable
    without a known release at 0 % (`account_free`), counted in its section (`category`, for one that is not in the
    answer yet), whose figures follow (`_settle`). Blocked (`blocked`): a record or a shared one `exhausted` (`usage_of`
    of its `further_state`/`own_usage` with the block, no release), a token file `other` with its entry `blocked`
    (`file_row`). Not usable without a known end (`unknown_release`, only `FILE`): a token file whose entry is
    `exhausted` without `until` (`file_row`: `exhausted`, no release) and whose window is not used up, so `outlook`
    finds no reset that frees it. A new row goes where the hub puts it (`subscription_rows`: the records, newest change
    first, then the token files by label, then the shared ones), and its section keeps the order of the rows; a token
    file's entry and item agree as `operator_entry`, `file_row` and `subscription()` give them (a file that is not
    exhausted with an `until` is released at the reset of its fullest window)."""
    for variant in (answer["general"], answer["fable"]):
        rows: list[Json] = variant["subscriptions"]
        items = {item["key"]: item for item in rows}
        if key not in items:
            template = json.loads(json.dumps(items["operator:seat-b" if source == "operator" else VIEW]))
            items[key] = {**template, "key": key, "source": source, "category": category}
            rank = SOURCES.index(source)
            later = (
                index
                for index, row in enumerate(rows)
                if SOURCES.index(row["source"]) > rank
                or (source == "operator" and row["source"] == "operator" and row["key"] > key)
            )
            rows.insert(0 if source == "record" else next(later, len(rows)), items[key])
        item = items[key]
        figure = {"free_percent": 0.0, "usable": False, "at": None}
        endless = key == FILE
        state = "other" if item["source"] == "operator" and not endless else "exhausted"
        item.update(verdict="verified", unreadable=False, state=state, release=None, figure=figure)
        if "entry" in item:
            entry = {**item["entry"], "label": key.removeprefix("operator:"), "state": "blocked"}
            if endless:
                window = {"binds": True, "free": 50.0, "reset": False, "used_percent": 50.0}
                item["factors"] = [{**window, "resets_at": entry["resets_at"], "window": "fullest"}]
                entry.update(state="exhausted", until=None, used_percent=50.0, free_percent=50.0)
            entry["release_at"] = entry["resets_at"]
            item["entry"] = entry
        section = next(found for found in variant["sections"] if found["category"] == item["category"])
        parts = {part["key"]: part for part in section["subscriptions"]}
        parts[key] = {**parts.get(key, {"key": key}), "free_percent": 0.0, "left": None}
        order = [row["key"] for row in rows]
        section["subscriptions"] = sorted(parts.values(), key=lambda part: order.index(part["key"]))
        _settle(variant, section)


SOURCES = ("record", "operator", "shared")
"""The order of the hub's rows by source (`subscription_rows`)."""


def requested(answer: Json, needs: dict[str, Json]) -> list[str]:
    """The keys the hub names in `owner_requests` beside the rows of `answer` (`owner_keys` over `Row.asks`): every own
    record it verifies whose need of the list (`needs`) names a blocker and every token file that cannot be read, in the
    order of `subscriptions[]` (the same in both variants); never a shared one."""
    return [
        row["key"]
        for row in answer["general"]["subscriptions"]
        if (
            row["source"] == "record"
            and row["verdict"] == "verified"
            and needs.get(row["key"], {}).get("blocker") is not None
        )
        or (row["source"] == "operator" and not row["entry"]["readable"])
    ]


def assert_hub_order(answer: Json, needs: dict[str, Json] | None = None) -> None:
    """What the hub's order allows in both variants: the rows by source (`SOURCES`), the token files by label; every
    section's parts and every list of `held` keep the order of the rows (`held_of` walks them). With the needs of the
    list (`needs`, every test but the robustness ones) also `owner_requests`: exactly the keys `requested` gives, in the
    order of the rows, and their number."""
    if needs is not None:
        keys = requested(answer, needs)
        assert answer["owner_requests"] == {"count": len(keys), "subscriptions": keys}
    for variant in (answer["general"], answer["fable"]):
        rows = variant["subscriptions"]
        order = [row["key"] for row in rows]
        assert [SOURCES.index(row["source"]) for row in rows] == sorted(SOURCES.index(row["source"]) for row in rows)
        files = [row["key"] for row in rows if row["source"] == "operator"]
        assert files == sorted(files)
        lists = [[part["key"] for part in section["subscriptions"]] for section in variant["sections"]]
        lists += [item.get("subscriptions", []) for line in variant["preview"]["lines"] for item in line["held"]]
        for keys in lists:
            assert keys == sorted(keys, key=order.index), keys


def beside(hub: HubFake, account: User, answer: Json) -> None:
    """The answer of `GET /v1/me/subscriptions` the hub gives beside the summary `answer`: both are built from the same
    records, token files and `usable_by` (`agent_hub.subscriptions.summary`, ADR-788). The caller holds the role
    `operator` with a granted organization (`operator`), so the summary may list token files; every own record the
    summary counts as measured has a reading in the list (the primary record's under its owner) with the use the
    summary's figure shows; every row of source `shared` is a row of `shared`, usable through the pool, with the state
    of its summary item (not usable without a release: `usable` false, `release` null). The summary's
    `owner_requests` is the hub's from the same rows and the needs of the list (`requested`), so the pair is one the hub
    can send; call it once the needs are set."""
    operator(hub, account)
    found = state_of(hub)
    keys = requested(answer, found.needs)
    answer["owner_requests"] = {"count": len(keys), "subscriptions": keys}
    found.shared = []
    for item in answer["general"]["subscriptions"]:
        if item["measured_at"] is None:
            continue
        figure = item["figure"]
        used = 50.0 if figure is None else 100.0 - figure["free_percent"]
        if item["source"] == "record":
            found.readings[account.id if item["key"] == PRIMARY else item["key"]] = reading(used)
        elif item["source"] == "shared":
            state = {"usable": figure is not None and figure["usable"], "binding": None, "release": item["release"]}
            measured = {"used_percent": used, "resets_at": None, "fetched_at": item["measured_at"]}
            row = _shared_row(item["key"], measured, pool=True)
            found.shared.append({**row, "state": state, "fable_state": state})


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
    assert_hub_order(answer, needs)
    assert answer["owner_requests"]["subscriptions"] == [NAMED, PRIMARY]
    code, listed = tool.run("subscriptions", "list")
    assert code == 0, listed
    entries = {item["id"]: item for item in listed["subscriptions"]}
    assert (entries[POOL]["status"], "next" in entries[POOL]) == ("renewing", False)
    assert entries[PRIMARY]["next"] == f"agent-platform subscriptions remove --id {PRIMARY}"
    assert [item["id"] for group in listed["shared"] for item in group["subscriptions"]] == [other]
    code, found = tool.run("subscriptions", "summary")
    assert code == 0, found
    shown = [
        {
            "reason": "blocked",
            "count": 5,
            "subscriptions": [
                {"id": NAMED, "name": "seat-a", "next": f"agent-platform subscriptions login --id {NAMED}"},
                {"id": POOL, "name": "Zeta"},
                {"id": PRIMARY, "name": "own sessions"},
                {"id": "operator:seat-b", "name": "seat-b"},
                {"id": other, "name": "shared-0000b0b0"},
            ],
        },
        # not usable without a known end: a token file has no entry of `subscriptions list`, so no command
        {"reason": "unknown_release", "count": 1, "subscriptions": [{"id": FILE, "name": "seat-c"}]},
    ]
    assert [category["not_recovering"] for category in found["categories"]] == [shown, []]
    assert found["lines"][0] == (
        "DFX Workspace: 7 subscriptions, usable now: 0 of 6, net 0% free, 1 not verifiable, not recovering without an"
        " action (left out of the preview): 5 refused by the provider (a new login: seat-a, Zeta, own sessions,"
        " seat-b, shared-0000b0b0), 1 not usable without a known end (seat-c)"
    )
    assert "not recovering" not in found["lines"][1]
    assert found["lines"][-1] == "Action needed: 2 (seat-a, own sessions)"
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
        "login_needed": add(hub, account.id, sealed(hub, account, body(name="L"))),
        "check_needed": add(hub, account.id, sealed(hub, account, body(name="C"))),
        "renewing": add(hub, account.id, sealed(hub, account, body(name="R"))),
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
    assert_hub_order(answer, needs)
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
        assert found["lines"][-1] == "Action needed: 3 (C, L, own sessions)"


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
        "L": add(hub, account.id, sealed(hub, account, body(name="L"))),
        "C": add(hub, account.id, sealed(hub, account, body(name="C"))),
        "R": add(hub, account.id, sealed(hub, account, body(name="R"))),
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
    assert_hub_order(answer, needs)
    assert answer["owner_requests"] == {"count": len(asking), "subscriptions": asking}
    names = {records["L"]: "L", records["C"]: "C", PRIMARY: "own sessions"}
    shown = [
        {
            "id": key,
            "name": names[key],
            # the primary one logs in in its credentials: `subscriptions list` gives it no login command
            **({} if key == PRIMARY else {"next": subsummary.login_command(key)}),
        }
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
    """A token file that cannot be read asks its operator (`owner_keys`): the tool names it by its label and gives no
    command, as it has no entry of `subscriptions list`."""
    key = "operator:seat-b"
    item: dict[str, Any] = {"key": key, "source": "operator", "verdict": "verified"}
    found = subsummary._owner_requests({"owner_requests": {"count": 1, "subscriptions": [key]}}, {key: item}, {})
    assert found == {"count": 1, "subscriptions": [{"id": key, "name": "seat-b"}]}
    assert subsummary._asking_line(found) == "Action needed: 1 (seat-b)"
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
        "relogin": add(hub, account.id, sealed(hub, account, body(token=None, name="A", relogin="renewal_refused"))),
        "not_logged_in": add(hub, account.id, sealed(hub, account, body(token=None, name="O"))),
        "logged_in": add(hub, account.id, sealed(hub, account, body(name="G"))),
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
    listed: dict[str, Any] = {"id": key, "primary": False, "status": "unverifiable"}
    assert subsummary._held_one(key, {key: refused}, {key: listed}) == {"id": key, "name": "not verifiable"}
    assert subsummary._held_one(key, {}, {}) == {"id": key, "name": "unnamed"}


def test_only_the_login_command_of_the_listed_entry_is_taken() -> None:
    """`next` of a held subscription is the login command of its entry only: another command of the entry (a
    `duplicate` one's removal) or an entry without one gives none; a record the tool did not list is named like an
    unlisted record."""
    key = "0193002d-0000-7000-8000-0000000000c1"
    item: dict[str, Any] = {"key": key, "source": "record", "verdict": "verified"}
    login = subsummary.login_command(key)
    assert login == f"agent-platform subscriptions login --id {key}"
    listed: dict[str, Any] = {"id": key, "primary": False, "status": "login_needed", "name": "Own", "next": login}
    assert subsummary._held_one(key, {key: item}, {key: listed}) == {"id": key, "name": "Own", "next": login}
    removal = {**listed, "next": f"agent-platform subscriptions remove --id {key}"}
    assert subsummary._held_one(key, {key: item}, {key: removal}) == {"id": key, "name": "Own"}
    other = {**listed, "next": subsummary.login_command("0193002d-0000-7000-8000-0000000000c2")}
    assert subsummary._held_one(key, {key: item}, {key: other}) == {"id": key, "name": "Own"}
    assert subsummary._held_one(key, {key: item}, {}) == {"id": key, "name": "unnamed"}


def test_a_reason_the_tool_does_not_know_is_named_as_the_hub_names_it() -> None:
    """A reason of a newer hub without a text of the tool is printed as the hub names it, never dropped."""
    section: Json = {
        "category": "workspace",
        "subscriptions": [],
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


def test_a_share_as_the_page_writes_it() -> None:
    cases: list[tuple[float, str]] = [(33.25, "33.3%"), (33.24, "33.2%"), (100.0, "100%"), (0.04, "0%"), (12.0, "12%")]
    assert [subsummary.percent(value) for value, _text in cases] == [text for _value, text in cases]


def test_a_line_without_a_figure_or_a_time_it_is_free_again() -> None:
    section: Json = {
        "category": "workspace",
        "subscriptions": [],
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
    variant: Json = {"preview": {"lines": [{"category": "workspace", "held": held}, {"category": "view"}]}}
    assert (subsummary._held(variant, "workspace"), subsummary._held(variant, "view")) == (held, [])
    # a variant without a preview, or a preview without lines: no milestones and none held, never an error
    bares: list[Json] = [{}, {"preview": {}}]
    for bare in bares:
        assert (subsummary._held(bare, "workspace"), subsummary._milestones(bare, "workspace")) == ([], [])


def test_the_entries_without_a_name_or_with_their_address() -> None:
    item: dict[str, Any] = {"key": POOL, "source": "record", "verdict": "verified"}
    assert subsummary._name(item, {POOL: {"email": "a@example.com"}}) == "a@example.com"
    assert subsummary._name(item, {}) == "unnamed"
