"""ADR-904 decision 9 (stage S1d): SSH keys of a `workvm_exec` job on the runner, against a migrated store, a fake Lima,
a fake job helper, a fake relay process and a fake guest.

- the formal checks come before any VM is used: `SSH_AUTH_SOCK` is the platform's;
- the VM's helper must relay an agent socket (helper version 7); the keys are opened right before the job starts
  (`vaultuse.ssh.open_keys`, its own suite `runner/vaultuse/test_ssh.py` runs it against the hub), the relay is ready
  before the job starts, and the job spec names only `ssh_agent` - never a key;
- a refusal is the tool error of its code with the reason, and nothing starts; a relay that does not answer starts
  nothing; a job that does not start ends its forwarding at once;
- the runner's shutdown ends every forwarding; a dedicated Mac takes no SSH key."""

from __future__ import annotations

import asyncio
import json
import struct
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from agent_runner.github import snapshot
from agent_runner.mac import manager as mac_manager
from agent_runner.operations.extensions import CheckFailed
from agent_runner.store.migrate import migrate
from agent_runner.vaultuse import item as vault_item
from agent_runner.vaultuse import ssh
from agent_runner.workvm import jobs, journal, service, shutdown, sshagent
from agent_runner.workvm.jobs import ShellResult, WorkVmError
from agent_runner.workvm.manager import OLD_SSH_HELPER, SSH_CLASH, SSH_FULL, SSH_RELAY, CallFailed, WorkVms

from .kit import World, session

ITEM = "0193000c-0000-7000-8000-0000000000a1"
ENV = SimpleNamespace(context="the-runner-context")


def make_key(item_id: str, private: Any = None) -> ssh.Key:
    """An opened SSH key of a job (its own suite opens real items)."""
    found = private or ed25519.Ed25519PrivateKey.generate()
    raw = ssh._blob(found.public_key())
    return ssh.Key(item_id, "wg", raw, frozenset(), 0, found)


def frames_of(data: bytes | bytearray) -> list[tuple[int, bytes]]:
    found, at = [], 0
    while at < len(data):
        channel, size = struct.unpack(">II", data[at : at + 8])
        found.append((channel, bytes(data[at + 8 : at + 8 + size])))
        at += 8 + size
    return found


class _Writer:
    def __init__(self, relay: FakeRelay) -> None:
        self.relay = relay

    def write(self, data: bytes) -> None:
        self.relay.written += data

    async def drain(self) -> None:
        if self.relay.pipe_error is not None:
            raise self.relay.pipe_error


class FakeRelay:
    """The relay process `workvm-job agent` as the runner sees it: frames on its stdout, the runner's frames written to
    its stdin; its stream ends with `end` (and, unless told otherwise, when it is killed)."""

    def __init__(
        self,
        *,
        ready: bool = True,
        end_on_kill: bool = True,
        pipe_error: Exception | None = None,
        wait_error: Exception | None = None,
    ) -> None:
        self.reader: asyncio.StreamReader | None = None
        self.pending: list[bytes] = []
        self.eof = False
        self.written = bytearray()
        self.killed = False
        self.end_on_kill = end_on_kill
        self.pipe_error = pipe_error
        self.wait_error = wait_error
        self.stdin = _Writer(self)
        if ready:
            self.feed(0, b"ready")

    @property
    def stdout(self) -> asyncio.StreamReader:
        if self.reader is None:  # made inside the running loop
            self.reader = asyncio.StreamReader()
            for data in self.pending:
                self.reader.feed_data(data)
            if self.eof:
                self.reader.feed_eof()
        return self.reader

    def raw(self, data: bytes) -> None:
        if self.reader is None:
            self.pending.append(data)
        else:
            self.reader.feed_data(data)

    def feed(self, channel: int, payload: bytes) -> None:
        self.raw(struct.pack(">II", channel, len(payload)) + payload)

    def end(self) -> None:
        self.eof = True
        if self.reader is not None:
            self.reader.feed_eof()

    def kill(self) -> None:
        self.killed = True
        if self.end_on_kill:
            self.end()

    async def wait(self) -> int:
        if self.wait_error is not None:
            raise self.wait_error
        return 0


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    assert migrate(runner_dsn).status == "applied"
    created = World(dsn=runner_dsn, tmp=tmp_path)

    async def guest_for(env: Any, local: Any) -> Any:
        return created.guest()

    monkeypatch.setattr(snapshot, "guest_for", guest_for)
    return created


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, str, list[str]]]:
    """`ssh.open_keys` answers fresh keys (its own suite runs it against the hub); the calls it got."""
    calls: list[tuple[Any, str, list[str]]] = []

    async def open_keys(context: Any, session_id: str, item_ids: list[str]) -> list[ssh.Key]:
        calls.append((context, session_id, list(item_ids)))
        return [make_key(item_id) for item_id in item_ids]

    monkeypatch.setattr(ssh, "open_keys", open_keys)
    return calls


