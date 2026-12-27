"""HOT-42: `Lima.start` under load - one gate for every start of the runner, another try after Lima's host agent came
up too late or ended, and the reason of a start that failed in the end."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
import time
from collections.abc import Iterator, Sequence

import pytest

from agent_runner.vm import lima
from agent_runner.vm.lima import Lima, LimaError

PREFIX = "wp-test-"
SLOW = 'time="2026-12-01T11:31:02+01:00" level=fatal msg="hostagent (\\"/var/lima/a/ha.pid\\") did not start up in 5s"'
KILLED = 'level=fatal msg="host agent process has exited: signal: killed"'


class Answers:
    """`limactl` that knows instance `wp-test-a` and answers the starts from `starts` in order."""

    def __init__(self, *starts: tuple[int, str]) -> None:
        self.starts = list(starts)
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        if argv[0] == "list":
            item = {"name": "wp-test-a", "status": "Stopped", "dir": "/l/a", "cpus": 4, "memory": 0, "disk": 0}
            return subprocess.CompletedProcess(list(argv), 0, json.dumps(item) + "\n", "")
        if argv[0] == "start":
            code, err = self.starts.pop(0)
            return subprocess.CompletedProcess(list(argv), code, "", err)
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    def ops(self) -> list[str]:
        return [" ".join(argv[:2]) for argv in self.calls if argv[0] != "list"]


def made(answers: Answers, pauses: list[float]) -> Lima:
    return Lima(answers, prefix=PREFIX, start_gate=threading.BoundedSemaphore(1), pause=pauses.append)


def test_a_start_whose_host_agent_came_up_too_late_is_stopped_and_tried_again() -> None:
    pauses: list[float] = []
    answers = Answers((1, SLOW + "\n"), (1, KILLED), (0, ""))
    made(answers, pauses).start("wp-test-a")
    assert answers.ops() == ["start -y", "stop -f", "start -y", "stop -f", "start -y"]
    assert pauses == [lima.START_PAUSE_S, 2 * lima.START_PAUSE_S]


def test_the_last_failed_start_keeps_its_reason_and_attempts() -> None:
    pauses: list[float] = []
    answers = Answers(*[(1, SLOW)] * lima.START_ATTEMPTS)
    with pytest.raises(LimaError) as caught:
        made(answers, pauses).start("wp-test-a")
    assert (caught.value.reason, caught.value.attempts) == ("hostagent_slow", lima.START_ATTEMPTS)
    assert answers.ops().count("start -y") == lima.START_ATTEMPTS
    assert len(pauses) == lima.START_ATTEMPTS - 1


def test_any_other_failure_is_not_tried_again() -> None:
    pauses: list[float] = []
    answers = Answers((1, 'level=fatal msg="disk locked"'))
    with pytest.raises(LimaError) as caught:
        made(answers, pauses).start("wp-test-a")
    assert (caught.value.reason, caught.value.attempts) == (None, 1)
    assert answers.ops() == ["start -y"]
    assert pauses == []


def test_a_failed_stop_before_the_next_try_does_not_end_the_start() -> None:
    class StopFails(Answers):
        def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
            if argv[0] == "stop":
                self.calls.append(list(argv))
                return subprocess.CompletedProcess(list(argv), 1, "", "stop refused")
            return super().__call__(argv, timeout)

    answers = StopFails((1, KILLED), (0, ""))
    made(answers, []).start("wp-test-a")
    assert answers.ops() == ["start -y", "stop -f", "start -y"]


def test_an_instance_deleted_while_its_start_waited_is_never_started() -> None:
    """Review of HOT-42: a cancelled work VM start deletes the VM while the thread of `Lima.start` still waits for the
    gate; `limactl start -y NAME` of a missing instance would create a new one from template:default. The instance is
    checked after the wait, before every attempt."""

    class Gone(Answers):
        listed = True

        def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
            if argv[0] == "list" and not self.listed:
                self.calls.append(list(argv))
                return subprocess.CompletedProcess(list(argv), 0, "", "")
            return super().__call__(argv, timeout)

    gate = threading.BoundedSemaphore(1)
    answers = Gone((1, SLOW))
    home = Lima(answers, prefix=PREFIX, start_gate=gate, pause=lambda _s: None)
    refused: list[BaseException] = []

    def start() -> None:
        try:
            home.start("wp-test-a")
        except lima.LimaNotFound as exc:
            refused.append(exc)

    gate.acquire()  # another start holds the gate
    waiting = threading.Thread(target=start)
    waiting.start()
    answers.listed = False  # deleted meanwhile
    gate.release()
    waiting.join(5)
    assert len(refused) == 1
    assert "start -y" not in answers.ops()
    # deleted between two attempts: the second attempt is not made either
    again = Gone((1, SLOW))

    def delete_on_pause(_seconds: float) -> None:
        again.listed = False

    with pytest.raises(lima.LimaNotFound):
        Lima(again, prefix=PREFIX, start_gate=threading.BoundedSemaphore(1), pause=delete_on_pause).start("wp-test-a")
    assert again.ops() == ["start -y", "stop -f"]


@pytest.mark.parametrize("came_up", [False, True])
def test_a_start_does_not_bring_up_an_instance_the_end_of_the_daemon_cut_off(
    monkeypatch: pytest.MonkeyPatch, came_up: bool
) -> None:
    """Review 1 of #3189: the daemon ended the instance while its start ran in a thread. The start took the end of the
    host agent for a passing failure and brought the VM up again, without the network boundary."""
    monkeypatch.setattr(lima, "_cut_off", set())

    class CutOff(Answers):
        def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
            found = super().__call__(argv, timeout)
            if argv[0] == "start":
                lima.cut_off(home, "wp-test-a")
            return found

    answers = CutOff((0, "") if came_up else (1, KILLED))
    home = made(answers, [])
    with pytest.raises(LimaError, match="lima_cut_off"):
        home.start("wp-test-a")
    asyncio.run(lima.drain())
    assert answers.ops() == ["start -y", "stop -f", "stop -f"]


class Ended(Answers):
    """Ends the instance (`halt` or `delete`) while Lima answers the first call of `during`."""

    def __init__(self, during: str, by: str, *starts: tuple[int, str]) -> None:
        super().__init__(*starts)
        self.during, self.by = during, by
        self.home = made(self, [])

    def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
        found = super().__call__(argv, timeout)
        if argv[0] == self.during:
            self.during = ""
            getattr(self.home, self.by)("wp-test-a")
        return found


REFUSED = 'level=fatal msg="disk locked"'


@pytest.mark.parametrize("by", ["halt", "delete"])
@pytest.mark.parametrize("answer", [(0, ""), (1, KILLED), (1, REFUSED), (124, "limactl: timed out")])
def test_an_instance_ended_during_its_start_is_ended_again_whatever_the_start_answers(
    by: str, answer: tuple[int, str]
) -> None:
    """Review 2 of #3189: after a last or another failure of the start nothing ended the instance, though its guest may
    have come up after the forced stop."""
    answers = Ended("start", by, answer)
    with pytest.raises(LimaError, match="lima_cut_off"):
        answers.home.start("wp-test-a")
    assert answers.ops() == ["start -y", {"halt": "stop -f", "delete": "delete -f"}[by], "stop -f"]


def test_an_instance_ended_right_before_its_start_is_not_started() -> None:
    answers = Ended("list", "halt", (0, ""))
    with pytest.raises(LimaError, match="lima_cut_off"):
        answers.home.start("wp-test-a")
    assert answers.ops() == ["stop -f"]


def test_an_end_counts_from_the_time_the_start_was_asked_for_and_a_later_start_goes_ahead() -> None:
    """The start may wait for a thread: an end in that time holds for it. The next start is not refused."""
    answers = Answers((0, ""))
    home = made(answers, [])
    before = lima.ask("wp-test-a")
    home.halt("wp-test-a")
    with pytest.raises(LimaError, match="lima_cut_off"):
        home.start("wp-test-a", asked=before)
    home.start("wp-test-a", asked=lima.ask("wp-test-a"))
    assert answers.ops() == ["stop -f", "start -y"]


def test_an_ended_instance_leaves_nothing_behind_while_a_waiting_start_stays_ended() -> None:
    """Review 2 of #3189: a count per instance stayed for ever, so the memory grew with every work VM deleted."""
    home = made(Answers(), [])
    waiting = lima.ask("wp-test-a")
    for number in range(200):
        home.delete(f"wp-test-{number}")
        lima.ask(f"wp-test-{number}")
    home.delete("wp-test-a")
    assert [asked.name for asked in lima._asked if asked.name.startswith("wp-test-")] == ["wp-test-a"]
    with pytest.raises(LimaError, match="lima_cut_off"):
        home.start("wp-test-a", asked=waiting)


