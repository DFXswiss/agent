"""U-RUN-guestlink (ML-06, first part; Review 2 of #2235, fix 7): the runner's real calls of the hub's guest link routes
(`agent_runner.workvm.service.HubLink.guest_link`, `guest_states`, `guest_end`) and the health pass's end of a deleted
VM's links. Only the device's signed hub client is replaced, at its `request` (`Hub`): the bodies the runner sends, the
answers it parses, malformed answers, `404` and other refusals and transport failures run through the real code."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.relay.grants import TOKEN_RE
from agent_runner.store.migrate import migrate
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.vm import guest_hub
from agent_runner.workvm import jobs, service
from agent_runner.workvm.manager import GuestGrant, GuestState, WorkVms
from agent_runner.workvm.records import WorkVm

from .kit import World, session

START = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
TASK = "0192f3a4-0000-7000-8000-000000000001"
VM = WorkVm(
    id="wvm-0a1b2c3d",
    lima_name="agent-wvm-0a1b2c3d",
    slot=0,
    scope="task",
    task_id=TASK,
    session_id=None,
    requested_by=TASK,
    implicit=False,
    org_id="0192f3a4-0000-7000-8000-000000000002",
    wg_id="0192f3a4-0000-7000-8000-000000000003",
    owner_id=None,
    size=None,
    cpus=4,
    memory_mib=8192,
    disk_gib=50,
    image="img",
    state="running",
    created_at=START,
    last_used_at=START,
    stopped_at=None,
)
"""A running work VM as the runner's store holds it; the hub calls read only its ID."""


class Hub:
    """The device's signed hub client at its `request`: records each request and answers from `answers` per method
    and target - an object, or an exception raised."""

    def __init__(self, **answers: object) -> None:
        self.answers = answers
        self.requests: list[tuple[str, str, object | None]] = []

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        self.requests.append((method, target, body))
        found = self.answers[f"{method} {target}"]
        if isinstance(found, BaseException):
            raise found
        assert isinstance(found, dict)
        return {str(key): value for key, value in found.items()}


def _link(hub: Hub) -> service.HubLink:
    link = service.HubLink(SimpleNamespace())
    link._env = lambda: SimpleNamespace(hub=hub)  # type: ignore[method-assign]
    return link


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


POST = "POST /v1/device/guest-links"
GET = "GET /v1/device/guest-links"
END = "POST /v1/device/guest-links/end"
REPO_ROOT = Path(__file__).resolve().parents[4]
LINK_A = "0193f3a4-0000-7000-8000-00000000000a"
LINK_B = "0193f3a4-0000-7000-8000-00000000000b"
LINK_C = "0193f3a4-0000-7000-8000-00000000000c"
CODE = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
"""b64u of the 32 bytes 0 to 31: a code of the contract's form."""
GRANT = {"link": LINK_A, "code": CODE, "expires_at": "2026-12-23T12:10:00.000Z", "hub": "https://agent.example.org"}
"""An answer of `POST /v1/device/guest-links` of exactly the contract's form."""


def _contract(name: str) -> dict[str, Any]:
    found = json.loads((REPO_ROOT / "contracts" / "api" / name).read_text(encoding="utf-8"))
    assert isinstance(found, dict)
    return found


