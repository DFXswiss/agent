"""U-GST-transcribe: the transcription of a Telegram voice message (ADR-835 section 3, ``agent_guest.transcribe``) -
the sandboxed unit's command line, every outcome of a run, the cleaning of the engine's output, the prompt's text, and
the image's script run for real against stub binaries of the decoder and the engine (the engine itself is never run in
a test)."""

from __future__ import annotations

import contextlib
import os
import signal
import struct
import subprocess
import sys
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_guest import ogg as ogg_module
from agent_guest import transcribe
from agent_guest.transcribe import LinuxTranscriber, TranscribeFailed

from .test_ogg import page

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "images/files/usr/local/lib/agent-transcribe/transcribe.sh"
AUDIO = b"OggS\x00fake-opus"


class Runs:
    """The double of `run_capped` (`LinuxTranscriber.run_command`): each call records the command line and the keyword
    arguments (`input`, `timeout`, `env`, `limit`) and answers with the next exit code and stdout, or raises."""

    def __init__(self, *answers: tuple[int, bytes] | BaseException) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        self.calls.append((argv, kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        code, stdout = answer
        return subprocess.CompletedProcess(argv, code, stdout, b"")


def failed(transcriber: LinuxTranscriber, audio: bytes = AUDIO) -> str:
    with pytest.raises(TranscribeFailed) as error:
        transcriber.transcribe(audio)
    return error.value.code


def test_the_unit_runs_the_script_sandboxed_with_the_audio_on_stdin() -> None:
    runs = Runs((0, b" Hello orchestrator.\n"))
    assert LinuxTranscriber(run_command=runs, clock=lambda: 100.0).transcribe(AUDIO) == "Hello orchestrator."
    ((argv, kwargs),) = runs.calls
    assert argv[:5] == ["systemd-run", "--quiet", "--collect", "--pipe", "--wait"]
    assert argv[5].startswith(f"--unit={transcribe.UNIT_PREFIX}")  # a name of its own, to stop it by (`stop_unit`)
    assert len(argv[5]) == len(f"--unit={transcribe.UNIT_PREFIX}") + 32
    assert argv[-2:] == ["--", transcribe.SCRIPT]
    for setting in (
        "--property=DynamicUser=yes",
        "--property=PrivateNetwork=yes",
        "--property=RestrictAddressFamilies=",  # over the bus: the empty allow list, no socket family at all
        "--property=PrivateTmp=yes",
        # the private `/tmp` and `/var/tmp` of `DynamicUser` lie on the guest's disk with no total size: inaccessible
        "--property=InaccessiblePaths=/tmp /var/tmp",
        # in their place an empty, read-only `tmpfs` of the unit's own that runs nothing, whatever the guest's `/run`
        "--property=TemporaryFileSystem=/tmp:ro,noexec /var/tmp:ro,noexec",
        # an empty root: of the guest's files only the system's programs and libraries, the script, the engine and the
        # Ogg reader, read-only - no `/etc`, `/opt/agent-guest`, `/var` or `/home`
        "--property=RootDirectory=/run/agent-transcribe/root",
        "--property=MountAPIVFS=yes",
        "--property=BindReadOnlyPaths=/usr/bin /usr/lib -/usr/lib64 /bin /lib -/lib64"
        f" {transcribe.SCRIPT} -{transcribe.ENGINE_DIR} {transcribe.OGG_READER}",
        # the work directory in RAM (`TMPDIR`): the WAV of 40 MiB, the audio of 20 MiB and 4 MiB more; not `/tmp`,
        # which `DynamicUser` keeps on the disk
        "--property=TemporaryFileSystem=/dev/shm:size=67108864,mode=1777",
        "--property=PrivateDevices=yes",
        "--property=PrivateIPC=yes",
        "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes",
        "--property=NoNewPrivileges=yes",
        "--property=SystemCallFilter=@system-service",
        "--property=SystemCallArchitectures=native",
        "--property=CapabilityBoundingSet=",  # no capability at all
        "--property=ProtectProc=invisible",
        "--property=ProtectKernelTunables=yes",
        "--property=ProtectKernelModules=yes",
        "--property=ProtectKernelLogs=yes",
        "--property=ProtectClock=yes",
        "--property=ProtectHostname=yes",
        "--property=ProtectControlGroups=yes",
        "--property=RestrictNamespaces=yes",
        "--property=RestrictRealtime=yes",
        "--property=LockPersonality=yes",
        "--property=UMask=0077",
        "--property=OOMPolicy=continue",  # an engine ended for memory fails the script, never the unit
        "--property=OOMScoreAdjust=500",  # in a VM short of memory the engine is ended before the guest's processes
        f"--property=TasksMax={transcribe.TASKS_MAX}",
        "--property=LimitFSIZE=41943040",
        "--property=LimitCORE=0",  # no core dump, which would hold the audio
        "--property=MemorySwapMax=0",  # no swap either: in RAM the audio and its WAV never reach a disk
        f"--property=CPUQuota={transcribe.CPU_MAX_PERCENT}%",
        f"--property=MemoryMax={transcribe.MEMORY_MAX}",
        "--property=RuntimeMaxSec=420",
        "--property=TimeoutStopSec=10",
        "--setenv=MAX_SECONDS=600",
        f"--setenv=THREADS={transcribe.THREADS}",
        f"--setenv=ENGINE_DIR={transcribe.ENGINE_DIR}",
        f"--setenv=OGG_READER={transcribe.OGG_READER}",
        "--setenv=TMPDIR=/dev/shm",  # `mktemp -d` of the script: the work directory in RAM
    ):
        assert setting in argv
    assert not any("agent-orch" in word for word in argv)  # never the account that holds the agent's keys
    # the bound of a file holds the largest audio and the WAV of the longest voice message (16 kHz, 16 bit, two
    # channels: the script decodes every stream with `opusdec --force-stereo`), and the work directory holds both at
    # once
    needed = max(transcribe.MAX_AUDIO_BYTES, 44 + transcribe.MAX_SECONDS * 16000 * 2 * 2)
    assert needed <= transcribe.FILE_SIZE_MAX
    assert transcribe.FILE_SIZE_MAX + transcribe.MAX_AUDIO_BYTES < transcribe.TMP_SIZE_MAX
    assert kwargs == {
        "input": AUDIO,
        # the call's bound less `STOP_SECONDS`, kept for the stop of the unit's own name
        "timeout": transcribe.TIMEOUT_SECONDS + transcribe.GRACE_SECONDS - transcribe.STOP_SECONDS,
        "env": transcribe.SYSTEM_ENV,
        "limit": transcribe.MAX_OUTPUT_BYTES,  # the unit's output is read capped (`run_capped`)
    }
    assert LinuxTranscriber().run_command is transcribe.run_capped
    assert LinuxTranscriber().stop_command is transcribe.stop_unit
    # a unit that ran out of time is killed within `STOP_SECONDS`, inside the call's own grace: its own end decides
    assert transcribe.STOP_SECONDS < transcribe.GRACE_SECONDS


PINNED_PROPERTIES = (
    "DynamicUser=yes",
    "PrivateNetwork=yes",
    "RestrictAddressFamilies=",
    "PrivateTmp=yes",
    "InaccessiblePaths=/tmp /var/tmp",
    "TemporaryFileSystem=/tmp:ro,noexec /var/tmp:ro,noexec",
    "RootDirectory=/run/agent-transcribe/root",
    "MountAPIVFS=yes",
    "BindReadOnlyPaths=/usr/bin /usr/lib -/usr/lib64 /bin /lib -/lib64 /usr/local/lib/agent-transcribe/transcribe.sh"
    " -/opt/agent-transcribe /opt/agent-guest/agent_guest/ogg.py",
    "TemporaryFileSystem=/dev/shm:size=67108864,mode=1777",
    "PrivateDevices=yes",
    "PrivateIPC=yes",
    "ProtectSystem=strict",
    "ProtectHome=yes",
    "NoNewPrivileges=yes",
    "SystemCallFilter=@system-service",
    "SystemCallArchitectures=native",
    "CapabilityBoundingSet=",
    "ProtectProc=invisible",
    "ProtectKernelTunables=yes",
    "ProtectKernelModules=yes",
    "ProtectKernelLogs=yes",
    "ProtectClock=yes",
    "ProtectHostname=yes",
    "ProtectControlGroups=yes",
    "RestrictNamespaces=yes",
    "RestrictRealtime=yes",
    "LockPersonality=yes",
    "UMask=0077",
    "TasksMax=64",
    "LimitFSIZE=41943040",
    "LimitCORE=0",
    "MemorySwapMax=0",
    "CPUQuota=200%",
    "MemoryMax=1610612736",
    "OOMPolicy=continue",
    "OOMScoreAdjust=500",
    "RuntimeMaxSec=420",
    "TimeoutStopSec=10",
)
"""The unit's settings as checked on systemd 255 with the real engine (ADR-835 section 3): a change of any of them is
a change of this list, and so of this test."""
PINNED_ENVIRONMENT = (
    "MAX_SECONDS=600",
    "THREADS=2",
    "ENGINE_DIR=/opt/agent-transcribe",
    "OGG_READER=/opt/agent-guest/agent_guest/ogg.py",
    "TMPDIR=/dev/shm",
)


def test_the_unit_s_settings_are_exactly_the_pinned_ones() -> None:
    """Smoke test of the sandbox: every property and every variable of the unit, in order, and nothing else (the real
    unit with these settings: `tests/platform/guest_linux/test_transcribe_linux.py`)."""
    argv = LinuxTranscriber().argv("agent-transcribe-x")
    assert argv[5] == "--unit=agent-transcribe-x"
    assert [word.removeprefix("--property=") for word in argv if word.startswith("--property=")] == list(
        PINNED_PROPERTIES
    )
    assert [word.removeprefix("--setenv=") for word in argv if word.startswith("--setenv=")] == list(PINNED_ENVIRONMENT)
    assert len(argv) == 6 + len(PINNED_PROPERTIES) + len(PINNED_ENVIRONMENT) + 2


def test_the_unit_sees_only_what_it_runs() -> None:
    """The bound paths follow the script, the engine, the Ogg reader and the root the transcriber names (the Linux
    tests point them at copies), and the variables of the script name the same engine and reader."""
    transcriber = LinuxTranscriber(
        script="/srv/t/transcribe.sh", engine_dir="/srv/t/engine", ogg_reader="/srv/t/ogg.py", root_dir="/srv/t/root"
    )
    assert transcriber.visible() == (
        *transcribe.SYSTEM_PATHS, "/srv/t/transcribe.sh", "-/srv/t/engine", "/srv/t/ogg.py"
    )  # fmt: skip
    argv = transcriber.argv("agent-transcribe-x")
    assert "--property=RootDirectory=/srv/t/root" in argv
    assert f"--property=BindReadOnlyPaths={' '.join(transcriber.visible())}" in argv
    assert "--setenv=ENGINE_DIR=/srv/t/engine" in argv
    assert "--setenv=OGG_READER=/srv/t/ogg.py" in argv
    # no path of the guest's state, configuration or keys
    assert not any(path.lstrip("-").startswith(("/etc", "/var", "/home", "/root", "/opt/agent-guest/")) for path in (
        transcribe.SYSTEM_PATHS
    ))  # fmt: skip


def test_the_empty_root_is_made_with_its_mode_whatever_the_umask(tmp_path: Path) -> None:
    """`empty_root` makes the root and its parents, 0755 under any umask (the unit's user must enter it), keeps one that
    exists, and a failure (here a file in the way) changes nothing for the caller: the unit's start fails instead."""
    root = tmp_path / "run" / "root"
    old = os.umask(0o077)
    try:
        transcribe.empty_root(str(root))
        transcribe.empty_root(str(root))
    finally:
        os.umask(old)
    assert root.is_dir()
    assert root.stat().st_mode & 0o777 == 0o755
    blocked = tmp_path / "file"
    blocked.write_text("")
    transcribe.empty_root(str(blocked / "root"))
    assert not (blocked / "root").exists()


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        # the audio: settled with its fixed text
        ((transcribe.EXIT_TOO_LONG, b""), transcribe.VOICE_TOO_LONG),
        ((transcribe.EXIT_NO_TRANSCRIPT, b""), transcribe.UNTRANSCRIBABLE),
        ((0, b""), transcribe.UNTRANSCRIBABLE),
        ((0, b"[BLANK_AUDIO]\n \n"), transcribe.UNTRANSCRIBABLE),
        # the call: the voice message is held and handed over again
        # the call's own wait ran out: systemd-run or the bus hung (the unit itself ends after 420 s and 10 s more)
        (subprocess.TimeoutExpired(["systemd-run"], 450), transcribe.UNAVAILABLE),
        ((1, b"partial"), transcribe.UNAVAILABLE),  # systemd-run could not start the unit, or the script failed
        ((255, b""), transcribe.UNAVAILABLE),  # a unit that ended abnormally before its time ran out
        ((2, b""), transcribe.UNAVAILABLE),
        ((transcribe.EXIT_KILLED, b""), transcribe.UNAVAILABLE),  # a child killed for memory
        (OSError("no systemd-run"), transcribe.UNAVAILABLE),
        (subprocess.SubprocessError("broken"), transcribe.UNAVAILABLE),
    ],
    ids=[
        "too_long", "no_transcript", "empty", "silence", "timeout",
        "exit_1", "exit_255", "exit_2", "engine_killed", "oserror", "subprocess_error",
    ],
)  # fmt: skip
def test_the_audio_and_the_call_fail_apart(answer: tuple[int, bytes] | BaseException, code: str) -> None:
    """Every outcome of the call; only a call whose own wait ran out stops its unit by name (`systemctl stop`): a unit
    that already runs is stopped by its name; one that a hung systemd-run or bus starts only after that stop is the
    stated residual risk, stopped by the next transcription or start of the control process (`stop_leftovers`). The
    script here is missing, so no leftover is stopped (the next test)."""
    runs, stops = Runs(answer), Stops()
    transcriber = LinuxTranscriber(script="/nonexistent/transcribe.sh", run_command=runs, stop_command=stops)
    assert failed(transcriber) == code
    ((argv, _kwargs),) = runs.calls
    unit = argv[5].removeprefix("--unit=")
    expected = [["systemctl", "stop", f"{unit}.service"]] if isinstance(answer, subprocess.TimeoutExpired) else []
    assert stops.argvs == expected


