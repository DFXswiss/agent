"""U-RUN-central (renewals; rule E-62, ADR-538 section 6, step P2): once the hub says the measurement runs centrally, a
runner device hands its pending renewals sealed to the central executors and deletes a row only when one of them
confirmed it; a central executor takes what was handed to it, writes it like its own renewals and confirms how it
ended. Without the flag nothing changes. One way for the further subscriptions of both programs."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

import httpx
import pytest

from agent_doubles.login_cli import codes
from agent_doubles.login_cli.authpage import AuthPageDouble, Scenario
from agent_runner.central import renewals as handed
from agent_runner.central import role
from agent_runner.credentials import program_records, subscriptions
from agent_runner.crypto import central as crypto
from agent_runner.crypto.log import vectors as v
from agent_runner.orgs.book import book_for
from agent_runner.quota import program_renewal, refusals, renewal
from agent_runner.quota.further import FurtherPoller
from agent_runner.sessions.records import time_text

from ..credentials.kit import make_record
from ..credentials.subscription_kit import KIND, PROGRAM_KIND, SubscriptionHub
from ..model.kit import TOKEN, model_env
from ..quota.double import USAGE_PATH, UsageDouble
from .kit import ALICE, DESIRED, DEVICE, OTHER, Env, HandoverHub, central, head, pid, reverify, world_with_other

SEED = "central"
REFRESH = "refresh-of-the-first-login-0123456789"
NOW = 1_795_000_000.0
LIFETIME = codes.FULL_LIFETIME
DUE = NOW + LIFETIME - renewal.RENEW_BEFORE_S
MEASURING = {**DESIRED, "quota_poll_owners": [ALICE]}
Json = dict[str, Any]
Body = Callable[["Rig"], Awaitable[None]]


EVERY_KIND = pytest.mark.parametrize("kind", [KIND, PROGRAM_KIND], ids=["first", "second"])
TABLES = {KIND: "runner.subscription_renewal", PROGRAM_KIND: "runner.program_renewal"}


class Pollers:
    """The tasks of one daemon that renew further subscriptions: the first program's poller, which also takes what was
    handed over, and - for the second kind - the second program's renewer."""

    def __init__(self, rig: Rig) -> None:
        context = rig.env.context
        self.first = FurtherPoller(context=context, url=rig.double.url + USAGE_PATH)
        self.second: program_renewal.ProgramRenewer | None = None
        if rig.kind == PROGRAM_KIND:
            self.second = program_renewal.ProgramRenewer(context=context, client=rig.token_endpoint)

    async def tick(self, desired: Json, now: float) -> None:
        await self.first.tick(desired, now)
        if self.second is not None:
            await self.second.tick({**desired, "subscriptions": {"api": program_records.PERSONAL_API}}, now)


class Rig:
    """One device with the subscription and hand-over endpoints of the hub, the usage double and the token endpoint of
    the program of `kind`."""

    def __init__(self, env: Env, double: UsageDouble, auth: AuthPageDouble, kind: str) -> None:
        self.env = env
        # the state names the level that serves both kinds: only then an empty list proves that a record is gone
        self.records = SubscriptionHub(env.hub, state_api=program_records.PERSONAL_API).install()
        self.hub = HandoverHub(env.hub).install()
        self.double = double
        self.auth = auth
        self.kind = kind
        self.asked = 0

    def token_endpoint(self) -> httpx.AsyncClient:
        """The second program's token endpoint: every request gets the first login of the seed."""

        def handler(_request: httpx.Request) -> httpx.Response:
            self.asked += 1
            tokens = {"access_token": codes.access_token(SEED, 1), "refresh_token": codes.refresh_token(SEED, 1)}
            return httpx.Response(200, json={**tokens, "token_type": "Bearer", "expires_in": LIFETIME})

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))

    @property
    def renewals(self) -> int:
        """How often the provider was asked for a new login."""
        return self.asked + self.auth.run.counters.get("refresh", 0)

    def poller(self) -> Pollers:
        return Pollers(self)

    def add(self, body: Json, **options: Any) -> str:
        return self.records.add(body, owner=ALICE, kind=self.kind, **options)

    async def rows(self) -> list[tuple[Any, ...]]:
        return await self.env.rows(f"SELECT id::text, base_version FROM {TABLES[self.kind]} ORDER BY id")

    async def pending(self) -> str:
        """A further subscription whose renewal this device stored but the hub refused to take (`forbidden`)."""
        self.auth.run.refresh[REFRESH] = "user:inference user:profile"
        record = self.add(login())
        self.records.put_refusals = [(403, {"error": "forbidden"})]
        await self.poller().tick(MEASURING, DUE)
        assert await self.rows() == [(record, 1)]
        self.records.puts.clear()
        return record

    def lines(self, prefix: str = "runner.central") -> list[str]:
        return [line for line in self.env.log().splitlines() if line.startswith(prefix)]

    def dropped(self, record: str, reason: str) -> bool:
        """The daemon said that the pending row of the record went, and why."""
        line = {
            KIND: f"runner.renewal pending_dropped id={record} reason={reason}",
            PROGRAM_KIND: f"runner.renewal program_pending_dropped owner={ALICE} id={record} reason={reason}",
        }
        return line[self.kind] in self.lines("runner.renewal")


def login(token: str = TOKEN, refresh: str = REFRESH, **extra: Any) -> Json:
    return {
        "token": token,
        "refresh_token": refresh,
        "expires_at": time_text(NOW + LIFETIME),
        "scopes": ["user:inference", "user:profile"],
        "email": "team@example.com",
        "kind": "oauth_login",
        "name": "Team",
        **extra,
    }