def test_the_devices_forms_of_the_guest_link_answers_are_the_contracts() -> None:
    """Review 2 of #2235 at 94bde651: the device's copy of the forms it checks (`service.GUEST_STATES`,
    `GUEST_ENTRY_FIELDS`, `GUEST_LINKS_MAX`, `GUEST_GRANT_FIELDS`, `GUEST_HUB_LENGTH`) is tied to the contracts here,
    so a change of a contract fails this test instead of leaving the device on an older form."""
    links = _contract("device-guest-links.response.json")["properties"]["links"]
    entry = links["items"]
    assert frozenset(entry["properties"]["state"]["enum"]) == service.GUEST_STATES
    assert frozenset(entry["properties"]) == frozenset(entry["required"]) == service.GUEST_ENTRY_FIELDS
    assert entry["additionalProperties"] is False
    assert links["maxItems"] == service.GUEST_LINKS_MAX
    grant = _contract("device-guest-link.response.json")
    assert frozenset(grant["properties"]) == frozenset(grant["required"]) == service.GUEST_GRANT_FIELDS
    assert grant["additionalProperties"] is False
    assert grant["properties"]["hub"]["maxLength"] == service.GUEST_HUB_LENGTH
    assert grant["properties"]["hub"]["pattern"] == f"^{service.GUEST_HUB.pattern}$"
    common = json.loads((REPO_ROOT / "contracts" / "common.json").read_text(encoding="utf-8"))["$defs"]
    assert grant["properties"]["code"] == {"$ref": "../common.json#/$defs/b64u_32"}
    assert common["b64u_32"]["pattern"] == f"^{TOKEN_RE.pattern}$"  # the relay grants' form, reused
    # a session VM's ID comes only on `?kind=session`, which `agent_runner.vm.guest_hub` reads with its own form; the
    # work VM pass names no kind, so its answer holds work VMs alone and `service.GUEST_VM_ID` stays that one form
    assert entry["properties"]["vm_id"] == {
        "oneOf": [{"$ref": "../common.json#/$defs/workvm_id"}, {"$ref": "../common.json#/$defs/vm_id"}]
    }
    assert common["workvm_id"]["pattern"] == f"^{service.GUEST_VM_ID.pattern}$"
    assert common["vm_id"]["pattern"] == f"^{guest_hub.VM_ID.pattern}$"


def test_a_link_is_asked_for_with_the_vm_and_answered_as_the_stdin_of_the_ask() -> None:
    """The stdin of the ask, and the end of the code's lifetime the hub named (Review 1 of #2336 at aa314625)."""
    hub = Hub(**{POST: GRANT})
    found = _run(_link(hub).guest_link(VM))
    assert hub.requests == [("POST", "/v1/device/guest-links", {"vm_kind": "work", "vm_id": VM.id})]
    assert found.stdin == f'{{"hub":"https://agent.example.org","code":"{CODE}"}}'.encode("ascii")
    assert json.loads(found.stdin) == {"hub": "https://agent.example.org", "code": CODE}  # nothing else reaches the VM
    assert found.expires_at == datetime(2026, 12, 23, 12, 10, tzinfo=UTC)  # the hub's lifetime, none of the device


def test_an_expiry_of_the_form_that_is_no_date_hands_the_vm_nothing() -> None:
    """Review 1 of #2336 at aa314625: an `expires_at` of the time's form that names no date of the calendar is no
    lifetime the device could keep, so it hands no code rather than choose one itself."""
    answer = {**GRANT, "expires_at": "2026-02-31T12:10:00.000Z"}
    assert service.guest_grant_valid(answer) is True
    assert service.guest_grant_expiry(answer) is None
    with pytest.raises(HubTransportError, match="guest_link_invalid"):
        _run(_link(Hub(**{POST: answer})).guest_link(VM))


def _stub(path: Path, body: str) -> Path:
    """A program of the test: a shell script with `body`, executable."""
    path.write_text("#!/bin/sh\n" + body, encoding="ascii")
    path.chmod(0o755)
    return path


