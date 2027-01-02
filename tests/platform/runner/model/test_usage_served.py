"""U-RUN-model (KOR-75, ADR-103 section 1): towards a hub whose device state has `subscriptions.api >= 2` a `usage`
item names the subscription record that served the request (`model.served`): the one the guest's record names, which
every delivered credential carries for a guest with the change `USAGE-SERVED-BY` - the owner's own record, the record of
a shared pool entry `sub-<id>` or of the second program's order. The usage of a subscription a session left meanwhile
still counts for it (Review 2 of #3249). An older guest or relay names nothing: its usage counts for the
session's record while the session held exactly one (`runner.session.held_records`, also over a restart of the daemon),
else for none, and a record the session never held is not taken from a guest (Review 1 of #3329). Nothing is guessed:
where the runner cannot name the subscription, the item says so (`subscription_unknown`); an older hub gets neither
field."""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.credentials import cache
from agent_runner.model import access, gateways, merge, operator, ordered, orders, served, usage
from agent_runner.model.operator import Entry, Use
from agent_runner.subagents import guest_features
from tests.platform.kind_cases import each_kind

from ..sessions.kit import ORG, desired
from .fallback_kit import FKit, fallback_kit, listed, on_file, order, session_id, state
from .kit import (
    ALICE,
    FLASH,
    OPENAI_ACCOUNT,
    PROGRAM_MODEL,
    RECORD_KINDS,
    SECOND,
    Env,
    model_env,
    own_records,
    program_fields,
    store_record,
    subscription_body,
)
from .test_operator import token
from .test_usage import TOKENS, consume, immediate_usage, record, run, started

USAGE_API: dict[str, Any] = {"subscriptions": {"api": 2, "shared": []}}
RECORD = "01930050-0000-7000-8000-000000000050"
SHARED = orders.SHARED_PREFIX + RECORD
__all__ = ["immediate_usage"]  # one `usage` item per record (KOR-35): the autouse fixture of test_usage.py


def case(store_dsn: str, _tmp_path: Path, body: Any) -> None:
    async def main() -> None:
        async with model_env(store_dsn) as env, fallback_kit(env) as found:
            await body(found)

    asyncio.run(main())


def stamp(**fields: Any) -> access.Stamp:
    return access.Stamp(**{"access": "subscription", "owner_id": ALICE, **fields})


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (stamp(record=RECORD), RECORD),  # a login of either program, the owner's or the organization's
        (stamp(operator=(SHARED, (0, 0, 1, 0))), RECORD),  # a shared subscription of the pool
        (stamp(operator=("sub-x", (0, 0, 1, 0))), served.UNKNOWN),
        (stamp(operator=("team", (0, 0, 1, 0)), record=RECORD), served.NONE),  # a token file of an earlier runner
        (stamp(record="own-a"), served.UNKNOWN),
        (stamp(), served.UNKNOWN),
        (stamp(access="api_key", record=RECORD), served.NONE),
        (stamp(access="platform"), served.NONE),
    ],
)
def test_the_record_a_provisioning_was_opened_from(given: access.Stamp, expected: str) -> None:
    assert served.record_of(given) == expected


