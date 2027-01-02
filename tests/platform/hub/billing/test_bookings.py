"""U-HUB-billing (bookings): token and runtime charges from the outbox - the four cases of idea 46, the price version
at the measurement time, replays without a second charge, rights and limits of `runtime` items, the pending charges
and the daily sums (12-billing.md sections 3, 4 and 7, ADR-062 sections 1, 3 and 4)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from tests.platform.hub.billing.support import FLASH, Bill, price_list
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import item, usage_body
from tests.platform.kind_cases import each_kind

TOKENS = {"input_tokens": 1_000_000, "output_tokens": 100_000, "cache_read_tokens": 0, "cache_write_tokens": 0}
FLASH_PLATFORM = 445_200  # (300000 + 120000) x 1.06


def _scene(bill: Bill, access: str | None = "platform", *, platform: bool = True, prices: bool = True) -> str:
    if platform:
        bill.platform()
    if prices:
        bill.add_prices()
    _task, session = bill.meter.session(access)
    bill.execute("UPDATE hub.session SET model_id = %s WHERE id = %s", FLASH, session)
    return session


def test_nothing_is_charged_without_a_price_list(bill: Bill) -> None:
    bill.platform()
    _task, session = bill.meter.session("platform")
    assert bill.usage(session, tokens=TOKENS) == ("ok", None)
    assert bill.runtime(session) == ("ok", None)
    assert bill.charges() == []


def test_dfx_hardware_and_dfx_access_charge_tokens_and_runtime(bill: Bill) -> None:
    session = _scene(bill)
    assert bill.usage(
        session, model=FLASH, access_origin="platform", at=format_time(bill.hub.clock()), tokens=TOKENS
    ) == (
        "ok",
        None,
    )
    assert bill.runtime(session, 30_000) == ("ok", None)
    charges = bill.charges()
    assert [(kind, amount, version) for kind, amount, version, _q in charges] == [
        ("tokens", FLASH_PLATFORM, 1),
        ("runtime", 3000, 1),
    ]
    assert charges[0][3] == {**TOKENS, "model": FLASH, "access": "platform"}
    assert charges[1][3] == {"runtime_ms": 30_000, "vm_kind": "session", "size": "session", "vm_id": "vm-0000abcd"}
    assert bill.pending() == FLASH_PLATFORM + 3000
    assert bill.rows("SELECT kind, amount_micro_usd, quantity FROM hub.charge_daily ORDER BY kind") == [
        ("runtime", 3000, 30_000),
        ("tokens", FLASH_PLATFORM, 1_100_000),
    ]


def test_dfx_hardware_and_own_access_charge_runtime_only(bill: Bill) -> None:
    session = _scene(bill, "api_key")
    assert bill.usage(session, cost_basis="list_price", tokens=TOKENS) == ("ok", None)
    assert bill.usage(session, access_origin="own", tokens=TOKENS) == ("ok", None)
    assert bill.runtime(session) == ("ok", None)
    assert [kind for kind, *_rest in bill.charges()] == ["runtime"]


@pytest.mark.parametrize("model", ["claude-opus-5-5", "gpt-5.2-codex", "gpt-6.3-astra"])
def test_a_use_of_an_own_subscription_is_valued_and_never_charged(bill: Bill, model: str) -> None:
    """Both programs alike: the equivalent the runner reports is stored as the use's value, and a person's or an
    organization's own subscription (`access_origin` `own`) is charged no token."""
    session = _scene(bill, "subscription")
    valued = {**TOKENS, "cost_micro_usd": 12_000_000}
    assert bill.usage(
        session, model=model, access_origin="own", cost_basis="subscription_equivalent", tokens=valued
    ) == ("ok", None)
    assert (bill.charges(), bill.pending()) == ([], 0)
    assert bill.rows("SELECT model_id, cost_micro_usd FROM hub.usage_model_counter") == [(model, 12_000_000)]
    assert bill.rows("SELECT count(*) FROM hub.usage_daily") == [(0,)]


