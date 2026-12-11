"""U-RUN-vault-vm (ADR-904 decision 3, stage S1c): vault items placed into a work VM job or a test run
(`agent_runner.vaultuse.vm`).

- each item is asked from the hub with the tool of its form (`work_env` / `test_env` for the environment, `vm_file` for
  a file) and opened on the device; the value placed is the kind's secret, never printed;
- the hub's refusals reach the session with the reason and the owner's remedy, also the missing release (`vm`); a kind
  that cannot be placed and a value that cannot be an environment variable are refused before anything is placed;
- the formal checks: distinct names, none also in `env`.

Unit runs against the credential rig's hub (contract-checked `POST /v1/device/vault/items/{id}/use`), verified org logs
and a real store."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from agent_runner.operations.extensions import CheckFailed
from agent_runner.vaultuse import item, vm
from tests.platform.runner.credentials.kit import Env, kit_env, pid

from .kit import KEY, PASSWORD, api_key_body, login_body, record, serve_use, store_key, use_answer, world_with_agent

SESSION = pid("session/one")
NOTE = "-----BEGIN KEY-----\nabc0123456789\n-----END KEY-----\n"
FIRST, SECOND, THIRD = pid("vault/item/one"), pid("vault/item/two"), pid("vault/item/three")


def run(dsn: str, body: Callable[[Env], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn, world_with_agent()) as env:
            await store_key(env, "wg")
            await body(env)

    asyncio.run(main())


def note_body(text: str = NOTE) -> dict[str, Any]:
    return {"name": "Cloud key file", "fields": {"text": text}}


def test_each_item_is_placed_with_the_tool_of_its_form(store_dsn: str) -> None:
    async def run_it(env: Env) -> None:
        answers = [
            (200, use_answer(record(api_key_body(), item_id=FIRST))),
            (200, use_answer(record(login_body(), kind="login", item_id=SECOND))),
            (200, use_answer(record(note_body(), kind="secure_note", item_id=THIRD))),
        ]
        seen = serve_use(env.hub, answers)
        entries = [
            {"item": FIRST, "name": "API_TOKEN"},
            {"item": SECOND, "name": "PASSWORD_FILE", "as": "file"},
            {"item": THIRD, "name": "CLOUD_KEY", "as": "env"},
        ]
        placed = await vm.place(env.context, SESSION, entries, vm.TEST_ENV)
        assert [item.spec() for item in placed] == [
            {"name": "API_TOKEN", "value": KEY, "as": "env"},
            {"name": "PASSWORD_FILE", "value": PASSWORD, "as": "file"},
            {"name": "CLOUD_KEY", "value": NOTE, "as": "env"},
        ]
        assert seen == [
            (FIRST, {"session_id": SESSION, "tool": "test_env"}),
            (SECOND, {"session_id": SESSION, "tool": "vm_file"}),
            (THIRD, {"session_id": SESSION, "tool": "test_env"}),
        ]
        assert all(KEY not in repr(item) and PASSWORD not in repr(item) for item in placed)
        assert KEY not in env.log()
        assert PASSWORD not in env.log()

    run(store_dsn, run_it)


async def _refused(env: Env, entries: list[dict[str, Any]], tool: str = vm.WORK_ENV) -> CheckFailed:
    with pytest.raises(CheckFailed) as refused:
        await vm.place(env.context, SESSION, entries, tool)
    return refused.value


@pytest.mark.parametrize(("reason", "message"), [*vm.WORDS.reasons.items(), (None, vm.WORDS.central)])
def test_the_hubs_refusal_names_its_reason_and_the_remedy(store_dsn: str, reason: str | None, message: str) -> None:
    async def run_it(env: Env) -> None:
        detail = {} if reason is None else {"reason": reason}
        serve_use(env.hub, [(403, {"error": "forbidden", **({"detail": detail} if detail else {})})])
        refused = await _refused(env, [{"item": FIRST, "name": "TOKEN"}])
        assert (refused.code, refused.message) == ("rights_denied", message)
        assert message.isascii()

    run(store_dsn, run_it)


def test_the_missing_release_names_the_command_of_the_owner() -> None:
    assert "agent-platform vault vm" in vm.WORDS.reasons["vm"]
    assert "nothing was placed" in vm.WORDS.central


def test_the_device_decides_no_kind_and_opens_none_without_a_value(store_dsn: str) -> None:
    """The hub refuses a kind a VM cannot take (reason `kind`, its sentence above); should a hub answer one all the
    same, the record of a kind without a field to place does not open on the device - nothing is placed."""

    async def run_it(env: Env) -> None:
        found = record({"name": "ssh", "fields": {"private_key": "x"}}, kind="ssh_key", item_id=FIRST)
        serve_use(env.hub, [(200, use_answer(found))])
        refused = await _refused(env, [{"item": FIRST, "name": "KEY"}])
        assert (refused.code, refused.message) == ("not_found", item.UNUSABLE)

    run(store_dsn, run_it)


def test_a_value_with_nul_goes_only_into_a_file(store_dsn: str) -> None:
    async def run_it(env: Env) -> None:
        text = "line\x00more"
        serve_use(env.hub, [(200, use_answer(record(note_body(text), kind="secure_note", item_id=FIRST)))] * 2)
        refused = await _refused(env, [{"item": FIRST, "name": "BLOB"}])
        assert (refused.code, refused.message) == ("params_invalid", vm.NUL.format(name="BLOB"))
        placed = await vm.place(env.context, SESSION, [{"item": FIRST, "name": "BLOB", "as": "file"}], vm.WORK_ENV)
        assert [item.spec() for item in placed] == [{"name": "BLOB", "value": text, "as": "file"}]

    run(store_dsn, run_it)


def test_the_precheck_asks_the_hub_for_each_item_and_opens_none(store_dsn: str) -> None:
    """A test run before its VM is obtained (ADR-904 S1c): each item asked with the tool of its form; nothing opened,
    so a record that would not even open passes here and is refused only when it is opened in the VM's turn."""

    async def run_it(env: Env) -> None:
        unopenable = use_answer(record(api_key_body(), item_id=FIRST, key=bytes(32)))
        answers = [(200, unopenable), (200, use_answer(record(note_body(), kind="secure_note", item_id=SECOND)))]
        seen = serve_use(env.hub, answers)
        entries = [{"item": FIRST, "name": "TOKEN"}, {"item": SECOND, "name": "KEY_FILE", "as": "file"}]
        await vm.precheck(env.context, SESSION, entries, vm.TEST_ENV)
        assert seen == [
            (FIRST, {"session_id": SESSION, "tool": "test_env"}),
            (SECOND, {"session_id": SESSION, "tool": "vm_file"}),
        ]
        # the hub's refusals with their reasons: a kind a VM cannot take, no release
        serve_use(
            env.hub,
            [
                (403, {"error": "forbidden", "detail": {"reason": "kind"}}),
                (403, {"error": "forbidden", "detail": {"reason": "vm"}}),
            ],
        )
        with pytest.raises(CheckFailed) as kind:
            await vm.precheck(env.context, SESSION, [{"item": THIRD, "name": "KEY"}], vm.TEST_ENV)
        assert (kind.value.code, kind.value.message) == ("rights_denied", vm.WORDS.reasons["kind"])
        with pytest.raises(CheckFailed) as refused:
            await vm.precheck(env.context, SESSION, [{"item": FIRST, "name": "TOKEN"}], vm.TEST_ENV)
        assert (refused.value.code, refused.value.message) == ("rights_denied", vm.WORDS.reasons["vm"])

    run(store_dsn, run_it)


def test_the_names_of_a_job_are_distinct_and_not_in_its_env() -> None:
    vm.check([{"item": FIRST, "name": "A"}, {"item": FIRST, "name": "B", "as": "file"}], [{"name": "C", "value": "1"}])
    with pytest.raises(CheckFailed) as twice:
        vm.check([{"item": FIRST, "name": "A"}, {"item": SECOND, "name": "A"}], [])
    assert (twice.value.code, twice.value.message) == ("params_invalid", vm.TWICE)
    with pytest.raises(CheckFailed) as clash:
        vm.check([{"item": FIRST, "name": "B"}, {"item": SECOND, "name": "A"}], [{"name": "A", "value": "1"}])
    assert (clash.value.code, clash.value.message) == ("params_invalid", vm.CLASH.format(name="A"))