def test_a_credential_names_its_record_only_to_a_guest_that_knows_the_field(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[Any, Any]] = []
    knows = [True]
    noted: list[tuple[str, ...]] = []

    async def current_guest(_db: Any, vm_id: str | None, change: Any) -> bool:
        asked.append((vm_id, change))
        return knows[0]

    async def note(_env: Any, session: str, *held: str) -> None:
        noted.append((session, *held))

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    monkeypatch.setattr(served, "note", note)
    env, body = SimpleNamespace(db=None), {"access": "subscription"}

    def marked(given: access.Stamp, credential: dict[str, Any]) -> Any:
        return asyncio.run(served.marked(env, "s1", "vm-1", given, credential))

    assert marked(stamp(record=RECORD), body) == {**body, "subscription_id": RECORD}
    assert body == {"access": "subscription"}  # the given body stays as it is
    assert asked == [("vm-1", guest_features.SERVED_BY)]
    knows[0] = False
    assert marked(stamp(record=RECORD), body) is body
    knows[0] = True
    assert marked(stamp(), body) is body  # a subscription whose record is not known
    assert marked(stamp(access="platform"), body) == {**body, "subscription_id": None}
    # what the session holds is noted before every delivery, whatever the guest knows
    assert noted == [("s1", RECORD), ("s1", RECORD), ("s1", served.UNKNOWN), ("s1", served.NONE)]
    # the relay form: the relay names the record with every answer, since its order may change under one grant
    # - so the mark is noted before the delivery, whose answer may be lost (Review 1 of #3329)
    relayed = {"relay": {"grant_id": RECORD}}
    assert marked(stamp(record=RECORD, grant=RECORD), relayed) is relayed
    assert noted[4:] == [("s1", served.RELAY)]


OTHER = "01930050-0000-7000-8000-000000000051"


@pytest.mark.parametrize(
    ("named", "held", "kind", "expected"),
    [
        # a new guest or relay names the record: taken while the session may have held it
        (RECORD, [OTHER, RECORD], "subscription", (RECORD, True)),
        (RECORD, [OTHER], "subscription", (None, False)),
        (RECORD, [], "subscription", (None, False)),
        (RECORD, None, "subscription", (RECORD, True)),  # the set is not known
        (RECORD, [OTHER, served.UNKNOWN], "subscription", (RECORD, True)),
        (RECORD, [OTHER, served.RELAY], "subscription", (RECORD, True)),  # the relay may be ahead
        # it says that there is none
        (None, [served.NONE], "api_key", (None, True)),
        (None, [served.NONE, served.RELAY], "subscription", (None, True)),  # a token file of the operator
        (None, None, "platform", (None, True)),
        # - of a session that runs on a subscription by now: served by its access before (Review 1 of #3329)
        (None, [served.NONE, RECORD], "subscription", (None, False)),
        (None, [OTHER, RECORD], "subscription", (None, False)),
        (None, None, "subscription", (None, False)),
        # it does not know the field: the only record the session ever held
        ("absent", [RECORD], "subscription", (RECORD, True)),
        # - never in the relay form, whose relay may be ahead of this device (Review 2 of #4317)
        ("absent", [RECORD, served.RELAY], "subscription", (None, False)),
        ("absent", [served.NONE, served.RELAY], "api_key", (None, False)),
        ("absent", [served.RELAY], "subscription", (None, False)),
        ("absent", [served.NONE, served.RELAY], "platform", (None, True)),
        ("absent", [served.NONE], "subscription", (None, True)),  # a token file of the operator
        ("absent", [served.NONE], "api_key", (None, True)),
        ("absent", [RECORD, OTHER], "subscription", (None, False)),
        ("absent", [RECORD, served.NONE], "platform", (None, False)),  # the request may be from before the move
        ("absent", [served.UNKNOWN], "subscription", (None, False)),
        ("absent", None, "subscription", (None, False)),
        ("absent", [], "subscription", (None, False)),
        ("absent", [], "platform", (None, True)),  # nothing was delivered: the session's own access
        # malformed: never taken
        (5, [RECORD], "subscription", (None, False)),
        ("own-a", [RECORD], "subscription", (None, False)),
        (RECORD.upper() + "\n", [RECORD], "subscription", (None, False)),
        ([RECORD], [RECORD], "subscription", (None, False)),
    ],
)
def test_the_record_of_a_usage_record(named: Any, held: list[str] | None, kind: str, expected: Any) -> None:
    body = {} if named == "absent" else {"subscription_id": named}
    assert served.attributed(body, held, kind) == expected


def test_the_hub_says_that_it_takes_an_unknown_subscription() -> None:
    assert served.takes_unknown({"subscriptions": {"usage_unknown": True}})
    assert not served.takes_unknown({"subscriptions": {"usage_unknown": 1}})
    assert not served.takes_unknown(USAGE_API)
    assert not served.takes_unknown(None)


