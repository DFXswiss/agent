"""U-RUN-model with the central model relay (ADR-538 sections 3, 3a and 4; 05-runner.md section 10.2a): on a platform
device whose hub names `relay` and whose VM runs a guest with the relay change, a start provisions the sealed grant
the hub lists for the guest's boot key and **opens no credential and builds no secret** - the runner never holds the
provider credential of the session; the renewal follows the hub's newest grant; a stale answer reports the guest's
new key; a device of an organization and an older guest keep the direct provisioning."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.model import gateways, ordered, relay
from agent_runner.model.access import Stamp, provisions
from agent_runner.model.orders import Order

from ..sessions.kit import ORG, desired, session_id
from .fallback_kit import FKit, fallback_kit, listed, order, state
from .kit import MARKERS, TOKEN, model_env, store_record, subscription_body
from .test_operator import pool_dir

KEY = "A" * 43  # 32 zero bytes, as `sessions.bootkey.reported` reads a key
NEW_KEY = base64.urlsafe_b64encode(bytes([1]) * 32).rstrip(b"=").decode()
GRANT = "01a269d0-0000-7000-8000-000000000005"
SEALED = "S" * 96


def grant(key: str = KEY, grant_id: str = GRANT) -> dict[str, str]:
    return {"grant_id": grant_id, "boot_key": key, "sealed": SEALED}


def relay_state(
    n: int, given: dict[str, Any], *, granted: dict[str, str] | None = None, **extra: Any
) -> dict[str, Any]:
    entry = listed(n, given)
    if granted is not None:
        entry["relay"] = granted
    return state(entry, central={"functions": ["relay"]}, **extra)


async def relay_golden(found: FKit, changes: tuple[str, ...] = ("ADR-538-P3-relay",)) -> None:
    async with found.env.pool.connection() as conn:
        await conn.execute("UPDATE runner.golden SET guest_changes = %s", (list(changes),))


def answer_relay(found: FKit, answer: dict[str, Any]) -> None:
    """The guest double answers the relay form as the guest of step P3 does."""
    calls = found.guest.calls

    async def put_credential(sid: str, credential: Any) -> dict[str, Any]:
        calls.append(("put_credential", (sid, dict(credential))))
        return dict(answer)

    found.guest.put_credential = put_credential  # type: ignore[method-assign,assignment]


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
        await relay_golden(found, ("ADR-538-P3-relay", "USAGE-SERVED-BY"))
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
        assert "subscription_id" not in credential  # the relay names the record with every answer (`relay.server`)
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
        values: tuple[Any, ...] = (None, {}, {"central": []}, {"central": {"functions": "relay"}})
        for value in values:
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
        # no grant for the key the guest named last: the gateway keeps what it holds, the key stays reported (the
        # outbox item is written once per key, `relay.report_key`)
        found.set_desired(relay_state(1, given))
        await gateways.refresh(env, session)
        assert len(found.credentials()) == count
        assert [b["boot_key"] for k, b in await found.kit.outbox() if k == "relay_key"] == [KEY]
        # an order without an access takes the access away as for every session
        found.set_desired(relay_state(1, order(2, None, None, reason="model_access_unavailable")))
        assert await gateways.relay_target(env, session, None) == gateways.KEEP
        no_secret(found, await found.kit.outbox())

    case(store_dsn, tmp_path, body)


def test_dfx_access_carries_the_budget_and_never_the_platform_key(store_dsn: str, tmp_path: Path) -> None:
    budget = {"platform_budget": {"usd_per_org_day": 5.0, "spent_today_by_org": {ORG: 1.0}}}

    async def body(found: FKit) -> None:
        await relay_golden(found)
        found.guest.create_answer = {"state": "sandbox_ready", "boot_key": KEY}
        answer_relay(found, {"grant": "opened", "boot_key": KEY})
        given = order(1, "platform", None)
        found.set_desired(relay_state(1, given, granted=grant(), **budget))
        report = await found.start(1, access=None)
        assert report.started, found.kit.lines
        [(sid, credential)] = found.credentials()
        assert credential["access"] == "platform"
        assert credential["relay"] == {"grant_id": GRANT, "sealed": SEALED}
        assert credential["budget"]["usd_per_day"] == 5.0
        assert {"upstream_base_url", "auth_value", "auth_header"}.isdisjoint(credential)
        # the budget comes through the platform provisioning itself, without a key: its policy fields only
        from agent_runner.model import access as access_module  # noqa: PLC0415

        keyless, budget_found = await access_module.platform_body(found.kit.session_env, ORG, None)
        assert set(keyless) == {"access", "models_allowed", "provider_allowlist", "budget"}
        assert keyless["budget"] == budget_found
        assert budget_found is not None
        assert budget_found["usd_per_day"] == 5.0
        # the renewal of DFX access carries the budget of the day with the hub's newest grant
        await found.state(sid, "idle")
        session = await found.stored(sid)
        newer = "01a269d0-0000-7000-8000-0000000000bb"
        found.set_desired(relay_state(1, given, granted=grant(grant_id=newer), **budget))
        await gateways.refresh(found.kit.session_env, session)
        renewed = found.credentials()[-1][1]
        assert (renewed["relay"]["grant_id"], renewed["budget"]["usd_per_day"]) == (newer, 5.0)
        # the ordered access of a renewal: the policy only, a spent budget refuses no renewal, no key is taken
        found.set_desired(
            relay_state(1, given, platform_budget={"usd_per_org_day": 1.0, "spent_today_by_org": {ORG: 2.0}})
        )
        resolved = await ordered.provide(found.kit.session_env, desired(1), Order(1, "platform"), start=False)
        assert resolved.credential["relay"] is None
        assert resolved.credential["access"] == "platform"
        assert {"upstream_base_url", "auth_value", "auth_header"}.isdisjoint(resolved.credential)
        no_secret(found, await found.kit.outbox())

    case(store_dsn, tmp_path, body)


def test_a_spent_budget_refuses_a_start_on_dfx_access(store_dsn: str, tmp_path: Path) -> None:
    spent = {"platform_budget": {"usd_per_org_day": 1.0, "spent_today_by_org": {ORG: 2.0}}}

    async def body(found: FKit) -> None:
        await relay_golden(found)
        found.guest.create_answer = {"state": "sandbox_ready", "boot_key": KEY}
        answer_relay(found, {"grant": "opened", "boot_key": KEY})
        found.set_desired(relay_state(1, order(1, "platform", None), granted=grant(), **spent))
        report = await found.start(1, access=None)
        assert (report.started, report.reason) == (False, "budget_exceeded")
        assert found.credentials() == []

    case(store_dsn, tmp_path, body)


def test_a_session_without_any_boot_key_keeps_its_gateway(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        from agent_runner.model.orders import parse  # noqa: PLC0415

        env = found.kit.session_env
        found.set_desired(relay_state(1, order(1, "subscription", "own")))
        session = SimpleNamespace(
            id="01a269d0-0000-7000-8000-0000000000cc",
            depth=0,
            model_access="subscription",
            org_id=ORG,
            vm_id=None,
            owner_id="",
            boot_key=None,
        )
        given = parse(order(1, "subscription", "own"))
        assert await gateways.relay_target(env, session, given) == gateways.KEEP  # type: ignore[arg-type]
        assert [kind for kind, _body in await found.kit.outbox()].count("relay_key") == 0

    case(store_dsn, tmp_path, body)


class KeyEnv:
    """A runner env double for `report_key`, `ready` and `answered`: an outbox list, a log list and a clock."""

    def __init__(self, desired: dict[str, Any] | None = None) -> None:
        self.context = SimpleNamespace()
        self.desired = desired
        self.items: list[tuple[str, dict[str, Any]]] = []
        self.lines: list[str] = []
        self.now = 0.0
        self.outbox = SimpleNamespace(enqueue=self._enqueue)

    async def _enqueue(self, _conn: object, kind: str, body: dict[str, Any]) -> None:
        self.items.append((kind, body))

    def transaction(self) -> Any:
        class Tx:
            async def __aenter__(self) -> object:
                return object()

            async def __aexit__(self, *_exc: object) -> None:
                return None

        return Tx()

    def at(self) -> str:
        return "2026-12-12T12:00:00.000Z"

    def log(self, line: str) -> None:
        self.lines.append(line)

    def clock(self) -> float:
        return self.now


@pytest.fixture
def rows(monkeypatch: pytest.MonkeyPatch) -> dict[str, str | None]:
    """The sessions' `runner.session.boot_key` for the `KeyEnv` tests: `records.get` and `records.update` on a dict."""
    from agent_runner.sessions import records  # noqa: PLC0415

    found: dict[str, str | None] = {}

    async def get(_conn: object, session_id: str) -> Any:
        return SimpleNamespace(boot_key=found[session_id]) if session_id in found else None

    async def update(_conn: object, session_id: str, **fields: Any) -> None:
        found[session_id] = fields["boot_key"]

    monkeypatch.setattr(records, "get", get)
    monkeypatch.setattr(records, "update", update)
    return found


