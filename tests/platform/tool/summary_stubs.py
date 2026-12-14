"""Answers of `GET /v1/me/subscriptions/summary` and of `GET /v1/me/subscriptions` beside it, as the hub sends them,
for the tests of the tool (`test_subsummary.py`, `test_subscriptions.py`).

The base is the shared fixture `contracts/fixtures/api/subscriptions-summary.response/valid/fixed-readings.json`, an
answer of the real hub for fixed readings (`tests/platform/hub/models/test_subscription_summary.py`), with its records
(`seed`). `hold` shapes a subscription as the hub sends one it holds, `beside` gives the list beside an answer and the
answer's `owner_requests` from the list's needs (`requested`), and `assert_hub_order` checks what the hub's order of
rows allows - so a test's pair of answers is one the hub can send."""

from __future__ import annotations

import json
from pathlib import Path

from .fakes.account_views import grant_inviter, platform_entry
from .fakes.subscriptions import KIND, add, state_of
from .hubfake import HubFake, Json, User
from .test_subscriptions import _shared_row, body, reading, sealed

FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "api" / "subscriptions-summary.response"
ANSWER: Json = json.loads((FIXTURES / "valid" / "fixed-readings.json").read_text())
PRIMARY, POOL, NAMED, VIEW, SKIPPED, UNOPENED = (f"0193002d-0000-7000-8000-0000000000a{n}" for n in range(1, 7))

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

SOURCES = ("record", "operator", "shared")
"""The order of the hub's rows by source (`subscription_rows`)."""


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
    exhausted with an `until` is released at the reset of its fullest window).

    These are the only fields it shapes: the row of `subscriptions[]` (its place, `verdict`, `unreadable`, `state`,
    `release`, `figure`, for a token file `entry` and, for `FILE`, `factors`) and its section (its `subscriptions`,
    `headline`, `counted`, `usable`, `next_release` and its group). The variant's `orders` and `history`, every line of
    `preview` (`x`, `values`, `milestones`, `held`) and the section's `unreadable`, `unverifiable` and `view_only` stay
    as they are; the last three stay true because a held key is verified and readable in the fixture or new (the
    record that does not verify, `SKIPPED`, is never held). A test that names held keys sets `held` itself, and
    `milestones` where it asserts a category's line; the tool's tests assert no other of these fields of an answer
    `hold` shaped: they sort by name (no `orders`), and of `history --preview` they assert only `held`, never the points
    (`values`)."""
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


def beside(hub: HubFake, account: User, answer: Json, *, grant: bool = True) -> None:
    """The answer of `GET /v1/me/subscriptions` the hub gives beside the summary `answer`: both are built from the same
    records, token files and `usable_by` (`agent_hub.subscriptions.summary`, ADR-788). The caller holds the role
    `operator` with a granted organization (`operator`), so the summary may list token files; every own record the
    summary counts as measured has a reading in the list (the primary record's under its owner) with the use the
    summary's figure shows; every row of source `shared` is a row of `shared`, usable through the pool, with the state
    of its summary item (not usable without a release: `usable` false, `release` null). The summary's
    `owner_requests` is the hub's from the same rows and the needs of the list (`requested`), so the pair is one the hub
    can send; call it once the needs are set (`grant` false for a later answer of the same test: the platform log
    grants the role once)."""
    if grant:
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
