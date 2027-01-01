"""ADR-2970: the grants of placed test runs at the central executor - issued once per attempt and sealed to the run's
key, beside the grants of the sessions and never touching them; ended with the run, its age or the hub's refusal; the
limits of a run (its models, its tokens, its requests at once) and what it used, at the relay's HTTP side and in the
outbox - against the real store and a provider double on loopback."""

from __future__ import annotations

import asyncio
import http.client
import json
import socket
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from agent_guest import gateway as guest_gateway
from agent_runner.crypto import hpke
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.model.catalog import load_catalog
from agent_runner.relay import book as books
from agent_runner.relay import families, grants, loop, runs, server

from .test_loop import EXECUTOR, KEY, NOW, ORG, OWNER, RELAY, SESSION, SMALL_ORDER, Resolver, Store, desired, entry
from .test_loop import Hub as SessionHub
from .test_loop import live as session_grants
from .test_loop import order as access_order
from .test_server import MESSAGES, SECRET, Provider, Rig, json_answer, provider, reports_of, rig, served, stream_answer

__all__ = ["provider", "rig"]

PLACEMENT = "01a269d0-0000-7000-8000-000000000011"
OTHER = "01a269d0-0000-7000-8000-000000000012"
MODEL, SECOND_MODEL = "model-a", "model-b"
VM = X25519PrivateKey.generate()
RUN_KEY = b64u_encode(VM.public_key().public_bytes_raw())
ACCESS = runs.Access("subscription", "own")


def run_entry(placement: str = PLACEMENT, *, key: str = RUN_KEY, **over: Any) -> dict[str, Any]:
    return {
        "placement_id": placement,
        "run_key": key,
        "session_id": SESSION,
        "org_id": ORG,
        "owner_id": OWNER,
        "family": "claude",
        "access": access_order(),
        "model": {"models": [MODEL, SECOND_MODEL], "max_tokens": 100},
        "grant_id": None,
        **over,
    }


def listing(*entries: dict[str, Any], sessions: tuple[dict[str, Any], ...] = ()) -> dict[str, Any]:
    found = desired(*sessions)
    found["central"]["relay"]["runs"] = list(entries)
    return found


@dataclass
class Hub:
    """The hub's two grant routes; `away` raises, `refuse` stores nothing, `answer` replaces the answer for runs."""

    sessions: SessionHub = field(default_factory=SessionHub)
    posted: list[Mapping[str, Any]] = field(default_factory=list)
    away: bool = False
    refuse: bool = False
    answer: Any = None

    async def request(self, method: str, target: str, body: Mapping[str, Any]) -> Any:
        if target == loop.TARGET:
            return await self.sessions.request(method, target, body)
        assert (method, target) == ("POST", runs.TARGET)
        if self.away:
            raise ConnectionError("away")
        self.posted.append(body)
        if self.answer is not None:
            return self.answer
        return {"stored": [] if self.refuse else [item["grant_id"] for item in body["items"]], "refused": []}


@dataclass
class Scene:
    relay: loop.Relay
    placed: runs.Runs
    hub: Hub
    now: list[datetime]
    items: list[tuple[str, dict[str, Any]]]
    lines: list[str]

    def used(self) -> list[dict[str, Any]]:
        return [body for kind, body in self.items if kind == "run_usage"]


def scene(store_dsn: str) -> Scene:
    items: list[tuple[str, dict[str, Any]]] = []
    lines: list[str] = []
    now, hub, store = [NOW], Hub(), Store(store_dsn)

    async def enqueue(_conn: Any, kind: str, body: Mapping[str, Any]) -> None:
        items.append((kind, dict(body)))

    placed = runs.Runs(
        executor=EXECUTOR,
        relay_url=RELAY,
        hub=hub,
        store=store,
        enqueue=enqueue,
        cost=lambda _model, counts: 2 * counts["output_tokens"],
        log=lines.append,
    )
    relay = loop.Relay(
        executor=EXECUTOR,
        relay_url=RELAY,
        resolver=Resolver(),
        hub=hub,
        store=store,
        enqueue=enqueue,
        now=lambda: now[0],
        log=lines.append,
        runs=placed,
    )
    placed.newest = relay.state
    return Scene(relay, placed, hub, now, items, lines)


async def rows(store_dsn: str) -> list[tuple[str, int, bool]]:
    async with await psycopg.AsyncConnection.connect(store_dsn) as conn:
        cursor = await conn.execute(
            "SELECT placement_id::text, used_tokens, ended_at IS NOT NULL FROM runner.run_grant ORDER BY 1"
        )
        return [(row[0], int(row[1]), bool(row[2])) for row in await cursor.fetchall()]


def token_of(item: Mapping[str, Any]) -> str:
    """The bearer token, opened as the run's VM opens it."""
    plain = hpke.open_(VM, runs.info(str(item["placement_id"])), b64u_decode(item["sealed"]))
    return str(json.loads(plain)["token"])


def usage(tokens: int = 10, requests: int = 1) -> runs.Used:
    counts = dict.fromkeys(runs.COUNTS, 0) | {"output_tokens": tokens}
    return runs.Used(requests, counts, 0.5, grants.time_text(NOW))


# -- the list ----------------------------------------------------------------------------------------------------------


def test_the_hubs_list_is_read_item_by_item() -> None:
    good = run_entry()
    [found] = runs.listed(listing(good)).values()
    assert (found.placement_id, found.run_key, found.models, found.max_tokens) == (
        PLACEMENT,
        RUN_KEY,
        (MODEL, SECOND_MODEL),
        100,
    )
    assert (found.session.session_id, found.session.kind) == (SESSION, "subscription")
    assert list(runs.listed(listing(run_entry(access=None, grant_id=OTHER)))) == [PLACEMENT]
    bad: list[Any] = [
        "x",
        run_entry(placement="x"),
        run_entry(key="short"),
        run_entry(session_id=None),
        run_entry(family="none"),
        run_entry(family=7),
        run_entry(family="openai"),  # another wire
        run_entry(access="x"),
        run_entry(grant_id="x"),
        run_entry(model=None),
        run_entry(model={"models": MODEL, "max_tokens": 1}),
        run_entry(model={"models": [], "max_tokens": 1}),
        run_entry(model={"models": ["a b"], "max_tokens": 1}),
        run_entry(model={"models": [MODEL], "max_tokens": 0}),
        run_entry(model={"models": [MODEL], "max_tokens": True}),
        run_entry(model={"models": [MODEL], "max_tokens": runs.MAX_TOKENS + 1}),
    ]
    assert runs.listed(listing(*bad)) == {}
    for state in (None, {}, {"central": None}, {"central": {"relay": None}}, desired()):
        assert runs.listed(state) == {}


