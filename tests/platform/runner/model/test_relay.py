"""U-RUN-model with the central model relay (ADR-538 sections 3, 3a and 4; 05-runner.md section 10.2a): on a platform
device whose hub names `relay` and whose VM runs a guest with the relay change, a start provisions the sealed grant
the hub lists for the guest's boot key and **opens no credential and builds no secret** - the runner never holds the
provider credential of the session; the renewal follows the hub's newest grant; a stale answer reports the guest's
new key; a device of an organization and an older guest keep the direct provisioning."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.model import gateways, relay
from agent_runner.model.access import Stamp, provisions

from ..sessions.kit import session_id
from .fallback_kit import FKit, fallback_kit, listed, order, state
from .kit import MARKERS, TOKEN, model_env, store_record, subscription_body
from .test_operator import pool_dir

KEY = "A" * 43
NEW_KEY = "B" * 43
GRANT = "01a269d0-0000-7000-8000-000000000005"
SEALED = "S" * 96


def grant(key: str = KEY, grant_id: str = GRANT) -> dict[str, str]:
    return {"grant_id": grant_id, "boot_key": key, "sealed": SEALED}


def relay_state(n: int, given: dict[str, Any], *, granted: dict[str, str] | None = None) -> dict[str, Any]:
    entry = listed(n, given)
    if granted is not None:
        entry["relay"] = granted
    return state(entry, central={"functions": ["relay"]})


async def relay_golden(found: FKit, changes: tuple[str, ...] = ("ADR-538-P3-relay",)) -> None:
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = %s", (list(changes),))


def answer_relay(found: FKit, answer: dict[str, Any]) -> None:
    """The guest double answers the relay form as the guest of step P3 does."""
    calls = found.guest.calls

    async def put_credential(sid: str, credential: Any) -> dict[str, Any]:
        calls.append(("put_credential", (sid, dict(credential))))
        return dict(answer)

    found.guest.put_credential = put_credential  # type: ignore[method-assign]


def case(store_dsn: str, tmp_path: Path, body: Any) -> None:
    async def main() -> None:
        async with model_env(store_dsn) as env, fallback_kit(env, pool_dir(tmp_path)) as found:
            await body(found)

    asyncio.run(main())


def no_secret(found: FKit, items: list[tuple[str, dict[str, Any]]]) -> None:
    """The proof of this suite: no provider credential in any provisioning, outbox item or log line of the runner."""
    text = json.dumps([body for _sid, body in found.credentials()]) + json.dumps(items) + "\n".join(found.kit.lines)
    assert TOKEN not in text
    assert not any(marker in text for marker in MARKERS)


def test_a_start_carries_the_sealed_grant_and_no_credential(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        store_record(found.env, "claude_subscription", subscription_body())
        await relay_golden(found)
        found.guest.create_answer = {"state": "sandbox_ready", "boot_key": KEY}
        answer_relay(found, {"grant": "opened", "boot_key": KEY})
        given = order(1, "subscription", "own")
        found.set_desired(relay_state(1, given, granted=grant()))
        report = await found.start(1, access=None)
        assert report.started, found.kit.lines
        [(sid, credential)] = found.credentials()
        assert sid == session_id()
        assert credential["relay"] == {"grant_id": GRANT, "sealed": SEALED}
        assert credential["access"] == "subscription"
        assert {"upstream_base_url", "auth_value", "auth_header"}.isdisjoint(credential)
        items = await found.kit.outbox()
        assert (
            "relay_key",
            {"session_id": sid, "boot_key": KEY, "at": items[[k for k, _ in items].index("relay_key")][1]["at"]},
        ) in items
        no_secret(found, items)
        # the relay reports what the provider answered: the runner keeps no order for observations of this session
        from agent_runner.model import orders  # noqa: PLC0415

        assert sid not in orders.memory(found.context).held

    case(store_dsn, tmp_path, body)


def test_a_start_without_a_grant_for_the_key_fails_without_access(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(relay, "GRANT_WAIT_S", 0.0)
    monkeypatch.setattr(relay, "POLL_S", 0.0)

    async def body(found: FKit) -> None:
        await relay_golden(found)
        found.guest.create_answer = {"state": "sandbox_ready", "boot_key": KEY}
        found.set_desired(relay_state(1, order(1, "subscription", "own"), granted=grant(NEW_KEY)))
        report = await found.start(1, access=None)
        assert not report.started
        assert found.credentials() == []
        no_secret(found, await found.kit.outbox())

    case(store_dsn, tmp_path, body)


def test_a_stale_answer_fails_the_start_and_reports_the_new_key(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        await relay_golden(found)
        found.guest.create_answer = {"state": "sandbox_ready", "boot_key": KEY}
        answer_relay(found, {"grant": "stale", "boot_key": NEW_KEY})
        found.set_desired(relay_state(1, order(1, "subscription", "own"), granted=grant()))
        report = await found.start(1, access=None)
        assert not report.started
        keys = [b["boot_key"] for k, b in await found.kit.outbox() if k == "relay_key"]
        assert keys == [KEY, NEW_KEY]

    case(store_dsn, tmp_path, body)


def test_an_older_guest_keeps_the_direct_provisioning(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        store_record(found.env, "claude_subscription", subscription_body())
        await relay_golden(found, ())
        found.set_desired(relay_state(1, order(1, "subscription", "own"), granted=grant()))
        report = await found.start(1, access=None)
        assert report.started
        [(_sid, credential)] = found.credentials()
        assert "relay" not in credential
        assert credential["auth_value"] == f"Bearer {TOKEN}"

    case(store_dsn, tmp_path, body)


def test_the_relay_needs_the_hubs_function_and_a_platform_device() -> None:
    async def main() -> None:
        env = SimpleNamespace(device_kind="org", desired={"central": {"functions": ["relay"]}}, db=None)
        assert not await relay.applies(env, "vm-1")
        env.device_kind = "platform"
        assert not await relay.applies(env, None)
        env.desired = {"central": {"functions": ["operations"]}}
        assert not await relay.applies(env, "vm-1")
        for value in (None, {}, {"central": []}, {"central": {"functions": "relay"}}):
            assert not relay.central(value)

    asyncio.run(main())


def test_the_grant_of_the_key_only() -> None:
    env = SimpleNamespace(desired={"sessions": [{"session_id": "s1", "relay": grant()}, "x"]})
    assert relay.grant_of(env, "s1", KEY) == grant()
    assert relay.grant_of(env, "s1", NEW_KEY) is None
    assert relay.grant_of(env, "s1", None) is None
    assert relay.grant_of(env, "s2", KEY) is None
    env.desired = {"sessions": [{"session_id": "s1", "relay": {"grant_id": 1, "boot_key": KEY, "sealed": SEALED}}]}
    assert relay.grant_of(env, "s1", KEY) is None
    env.desired = None
    assert relay.grant_of(env, "s1", KEY) is None


def test_the_relay_form_drops_nothing_of_the_policy() -> None:
    placeholder = relay.placeholder(
        "platform", {"models_allowed": [], "budget": {"usd_per_day": 1, "spent_usd": 0}, "x": 1}
    )
    assert placeholder == {
        "models_allowed": [],
        "budget": {"usd_per_day": 1, "spent_usd": 0},
        "access": "platform",
        "relay": None,
    }
    assert relay.form(placeholder, grant()) == {
        "models_allowed": [],
        "budget": {"usd_per_day": 1, "spent_usd": 0},
        "access": "platform",
        "relay": {"grant_id": GRANT, "sealed": SEALED},
    }


def test_the_renewal_follows_the_hubs_newest_grant(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        store_record(found.env, "claude_subscription", subscription_body())
        await relay_golden(found)
        found.guest.create_answer = {"state": "sandbox_ready", "boot_key": KEY}
        answer_relay(found, {"grant": "opened", "boot_key": KEY})
        given = order(1, "subscription", "own")
        found.set_desired(relay_state(1, given, granted=grant()))
        assert (await found.start(1, access=None)).started
        sid = session_id()
        await found.state(sid, "idle")
        session = await found.stored(sid)
        env = found.kit.session_env
        # the hub lists a newer grant (the executor sealed again): the renewal provisions it, opening nothing
        newer = "01a269d0-0000-7000-8000-0000000000aa"
        found.set_desired(relay_state(1, given, granted=grant(grant_id=newer)))
        await gateways.refresh(env, session)
        assert found.credentials()[-1][1]["relay"]["grant_id"] == newer
        assert provisions(found.context).stamps[sid] == Stamp(
            access="subscription", owner_id=session.owner_id or "", grant=newer
        )
        # the same grant again: nothing is provisioned
        count = len(found.credentials())
        await gateways.refresh(env, session)
        assert len(found.credentials()) == count
        # no grant for the key the guest named last: the gateway keeps what it holds, the key is reported again
        relay.memory(found.context).reported.pop(sid)
        found.set_desired(relay_state(1, given))
        await gateways.refresh(env, session)
        assert len(found.credentials()) == count
        # an order without an access takes the access away as for every session
        found.set_desired(relay_state(1, order(2, None, None, reason="model_access_unavailable")))
        assert await gateways.relay_target(env, session, None) == gateways.KEEP
        no_secret(found, await found.kit.outbox())

    case(store_dsn, tmp_path, body)


def test_the_relay_target_of_the_orders() -> None:
    async def main() -> None:
        from agent_runner.model.orders import Order, parse  # noqa: PLC0415

        env: Any = SimpleNamespace()
        main_session = SimpleNamespace(depth=0, model_access="subscription")
        child = SimpleNamespace(depth=1, model_access="subscription")
        without = parse(order(2, None, None, reason="model_access_unavailable"))
        assert isinstance(without, Order)
        assert await gateways.relay_target(env, main_session, without) == gateways.ORDERED  # type: ignore[arg-type]
        other_kind = parse(order(3, "platform", None))
        assert await gateways.relay_target(env, main_session, other_kind) == gateways.KEEP  # type: ignore[arg-type]
        assert await gateways.relay_target(env, child, other_kind) == gateways.MOVED  # type: ignore[arg-type]

    asyncio.run(main())
