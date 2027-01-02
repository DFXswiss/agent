"""What a VM of a measuring run does (ADR-2852): the runner writes this file and its order into the VM and starts it
with the VM's own `python3 -I`; it imports nothing but the standard library and nothing of the platform.

    python3 -I program.py <order.json> <repository> <report.json>

The repository says in `.agent/measuring.json` at the measured commit how it is measured, each a shell command run in
its root:

- `setup`: prepares the VM once, before anything else. When it fails, nothing was measured and the VM counts as lost.
  `$KIND` names the work, here and in every other command: `test`, `time` or `enter`, and `$HEAD` the measured commit.
- `ready`, which a repository may leave out: says whether the VM itself still works. It runs once after a red test run,
  for at most `READY_LIMIT_S`. When it fails, the machine was at fault: the row has no result and the VM counts as
  lost, as after a failed `setup`. Otherwise the red result stands. A command too long to start is a wrong definition
  (`definition_invalid`), not a failed VM.
- `lists`: for `test-results` and `response-times` the command `run`, which renews the one row named by `$ENTRY`; the
  pattern a line of its output starts with when it carries the result, `line`; and how that line says that the result is
  bad: `fail`, a pattern, or `milliseconds`, a pattern whose group is a duration, when that is above the maximum
  (`verdict`): the one the endpoint's row names in the list (`file`, column `max_ms`), else the group of the pattern
  `maximum` in that line, else the platform's default, which the order names (`maximum_ms`). The program does not read
  the one bound for all endpoints (`over`) a definition may still name.
- `enter`, per list: takes those lines from its standard input and writes the list file, `file`, whose lines are CSV
  with the name of the row first. The program reports each line the command changed, as it was and as it is.

A row whose command prints no such line has no result, and no row is run twice. What the time limit cut is lost.
Between two endpoints the VM times a fixed piece of work of its own; when that took far longer than before, something
else on the device was at work, and the endpoint's value is left out.
"""

from __future__ import annotations

import contextlib
import csv
import errno
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import IO, Any

DEFINITION = Path(".agent", "measuring.json")
RESERVE_S = 60.0
"""What stays of the time limit for the report."""
READY_LIMIT_S = 30.0
"""The time `ready` has. It may use the reserve, of which as much is left for the report."""
DISTURBED = 2.0
"""The own work took this many times its fastest: the value measured beside it is not taken."""
LINE_MAX = 4096


def ended(
    command: str, root: Path, until: float, out: IO[bytes] | int, *, given: str = "", entry: str = ""
) -> int | None:
    """The exit code of a command whose standard output goes to `out`; None when `until` ended it, with everything it
    started."""
    with tempfile.TemporaryFile() as into:
        into.write(given.encode())
        into.seek(0)
        process = subprocess.Popen(
            ["bash", "-lc", command],
            cwd=root,
            env={**os.environ, "ENTRY": entry},
            stdin=into,
            stdout=out,
            start_new_session=True,
        )
        code: int | None
        try:
            code = process.wait(max(until - time.monotonic(), 0))
        except subprocess.TimeoutExpired:
            code = None
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)  # also what the command left running
        process.wait()
        return code


def ran(command: str, root: Path, until: float, given: str = "", entry: str = "") -> tuple[int | None, str]:
    """The exit code of a command as `ended` gives it, and its standard output."""
    with tempfile.TemporaryFile() as out:
        code = ended(command, root, until, out, given=given, entry=entry)
        out.seek(0)
        return code, out.read().decode(errors="replace")


def own_work(directory: Path) -> float:
    """The seconds of a fixed piece of work: arithmetic, and a few writes that reach the disk."""
    begun = time.perf_counter()
    total = 0
    for number in range(400_000):
        total += number * number
    with tempfile.TemporaryFile(dir=directory) as file:
        for _ in range(5):
            file.write(b"x" * 8192)
            file.flush()
            os.fsync(file.fileno())
    return time.perf_counter() - begun


def maxima(file: Path) -> dict[str, float]:
    """The maximum in ms of each row of a list that names one; none for a list without the column `max_ms`."""
    with file.open(encoding="utf-8", newline="") as text:
        rows = csv.reader(text)
        header = next(rows, [])
        if "max_ms" not in header:
            return {}
        column = header.index("max_ms")
        found = {}
        for row in rows:
            with contextlib.suppress(ValueError, IndexError):
                if math.isfinite(limit := float(row[column])) and limit > 0:
                    found[row[0]] = limit
        return found


def verdict(part: dict[str, Any], line: str, default: float, own: float | None = None) -> dict[str, Any] | None:
    """The `verdict`, `pass` or `fail`, as the repository's patterns read the line, for a duration with its
    `milliseconds`; None when a duration is missing. `own` is the maximum the endpoint's row names (module
    docstring)."""
    if "milliseconds" in part:
        found = re.search(part["milliseconds"], line)
        if found is None:
            return None
        taken = float(found.group(1))
        if own is None:
            said = re.search(part["maximum"], line) if "maximum" in part else None
            own = default if said is None else float(said.group(1))
        return {"verdict": "fail" if taken > own else "pass", "milliseconds": taken}
    return {"verdict": "fail" if re.search(part["fail"], line) else "pass"}