@pytest.mark.parametrize(
    ("access", "origin"),
    [
        (None, "operator"),
        ({"kind": "platform", "source": "own"}, "platform"),
        ({"kind": "api_key", "source": "own"}, "own"),
        ({"kind": "subscription", "source": "org"}, "operator"),
    ],
)
def test_the_origin_of_an_access(access: Any, origin: str) -> None:
    assert runs.origin_of(access) == origin


@pytest.mark.parametrize(("own", "origin"), [(True, "own"), (False, "operator")])
def test_a_run_on_a_further_subscription_names_whose_use_it_is(store_dsn: str, own: bool, origin: str) -> None:
    """ADR-1882, "Built: the own sessions as a use": a run on a further record its session's owner uses for the own
    sessions is that person's own use, which nobody pays for; on every other one it is the organization's."""
    made = scene(store_dsn)
    ordered = access_order(source="shared", subscription_id="01a269d0-0000-7000-8000-0000000000a1")
    resolver: Any = made.relay.resolver
    resolver.answers[SESSION] = families.Secret("SECRETMARKER", {"owner_id": OWNER}, own=own)

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry(access=ordered)))
        [found] = made.relay.book._served.values()
        assert found.run_access == runs.Access("subscription", origin, "01a269d0-0000-7000-8000-0000000000a1")
        meter = made.placed.meters[PLACEMENT]
        assert meter.begin(MODEL, NOW) is None
        meter.finish(MODEL, found.run_access, usage())
        await made.relay.flush()
        [item] = made.used()
        assert item["access_origin"] == origin

    asyncio.run(main())


@pytest.mark.parametrize("takes", [True, False], ids=["hub", "older-hub"])
@pytest.mark.parametrize("source", ["own", "shared"])
def test_the_hub_learns_which_subscription_served_a_run(store_dsn: str, takes: bool, source: str) -> None:
    """Review 2 of #3329: what a run used counts for the subscription whose login was sent, also for the owner's own
    one, which the order does not name. An older hub refuses the field, and the platform key is no subscription."""
    made = scene(store_dsn)
    record = "01a269d0-0000-7000-8000-0000000000a1"
    named: dict[str, Any] = {} if source == "own" else {"subscription_id": record}
    ordered = access_order(source=source, **named)
    resolver: Any = made.relay.resolver
    resolver.answers[SESSION] = families.Secret("SECRETMARKER", {"owner_id": OWNER, "record_id": record})

    async def main() -> None:
        for access in (ordered, access_order(kind="platform", source="platform")):
            state = listing(run_entry(access=access))
            state["subscriptions"] = {"run_usage_records": True} if takes else {}
            await made.relay.run_pass(state)
            [found] = made.relay.book._served.values()
            assert found.record_id is None  # the run itself is never told
            assert found.run_access is not None
            meter = made.placed.meters[PLACEMENT]
            assert meter.begin(MODEL, NOW) is None
            meter.finish(MODEL, found.run_access, usage())
        await made.relay.flush()
        assert [item.get("subscription_id") for item in made.used()] == [record if takes else None, None]
        assert ["subscription_id" in item for item in made.used()] == [takes, False]

    asyncio.run(main())


@pytest.mark.parametrize("takes", [True, False], ids=["newer-hub", "older-hub"])
def test_the_hub_of_the_moment_decides_whether_the_record_is_named(store_dsn: str, takes: bool) -> None:
    """Reviews 2 of #4450 and #4453: the hub changed between the pass that resolved the access, or that is under way,
    and the item. A newer one learns the record of what was used before it, an older one gets no field it refuses."""
    made = scene(store_dsn)
    record = "01a269d0-0000-7000-8000-0000000000a1"
    resolver: Any = made.relay.resolver
    resolver.answers[SESSION] = families.Secret("SECRETMARKER", {"owner_id": OWNER, "record_id": record})

    def state(named: bool) -> dict[str, Any]:
        found = listing(run_entry(access=access_order(source="shared", subscription_id=record)))
        return {**found, "subscriptions": {"run_usage_records": True} if named else {}}

    async def main() -> None:
        await made.relay.run_pass(state(not takes))
        [found] = made.relay.book._served.values()
        assert found.run_access is not None
        meter = made.placed.meters[PLACEMENT]
        assert meter.begin(MODEL, NOW) is None
        meter.finish(MODEL, found.run_access, usage())
        made.relay.newest = lambda: state(takes)
        await made.relay.run_pass(state(not takes))  # it began before the change
        [item] = made.used()
        assert item.get("subscription_id", "none") == (record if takes else "none")

    asyncio.run(main())


# -- the grant ---------------------------------------------------------------------------------------------------------


def test_a_run_is_told_no_record_and_its_session_is(store_dsn: str) -> None:
    """Review 1 of #3329: the program of a placed run calls the relay without a gateway that would keep the header
    back, so its entry names no subscription record, unlike the one of a session on the same access."""
    made = scene(store_dsn)
    record = "01a269d0-0000-7000-8000-0000000000a1"
    ordered = access_order(source="shared", subscription_id=record)

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry(access=ordered), sessions=(entry(access=ordered),)))
        found = made.relay.book._served
        assert {key: item.record_id for key, item in found.items()} == {SESSION: record, runs.KEY + PLACEMENT: None}

    asyncio.run(main())


def test_a_run_gets_one_grant_beside_the_untouched_grant_of_its_session(store_dsn: str) -> None:
    made = scene(store_dsn)

    async def main() -> None:
        await made.relay.run_pass(listing(sessions=(entry(),)))
        [(session_grant, *_rest)] = await session_grants(store_dsn)
        state = listing(run_entry(), sessions=(entry(grant=session_grant),))
        await made.relay.run_pass(state)
        [body] = made.hub.posted
        [item] = body["items"]
        assert set(item) == {"placement_id", "grant_id", "run_key", "sealed"}
        assert (item["placement_id"], item["run_key"]) == (PLACEMENT, RUN_KEY)
        # both are served, each under its own token and key
        assert sorted(made.relay.book.sessions()) == [SESSION, runs.KEY + PLACEMENT]
        found = made.relay.book.find(b64u_decode(token_of(item)))
        assert isinstance(found, books.Served)
        assert (found.session_id, found.seq, found.run_access) == (SESSION, None, ACCESS)
        assert found.run is made.placed.meters[PLACEMENT]
        assert found.record_id is None
        # the next pass issues nothing more, also while the hub's list does not name the grant yet
        await made.relay.run_pass(state)
        await made.relay.run_pass(listing(run_entry(grant_id=item["grant_id"]), sessions=(entry(grant=session_grant),)))
        assert len(made.hub.posted) == 1
        assert len(made.hub.sessions.posted) == 1
        # the run ended: its token is refused, the session's grant serves on
        await made.relay.run_pass(listing(sessions=(entry(grant=session_grant),)))
        assert made.relay.book.find(b64u_decode(token_of(item))) == books.GRANT_UNKNOWN
        assert [row[0] for row in await session_grants(store_dsn)] == [session_grant]
        assert made.relay.book.sessions() == [SESSION]
        assert made.placed.meters == {}
        # listed again it gets no second grant
        await made.relay.run_pass(state)
        assert len(made.hub.posted) == 1
        assert await rows(store_dsn) == [(PLACEMENT, 100, True)]
        text = "\n".join(made.lines) + json.dumps([dict(entry) for entry in made.hub.posted])
        assert token_of(item) not in text

    asyncio.run(main())


