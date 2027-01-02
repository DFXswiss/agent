"""U-RUN-model (KONZEPT E-73, ADR-818 sections 5 to 7): the runner carries out the access order of the hub and chooses
nothing. It provisions exactly the ordered access while a freer one is listed; a failed check of its own provisions
nothing and reports `access_refused`; without an order a session gets no access (`access_order_missing`); a new order
of the same kind moves a running session in place, another kind suspends and resumes it; what its gateway observes
goes to the hub as `access_observation` and marks nothing here."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.credentials import cache
from agent_runner.guestlink.errors import GuestRefused, GuestUnreachable
from agent_runner.model import (
    access,
    fallback,
    gateways,
    limits,
    operator,
    ordered,
    orders,
    pauses,
    provision,
    retry,
    revocation,
)
from agent_runner.model.operator import Entry, Use
from agent_runner.model.orders import Order
from agent_runner.model.provision import OPENAI
from agent_runner.prompts.resume import desired_of
from agent_runner.quota import after_limit
from agent_runner.reconcile import wire as reconcile_wire
from agent_runner.sessions import desired as desired_module
from agent_runner.sessions import records as session_records
from agent_runner.sessions.records import time_text
from agent_runner.sessions.start import Starter
from agent_runner.subagents import controller, guest_features
from agent_runner.subscription_kinds import BY_KIND, SUBSCRIPTIONS
from agent_runner.vm import records as vm_records
from agent_runner.vm.named import NamedVm
from tests.platform.kind_cases import each_kind

from ..credentials.continued import continued_audits, continued_request, set_turn
from ..credentials.kit import BOB
from ..sessions.kit import ORG, OTHER_VM, WG, desired, named_for, session_id, wire
from .fallback_kit import (
    AT,
    BROKEN,
    ENTRY_A,
    ENTRY_B,
    HOUR,
    LISTED,
    T0,
    FKit,
    entry_id,
    entry_name,
    fallback_kit,
    listed,
    on_entry,
    on_file,
    order,
    state,
)
from .kit import (
    ALICE,
    API_KEY,
    FLASH,
    OPENAI_TOKEN,
    OPUS,
    RECORD_KINDS,
    SECOND,
    TOKEN,
    api_key_body,
    model_env,
    openai_login_body,
    own_records,
    program_fields,
    store_record,
    subscription_body,
)
from .test_operator import token
from .test_program_provision import OWNER, _purge_world

FAMILY = SUBSCRIPTIONS[0].family
"""The provider family of the kit's sessions, which run the first program."""
RECORD = "01930060-0000-7000-8000-000000000060"
SHARED = orders.SHARED_PREFIX + RECORD
SHARED_TOKEN = token(7)
Body = Callable[[FKit], Awaitable[None]]
OLD_HUB = {"api": 5, "shared": LISTED, "duplicates": []}
"""`subscriptions` of a hub that sends no access orders (ADR-818 section 7)."""
obeying = state
"""The device state of a hub that decides the model access (the kit's default)."""
NEXT_S = ordered.NEXT_S
"""The time the runner takes the hub's next order for, read before the suites switch it off (conftest)."""
POLL_S = ordered.POLL_S
"""The pause of a start between two tries, read before the suites switch it off (conftest)."""
HUB_REVIEW_S = 60.0
"""The period of the hub's job `models.access_review` (`agent_hub.models.occasions.REVIEW_SECONDS`)."""


def ran_on(label: str, why: str, until: float | None = None) -> dict[str, Any]:
    """`cause.former` of an order."""
    return {"access": label, "why": why, "until": None if until is None else time_text(until)}


def on_record(seq: int = 1, **more: Any) -> dict[str, Any]:
    return order(seq, "subscription", "shared", subscription_id=RECORD, **more)


def waiting(until: float, choice: bool = False) -> dict[str, Any]:
    return {"until": time_text(until), "dfx_choice": choice}


def give(found: FKit, n: int, given: dict[str, Any] | None, **over: Any) -> Any:
    """The hub orders `given` for session `n`: the device state lists it; the session as its start gets it."""
    found.set_desired(obeying(listed(n, given, **over)))
    return desired(n, access=None if given is None else orders.parse(given), **over)


def case(store_dsn: str, _tmp_path: Path, body: Body, **options: Any) -> None:
    async def main() -> None:
        async with model_env(store_dsn) as env, fallback_kit(env, **options) as found:
            await body(found)

    asyncio.run(main())


def secret(body: Any) -> str:
    """The secret a provisioning body carries (`provision.owner_credential`)."""
    return str(body["auth_value"]).removeprefix("Bearer ")


def no_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused start does not wait for the hub's next order."""
    monkeypatch.setattr(ordered, "NEXT_S", 0.0)
    monkeypatch.setattr(ordered, "POLL_S", 0.0)


# --- the order as the hub sends it ---


def test_an_order_is_parsed_strictly_in_the_fields_the_runner_uses() -> None:
    assert orders.parse(order()) == Order(1, "subscription", "own")
    assert orders.parse(order(2, "api_key")) == Order(2, "api_key", "own")
    assert orders.parse(order(3, "platform", None)) == Order(3, "platform")
    assert orders.parse(on_record(4)) == Order(4, "subscription", "shared", RECORD)
    assert orders.parse(on_file("max-01", 5)) == Order(5, "subscription", "file", None, "max-01")
    nothing = orders.parse(order(6, None, None, reason="model_access_unavailable"))
    assert nothing == Order(6, None, reason="model_access_unavailable")
    held = orders.parse({**on_entry("a"), "wait": waiting(AT, True), "later": "a field of a later hub"})
    assert (held.until, held.choice) == (AT, True)
    # the label of `model.access` and the entry of the pool
    assert [orders.parse(item).label for item in (order(), order(1, "api_key"), order(1, "platform", None))] == [
        "subscription",
        "api_key",
        "platform",
    ]
    assert (orders.parse(on_record()).label, orders.parse(on_record()).entry) == ("operator", SHARED)
    assert (orders.parse(on_entry("a")).label, orders.parse(on_entry("a")).entry) == ("operator", ENTRY_A)
    assert (orders.parse(on_file("a")).label, orders.parse(on_file("a")).entry) == ("operator", "a")
    assert (nothing.label, nothing.entry, orders.parse(order()).entry) == (None, None, None)
    # a subagent that waits without an access: since when, and whether one exists at all (ADR-4686)
    wait = {"wait": waiting(AT)}
    begun = {"trigger": "timer", "reason": "model_access_unavailable", "since": time_text(T0)}
    missing = orders.parse({**order(7, None, None), **wait, "cause": begun})
    assert (missing.since, missing.unserved, missing.missing) == (T0, True, True)
    used_up = orders.parse({**order(8, None, None, reason="model_quota_exhausted"), **wait})
    assert (used_up.since, used_up.unserved, used_up.missing) == (None, True, False)
    assert [(item.unserved, item.missing) for item in (nothing, held)] == [(False, False)] * 2
    # what the session ran on before the order, why it leaves it and until when that is used up (ADR-818 section 6)
    first = orders.parse(order())
    assert (first.former, first.why, first.former_until) == (None, None, None)
    moved = orders.parse(order(2, "platform", None, former=ran_on("operator", "exhausted", AT)))
    assert (moved.former, moved.why, moved.former_until) == ("operator", "exhausted", AT)
    gone = orders.parse(order(2, "api_key", former=ran_on("subscription", "removed")))
    assert (gone.former, gone.why, gone.former_until) == ("subscription", "removed", None)
    for why in ("unusable", "released", "model", "exhausted"):
        assert orders.parse(order(2, former=ran_on("platform", why))).why == why
    malformed: tuple[Any, ...] = (
        order(former="operator"),
        order(former=ran_on("shared", "exhausted", AT)),
        order(former=ran_on("operator", "faster")),
        order(former={"access": "operator", "why": "released"}),
        order(former={**ran_on("operator", "exhausted"), "until": "soon"}),
        order(former={**ran_on("operator", "exhausted"), "until": 5}),
        order(former=ran_on("operator", "released", AT)),
        None,
        [],
        {**order(), "seq": 0},
        {**order(), "seq": True},
        {**order(), "seq": "1"},
        {**order(), "kind": "operator"},
        {**order(), "cause": None},
        {**order(), "cause": {"trigger": "start", "reason": 5}},
        {**order(), "cause": {"trigger": "start", "reason": "No Reason"}},
        {**order(), "cause": {**begun, "since": "soon"}},
        {**order(), "cause": {**begun, "since": 5}},
        {**order(), "wait": {"until": "soon", "dfx_choice": False}},
        {**order(), "wait": {"until": time_text(AT)}},
        {**order(), "wait": []},
        order(1, "subscription", None),
        order(1, "subscription", "shared"),
        order(1, "subscription", "shared", subscription_id="record"),
        order(1, "subscription", "file"),
        order(1, "subscription", "file", file="../a"),
        order(1, "subscription", "file", file="sub-a"),
        order(1, "api_key", None),
        order(1, "api_key", "shared"),
        order(1, "platform", "own"),
        order(1, None, "own"),
    )
    for wrong in malformed:
        with pytest.raises(ValueError, match="access"):
            orders.parse(wrong)


def test_the_session_entry_carries_the_order_and_a_malformed_one_fails_the_list() -> None:
    plain = wire(desired(1, access=None))
    assert "access" not in plain
    assert desired_module.parse(plain).access is None
    # the kit's own session carries an order for DFX access, as the hub would send it
    assert desired_module.parse(wire(desired(1))).access == Order(1, "platform")
    assert desired_module.parse(wire(desired(1, access=Order(2, "subscription", "shared", RECORD)))).access == Order(
        2, "subscription", "shared", RECORD
    )
    assert desired_module.parse({**plain, "access": on_file("a", 3)}).access == Order(
        3, "subscription", "file", None, "a"
    )
    with pytest.raises(reconcile_wire.ResponseInvalid):
        desired_module.parse({**plain, "access": {**order(), "kind": "other"}})
    # which hub decides, the orders of a state and the records they name
    old: tuple[Any, ...] = (None, {}, {"subscriptions": []}, {"subscriptions": {"api": 5}})
    assert [orders.obeys(item) for item in old] == [False] * 4
    assert orders.obeys({"subscriptions": {"api": True}}) is False
    assert orders.obeys({"subscriptions": {"api": 6}}) is True
    held = obeying(listed(1, on_record()), listed(2, order()), listed(3, None), listed(4, {"seq": 0}), "no entry")
    assert orders.listed(held) == {session_id(1): orders.parse(on_record()), session_id(2): orders.parse(order())}
    assert (orders.listed(None), orders.listed({"sessions": "none"})) == ({}, {})
    context = SimpleNamespace()
    assert orders.remembered(None, "child") is None
    orders.remember(None, "child", None)
    orders.remember(context, "child", orders.parse(on_record(2)))
    orders.remember(context, "other", None)
    assert orders.remembered(context, "child") == orders.parse(on_record(2))
    assert orders.records(context, held) == frozenset({RECORD})
    assert orders.records(SimpleNamespace(), obeying(listed(1, on_file("a")))) == frozenset()
    # a child's order is kept until its gateway held an order and it ended: before its start it is not live yet
    found = orders.memory(context)
    found.held.update(child=2, gone=1)
    found.reported.update(child=1, gone=1)
    orders.forget(context, {"child"})
    assert (set(found.children), found.held, found.reported) == ({"child", "other"}, {"child": 2}, {"child": 1})
    orders.forget(context, set())
    assert (set(found.children), found.held, found.reported) == ({"other"}, {}, {})
    # once the device state lists a child, its entry there is its order: the remembered one is dropped, so its
    # record is not opened for it any longer - whatever else the state holds
    orders.remember(context, "listed", orders.parse(on_record(3)))
    orders.remember(context, "starting", orders.parse(on_record(3)))
    assert orders.records(context, None) == frozenset({RECORD})
    for unlisting in (None, {}, {"sessions": "none"}, {"sessions": ["no entry", {"session_id": 5}, {}]}):
        orders.forget(context, {"listed", "starting"}, unlisting)
        assert set(found.children) == {"other", "listed", "starting"}
    orders.forget(context, {"listed", "starting"}, {"sessions": [{"session_id": "listed"}]})
    assert set(found.children) == {"other", "starting"}
    # and the one of a child whose operation ended without a session is dropped with the operation
    orders.drop(context, "starting")
    orders.drop(context, "never remembered")
    orders.drop(None, "starting")
    assert (set(found.children), orders.records(context, None)) == ({"other"}, frozenset())
    # what a start that never comes leaves behind is bounded: the oldest goes first
    for n in range(orders.MAX_CHILDREN):
        orders.remember(context, f"child-{n}", None)
    assert len(found.children) == orders.MAX_CHILDREN
    assert "other" not in found.children


class Outbox:
    def __init__(self, failures: int = 0) -> None:
        self.items: list[tuple[str, dict[str, Any]]] = []
        self.failures = failures
        """So many next calls of `enqueue` raise (the store gives no connection, a statement fails)."""

    async def enqueue(self, _conn: Any, kind: str, body: dict[str, Any]) -> None:
        if self.failures > 0:
            self.failures -= 1
            raise RuntimeError("outbox")
        self.items.append((kind, body))


def test_a_refusal_counts_as_reported_only_once_its_item_is_stored() -> None:
    """`access_refused` is sent once per order - and the hub decides again only on that item. So the order is marked
    as reported after the item is stored, never before: an outbox that fails, and a transaction that does not commit,
    leave it unreported, and the next check of the same order reports it. Red before: the mark was set before the
    enqueue, so one failure silenced the refusal of that order for good."""
    item = ("access_refused", {"session_id": "s1", "seq": 1, "reason": "missing"})
    commits = [False, True, True]

    class Transaction:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, kind: Any, _exc: Any, _trace: Any) -> None:
            if kind is None and not commits.pop(0):
                raise RuntimeError("commit")

    lines: list[str] = []
    env = SimpleNamespace(
        context=SimpleNamespace(), desired=obeying(), outbox=Outbox(1), transaction=Transaction, log=lines.append
    )
    reported = orders.memory(env.context).reported

    async def main() -> None:
        # the outbox raises once: nothing is stored and nothing is marked - the next check reports the order
        with pytest.raises(RuntimeError, match="outbox"):
            await orders.refused(env, None, "s1", 1, orders.ABSENT)
        assert (env.outbox.items, reported) == ([], {})
        assert await orders.refused(env, None, "s1", 1, orders.ABSENT) is True
        assert (env.outbox.items, reported) == ([item], {"s1": 1})
        assert await orders.refused(env, None, "s1", 1, orders.ABSENT) is False
        # through `ordered.report`: an enqueue that fails inside its transaction marks nothing either
        env.outbox, order = Outbox(1), Order(2, "subscription", "file", None, "gone")
        with pytest.raises(RuntimeError, match="outbox"):
            await ordered.report(env, "s1", order, orders.ABSENT)
        assert (env.outbox.items, reported) == ([], {"s1": 1})
        # the item was enqueued but its transaction does not commit: the mark is taken back ...
        with pytest.raises(RuntimeError, match="commit"):
            await ordered.report(env, "s1", order, orders.ABSENT)
        assert ([kind for kind, _body in env.outbox.items], reported) == (["access_refused"], {})
        # ... and the next check reports the order: stored and committed, then once per order
        env.outbox = Outbox()
        await ordered.report(env, "s1", order, orders.ABSENT)
        await ordered.report(env, "s1", order, orders.ABSENT)
        assert env.outbox.items == [("access_refused", {"session_id": "s1", "seq": 2, "reason": "missing"})]
        assert reported == {"s1": 2}
        # only the mark of that order is taken back: a newer one stays
        orders.unreported(env.context, "s1", 1)
        assert reported == {"s1": 2}

    asyncio.run(main())
    assert len(lines) == 4


def test_refusals_and_observations_go_only_to_a_hub_that_decides() -> None:
    at = "2026-12-08T12:00:00.000Z"
    env = SimpleNamespace(context=SimpleNamespace(), desired=obeying(), outbox=Outbox(), at=lambda: at)
    old = SimpleNamespace(context=SimpleNamespace(), desired=state(subscriptions={"api": 5}), outbox=Outbox())
    bare = SimpleNamespace(context=None, desired=obeying(), outbox=Outbox())

    async def main() -> None:
        # a refusal is reported once per order
        assert await orders.refused(env, None, "s1", 1, orders.ABSENT) is True
        assert await orders.refused(env, None, "s1", 1, orders.ABSENT) is False
        assert await orders.refused(env, None, "s1", 2, orders.SEALED_USE) is True
        assert await orders.refused(old, None, "s1", 1, orders.ABSENT) is False
        assert await orders.refused(bare, None, "s1", 1, orders.ABSENT) is False
        # an observation needs the order the gateway holds
        limited = {"status": 429, "model": OPUS}
        assert await orders.observed(env, None, "s1", limited, at) is False
        orders.memory(env.context).held["s1"] = 4
        orders.memory(old.context).held["s1"] = 4
        assert await orders.observed(env, None, "s1", limited, "not a time") is True
        assert await orders.observed(env, None, "s1", {"status": 200}, at) is False
        assert await orders.observed(old, None, "s1", limited, at) is False
        assert await orders.observed(bare, None, "s1", limited, at) is False

    asyncio.run(main())
    assert env.outbox.items == [
        ("access_refused", {"session_id": "s1", "seq": 1, "reason": "missing"}),
        ("access_refused", {"session_id": "s1", "seq": 2, "reason": "sealed_use"}),
        ("access_observation", {"session_id": "s1", "seq": 4, "at": at, "status": "429"}),
    ]
    assert (old.outbox.items, bare.outbox.items) == ([], [])
    body = {"session_id": "s1", "seq": 1, "at": at}
    for status in (401, 403, 429, 402):
        assert orders.observation("s1", 1, {"status": status}, at) == {**body, "status": str(status)}
    refused = {"status": 400, "refusal": "model_not_in_plan", "model": OPUS}
    assert orders.observation("s1", 1, refused, at) == {**body, "status": "model_not_in_plan", "model": OPUS}
    for nothing in ({"status": 200}, {"status": True}, {"status": "429"}, {}, {"refusal": "model_not_in_plan"}):
        assert orders.observation("s1", 1, nothing, at) is None
    # the gateway's own answer (its turn gate, its budget, ...) is no fact about the provider's access
    for status in (401, 403, 429, 402):
        own = {"status": status, "retry_after": 60, orders.GATEWAY_REFUSAL: True}
        assert orders.observation("s1", 1, own, at, wait=True) is None
    assert orders.observation("s1", 1, {**refused, orders.GATEWAY_REFUSAL: True}, at) is None
    # only the mark `true` counts: anything else is the provider's answer as before
    for other in (False, None, 1, "true"):
        marked = {"status": 403, orders.GATEWAY_REFUSAL: other}
        assert orders.observation("s1", 1, marked, at) == {**body, "status": "403"}


@pytest.mark.parametrize(
    ("fallback", "expected"),
    [
        ({"api": 4}, {"retry_after": 3600}),  # a hub that takes the provider's wait (FIX-02 amendment 2026-12-11)
        ({"api": 3}, {}),
        (None, {}),  # a hub that sends no `model_fallback`
    ],
)
def test_the_providers_wait_goes_with_a_429_only_to_a_hub_that_takes_it(
    fallback: dict[str, int] | None, expected: dict[str, int]
) -> None:
    """Review 2 of #903: `observed` sends `retry_after` of a `429` (the hub decides from it whether the access is used
    up) only towards a hub with `model_fallback.api` 4; an older hub would refuse the item for the field."""
    at = "2026-12-11T12:00:00.000Z"
    desired = {key: value for key, value in obeying().items() if key != "model_fallback"}
    if fallback is not None:
        desired["model_fallback"] = fallback
    env = SimpleNamespace(context=SimpleNamespace(), desired=desired, outbox=Outbox(), at=lambda: at)
    orders.memory(env.context).held["s1"] = 4

    async def main() -> None:
        assert await orders.observed(env, None, "s1", {"status": 429, "retry_after": 3600, "model": OPUS}, at) is True

    asyncio.run(main())
    assert env.outbox.items == [
        ("access_observation", {"session_id": "s1", "seq": 4, "at": at, "status": "429", **expected})
    ]


# --- a start on the ordered access ---