def test_own_hardware_is_never_charged(bill: Bill) -> None:
    # own hardware + own access, and own hardware reporting DFX access (cannot occur today: the hub decides)
    session = _scene(bill, "platform", platform=False)
    assert bill.usage(session, access_origin="platform", tokens=TOKENS) == ("ok", None)
    assert bill.usage(session, tokens=TOKENS) == ("ok", None)
    assert bill.runtime(session) == ("ok", None)
    assert bill.charges() == []


def test_operators_use_their_factor(bill: Bill) -> None:
    session = _scene(bill, "subscription")
    assert bill.usage(session, model="claude-sonnet-5-5", access_origin="operator", tokens=TOKENS) == ("ok", None)
    # (1M x 2 + 0.1M x 10) x 1 = 3 USD
    assert [(amount, q["access"], q["model"]) for _k, amount, _v, q in bill.charges()] == [
        (3_000_000, "operator", "claude-sonnet-5-5")
    ]


def _record(bill: Bill, session: str, kind: str, orgs: list[str], **changes: Any) -> str:
    """A subscription of the session's owner (or of `owner`) whose use names `orgs`; none with `primary`."""
    record, now = new_id(), bill.hub.clock()
    [(found,)] = bill.rows("SELECT owner_id FROM hub.session WHERE id = %s", session)
    owner = changes.get("owner", found)
    primary = bool(changes.get("primary"))
    bill.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
        " created_at, is_primary, owner_kind) VALUES (%s, %s, %s, 1, 1, '{}', %s, %s, %s, %s, %s, %s)",
        *(record, owner, kind, b"c" * 40, b"s" * 64, now, now, primary, "org" if owner == bill.org else "user"),
    )
    if not primary:
        bill.execute(
            "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
            # the trigger `credential_org_use_insert` gives an organization's record of the second program one
            " VALUES (%s, %s, false, %s, %s) ON CONFLICT (credential_id) DO UPDATE SET orgs = EXCLUDED.orgs,"
            " set_at = EXCLUDED.set_at",
            *(record, owner, Jsonb(orgs), now),
        )
    return record


def _move(bill: Bill, record: str, owner: str, owner_kind: str, *, marked: bool) -> None:
    """The writes of a finished transfer (`agent_hub.subscriptions.orgowned.put_item` and the mirror of the use): the
    record under its new `owner` with the use that names that owner alone, `marked` where its kind can be there."""
    bill.execute(
        "UPDATE hub.credential SET owner_id = %s, owner_kind = %s, version = version + 1,"
        " is_primary = %s AND (%s = 'user' OR kind <> 'claude_subscription') WHERE id = %s",
        *(owner, owner_kind, marked, owner_kind, record),
    )
    bill.execute("UPDATE hub.subscription_use SET owner_id = %s WHERE credential_id = %s", owner, record)
    bill.execute(
        "INSERT INTO hub.subscription_use AS u (credential_id, owner_id, pool, orgs, set_at)"
        " VALUES (%s, %s, false, %s, %s) ON CONFLICT (credential_id) DO UPDATE SET orgs = EXCLUDED.orgs,"
        " set_at = EXCLUDED.set_at WHERE u.orgs IS DISTINCT FROM EXCLUDED.orgs",
        *(record, owner, Jsonb([owner]), bill.hub.clock()),
    )


@each_kind()
def test_the_own_sessions_on_any_record_of_their_owner_are_free(bill: Bill, subscription_kind: str) -> None:
    """ADR-1882, "Built: the own sessions as a use": the runner holds a further record like an organization's and
    reports `operator`, also for later requests of that session on the marked one; the record says that it is the
    owner's own. One released to the organization alone is charged as before, also one of another person."""
    session = _scene(bill, "subscription")
    [(owner,)] = bill.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", session)
    other = str(bill.scene.reader.id)
    fields: dict[str, Any] = {"model": "claude-sonnet-5-5", "access_origin": "operator", "tokens": TOKENS}
    free = [
        _record(bill, session, subscription_kind, [owner]),
        _record(bill, session, subscription_kind, [owner, bill.org]),
        _record(bill, session, subscription_kind, [], primary=True),
    ]
    for record in free:
        assert bill.usage(session, subscription_id=record, **fields) == ("ok", None)
    assert (bill.charges(), bill.pending()) == ([], 0)
    paid = [
        _record(bill, session, subscription_kind, [bill.org]),
        _record(bill, session, subscription_kind, [other, bill.org], owner=other),
    ]
    for record in paid:
        assert bill.usage(session, subscription_id=record, **fields) == ("ok", None)
    assert [amount for _kind, amount, *_rest in bill.charges()] == [3_000_000, 3_000_000]