def test_only_the_runs_key_opens_its_grant() -> None:
    [run] = runs.listed(listing(run_entry())).values()
    issued = runs.issue(run, executor=EXECUTOR, relay=RELAY, now=NOW)
    sealed = b64u_decode(issued.sealed)
    document = json.loads(hpke.open_(VM, runs.info(PLACEMENT), sealed))
    assert grants.digest(b64u_decode(document["token"])) == issued.token_digest
    assert document["relay"] == RELAY
    for key, info in (
        (X25519PrivateKey.generate(), runs.info(PLACEMENT)),  # the runner that carries it, the hub, anyone else
        (VM, runs.info(OTHER)),
        (VM, grants.P + b"relay-grant\0" + PLACEMENT.encode()),
    ):
        with pytest.raises(CryptoError):
            hpke.open_(key, info, sealed)
    assert document["token"] not in repr(issued)
    assert document["token"] not in json.dumps(issued.item())


def test_a_grant_ends_with_its_age_and_with_another_key(store_dsn: str) -> None:
    made = scene(store_dsn)

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry(), run_entry(OTHER)))
        made.now[0] = NOW + runs.LIFETIME - timedelta(seconds=1)
        await made.relay.run_pass(listing(run_entry(), run_entry(OTHER, key=KEY)))
        assert await rows(store_dsn) == [(PLACEMENT, 100, False), (OTHER, 100, True)]
        made.now[0] = NOW + runs.LIFETIME
        await made.relay.run_pass(listing(run_entry()))
        assert await rows(store_dsn) == [(PLACEMENT, 100, True), (OTHER, 100, True)]
        assert made.relay.book.sessions() == []

    asyncio.run(main())


def test_a_grant_the_hub_did_not_answer_is_posted_again_and_a_refused_one_ends(store_dsn: str) -> None:
    made = scene(store_dsn)

    async def main() -> None:
        made.hub.away = True
        await made.relay.run_pass(listing(run_entry()))
        assert made.hub.posted == []
        made.hub.away, made.hub.refuse = False, True
        await made.relay.run_pass(listing(run_entry()))
        assert len(made.hub.posted) == 1
        # reserved in the first pass: the hub may have stored the grant without an answer, so it was served already
        assert await rows(store_dsn) == [(PLACEMENT, 100, True)]
        assert made.relay.book.sessions() == []
        made.hub.answer = "x"  # no answer in form stores nothing
        await made.relay.run_pass(listing(run_entry(OTHER)))
        assert (OTHER, 0, True) in await rows(store_dsn)

    asyncio.run(main())


def test_a_run_that_ended_while_its_grant_waited_is_not_posted(store_dsn: str) -> None:
    made = scene(store_dsn)

    async def main() -> None:
        made.hub.away = True
        await made.relay.run_pass(listing(run_entry()))
        made.hub.away = False
        await made.relay.run_pass(listing())
        assert (made.hub.posted, made.placed.unposted) == ([], {})

    asyncio.run(main())


def test_a_key_nothing_can_be_sealed_to_costs_only_its_run(store_dsn: str) -> None:
    made = scene(store_dsn)

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry(key=SMALL_ORDER), run_entry(OTHER)))
        assert [row[0] for row in await rows(store_dsn)] == [OTHER]
        assert any("run_key_unusable" in line for line in made.lines)
        # a run another executor's grant already serves gets none here
        third = PLACEMENT[:-2] + "13"
        await made.relay.run_pass(listing(run_entry(OTHER), run_entry(third, grant_id=SESSION)))
        assert [row[0] for row in await rows(store_dsn)] == [OTHER]

    asyncio.run(main())


def test_a_failure_of_the_runs_holds_no_session_back(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    made = scene(store_dsn)

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry()))

        async def broken(*_args: Any) -> Any:
            raise RuntimeError("runs")

        monkeypatch.setattr(made.placed, "run_pass", broken)
        await made.relay.run_pass(listing(run_entry(), sessions=(entry(),)))
        assert sorted(made.relay.book.sessions()) == [SESSION, runs.KEY + PLACEMENT]
        assert "relay.runs_failed error=RuntimeError" in made.lines

    asyncio.run(main())