def test_the_hub_says_that_it_takes_the_cache_measurement() -> None:
    assert served.takes_cache({"subscriptions": {"usage_cache": True}})
    assert not served.takes_cache({"subscriptions": {"usage_cache": 1}})
    assert not served.takes_cache(USAGE_API)
    assert not served.takes_cache(None)


def test_api_needs_version_two() -> None:
    assert served.api(USAGE_API)
    assert not served.api({"subscriptions": {"api": 1}})
    assert not served.api({"subscriptions": {"api": True}})
    assert not served.api({"subscriptions": []})
    assert not served.api({})
    assert not served.api(None)


async def totals(found: FKit) -> dict[str | None, int]:
    """The input tokens of the `usage` items per subscription, as the hub sums them."""
    sums: Counter[str | None] = Counter()
    for item in await found.kit.of_kind("usage"):
        sums[item["subscription_id"]] += item["delta"]["input_tokens"]
    return dict(sums)


def names(found: FKit) -> list[str | None]:
    """The record each delivered credential names, in order."""
    return [credential.get("subscription_id") for _sid, credential in found.credentials()]


def shares(found: FKit, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """`RECORD`, a subscription of the organization: an entry of the pool for the first program, the ordered record for
    the second one. The section `subscriptions` of a hub that takes an unknown one."""

    async def read(_context: Any, _pool: Any, shared: str, _owner: str) -> bool:
        return shared == RECORD

    async def org_opened(_context: Any, _org: str, _kind: str, _record: str) -> tuple[str, str, int]:
        return token(8), OPENAI_ACCOUNT, 1

    monkeypatch.setattr(operator, "_shared_entry", read)
    monkeypatch.setattr(ordered, "_org_opened", org_opened)
    found.pool.shared[SHARED] = Entry((0, 0, 1, 0), token(7))
    found.pool.uses[SHARED] = Use(ALICE, False, frozenset({ORG}), 1)
    row = {"subscription_id": RECORD, "owner_id": ALICE, "orgs": [ORG]}
    return {"api": 6, "shared": [row], "usage_unknown": True}


def restart(found: FKit) -> None:
    """A restart of the daemon: what only its memory keeps of the provisionings is gone."""
    access.provisions(found.context).stamps.clear()
    found.pool.bindings.clear()
    found.pool.loaded = False


async def held(found: FKit) -> list[str] | None:
    rows = await found.env.rows("SELECT held_records FROM runner.session")
    kept: list[str] | None = rows[0][0]
    return kept


async def unknown(found: FKit) -> list[bool]:
    """Whether each `usage` item says that its subscription is not known, in order."""
    return [item.get("subscription_unknown", False) for item in await found.kit.of_kind("usage")]


@pytest.mark.parametrize("origin", ["operator", "platform", "own", None])
def test_the_parts_are_named_only_where_the_hub_judges_each_request(origin: str | None) -> None:
    """A charged request a subscription served, with its time, towards a hub that takes them."""
    hub = {"subscriptions": {"usage_parts": True}}
    item = {"access_origin": origin, "subscription_id": RECORD, "at": "2026-12-29T18:00:01.000Z"}
    assert usage._judged_each(hub, item) is (origin in ("operator", "platform"))
    for older in (None, {}, {"subscriptions": {"usage_parts": 1}}, {"subscriptions": {"api": 11}}):
        assert not usage._judged_each(older, item)
    for lacking in ("subscription_id", "at"):
        assert not usage._judged_each(hub, {name: value for name, value in item.items() if name != lacking})
    assert not usage._judged_each(hub, {**item, "subscription_id": None})


@pytest.mark.parametrize("takes", [True, False], ids=["hub-takes-parts", "older-hub"])
@pytest.mark.parametrize("program", [None, SECOND])
def test_a_merged_item_carries_each_request_with_its_time_and_counts(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, program: str | None, takes: bool
) -> None:
    """From the journal through the merge into the outbox: the requests a shared subscription served, each with the
    time of its record and its own counts, which add up to those of the item. An older hub gets the sums alone."""

    async def lent(*_args: Any) -> str:
        return "operator"

    async def body(found: FKit) -> None:
        monkeypatch.setattr(merge, "WINDOW_S", 10.0)
        monkeypatch.setattr("agent_runner.billing.state.origin", lent)
        await found.guest_knows(guest_features.SERVED_BY)
        own_records(found.env, program)
        shared = {**shares(found, monkeypatch), **({"usage_parts": True} if takes else {})}
        fields, sid = program_fields(program), session_id()
        first = order(1, "subscription", "shared", subscription_id=RECORD)
        billing = {"api": 1, "active": True, "orgs": {}}
        found.set_desired(state(listed(1, first, **fields), subscriptions=shared, billing=billing))
        assert (await found.start(1, access=orders.parse(first), **fields)).started
        await found.state(sid, "working")
        model = FLASH if program is None else PROGRAM_MODEL
        times = [f"2026-11-21T12:00:0{second}.000Z" for second in (1, 4, 6)]
        for at, tokens in zip(times, (20, 1000, 3), strict=True):
            found.guest.emit(sid, "usage", record(model, input_tokens=tokens, subscription_id=RECORD), at)
        await found.consume()
        async with found.kit.session_env.transaction() as conn:
            await merge.flush(conn, found.kit.session_env, True)
        (item,) = await found.kit.of_kind("usage")
        assert (item["subscription_id"], item["at"], item["delta"]["requests"]) == (RECORD, times[-1], 3)
        if takes:
            parts = item["parts"]
            assert [(part["at"], part["delta"]["input_tokens"]) for part in parts] == [
                *zip(times, (20, 1000, 3), strict=True)
            ]
            assert item["delta"] == {name: sum(part["delta"][name] for part in parts) for name in item["delta"]}
        else:
            assert "parts" not in item
        await found.env.sync.pusher.drain()  # the hub checks the item against contracts/outbox/usage.json

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("program", [None, SECOND])
def test_late_usage_counts_for_the_subscription_that_served_the_request(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str | None
) -> None:
    """Review 2 of #3249: a request served by subscription A finishes, and its journal entry is handled, after the
    session moved to subscription B (the owner's own record, then the organization's). Red before: the runner read the
    record the session ran on when the entry was handled, so A's usage was added to B for good. Both programs."""

    async def body(found: FKit) -> None:
        await found.guest_knows(guest_features.SERVED_BY)
        own_records(found.env, program)
        a = found.env.hub.records[(ALICE, RECORD_KINDS[program]["subscription"])]["header"]["id"]
        shared = shares(found, monkeypatch)  # B, the organization's
        fields, sid = program_fields(program), session_id()
        first, second = order(), order(2, "subscription", "shared", subscription_id=RECORD)
        found.set_desired(state(listed(1, first, **fields), subscriptions=shared))
        assert (await found.start(1, access=orders.parse(first), **fields)).started
        await found.state(sid, "working")
        found.set_desired(state(listed(1, second, **fields), subscriptions=shared))
        await gateways.refresh(found.kit.session_env, await found.stored(sid))
        assert names(found) == [a, RECORD]
        # the gateway names the record of the credential that served each request (`agent_guest.gateway`); A's come last
        model = FLASH if program is None else PROGRAM_MODEL
        for subscription, tokens in ((RECORD, 20), (a, 1000), (RECORD, 3), (a, 500)):
            found.guest.emit(sid, "usage", record(model, input_tokens=tokens, subscription_id=subscription))
        # an entry from before the guest named it: the session has been on both, so it counts for none
        found.guest.emit(sid, "usage", record(model, input_tokens=7))
        await found.consume()
        assert await totals(found) == {a: 1500, RECORD: 23, None: 7}
        assert await unknown(found) == [False, False, False, False, True]
        # a record the session never held is not taken from the guest, and a null is no subscription's
        found.guest.emit(sid, "usage", record(model, input_tokens=1, subscription_id=OTHER))
        found.guest.emit(sid, "usage", record(model, input_tokens=1, subscription_id=None))
        await found.consume()
        assert await totals(found) == {a: 1500, RECORD: 23, None: 9}
        assert (await unknown(found))[-2:] == [True, True]
        await found.env.sync.pusher.drain()  # the hub checks the items against contracts/outbox/usage.json

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("program", [None, SECOND])
def test_an_older_guest_on_a_shared_subscription_counts_for_it_until_the_session_moves(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, program: str | None
) -> None:
    """Review 1 of #3329: a guest without the change names no record. While the session held only the organization's
    subscription, its usage names it (else the hub stores the use as the pool's or the owner's), also after a restart
    of the daemon; once the session held a second one, nobody can tell, and the item says so."""

    async def body(found: FKit) -> None:
        own_records(found.env, program)
        a = found.env.hub.records[(ALICE, RECORD_KINDS[program]["subscription"])]["header"]["id"]
        shared = shares(found, monkeypatch)
        fields, sid = program_fields(program), session_id()
        first, second = order(1, "subscription", "shared", subscription_id=RECORD), order(2)
        found.set_desired(state(listed(1, first, **fields), subscriptions=shared))
        assert (await found.start(1, access=orders.parse(first), **fields)).started
        await found.state(sid, "working")
        assert names(found) == [None]  # its contract is closed: no field
        model = FLASH if program is None else PROGRAM_MODEL
        found.guest.emit(sid, "usage", record(model, input_tokens=20))
        await found.consume()
        restart(found)
        found.guest.emit(sid, "usage", record(model, input_tokens=3))
        await found.consume()
        assert await totals(found) == {RECORD: 23}
        assert await held(found) == [RECORD]
        await cache.refresh_owner(found.context, ALICE)
        found.set_desired(state(listed(1, second, **fields), subscriptions=shared))
        await gateways.refresh(found.kit.session_env, await found.stored(sid))
        assert await held(found) == [RECORD, a]
        restart(found)
        found.guest.emit(sid, "usage", record(model, input_tokens=7))
        await found.consume()
        assert await totals(found) == {RECORD: 23, None: 7}
        assert await unknown(found) == [False, False, True]
        # a hub from before the field does not get it
        found.set_desired(state(listed(1, second, **fields), subscriptions={"api": 6, "shared": shared["shared"]}))
        found.guest.emit(sid, "usage", record(model, input_tokens=7))
        await found.consume()
        assert await unknown(found) == [False, False, True, False]
        await found.env.sync.pusher.drain()

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (order(1, "subscription", "shared", subscription_id=RECORD), RECORD),
        (order(2, "subscription", "shared", subscription_id=RECORD), None),  # it ran on another order before
    ],
)
def test_a_session_from_before_the_set_was_kept_counts_only_on_its_first_order(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, given: dict[str, Any], expected: str | None
) -> None:
    async def body(found: FKit) -> None:
        shared, sid = shares(found, monkeypatch), session_id()
        found.set_desired(state(listed(1, given), subscriptions=shared))
        assert (await found.start(1, access=orders.parse(given))).started
        await found.state(sid, "working")
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET held_records = NULL")
        found.guest.emit(sid, "usage", record(FLASH, input_tokens=5))
        await found.consume()
        assert await totals(found) == {expected: 5}
        assert await unknown(found) == [expected is None]
        # the next delivery keeps the set, with what is known of the time before
        await served.note(found.kit.session_env, sid, OTHER)
        assert await held(found) == [expected or served.UNKNOWN, OTHER]

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize(
    ("holder", "expected"),
    [
        ("relay", {"subscription_id": OTHER}),
        (None, {"subscription_id": OTHER}),  # the answer of a delivery was lost: the guest may hold either form
        ("entry:" + SHARED, {"subscription_id": None, "subscription_unknown": True}),
    ],
)
@each_kind()
def test_a_relayed_session_from_before_the_set_was_kept_takes_the_record_the_relay_names(
    store_dsn: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    holder: str | None,
    expected: dict[str, Any],
    subscription_kind: str,
) -> None:
    """Review 1 of #3329: the relay may follow an order before this device sees it, so the set such a session is rebuilt
    with is never whole. Red before: a right record of the relay was refused. A direct credential keeps the check."""
    [program] = [name for name, kinds in RECORD_KINDS.items() if kinds.get("subscription") == subscription_kind]
    fields = program_fields(program)

    async def body(found: FKit) -> None:
        env, sid, shared = found.kit.session_env, session_id(), shares(found, monkeypatch)
        given = order(1, "subscription", "shared", subscription_id=RECORD)
        found.set_desired(state(listed(1, given, **fields), subscriptions=shared))
        assert (await found.start(1, access=orders.parse(given), **fields)).started
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET held_records = NULL, held_holder = %s", (holder,))
        session = await found.stored(sid)
        async with found.env.pool.connection() as conn:
            assert await served.of_request(conn, env.desired, session, {"subscription_id": OTHER}) == expected

    case(store_dsn, tmp_path, body)