def test_the_runner_provisions_the_ordered_entry_while_a_freer_one_is_listed(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        # the owner has an own subscription and the pool a second entry `b`: this device takes neither in its place
        report = await found.start(1, **vars(give(found, 1, on_entry("a"))))
        assert report.started
        sid = session_id()
        assert found.pool.bindings == {sid: ENTRY_A}
        [(_sid, credential)] = found.credentials()
        assert secret(credential) == token(1)
        assert orders.memory(found.context).held == {sid: 1}
        assert f"order_provisioned session_id={sid} seq=1 access=operator" in found.log()
        stored = await found.stored(sid)
        assert stored.model_access == "subscription"
        assert await access.stored_access(found.kit.session_env, stored) == ("operator", limits.operator_key(ENTRY_A))
        assert await found.kit.of_kind("access_refused") == []

    case(store_dsn, tmp_path, body)


def test_every_kind_of_order_is_provisioned_as_ordered(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        store_record(found.env, "anthropic_api_key", api_key_body())
        own = await ordered.resolve(env, give(found, 1, order()))
        assert (own.label, own.key, secret(own.credential)) == ("subscription", limits.own_key(ALICE), TOKEN)
        key = await ordered.resolve(env, give(found, 1, order(2, "api_key")))
        assert (key.label, key.key, secret(key.credential)) == ("api_key", None, API_KEY)
        platform = await ordered.resolve(env, give(found, 1, order(3, "platform", None)))
        assert (platform.label, platform.stamp.access, platform.wait) == ("platform", "platform", None)
        # a model the task requires is run on the ordered access, never replaced
        asked = await ordered.resolve(
            env, give(found, 1, order(4, "platform", None), model_id_pref=FLASH, model_required=True)
        )
        assert asked.choice.model_id == FLASH
        assert orders.memory(found.context).held == {session_id(): 4}
        assert found.pool.bindings == {}
        # what a start would get now by its order: the label and the key only, nothing is opened
        again = await ordered.resolve(env, give(found, 1, on_entry("b", 5)))
        assert (again.label, again.key) == ("operator", limits.operator_key(ENTRY_B))
        probe = ordered.outcome(env, give(found, 1, on_entry("b", 5)))
        assert isinstance(probe, access.Resolved)
        assert (probe.label, probe.key, probe.credential) == ("operator", limits.operator_key(ENTRY_B), {})
        assert ordered.key_of(env, desired(1), orders.parse(order())) == limits.own_key(ALICE)
        assert ordered.key_of(env, desired(1), orders.parse(order(1, "api_key"))) is None
        assert ordered.key_of(env, desired(1), orders.parse(order(1, "platform", None))) is None  # a platform device
        # what a start would get: the wait of the order, nothing without an order or an access
        held = ordered.outcome(env, give(found, 1, {**on_entry("a", 6), "wait": waiting(AT + HOUR, True)}))
        assert held == access.Wait(until=AT + HOUR, choice=True)
        assert ordered.outcome(env, give(found, 1, None)) is None
        assert ordered.outcome(env, give(found, 1, order(7, None, None, reason="model_access_unavailable"))) is None
        # an order whose access does not serve the required model names an access all the same: it is told apart
        # from an order without one, so no caller takes it for "nothing to do"
        unserved = give(found, 1, order(8), model_id_pref=FLASH, model_required=True)
        assert ordered.outcome(env, unserved) == ordered.Unserved(orders.MODEL_NOT_SERVED)

    case(store_dsn, tmp_path, body)


def test_a_main_session_starts_on_the_ordered_access_and_waits_with_the_hubs_wait(
    store_dsn: str, tmp_path: Path
) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        until = AT + HOUR
        report = await found.start(1, **vars(give(found, 1, {**on_entry("a"), "wait": waiting(until, True)})))
        assert report.started
        sid = session_id()
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.until, pause.dfx_choice, pause.from_access) == (
            pauses.WAIT,
            pauses.stamp(until),
            True,
            "operator",
        )
        assert pauses.held(found.context, sid)
        # the hub wrote the wait with its order: this device reports none (ADR-818 section 6)
        assert await found.kit.of_kind("session_wait") == []
        # a child never waits: the hub orders it no access then, and an order that waits is carried out without a pause
        child = give(found, 2, {**on_entry("b"), "wait": waiting(until)}, depth=1, parent_session_id=sid)
        resolved = await ordered.resolve(env, child)
        assert resolved.wait is None
        assert await found.pause_row(session_id(2)) is None

    case(store_dsn, tmp_path, body)


def test_without_an_order_a_session_gets_no_access(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        # the hub decides but sent no order: nothing is walked, the start fails loudly
        report = await found.start(1, **vars(give(found, 1, None)))
        assert (report.started, report.reason) == (False, orders.MISSING)
        assert ("failed", orders.MISSING) in await found.kit.transitions(session_id())
        assert found.credentials() == []
        assert found.pool.bindings == {}
        # an order without an access ends the start with the hub's reason
        for reason, expected in (
            ("model_access_unavailable", access.UNAVAILABLE),
            ("model_quota_exhausted", access.QUOTA),
            # ADR-1027: the task's pinned combination cannot run; the runner tries nothing else
            ("combination_unavailable", ordered.COMBINATION_UNAVAILABLE),
            ("something_else", access.UNAVAILABLE),
            (None, access.UNAVAILABLE),
        ):
            with pytest.raises(access.AccessRefused) as refused:
                await ordered.resolve(env, give(found, 2, order(1, None, None, reason=reason)))
            assert refused.value.reason == expected

    case(store_dsn, tmp_path, body)


def test_towards_a_hub_without_orders_no_session_starts_and_a_running_one_keeps_what_it_holds(
    store_dsn: str, tmp_path: Path
) -> None:
    """ADR-818 section 7, new runner and old hub (`subscriptions.api` below 6, or none): this device has no choice
    logic any more, so it starts and resumes no session on a model access - loudly, with `access_order_missing` -
    whatever an entry carries; a session that already runs keeps what its gateway holds and is renewed from the same
    entry only. Nothing is reported that such a hub does not take."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        sid = await started(found, 1, on_entry("a"))
        olds = (state(listed(1, on_entry("b", 2)), subscriptions=OLD_HUB), {"sessions": [listed(1, order(2))]})
        for n, old in enumerate(olds, 2):
            found.set_desired(old)
            assert orders.obeys(old) is False
            # no order counts, also one the entry carries: neither for a start ...
            wanted = desired(n, access=orders.parse(order()))
            assert ordered.current(env, wanted) is None
            assert ordered.outcome(env, wanted) is None
            report = await found.start(n, access=orders.parse(order()))
            assert (report.started, report.reason) == (False, orders.MISSING)
            assert ("failed", orders.MISSING) in await found.kit.transitions(session_id(n))
            # ... nor for the running session: it is neither moved to `b` nor paused nor withdrawn
            await renew(found, sid)
            await fallback.run_once(found.deliverer)
            assert found.pool.bindings == {sid: ENTRY_A}
            assert (await found.stored(sid)).state == "working"
            assert await found.pause_row(sid) is None
        assert len(found.credentials()) == 1
        # the subscription was renewed: the running session gets the new token, from the same entry
        found.set_desired(olds[0])
        found.replace("a", token(8))
        await renew(found, sid)
        assert secret(found.credentials()[-1][1]) == token(8)
        assert found.pool.bindings == {sid: ENTRY_A}
        # what its gateway observes is no item such a hub knows, and no mark here either
        found.emit(429)
        found.emit(401)
        await found.consume()
        assert await found.kit.of_kind("access_observation") == []
        assert await found.kit.of_kind("access_refused") == []
        assert await found.limits() == 0

    case(store_dsn, tmp_path, body)


# --- the runner's own check ---


def test_a_failed_check_provisions_nothing_and_reports_the_refusal(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_waiting(monkeypatch)

    async def body(found: FKit) -> None:
        env = found.kit.session_env

        async def refusal(given: dict[str, Any], **over: Any) -> str:
            with pytest.raises(ordered.Refused) as refused:
                await ordered.provide(env, give(found, 1, given, **over), orders.parse(given))
            return refused.value.reason

        assert await refusal(on_file("gone")) == orders.ABSENT
        assert await refusal(on_entry(BROKEN)) == orders.UNREADABLE
        assert await refusal(order(1, "api_key")) == orders.ABSENT  # the owner has no such record
        assert await refusal(order(), model_id_pref=FLASH, model_required=True) == orders.MODEL_NOT_SERVED
        with pytest.raises(ordered.Refused, match=orders.ORDER_INVALID):
            await ordered.provide(env, desired(1), Order(1, None))

        async def unusable(*_args: object) -> str:
            return access.UNUSABLE

        monkeypatch.setattr(access, "owner_opened", unusable)
        assert await refusal(order()) == orders.UNREADABLE
        monkeypatch.undo()
        no_waiting(monkeypatch)
        # the key of DFX access is not on this device; a spent budget refuses a start, not a renewal
        key = env.platform_key
        env.platform_key = lambda _org=None: None
        assert await refusal(order(1, "platform", None)) == orders.ABSENT
        env.platform_key = key
        spent: dict[str, Any] = {"platform_budget": [{"org_id": ORG, "usd_per_day": 1.0, "spent_usd": 2.0}]}
        found.set_desired(obeying(listed(1, order(1, "platform", None)), **spent))
        with pytest.raises(access.AccessRefused, match=access.BUDGET):
            await ordered.provide(env, desired(1), Order(1, "platform"))
        renewed = await ordered.provide(env, desired(1), Order(1, "platform"), start=False)
        assert renewed.label == "platform"
        # the start: nothing is provisioned, the refusal is reported once, no other access is taken in its place
        report = await found.start(1, **vars(give(found, 1, on_file("gone", 2))))
        assert (report.started, report.reason) == (False, access.UNAVAILABLE)
        assert found.credentials() == []
        assert found.pool.bindings == {}
        assert await found.kit.of_kind("access_refused") == [
            {"session_id": session_id(), "seq": 2, "reason": "missing"}
        ]
        assert f"order_refused session_id={session_id()} seq=2 reason=missing" in found.log()

    case(store_dsn, tmp_path, body)


def test_the_checks_of_an_ordered_record(store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(found: FKit) -> None:
        env, pool = found.kit.session_env, found.pool
        opened: list[str] = []

        async def read(_context: Any, _pool: Any, record: str, _owner: str) -> bool:
            opened.append(record)
            return record == RECORD and SHARED in pool.shared

        monkeypatch.setattr(operator, "_shared_entry", read)
        other = "01930061-0000-7000-8000-000000000061"
        rows = [
            {"subscription_id": RECORD, "owner_id": ALICE, "orgs": [ORG]},
            {"subscription_id": other, "owner_id": ALICE, "orgs": [ORG]},
        ]
        given = on_record()

        def ordered_state(*shared: Any) -> Any:
            found.set_desired(obeying(listed(1, given), subscriptions={"api": 6, "shared": list(shared)}))
            return desired(1, access=orders.parse(given))

        async def refusal(*shared: Any) -> str:
            with pytest.raises(ordered.Refused) as refused:
                await ordered.entry(env, ordered_state(*shared), orders.parse(given))
            return refused.value.reason

        # the record does not open on this device: no entry, and only the ordered record was asked for
        assert await refusal(*rows) == orders.UNREADABLE
        assert set(opened) == {RECORD}
        pool.reported[f"shared:{RECORD}"] = "invalid"
        assert await refusal(*rows) == orders.RECORD_INVALID
        pool.expires[SHARED] = pool.wall() - 1.0
        assert await refusal(*rows) == orders.TOKEN_EXPIRED
        pool.expires.clear()
        pool.reported.clear()
        # the list of the device state does not release it for the session's organization
        pool.shared[SHARED] = Entry((0, 0, 1, 0), SHARED_TOKEN)
        pool.uses[SHARED] = Use(ALICE, False, frozenset({ORG}), 1)
        assert await refusal({**rows[0], "orgs": [other]}) == orders.NOT_RELEASED
        pool.shared[SHARED] = Entry((0, 0, 1, 0), SHARED_TOKEN)
        assert await refusal() == orders.NOT_RELEASED
        # the sealed use does not allow it
        pool.shared[SHARED] = Entry((0, 0, 1, 0), SHARED_TOKEN)
        pool.uses[SHARED] = Use(ALICE, False, frozenset({other}), 1)
        assert await refusal(*rows) == orders.SEALED_USE
        # every check passed: exactly this record is provisioned
        pool.uses[SHARED] = Use(ALICE, False, frozenset({ORG}), 1)
        pool.shared[SHARED] = Entry((0, 0, 1, 0), SHARED_TOKEN)
        resolved = await ordered.resolve(env, ordered_state(*rows))
        assert (resolved.label, secret(resolved.credential)) == ("operator", SHARED_TOKEN)
        assert pool.bindings == {session_id(): SHARED}
        # a hub that sends no orders names no record to open. The record the live session is bound to is opened all
        # the same - its gateway holds that token, and only the opened record says whether its sealed use still
        # allows the organization -, the listed one nobody runs on is not (nor is any once no session is bound:
        # `test_the_pool_is_made_for_listed_shared_subscriptions`)
        opened.clear()
        found.set_desired(state(listed(1, given), subscriptions={"api": 5, "shared": rows}))
        await operator.refresh_shared(found.context, pool)
        assert (opened, sorted(pool.shared), sorted(pool.uses)) == ([RECORD], [SHARED], [SHARED])
        assert pool.released == {SHARED: frozenset({ORG}), orders.SHARED_PREFIX + other: frozenset({ORG})}

        # no pool on this device
        async def none(_context: Any) -> None:
            return None

        monkeypatch.setattr(operator, "refreshed", none)
        assert await refusal(*rows) == orders.ABSENT
        with pytest.raises(ordered.Refused, match=orders.ORDER_INVALID):
            await ordered.provide(SimpleNamespace(context=None), desired(1), orders.parse(given))

    case(store_dsn, tmp_path, body)


def test_a_refused_start_takes_the_hubs_next_order(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the time the runner takes the hub's next order for, and the pause between two tries of a start; the suites
    # run without both (conftest). The time outlasts the period of the hub's job, which makes the decision again
    # when the one at once failed
    assert NEXT_S == 90.0 > HUB_REVIEW_S
    monkeypatch.setattr(ordered, "NEXT_S", NEXT_S)
    monkeypatch.setattr(ordered, "POLL_S", POLL_S)

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        now = [1000.0]
        env.clock = lambda: now[0]
        kept = orders.memory(found.context).refusals
        waits: list[float] = []

        async def decided(seconds: float) -> None:
            # the hub decided again at once: its next order arrives with the next device state
            waits.append(seconds)
            found.set_desired(obeying(listed(1, on_entry("a", len(waits) + 1))))

        monkeypatch.setattr(ordered, "sleep", decided)
        resolved = await ordered.resolve(env, give(found, 1, on_file("gone")))
        assert (resolved.label, resolved.key, waits) == ("operator", limits.operator_key(ENTRY_A), [POLL_S])
        assert await found.kit.of_kind("access_refused") == [
            {"session_id": session_id(), "seq": 1, "reason": "missing"}
        ]
        assert kept == {}  # provisioned: nothing of the refused order is left

        # the hub keeps ordering what this device cannot provision: the start gives up after `TRIES` orders - and
        # does not wait for a further one after the last of them
        waits.clear()

        async def again(_seconds: float) -> None:
            waits.append(0.0)
            found.set_desired(obeying(listed(2, on_file("gone", len(waits) + 1))))

        monkeypatch.setattr(ordered, "sleep", again)
        with pytest.raises(access.AccessRefused, match=access.UNAVAILABLE):
            await ordered.resolve(env, give(found, 2, on_file("gone")))
        assert len(await found.kit.of_kind("access_refused")) == 1 + ordered.TRIES
        assert (len(waits), kept) == (ordered.TRIES - 1, {})

        # no new order: the start gives up once the time has passed, not before
        async def passes(_seconds: float) -> None:
            waits.append(30.0)
            now[0] += 30.0

        waits.clear()
        monkeypatch.setattr(ordered, "sleep", passes)
        with pytest.raises(access.AccessRefused, match=access.UNAVAILABLE):
            await ordered.resolve(env, give(found, 3, on_file("gone")))
        assert (sum(waits), kept) == (NEXT_S, {})
        assert len(await found.kit.of_kind("access_refused")) == 2 + ordered.TRIES  # reported once, not per try

    case(store_dsn, tmp_path, body)


def test_one_try_for_the_ordered_access_never_waits(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`ordered.attempt` runs inside reconcile steps (a resume), where no new device state can arrive: with the real
    times it answers at once, whatever the order - the refusal is reported and remembered, and the next try takes the
    hub's next order."""
    monkeypatch.setattr(ordered, "NEXT_S", NEXT_S)
    monkeypatch.setattr(ordered, "POLL_S", POLL_S)

    async def never(_seconds: float) -> None:
        raise AssertionError("one try waited for the hub's next order")

    monkeypatch.setattr(ordered, "sleep", never)

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        env.clock = lambda: 1000.0
        kept = orders.memory(found.context).refusals
        sid = session_id()
        # also the next try, while the order is still the refused one
        for _try in range(2):
            with pytest.raises(ordered.Pending):
                await ordered.attempt(env, give(found, 1, on_file("gone")))
        assert kept == {sid: orders.Refusal(1, 1, 1000.0)}
        assert await found.kit.of_kind("access_refused") == [{"session_id": sid, "seq": 1, "reason": "missing"}]
        # the hub's next order is refused as well: the second of this start, still tried again
        with pytest.raises(ordered.Pending):
            await ordered.attempt(env, give(found, 1, on_file("gone", 2)))
        assert kept == {sid: orders.Refusal(2, 2, 1000.0)}
        # the one after it is provisioned: nothing of the refused orders is left
        resolved = await ordered.attempt(env, give(found, 1, on_entry("a", 3)))
        assert (resolved.label, kept) == ("operator", {})
        # a session that ended meanwhile leaves nothing behind
        with pytest.raises(ordered.Pending):
            await ordered.attempt(env, give(found, 2, on_file("gone")))
        orders.forget(found.context, set())
        assert kept == {}
        # without a daemon context nothing can be remembered: a refused order ends the try at once
        bare = SimpleNamespace(
            context=None,
            log=found.lines.append,
            desired=obeying(listed(5, on_file("gone"))),
            transaction=env.transaction,
            clock=env.clock,
        )
        with pytest.raises(access.AccessRefused, match=access.UNAVAILABLE):
            await ordered.attempt(bare, desired(5, access=orders.parse(on_file("gone"))))
        # and nothing is kept of a provisioning
        same = await ordered._resolved(bare, desired(1), Order(1, "subscription", "own"), resolved)
        assert same is resolved

    case(store_dsn, tmp_path, body)


# --- running sessions follow the order ---


async def started(found: FKit, n: int, given: dict[str, Any], **over: Any) -> str:
    report = await found.start(n, **vars(give(found, n, given, **over)))
    assert report.started
    await found.state(session_id(n), "working")
    return session_id(n)


async def renew(found: FKit, sid: str) -> None:
    await gateways.refresh(found.kit.session_env, await found.stored(sid))


async def runs_on(found: FKit, sid: str) -> tuple[Any, str | None]:
    """`(label, access key)` the session's row names (`access.stored_access`: the continuation sentence and its next
    pause read them) and the subscription record its gateway's credential names for the usage of the requests it serves
    (`model.served.marked`, for a guest with the change `SERVED_BY`)."""
    row = await found.stored(sid)
    held = [credential for session, credential in found.credentials() if session == sid][-1]
    return await access.stored_access(found.kit.session_env, row), held.get("subscription_id")


async def own_record(found: FKit) -> str:
    """The record ID of the owner's own subscription as this device caches it."""
    async with found.env.pool.connection() as conn:
        record = access.record_of(await cache.cached(conn, ALICE, "claude_subscription"))
    assert record is not None
    return record


def test_a_new_order_of_the_same_kind_moves_the_session_in_place(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        await found.guest_knows(guest_features.SERVED_BY)
        sid = await started(found, 1, on_entry("a"))
        # the same order: nothing is provisioned again
        await renew(found, sid)
        assert len(found.credentials()) == 1
        # a new order names the other entry: the gateway gets its token, the session keeps running
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        await renew(found, sid)
        assert found.pool.bindings == {sid: ENTRY_B}
        assert [secret(body) for _sid, body in found.credentials()] == [token(1), token(2)]
        assert orders.memory(found.context).held == {sid: 2}
        assert f"order_entry session_id={sid} seq=2 file={ENTRY_B}" in found.log()
        assert (await found.stored(sid)).state == "working"
        assert await found.pause_row(sid) is None
        assert await runs_on(found, sid) == (("operator", limits.operator_key(ENTRY_B)), entry_id("b"))
        # the owner's own record after a subscription of the organization: same kind, in place
        found.set_desired(obeying(listed(1, order(3))))
        await renew(found, sid)
        assert found.pool.bindings == {}
        assert secret(found.credentials()[-1][1]) == TOKEN
        assert orders.memory(found.context).held == {sid: 3}
        # ... and the session's row names the access it runs on now, not the former subscription: the continuation
        # sentence and its next pause read the label and the key; the new credential names its record for the usage
        own = (("subscription", limits.own_key(ALICE)), await own_record(found))
        assert await runs_on(found, sid) == own
        assert f"order_access session_id={sid} seq=3 access=subscription" in found.log()
        await renew(found, sid)
        assert len(found.credentials()) == 3
        # the other direction - from the owner's own record onto a subscription of the organization - and back
        found.set_desired(obeying(listed(1, on_entry("a", 4))))
        await renew(found, sid)
        assert await runs_on(found, sid) == (("operator", limits.operator_key(ENTRY_A)), entry_id("a"))
        found.set_desired(obeying(listed(1, order(5))))
        await renew(found, sid)
        assert (await runs_on(found, sid), len(found.credentials())) == (own, 5)
        # another kind is not provisioned in place: the gateway keeps what it holds until the session is suspended
        found.set_desired(obeying(listed(1, order(6, "api_key"))))
        await renew(found, sid)
        assert len(found.credentials()) == 5
        assert orders.memory(found.context).held == {sid: 5}
        assert await runs_on(found, sid) == own
        # a session the hub sent no order for keeps what it holds, renewed from the same record only
        # (a hub that obeys orders: `ordered.current` falls back to the order the session's entry names, none here)
        found.set_desired(obeying(listed(1, None)))
        store_record(
            found.env, "claude_subscription", {"token": token(9), "email": None, "kind": "setup_token"}, version=2
        )
        await cache.refresh_owner(found.context, ALICE)
        await renew(found, sid)
        assert secret(found.credentials()[-1][1]) == token(9)
        assert orders.memory(found.context).held == {sid: 5}
        assert ordered.away(env, "subscription", desired_of(env, await found.stored(sid))) is False
        # ... and the same towards a hub that sends no orders at all (`orders.obeys` false)
        found.set_desired(state(listed(1, None), subscriptions=OLD_HUB))
        store_record(
            found.env, "claude_subscription", {"token": token(10), "email": None, "kind": "setup_token"}, version=3
        )
        await cache.refresh_owner(found.context, ALICE)
        await renew(found, sid)
        assert secret(found.credentials()[-1][1]) == token(10)
        assert orders.memory(found.context).held == {sid: 5}

    case(store_dsn, tmp_path, body)


def test_a_renewal_that_follows_an_order_keeps_the_sessions_program(store_dsn: str, tmp_path: Path) -> None:
    """The renewal path (`gateways.taken` -> `access.remember`) writes the session's agent program like its start: a
    row without one (an older store) gets it, so the production-log rule (`loki.reads.task_outside`) never counts a
    session of the first program as outside after a renewal; a program once kept is never replaced."""
    program_sql = "SELECT agent_program FROM runner.session WHERE id = %s"

    async def program_of(found: FKit, sid: str) -> str | None:
        async with found.env.pool.connection() as conn:
            row = await (await conn.execute(program_sql, (sid,))).fetchone()
        assert row is not None
        return None if row[0] is None else str(row[0])

    async def set_program(found: FKit, sid: str, program: str | None) -> None:
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET agent_program = %s WHERE id = %s", (program, sid))

    async def body(found: FKit) -> None:
        await found.guest_knows(guest_features.SERVED_BY)
        sid = await started(found, 1, on_entry("a"))
        assert await program_of(found, sid) == "claude-code"  # the start keeps it
        await set_program(found, sid, None)
        found.set_desired(obeying(listed(1, order(2))))  # the owner's own record: in place, the row follows
        await renew(found, sid)
        assert f"order_access session_id={sid} seq=2 access=subscription" in found.log()
        assert await program_of(found, sid) == "claude-code"
        await set_program(found, sid, "another-program")
        found.set_desired(obeying(listed(1, on_entry("a", 3))))  # back to the organization's subscription
        await renew(found, sid)
        assert await runs_on(found, sid) == (("operator", limits.operator_key(ENTRY_A)), entry_id("a"))
        assert await program_of(found, sid) == "another-program"

    case(store_dsn, tmp_path, body)


def test_a_renewal_speaks_of_the_order_it_carried_out(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The order is read once per renewal (`gateways.read_order`): while the credential is put to the guest a new
    device state may arrive with the hub's next order - of another kind. The session's row and the `seq` its
    observations are reported under follow the order that was provisioned, and the next renewal carries the newer
    one out. Red before: the row's follow-up read the order again and failed on its assertion of the kind."""

    async def body(found: FKit) -> None:
        store_record(found.env, "anthropic_api_key", api_key_body())
        await found.guest_knows(guest_features.SERVED_BY)
        sid = await started(found, 1, on_entry("a"))
        put = gateways.put
        newer = [0]

        async def arrives(env: Any, session: Any, body: Any) -> bool:
            done = await put(env, session, body)
            found.set_desired(obeying(listed(1, order(newer[0], "api_key"))))
            return done

        async def again(kit: FKit, session: str) -> None:
            await gateways.reprovision(kit.kit.session_env, session)

        for carry, name, seq, puts in ((renew, "b", 2, 2), (again, "a", 4, 3)):
            newer[0] = seq + 1
            monkeypatch.setattr(gateways, "put", arrives)
            found.set_desired(obeying(listed(1, on_entry(name, seq))))
            await carry(found, sid)
            assert found.pool.bindings == {sid: entry_name(name)}
            assert orders.memory(found.context).held == {sid: seq}
            assert await runs_on(found, sid) == (("operator", limits.operator_key(entry_name(name))), entry_id(name))
            assert (await found.stored(sid)).model_access == "subscription"
            # the newer order - another kind - is the next renewal's: a main session keeps its gateway until the
            # step `model_fallback` has suspended it
            monkeypatch.setattr(gateways, "put", put)
            await renew(found, sid)
            assert (len(found.credentials()), orders.memory(found.context).held) == (puts, {sid: seq})

    case(store_dsn, tmp_path, body)


def test_a_move_in_place_between_the_own_and_a_further_subscription_names_the_record_that_serves(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both are the access kind `subscription`, so the gateway takes the order in place - and the session's row must
    follow in both directions, and every delivered credential names the record it was opened from (`served.marked`):
    the hub shows who used how much of which subscription."""

    async def body(found: FKit) -> None:
        await found.guest_knows(guest_features.SERVED_BY)
        pool = found.pool

        async def read(_context: Any, _pool: Any, record: str, _owner: str) -> bool:
            return record == RECORD

        monkeypatch.setattr(operator, "_shared_entry", read)
        shared = {"api": 6, "shared": [{"subscription_id": RECORD, "owner_id": ALICE, "orgs": [ORG]}]}
        pool.shared[SHARED] = Entry((0, 0, 1, 0), SHARED_TOKEN)
        pool.uses[SHARED] = Use(ALICE, False, frozenset({ORG}), 1)

        def ordered_now(given: dict[str, Any]) -> None:
            found.set_desired(obeying(listed(1, given), subscriptions=shared))

        sid = await started(found, 1, order())
        own = (("subscription", limits.own_key(ALICE)), await own_record(found))
        assert await runs_on(found, sid) == own
        # from the owner's own subscription onto the further one
        ordered_now(on_record(2))
        await renew(found, sid)
        assert secret(found.credentials()[-1][1]) == SHARED_TOKEN
        assert await runs_on(found, sid) == (("operator", limits.operator_key(SHARED)), RECORD)
        # ... and back onto the owner's own
        ordered_now(order(3))
        await renew(found, sid)
        assert secret(found.credentials()[-1][1]) == TOKEN
        assert await runs_on(found, sid) == own
        # a renewal that provisions nothing writes nothing: the row is as it was
        lines = found.log().count("order_access ")
        await renew(found, sid)
        assert (found.log().count("order_access "), await runs_on(found, sid)) == (lines, own)

    case(store_dsn, tmp_path, body)


def test_this_device_moves_no_session_by_itself(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        # the hub sent no newer order and the record does not open any more: this device takes no other entry (`b` is
        # there) and waits
        found.set_desired(obeying(listed(1, None)))  # no order names an access
        found.close("a")
        await renew(found, sid)
        await renew(found, sid)
        assert found.pool.bindings == {sid: ENTRY_A}
        assert len(found.credentials()) == 1
        # told once, not per renewal
        assert found.log().count(f"operator_entry_kept session_id={sid} file={ENTRY_A}") == 1
        # the same towards a hub that sends no orders at all (`orders.obeys` false): the installed entry is kept
        found.set_desired(state(listed(1, None), subscriptions=OLD_HUB))
        await renew(found, sid)
        assert (found.pool.bindings, len(found.credentials())) == ({sid: ENTRY_A}, 1)
        assert found.log().count(f"operator_entry_kept session_id={sid} file={ENTRY_A}") == 1
        found.set_desired(obeying(listed(1, None)))
        # the record opens again with a new token: the same entry is provisioned again
        found.replace("a", token(5))
        await renew(found, sid)
        assert [secret(body) for _sid, body in found.credentials()] == [token(1), token(5)]
        assert f"kept:{sid}" not in found.pool.reported

    case(store_dsn, tmp_path, body, own=False)


@pytest.mark.parametrize("listed_shared", [LISTED, []])
def test_a_session_still_on_a_token_file_loses_its_access_and_moves_with_the_hubs_next_order(
    store_dsn: str, tmp_path: Path, listed_shared: list[dict[str, Any]]
) -> None:
    """ADR-538, amended 2026-12-27: an earlier runner bound the session to a token file and its gateway holds that
    token. A token file is released for nobody, so the first renewal takes the token away - whatever shared
    subscriptions the hub lists -, and the session continues on what the hub orders next."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, on_entry("a"))
        await operator.bind(found.context, found.pool, sid, "max-01")
        await access.keep_held(env, sid, "entry:max-01", "subscription")
        restart(found)
        shared = {"api": 6, "shared": listed_shared}
        found.set_desired(obeying(listed(1, None), subscriptions=shared))
        await renew(found, sid)
        assert secret(found.credentials()[-1][1]) == "withdrawn"
        assert f"shared_release_ended session_id={sid} file=token_file" in found.log()
        assert sid in access.provisions(found.context).withdrawn
        assert await held_holder(found, sid) == access.HELD_NONE

    case(store_dsn, tmp_path, body)


def test_a_refused_or_withdrawn_order_takes_the_token_away_at_once(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_waiting(monkeypatch)

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, on_entry("a"))
        # the next order of an older hub names a token file, which is no access: reported, the gateway keeps no token,
        # the session is paused and resumed on what the hub orders next
        found.set_desired(obeying(listed(1, on_file("gone", 2))))
        await renew(found, sid)
        assert await found.kit.of_kind("access_refused") == [{"session_id": sid, "seq": 2, "reason": "missing"}]
        assert secret(found.credentials()[-1][1]) == "withdrawn"
        assert (
            f"access_withdrawn session_id={sid} access=subscription cause={gateways.REFUSED} paused=true" in found.log()
        )
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.from_access, pause.interrupted) == (pauses.SWITCH, "operator", True)
        assert sid in access.provisions(found.context).withdrawn
        # an order without an access and without a wait: the session fails with the reason people see
        other = await started(found, 2, order(1, "api_key"))
        found.set_desired(obeying(listed(2, order(2, None, None, reason="model_access_unavailable"))))
        await renew(found, other)
        assert f"order_without_access session_id={other} seq=2" in found.log()
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(other)
        # ... and with a wait it is paused with the hub's wait, whatever kind it ran on
        third = await started(found, 3, order(1, "platform", None))
        until = AT + HOUR
        found.set_desired(obeying(listed(3, {**order(2, None, None), "wait": waiting(until, True)})))
        await gateways.reprovision(env, third)
        pause = await found.pause_row(third)
        assert pause is not None
        assert (pause.kind, pause.until, pause.dfx_choice, pause.from_access) == (
            pauses.WAIT,
            pauses.stamp(until),
            True,
            "platform",
        )
        # a child is never paused: it fails
        child = await started(found, 4, on_entry("b"), depth=1, parent_session_id=sid)
        found.set_desired(obeying(listed(4, on_file("gone", 2), depth=1, parent_session_id=sid)))
        await renew(found, child)
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(child)

    case(store_dsn, tmp_path, body)


async def held_holder(found: FKit, sid: str) -> str | None:
    """The holder of the session's credential as its row keeps it (`runner.session.held_holder`: written once a
    delivery succeeded and, while empty, also before one)."""
    async with found.env.pool.connection() as conn:
        row = await (await conn.execute("SELECT held_holder FROM runner.session WHERE id = %s", (sid,))).fetchone()
    assert row is not None
    holder: str | None = row[0]
    return holder


def own_holder(found: FKit, kind: str, program: str | None = None) -> str:
    """The holder of the owner's own record of the access kind `kind` (`access.holder_of`)."""
    record = found.env.hub.records[(ALICE, RECORD_KINDS[program][kind])]
    return f"owner:{ALICE}:{record['header']['id']}"


def restart(found: FKit) -> None:
    """A restart of the daemon: the stamps of the provisionings, kept in its memory only, are gone."""
    access.provisions(found.context).stamps.clear()


BACKFILL = (
    Path(__file__).resolve().parents[4]
    / "src/agent_runner/store/migrations/20261224013500_session_held_holder_backfill.sql"
)
"""The runner migration that fills the holder of a live session provisioned before the holder was kept."""


def test_no_running_session_is_stopped_by_the_upgrade_that_backfills_its_holder(store_dsn: str, tmp_path: Path) -> None:
    """The owner's decision on #2371, over the real store, the real SQL of the migration and the real renewal: three
    running sessions provisioned before the holder was kept (`held_holder` and `held_access` NULL) - bound to the pool's
    entry `a`, with only its origin on the pool (`runner.operator_origin`, on its owner's own subscription), and on its
    owner's own API key -, and a stopped one. The migration fills the bound one with `entry:a`, the two others with
    their owner on their stored kind - the evidence the renewal decided them on before -, and leaves the stopped one
    alone. The first renewal after the restart, without an order, withdraws nothing, fails no session and keeps the
    holders; the owner's now name the record the guest took."""

    async def body(found: FKit) -> None:
        owner = "owner:" + desired().owner_id
        store_record(found.env, "anthropic_api_key", api_key_body())
        sids = [
            await started(found, 1, on_entry("a")),
            await started(found, 2, order(1)),
            await started(found, 3, order(1, "api_key")),
        ]
        stopped = await started(found, 4, order(1))
        async with found.env.pool.connection() as conn:
            await conn.execute("INSERT INTO runner.operator_origin (session_id) VALUES (%s)", (sids[1],))
            await conn.execute("UPDATE runner.session SET state = 'stopped' WHERE id = %s", (stopped,))
        restart(found)
        env = found.kit.session_env
        for sid in [*sids, stopped]:
            await access.keep_held(env, sid, None)  # provisioned before the holder was kept
        async with found.env.pool.connection() as conn:
            await conn.execute(BACKFILL.read_text(encoding="utf-8"))
        expected = [(f"entry:{ENTRY_A}", "subscription"), (owner, "subscription"), (owner, "api_key")]
        assert [(await held_holder(found, sid), await held_kind(found, sid)) for sid in sids] == expected
        assert (await held_holder(found, stopped), await held_kind(found, stopped)) == (None, None)
        assert [await access.backfilled(env, sid) for sid in [*sids, stopped]] == [True, True, True, False]
        found.set_desired(state(*(listed(n, None) for n in (1, 2, 3)), subscriptions=OLD_HUB))  # no order
        delivered = len(found.credentials())
        for sid in sids:
            await renew(found, sid)
        assert "withdrawn" not in [secret(body) for _sid, body in found.credentials()[delivered:]]
        assert not any(sid in access.provisions(found.context).withdrawn for sid in sids)
        for sid in sids:
            assert all(transition[0] != "failed" for transition in await found.kit.transitions(sid))
        named = [expected[0], *((own_holder(found, kind), kind) for kind in ("subscription", "api_key"))]
        assert [(await held_holder(found, sid), await held_kind(found, sid)) for sid in sids] == named

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("refused", [True, False])
def test_a_backfilled_holder_of_an_interrupted_change_is_withdrawn_when_its_first_delivery_fails(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, refused: bool
) -> None:
    """Review 1 of #2371 at 4315424a, finding 1, over the real store, the real migration SQL and the real renewal: the
    guest holds entry `a`, the order moves the session to `b` (bound before its delivery), and the daemon stops after
    the put and before its record - the write-ahead of #2311 (`access.before_delivery`) left the row NULL, `a` or `b`.
    The upgrade's migration fills `entry:b` from the binding, a guess it marks (`access.backfilled`). A failed first
    delivery of `b` after it withdraws the access as before the holder was kept (`credential_undelivered`) - never `a`
    left live under the order of `b`; a delivery the guest takes keeps the session and clears the mark."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        real = access.keep_held

        async def stops(
            env: Any, session_id: str, holder: str | None, kind: str | None = None, confirmed: bool = True
        ) -> None:
            if holder == f"entry:{ENTRY_B}" and confirmed:
                raise RuntimeError("stopped")  # the daemon stops between the put of `b` and its record
            await real(env, session_id, holder, kind, confirmed)

        monkeypatch.setattr(access, "keep_held", stops)
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        with pytest.raises(RuntimeError):
            await renew(found, sid)
        monkeypatch.setattr(access, "keep_held", real)
        assert await held_holder(found, sid) is None
        restart(found)
        async with found.env.pool.connection() as conn:
            await conn.execute(BACKFILL.read_text(encoding="utf-8"))
        env = found.kit.session_env
        assert (await held_holder(found, sid), await access.backfilled(env, sid)) == (f"entry:{ENTRY_B}", True)
        if refused:
            refused_once(found)
        await renew(found, sid)
        withdrawn = sid in access.provisions(found.context).withdrawn
        assert withdrawn is refused
        assert (f"credential_undelivered session_id={sid} access=subscription" in found.log()) is refused
        assert await held_holder(found, sid) == (access.HELD_NONE if refused else f"entry:{ENTRY_B}")
        assert not await access.backfilled(env, sid)

    case(store_dsn, tmp_path, body)


def test_after_a_restart_a_refused_delivery_to_a_guest_that_holds_nothing_keeps_the_session(
    store_dsn: str, tmp_path: Path
) -> None:
    """Review 1 of #2371 at b453a257: the guest of a session started on entry `a` provably holds nothing (a withdrawal
    it took, `access.HELD_NONE`), the daemon restarts and the order names entry `b`. The guest refuses the put before
    it took anything (`404 not_found`): nothing of any holder is live, so the session is kept without a withdrawal
    (`gateways._same_holder_kept`), its row names nothing again, and the next renewal delivers `b`."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        await access.keep_held(found.kit.session_env, sid, access.HELD_NONE)
        restart(found)
        refusals = [guest_refusal(404, "not_found")]

        def credential(_sid: str) -> None:
            if refusals:
                raise refusals.pop()

        found.guest.on_credential = credential
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        await renew(found, sid)
        assert f"credential_undelivered session_id={sid}" not in found.log()
        assert sid not in access.provisions(found.context).withdrawn
        assert await held_holder(found, sid) == access.HELD_NONE
        await renew(found, sid)  # tried again: delivered
        stamp = access.provisions(found.context).stamps[sid]
        assert stamp.operator is not None
        assert stamp.operator[0] == ENTRY_B
        assert await held_holder(found, sid) == f"entry:{ENTRY_B}"

    case(store_dsn, tmp_path, body)


def refused_once(found: FKit) -> None:
    """The guest refuses the next `PUT .../credential` and takes the ones after it."""
    refusals = [GuestRefused("put_credential", 409, "credential_refused")]

    def credential(_sid: str) -> None:
        if refusals:
            raise refusals.pop()

    found.guest.on_credential = credential


def test_after_a_restart_a_refused_delivery_of_another_holder_withdraws_the_access(
    store_dsn: str, tmp_path: Path
) -> None:
    """Review of #2311 at a22a5fe9: the session's start confirmed the delivery of the pool's entry `a`, kept with the
    session (`held_holder` `entry:a`, `access.keep_held`). The daemon restarts (its stamps are gone), the hub orders
    entry `b`, `_ordered_entry` binds it (`operator.bind`, which rewrites `model_key`) and the guest refuses its
    credential: the holder of the last delivery it took is another one, so the access is withdrawn at once and the
    withdrawal, which the guest takes, leaves it holding nothing."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        assert await held_holder(found, sid) == f"entry:{ENTRY_A}"
        restart(found)
        refused_once(found)
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        await renew(found, sid)
        assert found.pool.bindings == {sid: ENTRY_B}
        assert f"credential_undelivered session_id={sid} access=subscription" in found.log()
        assert secret(found.credentials()[-1][1]) == "withdrawn"
        assert sid in access.provisions(found.context).withdrawn
        assert await held_holder(found, sid) == access.HELD_NONE

    case(store_dsn, tmp_path, body)


def test_after_a_restart_a_short_failure_of_the_same_holder_keeps_the_session(store_dsn: str, tmp_path: Path) -> None:
    """The same restart with the same order: the guest refuses the delivery of entry `a` once, whose holder is the one
    of the last delivery it took - nothing of another holder is live, so the session stays and the next renewal
    delivers it."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        restart(found)
        refused_once(found)
        await renew(found, sid)
        assert f"credential_undelivered session_id={sid}" not in found.log()
        assert sid not in access.provisions(found.context).withdrawn
        assert (await found.stored(sid)).state == "working"
        await renew(found, sid)  # tried again: delivered
        assert [secret(body) for _sid, body in found.credentials()] == [token(1), token(1), token(1)]
        assert access.provisions(found.context).stamps[sid].operator is not None
        assert await held_holder(found, sid) == f"entry:{ENTRY_A}"

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("program", [None, SECOND], ids=["first", "second"])
@pytest.mark.parametrize("kept", ["without-record", "another-record"])
def test_after_a_restart_a_holder_without_a_record_counts_as_its_owners_record(
    store_dsn: str, tmp_path: Path, program: str | None, kept: str
) -> None:
    """A release before kept `owner:<owner>` without the record for the first program's family. After the upgrade such
    a row says nothing about the record: a short failure of the guest keeps the session, and the next delivery it takes
    names the record. A row that names another record of the owner is another holder, whose access is withdrawn."""

    async def body(found: FKit) -> None:
        own_records(found.env, program)
        sid = await started(found, 1, order(1, "subscription"), **program_fields(program))
        named = own_holder(found, "subscription", program)
        assert await held_holder(found, sid) == named
        former = "owner:" + ALICE
        restart(found)
        row = former if kept == "without-record" else f"{former}:{RECORD}"
        await access.keep_held(found.kit.session_env, sid, row, "subscription")
        refused_once(found)
        await renew(found, sid)
        undelivered = f"credential_undelivered session_id={sid} access=subscription" in found.log()
        assert undelivered is (kept == "another-record")
        assert (sid in access.provisions(found.context).withdrawn) is undelivered
        if undelivered:
            assert await held_holder(found, sid) == access.HELD_NONE
            return
        assert await held_holder(found, sid) == former
        await renew(found, sid)  # tried again: delivered
        assert await held_holder(found, sid) == named

    case(store_dsn, tmp_path, body)


def test_a_lost_credential_keeps_the_last_holder_and_a_refused_change_after_it_withdraws(
    store_dsn: str, tmp_path: Path
) -> None:
    """Review 2 of #2311 at 087f9d6f, finding 2: a `credential_missing` record proves nothing about what the guest
    holds now (it is reported more than once, and an old record may be handled after a later delivery), so the
    reprovisioning keeps the holder the session's row names (`entry:a`). Failed deliveries of that holder keep the
    session; a failed delivery of another holder (`b`) withdraws, as a renewal's does (`gateways._undelivered`)."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        sid = await started(found, 1, on_entry("a"))
        found.guest.fail["put_credential"] = GuestRefused("put_credential", 409, "credential_refused")
        await gateways.reprovision(env, sid)
        assert await held_holder(found, sid) == f"entry:{ENTRY_A}"
        await renew(found, sid)
        assert f"credential_undelivered session_id={sid}" not in found.log()
        assert (await found.stored(sid)).state == "working"
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        await renew(found, sid)
        assert f"credential_undelivered session_id={sid} access=subscription" in found.log()
        assert sid in access.provisions(found.context).withdrawn
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(sid)  # the withdrawal was refused too

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("restarted", [False, True])
def test_a_late_credential_missing_never_hides_the_holder_of_a_refused_change(
    store_dsn: str, tmp_path: Path, restarted: bool
) -> None:
    """Review 2 of #2311 at 087f9d6f, finding 2: the guest holds entry `a` (delivered and confirmed) and the order moved
    to entry `b`; a `credential_missing` record from before that delivery is handled now, before the next renewal
    (`gateways.reprovision`, also after a restart of the daemon). The guest refuses `b`: before, the reprovisioning
    had written that the guest holds nothing and the refusal put that back, so `a` stayed live under the order of `b`.
    Now the holder `a` stays named, and the refused change withdraws the access."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        sid = await started(found, 1, on_entry("a"))
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        if restarted:
            restart(found)
        refused_once(found)
        await gateways.reprovision(env, sid)
        assert f"credential_undelivered session_id={sid} access=subscription" in found.log()
        assert sid in access.provisions(found.context).withdrawn
        assert secret(found.credentials()[-1][1]) == "withdrawn"

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("restarted", [False, True])
def test_a_change_of_holder_the_guest_took_before_its_record_is_never_named_as_the_former_holder(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, restarted: bool
) -> None:
    """Review 2 of #2311 at 087f9d6f, finding 1: the guest holds entry `a`; the order moves to `b`, the guest takes
    `b`, and the store fails before the holder `b` is kept (`restarted`: the daemon stops in that window). The
    write-ahead (`access.before_delivery`) had made the session's row name no known holder, and the stamp of `a` was
    dropped before the delivery: the order back to `a`, whose delivery the guest refuses, withdraws the access - never
    `b` left live under the order of `a`, and no delivery of `a` skipped for a stamp that still named `a`."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        real = access.keep_held

        async def store_fails(
            env: Any, session_id: str, holder: str | None, kind: str | None = None, confirmed: bool = True
        ) -> None:
            if holder == f"entry:{ENTRY_B}":
                raise RuntimeError("store")  # the guest took `b`; its record never comes
            await real(env, session_id, holder, kind, confirmed)

        monkeypatch.setattr(access, "keep_held", store_fails)
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        with pytest.raises(RuntimeError):
            await renew(found, sid)
        monkeypatch.setattr(access, "keep_held", real)
        assert await held_holder(found, sid) is None  # `a` or `b`: not known
        assert sid not in access.provisions(found.context).stamps
        if restarted:
            restart(found)
        refused_once(found)
        delivered = len(found.credentials())
        found.set_desired(obeying(listed(1, on_entry("a", 3))))
        await renew(found, sid)
        assert len(found.credentials()) > delivered  # `a` was put again, not skipped
        assert f"credential_undelivered session_id={sid} access=subscription" in found.log()
        assert sid in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


def test_a_failure_after_the_guests_hand_off_keeps_the_holder_it_may_have_taken(store_dsn: str, tmp_path: Path) -> None:
    """Review 2 of #2311 at 087f9d6f, finding 5: the guest hands the credential over before it answers
    (`agent_guest.control_routes.credential.provision`), so only `404 not_found` and `400 request_invalid` prove it did
    not take it (`guestlink.errors.credential_not_taken`). The guest holds nothing (a withdrawal it took, after a
    restart of the daemon); the delivery of `a` ends in a server error after the hand-off: `a` stays the kept holder,
    and a refused delivery of `b` after it withdraws - before, the error put back "nothing" and `a` stayed live."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET held_holder = '' WHERE id = %s", (sid,))
        restart(found)
        errors = [GuestRefused("put_credential", 409, "credential_refused"), GuestRefused("put_credential", 500, None)]

        def credential(_sid: str) -> None:
            if errors:
                raise errors.pop()

        found.guest.on_credential = credential
        await renew(found, sid)  # the server error after the hand-off
        assert await held_holder(found, sid) == f"entry:{ENTRY_A}"
        assert sid not in access.provisions(found.context).withdrawn
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        await renew(found, sid)  # refused
        assert f"credential_undelivered session_id={sid} access=subscription" in found.log()
        assert sid in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


def test_only_a_refusal_before_the_hand_off_proves_the_credential_was_not_taken() -> None:
    """`guestlink.errors.credential_not_taken`: the refusals the credential route gives before it hands the credential
    over, and nothing else - not another code, not a server error, not a lost answer."""
    from agent_runner.guestlink.errors import (  # noqa: PLC0415
        GuestRefused,
        GuestUnreachable,
        credential_not_taken,
    )

    assert credential_not_taken(GuestRefused("put_credential", 404, "not_found"))
    assert credential_not_taken(GuestRefused("put_credential", 400, "request_invalid"))
    assert not credential_not_taken(GuestRefused("put_credential", 409, "credential_refused"))
    assert not credential_not_taken(GuestRefused("put_credential", 500, None))
    assert not credential_not_taken(GuestRefused("put_credential", 500, "not_found"))
    assert not credential_not_taken(GuestUnreachable("put_credential"))


def test_a_delivery_whose_answer_was_lost_counts_as_taken(store_dsn: str, tmp_path: Path) -> None:
    """Review of #2311 at 6f9725c4: the reprovisioning's delivery of entry `a` after `credential_missing` arrives but
    its answer is lost (`GuestUnreachable`). The holder the session's row keeps stays `a` (the guest may hold it), so
    after a restart, a refused delivery of entry `b` is another holder and the access is withdrawn - the credential of
    `a` is never left live."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        sid = await started(found, 1, on_entry("a"))
        lost = [GuestUnreachable("put_credential")]

        def answer_lost(_sid: str) -> None:
            if lost:
                raise lost.pop()  # the guest took the credential, its answer never came

        found.guest.on_credential = answer_lost
        await gateways.reprovision(env, sid)
        assert await held_holder(found, sid) == f"entry:{ENTRY_A}"
        restart(found)
        refused_once(found)
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        await renew(found, sid)
        assert f"credential_undelivered session_id={sid} access=subscription" in found.log()
        assert sid in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


def test_an_undelivered_change_whose_withdrawal_is_not_confirmed_fails_the_session_and_stops_its_guest(
    store_dsn: str, tmp_path: Path
) -> None:
    """Over the real store: the gateway holds entry `a`, the order names entry `b`, and the guest refuses every
    credential - the change of holder is not delivered (`UNDELIVERED`), and the withdrawal is not confirmed either. The
    session is never paused (its guest may still hold `a`): it ends `failed` and its guest is stopped."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        found.guest.fail["put_credential"] = GuestRefused("put_credential", 409, "credential_refused")
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        await renew(found, sid)
        assert f"credential_undelivered session_id={sid} access=subscription" in found.log()
        assert secret(found.credentials()[-1][1]) == "withdrawn"  # tried, refused as well
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(sid)
        assert await found.pause_row(sid) is None
        assert f"guest_stop session_id={sid}" in found.log()
        # the change was written ahead and neither it nor the withdrawal was taken provably: `a` or `b` may be held
        assert await held_holder(found, sid) is None

    case(store_dsn, tmp_path, body)


def test_the_noted_refusals_of_ended_sessions_are_dropped(store_dsn: str, tmp_path: Path) -> None:
    """`gateways.refresh_all` drops the state it keeps for sessions that no longer live, the explicit refusals of a
    put (`Provisions.put_refused`) as well."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        gone = session_id(9)
        access.provisions(found.context).put_refused.update({sid, gone})
        await gateways.refresh_all(found.kit.session_env, set())
        assert gone not in access.provisions(found.context).put_refused

    case(store_dsn, tmp_path, body)


def test_an_unknown_holder_is_withdrawn_on_a_failed_delivery_after_a_restart(store_dsn: str, tmp_path: Path) -> None:
    """A session provisioned before the holder was kept (`held_holder` NULL, the one-time limit of the roll-out): after
    a restart a failed delivery cannot tell the holder it would leave, so the access is withdrawn."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET held_holder = NULL WHERE id = %s", (sid,))
        restart(found)
        refused_once(found)
        await renew(found, sid)
        assert f"credential_undelivered session_id={sid} access=subscription" in found.log()
        assert sid in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


async def held_kind(found: FKit, sid: str) -> str | None:
    """The access kind kept with the holder (`runner.session.held_access`, `access.keep_held`)."""
    async with found.env.pool.connection() as conn:
        row = await (await conn.execute("SELECT held_access FROM runner.session WHERE id = %s", (sid,))).fetchone()
    assert row is not None
    kind: str | None = row[0]
    return kind


def guest_refusal(status: int, code: str | None) -> Any:
    """A refusal of the guest's credential route with that status and error code."""
    return GuestRefused("put_credential", status, code)


@pytest.mark.parametrize(
    ("status", "code"), [(404, "not_found"), (400, "request_invalid"), (409, "credential_refused"), (500, None)]
)
def test_a_start_installs_its_stamp_only_once_the_guest_took_its_delivery(
    store_dsn: str, tmp_path: Path, status: int, code: str | None
) -> None:
    """Review 2 of #2334 at 0246740c, finding 1, over the real start and store: the stamp a start resolved is proposed
    only (`access.Provisions.proposed`) and installed once the guest confirmed the delivery. A delivery the guest
    refuses - before the hand-off (the two actual refusal statuses, `404 not_found` and `400 request_invalid`) or
    after it - leaves no stamp, installed or proposed, so nothing reads a holder the guest never confirmed; the
    session's row keeps no known holder (a new row: none before)."""

    async def body(found: FKit) -> None:
        found.guest.fail["put_credential"] = guest_refusal(status, code)
        report = await found.start(1, **vars(give(found, 1, on_entry("a"))))
        assert not report.started
        sid = session_id(1)
        kept = access.provisions(found.context)
        assert sid not in kept.stamps
        assert sid not in kept.proposed
        assert (await held_holder(found, sid), await held_kind(found, sid)) == (None, None)

    case(store_dsn, tmp_path, body)


def test_a_start_whose_proposed_stamp_is_missing_sends_no_credential(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2334 at 0246740c, finding 1: without the proposed stamp there is no holder to write ahead, so the
    start fails `model_access_unavailable` before it sends anything (`sessions.start.Starter._provision`)."""
    real = ordered._resolved

    async def lost(env: Any, wanted: Any, given: Order, found: Any) -> Any:
        resolved = await real(env, wanted, given, found)
        access.provisions(env.context).proposed.pop(wanted.session_id, None)
        return resolved

    monkeypatch.setattr(ordered, "_resolved", lost)

    async def body(found: FKit) -> None:
        report = await found.start(1, **vars(give(found, 1, on_entry("a"))))
        assert not report.started
        assert found.credentials() == []
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(session_id(1))

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize(
    ("status", "code", "kept"),
    [
        (404, "not_found", f"entry:{ENTRY_A}"),
        (400, "request_invalid", f"entry:{ENTRY_A}"),
        (409, "credential_refused", None),
    ],
)
def test_only_the_two_refusals_before_the_hand_off_put_the_former_holder_back(
    store_dsn: str, tmp_path: Path, status: int, code: str, kept: str | None
) -> None:
    """Review 2 of #2334 at 0246740c, finding 5, over the real store: the guest holds entry `a`, the order moves to `b`,
    and the guest refuses every credential. The write-ahead made the holder unknown; a refusal with one of the two
    statuses the credential route gives before it hands anything over (`guestlink.errors.credential_not_taken`) puts
    `a` and its kind back (`access.after_refusal`), any other one leaves it unknown. Either way the change is not
    delivered and the access withdrawn; its refused withdrawal fails the session."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        assert (await held_holder(found, sid), await held_kind(found, sid)) == (f"entry:{ENTRY_A}", "subscription")
        found.guest.fail["put_credential"] = guest_refusal(status, code)
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        await renew(found, sid)
        assert f"credential_undelivered session_id={sid} access=subscription" in found.log()
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(sid)
        assert await held_holder(found, sid) == kept
        assert await held_kind(found, sid) == (None if kept is None else "subscription")

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("program", [None, SECOND], ids=["first", "second"])
def test_a_subagents_switch_of_kind_in_place_that_is_not_confirmed_is_withdrawn(
    store_dsn: str, tmp_path: Path, program: str | None
) -> None:
    """Review 2 of #2334 at 0246740c, finding 3, over the real store: a subagent on its owner's own subscription is
    ordered onto the owner's API key, provisioned in place (`gateways._other_kind`): another record of the same owner.
    The guest's answer is lost: it may hold either one, so neither stays live - the access is withdrawn at once, for
    the sessions of both programs (`gateways.changes_holder`)."""

    async def body(found: FKit) -> None:
        own_records(found.env, program)
        parent = await started(found, 1, on_entry("a"))
        fields = {"depth": 1, "parent_session_id": parent, **program_fields(program)}
        child = await started(found, 2, order(1, "subscription"), **fields)
        held = (own_holder(found, "subscription", program), "subscription")
        assert (await held_holder(found, child), await held_kind(found, child)) == held
        found.set_desired(obeying(listed(2, order(2, "api_key"), **fields)))
        lost = [GuestUnreachable("put_credential")]

        def answer_lost(_sid: str) -> None:
            if lost:
                raise lost.pop()  # the guest took the API key or not: its answer never came

        found.guest.on_credential = answer_lost
        await renew(found, child)
        assert f"credential_undelivered session_id={child} access=api_key" in found.log()
        assert secret(found.credentials()[-1][1]) == "withdrawn"
        assert await held_holder(found, child) == access.HELD_NONE
        assert child not in access.provisions(found.context).stamps
        assert child in access.provisions(found.context).withdrawn
        assert parent not in access.provisions(found.context).withdrawn  # it holds entry `a`, not the owner's record

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("kept", [None, "own"])
def test_a_binding_made_before_its_delivery_neither_renews_nor_shields_the_session(
    store_dsn: str, tmp_path: Path, kept: str | None
) -> None:
    """Review 2 of #2334 at 0246740c, finding 2, over the real store: the session ran on its owner's own subscription
    and an order bound it to entry `b` before a delivery whose outcome is not known (`kept` None: the row names no known
    holder), or that the guest refused before taking it (`own`: the own record put back); then the daemon restarted
    and the order is gone. Without an order the renewal never infers the entry from the binding: nothing of `b` is
    delivered, an unknown holder keeps what it holds while the release of the entry it is bound to stands (the owner's
    decision on #2371: only a hub order or a verified end of the release takes it away), and a purge of the owner's
    record withdraws the session despite the binding."""

    async def body(found: FKit) -> None:
        owner = desired().owner_id
        sid = await started(found, 1, order(1, "subscription"))
        assert await held_holder(found, sid) == own_holder(found, "subscription")
        await operator.bind(found.context, found.pool, sid, ENTRY_B)
        restart(found)
        env = found.kit.session_env
        if kept is None:
            await access.keep_held(env, sid, None)
        found.set_desired(state(listed(1, None), subscriptions=OLD_HUB))  # no order names an access
        delivered = len(found.credentials())
        await renew(found, sid)
        assert all(secret(body) != token(2) for _sid, body in found.credentials()[delivered:])  # never entry `b`
        if kept is None:
            assert found.credentials()[delivered:] == []
            assert f"bound_holder_unknown_kept session_id={sid}" in found.log()
            assert f"cause={gateways.HOLDER_UNKNOWN}" not in found.log()
            assert sid not in access.provisions(found.context).withdrawn
            assert ("failed", gateways.HOLDER_UNKNOWN) not in await found.kit.transitions(sid)
        await gateways.on_purge(found.context, owner, "claude_subscription")
        assert sid in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


def test_an_unknown_holder_of_a_bound_session_without_an_order_is_withdrawn_on_an_ended_release(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2349 at 820487b6, over the real store: a bound session without an order whose holder is not known
    (`held_holder` NULL: every running pool session at the roll-out, and after any delivery whose outcome is not known)
    keeps what it holds only while its entry stands. An ended release of the further subscription it is bound to
    by its sealed use and one the hub's list no longer names withdraw it (`ENDED`) - for either holder the guest may
    hold. Red before: `target` answered `KEEP` for the unknown holder before
    `bound_target` ran."""

    async def body(found: FKit) -> None:
        pool, seated = found.pool, operator._shared_entry
        sealed = [ORG]

        def allowed_for(org: str) -> None:
            sealed[0] = org
            pool.shared[SHARED] = Entry((0, 0, 1, 0), SHARED_TOKEN)
            pool.uses[SHARED] = Use(ALICE, False, frozenset({org}), 1)

        async def read(_context: Any, _pool: Any, record: str, _owner: str) -> bool:
            # the record as `operator._shared_entry` reads it: its entry and sealed use are published by each refresh
            # that opens it, so a refresh that did not (an order for another entry) leaves none behind
            if record != RECORD:
                return await seated(_context, _pool, record, _owner)
            allowed_for(sealed[0])
            return True

        monkeypatch.setattr(operator, "_shared_entry", read)
        other = "01930061-0000-7000-8000-000000000061"
        row = {"subscription_id": RECORD, "owner_id": ALICE, "orgs": [ORG]}
        env = found.kit.session_env

        def holds(sid: str) -> list[str]:
            return [secret(credential) for session, credential in found.credentials() if session == sid]

        allowed_for(ORG)
        filed = await started(found, 2, on_entry("a"))
        found.set_desired(obeying(listed(1, on_record()), subscriptions={"api": 6, "shared": [row]}))
        report = await found.start(1, **vars(desired(1, access=orders.parse(on_record()))))
        assert report.started
        await found.state(session_id(1), "working")
        recorded = session_id(1)
        assert (holds(recorded), found.pool.bindings[recorded]) == ([SHARED_TOKEN], SHARED)
        restart(found)
        for sid in (recorded, filed):
            await access.keep_held(env, sid, None)
        # no order (a hub that sends none); the release of the further subscription ended for the organization
        allowed_for(other)
        found.set_desired(state(listed(1, None), listed(2, None), subscriptions={**OLD_HUB, "shared": [row]}))
        await renew(found, recorded)
        assert holds(recorded) == [SHARED_TOKEN, "withdrawn"]
        assert f"shared_release_ended session_id={recorded} file={SHARED}" in found.log()
        assert recorded in access.provisions(found.context).withdrawn
        # the list does not name the other session's entry any more: its release ended as well
        await renew(found, filed)
        assert holds(filed) == [token(1), "withdrawn"]
        assert f"shared_release_ended session_id={filed} file={ENTRY_A}" in found.log()
        assert filed in access.provisions(found.context).withdrawn
        assert f"bound_holder_unknown session_id={filed}" not in found.log()

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("purged", [True, False])
def test_a_resume_of_the_second_program_delivers_only_while_the_record_it_opened_is_cached(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, purged: bool
) -> None:
    """Review 2 of #2311 at 087f9d6f, finding 4, and Review 1 of #2349 at 381cede9, over the real store, the real
    credential cache and the real resume: a second-program session on its owner's own sealed subscription login
    (`ordered._program_own`, the stamp names the record) is resumed. The resume opens the cached record, proposes its
    stamp and asks the guest to create the session; while the guest does so, the owner's record is purged with the
    cache's own purge (`credentials.cache.purge`: row deleted, listeners called - the gateways' purge listener is not
    subscribed here, the case in which a purge leaves the session without that stamp alone). Under the session's lock
    the resume reads the cache (`access.record_present`): the record is gone, so nothing is delivered, the session
    fails `model_access_unavailable`, the new guest session is stopped and no stamp or proposal is left. While the
    record is still cached the resume delivers it and installs its stamp."""

    async def body(found: FKit) -> None:
        own_records(found.env, SECOND)
        fields = program_fields(SECOND)
        sid = await started(found, 1, order(1, "subscription"), **fields)
        kept = access.provisions(found.context)
        stamp = kept.stamps[sid]
        assert (stamp.owner_id, stamp.record is not None) == (ALICE, True)
        await found.state(sid, "suspended")
        found.guest.calls.clear()
        create = found.guest.create_session

        async def created_while_purged(request: Any) -> Any:
            answer = await create(request)
            if purged:
                assert await cache.purge(found.context, ALICE, "openai_subscription")
            return answer

        monkeypatch.setattr(found.guest, "create_session", created_while_purged)
        outcome = await found.deliverer.resumer.resume(await found.stored(sid))
        names = [name for name, _value in found.guest.calls]
        assert "create_session" in names
        assert sid not in kept.proposed
        if purged:
            assert outcome == "ended"
            assert "put_credential" not in names
            assert (await found.stored(sid)).state == "failed"
            assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(sid)
            stops = [i for i, call in enumerate(found.guest.calls) if call == ("control", (sid, "stop"))]
            assert stops
            assert all(i > names.index("create_session") for i in stops)
            assert sid not in kept.stamps
            assert f"resume_record_gone session_id={sid}" in found.log()
        else:
            assert outcome == "resumed"
            delivered = [credential for session, credential in found.credentials() if session == sid]
            assert len(delivered) == 1
            assert delivered[0]["auth_value"] == "Bearer " + OPENAI_TOKEN
            assert kept.stamps[sid] == stamp
            assert await held_holder(found, sid) == access.holder_of(stamp)

    case(store_dsn, tmp_path, body)


OTHER_SECRET = "test-other-record-SECRETMARKER-0123456789abcdef"
"""The secret of another record of the owner's kind, cached after the purge of the record a resume opened."""


async def replaced(found: FKit, kind: str, version: int) -> None:
    """Another record of the owner's `kind` - a new record ID at `version` - sealed at the hub and cached by this device
    after the purge of the record a resume opened (`cache._store`, the row a fetch or a new connection writes)."""
    body = api_key_body(OTHER_SECRET) if kind == "anthropic_api_key" else subscription_body(OTHER_SECRET)
    store_record(found.env, kind, body, version=version)
    async with found.env.pool.connection() as conn:
        await cache._store(conn, ALICE, kind, version, found.env.hub.records[(ALICE, kind)])


async def suspended_before_own(found: FKit, former: str) -> tuple[str, dict[str, Any], str, str]:
    """A main session whose gateway holds another access than its owner's own first-program one - a pool entry
    (`pool`), nothing (`empty`, `HELD_NONE`) or the own subscription (`kind`) -, suspended, and the hub's order of the
    own access it resumes onto: `(session ID, order, credential kind of the ordered record, its secret)`."""
    store_record(found.env, "anthropic_api_key", api_key_body())
    if former == "pool":
        sid = await started(found, 1, on_entry("a"))
        wanted, kind, held = order(2), "claude_subscription", TOKEN
    elif former == "empty":
        sid = await started(found, 1, order(1))
        restart(found)
        await access.keep_held(found.kit.session_env, sid, access.HELD_NONE)
        wanted, kind, held = order(2), "claude_subscription", TOKEN
    else:
        sid = await started(found, 1, order(1))
        wanted, kind, held = order(2, "api_key"), "anthropic_api_key", API_KEY
    await found.state(sid, "suspended")
    found.set_desired(obeying(listed(1, wanted)))
    found.guest.calls.clear()
    return sid, wanted, kind, held


async def gone_without_delivery(found: FKit, sid: str, outcome: str, names: list[str]) -> None:
    """A resume whose record was purged (or replaced) while the guest created the session: it ended without any
    delivery, failed the session `model_access_unavailable`, stopped the new guest session after its creation and left
    no stamp (`prompts.resume.Resumer._record_gone`)."""
    assert outcome == "ended"
    assert "put_credential" not in names  # neither A nor B
    assert (await found.stored(sid)).state == "failed"
    assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(sid)
    stops = [i for i, call in enumerate(found.guest.calls) if call == ("control", (sid, "stop"))]
    assert stops
    assert all(i > names.index("create_session") for i in stops)
    assert sid not in access.provisions(found.context).stamps
    assert f"resume_record_gone session_id={sid}" in found.log()


@pytest.mark.parametrize("after", ["kept", "purged", "replaced_same_version", "replaced_newer_version"])
@pytest.mark.parametrize("former", ["pool", "empty", "kind"])
def test_a_resume_onto_the_owners_own_first_program_access_delivers_only_while_its_record_is_cached(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, former: str, after: str
) -> None:
    """Review 2 of #2349 at 24396739, finding 1, and Review 2 of #2365 at ab6e5abf, finding 1, over the real store, the
    real credential cache and the real resume: a main session is resumed onto its owner's own first-program access
    while its gateway holds another one - a pool entry (`pool`), nothing after a withdrawal the guest took (`empty`,
    `HELD_NONE`), or the own subscription before an order of the own API key (`kind`). The purge's listener would skip
    such a session (its installed holder is not the purged record). While the guest creates the session, the record A
    the resume opened is purged with the cache's own purge (`credentials.cache.purge`), and for `replaced_*` another
    record B of the same owner and kind is cached afterwards, at A's version or a newer one: under the session's lock
    the resume finds A no longer cached (`access.record_present` on `Stamp.record`), delivers nothing, fails the
    session `model_access_unavailable`, stops the new guest session and leaves no stamp or proposal. While A is still
    cached it delivers it and installs its stamp."""

    async def body(found: FKit) -> None:
        sid, wanted, kind, held = await suspended_before_own(found, former)
        kept = access.provisions(found.context)
        create = found.guest.create_session

        async def created_while_purged(request: Any) -> Any:
            answer = await create(request)
            async with found.env.pool.connection() as conn:
                opened = await cache.cached(conn, ALICE, kind)
            assert opened is not None  # record A, which the resume opened
            if after != "kept":
                assert await cache.purge(found.context, ALICE, kind)
            if after.startswith("replaced"):
                await replaced(found, kind, opened[0] + 1 if after == "replaced_newer_version" else opened[0])
            return answer

        monkeypatch.setattr(found.guest, "create_session", created_while_purged)
        outcome = await found.deliverer.resumer.resume(await found.stored(sid))
        names = [name for name, _value in found.guest.calls]
        assert "create_session" in names
        assert sid not in kept.proposed
        if after != "kept":
            await gone_without_delivery(found, sid, outcome, names)
        else:
            assert outcome == "resumed"
            delivered = [credential for session, credential in found.credentials() if session == sid]
            assert [secret(credential) for credential in delivered] == [held]
            stamp = kept.stamps[sid]
            assert (stamp.owner_id, stamp.access, stamp.operator) == (ALICE, wanted["kind"], None)
            assert await held_holder(found, sid) == access.holder_of(stamp)

    case(store_dsn, tmp_path, body)


def test_a_reprovisioning_that_cannot_deliver_for_an_unknown_holder_withdraws(store_dsn: str, tmp_path: Path) -> None:
    """Review 1 of #2334 at 0246740c: the gateway lost its credential (`credential_missing`), the holder it may have
    held is not known and nothing can be delivered now (`KEEP`: here the binding of an undelivered order, the same
    for a further family's own login without an order, `owner_target`). The state would never end by a delivery, so
    the reprovisioning withdraws the access (`model_access_unavailable`) instead of only deferring."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, order(1, "subscription"))
        await operator.bind(found.context, found.pool, sid, ENTRY_B)
        restart(found)
        await access.keep_held(found.kit.session_env, sid, None)
        found.set_desired(state(listed(1, None), subscriptions=OLD_HUB))  # no order names an access
        await gateways.reprovision(found.kit.session_env, sid)
        assert f"reprovision_deferred session_id={sid}" not in found.log()
        assert sid in access.provisions(found.context).withdrawn
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(sid)

    case(store_dsn, tmp_path, body)


def test_a_change_between_two_entries_cut_off_by_a_restart_keeps_what_the_guest_holds(
    store_dsn: str, tmp_path: Path
) -> None:
    """Review 2 of #2349 at 24396739, finding 3, and the owner's decision on #2371, over the real store: a session on
    the operator's entry `a` is ordered onto entry `b`. The order binds it to `b` and the row keeps no known holder
    before the delivery (`access.before_delivery`); the daemon stops while the guest is asked, so the guest may hold `a`
    or `b`. After the restart the hub sends no order. The renewal neither delivers `b` on the binding's word nor
    withdraws: the release of the bound entry stands, and only an order of the hub or a verified end of a release takes
    the access away, so the session keeps what it holds and keeps running (`bound_holder_unknown_kept`)."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        assert await held_holder(found, sid) == f"entry:{ENTRY_A}"
        found.set_desired(obeying(listed(1, on_entry("b", 2))))

        def stopped(_sid: str) -> None:
            raise asyncio.CancelledError  # the daemon stops while the guest is asked

        found.guest.on_credential = stopped
        with pytest.raises(asyncio.CancelledError):
            await renew(found, sid)
        found.guest.on_credential = None
        assert (await held_holder(found, sid), await operator.bound(found.context, sid)) == (None, ENTRY_B)
        restart(found)
        found.set_desired(state(listed(1, None), subscriptions=OLD_HUB))  # no order names an access
        delivered = len(found.credentials())
        await renew(found, sid)
        assert found.credentials()[delivered:] == []
        assert f"bound_holder_unknown_kept session_id={sid}" in found.log()
        assert f"cause={gateways.HOLDER_UNKNOWN}" not in found.log()
        assert ("failed", access.UNAVAILABLE) not in await found.kit.transitions(sid)
        assert sid not in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("step", ["start", "resume", "restart"])
def test_a_start_or_resume_that_fails_before_its_delivery_leaves_no_proposal_and_no_stamp(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """Review 2 of #2349 at 24396739, finding 4, over the real store, the real start, the real set-up-again start
    (`Starter.restart`, HOT-42) and the real resume: the access each resolved is proposed for that attempt only
    (`access.attempt`). The guest fails to create the session after the resolution and before the credential is asked
    for: the start fails, the set-up-again start answers False, the resume is retried later (`retry`) - and none leaves
    a proposal a later purge or renewal would read, installs a stamp or delivers anything. Red before: the proposal
    outlived the failed attempt."""

    async def body(found: FKit) -> None:
        kept = access.provisions(found.context)
        sid = session_id(1)
        seen: list[bool] = []

        async def failing(_request: Any) -> Any:
            seen.append(sid in kept.proposed)
            raise GuestUnreachable("create_session")

        if step != "start":
            await started(found, 1, on_entry("a"))
            await found.state(sid, "suspended" if step == "resume" else "agent_starting")
            restart(found)  # a restart of the daemon: no stamp left
        delivered = len(found.credentials())
        monkeypatch.setattr(found.guest, "create_session", failing)
        if step == "start":
            assert not (await found.start(1, **vars(give(found, 1, on_entry("a"))))).started
        elif step == "resume":
            assert await found.deliverer.resumer.resume(await found.stored(sid)) == "retry"
        else:
            again = give(found, 1, on_entry("a"), vm=OTHER_VM)
            assert not await Starter(found.kit.session_env).restart(await found.stored(sid), again)
            assert f"start_restart_failed session_id={sid}" in found.log()
        assert seen
        assert all(seen)  # the attempt had proposed its access when the guest failed
        assert (sid in kept.proposed, sid in kept.stamps) == (False, False)
        assert found.credentials()[delivered:] == []

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("taken", [False, True])
def test_a_withdrawal_for_an_unknown_holder_pauses_only_once_the_guest_took_it(
    store_dsn: str, tmp_path: Path, taken: bool
) -> None:
    """Review 2 of #2349 at 24396739, finding 5, over the real store: a main session on its owner's own subscription
    whose gateway lost its credential (`credential_missing`) while its holder is not known, with an order of another
    kind (the owner's API key) that the step `model_fallback` carries out: nothing can be delivered now (`KEEP`), so
    the reprovisioning withdraws (`holder_unknown`). A guest that refuses the withdrawal may still hold the former
    credential: the session is never paused, it fails and its guest is stopped. A guest that takes it holds nothing:
    the session is paused for its order, and its resume provisions the API key, confirmed and installed."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        kept = access.provisions(found.context)
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, order(1, "subscription"))
        restart(found)
        await access.keep_held(env, sid, None)
        found.set_desired(obeying(listed(1, order(2, "api_key"))))
        if not taken:
            refused_once(found)
        await gateways.reprovision(env, sid)
        assert sid in kept.withdrawn
        assert f"cause={gateways.HOLDER_UNKNOWN}" in found.log()
        if not taken:
            assert await found.pause_row(sid) is None
            assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(sid)
            assert ("control", (sid, "stop")) in found.guest.calls
            return
        assert f"cause={gateways.HOLDER_UNKNOWN} paused=true" in found.log()
        pause = await found.pause_row(sid)
        assert pause is not None
        assert pause.kind == pauses.SWITCH
        await fallback.run_once(found.deliverer)
        assert (await found.stored(sid)).model_access == "api_key"
        assert secret(found.credentials()[-1][1]) == API_KEY
        assert kept.stamps[sid].access == "api_key"
        assert sid not in kept.proposed
        assert await held_holder(found, sid) == access.holder_of(kept.stamps[sid])
        assert await found.pause_row(sid) is None

    case(store_dsn, tmp_path, body)


def test_a_purge_queued_behind_a_moved_resume_withdraws_on_the_vm_the_session_moved_to(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2349 at 24396739, finding 5 (the case of Review 2 of #2334, finding 4, through the real purge):
    a session on its owner's own subscription is resumed onto the new VM the hub names. While the resume
    delivers under the session's lock, the owner's record is purged: `gateways._purge_one`, the decision `on_purge`
    makes for each session, starts with the snapshot that names the former VM and waits for the lock. Once it has it,
    it reads the row again (`_current`), finds the record the resume installed and withdraws it on the new VM, where
    the guest session now runs - never on the former one."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, order(1, "subscription"))
        await found.state(sid, "suspended")
        snapshot = await found.stored(sid)
        old = snapshot.vm_id
        assert old is not None
        found.set_desired(obeying(listed(1, order(1, "subscription"), vm=OTHER_VM)))  # the resume moves there
        purged = provision.family_of_kind("claude_subscription")
        assert purged is not None
        reached: list[tuple[int, str]] = []
        client, put = found.kit.vms.client, found.guest.put_credential
        queued: list[asyncio.Task[None]] = []

        async def recording(row: Any) -> Any:
            reached.append((len(found.guest.calls), row.id))
            return await client(row)

        async def put_while_purged(session: str, credential: Any) -> Any:
            if not queued:
                owner = desired().owner_id
                purge = gateways._purge_one(found.context, found.kit.session_env, snapshot, owner, purged)
                queued.append(asyncio.create_task(purge))
                await asyncio.sleep(0)  # it waits for the session's lock the resume holds
            return await put(session, credential)

        monkeypatch.setattr(found.kit.vms, "client", recording)
        monkeypatch.setattr(found.guest, "put_credential", put_while_purged)
        before = len(found.guest.calls)
        assert await found.deliverer.resumer.resume(snapshot) == "resumed"
        await asyncio.wait_for(queued[0], timeout=5)
        new = (await found.stored(sid)).vm_id
        assert new not in (None, old)
        puts = [i for i, (name, _value) in enumerate(found.guest.calls) if name == "put_credential" and i >= before]
        assert len(puts) == 2  # the resume's delivery, then the withdrawal
        assert [[vm for at, vm in reached if at <= i][-1] for i in puts] == [new, new]
        assert secret(found.guest.calls[puts[1]][1][1]) == "withdrawn"
        assert sid in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


def test_the_gateway_of_a_subagent_follows_its_order_without_a_pause(store_dsn: str, tmp_path: Path) -> None:
    """Nothing pauses, suspends or resumes a subagent for its access (`model.fallback`). So its gateway keeps the
    access while its order waits without one - its continuation is aligned with the hub's `until` and runs on that
    access -, and loses it at once when the order names no access and no wait, or another kind: no resume would
    ever provision that kind, and the gateway never keeps the token of an access the order no longer names."""

    async def body(found: FKit) -> None:
        store_record(found.env, "anthropic_api_key", api_key_body())
        parent = await started(found, 1, on_entry("a"))
        until = AT + HOUR

        def holds(sid: str) -> list[str]:
            """What was put into the gateway of the session, in order."""
            return [secret(credential) for session, credential in found.credentials() if session == sid]

        async def child(n: int) -> str:
            return await started(found, n, on_entry("b"), depth=1, parent_session_id=parent)

        def ordered_now(n: int, given: dict[str, Any]) -> None:
            found.set_desired(obeying(listed(n, given, depth=1, parent_session_id=parent)))

        # every access it may use is used up: the hub orders no access with a wait (ADR-081 section 4)
        waits = await child(2)
        ordered_now(2, {**order(2, None, None, reason="model_quota_exhausted"), "wait": waiting(until)})
        await renew(found, waits)
        await gateways.reprovision(found.kit.session_env, waits)
        assert holds(waits) == [token(2)]  # the gateway keeps the token it holds
        assert waits not in access.provisions(found.context).withdrawn
        assert (await found.stored(waits)).state == "working"
        assert f"order_without_access session_id={waits}" not in found.log()
        # the step aligns its continuation with that wait, and pauses nothing
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(waits) is None
        assert (await found.stored(waits)).state == "working"
        # the order waits no more and names no access: now it is taken away, and the subagent ends
        ordered_now(2, order(3, None, None, reason="model_access_unavailable"))
        await renew(found, waits)
        assert holds(waits) == [token(2), "withdrawn"]
        assert f"order_without_access session_id={waits} seq=3" in found.log()
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(waits)
        # an order of another kind: a main session keeps its gateway until the step has suspended it ...
        found.set_desired(obeying(listed(1, order(2, "api_key"))))
        await renew(found, parent)
        assert holds(parent) == [token(1)]
        assert parent not in access.provisions(found.context).withdrawn
        # ... a subagent is never suspended. A kind its gateway cannot take in place - DFX access goes through
        # another upstream - takes the token of the former access out of its gateway at once (the hub orders a
        # wait instead of this for a running subagent)
        moved = await child(3)
        ordered_now(3, order(2, "platform", None))
        await renew(found, moved)
        assert holds(moved) == [token(2), "withdrawn"]
        assert f"order_of_another_kind session_id={moved} seq=2 kind=platform" in found.log()
        cause = f"access_withdrawn session_id={moved} access=subscription cause={gateways.MOVED}"
        assert cause in found.log()
        assert f"{cause} paused=true" not in found.log()
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(moved)
        assert await found.pause_row(moved) is None

    case(store_dsn, tmp_path, body)


async def refused_turn(found: FKit, sid: str) -> None:
    """The session is idle after a turn its provider refused, and the platform's continuation of it is due."""
    at = datetime.fromtimestamp(found.kit.session_env.wall(), UTC)
    async with found.env.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.turn_retry (session_id, stop_error, failed_at, attempts, due_at)"
            " VALUES (%s, 'overloaded', %s, 0, %s)",
            (sid, at, at),
        )
    await found.state(sid, "idle")


async def deleted(found: FKit) -> None:
    """The owner deletes the own subscription: this device's cache drops it."""
    del found.env.hub.records[(ALICE, "claude_subscription")]
    assert await cache.fetch(found.context, ALICE, "claude_subscription") is None


@pytest.mark.parametrize("restarted", [False, True])
def test_a_subagent_on_a_refused_turn_outlives_its_deleted_credential(
    store_dsn: str, tmp_path: Path, restarted: bool
) -> None:
    """ADR-4686: the deleted token leaves the gateway at once, but the subagent is neither ended nor continued on the
    empty gateway. The access of a later order is delivered in place, then its turn goes on."""

    async def body(found: FKit) -> None:
        parent = await started(found, 1, on_entry("a"))
        sid = await started(found, 2, order(1), depth=1, parent_session_id=parent)
        await refused_turn(found, sid)

        def ordered_now(given: dict[str, Any]) -> None:
            found.set_desired(obeying(listed(2, given, depth=1, parent_session_id=parent)))

        def holds() -> list[str]:
            return [secret(credential) for session, credential in found.credentials() if session == sid]

        await deleted(found)
        await renew(found, sid)
        assert holds() == [TOKEN, "withdrawn"]
        assert (await found.stored(sid)).state == "idle"
        assert await held_holder(found, sid) == access.HELD_NONE
        cause = f"access_withdrawn session_id={sid} access=subscription cause={gateways.DELETED}"
        assert f"{cause} waits=true" in found.log()
        if restarted:
            restart(found)
            kept = access.provisions(found.context)
            kept.withdrawn.clear()
            kept.resting.clear()
        # the hub knows of no other access: its order waits
        ordered_now(
            {**order(2, None, None, reason="model_access_unavailable"), "wait": waiting(found.kit.session_env.wall())}
        )
        for _ in range(2):
            await renew(found, sid)
            await retry.run_once(found.deliverer)
        assert (holds(), found.guest.texts()) == ([TOKEN, "withdrawn"], [])
        # the login is stored again, and the hub orders it
        store_record(found.env, "claude_subscription", {"token": token(9), "email": None, "kind": "setup_token"})
        await cache.refresh_owner(found.context, ALICE)
        ordered_now(order(3))
        await renew(found, sid)
        assert holds() == [TOKEN, "withdrawn", token(9)]
        assert sid not in access.provisions(found.context).resting
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.CONTINUATION]
        assert "failed" not in {name for name, _reason in await found.kit.transitions(sid)}

    case(store_dsn, tmp_path, body)


def test_a_subagent_is_not_continued_before_its_new_credential_is_confirmed(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The delivery after the wait got no answer: the gateway may still be empty, so the turn stays due and the next
    renewal delivers again."""

    async def body(found: FKit) -> None:
        parent = await started(found, 1, on_entry("a"))
        sid = await started(found, 2, order(1), depth=1, parent_session_id=parent)
        await refused_turn(found, sid)
        await deleted(found)
        await renew(found, sid)
        store_record(found.env, "claude_subscription", {"token": token(9), "email": None, "kind": "setup_token"})
        await cache.refresh_owner(found.context, ALICE)
        found.set_desired(obeying(listed(2, order(2), depth=1, parent_session_id=parent)))
        delivers = gateways.put

        async def unanswered(*_args: Any) -> bool:
            return False

        monkeypatch.setattr(gateways, "put", unanswered)
        await renew(found, sid)
        await retry.run_once(found.deliverer)
        assert (found.guest.texts(), (await found.stored(sid)).state) == ([], "idle")
        monkeypatch.setattr(gateways, "put", delivers)
        await renew(found, sid)
        await retry.run_once(found.deliverer)
        assert found.guest.texts() == [retry.CONTINUATION]

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("rests", [False, True])
def test_a_subagent_ends_with_its_deleted_credential_unless_it_waits(
    store_dsn: str, tmp_path: Path, rests: bool
) -> None:
    """One that works ends at once, as before. One that rests ends once the hub's order names neither an access nor a
    wait."""

    async def body(found: FKit) -> None:
        parent = await started(found, 1, on_entry("a"))
        sid = await started(found, 2, order(1), depth=1, parent_session_id=parent)
        if rests:
            await refused_turn(found, sid)
        await deleted(found)
        await renew(found, sid)
        failed = ("failed", access.UNAVAILABLE)
        assert (failed in await found.kit.transitions(sid)) is not rests
        if rests:
            nothing = order(2, None, None, reason="model_access_unavailable")
            found.set_desired(obeying(listed(2, nothing, depth=1, parent_session_id=parent)))
            await renew(found, sid)
            assert failed in await found.kit.transitions(sid)
            assert sid not in access.provisions(found.context).resting

    case(store_dsn, tmp_path, body)


def test_a_waiting_subagent_keeps_no_token_of_an_ended_release(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-788 section 4 for a subagent whose order waits without an access: its gateway keeps what it holds - but
    never the token of a further subscription that is no longer released for its organization. The order names no
    entry the runner's check could refuse, so the entry the gateway is bound to gets the test of a session without
    an order, on the record opened for the binding. Red before: `KEEP` was answered before any check."""

    async def body(found: FKit) -> None:
        pool, seated = found.pool, operator._shared_entry
        opened: list[str] = []

        async def read(_context: Any, _pool: Any, record: str, _owner: str) -> bool:
            opened.append(record)
            return record == RECORD or await seated(_context, _pool, record, _owner)

        monkeypatch.setattr(operator, "_shared_entry", read)
        other = "01930061-0000-7000-8000-000000000061"
        row = {"subscription_id": RECORD, "owner_id": ALICE, "orgs": [ORG]}
        store_record(found.env, "anthropic_api_key", api_key_body())
        parent = await started(found, 1, on_entry("a"))
        until = AT + HOUR

        def allowed_for(org: str) -> None:
            pool.shared[SHARED] = Entry((0, 0, 1, 0), SHARED_TOKEN)
            pool.uses[SHARED] = Use(ALICE, False, frozenset({org}), 1)

        def ordered_now(n: int, given: dict[str, Any], *shared: Any) -> Any:
            entry = listed(n, given, depth=1, parent_session_id=parent)
            found.set_desired(obeying(entry, subscriptions={"api": 6, "shared": list(shared)}))
            return desired(n, access=orders.parse(given), depth=1, parent_session_id=parent)

        async def child(n: int, given: dict[str, Any]) -> str:
            report = await found.start(n, **vars(ordered_now(n, given, row)))
            assert report.started
            await found.state(session_id(n), "working")
            return session_id(n)

        def holds(sid: str) -> list[str]:
            return [secret(credential) for session, credential in found.credentials() if session == sid]

        def waits(seq: int = 2) -> dict[str, Any]:
            return {**order(seq, None, None, reason="model_quota_exhausted"), "wait": waiting(until)}

        # the order waits and the release stands: the gateway keeps the token - and the record it is bound to is
        # still opened, though no order names it any more, so its sealed use is checked
        allowed_for(ORG)
        first = await child(2, on_record())
        ordered_now(2, waits(), row)
        opened.clear()
        await renew(found, first)
        assert (holds(first), opened) == ([SHARED_TOKEN], [RECORD])
        assert first not in access.provisions(found.context).withdrawn
        # the sealed use of the record no longer allows the organization: the token leaves the gateway at once
        allowed_for(other)
        await renew(found, first)
        assert holds(first) == [SHARED_TOKEN, "withdrawn"]
        assert f"shared_release_ended session_id={first} file={SHARED} seq=2" in found.log()
        assert f"access_withdrawn session_id={first} access=subscription cause={gateways.ENDED}" in found.log()
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(first)
        # the hub's list no longer releases it for the organization: the same, also after a restarted guest process
        allowed_for(ORG)
        second = await child(3, on_record())
        ordered_now(3, waits(), {**row, "orgs": [other]})
        await gateways.reprovision(found.kit.session_env, second)
        assert holds(second) == [SHARED_TOKEN, "withdrawn"]
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(second)
        # a waiting subagent on the owner's own subscription or API key is bound to no entry: it keeps what it holds
        for n, given, held in ((4, order(), TOKEN), (5, order(1, "api_key"), API_KEY)):
            own = await child(n, given)
            ordered_now(n, waits(), row)
            await renew(found, own)
            assert holds(own) == [held]
            assert own not in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


def test_a_subagent_is_moved_between_the_kinds_of_one_upstream_in_place(store_dsn: str, tmp_path: Path) -> None:
    """The owner's own subscription, the own API key and the organization's subscriptions reach one upstream
    (`gateways.IN_PLACE`). A subagent whose order names another of these kinds is not ended: the ordered access is
    provisioned into its running gateway after the runner's own check, the model stays, and its row, its binding and
    the `seq` its observations are reported under follow. Only a check that fails takes the access away."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        store_record(found.env, "anthropic_api_key", api_key_body())
        parent = await started(found, 1, on_entry("a"))
        sid = await started(found, 2, on_entry("b"), depth=1, parent_session_id=parent)
        model = (await found.stored(sid)).model_id

        def holds(session: str) -> list[str]:
            return [secret(credential) for target, credential in found.credentials() if target == session]

        async def ordered_now(n: int, given: dict[str, Any]) -> None:
            found.set_desired(obeying(listed(n, given, depth=1, parent_session_id=parent)))
            await renew(found, session_id(n))

        # from a subscription of the organization to the owner's own API key: the gateway holds the key now
        await ordered_now(2, order(2, "api_key"))
        assert holds(sid) == [token(2), API_KEY]
        stored = await found.stored(sid)
        assert (stored.state, stored.model_access, stored.model_id) == ("working", "api_key", model)
        assert await access.stored_access(env, stored) == ("api_key", None)
        assert sid not in found.pool.bindings
        assert orders.memory(found.context).held[sid] == 2
        assert f"order_in_place session_id={sid} seq=2 from=subscription to=api_key" in found.log()
        assert await found.kit.of_kind("access_refused") == []
        # the same order again: nothing is provisioned again
        await renew(found, sid)
        assert len(holds(sid)) == 2
        # and back onto a subscription of the organization, also after the gateway lost its credential
        # (a restarted guest process)
        found.set_desired(obeying(listed(2, on_entry("a", 3), depth=1, parent_session_id=parent)))
        await gateways.reprovision(env, sid)
        assert holds(sid) == [token(2), API_KEY, token(1)]
        stored = await found.stored(sid)
        assert (stored.state, stored.model_access, stored.model_id) == ("working", "subscription", model)
        assert await access.stored_access(env, stored) == ("operator", limits.operator_key(ENTRY_A))
        assert (found.pool.bindings[sid], orders.memory(found.context).held[sid]) == (ENTRY_A, 3)
        assert ("failed", access.UNAVAILABLE) not in await found.kit.transitions(sid)
        # the ordered access would run another model than the subagent runs: refused like every failed check - the
        # model is never replaced, the hub is told, and the token of the former access leaves the gateway
        other = await started(found, 3, on_entry("b"), depth=1, parent_session_id=parent)
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_id = 'claude-of-its-own' WHERE id = %s", (other,))
        await ordered_now(3, order(2, "api_key"))
        assert holds(other) == [token(2), "withdrawn"]
        assert await found.kit.of_kind("access_refused") == [
            {"session_id": other, "seq": 2, "reason": orders.MODEL_NOT_SERVED}
        ]
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(other)
        assert (await found.stored(other)).model_access == "subscription"

    case(store_dsn, tmp_path, body)


def test_an_entry_taken_in_place_before_the_stored_kind_followed_is_renewed_as_an_entry_after_a_restart(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2371 at 1b197332, finding 1, over the real store: a subagent on its owner's API key is ordered onto
    entry `b` of the organization's pool in place (`gateways._other_kind`); the guest took it and its row keeps
    `entry:b`, but the daemon stopped before `taken` wrote the new kind, so `model_access` still says `api_key`. After
    the restart, without an order, the renewal follows what the gateway holds, not the stale kind: the hub's list does
    not name the entry for the organization any more, so the access is withdrawn and the API key is never delivered.
    Red before: the stale kind sent the renewal to `owner_target`, which put the API key in place of `b` without an
    order."""

    async def body(found: FKit) -> None:
        store_record(found.env, "anthropic_api_key", api_key_body())
        parent = await started(found, 1, on_entry("a"))
        child = await started(found, 2, order(1, "api_key"), depth=1, parent_session_id=parent)
        found.set_desired(obeying(listed(2, on_entry("b", 2), depth=1, parent_session_id=parent)))

        async def stopped(*_args: Any, **_kw: Any) -> Any:
            raise asyncio.CancelledError  # the daemon stops between the delivery and the row's new kind

        monkeypatch.setattr(gateways, "taken", stopped)
        with pytest.raises(asyncio.CancelledError):
            await renew(found, child)
        monkeypatch.undo()
        assert (await held_holder(found, child), await held_kind(found, child)) == (f"entry:{ENTRY_B}", "subscription")
        assert (await found.stored(child)).model_access == "api_key"
        restart(found)
        ended = {**OLD_HUB, "shared": LISTED[:1]}  # entry `a` only
        found.set_desired(
            state(listed(1, None), listed(2, None, depth=1, parent_session_id=parent), subscriptions=ended)
        )
        delivered = len(found.credentials())
        await renew(found, child)
        assert [secret(body) for sid, body in found.credentials()[delivered:] if sid == child] == ["withdrawn"]
        assert f"shared_release_ended session_id={child} file={ENTRY_B}" in found.log()
        assert child in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


async def unordered_after_restart(found: FKit, parent: str, child: str) -> int:
    """The daemon restarted (no stamp) and the hub sends no order for the parent and the subagent `child`; the number
    of credentials put before."""
    restart(found)
    found.set_desired(state(listed(1, None), listed(2, None, depth=1, parent_session_id=parent), subscriptions=OLD_HUB))
    return len(found.credentials())


SWITCHES = {
    "own>key": (order(1), order(2, "api_key"), "owner", "api_key", "stored"),
    "key>own": (order(1, "api_key"), order(2), "owner", "subscription", "stored"),
    "shared>own": (on_entry("a"), order(2), "owner", "subscription", "kept"),
    "shared>key": (on_entry("a"), order(2, "api_key"), "owner", "api_key", "kept"),
    "own>shared": (order(1), on_entry("b", 2), f"entry:{ENTRY_B}", "subscription", "kept"),
    "key>shared": (order(1, "api_key"), on_entry("b", 2), f"entry:{ENTRY_B}", "subscription", "kept"),
    "unknown>key": (order(1), order(2, "api_key"), "owner", "api_key", "stored"),
    "unknown>shared": (order(1, "api_key"), on_entry("b", 2), f"entry:{ENTRY_B}", "subscription", "kept"),
}
"""The matrix of Review 2 of #2371 at 24fb8e53: a subagent's switch in place from the holder before it (its owner's own
record, an entry of the pool, or a holder not known) to an access kind - `(start order, switch order, holder after
it, kind after it, outcome of a stop before the confirmation without an order)`. The outcome: `kept` (nothing put:
a holder not known with a binding or the origin on the pool, `gateways._pool_evidence`, which only an order or a
verified end of a release takes away - the owner's decision on #2371), `stored` (the guest may hold either record of
the owner, or a holder not known before the switch, and no evidence of the pool: the stored kind is renewed, the rule
of a holder not known since the roll-out)."""

SECRETS = {"owner:subscription": TOKEN, "owner:api_key": API_KEY, f"entry:{ENTRY_B}:subscription": token(2)}
"""The secret the gateway gets for `holder:kind` after a switch of `SWITCHES`."""


async def switched(found: FKit, monkeypatch: pytest.MonkeyPatch, move: str, stop: str) -> tuple[str, str]:
    """The switch `move` of `SWITCHES` for a running subagent, stopped by the daemon's stop `before` the guest
    confirmed its delivery (in `put`, after the write-ahead) or `after` it (before `taken`); `(parent, child)`."""
    start, given = SWITCHES[move][:2]
    store_record(found.env, "anthropic_api_key", api_key_body())
    parent = await started(found, 1, on_entry("a"))
    child = await started(found, 2, start, depth=1, parent_session_id=parent)
    if move.startswith("unknown"):
        restart(found)
        await access.keep_held(found.kit.session_env, child, None)
    found.set_desired(obeying(listed(2, given, depth=1, parent_session_id=parent)))

    def stopped(*_args: Any, **_kw: Any) -> Any:
        raise asyncio.CancelledError  # the daemon stops

    async def stopped_after(*_args: Any, **_kw: Any) -> Any:
        stopped()

    if stop == "before":
        found.guest.on_credential = stopped
    else:
        monkeypatch.setattr(gateways, "taken", stopped_after)
    with pytest.raises(asyncio.CancelledError):
        await renew(found, child)
    found.guest.on_credential = None
    monkeypatch.undo()
    return parent, child


@pytest.mark.parametrize("cut", ["before/ordered", "before/unordered", "after/ordered", "after/unordered"])
@pytest.mark.parametrize("move", sorted(SWITCHES))
def test_every_switch_in_place_cut_off_by_a_restart_keeps_or_renews_by_what_is_known(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, move: str, cut: str
) -> None:
    """Review 2 of #2371 at 24fb8e53, the owner's matrix over the real store: holder before the switch (own, shared,
    unknown) x the kind it moves to (subscription, API key) x the daemon's stop (before or after the guest's
    confirmation) x the restart (with the switch's order still given, or without an order). With the order the switch
    is carried out again and its row follows. Without an order a confirmed switch is renewed by the holder and kind it
    left on the row - never by the stale `model_access` -, and an unconfirmed one keeps a holder that may hold an entry
    of the pool, and renews the stored kind for every other holder that is not known; no cell withdraws without an
    order. `cut`: the stop and the restart,
    `<before|after>/<ordered|unordered>`."""
    stop, ordered = cut.split("/", maxsplit=1)[0], cut.endswith("/ordered")

    async def body(found: FKit) -> None:
        parent, child = await switched(found, monkeypatch, move, stop)
        holder, kind, unconfirmed = SWITCHES[move][2:]
        holder = own_holder(found, kind) if holder == "owner" else holder
        restart(found)
        if ordered:
            found.set_desired(obeying(listed(2, SWITCHES[move][1], depth=1, parent_session_id=parent)))
        else:
            found.set_desired(
                state(listed(1, None), listed(2, None, depth=1, parent_session_id=parent), subscriptions=OLD_HUB)
            )
        delivered = len(found.credentials())
        await renew(found, child)
        put = [secret(body) for sid, body in found.credentials()[delivered:] if sid == child]
        expected = SECRETS[f"{SWITCHES[move][2]}:{kind}"]
        outcome = "renewed" if ordered or stop == "after" else unconfirmed
        stored = SECRETS[f"owner:{(await found.stored(child)).model_access}"]
        assert put == {"renewed": [expected], "kept": [], "stored": [stored]}[outcome]
        assert child not in access.provisions(found.context).withdrawn
        assert ("failed", access.UNAVAILABLE) not in await found.kit.transitions(child)
        if outcome == "renewed":
            assert (await held_holder(found, child), await held_kind(found, child)) == (holder, kind)
        if ordered:
            assert (await found.stored(child)).model_access == kind

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("move", ["own>key", "key>own"])
def test_an_order_for_the_stored_kind_after_a_switch_renewed_by_the_held_kind_delivers_the_ordered_kind(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, move: str
) -> None:
    """Review 2 of #2371 at 2fa4fcf3, finding 1, over the real store: a subagent's switch in place between its owner's
    own subscription and API key (`own>key`, and the reverse `key>own`) whose delivery the guest took before `taken`
    ran is renewed without an order as the kind its gateway holds, while `model_access` still names the former kind.
    A new order for that stored kind is carried out: the owner's record of the ordered kind is opened and put, also
    when both records are at the same version. Red before: `owner_target` took the stamp of the other kind for the same
    version of the ordered record and kept it, so the API key stayed live under a subscription order (and the
    reverse)."""

    async def body(found: FKit) -> None:
        parent, child = await switched(found, monkeypatch, move, "after")
        delivered = await unordered_after_restart(found, parent, child)
        await renew(found, child)
        held = SWITCHES[move][3]
        stored = "api_key" if held == "subscription" else "subscription"
        assert (await found.stored(child)).model_access == stored  # `taken` never ran
        assert access.provisions(found.context).stamps[child].access == held
        found.set_desired(obeying(listed(2, order(3, stored), depth=1, parent_session_id=parent)))
        await renew(found, child)
        put = [secret(body) for sid, body in found.credentials()[delivered:] if sid == child]
        assert put == [SECRETS[f"owner:{held}"], SECRETS[f"owner:{stored}"]]
        assert access.provisions(found.context).stamps[child].access == stored
        assert (await held_holder(found, child), await held_kind(found, child)) == (own_holder(found, stored), stored)

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("move", ["own>key", "key>own"])
def test_an_order_for_the_held_kind_after_a_switch_renewed_without_an_order_reconciles_the_row_once(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, move: str
) -> None:
    """Review 2 of #2371 at aadebc80, finding 2, the continuation of the matrix over the real store: a subagent's
    switch in place between its owner's own subscription and API key (`own>key`, and the reverse `key>own`) whose
    delivery the guest took before `taken` ran is renewed without an order as the kind its gateway holds, while
    `model_access` still names the former kind. A later order for that held kind at the same version resolves the
    installed stamp: nothing is delivered again, and the row follows the order once - the access kind, the label and
    the key (`access.stored_access`) - and the order's `seq` is kept for the observations (`note_order`); the next
    renewal under the same order changes nothing. Red before: `taken` returned early on the matching stamp, `note_order`
    skipped the `seq` for the stored kind, and every renewal repeated the same switch."""

    async def body(found: FKit) -> None:
        parent, child = await switched(found, monkeypatch, move, "after")
        delivered = await unordered_after_restart(found, parent, child)
        await renew(found, child)
        held = SWITCHES[move][3]
        assert (await found.stored(child)).model_access != held  # `taken` never ran
        found.set_desired(obeying(listed(2, order(3, held), depth=1, parent_session_id=parent)))
        for _renewal in range(2):
            await renew(found, child)
            put = [secret(body) for sid, body in found.credentials()[delivered:] if sid == child]
            assert put == [SECRETS[f"owner:{held}"]]  # the renewal without an order only: no duplicate delivery
            stored = await found.stored(child)
            assert stored.model_access == held
            key = None if held == "api_key" else limits.own_key(desired().owner_id)
            assert await access.stored_access(found.kit.session_env, stored) == (held, key)
            assert orders.memory(found.context).held[child] == 3
        assert found.log().count(f"order_in_place session_id={child} seq=3") == 1
        assert child not in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("former", ["entry", "own"])
def test_an_api_key_taken_in_place_before_the_stored_kind_followed_is_renewed_as_the_api_key_after_a_restart(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, former: str
) -> None:
    """Review 2 of #2371 at 24fb8e53, finding 1, over the real store: a subagent on entry `b` of the organization's
    pool (`entry`) or on its owner's own subscription (`own`) is ordered onto its owner's API key in place
    (`gateways._other_kind`, which unbinds it); the guest took the key and its row keeps the owner with `api_key`, but
    the daemon stopped before `taken` wrote the new kind, so `model_access` still says `subscription`. After the
    restart, without an order, the renewal follows the kind the gateway holds (`gateways._held_session`): the API key
    is put again, nothing is withdrawn and no subscription is put in its place. Red before: the stale kind sent the
    renewal to the owner's own subscription, put in place of the key without an order."""

    async def body(found: FKit) -> None:
        store_record(found.env, "anthropic_api_key", api_key_body())
        parent = await started(found, 1, on_entry("a"))
        given = on_entry("b") if former == "entry" else order(1)
        child = await started(found, 2, given, depth=1, parent_session_id=parent)
        found.set_desired(obeying(listed(2, order(2, "api_key"), depth=1, parent_session_id=parent)))

        async def stopped(*_args: Any, **_kw: Any) -> Any:
            raise asyncio.CancelledError  # the daemon stops between the delivery and the row's new kind

        monkeypatch.setattr(gateways, "taken", stopped)
        with pytest.raises(asyncio.CancelledError):
            await renew(found, child)
        monkeypatch.undo()
        assert (await held_holder(found, child), await held_kind(found, child)) == (
            own_holder(found, "api_key"),
            "api_key",
        )
        assert (await found.stored(child)).model_access == "subscription"
        assert child not in found.pool.bindings
        delivered = await unordered_after_restart(found, parent, child)
        await renew(found, child)
        assert [secret(body) for sid, body in found.credentials()[delivered:] if sid == child] == [API_KEY]
        assert access.provisions(found.context).stamps[child].access == "api_key"
        assert child not in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("held", ["lost", "withdrawn", "platform"])
def test_a_known_holder_whose_kind_is_not_known_is_never_renewed_by_a_guess(
    store_dsn: str, tmp_path: Path, held: str
) -> None:
    """Review 2 of #2371 at 24fb8e53, the cells of a known holder without a usable kind, over the real store: a
    subagent on its owner's own subscription whose switch in place to the API key lost its answer at a release before
    (`lost`: the row keeps the owner with neither record nor kind), whose access was withdrawn (`withdrawn`:
    `HELD_NONE`), or whose row names DFX access (`platform`). After a restart without an order the renewal keeps what
    the gateway holds and puts nothing - neither kind is guessed (`gateways._held_session`) -, and a lost credential
    (`reprovision`) withdraws the access, so the state ends (`gateways._unknown_holding`). Red before: the stored kind
    was renewed, a credential put without an order."""

    async def body(found: FKit) -> None:
        owner = desired().owner_id
        store_record(found.env, "anthropic_api_key", api_key_body())
        parent = await started(found, 1, on_entry("a"))
        child = await started(found, 2, order(1, "subscription"), depth=1, parent_session_id=parent)
        delivered = await unordered_after_restart(found, parent, child)
        env = found.kit.session_env
        if held == "lost":
            await access.keep_held(env, child, "owner:" + owner, None, confirmed=False)
        elif held == "withdrawn":
            await access.keep_held(env, child, access.HELD_NONE)
        elif held == "platform":
            await access.keep_held(env, child, "owner:" + owner, "platform")
        await renew(found, child)
        assert [body for sid, body in found.credentials()[delivered:] if sid == child] == []
        assert f"held_kind_kept session_id={child}" in found.log()
        assert child not in access.provisions(found.context).withdrawn
        await gateways.reprovision(env, child)
        assert [secret(body) for sid, body in found.credentials()[delivered:] if sid == child] == ["withdrawn"]
        assert f"cause={gateways.HOLDER_UNKNOWN}" in found.log()
        assert child in access.provisions(found.context).withdrawn

    case(store_dsn, tmp_path, body)


def test_an_order_of_another_kind_that_would_run_another_model_binds_no_entry(store_dsn: str, tmp_path: Path) -> None:
    """`gateways._other_kind` checks the model before it provisions: `ordered.provide` binds the session to the
    ordered entry of the organization's subscriptions, so a subagent on the own API key whose order names an entry
    that would run another model is refused without a binding to that entry. Red before: the model was compared
    after `provide`, and the refused session stayed bound to the entry."""

    async def body(found: FKit) -> None:
        store_record(found.env, "anthropic_api_key", api_key_body())
        parent = await started(found, 1, on_entry("a"))
        sid = await started(found, 2, order(1, "api_key"), depth=1, parent_session_id=parent)
        assert sid not in found.pool.bindings
        async with found.env.pool.connection() as conn:
            await conn.execute("UPDATE runner.session SET model_id = 'claude-of-its-own' WHERE id = %s", (sid,))
        found.set_desired(obeying(listed(2, on_entry("b", 2), depth=1, parent_session_id=parent)))
        await renew(found, sid)
        assert await found.kit.of_kind("access_refused") == [
            {"session_id": sid, "seq": 2, "reason": orders.MODEL_NOT_SERVED}
        ]
        assert [secret(body) for target, body in found.credentials() if target == sid] == [API_KEY, "withdrawn"]
        assert sid not in found.pool.bindings
        async with found.env.pool.connection() as conn:
            cur = await conn.execute("SELECT file_name FROM runner.operator_binding WHERE session_id = %s", (sid,))
            assert await cur.fetchall() == []
        assert (await found.stored(sid)).model_access == "api_key"
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(sid)

    case(store_dsn, tmp_path, body)


def test_another_kind_suspends_and_resumes_the_session_on_the_ordered_access(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, on_entry("a"))
        # an order of the same kind is no occasion to pause
        found.set_desired(obeying(listed(1, on_entry("b", 2))))
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        # the hub orders the owner's API key: interrupted, suspended and resumed there, with the sentence of the move
        found.set_desired(obeying(listed(1, order(3, "api_key"))))
        await fallback.run_once(found.deliverer)
        stored = await found.stored(sid)
        assert stored.model_access == "api_key"
        assert secret(found.credentials()[-1][1]) == API_KEY
        assert ("suspended", fallback.SWITCH_REASON) in await found.kit.transitions(sid)
        assert orders.memory(found.context).held == {sid: 3}
        assert await found.pause_row(sid) is None
        names = fallback.names(FAMILY)
        expected = fallback.ORDERED.format(source=names["operator"], target=names["api_key"])
        assert found.guest.texts() == [expected]
        assert env.desired is not None
        # a wait: suspended with the hub's `until`, continued when an order without a wait arrives
        await found.state(sid, "working")
        until = AT + HOUR
        found.set_desired(obeying(listed(1, {**order(4, "api_key"), "wait": waiting(until)})))
        await fallback.run_once(found.deliverer)
        pause = await found.pause_row(sid)
        assert pause is not None
        assert (pause.kind, pause.until) == (pauses.WAIT, pauses.stamp(until))
        assert ("suspended", access.QUOTA) in await found.kit.transitions(sid)
        found.set_desired(obeying(listed(1, order(5, "api_key"))))
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(sid) is None
        # a subagent is neither paused nor stopped by this step: its turn ends on the provider's answer and is
        # continued by `model.retry`; an order without an access is withdrawn by the renewal (`model.gateways`)
        child = await started(found, 2, on_entry("a"), depth=1, parent_session_id=sid)
        found.set_desired(obeying(listed(1, order(5, "api_key")), listed(2, order(2, "api_key"), depth=1)))
        await fallback.run_once(found.deliverer)
        assert await found.pause_row(child) is None
        assert (await found.stored(child)).state == "working"

    case(store_dsn, tmp_path, body)


@each_kind()
def test_the_sentences_of_a_pause_name_the_subscription_of_the_sessions_provider(subscription_kind: str) -> None:
    entry = BY_KIND[subscription_kind]
    sentence = partial(fallback.sentence, family=entry.family)
    assert sentence("operator", "operator", None) == fallback.AVAILABLE
    assert sentence("subscription", "platform", None) == (
        f"The platform switched this session's model access from the own {entry.name} subscription to DFX model access."
        " Continue the interrupted work."
    )
    assert sentence("api_key", "operator", None, removed=True) == (
        f"The platform switched this session's model access from the own {entry.company} API key to the organization's"
        f" {entry.name} subscription because the own {entry.company} API key was removed."
        " Continue the interrupted work."
    )
    used_up = f"because the organization's {entry.name} subscription is used up until"
    assert used_up in sentence("operator", "platform", pauses.stamp(AT))
    # a release time the order names wins over the reason: the sentence says until when
    assert used_up in sentence("operator", "platform", pauses.stamp(AT), removed=True)
    # no other provider is ever named
    told = " ".join(fallback.names(entry.family).values())
    others = [other for other in SUBSCRIPTIONS if other.kind != subscription_kind]
    assert [name for other in others for name in (other.name, other.company) if name in told] == []


def test_a_move_is_told_with_the_fields_of_its_order_and_reported_by_nobody_but_the_hub(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-818 section 6, step 4: the hub writes the wait and the audit of a move itself; this device renders the
    continuation sentence from `cause.former` of the order and keeps the person of the interrupted turn."""
    no_waiting(monkeypatch)

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        names = fallback.names(FAMILY)
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, on_entry("a"))
        await set_turn(found.env.pool, sid, BOB)
        # the subscription of the organization is used up until a time the hub names: the sentence names it
        release = AT + HOUR
        found.set_desired(obeying(listed(1, order(2, "api_key", former=ran_on("operator", "exhausted", release)))))
        await fallback.run_once(found.deliverer)
        assert (await found.stored(sid)).model_access == "api_key"
        assert found.guest.texts() == [fallback.sentence("operator", "api_key", pauses.stamp(release), family=FAMILY)]
        assert found.guest.speakers() == [fallback.LINE]
        # the continued turn acts for the person of the interrupted one
        (prompt_id,) = found.guest.sent()
        row = await vm_records.get(found.env.pool, "vm-00000001")
        assert row is not None
        assert (await continued_request(env, row, sid, prompt_id)).actor_id == BOB
        assert continued_audits(await found.env.audits()) == [
            {"cause": "model", "continuation_id": prompt_id, "triggered_by": BOB}
        ]
        # the owner's record was removed, says the hub: the removal sentence
        await found.state(sid, "working")
        found.set_desired(obeying(listed(1, order(3, "platform", None, former=ran_on("api_key", "removed")))))
        await fallback.run_once(found.deliverer)
        assert found.guest.texts()[-1] == fallback.REMOVED.format(source=names["api_key"], target=names["platform"])
        # an access taken away at once (its pause has no time yet) is told with the release of the next order
        await found.state(sid, "working")
        found.set_desired(obeying(listed(1, order(4, None, None, reason="model_access_unavailable"))))
        await gateways.refresh(env, await found.stored(sid))
        assert await found.pause_row(sid) is None  # nothing to move to: it would fail; the hub orders an access
        other = await started(found, 2, on_entry("a"))
        found.set_desired(obeying(listed(2, on_file("gone", 2))))
        await gateways.refresh(env, await found.stored(other))
        pause = await found.pause_row(other)
        assert pause is not None
        assert (pause.kind, pause.until) == (pauses.SWITCH, None)
        found.set_desired(obeying(listed(2, order(3, "api_key", former=ran_on("operator", "exhausted", release)))))
        await fallback.run_once(found.deliverer)
        assert found.guest.texts()[-1] == fallback.sentence("operator", "api_key", pauses.stamp(release), family=FAMILY)
        # nothing of all this is reported as a wait or a switch: the hub wrote both with its orders
        assert await found.kit.of_kind("session_wait") == []
        assert [row for row in await found.env.audits() if row["action"] == "session.model_switched"] == []

    case(store_dsn, tmp_path, body)


def test_a_refused_access_follows_the_order_of_the_hub(store_dsn: str, tmp_path: Path) -> None:
    """HOT-26 towards a hub that decides (ADR-818 section 6): the provider refused the token of a running main
    session. While its order keeps the access, the renewal in place goes on and reports no row of its own; once the
    hub orders another access the refusal is settled and the session moves there."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        context = found.context
        store_record(found.env, "anthropic_api_key", api_key_body())
        sid = await started(found, 1, order())
        await found.state(sid, "idle")
        refused = revocation.Seen(401, access.provisions(context).stamps[sid], "subscription")
        revocation.observe(env, await found.stored(sid), refused)
        assert pauses.held(context, sid)
        # the order still names the own subscription: the renewal in place waits for a valid record, as before
        await fallback.run_once(found.deliverer)
        assert sid in revocation.revocations(context).refused
        # the renewed record arrives: continued with the renewal sentence, and the hub writes the row `renewed`
        store_record(
            found.env, "claude_subscription", {"token": token(9), "email": None, "kind": "setup_token"}, version=2
        )
        await cache.refresh_owner(context, ALICE)
        await fallback.run_once(found.deliverer)
        assert found.guest.texts() == [fallback.RENEWED]
        assert [row for row in await found.env.audits() if row["action"] == "session.model_switched"] == []
        # refused again, and this time the hub orders the API key: no renewal in place, the order is carried out
        await found.state(sid, "idle")
        refused = revocation.Seen(401, access.provisions(context).stamps[sid], "subscription")
        revocation.observe(env, await found.stored(sid), refused)
        found.set_desired(obeying(listed(1, order(2, "api_key", former=ran_on("subscription", "unusable")))))
        await fallback.run_once(found.deliverer)
        assert sid not in revocation.revocations(context).refused
        assert f"access_renewal_given_up session_id={sid} reason=ordered" in found.log()
        # no turn was interrupted: the session is suspended, and its next prompt resumes it on the ordered access
        assert ("suspended", fallback.SWITCH_REASON) in await found.kit.transitions(sid)
        assert await found.pause_row(sid) is None
        assert not pauses.held(context, sid)
        # a subagent, and a session that is not running, are left to the rules they had
        child = await started(found, 2, order(), depth=1, parent_session_id=sid)
        for session, state_ in ((child, "idle"), (sid, "suspended")):
            await found.state(session, state_)
            mark = revocation.Refusal(env.clock(), None, "subscription", datetime.fromtimestamp(env.wall(), UTC))
            revocation.revocations(context).refused[session] = mark
            assert fallback._ordered_first(env, await found.stored(session)) is False
        # and so is every session towards a hub that sends no orders
        await found.state(sid, "idle")
        found.set_desired(state(listed(1, order(3, "platform", None)), subscriptions=OLD_HUB))
        assert fallback._ordered_first(env, await found.stored(sid)) is False

    case(store_dsn, tmp_path, body)


# --- what the gateway observes ---


def test_the_runner_reports_what_the_gateway_observed_and_marks_nothing(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        for _ in range(4):
            found.emit(429)
        found.emit(401)
        found.emit(200)
        await found.consume()
        sent = await found.kit.of_kind("access_observation")
        assert [(item["seq"], item["status"]) for item in sent] == [(1, "429")] * 4 + [(1, "401")]
        assert all(item["session_id"] == sid for item in sent)
        # no mark on this device: the entry stays what it is, and `runner.access_limit` gets no row
        assert await found.limits() == 0
        assert ENTRY_A in found.pool.shared
        # the owner's own subscription, and a model the access does not cover
        own = await started(found, 2, order())
        found.guest.emit(
            own,
            "usage",
            {
                "request_id": "req_2",
                "model": OPUS,
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "thinking_tokens": 0,
                "context_window_tokens": 0,
                "request_bytes": 1,
                "response_bytes": 1,
                "status": 400,
                "refusal": "model_not_in_plan",
            },
        )
        await found.consume()
        last = (await found.kit.of_kind("access_observation"))[-1]
        assert (last["session_id"], last["status"], last["model"]) == (own, "model_not_in_plan", OPUS)
        assert await found.limits() == 0

    case(store_dsn, tmp_path, body)


def usage_at(found: FKit, sid: str, status: int, at: float) -> None:
    """The gateway's `usage` record of one request answered with `status`, journaled at the wall time `at`."""
    zero = dict.fromkeys(("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens"), 0)
    body = {
        "request_id": "req_1",
        "model": OPUS,
        **zero,
        "thinking_tokens": 0,
        "context_window_tokens": 0,
        "request_bytes": 10,
        "response_bytes": 20,
        "status": status,
    }
    found.guest.emit(sid, "usage", body, ts=time_text(at))


def test_a_refusal_names_the_record_version_the_gateway_held(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-818 section 6, amendment 2026-12-14: a `401`, `403` or `402` of a further subscription names the version
    of the record the session's gateway held when the guest journaled the answer - the version before a renewal's
    provisioning for an answer journaled before it, the renewed one after it - so the hub can tell the refusal of a
    token the renewal revoked from a refusal of the record of now. Only towards a hub that takes it, never with a
    `429`, never for the owner's own record; the device judges nothing."""

    async def body(found: FKit) -> None:
        pool = found.pool

        async def read(_context: Any, _pool: Any, record: str, _owner: str) -> bool:
            return record == RECORD

        monkeypatch.setattr(operator, "_shared_entry", read)
        shared = {"api": 6, "shared": [{"subscription_id": RECORD, "owner_id": ALICE, "orgs": [ORG]}]}
        pool.shared[SHARED] = Entry((0, 0, 1, 0), SHARED_TOKEN)
        pool.uses[SHARED] = Use(ALICE, False, frozenset({ORG}), 1)

        def hub(given: dict[str, Any], api: int = orders.VERSION_API) -> None:
            found.set_desired({**obeying(listed(1, given), subscriptions=shared), "model_fallback": {"api": api}})

        sid = await started(found, 1, order())
        # the owner's own record: no version of a further subscription is kept for it
        assert orders.memory(found.context).versions == {}
        hub(on_record(2))
        found.wall.now = T0 + 100.0
        await renew(found, sid)
        assert orders.memory(found.context).versions == {sid: orders.Version(SHARED, 1, T0 + 100.0)}
        # the renewal of the record: version 2 is provisioned at T0 + 200
        pool.shared[SHARED] = Entry((0, 0, 2, 0), token(8))
        found.wall.now = T0 + 200.0
        await renew(found, sid)
        assert secret(found.credentials()[-1][1]) == token(8)
        assert orders.memory(found.context).versions == {sid: orders.Version(SHARED, 2, T0 + 200.0, 1, T0 + 100.0)}
        # a provisioning of the version it holds changes nothing (a lost credential provisioned again)
        found.wall.now = T0 + 250.0
        await gateways.reprovision(found.kit.session_env, sid)
        assert orders.memory(found.context).versions == {sid: orders.Version(SHARED, 2, T0 + 200.0, 1, T0 + 100.0)}
        usage_at(found, sid, 401, T0 + 150.0)  # carried version 1: journaled before version 2 came
        usage_at(found, sid, 403, T0 + 200.0)  # journaled when version 2 came: the gateway held it
        usage_at(found, sid, 402, T0 + 260.0)
        usage_at(found, sid, 429, T0 + 260.0)  # a limit names no version
        usage_at(found, sid, 401, T0 + 50.0)  # before the gateway held this record at all: none is known
        await found.consume()
        hub(on_record(2), api=orders.WAIT_API)  # a hub before it would refuse the field
        usage_at(found, sid, 401, T0 + 270.0)
        await found.consume()
        sent = [(item["status"], item.get("record_version")) for item in await found.kit.of_kind("access_observation")]
        assert sent == [("401", 1), ("403", 2), ("402", 2), ("429", None), ("401", None), ("401", None)]
        # back on the owner's own record: nothing is kept, and its refusal names no version
        hub(order(3))
        await renew(found, sid)
        assert found.pool.bindings == {}
        assert orders.memory(found.context).versions == {}
        usage_at(found, sid, 401, T0 + 300.0)
        await found.consume()
        last = (await found.kit.of_kind("access_observation"))[-1]
        assert (last["seq"], last["status"], "record_version" in last) == (3, "401", False)
        # the session ends: what was kept for it goes with it
        orders.memory(found.context).versions[sid] = orders.Version(SHARED, 2, T0)
        orders.forget(found.context, set())
        assert orders.memory(found.context).versions == {}

    case(store_dsn, tmp_path, body)


def further(found: FKit, monkeypatch: pytest.MonkeyPatch, given: dict[str, Any]) -> None:
    """The pool holds the further subscription `RECORD` in version 1, and the hub, which takes `record_version`,
    orders `given` for session 1."""
    pool = found.pool

    async def read(_context: Any, _pool: Any, record: str, _owner: str) -> bool:
        return record == RECORD

    monkeypatch.setattr(operator, "_shared_entry", read)
    shared = {"api": 6, "shared": [{"subscription_id": RECORD, "owner_id": ALICE, "orgs": [ORG]}]}
    pool.shared.setdefault(SHARED, Entry((0, 0, 1, 0), SHARED_TOKEN))
    pool.uses[SHARED] = Use(ALICE, False, frozenset({ORG}), 1)
    hub = {"model_fallback": {"api": orders.VERSION_API}}
    found.set_desired({**obeying(listed(1, given), subscriptions=shared), **hub})


def test_a_session_that_starts_on_a_further_subscription_names_the_record_version_of_its_start(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start's provisioning (`ordered._resolved`) keeps the version the gateway holds, as a renewal does: a `401`
    journaled before the record's renewal names that version, one journaled after it the renewed one."""

    async def body(found: FKit) -> None:
        given = on_record()
        further(found, monkeypatch, given)
        found.wall.now = T0 + 100.0
        assert (await found.start(1, access=orders.parse(given))).started
        sid = session_id(1)
        await found.state(sid, "working")
        assert orders.memory(found.context).versions == {sid: orders.Version(SHARED, 1, T0 + 100.0)}
        found.pool.shared[SHARED] = Entry((0, 0, 2, 0), token(8))
        found.wall.now = T0 + 200.0
        await renew(found, sid)
        assert orders.memory(found.context).versions == {sid: orders.Version(SHARED, 2, T0 + 200.0, 1, T0 + 100.0)}
        usage_at(found, sid, 401, T0 + 150.0)
        usage_at(found, sid, 401, T0 + 250.0)
        await found.consume()
        sent = [(item["status"], item.get("record_version")) for item in await found.kit.of_kind("access_observation")]
        assert sent == [("401", 1), ("401", 2)]

    case(store_dsn, tmp_path, body)


def test_a_reprovisioning_that_brings_the_renewed_record_keeps_its_version(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway that lost its credential after the record was renewed gets the renewed version from
    `gateways.reprovision` before any renewal: that provisioning keeps the version and the former one."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, order())
        further(found, monkeypatch, on_record(2))
        found.wall.now = T0 + 100.0
        await renew(found, sid)
        assert orders.memory(found.context).versions == {sid: orders.Version(SHARED, 1, T0 + 100.0)}
        found.pool.shared[SHARED] = Entry((0, 0, 2, 0), token(8))
        found.wall.now = T0 + 200.0
        await gateways.reprovision(found.kit.session_env, sid)
        assert secret(found.credentials()[-1][1]) == token(8)
        assert orders.memory(found.context).versions == {sid: orders.Version(SHARED, 2, T0 + 200.0, 1, T0 + 100.0)}

    case(store_dsn, tmp_path, body)


def test_the_version_a_gateway_held_follows_its_provisionings() -> None:
    """`orders.provisioned` and `orders.version_at` (module docstring): only a further subscription's entry with a
    version the contract takes is kept; another record starts without a former version."""
    context = SimpleNamespace()
    other = orders.SHARED_PREFIX + "01930060-0000-7000-8000-000000000061"
    orders.provisioned(context, "s1", (SHARED, (0, 0, 4, 0)), 10.0)
    assert orders.version_at(context, "s1", 9.0) is None
    assert orders.version_at(context, "s1", 10.0) == 4
    orders.provisioned(context, "s1", (SHARED, (0, 0, 5, 0)), 20.0)
    assert (orders.version_at(context, "s1", 19.9), orders.version_at(context, "s1", 20.0)) == (4, 5)
    assert orders.version_at(context, "s1", 9.9) is None  # before the former version came
    assert orders.version_at(context, "s1", 10.0) == 4  # when the former version came
    # an identity of three parts still carries the version in its third
    orders.provisioned(context, "s3", (SHARED, (0, 0, 7)), 1.0)
    assert orders.version_at(context, "s3", 1.0) == 7
    orders.provisioned(context, "s1", (other, (0, 0, 9, 0)), 30.0)
    assert (orders.version_at(context, "s1", 29.0), orders.version_at(context, "s1", 31.0)) == (None, 9)
    for nothing in (None, ("a", (1, 2, 3, 4)), (SHARED, (0, 0, 0, 0)), (SHARED, (0, 0, 2**31, 0)), (SHARED, ())):
        orders.provisioned(context, "s1", nothing, 40.0)
        assert orders.version_at(context, "s1", 41.0) is None
    assert orders.version_at(context, "s2", 41.0) is None
    at = "2026-12-14T12:00:00.000Z"
    body = {"session_id": "s1", "seq": 1, "at": at}
    assert orders.observation("s1", 1, {"status": 401}, at, version=3) == {**body, "status": "401", "record_version": 3}
    assert orders.observation("s1", 1, {"status": 429}, at, version=3) == {**body, "status": "429"}
    refused = {"status": 400, "refusal": "model_not_in_plan", "model": OPUS}
    assert "record_version" not in (orders.observation("s1", 1, refused, at, version=3) or {})
    # the gateway's own refusal stays no observation, also with a version (#1183)
    assert orders.observation("s1", 1, {"status": 403, orders.GATEWAY_REFUSAL: True}, at, version=3) is None


def test_the_gateways_own_refusal_is_no_observation(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gateway's turn gate refuses a request outside a confirmed turn with its own `403` before it chooses a
    credential, and its budget with its own `429`: neither is an answer of the provider, so neither goes to the hub
    (which would block or defer the subscription for the whole organization) nor brings a quota read forward."""
    reads: list[object] = []
    monkeypatch.setattr(after_limit, "observe", lambda env, status, key: reads.append(status))

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        found.emit(403, own=True)
        found.emit(429, own=True)
        found.emit(403)  # the provider's own 403 is reported as before
        await found.consume()
        sent = await found.kit.of_kind("access_observation")
        assert [(item["session_id"], item["seq"], item["status"]) for item in sent] == [(sid, 1, "403")]
        assert reads == [403]
        assert await found.limits() == 0

    case(store_dsn, tmp_path, body)


def direct_path_refusals(model: str) -> list[dict[str, Any]]:
    """The `usage` records the second program's direct path journals for the answers it gives itself
    (`agent_guest.relay_gateway._own_refusal`: its `400 model_not_allowed`, `403 turn_unconfirmed`, `429
    budget_exceeded` and `502 unavailable`)."""
    from agent_guest import relay_gateway  # noqa: PLC0415
    from agent_guest.gateway_credentials import parse_credential  # noqa: PLC0415

    credential = parse_credential(
        {
            "upstream_base_url": "https://api.provider.example",
            "auth_header": "authorization",
            "auth_value": "Bearer sk-program-key",
            "extra_headers": [],
            "wire": "openai-responses",
            "access": "api_key",
            "models_allowed": [{"model_id": model, "context_window": 400000}],
        }
    )
    journaled: list[dict[str, Any]] = []
    gateway = SimpleNamespace(journal=lambda _kind, body, _sid: journaled.append(body))
    call = SimpleNamespace(checked=SimpleNamespace(model=model), raw=b"{}", session_id="s")
    for status, code in ((400, "model_not_allowed"), (403, "turn_unconfirmed"), (429, "budget_exceeded"), (502, "x")):
        answer = relay_gateway.relay_error(status, code, "refused")
        assert relay_gateway._own_refusal(gateway, call, credential, answer) is answer  # type: ignore[arg-type]
    return journaled


def test_the_direct_paths_own_refusal_is_no_observation(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second program's direct path journals its own answers as the first program's gateway does
    (`gateway_refusal`): none goes to the hub as `access_observation`, none brings a quota read forward; the provider's
    own `429` after them still does both."""
    reads: list[object] = []
    monkeypatch.setattr(after_limit, "observe", lambda env, status, key: reads.append(status))

    async def body(found: FKit) -> None:
        sid = await started(found, 1, on_entry("a"))
        own = direct_path_refusals(OPUS)
        assert [record["status"] for record in own] == [400, 403, 429, 502]
        for record in own:
            found.guest.emit(sid, "usage", record)
        found.emit(429)  # the provider's own 429 is reported as before
        await found.consume()
        sent = await found.kit.of_kind("access_observation")
        assert [(item["session_id"], item["status"]) for item in sent] == [(sid, "429")]
        assert reads == [429]

    case(store_dsn, tmp_path, body)


# --- a child session ---


def test_a_child_starts_on_the_order_its_registration_answer_named(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        sid = await started(found, 1, order())
        parent = await found.stored(sid)
        child = session_id(2)
        # the hub does not list the child yet: its order came with the registration answer
        orders.remember(found.context, child, orders.parse(on_entry("b")))
        given = orders.remembered(found.context, child)
        wanted = controller.child_desired(parent, child, None, given, vm=named_for(WG))
        assert wanted.access == orders.parse(on_entry("b"))
        # no entry of the parent stands in for a decision: the parent's recorded access only fills the entry, and an
        # answer that names no model of the decision leaves the model its parent runs on, as a preference
        assert (wanted.model_access_pref, wanted.model_id_pref, wanted.model_required) == (
            "subscription",
            parent.model_id,
            False,
        )
        resolved = await ordered.resolve(env, wanted)
        assert (resolved.label, resolved.key) == ("operator", limits.operator_key(ENTRY_B))
        assert found.pool.bindings == {child: ENTRY_B}
        # a resume of the child before the device state lists it takes the same order
        report = await found.start(2, **vars(wanted))
        assert report.reason == "known" or report.started
        # a model the request asked for is required; a child without an order has none and gets no access
        asked = controller.child_desired(parent, session_id(3), FLASH)
        assert (asked.access, asked.model_id_pref, asked.model_required) == (None, FLASH, True)
        with pytest.raises(access.AccessRefused, match=orders.MISSING):
            await ordered.resolve(env, asked)

    case(store_dsn, tmp_path, body)


SONNET = "claude-sonnet-5-5"


def created_model(found: FKit, sid: str) -> object:
    requests = [value for name, value in found.guest.calls if name == "create_session" and value["session_id"] == sid]
    return requests[-1]["model"]["model_id"]


def test_a_subagent_runs_on_the_tasks_model_unless_it_names_its_own(store_dsn: str, tmp_path: Path) -> None:
    """ADR-641 section 2: the model chosen for a task is a required model of every session of the task, also of a
    subagent that names none. The hub decides the child's access for that model and names it with the order
    (`child_model` of the registration answer, ADR-818 section 5): the child starts on it as a required model."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        sid = await started(found, 1, order(), model_id_pref=SONNET, model_required=True)
        main = await found.stored(sid)
        assert main.model_id == SONNET
        task_model = orders.ChildModel(SONNET, True)

        def answered(n: int, given: dict[str, Any], model: orders.ChildModel | None) -> str:
            orders.remember(found.context, session_id(n), orders.parse(given), model)
            return session_id(n)

        def wanted(n: int, asked: object = None) -> Any:
            child = session_id(n)
            order_, model = orders.remembered(found.context, child), orders.remembered_model(found.context, child)
            return controller.child_desired(main, child, asked, order_, model, vm=named_for(WG))

        # not listed yet: the task's model as the hub decided the child's access for it, as a required model
        child = answered(2, on_entry("b"), task_model)
        desired_child = wanted(2)
        assert (desired_child.model_id_pref, desired_child.model_required) == (SONNET, True)
        report = await found.start(2, **vars(desired_child))
        assert report.started, (report.reason, found.log())
        assert created_model(found, child) == SONNET
        # a resumed subagent the hub still does not list takes it the same way
        row = await found.stored(child)
        resumed = desired_of(env, row)
        assert (resumed.model_id_pref, resumed.model_required) == (SONNET, True)
        assert resumed.access == orders.parse(on_entry("b"))
        # one that names a model keeps it (HOT-31): the hub decided for that model, and names it
        answered(3, on_entry("b"), orders.ChildModel(OPUS, True))
        own = wanted(3, OPUS)
        assert (own.model_id_pref, own.model_required) == (OPUS, True)
        # a task model the ordered access does not serve refuses the subagent's start, never another model
        answered(4, order(), orders.ChildModel(FLASH, True))
        refused = wanted(4)
        assert (refused.model_id_pref, refused.model_required) == (FLASH, True)
        with pytest.raises(ordered.Refused, match=orders.MODEL_NOT_SERVED):
            await ordered.provide(env, refused, orders.parse(order()))
        # a task without a model of its own: the owner's default, a preference as before
        answered(5, on_entry("b"), orders.ChildModel(OPUS, False))
        plain = wanted(5)
        assert (plain.model_id_pref, plain.model_required) == (OPUS, False)
        # the hub names no model: its program's default, whatever the request named (ADR-1027 amendment of 2026-12-29)
        answered(6, on_entry("b"), orders.ChildModel(None, False))
        for asked in (None, OPUS):
            assert (wanted(6, asked).model_id_pref, wanted(6, asked).model_required) == (None, False)
        # once the hub lists the child, its entry there names the model
        found.set_desired(obeying(listed(2, on_entry("b"), model_id_pref=SONNET, model_required=True)))
        assert desired_of(env, row).model_required is True
        orders.forget(found.context, {sid, child}, env.desired)
        assert orders.remembered_model(found.context, child) is None
        # a main session the hub does not list keeps its recorded model as a preference
        found.set_desired(obeying())
        assert (desired_of(env, main).model_id_pref, desired_of(env, main).model_required) == (SONNET, False)

    case(store_dsn, tmp_path, body)


def test_the_model_of_a_child_is_parsed_strictly_and_kept_with_its_order() -> None:
    assert orders.parse_model({"model_id": SONNET, "required": True}) == orders.ChildModel(SONNET, True)
    assert orders.parse_model({"model_id": None, "required": False}) == orders.ChildModel(None, False)
    malformed: tuple[Any, ...] = (
        None,
        SONNET,
        {},
        {"model_id": SONNET},
        {"required": True},
        {"model_id": SONNET, "required": "yes"},
        {"model_id": 5, "required": True},
        {"model_id": "", "required": True},
        {"model_id": "a model", "required": True},
    )
    for wrong in malformed:
        with pytest.raises(ValueError, match="model"):
            orders.parse_model(wrong)
    # what a child the device state does not list starts on: what the hub answered, none (the program's default)
    # included, and only without an answer the fallback as a preference
    assert orders.model_pref(orders.ChildModel(SONNET, True), OPUS) == (SONNET, True)
    assert orders.model_pref(orders.ChildModel(SONNET, False), OPUS) == (SONNET, False)
    assert orders.model_pref(orders.ChildModel(None, True), OPUS) == (None, False)
    assert orders.model_pref(None, OPUS) == (OPUS, False)
    assert orders.model_pref(None, None) == (None, False)
    # kept and dropped with the order: by the next answer, with the operation, once the state lists the child, and
    # with the oldest order when too many starts never came
    context = SimpleNamespace()
    assert orders.remembered_model(None, "child") is None
    assert orders.remembered_model(context, "child") is None
    orders.remember(context, "child", orders.parse(order()), orders.ChildModel(SONNET, True))
    assert orders.remembered_model(context, "child") == orders.ChildModel(SONNET, True)
    orders.remember(context, "child", orders.parse(order()))
    assert orders.remembered_model(context, "child") is None
    orders.remember(context, "child", None, orders.ChildModel(OPUS, False))
    orders.drop(context, "child")
    assert (orders.remembered(context, "child"), orders.remembered_model(context, "child")) == (None, None)
    orders.remember(context, "listed", orders.parse(order()), orders.ChildModel(SONNET, True))
    orders.forget(context, {"listed"}, {"sessions": [{"session_id": "listed"}]})
    assert orders.remembered_model(context, "listed") is None
    orders.remember(context, "oldest", None, orders.ChildModel(SONNET, True))
    for n in range(orders.MAX_CHILDREN):
        orders.remember(context, f"child-{n}", None, orders.ChildModel(OPUS, False))
    found = orders.memory(context)
    assert (len(found.children), len(found.models)) == (orders.MAX_CHILDREN, orders.MAX_CHILDREN)
    assert "oldest" not in found.models


def test_the_vm_a_registration_answer_named_is_kept_bounded_and_dropped() -> None:
    """Rule E-110: the VM of a child (`child_vm`) is kept per child until its start, replaced by a later answer,
    dropped with its operation and bounded by `MAX_CHILDREN` (oldest first); without a daemon context nothing is
    kept."""
    first, second = NamedVm("vm-0000000a"), NamedVm("vm-0000000b")
    orders.remember_vm(None, "child", first)
    assert orders.remembered_vm(None, "child") is None
    context = SimpleNamespace()
    assert orders.remembered_vm(context, "child") is None
    orders.remember_vm(context, "child", first)
    orders.remember_vm(context, "child", second)
    assert orders.remembered_vm(context, "child") == second
    orders.drop(context, "child")
    assert orders.remembered_vm(context, "child") is None
    orders.remember_vm(context, "oldest", first)
    orders.remember_vm(context, "second", first)
    for n in range(orders.MAX_CHILDREN - 1):
        orders.remember_vm(context, f"child-{n}", first)
    found = orders.memory(context).vms
    assert len(found) == orders.MAX_CHILDREN
    assert (orders.remembered_vm(context, "oldest"), orders.remembered_vm(context, "second")) == (None, first)
    # a later answer for a kept child makes it the newest: it outlives the next eviction
    orders.remember_vm(context, "second", second)
    orders.remember_vm(context, "newest", first)
    assert len(found) == orders.MAX_CHILDREN
    assert (orders.remembered_vm(context, "second"), orders.remembered_vm(context, "child-0")) == (second, None)


def test_the_program_a_registration_answer_named_is_kept_bounded_dropped_and_forgotten() -> None:
    """ADR-1027 (contracts/changes/ADR-1027-child-program.md): the agent program of a child (`child_program`) is kept
    like its VM: per child until the device state lists it, replaced by a later answer, dropped with its operation
    or its end and bounded by `MAX_CHILDREN` (oldest first); without a daemon context nothing is kept."""
    first, second = ("codex-app-server", object()), ("codex-app-server", object())
    orders.remember_program(None, "child", first)
    assert orders.remembered_program(None, "child") is None
    context = SimpleNamespace()
    assert orders.remembered_program(context, "child") is None
    orders.remember_program(context, "child", first)
    orders.remember_program(context, "child", second)
    assert orders.remembered_program(context, "child") is second
    orders.drop(context, "child")
    assert orders.remembered_program(context, "child") is None
    for child in ("listed", "starting", "ended", "running"):
        orders.remember_program(context, child, first)
    orders.memory(context).held.update({"ended": 1, "running": 1})
    orders.forget(context, {"running"}, {"sessions": [{"session_id": "listed"}]})
    kept = [orders.remembered_program(context, child) for child in ("listed", "starting", "ended", "running")]
    assert kept == [None, first, None, first]
    for n in range(orders.MAX_CHILDREN):
        orders.remember_program(context, f"child-{n}", first)
    assert len(orders.memory(context).programs) == orders.MAX_CHILDREN
    assert orders.remembered_program(context, "starting") is None


def test_the_vm_of_a_child_is_forgotten_once_the_state_lists_it_or_it_ended() -> None:
    """Rule E-110: the VM is kept until the device state lists the child - its entry's `vm` counts from then on - and
    dropped when a child provisioned under an order ended; a child that is not live yet (no session row before its
    start) keeps it."""
    context, named = SimpleNamespace(), NamedVm("vm-0000000a")
    for child in ("listed", "starting", "ended", "running"):
        orders.remember_vm(context, child, named)
    orders.memory(context).held.update({"ended": 1, "running": 1})
    orders.forget(context, {"running"}, {"sessions": [{"session_id": "listed"}]})
    kept = [orders.remembered_vm(context, child) for child in ("listed", "starting", "ended", "running")]
    assert kept == [None, named, None, named]
    # with its order: both go together once the state lists the child
    orders.remember(context, "starting", orders.parse(order()))
    orders.forget(context, {"running"}, {"sessions": [{"session_id": "starting"}]})
    assert (orders.remembered(context, "starting"), orders.remembered_vm(context, "starting")) == (None, None)
    assert orders.remembered_vm(context, "running") == named


def renewal_of_all(monkeypatch: pytest.MonkeyPatch, env: Any, sessions: list[Any], done: list[Any]) -> list[Any]:
    """`gateways.refresh_all` over `sessions` without the hub and the pool (`orders.forget`, `operator.prune`): each
    session's renewal (`refresh`) is replaced by a record of the withdrawals made before it; returns those records."""
    renewed: list[Any] = []

    async def live(*_args: Any) -> list[Any]:
        return list(sessions)

    async def prune(*_args: Any) -> None:
        return None

    async def refresh(_env: Any, session: Any) -> None:
        renewed.append((session.id, list(done)))

    env.desired = None
    monkeypatch.setattr(gateways, "live_sessions", live)
    monkeypatch.setattr(orders, "forget", lambda *_args: None)
    monkeypatch.setattr(operator, "prune", prune)
    monkeypatch.setattr(gateways, "refresh", refresh)
    return renewed


@pytest.mark.parametrize(
    ("holder", "failing"),
    [("kept", "_current"), ("changed", "_current"), ("replaced", "_current"), ("kept", "_withdraw")],
)
def test_a_deferred_purge_that_failed_is_decided_by_the_next_renewal_of_all_sessions(
    monkeypatch: pytest.MonkeyPatch, holder: str, failing: str
) -> None:
    """Review 2 of #2266 at 7b4bf2a0, finding 9: a purge left to a task of its own (`gateways._later`) fails before it
    decided the session - its read of the session's row under the lock (`gateways._current`) fails once, as a store
    error would, or (Review 2 of #2375, finding 1) its withdrawal (`gateways._withdraw`) fails once after the session
    was marked withdrawn and before anything reached the guest, which takes the mark back. The cache deleted the
    record already, so no second deletion calls the listener again: the failed purge stays as the session's obligation
    (`Provisions.purges`, bound to the record the stamp named), and the next `refresh_all` decides it under the
    session's lock before its renewal (`retry_purges`), with the real `_purge_one`. A gateway that still holds the
    purged record is withdrawn (`kept`); one whose holder changed before the retry - the organization's record
    installed meanwhile (`changed`), or another record of the same owner, family and kind (`replaced`, Review 2 of
    #2375, finding 2) - keeps what it holds now. Either way the obligation is gone afterwards, and no cache deletion
    happens again."""
    owner, org = OWNER, "01930001-0000-7000-8000-0000000000a1"
    session: Any = SimpleNamespace(id="s1", owner_id=owner, model_access="subscription", state="working")
    stamp = access.Stamp(access="subscription", owner_id=owner, record="record-a")
    context, done = _purge_world(monkeypatch, stamp, sessions=[session])
    service = gateways.running_service(context)
    assert service is not None
    real, failures = getattr(gateways, failing), [RuntimeError("store")]

    async def once(*args: Any) -> Any:
        if failures:
            raise failures.pop()
        return await real(*args)

    async def no_second_deletion(*_args: Any) -> bool:
        raise AssertionError("the record was deleted once")

    monkeypatch.setattr(gateways, failing, once)
    monkeypatch.setattr(cache, "purge", no_second_deletion)
    monkeypatch.setattr(gateways, "_line", lambda *_args: None)
    purged = (owner, OPENAI, "subscription", "record-a")  # the listener's owner and `(family, kind)`, the record
    after = {
        "changed": access.Stamp(access="subscription", owner_id=org),
        "replaced": access.Stamp(access="subscription", owner_id=owner, record="record-b"),
    }

    async def scene() -> list[Any]:
        gateways._later(context, service.env, session, owner, (OPENAI, "subscription"))
        await asyncio.gather(*access.provisions(context).later, return_exceptions=True)
        await asyncio.sleep(0)
        assert (done, access.provisions(context).purges) == ([], {"s1": {purged}})
        assert access.provisions(context).withdrawn == set()  # an interrupted withdrawal keeps no mark
        if holder in after:
            access.provisions(context).stamps["s1"] = after[holder]
        renewed = renewal_of_all(monkeypatch, service.env, [session], done)
        await gateways.refresh_all(service.env, set())
        return renewed

    renewed = asyncio.run(scene())
    withdrawn = [("s1", "credential_deleted")] if holder == "kept" else []
    assert done == withdrawn
    assert renewed == [("s1", withdrawn)]  # decided before the session's renewal
    assert access.provisions(context).purges == {}


def test_a_kept_purge_of_an_ended_session_is_dropped_and_one_that_fails_again_stays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 1 of #2375 at 958d6415: `refresh_all` drops the kept purge of a session that is neither live nor busy
    (it ended) without deciding it, and a kept purge of a live session whose decision fails again (`_purge_one` raises
    in `retry_purges`) stays for the next run: the failure is logged (`refresh_failed`) and that session is not
    renewed in this run."""
    session: Any = SimpleNamespace(id="s1", owner_id=OWNER, model_access="subscription", state="working")
    context, done = _purge_world(monkeypatch, access.Stamp(access="subscription", owner_id=OWNER), sessions=[session])
    service = gateways.running_service(context)
    assert service is not None
    lines: list[str] = []
    decided: list[str] = []

    async def broken(_context: Any, _env: Any, found: Any, *_args: Any, **_kwargs: Any) -> None:
        decided.append(found.id)
        raise RuntimeError("store")

    monkeypatch.setattr(gateways, "_purge_one", broken)
    monkeypatch.setattr(gateways, "_line", lambda _env, text: lines.append(text))
    purged: tuple[str, str, str, str | None] = (OWNER, OPENAI, "subscription", None)
    kept = access.provisions(context).purges
    kept.update({"ended": {purged}, "s1": {purged}})
    renewed = renewal_of_all(monkeypatch, service.env, [session], done)
    asyncio.run(gateways.refresh_all(service.env, set()))
    assert decided == ["s1"]  # the ended session's purge was dropped, never decided
    assert kept == {"s1": {purged}}
    assert lines == ["refresh_failed session_id=s1 error=RuntimeError"]
    assert (renewed, done) == ([], [])


def test_a_deferred_purge_cancelled_before_it_decided_leaves_no_obligation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 1 of #2375 at 958d6415: a purge left to a task of its own (`gateways._later`) that is cancelled while it
    waits for the session's lock - held here - leaves `Provisions.later`, keeps no obligation (`Provisions.purges`)
    and logs no `purge_failed`: a cancellation is the daemon stopping, not a failed decision."""
    session: Any = SimpleNamespace(id="s1", owner_id=OWNER, model_access="subscription", state="working")
    context, done = _purge_world(monkeypatch, access.Stamp(access="subscription", owner_id=OWNER), sessions=[session])
    service = gateways.running_service(context)
    assert service is not None
    lines: list[str] = []
    monkeypatch.setattr(gateways, "_line", lambda _env, text: lines.append(text))

    async def scene() -> None:
        async with gateways.session_lock(context, "s1"):
            gateways._later(context, service.env, session, OWNER, (OPENAI, "subscription"))
            [task] = access.provisions(context).later
            await asyncio.sleep(0)  # the task now waits for the session's lock
            assert not task.done()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)

    asyncio.run(scene())
    assert task_state(context) == (set(), {})
    assert (lines, done) == ([], [])


def task_state(context: Any) -> tuple[set[Any], dict[str, Any]]:
    """`(Provisions.later, Provisions.purges)` of the daemon `context`."""
    found = access.provisions(context)
    return found.later, found.purges


@pytest.mark.parametrize("path", ["refresh", "withdraw"])
def test_a_withdrawal_that_fails_takes_its_mark_back_and_the_next_pass_withdraws(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Sibling of finding 1 of Review 2 of #2375 at d6f36543: a renewal that finds the record deleted (`refresh`) and a
    withdrawal of a running session (`withdraw`) mark the session withdrawn before the guest's side of the withdrawal
    (`gateways._withdraw_marked`). When that side fails once - after the mark, before anything reached the guest - the
    mark is taken back, so the next pass is not skipped and really withdraws the session."""
    session: Any = SimpleNamespace(id="s1", owner_id=OWNER, model_access="subscription", state="working")
    context, done = _purge_world(monkeypatch, access.Stamp(access="subscription", owner_id=OWNER), sessions=[session])
    service = gateways.running_service(context)
    assert service is not None
    real, failures = gateways._withdraw, [RuntimeError("store")]

    async def once(*args: Any) -> Any:
        if failures:
            raise failures.pop()
        return await real(*args)

    async def not_misbound(*_args: Any) -> bool:
        return False

    async def deleted(*_args: Any) -> None:
        return None  # the record is gone: the renewal withdraws

    monkeypatch.setattr(gateways, "_withdraw", once)
    monkeypatch.setattr(gateways, "_ended_misbound", not_misbound)
    monkeypatch.setattr(gateways, "read_order", lambda *_args: None)
    monkeypatch.setattr(gateways, "target", deleted)

    async def one_pass() -> None:
        if path == "refresh":
            await gateways.refresh(service.env, session)
        else:
            await gateways.withdraw(service.env, session, "credential_deleted")

    with pytest.raises(RuntimeError):
        asyncio.run(one_pass())
    assert (done, access.provisions(context).withdrawn) == ([], set())
    asyncio.run(one_pass())
    assert (done, access.provisions(context).withdrawn) == ([("s1", "credential_deleted")], {"s1"})


def test_a_withdrawal_of_a_session_whose_row_is_gone_marks_it_and_reaches_no_guest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 1 of #2375 at 1c64733a: `withdraw` of a session whose row is deleted (`gateways._current` answers None)
    marks it withdrawn at once and returns without an error; nothing reaches a guest (`gateways._withdraw`)."""
    context, done = _purge_world(monkeypatch, None)  # its rows hold `s1` only
    service = gateways.running_service(context)
    assert service is not None
    gone: Any = SimpleNamespace(id="gone", owner_id=OWNER, model_access="subscription", state="working")
    asyncio.run(gateways.withdraw(service.env, gone, "credential_deleted"))
    assert (done, access.provisions(context).withdrawn) == ([], {"gone"})


def failing_once(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """`gateways.<name>` raises a store error on its first call, as a transient failure would, then runs as before."""
    real, failures = getattr(gateways, name), [RuntimeError("store")]

    async def once(*args: Any) -> Any:
        if failures:
            raise failures.pop()
        return await real(*args)

    monkeypatch.setattr(gateways, name, once)


@pytest.mark.parametrize("transient", [False, True])
def test_a_deferred_purge_of_the_record_a_renewal_is_delivering_withdraws_it(
    monkeypatch: pytest.MonkeyPatch, transient: bool
) -> None:
    """Review 2 of #2375 at 89988fd5, finding 1: the gateway holds `record-a`, and a renewal of the session delivers
    `record-b` of the same owner, family and kind - under the session's lock, its stamp only once the guest took it
    (`gateways._renew`). The cache purges `record-b` while that guest write is in flight, and the purge is left to a
    task of its own (`gateways._later`). It binds no record while the session's lock is held, so once the delivery
    ended the decision withdraws `record-b` - at once, or (`transient`) after the task failed once and the next
    `refresh_all` retried it (`retry_purges`). A replacement of a record purged with no delivery in flight is kept
    (`replaced` of `test_a_deferred_purge_that_failed_is_decided_by_the_next_renewal_of_all_sessions`)."""
    session: Any = SimpleNamespace(id="s1", owner_id=OWNER, model_access="subscription", state="working")
    stamp = access.Stamp(access="subscription", owner_id=OWNER, record="record-a")
    context, done = _purge_world(monkeypatch, stamp, sessions=[session])
    service = gateways.running_service(context)
    assert service is not None
    if transient:
        failing_once(monkeypatch, "_current")  # the deferred task's read of the session's row
    monkeypatch.setattr(gateways, "_line", lambda *_args: None)

    async def scene() -> list[Any]:
        written = asyncio.Event()

        async def renewal() -> None:
            async with gateways.session_lock(context, "s1"):
                await written.wait()  # the guest write of `record-b`
                access.provisions(context).stamps["s1"] = access.Stamp(
                    access="subscription", owner_id=OWNER, record="record-b"
                )

        delivering = asyncio.create_task(renewal())
        await asyncio.sleep(0)  # the renewal holds the session's lock now
        gateways._later(context, service.env, session, OWNER, (OPENAI, "subscription"))  # the purge of `record-b`
        written.set()
        await delivering
        await asyncio.gather(*access.provisions(context).later, return_exceptions=True)
        await asyncio.sleep(0)
        renewed = renewal_of_all(monkeypatch, service.env, [session], done)
        await gateways.refresh_all(service.env, set())
        return renewed

    renewed = asyncio.run(scene())
    withdrawn = [("s1", "credential_deleted")]
    assert (done, renewed) == (withdrawn, [("s1", withdrawn)])
    assert access.provisions(context).purges == {}


def test_a_purge_inside_a_reprovisioning_withdraws_once_and_its_mark_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #2375 at 89988fd5, finding 2: the fetch of a reprovisioning (`gateways.target`) purges the record
    the session holds, and the listener withdraws the session under the lock the reprovisioning holds; the
    reprovisioning then sees the mark and withdraws nothing more, although its target names a withdrawal
    (`gateways.REFUSED`). A later withdrawal that fails (`gateways.withdraw`) leaves the mark of the one that went
    through (`gateways._withdraw_marked` takes back only a mark it set)."""
    session: Any = SimpleNamespace(id="s1", owner_id=OWNER, model_access="subscription", state="working")
    context, done = _purge_world(monkeypatch, access.Stamp(access="subscription", owner_id=OWNER), sessions=[session])
    service = gateways.running_service(context)
    assert service is not None

    async def purging_target(*_args: Any) -> str:
        await gateways.on_purge(context, OWNER, "openai_subscription")  # the fetch purged the session's record
        return gateways.REFUSED

    monkeypatch.setattr(gateways, "read_order", lambda *_args: None)
    monkeypatch.setattr(gateways, "target", purging_target)
    asyncio.run(gateways.reprovision(service.env, "s1"))
    assert (done, access.provisions(context).withdrawn) == ([("s1", "credential_deleted")], {"s1"})
    failing_once(monkeypatch, "_withdraw")
    with pytest.raises(RuntimeError):
        asyncio.run(gateways.withdraw(service.env, session, "credential_deleted"))
    assert (done, access.provisions(context).withdrawn) == ([("s1", "credential_deleted")], {"s1"})


def once_failing(monkeypatch: pytest.MonkeyPatch, owner: Any, name: str, failures: list[Exception]) -> None:
    """`owner.<name>` (a store function) raises the next of `failures` while there is one, then runs as before."""
    real = getattr(owner, name)

    async def once(*args: Any, **kwargs: Any) -> Any:
        if failures:
            raise failures.pop()
        return await real(*args, **kwargs)

    monkeypatch.setattr(owner, name, once)


async def transitioned(found: FKit, sid: str) -> bool:
    """The session's withdrawal reached its row: paused for its order (`runner.pause`) or failed."""
    return await found.pause_row(sid) is not None or (await found.stored(sid)).state == "failed"


def withdrawals(found: FKit, sid: str) -> int:
    """The withdrawn credentials the session's guest got (`provision.withdrawn_credential`)."""
    return sum(1 for target, body in found.credentials() if target == sid and secret(body) == "withdrawn")


@pytest.mark.parametrize("path", ["direct", "deferred"])
def test_a_failed_purge_of_one_session_leaves_the_others_decided_or_kept_over_the_real_store(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Review 2 of #2375 at f77e22bd, finding 1, over the real runner store: two sessions hold the owner's own
    subscription, and the cache purges it. The first session's decision fails once at the store - its row read under
    its lock (`direct`, the listener decides each session itself), or the read of the holder its row keeps in the
    unlocked check of a listener inside another session's renewal (`deferred`, before the second session's task is
    started). The second session is still decided or left to its task, the first is kept as its obligation
    (`Provisions.purges`, `purge_failed`), and after the next `refresh_all` both guests got the withdrawal, hold
    nothing and are paused or failed; no obligation is left."""

    async def body(found: FKit) -> None:
        owner = desired().owner_id
        sids = [await started(found, n, order(1, "subscription")) for n in (1, 2)]
        if path == "direct":
            once_failing(monkeypatch, session_records, "get", [RuntimeError("store")])
            await gateways.on_purge(found.context, owner, "claude_subscription")
        else:
            restart(found)  # the holder comes from the session's row (`access.held`)
            once_failing(monkeypatch, access, "held", [RuntimeError("store")])
            async with gateways.session_lock(found.context, "renewal-of-another-session"):
                await gateways.on_purge(found.context, owner, "claude_subscription")
            await asyncio.gather(*access.provisions(found.context).later)
        [kept] = access.provisions(found.context).purges
        assert kept in sids
        assert f"purge_failed session_id={kept} error=RuntimeError retry=true" in found.log()
        [decided] = [sid for sid in sids if sid != kept]
        assert (withdrawals(found, kept), withdrawals(found, decided)) == (0, 1)
        await gateways.refresh_all(found.kit.session_env, set())
        for sid in sids:
            assert (withdrawals(found, sid), await held_holder(found, sid)) == (1, access.HELD_NONE)
            assert await transitioned(found, sid)
        assert access.provisions(found.context).purges == {}

    case(store_dsn, tmp_path, body)


@pytest.mark.parametrize("failing", ["transition", "holder", "committed"])
def test_a_withdrawal_interrupted_after_its_guest_write_is_finished_over_the_real_store(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """Review 2 of #2375 at f77e22bd, finding 2, and at d796df62, finding 2, over the real runner store: the cache
    purges the owner's own subscription a session holds; its guest takes the withdrawal, and then a store write fails
    once - the session's pause or failure (`transition`, after the holder `HELD_NONE` was kept), the holder update
    before it wrote (`holder`), or the holder update after it committed, its answer lost (`committed`). The purge is
    kept (`Provisions.purges`), and the store part of the withdrawal is kept apart from the moment the guest took it
    (`Provisions.transitions`) with the mark: although the gateway holds nothing any more, the next `refresh_all` keeps
    the holder `HELD_NONE` and stores the pause or failure (`gateways.finish_withdrawal`) and withdraws nothing again.
    The session ends paused or failed, holding nothing, after exactly one withdrawal."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, order(1, "subscription"))
        failures: list[Exception] = [RuntimeError("store")]
        if failing == "transition":
            once_failing(monkeypatch, pauses, "record", failures)
            once_failing(monkeypatch, gateways, "fail", failures)
        else:
            real = access.keep_held

            async def keep_held(env: Any, session: str, holder: str | None, kind: str | None = None) -> None:
                if holder == access.HELD_NONE and failures and failing == "holder":
                    raise failures.pop()
                await real(env, session, holder, kind)
                if holder == access.HELD_NONE and failures:
                    raise failures.pop()  # the update committed, its answer is lost

            monkeypatch.setattr(access, "keep_held", keep_held)
        await gateways.on_purge(found.context, desired().owner_id, "claude_subscription")
        held = access.provisions(found.context)
        assert (sid in held.purges, withdrawals(found, sid), await transitioned(found, sid)) == (True, 1, False)
        assert (sid in held.transitions, sid in held.withdrawn) == (True, True)
        assert (await held_holder(found, sid) == access.HELD_NONE) == (failing != "holder")
        await gateways.refresh_all(found.kit.session_env, set())
        assert (withdrawals(found, sid), await held_holder(found, sid)) == (1, access.HELD_NONE)
        assert await transitioned(found, sid)
        assert (held.purges, held.transitions) == ({}, {})

    case(store_dsn, tmp_path, body)


def test_a_withdrawal_interrupted_during_a_resume_is_finished_by_the_next_renewal_over_the_real_store(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2375 at d796df62, finding 1, over the real runner store and the real resume: while the guest
    creates the session of a resume, the cache purges the owner's own subscription the session's row names as its
    holder; the listener withdraws the `resuming` session, its guest takes the withdrawal, and its failure is not
    stored once. The resume sees the withdrawal under the session's lock, delivers nothing and ends (`ended`), the
    session still `resuming`. The next `refresh_all`, which renews no `resuming` session, still finishes the
    withdrawal: the session fails `model_access_unavailable`, holds nothing, got exactly one withdrawal, and nothing
    is kept."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, order(1, "subscription"))
        await found.state(sid, "suspended")
        once_failing(monkeypatch, gateways, "fail", [RuntimeError("store")])
        create = found.guest.create_session

        async def created_while_purged(request: Any) -> Any:
            answer = await create(request)
            await gateways.on_purge(found.context, desired().owner_id, "claude_subscription")
            return answer

        monkeypatch.setattr(found.guest, "create_session", created_while_purged)
        assert await found.deliverer.resumer.resume(await found.stored(sid)) == "ended"
        held = access.provisions(found.context)
        assert ((await found.stored(sid)).state, sid in held.transitions, withdrawals(found, sid)) == (
            "resuming",
            True,
            1,
        )
        await gateways.refresh_all(found.kit.session_env, set())
        assert (await found.stored(sid)).state == "failed"
        assert ("failed", access.UNAVAILABLE) in await found.kit.transitions(sid)
        assert (withdrawals(found, sid), await held_holder(found, sid)) == (1, access.HELD_NONE)
        assert (held.purges, held.transitions) == ({}, {})

    case(store_dsn, tmp_path, body)


OTHER_LOGIN = "test-other-login-TOKENMARKER-0123456789abcdef"
"""The token of another subscription login of the owner's second-program family (a replacement record)."""


async def program_login_replaced(found: FKit) -> None:
    """Another subscription login record of the owner's second-program family - a new record ID at version 2 - sealed
    at the hub and cached by this device (`cache._store`, the row a fetch or a new connection writes)."""
    kind = "openai_subscription"
    store_record(found.env, kind, openai_login_body(OTHER_LOGIN), version=2)
    async with found.env.pool.connection() as conn:
        await cache._store(conn, ALICE, kind, 2, found.env.hub.records[(ALICE, kind)])


async def program_session(found: FKit) -> tuple[str, str | None]:
    """A second-program session on its owner's own subscription login: `(session ID, record its stamp names)`."""
    own_records(found.env, SECOND)
    sid = await started(found, 1, order(1, "subscription"), **program_fields(SECOND))
    record = access.provisions(found.context).stamps[sid].record
    assert record is not None
    return sid, record


def test_a_failed_deferred_purge_keeps_a_replacement_login_the_real_renewal_delivered_over_the_real_store(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2375 at d796df62, finding 3, over the real runner store: the purge of a second-program session's
    own login A is left to a task of its own by a listener inside another session's renewal (the session's lock
    free: bound to record A), and the task fails once at the session's row read. A replacement login B of the same
    owner, family and kind is cached and delivered by the real renewal. The next `refresh_all` decides the kept
    purge on B's stamp: B is kept, no withdrawal reaches the guest, and nothing is kept."""

    async def body(found: FKit) -> None:
        sid, record_a = await program_session(found)
        once_failing(monkeypatch, session_records, "get", [RuntimeError("store")])
        async with gateways.session_lock(found.context, "renewal-of-another-session"):
            await gateways.on_purge(found.context, ALICE, "openai_subscription")
        await asyncio.gather(*access.provisions(found.context).later, return_exceptions=True)
        held = access.provisions(found.context)
        [(_owner, _family, _kind, bound)] = held.purges[sid]
        assert bound == record_a
        await program_login_replaced(found)
        await renew(found, sid)
        assert held.stamps[sid].record not in (None, record_a)
        await gateways.refresh_all(found.kit.session_env, set())
        assert (withdrawals(found, sid), sid in held.withdrawn, held.purges) == (0, False, {})
        assert (await found.stored(sid)).state == "working"

    case(store_dsn, tmp_path, body)


def test_a_purge_during_the_real_delivery_of_a_replacement_login_withdraws_it_over_the_real_store(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2375 at d796df62, finding 3, over the real runner store: the real renewal of a second-program
    session delivers a replacement login B, and while the guest write of B is in flight (the session's lock held)
    another session's renewal purges B. The listener leaves the session to a task of its own, bound to no record;
    once the delivery ended, the task withdraws B. The guest got exactly one withdrawal and holds nothing, the session
    is paused or failed, and nothing is kept, also after the next `refresh_all`."""

    async def body(found: FKit) -> None:
        sid, _record_a = await program_session(found)
        await program_login_replaced(found)
        real = gateways.put
        in_flight, release = asyncio.Event(), asyncio.Event()

        async def held_put(env: Any, session: Any, credential: Any) -> Any:
            if not in_flight.is_set():
                in_flight.set()
                await release.wait()
            return await real(env, session, credential)

        monkeypatch.setattr(gateways, "put", held_put)
        renewal = asyncio.create_task(renew(found, sid))
        await in_flight.wait()
        async with gateways.session_lock(found.context, "renewal-of-another-session"):
            await gateways.on_purge(found.context, ALICE, "openai_subscription")
        release.set()
        await renewal
        await asyncio.gather(*access.provisions(found.context).later, return_exceptions=True)
        held = access.provisions(found.context)
        assert (sid in held.purges, withdrawals(found, sid)) == (False, 1)
        await gateways.refresh_all(found.kit.session_env, set())
        assert (withdrawals(found, sid), await held_holder(found, sid)) == (1, access.HELD_NONE)
        assert await transitioned(found, sid)
        assert (held.purges, held.transitions) == ({}, {})

    case(store_dsn, tmp_path, body)


def test_a_purge_whose_sessions_could_not_be_listed_is_decided_for_every_session_over_the_real_store(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #2375 at c40d6018, finding 1, over the real runner store: the cache purges the owner's own
    subscription while the listing of the live sessions fails once (`gateways.live_sessions`, `records.listed`). The
    purge is kept for every session (`gateways.ANY_SESSION`), and the next `refresh_all` gives it to each session it
    keeps (`_prune_kept`): the session on the owner's login is withdrawn exactly once, the session on an entry of the
    organization's pool keeps its credential, and no obligation is left."""

    async def body(found: FKit) -> None:
        owner = desired().owner_id
        own = await started(found, 1, order(1, "subscription"))
        pooled = await started(found, 2, on_entry("a"))
        once_failing(monkeypatch, session_records, "listed", [RuntimeError("store")])
        await gateways.on_purge(found.context, owner, "claude_subscription")
        held = access.provisions(found.context)
        assert set(held.purges) == {gateways.ANY_SESSION}
        assert f"purge_failed session_id={gateways.ANY_SESSION} error=RuntimeError retry=true" in found.log()
        assert (withdrawals(found, own), withdrawals(found, pooled)) == (0, 0)
        for _run in range(2):
            await gateways.refresh_all(found.kit.session_env, set())
        assert (withdrawals(found, own), await held_holder(found, own)) == (1, access.HELD_NONE)
        assert await transitioned(found, own)
        assert (withdrawals(found, pooled), await held_holder(found, pooled)) == (0, f"entry:{ENTRY_A}")
        assert (await found.stored(pooled)).state == "working"
        assert held.purges == {}

    case(store_dsn, tmp_path, body)


async def deleted_row(found: FKit, sid: str) -> None:
    """The session's row is gone (`runner.session`), as after its end."""
    async with found.env.pool.connection() as conn:
        await conn.execute("DELETE FROM runner.session WHERE id = %s", (sid,))


@pytest.mark.parametrize("gone", ["before", "during"])
def test_an_unfinished_withdrawal_of_a_session_whose_row_is_gone_is_dropped_over_the_real_store(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, gone: str
) -> None:
    """Review 1 of #2375 at c40d6018, finding 1, over the real runner store: a session's guest took the withdrawal of
    a purged subscription, and its pause or failure failed once, so its transition is pending
    (`Provisions.transitions`). Its row is then deleted - before `refresh_all` (`before`: `_prune_kept` drops the
    transition and the purge of a session that ended), or after `refresh_all` listed the sessions (`during`:
    `finish_withdrawal` finds no row under the session's lock and drops it). Either way nothing is recorded for it:
    no pause, no failure, no second withdrawal and no `refresh_failed`."""

    async def body(found: FKit) -> None:
        sid = await started(found, 1, order(1, "subscription"))
        failures: list[Exception] = [RuntimeError("store")]
        once_failing(monkeypatch, pauses, "record", failures)
        once_failing(monkeypatch, gateways, "fail", failures)
        await gateways.on_purge(found.context, desired().owner_id, "claude_subscription")
        held = access.provisions(found.context)
        assert (sid in held.transitions, sid in held.purges, withdrawals(found, sid)) == (True, True, 1)
        if gone == "before":
            await deleted_row(found, sid)
        else:
            real = operator.prune

            async def prune(context: Any, keep: set[str]) -> None:
                await deleted_row(found, sid)  # after both listings of `refresh_all`, before its loop
                await real(context, keep)

            monkeypatch.setattr(operator, "prune", prune)
        await gateways.refresh_all(found.kit.session_env, set())
        assert (held.transitions, held.purges, withdrawals(found, sid)) == ({}, {}, 1)
        assert f"access_withdrawn session_id={sid}" not in found.log()
        assert f"refresh_failed session_id={sid}" not in found.log()
        assert ("failed", access.UNAVAILABLE) not in await found.kit.transitions(sid)
        assert await found.pause_row(sid) is None

    case(store_dsn, tmp_path, body)