def _run_link(argv: list[str], tmp_path: Path) -> subprocess.CompletedProcess[bytes]:
    """`argv` run as the VM's shell runs the ask, with the code on stdin and `sudo` replaced at the boundary: a stub
    first on `PATH` that records its arguments, refuses anything but `-n` and runs the rest without privileges."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    record = f'printf "%s\\n" "$@" > "{tmp_path}/sudo.args"\n'
    _stub(bin_dir / "sudo", record + '[ "$1" = -n ] || exit 90\nshift\nexec "$@"\n')
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}
    return subprocess.run(argv, input=LINK_STDIN, capture_output=True, env=env, timeout=30, check=False)


LINK_STDIN = f'{{"hub":"https://agent.example.org","code":"{CODE}"}}'.encode("ascii")
"""The stdin of the ask that carries a code, as `HubLink.guest_link` makes it."""


def test_the_generated_link_ask_runs_the_program_through_sudo_and_answers_127_without_it(tmp_path: Path) -> None:
    """Review 2 of #2336 at 245e78c6, defect 7: the real `jobs.link_argv` - its script `jobs.LINK_SCRIPT` - runs in a
    shell, with the program's path its one argument. Without an executable at that path (none, or a file that may not
    run) it answers `NO_GUEST_LINK` and runs nothing, also no `sudo`; with one, it runs it through `sudo -n` with the
    single argument `link`, hands it the code on stdin and answers its output and exit code."""
    argv = jobs.link_argv()
    assert argv == ["/bin/sh", "-c", jobs.LINK_SCRIPT, "sh", jobs.GUEST_LINK]
    plain = tmp_path / "plain"
    plain.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    plain.chmod(0o644)
    for absent in (tmp_path / "absent", plain):
        done = _run_link([*argv[:-1], str(absent)], tmp_path)
        assert done.returncode == jobs.NO_GUEST_LINK
        assert done.stdout == b""
        assert not (tmp_path / "sudo.args").exists()  # nothing ran
    record = f'printf "%s\\n" "$@" > "{tmp_path}/program.args"\ncat > "{tmp_path}/program.stdin"\n'
    program = _stub(tmp_path / "workvm-guestlink", record + 'printf "[]"\nexit 3\n')
    done = _run_link([*argv[:-1], str(program)], tmp_path)
    assert done.returncode == 3  # the program's own exit code is the ask's
    assert done.stdout == b"[]"
    assert (tmp_path / "sudo.args").read_text(encoding="ascii").splitlines() == ["-n", str(program), "link"]
    assert (tmp_path / "program.args").read_text(encoding="ascii").splitlines() == ["link"]
    assert (tmp_path / "program.stdin").read_bytes() == LINK_STDIN


def test_a_hub_without_the_route_gives_no_link_and_any_other_refusal_raises() -> None:
    assert _run(_link(Hub(**{POST: HubRefusal(404, "not_found")})).guest_link(VM)) is None
    with pytest.raises(HubRefusal):
        _run(_link(Hub(**{POST: HubRefusal(403, "forbidden")})).guest_link(VM))
    with pytest.raises(HubTransportError):
        _run(_link(Hub(**{POST: HubTransportError("hub_unreachable")})).guest_link(VM))


@pytest.mark.parametrize(
    "change",
    [
        {"code": None},
        {"link": None},
        {"expires_at": None},
        {"hub": None},
        {"more": "x"},
        {"link": "x"},
        {"code": CODE[:-1]},
        {"code": CODE[:-1] + "B"},
        {"code": 7},
        {"expires_at": "2026-12-23T12:10:00Z"},
        {"hub": "ftp://agent.example.org"},
        {"hub": "https://agent.example.org/path"},
        {"hub": "https://" + "a" * 249},
        {"code": CODE + "\n"},
        {"hub": "https://agent.example.org\n"},
    ],
    ids=[
        "no-code",
        "no-link",
        "no-expiry",
        "no-hub",
        "extra-field",
        "link-no-uuid",
        "code-short",
        "code-no-32-bytes",
        "code-no-text",
        "expiry-no-milliseconds",
        "hub-other-scheme",
        "hub-with-path",
        "hub-too-long",
        "code-with-a-trailing-newline",
        "hub-with-a-trailing-newline",
    ],
)
def test_a_link_answer_outside_its_form_raises_and_hands_the_vm_nothing(change: dict[str, object]) -> None:
    """Review 2 of #2235 at 94bde651 (the sweep for partial checks of the hub's answers): an answer of
    `POST /v1/device/guest-links` the contract does not allow - a field missing (`None` here removes it) or added, or
    one of another form - raises, so the health pass logs it (`guest_link_unread`), and no VM gets its code or its
    address."""
    answer = {name: value for name, value in {**GRANT, **change}.items() if value is not None}
    with pytest.raises(HubTransportError, match="guest_link_invalid"):
        _run(_link(Hub(**{POST: answer})).guest_link(VM))
    assert service.guest_grant_valid(answer) is False
    assert service.guest_grant_expiry(answer) is None
    assert service.guest_grant_valid(GRANT) is True
    assert service.guest_grant_valid([GRANT]) is False


def test_the_states_are_read_per_vm_with_their_enrollment() -> None:
    answer = {
        "links": [
            {"vm_id": "wvm-0a1b2c3d", "link": LINK_A, "state": "live", "enrolled": True},
            {"vm_id": "wvm-1b2c3d4e", "link": LINK_B, "state": "pending", "enrolled": False},
        ],
        "report_s": 30,
    }
    hub = Hub(**{GET: answer})
    assert _run(_link(hub).guest_states()) == {  # the answer names no `own_ask_max_s`: reported as missing
        "wvm-0a1b2c3d": GuestState(state="live", enrolled=True, own_ask_fault="missing"),
        "wvm-1b2c3d4e": GuestState(state="pending", enrolled=False, own_ask_fault="missing"),
    }
    assert hub.requests == [("GET", "/v1/device/guest-links", None)]


ENTRY = {"vm_id": "wvm-2c3d4e5f", "link": LINK_C, "state": "silent", "enrolled": True}
"""An entry of `links` of exactly the contract's form."""