OLDER, NEWER = "01930050-0000-7000-8000-000000000052", "019a0000-0000-7000-8000-000000000053"
CREATED = datetime(2025, 1, 1, tzinfo=UTC)
"""The start of the session: between the times the IDs `OLDER` and `NEWER` begin with."""


@pytest.mark.parametrize(
    ("given", "cached", "change", "expected"),
    [
        (order(), OLDER, None, {"subscription_id": OLDER}),
        # the login was replaced after the start: the record the session began on is not known any more
        (order(), NEWER, None, {"subscription_id": None, "subscription_unknown": True}),
        (on_file("a"), OLDER, None, {"subscription_id": None}),  # a token file, ordered by an older hub
        (
            order(),
            OLDER,
            "UPDATE runner.session SET credential_owner = NULL",
            {"subscription_id": None, "subscription_unknown": True},
        ),
        (  # a program without a subscription kind of its own
            order(),
            OLDER,
            "UPDATE runner.session SET agent_program = 'no-such-program'",
            {"subscription_id": None, "subscription_unknown": True},
        ),
        (
            order(),
            OLDER,
            "DELETE FROM runner.credential_cache",
            {"subscription_id": None, "subscription_unknown": True},
        ),
    ],
)
def test_the_first_record_of_a_session_from_before_the_set_was_kept(
    store_dsn: str, tmp_path: Path, *, given: dict[str, Any], cached: str, change: str | None, expected: dict[str, Any]
) -> None:
    """A session with NULL `held_records` on its first order, whose guest names no record: the owner's own record counts
    only when it was made before the session, so it is the one the session began on."""

    async def body(found: FKit) -> None:
        env, sid = found.kit.session_env, session_id()
        hub = {"api": 6, "shared": [], "usage_unknown": True}
        found.set_desired(state(listed(1, order()), subscriptions=hub))
        assert (await found.start(1, access=orders.parse(order()))).started
        found.set_desired(state(listed(1, given), subscriptions=hub))
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET held_records = NULL, created_at = %s", (CREATED,))
            await conn.execute(
                "UPDATE runner.credential_cache SET record = jsonb_set(record, '{header,id}', to_jsonb(%s::text))",
                (cached,),
            )
            if change is not None:
                await conn.execute(change)
        session = await found.stored(sid)
        async with found.env.pool.connection() as conn:
            assert await served.of_request(conn, env.desired, session, {}) == expected

    case(store_dsn, tmp_path, body)


