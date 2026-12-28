"""ADR-904 decision 3 (stage S1c): vault items of a `workvm_exec` job and of a `test.run` on the runner, against a
migrated store, a fake Lima, a fake job helper and a fake guest.

- the formal checks come before any VM is used; the VM's helper must place items (helper version 6);
- the items are opened right before the job starts (`vault.vm.place`, its own suite `runner/vaultuse/test_vm.py` runs
  it against the hub) and reach the VM only in the job spec on the helper's stdin; the log names their count;
- a refusal is the tool error or the operation failure of its code, with the reason, and nothing starts;
- a test run asks for its items before its VM is obtained; the duplicate key names them;
- a VM on another device gets an item or an SSH key only when the runner's own verified logs prove that device an own
  device of the organization (rule E-62, ADR-101 section S1c, `WorkVms.credentials_allowed`), whatever the hub placed;
  SSH keys of a VM on an own device: `test_placed_lost_calls.py`;
- a dedicated Mac takes no item."""

from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.github import snapshot
from agent_runner.mac import manager as mac_manager
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed
from agent_runner.runplace.source import Keys
from agent_runner.store.migrate import migrate
from agent_runner.vaultuse import ssh
from agent_runner.vaultuse import vm as vault_vm
from agent_runner.workvm import jobs, journal, testrun
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.manager import OLD_HELPER, PLATFORM_DEVICE, RELEASE_IT, CallFailed, WorkVms
from agent_runner.workvm.placed_source import Party

from .kit import World, session
from .test_placed_source import ID, HubSide, party_knowing, recorded, rows, wire
from .test_ssh_jobs import Relays

ITEM = "0193000c-0000-7000-8000-0000000000a1"
SECRET = "s3cr3t-value-of-the-item"
ENV = SimpleNamespace(context="the-runner-context")
OP = "0193000a-0000-7000-8000-0000000000f1"


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


@pytest.fixture
def placed(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, str, list[Any], str]]:
    """`vault.vm.place` answers the items as placed (its own suite runs it against the hub); the calls it got."""
    calls: list[tuple[Any, str, list[Any], str]] = []

    async def place(context: Any, session_id: str, entries: list[Any], env_tool: str) -> list[vault_vm.Placed]:
        calls.append((context, session_id, list(entries), env_tool))
        return [vault_vm.Placed(entry["name"], entry.get("as", "env"), SECRET) for entry in entries]

    monkeypatch.setattr(vault_vm, "place", place)
    return calls


def refuse(monkeypatch: pytest.MonkeyPatch, code: str, message: str) -> None:
    async def place(*_args: Any) -> list[vault_vm.Placed]:
        raise CheckFailed(code, message=message)

    monkeypatch.setattr(vault_vm, "place", place)


VAULT = [{"item": ITEM, "name": "TOKEN"}, {"item": ITEM, "name": "KEY_FILE", "as": "file"}]


