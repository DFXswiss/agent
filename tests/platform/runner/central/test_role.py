"""U-RUN-central (role; rule E-62, ADR-538 section 1, step P2): the installation's role, the hub's flag and this
device's own check of the central certificates against the root key and the platform log it verified."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.central import role
from agent_runner.config import environment, load_config
from agent_runner.crypto.log import vectors as v
from agent_runner.errors import RunnerError
from agent_runner.orgs.book import book_for
from agent_runner.sync import ws
from agent_runner.vm import heartbeat

from ..credentials.kit import kit_env
from .kit import DEVICE, OTHER, Env, central, certificate, pid, reverify, world_with_other


def test_the_installation_names_its_role() -> None:
    assert role.installed(SimpleNamespace(config=SimpleNamespace(central_executor=True))) is True
    for context in (SimpleNamespace(config=SimpleNamespace(central_executor=False)), SimpleNamespace(), None):
        assert role.installed(context) is False
    assert role.installed(SimpleNamespace(config=SimpleNamespace(central_executor="on"))) is False


def test_the_setting_is_on_or_off_and_never_on_an_organizations_device() -> None:
    def load(value: str | None, kind: str = "platform") -> Any:
        env = {} if value is None else {"AGENT_RUNNER_CENTRAL_EXECUTOR": value}
        return load_config(env, platform="darwin", require=frozenset(), device_kind=kind)  # type: ignore[arg-type]

    assert load(None).central_executor is False
    assert load("off").central_executor is False
    on = load("on")
    assert on.central_executor is True
    # a central executor runs no session VM: its warm pool is empty
    assert (on.pool_size, load(None).pool_size) == (0, 1)
    for value, kind in (("yes", "platform"), ("1", "platform"), ("on", "org")):
        with pytest.raises(RunnerError, match="config_invalid") as refused:
            load(value, kind)
        assert (refused.value.code, refused.value.name) == ("config_invalid", "CENTRAL_EXECUTOR")
    assert load("off", "org").central_executor is False


def test_the_setting_is_written_into_the_service_environment() -> None:
    on = load_config(
        {"AGENT_RUNNER_CENTRAL_EXECUTOR": "on"}, platform="darwin", require=frozenset(), device_kind="platform"
    )
    assert environment(on)["AGENT_RUNNER_CENTRAL_EXECUTOR"] == "on"
    off = load_config({}, platform="darwin", require=frozenset(), device_kind="platform")
    assert "AGENT_RUNNER_CENTRAL_EXECUTOR" not in environment(off)


def test_a_central_executor_announces_what_it_takes_and_no_capacity() -> None:
    plain = SimpleNamespace(config=SimpleNamespace(login_argv=None, central_executor=False, home=None))
    central_context = SimpleNamespace(config=SimpleNamespace(login_argv=None, central_executor=True, home=None))
    assert not set(ws.CENTRAL_FEATURES) & set(ws.features(plain))
    assert set(ws.CENTRAL_FEATURES) <= set(ws.features(central_context))
    assert ws.CENTRAL_FEATURES == ("central.requests", "central.measurement")
    # no VM capacity, whatever the VM manager would say (none exists in this context)
    found = asyncio.run(heartbeat.capacity(central_context))
    assert found == {
        "vm_memory_budget_mib": 0,
        "vm_memory_used_mib": 0,
        "vm_slots_total": 0,
        "vm_slots_free": 0,
        "pool_ready": 0,
    }
    assert found is not heartbeat.NO_CAPACITY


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
            # this installation acts only with the setting and a certificate that names it
            both = central(env, OTHER, DEVICE)
            assert sorted(role.executors(env.context, both)) == sorted([pid(OTHER), pid(DEVICE)])
            env.context.config.central_executor = False
            assert role.acting(env.context, both) is False
            env.context.config.central_executor = True
            assert role.acting(env.context, both) is True
            assert role.acting(env.context, desired) is False
            # a decertified device loses the role at once
            env.world.platform.add("device_decertify", device=pid(OTHER))
            reverify(env)
            assert list(role.executors(env.context, both)) == [pid(DEVICE)]

    asyncio.run(body())


def certs(desired: dict[str, Any]) -> list[Any]:
    return list(desired["central"]["certificates"])


def test_without_a_verified_platform_log_nobody_is_an_executor(store_dsn: str) -> None:
    async def body() -> None:
        async with kit_env(store_dsn, world_with_other(), verified=False) as env:
            assert book_for(env.context).platform_state is None
            assert role.executors(env.context, central(env, OTHER)) == {}

    asyncio.run(body())


def test_the_kit_env_is_a_platform_device(store_dsn: str) -> None:
    async def body() -> None:
        async with kit_env(store_dsn, world_with_other()) as env:
            checked: Env = env
            assert checked.context.identity.device.kind == "platform"

    asyncio.run(body())