@each_kind()
@pytest.mark.parametrize("change", ["use", "removed-use", "deleted", "mark"])
def test_a_request_is_charged_by_the_use_of_its_time(bill: Bill, subscription_kind: str, change: str) -> None:
    """The owner changes the use, or removes it, the mark or the record, before the report arrives: the request is as
    free, or as charged, as it was when it ran."""
    session = _scene(bill, "subscription")
    [(owner,)] = bill.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", session)
    fields: dict[str, Any] = {"model": "claude-sonnet-5-5", "access_origin": "operator", "tokens": TOKENS}
    ran = bill.hub.clock()
    own = _record(bill, session, subscription_kind, [owner], primary=change == "mark")
    lent = _record(bill, session, subscription_kind, [bill.org])
    bill.meter.until(ran + timedelta(minutes=10))
    now = bill.hub.clock()
    if change == "use":
        swap = "UPDATE hub.subscription_use SET orgs = %s, set_at = %s WHERE credential_id = %s"
        bill.execute(swap, Jsonb([bill.org]), now, own)
        bill.execute(swap, Jsonb([bill.org, owner]), now, lent)
    elif change == "mark":
        bill.execute("UPDATE hub.credential SET is_primary = false WHERE id = %s", own)
    else:
        table, column = ("subscription_use", "credential_id") if change == "removed-use" else ("credential", "id")
        for record in (own, lent):
            bill.execute(f"DELETE FROM hub.{table} WHERE {column} = %s", record)
    at = format_time(ran + timedelta(minutes=5))
    assert bill.usage(session, subscription_id=own, at=at, **fields) == ("ok", None)
    assert (bill.charges(), bill.pending()) == ([], 0)
    assert bill.usage(session, subscription_id=lent, at=at, **fields) == ("ok", None)
    assert [amount for _kind, amount, *_rest in bill.charges()] == [3_000_000]


def _added(parts: list[dict[str, Any]]) -> dict[str, int]:
    """Every counter of a merged item, as the runner adds up its `parts`."""
    return {name: sum(part["delta"][name] for part in parts) for name in parts[0]["delta"]}


def _changed_twice(bill: Bill, record: str, first: list[str], second: list[str]) -> list[str]:
    """The owner gives the `record` the use `first` and then `second`; times before, between and after the two changes,
    by the clock of the history the hub keeps."""
    for orgs in (first, second):
        bill.execute(
            "UPDATE hub.subscription_use SET orgs = %s, set_at = clock_timestamp() WHERE credential_id = %s",
            *(Jsonb(orgs), record),
        )
        bill.execute("SELECT pg_sleep(0.05)")
    [(one,), (two,)] = bill.rows(
        "SELECT changed_at FROM hub.row_history WHERE table_name = 'subscription_use'"
        " AND row_key ->> 'credential_id' = %s ORDER BY changed_at",
        record,
    )
    step = timedelta(milliseconds=20)
    bill.meter.until(max(bill.hub.clock(), two + timedelta(seconds=1)))
    return [format_time(moment) for moment in (one - step, one + step, two + step)]


