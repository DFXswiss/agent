"""Test runs as platform operations (KOR-43, ADR-080; docs/platform/spec/13-work-vm.md section 12).

`TestRuns.execute` is the executor of `test.run`. One run:

1. **Checks** (the operation fails, nothing ran): the requested cores (`cpus`, a size of the device class's table: 1,
   2, 4, 8, 12 on M6; 1, 2, 4, 8, 16 on M5, with RAM and disk from that row; a size name `size` or other cores are
   `vm_size_invalid`, `agent_runner.vm_size`), credit on a platform device (`credit_exhausted`), the largest
   test VM the device physically has, or a person's limit of it (`Settings.run_max_cpus`), a
   ready work image and boundary (`workvm_unavailable`); no number of VMs per organization or owner - the run VM waits
   in the queue until the free resources admit it (ADR-075 addendum 2).
   Vault items of the run (`vault`, ADR-904 stage S1c) are asked from the hub before the run VM is obtained without
   being opened (`_vault_precheck`): a refusal fails the operation with its reason. They are opened only in the VM's
   turn, right before the job starts (`_open_vault`): the hub decides each use again then, so a revocation, the end
   of the release
   or a further writer during the queue wait is honoured (the run ends `error`, `vault_refused`, unstarted, the
   reason as its tail); a run VM whose helper cannot place them ends `error`, `vault_helper`, with `OLD_HELPER`.
   A run VM on a device that may not read them (`WorkVms.credentials_allowed`) ends the run `vault_refused` before its
   volume is opened and the workspace is sent, and that is asked again right before the items are opened.
2. **Workspace**: the guest exports the session workspace; its digest (SHA-256 over the export manifest: each file's
   content and, HOT-62, execute bit) together with `kind`, `command`, `cwd`, `cpus`, `timeout_seconds` and `vault`
   (the items as named, ADR-904 stage S1c) is the
   **duplicate key**: a request of the same session with the same key while a run is queued, starting or running joins
   that run (same `run_id`, same result). A finished run is never joined.
   **At most one heavy run at a time per pull request** (harness rules, "What a pull request tests and measures"): a
   run that is no light check (`TestRuns._repositories`) is refused at once, before any VM, while another one of the
   same task and repository is queued, starting or running on this device - `limit_exceeded`, not retried, with a
   sentence that names the run it waits for (`second_heavy`). The device does not know the pull request of a run: the
   task and the repository the command names stand for it, and a command that names none counts for every repository.
3. **VM**: a fresh VM of scope `run` (`WorkVms.obtain`: warm pool, else the FIFO queue and a cold clone); a failed
   start fails the operation (retryable: nothing ran). `ready_ms` is measured from here. Its cores are the larger of
   the requested `cpus` and what the resource declaration of the command's script in the exported workspace needs
   (`resources.declared`, ADR-390); neither: the hub's default size (`default_cpus`, 1 core, KONZEPT E-84 point 2).
   The result and the
   `test.run` event carry `resources` (declared need, cores, reason `declared` or `requested`), the event also
   `cpus`; an invalid declaration fails the operation `params_invalid`
   (`vm_size_invalid` for cores or RAM that are no package), more cores than the device gives `limit_exceeded`
   (nothing ran).
4. The run row (`runner.test_run`, state `running`) and the `test.run` event `running` are written; the workspace is
   mirrored into `/workspace` and the command started (`bash -lc` as root, `cwd`). Then the runner waits in steps of
   `POLL_SECONDS` until the job ended, the time limit passed on the **host clock** (`timed_out`: the job is killed and
   the VM goes - a VM root cannot extend it), the credit of the organization was used up (`cancelled`,
   `credit_exhausted`) or the run was cancelled (`cancelled`: its session ended or its task was closed). A transfer
   failure ends the run `error` (`transfer_failed`), a job the VM no longer knows `error` (`vm_lost`).
   **A poll that gets no answer does not end the run** (HOT-45): a VM under full load may answer late. The runner asks
   again; once the VM has not answered for `UNRESPONSIVE_SECONDS` the work VMs raise their alarm
   (`WorkVms.unheard`), and only after `LOST_SECONDS` without any answer the run ends `error` (`vm_lost`, log line
   `runner.testrun unresponsive`). A job whose end was already reported keeps that result when only the rest of its
   output does not come over.
   Every poll also **mirrors the new output to the host** (`Spool`, at most `MIRROR_BYTES` per poll, the last
   `spool_keep` bytes kept), so the tail survives the VM.
5. **Always**: the tail of the output (from the VM, else from the host mirror) and the log reference
   (`{bytes, kept: "nowhere"}`, `log_reference`) are taken and the VM is deleted (`run_ended`, or the cancel reason) -
   in a `finally`, shielded from cancellation. The complete output is not kept: the hub stores no full logs (ADR-080,
   addendum of 2026-12-12) and the run's VM goes with the run, so only the tail and the counts of the result remain.
   Then the row and the final `test.run` event get the result with its reason, and the operation succeeds with it
   (also when the tests failed).

**After a restart** a run goes on, or the platform starts it again; no restart ends the operation (PR 3021). The command
runs detached in its VM, and the VM is no child of the runner, so neither needs the runner to go on:

- Right before the job starts, the runner keeps what the next one needs (`_begin`, `runkeep`, sealed with the task's
  key). A runner that stops leaves the VM, the job and the row `running` (`_attend`); a run whose job did not start yet
  ends `error` (`restart`).
- `reconcile` (before the work VM reconciliation deletes the VMs left over, `tasks.py`) judges every `running` row.
  A run whose operation still executes, whose record was kept and whose VM runs is a **survivor**: its VM is spared
  (`WorkVms.kept_runs`), and the pipeline, which calls the executor of an operation it finds `executing` again
  (`OperationContext.resumed`), follows its job from the first byte of its output (`_continue`). Time limit and lifetime
  stay those fixed when the run began.
- Every other run ends `error` (`restart`) with its final event. **The tail stays** (ADR-087 section 5): when the run's
  VM is still `running`, its job (the newest of the VM's jobs with the run's command) is killed and its tail taken like
  in step 5 (`_keep`), the result carries `log`, `tail` and `summary` and the final event `log` and `summary`; only then
  is the VM deleted (`restart`). When the VM is gone or does not answer, the tail is the one kept last (`_checkpoint`).
- The operation of such a run is attempted again by the pipeline, with its attempts and delays (`_resume`): a new run
  from the workspace as it was when the run was requested, not as it is now. Its result begins with a sentence that
  names the lost run and with the end of its output (`_told`). When no attempt is left the operation ends with the lost
  run's own result. A run that had ended before the restart is not run again: its kept result is the answer, or its end
  kept before its VM went (`_keep_end`) when the runner was cut off between the two.
- A run requested after the restart waits until `reconcile` judged them all (`settled`), so the rule of one heavy run
  (step 2) counts a run that goes on. It waits `SETTLED_SECONDS` per attempt at most and then fails
  `workvm_unavailable` with that reason; an operation that is taken up waits for its own run without a limit.
- Until an operation the restart interrupted is over, it keeps its turn (`owed`): a heavy run requested meanwhile for
  the same pull request is refused as if the interrupted one still went (`_check_alone`), so none takes its place while
  the platform starts it again. That refusal is retried, so an identical run still joins it.

While the volume of the slot homes is away this waits (`reconcile` answers None, HOT-25) and the daemon task asks again
every round; so does a run whose job list cannot be read while a fresh look does not find the volume in place or a look
found it away since the list was asked for (`WorkVms.volume_gone`): the run stays `running` with its VM.

A placed run (below) goes on as well when the device of its session restarts: the runner keeps the run's ticket at the
hub before the first ask (`_run_placed`), a runner that stops leaves the attempt alone, and the next one follows it by
the same ticket (`_go_on_placed`). A run whose record is gone ends `restart` and its attempt is cancelled; one it gives
up is cancelled and its ticket closed (`_give_up_placed`). The operation's next attempt places it again, unless its
command had started - that never runs twice (`source.STARTED`). When the hub places no more runs of this device, a run
it had named an attempt for may have started: it ends `vm_lost`, also one that ended `restart` first, and nothing starts
here (`_go_on_placed`). No attempt of an operation runs the command here after earlier runs of it that the hub had named
an attempt for, unless every one of them is proven never to have started it (`UNSTARTED`): the one that ended answers
with its result, else the hub decides or, where it places none, the operation ends `vm_lost` (`_earlier`). It goes on as
well when the device it runs on restarts: `reconcile` finds that device's attempts whose VM still runs
(`_placed_go_on`), and its target takes them up.

The end of the output is kept as well while a run goes (`_checkpoint`), so a run whose VM did not outlive the restart
still tells its last lines. That is written beside the polls, which never wait for it.

**Model access** (`model`, ADR-2970): only a placed run gets it (else `params_invalid`, nothing ran). Its models and
token limit go with the ticket to the hub, which refuses what the session's access does not cover, and are part of the
duplicate key; the target obtains the sealed grant (`agent_runner.runplace.modelaccess`) and the VM's helper opens it.

A runner that takes part in placed runs (`placed`, rule E-92, ADR-1774 gaps V2 and V3, ADR-1776) never obtains the
run's VM itself: the hub places it on the least loaded eligible device - this one included, by the same path - and the
exported workspace streams to that device sealed to its key, through the hub, which keeps no copy (`_run_placed`,
`agent_runner.runplace`). The row and the events stay here; the VM, the job and the tail are the target's, and its
result comes back sealed to this device. Without `placed` a run executes on the device of its session as before.

`summary` counts tests from the last summary line of the output tail the runner recognises (`summarize`: pytest,
vitest/jest, go test, cargo test, mocha, ESLint/ruff problems); the tail is at most `TAIL_CHARS` characters and every
pattern is linear, so untrusted output cannot slow the runner. The tail reaches only the session, with the operation's
answer: the `test.run` event carries no output and only the command's program name with its size, SHA-256 and line
count (`operations.contentfree.run_command`; the hub keeps no file contents, owner decision of 2026-12-12).

**Hard lifetime** (ADR-1849, `lifetime`): while the hub names `run_vm_lifetime` (the switch `run_vm_lifetime`: the bound
and its windows for finalization and teardown), it is read once per run before its VM is obtained - a value the runner
cannot read fails the operation `workvm_unavailable` (`decision_missing`) before any VM is used - and the VM lives at
most that long from its allocation (`WorkVms.allocated_at`, after the queue): the export into the VM, the vault items,
the job and its polls run as one task the host cancels at `Lifetime.work_until`; the job's limit is the requested one
(default 3600 s) or what is left of the life when that is shorter, and a run the life ended is `timed_out` with the
reason `lifetime`. The tail and the timeline take at most the hub's `finalize_seconds` (else the tail comes from the
host's mirror), the VM is deleted at once, and the result names `lifetime` (`limit_seconds`, `deadline_at`, `reached`,
`cleanup` `deleted` or `pending`); a deletion that did not go through is logged `runner.alert run_vm_cleanup_pending`
and repeated by the sweep. Without the field nothing of this applies.

**Result files** (ADR-2488, `resultfiles`): a run names files and folders of `/workspace` (`files`) and earlier runs of
its task (`files_from`), while the hub names the limits (`Deps.run_files`; none: `params_invalid`, unreadable:
`workvm_unavailable`, both before any VM is used). The files of the earlier runs are put into the exported workspace
(`_with_earlier`), so they are part of the duplicate key and reach a VM on every device alike. After the command - also
a red one, one the time limit or the lifetime ended - `conclude` takes the named files out of the VM before it goes
(`_gather`, within the lifetime's finalization, after the tail) and writes the run's archive; a cancelled run gives
none. The device of the session keeps the archive (`_hand_over`) before the run ends, and the result names `files`
(sizes, SHA-256, what is missing, why nothing was kept, until when) and `files_from` (which earlier runs were there). A
run whose VM's helper cannot pack files ends `error` (`start_failed`) unstarted, the sentence as its tail.

Memory (JOB-TIMELINE): before the VM goes, the memory timeline of the run's job - sampled inside the VM by the job
helper every 5 s from start to end, with its peak and OOM kills - goes to the hub under the run ID
(`jobmemory.remember`); a run whose VM gives no timeline ends as before.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import os
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from agent_runner import bulkio, failplace, sealfile, vm_size
from agent_runner.crypto.errors import CryptoError
from agent_runner.errors import RunnerError
from agent_runner.operations import contentfree, test_vm
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents.guest_features import (
    RUN_FILES,
    RUN_LIFETIME,
    current_guest,
    without_files,
    without_lifetime,
)
from agent_runner.vaultuse import vm as vault_vm
from agent_runner.workvm import (
    a38_command,
    jobmemory,
    jobs,
    lifetime,
    records,
    resources,
    resultfiles,
    runkeep,
    runremains,
    sync,
    test_rule,
)
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import (
    OLD_HELPER,
    PLATFORM_DEVICE,
    RUN_COMMAND_LIMIT,
    RUN_SCOPE,
    WORKSPACE,
    CallFailed,
    ExportTooLarge,
    Identity,
    WorkVms,
    export_workspace,
    requested_cpus,
)
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.resources import Choice

DEFAULT_TIMEOUT = 3600
POLL_SECONDS = 5.0
ANSWER_MARGIN = 25.0
"""How long a poll may take beyond its own wait before the runner counts it as unanswered and asks again."""
LOST_SECONDS = 900.0
"""A run ends `error` (`vm_lost`) only when its VM gave no answer at all for this long (HOT-45)."""
TAIL_CHARS = 8192
MIRROR_BYTES = 1024 * 1024
"""Output bytes one poll brings to the host mirror at most."""
SPOOL_KEEP = 256 * 1024 * 1024
FINAL_STATES = frozenset({"passed", "failed", "error", "timed_out", "cancelled"})
RESULT_OUTPUT = frozenset({"tail", "files", "files_from"})
"""The keys of a run's result that carry its output (the last lines it printed, the names and hashes of its result
files): never stored in `runner.test_run`
(`TestRuns._end`); `summary` holds counts only and `log` the size of the output and where it is kept."""
LIGHT_KINDS = frozenset({"lint", "format"})
"""The kinds of a light check, while its command names no test program."""
MEASUREMENT = re.compile(r"\bmeasure[\w-]*\.(?:py|js|mjs|ts|sh)\b")
"""The script of a single measurement of an endpoint or a page, light as a run of the kind `custom`. Every other
`custom` run is heavy: `scripts/due_tests.py run` or `make platform` start a suite and name no test program."""
NOWHERE = "nowhere"
"""`kept` of a log reference whose complete output nobody keeps (`log_reference`)."""
MODEL_NOT_STARTED = "The command of the test run did not start: its VM could not start it with its model access."
MODEL_UNPLACED = "model: only a test run the hub places gets model access, and this device's test runs are not placed."
RESTART = "restart"
"""The reason of a run a restart of the runner ended (`test_run_reason`)."""
RESTARTED = (
    "A restart of the platform's runner ended this test run before it had a result (reason restart); the platform"
    " starts it again by itself."
)
"""The sentence of an attempt of `test.run` whose run a restart ended (`TestRuns._resume`)."""
WORKSPACE_TOO_LARGE = (
    f"The workspace is larger than a test run accepts ({sync.MAX_BYTES // 1024**2} MiB, {sync.MAX_ENTRIES} entries);"
    " nothing ran. Remove files the run does not need, for example an old Git bundle, and request it again."
)
"""The sentence of a run whose workspace the guest does not export (`TestRuns.export`)."""
UNSTARTED = "unstarted"
"""The key of a row's result (never of an answer) that says that the command of a placed run is proven never to have
started, by the closed list of `agent_runner.runplace.source.Source.unstarted`. The reason alone proves nothing: a
target ends a run `start_failed` as well when its VM did not answer the start in time."""
OUTPUT_LOST = "[platform] The test run ended with this result, but its output could not be kept."
"""The tail of a result only the run's row still has (`TestRuns._earlier`)."""
SETTLED_SECONDS = 60.0
"""How long an attempt of a new run waits for the judgement of the runs before a restart (`TestRuns.settled`)."""
UNSETTLED = (
    "The platform's runner restarted and cannot look at the test runs from before yet, so it starts no new one. Nothing"
    " ran: request this run again in a few minutes."
)
"""The sentence of an attempt that waited `SETTLED_SECONDS` in vain."""
INTERRUPTED = (
    "A test run of this task on the same repository that a restart of the platform's runner interrupted goes first, and"
    " a pull request has at most one heavy test run at a time. Nothing ran: request this run again when that one has"
    " ended."
)
"""The sentence of a heavy run refused because of an operation in `TestRuns.owed`."""
CHECKPOINT_SECONDS = 30.0
"""How often a run whose output grows keeps the end of it on the disk (`TestRuns._checkpoint`)."""
KEEP_END_SECONDS = 10.0
"""How long the deletion of a run's VM waits for the end of the run to be on the disk (`TestRuns._keep_end`)."""
KEEP_END_LEAST = 2.0
"""What the rest of the finalization leaves that write before the VM's deletion must begin (`_finalize_until`)."""
ANEW = (
    "[platform] The workspace this run was requested on could not be kept on the device, so this run was given the"
    " session's workspace as it was at a later attempt."
)
"""The sentence of a run on another workspace than the one it was requested on (`TestRuns._workspace`). It does not say
that the command ran: the answer may be a run that only may have started (`runplace.source.MAY_HAVE_RUN`)."""
UNSURE = (
    "[platform] The runs of this operation did not all have the workspace it was requested on, and it is not known on"
    " which one its command ran, or whether it ran at all."
)
"""The sentence in place of `ANEW` where nothing says which run started the command, but a run is proven to have had
another workspace (`TestRuns._doubt`)."""
UNCHECKED = (
    "[platform] It could not be checked whether the runs of this operation had the workspace it was requested on, and"
    " it is not known whether its command ran."
)
"""The sentence in place of `UNSURE` where the requested workspace is unknown, so the one exported anew may well be the
same (`TestRuns._doubt`)."""
LOST_CHARS = 2048
"""Characters of a lost run's output the result of the run that replaced it always has room for (`_told`)."""