class Stops:
    """The double of `stop_unit` (`LinuxTranscriber.stop_command`): records each command line and the time it may
    take, and moves `now` (when given) by the next of `takes` (the first stop's, the second stop's, ...; none left: all
    of the time it may take)."""

    def __init__(self, now: list[float] | None = None, *takes: float) -> None:
        self.now, self.takes = now, list(takes)
        self.calls: list[tuple[list[str], float]] = []

    def __call__(self, argv: list[str], timeout: float) -> None:
        self.calls.append((argv, timeout))
        if self.now is not None:
            self.now[0] += self.takes.pop(0) if self.takes else timeout

    @property
    def argvs(self) -> list[list[str]]:
        return [argv for argv, _timeout in self.calls]


LEFTOVERS_STOP = ["systemctl", "stop", "agent-transcribe-*.service"]
"""The stop of every unit a former transcription left (`transcribe.LEFTOVERS`)."""


@pytest.mark.parametrize("timeout", [False, True], ids=["ends", "timeout"])
def test_every_leftover_unit_is_stopped_before_the_unit_starts(tmp_path: Path, timeout: bool) -> None:
    """Before `systemd-run` starts the unit, every unit of a former transcription that still runs is stopped by the
    pattern of their names (`stop_leftovers`): one a hung systemd-run or bus started only after its call's stop, or one
    of a former control process. A call whose own wait runs out then stops its own unit by its name as well."""
    script = tmp_path / "transcribe.sh"
    script.write_text("#!/bin/sh\n")
    order: list[str] = []
    stops: list[list[str]] = []
    answer: tuple[int, bytes] | BaseException = (0, b"hi")
    if timeout:
        answer = subprocess.TimeoutExpired(["systemd-run"], 450)

    def stop(argv: list[str], _timeout: float) -> None:
        order.append("stop")
        stops.append(argv)

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        order.append("run")
        return Runs(answer)(argv, **kwargs)

    transcriber = LinuxTranscriber(script=str(script), run_command=run, stop_command=stop)
    if timeout:
        assert failed(transcriber) == transcribe.UNAVAILABLE
    else:
        assert transcriber.transcribe(AUDIO) == "hi"
    assert f"{transcribe.UNIT_PREFIX}*.service" == transcribe.LEFTOVERS
    assert stops[0] == LEFTOVERS_STOP
    assert order == (["stop", "run", "stop"] if timeout else ["stop", "run"])
    assert all(word != LEFTOVERS_STOP for word in stops[1:])  # its own unit by its name only


