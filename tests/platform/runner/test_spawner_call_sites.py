"""U-RUN-spawner call sites: every process start of the running daemon goes through `posix_spawn`.

Each test runs the real function of one call site under `no_fork` (conftest: `os.fork` and the fork-and-exec of
`subprocess` fail, every `os.posix_spawn` is recorded) with a real small program in `tmp_path`, and checks the answer
and the program that was started. Arguments, environment, standard input and output, exit codes and time limits of
the call sites are covered by their own suites, which run the same code.
"""

from __future__ import annotations

import asyncio
import io
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_cli import pg
from agent_runner import admission, hardware, spawner
from agent_runner.mac import box, restore
from agent_runner.metrics import probes
from agent_runner.profiling import host as profiling_host
from agent_runner.selfcheck import check
from agent_runner.store import cluster
from agent_runner.terminal import requests as terminal
from agent_runner.vm import capacity, lima
from agent_runner.workvm import browser_live, service, volume
from agent_runner.workvm.accounts import PARTIAL_REMOVED, PARTIAL_VERB
from agent_runner.workvm.jobs import ShellResult
from agent_runner.workvm.shell import SlotCommand, VmShell

TOOL = """#!/bin/sh
case " $* " in
    *" {verb} "*) echo {removed}; exit 0 ;;
esac
if [ "$1" = exit ]; then
    exit "$2"
fi
line="${{0##*/}}"
for word in "$@"; do line="$line $word"; done
printf '%s\\n' "$line"
"""


def tool(directory: Path, name: str) -> Path:
    """A program `name` in `directory` that prints its name and arguments (or exits with `exit N`) in one write: a
    caller that reads its answer with one `read` (`terminal.vm_shell`) gets the whole line, not its first word."""
    directory.mkdir(exist_ok=True)
    path = directory / name
    path.write_text(TOOL.format(verb=PARTIAL_VERB, removed=PARTIAL_REMOVED), encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def bin_dir(tmp_path: Path) -> Path:
    return tmp_path / "bin"


def test_slot_command_and_vm_shell(bin_dir: Path, monkeypatch: pytest.MonkeyPatch, no_fork: list[str]) -> None:
    limactl = tool(bin_dir, "limactl")
    command = SlotCommand((), limactl=str(limactl))
    done = command.sync_runner(0)(["list", "--json"], 20.0)
    assert (done.returncode, done.stdout) == (0, "limactl list --json\n")
    shell = VmShell(command, 0, "wvm-0a1b2c3d")
    result = asyncio.run(shell(["id"], stdin=b"in", timeout=20.0, limit=1 << 16))
    assert result == ShellResult(0, b"limactl shell --workdir / wvm-0a1b2c3d id\n", False)
    # the account mode starts `sudo` by its bare name: found on the PATH, started without fork
    sudo = tool(bin_dir, "sudo")
    monkeypatch.setenv("PATH", str(bin_dir))
    accounts = SlotCommand(("agentwvm00",), wrapper="/w", has_home=lambda _home: True)
    assert accounts.sync_runner(0)(["list"], 20.0).stdout == "sudo -n -u agentwvm00 /w list\n"
    remove = accounts.partial_remover(0)
    assert remove is not None
    assert remove(lima.Instance("agent-x", "Broken", "/d", 0, 0, 0, {}), 20.0) is True
    assert no_fork == [str(limactl), str(limactl), str(sudo), str(sudo)]


def test_browser_live_and_terminal_helpers(bin_dir: Path, no_fork: list[str]) -> None:
    limactl = tool(bin_dir, "limactl")
    shell = VmShell(SlotCommand((), limactl=str(limactl)), 0, "wvm-0a1b2c3d")
    context = SimpleNamespace(host=SimpleNamespace(env={"PATH": str(bin_dir)}))

    async def scenario() -> tuple[bytes, tuple[int, bytes], bytes]:
        live = await browser_live.spawn_process(shell, ["stream"])
        streamed, _ = await live.communicate(b"")
        answered = await terminal.vm_shell(context, "vm-a", ["status"], 20.0)
        attached = await terminal.vm_spawn(context, "vm-a", ["attach"])
        out, _ = await attached.communicate(b"")
        return streamed, answered, out

    streamed, answered, out = asyncio.run(scenario())
    assert streamed == b"limactl shell --workdir / wvm-0a1b2c3d stream\n"
    assert answered == (0, f"limactl shell --workdir / vm-a sudo -n {terminal.HELPER} status\n".encode())
    assert out == f"limactl shell --workdir / vm-a sudo -n {terminal.HELPER} attach\n".encode()
    assert no_fork == [str(limactl)] * 3


def test_blocking_runners(bin_dir: Path, no_fork: list[str]) -> None:
    probe = tool(bin_dir, "probe")
    tool(bin_dir, "limactl")
    assert lima.run_limactl(["list"], 20.0, env={"PATH": str(bin_dir)}).stdout == "limactl list\n"
    assert probes.run_probe([str(probe), "a"], 20.0).stdout == "probe a\n"
    assert service.run_command([str(probe), "b"], 20.0).stdout == "probe b\n"
    assert volume.run_command([str(probe), "c"], 20.0).stdout == "probe c\n"
    assert hardware.run_profiler([str(probe), "d"]).stdout == "probe d\n"
    assert no_fork == [str(bin_dir / "limactl"), *[str(probe)] * 4]


def test_capacity_and_self_check(bin_dir: Path, monkeypatch: pytest.MonkeyPatch, no_fork: list[str]) -> None:
    vm_stat = tool(bin_dir, "vm_stat")
    monkeypatch.setattr(capacity, "VM_STAT", str(vm_stat))
    assert capacity.measured_used_mib() is None  # started; its output is no `vm_stat` reading
    true = tool(bin_dir, "true")
    monkeypatch.setattr(check, "TRUE", str(true))
    check.start_process()
    log = io.StringIO()
    assert check.task_thread_limit(log, platform="darwin", command=(str(true), "x")) is None
    assert log.getvalue() == "runner.selfcheck thread_limit=unknown\n"
    assert no_fork == [str(vm_stat), str(true), str(true)]


def test_admission_cpu_sample(bin_dir: Path, no_fork: list[str]) -> None:
    """The work VM admission measures the host's CPU with `top` (`admission.host_cpu_sample`): through `posix_spawn`."""
    top = bin_dir / "top"
    bin_dir.mkdir(exist_ok=True)
    top.write_text("#!/bin/sh\necho 'CPU usage: 10.0% user, 10.0% sys, 80.0% idle'\n", encoding="utf-8")
    top.chmod(0o755)
    sample = asyncio.run(admission.host_cpu_sample((str(top),), lambda: 10, lambda: (0.0, 0.0, 0.0)))
    assert sample == admission.CpuSample(8.0, 10, "top")
    assert no_fork == [str(top)]


def test_a_refused_start_is_a_start_that_could_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_fork: list[str]
) -> None:
    """Out of descriptors `/dev/fd` cannot be listed and the start is refused: the call sites that turn a start that
    cannot run (`OSError`) into an unknown reading or a failed command do the same with the refusal, so the self-check
    still builds its check with an unknown thread limit."""
    monkeypatch.setattr(spawner, "FD_DIR", str(tmp_path / "missing"))
    log = io.StringIO()
    assert check.task_thread_limit(log, platform="darwin", command=("/bin/true",)) is None
    assert log.getvalue() == "runner.selfcheck thread_limit=unknown\n"
    assert service.run_command(["/bin/true"], 20.0).returncode == 1
    assert volume.run_command(["/bin/true"], 20.0).returncode == 1
    assert hardware.run_profiler(["/bin/true"]).returncode == 1
    assert capacity.measured_used_mib() is None
    assert asyncio.run(box.run_command(["/bin/true"], 20.0)) == (1, "")
    assert no_fork == []


