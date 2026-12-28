"""Answers of `GET /v1/me/subscriptions/summary` and of `GET /v1/me/subscriptions` beside it, as the hub sends them,
for the tests of the tool (`test_subsummary.py`, `test_subscriptions.py`).

The base is the shared fixture `contracts/fixtures/api/subscriptions-summary.response/valid/fixed-readings.json`, an
answer of the real hub for fixed readings (`tests/platform/hub/models/test_subscription_summary.py`), with its records
(`seed`). `hold` shapes a subscription as the hub sends one it holds, `beside` gives the list beside an answer and the
answer's `owner_requests` from the list's needs (`requested`), and `assert_hub_order` checks what the hub's order of
rows allows and, with the list, that both answers come from the same readings (`assert_list_pair`) - so a test's pair
of answers passes these checks of what the hub can send (`assert_hub_order` names what they leave out)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from agent_hub.crypto.encoding import parse_time
from agent_hub.models import limits
from agent_hub.models.quotas import further_usage, is_fable
from agent_hub.subscriptions import summary as hub_summary

from .fakes.account_views import grant_inviter, platform_entry
from .fakes.subscriptions import KIND, add, list_rows, state_of
from .hubfake import HubFake, Json, User
from .test_subscriptions import _shared_row, body, sealed

FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "api" / "subscriptions-summary.response"
ANSWER: Json = json.loads((FIXTURES / "valid" / "fixed-readings.json").read_text())
PRIMARY, POOL, NAMED, VIEW, SKIPPED, UNOPENED = (f"0193002d-0000-7000-8000-0000000000a{n}" for n in range(1, 7))


def added(n: int) -> str:
    """The ID of the `n`-th record a test adds to the fixture's: above the fixture's IDs and rising with `n`, so the one
    added last leads the hub's order of the records (`owner_records`: newest change first, then the ID descending; the
    fake gives every record of one answer the same time, `list_rows`)."""
    return f"0193002d-0000-7000-8000-0000000000c{n}"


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
    """The totals of a section, as the hub's `totals` gives them from its subscriptions: the mean of the figures of the
    parts with one, their number and the earliest reading of them (`headline`); in "DFX Workspace" how many are counted
    (every verified one; a view row is never counted), how many of them have an unreadable reading and how many are
    usable (their state `usable`); how many are view only and how many are not verified; and the soonest release after
    the time of the answer (`at`, the preview's `from`) of a counted one whose state is `exhausted` (`next_release`)."""
    items = {item["key"]: item for item in variant["subscriptions"]}
    members = [items[part["key"]] for part in section["subscriptions"]]
    figured = [items[part["key"]] for part in section["subscriptions"] if part["left"] is None]
    figures = [item["figure"] for item in figured]
    headline = None
    if figures:
        headline = {
            "free_percent": sum(figure["free_percent"] for figure in figures) / len(figures),
            "accounts": len(figures),
            "measured_at": hub_summary.when(min(hub_summary.ms_text(item["measured_at"]) for item in figured)),
        }
    counted = [item for item in members if item["verdict"] == "verified"] if section["category"] == "workspace" else []
    now = hub_summary.ms(variant["preview"]["from"])
    assert now is not None
    releases = [
        at
        for at in (hub_summary.ms(item["release"]) for item in counted if item["state"] == "exhausted")
        if at is not None and at > now
    ]
    section.update(
        headline=headline,
        unreadable=sum(1 for item in counted if item["measured_at"] is not None and item["unreadable"]),
        counted=len(counted),
        view_only=sum(1 for item in members if item["category"] == "view"),
        unverifiable=sum(1 for item in members if item["verdict"] != "verified"),
        usable=sum(1 for item in counted if item["state"] == "usable"),
        next_release=hub_summary.when(min(releases)) if releases else None,
        total=len(members),
        left_out={
            reason: sum(1 for part in section["subscriptions"] if part["left"] == reason)
            for reason in hub_summary.LEFT_OUT
        },
    )
    group = section["groups"][0]
    totals = ("headline", "unreadable", "counted", "view_only", "unverifiable", "usable", "next_release")
    group.update({name: section[name] for name in (*totals, "total", "left_out")})
    group["subscriptions"] = section["subscriptions"]


FILE = "operator:seat-c"
"""A token file its device reports used up without a release (`limited_files`: `exhausted`, `until` null)."""

SOURCES = ("record", "operator", "shared")
"""The order of the hub's rows by source (`subscription_rows`)."""


def hold(answer: Json, key: str, *, source: str = "record", category: str = "view") -> None:
    """Shape a subscription of the hub's answer in both variants as the hub sends one it names in `held` (`held_of` over
    the rows of `subscriptions[]`; `outlook` holds only one with a figure, `_part`): verified and read, not usable at
    0 % (`account_free`), counted in its section (`category`, for one that is not in the answer yet), whose figures
    follow (`_settle`). Blocked (`blocked`): a record or a shared one `exhausted` (`usage_of` of its
    `further_state`/`own_usage` with the block) with the release the hub's rule gives for its listed windows and the
    block alone (`blocked_usage`; the block itself has no end, and the stubs give the row no other limit), the same as
    the figure's `at`; a token file `other` with its entry `blocked` and no release (`file_row`). Not usable without a
    known end (`unknown_release`, only `FILE`): a token file whose entry is `exhausted` without `until` (`file_row`:
    `exhausted`, no release) and whose window, also its part for Fable, is not used up, so `outlook` finds no reset that
    frees it in either variant. A new row goes where the hub puts it (`subscription_rows`: the records, newest change
    first, then the token files by label, then the shared ones), and its section keeps the order of the rows; a token
    file's entry and item agree as `operator_entry`, `file_row` and `subscription()` give them (a file that is not
    exhausted with an `until` is released at the reset of its fullest window).

    These are the only fields it shapes: the row of `subscriptions[]` (its place, `verdict`, `unreadable`, `state`,
    `release`, `figure`, for a token file `entry` and, for `FILE`, `factors`) and its section (its `subscriptions` and
    every total with its group, `_settle`). The variant's `orders` and `history` and every line of `preview` (`x`,
    `values`, `milestones`, `held`) stay as they are (the record that does not verify, `SKIPPED`, is never held). A
    test that names held keys sets `held` itself, and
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
                # its part for Fable as `operator_entry` gives it for the same window: not used up, no release
                entry["fable"] = {"used_percent": 50.0, "resets_at": entry["resets_at"], "release": None}
            entry["release_at"] = entry["resets_at"]
            item["entry"] = entry
        section = next(found for found in variant["sections"] if found["category"] == item["category"])
        parts = {part["key"]: part for part in section["subscriptions"]}
        part = parts.get(key, {"key": key, "provider": item["provider"]})
        parts[key] = {**part, "free_percent": 0.0, "left": None}
        order = [row["key"] for row in rows]
        section["subscriptions"] = sorted(parts.values(), key=lambda part: order.index(part["key"]))
    # the release of a blocked record or shared one, once both variants hold its row (its listed reading is the one
    # reading of both, `listed_reading`)
    for name in ("general", "fable"):
        variant = answer[name]
        item = next(found for found in variant["subscriptions"] if found["key"] == key)
        if item["source"] != "operator":
            reading = listed_reading(answer, key)
            release = _release(blocked_usage([] if reading is None else reading["windows"], answer["at"], name))
            item.update(release=release, figure={**item["figure"], "at": release})
        section = next(found for found in variant["sections"] if found["category"] == item["category"])
        _settle(variant, section)


def blocked_usage(windows: list[Json], at: str, variant: str, *, blocked: bool = True) -> Json:
    """The `state` (`fable_state` in the variant `fable`) the hub gives a further subscription with these listed windows
    at the time of the answer `at`, with a `blocked` limit without an end (`blocked`) or none: `further_usage` - the
    rule of `subscription_state`: the latest of the block's "now" and every later reset of a used-up counted window
    (with `fable` also the week of Fable; with `fable` "now" whenever a used-up counted window names no reset), shown
    as none when that is "now". The primary record's `own_usage` (`own_release`) gives the same for its block as long
    as the device reported no limit (`hub.quota_limit`), else the later release of both. The stubs keep no other limit
    - a streak or `retry_after` mark, a deferral, the primary record's device limit (`quota_limit`) - which would
    exhaust a record with that limit's end."""
    now = parse_time(at)
    limit = limits.Limit("blocked", limits.BLOCKED, now, None, None, UUID(int=0)) if blocked else None
    return further_usage(windows, now, limit, fable=variant == "fable")


def _release(usage: Json) -> str | None:
    """The `release` of a row of the summary from a list `state` (`usage_of`, `when`)."""
    return hub_summary.when(hub_summary.ms(usage["release"]))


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


def _items(answer: Json, key: str) -> list[Json]:
    """The item of `key` in each variant of `answer` that names it."""
    return [item for name in ("general", "fable") for item in answer[name]["subscriptions"] if item["key"] == key]


def listed_reading(answer: Json, key: str, *, device: bool = True) -> Json | None:
    """The reading of `key` in `GET /v1/me/subscriptions` beside `answer`: the one reading both variants of its item
    come from (`rows_for` and `usage.shared_rows` read one reading per subscription, the summary reads the same,
    `reading_of`). None when the item has no measurement (`measured_at` null) or carries a token file's reading
    (`by_file`: a record named like a token file takes the file's reading only when it has none of its own,
    `subscription_rows`). Else `fetched_at` is the item's `measured_at`, `unreadable` its `unreadable`, and the windows
    are every window either variant names - the counted ones (`factors`) and the others (`uncounted`) of the general
    variant, which leaves out the week of Fable, and the counted ones of the variant `fable`, which keeps it -, each as
    the list names a window (`window`, `used_percent`, `resets_at`, `severity` null), ordered by name as the hub orders
    the primary record's. `device`: with the measuring device (an own record); a shared one's reading comes without it
    (`without_device`)."""
    items = _items(answer, key)
    first = items[0]
    if first["measured_at"] is None or first["by_file"]:
        return None
    windows: dict[str, Json] = {}
    for item in items:
        for window in [*item["factors"], *item["uncounted"]]:
            windows[window["window"]] = {
                "window": window["window"],
                "used_percent": window["used_percent"],
                "resets_at": window["resets_at"],
                "severity": None,
            }
    found: Json = {"fetched_at": first["measured_at"], "unreadable": first["unreadable"]}
    if device:
        found["device_id"] = str(UUID(int=0))
    return {**found, "windows": [windows[name] for name in sorted(windows)]}


def _limit(item: Json, windows: list[Json], now: datetime, *, fable: bool) -> limits.Limit | None:
    """The limit the stubs give a shared subscription: a `blocked` limit without an end for an `exhausted` one its
    windows alone do not make so (`further_usage` without a limit is usable); None for any other - also for one `hold`
    blocks whose windows alone exhaust it, which the hub would hold as `blocked` only with such a limit."""
    if item["state"] != "exhausted" or not further_usage(windows, now, None, fable=fable)["usable"]:
        return None
    return limits.Limit(item["key"], limits.BLOCKED, now, None, None, UUID(int=0))


def listed_state(answer: Json, key: str, *, fable: bool) -> Json:
    """`state` (with `fable` `fable_state`) of a shared row beside `answer`: `further_usage` over the windows of its
    reading (`listed_reading`) at the time of the answer (`at`), with the limit `hold` stands for (`_limit`)."""
    item = next(item for item in answer["fable" if fable else "general"]["subscriptions"] if item["key"] == key)
    now = parse_time(answer["at"])
    reading = listed_reading(answer, key, device=False)
    windows = [] if reading is None else reading["windows"]
    return further_usage(windows, now, _limit(item, windows, now, fable=fable), fable=fable)


def _hub_view(reading: Json, *, fable: bool, now: int) -> Json:
    """What the hub makes of a list reading in a variant (`reading_of`, `for_fable`, `subscription`)."""
    read = hub_summary.reading_of(reading)
    assert read is not None
    windows = [
        window
        for window in read.windows
        if (hub_summary.counts(window.window) if fable else not is_fable(window.window))
    ]

    def shown(window: hub_summary.Window) -> Json:
        return {"window": window.window, "used_percent": window.used, "resets_at": hub_summary.when(window.resets)}

    return {
        "measured_at": hub_summary.when(read.at),
        "unreadable": read.unreadable,
        "factors": [
            {**shown(factor.window), "free": factor.free, "reset": factor.reset, "binds": factor.binds}
            for factor in hub_summary.factors(windows, now)
        ],
        "uncounted": [shown(window) for window in hub_summary.uncounted(windows)],
    }


def _assert_record_state(item: Json, reading: Json | None, at: str, variant: str) -> None:
    """The `state` and `release` of a verified own record of the summary as the hub's functions give them for its
    listed windows (`further_state`, `own_usage`, `usage_of`): none without a reading and a limit; `usable` only where
    its windows alone leave it usable; `exhausted` with the release `blocked_usage` gives - the same with or without a
    block wherever the windows alone exhaust it, and with a block otherwise. The stubs keep no other limit - a streak
    or `retry_after` mark, a deferral, the primary record's device limit (`quota_limit`) - which would exhaust a record
    with that limit's end; such a stub fails this check."""
    windows = [] if reading is None else reading["windows"]
    if item["state"] is None:
        assert reading is None, item["key"]
    elif item["state"] == "usable":
        assert blocked_usage(windows, at, variant, blocked=False)["usable"], item["key"]
        assert item["release"] is None, item["key"]
    else:
        assert item["state"] == "exhausted", item["key"]
        assert item["release"] == _release(blocked_usage(windows, at, variant)), item["key"]


def assert_list_pair(answer: Json, hub: HubFake, account: User) -> None:
    """The list of the fake hub (`state_of(hub)`) and `answer` come from the same readings, as the hub sends them: in
    both variants every own record and every shared subscription of `answer` has the list reading the hub makes its
    item from - none for an item without a measurement or with a token file's reading (`by_file`), else one from which
    the hub's own functions give exactly the item's `measured_at`, `unreadable`, `factors` and `uncounted` -; a shared
    one's comes without the measuring device, and its `state` and `fable_state` give the item's `state` and `release`
    (`usage_of`); a verified own record's `state` and `release` are the ones the hub's functions give for its listed
    windows with or without a block (`_assert_record_state`: the stubs keep no other limit that would exhaust a record
    with its end, and such a stub fails this check); an exhausted row's figure is free again at its release. The fake
    list names no `state` of an own record (the tool reads none), so that is checked against the windows."""
    found = state_of(hub)
    # the own records in the hub's order (`owner_records`: newest change first, then the ID descending), which
    # `rows_for` keeps in the list and `_records`, `subscription_rows` and `owner_keys` keep in the summary
    listed = list_rows(hub, account.id)
    hub_order = [
        str(row["id"])
        for row in sorted(listed, key=lambda row: (parse_time(row["updated_at"]), str(row["id"])), reverse=True)
    ]
    assert [str(row["id"]) for row in listed] == hub_order
    # `need_of`: an unreadable reading always comes with a need (the device's stored one, `provider_refused`, or else
    # `unreadable` with the blocker `manual` since the reading)
    for row in listed:
        if row["reading"] is not None and row["reading"]["unreadable"]:
            assert row["need"] is not None, row["id"]
    for name in ("general", "fable"):
        records = [row["key"] for row in answer[name]["subscriptions"] if row["source"] == "record"]
        assert records == [key for key in hub_order if key in records], name
    shared = {row["id"]: row for row in found.shared or []}
    now = hub_summary.ms(answer["at"])
    assert now is not None
    for fable in (False, True):
        for item in answer["fable" if fable else "general"]["subscriptions"]:
            if item["source"] == "operator":
                continue
            if item["source"] == "shared":
                row = shared[item["key"]]
                reading = row["reading"]
                assert reading is None or "device_id" not in reading
                usage = hub_summary.usage_of(row["fable_state" if fable else "state"], fable=fable)
                assert usage is not None
                assert (usage.state, hub_summary.when(usage.release)) == (item["state"], item["release"]), item["key"]
            else:
                reading = found.readings.get(account.id if item["key"] == PRIMARY else item["key"])
                if item["verdict"] == "verified" and not item["by_file"]:
                    _assert_record_state(item, reading, answer["at"], "fable" if fable else "general")
            if item["state"] == "exhausted" and item["figure"] is not None:
                assert item["figure"]["at"] == item["release"], item["key"]
            if item["measured_at"] is None or item["by_file"]:
                assert reading is None, item["key"]
                continue
            assert reading is not None, item["key"]
            view = _hub_view(reading, fable=fable, now=now)
            assert view == {name: item[name] for name in view}, item["key"]


def _item_row(item: Json, *, blocked: bool) -> hub_summary.Row:
    """The hub's row behind a record's or a shared one's item of one variant (as `for_fable` gave it): its reading
    from `measured_at`, `unreadable` and the windows of `factors` and `uncounted`, its state and release; `blocked` as
    the caller names it (the fake keeps no limits)."""
    windows = tuple(
        hub_summary.Window(window["window"], float(window["used_percent"]), hub_summary.ms(window["resets_at"]))
        for window in [*item["factors"], *item["uncounted"]]
    )
    at = hub_summary.ms(item["measured_at"])
    return hub_summary.Row(
        key=item["key"],
        source=item["source"],
        category=item["category"],
        verdict=item["verdict"],
        reading=None if at is None else hub_summary.Reading(at, item["unreadable"], windows),
        usage=None
        if item["state"] is None
        else hub_summary.Usage(item["state"], None, hub_summary.ms(item["release"])),
        fable_usage=None,
        fable_windows=None,
        name=None,
        entry=None,
        by_file=item["by_file"],
        blocked=blocked,
    )


def assert_files_and_held(answer: Json) -> None:
    """In both variants: every token file's item is exactly the one the hub's own functions make of its `entry`
    (`file_row`, `for_fable`, `subscription()`: its state, release, figure, factors and every other field), and its row
    is held by the hub's `outlook` exactly when `held` of the preview names it, with that reason. Every record or shared
    one `held` names is held by `outlook` for that reason, from the row of its item (`_item_row`): one named `blocked`
    has a part (`_part`: verified, read, readable, a figure) - why it is blocked is a limit the fake does not keep -,
    one named `unknown_release` is not usable without a release and without a used-up counted window that resets."""
    now = hub_summary.ms(answer["at"])
    assert now is not None
    for name in ("general", "fable"):
        variant = answer[name]
        held = {
            key: item["reason"]
            for line in variant["preview"]["lines"]
            for item in line["held"]
            for key in item.get("subscriptions", [])
        }
        for item in variant["subscriptions"]:
            if item["source"] == "operator":
                row = hub_summary.for_fable([hub_summary.file_row(item["entry"])], name == "fable")[0]
                assert hub_summary.subscription(row, now) == item, (name, item["key"])
            elif item["key"] in held:
                row = _item_row(item, blocked=held[item["key"]] == hub_summary.HELD_BLOCKED)
            else:
                continue
            found = hub_summary.outlook(row, now)
            assert (None if found is None else found.held) == held.get(item["key"]), (name, item["key"])


def assert_hub_order(answer: Json, hub: HubFake | None = None, account: User | None = None) -> None:
    """What the hub's order allows in both variants: the rows by source (`SOURCES`), the token files by label; every
    section's parts and every list of `held` keep the order of the rows (`held_of` walks them). With the fake hub and
    its user (`hub`, `account`; every test but the robustness ones) also the list beside it: `owner_requests` is exactly
    the keys `requested` gives from the needs of the list, in the order of the rows, with their number, and the
    readings of the list are those of the answer (`assert_list_pair`); and every token file's row and every row `held`
    names are the hub's (`assert_files_and_held`).

    Not checked here: why a record or a shared one is blocked (a limit, of which the fake keeps none); whether `outlook`
    holds a record or a shared one that `held` does not name; the totals and headlines of the sections; `orders`; the
    values and milestones of `preview`; `ahead`; `history`; the category of a record (its sealed use)."""
    if hub is not None:
        assert account is not None
        keys = requested(answer, state_of(hub).needs)
        assert answer["owner_requests"] == {"count": len(keys), "subscriptions": keys}
        assert_list_pair(answer, hub, account)
        assert_files_and_held(answer)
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
    `operator` with a granted organization (`operator`), so the summary may list token files. Every own record of the
    summary gets the reading its item comes from (`listed_reading`; the primary record's under its owner): none for one
    without a measurement or with a token file's reading (`by_file`). Every row of source `shared` is a row of
    `shared`, usable through the pool, with its reading without the measuring device and the `state` and `fable_state`
    the hub derives from it (`listed_state`; `hold`'s blocked one: not usable, with the release `blocked_usage` gives).
    The fake list names no `state` of an own record (the tool reads none). The summary's `owner_requests` is the hub's
    from the same rows and the needs of the list (`requested`), so the pair passes `assert_hub_order`; call it once the
    needs are set (`grant` false for a later answer of the same test: the platform log grants the role once)."""
    if grant:
        operator(hub, account)
    found = state_of(hub)
    keys = requested(answer, found.needs)
    answer["owner_requests"] = {"count": len(keys), "subscriptions": keys}
    found.shared = []
    for item in answer["general"]["subscriptions"]:
        if item["source"] == "record":
            found.readings[account.id if item["key"] == PRIMARY else item["key"]] = listed_reading(answer, item["key"])
        elif item["source"] == "shared":
            # the address of a pool's row sealed for an organization the caller is no member of: it does not open here
            row: dict[str, Any] = _shared_row(
                item["key"],
                listed_reading(answer, item["key"], device=False),
                pool=True,
                address={"sealed": {"org_id": added(9), "epoch": 1, "sealed": "A" * 86}},
            )
            row.update(
                state=listed_state(answer, item["key"], fable=False),
                fable_state=listed_state(answer, item["key"], fable=True),
            )
            found.shared.append(row)