BOUND = transcribe.TIMEOUT_SECONDS + transcribe.GRACE_SECONDS
"""The guest's bound of the whole call (`LinuxTranscriber.transcribe`)."""


@pytest.mark.parametrize("stop_takes", [0.0, transcribe.LEFTOVER_STOP_SECONDS], ids=["quick", "slowest"])
@pytest.mark.parametrize("path", ["unit_ends", "wait_runs_out"])
def test_the_whole_call_stays_within_the_bound_the_runner_counts_on(
    tmp_path: Path, stop_takes: float, path: str
) -> None:
    """Both paths of a call, with a stop of the leftovers that is quick or takes all of `LEFTOVER_STOP_SECONDS`: the
    unit's call gets the bound less that stop and less `STOP_SECONDS`, the stop of the unit's own name after a wait
    that ran out gets what is left, and the whole call - every stop included - never takes longer than
    `TIMEOUT_SECONDS` + `GRACE_SECONDS`, the guest's part of the runner's `guestlink.VOICE_TIMEOUT_S` (the guest link
    test keeps that relation)."""
    script = tmp_path / "transcribe.sh"
    script.write_text("#!/bin/sh\n")
    now = [1000.0]
    stops = Stops(now, stop_takes)

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        now[0] += kwargs["timeout"]  # the unit's call takes all of its time
        if path == "wait_runs_out":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 0, b"hi", b"")

    transcriber = LinuxTranscriber(script=str(script), run_command=run, stop_command=stops, clock=lambda: now[0])
    if path == "wait_runs_out":
        assert failed(transcriber) == transcribe.UNAVAILABLE
        (_leftovers, (own, own_timeout)) = stops.calls  # the stop of its own name took all of its time
        assert own[2].startswith(transcribe.UNIT_PREFIX)
        assert own_timeout == transcribe.STOP_SECONDS  # what is left of the bound for the stop of its own name
    else:
        assert transcriber.transcribe(AUDIO) == "hi"
    assert stops.calls[0] == (LEFTOVERS_STOP, transcribe.LEFTOVER_STOP_SECONDS)
    assert now[0] - 1000.0 <= BOUND