def test_a_run_is_not_judged_before_its_grants_were_read(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """A restarted executor whose part for the runs fails serves its sessions, and a run's token, which its store
    knows, is no unknown grant: it is not judged until the runs were read. The same holds after `unload`."""
    made = scene(store_dsn)

    async def main() -> None:
        state = listing(run_entry(), sessions=(entry(),))
        await made.relay.run_pass(state)
        [body] = made.hub.posted
        token = b64u_decode(token_of(body["items"][0]))
        [(session_grant, *_rest)] = await session_grants(store_dsn)
        state = listing(run_entry(), sessions=(entry(grant=session_grant),))
        again = scene(store_dsn)
        assert again.relay.book.find(token) == books.NOT_LOADED

        async def broken(*_args: Any) -> Any:
            raise RuntimeError("runs")

        for _ in range(2):  # the start, and a certificate that came back
            with monkeypatch.context() as patched:
                patched.setattr(again.placed, "run_pass", broken)
                await again.relay.run_pass(state)
                assert again.relay.book.sessions() == [SESSION]
                assert again.relay.book.find(token) == books.NOT_LOADED
            await again.relay.run_pass(state)
            assert isinstance(again.relay.book.find(token), books.Served)
            assert again.relay.book.find(bytes(32)) == books.GRANT_UNKNOWN
            again.relay.unload()
            assert (again.relay.book.sessions(), again.relay.book.find(token)) == ([], books.NOT_LOADED)

    asyncio.run(main())


@pytest.mark.parametrize("failing", ["runs", "sessions"])
def test_a_failed_pass_keeps_nothing_the_hub_withdrew(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """Whatever fails, a run that is no longer listed or has another key is refused at once, one whose access changed
    is served nothing until the new access is resolved, and the others go on as the last pass left them."""
    made = scene(store_dsn)
    same, changed, rekeyed, gone = (PLACEMENT[:-2] + str(number) for number in (11, 12, 13, 14))

    async def main() -> None:
        await made.relay.run_pass(
            listing(*(run_entry(each) for each in (same, changed, rekeyed, gone)), sessions=(entry(),))
        )
        [body] = made.hub.posted
        tokens = {item["placement_id"]: b64u_decode(token_of(item)) for item in body["items"]}
        before = made.relay.book.find(tokens[same])

        async def broken(*_args: Any) -> Any:
            raise RuntimeError("store")

        if failing == "runs":
            monkeypatch.setattr(made.placed, "run_pass", broken)
        else:
            monkeypatch.setattr(grants, "load", broken)
        later = listing(
            run_entry(same, access=access_order(seq=2)),
            run_entry(changed, access=access_order(seq=2, kind="platform")),
            run_entry(rekeyed, key=KEY),
            sessions=(entry(),),
        )
        for _ in range(2):  # a second failure changes nothing more
            if failing == "runs":
                await made.relay.run_pass(later)
            else:
                with pytest.raises(RuntimeError):
                    await made.relay.run_pass(later)
            assert made.relay.book.find(tokens[same]) is before
            paused = made.relay.book.find(tokens[changed])
            assert isinstance(paused, books.Served)
            assert (paused.secret, paused.injection, paused.upstream) == (None, None, None)
            assert paused.refusal == books.NO_ACCESS
            for each in (rekeyed, gone):
                assert made.relay.book.find(tokens[each]) == books.GRANT_UNKNOWN
            assert SESSION in made.relay.book.sessions()
        monkeypatch.undo()
        await made.relay.run_pass(later)
        served_again = made.relay.book.find(tokens[changed])
        assert isinstance(served_again, books.Served)
        assert (served_again.kind, served_again.run_access) == ("platform", runs.Access("platform", "platform"))

    asyncio.run(main())


@pytest.mark.parametrize("failing", ["runs", "sessions", "restart"])
def test_a_run_listed_again_after_a_failed_pass_gets_nothing_back(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """The pass that saw the run gone could not end its grant in the store; the next list names the run again. Also
    when that failed pass was the first one of a restarted executor, which knows the grant from the store only."""
    made = scene(store_dsn)

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry(), run_entry(OTHER)))
        [body] = made.hub.posted
        tokens = {item["placement_id"]: b64u_decode(token_of(item)) for item in body["items"]}
        found = made
        if failing == "restart":
            await made.relay.close()
            found = scene(store_dsn)

        async def broken(*_args: Any) -> Any:
            raise RuntimeError("store")

        monkeypatch.setattr(runs, "WITHDRAW", "UPDATE runner.none SET ended_at = %s, a = %s, b = %s", raising=False)
        if failing == "runs":
            monkeypatch.setattr(found.placed, "_settle", broken)
            await found.relay.run_pass(listing(run_entry(OTHER)))
        else:
            monkeypatch.setattr(grants, "load", broken)
            with pytest.raises(RuntimeError):
                await found.relay.run_pass(listing(run_entry(OTHER)))
        assert any("run_withdrawal_unwritten" in line for line in found.lines)
        monkeypatch.undo()
        for _ in range(2):
            await found.relay.run_pass(listing(run_entry(), run_entry(OTHER)))
            assert found.relay.book.find(tokens[PLACEMENT]) == books.GRANT_UNKNOWN
            assert isinstance(found.relay.book.find(tokens[OTHER]), books.Served)
        assert [(row[0], row[2]) for row in await rows(store_dsn)] == [(PLACEMENT, True), (OTHER, False)]

    asyncio.run(main())


@pytest.mark.parametrize("again", [run_entry(), run_entry(key=KEY)], ids=["gone", "another-key"])
def test_a_withdrawal_holds_over_a_restart_before_a_settled_pass(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch, again: dict[str, Any]
) -> None:
    """The pass that saw the withdrawal failed at its first step and the executor crashed; the next one knows only the
    store, and the hub lists the run again as it was."""
    made = scene(store_dsn)
    rekeyed = again["run_key"] == KEY

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry(), run_entry(OTHER)))
        [body] = made.hub.posted
        tokens = {item["placement_id"]: b64u_decode(token_of(item)) for item in body["items"]}

        async def broken(*_args: Any) -> Any:
            raise RuntimeError("store")

        monkeypatch.setattr(grants, "load", broken)
        with pytest.raises(RuntimeError):
            await made.relay.run_pass(listing(run_entry(OTHER), *([again] if rekeyed else [])))
        monkeypatch.undo()
        after = scene(store_dsn)
        await after.relay.run_pass(listing(run_entry(), run_entry(OTHER)))
        assert after.relay.book.find(tokens[PLACEMENT]) == books.GRANT_UNKNOWN
        assert isinstance(after.relay.book.find(tokens[OTHER]), books.Served)
        assert after.hub.posted == []
        assert [(row[0], row[2]) for row in await rows(store_dsn)] == [(PLACEMENT, True), (OTHER, False)]

    asyncio.run(main())


# -- the limits and the usage ------------------------------------------------------------------------------------------


def unpriced(_model: str, _counts: Mapping[str, int]) -> int:
    return 0


def meter(max_tokens: int = 100, used: int = 0) -> runs.Meter:
    return runs.Meter((MODEL, SECOND_MODEL), max_tokens, used=used, until=NOW + runs.LIFETIME, cost=unpriced)


def test_a_meter_lets_only_what_the_run_asked_for_through() -> None:
    found = meter()
    assert found.begin("model-c", NOW) == runs.NOT_LISTED
    assert found.begin(MODEL, NOW + runs.LIFETIME) == books.GRANT_ENDED
    for _ in range(runs.PARALLEL):
        assert found.begin(MODEL, NOW) is None
    assert found.begin(MODEL, NOW) == runs.BUSY
    found.finish(MODEL, ACCESS, None)  # a request that never reached the provider costs nothing
    assert (found.used, found.idle) == (0, False)
    assert found.begin(SECOND_MODEL, NOW) is None
    found.finish(SECOND_MODEL, ACCESS, usage(99))
    assert found.begin(MODEL, NOW) is None  # 99 of 100: one more request may go and pass the limit
    found.finish(MODEL, ACCESS, usage(50))
    assert (found.used, found.begin(MODEL, NOW)) == (149, runs.USED_UP)
    assert meter(used=100).begin(MODEL, NOW) == runs.USED_UP


def test_an_answer_that_cannot_be_read_uses_up_the_limit() -> None:
    found = meter()
    assert found.begin(MODEL, NOW) is None
    found.finish(MODEL, ACCESS, usage(1), unread=True)
    assert found.begin(MODEL, NOW) == runs.USED_UP