class Relays:
    """The relays the runner started (each answers ready) and the audit rows of their ends."""

    def __init__(self) -> None:
        self.started: list[tuple[str, list[str], FakeRelay]] = []
        self.rows: list[dict[str, Any]] = []
        self.next: FakeRelay | None = None

    async def spawn(self, vm: Any, argv: Any) -> FakeRelay:
        relay = self.next or FakeRelay()
        self.started.append((vm.id, list(argv), relay))
        return relay

    async def audit(self, row: Any) -> None:
        self.rows.append(dict(row))

    def wire(self, vms: WorkVms) -> None:
        vms.deps.spawn = self.spawn
        vms.deps.audit = self.audit

        async def allowed(_context: Any, _session: str, _key: ssh.Key, *, own_vm: bool) -> str | None:
            return None

        vms.ssh_agents.link.allowed = allowed


async def exec_with(vms: WorkVms, **extra: Any) -> dict[str, Any]:
    arguments = {"cpus": 4, "command": "git fetch", "sync": "none", "ssh_keys": [ITEM], **extra}
    return await vms.call(ENV, session(), "workvm_exec", arguments)


def test_the_job_gets_an_agent_socket_and_never_a_key(world: World, keys: list[Any]) -> None:
    world.scripts["git fetch"] = (b"fetched\n", "exited", 0)
    relays = Relays()

    async def body(vms: WorkVms) -> dict[str, Any]:
        relays.wire(vms)
        result = await exec_with(vms, env=[{"name": "GIT_SSH_COMMAND", "value": "ssh -o BatchMode=yes"}])
        [(_vm, _argv, relay)] = relays.started
        relay.feed(1, bytes([ssh.REQUEST_IDENTITIES]))
        relay.end()  # the job ended: the relay stops by itself
        for forwarding in list(vms.ssh_agents.running.values()):
            assert forwarding.task is not None
            await forwarding.task
        return result

    result = world.run(body)
    assert (result["state"], result["output"]) == ("exited", "fetched\n")
    assert keys == [("the-runner-context", session().id, [ITEM])]
    [(_vm, argv, relay)] = relays.started
    [spec] = world.started
    assert argv == jobs.agent_argv(result["job_id"])
    assert spec["ssh_agent"] is True
    assert spec["env"] == {"GIT_SSH_COMMAND": "ssh -o BatchMode=yes"}
    assert "PRIVATE" not in json.dumps(spec)
    commands = [command for _vm, command in world.shell_calls]
    assert commands.index("version") < commands.index("start")
    [(channel, answer)] = frames_of(relay.written)
    assert (channel, answer[0]) == (1, ssh.IDENTITIES_ANSWER)
    [row] = relays.rows
    assert (row["action"], row["target_id"], row["detail"]["result"]) == ("vault.ssh", ITEM, "ended")
    log = "\n".join(world.logs)
    assert "ssh_agent_started" in log
    assert "ssh_agent_ended" in log


async def settle(vms: WorkVms) -> None:
    for forwarding in list(vms.ssh_agents.running.values()):
        assert forwarding.task is not None
        await forwarding.task


