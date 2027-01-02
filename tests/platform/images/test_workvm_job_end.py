"""HOT-60: how a job of the work VM ends and how its end is answered. The helper is imported from its path (no systemd,
no VM); `subprocess.run` is replaced where the helper would ask systemd.

Before: `state_of` read `running` from the state file and then asked `systemctl is-active`; a job that ended between
the two (its supervisor had written `exited` and gone) was answered `killed` without exit code, and so was a running job
whenever one `systemctl` call failed. needrestart, run by an automatic package update, restarted the units of running
and finished jobs: the job was killed and its command ran again. Now the answers decide from the state file and the
supervisor's PID with its start time, the unit refuses a manual stop, a job runs once, and every end that is not the
job's own says why."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_runner.workvm import jobs

HELPER = Path(__file__).resolve().parents[3] / "images" / "workvm" / "files" / "usr" / "local" / "sbin" / "workvm-job"


@pytest.fixture
def job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    loader = importlib.machinery.SourceFileLoader("workvm_job_end", str(HELPER))
    spec = importlib.util.spec_from_loader("workvm_job_end", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", str(tmp_path / "jobs"))
    handlers: dict[int, Any] = {}
    # `_run` would replace pytest's handlers: they are recorded instead, so a test can deliver a signal to them
    monkeypatch.setattr(module.signal, "signal", handlers.__setitem__)
    setattr(module, "handlers", handlers)  # noqa: B010 - the recorded handlers, read by the tests
    setattr(module, "real_lower_own_oom", module.lower_own_oom)  # noqa: B010 - tested on its own with `open` replaced
    monkeypatch.setattr(module, "lower_own_oom", lambda: None)  # and lower pytest's own OOM score as root
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(module.os, "killpg", lambda pgid, signum: killed.append((pgid, signum)))  # never a real group
    setattr(module, "killed", killed)  # noqa: B010 - the recorded process-group signals, read by the tests
    return module


def systemd(monkeypatch: pytest.MonkeyPatch, job: Any, returncode: int = 0) -> list[list[str]]:
    """Replace `subprocess.run`: every call is recorded and answers `returncode`."""
    calls: list[list[str]] = []

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, returncode)

    monkeypatch.setattr(job.subprocess, "run", run)
    return calls


def job_dir(job: Any, name: str, state: dict[str, Any] | None, output: bytes = b"") -> Path:
    directory = Path(job.ROOT) / name
    directory.mkdir(parents=True)
    (directory / "spec.json").write_text(json.dumps({"command": "true", "created_at": job.now_ms()}))
    (directory / "output").write_bytes(output)
    if state is not None:
        (directory / "state.json").write_text(json.dumps(state))
    return directory


def alive_supervisor(job: Any) -> dict[str, Any]:
    """The state fields of a supervisor that runs: this test's own process."""
    return {"supervisor": os.getpid(), "supervisor_start": job.process_start(os.getpid())}


def gone_supervisor() -> dict[str, Any]:
    """The state fields of a supervisor that is gone (PID 1 never started at this time)."""
    return {"supervisor": 1, "supervisor_start": -1}