def run(dsn: str, body: Body, kind: str) -> None:
    """One device; it is a central executor exactly while a certificate in the desired state names it (`DEVICE`)."""

    async def main() -> None:
        async with model_env(dsn, world=world_with_other()) as env:
            env.hub.renewers.add(ALICE)
            auth = AuthPageDouble(scenario=Scenario(seed=SEED)).start()
            try:
                env.context.config.claude_token_url = auth.page_url + codes.TOKEN_PATH
                env.context.config.claude_oauth_client_id = codes.CLIENT_ID
                with UsageDouble(TOKEN) as double:
                    await body(Rig(env, double, auth, kind))
            finally:
                auth.stop()

    asyncio.run(main())


def fields(sender: str, recipient: str, record: str, base_version: int = 1, owner: str = ALICE) -> dict[str, object]:
    return crypto.renewal_fields(
        sender=pid(sender), recipient=pid(recipient), subscription=record, owner=owner, base_version=base_version
    )


# -- a runner device ---------------------------------------------------------------------------------------------------


@EVERY_KIND
def test_without_the_flag_a_runner_device_writes_its_renewal_itself(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = await rig.pending()
        for desired in (DESIRED, central(rig.env, OTHER, functions=("requests",)), central(rig.env)):
            assert handed.hands(rig.env.context, desired) is (desired is not DESIRED and "measurement" in fns(desired))
        await rig.poller().tick(central(rig.env, OTHER, functions=("requests",)), DUE + renewal.RETRY_S)
        assert rig.hub.posts == []
        assert len(rig.records.puts) == 1
        assert await rig.rows() == []
        assert rig.records.opened(record)["token"] == codes.access_token(SEED, 1)

    run(store_dsn, body, kind)


def fns(desired: Json) -> list[str]:
    return list(desired.get("central", {}).get("functions", []))


@EVERY_KIND
def test_a_runner_device_hands_its_renewal_over_and_deletes_it_when_confirmed(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = await rig.pending()
        desired = central(rig.env, OTHER)
        polls = rig.poller()
        assert handed.hands(rig.env.context, desired) is True
        await polls.tick(desired, DUE + renewal.RETRY_S)
        await polls.tick(desired, DUE + 2 * renewal.RETRY_S)
        # handed on every tick, never written here, the row kept until a central executor confirmed it
        assert rig.records.puts == []
        assert await rig.rows() == [(record, 1)]
        assert len(rig.hub.posts) == 2
        post = rig.hub.posts[0]
        assert (post["subscription_id"], post["owner_id"], post["base_version"]) == (record, ALICE, 1)
        [item] = post["items"]
        assert item["device"] == pid(OTHER)
        # the certification whose keys it is sealed to, from this device's verified platform log
        assert item["seq"] == book_for(rig.env.context).platform_state.devices[pid(OTHER)]  # type: ignore[union-attr]
        # sealed to the executor's device key and signed by this device; the tokens stay sealed under the owner's key
        named = fields(DEVICE, OTHER, record)
        crypto.verify_renewal(v.identity(DEVICE).sig_public(), named, sealed=item["sealed"], sig=item["sig"])
        # it names the login it belongs to, signed as well
        assert post["generation"] == crypto.renewal_generation(rig.records.served[record].record)
        crypto.verify_generation(
            v.identity(DEVICE).sig_public(),
            named,
            post["generation"],
            sealed=item["sealed"],
            sig=item["generation_sig"],
        )
        opened = crypto.open_renewal(v.identity(OTHER).kem, named, sealed=item["sealed"])
        assert opened["base_record"] == rig.records.served[record].record
        assert opened["record"]["header"]["version"] == 2  # type: ignore[index]
        assert rig.lines() == [f"runner.central handed_over id={record} base=1 executors=1"]  # said once
        for secret in (TOKEN, REFRESH, codes.access_token(SEED, 1), codes.refresh_token(SEED, 1)):
            assert secret not in rig.env.log()
            assert secret not in str(rig.hub.posts)
        rig.hub.answer = {"handed": True, "confirmed": True, "outcome": "written"}
        await polls.tick(desired, DUE + 3 * renewal.RETRY_S)
        assert await rig.rows() == []
        assert rig.records.puts == []
        assert rig.dropped(record, "handed_over_written")
        assert handed.memory_for(rig.env.context).said == set()

    run(store_dsn, body, kind)


@EVERY_KIND
def test_an_older_hub_ends_no_renewal(store_dsn: str, kind: str) -> None:
    """A hub below `central.api` 4 may answer with the end of a former login of the same ID: it gets the hand-over in
    the older form, and the row stays until the updated hub ended this generation."""

    async def body(rig: Rig) -> None:
        record = await rig.pending()
        polls = rig.poller()
        older = central(rig.env, OTHER, api=3)
        await polls.tick(older, DUE + renewal.RETRY_S)
        [item] = rig.hub.posts[0]["items"]
        assert "generation" not in rig.hub.posts[0]
        assert "generation_sig" not in item
        rig.hub.answer = {"handed": True, "confirmed": True, "outcome": "written"}
        for step in (2, 3):
            await polls.tick(older, DUE + step * renewal.RETRY_S)
        assert await rig.rows() == [(record, 1)]
        assert rig.lines() == [
            f"runner.central handed_over id={record} base=1 executors=1",
            f"runner.central handover_unproven id={record} base=1 reason=hub_api",  # said once
        ]
        await polls.tick(central(rig.env, OTHER), DUE + 4 * renewal.RETRY_S)
        assert await rig.rows() == []
        memory = handed.memory_for(rig.env.context)
        assert (memory.said, memory.unproven) == (set(), set())
        # the level is a number the hub sent, nothing else
        for level in (None, True, "4", 4.0):
            assert handed.tells_generations({"central": {"api": level}}) is False

    run(store_dsn, body, kind)


@EVERY_KIND
def test_two_generations_of_a_record_are_told_apart(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = rig.add(login())
        rows = []
        for token in ("former", "present"):
            base = make_record(login(token), owner=ALICE, kind=rig.kind, record_id=record)
            rows.append(renewal.Pending(record, ALICE, 1, base, renewed(rig, record)))
        ended: list[object] = []

        async def end(_context: object, item: object, _reason: str, **_options: object) -> None:
            ended.append(item)

        context, desired = rig.env.context, central(rig.env, OTHER)
        for row in rows:
            for _again in range(2):
                assert await handed.hand(context, desired, row, end) is True
        assert rig.lines() == [f"runner.central handed_over id={record} base=1 executors=1"] * 2  # once for each
        rig.hub.answer = {"handed": True, "confirmed": True, "outcome": "gone"}
        assert await handed.hand(context, desired, rows[0], end) is True
        assert ended == [rows[0]]
        assert handed.memory_for(context).said == {(record, 1, crypto.renewal_generation(rows[1].base_record))}

    run(store_dsn, body, kind)


@EVERY_KIND
def test_the_hub_says_when_the_owner_is_not_measured_centrally(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = await rig.pending()
        rig.hub.answer = {"handed": False, "confirmed": False, "outcome": None}
        await rig.poller().tick(central(rig.env, OTHER), DUE + renewal.RETRY_S)
        assert len(rig.hub.posts) == 1
        assert len(rig.records.puts) == 1  # the device writes it itself, as before
        assert await rig.rows() == []
        assert rig.records.served[record].record["header"]["version"] == 2

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_hand_over_that_fails_keeps_the_row_and_is_never_written_here(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = await rig.pending()
        polls = rig.poller()
        # no central executor this device confirms: the flag alone hands nothing over and writes nothing
        unconfirmed = central(
            rig.env, certificates=[{"cert": {"device": pid(OTHER), "seq": 0, "v": 1}, "sig": "A" * 86}]
        )
        await polls.tick(unconfirmed, DUE + renewal.RETRY_S)
        # only this device itself is named, but it does not act (its platform copy is stopped): it is no recipient of
        # its own hand-over
        book_for(rig.env.context).platform_stopped = "log_fork"
        await polls.tick(central(rig.env, DEVICE), DUE + renewal.RETRY_S)
        book_for(rig.env.context).platform_stopped = None
        assert rig.hub.posts == []
        desired = central(rig.env, OTHER)
        rig.hub.answer = (400, {"error": "params_invalid"})
        await polls.tick(desired, DUE + 2 * renewal.RETRY_S)
        rig.hub.down = True
        await polls.tick(desired, DUE + 3 * renewal.RETRY_S)
        assert rig.records.puts == []
        assert await rig.rows() == [(record, 1)]
        assert rig.lines() == [
            f"runner.central handover_waiting id={record} reason=no_executor",
            f"runner.central handover_waiting id={record} reason=no_executor",
            f"runner.central handover_failed id={record} error=HubRefusal code=params_invalid",
            f"runner.central handover_failed id={record} error=HubTransportError",
        ]
        # a row whose fields are out of form is not sealed
        broken = renewal.Pending("not-an-id", ALICE, 1, {}, {})
        assert await handed.hand(rig.env.context, desired, broken) is True
        assert rig.lines()[-1] == "runner.central handover_failed id=not-an-id code=header_invalid"

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_renewal_reaches_an_executor_that_sorts_after_the_first_request(
    store_dsn: str, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The finding: of nine executors the only one the hub hands the renewal to sorted last, and every request named
    the first eight alone."""
    refusal = (400, {"error": "params_invalid"})
    waits: Json = {"handed": True, "confirmed": False, "outcome": None}
    refused: Json = {"handed": True, "confirmed": True, "outcome": "refused"}

    async def body(rig: Rig) -> None:
        record = await rig.pending()
        desired = central(rig.env, OTHER)
        [found] = role.executors(rig.env.context, desired).values()
        every = {device: replace(found, device=device) for device in sorted(pid(f"executor-{n}") for n in range(9))}
        monkeypatch.setattr(role, "executors", lambda _context, _desired: every)
        polls = rig.poller()

        async def tick(step: int, *answers: Json | tuple[int, Json]) -> list[list[str]]:
            """The executors each request of one tick named."""
            rig.hub.posts.clear()
            rig.hub.answers = list(answers)
            await polls.tick(desired, DUE + step * renewal.RETRY_S)
            assert rig.hub.answers == []
            return [[item["device"] for item in post["items"]] for post in rig.hub.posts]

        both = [list(every)[:8], list(every)[8:]]
        assert await tick(1, refusal, waits) == both
        assert rig.lines() == [f"runner.central handed_over id={record} base=1 executors=9"]
        # nobody takes it, and a refusal of the first ones while the last one still has its copy: the row stays
        assert await tick(2, refusal, refusal) == both
        assert rig.lines()[-1] == f"runner.central handover_failed id={record} error=HubRefusal code=params_invalid"
        assert await tick(3, refused, waits) == both
        # any other refusal says nothing of the executors
        assert await tick(4, refused, (403, {"error": "forbidden"})) == both
        assert await tick(5, (403, {"error": "forbidden"})) == both[:1]
        assert (await rig.rows(), rig.records.puts) == ([(record, 1)], [])
        # an end needs no further request
        assert await tick(6, {**refused, "outcome": "superseded"}) == both[:1]
        assert await rig.rows() == []

    run(store_dsn, body, kind)


@EVERY_KIND
@pytest.mark.parametrize(("outcome", "mark"), [("written", 2), ("superseded", None), ("gone", None), ("refused", None)])
def test_only_a_written_hand_over_keeps_what_was_noted_of_its_version(
    store_dsn: str, kind: str, outcome: str, mark: int | None
) -> None:
    """Otherwise the version belongs to another login, whose first `401` must get a renewal of its own."""

    async def body(rig: Rig) -> None:
        record = await rig.pending()
        await refusals.note_renewed(rig.env.context, record, 2, DUE)
        rig.hub.answer = {"handed": True, "confirmed": True, "outcome": outcome}
        await rig.poller().tick(central(rig.env, OTHER), DUE + renewal.RETRY_S)
        assert await rig.rows() == []
        known = await refusals.known(rig.env.context, record)
        assert (known.renewed, known.settles(2, DUE)) == (mark, mark is not None)

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_renewal_that_is_handed_over_is_never_written_here_after_a_401(store_dsn: str, kind: str) -> None:
    """The desired state still names this device for the owner while the hub already hands the renewal over."""

    async def body(rig: Rig) -> None:
        record = await rig.pending()
        rig.double.queue(USAGE_PATH, 401, {})
        desired = {**central(rig.env, OTHER), "quota_poll_owners": [ALICE]}
        polls, now = rig.poller(), DUE + renewal.RETRY_S
        await polls.tick(desired, now)
        if polls.second is not None:  # its quota is read by a task of its own, which tells the renewer of the `401`
            async with rig.env.pool.connection() as conn:
                item = await subscriptions.cached(conn, record, rig.kind)
            assert item is not None
            assert await polls.second.usage_settled(item, now, 401) is renewal.Outcome.WAITS
        else:
            assert rig.lines("runner.quota renewal_waits") == [f"runner.quota renewal_waits id={record}"]
        assert (len(rig.hub.posts), rig.records.puts, await rig.rows()) == (1, [], [(record, 1)])
        assert rig.renewals == 1

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_central_executor_never_hands_over(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = await rig.pending()
        desired = central(rig.env, DEVICE, OTHER)
        assert handed.hands(rig.env.context, desired) is False
        await rig.poller().tick(desired, DUE + renewal.RETRY_S)
        assert rig.hub.posts == []
        assert rig.records.served[record].record["header"]["version"] == 2  # written by this executor itself
        # once no valid certificate names this installation it hands over like a runner device
        assert handed.hands(rig.env.context, central(rig.env, OTHER)) is True

    run(store_dsn, body, kind)


# -- a central executor ------------------------------------------------------------------------------------------------


def renewed(
    rig: Rig, record: str, *, base_version: int = 1, author: str = OTHER, kind: str | None = None, **changes: Any
) -> Json:
    """The next version of `record` as the runner device `author` sealed it after its renewal."""
    body = login(codes.access_token(SEED, 7), codes.refresh_token(SEED, 7), **changes)
    version = base_version + 1
    return make_record(body, owner=ALICE, kind=kind or rig.kind, version=version, author=author, record_id=record)


def entry(rig: Rig, record: str, new: Json, *, handover: str | None = None, **changes: Any) -> Json:
    """One entry of `central.renewals`: the hand-over of `sdev` for this device; `legacy`, of an older runner."""
    base_version = changes.get("base_version", 1)
    named = fields(changes.get("sender", OTHER), changes.get("recipient", DEVICE), record, base_version)
    base = changes.get("base", rig.records.served[record].record)
    made = crypto.seal_renewal(
        v.identity(changes.get("sealed_for", DEVICE)).kem_public(),
        v.identity(changes.get("signer", OTHER)).sig,
        named,
        base_record=base,
        record=new,
    )
    if not changes.get("legacy"):
        generation = changes.get("generation", crypto.renewal_generation(base))
        by = v.identity(changes.get("generation_signer", changes.get("signer", OTHER))).sig
        signed = crypto.sign_generation(by, named, generation, sealed=made["sealed"])
        made = {**made, "generation": generation, "generation_sig": signed}
    return {
        "handover_id": handover or "01930000-0000-7000-8000-0000000000a1",
        "device_id": pid(changes.get("sender", OTHER)),
        "subscription_id": record,
        "owner_id": ALICE,
        "base_version": base_version,
        **made,
    }


@EVERY_KIND
def test_a_central_executor_takes_writes_and_confirms_a_handed_renewal(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = rig.add(login())
        item = entry(rig, record, renewed(rig, record))
        desired = central(rig.env, DEVICE, renewals=[item])
        polls = rig.poller()
        await polls.tick(desired, NOW)
        # taken as this device's own pending renewal and written with the same tick
        assert rig.records.opened(record)["token"] == codes.access_token(SEED, 7)
        assert rig.records.served[record].record["header"]["author"] == pid(DEVICE)
        assert await rig.rows() == []
        assert rig.hub.confirms == []
        await polls.tick(desired, NOW + 30)
        assert rig.hub.confirms == [{"handover_id": item["handover_id"], "outcome": "written"}]
        assert rig.lines() == [
            f"runner.central taken handover={item['handover_id']} id={record} base=1",
            f"runner.central confirmed handover={item['handover_id']} id={record} outcome=written",
        ]
        memory = handed.memory_for(rig.env.context)
        assert (memory.taken, renewal.watched(rig.env.context)) == ({}, {})
        assert len(rig.records.puts) == 1
        for secret in (codes.access_token(SEED, 7), codes.refresh_token(SEED, 7)):
            assert secret not in rig.env.log()
        # the hub no longer lists it: nothing more happens
        await polls.tick(central(rig.env, DEVICE), NOW + 60)
        assert len(rig.hub.confirms) == 1

    run(store_dsn, body, kind)


@EVERY_KIND
def test_only_an_installation_a_valid_certificate_names_takes(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = rig.add(login())
        item = entry(rig, record, renewed(rig, record))
        polls = rig.poller()
        # listed to this device, but no certificate names it: nothing is taken
        await polls.tick(central(rig.env, OTHER, renewals=[item]), NOW)
        await handed.take(rig.env.context, central(rig.env, OTHER, renewals=[item]))
        assert (await rig.rows(), rig.records.puts, rig.hub.confirms) == ([], [], [])
        # entries out of form are passed over, and a list out of form is no list
        half = {name: value for name, value in item.items() if name != "generation_sig"}
        for broken in ({**item, "sealed": 7}, {**item, "handover_id": "x"}, "text", half, {**item, "generation": 7}):
            await handed.take(rig.env.context, central(rig.env, DEVICE, renewals=[broken]))
        await handed.take(rig.env.context, central(rig.env, DEVICE, renewals="x"))
        assert rig.lines() == ["runner.central take_failed error=response_invalid"] * 5
        assert await rig.rows() == []

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_hand_over_that_does_not_verify_is_confirmed_refused(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = rig.add(login())
        new = renewed(rig, record)
        other_record = renewed(rig, "01930000-0000-7000-8000-0000000000b1")
        other_kind = PROGRAM_KIND if rig.kind == KIND else KIND
        foreign = [renewed(rig, record, base_version=base, kind="github") for base in (0, 1)]
        refused = {
            "signed by another key": entry(rig, record, new, signer="alice"),
            "sealed for another device": entry(rig, record, new, sealed_for=OTHER),
            "another version than named": entry(rig, record, renewed(rig, record, base_version=2)),
            "another record than named": entry(rig, record, other_record),
            "a base that is another version": entry(rig, record, new, base=new),
            "records out of form": entry(rig, record, {"no": "header"}),
            "a renewal of another kind": entry(rig, record, renewed(rig, record, kind=other_kind)),
            "records of no subscription": entry(rig, record, foreign[1], base=foreign[0]),
            "the generation of another login": entry(rig, record, new, generation="0" * 64),
            "a generation signed by another key": entry(rig, record, new, generation_signer="alice"),
            "a generation out of form": {**entry(rig, record, new), "generation": "x"},
        }
        for number, (why, item) in enumerate(refused.items()):
            item["handover_id"] = f"01930000-0000-7000-8000-0000000001{number:02x}"
            await handed.take(rig.env.context, central(rig.env, DEVICE, renewals=[item]))
            assert rig.hub.confirms[-1] == {"handover_id": item["handover_id"], "outcome": "refused"}, why
        assert len(rig.hub.confirms) == len(refused)
        assert await rig.rows() == []
        assert handed.memory_for(rig.env.context).taken == {}
        # a refusal the hub did not get is told again with the next state
        unheard = entry(rig, record, new, signer="alice", handover="01930000-0000-7000-8000-0000000001ff")
        rig.hub.down = True
        await handed.take(rig.env.context, central(rig.env, DEVICE, renewals=[unheard]))
        assert unheard["handover_id"] not in handed.memory_for(rig.env.context).done
        rig.hub.down = False
        await handed.take(rig.env.context, central(rig.env, DEVICE, renewals=[unheard]))
        assert handed.memory_for(rig.env.context).done.keys() == {unheard["handover_id"]}
        assert rig.hub.confirms.pop() == {"handover_id": unheard["handover_id"], "outcome": "refused"}
        # ... and remembered only while the hub still lists it
        await handed.take(rig.env.context, central(rig.env, DEVICE))
        assert handed.memory_for(rig.env.context).done == {}
        # a sender this device's platform log does not know yet waits for the log; a decertified one is refused
        stranger = {**entry(rig, record, new), "device_id": pid("nobody")}
        await handed.take(rig.env.context, central(rig.env, DEVICE, renewals=[stranger]))
        assert (
            rig.lines()[-1] == f"runner.central take_waiting handover={stranger['handover_id']} reason=sender_unknown"
        )
        assert len(rig.hub.confirms) == len(refused)
        rig.env.world.platform.add("device_decertify", device=pid(OTHER))
        reverify(rig.env)
        gone = entry(rig, record, new)
        await handed.take(rig.env.context, central(rig.env, DEVICE, renewals=[gone]))
        assert rig.hub.confirms[-1] == {"handover_id": gone["handover_id"], "outcome": "refused"}

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_hand_over_of_an_older_runner_is_taken_as_before(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = rig.add(login())
        item = entry(rig, record, renewed(rig, record), legacy=True)
        assert "generation" not in item
        polls, desired = rig.poller(), central(rig.env, DEVICE, renewals=[item])
        await polls.tick(desired, NOW)
        await polls.tick(desired, NOW + 30)
        assert rig.records.opened(record)["token"] == codes.access_token(SEED, 7)
        assert rig.hub.confirms == [{"handover_id": item["handover_id"], "outcome": "written"}]

    run(store_dsn, body, kind)


@EVERY_KIND
@pytest.mark.parametrize("value", [[KIND], {KIND: 1}, 1, None], ids=["list", "object", "number", "none"])
@pytest.mark.parametrize("where", ["both", "record"])
def test_a_kind_that_is_no_text_is_refused_and_the_next_renewal_is_taken(
    store_dsn: str, kind: str, value: object, where: str
) -> None:
    """The sender signs the headers inside the seal, so their `kind` may be anything. One such hand-over must not stop
    the ones after it in the same tick, nor in any later one."""

    async def body(rig: Rig) -> None:
        bad, good = rig.add(login()), rig.add(login())

        def odd(record: Json) -> Json:
            return {**record, "header": {**record["header"], "kind": value}}

        base = rig.records.served[bad].record
        broken = entry(
            rig,
            bad,
            odd(renewed(rig, bad)),
            base=odd(base) if where == "both" else base,
            handover="01930000-0000-7000-8000-0000000003a1",
        )
        valid = entry(rig, good, renewed(rig, good), handover="01930000-0000-7000-8000-0000000003a2")
        polls, desired = rig.poller(), central(rig.env, DEVICE, renewals=[broken, valid])
        await polls.tick(desired, NOW)
        assert rig.hub.confirms == [{"handover_id": broken["handover_id"], "outcome": "refused"}]
        assert rig.records.opened(good)["token"] == codes.access_token(SEED, 7)  # taken and written in the same tick
        await polls.tick(desired, NOW + 30)
        assert rig.hub.confirms[1:] == [{"handover_id": valid["handover_id"], "outcome": "written"}]
        assert await rig.rows() == []

    run(store_dsn, body, kind)


@EVERY_KIND
def test_one_hand_over_that_fails_stops_no_other(store_dsn: str, kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def body(rig: Rig) -> None:
        bad, good = rig.add(login()), rig.add(login())
        first = entry(rig, bad, renewed(rig, bad), handover="01930000-0000-7000-8000-0000000003b1")
        second = entry(rig, good, renewed(rig, good), handover="01930000-0000-7000-8000-0000000003b2")
        context, desired = rig.env.context, central(rig.env, DEVICE, renewals=[first, second])
        keep = renewal._keep

        async def failing(found: Any, row: renewal.Pending) -> None:
            if row.id == bad:
                raise RuntimeError(codes.refresh_token(SEED, 7))
            await keep(found, row)

        with monkeypatch.context() as patched:
            patched.setattr(renewal, "_keep", failing)
            await handed.take(context, desired)
        memory = handed.memory_for(context)
        assert memory.taken == {second["handover_id"]: good}
        assert renewal.watched(context) == {good: None}
        assert f"runner.central take_failed handover={first['handover_id']} error=RuntimeError" in rig.lines()
        assert codes.refresh_token(SEED, 7) not in rig.env.log()  # the name of the error only
        assert rig.hub.confirms == []  # nothing is refused: the next state tries it again
        await handed.take(context, desired)
        assert memory.taken == {second["handover_id"]: good, first["handover_id"]: bad}
        # why a row went is noted once: a later row of the record is a renewal of its own
        renewal.went(context, good, "gone")
        renewal.went(context, good, "written")
        assert renewal.watched(context) == {good: "gone", bad: None}

    run(store_dsn, body, kind)


@EVERY_KIND
def test_how_a_taken_renewal_ended_is_what_the_executor_confirms(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        polls = rig.poller()
        # a newer login replaced the record meanwhile: superseded
        newer = rig.add(login())
        late = entry(rig, newer, renewed(rig, newer), handover="01930000-0000-7000-8000-0000000000c1")
        rig.add(login("another-token", "another-refresh-token-0123456789"), version=2, record_id=newer)
        # the record is gone: gone
        gone = rig.add(login())
        lost = entry(rig, gone, renewed(rig, gone), handover="01930000-0000-7000-8000-0000000000c2")
        del rig.records.served[gone]
        desired = central(rig.env, DEVICE, renewals=[late, lost])
        await polls.tick(desired, NOW)
        await polls.tick(desired, NOW + renewal.RETRY_S)
        await polls.tick(desired, NOW + 2 * renewal.RETRY_S)
        assert sorted((found["handover_id"], found["outcome"]) for found in rig.hub.confirms) == [
            (late["handover_id"], "superseded"),
            (lost["handover_id"], "gone"),
        ]
        header = rig.records.served[newer].record["header"]
        assert (header["version"], header["author"]) == (2, pid("alice"))  # the newer login stays
        assert await rig.rows() == []

    run(store_dsn, body, kind)


@EVERY_KIND
@pytest.mark.parametrize("since", ["two-edits", "mark"])
def test_a_renewal_opened_again_is_recovered_into_what_was_written_since(store_dsn: str, kind: str, since: str) -> None:
    """The hand-over holds the only copy of the rotated refresh token: two edits of the owner or the mark of a device
    that lost the race replaced the record, and the renewed login is written into it."""

    async def body(rig: Rig) -> None:
        record = rig.add(login())
        item = entry(rig, record, renewed(rig, record))
        if since == "two-edits":
            rig.add(login(name="Renamed", note="Edited twice"), version=3, record_id=record)
        else:
            left = {name: value for name, value in login().items() if "token" not in name and name != "expires_at"}
            rig.add({**left, "relogin": renewal.RELOGIN}, version=2, record_id=record)
        version = 4 if since == "two-edits" else 3
        desired = central(rig.env, DEVICE, renewals=[item])
        polls = rig.poller()
        for at in (0, renewal.RETRY_S, 2 * renewal.RETRY_S):
            await polls.tick(desired, NOW + at)
        found = rig.records.opened(record)
        tokens = (codes.access_token(SEED, 7), codes.refresh_token(SEED, 7))
        assert (found["token"], found["refresh_token"], "relogin" in found) == (*tokens, False)
        assert found["name"] == ("Renamed" if since == "two-edits" else "Team")
        assert rig.records.served[record].record["header"]["version"] == version
        assert {(done["handover_id"], done["outcome"]) for done in rig.hub.confirms} == {
            (item["handover_id"], "written")
        }
        assert await rig.rows() == []

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_renewal_opened_again_never_replaces_a_competing_one_with_a_newer_access_token(
    store_dsn: str, kind: str
) -> None:
    """Another device renewed the same version and the provider kept the refresh token (`renewal.outdated`)."""

    async def body(rig: Rig) -> None:
        record = rig.add(login())
        older = make_record(
            login(codes.access_token(SEED, 7), expires_at=time_text(NOW + 2 * LIFETIME)),
            owner=ALICE,
            kind=kind,
            version=2,
            author=OTHER,
            record_id=record,
        )
        item = entry(rig, record, older)
        rig.add(
            login(codes.access_token(SEED, 8), expires_at=time_text(NOW + 3 * LIFETIME)), version=2, record_id=record
        )
        desired = central(rig.env, DEVICE, renewals=[item])
        polls = rig.poller()
        for at in (0, renewal.RETRY_S, 2 * renewal.RETRY_S):
            await polls.tick(desired, NOW + at)
        header = rig.records.served[record].record["header"]
        assert (header["version"], header["author"]) == (2, pid("alice"))
        assert {(done["handover_id"], done["outcome"]) for done in rig.hub.confirms} == {
            (item["handover_id"], "superseded")
        }
        assert await rig.rows() == []

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_confirmation_the_hub_did_not_get_is_tried_again(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = rig.add(login())
        item = entry(rig, record, renewed(rig, record))
        desired = central(rig.env, DEVICE, renewals=[item])
        polls = rig.poller()
        await polls.tick(desired, NOW)
        rig.hub.down = True
        await polls.tick(desired, NOW + 30)
        assert handed.memory_for(rig.env.context).taken == {item["handover_id"]: record}
        assert (
            rig.lines()[-1] == f"runner.central confirm_failed handover={item['handover_id']} error=HubTransportError"
        )
        # the hub answers again, but no longer addresses the hand-over to this device: nothing is left to confirm
        rig.hub.down = False
        rig.hub.confirm_answer = (404, {"error": "not_found"})
        await polls.tick(desired, NOW + 60)
        assert handed.memory_for(rig.env.context).taken == {}
        assert rig.lines()[-1] == f"runner.central confirm_refused handover={item['handover_id']} code=not_found"
        assert len(rig.records.puts) == 1  # written once

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_confirmation_the_hub_did_not_store_is_sent_again(store_dsn: str, kind: str) -> None:
    """A hub release from before the generations answers a confirmation and stores nothing, because it does not name the
    generation: a later state still lists the hand-over, which is confirmed again and not taken again."""

    async def body(rig: Rig) -> None:
        record = rig.add(login())
        written = entry(rig, record, renewed(rig, record))
        refused = entry(
            rig, record, renewed(rig, record), signer="alice", handover="01930000-0000-7000-8000-0000000000a2"
        )
        polls = rig.poller()
        first = central(rig.env, DEVICE, renewals=[written, refused])
        for step in range(3):  # the same state again confirms nothing twice
            await polls.tick(first, NOW + 30 * step)
        told = [
            {"handover_id": refused["handover_id"], "outcome": "refused"},
            {"handover_id": written["handover_id"], "outcome": "written"},
        ]
        assert sorted(rig.hub.confirms, key=lambda found: str(found["outcome"])) == told
        later = central(rig.env, DEVICE, renewals=[written, refused])
        for step in range(3, 5):
            await polls.tick(later, NOW + 30 * step)
        assert sorted(rig.hub.confirms[2:], key=lambda found: str(found["outcome"])) == told
        assert (len(rig.records.puts), await rig.rows()) == (1, [])
        await polls.tick(central(rig.env, DEVICE), NOW + 150)
        memory = handed.memory_for(rig.env.context)
        assert (len(rig.hub.confirms), memory.done, memory.taken) == (4, {}, {})

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_hand_over_waits_while_the_platform_log_is_behind_the_hubs_head(store_dsn: str, kind: str) -> None:
    """Review 1 of PR 1028 (ADR-471): a sender certified again with new keys is decertified, or its signature fails,
    in a copy of the platform log that is behind the hub's head. The executor waits (`log_behind`) and refuses only
    at the head; without a head of the hub it never refuses on the log."""

    async def body(rig: Rig) -> None:
        record = rig.add(login())
        new = renewed(rig, record)
        context = rig.env.context
        # signed with a key this copy does not know for the sender (its new one, certified in a later entry)
        resigned = entry(rig, record, new, signer="alice", handover="01930000-0000-7000-8000-0000000002a1")
        ahead = central(rig.env, DEVICE, renewals=[resigned], platform_head=head(rig.env) + 1)
        await handed.take(context, ahead)
        unknown = central(rig.env, DEVICE, renewals=[resigned])
        del unknown["central"]["platform_head"]  # a hub that names no head: never refused on the log
        await handed.take(context, unknown)
        assert rig.hub.confirms == []
        assert rig.lines() == [
            f"runner.central take_waiting handover={resigned['handover_id']} reason=log_behind",
            f"runner.central take_waiting handover={resigned['handover_id']} reason=log_behind",
        ]
        assert handed.memory_for(context).done == {}
        # at the hub's head the same hand-over is refused
        await handed.take(context, central(rig.env, DEVICE, renewals=[resigned]))
        assert rig.hub.confirms == [{"handover_id": resigned["handover_id"], "outcome": "refused"}]
        # a sender this copy shows decertified: wait while behind, refused at the head
        rig.env.world.platform.add("device_decertify", device=pid(OTHER))
        reverify(rig.env)
        gone = entry(rig, record, new, handover="01930000-0000-7000-8000-0000000002a2")
        await handed.take(context, central(rig.env, DEVICE, renewals=[gone], platform_head=head(rig.env) + 3))
        assert rig.lines()[-1] == f"runner.central take_waiting handover={gone['handover_id']} reason=log_behind"
        assert len(rig.hub.confirms) == 1
        await handed.take(context, central(rig.env, DEVICE, renewals=[gone]))
        assert rig.hub.confirms[-1] == {"handover_id": gone["handover_id"], "outcome": "refused"}
        # behind: an entry of the hub's log this copy does not have yet, a head out of form
        found = v.secrets("tdev")
        rig.env.world.platform.add("device_invite", invite_id=found.invite_id, pk_inv=found.pk_inv, expires=v.EXPIRES)
        assert handed.behind(context, central(rig.env, DEVICE)) is True
        reverify(rig.env)
        assert handed.behind(context, central(rig.env, DEVICE)) is False
        assert handed.behind(context, central(rig.env, DEVICE, platform_head=True)) is True

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_hand_over_that_is_not_sealed_for_this_executor_is_refused_while_behind(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = rig.add(login())
        new = renewed(rig, record)
        sealed = entry(rig, record, new, sealed_for=OTHER, handover="01930000-0000-7000-8000-0000000002b1")
        await handed.take(rig.env.context, central(rig.env, DEVICE, renewals=[sealed], platform_head=head(rig.env) + 1))
        assert rig.hub.confirms == [{"handover_id": sealed["handover_id"], "outcome": "refused"}]
        # fields this device cannot bind (a record ID that is no UUIDv7) are refused as well
        made = entry(rig, record, new)
        odd = handed.Handed(
            handover="01930000-0000-7000-8000-0000000002b2",
            sender=pid(OTHER),
            subscription="01930000-0000-4000-8000-0000000002b3",
            owner=ALICE,
            base_version=1,
            sealed=made["sealed"],
            sig=made["sig"],
        )
        assert handed.opened(rig.env.context, odd) == handed.REFUSED
        assert handed.opened(rig.env.context, odd, late=True) == handed.REFUSED

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_taken_hand_over_keeps_its_outcome_until_it_is_confirmed(store_dsn: str, kind: str) -> None:
    """Review 1 of PR 1028: hand-over A of a record is taken and ended, its confirmation fails; hand-over B of the
    same record, listed meanwhile, must not be taken before A is confirmed - it would share A's outcome in `ended`, and
    A's confirmation would then take it away from B, which is confirmed with a wrong one."""

    async def body(rig: Rig) -> None:
        record = rig.add(login())
        first = entry(rig, record, renewed(rig, record), handover="01930000-0000-7000-8000-0000000002c1")
        second = entry(rig, record, renewed(rig, record), handover="01930000-0000-7000-8000-0000000002c2")
        del rig.records.served[record]  # the record is gone at the hub: both end `gone`
        polls = rig.poller()
        await polls.tick(central(rig.env, DEVICE, renewals=[first]), NOW)  # A taken and ended
        assert handed.memory_for(rig.env.context).taken == {first["handover_id"]: record}
        rig.hub.down = True
        both = central(rig.env, DEVICE, renewals=[first, second])
        await polls.tick(both, NOW + 30)  # A's confirmation fails; B is listed for the same record
        memory = handed.memory_for(rig.env.context)
        assert memory.taken == {first["handover_id"]: record}
        assert await rig.rows() == []
        rig.hub.down = False
        for step in range(2, 5):
            await polls.tick(both, NOW + 30 * step)
        assert [(found["handover_id"], found["outcome"]) for found in rig.hub.confirms] == [
            (first["handover_id"], "gone"),
            (second["handover_id"], "gone"),
        ]
        assert (handed.memory_for(rig.env.context).taken, renewal.watched(rig.env.context)) == ({}, {})

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_taken_hand_over_another_executor_closed_is_forgotten(store_dsn: str, kind: str) -> None:
    """Review 1 of PR 1028 at de5239d: a hand-over this executor took is closed by another executor (`written` closes
    every copy) and leaves `central.renewals` before this one confirmed it. It is forgotten, so a later hand-over of the
    same record is taken and confirmed - it does not wait for the closed one until the daemon restarts."""

    async def body(rig: Rig) -> None:
        record = rig.add(login())
        first = entry(rig, record, renewed(rig, record), handover="01930000-0000-7000-8000-0000000002e1")
        polls = rig.poller()
        await polls.tick(central(rig.env, DEVICE, renewals=[first]), NOW)  # taken and written (version 2)
        memory = handed.memory_for(rig.env.context)
        assert memory.taken == {first["handover_id"]: record}
        # another executor closed it meanwhile: the hub lists only a later hand-over of the same record
        later = entry(
            rig,
            record,
            renewed(rig, record, base_version=2),
            handover="01930000-0000-7000-8000-0000000002e2",
            base_version=2,
        )
        desired = central(rig.env, DEVICE, renewals=[later])
        await polls.tick(desired, NOW + 30)
        assert memory.taken == {}
        assert renewal.watched(rig.env.context) == {}
        assert f"runner.central take_closed handover={first['handover_id']} id={record}" in rig.lines()
        await polls.tick(desired, NOW + 60)  # taken and written (version 3)
        await polls.tick(desired, NOW + 90)  # confirmed
        assert rig.hub.confirms == [{"handover_id": later["handover_id"], "outcome": "written"}]
        assert rig.records.served[record].record["header"]["version"] == 3
        assert (memory.taken, renewal.watched(rig.env.context)) == ({}, {})
        # a list out of form forgets nothing
        memory.taken["01930000-0000-7000-8000-0000000002e3"] = record
        await handed.take(rig.env.context, central(rig.env, DEVICE, renewals="x"))
        assert memory.taken == {"01930000-0000-7000-8000-0000000002e3": record}

    run(store_dsn, body, kind)


@EVERY_KIND
def test_a_record_this_executor_is_writing_is_taken_after_that_write(store_dsn: str, kind: str) -> None:
    async def body(rig: Rig) -> None:
        record = await rig.pending()  # this executor's own renewal of the record, not yet written
        first = entry(rig, record, renewed(rig, record), handover="01930000-0000-7000-8000-0000000000d1")
        second = entry(rig, record, renewed(rig, record), handover="01930000-0000-7000-8000-0000000000d2")
        desired = central(rig.env, DEVICE, renewals=[first, second])
        rig.records.put_refusals = [(503, {"error": "unavailable"})]
        polls = rig.poller()
        await polls.tick(desired, DUE + renewal.RETRY_S)  # the own row is still there: nothing taken
        assert handed.memory_for(rig.env.context).taken == {}
        assert await rig.rows() == [(record, 1)]
        await polls.tick(desired, DUE + 2 * renewal.RETRY_S)  # the own renewal is written (version 2)
        assert rig.records.opened(record)["token"] == codes.access_token(SEED, 1)
        # now the first hand-over is taken; its renewal replaced the same refresh token, so the newer login wins
        await polls.tick(desired, DUE + 3 * renewal.RETRY_S)
        assert list(handed.memory_for(rig.env.context).taken) == [first["handover_id"]]
        await polls.tick(desired, DUE + 4 * renewal.RETRY_S)
        await polls.tick(desired, DUE + 5 * renewal.RETRY_S)
        await polls.tick(desired, DUE + 6 * renewal.RETRY_S)
        assert [(found["handover_id"], found["outcome"]) for found in rig.hub.confirms] == [
            (first["handover_id"], "superseded"),
            (second["handover_id"], "superseded"),
        ]
        assert rig.records.opened(record)["token"] == codes.access_token(SEED, 1)
        assert (handed.memory_for(rig.env.context).taken, renewal.watched(rig.env.context)) == ({}, {})

    run(store_dsn, body, kind)