def test_a_unit_that_ran_out_of_time_after_the_slowest_stop_is_final(tmp_path: Path) -> None:
    """The stop of the leftovers takes all of `LEFTOVER_STOP_SECONDS`, then the unit runs its whole `TIMEOUT_SECONDS`
    and is stopped within `STOP_SECONDS` (`RuntimeMaxSec`, `TimeoutStopSec`): the unit's call still outlasts that end,
    so the unit's own run time decides and the call is answered as final (`UNTRANSCRIBABLE`), not as a failed call."""
    assert transcribe.LEFTOVER_STOP_SECONDS + transcribe.TIMEOUT_SECONDS + 2 * transcribe.STOP_SECONDS <= BOUND
    script = tmp_path / "transcribe.sh"
    script.write_text("#!/bin/sh\n")
    now = [0.0]
    stops = Stops(now, transcribe.LEFTOVER_STOP_SECONDS)

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        unit_end = transcribe.TIMEOUT_SECONDS + transcribe.STOP_SECONDS
        assert kwargs["timeout"] >= unit_end  # the unit ends before the call's own wait does
        now[0] += unit_end
        return subprocess.CompletedProcess(argv, 1, b"", b"")  # `RuntimeMaxSec` ended it

    transcriber = LinuxTranscriber(script=str(script), run_command=run, stop_command=stops, clock=lambda: now[0])
    assert failed(transcriber) == transcribe.UNTRANSCRIBABLE


def test_a_stop_that_took_the_whole_bound_leaves_no_call(tmp_path: Path) -> None:
    """A stop of the leftovers that took the call's whole bound (only a clock that jumps can show it: `stop_unit` waits
    `LEFTOVER_STOP_SECONDS` at most): no time is left, so the unit is not started and the call failed
    (`UNAVAILABLE`)."""
    script = tmp_path / "transcribe.sh"
    script.write_text("#!/bin/sh\n")
    now = [0.0]
    runs = Runs()
    stops = Stops(now, BOUND)
    transcriber = LinuxTranscriber(script=str(script), run_command=runs, stop_command=stops, clock=lambda: now[0])
    assert failed(transcriber) == transcribe.UNAVAILABLE
    assert runs.calls == []


def test_without_the_image_s_script_no_leftover_is_stopped(tmp_path: Path) -> None:
    """No unit of the script can have run where it is missing: `stop_leftovers` runs no `systemctl` (also not on a
    test machine); where it is, it stops the pattern once per call, waiting at most `LEFTOVER_STOP_SECONDS`."""
    stops = Stops()
    LinuxTranscriber(script=str(tmp_path / "missing.sh"), stop_command=stops).stop_leftovers()
    assert stops.calls == []
    (tmp_path / "present.sh").write_text("#!/bin/sh\n")
    LinuxTranscriber(script=str(tmp_path / "present.sh"), stop_command=stops).stop_leftovers()
    assert stops.calls == [(LEFTOVERS_STOP, transcribe.LEFTOVER_STOP_SECONDS)]


def test_stop_unit_runs_its_command_and_never_fails() -> None:
    """`stop_unit` runs the stop command within its time and lets no failure of it through - one that cannot be run,
    one that takes longer than its time: the unit's own `RuntimeMaxSec` still ends it."""
    transcribe.stop_unit(["true"], 5.0)
    transcribe.stop_unit(["/nonexistent/systemctl", "stop", "x.service"], 5.0)  # cannot be run: `OSError`, swallowed
    transcribe.stop_unit(["sleep", "5"], 0.1)  # longer than its time: `TimeoutExpired`, swallowed