def test_the_key_is_reported_once_per_session_and_key(rows: dict[str, str | None]) -> None:
    async def main() -> None:
        env = KeyEnv()
        await relay.report_key(env, "s1", KEY)
        await relay.report_key(env, "s1", KEY)
        await relay.report_key(env, "s1", NEW_KEY)
        assert [body["boot_key"] for _kind, body in env.items] == [KEY, NEW_KEY]
        # the current key is the session's row, never what was reported (`runner.session.boot_key`, #1029)
        rows["s1"] = KEY
        assert await relay.current_key(env, "s1") == KEY
        assert await relay.current_key(env, "s2") is None

    asyncio.run(main())


def test_ready_waits_for_the_grant_of_the_key(monkeypatch: pytest.MonkeyPatch, rows: dict[str, str | None]) -> None:
    async def main() -> None:
        env = KeyEnv({"sessions": []})
        # no key at all: nothing is reported, no grant can fit
        with pytest.raises(relay.NoGrant):
            await relay.ready(env, "s1", {"access": "platform", "relay": None}, None)
        assert env.items == []
        slept: list[float] = []

        async def sleep(seconds: float) -> None:
            slept.append(seconds)
            if len(slept) == 2:  # the hub lists the grant while the runner waits
                env.desired = {"sessions": [{"session_id": "s1", "relay": grant()}]}
            env.now += seconds

        monkeypatch.setattr(asyncio, "sleep", sleep)
        body = await relay.ready(env, "s1", {"access": "platform", "relay": None}, KEY)
        assert body == {"access": "platform", "relay": {"grant_id": GRANT, "sealed": SEALED}}
        assert slept == [relay.POLL_S, relay.POLL_S]
        # the key the session's row holds stands in for a missing key of the answer
        rows["s1"] = KEY
        assert await relay.ready(env, "s1", {"access": "platform", "relay": None}, None) == body
        # no grant within the wait: NoGrant, logged
        env.desired, env.now = {"sessions": []}, 0.0
        with pytest.raises(relay.NoGrant):
            await relay.ready(env, "s1", {"access": "platform", "relay": None}, KEY)
        assert env.now >= relay.GRANT_WAIT_S
        assert env.lines[-1] == "runner.model relay_no_grant session_id=s1"

    asyncio.run(main())


