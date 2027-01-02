"""U-RUN-workvm service: production wiring of the work VMs (13-work-vm.md sections 6 and 7).

The daemon context is a fake (configuration with the `workvm_*` fields, host, log) and the session service is
replaced; `id` and the `sudo -n pfctl` reads of the boundary check are a fake `run`; the clone bases use a fake
`limactl` run behind a real `Lima`. `free_memory_mib` reads real rows of a migrated runner store. Nothing runs sudo,
limactl or pfctl for real.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import io
import math
import os
import plistlib
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agent_runner.sessions.service as sessions_service
from agent_runner import admission, vm_size
from agent_runner.metrics.probes import Tools
from agent_runner.metrics.vm import top_argv
from agent_runner.runplace import wiring
from agent_runner.sessions import moving
from agent_runner.store.pool import open_pool
from agent_runner.vm import capacity
from agent_runner.vm import records as vm_records
from agent_runner.vm.lima import Lima, LimactlRun, LimaError
from agent_runner.workvm import accounts, firewall, records, service
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import VOLUME_POLL, Identity, Settings, WorkVms
from agent_runner.workvm.placed_source import PlacedShell
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.service import Bases, Boundary
from agent_runner.workvm.shell import SlotCommand, VmShell

ROOT = Path(__file__).resolve().parents[4]
WALL = 1_800_000_000.0
SLOTS = [(0, "agentwvm00", 47200), (1, "agentwvm01", 47201)]
SUDO = ("/usr/bin/sudo", "-n")


# -- run_command -------------------------------------------------------------------------------------------------


def test_run_command_runs_and_fails_closed(tmp_path: Path) -> None:
    done = service.run_command([sys.executable, "-c", "print('hi')"], 20.0)
    assert (done.returncode, done.stdout) == (0, "hi\n")
    missing = service.run_command([str(tmp_path / "nowhere")], 5.0)
    assert (missing.returncode, missing.stdout, missing.stderr) == (1, "", "")
    slow = service.run_command([sys.executable, "-c", "import time; time.sleep(30)"], 0.3)
    assert (slow.returncode, slow.args) == (1, [sys.executable, "-c", "import time; time.sleep(30)"])


# -- Boundary ----------------------------------------------------------------------------------------------------


Answers = dict[tuple[str, ...], tuple[int, str | None]]


class FakeRun:
    def __init__(self, answers: Mapping[tuple[str, ...], tuple[int, str | None]]) -> None:
        self.answers = dict(answers)
        self.calls: list[tuple[tuple[str, ...], float]] = []

    def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        key = tuple(argv)
        self.calls.append((key, timeout))
        code, out = self.answers.get(key, (0, ""))
        return subprocess.CompletedProcess(list(argv), code, out, "")


def healthy(egress: str | None = "utun4") -> Answers:
    slots = [firewall.Slot(index, account, 601 + index, port) for index, account, port in SLOTS]
    rendered = firewall.render(slots, egress, service.BANDWIDTH_MBIT)
    table = "".join(f"   {entry}\n" for entry in [*firewall.BLOCKED_V4, *firewall.BLOCKED_V6])
    return {
        ("/usr/bin/id", "-u", "agentwvm00"): (0, "601\n"),
        ("/usr/bin/id", "-u", "agentwvm01"): (0, "602\n"),
        (*SUDO, "/sbin/pfctl", "-s", "info"): (0, "Status: Enabled for 0 days 01:02:03\n"),
        (*SUDO, "/sbin/pfctl", "-a", "com.apple/000.agent.workvm", "-sr"): (0, rendered),
        (*SUDO, "/sbin/pfctl", "-sr"): (0, 'anchor "com.apple/*" all\nanchor "com.cloudflare.warp_svc" all\n'),
        (*SUDO, "/sbin/pfctl", "-s", "Interfaces", "-v"): (0, "lo0\nen0\n"),
        (*SUDO, "/sbin/pfctl", "-a", "com.apple/000.agent.workvm", "-t", "workvm_blocked", "-T", "show"): (0, table),
        (*SUDO, "/sbin/pfctl", "-a", "com.apple", "-sA"): (0, "  com.apple/000.agent.workvm\n"),
    }


def boundary_config(**changes: Any) -> SimpleNamespace:
    values: dict[str, Any] = {"workvm_slots_self": False, "test_mode": False}
    values.update(changes)
    return SimpleNamespace(**values)


def watching(state: str | None = "ok utun4") -> Any:
    """The watcher's state line as `firewall.read_state` gives it (None: no fresh state, no watcher runs)."""
    return lambda: state


def check(answers: Answers, state: str | None = "ok utun4", **changes: Any) -> tuple[bool, FakeRun, Boundary]:
    run = FakeRun(answers)
    boundary = Boundary(boundary_config(**changes), SLOTS, run, watcher_state=watching(state))
    ok = asyncio.run(boundary())
    return ok, run, boundary


def test_boundary_holds_on_the_healthy_filter() -> None:
    ok, run, boundary = check(healthy())
    assert (ok, boundary.internet) == (True, True)
    assert [argv[:3] for argv, _ in run.calls][:3] == [
        ("/usr/bin/id", "-u", "agentwvm00"),
        ("/usr/bin/id", "-u", "agentwvm01"),
        (*SUDO, "/sbin/pfctl"),
    ]
    assert all(timeout > 0 for _, timeout in run.calls)


def test_boundary_holds_without_internet_while_the_client_is_down() -> None:
    ok, _, boundary = check(healthy(None))
    assert (ok, boundary.internet) == (True, False)


def test_boundary_is_cached_for_the_ttl() -> None:
    run = FakeRun(healthy())
    boundary = Boundary(boundary_config(), SLOTS, run, watcher_state=watching())

    async def twice() -> list[bool]:
        first = await boundary()
        count = len(run.calls)
        run.answers[(*SUDO, "/sbin/pfctl", "-s", "info")] = (1, "")
        second = await boundary()
        assert len(run.calls) == count
        boundary.checked_at -= service.BOUNDARY_TTL
        third = await boundary()
        assert len(run.calls) > count
        assert boundary.internet is False
        return [first, second, third]

    assert asyncio.run(twice()) == [True, True, False]


def test_boundary_reads_the_slot_uids_once_while_the_filter_holds() -> None:
    """2026-12-22: `opendirectoryd` of a production runner device answered no lookup for 13 hours. Every check read each
    slot's UID with `id -u <account>`, a directory lookup, every minute (red before: the second check below ran both
    again); a stalled lookup would end the check fail-closed and tear every work VM down. The UIDs are kept while the
    filter holds; a check that finds a problem - or a UID the anchor refuses - reads them afresh the next time."""
    run = FakeRun(healthy())
    boundary = Boundary(boundary_config(), SLOTS, run, watcher_state=watching())
    reads = ("/usr/bin/id", "-u")

    def uid_reads() -> int:
        return sum(1 for argv, _ in run.calls if argv[:2] == reads)

    async def rounds() -> list[bool]:
        results = [await boundary()]
        assert (uid_reads(), boundary.uids) == (2, {"agentwvm00": 601, "agentwvm01": 602})
        boundary.checked_at -= service.BOUNDARY_TTL
        results.append(await boundary())
        assert uid_reads() == 2  # no lookup: the filter held
        run.answers[(*SUDO, "/sbin/pfctl", "-s", "info")] = (0, "Status: Disabled\n")
        boundary.checked_at -= service.BOUNDARY_TTL
        results.append(await boundary())
        assert (uid_reads(), boundary.uids) == (2, {})  # a problem: forgotten
        run.answers[(*SUDO, "/sbin/pfctl", "-s", "info")] = (0, "Status: Enabled\n")
        run.answers[(*reads, "agentwvm01")] = (0, "601\n")  # the same UID twice: the anchor refuses it
        boundary.checked_at -= service.BOUNDARY_TTL
        results.append(await boundary())
        assert (uid_reads(), boundary.uids) == (4, {})
        return results

    assert asyncio.run(rounds()) == [True, True, False, False]


class Racing(dict[str, int]):
    """The shared UID cache of a `Boundary` that another check empties right after each read of it (two checks run
    in threads of their own past the TTL)."""

    def __contains__(self, key: object) -> bool:
        found = super().__contains__(key)
        self.clear()
        return found

    def get(self, key: str, default: int | None = None) -> int | None:  # type: ignore[override]
        found = super().get(key, default)
        self.clear()
        return found


def test_a_uid_cache_emptied_during_a_check_never_raises() -> None:
    """A check that empties the cache between another check's look into it and its use of the UID: the other check
    still answers from what it read (red before: `KeyError` out of a fail-closed function)."""
    run = FakeRun(healthy())
    cache = Racing({"agentwvm00": 601, "agentwvm01": 602})
    status = service.boundary_status(SLOTS, run, watching(), cache)
    expected = service.boundary_status(SLOTS, FakeRun(healthy()), watching())
    assert status == expected
    assert [argv for argv, _ in run.calls if argv[:2] == ("/usr/bin/id", "-u")] == [("/usr/bin/id", "-u", "agentwvm01")]
    assert "agentwvm01" in cache  # the read UID was stored; the look empties it (the race the old `in` test lost)
    assert cache == {}


@pytest.mark.parametrize(("test_mode", "expected"), [(True, True), (False, False), (None, False)])
def test_boundary_in_self_mode_needs_no_filter(test_mode: bool | None, expected: bool) -> None:
    ok, run, boundary = check({}, workvm_slots_self=True, test_mode=test_mode)
    assert (ok, boundary.internet, asyncio.run(boundary.holds())) == (expected, expected, expected)
    assert run.calls == []


@pytest.mark.parametrize(
    "changes",
    [
        {("/usr/bin/id", "-u", "agentwvm01"): (1, "")},
        {("/usr/bin/id", "-u", "agentwvm00"): (0, "no such user\n")},
        {(*SUDO, "/sbin/pfctl", "-s", "info"): (0, "Status: Disabled\n")},
        {(*SUDO, "/sbin/pfctl", "-s", "info"): (1, None)},
        {("/usr/bin/id", "-u", "agentwvm01"): (0, "0\n")},
    ],
)
def test_boundary_fails_closed(changes: Answers) -> None:
    ok, _, boundary = check({**healthy(), **changes})
    assert (ok, boundary.internet) == (False, False)


@pytest.mark.parametrize(
    ("state", "problem"),
    [
        (None, "watcher_down"),
        ("unhooked", "watcher_unhooked"),
        ("unordered", "watcher_unordered"),
        ("", "watcher_state"),
    ],
)
def test_boundary_fails_without_a_running_watcher(state: str | None, problem: str) -> None:
    """HOT-57: the filter itself may look right (the anchor loaded once), but without a watcher with a fresh `ok` it
    is not kept: the boundary fails and names the watcher first."""
    ok, _, boundary = check(healthy(), state=state)
    assert (ok, boundary.internet, boundary.problems) == (False, False, (problem,))
    # only a missing watcher keeps the running VMs for a while (the reload of `workvm install`, HOT-57)
    assert boundary.held is (problem == "watcher_down")


def test_boundary_status_names_the_watcher_before_the_filter() -> None:
    answers = {**healthy(), (*SUDO, "/sbin/pfctl", "-a", "com.apple/000.agent.workvm", "-sr"): (0, "pass all\n")}
    status = service.boundary_status(SLOTS, FakeRun(answers), watching(None))
    assert status is not None
    assert status.problems == ("watcher_down", "anchor_mismatch")
    assert service.boundary_status(SLOTS, FakeRun(healthy()), watching()) == firewall.check(
        firewall.sudo_run(FakeRun(healthy())), [firewall.Slot(i, a, 601 + i, p) for i, a, p in SLOTS], 500
    )


def test_boundary_status_fails_closed_on_an_anchor_without_the_guard() -> None:
    """Upgrade (spec 13 section 6.6): the new runner starts before the release's `workvm install` loads the anchor with
    the unattributed guard; the anchor of the older installation is `anchor_mismatch`, so no work VM starts and none
    stays until the install loaded the guard."""
    key = (*SUDO, "/sbin/pfctl", "-a", "com.apple/000.agent.workvm", "-sr")
    current = healthy()[key][1]
    assert current is not None
    older = "\n".join(line for line in current.splitlines() if "user unknown" not in line) + "\n"
    assert current.count("user unknown") == 4
    status = service.boundary_status(SLOTS, FakeRun({**healthy(), key: (0, older)}), watching())
    assert status is not None
    assert status.problems == ("anchor_mismatch",)
    ok, _, _ = check({**healthy(), key: (0, older)})
    assert ok is False