@pytest.mark.parametrize(
    ("ran", "code"),
    [
        (transcribe.TIMEOUT_SECONDS, transcribe.UNTRANSCRIBABLE),
        (transcribe.TIMEOUT_SECONDS - 1, transcribe.UNAVAILABLE),
    ],
)
def test_a_unit_that_ran_its_whole_time_is_final(ran: float, code: str) -> None:
    """`RuntimeMaxSec` ended the unit (it ran `TIMEOUT_SECONDS`; final: the same audio would run out of time again),
    whatever status systemd-run reports; one second less is a failed call."""
    now = [50.0]

    def unit(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        now[0] += ran
        return subprocess.CompletedProcess(argv, 1, b"", b"")

    assert failed(LinuxTranscriber(run_command=unit, clock=lambda: now[0])) == code


# -- the capped read of the unit's output --------------------------------------------------------------------------


def test_run_capped_keeps_at_most_the_limit_and_reads_the_rest() -> None:
    """A process that writes far more than the limit: only the limit is kept, and the process is not blocked by a full
    pipe (it ends with its own status); stderr is dropped; stdin reaches it in full."""
    writer = "import sys; sys.stderr.write('noise'); sys.stdout.write('a' * 300000); sys.exit(7)"
    done = transcribe.run_capped(
        [sys.executable, "-I", "-c", writer], input=b"", timeout=30, env=transcribe.SYSTEM_ENV, limit=1000
    )
    assert (done.returncode, done.stdout, done.stderr) == (7, b"a" * 1000, b"")
    data = b"x" * 200_000
    echoed = transcribe.run_capped(["cat"], input=data, timeout=30, env=transcribe.SYSTEM_ENV, limit=len(data) + 1)
    assert (echoed.returncode, echoed.stdout) == (0, data)


def test_run_capped_ends_a_process_that_outlives_its_time_and_tolerates_unread_input() -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        transcribe.run_capped(["sleep", "30"], input=b"", timeout=0.2, env=transcribe.SYSTEM_ENV, limit=10)
    # a process that reads none of its stdin: the closed pipe is no failure of the call
    done = transcribe.run_capped(["true"], input=b"z" * 4_000_000, timeout=30, env=transcribe.SYSTEM_ENV, limit=10)
    assert (done.returncode, done.stdout) == (0, b"")


def test_run_capped_ends_when_a_child_holds_the_pipes_past_the_timeout() -> None:
    """The process ends at once, but a child holds its pipes: the call is `subprocess.TimeoutExpired` at its timeout.
    Only the outcome is checked."""
    with pytest.raises(subprocess.TimeoutExpired):
        transcribe.run_capped(["sh", "-c", "sleep 5 &"], input=b"", timeout=0.3, env=transcribe.SYSTEM_ENV, limit=10)


HOLDER = "import pathlib, sys, time; time.sleep(30); pathlib.Path(sys.argv[1]).touch()"
"""A child that holds the pipes it inherited for 30 s and then says so with a file: without the file it still holds
them."""


@pytest.mark.parametrize(
    "script",
    [
        # outlives its time, and a child holds the pipes, reading none of its 4 MB of input
        'exec 3<&0; "$0" -I -c "$1" "$2" <&3 & echo $! > "$3"; wait',
        # ends at once, but a child holds the pipes open beyond the deadline
        '"$0" -I -c "$1" "$2" & echo $! > "$3"',
    ],
    ids=["outlives", "child_holds_pipes"],
)
def test_run_capped_stops_at_its_timeout_whatever_holds_the_pipes(tmp_path: Path, script: str) -> None:
    """A process that ignores its pipes: the call ends at its timeout (`subprocess.TimeoutExpired`), not when the last
    holder of the pipes lets go - the caller never waits for the threads that feed and drain the pipes past the
    deadline (each closes its own pipe when it is done). The child still holds them when the call has ended."""
    let_go, pid = tmp_path / "let-go", tmp_path / "pid"
    argv = ["sh", "-c", script, sys.executable, HOLDER, str(let_go), str(pid)]
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            transcribe.run_capped(argv, input=b"z" * 4_000_000, timeout=0.5, env=transcribe.SYSTEM_ENV, limit=10)
        assert not let_go.exists()
    finally:
        if pid.exists() and not let_go.exists():
            with contextlib.suppress(ValueError, ProcessLookupError):  # no whole number yet, or gone meanwhile
                os.kill(int(pid.read_text()), signal.SIGKILL)


@pytest.mark.parametrize("audio", [b"", b"\0" * (transcribe.MAX_AUDIO_BYTES + 1)])
def test_audio_out_of_bounds_is_refused_without_a_run(audio: bytes) -> None:
    runs = Runs()
    assert failed(LinuxTranscriber(run_command=runs), audio) == transcribe.UNTRANSCRIBABLE
    assert runs.calls == []


def test_clean_keeps_the_spoken_lines_only() -> None:
    raw = b" Hello\x07 there. \n[BLANK_AUDIO]\n\n Zweite Zeile\t \n (silence)\n\xff end"
    assert transcribe.clean(raw) == "Hello there.\nZweite Zeile\n� end"


def test_clean_keeps_the_zero_width_joiners() -> None:
    """The zero-width joiner joins an emoji sequence and the non-joiner letters of some scripts: both stay, other
    format characters (a zero-width space, a right-to-left mark) go."""
    family = "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    persian = "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"
    raw = f"{family} ok\u200b\u200f\n{persian}".encode()
    assert transcribe.clean(raw) == f"{family} ok\n{persian}"


def test_clean_keeps_a_non_breaking_space_as_a_word_boundary() -> None:
    """Whitespace that is not printable (a non-breaking space, a narrow one, a tab) becomes a space, so two words never
    run together; control characters still go."""
    assert transcribe.clean("zehn\u00a0Uhr,\u202fbitte\tjetzt\x07!".encode()) == "zehn Uhr, bitte jetzt!"


@pytest.mark.parametrize(
    "line",
    ["[BLANK_AUDIO]", "[Music]", "[MUSIC]", "(music)", "( Music )", "[Silence]", "(silence)", "[sound]", "[Noise]",
     "[blank audio]", "[MUSIC PLAYING]", "(upbeat music)", "[Musik]", "(Stille)", "[Geräusche]", "(música)",
     "[Applaus]", "♪", "♪ ♪", "[♪]", "♫♪", "*Musik*", "* music *", "*Applaus*", "*♪*",
     "Untertitel der Amara.org-Community", "Untertitel von Amara.org-Community",
     "Untertitel im Auftrag des ZDF für funk, 2017", "Untertitelung im Auftrag des ZDF, 2021",
     "Untertitelung des ZDF, 2020", "UNTERTITEL  DER AMARA.ORG-COMMUNITY.", "Subtitles by the Amara.org community",
     "Sous-titres réalisés par la communauté d'Amara.org"],
)  # fmt: skip
def test_the_engine_s_lines_for_audio_without_speech_go_in_every_form(line: str) -> None:
    """whisper.cpp writes such a line in brackets, parentheses or asterisks, in any case, in English, German or another
    language, with more words, as music signs, or as a subtitle credit of its training videos: each form is left out,
    so audio of only that is untranscribable; a spoken line that merely holds such a word, a bracketed line without
    one, a line that names subtitles or a broadcaster, and a phrase a person may say stay."""
    assert transcribe.clean(f"{line}\n".encode()) == ""
    kept = (
        "Good morning [music] team\n(laughs)\n♪ la la ♪\n[]\n*wichtig*\nDie Untertitel im ZDF sind schlecht.\n"
        "Untertitel der Amara.org-Community, bitte prüfen\nThanks for watching!"
    )
    assert transcribe.clean(f"{line}\n{kept}\n".encode()) == kept


def test_clean_reads_at_most_the_bound() -> None:
    raw = b"a" * (transcribe.MAX_OUTPUT_BYTES + 10)
    assert len(transcribe.clean(raw)) == transcribe.MAX_OUTPUT_BYTES


def test_the_prompt_text_is_the_fixed_line_and_the_transcript_cut_to_the_prompts_bound() -> None:
    assert transcribe.prompt_text("hi") == f"{transcribe.LINE}\n\nhi"
    exact = "x" * (transcribe.PROMPT_MAX - len(transcribe.LINE) - 2)
    assert transcribe.prompt_text(exact) == f"{transcribe.LINE}\n\n{exact}"
    long = transcribe.prompt_text(exact + "y")
    assert len(long) == transcribe.PROMPT_MAX
    assert long.endswith(transcribe.CUT)
    assert long.startswith(transcribe.LINE)


# -- the image's script against stub binaries --------------------------------------------------------------------------


def _wav(path: Path, seconds: int) -> None:
    with wave.open(str(path), "wb") as found:
        found.setnchannels(1)
        found.setsampwidth(2)
        found.setframerate(16000)
        found.writeframes(b"\0\0" * 16000 * seconds)


SAYS = 'echo " spoken words"\necho "args: $*"'
"""The engine double's output: a spoken line and its arguments."""


def _stubs(
    tmp_path: Path,
    seconds: int,
    *,
    decoder_fails: bool = False,
    decoder_exit: int = 1,
    engine_exit: int = 0,
    says: str = SAYS,
) -> dict[str, str]:
    """A `opusdec` that writes a WAV of `seconds` (or fails with `decoder_exit`) and an engine that runs `says` and
    exits `engine_exit` (whisper-cli 1.9.6 exits 3 itself for a missing model or a failed context)."""
    bin_dir, engine = tmp_path / "bin", tmp_path / "engine"
    bin_dir.mkdir()
    engine.mkdir()
    source = tmp_path / "decoded.wav"
    _wav(source, seconds)
    decoder = f"exit {decoder_exit}" if decoder_fails else f'touch "{tmp_path}/decoded"; cp "{source}" "$6"'
    # every stream to two channels (`--force-stereo`; the real decoder with a 6-channel stream: the guest's Linux tests)
    check = '[ "$1 $2 $3 $4" = "--quiet --force-stereo --rate 16000" ] || exit 9'
    (bin_dir / "opusdec").write_text(f"#!/bin/bash\n{check}\n{decoder}\n")
    (engine / "whisper-cli").write_text(f"#!/bin/bash\n{says}\nexit {engine_exit}\n")
    for path in (bin_dir / "opusdec", engine / "whisper-cli"):
        path.chmod(0o755)
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "MAX_SECONDS": "600",
        "THREADS": "2",
        "ENGINE_DIR": str(engine),
        "OGG_READER": ogg_module.__file__,
        "TMPDIR": str(tmp_path),
    }


