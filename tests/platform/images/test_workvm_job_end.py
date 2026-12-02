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
    monkeypatch.setattr(module.signal, "signal", lambda *args: None)  # `_run` would replace pytest's handlers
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
    files.pop("/proc/self/cgroup")
    assert job.oom_kills() == 0  # unknown: no reason is guessed


# -- the unit and the version ----------------------------------------------------------------------------------------


def test_the_unit_of_a_job_refuses_a_manual_stop_and_so_a_restart(
    job: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = systemd(monkeypatch, job)
    monkeypatch.setattr(job.sys, "stdin", io.StringIO(json.dumps({"command": "npx vitest run"})))
    job.cmd_start("j-00000000c001", "/workspace", "0")
    started = calls[0]
    assert "--property=RefuseManualStop=yes" in started
    assert "--property=KillMode=process" in started
    # a start cannot be refused: systemd-run's own start would be (checked in a real work VM)
    assert not any(item.startswith("--property=RefuseManualStart") for item in started)
    capsys.readouterr()


def test_the_helper_version_is_the_runners(job: Any, capsys: pytest.CaptureFixture[str]) -> None:
    job.main(["version"])
    assert capsys.readouterr().out == f"{jobs.HELPER_VERSION}\n"
    assert job.HELPER_VERSION == jobs.HELPER_VERSION