async def exec_with(vms: WorkVms, vault: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    arguments = {"cpus": 4, "command": "./deploy.sh", "sync": "none", "vault": vault, **extra}
    return await vms.call(ENV, session(), "workvm_exec", arguments)


def test_the_items_reach_the_vm_only_in_the_job_spec(world: World, placed: list[Any]) -> None:
    world.scripts["./deploy.sh"] = (b"deployed\n", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        return await exec_with(vms, VAULT, env=[{"name": "CI", "value": "1"}])

    result = world.run(body)
    assert (result["state"], result["output"]) == ("exited", "deployed\n")
    [(context, session_id, entries, tool)] = placed
    assert (context, session_id, entries, tool) == ("the-runner-context", session().id, VAULT, "work_env")
    [spec] = world.started
    assert spec["env"] == {"CI": "1"}
    assert spec["vault"] == [
        {"name": "TOKEN", "value": SECRET, "as": "env"},
        {"name": "KEY_FILE", "value": SECRET, "as": "file"},
    ]
    commands = [command for _vm, command in world.shell_calls]
    assert commands.index("version") < commands.index("start")
    log = "\n".join(world.logs)
    assert "vault_placed" in log
    assert "items=2" in log
    assert SECRET not in log


def test_a_job_without_items_asks_nothing(world: World, placed: list[Any]) -> None:
    world.scripts["./deploy.sh"] = (b"ok\n", "exited", 0)
    world.run(
        lambda vms: vms.call(ENV, session(), "workvm_exec", {"cpus": 4, "command": "./deploy.sh", "sync": "none"})
    )
    assert placed == []
    assert "vault" not in world.started[0]
    assert "version" not in [command for _vm, command in world.shell_calls]


@pytest.mark.parametrize(
    "vault",
    [
        [{"item": ITEM, "name": "A"}, {"item": ITEM, "name": "A", "as": "file"}],
        [{"item": ITEM, "name": "CI"}],
    ],
)
def test_the_formal_checks_come_before_any_vm(world: World, placed: list[Any], vault: list[Any]) -> None:
    async def body(vms: WorkVms) -> CallFailed:
        with pytest.raises(CallFailed) as failed:
            await exec_with(vms, vault, env=[{"name": "CI", "value": "1"}])
        return failed.value

    failed = world.run(body)
    assert failed.error == "params_invalid"
    assert failed.message in (vault_vm.TWICE, vault_vm.CLASH.format(name="CI"))
    assert world.shell_calls == []
    assert placed == []


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("rights_denied", "forbidden"),
        ("not_found", "not_found"),
        ("params_invalid", "params_invalid"),
        ("hub_unreachable", "unavailable"),
        ("upstream_error", "unavailable"),
    ],
)
def test_a_refused_item_is_the_tool_error_of_its_code_and_nothing_starts(
    world: World, monkeypatch: pytest.MonkeyPatch, code: str, error: str
) -> None:
    refuse(monkeypatch, code, vault_vm.WORDS.reasons["vm"])

    async def body(vms: WorkVms) -> CallFailed:
        with pytest.raises(CallFailed) as failed:
            await exec_with(vms, VAULT)
        return failed.value

    failed = world.run(body)
    assert (failed.error, failed.message) == (error, vault_vm.WORDS.reasons["vm"])
    assert world.started == []
    assert f"vault_refused session_id={session().id} error={code}" in "\n".join(world.logs)


@pytest.mark.parametrize(
    "answer", [ShellResult(0, b"5\n", False), ShellResult(2, b"", False), ShellResult(0, b"x", False)]
)
def test_a_vm_of_an_older_work_image_places_nothing(world: World, placed: list[Any], answer: ShellResult) -> None:
    world.helper_fail["version"] = answer

    async def body(vms: WorkVms) -> CallFailed:
        with pytest.raises(CallFailed) as failed:
            await exec_with(vms, VAULT)
        return failed.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("unavailable", OLD_HELPER)
    assert placed == []
    assert world.started == []


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        (VAULT, True),
        ([{"item": ITEM, "name": "A", "as": "file"}] * journal.MAX_VAULT_ITEMS, True),
        ([], False),
        ([{"item": ITEM, "name": "A"}] * (journal.MAX_VAULT_ITEMS + 1), False),
        ("A", False),
        (["A"], False),
        ([{"item": ITEM}], False),
        ([{"item": ITEM, "name": "A", "value": SECRET}], False),
        ([{"item": "not-an-id", "name": "A"}], False),
        ([{"item": 7, "name": "A"}], False),
        ([{"item": ITEM, "name": "1A"}], False),
        ([{"item": ITEM, "name": 1}], False),
        ([{"item": ITEM, "name": "A", "as": "argv"}], False),
    ],
)
def test_the_journal_checks_the_items_of_a_call(value: Any, valid: bool) -> None:
    """The runner's formal check of a `workvm.call` (`journal.RULES`): the shape of `vault`, never a value."""
    rules, _required = journal.RULES["workvm_exec"]
    assert rules["vault"](value) is valid


