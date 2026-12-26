"""The work VM and the test VMs of a trial: real commands, without a network and as another user (`isolation`).

The work VM is one directory the commands see as `/workspace`: `mirror` brings the changed files of the workspace into
it, as `workvm_exec` does on the platform, and `fetch` brings a path back. A test run gets a fresh copy of the workspace
that is deleted afterwards. A command has the namespaces of the trial, but every command its own processes: what a
command leaves in the background ends with it.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from agent_guest.policy import PROTECTED_DIRS, PROTECTED_FILES
from harness_evals.cases import files_below
from harness_evals.isolation import WORKSPACE, Isolation
from harness_evals.repository import now

ENV = {
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    "HOME": "/tmp",
    "LANG": "C.UTF-8",
    "TERM": "dumb",
    "PYTHONDONTWRITEBYTECODE": "1",
}
MAX_OUTPUT = 32_768
TAIL = 8_192
KILL_AFTER_S = 2.0
"""A job that ignores its signal ends this much later: the first process of a PID namespace may ignore every other."""
COUNT_RE = re.compile(r"(\d+) (passed|failed|skipped|errors?)\b")
RAN_RE = re.compile(r"^Ran (\d+) tests? in ", re.MULTILINE)
UNITTEST_RE = re.compile(r"(failures|errors|skipped)=(\d+)")


class Job:
    """One command and its output."""

    def __init__(self, command: str, argv: list[str], output: Path, env: Mapping[str, str], stdin: str) -> None:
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
                env=dict(env),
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
        self.jobs: dict[str, Job] = {}
        self._sent: dict[str, str | None] = {}
        self._lock = threading.Lock()

    def mirror(self, below: str = "") -> dict[str, int]:
        """Bring the files that changed since the last mirror into the work VM."""
        with self._lock:
            found = {name: _state(self.workspace / name) for name in files_below(self.workspace) if _in(name, below)}
            gone = [name for name in self._sent if name not in found and _in(name, below)]
            size = 0
            changed = [name for name, state in found.items() if self._sent.get(name) != state]
            for name in changed:
                size += _copy(self.workspace / name, self.vm / name)
            for name in gone:
                (self.vm / name).unlink(missing_ok=True)
                del self._sent[name]
            self._sent |= found
            self.isolation.give(self.vm, to_agent=False)
            return {"files": len(changed), "bytes": size, "deleted": len(gone)}

    def fetch(self, path: str) -> dict[str, int]:
        """Bring `path` of the work VM back into the workspace; protected names and bytecode stay there."""
        with self._lock:
            source = self.vm / path
            names = [path] if source.is_file() else [f"{path}/{name}" for name in files_below(source)]
            kept = [name for name in names if not _protected(name)]
            changed = [name for name in kept if _state(self.vm / name) != _state(self.workspace / name)]
            size = sum(_copy(self.vm / name, self.workspace / name) for name in changed)
            gone = [name for name in self._sent if _in(name, path) and not (self.vm / name).exists()]
            for name in gone:
                (self.workspace / name).unlink(missing_ok=True)
                del self._sent[name]
            self._sent |= {name: _state(self.workspace / name) for name in kept}
            self.isolation.give(self.workspace, to_agent=True)
            return {"files": len(changed), "bytes": size, "deleted": len(gone), "skipped": len(names) - len(kept)}

    def start(
        self, command: str, *, cwd: str = WORKSPACE, env: Mapping[str, str] | None = None, stdin: str = ""
    ) -> Job:
        """Start a command in the work VM."""
        return self._start(command, self.vm, self.tmp, cwd, ENV | dict(env or {}), stdin=stdin)

    def _start(
        self, command: str, root: Path, tmp: Path, cwd: str, env: Mapping[str, str] = ENV, *, stdin: str = ""
    ) -> Job:
        output = self.private / f"output-{uuid.uuid4().hex}"
        argv = self.isolation.command(command, workspace=root, tmp=tmp, cwd=cwd)
        job = Job(command, argv, output, env, stdin)
        self.jobs[job.id] = job
        return job

    def test(self, command: str, *, cwd: str = WORKSPACE, timeout: float) -> dict[str, Any]:
        """Run a command in a fresh copy of the workspace; the result by the contract of `test.run`."""
        began = time.monotonic()
        run_id = f"tr-{uuid.uuid4().hex[:12]}"
        root, tmp = self.private / run_id, self.private / f"{run_id}-tmp"
        tmp.mkdir()
        shutil.copytree(self.workspace, root, symlinks=True)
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


def _state(path: Path) -> str | None:
    """Content and execute bit of a file, None for none."""
    if not path.is_file() or path.is_symlink():
        return None
    mark = "+x" if path.stat().st_mode & 0o100 else ""
    return hashlib.sha256(path.read_bytes()).hexdigest() + mark


def _copy(source: Path, target: Path) -> int:
    """Copy one file with its execute bit; a link in the place of the target is replaced, never followed."""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.unlink(missing_ok=True)
    shutil.copyfile(source, target)
    target.chmod(0o755 if source.stat().st_mode & 0o100 else 0o644)
    return target.stat().st_size