def new_run_id() -> str:
    return "tr-" + secrets.token_hex(6)


def log_reference(output_bytes: int, kept: str) -> dict[str, Any] | None:
    """The `log` of a result (`contracts/ops/objects.json#/$defs/log_ref`): the full length of the output and where the
    complete output is kept - `machine` (on the job's work VM or Mac while it lives) or `nowhere`. The hub stores no
    full log (ADR-080, addendum of 2026-12-12). None without output."""
    return None if output_bytes <= 0 else {"bytes": output_bytes, "kept": kept}


def second_heavy(run_id: str) -> str:
    """The sentence of a heavy run refused because the heavy run `run_id` of the same pull request still goes."""
    return (
        f"The heavy test run {run_id} of this task on the same repository still goes, and a pull request has at most"
        " one heavy test run at a time. Nothing ran: request this run again when that one has ended."
    )


# -- summary ---------------------------------------------------------------------------------------------------------

_COUNT = r"(\d{1,9})"
_PYTEST = re.compile(r"(\d{1,9}) (passed|failed|skipped|errors?|xfailed|xpassed|deselected|warnings?)\b")
_VITEST = re.compile(r"^\s*Tests\s{1,8}(.{1,400})$", re.MULTILINE)
_JEST = re.compile(r"^Tests:\s{1,8}(.{1,400})$", re.MULTILINE)
_WORDS = re.compile(r"(\d{1,9}) (passed|failed|skipped|todo|pending)\b")
_CARGO = re.compile(rf"^test result: \w+\. {_COUNT} passed; {_COUNT} failed; {_COUNT} ignored", re.MULTILINE)
_MOCHA_PASS = re.compile(rf"^\s*{_COUNT} passing\b", re.MULTILINE)
_MOCHA_FAIL = re.compile(rf"^\s*{_COUNT} failing\b", re.MULTILINE)
_MOCHA_PENDING = re.compile(rf"^\s*{_COUNT} pending\b", re.MULTILINE)
_GO = re.compile(r"^(?:--- (PASS|FAIL|SKIP):|(ok|FAIL)\s{1,8}\S{1,400})", re.MULTILINE)
_PROBLEMS = re.compile(rf"(?:✖ |^Found ){_COUNT} (?:problems?|errors?)\b", re.MULTILINE)
_PYTEST_LINE = re.compile(r"^=+ (.{1,600}) in [\d.]{1,12}s(?: \([^)]{0,40}\))? =+$", re.MULTILINE)


def _summary(passed: int | None, failed: int | None, skipped: int | None, errors: int | None) -> dict[str, int | None]:
    return {"passed": passed, "failed": failed, "skipped": skipped, "errors": errors}