@each_kind()
@pytest.mark.parametrize("merged", [False, True], ids=["separate", "merged"])
@pytest.mark.parametrize("own_between", [True, False], ids=["own-between", "own-around"])
def test_each_request_around_two_changes_is_charged_by_its_own_use(
    bill: Bill, subscription_kind: str, *, own_between: bool, merged: bool
) -> None:
    """The owner adds the own sessions and takes them away again, or the other way round, before anything is reported:
    each request is judged by its time, whether the runner reports it alone or adds it up with the others."""
    session = _scene(bill, "subscription")
    [(owner,)] = bill.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", session)
    lent, own = [bill.org], [bill.org, owner]
    around, between = (lent, own) if own_between else (own, lent)
    record = _record(bill, session, subscription_kind, around)
    times = _changed_twice(bill, record, between, around)
    fields: dict[str, Any] = {"model": "claude-sonnet-5-5", "access_origin": "operator", "subscription_id": record}
    paid = [times[0], times[2]] if own_between else [times[1]]
    if merged:
        used = [{**TOKENS, "output_tokens": 100_000 * (place + 1)} for place in range(3)]
        parts = [
            {"at": at, "delta": usage_body(session, **tokens)["delta"]} for at, tokens in zip(times, used, strict=True)
        ]
        assert bill.usage(session, at=times[2], tokens=_added(parts), parts=parts, **fields) == ("ok", None)
        # sonnet: 1M input x 2 and 0.1M output x 10 USD per request and place
        expected = [sum(2_000_000 + 1_000_000 * (times.index(at) + 1) for at in paid)]
    else:
        for at in times:
            assert bill.usage(session, at=at, tokens=TOKENS, **fields) == ("ok", None)
        expected = [3_000_000] * len(paid)
    assert [amount for _kind, amount, *_rest in bill.charges()] == expected
    [(last,)] = bill.rows("SELECT max(at) FROM hub.charge")
    assert format_time(last) == paid[-1]


@each_kind()
@pytest.mark.parametrize("form", ["measured", "before-cache", "before-parts"])
def test_a_merged_item_sent_back_in_an_older_form_keeps_the_times_of_its_requests(
    bill: Bill, subscription_kind: str, form: str
) -> None:
    """The steps of a resend after a way back of the hub (`agent_runner.sync.resync.as_before`), for an item within
    which the owner takes the own sessions away: the prompt cache measurement alone changes no charge, so without it
    the request of the owner's own use stays free. Only a hub from before `parts` judges the sums by one time, which is
    why that form goes only to a hub that refuses the one with them."""
    session = _scene(bill, "subscription")
    [(owner,)] = bill.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", session)
    record = _record(bill, session, subscription_kind, [bill.org])
    times = _changed_twice(bill, record, [bill.org, owner], [bill.org])[1:]  # the owner's own, then lent
    parts = [{"at": at, "delta": usage_body(session, **TOKENS)["delta"]} for at in times]
    counts = ("cache_read_tokens", "cache_write_tokens", "cache_write_5m_tokens", "cache_write_1h_tokens")
    classes = {"gap": "lt5m", "subscription_changed": False, "cache_ttl": "5m"}
    row = {**classes, "requests": 2, **dict.fromkeys(counts, 0)}
    newer: dict[str, Any] = {"parts": parts, "cache": [row]}
    left = {"measured": ("parts", "cache"), "before-cache": ("parts",), "before-parts": ()}[form]
    # a model of no list costs the list's default: 1M input x 8 and 0.1M output x 40 USD per request
    fields: dict[str, Any] = {"model": "model-1", "access_origin": "operator", "subscription_id": record}
    sent = {name: newer[name] for name in left}
    assert bill.usage(session, at=times[1], tokens=_added(parts), **fields, **sent) == ("ok", None)
    charged = 24_000_000 if form == "before-parts" else 12_000_000
    assert [amount for _kind, amount, *_rest in bill.charges()] == [charged]