@pytest.mark.parametrize(
    ("state", "vm_answers", "result"),
    [("exited", True, "ended"), ("running", True, "stopped"), ("exited", False, "stopped")],
    ids=["job-ended", "job-runs", "vm-gone"],
)
def test_the_end_of_the_relay_is_told_from_the_jobs_state_in_the_vm(
    world: World, keys: list[Any], state: str, vm_answers: bool, result: str
) -> None:
    """Review 1 of #921: when the relay's stream ends by itself, the job's state asked from the VM (`workvm-job wait`
    without waiting) tells a job that ended (`ended`) from one that still runs or a VM that no longer answers
    (`stopped`)."""
    world.scripts["git fetch"] = (b"", state, 0 if state == "exited" else None)
    relays = Relays()

    async def body(vms: WorkVms) -> None:
        relays.wire(vms)
        await exec_with(vms, wait_seconds=0)
        if not vm_answers:
            world.helper_fail["wait"] = ShellResult(1, b"", False)
        [(_vm, _argv, relay)] = relays.started
        relay.end()
        await settle(vms)

    world.run(body)
    assert [row["detail"]["result"] for row in relays.rows] == [result]


def flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    """`ssh.open_keys` answers keys whose release asks for a confirmation per session (`session_vm_only`)."""

    async def open_keys(_context: Any, _session_id: str, item_ids: list[str]) -> list[ssh.Key]:
        found = [make_key(item_id) for item_id in item_ids]
        for key in found:
            key.session_vm_only = True
        return found

    monkeypatch.setattr(ssh, "open_keys", open_keys)