@pytest.mark.parametrize(
    "change",
    [
        {"enrolled": None},
        {"link": None},
        {"vm_id": None},
        {"state": None},
        {"more": "x"},
        {"enrolled": "yes"},
        {"vm_id": 7},
        {"vm_id": "wvm-2C3D4E5F"},
        {"vm_id": "vm-2c3d4e5f"},
        {"link": "c"},
        {"link": LINK_C + "\n"},
        {"vm_id": "wvm-2c3d4e5f\n"},
        {"link": "0193f3a4-0000-4000-8000-00000000000c"},
        {"link": 7},
        {"state": 3},
        {"state": "dead"},
        {"state": ["live"]},
        {"state": "live", "enrolled": False},
    ],
    ids=[
        "no-enrolled",
        "no-link",
        "no-vm-id",
        "no-state",
        "extra-field",
        "enrolled-no-boolean",
        "vm-id-no-text",
        "vm-id-upper-case",
        "vm-id-of-another-kind",
        "link-no-uuid",
        "link-with-a-trailing-newline",
        "vm-id-with-a-trailing-newline",
        "link-no-uuid7",
        "link-no-text",
        "state-no-text",
        "state-unknown",
        "state-no-scalar",
        "live-without-sign-in",
    ],
)
def test_an_entry_outside_its_form_fails_the_whole_read(change: dict[str, object]) -> None:
    """Review 2 of #2235 at fb6ceffa and 94bde651 (E-76, ADR-820 §4 and §5): an entry the contract does not allow - a
    field missing (`None` here removes it) or added, or one of another form - is never left out silently (its VM would
    look unlinked and be asked for a new link): the read fails, and the health pass logs it as `guest_states_unread`
    and asks for no link in that pass."""
    good = {"vm_id": "wvm-0a1b2c3d", "link": LINK_A, "state": "live", "enrolled": True}
    entry = {name: value for name, value in {**ENTRY, **change}.items() if value is not None}
    assert service.guest_entry_valid(ENTRY) is True
    assert service.guest_entry_valid(entry) is False
    with pytest.raises(HubTransportError):
        _run(_link(Hub(**{GET: {"links": [good, entry], "report_s": 30, "own_ask_max_s": 600}})).guest_states())


def test_an_entry_that_is_no_object_and_too_many_entries_fail_the_whole_read() -> None:
    """Review 2 of #2235 at 94bde651: an entry that is no object, and more entries than the contract's `maxItems`, fail
    the read as well."""
    with pytest.raises(HubTransportError):
        _run(_link(Hub(**{GET: {"links": [ENTRY, "live"], "own_ask_max_s": 600}})).guest_states())
    many = [{**ENTRY, "vm_id": f"wvm-{number:08x}"} for number in range(service.GUEST_LINKS_MAX + 1)]
    with pytest.raises(HubTransportError):
        _run(_link(Hub(**{GET: {"links": many, "own_ask_max_s": 600}})).guest_states())
    states = _run(_link(Hub(**{GET: {"links": many[:-1], "own_ask_max_s": 600}})).guest_states())
    assert len(states) == service.GUEST_LINKS_MAX