def _last(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    found = None
    for found in pattern.finditer(text):  # noqa: B007 - the last match counts
        pass
    return found


def summarize(tail: str) -> dict[str, int | None] | None:  # noqa: PLR0911 - one return per recognised format
    """Counts from the last summary line of `tail` (module docstring); None when no format is recognised."""
    line = _last(_PYTEST_LINE, tail)
    if line is not None:
        counts: dict[str, int] = {}
        for number, word in _PYTEST.findall(line.group(1)):
            counts[word.rstrip("s") if word in ("errors", "warnings") else word] = int(number)
        if counts:
            return _summary(
                counts.get("passed", 0), counts.get("failed", 0), counts.get("skipped"), counts.get("error")
            )
    line = _last(_VITEST, tail) or _last(_JEST, tail)
    if line is not None:
        counts = {word: int(n) for n, word in _WORDS.findall(line.group(1))}
        if counts:
            skipped = counts.get("skipped", 0) + counts.get("todo", 0) + counts.get("pending", 0)
            return _summary(counts.get("passed", 0), counts.get("failed", 0), skipped or None, None)
    cargo = _last(_CARGO, tail)
    if cargo is not None:
        return _summary(int(cargo.group(1)), int(cargo.group(2)), int(cargo.group(3)), None)
    passing = _last(_MOCHA_PASS, tail)
    if passing is not None:
        failing, pending = _last(_MOCHA_FAIL, tail), _last(_MOCHA_PENDING, tail)
        return _summary(
            int(passing.group(1)),
            int(failing.group(1)) if failing else 0,
            int(pending.group(1)) if pending else None,
            None,
        )
    go = _GO.findall(tail)
    if go:
        passed = sum(1 for test, _package in go if test == "PASS")
        failed = sum(1 for test, package in go if test == "FAIL" or package == "FAIL")
        skipped = sum(1 for test, _package in go if test == "SKIP")
        return _summary(passed, failed, skipped or None, None)
    problems = _last(_PROBLEMS, tail)
    if problems is not None:
        return _summary(None, int(problems.group(1)), None, None)
    return None


# -- the host mirror of the output ------------------------------------------------------------------------------------


SPOOL_PIECE = 4 * 1024 * 1024
"""Output bytes the host mirror holds in memory before it writes them as one sealed piece file."""


@dataclass
class Spool:
    """The run's output mirrored on the host while it runs (HOT-45): the bytes from output offset `start` to `end`, at
    most about `keep` of the last ones (the front goes once twice as much is there). Bytes that do not continue at
    `end` are not taken (the answers come from the VM, which the session controls).

    The output is a result of the task, so it never reaches the disk in plaintext (ADR-776 section 2b): the newest bytes
    (at most `SPOOL_PIECE`) stay in memory, the older ones are piece files `<path>.<offset>` sealed with the task's key
    (`sealfile`, below the run's scratch directory). A sealed file cannot be appended to, so the mirror is a list of
    such pieces; the front goes a whole piece at a time."""

    path: Path
    keep: int
    start: int = 0
    end: int = 0
    stored: list[tuple[int, Path]] = field(default_factory=list)
    """The piece files in output order: the offset of each piece's first byte and its file."""
    tail: bytearray = field(default_factory=bytearray)
    """The bytes after the last piece file (from `end - len(tail)` to `end`)."""

    def add(self, start: int, body: bytes) -> None:
        if start != self.end or not body:
            return
        self.tail += body
        self.end += len(body)
        if len(self.tail) >= SPOOL_PIECE:
            first = self.end - len(self.tail)
            piece = self.path.with_name(f"{self.path.name}.{first}")
            sealfile.write_bytes(piece, bytes(self.tail))
            self.stored.append((first, piece))
            self.tail = bytearray()
        if self.end - self.start > 2 * self.keep:
            # whole pieces go while the rest still holds `keep` bytes; `start` never lies before `end - keep`
            while self.stored and self.end - (self.stored[0][0] + self._length(0)) >= self.keep:
                os.unlink(self.stored.pop(0)[1])
            self.start = self.end - self.keep

    def _length(self, index: int) -> int:
        following = self.stored[index + 1][0] if index + 1 < len(self.stored) else self.end - len(self.tail)
        return following - self.stored[index][0]

    def _plan(self, begin: int) -> list[tuple[Path, int]]:
        """The piece files that hold the mirror's bytes from output offset `begin` (at least `start`) on, each with the
        offset of the first of those bytes in it."""
        begin = max(begin, self.start)
        return [
            (piece, max(0, begin - first))
            for index, (first, piece) in enumerate(self.stored)
            if first + self._length(index) > begin
        ]

    def _tail(self, begin: int) -> bytes:
        """The bytes held in memory from output offset `begin` (at least `start`) on."""
        return bytes(self.tail[max(0, max(begin, self.start) - (self.end - len(self.tail))) :])

    def view(self, size: int) -> tuple[list[tuple[Path, int]], bytes]:
        """Where the last `size` bytes of the mirror are now (fewer when it holds fewer): the piece files to read
        (`_read_pieces`) and the bytes held in memory after them."""
        begin = self.end - size
        return self._plan(begin), self._tail(begin)

    def last(self, size: int) -> bytes:
        """The last `size` bytes of the mirror (fewer when it holds fewer)."""
        pieces, rest = self.view(size)
        return _read_pieces(pieces) + rest


def _read_piece(piece: Path, offset: int) -> bytes:
    """The bytes of a sealed piece file of the output mirror from `offset` on (at most `SPOOL_PIECE`)."""
    with sealfile.open_read(piece) as source:
        source.seek(offset)
        return source.read()


def _read_pieces(pieces: Sequence[tuple[Path, int]]) -> bytes:
    return b"".join(_read_piece(piece, offset) for piece, offset in pieces)


async def _tail_of(spool: Spool) -> str:
    """The end of the mirrored output, as it is now, as a result's `tail`. Its pieces are files: never read on the event
    loop; an end that lies in memory needs no step in the pool."""
    pieces, rest = spool.view(TAIL_CHARS * 4)
    return jobs.text((await bulkio.run(_read_pieces, pieces) if pieces else b"") + rest)[-TAIL_CHARS:]


# -- runs ------------------------------------------------------------------------------------------------------------


@dataclass
class Active:
    """A run of this daemon that has not ended (the join target of duplicates)."""

    run_id: str
    key: tuple[str, ...]
    session_id: str
    task_id: str
    org_id: str
    result: asyncio.Future[dict[str, Any]]
    cancel: str | None = None
    repositories: frozenset[str] | None = None
    """The repositories a heavy run names (empty: none, so any of them); None for a light check."""
    operations: list[str] = field(default_factory=list)
    """The operations of this device that wait for the run: its own and every one that joined it (`TestRuns.runs`).
    Empty for the run of another device, whose attempt the hub sees itself."""
    runs: bool = False
    """The command runs: in a VM of this device, or on the target of a placed run as the hub last said
    (`_follow_placed`)."""


@dataclass(frozen=True)
class Survivor:
    """A run whose job goes on in its VM although nobody follows it: the runner that started it stopped (module
    docstring, "After a restart"). `begun` is its kept record (`TestRuns._begin`, `_run_placed`)."""

    run: Run
    vm: WorkVm | None
    """None: a placed run, whose VM is its target's."""
    active: Active
    begun: Mapping[str, Any]


@dataclass(frozen=True)
class PlacedHere:
    """An attempt of another device's run whose job goes on in a VM of this device after a restart, or whose end was
    kept while that VM went; `begun` is its kept record (`runkeep.PLACED`)."""

    task_id: str
    vm: WorkVm
    begun: Mapping[str, Any]
    found: datetime
    """When this runner found it (`_placed_go_on`)."""
    gone: bool = False
    """Its VM was deleted because nobody took it up in time (`untaken_pass`)."""


@dataclass(frozen=True)
class Owed:
    """The turn of a heavy run whose operation a restart interrupted (`TestRuns.owed`)."""

    task_id: str
    repositories: frozenset[str]


@dataclass
class Store:
    """The run rows and events (injected; production in `service.py`)."""

    db: Any
    emit: Callable[[Identity, str, Mapping[str, Any]], Awaitable[None]]
    now: Callable[[], datetime]
    log: Callable[[str], None]


@dataclass
class TestRuns:
    workvms: WorkVms
    store: Store
    spool_keep: int = SPOOL_KEEP
    poll_seconds: float = POLL_SECONDS
    clock: Callable[[], float] = time.monotonic
    tick: Callable[[float], Awaitable[None]] = asyncio.sleep
    """How the lifetime's bound waits between two looks at `clock` (`lifetime.bounded`, ADR-1849)."""
    active: dict[str, Active] = field(default_factory=dict)
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    reconcile_held: bool = False
    """`reconcile` waits for the volume of the slot homes; logged once per absence."""
    cancel_placement: Callable[[str], Awaitable[None]] | None = None
    """Tells the hub to end an attempt of a run that ended in a restart (`reconcile`); None without placed runs."""
    close_ticket: Callable[[Mapping[str, Any]], Awaitable[None]] | None = None
    """Closes the ticket of a start (`runplace.source.start_of`) at the hub (`_give_up_placed`); None as above."""
    placed: Callable[[Any], Any] | None = None
    """The source of placed runs for a runner context (`agent_runner.runplace.wiring.source_for`), None where this
    runner does not take part in placed runs; it answers None while the device cannot (not enrolled, no keys)."""
    served: Callable[[Any], bool | None] | None = None
    """Whether the hub's newest desired state places this device's test runs (`agent_runner.runplace.wiring.served`);
    None: not asked (the placed path wherever `placed` builds a side)."""
    report: Callable[[str, str], Awaitable[None]] | None = None
    """Tells the hub whether the VM of an operation's run runs its command (`operations.test_vm`, ADR-4759); None:
    nobody is told."""

    files: resultfiles.Kept | None = None
    """The result files this device keeps (ADR-2488); None: no run takes any."""

    keep: runkeep.Folder | None = None
    """What this device keeps of the runs of open operations (`runkeep`); None: no run outlives a restart."""
    survivors: dict[str, Survivor] = field(default_factory=dict)
    """Per operation the run that goes on and that no executor follows yet."""
    placed_here: dict[str, PlacedHere] = field(default_factory=dict)
    """Per attempt the run of another device that goes on here and that the target did not take up yet."""
    carrying: set[str] = field(default_factory=set)
    """The attempts of other devices' runs whose job this runner started or took up."""
    placed_known: asyncio.Event = field(default_factory=asyncio.Event)
    """`reconcile` looked at every attempt of the runner before this one (`placed_here`)."""
    placed_news: asyncio.Event = field(default_factory=asyncio.Event)
    """`placed_here` has a new attempt, or `placed_known` is set: the target takes each up at once, since its lease goes
    on while the other attempts and the device's own runs are still judged."""
    looking: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    """Per attempt of the runner before this one the look at it that still goes on (`_placed_go_on`)."""
    forgetting: dict[str, asyncio.Task[bool]] = field(default_factory=dict)
    """Per attempt nobody can go on with the removal of its record (`_forget_aside`)."""
    removing: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    """Per attempt nobody took up in time the deletion of its VM (`untaken_pass`)."""
    undeleted: dict[str, str] = field(default_factory=dict)
    """Per attempt whose VM is still there the last unexpected failure of its deletion (`_delete_aside`)."""
    settled: asyncio.Event = field(default_factory=asyncio.Event)
    """`reconcile` judged every run of the runner before this one."""
    resumed: set[str] = field(default_factory=set)
    """The operations found `executing` at the start whose earlier run was looked for already (`_resume`)."""
    owed: dict[str, Owed] = field(default_factory=dict)
    """Per interrupted operation the turn it keeps until it is over (`_owe`), in the order they go."""
    unordered: dict[str, frozenset[str]] = field(default_factory=dict)
    """Per operation answered for runs of which nothing says which was the later one, nor which of them started the
    command, the IDs of those runs (`_earlier`)."""
    settled_seconds: float = SETTLED_SECONDS
    held: runremains.Held = field(default_factory=runremains.Held)
    """What the runs hold on this device now; everything else of a run is a remain (`remains_pass`)."""

    # -- executor ------------------------------------------------------------------------------------------------

    async def execute(self, ctx: OperationContext) -> dict[str, Any]:
        # sealed with the task's key (`sealfile`, ADR-776 section 2b)
        async with self.held.scratch_dir(self.workvms.deps.scratch, ctx.session.task_id) as scratch:
            try:
                result = await self._resume(ctx, scratch)
                if result is None:
                    result = await self._execute(ctx, scratch / "export.tar")
            except Exception as error:  # not a cancellation: a runner that stops leaves the operation to the next one
                if not self._goes_again(ctx, error):  # else its next attempt keeps the turn
                    self.owed.pop(ctx.operation.id, None)
                raise
        self.owed.pop(ctx.operation.id, None)
        lost = await self._kept(runkeep.LOST, ctx.session.task_id, ctx.operation.id)
        unproven = self.unordered.pop(ctx.operation.id, None)
        if unproven is not None:
            return _told(result, lost, note=await self._doubt(ctx, unproven), ordered=False)
        return _told(result, lost, note=ANEW if await self._ran_anew(ctx, result) else "")

    async def runs(self, active: Active, *, now: bool = True, seen: str | None = None) -> None:
        """The run's command runs in its VM `now`, or no longer: say so for every operation that waits for the run but
        `seen`, whose attempt the hub sees itself. One that joins meanwhile gets the word as it joins (`_execute`)."""
        active.runs = now
        for operation_id in tuple(active.operations):
            if operation_id != seen:
                await self._say(operation_id, test_vm.RUNNING if now else test_vm.WAITING)

    async def _say(self, operation_id: str, word: str) -> None:
        if self.report is not None:
            await self.report(operation_id, word)

    async def _doubt(self, ctx: OperationContext, unproven: frozenset[str]) -> str:
        """What the answer says of the workspaces of the `unproven` runs, any of which may have started the command,
        empty where nothing speaks against the requested one. It says of no run which one it had. `UNSURE` needs a
        proof: a digest that is not the requested one or, without that in the record, two different digests among all
        runs of the operation, since no time says which run was the first (the clock may have been set back). A record
        that says `anew` without the requested digest proves no difference: that state could not be read any more, and
        the one exported in its place may be the same (`UNCHECKED`). The record may be of a later attempt with no row;
        only one of an older runner, without the field `requested`, speaks for the runs on its own state alone."""
        snapshot = await self._kept(runkeep.SNAPSHOT, ctx.session.task_id, ctx.operation.id) or {}
        digests = await self._digests(ctx.operation.id)
        states = {digest for run_id, digest in digests.items() if run_id in unproven and digest}
        requested = snapshot.get("requested")
        if requested is not None:
            return UNSURE if states - {requested} else ""
        if len({digest for digest in digests.values() if digest}) > 1:
            return UNSURE
        speaks = "requested" in snapshot or snapshot.get("digest") in states
        return UNCHECKED if snapshot.get("anew") and speaks else ""

    async def _ran_anew(self, ctx: OperationContext, result: Mapping[str, Any]) -> bool:
        """Whether the run that answers the operation ran on another state than the requested one: its row's digest
        against the requested one, since the kept workspace may be the one of a later attempt that started no run, and
        its record may be gone or never have been written. The run may be the one of another operation, which this one
        joined. Without the requested digest in the record it is the one of the operation's first run; a record that
        says `anew` then speaks for the runs on its own state alone."""
        if self.keep is None:
            return False
        snapshot = await self._kept(runkeep.SNAPSHOT, ctx.session.task_id, ctx.operation.id) or {}
        async with self.store.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT digest FROM runner.test_run WHERE run_id = %s", (str(result.get("run_id")),)
            )
            row = await cursor.fetchone()
        anew, own = bool(snapshot.get("anew")), None if row is None else row[0]
        if own is None:
            return anew
        requested = snapshot.get("requested")
        if requested is None:
            requested = next(iter((await self._digests(ctx.operation.id)).values()), own)
            return bool(own != requested) or (anew and own == snapshot.get("digest"))
        return bool(own != requested)

    @staticmethod
    def _goes_again(ctx: OperationContext, error: Exception) -> bool:
        """Whether the pipeline attempts the operation again after `error` (`Pipeline._attempts`)."""
        from agent_runner.operations.pipeline import RETRY_AFTER_MAX_S  # noqa: PLC0415 - the pipeline runs executors

        if ctx.last or not isinstance(error, OperationFailed):
            return False
        return error.retryable and (error.retry_after or 0.0) <= RETRY_AFTER_MAX_S

    async def _kept(self, kind: str, task_id: str, operation_id: str) -> dict[str, Any] | None:
        return None if self.keep is None else await self.keep.get(kind, task_id, operation_id)

    async def _resume(self, ctx: OperationContext, scratch: Path) -> dict[str, Any] | None:
        """What a restart left of the operation (module docstring, "After a restart"): the result of its run that goes
        on or had ended, None when the operation runs as a new one. Without either the attempt fails retryable once, so
        the pipeline counts it and starts the next one; with no attempt left the lost run's result is the answer.

        Where runs outlive a restart (`keep`) a new operation waits for the judgement (`settled`) as well: until then
        a heavy run that goes on is not in `active`, and `_check_alone` would let a second one start next to it.
        That wait has a limit (`settled_seconds`): the volume of the slot homes may be away for long."""
        operation, task_id = ctx.operation, ctx.session.task_id
        if not ctx.resumed:
            if self.keep is not None:
                try:
                    await asyncio.wait_for(self.settled.wait(), self.settled_seconds)
                except TimeoutError:
                    raise OperationFailed("workvm_unavailable", retryable=True, message=UNSETTLED) from None
            self.owed.pop(operation.id, None)  # `executing` for this runner already when it looked: not interrupted
            return None
        if operation.id not in self.survivors:
            await self.settled.wait()
        survivor = self.survivors.pop(operation.id, None)
        if survivor is not None:
            self.resumed.add(operation.id)
            result = await self._continue(ctx, survivor, scratch)
            if result["reason"] != RESTART:
                return await self._for_guest(ctx.session, result)
        else:  # first the result of a run that ended, however often the end of the operation could not be stored
            ended = await self._kept(runkeep.RESULT, task_id, operation.id) or await self._earlier(ctx, asks_hub=True)
            if ended is not None:
                self.store.log(f"runner.testrun answered run_id={ended.get('run_id')} operation_id={operation.id}")
                return await self._for_guest(ctx.session, ended)
            if operation.id in self.resumed:
                return None
            self.resumed.add(operation.id)
        lost = await self._kept(runkeep.LOST, task_id, operation.id) if ctx.last else None
        if lost is not None:
            return await self._for_guest(ctx.session, lost)
        raise OperationFailed("workvm_unavailable", retryable=True, message=RESTARTED, cause=RESTART)

    async def export(self, env: Any, session: LocalSession, exported: Path) -> None:
        """The session's workspace as a run gets it (every file with its content and execute bit). One above the guest's
        limit ends the operation at once: the pipeline would only export the same files again."""
        try:
            await export_workspace(env, session, exported)
        except ExportTooLarge:
            raise OperationFailed("limit_exceeded", message=WORKSPACE_TOO_LARGE) from None
        except CallFailed as failed:
            raise OperationFailed("upstream_error", retryable=True, message=failed.message) from None

    async def _earlier(self, ctx: OperationContext, *, asks_hub: bool) -> dict[str, Any] | None:
        """The answer of an operation with earlier runs the hub had named an attempt for, None when its command may run.
        Every such run counts, whatever the times say: the clock of this device may have been set back between two.

        - One whose command is proven never to have started (`UNSTARTED`) holds nothing back.
        - When exactly one of the others ended with a result, that is the answer: the kept one, else the one of its row,
          which has no output (`OUTPUT_LOST`).
        - Else one of them may have started the command, whatever their reasons. With `asks_hub` the hub decides: it
          knows every start and gives none twice (`source.STARTED`). Without it the operation ends `vm_lost`, also when
          the hub had placed it again because that run never started: only the hub knows that. That answer names the
          resources and the times of the run's row (ADR-390 section 6) when it is the only one that may have started,
          never a field of a result, and it claims no order of the runs (`unordered`)."""
        from agent_runner.runplace.source import MAY_HAVE_RUN, VM_LOST  # noqa: PLC0415 - it imports this module

        operation_id = ctx.operation.id
        async with self.store.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT run_id, result, resources FROM runner.test_run"
                " WHERE operation_id = %s AND placement_id IS NOT NULL"
                " ORDER BY run_id",  # only so that the same run is named every time
                (operation_id,),
            )
            found = [(str(row[0]), row[1] or {}, row[2]) for row in await cursor.fetchall()]
        unproven = [run for run in found if run[1].get(UNSTARTED) is not True]
        if not unproven:
            return None
        kept = await self._kept(runkeep.RESULT, ctx.session.task_id, operation_id)
        answers: list[dict[str, Any]] = []
        for run_id, stored, _resources in unproven:
            if kept is not None and kept.get("run_id") == run_id:
                answers.append(kept)
            elif stored and stored.get("reason") not in (RESTART, "start_failed"):
                answers.append({**stored, "tail": MAY_HAVE_RUN if stored.get("reason") == VM_LOST else OUTPUT_LOST})
        if len(answers) == 1:
            if answers[0] is not kept:
                ended = answers[0].get("run_id")
                self.store.log(f"runner.testrun output_lost run_id={ended} operation_id={operation_id}")
            return answers[0]
        if asks_hub:
            return None
        run_id, stored, resources = unproven[0]
        self.unordered[operation_id] = frozenset(run[0] for run in unproven)
        self.store.log(f"runner.testrun may_have_run run_id={run_id} operation_id={operation_id}")
        alone = stored if len(unproven) == 1 else {}  # several: no row speaks for the operation
        times = {key: alone.get(key) or 0 for key in ("duration_ms", "ready_ms")}
        sized = {"resources": resources} if len(unproven) == 1 and resources is not None else {}
        empty: dict[str, Any] = {"exit_code": None, **times, "summary": None, "log": None}
        return {"run_id": run_id, "state": "error", **empty, "reason": VM_LOST, "tail": MAY_HAVE_RUN, **sized}

    async def _execute(self, ctx: OperationContext, exported: Path) -> dict[str, Any]:
        session, params = ctx.session, ctx.params
        requested = requested_cpus(params)  # a size name or invalid cores: `vm_size_invalid` before anything runs
        ask, policy = self._asked(params)
        source = self._source(ctx)
        earlier = await self._earlier(ctx, asks_hub=source is not None)
        if earlier is not None:
            return await self._for_guest(session, earlier)
        if ctx.attempt > 1 or ctx.resumed:  # the VM of the attempt before is gone: this one waits for another
            await self._say(ctx.operation.id, test_vm.WAITING)
        if source is None and params.get("model") is not None:  # only a placed run has the attempt a grant hangs on
            raise OperationFailed("params_invalid", message=MODEL_UNPLACED)
        if source is not None:
            # a placed run: the credit and a size some class offers; the target's class decides at the hub, never
            # this device's class, its cores limit or its image (rule E-92, ADR-1776)
            self.workvms.check_credit(session)
            vm_size.cpus(requested or vm_size.MIN_CPUS, None)
        else:
            # only a declaration may name the cores: they are known after the export, and `obtain` checks them again
            await self.workvms.check_start(session, cpus=requested or vm_size.MIN_CPUS, scope=RUN_SCOPE)
        # one export and registration per session at a time: two identical requests arriving together join
        async with self.locks.setdefault(session.id, asyncio.Lock()):
            digest, given = await self._workspace(ctx, exported)
            choice = await self._choice(exported, params, requested, placed=source is not None)
            key = _key(
                session.id,
                str(params["kind"]),
                str(params["command"]),
                str(params.get("cwd", WORKSPACE)),
                str(requested),
                str(params.get("timeout_seconds", DEFAULT_TIMEOUT)),
                digest,
                json.dumps(params.get("vault", []), sort_keys=True),
                *(() if ask is None and not given else (json.dumps([ask and ask.wire(), given], sort_keys=True),)),
                *(("model", json.dumps(params["model"], sort_keys=True)) if params.get("model") else ()),
            )
            joined = next((found for found in self.active.values() if found.key == key and not found.cancel), None)
            if joined is None:
                # no await from here to the registration: two runs of one task never both find none
                repositories = self._repositories(params)
                self._check_alone(session.task_id, ctx.operation.id, repositories)
                active = Active(
                    run_id=new_run_id(),
                    key=key,
                    session_id=session.id,
                    task_id=session.task_id,
                    org_id=session.org_id,
                    result=asyncio.get_running_loop().create_future(),
                    repositories=repositories,
                    operations=[ctx.operation.id],
                )
                self.active[active.run_id] = active
        if joined is not None:
            self.store.log(f"runner.testrun joined run_id={joined.run_id} operation_id={ctx.operation.id}")
            joined.operations.append(ctx.operation.id)
            if joined.runs:
                await self._say(ctx.operation.id, test_vm.RUNNING)
            shared = await asyncio.shield(joined.result)
            if shared.get("reason") == RESTART and not ctx.last:  # it went on after a restart and was lost after all
                raise OperationFailed("workvm_unavailable", retryable=True, message=RESTARTED, cause=RESTART)
            return shared
        try:
            files = Files(ask, policy, exported.parent, given)
            result = await self._run(ctx, active, exported, digest, choice, source=source, files=files)
            self.held.release(active.run_id)
        except BaseException as error:
            self.held.release(active.run_id, error)
            active.result.set_exception(error)
            active.result.exception()  # retrieved: a run nobody joined must not warn
            raise
        finally:
            if self.active.get(active.run_id) is active:  # not the entry of a run that goes on (`_attend`)
                del self.active[active.run_id]
        active.result.set_result(result)
        return result

    async def _workspace(self, ctx: OperationContext, exported: Path) -> tuple[str, list[dict[str, Any]] | None]:
        """The workspace the operation asked to test, with the files of the earlier runs it names, its digest and the
        result's `files_from`: as it was at the operation's first attempt, so a run that is started again never tests
        what the session changed since, nor other files of a run whose archive went meanwhile. A kept workspace that is
        gone, or whose digest is not the one of its record (`runkeep.SNAPSHOT`), is not that state: the session's is
        exported anew, and one that is not the requested state either is told in the result (`anew`, `ANEW`). Where the
        record is gone, the row of the operation's first run names the digest, and a kept workspace that lists the
        files of the earlier runs keeps them; one without that list (of a runner before the record) gets them now."""
        session, operation_id, runs = ctx.session, ctx.operation.id, ctx.params.get("files_from")
        record = await self._kept(runkeep.SNAPSHOT, session.task_id, operation_id)
        kept = self.keep is not None and await self.keep.take_workspace(session.task_id, operation_id, exported)
        digest, given = "", None
        if kept and self.keep is not None:
            try:
                digest = await _digest_of(exported, self.keep)
                if record is None and runs:
                    given = await self.keep.again(resultfiles.merged, exported, runs)
            except (OSError, RunnerError, CryptoError):
                digest, record = "", record or {}
            if record is not None and digest and record.get("digest") == digest:
                return digest, record.get("given")
            if record is not None:
                self.store.log(f"runner.testrun snapshot_mismatch operation_id={operation_id}")
                await bulkio.run(os.unlink, exported)
                kept = False
        known = record or {}
        requested = known.get("requested") or (None if known.get("anew") else known.get("digest"))
        if requested is None and not known.get("anew"):
            requested = next(iter((await self._digests(operation_id)).values()), None)
        if not kept:
            await self.export(ctx.env, session, exported)
        if given is None:
            given = await self._with_earlier(session, runs, exported)
            digest = await _digest_of(exported)
        # with no requested digest only a kept state that could not be used says that there was another one
        anew = record is not None if requested is None else requested != digest
        if anew:
            self.store.log(f"runner.testrun snapshot_anew operation_id={operation_id}")
        elif requested is None:  # the first attempt
            requested = digest
        if self.keep is not None:
            snapshot = {"digest": digest, "given": given, "anew": anew, "requested": requested}
            if await self.keep.put(runkeep.SNAPSHOT, session.task_id, operation_id, snapshot):
                await self.keep.keep_workspace(session.task_id, operation_id, exported)
        return digest, given

    async def _digests(self, operation_id: str) -> dict[str, str]:
        """Per run of the operation, the first one first, the digest of the workspace it began with."""
        async with self.store.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT run_id, digest FROM runner.test_run WHERE operation_id = %s ORDER BY started_at",
                (operation_id,),
            )
            return {run_id: digest for run_id, digest in await cursor.fetchall()}  # noqa: C416 - typed rows

    async def _begin(self, run: Run, job_id: str, seconds: int) -> None:
        """Keep what the next runner needs to go on with the run (`runkeep.BEGUN`, `runkeep.PLACED` for an attempt
        this device carries for another one), before its job starts: a runner that ends right after the start still
        leaves it. A run whose record could not be written ends with a restart (`Run.begun` stays None)."""
        if self.keep is None or run.draft is None:
            return
        started = self.store.now().isoformat()
        begun = {
            **run.draft,
            "run_id": run.run_id,
            "job_id": job_id,
            "job_started_at": started,
            "job_seconds": seconds,
        }
        kind, name = runkeep.BEGUN, run.operation_id
        if run.attempt is not None:
            kind, name = runkeep.PLACED, run.attempt
            self.carrying.add(run.attempt)  # before the record: `_placed_go_on` never takes it for one of before
        if await self.keep.put(kind, run.identity.task_id, name, begun):
            run.begun = begun

    def _survive(self, run: Run, vm: WorkVm | None, begun: Mapping[str, Any], cancel: str | None = None) -> None:
        """The run goes on without an executor until its operation is taken up again (`_continue`); a duplicate joins
        it meanwhile and a cancellation is remembered."""
        identity = run.identity
        active = Active(
            run_id=run.run_id,
            key=(str(begun.get("key")),),
            session_id=identity.session_id,
            task_id=identity.task_id,
            org_id=identity.org_id,
            result=asyncio.get_running_loop().create_future(),
            cancel=cancel,
            repositories=self._repositories({"command": run.command, "kind": run.kind, "cwd": run.cwd}),
            operations=[run.operation_id],
            runs=vm is not None,
        )
        self.active[run.run_id] = active
        self.survivors[run.operation_id] = Survivor(run, vm, active, begun)

    async def _attend(
        self,
        vm: WorkVm,
        run: Run,
        outcome: Outcome,
        active: Active,
        life: lifetime.Lifetime | None,
        *,
        work: Awaitable[None],
    ) -> None:
        """Follow the run's `work` to its end and finish the run: the VM goes on every path but one - this runner stops
        while the job goes on, whose record was kept (`_begin`): then VM, job and row stay for the next runner."""
        goes_on = False
        try:
            if life is None:
                await work
            else:  # the host ends setup and job by `work_until`, whatever the guest does (ADR-1849)
                done, _ = await lifetime.bounded(work, life.work_until, self.clock, self.tick)
                if not done:
                    self.store.log(f"runner.testrun lifetime_reached run_id={run.run_id} workvm_id={vm.id}")
                    if outcome.state is None:
                        outcome.end("timed_out", reason=lifetime.REASON)
                        outcome.unanswered = True  # the guest may be stuck: its timeline is not asked for
        except asyncio.CancelledError:
            if outcome.state is None and run.begun is not None:
                goes_on = True
                self._survive(run, vm, run.begun, active.cancel)
                self.store.log(f"runner.testrun left_running run_id={run.run_id} workvm_id={vm.id}")
                await _to_end(self._last_checkpoint(run, outcome))
            elif outcome.state is None:
                outcome.end("error", reason=RESTART)
            raise
        finally:
            if not goes_on:
                await _to_end(self._finish(vm, run, outcome, active, life))

    async def _continue(self, ctx: OperationContext, survivor: Survivor, scratch: Path) -> dict[str, Any]:
        """Go on with a run whose job outlived the restart: its whole output is mirrored again, and the time limit and
        the lifetime are the ones fixed when it began. A VM that lost the job by now ends the run as the restart does
        (`RESTART`), so the operation starts it again; so does a record this runner cannot read."""
        run, vm, active = survivor.run, survivor.vm, survivor.active
        try:
            if vm is None:
                await self._go_on_placed(ctx, survivor, scratch)
            else:
                self.held.vms[run.run_id] = vm.id  # no longer held as a survivor
                await self._go_on_here(survivor, vm, scratch)
                self.held.release(run.run_id)
        except BaseException as error:
            self.held.release(run.run_id, error)
            active.result.set_exception(error)
            active.result.exception()  # retrieved: a run nobody joined must not warn
            raise
        finally:
            if self.active.get(run.run_id) is active:
                del self.active[run.run_id]
        active.result.set_result(run.result)
        return run.result

    async def _go_on_here(self, survivor: Survivor, vm: WorkVm, scratch: Path) -> None:
        """`_continue` of a run whose job goes on in a VM of this device, or whose end or result was kept."""
        run, active = survivor.run, survivor.active
        if await self._had_result(run):
            await self.workvms.delete(vm, reason="run_ended")  # gone already, unless its deletion had failed
            return
        saved = await self._saved(run)
        try:
            taken = self._taken_up(run, survivor.begun, scratch)
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            self.store.log(f"runner.testrun record_unreadable run_id={run.run_id} error={type(error).__name__}")
            outcome = Outcome(saved=saved)
            with contextlib.suppress(WorkVmError):  # for the end of its output
                outcome.job_id = await self._job_of(vm, run)
            outcome.end("error", reason=RESTART)
            await _to_end(self._finish(vm, run, outcome, active))
            return
        taken.outcome.saved = saved
        if taken.outcome.ended is None:
            await self.runs(active)
        await self._attend(vm, run, taken.outcome, active, taken.life, work=self._go_on(vm, run, active, taken))

    async def _had_result(self, run: Run) -> bool:
        """Whether the runner before this one kept the run's result (`runkeep.RESULT`) without a word of it in the row:
        then it is the run's end, recorded now."""
        kept = await self._kept(runkeep.RESULT, run.identity.task_id, run.operation_id)
        if kept is None or kept.get("run_id") != run.run_id:
            return False
        run.result = kept
        await _to_end(self._end(run, str(kept["state"])))
        return True

    def _taken_up(self, run: Run, begun: Mapping[str, Any], scratch: Path) -> TakenUp:
        """What the kept record of the run says (`_begin`), put into `run`."""
        now, clock = self.store.now(), self.clock()
        started = datetime.fromisoformat(begun["job_started_at"])
        gone = max(0.0, (now - started).total_seconds())
        outcome = Outcome(
            job_id=str(begun["job_id"]),
            job_started_at=started,
            spool=Spool(scratch / "output", self.spool_keep),
            taken_up=True,
        )
        saved, ended = begun.get("saved"), begun.get("ended")  # `saved` only in the record of an attempt
        if saved is not None:
            outcome.saved = Saved(str(saved["tail"]), int(saved["output_bytes"]), int(saved["duration_ms"]))
        if ended is not None:
            outcome.end(str(ended["state"]), reason=ended["reason"], exit_code=ended["exit_code"])
            outcome.duration_ms, outcome.ended = int(ended["duration_ms"]), (str(ended["tail"]), ended["log"])
            outcome.files = bool(ended.get("files"))
            outcome.job_id = None  # its VM is asked for the files only (`_gather`), then it goes or is gone
        taken = TakenUp(outcome, _life_of(begun, now, clock), int(begun["job_seconds"]), int(gone))
        files, ready_ms = _files_of(begun, scratch), int(begun["ready_ms"])
        run.begun, run.files, run.ready_ms = dict(begun), files, ready_ms  # only a record that was read as a whole
        self.store.log(f"runner.testrun taken_up run_id={run.run_id} operation_id={run.operation_id} age_s={int(gone)}")
        return taken

    async def _go_on(self, vm: WorkVm, run: Run, active: Active, taken: TakenUp) -> None:
        outcome = taken.outcome
        await self._rest(vm, run, active, taken)
        # not one answer since the restart; an end the runner before this one kept stays as it is
        if outcome.ended is None and outcome.reason == "vm_lost" and outcome.duration_ms == 0:
            outcome.reason = RESTART

    async def _rest(self, vm: WorkVm, run: Run, active: Active, taken: TakenUp) -> None:
        """Follow the job of a run that goes on for the time it has left, also of a placed one
        (`agent_runner.runplace.target`), whose end may be known already."""
        outcome = taken.outcome
        if outcome.ended is not None:
            return
        await self._follow(
            vm,
            self.workvms.deps.shell_for(vm),
            str(outcome.job_id),
            run=run,
            active=active,
            outcome=outcome,
            timeout=max(0, taken.seconds - taken.gone),
        )
        self._limited(run, outcome, taken.seconds)

    @staticmethod
    def _limited(run: Run, outcome: Outcome, seconds: int) -> None:
        """A job whose limit `seconds` the VM's lifetime made shorter than the requested one names the lifetime."""
        if seconds < run.timeout and outcome.state == "timed_out" and outcome.reason is None:
            outcome.reason = lifetime.REASON

    def _repositories(self, params: Mapping[str, Any]) -> frozenset[str] | None:
        """The repositories a heavy run names in its command and `cwd` (empty: it names none); None for a light check
        or a single measurement: a kind of `LIGHT_KINDS`, or `custom` with a `MEASUREMENT`, whose command names no
        test program of the hub's rule (`test_rule`; a rule this device cannot read exempts nothing)."""
        command, kind = str(params["command"]), str(params["kind"])
        if kind in LIGHT_KINDS or (kind == "custom" and MEASUREMENT.search(command)):
            try:
                rule = self.workvms.deps.test_rule()
            except test_rule.RuleMissing:
                pass
            else:
                if rule is None or test_rule.program(command, rule) is None:
                    return None
        return a38_command.concerned(command, str(params.get("cwd", WORKSPACE)))

    def _check_alone(self, task_id: str, operation_id: str, repositories: frozenset[str] | None) -> None:
        """Refuse a heavy run while another heavy run of its pull request goes (module docstring, step 2), or while one
        a restart interrupted has the turn before it (`owed`)."""
        if repositories is None:
            return

        def same(found: Active | Owed) -> bool:
            named = found.repositories
            if found.task_id != task_id or named is None:
                return False
            return bool(repositories & named) or not repositories or not named

        for active in self.active.values():
            if same(active):
                self.store.log(f"runner.testrun second_heavy task_id={task_id} run_id={active.run_id}")
                raise OperationFailed("limit_exceeded", message=second_heavy(active.run_id))
        for owner, owed in self.owed.items():
            if owner == operation_id:  # those after it wait for this one
                return
            if same(owed):
                self.store.log(f"runner.testrun second_heavy task_id={task_id} operation_id={owner}")
                # retryable: an identical run joins the interrupted one once that goes again
                raise OperationFailed("limit_exceeded", retryable=True, message=INTERRUPTED)

    async def _owe(self) -> None:
        """The heavy runs whose operations a restart interrupted keep their turn (`owed`): first those that had a run,
        since no other one could go beside it, then the older ones."""
        async with self.store.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT o.id::text, o.task_id::text, COALESCE(o.checked -> 'params', o.params)"
                " FROM runner.operation AS o WHERE o.type = 'test.run' AND o.state = 'executing'"
                " ORDER BY EXISTS (SELECT 1 FROM runner.test_run AS r WHERE r.operation_id = o.id) DESC,"
                " o.created_at, o.id"
            )
            rows = await cursor.fetchall()
        for operation_id, task_id, params in rows:
            repositories = self._repositories(params)
            if repositories is not None:
                self.owed[operation_id] = Owed(task_id, repositories)

    def _asked(self, params: Mapping[str, Any]) -> tuple[resultfiles.Ask | None, resultfiles.Policy | None]:
        """The result files the run names with the hub's limits (ADR-2488), checked before any VM is used;
        `(None, None)` for a run that names neither `files` nor `files_from`."""
        if not params.get("files") and not params.get("files_from"):
            return None, None
        try:
            policy = None if self.files is None else self.files.policy()
        except resultfiles.PolicyMissing as missing:  # never limits of the device's own (rule E-76)
            self.store.log(
                f"runner.testrun decision_missing field={resultfiles.FIELD} cause={json.dumps(str(missing))}"
            )
            message = resultfiles.MISSING
            raise OperationFailed("workvm_unavailable", message=message, cause="decision_missing") from None
        if policy is None:
            raise OperationFailed("params_invalid", message=resultfiles.NOT_OFFERED)
        try:
            paths = resultfiles.clean(params.get("files") or [])
        except ValueError as wrong:
            message = (
                f"files: {json.dumps(str(wrong))} is no path inside /workspace (relative, without empty, . or .."
                " segments and .git)."
            )
            raise OperationFailed("params_invalid", message=message) from None
        return (resultfiles.Ask(paths, policy.max_files, policy.max_bytes) if paths else None), policy

    async def _with_earlier(
        self, session: LocalSession, runs: Sequence[str] | None, exported: Path
    ) -> list[dict[str, Any]] | None:
        """Put the files of the earlier `runs` of the session's task into the exported workspace
        (`resultfiles.merge`); the result's `files_from`, None for a run that names none."""
        if not runs:
            return None
        assert self.files is not None  # `_asked`
        found = [
            (run_id, await self.files.take(session.task_id, run_id, exported.with_name(f"{run_id}.tar")))
            for run_id in runs
        ]
        merged = exported.with_name("merged.tar")
        try:
            given = await bulkio.run(resultfiles.merge, exported, found, merged)
        except RunnerError as error:
            if error.code != sync.TOO_LARGE:
                raise
            size = sync.MAX_BYTES // 1024**2
            message = f"The workspace with the files of files_from is larger than {size} MiB; nothing ran."
            raise OperationFailed("limit_exceeded", message=message) from None
        await bulkio.run(os.replace, merged, exported)
        for _run_id, archive in found:
            if archive is not None:
                await bulkio.run(os.unlink, archive)
        return given

    def _source(self, ctx: OperationContext) -> Any:
        """The session's side of a placed run, None for the built path: where this runner does not take part (`placed`
        None), or where the hub's newest desired state says it places none of this device's runs (`served` False: a hub
        without placed runs, which sends no `run_placements`, `agent_runner.runplace.reconcile`). Where the hub places
        them, or its word is not known yet since the daemon started, and the side cannot be built now (no desired state
        yet, no hub client, not enrolled, no identity), the run fails retryable and nothing starts locally: there is no
        local fallback (rule E-92)."""
        if self.placed is None:
            return None
        word = None if self.served is None else self.served(ctx.context)
        if word is False:
            return None
        source = self.placed(ctx.context) if word is not None or self.served is None else None
        if source is None:
            raise OperationFailed(
                "workvm_unavailable",
                retryable=True,
                retry_after=60,
                message="This device cannot take part in placed test runs right now (no hub connection or identity);"
                " no test run starts on it outside the hub's placement.",
            )
        return source

    async def _choice(
        self, exported: Path, params: Mapping[str, Any], requested: int | None, *, placed: bool = False
    ) -> Choice:
        """The cores of the run (ADR-390): the `requested` cores and what the resource declaration of the command's
        script in the exported workspace needs, the larger of both (`enlarged` when the request named fewer); neither:
        the default size the hub names (`WorkVms.default_cpus`, 1 core, KONZEPT E-84 point 2, `vm_size_invalid` while
        the hub names none), an invalid declaration `params_invalid` (`vm_size_invalid` for cores or RAM that are no
        package), more cores than the device gives `limit_exceeded`."""

        async def read(paths: Sequence[str]) -> Mapping[str, bytes]:
            wanted = [path for path in paths if sync.valid_path(path)]
            return await bulkio.run(sync.read_files, exported, wanted, resources.READ_LIMIT)

        try:
            need = await resources.declared(str(params["command"]), str(params.get("cwd", WORKSPACE)), read)
        except resources.DeclarationError as error:
            text = str(error)
            if error.code == vm_size.CODE:  # a test VM: the sentence of the class table, not the one of a work VM
                text = f"{vm_size.message(error.detail)} Resource declaration {error.path}:{error.line}."
            raise OperationFailed(error.code, message=resources.printable(text)) from None
        # the one-run test VM is sized as its scope `run`, set here by this executor, never by a caller: it takes the
        # sizes of the class table, since the hub's cap of the work VMs names no such scope (ADR-1836; ADR-2054 as
        # corrected on 2026-12-24); a placed run by every class's table (`any_class`, ADR-1776)
        choice = self.workvms.size_for(need, requested, scope=RUN_SCOPE, any_class=placed)
        if choice is None:  # no size named: the hub's default (a named number of cores always gives a choice)
            return cast(
                Choice, self.workvms.size_for(None, self.workvms.default_cpus(), scope=RUN_SCOPE, any_class=placed)
            )
        return choice

    async def _run(
        self,
        ctx: OperationContext,
        active: Active,
        exported: Path,
        digest: str,
        choice: Choice,
        *,
        source: Any,
        files: Files,
    ) -> dict[str, Any]:
        session, params = ctx.session, ctx.params
        cpus = choice.cpus
        vault: Sequence[Mapping[str, Any]] = params.get("vault") or []
        if vault:
            await self._vault_precheck(ctx, vault)
        if source is not None:  # rule E-92, ADR-1776: the hub places the run's VM by itself, also on this device
            # the VM's lifetime (ADR-1849) is the target's, which holds the VM (`agent_runner.runplace.target`)
            return await self._run_placed(ctx, active, digest, choice, source=source, exported=exported, files=files)
        try:  # read once per run: a later switch never moves its deadline (ADR-1849)
            policy = self.workvms.run_lifetime()
        except lifetime.PolicyMissing:  # never a bound of the device's own (rule E-76): nothing ran
            raise OperationFailed("workvm_unavailable", message=lifetime.MISSING, cause="decision_missing") from None
        begun = self.clock()
        vm = await self.held.obtain(
            active.run_id,
            self.workvms,
            self.store.now(),
            session,
            cpus=cpus,
            triggered_by=ctx.operation.actor_id,
            credentials=lambda: bool(vault),
        )
        got = self.clock()
        ready_ms = int((got - begun) * 1000)
        life = lifetime.lifetime_for(policy, self.workvms.allocated_at(vm.id), now=got, wall=self.store.now())
        self.store.log(
            f"runner.testrun sized run_id={active.run_id} cpus={cpus} reason={choice.reason}"
            f" declared={json.dumps(None if choice.need is None else choice.need.text())}"
        )
        run = Run(
            run_id=active.run_id,
            operation_id=ctx.operation.id,
            identity=Identity(session.org_id, session.wg_id, session.task_id, session.id),
            kind=str(params["kind"]),
            command=str(params["command"]),
            cwd=str(params.get("cwd", WORKSPACE)),
            cpus=cpus,
            timeout=int(params.get("timeout_seconds", DEFAULT_TIMEOUT)),
            started_at=self.store.now(),
            ready_ms=ready_ms,
            resources=choice.body(),
            files=files,
            draft=_draft(active.key, ready_ms, life, files),
        )
        outcome = Outcome(spool=Spool(exported.parent / "output", self.spool_keep))

        async def work() -> None:
            await self._insert(run, vm, digest)
            await self._event(run, "running")
            await self._execute_job(
                vm,
                session,
                run=run,
                active=active,
                exported=exported,
                outcome=outcome,
                vault=Items(ctx.context, vault),
                life=life,
            )

        self.store.log(f"runner.testrun ready run_id={active.run_id} ready_ms={ready_ms} workvm_id={vm.id}")
        # from here on the VM goes on every path but one
        await self._attend(vm, run, outcome, active, life, work=work())
        return await self._for_guest(session, run.result)

    async def _for_guest(self, session: LocalSession, result: dict[str, Any]) -> dict[str, Any]:
        """The result as the session's guest knows it: a guest before `RUN_LIFETIME` gets no `lifetime` and the reason
        null for `lifetime` (its contracts know neither, ADR-1849), one before `RUN_FILES` no `files` and `files_from`
        (ADR-2488); the row and the event keep the lifetime. The same older form
        (`guest_features.without_lifetime`) reaches the stored result through `answer_for` for every other reader. A
        placed run's result comes from its target, whose lifetime it names (`_run_placed`)."""
        known: dict[str, Any] = result
        if ("files" in result or "files_from" in result) and not await current_guest(
            self.workvms.deps.db, session.vm_id, RUN_FILES
        ):
            known = without_files({"result": result})["result"]
        if "lifetime" not in known and known.get("reason") != lifetime.REASON:
            return known
        if await current_guest(self.workvms.deps.db, session.vm_id, RUN_LIFETIME):
            return known
        older: dict[str, Any] = without_lifetime({"result": known})["result"]
        return older

    async def _run_placed(
        self,
        ctx: OperationContext,
        active: Active,
        digest: str,
        choice: Choice,
        *,
        source: Any,
        exported: Path,
        files: Files,
    ) -> dict[str, Any]:
        """A run whose VM the hub places (`agent_runner.runplace.source`): the row and the events stay on the session's
        device as for a run on it, the VM and the job are the target's; the result is the target's, sealed to this
        device."""
        from agent_runner.runplace.source import new_ticket  # noqa: PLC0415 - the placed path imports this module

        session, params = ctx.session, ctx.params
        run = Run(
            run_id=active.run_id,
            operation_id=ctx.operation.id,
            identity=Identity(session.org_id, session.wg_id, session.task_id, session.id),
            kind=str(params["kind"]),
            command=str(params["command"]),
            cwd=str(params.get("cwd", WORKSPACE)),
            cpus=choice.cpus,
            timeout=int(params.get("timeout_seconds", DEFAULT_TIMEOUT)),
            started_at=self.store.now(),
            ready_ms=0,
            resources=choice.body(),
            files=files,
        )
        begun = {
            **_draft(active.key, 0, None, files),
            "run_id": run.run_id,
            "ticket": new_ticket(),
            "digest": digest,
            "declared": _declared(choice),
        }
        # before the first ask: a runner that ends right after it still leaves the ticket
        if self.keep is not None and await self.keep.put(runkeep.BEGUN, run.identity.task_id, run.operation_id, begun):
            run.begun = begun
        await self._insert(run, None, digest)
        await self._event(run, "running")
        await self._follow_placed(ctx, run, active, begun, source=source, exported=exported)
        return await self._for_guest(session, run.result)

    async def _follow_placed(
        self,
        ctx: OperationContext,
        run: Run,
        active: Active,
        begun: Mapping[str, Any],
        *,
        source: Any,
        exported: Path,
    ) -> None:
        """Follow the placed `run` to its end by its ticket at the hub (`begun`, its record) and record its result. A
        runner that stops meanwhile leaves the attempt and the row for the next one when the record was kept."""
        from agent_runner.runplace.source import Order  # noqa: PLC0415 - the placed path imports this module

        order = Order(
            session_id=run.identity.session_id,
            task_id=run.identity.task_id,
            operation_id=run.operation_id,
            cpus=run.cpus,
            kind=run.kind,
            command=run.command,
            cwd=run.cwd,
            timeout_seconds=run.timeout,
            digest=str(begun["digest"]),
            vault=list(ctx.params.get("vault") or []),
            org_id=run.identity.org_id,
            declared=begun["declared"],
            files=None if run.files.ask is None else run.files.ask.wire(),
            files_to=run.files.archive,
            model=ctx.params.get("model"),
        )
        recorded: list[str] = []

        async def attempt(run_id: str, placement: str) -> None:
            """The attempt the hub placed the run on, kept with the run's row (`_cancel_placement`)."""
            run.placement = placement
            async with self.store.db.connection() as conn:
                await conn.execute(
                    "UPDATE runner.test_run SET placement_id = %s WHERE run_id = %s", (placement, run_id)
                )

        async def runs(now: bool) -> None:
            """The hub sees the attempt of the run's own operation, and nothing of an operation that joined the run:
            that one gets the word here, with each change."""
            if active.runs != now:
                await self.runs(active, now=now, seen=run.operation_id)

        source.placed, source.runs, source.wait_said = attempt, runs, self.workvms.deps.wait_said

        async def record(result: Mapping[str, Any]) -> None:
            """The target's result, recorded durably on this device before the target may drop its copy (`T`); to its
            end also when this runner stops, since no later one writes the final event of a row that has ended."""
            await _to_end(store(result))

        async def store(result: Mapping[str, Any]) -> None:
            run.result = {**result, "run_id": run.run_id, "resources": result.get("resources") or run.resources}
            run.result["reason"] = _result_reason(run.result.get("reason"))
            await self._hand_over(run)  # before `T`: the target drops its copy of the files as well
            await self._end(run, str(run.result["state"]))
            recorded.append(str(run.result["state"]))

        try:
            result = await source.run(
                run.run_id,
                order,
                exported,
                stopped=lambda: self._stop_reason(active),
                record=record,
                ticket=str(begun["ticket"]),
                goes_on=run.begun is not None,
                begun=run.placement is not None,
            )
        except BaseException as error:
            stopped = isinstance(error, asyncio.CancelledError)
            if stopped and run.begun is not None and not recorded:
                self._survive(run, None, run.begun, active.cancel)
                self.store.log(f"runner.testrun left_running run_id={run.run_id} placed=true")
            elif not recorded:
                run.unstarted = source.unstarted
                await _to_end(self._end_placed(run, RESTART if stopped else "start_failed", answer=stopped))
            raise
        if not recorded:  # ended without a result of its target: cancelled, lost, transfer or result lost
            await record(result)
        self.store.log(f"runner.testrun ended run_id={run.run_id} state={recorded[0]} placed=true")

    async def _end_placed(self, run: Run, reason: str, *, state: str = "error", answer: bool = True) -> None:
        """End a placed run without a result of a target."""
        from agent_runner.runplace.source import MAY_HAVE_RUN, VM_LOST  # noqa: PLC0415 - it imports this module

        run.result = {
            "run_id": run.run_id,
            "state": state,
            "exit_code": None,
            "duration_ms": 0,
            "ready_ms": 0,
            "summary": None,
            "log": None,
            "tail": MAY_HAVE_RUN if reason == VM_LOST else "",
            "reason": _result_reason(reason),
            "resources": run.resources,
        }
        await self._end(run, state, answer=answer)

    async def _go_on_placed(self, ctx: OperationContext, survivor: Survivor, scratch: Path) -> None:
        """Go on with a placed run of the runner before this one: its attempt at the hub is followed by the kept
        ticket, whatever became of it meanwhile. A record this runner cannot read, or a hub that places none of this
        device's runs any more, ends the run as the restart does (`RESTART`), and the attempt with it. Such a hub had
        named an attempt already: its command may have started, so the run ends `vm_lost` and is not started again. A
        result the runner before this one kept without a word of it in the row is the run's end."""
        from agent_runner.runplace.source import VM_LOST  # noqa: PLC0415 - the placed path imports this module

        run, active, begun = survivor.run, survivor.active, survivor.begun
        if await self._had_result(run):
            return
        try:
            files = _placed_files_of(begun, scratch)
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            self.store.log(f"runner.testrun record_unreadable run_id={run.run_id} error={type(error).__name__}")
            await _to_end(self._give_up_placed(run, begun, RESTART))
            return
        run.begun, run.files = dict(begun), files
        while True:  # the hub client and the desired state come only after the daemon's start
            stop = self._stop_reason(active)
            if stop is not None:
                await _to_end(self._give_up_placed(run, begun, stop, state="cancelled"))
                return
            try:
                source = self._source(ctx)
                break
            except OperationFailed:
                await self.workvms.deps.sleep(self.poll_seconds)
        if source is None:
            await _to_end(self._give_up_placed(run, begun, RESTART if run.placement is None else VM_LOST))
            return
        exported = scratch / "export.tar"
        assert self.keep is not None  # the run's record came from it
        # without the workspace the run was requested on only one whose workspace still has to be sent ends
        # (`source.GONE`); the result of every other one is taken
        kept = await self.keep.take_workspace(run.identity.task_id, run.operation_id, exported)
        if kept and not await _has_digest(exported, begun["digest"], self.keep):
            self.store.log(f"runner.testrun snapshot_mismatch operation_id={run.operation_id}")
            await bulkio.run(os.unlink, exported)
        self.store.log(f"runner.testrun taken_up run_id={run.run_id} operation_id={run.operation_id} placed=true")
        await self._follow_placed(ctx, run, active, begun, source=source, exported=exported)

    async def _give_up_placed(self, run: Run, begun: Mapping[str, Any], reason: str, *, state: str = "error") -> None:
        """End a placed run nobody follows any more, its attempt at the hub and its ticket (`begun`, its record). The
        hub may have placed it since the last answer, so only the close reaches an attempt this device never heard of;
        like the one of a source it is a single try (`Source._leave`)."""
        from agent_runner.runplace.source import start_of  # noqa: PLC0415 - the placed path imports this module

        if run.placement is not None and self.cancel_placement is not None:
            await self._cancel_placement(run.run_id, run.placement)
        if self.close_ticket is not None:
            identity, declared = run.identity, begun.get("declared")
            start = start_of(identity.session_id, run.operation_id, str(begun["ticket"]), run.cpus, declared)
            try:
                await self.close_ticket(start)
            except Exception as error:
                self.store.log(f"runner.testrun ticket_close_failed run_id={run.run_id} error={type(error).__name__}")
        await self._end_placed(run, reason, state=state)

    async def _vault_precheck(self, ctx: OperationContext, entries: Sequence[Mapping[str, Any]]) -> None:
        """The vault items of the run (ADR-904 stage S1c), checked before any VM is used and asked from the hub without
        opening any (`vault_vm.precheck`): a refusal fails the operation with its reason and nothing runs. The items
        are opened only right before the job starts (`_open_vault`), so the hub decides again then."""
        try:
            vault_vm.check(entries, [])
            await vault_vm.precheck(ctx.context, ctx.session.id, entries, vault_vm.TEST_ENV)
        except CheckFailed as refused:
            retryable = refused.code == "hub_unreachable"
            raise OperationFailed(refused.code, retryable=retryable, message=refused.message) from None

    def _device_may_read(self, vm: WorkVm, run: Run, outcome: Outcome) -> bool:
        """Whether the VM's device may read a vault item (`WorkVms.credentials_allowed`); else the run ends unstarted,
        `vault_refused`, with the sentence as its tail."""
        if self.workvms.credentials_allowed(vm):
            return True
        self.store.log(f"runner.testrun vault_refused run_id={run.run_id} error=platform_device")
        outcome.end("error", reason="vault_refused")
        outcome.note = PLATFORM_DEVICE
        return False

    async def _open_vault(
        self, vm: WorkVm, session: LocalSession, run: Run, outcome: Outcome, vault: Items
    ) -> list[vault_vm.Placed] | None:
        """The items of the run, opened in its VM's turn (module docstring step 1): the VM's device may read them
        (`_device_may_read`, before the hub is asked, as before the workspace was sent), the helper must place them
        (`vault_helper`, `manager.OLD_HELPER`), and the hub decides each use again now (`vault_refused` with its
        reason: a revocation, the end of the release or a further writer during the queue wait is honoured). None:
        the run ends unstarted with the reason and the sentence as its tail."""
        if not self._device_may_read(vm, run, outcome):
            return None
        shell = self.workvms.deps.shell_for(vm)
        found = jobs.helper_version(await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64))
        if found is None or found < jobs.VAULT_HELPER:
            self.store.log(f"runner.testrun vault_old_helper run_id={run.run_id}")
            outcome.end("error", reason="vault_helper")
            outcome.note = OLD_HELPER
            return None
        try:
            return await vault_vm.place(vault.context, session.id, vault.entries, vault_vm.TEST_ENV)
        except CheckFailed as refused:
            self.store.log(f"runner.testrun vault_refused run_id={run.run_id} error={refused.code}")
            outcome.end("error", reason="vault_refused")
            outcome.note = str(refused.message)
            return None

    async def _packs_files(self, shell: jobs.Shell, run: Run, outcome: Outcome) -> bool:
        """Whether the helper of the run's VM can pack result files (ADR-2488); else the run ends unstarted, before the
        command spends its time for files nobody could take."""
        found = jobs.helper_version(await shell(jobs.version_argv(), stdin=None, timeout=10.0, limit=64))
        if found is not None and found >= jobs.COLLECT_HELPER:
            return True
        self.store.log(f"runner.testrun files_old_helper run_id={run.run_id}")
        outcome.end("error", reason="start_failed")
        outcome.note = resultfiles.OLD_HELPER
        return False

    async def _send_workspace(
        self, vm: WorkVm, session: LocalSession, run: Run, outcome: Outcome, *, exported: Path, items: bool
    ) -> bool:
        """The exported workspace mirrored into the run's VM; else the run ends unstarted. A run that names vault items
        (`items`) sends nothing to a device that may not read them (`_device_may_read`)."""
        if items and not self._device_may_read(vm, run, outcome):
            return False
        try:
            if items:  # `obtain` left the volume closed when the device was not proven an own one by then
                await self.workvms.volume_ready(vm, session.task_id)
            await self.workvms.push_export(vm, session, ".", exported)
        except (WorkVmError, CallFailed):
            outcome.end("error", reason="transfer_failed")
            return False
        return True

    async def _execute_job(
        self,
        vm: WorkVm,
        session: LocalSession,
        *,
        run: Run,
        active: Active,
        exported: Path,
        outcome: Outcome,
        vault: Items | None = None,
        life: lifetime.Lifetime | None = None,
        relay: Mapping[str, str] | str | None = None,
    ) -> None:
        """`relay`: the sealed grant of the run's model access for its VM, or the sentence why there is none, with which
        the run ends unstarted (ADR-2970, `agent_runner.runplace.modelaccess`)."""
        if isinstance(relay, str):
            self.store.log(f"runner.testrun model_access_missing run_id={run.run_id}")
            outcome.end("error", reason="start_failed")
            outcome.note = relay
            return
        items = vault is not None and bool(vault.entries)
        if not await self._send_workspace(vm, session, run, outcome, exported=exported, items=items):
            return
        shell = self.workvms.deps.shell_for(vm)
        if run.files.ask is not None and not await self._packs_files(shell, run, outcome):
            return
        placed: list[vault_vm.Placed] = []
        if vault is not None and vault.entries:  # opened now, in the VM's turn (ADR-904 stage S1c)
            opened = await self._open_vault(vm, session, run, outcome, vault)
            if opened is None:
                return
            placed = opened
        # the job's limit: the requested one, shorter when the VM's lifetime leaves less (ADR-1849)
        timeout = run.timeout if life is None else life.job_seconds(run.timeout, self.clock())
        if timeout < 1:  # setup used up the VM's life: the job does not start
            placed.clear()
            outcome.end("timed_out", reason=lifetime.REASON)
            return
        spec = jobs.start_input(run.command, [], None, [item.spec() for item in placed], relay=relay)
        placed.clear()
        job_id = jobs.new_job_id()
        await self._begin(run, job_id, timeout)
        started = await shell(jobs.start_argv(job_id, run.cwd, timeout), stdin=spec, timeout=30.0, limit=4096)
        if started.returncode != 0:
            outcome.end("error", reason="start_failed")
            outcome.note = "" if relay is None else MODEL_NOT_STARTED
            return
        outcome.job_id, outcome.job_started_at = job_id, self.store.now()
        await self.runs(active)
        await self._follow(vm, shell, job_id, run=run, active=active, outcome=outcome, timeout=timeout)
        self._limited(run, outcome, timeout)

    async def _follow(
        self,
        vm: WorkVm,
        shell: jobs.Shell,
        job_id: str,
        *,
        run: Run,
        active: Active,
        outcome: Outcome,
        timeout: int | None = None,
    ) -> None:
        """Poll the job until it ends, mirroring its output to the host (module docstring step 4, HOT-45); `timeout`
        is its limit (the run's, or shorter by the VM's lifetime)."""
        spool = outcome.spool
        assert spool is not None
        deadline = self.clock() + (run.timeout if timeout is None else timeout)
        heard = self.clock()
        ended: jobs.Piece | None = None
        while True:
            asked = self.clock()
            try:
                piece = await self._poll(shell, job_id, spool.end)
            except WorkVmError as error:
                if ended is not None:  # the job's end is known; only the rest of its output did not come over
                    _final(outcome, ended)
                    return
                silent = self.clock() - heard
                late = self.clock() >= deadline
                if await self._unanswered(vm, run, active, outcome, error=error, silent=silent, late=late):
                    return
                await self.workvms.deps.sleep(self.poll_seconds)
                continue
            heard = self.clock()
            self.workvms.heard(vm)
            spool.add(piece.start, piece.body)
            outcome.output_bytes, outcome.duration_ms = piece.output_bytes, piece.duration_ms
            if piece.state != "running":
                if piece.body and spool.end < piece.output_bytes:
                    ended = piece  # the job ended: mirror the rest of its output first
                    continue
                _final(outcome, piece)
                return
            if outcome.saving is None or outcome.saving.done():  # beside the polls, whatever the write takes
                outcome.saving = asyncio.ensure_future(self._checkpoint(run, outcome))
            if await self._stopped(shell, job_id, active, outcome, self.clock() >= deadline):
                return
            await self._pace(asked, piece)

    async def _checkpoint(self, run: Run, outcome: Outcome, *, stopping: bool = False) -> None:
        """Keep the end of the run's output (`runkeep.TAIL`; of an attempt in its record, `runkeep.PLACED`): the mirror
        goes with this process and the VM may not outlive the restart, and the operation is told what the lost run
        printed last. Only of a run that goes on over a restart (`Run.begun`), when there is more output than kept, at
        most every `CHECKPOINT_SECONDS` - or at once when this runner stops. Help, never a condition: a mirror that
        cannot be read is logged. At most one per run at a time (`Outcome.saving`): two would write the same file."""
        spool, saved, now = outcome.spool, outcome.saved, self.clock()
        if self.keep is None or run.begun is None or spool is None:
            return
        if spool.end <= (0 if saved is None else saved.output_bytes):
            return
        if not stopping and outcome.saved_at is not None and now - outcome.saved_at < CHECKPOINT_SECONDS:
            return
        outcome.saved_at = now
        end, duration_ms = spool.end, outcome.duration_ms  # the mirror grows meanwhile
        try:
            tail = await _tail_of(spool)
        except (OSError, RunnerError, CryptoError) as error:
            self.store.log(f"runner.testrun checkpoint_failed run_id={run.run_id} error={type(error).__name__}")
            return
        found = Saved(tail, end, duration_ms)
        kind, name = runkeep.TAIL, run.operation_id
        record = {"run_id": run.run_id, **dataclasses.asdict(found)}
        if run.attempt is not None:
            kind, name, record = runkeep.PLACED, run.attempt, {**run.begun, "saved": dataclasses.asdict(found)}
        if await self.keep.put(kind, run.identity.task_id, name, record):
            outcome.saved = found

    async def _keep_end(
        self,
        run: Run,
        outcome: Outcome,
        tail: str,
        log: Mapping[str, Any] | None,
        life: lifetime.Lifetime | None,
        *,
        files: bool = False,
    ) -> None:
        """Keep the end of the run in its record before its VM goes: a runner cut off from here on until the result is
        in the run's row (`_end`), or sealed for an attempt (`agent_runner.runplace.target`), leaves it to the next
        one, which never starts the command again. A disk that does not answer never holds the VM: at most
        `KEEP_END_SECONDS`, and with a lifetime never into the time of its deletion (`_finalize_until` leaves it its
        time before). A write that fails is tried once more."""
        keep = self.keep
        if keep is None or run.begun is None:
            return
        kind, name = runkeep.BEGUN, run.operation_id
        if run.attempt is not None:
            kind, name = runkeep.PLACED, run.attempt
        record = {**run.begun, "ended": _ended(outcome, tail, log, files=files)}

        async def written() -> bool:
            await _saving_ended(outcome)  # it writes the same file for an attempt
            task_id = run.identity.task_id
            return await keep.put(kind, task_id, name, record) or await keep.put(kind, task_id, name, record)

        until = self.clock() + KEEP_END_SECONDS
        if life is not None:
            until = min(until, life.teardown_from)
        _, kept = await lifetime.bounded(written(), until, self.clock, self.tick)
        if not kept:
            self.store.log(f"runner.testrun end_not_kept run_id={run.run_id}")

    def _finalize_until(self, life: lifetime.Lifetime) -> float:
        """The end of the tail, the timeline and the files: `Lifetime.finalize_until`, but `KEEP_END_LEAST` (half of a
        shorter window) before the deletion must begin, so the end of the run is still kept when they use it all up."""
        reserve = min(KEEP_END_LEAST, life.policy.finalize / 2)
        return min(life.finalize_until(self.clock()), life.teardown_from - reserve)

    async def _last_checkpoint(self, run: Run, outcome: Outcome) -> None:
        """The checkpoint of a runner that stops, after the one still being written."""
        await _saving_ended(outcome)
        await self._checkpoint(run, outcome, stopping=True)

    async def _saved(self, run: Run) -> Saved | None:
        """The kept end of the run's output (`_checkpoint`), None without one of this run."""
        found = await self._kept(runkeep.TAIL, run.identity.task_id, run.operation_id)
        if found is None or found.get("run_id") != run.run_id:
            return None
        try:
            return Saved(str(found["tail"]), int(found["output_bytes"]), int(found["duration_ms"]))
        except (KeyError, TypeError, ValueError) as error:
            self.store.log(f"runner.testrun record_unreadable run_id={run.run_id} error={type(error).__name__}")
            return None

    async def _poll(self, shell: jobs.Shell, job_id: str, offset: int) -> jobs.Piece:
        """One `wait` of the job from `offset` (at most `MIRROR_BYTES` of new output)."""
        return jobs.parse_piece(
            await shell(
                jobs.wait_argv(job_id, offset, MIRROR_BYTES, self.poll_seconds),
                stdin=None,
                timeout=self.poll_seconds + ANSWER_MARGIN,
                limit=jobs.HEADER_LIMIT + MIRROR_BYTES + 1,
            ),
            limit=MIRROR_BYTES,
        )

    async def _unanswered(
        self, vm: WorkVm, run: Run, active: Active, outcome: Outcome, *, error: WorkVmError, silent: float, late: bool
    ) -> bool:
        """A poll without a usable answer; True when the run ends. A cancel, credit or a job the VM no longer knows
        end it at once; silence only after `LOST_SECONDS` (HOT-45: the VM may be busy, ask again and raise the alarm),
        or the time limit."""
        stop = self._stop_reason(active)  # a closed task may have taken the VM before this poll saw it
        if stop is not None or error.code == "workvm_job_unknown":
            outcome.end("error" if stop is None else "cancelled", reason=stop or "vm_lost")
            # HOT-45: a VM that did not answer the last poll is not asked for the timeline (one that answered that it
            # no longer knows the job did answer)
            outcome.unanswered = error.code != "workvm_job_unknown"
            return True
        await self.workvms.unheard(vm)
        if silent >= LOST_SECONDS:
            self.store.log(f"runner.testrun unresponsive run_id={run.run_id} silent_s={int(silent)}")
            outcome.end("error", reason="vm_lost", silent=True)
            return True
        if late:
            outcome.end("timed_out")
            outcome.unanswered = True  # HOT-45: the run ends after a poll the VM did not answer
            return True
        return False

    async def _stopped(self, shell: jobs.Shell, job_id: str, active: Active, outcome: Outcome, late: bool) -> bool:
        """A running job that must end now (cancelled, credit, time limit) is killed; True when the run ends."""
        stop = self._stop_reason(active)
        if stop is None and not late:
            return False
        try:
            await shell(jobs.kill_argv(job_id, "KILL"), stdin=None, timeout=10.0, limit=4096)
        except WorkVmError:
            outcome.unanswered = True  # HOT-45: the VM did not answer the kill; its timeline is not asked for
        if stop is None:
            outcome.end("timed_out")
        else:
            outcome.end("cancelled", reason=stop)
        return True

    async def _pace(self, asked: float, piece: jobs.Piece) -> None:
        """New output ends the helper's wait early: poll at most every `poll_seconds`; a full piece follows at once,
        but never without letting the other tasks run."""
        rest = self.poll_seconds - (self.clock() - asked)
        if len(piece.body) < MIRROR_BYTES and rest > 0:
            await self.workvms.deps.sleep(rest)
        else:
            await asyncio.sleep(0)

    def _stop_reason(self, active: Active) -> str | None:
        if active.cancel is not None:
            return active.cancel
        return "credit_exhausted" if self.workvms.deps.exhausted(active.org_id) else None

    async def _keep(self, vm: WorkVm, run: Run, outcome: Outcome, job_id: str) -> tuple[str, dict[str, Any] | None]:
        """The tail of the run's job - from the VM when the host mirror does not hold the whole output, else (or when
        the VM cannot answer) from the mirror - and its log reference (`log_reference`, kept nowhere: the VM goes with
        the run, ADR-080 addendum of 2026-12-12; none without output)."""
        spool = outcome.spool
        tail = ""
        unread = outcome.taken_up and spool is not None and spool.end == 0  # ended before the first poll's answer
        if spool is None or spool.end < outcome.output_bytes or outcome.silent or unread:
            try:
                piece = jobs.parse_piece(
                    await self.workvms.deps.shell_for(vm)(
                        jobs.wait_argv(job_id, None, TAIL_CHARS * 4, 0),
                        stdin=None,
                        timeout=30.0,
                        limit=jobs.HEADER_LIMIT + TAIL_CHARS * 4 + 1,
                    ),
                    limit=TAIL_CHARS * 4,
                )
            except WorkVmError:
                outcome.unanswered = True  # HOT-45: its timeline is not asked for then (`_remember`)
            else:
                outcome.unanswered = False  # the VM answered the last call for the job after all
                tail = jobs.text(piece.body)[-TAIL_CHARS:]
                outcome.output_bytes = max(outcome.output_bytes, piece.output_bytes)
                outcome.duration_ms = max(outcome.duration_ms, piece.duration_ms)
        if not tail:
            return await self._mirrored(outcome)
        mirrored = 0 if spool is None else spool.end
        return tail, log_reference(max(outcome.output_bytes, mirrored), NOWHERE)

    async def _remember(
        self,
        vm: WorkVm,
        run: Run,
        job_id: str,
        started: datetime | None,
        ended: datetime,
        *,
        silent: bool,
        until: float | None = None,
        beside: list[asyncio.Task[bool]] | None = None,
    ) -> None:
        """The memory timeline of the run's job to the hub before its VM goes (JOB-TIMELINE, `jobmemory`). The
        runner's window is the job's own start (when the helper started it; else the run's request, after a restart)
        and `ended`, taken before the tail is read - neither the VM's start nor that read moves the timeline. A VM
        whose alarm is raised, or that did not answer the last call for the job (`silent`, `Outcome.unanswered`: a
        poll, the kill or `_keep`'s read of the job's end), is not asked (HOT-45, like
        `WorkVms._remember`): the run has no timeline, and the log line says why. With `beside` the step with the disk
        record (JOB-DISK) becomes a task in it, which ends before `until`: it takes no time from the result files."""
        if silent or vm.id in self.workvms.alerted:
            self.store.log(f"runner.workvm job_memory_missing job_id={job_id} reason=unresponsive")
            return
        await jobmemory.remember(
            self.workvms.deps.shell_for(vm),
            self.workvms.deps.report_memory,
            self.store.log,
            job_id=job_id,
            run_id=run.run_id,
            workvm_id=vm.id,
            session_id=run.identity.session_id,
            started_at=min(started or run.started_at, ended),
            ended_at=ended,
            with_disk=self.workvms.deps.reports_job_disk(),
            left=lambda: None if until is None else until - self.clock(),
            aside=None if beside is None else lambda step: beside.append(asyncio.ensure_future(step)),
        )

    async def _collect(
        self,
        vm: WorkVm,
        run: Run,
        outcome: Outcome,
        ended: datetime,
        *,
        beside: list[asyncio.Task[bool]],
        until: float | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        """The tail and log reference of the run's job, then its memory timeline (module docstring step 5)."""
        assert outcome.job_id is not None
        kept = await self._keep(vm, run, outcome, outcome.job_id)
        started, silent = outcome.job_started_at, outcome.unanswered
        await self._remember(vm, run, outcome.job_id, started, ended, silent=silent, until=until, beside=beside)
        return kept

    async def _handed_over(self, run: Run, beside: list[asyncio.Task[bool]], until: float | None) -> None:
        """Wait for the timeline with its disk record, started beside the result files, with a lifetime at most
        `until`. One that ended meanwhile was not cut, also when the result files used up the window."""
        if all(step.done() for step in beside):
            return
        waiting = asyncio.wait(beside)
        if until is None:
            await waiting
        elif not (await lifetime.bounded(waiting, until, self.clock, self.tick))[0]:
            self.store.log(f"runner.testrun finalize_cut run_id={run.run_id} done=0")

    async def _mirrored(self, outcome: Outcome) -> tuple[str, dict[str, Any] | None]:
        """The tail and log reference without asking the VM (a finalization that ran out of time, ADR-1849; a VM that
        is gone): from the host's mirror, or from what was kept before a restart (`_checkpoint`) where that holds more
        of the output than the mirror, which began anew with the restart."""
        spool, saved = outcome.spool, outcome.saved
        mirrored = 0 if spool is None else spool.end
        if saved is not None and saved.output_bytes > mirrored:
            outcome.duration_ms = max(outcome.duration_ms, saved.duration_ms)
            return saved.tail, log_reference(max(outcome.output_bytes, saved.output_bytes), NOWHERE)
        tail = "" if spool is None else await _tail_of(spool)
        return tail, log_reference(max(outcome.output_bytes, mirrored), NOWHERE)

    async def _finish(
        self, vm: WorkVm, run: Run, outcome: Outcome, active: Active, life: lifetime.Lifetime | None = None
    ) -> None:
        """Take the tail, delete the VM, record the result (runs on every path, module docstring step 5)."""
        run.result = await self.conclude(vm, run, outcome, life)
        await _saving_ended(outcome)  # it reads the run's scratch directory, which goes with the run
        await self._hand_over(run)
        state = str(run.result["state"])
        await self._end(run, state)
        self.store.log(
            f"runner.testrun ended run_id={run.run_id} state={state} exit_code={outcome.exit_code}"
            f" output_bytes={outcome.output_bytes}"
        )

    async def _hand_over(self, run: Run) -> None:
        """Keep the run's archive on this device and name its files and the earlier runs' in the result (ADR-2488)."""
        files = run.files
        if files.given is not None:
            run.result["files_from"] = files.given
        if files.ask is None:
            return
        assert self.files is not None  # `_asked`
        assert files.policy is not None
        run.result["files"] = await self.files.keep(
            files.archive,
            files.ask,
            files.policy,
            task_id=run.identity.task_id,
            run_id=run.run_id,
            state=str(run.result["state"]),
            exit_code=run.result.get("exit_code"),
        )

    async def _gather(self, vm: WorkVm, run: Run, outcome: Outcome, until: float | None) -> str | None:
        """Take the named files out of the VM before it goes (`resultfiles.collect`), with a lifetime at most `until`;
        None, or why there are none. A failure never keeps the VM or changes the run's outcome."""
        assert run.files.ask is not None
        # without a lifetime a VM that did not answer is not waited for (HOT-45); with one the window bounds the wait
        silent = outcome.unanswered and until is None
        if outcome.ended is not None:  # fetched before the restart, whose scratch directory is gone
            missing = not outcome.files or vm.id not in self.workvms.kept_runs
        else:
            missing = outcome.job_id is None or outcome.state == "cancelled" or outcome.silent or silent
        if missing:
            return resultfiles.NOT_COLLECTED
        work = resultfiles.collect(self.workvms.deps.shell_for(vm), run.files.ask, run.files.packed)
        try:
            if until is None:
                return await work
            done, reason = await lifetime.bounded(work, until, self.clock, self.tick)
        except Exception as error:
            self.store.log(f"runner.testrun files_failed run_id={run.run_id} error={type(error).__name__}")
            return resultfiles.NOT_COLLECTED
        return reason if done else resultfiles.NOT_COLLECTED

    async def _archive(self, run: Run, outcome: Outcome, reason: str | None) -> None:
        """Write the run's archive (`resultfiles.build`); one that cannot be written is absent, and `_hand_over` - or
        the session's device of a placed run - says so."""
        assert run.files.ask is not None
        try:
            await bulkio.run(
                resultfiles.build,
                run.files.archive,
                run.files.ask,
                state=str(outcome.state),
                exit_code=outcome.exit_code,
                packed=run.files.packed,
                reason=reason,
            )
        except Exception as error:
            self.store.log(f"runner.testrun files_failed run_id={run.run_id} error={type(error).__name__}")
            with contextlib.suppress(OSError):
                os.unlink(run.files.archive)

    async def files_pass(self) -> int:
        """Remove the result files whose time passed (`resultfiles.Kept.sweep`; the daemon task `workvm`) and what is
        kept for operations that ended (`_operations_pass`)."""
        await self._operations_pass()
        return 0 if self.files is None else await self.files.sweep()

    async def remains_pass(self) -> runremains.Reading | None:
        """Remove what ended runs left on this device and read what is still there (`runremains.clear`)."""
        return await runremains.clear(self)

    async def end_rows(self) -> None:
        """The rows of the runs whose operation is over go: nothing asks for them any more, and the hub has the run's
        events. A run without an end (it failed while its end was written) gets one first, so the hub hears of it."""
        states = runremains.OPEN_STATES
        over = [row for row in await self._running() if row[16] not in states and row[0] not in self.active]
        # read again: one that ended between the read and the look at `active` has its end by now
        still = {row[0] for row in await self._running()} if over else set()
        for row in over:
            if row[0] not in still:
                continue
            run = self._run_of(row)
            if row[15] is not None and self.cancel_placement is not None:
                await self._cancel_placement(run.run_id, row[15])
            run.result = self._without_end(run, "vm_lost", 0, "", None)
            await self._end(run, "error", answer=False)
            self.store.log(f"runner.testrun ended run_id={run.run_id} state=error reason=vm_lost")
        async with self.store.db.connection() as conn:
            await conn.execute(
                "DELETE FROM runner.test_run AS r WHERE r.state <> 'running' AND NOT EXISTS (SELECT 1 FROM"
                " runner.operation AS o WHERE o.id = r.operation_id AND o.state = ANY(%s))",
                (list(states),),
            )

    async def _operations_pass(self) -> None:
        """Forget the operations that are over: their kept files go (`runkeep.Folder.sweep`), and a run that went on
        for one of them (its session ended before the pipeline took it up) ends with its VM. No file goes before the
        runs of the runner before this one were judged (`settled`): a run that ends then still tells its last lines."""
        judged = self.keep is not None and self.settled.is_set()
        names = await self.keep.names() if self.keep is not None and judged else []  # the operations are read after
        if not names and not self.survivors and not self.resumed and not self.owed:
            return
        async with self.store.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT id::text FROM runner.operation WHERE type = 'test.run' AND state IN ('accepted', 'executing')"
            )
            going = {row[0] for row in await cursor.fetchall()}
        if self.keep is not None:  # the files of a run that is ended below tell its last lines: they go a round later
            await self.keep.sweep(names, going | self.survivors.keys())
        self.resumed &= going
        for operation_id in self.owed.keys() - going:
            del self.owed[operation_id]
        for operation_id in [found for found in self.survivors if found not in going]:
            survivor = self.survivors[operation_id]
            run, stop = survivor.run, survivor.active.cancel
            state = "error" if stop is None else "cancelled"
            if survivor.vm is None:
                await self._give_up_placed(run, survivor.begun, stop or RESTART, state=state)
            else:
                outcome = Outcome(job_id=survivor.begun.get("job_id"), saved=await self._saved(run))
                outcome.end(state, reason=stop or RESTART)
                await self._finish(survivor.vm, run, outcome, survivor.active)
            del self.survivors[operation_id]  # after the end: one that failed is ended in the next round
            self.active.pop(survivor.run.run_id, None)
            survivor.active.result.set_result(survivor.run.result)

    async def conclude(
        self, vm: WorkVm, run: Run, outcome: Outcome, life: lifetime.Lifetime | None = None
    ) -> dict[str, Any]:
        """The run's result after its job: the tail and the log reference taken, the memory timeline sent, the VM
        deleted - on the session's device (`_finish`) and on the device a placed run runs on
        (`agent_runner.runplace.target`) alike, so one device or two gives the same result (rule E-92). With a
        lifetime (ADR-1849) the tail and the timeline take at most until `_finalize_until` - else the tail comes from
        the host's mirror - and the result names the lifetime and whether the deletion is confirmed. Of a run the next
        runner can go on with, the VM stays when this one is cut off before the end was kept (`_keep_end`); one whose
        end the runner before this one kept (`Outcome.ended`) only gives its files again (`_gather`) and loses what is
        left of its VM."""
        if outcome.state is None:
            outcome.end("error", reason="vm_lost")  # the work failed without an outcome of its own
        tail = outcome.note
        log: dict[str, Any] | None = None
        reason = outcome.reason if outcome.reason in ("credit_exhausted", "task_closed", "session_ended") else None
        ended = self.store.now()  # the job's end, before the tail is read
        until: float | None = None
        none_taken: str | None = None
        beside: list[asyncio.Task[bool]] = []
        cut = False
        try:
            if outcome.job_id is not None and life is None:
                tail, log = await self._collect(vm, run, outcome, ended, beside=beside)
            elif outcome.job_id is not None and life is not None:
                until = self._finalize_until(life)
                work = self._collect(vm, run, outcome, ended, beside=beside, until=until)
                done, kept = await lifetime.bounded(work, until, self.clock, self.tick)
                if kept is None:
                    self.store.log(f"runner.testrun finalize_cut run_id={run.run_id} done={int(done)}")
                tail, log = kept if kept is not None else await self._mirrored(outcome)
            elif outcome.ended or outcome.saved:  # taken up after a restart, with no job to ask for any more
                until = None if life is None else self._finalize_until(life)
                tail, log = outcome.ended or await self._mirrored(outcome)
            if run.files.ask is not None:  # after the tail, within the same window (ADR-2488)
                none_taken = await self._gather(vm, run, outcome, until)
            await self._handed_over(run, beside, until)
            files = run.files.ask is not None and none_taken != resultfiles.NOT_COLLECTED
            await self._keep_end(run, outcome, tail, log, life, files=files)
        except asyncio.CancelledError:
            cut = run.begun is not None
            raise
        finally:
            for step in beside:
                step.cancel()  # no effect on one that ended
            deleted = not cut and await self.workvms.delete(vm, reason=reason or "run_ended")
        if run.files.ask is not None:
            await self._archive(run, outcome, none_taken)
        # with a lifetime only (ADR-1849): the deletion confirmed from the VM's row, never reported as done before it is
        confirmed = life is None or deleted or await self.workvms.gone(vm.id)
        if not confirmed:  # the sweep repeats it
            self.store.log(f"runner.alert run_vm_cleanup_pending run_id={run.run_id} workvm_id={vm.id}")
        result: dict[str, Any] = {
            "run_id": run.run_id,
            "state": str(outcome.state),
            "exit_code": outcome.exit_code,
            "duration_ms": outcome.duration_ms,
            "ready_ms": run.ready_ms,
            "summary": summarize(tail),
            "log": log,
            "tail": tail,
            "reason": _result_reason(outcome.reason),
            "resources": run.resources,
        }
        if life is not None:
            result["lifetime"] = life.body(
                reached=outcome.reason == lifetime.REASON, cleanup="deleted" if confirmed else "pending"
            )
        return result

    # -- cancellation ----------------------------------------------------------------------------------------------

    def cancel(
        self,
        *,
        reason: str,
        session_id: str | None = None,
        task_id: str | None = None,
    ) -> list[str]:
        """Ask the matching runs to end (`cancelled` with `reason`); they end within one poll. The runs of
        `session_id` or `task_id`."""
        found: list[str] = []
        for active in self.active.values():
            if not (
                (session_id is not None and active.session_id == session_id)
                or (task_id is not None and active.task_id == task_id)
            ):
                continue
            active.cancel = active.cancel or reason
            found.append(active.run_id)
        return found

    async def ended_pass(self) -> list[str]:
        """Cancel the runs of sessions that ended without the guest's record, which the observer waits for
        (`workvm.session_state`) - a session the runner itself failed (`sessions.events.fail`): its run VM would hold
        its disk until the run's own end. Returns the runs asked to end."""
        waiting = {active.session_id for active in self.active.values() if active.cancel is None}
        if not waiting:
            return []
        ended = await records.ended_sessions(self.workvms.deps.db, sorted(waiting))
        return [run_id for found in ended for run_id in self.cancel(reason="session_ended", session_id=found)]

    async def reconcile(self) -> int | None:
        """After a restart: every run still `running` goes on (`_goes_on`) or ends `error` (`restart`), with the log of
        its VM when that still runs (module docstring); returns their number. A run of this daemon (`active`) is never
        one of them. Then the interrupted operations get their turns (`_owe`) and those that wait for this judgement go
        on (`settled`).

        While the volume of the slot homes is away (`WorkVms.volume_away`, HOT-25) nothing is judged and None comes
        back (`runner.testrun reconcile_held cause=volume_not_in_place`, once): a job list fails then and the deletion
        of the run's VM counts as done while its disk stays, so its log would be lost. The rows stay `running`; the
        daemon task asks again every round (`tasks.run_workvm`) and the work VM reconciliation waits for it. A run whose
        job list cannot be read is held the same way when the volume is not in place or was away since the list was
        asked for (`_salvage`, `WorkVms.volume_gone`, logged `deletion_held step=runs_reconcile run_id=<id>`): the
        other runs end, the held one stays `running` with its VM, and None comes back."""
        if await self.workvms.volume_away():
            if not self.reconcile_held:
                self.reconcile_held = True
                self.store.log("runner.testrun reconcile_held cause=volume_not_in_place")
            return None
        self.reconcile_held = False
        await self._placed_go_on()
        rows = [row for row in await self._running() if row[0] not in self.active]
        held = 0
        for row in rows:
            run, vm = self._run_of(row), row[12]
            run_id = run.run_id
            if await self._goes_on(run, vm, executing=row[16] == "executing"):
                continue
            outcome = Outcome()
            if row[15] is not None and self.cancel_placement is not None:
                await self._cancel_placement(run_id, row[15])
            salvaged = await self._salvage(vm, run, outcome)
            if salvaged is None:  # held: the run stays `running` with its VM for the next round
                held += 1
                continue
            tail, log = salvaged
            run.result = self._without_end(run, RESTART, outcome.duration_ms, tail, log)
            await self._end(run, "error")
            self.store.log(f"runner.testrun ended run_id={run_id} state=error reason=restart")
        if held:
            return None
        await self._owe()
        self.settled.set()
        return len(rows)

    async def _running(self) -> list[Any]:
        """The rows of the runs without an end, the oldest first, each with the state of its operation."""
        async with self.store.db.connection() as conn:
            cursor = await conn.execute(
                "SELECT run_id, operation_id::text, session_id::text, task_id::text, org_id::text, wg_id::text, kind,"
                " command, cwd, size, timeout_seconds, started_at, workvm_id, resources, cpus, placement_id::text,"
                " (SELECT o.state FROM runner.operation AS o WHERE o.id = operation_id)"
                " FROM runner.test_run"
                " WHERE state = 'running' ORDER BY started_at, run_id"
            )
            return list(await cursor.fetchall())

    @staticmethod
    def _run_of(row: Sequence[Any]) -> Run:
        """The run of a row of `_running`."""
        run_id, operation_id, session_id, task_id, org_id, wg_id = row[:6]
        kind, command, cwd, size, timeout, at = row[6:12]
        return Run(
            run_id=run_id,
            operation_id=operation_id,
            identity=Identity(org_id, wg_id, task_id, session_id),
            kind=kind,
            command=command,
            cwd=cwd,
            # a run of an older runner names only its size: the cores its VM really had (standard 4, large 8,
            # xlarge 16; `vm_size.history_cpus`), never a size of today
            cpus=row[14] if row[14] is not None else vm_size.history_cpus(size),
            timeout=timeout,
            started_at=at,
            ready_ms=0,
            resources=row[13],  # written when the run started (ADR-390); None for a run of an older runner
            placement=row[15],
        )

    def _without_end(
        self, run: Run, reason: str, duration_ms: int, tail: str, log: dict[str, Any] | None
    ) -> dict[str, Any]:
        """The result of a run nobody saw end."""
        result: dict[str, Any] = {
            "run_id": run.run_id,
            "state": "error",
            "exit_code": None,
            "duration_ms": max(duration_ms, int((self.store.now() - run.started_at).total_seconds() * 1000)),
            "ready_ms": 0,
            "summary": summarize(tail),
            "log": log,
            "tail": tail,
            "reason": reason,
        }
        if run.resources is not None:
            result["resources"] = run.resources
        return result

    async def _goes_on(self, run: Run, workvm_id: str | None, *, executing: bool) -> bool:
        """Whether a run of the runner before this one goes on (module docstring, "After a restart"): its operation
        still executes, its record was kept, and its VM and the VM's instance still run (an instance whose slot cannot
        be listed now is asked by the run's polls). Then the run waits for its operation and its VM is spared. A run
        whose end was kept (`_keep_end`) needs no VM any more: its operation is answered with that end. A placed run
        needs only its record with the ticket: the hub knows what became of it. One whose operation ended meanwhile is
        given up by the next `_operations_pass`, with its attempt and its ticket."""
        begun = await self._kept(runkeep.BEGUN, run.identity.task_id, run.operation_id)
        if begun is None or begun.get("run_id") != run.run_id:
            return False
        if begun.get("ticket") is not None and self.placed is not None:
            self._survive(run, None, begun)
            self.store.log(f"runner.testrun survived run_id={run.run_id} placed=true")
            return True
        if workvm_id is None or not executing:
            return False
        vm = await self._still_runs(workvm_id)
        if vm is None and begun.get("ended") is not None:
            vm = await records.get(self.store.db, workvm_id)
        if vm is None:
            return False
        self._survive(run, vm, begun)
        self.store.log(f"runner.testrun survived run_id={run.run_id} workvm_id={vm.id}")
        return True

    async def _still_runs(self, workvm_id: str) -> WorkVm | None:
        """The VM of a run that goes on, spared by the work VM reconciliation (`WorkVms.kept_runs`); None when it or
        its instance does not run."""
        vm = await records.get(self.store.db, workvm_id)
        if vm is None or vm.state != "running" or await self.workvms.instance_running(vm) is False:
            return None
        self.workvms.kept_runs.add(vm.id)
        return vm

    async def _placed_go_on(self) -> None:
        """The attempts of other devices' runs this device carried before the restart (`runkeep.PLACED`): one whose VM
        still runs, or whose end was kept (`_keep_end`), waits in `placed_here` for the target to take it up
        (`agent_runner.runplace.target`). One whose VM is gone before that waits there as well, with the end `vm_lost`
        and the last output that was kept, so its session hears of it at once. Without a record that can be read it
        goes (`_forget_aside`), and the hub's lease ends the attempt. All are looked at side by side and handed over one
        by one (`placed_news`): a record that is slow to read holds no other attempt's lease. The first look that fails
        is raised at once, so the daemon task asks again and that attempt gets a new look, while the others go on
        (`looking`)."""
        listed = [] if self.keep is None else await self.keep.placed()
        known = {*self.placed_here, *self.carrying, *self.forgetting, *self.looking}
        for task_id, placement in listed:
            if placement not in known:
                self._look(task_id, placement)
        if self.looking:
            done, _ = await asyncio.wait(self.looking.values(), return_when=asyncio.FIRST_EXCEPTION)
            for look in done:
                look.result()
        self.placed_known.set()
        self.placed_news.set()

    def _look(self, task_id: str, placement: str) -> None:
        """Begin the look at one attempt (`_placed_goes_on`) as a task of its own."""

        def looked(look: asyncio.Task[None]) -> None:
            del self.looking[placement]
            if not look.cancelled():
                look.exception()  # read here: `_placed_go_on` may be over, and the next one looks again

        self.looking[placement] = look = asyncio.create_task(self._placed_goes_on(task_id, placement))
        look.add_done_callback(looked)

    async def _placed_goes_on(self, task_id: str, placement: str) -> None:
        """One attempt of `_placed_go_on`."""
        assert self.keep is not None
        begun = await self.keep.get(runkeep.PLACED, task_id, placement)
        workvm_id = "" if begun is None else str(begun.get("workvm_id"))
        vm = await self._still_runs(workvm_id)
        survived = vm is not None
        if begun is not None and vm is None:
            vm = await records.get(self.store.db, workvm_id)
            begun = begun if begun.get("ended") is not None else {**begun, "ended": _gone(begun.get("saved"))}
        if begun is None or vm is None:
            self.store.log(f"runner.testrun attempt_lost placement_id={placement}")
            self._forget_aside(task_id, placement)
            return
        self.placed_here[placement] = PlacedHere(task_id, vm, begun, self.store.now())
        self.placed_news.set()
        state = "survived" if survived else "attempt_ended"
        self.store.log(f"runner.testrun {state} placement_id={placement} workvm_id={vm.id}")

    def _forget_aside(self, task_id: str, placement: str) -> None:
        """Remove the record of an attempt nobody can go on with, in a task of its own: a disk that does not answer
        never holds the look at the other attempts nor the passes that delete VMs in time."""
        if self.keep is not None and placement not in self.forgetting:
            self.forgetting[placement] = task = asyncio.create_task(self.keep.forget(task_id, placement))
            task.add_done_callback(lambda _done: self.forgetting.pop(placement, None))

    async def untaken_pass(self) -> None:
        """Delete the VM of an attempt in `placed_here` whose time is over (`_time_over`): the hub names no attempts to
        this device any more, so its target never took it up. The daemon task `workvm_untaken`, which waits for no other
        pass. The attempt itself stays, with the end that was kept or `vm_lost`, as if its VM had not outlived the
        restart: a target that comes later still reports it. It is forgotten once its VM is gone, `LOST_SECONDS`
        after it was found at the earliest, when its lease is long over. Each deletion is a task of its own
        (`removing`), so one that takes long holds neither another nor the next look, and one that fails is tried again
        in the next round; until its VM is gone every round counts as failed for the alarm (`undeleted`). No VM goes
        while a fresh look finds the volume of the slot homes away: the deletion would count as done while the VM's
        disk stays (`reconcile`)."""
        due = {placement: here for placement, here in self.placed_here.items() if not here.gone}
        self.undeleted = {key: cause for key, cause in self.undeleted.items() if key in due}
        failplace.again(self.undeleted.values())
        due = {key: here for key, here in due.items() if key not in self.removing and self._time_over(here)}
        if due and await self.workvms.volume_pass():
            for placement, here in due.items():
                self.removing[placement] = asyncio.create_task(self._delete_aside(placement, here))
        for placement, here in list(self.placed_here.items()):
            if here.gone and (self.store.now() - here.found).total_seconds() >= LOST_SECONDS:
                del self.placed_here[placement]
                self._forget_aside(here.task_id, placement)

    async def _delete_aside(self, placement: str, here: PlacedHere) -> None:
        """`_delete_untaken` in a task of its own (`removing`). The pass that started it is over by the time it fails,
        so its failure is kept for the rounds after it (`undeleted`), also when the next try fails in Lima, which notes
        nothing: only `untaken_pass` drops it, once the VM is gone or the target took the attempt up."""
        try:
            deletion = self._delete_untaken(placement, here)
            step = self.workvms._step("untaken_pass", f"workvm_id={here.vm.id}", deletion)
            if failures := await failplace.noted(step):
                self.undeleted[placement] = failures[-1]
        finally:
            del self.removing[placement]

    async def _delete_untaken(self, placement: str, here: PlacedHere) -> None:
        """Delete the attempt's VM unless the target took the attempt up meanwhile. It counts as gone only once it is: a
        deletion that fails in Lima raises nothing, it answers False and leaves the row `deleting`. False is also the
        answer for a VM somebody else deleted (`gone`)."""
        if self.placed_here.get(placement) is not here:
            return
        if here.begun.get("ended") is None:  # from now on nobody follows its job
            here = replace(here, begun={**here.begun, "ended": _gone(here.begun.get("saved"))})
            self.placed_here[placement] = here
        if not (await self.workvms.delete(here.vm, reason="restart") or await self.workvms.gone(here.vm.id)):
            return
        self.store.log(f"runner.testrun attempt_untaken placement_id={placement}")
        if self.placed_here.get(placement) is here:
            self.placed_here[placement] = replace(here, gone=True)

    def _time_over(self, here: PlacedHere) -> bool:
        """Whether the time of the attempt's command is over, with a lifetime also when its teardown window began
        (ADR-1849). A record nobody can read has none: nobody can take it up either."""
        now, clock = self.store.now(), self.clock()
        try:
            since = datetime.fromisoformat(here.begun["job_started_at"])
            left = int(here.begun["job_seconds"]) + LOST_SECONDS - (now - since).total_seconds()
            life = _life_of(here.begun, now, clock)
        except (KeyError, TypeError, ValueError):
            return True
        return left <= 0 or (life is not None and life.teardown_from <= clock)

    async def _cancel_placement(self, run_id: str, placement: str) -> None:
        """A placed run that ended in a restart: its VM is the target's; the hub ends the attempt, so nothing runs on
        for this operation (the attempt's lease and the closed operation end it as well)."""
        assert self.cancel_placement is not None
        try:
            await self.cancel_placement(placement)
        except Exception as error:
            self.store.log(f"runner.testrun placement_cancel_failed run_id={run_id} error={type(error).__name__}")

    async def _salvage(
        self, workvm_id: str | None, run: Run, outcome: Outcome
    ) -> tuple[str, dict[str, Any] | None] | None:
        """The tail of a run whose VM outlived the restart, then that VM goes (module docstring). None (held, the
        run and its VM stay): its job list could not be read and a fresh look does not find the volume of the slot
        homes in place, or a look found it away since the list was asked for (`WorkVms.volume_gone`, HOT-25) - without
        the slot homes the list fails, the run's tail would be lost and the deletion of its VM count as done while its
        disk stays. A look that raised holds this run only (its evidence is its own). When the look lets it go, the job
        list is asked again (`_job_again`) before the VM goes, and held too when that list fails again while the volume
        went again meanwhile."""
        outcome.saved = await self._saved(run)
        vm = None if workvm_id is None else await records.get(self.store.db, workvm_id)
        if vm is None or vm.state != "running":
            return await self._mirrored(outcome)
        evidence = self.workvms.evidence()
        try:
            job_id = await self._job_of(vm, run)
        except WorkVmError:
            if await self.workvms.volume_gone("runs_reconcile", f"run_id={run.run_id}", evidence):
                return None
            held, job_id = await self._job_again(vm, run)
            if held:
                return None
        try:
            if job_id is None:
                return await self._mirrored(outcome)
            with contextlib.suppress(WorkVmError):
                await self.workvms.deps.shell_for(vm)(
                    jobs.kill_argv(job_id, "KILL"), stdin=None, timeout=10.0, limit=4096
                )
            ended = self.store.now()  # killed just now, before the tail is read
            kept = await self._keep(vm, run, outcome, job_id)
            await self._remember(vm, run, job_id, None, ended, silent=outcome.unanswered)
            return kept
        finally:
            await self.workvms.delete(vm, reason="restart")

    async def _job_again(self, vm: WorkVm, run: Run) -> tuple[bool, str | None]:
        """Held, and the run's job asked again after the look that found the volume in place, because the list failed
        before it: the volume may have been unmounted and mounted back by something else meanwhile
        (`WorkVms.volume_gone`). A list that fails again names no job - the VM does not answer, no output to keep - only
        when a fresh look after it finds the volume in place and no look found it away since it was asked
        (`WorkVms.volume_left_since`): something else may have unmounted the volume again after the first look. Else
        the run is held with its VM (logged `deletion_held step=runs_reconcile`)."""
        began = time.monotonic()
        try:
            return False, await self._job_of(vm, run)
        except WorkVmError:
            cause = await self.workvms.volume_left_since(began)
        if cause is None:
            return False, None
        self.store.log(f"runner.workvm deletion_held step=runs_reconcile run_id={run.run_id} cause={cause}")
        return True, None

    async def _job_of(self, vm: WorkVm, run: Run) -> str | None:
        """The run's job in its VM: the newest job with the run's command; None when there is none. `WorkVmError` when
        the job list cannot be read (the VM does not answer, or the volume of the slot homes is away)."""
        shell = self.workvms.deps.shell_for(vm)
        listed = jobs.parse_list(await shell(jobs.list_argv(), stdin=None, timeout=10.0, limit=jobs.LIST_LIMIT))
        label = jobs.command_label(run.command)
        found = [job for job in listed if job["command"] == label]
        return str(max(found, key=lambda job: job["started_at"])["job_id"]) if found else None

    # -- rows and events -------------------------------------------------------------------------------------------

    async def _insert(self, run: Run, vm: WorkVm | None, digest: str) -> None:
        identity = run.identity
        async with self.store.db.connection() as conn:
            await conn.execute(
                "INSERT INTO runner.test_run (run_id, operation_id, session_id, task_id, org_id, wg_id, workvm_id,"
                " kind, command, cwd, cpus, timeout_seconds, digest, state, started_at, resources)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'running', %s, %s::jsonb)",
                (
                    run.run_id,
                    run.operation_id,
                    identity.session_id,
                    identity.task_id,
                    identity.org_id,
                    identity.wg_id,
                    None if vm is None else vm.id,
                    run.kind,
                    run.command,
                    run.cwd,
                    run.cpus,
                    run.timeout,
                    digest,
                    run.started_at,
                    json.dumps(run.resources),
                ),
            )

    async def _end(self, run: Run, state: str, *, answer: bool = True) -> None:
        """The run's row and its final event. `answer`: the result is kept first for its operation, which may still
        need it after a restart (`runkeep`); not for a run whose operation fails without its result."""
        if self.keep is not None and answer:
            kind = runkeep.LOST if run.result.get("reason") == RESTART else runkeep.RESULT
            await self.keep.put(kind, run.identity.task_id, run.operation_id, run.result)
        # the row keeps the run's outcome without its output (`tail`): the output is the operation's
        # result, sealed with the task's key (`operations.records`, ADR-776 section 2a), and reaches only the session
        # (never the hub, `_event`); a plaintext copy here would outlive the task's wipe as dead row versions
        kept = {key: value for key, value in (run.result or {}).items() if key not in RESULT_OUTPUT}
        if run.unstarted:
            kept[UNSTARTED] = True
        async with self.store.db.connection() as conn:
            await conn.execute(
                "UPDATE runner.test_run SET state = %s, ended_at = %s, result = %s::jsonb WHERE run_id = %s",
                (state, self.store.now(), json.dumps(kept), run.run_id),
            )
        await self._event(run, state)

    async def _event(self, run: Run, state: str) -> None:
        final = state in FINAL_STATES
        result = run.result if final else {}
        # no output (`tail`) and only the program name: the hub keeps no file contents, the session got the
        # output with its answer (`operations.contentfree`, owner decision of 2026-12-12)
        body = {
            "run_id": run.run_id,
            "operation_id": run.operation_id,
            "kind": run.kind,
            **contentfree.run_command(run.command),
            "cwd": run.cwd[:RUN_COMMAND_LIMIT],
            "cpus": run.cpus,
            "state": state,
            "exit_code": result.get("exit_code"),
            "started_at": _iso(run.started_at),
            "ended_at": _iso(self.store.now()) if final else None,
            "duration_ms": result.get("duration_ms", 0),
            "ready_ms": run.ready_ms,
            "summary": result.get("summary"),
            "log": result.get("log"),
            "reason": result.get("reason"),
        }
        if run.resources is not None:  # a run taken up after a restart does not know it
            body["resources"] = run.resources
        try:
            await self.store.emit(run.identity, "test.run", body)
        except Exception as error:  # the event cannot be written: the operation result still carries the run
            self.store.log(f"runner.testrun event_failed run_id={run.run_id} error={type(error).__name__}")