def test_the_helper_version_answer_is_checked() -> None:
    assert jobs.helper_version(ShellResult(0, b"6\n", False)) == 6
    assert jobs.helper_version(ShellResult(0, b"6\n", True)) is None
    assert jobs.helper_version(ShellResult(0, b"1234567\n", False)) is None
    assert jobs.version_argv() == ["sudo", "-n", jobs.HELPER, "version"]
    assert jobs.start_input("true", [], None, ()) == b'{"command": "true", "env": {}}'


# -- test runs -------------------------------------------------------------------------------------------------------


def run_ctx(params: dict[str, Any]) -> OperationContext:
    op: Any = SimpleNamespace(id=OP, actor_id="0193000a-0000-7000-8000-0000000000f3")
    return OperationContext(
        context="the-runner-context", operation=op, session=session(), params=params, data={}, attempt=1, env="env"
    )


def runs(vms: WorkVms) -> testrun.TestRuns:
    store = testrun.Store(db=vms.deps.db, emit=vms.deps.emit, now=vms.deps.now, log=vms.deps.log)
    return testrun.TestRuns(workvms=vms, store=store, poll_seconds=0.0)


RUN = {"cpus": 4, "kind": "integration", "command": "npm test", "vault": [{"item": ITEM, "name": "REGISTRY_TOKEN"}]}


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch, placed: list[Any]) -> list[str]:
    """The order of a run's steps: `precheck` (the hub asked, nothing opened), `obtain` (the run VM, possibly after a
    wait in the capacity queue) and `place` (the items opened); `vault.vm.precheck` answers as the hub would allow."""
    order: list[str] = []

    async def precheck(context: Any, session_id: str, entries: list[Any], env_tool: str) -> None:
        assert (context, session_id, env_tool) == ("the-runner-context", session().id, "test_env")
        order.append("precheck")

    original = WorkVms.obtain

    async def obtain(self: WorkVms, *args: Any, **kwargs: Any) -> Any:
        order.append("obtain")
        return await original(self, *args, **kwargs)

    placing = vault_vm.place

    async def place(*args: Any) -> list[vault_vm.Placed]:
        order.append("place")
        return await placing(*args)

    monkeypatch.setattr(vault_vm, "precheck", precheck)
    monkeypatch.setattr(WorkVms, "obtain", obtain)
    monkeypatch.setattr(vault_vm, "place", place)
    return order


def test_a_test_run_opens_its_items_only_in_its_vms_turn(world: World, placed: list[Any], steps: list[str]) -> None:
    world.scripts["npm test"] = (b"1 passed\n", "exited", 0)
    result = world.run(lambda vms: runs(vms).execute(run_ctx(dict(RUN))))
    assert result["state"] == "passed"
    assert steps == ["precheck", "obtain", "place"]
    [(context, session_id, entries, tool)] = placed
    assert (context, session_id, entries, tool) == ("the-runner-context", session().id, RUN["vault"], "test_env")
    assert world.started[0]["vault"] == [{"name": "REGISTRY_TOKEN", "value": SECRET, "as": "env"}]
    assert SECRET not in "\n".join(world.logs)