def test_boundary_status_refuses_a_slot_the_anchor_refuses() -> None:
    answers = {**healthy(), ("/usr/bin/id", "-u", "agentwvm01"): (0, "601\n")}  # the same UID twice
    assert service.boundary_status(SLOTS, FakeRun(answers), watching()) is None


def test_boundary_raises_the_alarm_once_and_logs_the_recovery() -> None:
    """HOT-57: the boundary that stops holding is reported (log line and audit row through `alert`), once per failure,
    and its recovery is logged. A watcher that is only missing (`watcher_down`, the filter matches) keeps the running
    VMs for `WATCHER_GRACE` (the reload of `workvm install`) and raises no alarm before; new VMs wait meanwhile."""
    lines: list[str] = []
    raised: list[tuple[str, ...]] = []
    state: list[str | None] = [None]

    async def alert(problems: Sequence[str]) -> None:
        raised.append(tuple(problems))

    boundary = Boundary(
        boundary_config(), SLOTS, FakeRun(healthy()), watcher_state=lambda: state[0], log=lines.append, alert=alert
    )

    async def rounds() -> list[tuple[bool, bool]]:
        seen = []
        for value, age in ((None, 0.0), (None, service.WATCHER_GRACE), ("ok utun4", 0.0), (None, 0.0)):
            state[0] = value
            boundary.checked_at -= service.BOUNDARY_TTL
            if boundary.down_since is not None:
                boundary.down_since -= age
            seen.append((await boundary(), await boundary.holds()))
        return seen

    assert asyncio.run(rounds()) == [(False, True), (False, False), (True, True), (False, True)]
    assert raised == [("watcher_down",)]
    assert lines == [
        "runner.alert workvm_boundary problems=watcher_down",
        "runner.workvm boundary_restored",
    ]


def test_a_load_during_the_check_keeps_the_work_vms_and_a_real_mismatch_is_named() -> None:
    """2026-12-24: the watcher's load cut the runner's listing off and the guard deleted every work VM of the device,
    for the `BOUNDARY_TTL` until the next check (red before: not held, `anchor_mismatch`). A filter that really
    deviates ends them at once, and the alarm says how."""
    anchor = (*SUDO, "/sbin/pfctl", "-a", "com.apple/000.agent.workvm", "-sr")
    whole = healthy()[anchor][1]
    assert whole is not None
    half = "\n".join(line for line in whole.splitlines() if line.startswith(("pass", "block")))[:400]
    half = half.rpartition("\n")[0] + "\n"
    reads = [(half, "pfctl: DIOCGETRULE: Resource busy\n"), (whole, ""), (half, "")]
    fake = FakeRun(healthy())
    lines: list[str] = []

    def run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        done = fake(argv, timeout)
        if tuple(argv) == anchor:
            done.stdout, done.stderr = reads.pop(0)
        return done

    boundary = Boundary(boundary_config(), SLOTS, run, watcher_state=watching(), log=lines.append)

    async def rounds() -> list[bool]:
        first = await boundary.holds()
        assert (lines, len(reads)) == ([], 1)
        boundary.checked_at -= service.BOUNDARY_TTL
        return [first, await boundary.holds()]

    assert asyncio.run(rounds()) == [True, False]
    assert len(lines) == 1
    assert lines[0].startswith("runner.alert workvm_boundary problems=anchor_mismatch missing=")
    assert lines[0].endswith(" additional=-")
    assert "601" not in lines[0]


def test_a_missing_watcher_is_checked_again_soon() -> None:
    """While only the watcher is missing the check is repeated after `WATCHER_RECHECK`, not after the full TTL: a
    device whose watcher is back offers work VMs within seconds."""
    state: list[str | None] = [None]
    boundary = Boundary(boundary_config(), SLOTS, FakeRun(healthy()), watcher_state=lambda: state[0])

    async def rounds() -> list[bool]:
        first = await boundary()
        state[0] = "ok utun4"
        cached = await boundary()
        boundary.checked_at -= service.WATCHER_RECHECK
        return [first, cached, await boundary()]

    assert asyncio.run(rounds()) == [False, False, True]
    assert service.WATCHER_RECHECK < service.BOUNDARY_TTL < service.WATCHER_GRACE


def test_retired_slots_are_the_ones_the_anchor_file_blocks_entirely(tmp_path: Path) -> None:
    """HOT-57: only a slot whose account the install's anchor file blocks as retired counts as retired; an unknown UID,
    a UID of another account, a slot within the count and a missing file name none."""
    slots = [firewall.Slot(0, "agentwvm00", 601, 47200)]
    names = {640: "agentwvm02", 641: "agentwvm03", 650: "someone", 601: "agentwvm00"}
    text = firewall.render(slots, None, 500, retired=[640, 641, 650, 660])
    found = service.retired_slots("agent", 2, 47200, anchor_text=lambda: text, account_of=names.get)
    assert found == frozenset({2, 3})
    assert service.retired_slots("agent", 4, 47200, anchor_text=lambda: text, account_of=names.get) == frozenset()
    assert service.retired_slots("agent", 1, 47200, anchor_text=lambda: "", account_of=names.get) == frozenset()
    anchor = tmp_path / "anchor"
    assert service._anchor_text(str(anchor)) == ""
    anchor.write_text(text, encoding="utf-8")
    assert service._anchor_text(str(anchor)) == text
    assert service._account_of(os.getuid()) is not None
    assert service._account_of(2**31 - 7) is None