@each_kind()
@pytest.mark.parametrize("wrong", ["more", "less", "one-counter", "time", "no-time"])
def test_parts_that_are_not_the_item_are_refused_and_charge_nothing(
    bill: Bill, subscription_kind: str, wrong: str
) -> None:
    """What is charged comes from the parts and what is counted from the item, so they must be the same."""
    session = _scene(bill, "subscription")
    record = _record(bill, session, subscription_kind, [bill.org])
    now = bill.hub.clock()
    at, before = format_time(now), format_time(now - timedelta(seconds=1))
    used = usage_body(session, **TOKENS)["delta"]
    parts = [{"at": before, "delta": used}, {"at": at, "delta": used}]
    fields: dict[str, Any] = {"model": "claude-sonnet-5-5", "access_origin": "operator", "subscription_id": record}
    given: dict[str, Any] = {"at": at, "tokens": _added(parts), "parts": parts}
    changed: dict[str, dict[str, Any]] = {
        "more": {"tokens": TOKENS},
        "less": {"parts": [parts[0], {"at": at, "delta": {**used, "input_tokens": 0}}]},
        "one-counter": {"parts": [parts[0], {"at": at, "delta": {**used, "thinking_tokens": 1}}]},
        "time": {"parts": parts[::-1]},
        "no-time": {"at": None},
    }
    refused = {name: value for name, value in {**given, **changed[wrong]}.items() if value is not None}
    assert bill.usage(session, **fields, **refused) == ("rejected", "request_invalid")
    assert bill.charges() == []
    assert bill.usage(session, **fields, **given) == ("ok", None)
    assert [amount for _kind, amount, *_rest in bill.charges()] == [6_000_000]


@each_kind()
def test_a_merged_item_whose_requests_are_all_own_or_all_lent(bill: Bill, subscription_kind: str) -> None:
    session = _scene(bill, "subscription")
    [(owner,)] = bill.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", session)
    now = format_time(bill.hub.clock())
    part = {"at": now, "delta": usage_body(session, **TOKENS)["delta"]}
    fields: dict[str, Any] = {"model": "claude-sonnet-5-5", "access_origin": "operator", "at": now}
    double = _added([part, part])
    for orgs in ([owner], [bill.org]):
        record = _record(bill, session, subscription_kind, orgs)
        assert bill.usage(session, subscription_id=record, tokens=double, parts=[part, part], **fields) == ("ok", None)
    assert [amount for _kind, amount, *_rest in bill.charges()] == [6_000_000]


@each_kind()
@pytest.mark.parametrize("removed", [False, True], ids=["kept", "removed"])
@pytest.mark.parametrize("marked", [False, True], ids=["further", "primary"])
def test_a_record_moved_after_the_request_is_charged_as_before(
    bill: Bill, subscription_kind: str, *, marked: bool, removed: bool
) -> None:
    """The record moves to an organization before the report arrives, as a further one or as the organization's
    `marked` one, with the use the client names there; the organization may even have `removed` it. What ran on an own
    record stays free, and what ran on one lent to the organization stays charged."""
    session = _scene(bill, "subscription")
    [(owner,)] = bill.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", session)
    fields: dict[str, Any] = {"model": "claude-sonnet-5-5", "access_origin": "operator", "tokens": TOKENS}
    ran = bill.hub.clock()
    own = _record(bill, session, subscription_kind, [owner])
    lent = _record(bill, session, subscription_kind, [bill.org])
    bill.meter.until(ran + timedelta(minutes=10))
    for record in (own, lent):
        _move(bill, record, bill.org, "org", marked=marked and record == lent)
        if removed:
            bill.execute("DELETE FROM hub.credential WHERE id = %s", record)
    at = format_time(ran + timedelta(minutes=5))
    assert bill.usage(session, subscription_id=own, at=at, **fields) == ("ok", None)
    assert bill.charges() == []
    assert bill.usage(session, subscription_id=lent, at=at, **fields) == ("ok", None)
    assert [amount for _kind, amount, *_rest in bill.charges()] == [3_000_000]


@each_kind()
def test_the_marked_record_moved_after_the_request_was_the_owners_own(bill: Bill, subscription_kind: str) -> None:
    """Where it becomes the organization's marked record, the history names no change of the mark."""
    session = _scene(bill, "subscription")
    ran = bill.hub.clock()
    record = _record(bill, session, subscription_kind, [], primary=True)
    bill.meter.until(ran + timedelta(minutes=10))
    _move(bill, record, bill.org, "org", marked=True)
    fields: dict[str, Any] = {"model": "claude-sonnet-5-5", "access_origin": "operator", "tokens": TOKENS}
    at = format_time(ran + timedelta(minutes=5))
    assert bill.usage(session, subscription_id=record, at=at, **fields) == ("ok", None)
    assert (bill.charges(), bill.pending()) == ([], 0)