@pytest.mark.parametrize("first", ["live", "silent"])
def test_two_entries_of_one_vm_fail_the_whole_read_in_either_order(first: str) -> None:
    """Review 2 of #2336 at 5bf70206, defect 3: the hub names one link per work VM; two entries of one VM that
    contradict each other (`live` and `silent`, in either order) are no answer of the contract, so the read fails
    (`guest_links_invalid`) instead of the device keeping the last one."""
    second = "silent" if first == "live" else "live"
    links = [{**ENTRY, "link": LINK_A, "state": first}, {**ENTRY, "link": LINK_B, "state": second}]
    assert service.guest_links_of({"links": links}) is None
    with pytest.raises(HubTransportError, match="guest_links_invalid"):
        _run(_link(Hub(**{GET: {"links": links, "own_ask_max_s": 600}})).guest_states())


@pytest.mark.parametrize(
    ("desired", "unreadable"),
    [
        (None, False),
        ({}, False),
        ({"guest_links": True}, False),
        ({"guest_links": False}, False),
        ({"guest_links": "true"}, True),
        ({"guest_links": 1}, True),
        ({"guest_links": None}, True),
    ],
    ids=["no-state", "absent", "on", "off", "text", "number", "null"],
)
def test_a_guest_links_that_is_no_boolean_is_unreadable(desired: Any, unreadable: bool) -> None:
    """Review 2 of #2235 at fb6ceffa: as `vm.pool.warm_pool_unreadable`, a present `guest_links` that is no boolean is
    reported (`decision_missing`), never taken as a silent off; an absent one is the switch off."""
    assert service.guest_links_unreadable(desired) is unreadable


def test_each_state_carries_the_hubs_own_ask_bound_of_the_answer() -> None:
    """Review 2 of #2235, C2 (E-76): the hub names `own_ask_max_s` in its answer, and every state of that answer
    carries exactly it; the device has no figure of its own."""
    answer = {
        "links": [
            {"vm_id": "wvm-0a1b2c3d", "link": LINK_A, "state": "live", "enrolled": True},
            {"vm_id": "wvm-1b2c3d4e", "link": LINK_B, "state": "silent", "enrolled": True},
        ],
        "report_s": 30,
        "own_ask_max_s": 600,
    }
    assert _run(_link(Hub(**{GET: answer})).guest_states()) == {
        "wvm-0a1b2c3d": GuestState(state="live", enrolled=True, own_ask_max_s=600),
        "wvm-1b2c3d4e": GuestState(state="silent", enrolled=True, own_ask_max_s=600),
    }


@pytest.mark.parametrize(
    ("value", "found", "fault"),
    [
        (600, 600, None),
        (1, 1, None),
        (3600, 3600, None),
        (0, None, "unreadable"),
        (3601, None, "unreadable"),
        (-5, None, "unreadable"),
        (True, None, "unreadable"),
        (600.0, None, "unreadable"),
        ("600", None, "unreadable"),
        (None, None, "unreadable"),
    ],
    ids=["hub", "lowest", "highest", "zero", "too-long", "negative", "boolean", "float", "text", "null"],
)
def test_an_own_ask_bound_outside_the_contract_is_none_and_named_as_unreadable(
    value: object, found: int | None, fault: str | None
) -> None:
    """Review 2 of #2235, C2, and at fb6ceffa: a value outside the contract's form (`device-guest-links.response.json`:
    an integer from 1 to 3600) is treated as none, as is an answer without it, so no state spares a VM its own ask; the
    state names why (`unreadable`, `missing`), and the health pass reports it as `decision_missing`."""
    assert service.own_ask_of({"links": [], "own_ask_max_s": value}) == found
    assert service.own_ask_fault({"links": [], "own_ask_max_s": value}) == fault
    assert service.own_ask_of({"links": []}) is None
    assert service.own_ask_fault({"links": []}) == "missing"
    live = {"vm_id": "wvm-0a1b2c3d", "link": LINK_A, "state": "live", "enrolled": True}
    answer = {"links": [live], "own_ask_max_s": value}
    states = _run(_link(Hub(**{GET: answer})).guest_states())
    expected = GuestState(state="live", enrolled=True, own_ask_max_s=found, own_ask_fault=fault)
    assert states == {"wvm-0a1b2c3d": expected}


def test_states_without_the_route_are_none_and_a_malformed_answer_raises() -> None:
    assert _run(_link(Hub(**{GET: HubRefusal(404, "not_found")})).guest_states()) == {}
    with pytest.raises(HubTransportError):
        _run(_link(Hub(**{GET: {"links": "live"}})).guest_states())
    with pytest.raises(HubRefusal):
        _run(_link(Hub(**{GET: HubRefusal(500, "internal")})).guest_states())