def test_the_answers_of_the_guest(rows: dict[str, str | None]) -> None:
    async def main() -> None:
        env = KeyEnv()
        rows["s1"] = KEY
        assert await relay.answered(env, "s1", {"grant": "opened", "boot_key": KEY})
        assert env.items == []
        # an older guest answers nothing: nothing was opened, no key is reported or kept
        assert not await relay.answered(env, "s1", None)
        assert not await relay.answered(env, "s1", {"grant": "nope", "boot_key": NEW_KEY})
        # a key that is no key is read as a start answer's (`sessions.bootkey.reported`): nothing is kept
        for unreadable in (7, "B" * 43, "short"):
            assert not await relay.answered(env, "s1", {"grant": "stale", "boot_key": unreadable})
        assert not await relay.answered(env, "s1", {"grant": "stale"})
        assert (env.items, rows["s1"]) == ([], KEY)
        assert env.lines.count("runner.model relay_boot_key_unreadable session_id=s1") == 3
        # the guest's control process started again: its new key is kept with the session and reported
        assert not await relay.answered(env, "s1", {"grant": "stale", "boot_key": NEW_KEY})
        assert rows["s1"] == NEW_KEY
        assert [body["boot_key"] for _kind, body in env.items] == [NEW_KEY]
        assert env.lines.count("runner.model relay_grant_stale session_id=s1") == 7

    asyncio.run(main())