@each_kind()
def test_a_record_that_came_to_the_owner_after_the_request_is_charged(bill: Bill, subscription_kind: str) -> None:
    """The organization's record moves to the person, as the marked one, before the report arrives."""
    session = _scene(bill, "subscription")
    [(owner,)] = bill.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", session)
    ran = bill.hub.clock()
    record = _record(bill, session, subscription_kind, [bill.org], owner=bill.org)
    bill.meter.until(ran + timedelta(minutes=10))
    _move(bill, record, owner, "user", marked=True)
    at = format_time(ran + timedelta(minutes=5))
    fields: dict[str, Any] = {"model": "claude-sonnet-5-5", "access_origin": "operator", "tokens": TOKENS}
    assert bill.usage(session, subscription_id=record, at=at, **fields) == ("ok", None)
    assert [amount for _kind, amount, *_rest in bill.charges()] == [3_000_000]


@each_kind()
def test_a_use_chosen_after_the_request_frees_only_what_follows(bill: Bill, subscription_kind: str) -> None:
    session = _scene(bill, "subscription")
    [(owner,)] = bill.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", session)
    fields: dict[str, Any] = {"model": "claude-sonnet-5-5", "access_origin": "operator", "tokens": TOKENS}
    ran = bill.hub.clock()
    bill.meter.until(ran + timedelta(minutes=10))
    record = _record(bill, session, subscription_kind, [owner])
    before = format_time(ran + timedelta(minutes=5))
    for at in (format_time(bill.hub.clock()), before):
        assert bill.usage(session, subscription_id=record, at=at, **fields) == ("ok", None)
    assert [amount for _kind, amount, *_rest in bill.charges()] == [3_000_000]


@each_kind()
def test_an_own_record_is_free_whatever_origin_is_reported(bill: Bill, subscription_kind: str) -> None:
    """The served record decides, not the word of the runner; another record keeps the reported origin."""
    session = _scene(bill)
    [(owner,)] = bill.rows("SELECT owner_id::text FROM hub.session WHERE id = %s", session)
    fields: dict[str, Any] = {"model": FLASH, "access_origin": "platform", "tokens": TOKENS}
    own = _record(bill, session, subscription_kind, [owner])
    assert bill.usage(session, subscription_id=own, **fields) == ("ok", None)
    assert bill.charges() == []
    lent = _record(bill, session, subscription_kind, [bill.org])
    assert bill.usage(session, subscription_id=lent, **fields) == ("ok", None)
    assert [amount for _kind, amount, *_rest in bill.charges()] == [FLASH_PLATFORM]


def test_an_older_runner_is_charged_by_the_session(bill: Bill) -> None:
    # no dfx_access, model or at: platform access (or unknown access with the provider basis) counts, the session's
    # model prices it
    session = _scene(bill, "platform")
    assert bill.usage(session, tokens=TOKENS) == ("ok", None)
    unknown = _scene(bill, None, prices=False)
    bill.execute("UPDATE hub.session SET model_id = NULL WHERE id = %s", unknown)
    assert bill.usage(unknown, tokens=TOKENS) == ("ok", None)
    amounts = [(amount, q["model"]) for _k, amount, _v, q in bill.charges()]
    # the session without a model is priced by `default` (8/40): (8 + 4) x 1.06 = 12.72 USD
    assert amounts == [(FLASH_PLATFORM, FLASH), (12_720_000, None)]