def result(part: dict[str, Any], output: str, default: float, own: float | None = None) -> dict[str, Any] | None:
    """The last line of the output that carries a result, with its verdict."""
    lines = [line.strip() for line in output.splitlines() if re.match(part["line"], line)]
    if not lines or len(lines[-1].encode()) > LINE_MAX:
        return None
    found = verdict(part, lines[-1], default, own)
    return None if found is None else {"line": lines[-1], **found}


def works(ready: str | None, root: Path) -> bool:
    """Whether the VM itself still works, as the repository's command says; true when it names none. A VM that cannot
    even start the command does not work, and the rows before it stay. Only the exit code counts, so nobody keeps or
    reads the output. A command too long to start is a wrong definition and raises its `OSError`."""
    if ready is None:
        return True
    try:
        return ended(ready, root, time.monotonic() + READY_LIMIT_S, subprocess.DEVNULL) == 0
    except OSError as error:
        if error.errno == errno.E2BIG:  # its own length: the VM just started a test run with the same environment
            raise
        print(f"ready: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        return False


def measured(
    order: dict[str, Any], lists: dict[str, Any], root: Path, until: float, ready: str | None
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    reason = None
    endpoints = order["kind"] == "time"
    fastest = min(own_work(root) for _ in range(5)) if endpoints else 0.0
    limits = {name: maxima(root / part["file"]) for name, part in lists.items() if "milliseconds" in part}
    for wanted in order["rows"]:
        if time.monotonic() >= until:
            reason = "time_up"  # the rows after it never began, so another VM may renew them
            break
        part = lists[wanted["list"]]
        before = own_work(root) if endpoints else 0.0
        code, output = ran(part["run"], root, until, entry=wanted["entry"])
        if code is None:  # the time limit cut it, so it has no result whatever it printed
            reason = "time_up"
            break
        after = own_work(root) if endpoints else 0.0
        own = limits.get(wanted["list"], {}).get(wanted["entry"])
        found = result(part, output, order["maximum_ms"], own)
        fastest = min(fastest, before, after) if endpoints else fastest
        if endpoints and max(before, after) > fastest * DISTURBED:
            print(f"disturbed: {wanted['entry']}", file=sys.stderr, flush=True)
            reason = "disturbed"
        elif found is None:
            print(f"no result: {wanted['entry']}: exit {code}", file=sys.stderr, flush=True)
        elif not endpoints and found["verdict"] == "fail" and not works(ready, root):
            print(f"not ready after: {wanted['entry']}", file=sys.stderr, flush=True)
            reason = "setup_failed"  # the machine failed, not the test run; the rows after it never began
            break
        else:
            rows.append({**wanted, **found})
    return {"outcome": "done" if reason is None else "lost", "reason": reason, "rows": rows}


def named(file: Path) -> dict[str, str]:
    """The lines of a list by the name of their row."""
    lines = file.read_bytes().decode().split("\n")
    return {next(csv.reader([line]))[0]: line for line in lines if line.strip()}


def entered(order: dict[str, Any], lists: dict[str, Any], root: Path, until: float) -> dict[str, Any]:
    """Give each list its lines and name the lines that changed. A command that enters a red result may say so with its
    exit code, so it failed only when it left the file as it was as well; one that ends in order may leave every row."""
    changes = []
    for name, part in lists.items():
        lines = [row["line"] for row in order["results"] if row["list"] == name]
        if not lines:
            continue
        held = named(root / part["file"])
        code, _ = ran(part["enter"], root, until, given="\n".join(lines) + "\n")
        if code is None:
            return {"outcome": "lost", "reason": "time_up", "rows": []}  # the list may hold a part of its lines
        now = named(root / part["file"])
        found = [
            {"list": name, "entry": entry, "was": held[entry], "becomes": line}
            for entry, line in now.items()
            if held.get(entry, line) != line
        ]
        changes += found
        if code != 0 and not found:
            return {"outcome": "lost", "reason": "enter_failed", "rows": []}
    return {"outcome": "done", "reason": None, "rows": [], "changes": changes}


def work(order: dict[str, Any], root: Path) -> dict[str, Any]:
    # the job's own limit, which the life of the VM may have cut below the order's
    seconds = float(os.environ.get("AGENT_CI_SECONDS") or order["timeout_seconds"])
    until = time.monotonic() + seconds - RESERVE_S
    os.environ["KIND"] = order["kind"]
    os.environ["HEAD"] = order["head"]
    try:
        definition = json.loads((root / DEFINITION).read_text(encoding="utf-8"))
        code, _ = ran(definition["setup"], root, until)
        if code != 0:
            return {"outcome": "lost", "reason": "setup_failed", "rows": []}
        if order["kind"] == "enter":
            return entered(order, definition["lists"], root, until)
        return measured(order, definition["lists"], root, until, definition.get("ready"))
    except (OSError, ValueError, KeyError, TypeError, csv.Error, re.error) as error:
        print(f"{DEFINITION}: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        return {"outcome": "lost", "reason": "definition_invalid", "rows": []}


if __name__ == "__main__":
    given, repository, report = (Path(name) for name in sys.argv[1:4])
    answer = work(json.loads(given.read_text(encoding="utf-8")), repository)
    report.write_text(json.dumps(answer), encoding="utf-8")
