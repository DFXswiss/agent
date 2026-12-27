"""The work VM and the test VMs of a trial: real commands, without a network and as another user (`isolation`).

The work VM is one directory the commands see as `/workspace`: `mirror` brings the changed files of the workspace into
it, as `workvm_exec` does on the platform, and `fetch` brings a path back. A test run gets a fresh copy of the workspace
that is deleted afterwards. A command has the namespaces of the trial, but every command its own processes: what a
command leaves in the background ends with it.

Both copy directions run as root between the trees of two other users, so they go through `tree`: no link in either is
followed, whenever it appears.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from agent_guest.policy import PROTECTED_DIRS, PROTECTED_FILES
from harness_evals.isolation import LAUNCHER, WORKSPACE, Isolation
from harness_evals.repository import now
from harness_evals.tree import Tree, split

ENV = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": "/tmp",
    "LANG": "C.UTF-8",
    "TERM": "dumb",
    "PYTHONDONTWRITEBYTECODE": "1",
}
"""What every command has; a session may add to it and replace it."""
MAX_OUTPUT = 32_768
TAIL = 8_192
KILL_AFTER_S = 2.0
"""A job that ignores its signal ends this much later: the first process of a PID namespace may ignore every other."""
COUNT_RE = re.compile(r"(\d+) (passed|failed|skipped|errors?)\b")
RAN_RE = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)
UNITTEST_RE = re.compile(r"(failures|errors|skipped)=(\d+)")


class Job:
    """One command and its output."""

    def __init__(self, command: str, argv: list[str], output: Path, stdin: str) -> None:
        self.id = f"j-{uuid.uuid4().hex[:12]}"
        self.command = command
        self.state = "running"
        self.exit_code: int | None = None
        self.output = output
        self.synced: dict[str, int] | None = None
        self.started_at = now()
        self.started = time.monotonic()
        self.seconds = 0.0
        self.ended = threading.Event()
        self._asked: str | None = None
        with output.open("wb") as sink:
            self._process = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=sink,
                stderr=subprocess.STDOUT,
                env=LAUNCHER,
                start_new_session=True,
            )
        threading.Thread(target=self._follow, args=(stdin,), daemon=True).start()

    def _follow(self, stdin: str) -> None:
        with contextlib.suppress(BrokenPipeError):
            self._process.communicate(stdin.encode())
        code = self._process.wait()
        self.seconds = time.monotonic() - self.started
        self.exit_code = 128 - code if code < 0 else code
        self.state = self._asked or "exited"
        self.ended.set()

    def end(self, name: str = "TERM", state: str = "killed") -> None:
        """Send the signal, and the hard one to a job that goes on."""
        if self.ended.is_set():
            return
        self._asked = state
        self._signal(signal.Signals[f"SIG{name}"])
        if not self.ended.wait(KILL_AFTER_S):
            self._signal(signal.SIGKILL)
            self.ended.wait(KILL_AFTER_S)

    def _signal(self, number: signal.Signals) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(self._process.pid, number)

    def limit(self, seconds: float) -> None:
        """End the job as timed out once it ran this long."""

        def watch() -> None:
            if not self.ended.wait(seconds):
                self.end("KILL", "timed_out")

        threading.Thread(target=watch, daemon=True).start()

    def text(self, offset: int | None = None, limit: int = MAX_OUTPUT) -> tuple[int, str]:
        """`(start, text)` of the output from `offset`, or its tail."""
        size = self.size()
        start = max(0, size - limit) if offset is None else min(offset, size)
        with self.output.open("rb") as source:
            source.seek(start)
            return start, source.read(limit).decode(errors="replace").replace("\x00", "")[:limit]

    def size(self) -> int:
        return self.output.stat().st_size

    def duration_ms(self) -> int:
        """How long it ran, or runs so far."""
        return int((self.seconds if self.ended.is_set() else time.monotonic() - self.started) * 1000)

    def answer(self, offset: int | None = None, limit: int = MAX_OUTPUT) -> dict[str, Any]:
        """The job by the contract of `workvm_exec`, `workvm_output` and `workvm_kill`."""
        start, text = self.text(offset, limit)
        found: dict[str, Any] = {
            "job_id": self.id,
            "command": self.command[:256],
            "state": self.state,
            "exit_code": self.exit_code,
            "output": text,
            "output_start": start,
            "output_bytes": self.size(),
            "duration_ms": self.duration_ms(),
        }
        return found if self.synced is None else found | {"synced": self.synced}


class Machines:
    """The work VM and the test VMs of one trial."""

    def __init__(self, isolation: Isolation, workspace: Path, private: Path) -> None:
        self.isolation = isolation
        self.workspace = workspace
        self.private = private
        self.vm, self.tmp = private / "vm", private / "vm-tmp"
        for path in (self.vm, self.tmp):
            path.mkdir()
            isolation.give(path, to_agent=False)
        self.session = Tree(workspace, isolation.owner(to_agent=True))
        self.inside = Tree(self.vm, isolation.owner(to_agent=False))
        self.jobs: dict[str, Job] = {}
        self._sent: dict[str, str] = {}
        """The files both sides have, each with its state after the last copy."""
        self._lock = threading.Lock()

    def mirror(self, below: str = "") -> dict[str, int]:
        """Bring the files that changed since the last mirror into the work VM."""
        with self._lock:
            found = self.session.files(below)
            changed, size = self._brought(self.session, self.inside, found, self._sent.get)
            gone = self._gone(self.session, self.inside, below)
            return {"files": changed, "bytes": size, "deleted": gone}

    def fetch(self, path: str) -> dict[str, int]:
        """Bring `path` of the work VM back into the workspace; protected names and bytecode stay there."""
        with self._lock:
            names = self.inside.files(path)
            kept = [name for name in names if not _protected(name)]
            changed, size = self._brought(self.inside, self.session, kept, self.session.state)
            gone = self._gone(self.inside, self.session, path)
            return {"files": changed, "bytes": size, "deleted": gone, "skipped": len(names) - len(kept)}

    def has(self, path: str) -> bool:
        """The work VM holds a file or a directory at `path`."""
        return self.inside.kind(path) in ("file", "directory")

    def _brought(
        self, source: Tree, target: Tree, names: Sequence[str], known: Callable[[str], str | None]
    ) -> tuple[int, int]:
        """Copy those of `names` whose state is not the `known` one; their number and bytes."""
        changed = size = 0
        for name in names:
            state = source.state(name)
            if state is None:
                continue
            if state != known(name):
                written = source.copy(name, target)
                if written is None:
                    continue
                state = written.state
                changed, size = changed + 1, size + written.size
            self._sent[name] = state
        return changed, size

    def _gone(self, source: Tree, target: Tree, below: str) -> int:
        """Delete from `target` what both sides had and `source` has no more; the number of files."""
        found = [name for name in self._sent if _in(name, "/".join(split(below))) and source.kind(name) != "file"]
        for name in found:
            target.unlink(name)
            del self._sent[name]
        return len(found)

    def start(
        self, command: str, *, cwd: str = WORKSPACE, env: Mapping[str, str] | None = None, stdin: str = ""
    ) -> Job:
        """Start a command in the work VM."""
        return self._start(command, self.vm, self.tmp, cwd, ENV | dict(env or {}), stdin=stdin)

    def _start(
        self, command: str, root: Path, tmp: Path, cwd: str, env: Mapping[str, str] = ENV, *, stdin: str = ""
    ) -> Job:
        output = self.private / f"output-{uuid.uuid4().hex}"
        argv = self.isolation.command(command, workspace=root, tmp=tmp, cwd=cwd, env=env)
        job = Job(command, argv, output, stdin)
        self.jobs[job.id] = job
        return job

    def test(self, command: str, *, cwd: str = WORKSPACE, timeout: float) -> dict[str, Any]:
        """Run a command in a fresh copy of the workspace; the result by the contract of `test.run`."""
        began = time.monotonic()
        run_id = f"tr-{uuid.uuid4().hex[:12]}"
        root, tmp = self.private / run_id, self.private / f"{run_id}-tmp"
        tmp.mkdir()
        root.mkdir()
        self.session.copy_below("", Tree(root))
        for path in (root, tmp):
            self.isolation.give(path, to_agent=False)
        ready = time.monotonic() - began
        job = self._start(command, root, tmp, cwd)
        del self.jobs[job.id]
        job.limit(timeout)
        job.ended.wait()
        for path in (root, tmp):
            shutil.rmtree(path, ignore_errors=True)
        _, text = job.text(limit=TAIL)
        state = "passed" if job.exit_code == 0 else "failed"
        return {
            "run_id": run_id,
            "state": state if job.state == "exited" else job.state if job.state == "timed_out" else "cancelled",
            "exit_code": job.exit_code if job.state == "exited" else None,
            "duration_ms": int(job.seconds * 1000),
            "ready_ms": int(ready * 1000),
            "summary": summary(job.text()[1]),
            "log": {"bytes": job.size(), "kept": "nowhere"},
            "tail": text,
            "reason": "cancelled" if job.state == "killed" else None,
        }

    def check(self, root: Path, command: str, limit: float) -> Job:
        """Run a check of the set with `root` as its /workspace; the job once it ended."""
        tmp = Path(tempfile.mkdtemp(prefix="check-", dir=self.private))
        for path in (root, tmp):
            self.isolation.give(path, to_agent=False)
        job = self._start(command, root, tmp, WORKSPACE)
        del self.jobs[job.id]
        job.limit(limit)
        job.ended.wait()
        return job

    def close(self) -> None:
        """End every job that still runs."""
        for job in list(self.jobs.values()):
            job.end("KILL")


def summary(text: str) -> dict[str, int] | None:
    """The counts of the last summary line of the usual test programs, None without one."""
    counts = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}
    if ran := RAN_RE.findall(text):
        tail = text[text.rindex("Ran ") :]
        named = {name: int(number) for name, number in UNITTEST_RE.findall(tail)}
        counts |= {"failed": named.get("failures", 0), "errors": named.get("errors", 0)}
        counts["skipped"] = named.get("skipped", 0)
        counts["passed"] = max(0, int(ran[-1]) - sum(counts.values()))
        return counts
    lines = [line for line in text.splitlines() if COUNT_RE.search(line)]
    if not lines:
        return None
    for number, name in COUNT_RE.findall(lines[-1]):
        counts["errors" if name.startswith("error") else name] = int(number)
    return counts


def _in(name: str, below: str) -> bool:
    return not below or name == below or name.startswith(below.rstrip("/") + "/")


def _protected(name: str) -> bool:
    return any(part.casefold() in PROTECTED_DIRS | PROTECTED_FILES for part in name.split("/"))