def test_the_price_version_of_the_measurement_time(bill: Bill) -> None:
    session = _scene(bill)
    bill.meter.until(bill.hub.clock() + timedelta(minutes=10))  # the session runs for 10 minutes
    now = bill.hub.clock()
    bill.add_prices(
        price_list(tokens={**price_list()["tokens"], "factors": {"platform": 2, "operator": 1}}),
        now - timedelta(minutes=1),
        version=2,
    )
    earlier = format_time(now - timedelta(minutes=5))
    assert bill.usage(session, access_origin="platform", at=earlier, model=FLASH, tokens=TOKENS) == ("ok", None)
    assert bill.usage(session, access_origin="platform", model=FLASH, tokens=TOKENS) == ("ok", None)
    # a time after the receive time is clamped to it
    future = format_time(now + timedelta(minutes=5))
    assert bill.usage(session, access_origin="platform", at=future, model=FLASH, tokens=TOKENS) == ("ok", None)
    assert [(amount, version) for _k, amount, version, _q in bill.charges()] == [
        (FLASH_PLATFORM, 1),
        (840_000, 2),
        (840_000, 2),
    ]
    # a time before the session (before the first version even) is clamped to the session's creation: the version in
    # force then (1) prices it, a backdated time cannot make a request free
    before = format_time(now - timedelta(days=3))
    assert bill.usage(session, access_origin="platform", at=before, tokens=TOKENS) == ("ok", None)
    assert bill.runtime(session, 1000, to=before, extra={"from": before}) == ("rejected", "request_invalid")
    oldest = bill.charges()[0]
    assert (oldest[1], oldest[2]) == (FLASH_PLATFORM, 1)
    assert len(bill.charges()) == 4


def _doubled() -> dict[str, Any]:
    """`price_list` with every hour at twice its price."""
    hours = price_list()["runtime"]["per_hour"]
    return price_list(runtime={"per_hour": {size: 2 * price for size, price in hours.items()}})


def test_a_price_that_begins_within_an_item_prices_only_what_follows(bill: Bill) -> None:
    """An item covers about 120 s: each part has the price of its time, as with an item per tick."""
    session = _scene(bill)
    now = bill.hub.clock()
    bill.add_prices(_doubled(), now - timedelta(seconds=30), version=2)
    assert bill.runtime(session, 120_000) == ("ok", None)
    charges = [(amount, version, quantity["runtime_ms"]) for _k, amount, version, quantity in bill.charges()]
    assert charges == [(9000, 1, 90_000), (6000, 2, 30_000)]
    assert bill.pending() == 15_000
    assert bill.rows("SELECT amount_micro_usd, quantity FROM hub.charge_daily") == [(15_000, 120_000)]
    # a session that had half of the VM: its time is spread evenly over the interval
    half = {"from": format_time(now - timedelta(seconds=120)), "to": format_time(now)}
    assert bill.runtime(session, 60_000, extra=half) == ("ok", None)
    assert bill.rows("SELECT part, quantity->>'runtime_ms' FROM hub.charge ORDER BY origin_seq DESC, part LIMIT 2") == [
        (0, "45000"),
        (2, "15000"),
    ]


def test_an_item_that_ends_where_a_price_begins_has_the_price_before(bill: Bill) -> None:
    session = _scene(bill)
    bill.add_prices(_doubled(), bill.hub.clock(), version=2)
    assert bill.runtime(session, 120_000) == ("ok", None)
    assert [(amount, version) for _k, amount, version, _q in bill.charges()] == [(12_000, 1)]


def test_the_first_price_list_charges_nothing_before_it(bill: Bill) -> None:
    session = _scene(bill, prices=False)
    bill.add_prices(valid_from=bill.hub.clock() - timedelta(seconds=30))
    assert bill.runtime(session, 120_000) == ("ok", None)
    assert [(amount, quantity["runtime_ms"]) for _k, amount, _v, quantity in bill.charges()] == [(3000, 30_000)]


def test_runtime_before_the_first_version_is_free(bill: Bill) -> None:
    session = _scene(bill)
    now = bill.hub.clock()
    end = now - timedelta(days=3)
    body = {"from": format_time(end - timedelta(seconds=30)), "to": format_time(end)}
    assert bill.runtime(session, 30_000, extra=body) == ("ok", None)
    assert bill.charges() == []


