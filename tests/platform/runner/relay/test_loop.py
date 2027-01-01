"""U-RUN-relay (ADR-538 section 3a, steps 2 to 8): the central executor's pass over the hub's list - grants issued,
posted and served only as the hub lists them, ended with the session, the boot key or a newer grant; the credential
of the current order resolved and a failed check reported once per order; what the provider answered reported to
the hub - against the real store."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_guest.gateway_credentials import NO_SUBSCRIPTION
from agent_runner.relay import book as books
from agent_runner.relay import families, grants, loop

SESSION = "01a269d0-0000-7000-8000-000000000001"
SECOND = "01a269d0-0000-7000-8000-000000000002"
DEVICE = "01a269d0-0000-7000-8000-000000000003"
EXECUTOR = "01a269d0-0000-7000-8000-000000000004"
ORG = "01a269d0-0000-7000-8000-000000000007"
OWNER = "01a269d0-0000-7000-8000-000000000006"


def public_text() -> str:
    raw = X25519PrivateKey.generate().public_key().public_bytes_raw()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


KEY, NEW_KEY = public_text(), public_text()
"""Boot keys of two starts of a guest's control process."""
SMALL_ORDER = "A" * 43
"""The all-zero point: nothing can be sealed to it."""
NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
RELAY = "https://relay.example/relay/v1"


@dataclass
class Store:
    dsn: str

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Any]:
        async with await psycopg.AsyncConnection.connect(self.dsn) as conn, conn.transaction():
            yield conn


@dataclass
class Hub:
    refuse: set[str] = field(default_factory=set)
    posted: list[Mapping[str, Any]] = field(default_factory=list)

    async def request(self, method: str, target: str, body: Mapping[str, Any]) -> Any:
        assert (method, target) == ("POST", loop.TARGET)
        self.posted.append(body)
        items = body["items"]
        return {
            "stored": [item["grant_id"] for item in items if item["session_id"] not in self.refuse],
            "refused": [
                {"grant_id": item["grant_id"], "reason": "stale_key"}
                for item in items
                if item["session_id"] in self.refuse
            ],
        }


@dataclass
class Resolver:
    answers: dict[str, families.Secret | str] = field(default_factory=dict)
    asked: list[tuple[str, str]] = field(default_factory=list)
    upstreams: dict[str, str | None] = field(
        default_factory=lambda: {"MODEL_UPSTREAM_ANTHROPIC": "https://a", "MODEL_UPSTREAM_OPENROUTER": "https://o"}
    )

    def upstream(self, injection: families.Injection) -> str | None:
        return self.upstreams.get(injection.upstream)

    async def secret(self, listed: books.Listed, injection: families.Injection) -> families.Secret | str:
        self.asked.append((listed.session_id, injection.credential_kind))
        return self.answers.get(listed.session_id, families.Secret("SECRETMARKER", {"owner_id": OWNER}))


@dataclass
class Rig:
    relay: loop.Relay
    hub: Hub
    resolver: Resolver
    items: list[tuple[str, dict[str, Any]]]
    clock: list[float]


def make(store_dsn: str) -> Rig:
    items: list[tuple[str, dict[str, Any]]] = []
    clock = [0.0]

    async def enqueue(_conn: Any, kind: str, body: Mapping[str, Any]) -> None:
        items.append((kind, dict(body)))

    hub, resolver = Hub(), Resolver()
    relay = loop.Relay(
        executor=EXECUTOR,
        relay_url=RELAY,
        resolver=resolver,
        hub=hub,
        store=Store(store_dsn),
        enqueue=enqueue,
        now=lambda: NOW,
        clock=lambda: clock[0],
    )
    return Rig(relay, hub, resolver, items, clock)


def order(seq: int = 1, kind: str | None = "subscription", **more: Any) -> dict[str, Any]:
    return {"seq": seq, "kind": kind, "wait": None, "cause": {"trigger": "start"}, "source": "own", **more}


def entry(session: str = SESSION, *, key: str = KEY, grant: str | None = None, **over: Any) -> dict[str, Any]:
    return {
        "session_id": session,
        "device_id": DEVICE,
        "org_id": ORG,
        "owner_id": OWNER,
        "boot_key": key,
        "family": "claude",
        "access": order(),
        "grant_id": grant,
        **over,
    }


def desired(*entries: dict[str, Any]) -> dict[str, Any]:
    return {"central": {"functions": ["relay"], "relay": {"sessions": list(entries)}}}


