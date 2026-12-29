"""U-RUN-central (role; rule E-62, ADR-538 section 1, step P2): the hub's flag and this device's own check of the
central certificates against the root key and the platform log it verified - which also decides whether this
installation is a central executor, without any setting of its own (ADR-820 section 3)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.central import renewals, role
from agent_runner.config import load_config
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.crypto.log import vectors as v
from agent_runner.errors import RunnerError
from agent_runner.model import gateways
from agent_runner.orgs.book import book_for
from agent_runner.sync import ws
from agent_runner.vm import heartbeat

from ..credentials.kit import kit_env
from .kit import DEVICE, OTHER, Env, central, certificate, pid, reverify, world_with_other


def test_there_is_no_setting_of_the_role() -> None:
    """The root names the central executor and the hub sends the certificate; a setting of the installation would be a
    local role switch (ADR-820 section 3), so the former `CENTRAL_EXECUTOR` is refused like every unknown setting."""
    for value in ("on", "off"):
        with pytest.raises(RunnerError, match="config_invalid") as refused:
            load_config({"AGENT_RUNNER_CENTRAL_EXECUTOR": value}, platform="darwin", require=frozenset())
        assert refused.value.name == "CENTRAL_EXECUTOR"
    assert load_config({}, platform="darwin", require=frozenset()).pool_size == 1
    assert not hasattr(load_config({}, platform="darwin", require=frozenset()), "central_executor")


def test_every_runner_announces_what_a_central_executor_takes() -> None:
    """A capability of the release: the hub uses it only for a device a valid central certificate names."""
    plain = SimpleNamespace(config=SimpleNamespace(login_argv=None, home=None))
    assert ws.CENTRAL_FEATURES == (
        "central.requests",
        "central.measurement",
        "central.program_renewal",
        "central.renewal_freshness",
        "central.revocation",
    )
    assert ws.features(plain)[-5:] == ws.CENTRAL_FEATURES
    assert ws.features(None)[-5:] == ws.CENTRAL_FEATURES


def test_the_capacity_follows_the_role(monkeypatch: pytest.MonkeyPatch) -> None:
    """While a valid certificate names this installation it reports no VM capacity, whatever the VM manager would
    say; otherwise the manager's report."""
    reported = {"pool_ready": 3}

    class Manager:
        async def report(self, measure: bool) -> dict[str, object]:
            return {**reported, "measured": measure}

    monkeypatch.setattr(heartbeat, "manager_for", lambda _context: Manager())
    context = SimpleNamespace()
    acting = [True]
    monkeypatch.setattr(role, "current", lambda found: found is context and acting[0])
    found = asyncio.run(heartbeat.capacity(context))
    assert found == {
        "vm_memory_budget_mib": 0,
        "vm_memory_used_mib": 0,
        "pool_ready": 0,
    }
    assert found is not heartbeat.NO_CAPACITY
    acting[0] = False
    assert asyncio.run(heartbeat.capacity(context, regular=False)) == {"pool_ready": 3, "measured": False}


def test_the_flag_of_the_desired_state() -> None:
    assert role.section(None) == {}
    assert role.section({}) == {}
    assert role.section({"central": "x"}) == {}
    desired = {"central": {"functions": ["measurement", "requests", 7]}}
    assert role.section(desired) == desired["central"]
    assert role.functions(desired) == frozenset({"measurement", "requests"})
    out_of_form: tuple[dict[str, Any] | None, ...] = (None, {}, {"central": {}}, {"central": {"functions": "x"}})
    for broken in out_of_form:
        assert role.functions(broken) == frozenset()