def test_the_usage_goes_out_once_with_the_count_and_waits_when_it_cannot(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = scene(store_dsn)

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry()))
        found = made.placed.meters[PLACEMENT]
        platform = runs.Access("platform", "platform")
        for model, access in ((MODEL, ACCESS), (MODEL, ACCESS), (MODEL, platform)):
            assert found.begin(model, NOW) is None
            found.finish(model, access, usage())
        real = made.placed.enqueue

        async def broken(*_args: Any) -> None:
            raise RuntimeError("outbox")

        made.placed.enqueue = broken
        await made.relay.flush()
        assert made.used() == []
        assert any("run_usage_unwritten" in line for line in made.lines)

        async def cancelled(*_args: Any) -> None:
            raise asyncio.CancelledError

        made.placed.enqueue = cancelled
        with pytest.raises(asyncio.CancelledError):
            await made.placed.flush()
        made.placed.enqueue = real
        await made.relay.flush()
        await made.relay.flush()
        own, paid = made.used()
        assert own == {
            "placement_id": PLACEMENT,
            "model": MODEL,
            "delta": {
                "requests": 2,
                "input_tokens": 0,
                "output_tokens": 20,
                "cache_read_tokens": 0,
                "cache_write_tokens": 0,
                "thinking_tokens": 0,
                "cost_micro_usd": 40,
            },
            "cost_basis": "subscription_equivalent",
            "access_origin": "own",
            "at": grants.time_text(NOW),
        }
        assert (paid["cost_basis"], paid["delta"]["cost_micro_usd"]) == ("provider", 500_000)
        # an executor that stopped in order counts on from there and refuses once the limit is reached
        assert await rows(store_dsn) == [(PLACEMENT, 100, False)]
        await made.relay.close()
        assert await rows(store_dsn) == [(PLACEMENT, 30, False)]
        again = scene(store_dsn)
        await again.relay.run_pass(listing(run_entry(model={"models": [MODEL], "max_tokens": 30})))
        assert again.placed.meters[PLACEMENT].begin(MODEL, NOW) == runs.USED_UP
        assert again.hub.posted == []

    asyncio.run(main())


def test_each_request_is_priced_before_it_is_summed(store_dsn: str) -> None:
    """A model whose price rises above 272,000 input tokens of one request (8 and 16 USD per million): two requests of
    150,000 stay below it although their sum is above, and a flush that is repeated keeps the prices it had."""
    made = scene(store_dsn)
    model = "gpt-6.3-astra"
    made.placed.cost = load_catalog(None).list_cost_micro_usd

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry(model={"models": [model], "max_tokens": 10_000_000})))
        found = made.placed.meters[PLACEMENT]

        def request(tokens: int) -> None:
            counts = dict.fromkeys(runs.COUNTS, 0) | {"input_tokens": tokens}
            assert found.begin(model, NOW) is None
            found.finish(model, ACCESS, runs.Used(1, counts, 0.0, grants.time_text(NOW)))

        def written() -> list[tuple[int, int, int]]:
            deltas = [body["delta"] for body in made.used()]
            return [(delta["requests"], delta["input_tokens"], delta["cost_micro_usd"]) for delta in deltas]

        request(150_000)
        request(150_000)
        await made.placed.flush()
        assert written() == [(2, 300_000, 2 * 150_000 * 8)]
        real = made.placed.enqueue

        async def broken(*_args: Any) -> None:
            raise RuntimeError("outbox")

        request(150_000)
        request(300_000)  # above the step by itself
        made.placed.enqueue = broken
        await made.placed.flush()
        request(150_000)  # joins what the failed flush put back
        await made.placed.flush()
        assert len(written()) == 1
        made.placed.enqueue = real
        await made.placed.flush()
        await made.placed.flush()
        assert written()[1:] == [(3, 600_000, 2 * 150_000 * 8 + 300_000 * 16)]

    asyncio.run(main())


@pytest.mark.parametrize("stop", ["crash", "under way", "in order"])
def test_a_restart_charges_what_is_not_known(store_dsn: str, stop: str) -> None:
    """A request that was sent and never finished is known to nobody after a restart: the limit is used up. Only an
    executor that stopped in order, without a request under way, leaves the real count."""
    made = scene(store_dsn)

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry()))
        before = made.placed.meters[PLACEMENT]
        assert before.begin(MODEL, NOW) is None
        before.finish(MODEL, ACCESS, usage())
        if stop != "in order":
            assert before.begin(MODEL, NOW) is None
        if stop != "crash":
            await made.relay.close()
            assert before.begin(MODEL, NOW) == runs.BUSY  # a request that comes while it stops may try again
            assert [body["delta"]["output_tokens"] for body in made.used()] == [10]
        again = scene(store_dsn)
        await again.relay.run_pass(listing(run_entry()))
        after = again.placed.meters[PLACEMENT]
        expected = (10, None) if stop == "in order" else (100, runs.USED_UP)
        assert (after.used, after.begin(MODEL, NOW)) == expected
        assert await rows(store_dsn) == [(PLACEMENT, 100, False)]  # reserved again

    asyncio.run(main())