async def live(store_dsn: str) -> list[tuple[str, str, str, bytes]]:
    async with await psycopg.AsyncConnection.connect(store_dsn) as conn:
        return await grants.load(conn)


def test_a_grant_is_issued_posted_and_served_for_a_listed_session(store_dsn: str) -> None:
    rig = make(store_dsn)

    async def main() -> None:
        await rig.relay.run_pass(desired(entry()))
        [posted] = rig.hub.posted
        [item] = posted["items"]
        assert (item["session_id"], item["boot_key"]) == (SESSION, KEY)
        [(grant_id, session, key, _digest)] = await live(store_dsn)
        assert (grant_id, session, key) == (item["grant_id"], SESSION, KEY)
        # the hub stored it in this pass: it is the session's current grant and is served at once
        assert rig.relay.book.sessions() == [SESSION]
        # the next pass with the hub's list naming it issues nothing more
        await rig.relay.run_pass(desired(entry(grant=grant_id)))
        assert len(rig.hub.posted) == 1
        assert rig.resolver.asked == [(SESSION, "claude_subscription")] * 2

    asyncio.run(main())


@pytest.mark.parametrize(
    ("access", "opened", "expected"),
    [
        (order(source="shared", subscription_id=SECOND), None, SECOND),  # the one the order names
        (order(), SESSION, SESSION),  # the owner's own: the one the resolver opened, no matter what a device caches
        (order(), None, None),
        (order(), "no record", None),
        (order(kind="api_key"), SESSION, NO_SUBSCRIPTION),  # no subscription: the answer says so
    ],
)
def test_the_record_the_relay_serves_a_session_from(
    access: dict[str, Any], opened: str | None, expected: str | None
) -> None:
    fields = {"owner_id": OWNER} | ({} if opened is None else {"record_id": opened})
    resolver = Resolver({SESSION: families.Secret("SECRETMARKER", fields)})
    [item] = books.listed(desired(entry(access=access))).values()
    served = asyncio.run(loop.resolve(item, "grant", resolver))
    assert (served.refusal, served.record_id) == (None, expected)
    # the observations keep their key: the record only an order names, never the owner's own
    assert served.subscription_id == access.get("subscription_id")


def test_the_grant_ends_with_the_session_the_key_or_a_newer_grant(store_dsn: str) -> None:
    rig = make(store_dsn)

    async def main() -> None:
        await rig.relay.run_pass(desired(entry()))
        [(first, *_rest)] = await live(store_dsn)
        # the guest's control process started again: a new key, the old grant ends and a new one is issued
        await rig.relay.run_pass(desired(entry(key=NEW_KEY)))
        [(second, _s, key, _d)] = await live(store_dsn)
        assert second != first
        assert key == NEW_KEY
        # the hub's list names it: it stays the session's grant
        await rig.relay.run_pass(desired(entry(key=NEW_KEY, grant=second)))
        assert [row[0] for row in await live(store_dsn)] == [second]
        # the hub lists a grant of this executor it no longer holds (lost): the held one ends, a new one is issued
        await rig.relay.run_pass(desired(entry(key=NEW_KEY, grant="01a269d0-0000-7000-8000-0000000000ff")))
        [(third, *_rest)] = await live(store_dsn)
        assert third not in (first, second)
        assert len(rig.hub.posted) == 3
        assert rig.relay.book.sessions() == [SESSION]
        # the session ended: nothing listed, its grant ends, nothing served
        await rig.relay.run_pass(desired())
        assert await live(store_dsn) == []
        assert rig.relay.book.sessions() == []

    asyncio.run(main())


@pytest.mark.parametrize("state", [None, {}, {"central": {}}, {"central": {"relay": {}}}, {"central": {"relay": "x"}}])
def test_without_the_hubs_list_no_grant_ends_and_none_is_issued(store_dsn: str, state: Any) -> None:
    rig = make(store_dsn)

    async def main() -> None:
        await rig.relay.run_pass(desired(entry()))
        [(grant_id, *_rest)] = await live(store_dsn)
        # the first desired state after a start of the control process, or one without a list for this executor
        await rig.relay.run_pass(state)
        assert [row[0] for row in await live(store_dsn)] == [grant_id]
        assert len(rig.hub.posted) == 1
        assert rig.relay.book.sessions() == [SESSION]
        # the list again: the same grant serves on, nothing is issued
        await rig.relay.run_pass(desired(entry(grant=grant_id)))
        assert [row[0] for row in await live(store_dsn)] == [grant_id]
        assert len(rig.hub.posted) == 1

    asyncio.run(main())