def test_a_refused_item_fails_the_test_run_before_any_vm(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    for code, retryable in (("rights_denied", False), ("hub_unreachable", True)):

        async def precheck(*_args: Any, code: str = code) -> None:
            raise CheckFailed(code, message=vault_vm.WORDS.central)

        monkeypatch.setattr(vault_vm, "precheck", precheck)

        async def body(vms: WorkVms) -> OperationFailed:
            with pytest.raises(OperationFailed) as failed:
                await runs(vms).execute(run_ctx(dict(RUN)))
            return failed.value

        failed = world.run(body)
        assert (failed.code, failed.retryable, failed.message) == (code, retryable, vault_vm.WORDS.central)
    assert world.started == []
    assert world.instances == {}


def test_a_revocation_during_the_wait_is_honoured_and_nothing_is_placed(
    world: World, monkeypatch: pytest.MonkeyPatch, steps: list[str]
) -> None:
    """The hub allowed the items before the queue wait; when the VM's turn came it refuses (revoked, the release ended,
    another writer): the run ends unstarted, `vault_refused`, with the hub's reason as its tail."""
    refuse(monkeypatch, "rights_denied", vault_vm.WORDS.reasons["revoked"])
    result = world.run(lambda vms: runs(vms).execute(run_ctx(dict(RUN))))
    assert (result["state"], result["reason"], result["tail"]) == (
        "error",
        "vault_refused",
        vault_vm.WORDS.reasons["revoked"],
    )
    assert steps == ["precheck", "obtain"]
    assert world.started == []
    assert "vault_refused" in "\n".join(world.logs)


def test_a_test_run_with_twice_the_same_name_is_refused(world: World, placed: list[Any], steps: list[str]) -> None:
    params = {**RUN, "vault": [{"item": ITEM, "name": "A"}, {"item": ITEM, "name": "A"}]}

    async def body(vms: WorkVms) -> OperationFailed:
        with pytest.raises(OperationFailed) as failed:
            await runs(vms).execute(run_ctx(params))
        return failed.value

    failed = world.run(body)
    assert (failed.code, failed.message) == ("params_invalid", vault_vm.TWICE)
    assert steps == []
    assert placed == []


def test_a_run_vm_of_an_older_work_image_ends_the_run_with_its_own_reason(
    world: World, placed: list[Any], steps: list[str]
) -> None:
    world.helper_fail["version"] = ShellResult(0, b"5\n", False)
    result = world.run(lambda vms: runs(vms).execute(run_ctx(dict(RUN))))
    assert (result["state"], result["reason"], result["tail"]) == ("error", "vault_helper", OLD_HELPER)
    assert placed == []
    assert world.started == []
    assert "vault_old_helper" in "\n".join(world.logs)


def test_a_test_run_without_items_asks_nothing(world: World, placed: list[Any], steps: list[str]) -> None:
    world.scripts["npm test"] = (b"1 passed\n", "exited", 0)
    result = world.run(lambda vms: runs(vms).execute(run_ctx({"cpus": 4, "kind": "unit", "command": "npm test"})))
    assert (result["state"], steps, placed) == ("passed", ["obtain"], [])
    assert "vault" not in world.started[0]


# -- a VM on another device ------------------------------------------------------------------------------------------


EXEC: dict[str, Any] = {"cpus": 4, "command": "./deploy.sh", "sync": "none"}
NOT_OWN = pytest.mark.parametrize("own", [False, None], ids=["platform-device", "unknown-device"])


async def refused(vms: WorkVms, **arguments: Any) -> tuple[str, str]:
    with pytest.raises(CallFailed) as failed:
        await vms.call(ENV, session(), "workvm_exec", EXEC | arguments)
    return failed.value.error, failed.value.message


def party_answering(*own: bool | None) -> Party:
    """This device whose verified logs answer for the target as `party_knowing`, one look after the other; the last
    answer stays."""
    left = list(own)

    def peer_keys(device: str, org: str) -> Keys | None:
        return party_knowing(left.pop(0) if len(left) > 1 else left[0]).peer_keys(device, org)

    return dataclasses.replace(party_knowing(None), peer_keys=peer_keys)


@pytest.fixture
def opened_keys(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What `ssh.open_keys` was asked for."""
    asked: list[Any] = []

    async def open_keys(*arguments: Any) -> list[ssh.Key]:
        asked.append(arguments)
        return []

    monkeypatch.setattr(ssh, "open_keys", open_keys)
    return asked


@NOT_OWN
@pytest.mark.parametrize("found", [True, False], ids=["running-vm", "new-vm"])
@pytest.mark.parametrize("named", [{"vault": VAULT}, {"ssh_keys": [ITEM]}], ids=["item", "ssh-key"])
def test_a_credential_for_a_device_not_proven_an_own_one_is_refused_before_the_vm_is_asked_anything(
    world: World, placed: list[Any], opened_keys: list[Any], *, named: dict[str, Any], found: bool, own: bool | None
) -> None:
    """Through the real shell of a placed VM, which has no answer for a device without verified keys: neither the task
    volume nor the workspace is tried, for the session's VM as for one the call starts, so the refusal names the
    device and not a volume that did not open."""
    relays = Relays()

    async def body(vms: WorkVms) -> tuple[str, str]:
        source = wire(world, vms, HubSide(), party_knowing(own))
        relays.wire(vms)
        vms.deps.shell_for = cast(Any, source.shell)
        if found:
            await recorded(vms)
        return await refused(vms, sync="to_vm", **named)

    assert world.run(body) == ("forbidden", PLATFORM_DEVICE + RELEASE_IT)
    assert (placed, opened_keys, relays.started) == ([], [], [])
    log = "\n".join(world.logs)
    assert f"runner.workvm credentials_refused session_id={session().id} workvm_id=" in log
    assert "placed_call_failed" not in log
    assert [state for state, *_ in rows(world)] == ["running"]  # the refusal says how to release it


@pytest.mark.parametrize("named", [{"vault": VAULT}, {"ssh_keys": [ITEM]}], ids=["item", "ssh-key"])
def test_a_device_that_stops_being_an_own_one_during_the_call_gets_no_credential(
    world: World, placed: list[Any], opened_keys: list[Any], named: dict[str, Any]
) -> None:
    """The check right before the use: proven when the call began, no more once the volume was open."""
    relays = Relays()

    async def body(vms: WorkVms) -> tuple[str, str]:
        wire(world, vms, HubSide(), party_answering(True, False))
        relays.wire(vms)
        await recorded(vms)
        return await refused(vms, **named)

    assert world.run(body) == ("forbidden", PLATFORM_DEVICE + RELEASE_IT)
    assert (placed, opened_keys, relays.started, world.started) == ([], [], [], [])
    assert world.shell_calls == [(ID, "crypt")]
    refusal = "vault_refused" if "vault" in named else "ssh_refused"
    assert f"runner.workvm {refusal} session_id={session().id}" in "\n".join(world.logs)


def test_a_call_without_a_credential_opens_the_volume_a_refused_one_left_closed(world: World) -> None:
    """The VM a refused call started stays, with its task volume closed: the next command opens it before it runs."""
    world.scripts["./deploy.sh"] = (b"deployed\n", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        wire(world, vms, HubSide(), party_knowing(own=False))
        await refused(vms, vault=VAULT)
        assert world.shell_calls == []
        return await vms.call(ENV, session(), "workvm_exec", dict(EXEC))

    assert world.run(body)["output"] == "deployed\n"
    assert world.shell_calls[0][1] == "crypt"
    assert len(world.volumes) == 1


def test_the_open_relays_ask_the_same_check(world: World) -> None:
    """A device that is no proven own one any more ends its open SSH agent connections (`sshagent.Link.may_use`)."""

    async def body(vms: WorkVms) -> list[bool]:
        wire(world, vms, HubSide(), party_answering(True, False))
        vm = await recorded(vms)
        return [vms.ssh_agents.link.may_use(vm), vms.ssh_agents.link.may_use(vm)]

    assert world.run(body) == [True, False]


def test_a_runner_that_cannot_take_part_opens_no_item_for_a_placed_vm(world: World) -> None:
    """No placed side, or one without this device's identity and logs: nothing proves the target."""

    async def body(vms: WorkVms) -> list[bool]:
        wire(world, vms, HubSide())  # no party
        vm = await recorded(vms)
        found = [vms.credentials_allowed(vm)]
        vms.deps.placed = None
        return [*found, vms.credentials_allowed(vm)]

    assert world.run(body) == [False, False]


def test_a_vm_on_an_own_device_of_the_organization_gets_the_items(world: World, placed: list[Any]) -> None:
    world.scripts["./deploy.sh"] = (b"deployed\n", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        wire(world, vms, HubSide(), party_knowing(own=True))
        await recorded(vms)
        return await vms.call(ENV, session(), "workvm_exec", EXEC | {"vault": VAULT})

    assert world.run(body)["output"] == "deployed\n"
    assert len(placed) == 1
    assert [entry["value"] for entry in world.started[0]["vault"]] == [SECRET, SECRET]


def test_a_command_without_a_credential_runs_on_every_device(world: World, placed: list[Any]) -> None:
    world.scripts["./deploy.sh"] = (b"deployed\n", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        wire(world, vms, HubSide(), party_knowing(own=False))
        await recorded(vms)
        return await vms.call(ENV, session(), "workvm_exec", dict(EXEC))

    assert world.run(body)["output"] == "deployed\n"
    assert placed == []


@pytest.mark.parametrize("own", [True, False, None], ids=["own-device", "platform-device", "unknown-device"])
def test_a_test_run_opens_its_items_only_for_a_vm_on_an_own_device(
    world: World, placed: list[Any], steps: list[str], own: bool | None
) -> None:
    """The VM of a run the hub placed as a work VM: the run ends unstarted with the reason as its tail."""
    world.scripts["npm test"] = (b"1 passed\n", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        wire(world, vms, HubSide(), party_knowing(own))
        return await runs(vms).execute(run_ctx(dict(RUN)))

    result = world.run(body)
    if own:
        assert (result["state"], steps) == ("passed", ["precheck", "obtain", "place"])
        assert [entry["value"] for entry in world.started[0]["vault"]] == [SECRET]
        return
    assert (result["state"], result["reason"], result["tail"]) == ("error", "vault_refused", PLATFORM_DEVICE)
    assert (steps, placed, world.started) == (["precheck", "obtain"], [], [])
    assert world.volumes == []  # refused before the task volume was opened and the workspace was sent


def test_a_test_run_on_a_device_without_verified_keys_ends_with_the_reason_of_its_items(
    world: World, placed: list[Any], steps: list[str]
) -> None:
    """Through the real shell of a placed VM, which has no answer for such a device: not `volume_failed`."""

    async def body(vms: WorkVms) -> dict[str, Any]:
        vms.deps.shell_for = cast(Any, wire(world, vms, HubSide(), party_knowing(None)).shell)
        return await runs(vms).execute(run_ctx(dict(RUN)))

    result = world.run(body)
    assert (result["state"], result["reason"], result["tail"]) == ("error", "vault_refused", PLATFORM_DEVICE)
    assert (steps, placed) == (["precheck", "obtain"], [])


def test_a_test_run_asks_for_its_device_again_right_before_its_items_are_opened(
    world: World, placed: list[Any], steps: list[str]
) -> None:
    """Proven when the VM was obtained and when the workspace was sent, no more in the turn of the items."""

    async def body(vms: WorkVms) -> dict[str, Any]:
        wire(world, vms, HubSide(), party_answering(True, True, False))
        return await runs(vms).execute(run_ctx(dict(RUN)))

    result = world.run(body)
    assert (result["state"], result["reason"], result["tail"]) == ("error", "vault_refused", PLATFORM_DEVICE)
    assert (steps, placed, world.started) == (["precheck", "obtain"], [], [])
    assert len(world.volumes) == 1


def test_a_test_run_opens_the_volume_before_the_workspace_when_its_device_is_proven_late(
    world: World, placed: list[Any], steps: list[str]
) -> None:
    """Not proven when the VM was obtained, whose volume stayed closed; proven a moment later: nothing of the task is
    written before the volume is open."""
    world.scripts["npm test"] = (b"1 passed\n", "exited", 0)

    async def body(vms: WorkVms) -> dict[str, Any]:
        wire(world, vms, HubSide(), party_answering(False, True))
        return await runs(vms).execute(run_ctx(dict(RUN)))

    assert world.run(body)["state"] == "passed"
    assert steps == ["precheck", "obtain", "place"]
    assert world.shell_calls[0][1] == "crypt"
    assert len(world.volumes) == 1


# -- the dedicated Mac -----------------------------------------------------------------------------------------------


def test_a_dedicated_mac_takes_no_item() -> None:
    macs: Any = mac_manager.Macs.__new__(mac_manager.Macs)

    async def body() -> CallFailed:
        with pytest.raises(CallFailed) as failed:
            await mac_manager.Macs.call(
                macs, ENV, session(), "workvm_exec", {"cpus": 4, "command": "true", "vault": VAULT}
            )
        return failed.value

    failed = asyncio.run(body())
    assert (failed.error, failed.message) == ("params_invalid", mac_manager.NO_VAULT)