def test_every_start_asked_for_is_ended_at_once() -> None:
    answers = Answers((0, ""))
    home = made(answers, [])
    ended, other = lima.ask("wp-test-a"), lima.ask("wp-other-a")
    lima.end_starts(lambda name: name.startswith("wp-test-"))
    assert (ended.over(), other.over()) == (True, False)
    with pytest.raises(LimaError, match="lima_cut_off"):
        home.start("wp-test-a", asked=ended)
    assert answers.ops() == []


def test_a_start_that_goes_while_the_starts_are_walked_hides_no_other(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its last holder in another thread drops it, and Python ends the walk with a `RuntimeError`."""
    waiting = lima.ask("wp-test-a")

    class Shrinking(list[lima.Asked]):
        walks = 0

        def __iter__(self) -> Iterator[lima.Asked]:
            Shrinking.walks += 1
            if Shrinking.walks == 1:
                raise RuntimeError("Set changed size during iteration")
            return super().__iter__()

    monkeypatch.setattr(lima, "_asked", Shrinking([waiting]))
    lima.end_starts("wp-test-a".__eq__)
    assert waiting.over()


def test_the_end_of_an_ended_instance_is_tried_again() -> None:
    class Refusing(Ended):
        refusals = 2

        def __call__(self, argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
            found = super().__call__(argv, timeout)
            if argv[0] == "stop" and self.starts == [] and self.refusals:
                self.refusals -= 1
                return subprocess.CompletedProcess(list(argv), 1, "", "stop refused")
            return found

    answers = Refusing("start", "delete", (0, ""))
    with pytest.raises(LimaError, match="lima_cut_off"):
        answers.home.start("wp-test-a")
    assert answers.ops() == ["start -y", "delete -f", "stop -f", "stop -f", "stop -f"]


def test_reasons_are_closed_values_without_paths() -> None:
    assert lima.start_reason(SLOW) == "hostagent_slow"
    assert lima.start_reason(KILLED) == "hostagent_exited"
    assert lima.start_reason("anything else") is None
    assert LimaError("lima_timeout", "start", detail="limactl: timed out").reason == "lima_timeout"


def test_the_starts_at_once_follow_the_hosts_cpus(monkeypatch: pytest.MonkeyPatch) -> None:
    """Owner, 2026-12-01: no fixed number that lets work wait while the host has reserves - one start per CPU (the
    platform device: 36), no longer 3."""
    assert lima.starts_at_once(36) == 36
    assert lima.starts_at_once(0) == 1
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    assert lima.starts_at_once() == 12
    monkeypatch.setattr(os, "cpu_count", lambda: None)
    assert lima.starts_at_once() == 1


def test_the_runner_starts_at_most_one_instance_per_cpu_at_a_time() -> None:
    at_once = lima.starts_at_once()
    running, peak = [0], [0]
    lock = threading.Lock()

    def slow(argv: Sequence[str], _timeout: float) -> subprocess.CompletedProcess[str]:
        if argv[0] == "list":
            item = {"name": argv[-1], "status": "Stopped", "dir": "/l", "cpus": 4, "memory": 0, "disk": 0}
            return subprocess.CompletedProcess(list(argv), 0, json.dumps(item) + "\n", "")
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.05)
        with lock:
            running[0] -= 1
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    homes = [Lima(slow, prefix=PREFIX), Lima(slow, prefix="wp-other-")]  # every Lima home shares the one gate
    threads = [
        threading.Thread(target=home.start, args=(f"{home.prefix}i{n}",))
        for n in range(3 * at_once)
        for home in [homes[n % 2]]
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert peak[0] <= at_once
    assert peak[0] > 1 or at_once == 1