def test_the_end_of_a_vm_is_sent_and_a_hub_without_the_route_is_no_failure() -> None:
    hub = Hub(**{END: {"ended": 1}})
    _run(_link(hub).guest_end(VM))
    assert hub.requests == [("POST", "/v1/device/guest-links/end", {"vm_id": VM.id})]
    _run(_link(Hub(**{END: HubRefusal(404, "not_found")})).guest_end(VM))
    with pytest.raises(HubRefusal):
        _run(_link(Hub(**{END: HubRefusal(403, "forbidden")})).guest_end(VM))


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    return World(dsn=runner_dsn, tmp=tmp_path)


@pytest.mark.parametrize("named", [True, False], ids=["named", "not-named"])
def test_a_deleted_vm_ends_its_links_only_while_the_device_state_names_them(world: World, named: bool) -> None:
    ended: list[str] = []

    async def body(vms: WorkVms) -> str:
        async def guest_end(vm: WorkVm) -> None:
            ended.append(vm.id)

        vms.deps.guest_links = lambda: named
        vms.deps.guest_end = guest_end
        vm = await vms.obtain(session(), scope="task", cpus=4)
        await vms.delete(vm, reason="released")
        await asyncio.gather(*vms.guest_ends)
        return vm.id

    vm_id = world.run(body)
    assert ended == ([vm_id] if named else [])


def test_a_failed_end_is_logged_and_the_deletion_stands(world: World) -> None:
    async def body(vms: WorkVms) -> tuple[str, bool]:
        async def broken(vm: WorkVm) -> None:
            raise HubTransportError("hub_unreachable")

        vms.deps.guest_links = lambda: True
        vms.deps.guest_end = broken
        vm = await vms.obtain(session(), scope="task", cpus=4)
        deleted = await vms.delete(vm, reason="released")
        await asyncio.gather(*vms.guest_ends)
        return vm.id, deleted

    vm_id, deleted = world.run(body)
    assert deleted is True
    assert any(line.startswith(f"runner.workvm guest_end_unsent workvm_id={vm_id}") for line in world.logs)


def test_a_hub_that_does_not_answer_delays_no_deletion_and_the_end_is_still_sent(world: World) -> None:
    """Review 2 of #2235, L1: the first end is sent in a task of its own as well, so a hub that accepts the connection
    and does not answer (up to the hub client's deadline) delays neither the deletion nor the end of the VM's runs; the
    end still reaches the hub once it answers."""
    calls: list[str] = []
    sent: list[str] = []

    async def body(vms: WorkVms) -> tuple[str, bool, list[str], list[str], int]:
        answer = asyncio.Event()

        async def guest_end(vm: WorkVm) -> None:
            calls.append(vm.id)
            await answer.wait()  # the hub does not answer until the test lets it
            sent.append(vm.id)

        vms.deps.guest_links = lambda: True
        vms.deps.guest_end = guest_end
        vm = await vms.obtain(session(), scope="task", cpus=4)
        # the deletion returns although the hub has not answered (a wait for it would run into the time-out)
        deleted = await asyncio.wait_for(vms.delete(vm, reason="released"), timeout=5)
        await asyncio.sleep(0)  # the end's task starts its call, which hangs
        called, answered, pending = list(calls), list(sent), len(vms.guest_ends)
        answer.set()
        await asyncio.wait_for(asyncio.gather(*vms.guest_ends), timeout=5)
        return vm.id, deleted, called, answered, pending

    vm_id, deleted, called, answered, pending = world.run(body)
    assert deleted is True
    assert (called, answered, pending) == ([vm_id], [], 1)  # the call was under way, unanswered, beside the deletion
    assert sent == [vm_id]  # and the end was sent once the hub answered
    assert not any("guest_end_unsent" in line for line in world.logs)


def _held(seconds: int | None) -> HubRefusal:
    """The hub's `429` while a sign-in of the VM holds its link lock, with the delay its `Retry-After` named."""
    return HubRefusal(429, "rate_limited", retry_after=seconds)