def header(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    answer: dict[str, Any] = json.loads(capsys.readouterr().out.splitlines()[0])
    return answer


# -- the answers -----------------------------------------------------------------------------------------------------


def test_a_job_that_ended_while_it_was_asked_keeps_its_result(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The race of HOT-60: `running` read, then the supervisor writes `exited` and goes - answered `exited 0`."""
    directory = job_dir(job, "j-00000000a001", {"state": "running", "started_at": 1, **gone_supervisor()}, b"ok\n")
    systemd(monkeypatch, job)
    original = job.supervisor_alive

    def ends_meanwhile(state: dict[str, Any], where: str) -> bool:
        (directory / "state.json").write_text(
            json.dumps({"state": "exited", "exit_code": 0, "started_at": 1, "ended_at": 2})
        )
        return bool(original(state, where))

    monkeypatch.setattr(job, "supervisor_alive", ends_meanwhile)
    job.cmd_wait("j-00000000a001", "-1", "100", "0")
    answer = header(capsys)
    assert (answer["state"], answer["exit_code"]) == ("exited", 0)
    assert (directory / "output").read_bytes() == b"ok\n"  # no note: the job ended by itself
    assert not (directory / "lost").exists()


def test_a_running_job_is_answered_without_asking_systemd(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missed answer of systemd made a running job `killed`; the supervisor's PID decides now."""
    calls = systemd(monkeypatch, job, returncode=1)  # systemd would answer "not active"
    job_dir(job, "j-00000000a002", {"state": "running", "started_at": 1, **alive_supervisor(job)})
    job.cmd_wait("j-00000000a002", "-1", "100", "0")
    assert header(capsys)["state"] == "running"
    job.cmd_list()
    [listed] = json.loads(capsys.readouterr().out)
    assert listed["state"] == "running"
    assert calls == []


def test_the_list_names_a_running_job_however_many_started_after_it(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """ADR-093 addendum PR-5764: the list holds `LISTED` jobs, newest first, and leaves out ended ones alone."""
    systemd(monkeypatch, job)
    assert job.LISTED == jobs.LISTED == 50
    running = {"state": "running", "started_at": 1, **alive_supervisor(job)}
    ended = {"state": "exited", "exit_code": 0, "started_at": 1, "ended_at": 2}
    names = [f"j-{at:012x}" for at in range(job.LISTED + 5)]  # the first one is the oldest
    for at, name in enumerate(names):
        directory = job_dir(job, name, running if at == 0 else ended)
        os.utime(directory, (1000 + at, 1000 + at))
    job.cmd_list()
    listed = json.loads(capsys.readouterr().out)
    assert [entry["job_id"] for entry in listed] == [*reversed(names[6:]), names[0]]
    assert [entry["state"] for entry in listed] == ["exited"] * 49 + ["running"]
    for name in names:
        (Path(job.ROOT) / name / "state.json").write_text(json.dumps(running))
    job.cmd_list()
    listed = json.loads(capsys.readouterr().out)
    assert [entry["state"] for entry in listed] == ["running"] * job.LISTED  # full of them: it may leave one out


def test_a_supervisor_that_is_gone_is_recorded_lost_once_with_its_reason(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    systemd(monkeypatch, job)
    directory = job_dir(job, "j-00000000a003", {"state": "running", "started_at": 1, **gone_supervisor()}, b"half")
    job.cmd_wait("j-00000000a003", "-1", "100", "30")  # answers at once: the supervisor is gone
    first = header(capsys)
    job.cmd_wait("j-00000000a003", "-1", "100", "0")
    second = header(capsys)
    assert (first["state"], first["exit_code"]) == ("killed", None)
    assert second == first
    note = f"[workvm-job] {job.REASONS['supervisor_lost']}\n"
    assert (directory / "output").read_bytes() == b"half\n" + note.encode()
    assert json.loads((directory / "state.json").read_text())["reason"] == "supervisor_lost"


def test_a_job_whose_unit_never_ran_is_not_running_forever(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    systemd(monkeypatch, job, returncode=3)  # no such unit
    directory = job_dir(job, "j-00000000a004", None)
    job.cmd_wait("j-00000000a004", "-1", "100", "0")
    assert header(capsys)["state"] == "running"  # within START_GRACE_MS the state file may still come
    spec = json.loads((directory / "spec.json").read_text())
    spec["created_at"] -= job.START_GRACE_MS + 1
    (directory / "spec.json").write_text(json.dumps(spec))
    job.cmd_wait("j-00000000a004", "-1", "100", "0")
    assert header(capsys)["state"] == "killed"
    assert json.loads((directory / "state.json").read_text())["reason"] == "not_started"


def test_a_state_file_of_an_older_helper_still_asks_systemd(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = systemd(monkeypatch, job)
    directory = job_dir(job, "j-00000000a005", {"state": "running", "started_at": 1})
    assert job.state_of(str(directory))["state"] == "running"
    assert calls == [["systemctl", "is-active", "--quiet", "workvm-job-j-00000000a005.service"]]


# -- the supervisor --------------------------------------------------------------------------------------------------


class Child:
    """`subprocess.Popen` of the job's command: ends with `code`."""

    code = 0
    pid = 4242

    def __init__(self, argv: list[str], **kwargs: Any) -> None:
        kwargs["stdout"].write(b"working")

    def wait(self, timeout: float | None = None) -> int:
        return self.code


def run(job: Any, monkeypatch: pytest.MonkeyPatch, name: str, code: int, *, kill_file: bool = False) -> Path:
    monkeypatch.setattr(Child, "code", code)
    monkeypatch.setattr(job.subprocess, "Popen", Child)
    directory = job_dir(job, name, None)
    if kill_file:
        (directory / "kill").touch()
    job.cmd_run(name)
    return directory


def test_the_supervisor_records_itself_and_a_normal_end_has_no_note(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    states: list[dict[str, Any]] = []
    original = job.write_json

    def recording(path: str, value: dict[str, Any]) -> None:
        states.append(value)
        original(path, value)

    monkeypatch.setattr(job, "write_json", recording)
    directory = run(job, monkeypatch, "j-00000000b001", 3)
    running, final = states
    assert running["supervisor"] == os.getpid()
    assert running["supervisor_start"] == job.process_start(os.getpid())
    assert (final["state"], final["exit_code"]) == ("exited", 3)
    assert "reason" not in final
    assert (directory / "output").read_bytes() == b"working"


def test_a_kill_through_the_helper_says_so(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    directory = run(job, monkeypatch, "j-00000000b002", -signal.SIGTERM, kill_file=True)
    final = json.loads((directory / "state.json").read_text())
    assert (final["state"], final["exit_code"], final["reason"]) == ("killed", 143, "kill")
    assert (directory / "output").read_bytes() == f"working\n[workvm-job] {job.REASONS['kill']}\n".encode()


def test_a_kill_before_the_running_state_is_sent_by_the_supervisor(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of HOT-60: a `kill` that came while the command started (no `pgid` yet) did nothing."""
    directory = job_dir(job, "j-00000000b005", None)
    systemd(monkeypatch, job, returncode=0)
    job.cmd_kill("j-00000000b005", "KILL")  # the state is `running` without a process group
    assert (directory / "kill").read_text() == "KILL"
    assert job.killed == []
    (directory / "state.json").unlink(missing_ok=True)
    monkeypatch.setattr(Child, "code", -signal.SIGKILL)
    monkeypatch.setattr(job.subprocess, "Popen", Child)
    job.cmd_run("j-00000000b005")
    assert job.killed == [(Child.pid, signal.SIGKILL)]
    final = json.loads((directory / "state.json").read_text())
    assert (final["state"], final["reason"]) == ("killed", "kill")


def test_a_kill_racing_the_running_state_is_not_lost(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review of HOT-60: `kill` read `running` without a process group, the supervisor then wrote its group and
    looked for the kill file before `kill` wrote it - nobody sent the signal. Now `kill` writes the file first and
    reads the state again."""
    directory = job_dir(job, "j-00000000b006", None)
    seen = iter([{"state": "running", "started_at": 1}, {"state": "running", "started_at": 1, "pgid": 777}])
    monkeypatch.setattr(job, "state_of", lambda where: next(seen))
    job.cmd_kill("j-00000000b006", "TERM")
    assert (directory / "kill").read_text() == "TERM"
    assert job.killed == [(777, signal.SIGTERM)]


def test_a_signal_while_the_command_starts_is_kept_and_sent_to_its_group(
    job: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of HOT-60: a SIGTERM between the start of the supervisor and its `running` state was lost; the handler
    keeps it and the supervisor sends it once the process group exists, later ones go to the group at once."""
    directory = job_dir(job, "j-00000000b007", None)

    class Starting(Child):
        def __init__(self, argv: list[str], **kwargs: Any) -> None:
            super().__init__(argv, **kwargs)
            job.handlers[signal.SIGTERM](signal.SIGTERM, None)  # no group yet: only kept

        def wait(self, timeout: float | None = None) -> int:
            job.handlers[signal.SIGINT](signal.SIGINT, None)  # the group exists: sent at once
            return -signal.SIGTERM

    monkeypatch.setattr(job.subprocess, "Popen", Starting)
    job.cmd_run("j-00000000b007")
    assert job.killed == [(Child.pid, signal.SIGTERM), (Child.pid, signal.SIGINT)]
    keep = job.handlers[signal.SIGHUP]
    assert keep not in (signal.SIG_IGN, signal.SIG_DFL)  # a handler: exec resets it, the command keeps SIGHUP's default
    assert keep(signal.SIGHUP, None) is None  # the supervisor itself goes on
    final = json.loads((directory / "state.json").read_text())
    assert (final["state"], final["reason"]) == ("killed", "stopped")


def test_a_hup_still_ends_the_command_of_a_real_job(tmp_path: Path) -> None:
    """Review 2 of HOT-60: the supervisor ignored SIGHUP with `SIG_IGN`, which survives exec, so the command ignored
    `workvm_kill` with `HUP` (the job stayed `running`). The supervisor runs here as a real process with real signals:
    the command sends itself SIGHUP and ends by it."""
    root = tmp_path / "jobs"
    directory = root / "j-00000000c001"
    directory.mkdir(parents=True)
    command = "kill -HUP $$; sleep 2; echo survived"
    (directory / "spec.json").write_text(json.dumps({"command": command, "cwd": str(tmp_path), "created_at": 1}))
    script = (
        "import importlib.machinery, importlib.util, sys\n"
        "loader = importlib.machinery.SourceFileLoader('workvm_job_real', sys.argv[1])\n"
        "spec = importlib.util.spec_from_loader('workvm_job_real', loader)\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "loader.exec_module(module)\n"
        "module.ROOT = sys.argv[2]\n"
        "module.lower_own_oom = lambda: None\n"
        "module.cmd_run(sys.argv[3])\n"
    )
    subprocess.run(
        [sys.executable, "-I", "-c", script, str(HELPER), str(root), "j-00000000c001"], check=True, timeout=30
    )
    final = json.loads((directory / "state.json").read_text())
    assert (final["state"], final["exit_code"], final["reason"]) == ("killed", 128 + signal.SIGHUP, "signal")
    assert b"survived" not in (directory / "output").read_bytes()


def test_a_signal_to_a_group_that_is_gone_is_no_error(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def gone(pgid: int, signum: int) -> None:
        raise ProcessLookupError(pgid)

    run(job, monkeypatch, "j-00000000b008", 0)  # registers the handlers
    monkeypatch.setattr(job.os, "killpg", gone)
    job.handlers[signal.SIGTERM](signal.SIGTERM, None)  # the group of the ended command: nothing raised


def test_a_command_that_cannot_start_ends_with_127(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(argv: list[str], **kwargs: Any) -> None:
        raise FileNotFoundError("/workspace/missing")

    monkeypatch.setattr(job.subprocess, "Popen", refused)
    directory = job_dir(job, "j-00000000b009", None)
    job.cmd_run("j-00000000b009")
    final = json.loads((directory / "state.json").read_text())
    assert (final["state"], final["exit_code"]) == ("exited", 127)
    assert (directory / "output").read_bytes().startswith(b"workvm-job: cannot start the command: ")


@pytest.mark.parametrize(
    ("ends_after", "group_gone"), [("term", False), ("term", True), ("kill", False), ("kill", True)]
)
def test_a_command_over_its_time_ends_timed_out(
    job: Any, monkeypatch: pytest.MonkeyPatch, ends_after: str, group_gone: bool
) -> None:
    """The time limit: SIGTERM, after `KILL_GRACE` SIGKILL. Review of HOT-60: a command that ended right at its limit
    left no group, `killpg` raised and the supervisor died without a result - now the job still ends `timed_out`."""
    waits: list[float | None] = []

    class Slow(Child):
        def wait(self, timeout: float | None = None) -> int:
            waits.append(timeout)
            if len(waits) == 1 or (len(waits) == 2 and ends_after == "kill"):
                raise subprocess.TimeoutExpired("bash", timeout or 0)
            return -signal.SIGKILL if ends_after == "kill" else -signal.SIGTERM

    if group_gone:

        def gone(pgid: int, signum: int) -> None:
            raise ProcessLookupError(pgid)

        monkeypatch.setattr(job.os, "killpg", gone)
    monkeypatch.setattr(job.subprocess, "Popen", Slow)
    directory = job_dir(job, "j-00000000b010", None)
    spec = json.loads((directory / "spec.json").read_text())
    (directory / "spec.json").write_text(json.dumps({**spec, "timeout": 5}))
    job.cmd_run("j-00000000b010")
    final = json.loads((directory / "state.json").read_text())
    assert (final["state"], final["reason"]) == ("timed_out", "timeout")
    expected = [5, job.KILL_GRACE] + ([None] if ends_after == "kill" else [])
    assert waits == expected
    if not group_gone:
        sent = [signal.SIGTERM] + ([signal.SIGKILL] if ends_after == "kill" else [])
        assert job.killed == [(Child.pid, signum) for signum in sent]


def test_a_second_reader_of_a_lost_job_takes_the_first_readers_record(job: Any) -> None:
    directory = job_dir(job, "j-00000000a006", {"state": "running", "started_at": 1})
    (directory / "lost").touch()  # another reader records it right now
    recorded = {"state": "killed", "exit_code": None, "started_at": 1, "ended_at": 2, "reason": "supervisor_lost"}
    (directory / "state.json").write_text(json.dumps(recorded))
    assert job.lost(str(directory), {"started_at": 1}, "supervisor_lost") == recorded
    (directory / "state.json").write_text(json.dumps({"state": "running", "started_at": 1}))
    late = job.lost(str(directory), {"started_at": 1}, "supervisor_lost")  # it never wrote: answered all the same
    assert (late["state"], late["reason"]) == ("killed", "supervisor_lost")
    assert json.loads((directory / "state.json").read_text())["state"] == "running"  # the first reader's to write


def test_the_selftest_leaves_no_job_behind(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """HOT-59: every work image carried its build's self-test jobs. The probe waits for its output, is killed, waits
    for its supervisor's end and is removed."""
    started: list[str] = []
    polls = {"output": 0, "state": 0}

    def start(probe: str, cwd: str, timeout: str) -> None:
        started.append(probe)
        job_dir(job, probe, {"state": "running", "started_at": 1, **alive_supervisor(job)})

    def kill(probe: str, name: str) -> None:
        assert name == "KILL"

    original = job.read_json

    def reads(path: str) -> dict[str, Any]:
        if path.endswith("state.json"):
            polls["state"] += 1
            if polls["state"] == 2:  # the supervisor records the end after one look
                Path(path).write_text(json.dumps({"state": "killed", "started_at": 1, "ended_at": 2}))
        return dict(original(path))

    def output_later(seconds: float) -> None:
        polls["output"] += 1
        (Path(job.ROOT) / started[0] / "output").write_bytes(b"selftest-42\n")

    monkeypatch.setattr(job, "cmd_start", start)
    monkeypatch.setattr(job, "cmd_kill", kill)
    monkeypatch.setattr(job, "read_json", reads)
    monkeypatch.setattr(job.time, "sleep", output_later)
    job.cmd_selftest()
    assert capsys.readouterr().out == "ok\n"
    assert polls["output"] >= 1
    assert not (Path(job.ROOT) / started[0]).exists()


@pytest.mark.parametrize("stuck", ["output", "end"])
def test_a_selftest_that_does_not_finish_fails(job: Any, monkeypatch: pytest.MonkeyPatch, stuck: str) -> None:
    clock = iter(range(0, 10_000, 5))
    monkeypatch.setattr(job.time, "monotonic", lambda: float(next(clock)))

    def start(probe: str, cwd: str, timeout: str) -> None:
        output = b"" if stuck == "output" else b"selftest-42\n"
        job_dir(job, probe, {"state": "running", "started_at": 1}, output)

    monkeypatch.setattr(job, "cmd_start", start)
    monkeypatch.setattr(job, "cmd_kill", lambda probe, name: None)
    with pytest.raises(SystemExit):
        job.cmd_selftest()


def test_a_job_runs_once_however_often_its_unit_starts(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """needrestart started the unit of a finished job again: its command ran a second time."""
    directory = run(job, monkeypatch, "j-00000000b003", 0)
    before = ((directory / "state.json").read_text(), (directory / "output").read_bytes())
    started: list[object] = []
    monkeypatch.setattr(job.subprocess, "Popen", lambda *args, **kwargs: started.append(args))
    job.cmd_run("j-00000000b003")
    assert started == []
    assert ((directory / "state.json").read_text(), (directory / "output").read_bytes()) == before


@pytest.mark.parametrize(
    ("end", "expected"),
    [
        # (code, timed_out, kill file, signal to the supervisor, oom_kill rose)
        ((0, False, False, None, False), ("exited", None)),
        ((1, False, False, None, False), ("exited", None)),
        ((137, False, False, None, True), ("exited", "out_of_memory")),  # a worker taken, the command reported it
        ((0, False, False, signal.SIGTERM, False), ("exited", None)),  # it ended well all the same
        ((-signal.SIGTERM, False, True, None, False), ("killed", "kill")),
        ((1, False, True, None, False), ("killed", "kill")),
        ((-signal.SIGTERM, False, False, signal.SIGTERM, False), ("killed", "stopped")),
        ((143, False, False, signal.SIGTERM, False), ("killed", "stopped")),
        ((-signal.SIGKILL, False, False, None, True), ("killed", "out_of_memory")),
        # HOT-60 reviews: with OOMPolicy=continue the job survives an OOM kill; a later stop or kill names itself
        ((-signal.SIGTERM, False, False, signal.SIGTERM, True), ("killed", "stopped")),
        ((143, False, False, signal.SIGTERM, True), ("killed", "stopped")),
        ((-signal.SIGTERM, False, True, None, True), ("killed", "kill")),
        ((-signal.SIGSEGV, False, False, None, False), ("killed", "signal")),
        ((-signal.SIGTERM, True, False, None, False), ("timed_out", "timeout")),
    ],
)
def test_every_end_has_its_state_and_reason(job: Any, end: tuple[Any, ...], expected: Any) -> None:
    assert job.end_of(*end) == expected
    assert expected[1] is None or expected[1] in job.REASONS


def test_the_note_starts_on_a_line_of_its_own(job: Any) -> None:
    directory = job_dir(job, "j-00000000b004", None, b"no newline")
    job.note(str(directory), "stopped")
    job.note(str(directory), "signal")
    lines = (directory / "output").read_bytes().decode().splitlines()
    assert lines == ["no newline", f"[workvm-job] {job.REASONS['stopped']}", f"[workvm-job] {job.REASONS['signal']}"]


def test_out_of_memory_kills_are_read_from_the_jobs_cgroup(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    files = {
        "/proc/self/cgroup": "0::/workvm-jobs.slice/workvm-job-j-1.service\n",
        "/sys/fs/cgroup/workvm-jobs.slice/workvm-job-j-1.service/memory.events": "low 0\noom 2\noom_kill 1\n",
    }

    def fake_open(path: str, *args: Any, **kwargs: Any) -> io.StringIO:
        if path not in files:
            raise FileNotFoundError(path)
        return io.StringIO(files[path])

    monkeypatch.setattr(job, "open", fake_open, raising=False)
    assert job.oom_kills() == 1
    files["/sys/fs/cgroup/workvm-jobs.slice/workvm-job-j-1.service/memory.events"] = "low 0\noom 0\n"
    assert job.oom_kills() == 0  # an older kernel without the `oom_kill` line
    files.pop("/proc/self/cgroup")
    assert job.oom_kills() == 0  # unknown: no reason is guessed


def test_the_supervisor_lowers_its_own_oom_score(job: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[str] = []

    class Score(io.StringIO):
        def close(self) -> None:
            written.append(self.getvalue())
            super().close()

    def fake_open(path: str, mode: str = "r", **kwargs: Any) -> io.StringIO:
        assert (path, mode) == ("/proc/self/oom_score_adj", "w")
        return Score()

    monkeypatch.setattr(job, "open", fake_open, raising=False)
    job.real_lower_own_oom()
    assert written == [str(job.SUPERVISOR_OOM)]

    def refused(path: str, *args: Any, **kwargs: Any) -> io.StringIO:
        raise PermissionError(path)

    monkeypatch.setattr(job, "open", refused, raising=False)
    job.real_lower_own_oom()  # without the right the command and the supervisor keep the unit's score: no error


def test_the_start_time_of_a_process_that_is_gone_is_none(job: Any) -> None:
    assert job.process_start(2**31 - 1) is None  # above every pid_max
    assert isinstance(job.process_start(os.getpid()), int)


def test_kill_refuses_an_unknown_signal_and_leaves_an_ended_job_alone(
    job: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = job_dir(job, "j-00000000d001", {"state": "exited", "exit_code": 0, "started_at": 1, "ended_at": 2})
    with pytest.raises(SystemExit):
        job.cmd_kill("j-00000000d001", "USR1")
    assert "invalid signal" in capsys.readouterr().err
    job.cmd_kill("j-00000000d001", "TERM")
    assert json.loads(capsys.readouterr().out) == {"job_id": "j-00000000d001", "state": "exited"}
    assert not (directory / "kill").exists()
    assert job.killed == []


def test_wait_for_an_unknown_job_says_not_found(job: Any, capsys: pytest.CaptureFixture[str]) -> None:
    job.cmd_wait("j-00000000d002", "-1", "100", "0")
    assert json.loads(capsys.readouterr().out) == {"error": "not_found"}


def test_start_refuses_an_invalid_spec_and_keeps_the_stdin_of_a_valid_one(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    systemd(monkeypatch, job)
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(json.dumps({"command": 7})))
    with pytest.raises(SystemExit):
        job.cmd_start("j-00000000d003", "/workspace", "0")
    assert "invalid job spec" in capsys.readouterr().err
    assert not (Path(job.ROOT) / "j-00000000d003").exists()
    spec = {"command": "cat", "stdin": "input text\n", "env": {"A": 1}}
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(json.dumps(spec)))
    job.cmd_start("j-00000000d004", "/workspace", "30")
    directory = Path(job.ROOT) / "j-00000000d004"
    assert (directory / "stdin").read_text(encoding="utf-8") == "input text\n"
    written = json.loads((directory / "spec.json").read_text())
    assert (written["env"], written["timeout"], written["cwd"]) == ({"A": "1"}, 30, "/workspace")
    assert json.loads(capsys.readouterr().out) == {"job_id": "j-00000000d004", "state": "running"}


# -- the unit and the version ----------------------------------------------------------------------------------------


def test_the_unit_of_a_job_refuses_a_manual_stop_and_so_a_restart(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = systemd(monkeypatch, job)
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(json.dumps({"command": "npx vitest run"})))
    job.cmd_start("j-00000000c001", "/workspace", "0")
    started = calls[0]
    assert "--property=RefuseManualStop=yes" in started
    assert "--property=OOMPolicy=continue" in started  # an OOM kill of one process does not stop the job's unit
    assert "--property=KillMode=process" in started
    # a start cannot be refused: systemd-run's own start would be (checked in a real work VM)
    assert not any(item.startswith("--property=RefuseManualStart") for item in started)
    capsys.readouterr()


def test_the_helper_version_is_the_runners(job: Any, capsys: pytest.CaptureFixture[str]) -> None:
    job.main(["version"])
    assert capsys.readouterr().out == f"{jobs.HELPER_VERSION}\n"
    assert job.HELPER_VERSION == jobs.HELPER_VERSION
