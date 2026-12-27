"""U-RUN-model (KOR-75, ADR-103 section 1): towards a hub whose device state has `subscriptions.api >= 2` a `usage`
item names the subscription record that served the request (`model.served`): the one the guest's record names, which
every delivered credential carries for a guest with the change `USAGE-SERVED-BY` - the owner's own record, the record of
a shared pool entry `sub-<id>` or of the second program's order. The usage of a subscription a session left meanwhile
still counts for it (Review 2 of #3249). Nothing is guessed: a record that names none - a token file of the operator,
another access, an older guest, an entry from before the change - is attributed to no subscription; an older hub gets no
`subscription_id`."""

from __future__ import annotations

import asyncio
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.model import access, gateways, operator, ordered, orders, served
from agent_runner.model.operator import Entry, Use
from agent_runner.subagents import guest_features

from ..sessions.kit import ORG, desired
from .fallback_kit import FKit, fallback_kit, listed, order, session_id, state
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
from .test_operator import pool_dir, token
from .test_usage import TOKENS, consume, immediate_usage, record, run, started

USAGE_API: dict[str, Any] = {"subscriptions": {"api": 2, "shared": []}}
RECORD = "01930050-0000-7000-8000-000000000050"
SHARED = orders.SHARED_PREFIX + RECORD
__all__ = ["immediate_usage"]  # one `usage` item per record (KOR-35): the autouse fixture of test_usage.py


def case(store_dsn: str, tmp_path: Path, body: Any) -> None:
    async def main() -> None:
        async with model_env(store_dsn) as env, fallback_kit(env, pool_dir(tmp_path)) as found:
            await body(found)

    asyncio.run(main())


def stamp(**fields: Any) -> access.Stamp:
    return access.Stamp(**{"access": "subscription", "owner_id": ALICE, **fields})


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        (stamp(opened=RECORD), RECORD),  # the owner's own of the first program
        (stamp(record=RECORD), RECORD),  # a login of the second program, the owner's or the organization's
        (stamp(operator=(SHARED, (0, 0, 1, 0))), RECORD),  # a shared subscription of the pool
        (stamp(operator=("sub-x", (0, 0, 1, 0))), None),
        (stamp(operator=("team", (0, 0, 1, 0)), opened=RECORD), None),  # a token file of the operator is no record
        (stamp(opened="own-a"), None),
        (stamp(), None),
        (stamp(access="api_key", opened=RECORD), None),
        (stamp(access="platform"), None),
    ],
)
def test_the_record_a_provisioning_was_opened_from(given: access.Stamp, expected: str | None) -> None:
    assert served.record_of(given) == expected


def test_a_credential_names_its_record_only_to_a_guest_that_knows_the_field(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[Any, Any]] = []
    knows = [True]

    async def current_guest(_db: Any, vm_id: str | None, change: Any) -> bool:
        asked.append((vm_id, change))
        return knows[0]

    monkeypatch.setattr(guest_features, "current_guest", current_guest)
    env, body = SimpleNamespace(db=None), {"access": "subscription"}

    def marked(given: access.Stamp, credential: dict[str, Any]) -> Any:
        return asyncio.run(served.marked(env, "vm-1", given, credential))

    assert marked(stamp(opened=RECORD), body) == {**body, "subscription_id": RECORD}
    assert body == {"access": "subscription"}  # the given body stays as it is
    assert asked == [("vm-1", guest_features.SERVED_BY)]
    knows[0] = False
    assert marked(stamp(opened=RECORD), body) is body
    knows[0] = True
    assert marked(stamp(), body) is body
    # the relay form: the relay names the record with every answer, since its order may change under one grant
    relayed = {"relay": {"grant_id": RECORD}}
    assert marked(stamp(opened=RECORD, grant=RECORD), relayed) is relayed


def test_the_record_a_usage_record_names() -> None:
    assert served.named({"subscription_id": RECORD}) == RECORD
    for malformed in (None, 5, "", "own-a", RECORD.upper() + "\n", [RECORD]):
        assert served.named({"subscription_id": malformed}) is None
    assert served.named({}) is None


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
        # B, the organization's: an entry of the pool for the first program, the ordered record for the second one

        async def read(_context: Any, _pool: Any, shared: str, _owner: str) -> bool:
            return shared == RECORD

        async def org_opened(_context: Any, _org: str, _kind: str, _record: str) -> tuple[str, str, int]:
            return token(8), OPENAI_ACCOUNT, 1

        monkeypatch.setattr(operator, "_shared_entry", read)
        monkeypatch.setattr(ordered, "_org_opened", org_opened)
        found.pool.shared[SHARED] = Entry((0, 0, 1, 0), token(7), None)
        found.pool.uses[SHARED] = Use(ALICE, False, frozenset({ORG}), 1)
        shared = {"api": 6, "shared": [{"subscription_id": RECORD, "owner_id": ALICE, "orgs": [ORG]}]}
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
        await found.env.sync.pusher.drain()  # the hub checks the items against contracts/outbox/usage.json

    case(store_dsn, tmp_path, body)


def test_a_renewal_names_the_record_it_was_opened_from(store_dsn: str, tmp_path: Path) -> None:
    """The renewal of the owner's own first-program record (`gateways._opened_target`) names it as the start does."""

    async def body(found: FKit) -> None:
        from agent_runner.credentials import cache  # noqa: PLC0415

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


def test_an_older_guest_gets_no_record_and_its_usage_names_none(store_dsn: str) -> None:
    async def body(env: Env) -> None:
        found, reader = await started(env, "subscription")
        found.session_env.desired = USAGE_API
        [credential] = [value for name, value in found.guest.calls if name == "put_credential"]
        assert "subscription_id" not in credential[1]  # its contract is closed: the field would refuse the credential
        found.guest.emit(session_id(), "usage", record(FLASH, **TOKENS))
        await consume(found, reader)
        found.session_env.desired = None  # an older hub gets no field at all
        found.guest.emit(session_id(), "usage", record(FLASH, **TOKENS, subscription_id=RECORD))
        await consume(found, reader)
        items = await found.of_kind("usage")
        assert [item.get("subscription_id", "absent") for item in items] == [None, "absent"]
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