@dataclass(frozen=True)
class Files:
    """The result files of a run (ADR-2488): what it hands over and under which limits, where its archive is written
    (`scratch`, the run's sealed scratch directory) and what it got of earlier runs (the result's `files_from`)."""

    ask: resultfiles.Ask | None = None
    policy: resultfiles.Policy | None = None
    scratch: Path = Path()
    given: list[dict[str, Any]] | None = None

    @property
    def packed(self) -> Path:
        """The VM's pack, untrusted."""
        return self.scratch / "files.pack"

    @property
    def archive(self) -> Path:
        """The run's checked archive (`resultfiles.build`)."""
        return self.scratch / "files.tar"


@dataclass
class Run:
    run_id: str
    operation_id: str
    identity: Identity
    kind: str
    command: str
    cwd: str
    cpus: int
    """The cores of the run's VM (`vm_size`); a row of an older runner names a size, read as the cores its VM really had
    (`vm_size.history_cpus`: xlarge 16)."""
    timeout: int
    started_at: datetime
    ready_ms: int
    result: dict[str, Any] = field(default_factory=dict)
    resources: dict[str, Any] | None = None
    """The declared need, the cores and the reason (`resources.Choice.body`, ADR-390)."""
    files: Files = field(default_factory=Files)
    draft: dict[str, Any] | None = None
    """What of the record a restart needs is known before the job starts (`_draft`); None: the run does not go on."""
    begun: dict[str, Any] | None = None
    """The record as it was kept (`TestRuns._begin`, `_run_placed`)."""
    placement: str | None = None
    """The newest attempt of a placed run."""
    unstarted: bool = False
    """The command of a placed run is proven never to have started (`UNSTARTED`)."""
    attempt: str | None = None
    """On the device a placed run runs on: the attempt it carries for the session's device, which names its record."""