def test_a_session_this_device_does_not_keep_has_no_known_record(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        found.set_desired(state(listed(1, order()), subscriptions={"api": 6, "shared": [], "usage_unknown": True}))
        assert (await found.start(1, access=orders.parse(order()))).started
        kept = await held(found)
        missing = replace(await found.stored(session_id()), id=session_id(9))
        async with found.env.pool.connection() as conn:
            fields = await served.of_request(conn, env.desired, missing, {})
        assert fields == {"subscription_id": None, "subscription_unknown": True}
        await served.note(env, missing.id, RECORD)  # changes no other session and makes no row
        assert await held(found) == kept
        assert await found.env.rows("SELECT count(*) FROM runner.session") == [(1,)]

    case(store_dsn, tmp_path, body)


def test_the_relay_form_keeps_the_record_of_every_order(store_dsn: str, tmp_path: Path) -> None:
    """Through the relay this device opens nothing: the orders name the records, and the set is never the whole one."""

    async def body(found: FKit) -> None:
        sid, env = session_id(), found.kit.session_env
        assert (await found.start(1, access=orders.parse(order()))).started
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET held_records = '{}'")
        for given in (order(1, "subscription", "shared", subscription_id=RECORD), order(2, "api_key"), order(3)):
            await served.note_order(env, sid, ALICE, orders.parse(given), program=None)
        a = found.env.hub.records[(ALICE, "claude_subscription")]["header"]["id"]
        assert await held(found) == [RECORD, served.RELAY, served.NONE, a]
        # a full set is not known any more and grows no further
        for number in range(2 * served.MAX_RECORDS):
            await served.note(env, sid, f"01930050-0000-7000-8000-{number:012x}")
        kept = await held(found)
        assert kept is not None
        assert len(kept) <= served.MAX_RECORDS + 2
        assert {served.UNKNOWN, served.RELAY} <= set(kept)

    case(store_dsn, tmp_path, body)


def test_a_renewal_names_the_record_it_was_opened_from(store_dsn: str, tmp_path: Path) -> None:
    """The renewal of the owner's own first-program record (`gateways._opened_target`) names it as the start does."""

    async def body(found: FKit) -> None:
        await found.guest_knows(guest_features.SERVED_BY)
        own = (ALICE, "claude_subscription")
        former = found.env.hub.records[own]["header"]["id"]
        found.set_desired(state(listed(1, order())))
        assert (await found.start(1, access=orders.parse(order()))).started
        store_record(found.env, "claude_subscription", subscription_body(token(9)), version=2)
        await cache.refresh_owner(found.context, ALICE)
        await gateways.refresh(found.kit.session_env, await found.stored(session_id()))
        assert names(found) == [former, found.env.hub.records[own]["header"]["id"]]

    case(store_dsn, tmp_path, body)


def test_an_older_guest_gets_no_record_and_its_usage_names_the_only_one(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, "subscription")
        found.session_env.desired = USAGE_API
        [credential] = [value for name, value in found.guest.calls if name == "put_credential"]
        own = env.hub.records[(ALICE, "claude_subscription")]["header"]["id"]
        assert "subscription_id" not in credential[1]  # its contract is closed: the field would refuse the credential
        found.guest.emit(session_id(), "usage", record(FLASH, **TOKENS))
        await consume(found, reader)
        found.session_env.desired = None  # an older hub gets no field at all
        found.guest.emit(session_id(), "usage", record(FLASH, **TOKENS, subscription_id=RECORD))
        await consume(found, reader)
        items = await found.of_kind("usage")
        assert [item.get("subscription_id", "absent") for item in items] == [own, "absent"]
        await env.sync.pusher.drain()

    run(store_dsn, body)


def test_usage_of_another_access_names_no_subscription(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, "platform")
        found.session_env.desired = USAGE_API
        found.guest.emit(session_id(), "usage", record(FLASH, **TOKENS))
        await consume(found, reader)
        assert [item["subscription_id"] for item in await found.of_kind("usage")] == [None]
        assert desired().session_id == session_id()

    run(store_dsn, body)