def test_a_confirmed_key_serves_only_a_vm_of_the_session_alone(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-904 decision 9 (decision of the main agent of stage S1d): a key whose release asks for a confirmation per
    session (the hub's `session_vm_only`) is refused in a task VM other main sessions share, with the reason, and
    nothing starts; in a VM of scope session of that session it is forwarded."""
    flagged(monkeypatch)
    world.scripts["git fetch"] = (b"ok\n", "exited", 0)
    relays = Relays()

    async def shared(vms: WorkVms) -> CallFailed:
        relays.wire(vms)
        with pytest.raises(CallFailed) as failed:
            await exec_with(vms)
        return failed.value

    failed = world.run(shared)
    assert (failed.error, failed.message) == ("forbidden", ssh.SESSION_VM)
    assert (relays.started, world.started) == ([], [])
    assert f"ssh_refused session_id={session().id} error=session_vm" in "\n".join(world.logs)

    async def own(vms: WorkVms) -> dict[str, Any]:
        relays.wire(vms)
        await vms.request(session(), {"cpus": 4, "scope": "session"})
        result = await exec_with(vms)
        relays.started[-1][2].end()
        await settle(vms)
        return result

    result = world.run(own)
    assert result["state"] == "exited"
    assert world.started[-1]["ssh_agent"] is True
    assert [row["detail"]["result"] for row in relays.rows] == ["ended"]


@pytest.mark.parametrize("race", [False, True], ids=["before-the-hub", "while-opening"])
def test_the_forwardings_of_a_vm_are_bounded(
    world: World, keys: list[Any], monkeypatch: pytest.MonkeyPatch, race: bool
) -> None:
    """Review 2 of #921: beyond `sshagent.MAX_PER_VM` running forwardings of the VM a further job with SSH keys is
    refused with the reason before the hub is asked (`SSH_FULL`); one that loses the race while its relay opens is
    refused the same way."""
    monkeypatch.setattr(sshagent, "MAX_PER_VM", 1)
    world.scripts["git fetch"] = (b"", "running", None)
    relays = Relays()

    async def body(vms: WorkVms) -> CallFailed:
        relays.wire(vms)
        await exec_with(vms, wait_seconds=0)
        if race:  # the manager's look found room, the forwardings filled up meanwhile
            looks = iter([True])
            monkeypatch.setattr(vms.ssh_agents, "room", lambda _vm: next(looks, False))
        with pytest.raises(CallFailed) as failed:
            await exec_with(vms, wait_seconds=0)
        await vms.ssh_agents.stop_all()
        return failed.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("unavailable", SSH_FULL)
    assert len(relays.started) == 1
    assert len(keys) == (2 if race else 1)  # without the race the hub was not asked
    assert len(world.started) == 1


@pytest.mark.parametrize("own", [False, True], ids=["task-vm", "session-vm"])
def test_a_release_switched_to_confirm_during_a_job_ends_the_key_outside_a_vm_of_the_session(
    world: World, keys: list[Any], monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    """Review 1 pass 2 of #921: a job started under a release without confirmation keeps its key only while the hub's
    re-check allows it; once the owner switched the release to a confirmation per session (and confirmed the session),
    the answer says `session_vm_only` - the next re-check drops the key in a task VM and keeps it in a VM of scope
    `session` of the session."""
    world.scripts["git fetch"] = (b"", "running", None)
    relays = Relays()

    async def ask(*_args: Any) -> dict[str, Any]:
        return {"session_vm_only": True, "valid_seconds": 5}

    monkeypatch.setattr(vault_item, "ask", ask)

    async def body(vms: WorkVms) -> None:
        relays.wire(vms)
        vms.ssh_agents.link.allowed = ssh.still_allowed  # the device's own re-check against the (patched) hub answer
        if own:
            await vms.request(session(), {"cpus": 4, "scope": "session"})
        await exec_with(vms, wait_seconds=0)
        [(_vm, _argv, relay)] = relays.started
        relay.feed(1, bytes([ssh.REQUEST_IDENTITIES]))
        relay.end()
        await settle(vms)

    world.run(body)
    [(_vm, _argv, relay)] = relays.started
    served = [channel for channel, payload in frames_of(relay.written) if payload]
    [row] = relays.rows
    if own:
        assert (served, row["detail"]["refused"]) == ([1], 0)
    else:
        assert (served, row["detail"]["refused"], row["detail"]["result"]) == ([], 1, "refused")


@pytest.mark.parametrize(
    "extra",
    [
        {"env": [{"name": "SSH_AUTH_SOCK", "value": "/tmp/x"}]},
        {"vault": [{"item": ITEM, "name": "SSH_AUTH_SOCK"}]},
    ],
)
def test_the_socket_variable_is_the_platforms(world: World, keys: list[Any], extra: dict[str, Any]) -> None:
    async def body(vms: WorkVms) -> CallFailed:
        with pytest.raises(CallFailed) as failed:
            await exec_with(vms, **extra)
        return failed.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("params_invalid", SSH_CLASH)
    assert world.shell_calls == []
    assert keys == []


@pytest.mark.parametrize("answer", [ShellResult(0, b"6\n", False), ShellResult(2, b"", False)])
def test_a_vm_of_an_older_work_image_forwards_nothing(world: World, keys: list[Any], answer: ShellResult) -> None:
    world.helper_fail["version"] = answer
    relays = Relays()

    async def body(vms: WorkVms) -> CallFailed:
        relays.wire(vms)
        with pytest.raises(CallFailed) as failed:
            await exec_with(vms)
        return failed.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("unavailable", OLD_SSH_HELPER)
    assert (keys, relays.started, world.started) == ([], [], [])
    assert f"ssh_refused session_id={session().id} error=unavailable" in "\n".join(world.logs)


@pytest.mark.parametrize(
    ("code", "error"),
    [("rights_denied", "forbidden"), ("not_found", "not_found"), ("hub_unreachable", "unavailable")],
)
def test_a_refused_key_is_the_tool_error_of_its_code_and_nothing_starts(
    world: World, monkeypatch: pytest.MonkeyPatch, code: str, error: str
) -> None:
    async def open_keys(*_args: Any) -> list[ssh.Key]:
        raise CheckFailed(code, message=ssh.WORDS.reasons["confirm"])

    monkeypatch.setattr(ssh, "open_keys", open_keys)

    async def body(vms: WorkVms) -> CallFailed:
        with pytest.raises(CallFailed) as failed:
            await exec_with(vms)
        return failed.value

    failed = world.run(body)
    assert (failed.error, failed.message) == (error, ssh.WORDS.reasons["confirm"])
    assert world.started == []


def test_a_relay_that_does_not_start_runs_nothing(world: World, keys: list[Any]) -> None:
    """Without a way to start a process in the VM (the default of `Deps`) or with a relay that never answers ready,
    the call is `unavailable` and the job does not start."""

    async def body(vms: WorkVms) -> CallFailed:
        with pytest.raises(CallFailed) as failed:
            await exec_with(vms)
        return failed.value

    failed = world.run(body)
    assert (failed.error, failed.message) == ("unavailable", SSH_RELAY)
    assert world.started == []


def test_a_job_that_does_not_start_ends_its_forwarding(world: World, keys: list[Any]) -> None:
    world.helper_fail["start"] = ShellResult(1, b"", False)
    relays = Relays()

    async def body(vms: WorkVms) -> None:
        relays.wire(vms)
        with pytest.raises((CallFailed, WorkVmError)):  # the helper's refusal as the manager reports it
            await exec_with(vms)
        assert vms.ssh_agents.running == {}

    world.run(body)
    [(_vm, _argv, relay)] = relays.started
    assert relay.killed
    assert [row["detail"]["result"] for row in relays.rows] == ["not_started"]
    # a job without SSH keys that does not start has no forwarding to end
    relays.rows.clear()

    async def plain(vms: WorkVms) -> None:
        relays.wire(vms)
        with pytest.raises((CallFailed, WorkVmError)):
            await vms.call(ENV, session(), "workvm_exec", {"cpus": 4, "command": "true", "sync": "none"})

    world.run(plain)
    assert (len(relays.started), relays.rows) == (1, [])


def test_the_runners_shutdown_ends_every_forwarding(world: World, keys: list[Any]) -> None:
    world.scripts["git fetch"] = (b"", "running", None)
    relays = Relays()

    async def body(vms: WorkVms) -> None:
        relays.wire(vms)
        await exec_with(vms, wait_seconds=0)
        assert len(vms.ssh_agents.running) == 1
        context = SimpleNamespace()
        await shutdown.stop_ssh(context)  # no work VMs installed: nothing to end
        service.install(context, vms)
        await shutdown.stop_ssh(context)
        assert vms.ssh_agents.running == {}

    world.run(body)
    assert [row["detail"]["result"] for row in relays.rows] == ["stopped"]


@pytest.mark.parametrize(
    ("value", "valid"),
    [
        ([ITEM], True),
        ([ITEM.replace("a1", f"b{n}") for n in range(journal.MAX_SSH_KEYS)], True),
        ([], False),
        ([ITEM.replace("a1", f"b{n}") for n in range(journal.MAX_SSH_KEYS + 1)], False),
        ([ITEM, ITEM], False),
        (ITEM, False),
        (["not-an-id"], False),
        ([7], False),
    ],
)
def test_the_journal_checks_the_keys_of_a_call(value: Any, valid: bool) -> None:
    rules, _required = journal.RULES["workvm_exec"]
    assert rules["ssh_keys"](value) is valid


def test_the_helper_commands_of_the_relay() -> None:
    assert jobs.agent_argv("j-0123456789ab") == ["sudo", "-n", jobs.HELPER, "agent", "j-0123456789ab"]
    with pytest.raises(ValueError, match="x"):
        jobs.agent_argv("x")
    assert json.loads(jobs.start_input("true", [], None, ssh_agent=True)) == {
        "command": "true",
        "env": {},
        "ssh_agent": True,
    }
    assert jobs.SSH_HELPER == jobs.HELPER_VERSION == 7
    assert sshagent.RESULTS.keys() == {"ended", "stopped", "not_started", "refused", "broken"}


def test_a_dedicated_mac_takes_no_ssh_key() -> None:
    macs: Any = mac_manager.Macs.__new__(mac_manager.Macs)

    async def body() -> CallFailed:
        with pytest.raises(CallFailed) as failed:
            await mac_manager.Macs.call(
                macs, ENV, session(), "workvm_exec", {"cpus": 4, "command": "true", "ssh_keys": [ITEM]}
            )
        return failed.value

    failed = asyncio.run(body())
    assert (failed.error, failed.message) == ("params_invalid", mac_manager.NO_SSH)