def test_the_account_of_a_retired_uid_is_asked_in_a_bounded_subprocess() -> None:
    """2026-12-22: the runner's own `pwd.getpwuid` hung with a stalled directory service, without a time limit. The
    name is asked with `id -un <uid>` in a subprocess of 10 s; no answer in time (`run_command` answers 1) is
    unknown."""
    asked: list[tuple[list[str], float]] = []

    def run(answer: tuple[int, str]) -> Any:
        def call(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
            asked.append((list(argv), timeout))
            return subprocess.CompletedProcess(list(argv), answer[0], answer[1], "")

        return call

    assert service._account_of(640, run((0, "agentwvm02\n"))) == "agentwvm02"
    assert service._account_of(640, run((1, ""))) is None  # timed out or unknown
    assert service._account_of(640, run((0, "\n"))) is None
    assert asked[0] == (["/usr/bin/id", "-un", "640"], 10.0)


def test_the_installed_slots_come_from_the_wrapper_without_a_lookup(tmp_path: Path) -> None:
    """2026-12-22: every `id -u <account>` of the daemon's start ran into its 10 s limit while the directory service
    of a production runner device hung (red before: each slot was asked). The UID table the install writes into the
    wrapper names the installed accounts; only beside an older wrapper are they asked."""
    slots = accounts.slot_accounts("agent", 4, 47200)
    text = accounts.wrapper_script({"agentwvm00": 601, "agentwvm01": 602, "agentwvm03": 604})
    assert accounts.wrapper_accounts(text) == {"agentwvm00": 601, "agentwvm01": 602, "agentwvm03": 604}
    assert INSTALLED_SLOTS(slots, lambda: text) == slots[:2]  # from the first one on, as before
    older = 'user=$(/usr/bin/id -un)\ncase "$user" in\n  agentwvm00|agentwvm01) ;;\n'
    assert accounts.wrapper_accounts(older) is None
    assert INSTALLED_SLOTS(slots, lambda: older) == slots  # asked one by one (`installed`, faked here)
    wrapper = tmp_path / "wrapper"
    assert service._wrapper_text(str(wrapper)) == ""
    wrapper.write_text(text, encoding="utf-8")
    assert service._wrapper_text(str(wrapper)) == text


def test_a_filter_problem_never_gets_the_grace_of_a_missing_watcher() -> None:
    answers = {**healthy(), (*SUDO, "/sbin/pfctl", "-a", "com.apple/000.agent.workvm", "-sr"): (0, "pass all\n")}
    for state in (None, "ok utun4"):
        boundary = Boundary(boundary_config(), SLOTS, FakeRun(answers), watcher_state=watching(state))
        assert asyncio.run(boundary.holds()) is False
        assert boundary.down_since is None


def test_boundary_alarm_failure_is_logged_not_raised() -> None:
    lines: list[str] = []

    async def broken(_problems: Sequence[str]) -> None:
        raise RuntimeError("outbox")

    boundary = Boundary(boundary_config(), SLOTS, FakeRun({}), log=lines.append, alert=broken)
    assert asyncio.run(boundary()) is False
    assert boundary.problems == ("unreadable",)
    assert lines == [
        "runner.alert workvm_boundary problems=unreadable",
        "runner.workvm boundary_alert_failed error=RuntimeError",
    ]
    assert asyncio.run(service._no_boundary_alarm(("x",))) is None


def test_boundary_alarm_writes_the_audit_row(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    items: list[tuple[str, dict[str, Any]]] = []

    class Outbox:
        async def enqueue(self, _conn: Any, kind: str, body: dict[str, Any]) -> None:
            items.append((kind, body))

    @contextlib.asynccontextmanager
    async def transaction() -> AsyncIterator[None]:
        yield None

    env = SimpleNamespace(outbox=Outbox(), transaction=transaction)
    found: list[Any] = [None]
    monkeypatch.setattr(sessions_service, "service_for", lambda _context: found[0])
    alarm = service.BoundaryAlarm(SimpleNamespace())
    asyncio.run(alarm(("watcher_down", "anchor_mismatch")))
    assert items == []  # no session service yet: nothing to write
    found[0] = SimpleNamespace(env=env)
    asyncio.run(alarm(("watcher_down", "anchor_mismatch")))
    asyncio.run(alarm(()))
    assert items == [
        (
            "audit",
            {
                "action": "runner.alert",
                "result": "failed",
                "target_kind": "workvm_boundary",
                "target_id": "watcher_down",
                "detail": {"alert": "workvm_boundary", "value": 2},
            },
        ),
        (
            "audit",
            {
                "action": "runner.alert",
                "result": "failed",
                "target_kind": "workvm_boundary",
                "target_id": "unknown",
                "detail": {"alert": "workvm_boundary", "value": 0},
            },
        ),
    ]


# -- templates and bases -----------------------------------------------------------------------------------------


def test_image_disk_and_default_template(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert service.image_disk("wimg-1") == Path("/var/agent-workvm/images/wimg-1.img")
    monkeypatch.setattr(service, "IMAGES_DIR", tmp_path)
    assert service.image_disk("wimg-1") == tmp_path / "wimg-1.img"
    assert service.image_disk("wimg-1", Path("/e")) == Path("/e/wimg-1.img")
    assert service.default_template() == ROOT / "images" / "workvm.yaml"
    assert service.default_template().is_file()


def test_base_template_replaces_the_image_block() -> None:
    template = (
        "vmType: vz\n"
        "images:\n"
        '- location: "https://example.invalid/a.img"\n'
        "  arch: aarch64\n"
        '  digest: "sha256:00"\n'
        "- location: other\n"
        "# comment\n"
        "cpus: 4\n"
    )
    assert service.base_template(template, Path("/d/w.img")) == (
        'vmType: vz\nimages:\n- location: "/d/w.img"\n  arch: aarch64\n# comment\ncpus: 4\n'
    )
    assert service.base_template("a: 1\n  b: 2\n- c\n", Path("/x")) == "a: 1\n  b: 2\n- c\n"
    assert service.base_template("images:\n- location: x\n", Path("/x")) == (
        'images:\n- location: "/x"\n  arch: aarch64\n'
    )


def test_base_template_of_the_real_work_template() -> None:
    text = service.base_template((ROOT / "images" / "workvm.yaml").read_text(encoding="utf-8"), Path("/i/w.img"))
    assert '- location: "/i/w.img"' in text
    assert "https://" not in text
    assert "digest:" not in text
    assert "\ncpus: 4\n" in text


@dataclass
class FakeLimactl:
    """`limactl list --json NAME`, `create` and `delete -f` of one slot's Lima home; `disks` names the disk in GiB of an
    instance (else none listed), `delete_fails` and `create_fails` make that call fail; `specs` holds the text and the
    mode of each template at its `create`; `hold` keeps a `create` running from `began` until it is set."""

    instances: set[str] = field(default_factory=set)
    calls: list[list[str]] = field(default_factory=list)
    disks: dict[str, int] = field(default_factory=dict)
    delete_fails: bool = False
    create_fails: bool = False
    specs: list[tuple[str, int]] = field(default_factory=list)
    began: threading.Event = field(default_factory=threading.Event)
    hold: threading.Event | None = None

    def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        if argv[:2] == ["list", "--json"]:
            name = argv[2]
            if name not in self.instances:
                return subprocess.CompletedProcess(list(argv), 1, "", f'level=fatal msg="No instance matching {name}"')
            disk = f', "disk": {self.disks[name] * 1024**3}' if name in self.disks else ""
            line = f'{{"name": "{name}", "status": "Stopped", "dir": "/l/{name}"{disk}}}\n'
            return subprocess.CompletedProcess(list(argv), 0, line, "")
        if argv[0] == "create":
            if self.create_fails:
                return subprocess.CompletedProcess(list(argv), 1, "", 'level=fatal msg="boom"')
            spec = Path(argv[3])
            self.began.set()
            assert self.hold is None or self.hold.wait(10)
            self.specs.append((spec.read_text(encoding="utf-8"), spec.stat().st_mode & 0o777))
            self.instances.add(argv[2].removeprefix("--name="))
        if argv[0] == "delete":
            if self.delete_fails:
                return subprocess.CompletedProcess(list(argv), 1, "", 'level=fatal msg="busy"')
            self.instances.discard(argv[2])
            self.disks.pop(argv[2], None)
        return subprocess.CompletedProcess(list(argv), 0, "", "")


@dataclass(frozen=True)
class FakeCommand(SlotCommand):
    homes: Mapping[int, FakeLimactl] = field(default_factory=dict, compare=False)

    def sync_runner(self, slot: int) -> LimactlRun:
        return self.homes[slot]


def test_bases_in_self_mode_clone_the_image_itself(tmp_path: Path) -> None:
    bases = Bases(SlotCommand(()), "agent-", tmp_path / "missing.yaml", None)
    assert asyncio.run(bases(3, "agent-wimg-1")) == "agent-wimg-1"


def test_bases_with_slot_accounts_create_one_base_per_slot(tmp_path: Path) -> None:
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "agent-wimg-1.img").write_bytes(b"disk")
    template = tmp_path / "workvm.yaml"
    template.write_text('images:\n- location: "https://x"\n  arch: aarch64\ncpus: 4\n', encoding="utf-8")
    homes = {0: FakeLimactl(), 1: FakeLimactl()}
    bases = Bases(FakeCommand(("agentwvm00", "agentwvm01"), homes=homes), "agent-", template, tmp_path / "images")
    name = "agent-wbase-" + hashlib.sha256(b"agent-wimg-1").hexdigest()[:8]
    text = f'images:\n- location: "{tmp_path}/images/agent-wimg-1.img"\n  arch: aarch64\ncpus: 4\n'
    specs = [str(tmp_path / "images" / f".agent-wimg-1.{slot}.yaml") for slot in (0, 1)]

    assert asyncio.run(bases(0, "agent-wimg-1")) == name
    assert homes[0].calls == [["list", "--json", name], ["create", "-y", f"--name={name}", specs[0]]]
    assert homes[0].specs == [(text, 0o644)]

    # the base exists: nothing is created again
    assert asyncio.run(bases(0, "agent-wimg-1")) == name
    assert homes[0].calls[2:] == [["list", "--json", name]]

    # another slot creates its own base from a template of its own; no template stays beside the exported disk
    assert asyncio.run(bases(1, "agent-wimg-1")) == name
    assert homes[1].calls == [["list", "--json", name], ["create", "-y", f"--name={name}", specs[1]]]
    assert homes[1].specs == [(text, 0o644)]
    assert [path.name for path in (tmp_path / "images").iterdir()] == ["agent-wimg-1.img"]


def test_a_base_that_cannot_be_created_leaves_no_template(tmp_path: Path) -> None:
    bases, home = base_world(tmp_path, 3)
    home.create_fails = True
    with pytest.raises(LimaError):
        asyncio.run(bases(0, "agent-wimg-1"))
    assert [path.name for path in (tmp_path / "images").iterdir()] == ["agent-wimg-1.img"]


def test_a_cancelled_creation_of_a_base_keeps_its_template_until_lima_ended(tmp_path: Path) -> None:
    bases, home = base_world(tmp_path, 3)
    home.hold = threading.Event()

    async def scenario() -> None:
        assert home.hold is not None
        start = asyncio.create_task(bases(0, "agent-wimg-1"))
        while not home.began.is_set():
            await asyncio.sleep(0.01)
        start.cancel()
        await asyncio.sleep(0.05)
        assert not start.done()  # the caller still holds the slot's base lock
        assert (tmp_path / "images" / ".agent-wimg-1.0.yaml").is_file()
        home.hold.set()
        with pytest.raises(asyncio.CancelledError):
            await start

    asyncio.run(scenario())
    assert len(home.specs) == 1  # Lima read the whole template
    assert [path.name for path in (tmp_path / "images").iterdir()] == ["agent-wimg-1.img"]


def test_the_templates_a_crash_left_are_removed_per_slot(tmp_path: Path) -> None:
    bases, _home = base_world(tmp_path, 3)
    images = tmp_path / "images"
    for name in (".agent-wimg-0.1.yaml", ".agent-wimg-1.1.yaml", ".agent-wimg-1.11.yaml"):
        (images / name).write_text("cpus: 4\n", encoding="utf-8")
    asyncio.run(bases.clear_templates(1))
    assert sorted(path.name for path in images.iterdir()) == [".agent-wimg-1.11.yaml", "agent-wimg-1.img"]
    asyncio.run(Bases(SlotCommand(()), "agent-", tmp_path / "w.yaml", None).clear_templates(1))  # self mode: none


def test_base_template_sets_the_disk_of_the_base() -> None:
    assert service.base_template("cpus: 4\ndisk: 50GiB\nmounts: []\n", Path("/x"), 15) == (
        "cpus: 4\ndisk: 15GiB\nmounts: []\n"
    )
    assert service.base_template("disk: 50GiB\n", Path("/x")) == "disk: 50GiB\n"  # no disk given: kept
    real = (ROOT / "images" / "workvm.yaml").read_text(encoding="utf-8")
    assert "\ndisk: 25GiB\n" in service.base_template(real, Path("/i/w.img"), 25)


def test_the_smallest_disk_of_a_class_comes_from_the_catalogue() -> None:
    """Decision of 2026-12-15 (Review 1 of #1304): a base has the smallest disk of the device class's table."""
    assert service.smallest_disk_gib(vm_size.M6) == 15
    assert service.smallest_disk_gib(vm_size.M5) == 15


def base_world(tmp_path: Path, image_gib: int, *, vm_class: str = vm_size.M6) -> tuple[Bases, FakeLimactl]:
    """`Bases` of one slot whose image has an exported (sparse) disk of `image_gib` and a template of 50 GiB."""
    images = tmp_path / "images"
    images.mkdir()
    with (images / "agent-wimg-1.img").open("wb") as disk:
        disk.truncate(image_gib * 1024**3)
    template = tmp_path / "workvm.yaml"
    template.write_text('images:\n- location: "https://x"\n  arch: aarch64\ndisk: 50GiB\n', encoding="utf-8")
    home = FakeLimactl()
    bases = Bases(FakeCommand(("agentwvm00",), homes={0: home}), "agent-", template, images, vm_class=vm_class)
    return bases, home


@pytest.mark.parametrize(
    ("vm_class", "image_gib", "wanted"),
    [(vm_size.M6, 3, 15), (vm_size.M5, 3, 15), (vm_size.M6, 50, 50), (vm_size.M5, 60, 60)],
)
def test_a_base_has_the_smallest_disk_of_the_class_but_not_less_than_its_image(
    tmp_path: Path, vm_class: str, image_gib: int, wanted: int
) -> None:
    """Lima creates no disk smaller than its source image ("specified size ... is smaller than the original image
    size"): an image built with 50 GiB keeps its bases at 50 GiB."""
    bases, home = base_world(tmp_path, image_gib, vm_class=vm_class)
    assert asyncio.run(bases.disk_gib("agent-wimg-1")) == wanted
    asyncio.run(bases(0, "agent-wimg-1"))
    assert f"\ndisk: {wanted}GiB\n" in home.specs[0][0]
    assert [call[0] for call in home.calls] == ["list", "create"]


def test_the_disk_of_a_base_without_its_image_or_in_self_mode(tmp_path: Path) -> None:
    bases = Bases(SlotCommand(()), "agent-", tmp_path / "w.yaml", tmp_path, vm_class=vm_size.M5)
    assert asyncio.run(bases.disk_gib("agent-wimg-1")) == 15  # no exported disk (yet): the class's smallest
    assert bases.disks == {}  # nothing kept until the exported disk is there
    with (tmp_path / "agent-wimg-1.img").open("wb") as disk:
        disk.truncate(40 * 1024**3)
    assert asyncio.run(bases.disk_gib("agent-wimg-1")) == 40
    assert bases.disks == {"agent-wimg-1": 40}
    self_mode = Bases(SlotCommand(()), "agent-", tmp_path / "w.yaml", None)
    assert asyncio.run(self_mode.disk_gib("agent-wimg-1")) == 0


def test_a_base_of_a_larger_disk_is_replaced(tmp_path: Path) -> None:
    bases, home = base_world(tmp_path, 3)
    lines: list[str] = []
    bases.log = lines.append
    name = "agent-wbase-" + hashlib.sha256(b"agent-wimg-1").hexdigest()[:8]
    home.instances.add(name)
    home.disks[name] = 50

    assert asyncio.run(bases(0, "agent-wimg-1")) == name
    assert [call[0] for call in home.calls] == ["list", "delete", "create"]
    assert lines == ["runner.workvm.base.replaced slot=0 from_gib=50 to_gib=15"]
    assert "\ndisk: 15GiB\n" in home.specs[0][0]

    # a base of the wanted disk (or less) stays
    home.calls.clear()
    home.disks[name] = 15
    assert asyncio.run(bases(0, "agent-wimg-1")) == name
    assert [call[0] for call in home.calls] == ["list"]


def test_a_base_whose_deletion_fails_stays_for_the_clone(tmp_path: Path) -> None:
    bases, home = base_world(tmp_path, 3)
    lines: list[str] = []
    bases.log = lines.append
    name = "agent-wbase-" + hashlib.sha256(b"agent-wimg-1").hexdigest()[:8]
    home.instances.add(name)
    home.disks[name] = 50
    home.delete_fails = True

    assert asyncio.run(bases(0, "agent-wimg-1")) == name
    assert [call[0] for call in home.calls] == ["list", "delete"]  # kept: the clone keeps its 50 GiB (`_clone_disk`)
    assert lines == ["runner.workvm.base.replace_failed slot=0 code=lima_failed"]


def test_bases_without_the_exported_disk_fail_with_its_path(tmp_path: Path) -> None:
    (tmp_path / "images").mkdir()
    home, lines = FakeLimactl(), list[str]()
    bases = Bases(FakeCommand(("agentwvm00",), homes={0: home}), "agent-", tmp_path / "w.yaml", tmp_path / "images")
    bases.log = lines.append
    with pytest.raises(WorkVmError) as caught:
        asyncio.run(bases(0, "agent-wimg-1"))
    assert (caught.value.code, caught.value.name) == ("workvm_image_missing", "agent-wimg-1")
    assert lines == [f"runner.workvm.base.failed slot=0 path={tmp_path}/images/agent-wimg-1.img"]
    assert [call[0] for call in home.calls] == ["list"]
    assert list((tmp_path / "images").iterdir()) == []


def test_bases_log_nothing_by_default(tmp_path: Path) -> None:
    bases = Bases(FakeCommand(("agentwvm00",), homes={0: FakeLimactl()}), "agent-", tmp_path / "w.yaml", tmp_path)
    with pytest.raises(WorkVmError):
        asyncio.run(bases(0, "agent-wimg-1"))


# -- workvms_for -------------------------------------------------------------------------------------------------


def config(home: Path, **changes: Any) -> SimpleNamespace:
    values: dict[str, Any] = {
        "home": home,
        "tmp_dir": home / "tmp",
        "memory_reserve_mib": 4096,
        "vm_pool_memory_mib": 8192,
        "cpu_load_max_percent": 85,
        "test_mode": False,
        "vm_prefix": "agent",
        "workvm_slots_self": False,
        "workvm_max_cpus": 8,
        "workvm_run_limit": None,
        "workvm_idle_seconds": 14400,
        "workvm_pool_size": 1,
        "vm_class": "M6",  # the device's class (`vm.device_class`)
        "workvm_queue_seconds": 900,
        "workvm_ssh_port_base": 47200,
        "workvm_template": None,
        "browser_idle_seconds": 900,
        "browser_live_max_kbps": 2000,
        "browser_search_url": "https://search.test/?q={q}",
        "log_max_mib": 2,
    }
    values.update(changes)
    return SimpleNamespace(**values)


async def host_sleep(seconds: float) -> None:
    return None


def context(home: Path, **changes: Any) -> SimpleNamespace:
    return SimpleNamespace(config=config(home, **changes), host=SimpleNamespace(sleep=host_sleep), log=io.StringIO())


def fake_service(monkeypatch: pytest.MonkeyPatch, db: Any = None, found: bool = True) -> list[Any]:
    seen: list[Any] = []

    def service_for(ctx: Any) -> Any:
        seen.append(ctx)
        env = SimpleNamespace(db=db, wall=lambda: WALL, storage_key=b"k" * 32)
        return SimpleNamespace(env=env) if found else None

    monkeypatch.setattr(sessions_service, "service_for", service_for)
    return seen


INSTALLED = service.installed
INSTALLED_SLOTS = service.installed_slots


@pytest.fixture(autouse=True)
def installed_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """An installed device whose RAM above the reserve (4096 MiB here) holds one VM of four cores, seven work VMs of one
    core with the overcommit of the admission, and whose install created two accounts."""
    monkeypatch.setattr(service, "physical_memory_mib", lambda: 4096 + 8400 + 100)
    monkeypatch.setattr(service, "installed", lambda slots: True)
    monkeypatch.setattr(service, "installed_slots", lambda slots: slots[:2] if service.installed(slots) else [])
    monkeypatch.setattr(os, "cpu_count", lambda: 12)


@pytest.mark.parametrize(
    ("device", "limit", "largest"),
    [
        (("M6", 12, 32), None, 12),  # above the default of 8: only the hardware bounds a test VM
        (("M5", 18, 64), None, 16),
        (("M6", 10, 32), None, 8),  # fewer cores than the largest size
        (("M6", 12, 16), None, 4),  # the RAM of 8 cores does not fit beside the host's base need
        (("M6", 12, 32), 4, 4),  # a limit a person set for the device
        (("M6", 4, 32), 8, 4),  # never more than the hardware
        (("M6", 1, 4), None, 1),
    ],
)
def test_the_largest_test_vm_is_what_the_device_physically_has(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    device: tuple[str, int, int],
    limit: int | None,
    largest: int,
) -> None:
    vm_class, cores, memory_gib = device
    monkeypatch.setattr(os, "cpu_count", lambda: cores)
    monkeypatch.setattr(service, "physical_memory_mib", lambda: memory_gib * 1024)
    assert service.run_max_cpus(config(tmp_path, vm_class=vm_class, workvm_run_limit=limit)) == largest


def test_the_ram_decides_the_accounts_and_the_installation_switches_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ADR-059 addendum 4, ADR-075 addendum 2: no setting of a number; the slot accounts follow the RAM above the
    reserve, and work VMs are on once `workvm install` created the first slot account (checked once per daemon)."""
    monkeypatch.setattr(service, "installed", INSTALLED)
    monkeypatch.setattr(service, "installed_slots", INSTALLED_SLOTS)
    seen = fake_service(monkeypatch)
    probed: list[list[str]] = []
    present: set[str] = set()

    def run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        probed.append(list(argv))
        return subprocess.CompletedProcess(list(argv), 0 if argv[-1] in present else 1, "", "")

    monkeypatch.setattr(service, "run_command", run)
    monkeypatch.setattr(service, "physical_memory_mib", lambda: 4096 + 5 * 8400 + 100)
    missing = context(tmp_path)
    assert service.workvms_for(missing) is None
    assert service.workvms_for(missing) is None  # not probed again
    assert (probed, seen) == ([["/usr/bin/id", "-u", "agentwvm00"]], [])
    present.update(f"agentwvm0{index}" for index in range(5))
    built = service.workvms_for(context(tmp_path))
    assert built is not None
    assert built.deps.settings.slots == 5


def test_a_device_installed_with_fewer_accounts_offers_those_it_has(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """HOT-45: the admission would admit 37 work VMs of one core (twice the RAM above the reserve), `workvm install`
    created three (an older install). Before, the daemon counted every slot and its boundary check failed for the
    missing accounts; now it offers the three and says so."""
    monkeypatch.setattr(service, "installed", INSTALLED)
    monkeypatch.setattr(service, "installed_slots", INSTALLED_SLOTS)
    fake_service(monkeypatch)
    present = {"agentwvm00", "agentwvm01", "agentwvm02"}

    def run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 0 if argv[-1] in present else 1, "", "")

    monkeypatch.setattr(service, "run_command", run)
    monkeypatch.setattr(service, "physical_memory_mib", lambda: 4096 + 5 * 8400 + 100)
    ctx = context(tmp_path)
    built = service.workvms_for(ctx)
    assert built is not None
    assert built.deps.settings.slots == 3
    boundary, bases = built.deps.boundary_ok, built.deps.base_for
    assert isinstance(boundary, Boundary)
    assert isinstance(bases, Bases)
    assert [account for _, account, _ in boundary.slots] == sorted(present)
    assert bases.command.accounts == ("agentwvm00", "agentwvm01", "agentwvm02")
    assert "runner.workvm slots_short installed=3 possible=37\n" in ctx.log.getvalue()


def test_no_work_vms_before_enrollment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen = fake_service(monkeypatch, found=False)
    ctx = context(tmp_path)
    assert service.workvms_for(ctx) is None
    assert seen == [ctx]
    assert service.existing(ctx) is None


def test_an_installed_instance_is_reused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen = fake_service(monkeypatch)
    ctx = context(tmp_path)
    ctx._workvms = "not work vms"
    assert service.existing(ctx) is None
    built = service.workvms_for(ctx)
    assert isinstance(built, WorkVms)
    assert service.existing(ctx) is built
    assert service.workvms_for(ctx) is built
    assert len(seen) == 1
    other = WorkVms(built.deps)
    assert service.install(ctx, other) is other
    assert service.workvms_for(ctx) is other


def test_the_word_on_a_waiting_start_reaches_the_daemons_pipeline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The production wiring of `Deps.wait_said`: before the daemon has its pipeline nobody is told."""
    from agent_runner.operations import pipeline  # noqa: PLC0415

    fake_service(monkeypatch)
    ctx = context(tmp_path)
    built = service.workvms_for(ctx)
    assert built is not None
    built.deps.wait_said("op-1", "Waiting.", 5.0)
    told: list[tuple[str, str | None, float]] = []
    found = SimpleNamespace(vm_wait=lambda *said: told.append(said))
    monkeypatch.setattr(pipeline, "existing", lambda given: found if given is ctx else None)
    built.deps.wait_said("op-1", "Waiting.", 5.0)
    built.deps.wait_said("op-1", None, 6.0)
    assert told == [("op-1", "Waiting.", 5.0), ("op-1", None, 6.0)]


def test_wiring_with_slot_accounts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    db = object()
    fake_service(monkeypatch, db)
    ctx = context(tmp_path)
    workvms = service.workvms_for(ctx)
    assert workvms is not None
    deps = workvms.deps
    assert deps.db is db
    assert deps.settings == Settings(
        slots=2,
        max_cpus=8,
        run_max_cpus=4,  # 8500 MiB above the reserve hold the 8192 MiB of 4 cores with their host share of 208
        idle_seconds=14400,
        queue_seconds=900,
        ssh_port_base=47200,
        test_mode=False,
        pool_size=1,
    )
    assert deps.admission is admission.of(ctx)  # the device's one admission, shared with the workgroup VMs
    assert deps.admission.cpu_load_max == 0.85
    assert deps.moves is moving.moves_of(ctx)  # the daemon's one registry of moving tasks (ADR-631)
    assert deps.now() == datetime.fromtimestamp(WALL, UTC)
    assert deps.sleep is host_sleep
    assert deps.scratch == tmp_path / "tmp"

    assert isinstance(deps.base_for, Bases)
    command = deps.base_for.command
    assert command == SlotCommand(("agentwvm00", "agentwvm01"))
    assert (deps.base_for.prefix, deps.base_for.template) == ("agent", service.default_template())
    assert deps.base_for.images == service.IMAGES_DIR

    lima = deps.lima_for(1)
    assert isinstance(lima, Lima)
    assert lima.prefix == "agent"

    vm = workvm_row("wvm-0000000a", slot=1, state="running", memory_mib=8192)
    assert deps.shell_for(vm) == VmShell(command, 1, "agent-wvm-0000000a")
    shell = deps.shell_for(vm)
    assert isinstance(shell, VmShell)
    assert shell.log is not None  # the line of a call the linger bound refuses (WV-48)

    assert isinstance(deps.boundary_ok, Boundary)
    assert deps.boundary_ok.config is ctx.config
    assert deps.boundary_ok.slots == SLOTS

    deps.log("runner.workvm started")
    deps.log("second")
    short = "runner.workvm slots_short installed=2 possible=7\n"  # the accounts `workvm install` can add (HOT-45)
    assert ctx.log.getvalue() == f"{short}runner.workvm started\nsecond\n"
    # the volume of the slot homes is checked at its mount point (HOT-25)
    assert isinstance(deps.volume_ok, service.VolumeCheck)
    assert deps.volume_ok.self_mode is False
    assert deps.volume_look == deps.volume_ok.fresh  # the same check: a fresh look updates the cached answer
    assert deps.volume_away_at == deps.volume_ok.last_away  # and records when it found the volume away


def test_a_vm_on_another_device_gets_the_shell_of_its_placement(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ML-18: the calls of a placed VM go to its target with this device's own identity and storage key."""
    fake_service(monkeypatch)
    ctx = context(tmp_path)
    workvms = service.workvms_for(ctx)
    assert workvms is not None
    placed = workvms.deps.placed
    assert placed is not None
    vm = dataclasses.replace(
        workvm_row("wvm-0000000a", slot=1, state="running", memory_mib=8192),
        slot=records.NO_SLOT,
        remote_placement="0193002d-0000-7000-8000-0000000000d1",
    )
    shell = workvms.deps.shell_for(vm)
    assert isinstance(shell, PlacedShell)
    assert workvms.deps.shell_for(vm) is shell
    assert placed.storage_key() == b"k" * 32
    asked: list[Any] = []
    monkeypatch.setattr(wiring, "party_for", asked.append)
    assert placed.party() is None
    assert asked == [ctx]


def test_the_link_hands_a_placed_start_on_with_its_placement() -> None:
    class Link(service.HubLink):
        async def post(self, target: str, body: Any) -> Any:
            return {"state": "placed", "placement_id": "p", "device_id": "d", "placement_state": "accepted", "x": 1}

    answered = asyncio.run(Link(SimpleNamespace()).start_request({}))
    assert answered == {
        "state": "placed",
        "placement_id": "p",
        "device_id": "d",
        "placement_state": "accepted",
        "reason": None,
    }


def test_wiring_in_self_mode_with_a_template(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_service(monkeypatch)
    template = tmp_path / "workvm.yaml"
    ctx = context(tmp_path, workvm_slots_self=True, test_mode=True, workvm_template=template)
    workvms = service.workvms_for(ctx)
    assert workvms is not None
    bases = workvms.deps.base_for
    assert isinstance(bases, Bases)
    assert bases.command == SlotCommand(())
    assert bases.template == template
    assert bases.images is None

    async def boundary() -> bool:
        return await workvms.deps.boundary_ok()

    assert asyncio.run(boundary()) is True
    assert workvms.deps.settings.test_mode is True
    assert isinstance(workvms.deps.volume_ok, service.VolumeCheck)
    assert asyncio.run(workvms.deps.volume_ok()) is True  # self mode: no volume of slot homes


def test_the_volume_check_is_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def run(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        seen.append(argv[0])
        return subprocess.CompletedProcess(list(argv), 1, "", "")

    check = service.VolumeCheck(False, run)
    assert asyncio.run(check()) is False
    assert asyncio.run(check()) is False
    assert len(seen) == 1  # within the TTL
    assert asyncio.run(service.VolumeCheck(False, run, ttl=0.0)()) is False
    assert len(seen) == 2
    assert asyncio.run(service.VolumeCheck(True, run)()) is True
    assert len(seen) == 2


VOLUME_UUID = "0A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D"


class Disk:
    """`diskutil` as the runner account sees it: `list -plist` names the volume where it hangs now; the mount through
    `sudo -n` moves it to the slot homes unless `refuse` (a device installed before the sudoers rule)."""

    def __init__(self, mountpoint: str, *, refuse: bool = False) -> None:
        self.mountpoint, self.refuse = mountpoint, refuse
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append(tuple(argv))
        if list(argv) == [accounts.DISKUTIL, "list", "-plist"]:
            entry = {"VolumeName": accounts.VOLUME_NAME, "DeviceIdentifier": "disk3s7", "VolumeUUID": VOLUME_UUID}
            if self.mountpoint:
                entry["MountPoint"] = self.mountpoint
            listing = {"AllDisksAndPartitions": [{"APFSVolumes": [entry]}]}
            return subprocess.CompletedProcess(list(argv), 0, plistlib.dumps(listing).decode(), "")
        if self.refuse:
            return subprocess.CompletedProcess(list(argv), 1, "", "sudo: a password is required")
        if argv[3] == "mount":
            self.mountpoint = accounts.HOME_ROOT
        else:
            self.mountpoint = ""
        return subprocess.CompletedProcess(list(argv), 0, "", "")


def test_an_unmounted_volume_is_mounted_back_by_the_daemon() -> None:
    """Bug of 2026-12-04: the volume was unmounted for hours while the device ran; the daemon only answered
    `workvm_unavailable`. Now it mounts the volume back through its sudoers rule, by the volume's UUID."""
    lines: list[str] = []
    alarms: list[str] = []

    async def alert(problem: str) -> None:
        alarms.append(problem)

    disk = Disk("")
    check = service.VolumeCheck(False, disk, ttl=0.0, log=lines.append, alert=alert)
    assert asyncio.run(check()) is True
    assert disk.calls[1] == (
        "/usr/bin/sudo",
        "-n",
        accounts.DISKUTIL,
        "mount",
        "-mountPoint",
        accounts.HOME_ROOT,
        VOLUME_UUID,
    )
    assert lines == [f"runner.workvm volume_remounted mountpoint={accounts.HOME_ROOT}"]
    assert alarms == []
    elsewhere = Disk("/Volumes/AgentWorkVM")
    assert asyncio.run(service.VolumeCheck(False, elsewhere, ttl=0.0)()) is True
    assert elsewhere.calls[1] == ("/usr/bin/sudo", "-n", accounts.DISKUTIL, "unmount", VOLUME_UUID)


def test_a_volume_that_stays_away_raises_the_alarm_once_and_its_return_ends_it() -> None:
    lines: list[str] = []
    alarms: list[str] = []

    async def alert(problem: str) -> None:
        alarms.append(problem)

    disk = Disk("", refuse=True)
    check = service.VolumeCheck(False, disk, ttl=0.0, log=lines.append, alert=alert)
    assert asyncio.run(check()) is False
    assert asyncio.run(check()) is False
    assert alarms == ["not_mounted"]  # once per absence
    assert lines == [  # the failed remount once per absence too, though it is tried every round
        "runner.workvm volume_remount_failed mountpoint=-",
        "runner.alert workvm_volume problem=not_mounted mountpoint=-",
    ]
    assert (
        disk.calls.count(
            ("/usr/bin/sudo", "-n", accounts.DISKUTIL, "mount", "-mountPoint", accounts.HOME_ROOT, VOLUME_UUID)
        )
        == 2
    )
    disk.mountpoint = "/private" + accounts.HOME_ROOT  # a person mounted it by hand
    assert asyncio.run(check()) is True
    assert lines[-1] == "runner.workvm volume_restored"
    assert check.alerted is False


def test_a_volume_that_is_away_is_looked_at_again_sooner() -> None:
    """While the volume is away the check (and the remount) comes every `retry` seconds, not every `ttl`; once it is
    back the long `ttl` holds again."""
    disk = Disk("", refuse=True)
    check = service.VolumeCheck(False, disk, ttl=3600.0, retry=0.0)
    assert asyncio.run(check()) is False
    assert len(disk.calls) == 2  # the listing and the refused mount
    disk.refuse = False
    assert asyncio.run(check()) is True  # within the hour: away, so `retry` decides
    calls = len(disk.calls)
    assert asyncio.run(check()) is True
    assert len(disk.calls) == calls  # in place: cached for `ttl`
    assert service.VolumeCheck(False, disk).retry == VOLUME_POLL


def test_concurrent_looks_mount_the_volume_once() -> None:
    """Starts waiting for the volume and the daemon round ask at the same time: one look mounts it, the others take
    that answer (a second mount would fail and raise the alarm although the volume is back)."""
    lines: list[str] = []
    disk = Disk("")
    check = service.VolumeCheck(False, disk, log=lines.append)

    async def together() -> list[bool]:
        return list(await asyncio.gather(check(), check(), check()))

    assert asyncio.run(together()) == [True, True, True]
    mounts = [call for call in disk.calls if "mount" in call and "-mountPoint" in call]
    assert len(mounts) == 1
    assert lines == [f"runner.workvm volume_remounted mountpoint={accounts.HOME_ROOT}"]


def test_a_fresh_look_never_answers_from_the_cache() -> None:
    """Review of HOT-25: the cached "in place" can be `ttl` old - the volume gone meanwhile, the next call still said
    True without looking. A fresh look (`fresh`: the daemon round and every deletion on absence) always looks, updates
    the cached answer, and the self mode needs none."""
    disk = Disk(accounts.HOME_ROOT, refuse=True)
    check = service.VolumeCheck(False, disk, ttl=3600.0)
    assert asyncio.run(check()) is True
    disk.mountpoint = ""  # unmounted meanwhile
    assert asyncio.run(check()) is True  # the cached answer, no look
    assert len(disk.calls) == 1
    assert asyncio.run(check.fresh()) is False
    assert asyncio.run(check()) is False  # the fresh look updated the cache
    assert asyncio.run(service.VolumeCheck(True, disk).fresh()) is True


def test_a_look_that_finds_the_volume_away_records_when_also_when_it_mounts_it_back() -> None:
    """Review 1 of HOT-25: a fresh look that mounted the volume back answered "in place" and nothing told the deletions
    that their listing was taken while it was away. Every look that finds it away - mounted back or not - records
    when (`last_away`); a look that finds it in place leaves that time as it is."""
    disk = Disk(accounts.HOME_ROOT)
    check = service.VolumeCheck(False, disk, ttl=3600.0)
    assert check.last_away() == -math.inf
    assert asyncio.run(check.fresh()) is True
    assert check.last_away() == -math.inf  # in place: never away
    disk.mountpoint = ""  # unmounted
    before = time.monotonic()
    assert asyncio.run(check.fresh()) is True  # mounted back: "in place"
    remounted = check.last_away()
    assert before <= remounted <= time.monotonic()
    assert asyncio.run(check.fresh()) is True
    assert check.last_away() == remounted  # in place again: unchanged
    disk.mountpoint, disk.refuse = "", True
    assert asyncio.run(check.fresh()) is False  # stays away
    assert check.last_away() > remounted


def test_concurrent_fresh_looks_share_a_look_begun_after_they_asked() -> None:
    """Fresh looks asked together wait for the lock: the first looks, the two that asked while it looked do not take
    that look (it began before they asked) but share the next one, begun after both asked."""
    disk = Disk(accounts.HOME_ROOT)
    check = service.VolumeCheck(False, disk, ttl=3600.0)

    async def together() -> list[bool]:
        return list(await asyncio.gather(check.fresh(), check.fresh(), check.fresh()))

    assert asyncio.run(together()) == [True, True, True]
    assert len(disk.calls) == 2
    assert asyncio.run(check.fresh()) is True
    assert len(disk.calls) == 3


def test_a_look_that_raises_does_not_count_for_a_fresh_caller_that_waited_for_it() -> None:
    """Review 2 of #604: the begin of a look was recorded before the look returned. A fresh caller that asked before
    the look began and waited for the lock took a look that raised for its own and answered the old cached "in place"
    without looking. Now only a look that returned counts: that caller looks itself. The look raises an error the
    command runner does not catch itself (it turns an `OSError` into a failed result): an unexpected failure."""
    disk = Disk(accounts.HOME_ROOT)
    raised: list[Sequence[str]] = []

    def hangs_once(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if not raised:
            raised.append(argv)
            raise RuntimeError("the look broke")
        return disk(argv, timeout)

    check = service.VolumeCheck(False, disk, ttl=3600.0)

    async def body() -> list[Any]:
        assert await check.fresh() is True
        disk.mountpoint, disk.refuse = "", True  # unmounted meanwhile, and it cannot be mounted back
        check.run = hangs_once
        async with check.lock:  # both ask while another look holds the lock
            first = asyncio.ensure_future(check.fresh())
            second = asyncio.ensure_future(check.fresh())
            await asyncio.sleep(0)
        return list(await asyncio.gather(first, second, return_exceptions=True))

    first, second = asyncio.run(body())
    assert isinstance(first, RuntimeError)
    assert second is False  # its own look, not the cached "in place"
    assert len(raised) == 1


def test_the_volume_alarm_failure_is_logged_not_raised() -> None:
    lines: list[str] = []

    async def broken(_problem: str) -> None:
        raise RuntimeError("outbox")

    def unreadable(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 1, "", "")

    check = service.VolumeCheck(False, unreadable, ttl=0.0, log=lines.append, alert=broken)
    assert asyncio.run(check()) is False
    assert lines == [
        "runner.alert workvm_volume problem=unreadable mountpoint=-",
        "runner.workvm volume_alert_failed error=RuntimeError",
    ]
    assert asyncio.run(service._no_volume_alarm("x")) is None


def test_the_volume_alarm_writes_the_audit_row(monkeypatch: pytest.MonkeyPatch) -> None:
    items: list[tuple[str, dict[str, Any]]] = []

    class Outbox:
        async def enqueue(self, _conn: Any, kind: str, body: dict[str, Any]) -> None:
            items.append((kind, body))

    @contextlib.asynccontextmanager
    async def transaction() -> AsyncIterator[None]:
        yield None

    found: list[Any] = [None]
    monkeypatch.setattr(sessions_service, "service_for", lambda _context: found[0])
    alarm = service.VolumeAlarm(SimpleNamespace())
    asyncio.run(alarm("not_mounted"))
    assert items == []  # no session service yet: nothing to write
    found[0] = SimpleNamespace(env=SimpleNamespace(outbox=Outbox(), transaction=transaction))
    asyncio.run(alarm("not_mounted"))
    assert items == [
        (
            "audit",
            {
                "action": "runner.alert",
                "result": "failed",
                "target_kind": "workvm_volume",
                "target_id": "not_mounted",
                "detail": {"alert": "workvm_volume", "value": 1},
            },
        )
    ]


# -- emit ------------------------------------------------------------------------------------------------------


@dataclass
class FakeEnv:
    """The session service env of `emit`: a transaction yielding a marker connection, an outbox and a clock."""

    db: Any = None
    outbox: object = field(default_factory=object)
    conn: object = field(default_factory=object)
    entered: list[str] = field(default_factory=list)

    def wall(self) -> float:
        return WALL

    def at(self) -> str:
        return "2026-11-23T10:00:00.000Z"

    @contextlib.asynccontextmanager
    async def transaction(self) -> AsyncIterator[object]:
        self.entered.append("begin")
        yield self.conn
        self.entered.append("commit")


def test_emit_writes_a_session_event_in_a_transaction(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env = FakeEnv()
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: SimpleNamespace(env=env))
    written: list[tuple[Any, ...]] = []

    async def session_event(conn: Any, outbox: Any, local: Any, *, kind: str, body: Any, ts: str) -> None:
        assert env.entered == ["begin"]
        written.append((conn, outbox, local, kind, dict(body), ts))

    monkeypatch.setattr(service, "session_event", session_event)
    workvms = service.workvms_for(context(tmp_path))
    assert workvms is not None
    identity = Identity(
        org_id="0192f3a4-0000-7000-8000-0000000000aa",
        wg_id="0192f3a4-0000-7000-8000-0000000000bb",
        task_id="0192f3a4-0000-7000-8000-000000000001",
        session_id="0192f3a4-0000-7000-8000-000000000002",
    )

    async def emit() -> None:
        await workvms.deps.emit(identity, "workvm.started", {"workvm_id": "wvm-0000000a"})

    asyncio.run(emit())
    assert env.entered == ["begin", "commit"]
    [(conn, outbox, local, kind, body, ts)] = written
    assert (conn, outbox, kind, body, ts) == (
        env.conn,
        env.outbox,
        "workvm.started",
        {"workvm_id": "wvm-0000000a"},
        "2026-11-23T10:00:00.000Z",
    )
    assert (local.id, local.task_id, local.org_id, local.wg_id) == (
        identity.session_id,
        identity.task_id,
        identity.org_id,
        identity.wg_id,
    )
    assert (local.vm_id, local.parent_id, local.depth, local.state) == (None, None, 0, "working")
    assert local.created_at == datetime.fromtimestamp(0, UTC)


class FakeOutbox:
    def __init__(self) -> None:
        self.items: list[tuple[object, str, dict[str, Any]]] = []

    async def enqueue(self, conn: object, kind: str, body: dict[str, Any]) -> None:
        self.items.append((conn, kind, body))


def test_report_memory_enqueues_a_job_memory_item_in_a_transaction(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """JOB-TIMELINE: the timeline of an ended job goes into the runner's outbox as the item `job_memory`."""
    outbox = FakeOutbox()
    env = FakeEnv(outbox=outbox)
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: SimpleNamespace(env=env))
    workvms = service.workvms_for(context(tmp_path))
    assert workvms is not None
    report = workvms.deps.report_memory
    assert report is not None

    async def send() -> None:
        await report({"job_id": "j-0a1b2c3d4e5f"})

    asyncio.run(send())
    assert env.entered == ["begin", "commit"]
    assert outbox.items == [(env.conn, "job_memory", {"job_id": "j-0a1b2c3d4e5f"})]


def test_the_ssh_forwarding_audits_through_the_outbox_and_starts_its_relay_in_the_vm(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ADR-904 stage S1d: the end of a job's SSH agent connection is the audit row `vault.ssh` in the runner's outbox,
    and its relay is a long-lived process over the slot's `limactl shell` (`browser_live.spawn_process`)."""
    outbox = FakeOutbox()
    env = FakeEnv(outbox=outbox)
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: SimpleNamespace(env=env))
    started: list[tuple[Any, list[str]]] = []

    async def spawn_process(shell: Any, argv: Any) -> str:
        started.append((shell, list(argv)))
        return "the relay"

    monkeypatch.setattr(service, "spawn_process", spawn_process)
    workvms = service.workvms_for(context(tmp_path))
    assert workvms is not None
    vm = workvm_row("wvm-0000000a", slot=1, state="running", memory_mib=8192)

    async def send() -> Any:
        assert workvms.deps.audit is not None
        await workvms.deps.audit({"action": "vault.ssh"})
        return await workvms.deps.spawn(vm, ["sudo", "-n", "workvm-job", "agent", "j-0a1b2c3d4e5f"])

    assert asyncio.run(send()) == "the relay"
    assert outbox.items == [(env.conn, "audit", {"action": "vault.ssh"})]
    [(shell, argv)] = started
    assert (shell.slot, shell.lima_name, argv[-1]) == (1, vm.lima_name, "j-0a1b2c3d4e5f")


# -- free memory against the store -------------------------------------------------------------------------------


@pytest.fixture
def store_dsn(migrated_dsn: str) -> str:
    return migrated_dsn


AT = datetime(2026, 11, 23, 10, 0, tzinfo=UTC)


def workvm_row(workvm_id: str, *, slot: int, state: str, memory_mib: int) -> WorkVm:
    n = int(workvm_id[-8:], 16)
    return WorkVm(
        id=workvm_id,
        lima_name="agent-" + workvm_id,
        slot=slot,
        scope="task",
        task_id=f"0192f3a4-0000-7000-8000-{n:012x}",
        session_id=None,
        requested_by="0192f3a4-0000-7000-8000-0000000000cc",
        implicit=False,
        org_id="0192f3a4-0000-7000-8000-0000000000aa",
        wg_id="0192f3a4-0000-7000-8000-0000000000bb",
        owner_id=None,
        size=None,
        cpus=4,
        memory_mib=memory_mib,
        disk_gib=50,
        image="agent-wimg-1",
        state=state,
        created_at=AT,
        last_used_at=AT,
        stopped_at=None,
    )


async def insert_workvm(db: Any, vm: WorkVm) -> None:
    await records.insert(db, vm)


def test_the_measured_figures_count_each_disk_once_on_its_volume(
    monkeypatch: pytest.MonkeyPatch, store_dsn: str
) -> None:
    """#1855 and its review of 2026-12-19: the device reports the raw free space of the container and of a legacy
    work volume with a limit of its own (a quota shows as a size below the container's), and what each disk may still
    take on the volume it lies on - a pool entry with the disk a pool clone holds (70 GiB from a larger base), counted
    in full since APFS sharing is unknown; the session VMs' disk in flight lands in the container alone. Once the work
    volume has no limit of its own, only the container is reported."""
    gib = 1024**3
    volumes = {"/home": (1000 * gib, 357 * gib), "/var/agent-workvm": (100 * gib, 85 * gib)}

    def usage(path: str) -> Any:
        total, free = volumes[path]
        return SimpleNamespace(total=total, free=free)

    async def run() -> list[Any]:
        db = await open_pool(store_dsn)
        try:
            await records.pool_add(db, records.Pooled("agent-pool", 0, "img", 8192, "ready", AT))
            measured = service.disk_measured_of(
                db,
                lambda: "/home",
                lambda slot: "/var/agent-workvm/wp-wvm00/lima" if slot == 0 else None,
                work_root="/var/agent-workvm",
                usage=usage,
                mounted=lambda path: path == "/var/agent-workvm",
                allocated=lambda _home, _name: 6 * gib,
                in_flight=lambda: 40,
            )
            capped = await measured(70)
            volumes["/var/agent-workvm"] = (1000 * gib, 357 * gib)  # migrated: the container's size, no own limit
            migrated = await measured(70)
            return [capped, migrated]
        finally:
            await db.close()

    capped, migrated = asyncio.run(run())
    # ML-21 (FREE-FIGURE.md): the container's size from the same read, the whole of the hub's disk share
    assert capped.heartbeat() == {
        "disk_container_free_mib": 357 * 1024,
        "disk_container_growth_mib": (70 + 40) * 1024,
        "disk_container_size_mib": 1000 * 1024,
        "disk_work_free_mib": 85 * 1024,
        "disk_work_growth_mib": 70 * 1024,
    }
    assert migrated.heartbeat() == {
        "disk_container_free_mib": 357 * 1024,
        "disk_container_growth_mib": 110 * 1024,
        "disk_container_size_mib": 1000 * 1024,
    }
    assert service.work_volume_limited(None, (1, 1)) is False
    assert service.volume_bytes("/missing", lambda _path: (_ for _ in ()).throw(FileNotFoundError())) is None


def test_free_memory_counts_held_workgroup_vms_and_work_vms(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store_dsn: str
) -> None:
    monkeypatch.setattr(service, "physical_memory_mib", lambda: 65536)

    async def run() -> tuple[int, int, int]:
        db = await open_pool(store_dsn)
        try:
            fake_service(monkeypatch, db)
            ctx = context(tmp_path)
            workvms = service.workvms_for(ctx)
            assert workvms is not None
            admission.of(ctx).pending = lambda: 1000  # a workgroup VM admitted and still being cloned
            with monkeypatch.context() as measuring:
                measuring.setattr(service, "measured_used_mib", lambda: 20000)  # the host really uses 20000 MiB
                measured = await workvms.deps.free_memory_mib()
            empty = await workvms.deps.free_memory_mib()
            vms = [("pool", 8192), ("assigning", 512), ("running", 4096), ("stopping", 1024), ("stopped", 2048)]
            vms.append(("deleted", 999))
            for n, (state, memory) in enumerate(vms):
                await vm_records.insert(
                    db,
                    vm_id=f"vm-0000000{n}",
                    lima_name=f"agent-vm-0000000{n}",
                    golden_version="g1",
                    state=state,
                    token_sha256="0" * 64,
                    cpus=2,
                    memory_mib=memory,
                    created_at=AT,
                )
            work = [("running", 8192), ("stopped", 16384), ("deleting", 4096), ("deleted", 32768)]
            for n, (state, memory) in enumerate(work):
                await insert_workvm(db, workvm_row(f"wvm-0000000{n}", slot=n, state=state, memory_mib=memory))
            return measured, empty, await workvms.deps.free_memory_mib()
        finally:
            await db.close()

    measured, empty, used = asyncio.run(run())
    assert measured == 65536 - 20000 - 4096 - 1000  # what is really free beyond the reserve (ADR-364)
    assert empty == 65536 - 4096 - 1000  # unmeasured: the promise counts
    # every VM with its host share (ADR-075 addendum 4): four workgroup VMs hold a slot, two work VMs their RAM
    assert used == 65536 - 4096 - 1000 - (8192 + 512 + 4096 + 1024 + 4 * 208) - (8192 + 4096 + 2 * 208)


def test_settling_vms_cut_the_room_of_a_start_but_not_of_the_pressure_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, store_dsn: str
) -> None:
    """ADR-364 addendum of 2026-12-15, review 2 of DFXswiss/agent#1313: on a measured host `free_memory_mib` takes the
    VMs still booting off the room - a running work VM settling in the device's admission and a warm pool entry that
    boots - while `real_free_memory_mib`, the figure of the pressure pass, does not; a settling entry whose VM no longer
    holds memory counts for neither."""
    monkeypatch.setattr(service, "physical_memory_mib", lambda: 65536)
    monkeypatch.setattr(service, "measured_used_mib", lambda: 20000)

    async def run() -> tuple[int, int]:
        db = await open_pool(store_dsn)
        try:
            fake_service(monkeypatch, db)
            ctx = context(tmp_path)
            workvms = service.workvms_for(ctx)
            assert workvms is not None
            device = admission.of(ctx)
            device.pending = lambda: 0
            await insert_workvm(db, workvm_row("wvm-00000000", slot=0, state="running", memory_mib=8192))
            await records.pool_add(db, records.Pooled("agent-pool", 1, "img", 4096, "starting", AT))
            device.settle(capacity.vm_footprint_mib(8192), "wvm-00000000")  # started just now
            device.settle(capacity.vm_footprint_mib(16384), "wvm-gone")  # deleted meanwhile: holds nothing
            assert workvms.deps.real_free_memory_mib is not None
            return await workvms.deps.free_memory_mib(), await workvms.deps.real_free_memory_mib()
        finally:
            await db.close()

    free, real = asyncio.run(run())
    really_free = 65536 - 20000 - 4096
    assert real == really_free
    assert free == really_free - capacity.vm_footprint_mib(8192) - capacity.vm_footprint_mib(4096)


# -- test runs, log capture and credit (KOR-43) ----------------------------------------------------------------------


def test_test_runs_are_built_once_over_the_work_vms(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    fake_service(monkeypatch)
    ctx = context(tmp_path)
    runs = service.testruns_for(ctx)
    assert runs is not None
    assert runs.workvms is service.existing(ctx)
    assert service.testruns_for(ctx) is runs
    assert not hasattr(runs, "capture")  # no log leaves the device (ADR-080, addendum of 2026-12-12)
    assert runs.spool_keep == 2 * 1024 * 1024
    assert isinstance(runs.workvms.deps.alert, service.Alarm)
    monkeypatch.setattr(service, "installed", lambda slots: False)
    assert service.testruns_for(context(tmp_path)) is None  # not installed


def test_credit_is_checked_only_on_a_platform_device(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    org = "0192f3a4-0000-7000-8000-0000000000aa"
    desired = {"billing": {"api": 1, "active": True, "orgs": {org: {"exhausted": True}}}}
    env = SimpleNamespace(db=None, wall=lambda: WALL, device_kind="platform", desired=desired)
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: SimpleNamespace(env=env))
    workvms = service.workvms_for(context(tmp_path))
    assert workvms is not None
    assert workvms.deps.exhausted(org) is True
    assert workvms.deps.exhausted("0192f3a4-0000-7000-8000-0000000000bb") is False
    env.device_kind = "org"
    assert workvms.deps.exhausted(org) is False


def test_the_lease_reads_the_hub_client_and_the_desired_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import agent_runner.sync.runtime as sync_runtime  # noqa: PLC0415

    env = SimpleNamespace(db=None, wall=lambda: WALL, device_kind="org", desired={"failover_seconds": 60})
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: SimpleNamespace(env=env))
    client = SimpleNamespace(contact=time.time())
    found: list[Any] = [None]
    monkeypatch.setattr(sync_runtime, "runtime", lambda ctx: found[0])
    workvms = service.workvms_for(context(tmp_path))
    assert workvms is not None
    assert workvms.deps.hub_lease() is True  # not enrolled
    found[0] = SimpleNamespace(client=client)
    assert workvms.deps.hub_lease() is True
    client.contact -= 61
    assert workvms.deps.hub_lease() is False
    env.desired = None  # the default failover time before the first desired state
    assert workvms.deps.hub_lease() is True


def test_a_start_asks_for_another_device_only_once_the_connection_announced_the_feature(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """ML-18: `Deps.asks_elsewhere` follows what the current connection announced: before a connection announced
    `work.placed` a device that can start no work VM refuses it without asking the hub."""
    import agent_runner.sync.runtime as sync_runtime  # noqa: PLC0415

    env = SimpleNamespace(db=None, wall=lambda: WALL, device_kind="platform", desired=None)
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: SimpleNamespace(env=env))
    found: list[Any] = [None]
    monkeypatch.setattr(sync_runtime, "runtime", lambda ctx: found[0])
    workvms = service.workvms_for(context(tmp_path))
    assert workvms is not None
    assert workvms.deps.asks_elsewhere() is False  # not enrolled
    ws = SimpleNamespace(announced=("run.placed",))
    found[0] = SimpleNamespace(ws=ws)
    assert workvms.deps.asks_elsewhere() is False
    ws.announced = ("run.placed", "work.placed")
    assert workvms.deps.asks_elsewhere() is True


def test_the_warm_pool_follows_the_device_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """ADR-1824: the work VM pool keeps entries only while the hub's device state names `warm_pool` true; a state
    without the field (an older hub) is off, and before the first device state the pool is held (None)."""
    env = SimpleNamespace(db=None, wall=lambda: WALL, device_kind="platform", desired=None)
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: SimpleNamespace(env=env))
    workvms = service.workvms_for(context(tmp_path))
    assert workvms is not None
    assert workvms.deps.settings.pool_size == 1  # the device's setting stays; the hub's switch decides its use
    assert workvms.deps.warm_pool() is None
    for desired, expected in (({"warm_pool": True}, True), ({"warm_pool": False}, False), ({}, False)):
        env.desired = desired
        assert workvms.deps.warm_pool() is expected
        assert workvms.deps.warm_pool_unreadable() is False
        assert workvms.pool_target() == (1 if expected else 0)
    env.desired = {"warm_pool": "on"}  # no boolean: kept off and reported (ADR-820 §5)
    assert (workvms.deps.warm_pool(), workvms.deps.warm_pool_unreadable()) == (False, True)


def test_the_guest_links_follow_the_device_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """ML-06 (Review 2 of #2235 at fb6ceffa): the health pass calls the hub's guest link routes only while the hub's
    device state names `guest_links` true; a value that is no boolean is off and reported (ADR-820 §5), as
    `warm_pool`."""
    env = SimpleNamespace(db=None, wall=lambda: WALL, device_kind="platform", desired=None)
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: SimpleNamespace(env=env))
    workvms = service.workvms_for(context(tmp_path))
    assert workvms is not None
    cases: tuple[tuple[Any, bool, bool], ...] = (
        (None, False, False),
        ({}, False, False),
        ({"guest_links": True}, True, False),
        ({"guest_links": False}, False, False),
        ({"guest_links": "on"}, False, True),
    )
    for desired, named, unreadable in cases:
        env.desired = desired
        assert (workvms.deps.guest_links(), workvms.deps.guest_links_unreadable()) == (named, unreadable)


def test_the_alarm_writes_an_audit_row_through_the_outbox(monkeypatch: pytest.MonkeyPatch) -> None:
    """HOT-45: a work VM silent for two minutes is an audit row `runner.alert` `workvm_unresponsive`."""
    enqueued: list[tuple[Any, str, dict[str, Any]]] = []

    class Outbox:
        async def enqueue(self, conn: Any, kind: str, body: dict[str, Any]) -> None:
            enqueued.append((conn, kind, body))

    class Env:
        outbox = Outbox()

        @contextlib.asynccontextmanager
        async def transaction(self) -> Any:
            yield "conn"

    found: list[Any] = [None]
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: found[0])
    alarm = service.Alarm("ctx")
    vm: Any = SimpleNamespace(id="wvm-0000000a")
    asyncio.run(alarm(vm, 130))  # not enrolled: nothing to write to
    assert enqueued == []
    found[0] = SimpleNamespace(env=Env())
    asyncio.run(alarm(vm, 130))
    assert enqueued == [
        (
            "conn",
            "audit",
            {
                "action": "runner.alert",
                "result": "failed",
                "target_kind": "workvm",
                "target_id": "wvm-0000000a",
                "detail": {"alert": "workvm_unresponsive", "value": 130},
            },
        )
    ]


def test_the_alarm_of_a_slow_start_writes_an_audit_row_through_the_outbox(monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner, 2026-12-03: a start that waited longer than 60 s in the queue is an audit row `runner.alert`
    `workvm_start_wait` with the seconds - what the release's operational check counts."""
    enqueued: list[tuple[Any, str, dict[str, Any]]] = []

    class Outbox:
        async def enqueue(self, conn: Any, kind: str, body: dict[str, Any]) -> None:
            enqueued.append((conn, kind, body))

    class Env:
        outbox = Outbox()

        @contextlib.asynccontextmanager
        async def transaction(self) -> Any:
            yield "conn"

    found: list[Any] = [None]
    monkeypatch.setattr(sessions_service, "service_for", lambda ctx: found[0])
    alarm = service.SlowStartAlarm("ctx")
    asyncio.run(alarm("wvm-0000000b", 377, "slot"))  # not enrolled: nothing to write to
    assert enqueued == []
    found[0] = SimpleNamespace(env=Env())
    asyncio.run(alarm("wvm-0000000b", 377, "slot"))
    assert enqueued == [
        (
            "conn",
            "audit",
            {
                "action": "runner.alert",
                "result": "failed",
                "target_kind": "workvm",
                "target_id": "wvm-0000000b",
                "detail": {"alert": "workvm_start_wait", "value": 377},
            },
        )
    ]


def test_the_device_name_is_the_label_its_organization_gave_it(store_dsn: str) -> None:
    """The texts of the work VM queue name the device as `list_members` shows it: the label of its `device.profile` in
    the organization of the request, read with the device's own ID from its store; None while it has none."""
    from ..queries.kit import ODEV, ORG, RDEV, RKit, run  # noqa: PLC0415
    from ..reconcile.rig import Rig  # noqa: PLC0415

    async def body(k: RKit) -> None:
        name = service.DeviceName(k.env.context)
        assert await name(ORG) is None  # no profile of this device yet
        k.events.add("alice", "device.profile", {"label": "Other device"}, scope="org", scope_id=ORG, ref=ODEV)
        await k.pull()
        assert await name(ORG) is None  # another device's label is not this device's name
        k.events.add("alice", "device.profile", {"label": "Build box"}, scope="org", scope_id=ORG, ref=RDEV)
        await k.pull()
        assert await name(ORG) == "Build box"

    run(Rig(store_dsn), body, profiles=False)


def json_text(value: Any) -> str:
    import json  # noqa: PLC0415

    return json.dumps(value)


# -- the platform browser (KOR-44) -----------------------------------------------------------------------------------


def test_the_browser_is_built_once_with_its_live_picture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import agent_runner.workvm.browser_live as live_module  # noqa: PLC0415

    fake_service(monkeypatch)
    ctx = context(tmp_path)
    browsers = service.browsers_for(ctx)
    assert browsers is not None
    assert browsers.workvms is service.existing(ctx)
    assert service.browsers_for(ctx) is browsers
    assert service.existing_browsers(ctx) is browsers
    assert (browsers.settings.idle_seconds, browsers.settings.search_url) == (900, "https://search.test/?q={q}")
    assert browsers.live.max_kbps == 2000
    monkeypatch.setattr(service, "installed", lambda slots: False)
    assert service.browsers_for(context(tmp_path)) is None  # not installed
    monkeypatch.setattr(service, "installed", lambda slots: True)

    spawned: list[Any] = []

    async def spawn_process(shell: Any, argv: Any) -> str:
        spawned.append((shell, list(argv)))
        return "process"

    monkeypatch.setattr(service, "spawn_process", spawn_process)
    vm: Any = SimpleNamespace(slot=1, lima_name="agentwvm-0000000a", remote_placement=None)
    assert asyncio.run(browsers.live.link.spawn(vm, ["a"])) == "process"
    [(shell, argv)] = spawned
    assert (shell.slot, shell.lima_name, argv) == (1, "agentwvm-0000000a", ["a"])
    assert live_module.Link is type(browsers.live.link)


def test_the_hub_link_posts_signed_and_reads_the_current_key(monkeypatch: pytest.MonkeyPatch) -> None:
    import agent_runner.contexts.env as contexts_env  # noqa: PLC0415
    from agent_runner.contexts import checkpoint  # noqa: PLC0415
    from agent_runner.sync.http import HubTransportError  # noqa: PLC0415

    posted: list[tuple[str, str, Any]] = []

    class Hub:
        async def request(self, method: str, target: str, body: Any) -> dict[str, Any]:
            posted.append((method, target, body))
            return {"kbps": 1000}

    class Transaction:
        async def __aenter__(self) -> str:
            return "conn"

        async def __aexit__(self, *_: object) -> None:
            return None

    sessions = SimpleNamespace(transaction=Transaction, storage_key=b"k")
    found: dict[str, Any] = {"env": None}
    monkeypatch.setattr(contexts_env, "contexts_for", lambda ctx: found["env"])

    async def current_key(conn: Any, storage_key: bytes, wg_id: str) -> tuple[int, bytes]:
        assert (conn, storage_key) == ("conn", b"k")
        return (2, wg_id.encode())

    monkeypatch.setattr(checkpoint, "current_key", current_key)
    link = service.HubLink(SimpleNamespace())
    with pytest.raises(HubTransportError):
        asyncio.run(link.post("/t", {}))
    found["env"] = SimpleNamespace(hub=Hub(), sessions=sessions)
    assert asyncio.run(link.post("/t", {"frame": 1})) == {"kbps": 1000}
    assert posted == [("POST", "/t", {"frame": 1})]
    assert asyncio.run(link.key("wg")) == (2, b"wg")


def test_a_work_vm_and_a_pool_entry_count_what_they_wrote_once_beside_their_slot_base(store_dsn: str) -> None:
    """Review 1 of #1855: each work VM - also a stopped one - and each pool entry counts its nominal disk less what it
    provably wrote on its own beside its slot's clone base (allocated less the base's allocated), measured through the
    slot's wrapper (`slot_allocated`, the runner may not read the 0700 home); a slot whose base is unknown counts its
    disk in full."""
    from agent_runner.workvm.image import base_suffix  # noqa: PLC0415 - only this test

    gib = 1024**3
    base = "agent-" + base_suffix("agent-wimg-1")
    sizes = {
        (0, "agent-wvm-0000000a"): 26 * gib,
        (0, "agent-pool"): 5 * gib,
        (0, base): 4 * gib,
        (1, "agent-wvm-0000000b"): 14 * gib,
    }
    asked: list[tuple[int, tuple[str, ...]]] = []

    def slot_allocated(slot: int, names: Sequence[str]) -> dict[str, int | None]:
        asked.append((slot, tuple(names)))
        return {name: sizes.get((slot, name)) for name in names}

    async def run() -> Any:
        db = await open_pool(store_dsn)
        try:
            await insert_workvm(db, workvm_row("wvm-0000000a", slot=0, state="running", memory_mib=8192))
            await insert_workvm(db, workvm_row("wvm-0000000b", slot=1, state="stopped", memory_mib=8192))
            await records.pool_add(db, records.Pooled("agent-pool", 0, "agent-wimg-1", 8192, "ready", AT))
            measured = service.disk_measured_of(
                db,
                lambda: "/home",
                lambda slot: f"/var/agent-workvm/agent-wvm0{slot}/lima",
                work_root="/var/agent-workvm",
                usage=lambda _path: SimpleNamespace(total=1000 * gib, free=300 * gib),
                mounted=lambda _path: False,
                slot_allocated=slot_allocated,
                base_of=service.base_names("agent-", self_mode=False),
            )
            return await measured(15)
        finally:
            await db.close()

    found = asyncio.run(run())
    # 50 - (26 - 4) + 15 - (5 - 4) + 50 (slot 1: its base unknown)
    assert found.heartbeat() == {
        "disk_container_free_mib": 300 * 1024,
        "disk_container_growth_mib": 92 * 1024,
        "disk_container_size_mib": 1000 * 1024,
    }
    # what each disk's deletion gives back at least (the proof of an update, `WorkVms.held_by_runs`)
    assert found.written_mib == {"agent-wvm-0000000a": 22 * 1024, "agent-pool": 1024, "agent-wvm-0000000b": 0}
    assert asked == [(0, ("agent-wvm-0000000a", "agent-pool", base)), (1, ("agent-wvm-0000000b", base))]


def test_the_host_tells_what_the_vm_of_a_slot_account_holds() -> None:
    """The proof of an update trusts only this (`WorkVms.held_by_runs`): one VM process of the slot account, under its
    whole or its cut name, with the footprint of `top`; whatever is not clear is left out. The account is asked for by
    the UID of the wrapper's table, never by its name, which the directory service would have to answer (E-96)."""
    vm = "com.apple.Virtualization.VirtualMachine"
    listed = {
        "601": f"7 cfprefsd\n4243 {vm}\n4200 limactl\n",
        "602": f"52 {vm[:16]}\n",
        "603": f"61 {vm}\n62 {vm}\n",  # which one is the VM of the slot?
        "604": "",
        "605": f"70 {vm}\n",  # gone when `top` looks
    }
    names = [f"agentwvm0{index}" for index in range(6)]  # the last one is not in the table
    table = accounts.wrapper_script({name: int(uid) for name, uid in zip(names, listed, strict=False)})
    calls: list[list[str]] = []

    def run(argv: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        if argv[0] == "/usr/bin/top":
            return subprocess.CompletedProcess(list(argv), 0, "PID MEM\n52 512M\n4243 8G\n", "")
        text = listed[argv[-1]]
        return subprocess.CompletedProcess(list(argv), 0 if text else 1, text, "")

    readers: list[int] = []

    async def look(slots: Sequence[int], named: Sequence[str] = names, text: str = table) -> dict[int, int]:
        def read() -> str:
            readers.append(threading.get_ident())
            return text

        return await service.footprints_of(named, Tools(run=run), read)(slots)

    assert asyncio.run(look([0, 1, 2, 3, 4, 5, 6])) == {0: 8192, 1: 512}
    assert readers != [threading.get_ident()]  # the wrapper is a file: read beside the event loop
    assert calls[:-1] == [["/usr/bin/pgrep", "-l", "-u", uid] for uid in listed]
    assert calls[-1] == list(top_argv([52, 70, 4243]))
    assert asyncio.run(look([3])) == {}
    assert calls[-1][0] == "/usr/bin/pgrep"  # `top` without a process would list every one
    asked = len(calls)
    assert asyncio.run(look([0], ())) == {}  # self mode
    assert asyncio.run(look([0], names, "")) == {}  # a wrapper without a table
    assert len(calls) == asked


def test_a_pool_entry_is_measured_with_the_disk_its_clone_really_got(store_dsn: str) -> None:
    """Review 1 of #1855 at the merge of develop (dfa7a4b): a pool entry cloned from an older, larger base keeps that
    disk (#1858, `Pooled.disk_gib`), and the measured growth counts it - never the pool's size, which would let the
    hub promise bytes the entry may still write; an entry without a recorded disk counts the pool's size."""
    gib = 1024**3

    async def run() -> Any:
        db = await open_pool(store_dsn)
        try:
            await records.pool_add(db, records.Pooled("agent-pool-a", 0, "agent-wimg-1", 8192, "ready", AT, 100))
            await records.pool_add(db, records.Pooled("agent-pool-b", 1, "agent-wimg-1", 8192, "ready", AT))
            measured = service.disk_measured_of(
                db,
                lambda: "/home",
                lambda slot: f"/var/agent-workvm/agent-wvm0{slot}/lima",
                work_root="/var/agent-workvm",
                usage=lambda _path: SimpleNamespace(total=1000 * gib, free=300 * gib),
                mounted=lambda _path: False,
                slot_allocated=lambda _slot, names: dict.fromkeys(names),
            )
            return await measured(15)
        finally:
            await db.close()

    found = asyncio.run(run())
    assert found.heartbeat()["disk_container_growth_mib"] == (100 + 15) * 1024


def test_a_read_of_the_slot_answers_never_starts_a_process_and_the_refresh_does() -> None:
    """Review 1 of #1855: the figures read the slot answers also under the device's admission lock, so a read only
    answers what is known (None: counts in full) and notes the name; `refresh`, run by the daemon task `workvm_disk`
    outside every lock, asks each slot's wrapper once per `ttl` for what is wanted and forgets a name nobody asked for
    in ten times that."""
    calls: list[tuple[int, tuple[str, ...]]] = []
    held: list[bool] = []

    class Command:
        def allocated(self, slot: int, names: Sequence[str]) -> dict[str, int | None]:
            held.append(cache.lock.locked())
            calls.append((slot, tuple(names)))
            return dict.fromkeys(names, 7)

    now = [0.0]
    cache = service.SlotAllocations(Command(), ttl=30.0, clock=lambda: now[0])  # type: ignore[arg-type]
    assert cache(0, ["a", "b"]) == {"a": None, "b": None}
    assert cache(1, ["c"]) == {"c": None}
    assert calls == []  # a read starts nothing
    assert cache.refresh() == 2
    assert calls == [(0, ("a", "b")), (1, ("c",))]
    assert held == [False, False]  # no lock held while a wrapper runs
    assert cache(0, ["a", "b"]) == {"a": 7, "b": 7}
    assert cache.refresh() == 0  # fresh: nothing asked
    now[0] = 31.0
    cache(0, ["a"])
    assert cache.refresh() == 2
    now[0] = 400.0
    cache(0, ["a"])
    assert cache.refresh() == 1
    assert (0, "b") not in cache.seen
    assert (1, "c") not in cache.wanted


def test_the_figures_read_the_slot_answers_and_never_measure_under_the_lock(store_dsn: str) -> None:
    """Review 1 of #1855: `disk_measured_of` with `SlotAllocations` starts no process: a work VM not answered yet counts
    in full, and once `refresh` measured it, only what it wrote on its own beside its slot's base."""
    from agent_runner.workvm.image import base_suffix  # noqa: PLC0415 - only this test

    gib = 1024**3
    base = "agent-" + base_suffix("agent-wimg-1")

    class Command:
        calls = 0

        def allocated(self, slot: int, names: Sequence[str]) -> dict[str, int | None]:
            Command.calls += 1
            return {name: {base: 4 * gib, "agent-wvm-0000000a": 10 * gib}.get(name) for name in names}

    cache = service.SlotAllocations(Command())  # type: ignore[arg-type]

    async def run() -> list[int]:
        db = await open_pool(store_dsn)
        try:
            await insert_workvm(db, workvm_row("wvm-0000000a", slot=0, state="running", memory_mib=8192))
            measured = service.disk_measured_of(
                db,
                lambda: "/home",
                lambda slot: f"/var/agent-workvm/agent-wvm0{slot}/lima",
                work_root="/var/agent-workvm",
                usage=lambda _path: SimpleNamespace(total=1000 * gib, free=300 * gib),
                mounted=lambda _path: False,
                slot_allocated=cache,
                base_of=service.base_names("agent-", self_mode=False),
            )
            before = await measured(15)
            assert Command.calls == 0
            cache.refresh()
            after = await measured(15)
            assert before is not None
            assert after is not None
            return [before.container_growth_mib, after.container_growth_mib]
        finally:
            await db.close()

    assert asyncio.run(run()) == [50 * 1024, (50 - 6) * 1024]


def test_the_names_and_homes_of_a_slot(tmp_path: Path) -> None:
    from agent_runner.workvm.image import base_suffix  # noqa: PLC0415 - only this test

    assert service.base_names("agent-", self_mode=False)("img") == "agent-" + base_suffix("img")
    assert service.base_names("agent-", self_mode=True)("img") == "img"
    homes = service.slot_lima_homes([(0, "agent-wvm00", 2200)], lambda: "/own", self_mode=False)
    assert (homes(0), homes(5)) == (f"{accounts.HOME_ROOT}/agent-wvm00/lima", None)
    assert service.slot_lima_homes([], lambda: "/own", self_mode=True)(3) == "/own"
    (tmp_path / "vm" / "diffdisk").parent.mkdir()
    (tmp_path / "vm" / "diffdisk").write_bytes(b"x" * 8192)
    assert (service.allocated_bytes_of(tmp_path / "vm") or 0) >= 8192
    assert service.allocated_bytes_of(tmp_path / "missing") is None


def test_the_bytes_a_left_over_work_vm_holds(tmp_path: Path) -> None:
    """ADR-5898: as the slot's wrapper answered them, or measured in the slot's Lima home in self mode; None where they
    are not known."""
    first: Any = SimpleNamespace(id="wvm-1", slot=0, lima_name="agent-wvm-1")
    second: Any = SimpleNamespace(id="wvm-2", slot=5, lima_name="agent-wvm-2")
    disk = tmp_path / "agent-wvm-1" / "diffdisk"
    disk.parent.mkdir()
    disk.write_bytes(b"x" * 8192)

    async def held(measure: Any) -> dict[str, int | None]:
        figures: dict[str, int | None] = await measure([first, second])
        return figures

    found = asyncio.run(held(service.held_bytes_of(lambda slot: str(tmp_path) if slot == 0 else None)))
    assert (found["wvm-1"] or 0) >= 8192
    assert found["wvm-2"] is None
    answers = {(0, "agent-wvm-1"): 7}
    asked = service.held_bytes_of(
        lambda _slot: None, slot_allocated=lambda slot, names: {name: answers.get((slot, name)) for name in names}
    )
    assert asyncio.run(held(asked)) == {"wvm-1": 7, "wvm-2": None}


def test_the_disk_task_s_refresh_asks_the_slot_wrappers_and_nothing_in_self_mode(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Review 1 of #1855: the `refresh_disk` that `workvms_for` hands to the daemon task `workvm_disk` asks the slots'
    wrappers for what the figures wanted (with slot accounts), and answers 0 without a process in self mode; the
    default of `Deps` does nothing."""
    from agent_runner.workvm import manager  # noqa: PLC0415 - only this test

    fake_service(monkeypatch)
    made: list[Any] = []

    @dataclass
    class Recorded(service.SlotAllocations):
        def __post_init__(self) -> None:
            made.append(self)

    asked: list[tuple[int, tuple[str, ...]]] = []

    def allocated(_command: Any, slot: int, names: Sequence[str], timeout: float = 10.0) -> dict[str, int | None]:
        del timeout
        asked.append((slot, tuple(names)))
        return dict.fromkeys(names, 4096)

    monkeypatch.setattr(service, "SlotAllocations", Recorded)
    monkeypatch.setattr(SlotCommand, "allocated", allocated)
    workvms = service.workvms_for(context(tmp_path))
    assert workvms is not None
    [cache] = made
    assert cache(0, ["agent-vm"]) == {"agent-vm": None}
    assert asyncio.run(_awaited(workvms.deps.refresh_disk)) == 1
    assert asked == [(0, ("agent-vm",))]
    assert cache(0, ["agent-vm"]) == {"agent-vm": 4096}

    template = tmp_path / "workvm.yaml"
    own = service.workvms_for(
        context(tmp_path / "own", workvm_slots_self=True, test_mode=True, workvm_template=template)
    )
    assert own is not None
    assert asyncio.run(_awaited(own.deps.refresh_disk)) == 0
    assert len(made) == 1  # self mode keeps no slot answers
    assert asyncio.run(_awaited(manager._no_refresh_disk)) == 0


async def _awaited(call: Any) -> Any:
    return await call()