def test_only_a_certificate_this_device_confirms_names_an_executor(store_dsn: str) -> None:
    async def body() -> None:
        async with kit_env(store_dsn, world_with_other()) as env:
            desired = central(env, OTHER)
            found = role.executors(env.context, desired)
            assert list(found) == [pid(OTHER)]
            executor = found[pid(OTHER)]
            keys = v.identity(OTHER)
            assert (executor.device, executor.kem, executor.sig) == (pid(OTHER), keys.kem_public(), keys.sig_public())
            assert executor.seq == book_for(env.context).platform_state.devices[pid(OTHER)]  # type: ignore[union-attr]
            # another signer, a certificate from before the device's certification, one out of form, an unknown device
            certified = book_for(env.context).platform_state.devices[pid(OTHER)]  # type: ignore[union-attr]
            refused = [
                certificate(env, OTHER, root="alice"),
                certificate(env, OTHER, seq=certified - 1),
                {"cert": {"device": pid(OTHER)}},
                certificate(env, "nobody"),
            ]
            for item in refused:
                assert role.executors(env.context, {"central": {"certificates": [item]}}) == {}
            assert list(role.executors(env.context, {"central": {"certificates": [*refused, *certs(desired)]}})) == [
                pid(OTHER)
            ]
            for broken in (None, {}, {"central": {"certificates": "x"}}):
                assert role.executors(env.context, broken) == {}
            # this installation acts exactly while a certificate it confirms names it
            both = central(env, OTHER, DEVICE)
            assert sorted(role.executors(env.context, both)) == sorted([pid(OTHER), pid(DEVICE)])
            assert role.acting(env.context, both) is True
            assert role.acting(env.context, desired) is False
            assert role.acting(env.context, None) is False
            # a decertified device loses the role at once
            env.world.platform.add("device_decertify", device=pid(OTHER))
            reverify(env)
            assert list(role.executors(env.context, both)) == [pid(DEVICE)]

    asyncio.run(body())


def certs(desired: dict[str, Any]) -> list[Any]:
    return list(desired["central"]["certificates"])


def test_the_role_needs_this_devices_own_keys_and_a_platform_copy_that_runs(store_dsn: str) -> None:
    """A certificate of this device ID with another installation's keys in the log, a stopped platform copy and a
    device of an organization never act (ADR-538 section 6, D-538-1)."""

    async def body() -> None:
        async with kit_env(store_dsn, world_with_other()) as env:
            book = book_for(env.context)
            both = central(env, OTHER, DEVICE)
            state = book.platform_state
            own, stranger = v.identity(DEVICE), v.identity(OTHER)

            def identity(kem: bytes, sig: bytes) -> Any:
                keys = SimpleNamespace(kem_public=b64(kem), sig_public=b64(sig))
                return SimpleNamespace(device=SimpleNamespace(device_id=pid(DEVICE)), keys=keys)

            mine = identity(own.kem_public(), own.sig_public())
            assert role.names(book.root, state, both, mine) is True
            assert role.names(book.root, state, both, identity(stranger.kem_public(), own.sig_public())) is False
            assert role.names(book.root, state, both, identity(own.kem_public(), stranger.sig_public())) is False
            assert role.names(book.root, state, central(env, OTHER), mine) is False
            book.platform_stopped = "log_fork"
            assert role.acting(env.context, both) is False
            book.platform_stopped = None
            assert role.acting(env.context, both) is True
            book.kind = "org"
            assert role.acting(env.context, both) is False
            book.kind = "platform"

    asyncio.run(body())


def b64(raw: bytes) -> str:
    return b64u_encode(raw)


def test_the_current_role_is_the_one_of_the_last_desired_state(store_dsn: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """`role.current`: by the desired state of the last reconcile; none before it (no session service yet)."""

    async def body() -> None:
        async with kit_env(store_dsn, world_with_other()) as env:
            assert role.current(env.context) is False  # no session service yet
            service = SimpleNamespace(env=SimpleNamespace(desired=None))
            monkeypatch.setattr(
                gateways, "running_service", lambda context: service if context is env.context else None
            )
            assert role.current(env.context) is False  # no desired state yet
            service.env.desired = central(env, OTHER)
            assert role.current(env.context) is False
            service.env.desired = central(env, OTHER, DEVICE)
            assert role.current(env.context) is True

    asyncio.run(body())


def test_without_a_verified_platform_log_nobody_is_an_executor(store_dsn: str) -> None:
    async def body() -> None:
        async with kit_env(store_dsn, world_with_other(), verified=False) as env:
            assert book_for(env.context).platform_state is None
            assert role.executors(env.context, central(env, OTHER)) == {}
            assert role.acting(env.context, central(env, OTHER, DEVICE)) is False
            assert renewals.behind(env.context, central(env, OTHER)) is True  # no copy is behind every head

    asyncio.run(body())


def test_the_kit_env_is_a_platform_device(store_dsn: str) -> None:
    async def body() -> None:
        async with kit_env(store_dsn, world_with_other()) as env:
            checked: Env = env
            assert checked.context.identity.device.kind == "platform"

    asyncio.run(body())