@pytest.mark.parametrize(
    ("refusals", "sent", "slept", "unsent"),
    [
        ([_held(1)], 2, [1.0], 0),
        ([_held(2), _held(5)], 3, [2.0, 5.0], 0),
        ([_held(1), _held(None)], 2, [1.0], 1),
        ([_held(None)], 1, [], 1),
        ([HubTransportError("hub_unreachable")], 1, [], 1),
    ],
    ids=["delay-then-sent", "two-delays", "delay-then-none", "no-delay", "no-answer"],
)
def test_an_end_is_sent_again_only_after_the_delay_the_hub_names(
    world: World, refusals: list[Exception], sent: int, slept: list[float], unsent: int
) -> None:
    """Fix 1 of Review 2, third pass: the hub decides the retry (E-76). A refusal that names a delay
    (`HubRefusal.retry_after`) is sent again after exactly that delay, once per such refusal, in a task beside the
    deletion; a refusal or failure without one is logged and nothing more is sent."""
    calls: list[str] = []
    answers = list(refusals)

    async def body(vms: WorkVms) -> tuple[str, bool]:
        async def guest_end(vm: WorkVm) -> None:
            calls.append(vm.id)
            if answers:
                raise answers.pop(0)

        vms.deps.guest_links = lambda: True
        vms.deps.guest_end = guest_end
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.sleeps.clear()
        deleted = await vms.delete(vm, reason="released")
        await asyncio.gather(*vms.guest_ends)
        return vm.id, deleted

    vm_id, deleted = world.run(body)
    assert deleted is True
    assert calls == [vm_id] * sent
    assert world.sleeps == slept
    found = sum(line.startswith(f"runner.workvm guest_end_unsent workvm_id={vm_id}") for line in world.logs)
    assert found == unsent


def test_a_deferred_end_sends_nothing_once_the_device_state_no_longer_names_the_links(world: World) -> None:
    """Fix 2 of Review 2, fourth pass: the switch is turned off while a deferred end waits; after the wait the runner
    reads the device state again and ends the task without calling the hub."""
    named = [True]
    calls: list[str] = []

    def switched_off(_world: World) -> None:
        named[0] = False

    async def body(vms: WorkVms) -> str:
        async def guest_end(vm: WorkVm) -> None:
            calls.append(vm.id)
            raise _held(1)

        vms.deps.guest_links = lambda: named[0]
        vms.deps.guest_end = guest_end
        vm = await vms.obtain(session(), scope="task", cpus=4)
        world.sleeps.clear()
        world.on_sleep = switched_off
        await vms.delete(vm, reason="released")
        await asyncio.gather(*vms.guest_ends)
        return vm.id

    vm_id = world.run(body)
    assert calls == [vm_id]  # the first end only: none after the wait
    assert world.sleeps == [1.0]


def test_a_live_entry_whose_vm_did_not_sign_in_asks_for_no_code_and_the_vm_is_asked(world: World) -> None:
    """Review 2 of #2336 at 245e78c6, defect 5: the hub's answer names a VM `live` that never signed in. Taken as read,
    that VM would need a code while its recent own answer and the `live` spared its ask, so the code would reach no
    ask. The read fails instead, through the real parse of `service.HubLink.guest_states`: no code is asked for in that
    pass, and the VM is asked itself with `list`."""
    asked: list[str] = []

    async def body(vms: WorkVms) -> str:
        async def guest_link(vm: WorkVm) -> GuestGrant | None:
            asked.append(vm.id)
            return None

        vm = await vms.obtain(session(), scope="task", cpus=4)
        entry = {"vm_id": vm.id, "link": LINK_A, "state": "live", "enrolled": False}
        hub = Hub(**{GET: {"links": [entry], "report_s": 30, "own_ask_max_s": 600}})
        vms.deps.guest_links = lambda: True
        vms.deps.guest_states, vms.deps.guest_link = _link(hub).guest_states, guest_link
        vms.asked[vm.id] = world.now  # an own answer of now: a `live` taken as read would spare the ask
        world.shell_calls.clear()
        await vms.health_pass()
        return vm.id

    vm_id = world.run(body)
    assert asked == []
    assert [command for found, command in world.shell_calls if found == vm_id] == ["list"]
    assert world.guest_codes == []
    assert sum("runner.workvm guest_states_unread" in line for line in world.logs) == 1