def test_after_a_restart_of_the_executor_the_held_grants_serve_on(store_dsn: str) -> None:
    first = make(store_dsn)

    async def main() -> None:
        await first.relay.run_pass(desired(entry()))
        [(grant_id, *_rest)] = await live(store_dsn)
        # a new daemon on the same store: nothing in memory, the hub lists the grant it holds
        again = make(store_dsn)
        await again.relay.run_pass(desired(entry(grant=grant_id)))
        assert again.hub.posted == []
        assert [row[0] for row in await live(store_dsn)] == [grant_id]
        assert again.relay.book.sessions() == [SESSION]

    asyncio.run(main())


def test_no_token_is_judged_before_a_pass_has_loaded_the_book(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make(store_dsn)

    async def broken(*_args: Any) -> Any:
        raise RuntimeError("store")

    async def main() -> None:
        assert rig.relay.book.find(bytes(32)) == books.NOT_LOADED
        await rig.relay.run_pass({"central": {}})  # no list of the hub yet: the pass succeeds and loads nothing
        assert rig.relay.book.find(bytes(32)) == books.NOT_LOADED
        with monkeypatch.context() as patched:
            patched.setattr(grants, "load", broken)
            with pytest.raises(RuntimeError):
                await rig.relay.run_pass(desired(entry()))
        assert rig.relay.book.find(bytes(32)) == books.NOT_LOADED
        await rig.relay.run_pass(desired(entry()))
        assert rig.relay.book.find(bytes(32)) == books.GRANT_UNKNOWN
        with monkeypatch.context() as patched:  # a later failure leaves what was loaded
            patched.setattr(grants, "load", broken)
            with pytest.raises(RuntimeError):
                await rig.relay.run_pass(desired(entry()))
        assert rig.relay.book.find(bytes(32)) == books.GRANT_UNKNOWN

    asyncio.run(main())


def test_a_session_briefly_out_of_the_list_gets_a_new_grant(store_dsn: str) -> None:
    rig = make(store_dsn)

    async def main() -> None:
        await rig.relay.run_pass(desired(entry()))
        [(first, *_rest)] = await live(store_dsn)
        await rig.relay.run_pass(desired(entry(grant=first)))
        await rig.relay.run_pass(desired())  # out of the list: its grant ends
        assert await live(store_dsn) == []
        # back in the list with the grant the hub still holds for it: never stranded on the ended grant
        await rig.relay.run_pass(desired(entry(grant=first)))
        [(second, *_rest)] = await live(store_dsn)
        assert second != first
        assert len(rig.hub.posted) == 2
        assert rig.relay.book.sessions() == [SESSION]

    asyncio.run(main())


def test_the_memories_keep_only_listed_sessions_and_young_readings(store_dsn: str) -> None:
    rig = make(store_dsn)
    rig.relay.refused = {SESSION: 1, SECOND: 2}
    rig.relay.windows = {"old": -loop.WINDOW_S, "young": 0.0}

    async def main() -> None:
        await rig.relay.run_pass(desired(entry()))

    asyncio.run(main())
    assert rig.relay.refused == {SESSION: 1}
    assert rig.relay.windows == {"young": 0.0}


def test_dropped_reports_are_logged(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(books, "MAX_REPORTS", 2)
    rig = make(store_dsn)
    rig.relay.reports = books.Reports()
    lines: list[str] = []
    rig.relay.log = lines.append
    for at in ("t1", "t2", "t3", "t4", "t5"):
        rig.relay.reports.add(books.Observation(SESSION, 4, {"status": 401}, at))

    async def main() -> None:
        await rig.relay.flush()
        await rig.relay.flush()

    asyncio.run(main())
    assert lines.count("relay.reports_dropped count=3") == 1
    assert [body["at"] for kind, body in rig.items if kind == "access_observation"] == ["t4", "t5"]


def test_a_boot_key_nothing_can_be_sealed_to_gets_no_grant(store_dsn: str) -> None:
    rig = make(store_dsn)
    lines: list[str] = []
    rig.relay.log = lines.append

    async def main() -> None:
        await rig.relay.run_pass(desired(entry(key=SMALL_ORDER), entry(SECOND)))
        assert [item["session_id"] for item in rig.hub.posted[0]["items"]] == [SECOND]

    asyncio.run(main())
    assert f"relay.boot_key_unusable session_id={SESSION}" in lines


def test_a_grant_the_hub_refuses_ends_at_once(store_dsn: str) -> None:
    rig = make(store_dsn)
    rig.hub.refuse.add(SESSION)

    async def main() -> None:
        await rig.relay.run_pass(desired(entry()))
        assert await live(store_dsn) == []
        assert rig.relay.book.sessions() == []

    asyncio.run(main())


def test_a_grant_the_hub_did_not_get_is_issued_again(store_dsn: str) -> None:
    rig = make(store_dsn)

    async def failing(method: str, target: str, body: Mapping[str, Any]) -> Any:
        raise OSError("hub unreachable")

    rig.hub.request = failing  # type: ignore[method-assign]

    async def main() -> None:
        await rig.relay.run_pass(desired(entry()))
        assert await live(store_dsn) == []
        assert rig.relay.book.sessions() == []
        rig.hub.request = Hub.request.__get__(rig.hub)  # type: ignore[method-assign]
        await rig.relay.run_pass(desired(entry()))
        assert len(await live(store_dsn)) == 1
        assert len(rig.hub.posted) == 1

    asyncio.run(main())


def test_a_stored_grant_serves_until_the_list_names_it_and_is_never_issued_twice(store_dsn: str) -> None:
    rig = make(store_dsn)

    async def main() -> None:
        await rig.relay.run_pass(desired(entry()))
        [(grant_id, *_rest)] = await live(store_dsn)
        # the desired state with it has not come yet: the hub stored it, so it serves on and nothing is issued
        await rig.relay.run_pass(desired(entry()))
        assert len(rig.hub.posted) == 1
        assert rig.relay.book.sessions() == [SESSION]
        assert rig.relay.pending == {SESSION: grant_id}
        # the list names it: it is no longer pending
        await rig.relay.run_pass(desired(entry(grant=grant_id)))
        assert rig.relay.pending == {}
        assert [row[0] for row in await live(store_dsn)] == [grant_id]

    asyncio.run(main())


@pytest.mark.parametrize(
    ("access", "resolver_answer", "refusal", "reported"),
    [
        (None, None, books.NO_ACCESS, False),
        (order(2, None), None, books.NO_ACCESS, False),
        (order(3, "platform"), None, loop.ORDER_INVALID, True),
        (order(4), "sealed_use", "sealed_use", True),
    ],
)
def test_a_session_whose_order_gives_no_credential_is_served_nothing(
    store_dsn: str, access: Any, resolver_answer: str | None, refusal: str, reported: bool
) -> None:
    rig = make(store_dsn)
    if resolver_answer is not None:
        rig.resolver.answers[SESSION] = resolver_answer

    async def main() -> None:
        await rig.relay.run_pass(desired(entry(access=access)))
        [grant_id] = [item["grant_id"] for item in rig.hub.posted[0]["items"]]
        await rig.relay.run_pass(desired(entry(access=access, grant=grant_id)))
        found = rig.relay.book.find(bytes(32))
        assert found == books.GRANT_UNKNOWN  # another token
        refusals = [body for kind, body in rig.items if kind == "access_refused"]
        assert refusals == ([{"session_id": SESSION, "seq": access["seq"], "reason": refusal}] if reported else [])

    asyncio.run(main())


def test_an_unset_upstream_serves_nothing_and_reports_nothing(store_dsn: str) -> None:
    rig = make(store_dsn)
    rig.resolver.upstreams = {}

    async def main() -> None:
        await rig.relay.run_pass(desired(entry()))
        assert [kind for kind, _ in rig.items] == []

    asyncio.run(main())


def test_the_owner_of_a_shared_record_names_the_reading(store_dsn: str) -> None:
    rig = make(store_dsn)
    other = "01a269d0-0000-7000-8000-000000000009"
    rig.resolver.answers[SESSION] = families.Secret("SECRETMARKER", {"owner_id": other})

    async def main() -> None:
        listed = books.listed(
            desired(entry(access=order(5, source="shared", subscription_id="01a269d0-0000-7000-8000-00000000000a")))
        )
        found = await loop.resolve(listed[SESSION], "g", rig.resolver)
        assert (found.owner_id, found.subscription_id, found.seq) == (other, "01a269d0-0000-7000-8000-00000000000a", 5)

    asyncio.run(main())


def test_what_the_provider_answered_goes_to_the_hub(store_dsn: str) -> None:
    rig = make(store_dsn)
    window = {"window": "five_hour", "used_percent": 100.0, "resets_at": None, "severity": None}

    async def main() -> None:
        reports = rig.relay.reports
        reports.add(
            books.Observation(
                SESSION, 4, {"status": 429, "retry_after": 30}, "t1", (window,), OWNER, None, "subscription"
            )
        )
        reports.add(books.Observation(SESSION, 4, {"status": 200}, "t2", (window,), OWNER, None, "subscription"))
        reports.add(books.Observation(SESSION, None, {"status": 401}, "t3"))
        reports.add(books.Observation(SESSION, 4, {"status": 200}, "t4", (window,), OWNER, "sub-1", "subscription"))
        reports.add(books.Observation(SESSION, 4, {"status": 200}, "t5", (window,), OWNER, None, "api_key"))
        await rig.relay.flush()
        assert rig.items == [
            ("access_observation", {"session_id": SESSION, "seq": 4, "at": "t1", "status": "429", "retry_after": 30}),
            ("quota", {"owner_id": OWNER, "windows": [window], "fetched_at": "t1"}),
            ("quota", {"owner_id": OWNER, "windows": [window], "fetched_at": "t4", "subscription_id": "sub-1"}),
        ]
        # one reading per access per minute
        rig.clock[0] = loop.WINDOW_S
        reports.add(books.Observation(SESSION, 4, {"status": 200}, "t6", (window,), OWNER, None, "subscription"))
        await rig.relay.flush()
        assert rig.items[-1] == ("quota", {"owner_id": OWNER, "windows": [window], "fetched_at": "t6"})
        await rig.relay.flush()  # nothing waits: nothing is written
        assert len(rig.items) == 4

    asyncio.run(main())


def test_a_reading_names_the_record_whose_token_was_sent_only_towards_a_hub_that_takes_it(store_dsn: str) -> None:
    """A late reading of a login that was replaced is one of its own: it holds back none of the login in its place."""
    rig = make(store_dsn)
    window = {"window": "five_hour", "used_percent": 100.0, "resets_at": None, "severity": None}
    record = "01a269d0-0000-7000-8000-00000000000a"
    former, stored = ({"header": {"id": record, "version": 1}, "sig": sig, "ct": "c"} for sig in ("former", "stored"))

    def read(at: str, copy: dict[str, Any]) -> None:
        rig.relay.reports.add(
            books.Observation(SESSION, None, {"status": 200}, at, (window,), OWNER, None, "subscription", copy)
        )

    async def main() -> None:
        for at, copy in (("t1", former), ("t2", former), ("t3", stored), ("t4", stored)):
            read(at, copy)
        await rig.relay.run_pass({**desired(), "subscriptions": {"read_copies": True}})
        item = {"owner_id": OWNER, "windows": [window]}
        assert rig.items == [
            ("quota", {**item, "fetched_at": "t1", "read_copy": {"id": record, "sig": "former"}}),
            ("quota", {**item, "fetched_at": "t3", "read_copy": {"id": record, "sig": "stored"}}),
        ]
        rig.clock[0] = loop.WINDOW_S
        read("t5", stored)
        await rig.relay.run_pass(desired())  # an older hub
        assert rig.items[2:] == [("quota", {**item, "fetched_at": "t5"})]
        rig.clock[0] = 2 * loop.WINDOW_S
        read("t6", stored)
        rig.relay.newest = lambda: {**desired(), "subscriptions": {"read_copies": True}}
        await rig.relay.run_pass(desired())  # the hub was updated while the pass waited for it
        assert rig.items[3:] == [("quota", {**item, "fetched_at": "t6", "read_copy": {"id": record, "sig": "stored"}})]

    asyncio.run(main())


def test_the_list_out_of_form_is_read_item_by_item() -> None:
    good = entry()
    items: list[Any] = [
        good,
        "x",
        {**good, "session_id": "nope"},
        {**good, "boot_key": "short"},
        {**good, "family": "unknown"},
        {**good, "access": "x"},
        {**good, "grant_id": "nope"},
    ]
    assert list(books.listed(desired(*items))) == [SESSION]
    for value in (None, {}, {"central": "x"}, {"central": {"relay": "x"}}, {"central": {"relay": {"sessions": "x"}}}):
        assert books.listed(value) == {}
    found = books.listed(desired({**good, "access": {"seq": True, "kind": 3}}))[SESSION]
    assert (found.seq, found.kind) == (None, None)