@dataclass(frozen=True)
class Items:
    """The vault items of a run (`vault`) and the runner context their hub calls need (ADR-904 stage S1c)."""

    context: Any
    entries: Sequence[Mapping[str, Any]]


@dataclass(frozen=True)
class Saved:
    """The kept end of a run's output (`TestRuns._checkpoint`), the output's length and the job's time by then."""

    tail: str
    output_bytes: int
    duration_ms: int


@dataclass
class Outcome:
    state: str | None = None
    reason: str | None = None
    exit_code: int | None = None
    job_id: str | None = None
    job_started_at: datetime | None = None
    """When the helper started the job (the runner's clock), the start of its timeline's window (JOB-TIMELINE)."""
    output_bytes: int = 0
    duration_ms: int = 0
    spool: Spool | None = None
    silent: bool = False
    """The run ended because its VM gave no answer for `LOST_SECONDS` (reason `vm_lost`)."""
    unanswered: bool = False
    """The VM gave no answer to the last call for the job before the run ended (a poll, the kill, or `_keep`'s read of
    the job's end): its timeline is not asked for then (HOT-45)."""
    taken_up: bool = False
    """The run goes on after a restart (`TestRuns._continue`): the host's mirror began anew with it."""
    saved: Saved | None = None
    """The end of the output as it is kept on the disk (`TestRuns._checkpoint`), also by the runner before a restart."""
    saved_at: float | None = None
    """When this runner kept it last (`TestRuns.clock`)."""
    saving: asyncio.Future[None] | None = None
    """The newest checkpoint written beside the polls."""
    ended: tuple[str, dict[str, Any] | None] | None = None
    """The tail and the log reference of a run whose end the runner before this one kept (`_keep_end`)."""
    files: bool = False
    """The runner before this one had fetched the files of that run, so a VM that still runs gives them again."""
    note: str = ""
    """Why a run ended before its job started, as its tail (the vault items, ADR-904 stage S1c)."""

    def end(self, state: str, *, reason: str | None = None, exit_code: int | None = None, silent: bool = False) -> None:
        self.state, self.reason, self.exit_code, self.silent = state, reason, exit_code, silent