def test_replays_charge_once(bill: Bill) -> None:
    session = _scene(bill)
    first = item(1, "usage", {**usage_body(session, **TOKENS), "access_origin": "platform", "model": FLASH})
    assert bill.meter.outbox.statuses(first) == [(1, "ok", None)]
    assert bill.meter.outbox.statuses(first) == [(1, "replayed", None)]
    assert len(bill.charges()) == 1
    assert bill.pending() == FLASH_PLATFORM


def test_runtime_items_rights_and_limits(bill: Bill) -> None:
    session = _scene(bill)
    assert bill.runtime(new_id()) == ("rejected", "not_found")
    # a session of another device of the same org is accepted (moved sessions keep their late items)
    _task, foreign = bill.meter.session(device=bill.scene.other_device)
    assert bill.runtime(foreign) == ("ok", None)
    # more runtime than the interval, an interval in the future, a reversed interval, a too long item
    now = bill.hub.clock()
    assert bill.runtime(session, 30_000, extra={"from": format_time(now - timedelta(seconds=10))}) == (
        "rejected",
        "request_invalid",
    )
    later = now + timedelta(seconds=400)
    assert bill.runtime(
        session, 1000, to=format_time(later), extra={"from": format_time(later - timedelta(seconds=1))}
    ) == (
        "rejected",
        "request_invalid",
    )
    assert bill.runtime(session, 1000, to=format_time(now - timedelta(seconds=5))) == ("rejected", "request_invalid")
    assert bill.runtime(session, 3_600_001, valid=False) == ("rejected", "request_invalid")
    assert bill.runtime(session, vm_kind="other", valid=False) == ("rejected", "request_invalid")
    # an interval longer than one hour (the contract's bound per item, `MAX_INTERVAL`), even with a short runtime
    hour_ago = now - timedelta(hours=1)
    longer = {"from": format_time(hour_ago - timedelta(milliseconds=1)), "to": format_time(now)}
    assert bill.runtime(session, 1000, extra=longer) == ("rejected", "request_invalid")
    # a work VM is priced by its size
    assert bill.runtime(session, 30_000, vm_kind="work", size="large") == ("ok", None)
    assert [amount for _k, amount, _v, _q in bill.charges()] == [3000, 6000]
    # exactly one hour is booked as before
    assert bill.runtime(session, 1000, extra={"from": format_time(hour_ago), "to": format_time(now)}) == ("ok", None)
    assert len(bill.charges()) == 3


def test_a_device_that_does_not_serve_the_org_is_refused(bill: Bill) -> None:
    session = _scene(bill)
    stranger, _seq = bill.meter.ops.fleet.platform_device()
    assert bill.runtime(session, device=stranger) == ("rejected", "forbidden")
    assert bill.charges() == []


@pytest.mark.parametrize("size", ["standard", "xlarge"])
def test_work_vm_sizes(bill: Bill, size: str) -> None:
    session = _scene(bill)
    assert bill.runtime(session, 3_600_000, vm_kind="work", size=size) == ("ok", None)
    assert [amount for _k, amount, _v, _q in bill.charges()] == [360_000 if size == "standard" else 1_440_000]


def test_a_second_booking_of_the_same_outbox_item_is_refused_by_the_key(bill: Bill) -> None:
    session = _scene(bill)
    # a charge for the device's next outbox position exists already (the unique key is the second line of defence
    # behind the receipts): the handler books nothing more - no second pending charge, no second daily sum
    position = bill.meter.seqs.get(bill.device.id, 0) + 1
    bill.execute(
        "INSERT INTO hub.charge (id, org_id, wg_id, task_id, session_id, device_id, origin_seq, kind, at,"
        " amount_micro_usd, price_version, quantity) SELECT %s, org_id, wg_id, task_id, id, %s, %s, 'tokens', %s, 1, 1,"
        " '{}' FROM hub.session WHERE id = %s",
        new_id(),
        bill.device.id,
        position,
        bill.hub.clock(),
        session,
    )
    assert bill.usage(session, access_origin="platform", tokens=TOKENS) == ("ok", None)
    assert len(bill.charges()) == 1
    assert bill.pending() == 0
    assert bill.rows("SELECT count(*) FROM hub.charge_daily") == [(0,)]