def test_the_relay_target_takes_the_steps_of_the_ordered_target(store_dsn: str, tmp_path: Path) -> None:
    async def body(found: FKit) -> None:
        from agent_runner.model.orders import parse  # noqa: PLC0415

        env = found.kit.session_env
        main_session = SimpleNamespace(id="s-main", depth=0, model_access="subscription", owner_id="", vm_id=None)
        child = SimpleNamespace(id="s-child", depth=1, model_access="subscription", owner_id="", vm_id=None)
        assert await gateways.relay_target(env, main_session, None) == gateways.KEEP  # type: ignore[arg-type]
        without = parse(order(2, None, None, reason="model_access_unavailable"))
        assert await gateways.relay_target(env, main_session, without) == gateways.ORDERED  # type: ignore[arg-type]
        other_kind = parse(order(3, "platform", None))
        assert await gateways.relay_target(env, main_session, other_kind) == gateways.KEEP  # type: ignore[arg-type]
        assert await gateways.relay_target(env, child, other_kind) == gateways.MOVED  # type: ignore[arg-type]
        # the same steps as the direct path's
        for session in (main_session, child):
            for given in (without, other_kind):
                direct = await gateways.ordered_target(env, session, None, given)  # type: ignore[arg-type]
                assert await gateways.relay_target(env, session, given) == direct  # type: ignore[arg-type]

    case(store_dsn, tmp_path, body)