@dataclass(frozen=True)
class TakenUp:
    """A run that goes on after a restart as its record says (`TestRuns._taken_up`): the time limit of its job
    (`seconds`) and how much of it is `gone`."""

    outcome: Outcome
    life: lifetime.Lifetime | None
    seconds: int
    gone: int


def _final(outcome: Outcome, piece: jobs.Piece) -> None:
    """The outcome of a job the helper reports as ended."""
    if piece.state == "timed_out":
        outcome.end("timed_out")
    elif piece.state == "exited" and piece.exit_code is not None:
        outcome.end("passed" if piece.exit_code == 0 else "failed", exit_code=piece.exit_code)
    else:
        outcome.end("cancelled", reason="cancelled", exit_code=piece.exit_code)


async def _to_end[T](work: Awaitable[T]) -> T:
    """Bring `work` to its end also when the caller is cancelled meanwhile (a runner that stops): the cancellation
    goes on only after it."""
    task = asyncio.ensure_future(work)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if not task.done():
            await asyncio.wait({task})
        raise


async def _saving_ended(outcome: Outcome) -> None:
    """Wait for the checkpoint still being written (`Outcome.saving`)."""
    if outcome.saving is not None:
        await asyncio.wait({outcome.saving})


def _ended(outcome: Outcome, tail: str, log: Mapping[str, Any] | None, *, files: bool = False) -> dict[str, Any]:
    """The end of a run as its record keeps it (`TestRuns._keep_end`, read by `TestRuns._taken_up`); `files`: its
    result files were fetched from the VM (`Outcome.files`)."""
    return {
        "files": files,
        "state": outcome.state,
        "reason": outcome.reason,
        "exit_code": outcome.exit_code,
        "duration_ms": outcome.duration_ms,
        "tail": tail,
        "log": log,
    }