def ogg(seconds: int, *, granule: int | None = None) -> bytes:
    """Ogg data whose valid last page names `seconds` of audio at 48 kHz (its granule position), after a first page."""
    return page(0, flags=0x02) + page(seconds * 48000 if granule is None else granule)


def _script(env: dict[str, str], audio: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    data = ogg(10) if audio is None else audio
    return subprocess.run(["bash", str(SCRIPT)], input=data, capture_output=True, check=False, env=env, timeout=30)


def _unit(env: dict[str, str]) -> Callable[..., subprocess.CompletedProcess[bytes]]:
    """The unit's double for `LinuxTranscriber`: the image's script itself, run with the stubs' environment."""

    def unit(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert argv[-1] == transcribe.SCRIPT
        return transcribe.run_capped(
            ["bash", str(SCRIPT)], input=kwargs["input"], timeout=30, env=env, limit=kwargs["limit"]
        )

    return unit


def test_a_missing_ogg_reader_is_a_failed_call_not_a_verdict_on_the_audio(tmp_path: Path) -> None:
    """The Ogg reader is bound as required, the engine's directory as optional (`LinuxTranscriber.visible`): without the
    reader the unit does not start - systemd-run exits the unit's status 226 (`EXIT_NAMESPACE`, measured on systemd
    255: `tests/platform/guest_linux/test_transcribe_linux.py`) - and the call fails (`UNAVAILABLE`), so the runner
    hands the voice message over again. The script itself, run without its reader, answers `EXIT_NO_TRANSCRIPT`: a
    final verdict on audio that was never read, which the required binding keeps from the guest."""
    bound = LinuxTranscriber(ogg_reader="/srv/t/ogg.py").visible()
    assert "/srv/t/ogg.py" in bound
    assert "-/srv/t/ogg.py" not in bound
    assert f"-{transcribe.ENGINE_DIR}" in bound
    env = _stubs(tmp_path, 10)
    env["OGG_READER"] = str(tmp_path / "missing.py")
    done = _script(env)
    assert (done.returncode, done.stdout) == (transcribe.EXIT_NO_TRANSCRIPT, b"")
    assert failed(LinuxTranscriber(run_command=Runs((226, b""))), ogg(10)) == transcribe.UNAVAILABLE


def test_the_script_names_the_exit_codes_of_the_guest() -> None:
    codes = (
        f"readonly TOO_LONG={transcribe.EXIT_TOO_LONG} NO_TRANSCRIPT={transcribe.EXIT_NO_TRANSCRIPT}"
        f" UNAVAILABLE={transcribe.EXIT_UNAVAILABLE} KILLED={transcribe.EXIT_KILLED}\n"
    )
    assert codes in SCRIPT.read_text(encoding="utf-8")
    own = (transcribe.EXIT_NO_TRANSCRIPT, transcribe.EXIT_UNAVAILABLE, transcribe.EXIT_KILLED)
    for code in own:
        assert code not in (0, 1, transcribe.EXIT_TOO_LONG, 126, 127, 255)  # none of systemd-run's or the shell's own
    assert len(set(own)) == 3


KILLS_ITSELF = "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n"
"""A Python program that the kernel ends with `SIGKILL`, as the out-of-memory killer does."""


@pytest.mark.parametrize("child", ["ogg_reader", "decoder", "wav_reader", "engine"])
def test_a_child_killed_by_sigkill_is_a_failed_call(tmp_path: Path, child: str) -> None:
    """The out-of-memory killer (also one of the whole VM) ends a child of the script with `SIGKILL` - the Ogg reader,
    the decoder, the WAV reader or the engine: the script exits `EXIT_KILLED`, no verdict on the audio, and
    `LinuxTranscriber` takes it for a failed call (`UNAVAILABLE`), so the runner hands the voice message over again."""
    env = _stubs(tmp_path, 10, says="kill -9 $$" if child == "engine" else SAYS)
    bin_dir = Path(env["PATH"].split(":", 1)[0])
    if child == "ogg_reader":
        reader = tmp_path / "ogg_reader.py"
        reader.write_text(KILLS_ITSELF)
        env["OGG_READER"] = str(reader)
    elif child == "decoder":
        (bin_dir / "opusdec").write_text("#!/bin/bash\nkill -9 $$\n")
    elif child == "wav_reader":  # the script's inline WAV reader (`python3 -I -c ...`) is the one python3 with `-c`
        shim = bin_dir / "python3"
        shim.write_text(f'#!/bin/bash\n[ "$2" != "-c" ] || kill -9 $$\nexec {sys.executable} "$@"\n')
        shim.chmod(0o755)
    done = _script(env)
    assert (done.returncode, done.stdout) == (transcribe.EXIT_KILLED, b"")
    assert failed(LinuxTranscriber(run_command=_unit(env)), ogg(10)) == transcribe.UNAVAILABLE


def test_the_script_decodes_checks_the_length_and_runs_the_engine(tmp_path: Path) -> None:
    done = _script(_stubs(tmp_path, 600), ogg(600))
    assert done.returncode == 0
    lines = done.stdout.decode().splitlines()
    assert lines[0] == " spoken words"
    assert lines[1].startswith(f"args: -m {tmp_path}/engine/ggml-small.bin -l auto -t 2 -nt -np -f ")
    assert lines[1].endswith("/voice.wav")
    assert not list(tmp_path.glob("tmp.*"))  # its work directory is gone


def test_the_script_refuses_a_long_voice_message_by_its_ogg_data_before_decoding(tmp_path: Path) -> None:
    """The last page's granule position names the length: nothing is decoded, so no large WAV is ever written."""
    done = _script(_stubs(tmp_path, 1), ogg(601))
    assert (done.returncode, done.stdout) == (transcribe.EXIT_TOO_LONG, b"")
    assert not (tmp_path / "decoded").exists()


def test_the_script_checks_the_decoded_length_again(tmp_path: Path) -> None:
    """The granule position is the sender's word: audio that decodes longer than it claims is refused all the same
    (and its WAV is bounded by the unit's `LimitFSIZE` meanwhile)."""
    done = _script(_stubs(tmp_path, 601), ogg(10))
    assert (done.returncode, done.stdout) == (transcribe.EXIT_TOO_LONG, b"")
    assert (tmp_path / "decoded").exists()


def test_an_oggs_inside_the_audio_does_not_name_the_length(tmp_path: Path) -> None:
    """The last page's payload ends with `OggS` and a header naming an hour: only the valid page counts (`ogg`)."""
    crafted = b"OggS\x00\x00" + struct.pack("<q", 48000 * 3600) + b"\x00" * 13
    done = _script(_stubs(tmp_path, 12), page(0, flags=0x02) + page(48000 * 12, crafted))
    assert done.returncode == 0
    assert (tmp_path / "decoded").exists()


def test_a_negative_granule_position_counts_as_no_length(tmp_path: Path) -> None:
    """-1 marks a page on which no packet ends: the decoded length decides."""
    assert _script(_stubs(tmp_path, 5), ogg(0, granule=-1)).returncode == 0


@pytest.mark.parametrize("audio", [b"no ogg at all", b"\x00" * 30 + b"OggS\x00\x00\x01"], ids=["no_page", "cut_page"])
def test_audio_without_a_readable_ogg_page_is_refused_before_decoding(tmp_path: Path, audio: bytes) -> None:
    done = _script(_stubs(tmp_path, 1), audio)
    assert (done.returncode, done.stdout) == (transcribe.EXIT_NO_TRANSCRIPT, b"")
    assert not (tmp_path / "decoded").exists()


def test_the_script_fails_when_the_decoder_refuses_the_audio(tmp_path: Path) -> None:
    done = _script(_stubs(tmp_path, 1, decoder_fails=True))
    assert (done.returncode, done.stdout) == (transcribe.EXIT_NO_TRANSCRIPT, b"")


@pytest.mark.parametrize("code", [1, 9, 10, 11])
def test_an_engine_that_fails_on_the_audio_is_untranscribable(tmp_path: Path, code: int) -> None:
    """whisper-cli 1.9.6 exits 10 when it cannot process the audio and 11 when it cannot read it: the script answers
    `EXIT_NO_TRANSCRIPT` for such a failure of the engine and passes none of its output on, so only its own length
    checks are `VOICE_TOO_LONG` - run end to end through `LinuxTranscriber`, with the unit replaced by the script
    itself."""
    env = _stubs(tmp_path, 10, engine_exit=code)
    done = _script(env)
    assert (done.returncode, done.stdout) == (transcribe.EXIT_NO_TRANSCRIPT, b"")
    assert failed(LinuxTranscriber(run_command=_unit(env)), ogg(10)) == transcribe.UNTRANSCRIBABLE


@pytest.mark.parametrize("broken", ["model", "engine_missing", "engine_not_executable", "decoder_missing", "python"])
def test_a_broken_image_is_a_failed_call_not_a_verdict_on_the_audio(tmp_path: Path, broken: str) -> None:
    """The engine cannot load its model (whisper-cli 1.9.6 exits 3), or a child cannot be run (the shell's 127 for a
    program not found, 126 for one not executable): the script exits `EXIT_UNAVAILABLE`, and `LinuxTranscriber` takes
    it for a failed call (`UNAVAILABLE`), so the runner hands the voice message over again."""
    env = _stubs(tmp_path, 10, engine_exit=3 if broken == "model" else 0)
    bin_dir, engine = Path(env["PATH"].split(":", 1)[0]), Path(env["ENGINE_DIR"])
    if broken == "engine_missing":
        (engine / "whisper-cli").unlink()
    elif broken == "engine_not_executable":
        (engine / "whisper-cli").chmod(0o644)
    elif broken == "decoder_missing":
        (bin_dir / "opusdec").write_text("#!/bin/bash\nexit 127\n")
    elif broken == "python":  # the Ogg reader's interpreter cannot be run
        (bin_dir / "python3").write_text("#!/bin/bash\nexit 126\n")
        (bin_dir / "python3").chmod(0o755)
    done = _script(env)
    assert (done.returncode, done.stdout) == (transcribe.EXIT_UNAVAILABLE, b"")
    assert failed(LinuxTranscriber(run_command=_unit(env)), ogg(10)) == transcribe.UNAVAILABLE


@pytest.mark.parametrize("says", ["true", "echo", 'printf " \\n\\t\\n"'], ids=["nothing", "empty_line", "blanks"])
def test_an_engine_that_prints_nothing_is_no_transcript(tmp_path: Path, says: str) -> None:
    env = _stubs(tmp_path, 10, says=says)
    done = _script(env)
    assert (done.returncode, done.stdout) == (transcribe.EXIT_NO_TRANSCRIPT, b"")
    assert failed(LinuxTranscriber(run_command=_unit(env)), ogg(10)) == transcribe.UNTRANSCRIBABLE


def test_a_script_that_fails_by_itself_is_a_failed_call(tmp_path: Path) -> None:
    """A failure that is none of the audio's - here the work directory cannot be made - ends the script with another
    status (1), which `LinuxTranscriber` takes for a failed call: the guest answers `unavailable` and the runner holds
    the voice message."""
    env = _stubs(tmp_path, 10)
    env["TMPDIR"] = str(tmp_path / "missing")
    assert _script(env).returncode == 1
    assert failed(LinuxTranscriber(run_command=_unit(env)), ogg(10)) == transcribe.UNAVAILABLE


def test_the_script_s_transcript_reaches_the_guest_through_the_capped_read(tmp_path: Path) -> None:
    env = _stubs(tmp_path, 10)
    assert LinuxTranscriber(run_command=_unit(env)).transcribe(ogg(10)).startswith("spoken words\nargs: -m ")


def test_a_decoder_ended_by_the_file_size_bound_is_too_long(tmp_path: Path) -> None:
    """The decoder's WAV grows past `LimitFSIZE` (`FILE_SIZE_MAX`) and the kernel ends it with `SIGXFSZ` (status
    153): only audio longer than `MAX_SECONDS` decodes that large, whatever its Ogg data claimed, so the script answers
    `EXIT_TOO_LONG` - end to end through `LinuxTranscriber` `VOICE_TOO_LONG`. Another signal stays no transcript."""
    env = _stubs(tmp_path, 1)
    decoder = tmp_path / "bin" / "opusdec"
    decoder.write_text(f"#!{sys.executable} -I\n{ENDS_BY.format('SIGXFSZ')}")
    done = _script(env)
    assert (done.returncode, done.stdout) == (transcribe.EXIT_TOO_LONG, b"")
    assert failed(LinuxTranscriber(run_command=_unit(env)), ogg(10)) == transcribe.VOICE_TOO_LONG
    decoder.write_text(f"#!{sys.executable} -I\n{ENDS_BY.format('SIGTERM')}")
    assert _script(env).returncode == transcribe.EXIT_NO_TRANSCRIPT


ENDS_BY = "import os, signal\nsignal.signal(signal.{0}, signal.SIG_DFL)\nos.kill(os.getpid(), signal.{0})\n"
"""A Python program the kernel ends by a signal with its default action (as a decoder that writes past `LimitFSIZE`
is ended by `SIGXFSZ`); formatted with the signal's name."""


def test_a_decoder_that_exits_3_is_no_length_refusal(tmp_path: Path) -> None:
    done = _script(_stubs(tmp_path, 1, decoder_fails=True, decoder_exit=3))
    assert (done.returncode, done.stdout) == (transcribe.EXIT_NO_TRANSCRIPT, b"")


@pytest.mark.parametrize(
    "reader",
    ["print('ten')", "print('')", "print('-5')", "import sys; sys.exit(3)"],
    ids=["word", "empty", "sign", "3"],
)
def test_a_length_that_is_no_whole_number_is_no_length_refusal(tmp_path: Path, reader: str) -> None:
    """The Ogg reader's answer is checked to be digits before it is compared: anything else - or the reader's own exit
    3 - is `EXIT_NO_TRANSCRIPT`, never a failed comparison that reads as "too long"."""
    env = _stubs(tmp_path, 1)
    script = tmp_path / "reader.py"
    script.write_text(reader + "\n")
    env["OGG_READER"] = str(script)
    done = _script(env)
    assert (done.returncode, done.stdout) == (transcribe.EXIT_NO_TRANSCRIPT, b"")
    assert not (tmp_path / "decoded").exists()


def test_a_decoded_length_that_cannot_be_read_is_no_length_refusal(tmp_path: Path) -> None:
    """A decoder that writes no WAV the script can read: `EXIT_NO_TRANSCRIPT`, the engine never runs."""
    env = _stubs(tmp_path, 1)
    (tmp_path / "bin" / "opusdec").write_text('#!/bin/bash\necho "not a wav" > "$6"\n')
    done = _script(env)
    assert (done.returncode, done.stdout) == (transcribe.EXIT_NO_TRANSCRIPT, b"")


def test_the_script_is_where_the_image_installs_it() -> None:
    installed = "/" + str(SCRIPT.relative_to(ROOT / "images/files"))
    assert installed == transcribe.SCRIPT