def test_an_order_that_does_not_serve_the_model_is_refused_on_the_relay_path(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
        count = len(found.credentials())

        def not_served(_env: Any, _desired: Any, _order: Any) -> Any:
            raise ordered.Refused("model_not_served")

        monkeypatch.setattr(ordered, "model_of", not_served)
        newer = "01a269d0-0000-7000-8000-0000000000ee"
        found.set_desired(relay_state(1, order(2, "subscription", "own"), granted=grant(grant_id=newer)))
        await gateways.refresh(found.kit.session_env, session)
        # no relay form with the new grant: the access is taken away and the refusal goes to the hub, as on the
        # direct path (`REFUSED`)
        assert len(found.credentials()) == count + 1
        withdrawn = found.credentials()[-1][1]
        assert "relay" not in withdrawn
        assert withdrawn["auth_value"] == "Bearer withdrawn"
        assert await found.kit.of_kind("access_refused") == [
            {"session_id": sid, "seq": 2, "reason": "model_not_served"}
        ]

    case(store_dsn, tmp_path, body)


def test_a_subagent_keeps_its_model_on_the_relay_path(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def body(found: FKit) -> None:
        env = found.kit.session_env
        found.set_desired(relay_state(1, order(1, "subscription", "own"), granted=grant()))
        from agent_runner.model.orders import parse  # noqa: PLC0415

        child = SimpleNamespace(
            id=session_id(),
            depth=1,
            model_access="subscription",
            owner_id="",
            vm_id=None,
            model_id="other-model",
        )
        wanted = SimpleNamespace(depth=1, session_id=session_id())
        monkeypatch.setattr(ordered, "model_of", lambda *_args: SimpleNamespace(model_id="claude-opus-5-5"))

        async def stored_key(_env: Any, session_id: str) -> str | None:
            return KEY  # the key the child's start kept in `runner.session.boot_key`

        monkeypatch.setattr(relay, "current_key", stored_key)

        async def as_is(_env: Any, desired: Any) -> Any:
            return desired

        monkeypatch.setattr(gateways, "child_model", as_is)
        given = parse(order(1, "subscription", "own"))
        assert await gateways.relay_target(env, child, given, wanted) == gateways.REFUSED  # type: ignore[arg-type]
        child.model_id = "claude-opus-5-5"
        target = await gateways.relay_target(env, child, given, wanted)  # type: ignore[arg-type]
        assert isinstance(target, tuple)

    case(store_dsn, tmp_path, body)


def test_a_further_programs_session_takes_the_hubs_model_and_allow_list_on_the_relay_path(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rule E-76: for a session of a further agent program (`Desired.program`) `relay_target` puts the hub's allow-list
    of the family into the relay form - never the first program's catalog -, the model is the hub's (`model_of` reads
    no catalog), and a subagent whose running model differs from it is still refused."""

    async def body(found: FKit) -> None:
        env = found.kit.session_env
        found.set_desired(relay_state(1, order(1, "api_key", "own"), granted=grant()))
        from agent_runner.model.orders import parse  # noqa: PLC0415
        from agent_runner.model.provision import models_of  # noqa: PLC0415
        from agent_runner.sessions.desired import Program  # noqa: PLC0415

        program = Program(
            "family-model-high",
            (("family-model-high", 524288), ("family-model-medium", 524288)),
            ("read", "edit"),
            ("run_command",),
        )
        given = parse(order(1, "api_key", "own"))
        main = SimpleNamespace(depth=0, session_id=session_id(), program=program)
        assert ordered.model_of(env, main, given).model_id == "family-model-high"  # type: ignore[arg-type]
        child = SimpleNamespace(
            id=session_id(),
            depth=1,
            model_access="api_key",
            owner_id="",
            vm_id=None,
            model_id="family-model-medium",
        )
        wanted = SimpleNamespace(depth=1, session_id=session_id(), program=program)

        async def stored_key(_env: Any, session_id: str) -> str | None:
            return KEY

        monkeypatch.setattr(relay, "current_key", stored_key)

        async def as_is(_env: Any, desired: Any) -> Any:
            return desired

        monkeypatch.setattr(gateways, "child_model", as_is)
        # a subagent that runs another model than the hub's: refused, as on every relay path
        assert await gateways.relay_target(env, child, given, wanted) == gateways.REFUSED  # type: ignore[arg-type]
        child.model_id = "family-model-high"
        target = await gateways.relay_target(env, child, given, wanted)  # type: ignore[arg-type]
        assert isinstance(target, tuple)
        form = target[1]
        assert form is not None
        assert form["models_allowed"] == program.models()  # the family's list of the hub
        assert form["models_allowed"] != models_of(env.catalog, "api_key")  # not the first program's catalog
        assert form["relay"]["grant_id"] == GRANT

    case(store_dsn, tmp_path, body)


def test_a_gateway_that_kept_its_direct_credential_reports_the_providers_answers(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect fixed in the second review: the runner decided from what the VM can take (the relay change), not from
    what the gateway holds. A session whose guest takes the relay form but whose renewal kept the direct credential
    (`relay_target` answers `KEEP`: no grant listed yet) talks to the provider directly - its refusals are reported."""
    from agent_runner import registry  # noqa: PLC0415
    from agent_runner.model import merge  # noqa: PLC0415
    from agent_runner.sessions.consume import VmJournal  # noqa: PLC0415
    from agent_runner.vm import records as vm_records  # noqa: PLC0415

    from .test_usage import consume, record  # noqa: PLC0415

    monkeypatch.setattr(merge, "WINDOW_S", 0.0)

    async def body(found: FKit) -> None:
        store_record(found.env, "claude_subscription", subscription_body())
        await relay_golden(found, ())  # started with the direct credential
        given = order(1, "subscription", "own")
        found.set_desired(relay_state(1, given))
        assert (await found.start(1, access=None)).started
        sid = session_id()
        await found.state(sid, "idle")
        session = await found.stored(sid)
        env = found.kit.session_env
        # the guest now takes the relay form, but the hub lists no grant yet: the renewal keeps the direct credential
        await relay_golden(found)
        assert await relay.applies(env, session.vm_id)
        count = len(found.credentials())
        wanted, held_order = gateways.read_order(env, session)
        assert await gateways.relay_target(env, session, held_order, wanted) == gateways.KEEP
        await gateways.refresh(env, session)
        assert len(found.credentials()) == count
        assert not relay.relayed(found.context, sid)
        row = await vm_records.get(found.env.pool, str(session.vm_id))
        assert row is not None
        found.kit.guest.emit(sid, "usage", record("claude-opus-5-5", status=401))
        await consume(found.kit, VmJournal(env, row, handlers=registry.journal_handlers()))
        observed = await found.kit.of_kind("access_observation")
        assert [(item["session_id"], item["status"]) for item in observed] == [(sid, "401")]

    case(store_dsn, tmp_path, body)


def test_a_relayed_session_goes_direct_while_the_hub_names_no_relay_and_back(store_dsn: str, tmp_path: Path) -> None:
    """Review 1 at 2b70f8de, defect 4: the hub names `relay` only while an executor that serves it is online. When the
    only one crashed, the renewal of a relayed session provisions the direct credential of its order again
    (`ordered_target`) instead of keeping the dead grant, and returns to the relay once the hub names it again."""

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
        assert relay.relayed(found.context, sid)
        assert "relay" in found.credentials()[-1][1]
        # the device's credential cache holds the owner's record as the daemon's cache refresh keeps it
        from agent_runner.credentials import cache  # noqa: PLC0415

        await cache.refresh_owner(found.context, session.owner_id or "")
        # the only executor crashed: the hub names no `relay` any more (and lists no grant of it)
        found.set_desired(state(listed(1, given), central={"functions": []}))
        count = len(found.credentials())
        await gateways.refresh(env, session)
        assert len(found.credentials()) == count + 1
        direct = found.credentials()[-1][1]
        assert "relay" not in direct
        assert direct["access"] == "subscription"
        assert not relay.relayed(found.context, sid)
        # an executor is online again: the hub names `relay` and lists its grant, the session returns to the relay
        found.set_desired(relay_state(1, given, granted=grant()))
        await gateways.refresh(env, session)
        assert len(found.credentials()) == count + 2
        assert found.credentials()[-1][1]["relay"] == {"grant_id": GRANT, "sealed": SEALED}
        assert relay.relayed(found.context, sid)

    case(store_dsn, tmp_path, body)


def test_the_usage_of_a_relayed_session_reports_nothing_about_the_access(
    store_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect fixed in review: the relay's own `401` for an ended grant reached the hub from the session's runner as
    a refusal of the owner's credential. The usage record of a relayed session reports no observation, starts no
    revocation and no reading after a limit; the record itself (the usage) is kept."""
    from agent_runner import registry  # noqa: PLC0415
    from agent_runner.model import merge, revocation  # noqa: PLC0415
    from agent_runner.quota import after_limit  # noqa: PLC0415
    from agent_runner.sessions.consume import VmJournal  # noqa: PLC0415
    from agent_runner.vm import records as vm_records  # noqa: PLC0415

    from .test_usage import consume, record  # noqa: PLC0415

    monkeypatch.setattr(merge, "WINDOW_S", 0.0)

    async def body(found: FKit) -> None:
        store_record(found.env, "claude_subscription", subscription_body())
        await relay_golden(found)
        found.guest.create_answer = {"state": "sandbox_ready", "boot_key": KEY}
        answer_relay(found, {"grant": "opened", "boot_key": KEY})
        found.set_desired(relay_state(1, order(1, "subscription", "own"), granted=grant()))
        assert (await found.start(1, access=None)).started
        sid = session_id()
        seen: list[str] = []
        monkeypatch.setattr(revocation, "observe", lambda *_args: seen.append("revocation"))
        monkeypatch.setattr(after_limit, "observe", lambda *_args: seen.append("after_limit"))
        from agent_runner.model import orders  # noqa: PLC0415

        orders.memory(found.context).held[sid] = 1  # even with an order held, nothing is reported
        session = await found.stored(sid)
        env = found.kit.session_env
        assert relay.relayed(found.context, sid)  # the gateway holds the relay form
        assert not relay.relayed(None, sid)
        assert not relay.relayed(found.context, "another-session")
        row = await vm_records.get(found.env.pool, str(session.vm_id))
        assert row is not None
        reader = VmJournal(env, row, handlers=registry.journal_handlers())
        # the relay's own refusal of an ended grant, as the guest's gateway journals it
        found.kit.guest.emit(sid, "usage", record("claude-opus-5-5", status=401))
        await consume(found.kit, reader)
        assert len(await found.kit.of_kind("usage")) == 1  # the usage itself is kept
        assert await found.kit.of_kind("access_observation") == []
        assert seen == []

    case(store_dsn, tmp_path, body)