def _gone(saved: Any) -> dict[str, Any]:
    """The end of an attempt's run whose VM did not outlive the restart, with the output kept last (`saved` of its
    record, None without any). A `saved` nobody can read leaves the end without output."""
    outcome = Outcome()
    outcome.end("error", reason="vm_lost")
    tail, log = "", None
    if isinstance(saved, Mapping):
        with contextlib.suppress(KeyError, TypeError, ValueError):
            outcome.duration_ms = int(saved["duration_ms"])
            tail, log = str(saved["tail"]), log_reference(int(saved["output_bytes"]), NOWHERE)
    return _ended(outcome, tail, log)


async def _digest_of(exported: Path, keep: runkeep.Folder | None = None) -> str:
    """The digest of an exported workspace (module docstring, step 2); one that `keep` gave is read as its files are."""
    reading = bulkio.run(sync.read_export, exported) if keep is None else keep.again(sync.read_export, exported)
    manifest = (await reading).manifest
    # each file's content and execute bit (HOT-62: a `chmod` alone is another state)
    values = {path: sync.mirror_value(entry) for path, entry in manifest.items()}
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


async def _has_digest(exported: Path, digest: object, keep: runkeep.Folder) -> bool:
    """The kept workspace can be read and is the one with `digest` (`_digest_of`)."""
    try:
        return await _digest_of(exported, keep) == digest
    except (OSError, RunnerError, CryptoError):
        return False