def test_mac_box_restore_and_profiling(bin_dir: Path, monkeypatch: pytest.MonkeyPatch, no_fork: list[str]) -> None:
    ssh = tool(bin_dir, "ssh")
    monkeypatch.setenv("PATH", str(bin_dir))

    async def scenario() -> tuple[bytes, tuple[int, str], int, bytes]:
        spawned = await box.spawn_process(["ssh", "box"])
        out, _ = await spawned.communicate(b"")
        ran = await box.run_command(["ssh", "run"], 20.0)
        quiet = await restore.spawn_quiet(["ssh", "exit", "4"])
        profiled = await profiling_host.spawn(["ssh", "profile"])
        data, _ = await profiled.communicate()
        return out, ran, await quiet.wait(), data

    assert asyncio.run(scenario()) == (b"ssh box\n", (0, "ssh run\n"), 4, b"ssh profile\n")
    assert no_fork == [str(ssh)] * 4


def test_store_watch_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_fork: list[str]) -> None:
    """The daemon's watch asks `pg_ctl status` every few seconds (`store.tasks`): through `posix_spawn`."""
    pg_bin = tmp_path / "pg"
    pg_ctl = tool(pg_bin, "pg_ctl")
    monkeypatch.setenv("AGENT_PG_BIN", str(pg_bin))
    data = tmp_path / "cluster"
    running = cluster.device_tools().running
    assert running(data) is False  # no cluster: nothing started
    (data / "data").mkdir(parents=True)
    (data / "data" / "PG_VERSION").write_text("16\n", encoding="utf-8")
    assert running(data) is True
    pg_ctl.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    assert running(data) is False
    pg_ctl.write_text("#!/bin/sh\necho 'pg_ctl: not a cluster' >&2\nexit 4\n", encoding="utf-8")
    with pytest.raises(pg.PgError, match="not a cluster"):
        running(data)
    pg_ctl.write_text("#!/bin/sh\necho 'pg_ctl: only on stdout'\nexit 4\n", encoding="utf-8")
    with pytest.raises(pg.PgError) as caught:
        running(data)
    assert str(caught.value) == "pg_ctl: only on stdout"
    pg_ctl.write_text("#!/bin/sh\nexit 4\n", encoding="utf-8")
    with pytest.raises(pg.PgError, match="exit code 4"):
        running(data)
    assert no_fork == [str(pg_ctl)] * 5