def test_a_pass_that_fails_after_the_reservation_does_not_read_it_as_usage(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = scene(store_dsn)

    async def main() -> None:
        async def broken(*_args: Any) -> Any:
            raise RuntimeError("record")

        monkeypatch.setattr(made.relay.resolver, "secret", broken)
        await made.relay.run_pass(listing(run_entry()))
        assert made.relay.book.sessions() == []
        assert await rows(store_dsn) == [(PLACEMENT, 100, False)]
        monkeypatch.undo()
        await made.relay.run_pass(listing(run_entry()))
        assert made.relay.book.sessions() == [runs.KEY + PLACEMENT]
        assert (made.placed.meters[PLACEMENT].used, made.placed.meters[PLACEMENT].begin(MODEL, NOW)) == (0, None)

    asyncio.run(main())


def test_nothing_is_served_before_its_limit_is_reserved(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    made = scene(store_dsn)

    async def main() -> None:
        monkeypatch.setattr(runs, "RESERVE", "UPDATE runner.none SET used_tokens = %s WHERE grant_id = %s")
        await made.relay.run_pass(listing(run_entry()))
        assert (made.relay.book.sessions(), made.placed.meters) == ([], {})
        monkeypatch.undo()
        await made.relay.run_pass(listing(run_entry()))
        assert made.relay.book.sessions() == [runs.KEY + PLACEMENT]

    asyncio.run(main())


def test_a_count_that_cannot_be_written_at_the_stop_stays_reserved(
    store_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = scene(store_dsn)

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry()))
        monkeypatch.setattr(runs, "KEEP", "UPDATE runner.none SET used_tokens = %s WHERE placement_id = %s")
        await made.relay.close()
        assert await rows(store_dsn) == [(PLACEMENT, 100, False)]
        assert any("run_counts_unwritten count=1" in line for line in made.lines)

    asyncio.run(main())


def test_what_a_run_used_at_its_end_is_still_written(store_dsn: str) -> None:
    made = scene(store_dsn)

    async def main() -> None:
        await made.relay.run_pass(listing(run_entry()))
        found = made.placed.meters[PLACEMENT]
        assert found.begin(MODEL, NOW) is None
        await made.relay.run_pass(listing())  # the run ended while its last request still ran
        found.finish(MODEL, ACCESS, usage())
        await made.relay.flush()
        assert [body["delta"]["output_tokens"] for body in made.used()] == [10]
        await made.relay.run_pass(listing())
        assert made.placed.meters == {}

    asyncio.run(main())


@pytest.mark.parametrize(
    ("body", "model"),
    [
        (b'{"model": "model-a"}', MODEL),
        (b'{"model": "model-a", "tools": [{"name": "x"}, 7, {"model": "model-a"}]}', MODEL),
        (b'{"model": "model-a", "tools": [{"model": "model-b"}]}', None),
        (b'{"model": "model-a", "model": "model-b"}', None),
        (b'{"model": "model-a", "models": ["model-b"]}', None),
        (b'{"model": "a b"}', None),
        (b'{"model": 7}', None),
        (b"{}", None),
        (b"[]", None),
        (b"no json", None),
    ],
)
def test_the_model_of_a_request(body: bytes, model: str | None) -> None:
    assert runs.model_in(body) == model


# -- the HTTP side -----------------------------------------------------------------------------------------------------

TOKEN = bytes(range(32))
BODY = json.dumps({"model": MODEL, "messages": []}).encode()


def place(rig: Rig, upstream: str | None, found: runs.Meter, **over: Any) -> None:
    key = runs.KEY + PLACEMENT
    entry_ = served(upstream, **{"grant_id": PLACEMENT, "seq": None, "run": found, "run_access": ACCESS, **over})
    rig.book.replace({grants.digest(TOKEN): (PLACEMENT, key)}, {key: entry_})


def taken(found: runs.Meter, *, settle: float = 2.0) -> dict[tuple[str, runs.Access], runs.Used]:
    """What the meter holds once every request ended (the client may read the answer first)."""
    deadline = time.monotonic() + settle
    while found._running and time.monotonic() < deadline:
        time.sleep(0.01)
    return found.take()


def test_a_runs_answer_goes_back_unchanged_and_is_metered(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    found = meter()
    place(rig, upstream, found)
    counted = {"input_tokens": 3, "output_tokens": 5, "cache_read_input_tokens": 7, "cache_creation_input_tokens": 11}
    double.answer = json_answer(200, {"id": "msg_1", "usage": counted})
    status, _headers, body = rig.post(MESSAGES, BODY)
    assert (status, json.loads(body)["usage"]) == (200, counted)
    assert double.received[0][1]["authorization"] == f"Bearer {SECRET}"
    [((model, access), used)] = taken(found).items()
    assert (model, access, used.requests, runs.tokens_of(used), found.used) == (MODEL, ACCESS, 1, 26, 26)
    assert used.counts["cache_write_tokens"] == 11
    assert reports_of(rig, settle=0.05) == []
    assert all(SECRET not in line for line in rig.lines)


def test_a_stream_is_counted_to_its_end_also_without_its_client(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    found = meter(10_000_000)
    place(rig, upstream, found)
    gone = threading.Event()

    def send(handler: Any) -> None:
        first = {"type": "message_start", "message": {"usage": {"input_tokens": 4}}}
        last = {"type": "message_delta", "usage": {"output_tokens": 6}}
        filler = b"event: ping\ndata: {}\n\n" * 200_000
        stream_answer([b"event: message_start\ndata: " + json.dumps(first).encode() + b"\n\n"])(handler)
        gone.wait(5)
        handler.wfile.write(filler + b"event: message_delta\ndata: " + json.dumps(last).encode() + b"\n\n" + STOP)

    double.answer = send
    with socket.create_connection(("127.0.0.1", rig.port), timeout=5) as client:
        token = b64u_encode(TOKEN)
        head = f"POST {MESSAGES} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\nContent-Length: {len(BODY)}"
        client.sendall(head.encode() + b"\r\n\r\n" + BODY)
        assert client.recv(64).startswith(b"HTTP/1.1 200")
    gone.set()
    [used] = taken(found, settle=10).values()
    assert (used.counts["input_tokens"], used.counts["output_tokens"], found.used) == (4, 6, 10)


@pytest.mark.parametrize(
    ("body", "found", "status", "reason"),
    [
        (b"[]", meter(), 400, runs.BODY),
        (json.dumps({"model": "model-c"}).encode(), meter(), 400, runs.NOT_LISTED),
        (BODY, meter(used=100), 403, runs.USED_UP),
        (BODY, runs.Meter((MODEL,), 100, used=0, until=NOW, cost=unpriced), 401, books.GRANT_ENDED),
    ],
)
def test_a_request_outside_the_limits_never_reaches_the_provider(
    rig: Rig, provider: tuple[Provider, str], *, body: bytes, found: runs.Meter, status: int, reason: str
) -> None:
    double, upstream = provider
    place(rig, upstream, found)
    answered, _headers, said = rig.post(MESSAGES, body)
    assert (answered, double.received) == (status, [])
    assert reason in said.decode()
    assert found.idle


def test_one_request_too_many_at_once_is_told_to_wait(rig: Rig, provider: tuple[Provider, str]) -> None:
    _double, upstream = provider
    found = meter()
    for _ in range(runs.PARALLEL):
        assert found.begin(MODEL, NOW) is None
    place(rig, upstream, found)
    assert rig.post(MESSAGES, BODY)[0] == 429


def test_an_unreachable_provider_gives_the_slot_back_and_an_error_counts_a_request(
    rig: Rig, provider: tuple[Provider, str]
) -> None:
    double, upstream = provider
    found = meter()
    place(rig, "http://127.0.0.1:1", found)
    assert rig.post(MESSAGES, BODY)[0] == 502
    assert taken(found) == {}
    place(rig, upstream, found)
    double.answer = json_answer(429, {"type": "error"}, {"Retry-After": "7"})
    assert rig.post(MESSAGES, BODY)[0] == 429
    [used] = taken(found).values()
    assert (used.requests, runs.tokens_of(used), found.idle) == (1, 0, True)
    # the observation names no order: it says nothing of the session's own access
    [seen] = reports_of(rig)
    assert (seen.seq, seen.record["status"]) == (None, 429)


def raw_answer(payload: bytes, *, length: int | None = None) -> Any:
    """A JSON answer of exactly `payload`; with a larger `length` it breaks off."""

    def send(handler: Any) -> None:
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(length or len(payload)))
        handler.end_headers()
        handler.wfile.write(payload)
        handler.close_connection = True

    return send


def silent(handler: Any) -> None:
    """The provider took the request and closes without an answer."""
    handler.close_connection = True


START = b'event: message_start\ndata: {"type": "message_start", "message": {"usage": {"input_tokens": 4}}}\n\n'
STOP = b'event: message_stop\ndata: {"type": "message_stop"}\n\n'
TOO_LARGE = guest_gateway.COUNT_MAX + 1


def start(usage_: object) -> bytes:
    event = {"type": "message_start", "message": {"usage": usage_}}
    return b"event: message_start\ndata: " + json.dumps(event).encode() + b"\n\n"


def delta(usage_: object) -> bytes:
    return b"event: message_delta\ndata: " + json.dumps({"type": "message_delta", "usage": usage_}).encode() + b"\n\n"


FIVE = delta({"output_tokens": 5})
NO_TYPE = b'event: message_delta\ndata: {"usage": {"output_tokens": 90}}\n\n'


@pytest.mark.parametrize(
    ("answer", "status", "tokens"),
    [
        (silent, 502, 0),
        (stream_answer([START]), 200, 4),
        (stream_answer([START, b'event: message_delta\ndata: {"type": "message_delta"}\n\n']), 200, 4),
        (stream_answer([START, b"event: message_delta\ndata: [7]\n\n"]), 200, 4),
        (json_answer(200, {"id": "msg_1"}), 200, 0),
        (json_answer(200, {"id": "msg_1", "usage": {"output_tokens": True}}), 200, 0),
        (json_answer(200, {"id": "msg_1", "usage": {"input_tokens": 3}}), 200, 3),
        (raw_answer(b'{"usage": '), 200, 0),
        (raw_answer(b"[]"), 200, 0),
        (json_answer(200, {"usage": {"output_tokens": TOO_LARGE}}), 200, 0),
        (json_answer(200, {"usage": {"input_tokens": TOO_LARGE, "output_tokens": 5}}), 200, 5),
        (stream_answer([START, FIVE, delta({"output_tokens": TOO_LARGE}), STOP]), 200, 9),
        (stream_answer([START, FIVE, delta({}), STOP]), 200, 9),
        (stream_answer([START, FIVE, delta("x"), STOP]), 200, 9),
        (stream_answer([START, FIVE, b'event: message_delta\ndata: {"usage": \n\n', STOP]), 200, 9),
        (stream_answer([START, FIVE, NO_TYPE, STOP]), 200, 9),
        (stream_answer([START, FIVE]), 200, 9),
        (stream_answer([START, FIVE, FIVE[:-9]]), 200, 9),
        (json_answer(200, {"usage": {"output_tokens": 5}}), 200, 5),
        (json_answer(200, {"usage": {"input_tokens": None, "output_tokens": 5}}), 200, 5),
        (stream_answer([FIVE, STOP]), 200, 5),
        (stream_answer([start(None), FIVE, STOP]), 200, 5),
        (stream_answer([start({"input_tokens": None}), FIVE, STOP]), 200, 5),
        (stream_answer([start("x"), FIVE, STOP]), 200, 5),
    ],
    ids=[
        *("none", "cut", "no-usage", "no-event", "json-without", "bool", "json-input-only", "malformed", "no-object"),
        *("json-too-large", "json-input-too-large", "too-large", "last-without", "last-no-object", "last-malformed"),
        *("last-without-type", "no-stop", "last-cut", "json-output-only", "json-input-null", "no-start"),
        *("start-usage-null", "start-input-null", "start-malformed"),
    ],
)
def test_a_sent_request_whose_usage_stays_unknown_counts_and_uses_up_the_limit(
    rig: Rig, provider: tuple[Provider, str], *, answer: Any, status: int, tokens: int
) -> None:
    double, upstream = provider
    found = meter()
    place(rig, upstream, found)
    double.answer = answer
    assert rig.post(MESSAGES, BODY)[0] == status
    [used] = taken(found).values()
    assert (used.requests, runs.tokens_of(used), used.at) == (1, tokens, grants.time_text(NOW))
    assert (found.used, found.begin(MODEL, NOW)) == (100, runs.USED_UP)


def test_the_last_word_of_a_stream_counts(rig: Rig, provider: tuple[Provider, str]) -> None:
    """A later `message_delta` replaces an earlier one, and a counter that is null says nothing."""
    double, upstream = provider
    found = meter()
    place(rig, upstream, found)
    last = delta({"output_tokens": 8, "cache_read_input_tokens": None})
    double.answer = stream_answer([START, FIVE, b"event: ping\ndata: {}\n\n", last, STOP])
    assert rig.post(MESSAGES, BODY)[0] == 200
    [used] = taken(found).values()
    assert (runs.tokens_of(used), found.used, found.begin(MODEL, NOW)) == (12, 12, None)


def test_the_input_tokens_may_come_with_the_last_word(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    found = meter()
    place(rig, upstream, found)
    double.answer = stream_answer([start(None), delta({"input_tokens": 0, "output_tokens": 8}), STOP])
    assert rig.post(MESSAGES, BODY)[0] == 200
    [used] = taken(found).values()
    assert (runs.tokens_of(used), found.used, found.begin(MODEL, NOW)) == (8, 8, None)


def test_an_answer_that_breaks_off_in_its_body_uses_up_the_limit(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    found = meter()
    place(rig, upstream, found)
    double.answer = raw_answer(b'{"usage": {"output_tokens": 5}', length=500)
    with pytest.raises(http.client.IncompleteRead):
        rig.post(MESSAGES, BODY)
    assert [used.requests for used in taken(found).values()] == [1]
    assert found.used == 100


@pytest.mark.parametrize("step", ["feed", "finish"])
def test_a_meter_that_fails_never_interrupts_the_answer(
    rig: Rig, provider: tuple[Provider, str], monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """The run's client receives the whole answer; what it used is unknown then, so the limit is used up."""
    double, upstream = provider
    found = meter()
    place(rig, upstream, found)
    double.answer = stream_answer([START, FIVE, STOP])

    def broken(*_args: Any) -> None:
        raise RuntimeError("some of the content")

    monkeypatch.setattr(runs.Reading, step, broken)
    status, _headers, body = rig.post(MESSAGES, BODY)
    assert (status, body) == (200, START + FIVE + STOP)
    assert [used.requests for used in taken(found).values()] == [1]
    assert (found.used, found.begin(MODEL, NOW)) == (100, runs.USED_UP)
    [line] = {line for line in rig.lines if "relay.meter" in line}
    assert line.endswith("reading the usage of an answer failed: RuntimeError")


def test_counting_the_tokens_of_a_request_uses_none_of_the_limit(rig: Rig, provider: tuple[Provider, str]) -> None:
    double, upstream = provider
    found = meter()
    place(rig, upstream, found)
    for answer, status in ((json_answer(200, {"input_tokens": 12}), 200), (silent, 502)):
        double.answer = answer
        assert rig.post(MESSAGES + "/count_tokens", BODY)[0] == status
        assert [(used.requests, runs.tokens_of(used)) for used in taken(found).values()] == [(1, 0)]
    assert (found.used, found.idle) == (0, True)


def test_a_failure_after_the_answer_loses_no_usage(
    rig: Rig, provider: tuple[Provider, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    double, upstream = provider
    found = meter()
    place(rig, upstream, found)
    double.answer = json_answer(200, {"usage": {"input_tokens": 0, "output_tokens": 5}})

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("observe")

    monkeypatch.setattr(server.Relay, "_observe", broken)
    assert rig.post(MESSAGES, BODY)[0] == 200
    assert [used.counts["output_tokens"] for used in taken(found).values()] == [5]
    assert (found.used, found.idle) == (5, True)


@pytest.mark.parametrize(
    ("withdraw", "status", "reason"),
    [
        (lambda rig, _found: rig.book.replace({}, {}), 401, books.GRANT_UNKNOWN),
        (lambda rig, _found: rig.book.unload(), 503, books.NOT_LOADED),
        (lambda rig, found: place(rig, None, found, secret=None, refusal="record_missing"), 503, "record_missing"),
        (lambda rig, found: place(rig, None, found), 503, books.NO_ACCESS),
    ],
    ids=["ended", "unloaded", "refused", "no-upstream"],
)
def test_a_grant_withdrawn_while_the_body_comes_sends_nothing(
    rig: Rig,
    provider: tuple[Provider, str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    withdraw: Any,
    status: int,
    reason: str,
) -> None:
    double, upstream = provider
    found, looked = meter(), threading.Event()
    place(rig, upstream, found)
    real = rig.book.find

    def find(token: bytes | None) -> books.Served | str:
        answer = real(token)
        looked.set()
        return answer

    monkeypatch.setattr(rig.book, "find", find)
    with socket.create_connection(("127.0.0.1", rig.port), timeout=5) as client:
        head = f"POST {MESSAGES} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {b64u_encode(TOKEN)}\r\n"
        client.sendall(f"{head}Content-Length: {len(BODY)}\r\n\r\n".encode() + BODY[:5])
        assert looked.wait(5)
        withdraw(rig, found)
        client.sendall(BODY[5:])
        answer = b""
        while chunk := client.recv(65536):
            answer += chunk
    assert answer.startswith(f"HTTP/1.1 {status} ".encode())
    assert reason.encode() in answer
    assert (double.received, taken(found), found.idle) == ([], {}, True)


def connecting(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    """Let `change` happen once the provider is connected and before the request is sent."""
    real = server.Relay._connect

    def connect(relay: server.Relay, upstream: str) -> Any:
        connected = real(relay, upstream)
        change()
        return connected

    monkeypatch.setattr(server.Relay, "_connect", connect)


@pytest.mark.parametrize(
    ("withdraw", "status", "reason"),
    [
        (lambda rig, _found, _to: rig.book.replace({}, {}), 401, books.GRANT_UNKNOWN),
        (lambda rig, found, _to: place(rig, None, found, secret=None), 503, books.NO_ACCESS),
        (lambda rig, found, _to: place(rig, "http://127.0.0.1:2", found), 503, books.NO_ACCESS),
        (
            lambda rig, found, to: place(rig, to, found, injection=families.FAMILIES["claude"].kinds["api_key"]),
            503,
            books.NO_ACCESS,
        ),
        (lambda _rig, found, _to: setattr(found, "until", NOW), 401, books.GRANT_ENDED),
    ],
    ids=["ended", "refused", "upstream", "kind", "age"],
)
def test_a_grant_withdrawn_while_the_provider_connects_sends_nothing(
    rig: Rig,
    provider: tuple[Provider, str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    withdraw: Any,
    status: int,
    reason: str,
) -> None:
    double, upstream = provider
    found = meter()
    place(rig, upstream, found)
    connecting(monkeypatch, lambda: withdraw(rig, found, upstream))
    answered, _headers, said = rig.post(MESSAGES, BODY)
    assert (answered, double.received) == (status, [])
    assert reason in said.decode()
    assert (taken(found), found.idle) == ({}, True)


def test_a_request_goes_out_with_the_credential_that_holds_when_it_is_sent(
    rig: Rig, provider: tuple[Provider, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same access with another credential meanwhile (the owner's record was renewed, or another one is ordered):
    the newer one is sent, and the usage names the access it went out on."""
    double, upstream = provider
    found, newer = meter(), runs.Access("subscription", "operator")
    place(rig, upstream, found)
    double.answer = json_answer(200, {"usage": {"input_tokens": 0, "output_tokens": 5}})
    renewed = families.Secret("renewed")
    connecting(monkeypatch, lambda: place(rig, upstream, found, secret=renewed, run_access=newer))
    assert rig.post(MESSAGES, BODY)[0] == 200
    assert double.received[0][1]["authorization"] == "Bearer renewed"
    assert list(taken(found)) == [(MODEL, newer)]


def test_the_observation_of_a_run_reports_no_order(store_dsn: str) -> None:
    made = scene(store_dsn)
    windows = ({"window": "five_hour", "used_ratio": 0.5},)
    made.relay.reports.add(
        books.Observation(SESSION, None, {"status": 429}, grants.time_text(NOW), windows, OWNER, None, "subscription")
    )
    asyncio.run(made.relay.flush())
    assert [kind for kind, _body in made.items] == ["quota"]


def test_a_client_gone_before_the_head_still_counts(rig: Rig, provider: tuple[Provider, str]) -> None:
    """The head itself cannot be written: the answer is read and counted all the same."""

    class Upstream:
        status = 200
        chunks = iter((b'{"usage": {"output_tokens": 9}}', b""))

        def getheaders(self) -> list[tuple[str, str]]:
            return []

        def getheader(self, _name: str) -> None:
            return None

        def read1(self, _size: int) -> bytes:
            return next(self.chunks)

    class Handler:
        close_connection = False

        def send_response(self, _status: int) -> None: ...

        def send_header(self, _name: str, _value: str) -> None: ...

        def end_headers(self) -> None:
            raise BrokenPipeError

    counted = guest_gateway.UsageMeter()
    relay = server.Relay(rig.book, rig.reports)
    handler: Any = Handler()
    assert relay._stream(handler, Upstream(), None, counted) == b""  # type: ignore[arg-type]
    assert counted.tokens["output_tokens"] == 9


def test_families_with_another_wire_are_none_of_a_run() -> None:
    wires = {name for name, family in families.FAMILIES.items() if family.wire.name == "anthropic-messages"}
    assert {"claude", "openrouter"} <= wires