def _key(*parts: str) -> tuple[str, ...]:
    """The duplicate key of a run: a hash of its parts, so the record of a run that goes on names none of them."""
    return (hashlib.sha256(json.dumps(parts).encode()).hexdigest(),)


def _draft(key: tuple[str, ...], ready_ms: int, life: lifetime.Lifetime | None, files: Files) -> dict[str, Any]:
    """The part of a run's record (`runkeep.BEGUN`) that is known when its VM is ready."""
    ask, policy = files.ask, files.policy
    return {
        "key": key[0],
        "ready_ms": ready_ms,
        "life": lifetime.kept(life),
        "ask": None if ask is None else ask.wire(),
        "policy": None if policy is None else dataclasses.asdict(policy),
        "given": files.given,
    }


def _life_of(begun: Mapping[str, Any], now: datetime, clock: float) -> lifetime.Lifetime | None:
    """The lifetime fixed when the run began, on this process's clock (`clock` at the moment `now`)."""
    return lifetime.taken_up(begun["life"], now, clock)


def _files_of(begun: Mapping[str, Any], scratch: Path) -> Files:
    """The result files the run names and got, with the limits fixed when it began."""
    ask, policy = begun["ask"], begun["policy"]
    return Files(
        ask=None if ask is None else resultfiles.Ask(tuple(ask["paths"]), ask["max_files"], ask["max_bytes"]),
        policy=None if policy is None else resultfiles.Policy(**policy),
        scratch=scratch,
        given=begun["given"],
    )


def _placed_files_of(begun: Mapping[str, Any], scratch: Path) -> Files:
    """`_files_of` of a placed run, whose record also has what its order needs (`TestRuns._follow_placed`)."""
    missing = {"ticket", "digest", "declared"} - begun.keys()
    if missing:
        raise KeyError(*sorted(missing))
    return _files_of(begun, scratch)


def _told(
    result: dict[str, Any], lost: Mapping[str, Any] | None, *, note: str = "", ordered: bool = True
) -> dict[str, Any]:
    """The result of a run that replaced one a restart ended (`lost`), its tail headed by what became of that run: a
    sentence and the end of its output, which gets the room the new output leaves, at least `LOST_CHARS`. `note`:
    what the head says of the workspace as well (`ANEW`, `UNSURE`, `UNCHECKED`), empty for nothing. Without `ordered`
    nothing says that the run of `result` followed the lost one or that it started the command, so the head claims no
    new run."""
    heads = [note] if note else []
    if lost is not None and lost.get("run_id") == result.get("run_id"):  # no attempt was left: it is the answer itself
        lost = None
    if lost is not None:
        heads.insert(
            0,
            f"[platform] Run {lost.get('run_id')} of this operation was ended by a restart of the runner (reason"
            " restart)" + (f"; the platform started it again as run {result.get('run_id')}." if ordered else "."),
        )
    if not heads:
        return result
    head = "\n".join(heads)
    tail, old = str(result.get("tail") or ""), "" if lost is None else str(lost.get("tail") or "")
    between = "\n[platform] The end of the output of the ended run:\n" if old else ""
    after = "\n[platform] The output of the new run:\n" if ordered else "\n[platform] The end of the operation:\n"
    room = TAIL_CHARS - len(head) - len(between) - len(after)
    old = old[-max(room - len(tail), min(LOST_CHARS, len(old))) :] if old else ""
    rest = room - len(old)
    return {**result, "tail": head + between + old + after + tail[-rest:]}


def _declared(choice: Choice) -> dict[str, Any] | None:
    """The command's resource declaration as the hub places a run by it (`agent_hub.capacity.starts.run_classes`):
    its cores, and its RAM and disk where it names them; None without a declaration."""
    need = choice.need
    if need is None:
        return None
    return {"cpus": need.cpus, "memory_mib": need.declared_memory_mib, "disk_gib": need.disk_gib}


def _result_reason(reason: str | None) -> str | None:
    """The contract's reason (`test_run_reason`): a session end or a task close is `cancelled`."""
    if reason in ("session_ended", "task_closed"):
        return "cancelled"
    return reason


def _iso(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"
