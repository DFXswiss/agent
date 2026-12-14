"""The CI area of `agent-runner`: what the CI controller asks over the local socket (spec 16 section 18.1).

No GitHub Actions and no GitHub runner (decision of 2026-11-30): a check is a command of `.agent/ci.json` that the
runner runs itself in a fresh work VM of scope `ci`, like a `test.run` (ADR-080), on the head of a pull request.

| Operation | Body | Answer |
|---|---|---|
| `pull` | `repo`, `number`, `org_id` (optional) | `owner`: task, workgroup, organization and creating session |
| `review` | `repo`, `sha` | `first`: the defect-free Review 1 comment of the head was posted (`full_suite.reviewed`) |
| `capacity` | `size` | `fits`: a CI VM would start now (`can_start`), a lost handover answer or `handover_room` |
| `check` | `owner`, `key`, `archive`, `check` (name, command, cwd, size, timeout_seconds), `head` | `check_id` |
| `result` | `check_id` | `state`; final: `exit_code`, `duration_ms`, `ready_ms`, `summary`, `log`, `reason`, VM, job |
| `cancel` | `check_id`, `reason` | the check ends `cancelled` within one poll |
| `audit` | `task_id`, `target_id` (opaque, `TARGET`), `result`, `detail` | an audit row `ci.job` through the outbox |
| `report` | `owner`, `run`, `head`, `check`, `state`, `reason`, `check_id`, `queued_at` | an event `ci.check` |
| `vms` | - | `vms`: the CI VMs that are not deleted, with their state |
| `browser` | `owner`, `tool`, `arguments` | `url`, `title`, `ok`, `error` of one platform browser action (setup) |
| `app` | `slug` | the app "DFX Agent" whose statuses the merge gate counts (`app_login`, `<slug>[bot]`) |
| `build` | `owner`, `key`, `archive`, `build` (repo, branch, sha, size, timeout_seconds, max_bytes) | `check_id` |
| `budgets` | `budgets`, `apps`, `owners` (ADR-1051) | the hub's shared view of the controller's GitHub budgets |
| `retry` | - | `retry`: the hub's retry schedule of checks (`ci_retry` of the device state) as it came, or None |

- **retry** (contracts/changes/CI-RETRY.md, KONZEPT E-76): the field `ci_retry` of the hub's latest device state,
  handed over unchanged once its shape fits (`schedule_of`: `attempts`, `backoff_s`, `reasons` in their bounds), else
  None - also from an older hub; before the first device state after a start of the runner it refuses `not_ready`
  (not known yet). The area decides nothing about it: the hub chose
  the schedule, the controller carries it out, and without it repeats nothing.

- **build** (ADR-865 section 3, spec 16 section 18.8): the image build of a branch head for a build rule of the
  controller, run like a check (steps 1, 2 and 4 below, the same end states, `result` and `cancel` with its
  `check_id`, joined by `key`) with one difference: the command is never the repository's but the platform's fixed
  command (`build.command`), its time limit the rule's `timeout_seconds`. Once the command passed, the area copies the
  OCI archive (`build.IMAGE_PATH`) out of the VM into a new file of `images` (`area.json`; owner the runner's account,
  group the controller's, the file 0640; created with `O_EXCL | O_NOFOLLOW` and written and hashed through that open
  file only, since the controller's group may write the directory) with at most `max_bytes` bytes - a larger one ends
  the build `error` (`image_too_large`), a copy that fails `error` (`image_missing`), and the partial file is removed -
  and the final
  `result` names it: `image` = `{"name", "bytes", "sha256"}` (the file's name in `images`, its size and SHA-256). The
  build gets no credential; the controller reads and deletes the archive. A build is not handed to another device yet:
  an open deviation from rule E-78 (no work is tied to a device), never a property to build on.

- **app**: the controller reads its app's slug from GitHub (`GET /app` with the app's JWT) and names it every tick;
  the area keeps `<slug>[bot]` in memory, so after a restart of the runner the merge gate refuses until the next tick
  names it again. No device file carries it.
- **pull**: a pull request counts only when a session of the platform created it: a succeeded
  `github.create_pull_request` of `runner.operation` with that repository (case-insensitive) and number that did not
  adopt a pull request open already (`result.existing`, D-12), the newest one, else - a
  session of another device - the link that session's runner registered at the hub, read and opened with the
  workgroup key (`ci.links.HubPulls`, spec 16 section 18.6; `hub_unavailable` when the hub cannot answer). The owner
  is that operation's (or link's) task, workgroup and organization, and its session bears the runtime.
- **review**: this device's record of the defect-free Review 1 comment only; the controller reads a Review 1 comment
  posted on another device from GitHub itself (`controller.Controller._reviewed`).
- **check** answers at once; a check with the same `key` that runs or ran within `KEEP_S` is joined (a restarted
  controller asks again) unless the controller cancelled it as `superseded` (the head or the base's definition came
  back, so the check is wanted again) or `stopped` (`NOT_JOINED`), else the new check runs in its own task of the
  area:
  1. a fresh VM (`WorkVms.obtain` with scope `ci` and kind `ci`: the warm pool, else the device's queue and admission
     and a cold clone; an organization without credit gets none). Its row names the owner, so its runtime is billed
     along the pull request's chain (decision D-13). The bearer is a stand-in of the owner's session (`bearer`). A
     refusal ends the check `error` with the refusal's own code (`upstream_error`, `device_short`, `timeout`, ...; the
     task volume's `volume_failed` instead of `workvm_unavailable`), so its status names the real fault;
  2. the head archive `<spool>/<archive>` (written by the controller, `.tar.gz` of GitHub's tarball) is unpacked into
     `/workspace` (`UNPACK_SCRIPT`, the top directory of GitHub's archive stripped);
  3. the command runs with `bash -lc` as root in `/workspace/<cwd>` (the job helper of the work VMs), with the head it
     checks as its environment when the controller named it (the optional `head`: `repo`, `number`, `sha`,
     `base_ref`; `head_env`, ADR-817): `AGENT_CI_REPOSITORY`,
     `AGENT_CI_PULL_REQUEST`, `AGENT_CI_HEAD_SHA` and `AGENT_CI_BASE_REF` - names and numbers the controller read at
     GitHub, no credential - so a command can rebuild the history GitHub's archive leaves out; the area follows
     it every `POLL_S` seconds until it ended, `timeout_seconds` passed on the **host clock** (`timed_out`: the job is
     killed), the credit of the organization was used up (`cancelled`, `credit_exhausted`), the controller cancelled
     it (`cancelled`, e.g. `superseded` by a newer head) or the VM stopped answering (`error`, `vm_lost`).
     **A poll that gets no answer does not end the check** (HOT-45, like a test run, `testrun.LOST_SECONDS`): under
     full load - several checks of one head start together and each fills its VM - one `limactl shell` call may take
     longer than its budget. The area asks again every `POLL_S` seconds and reports the silence to the work VMs
     (`WorkVms.unheard`: their alarm after `UNRESPONSIVE_SECONDS`); only after `LOST_S` seconds without any answer
     (log line `runner.ci unresponsive check_id= silent_s=`) does the check end `vm_lost`. It ends `vm_lost` at once
     when the VM no longer knows the job (`workvm_job_unknown`) or its row is no longer `running` (the VM was deleted
     or stopped meanwhile), `cancelled` at once on a cancel or used-up credit, and `timed_out` at its time limit;
  4. **always**: the output is stored as an encrypted log of the owner's task (`capture`, like a work VM job's: its
     `ref` is the job ID `j-<12 hex>`, 04-crypto.md section 4.12; the commit status never carries output) and the VM is
     deleted - in a `finally`, shielded from cancellation. The state is `passed` (exit code 0), `failed`, `timed_out`,
     `cancelled` or `error`.
- **report** (ADR-691): one state of one check for the page of the head on agent.dfx.swiss - an event `ci.check` of
  the owner's workgroup, task and session with `ref` = `run` (the head as the controller follows it; `head` names its
  `repo`, `number` and `sha`), sealed and signed like every event of this device (`emit`). The controller names the
  head, the check, its state (`REPORT_STATES`: also `held` for Review 1 and `superseded`), the reason and when the head
  was queued; everything the area knows itself it takes from its own record of `check_id` - start and end, duration,
  exit code, the summary counts, the log reference and the job ID the log names (`job_id`) - and a `check_id` of
  another owner or check is refused. A final report of a check the area has not ended yet (it still keeps the log and
  deletes the VM) is answered `not_ready` (`NOT_READY`) and asked again. A reason off the closed list is `other`. No
  command, no environment and no line of output goes into the event.
- A final result stays readable for `KEEP_S` seconds. After a restart of the runner every check is gone (`result`
  answers `not_found`) and the work VM reconciliation deletes the VMs left over; the controller marks the status
  `error` and never repeats a check silently (decision D-14, the takeover of running VMs, is open): it runs one again
  only by the hub's schedule (**retry**), with a new key and a visible `pending` "retry <n>/<attempts>" status.
- **browser** acts only for the open main session of a task that the workgroup's latest verified `settings.workgroup`
  names in `fixed_tasks` (CI-04) and that this device runs; any other `owner` is refused `owner_not_fixed`.

**A device short of room** (ADR-631 section 8, `agent_runner.handover.ci`): `capacity` stays a probe - beyond the
admission it answers `fits` only while the hub lists `handover_room` (this device is short and another one has room).
When the hub sends `capacity_move` and the admission would not start a check's VM now, `check` hands the check with
the controller's head archive through the hub to a device with room (the owner resolved here with `pull` as today);
`result` then answers from the hub's listing (`not_found` once the target lost a started check in a restart), and
`cancel` is forwarded. When the hub takes no handover (`target: null`, or the handover failed), `check` refuses with
`handover_deferred` (the hub released the copy, kept): the controller keeps the check queued, and `capacity` answers
`fits: False` for that size for `DEFER_S` seconds or until the hint comes on again - except after a handover whose
answer was lost (`CiHandover.unanswered`): no back-off, `capacity` answers `fits` for its size whatever the hint
(`CiHandover.waiting`), and the next `check` of the key sends it again with the same handover ID before the admission
decides (`CiHandover.repeat`), or joins it once the hub lists it, also ended (it takes the target's result); one the
hub has not listed in a device state received `handover.ci.KEPT_S` after its last lost send is dropped (never booked),
and its size no longer fits; one listed open whose key no `check` asks for `handover.ci.UNASKED_S` is cancelled
`superseded` (this area never stored the refused check, so no controller `cancel` reaches it); only a repeat the hub
refuses (`4xx`, then cancelled) or answers without a target ends it, and the check is then decided as a new one - so it
never runs twice. Another check of that size, which `capacity` lets through while such a handover is kept, is not handed
while the hint is off or its size backs off (`handover_deferred`, no request). A check whose owner's
session is not in this runner's own records (`runner.session`: a session of another device, which `pull` resolved
through the hub's pull links, spec 16 section 18.6 - decided from the records, so also after a restart of the runner
while the controller kept its heads) is never handed - the hub hands only checks of the calling device's own sessions
(`403`, which refuses a check the same way): `check` refuses it with `handover_deferred` but sets no back-off, so it
stays queued at the controller (never in this device's VM queue, which ends after `WORKVM_QUEUE_SECONDS`), and it
starts here once the admission would start its VM. Behind any `handover_deferred` the controller still sends the other
checks of the same and earlier heads (this area hands those of its size as usual), while the checks of later heads stay
queued at the controller until it starts (strict order, ADR-817: no later head takes the room it waits for). The hub
hands checks
only to devices that announce a CI area (feature `ci.checks`, `agent_runner.sync.ws.features`). A handed check that is
`gone` without `started_at` never ran there (a target without a CI area after all, the hub expired its booking, or
one whose copy it cannot read now: `restore_failed`, `context_unavailable`): it is taken back and waits here like a
check the admission would not start - `result` answers `queued`, and a later `result` or `check` of it starts it once
`can_start` holds, never before (it was handed because this device is short; its VM queue would end it `error` after
`WORKVM_QUEUE_SECONDS`); a cancel ends it `cancelled` at once. The device with room runs a handed check with `take`
like a local one and reports `running` and `ended`; `cancel_handed` ends it on a forwarded cancel. The sealed
`spec.json` carries the controller's head next to the check (`head`), so `take` gives the command the same `AGENT_CI_*`
as step 3 (`head_env`: an invalid head is refused like an invalid spec, a payload of an older source without a head
runs without them). A cancel of a
handed check is forwarded (`CiHandover.cancel` repeats a failed one) and the check is pruned `KEEP_S` after it. A
**report** of a handed check takes its facts from the hub's listing (`_facts`): `started_at` is the hub time the target
reported it `running` (`CiHandover.started`), and once it ended the duration, exit code, counts and log are the
target's result; that result names no job, so the event names no `job_id`. The controller sets the commit status as
today.

Every step is a log line with IDs only (`runner.ci ...`); refusals and failures never carry the request's content.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, cast

from psycopg.rows import dict_row

from agent_runner import bulkio
from agent_runner.admission import CI
from agent_runner.ci.build import COPY_SCRIPT, IMAGE_PATH
from agent_runner.ci.build import SHA as BUILD_SHA
from agent_runner.ci.build import command as build_command
from agent_runner.ci.definition import COMMAND_MAX, CWD, NAME, TIMEOUT_MAX, TIMEOUT_MIN
from agent_runner.ci.github import REF
from agent_runner.ci.link import LinkRefused
from agent_runner.ci.repos import repo_name
from agent_runner.ci.setup import SLUG
from agent_runner.crypto.encoding import format_time
from agent_runner.handover.ci import Forbidden
from agent_runner.handover.objects import Owner as HandedOwner
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sessions import records as session_records
from agent_runner.sessions.records import LocalSession, known_ids
from agent_runner.workvm import full_suite, jobmemory, jobs, records
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import CI_SCOPE, SIZES, SYNC_TIMEOUT, WORKSPACE, CallFailed, Identity, WorkVms
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.testrun import ANSWER_MARGIN, LOST_SECONDS, TAIL_CHARS, Capture, summarize

POLL_S = 5.0
LOST_S = LOST_SECONDS
"""A check ends `error` (`vm_lost`) only when its VM gave no answer at all for this long (HOT-45, like a test run)."""
KEEP_S = 3600.0
CAPTURE_TIMEOUT = 300.0
NUMBER_MAX = 2**31 - 1
UNPACK_SCRIPT = 'umask 022 && mkdir -p "$1" && exec tar -xz --no-same-owner --strip-components=1 -f - -C "$1"'
ARCHIVE = re.compile(r"[A-Za-z0-9_-]{1,120}\.tar\.gz")
DEFERRED = "handover_deferred"
"""A check the hub would not take now: the controller keeps it queued (not `error`), ADR-631 section 8."""
DEFER_S = 300.0
"""After a refused handover `capacity` answers `fits: False` for that size for this long, unless the hint
`handover_room` came on again (`CiHandover.room_epoch`): the hint may disagree with the decision for one task
(`agent_hub.handover.target.room_hint`), and the controller asks every few seconds."""
CHECK_ID = re.compile(r"ck-[0-9a-f]{12}")
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
KEY = re.compile(r"[A-Za-z0-9._/#@-]{1,400}")
"""The controller's key of a check (repository, pull request, head, digest of the definition, name): a second `check`
with it joins."""
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
TARGET = re.compile(r"ci:[0-9a-f]{24}(?::[0-9a-f]{8})?")
"""The controller's opaque audit target of a head or check (`controller.target_of`); nothing else reaches the hub."""
SUPERSEDED = "superseded"
STOPPED = "stopped"
CANCEL_REASONS = frozenset({SUPERSEDED, "closed", STOPPED})
NOT_JOINED = frozenset({SUPERSEDED, STOPPED})
"""The cancel reasons after which a `check` of the same key runs anew instead of joining: the head or the base's
definition came back (`superseded`), or the controller stopped the check (`stopped`: a light check of a pull request
that became a draft without the label `ci`, or a head refused after a restart). The controller starts a stopped light
check again under a new key (`Run.attempt`), but a restarted controller that no longer knows the attempts of a check
that ended asks for the first key again (post-merge Review 1 of #895): joining would hand it the stopped check's
`cancelled` instead of a result."""
RESULTS = frozenset({"ok", "denied", "failed"})
DETAIL_KEYS = ("stage", "event", "basis", "reason", "result", "size", "duration_ms", "workvm_id", "job_id")
"""The keys of a `ci.job` detail; `job_id` (JOB-TIMELINE) may be absent (a controller of an earlier version)."""
FINAL = frozenset({"passed", "failed", "timed_out", "cancelled", "error"})
BROWSER_TOOLS = frozenset({"browser_navigate", "browser_evaluate", "browser_click", "browser_snapshot", "browser_wait"})
"""The actions `agent-ci setup` needs; never typing, uploads or downloads."""
REPORT_KIND = "ci.check"
NOT_READY = "not_ready"
"""The answer to a final report of a check the area has not ended yet (it still keeps the log): ask again."""
REPORT_STATES = frozenset({"held", "queued", "running", "superseded"}) | FINAL
"""The states of a `ci.check` event (`contracts/events/objects.json#/$defs/body_ci_check`)."""
REPORT_FINAL = REPORT_STATES - {"held", "queued", "running"}
REPORT_REASONS = frozenset(
    {
        "superseded",
        "closed",
        "stopped",
        "cancelled",
        "credit_exhausted",
        "vm_lost",
        "transfer_failed",
        "start_failed",
        "workvm_unavailable",
        "timeout",
        "limit_exceeded",
        "runner_restarted",
        "archive_missing",
        "checks_unavailable",
    }
)
"""The closed reasons of a `ci.check` event; any other code is reported as `other`."""
BUILD_NAME = "build"
"""The name of a build's spec (`Spec.name`): a build is not a check of `.agent/ci.json`."""
BUILD_MAX_BYTES = (1024**2, 64 * 1024**3)
"""The bounds of a build's `max_bytes` (`repos.BUILD_MAX_BYTES_RANGE`)."""
IMAGE_COPY_TIMEOUT = 1800.0
"""Seconds for copying an image archive out of its VM."""
IMAGE_TOO_LARGE, IMAGE_MISSING = "image_too_large", "image_missing"
IMAGE_FILE = re.compile(r"[0-9a-f]{24}\.tar")
"""The name of an image archive in `images` (`Area.build`)."""
REASON = re.compile(r"[a-z_]{1,40}")
SCHEDULE_REASON = re.compile(r"[a-z][a-z0-9_]{0,39}")
"""A reason of the hub's retry schedule, exactly the contract's pattern (`ci_retry.reasons` of
`contracts/api/device-state.response.json`): `schedule_of` refuses a schedule only for a reason the hub could not
have sent, never for one it may send (a digit)."""
TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z")
"""The contracts' time (`crypto.encoding.format_time`)."""


@dataclass(frozen=True)
class Owner:
    """The task a check runs for, its workgroup and organization, and the session that bears its runtime."""

    org_id: str
    wg_id: str
    task_id: str
    session_id: str

    def body(self) -> dict[str, str]:
        return {"org_id": self.org_id, "wg_id": self.wg_id, "task_id": self.task_id, "session_id": self.session_id}


def owner_of(value: object) -> Owner:
    if not isinstance(value, dict):
        raise LinkRefused("request_invalid")
    ids = [value.get(key) for key in ("org_id", "wg_id", "task_id", "session_id")]
    if not all(isinstance(ident, str) and UUID.fullmatch(ident) for ident in ids):
        raise LinkRefused("request_invalid")
    return Owner(*(str(ident) for ident in ids))


def bearer(owner: Owner, at: datetime) -> LocalSession:
    """The stand-in session of a CI VM's owner: the work VM machinery reads its IDs (task, organization, workgroup,
    session) and nothing else of a CI VM's session."""
    return LocalSession(
        id=owner.session_id,
        task_id=owner.task_id,
        org_id=owner.org_id,
        wg_id=owner.wg_id,
        vm_id=None,
        parent_id=None,
        depth=0,
        state="working",
        claude_session_id=None,
        model_access=None,
        model_id=None,
        owner_id=None,
        created_at=at,
        ready_at=None,
        ended_at=None,
    )


@dataclass(frozen=True)
class Spec:
    """One check as the controller sends it (`definition.Check`)."""

    name: str
    command: str
    cwd: str
    size: str
    timeout_seconds: int


def spec_of(value: object) -> Spec:
    if not isinstance(value, dict):
        raise LinkRefused("request_invalid")
    name, command, cwd, size, timeout = (
        value.get(key) for key in ("name", "command", "cwd", "size", "timeout_seconds")
    )
    if (
        not isinstance(name, str)
        or NAME.fullmatch(name) is None
        or not isinstance(command, str)
        or not 0 < len(command) <= COMMAND_MAX
        or "\x00" in command
        or not isinstance(cwd, str)
        or (cwd != "." and (CWD.fullmatch(cwd) is None or cwd.startswith("/") or ".." in cwd.split("/")))
        or size not in SIZES
        or not isinstance(timeout, int)
        or isinstance(timeout, bool)
        or not TIMEOUT_MIN <= timeout <= TIMEOUT_MAX
    ):
        raise LinkRefused("request_invalid")
    return Spec(name, command, cwd, str(size), timeout)


def _create_image(path: Path) -> BinaryIO:
    """The new, empty file of a build's archive, open for writing and reading (0640; in `images` it gets the group of
    the controller's account). `images` is writable by the controller's group, so the file is never opened by its name
    again: `O_EXCL | O_NOFOLLOW` here, then the copy writes and the digest reads through this file (module docstring,
    **build**)."""
    handle = os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640), "w+b")
    os.fchmod(handle.fileno(), 0o640)
    return handle


def _digest_image(handle: BinaryIO) -> tuple[int, str]:
    """The size and SHA-256 of a build's archive, read in pieces from its open file."""
    digest, size = hashlib.sha256(), 0
    handle.seek(0)
    while piece := handle.read(1024 * 1024):
        digest.update(piece)
        size += len(piece)
    return size, digest.hexdigest()


ATTEMPTS_MAX = 10
"""The contract's largest `attempts` of `ci_retry` (`contracts/api/device-state.response.json`)."""
BACKOFF_MAX_S = 3600
"""The contract's largest value of `backoff_s` of `ci_retry`: no wait the hub can send is longer, so a wait the
controller's ledger keeps is never waited longer either (`Controller._resume`)."""


def _count(value: object, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def schedule_of(value: object) -> dict[str, Any] | None:
    """The hub's field `ci_retry` (`contracts/api/device-state.response.json`) when its shape fits the contract - the
    bounds are the contract's, so a field the hub could not have sent is not handed on - else None (module docstring,
    **retry**). It is passed on as it came: which reasons, how many runs and how long between them is the hub's."""
    if not isinstance(value, Mapping):
        return None
    runs, waits, reasons = value.get("attempts"), value.get("backoff_s"), value.get("reasons")
    if (
        value.get("api") != 1
        or not _count(runs, 1, ATTEMPTS_MAX)
        or not isinstance(waits, list)
        or not 1 <= len(waits) <= ATTEMPTS_MAX - 1
        or not all(_count(wait, 0, BACKOFF_MAX_S) for wait in waits)
        or not isinstance(reasons, list)
        or not 1 <= len(reasons) <= 32
        or not all(isinstance(reason, str) and SCHEDULE_REASON.fullmatch(reason) for reason in reasons)
    ):
        return None
    return {"attempts": runs, "backoff_s": list(waits), "reasons": list(reasons)}


HEAD_KEYS = ("repo", "number", "sha", "base_ref")
"""The head a check runs on as the controller names it (`head_env`)."""


def head_env(value: object) -> tuple[tuple[str, str], ...]:
    """The environment of a check's command from the head the controller names (module docstring step 3); none when it
    names none (an older controller). Every value is checked, so nothing but a repository name, a number, a commit SHA
    and a branch name reaches the VM."""
    if value is None:
        return ()
    if not isinstance(value, dict):
        raise LinkRefused("request_invalid")
    repo, number, sha, base = (value.get(key) for key in HEAD_KEYS)
    # the base branch by the controller's own rule for it (`github.REF`), so every head it accepts is one this takes
    if (
        repo_name(repo) is None
        or not isinstance(number, int)
        or isinstance(number, bool)
        or not 1 <= number <= NUMBER_MAX
        or not isinstance(sha, str)
        or SHA.fullmatch(sha) is None
        or not isinstance(base, str)
        or REF.fullmatch(base) is None
    ):
        raise LinkRefused("request_invalid")
    return (
        ("AGENT_CI_REPOSITORY", str(repo)),
        ("AGENT_CI_PULL_REQUEST", str(number)),
        ("AGENT_CI_HEAD_SHA", sha),
        ("AGENT_CI_BASE_REF", str(base)),
    )


@dataclass
class Check:
    check_id: str
    key: str
    owner: Owner
    spec: Spec
    archive: Path
    env: tuple[tuple[str, str], ...] = ()
    """The command's environment (`head_env`)."""
    head: dict[str, Any] | None = None
    """The head the controller named (`HEAD_KEYS`), handed with the check so the target builds the same `env`."""
    state: str = "queued"
    reason: str | None = None
    exit_code: int | None = None
    duration_ms: int = 0
    ready_ms: int | None = None
    output_bytes: int = 0
    summary: dict[str, int | None] | None = None
    log: dict[str, Any] | None = None
    workvm_id: str | None = None
    job_id: str | None = None
    job_started_at: datetime | None = None
    """When the job started (the runner's clock), the start of its timeline's window (JOB-TIMELINE)."""
    cancel: str | None = None
    ended_at: float | None = None
    task: asyncio.Task[None] | None = None
    started: str | None = None
    """When the check's VM was ready and its command began (wall clock, `format_time`)."""
    finished: str | None = None
    """When the check ended (wall clock, `format_time`)."""
    handover_id: str | None = None
    """ADR-631 section 8: the check was handed to another device; its answers come from the hub."""
    taken_for: str | None = None
    """ADR-631 section 8: this device runs the check another device handed over (`Area.take`)."""
    report: Callable[[str, Mapping[str, Any]], Awaitable[None]] | None = None
    """Reports `running` and `ended` of a taken check to the hub."""
    image_max: int | None = None
    """A build (`Area.build`): the bound of its image archive; None: a check."""
    image_target: Path | None = None
    """A build: the file of `images` its archive is copied into."""
    image: dict[str, Any] | None = None
    """A build that passed: the archive's `name`, `bytes` and `sha256` (`Area.build`)."""

    def end(self, state: str, *, reason: str | None = None, exit_code: int | None = None) -> None:
        self.state, self.reason, self.exit_code = state, reason, exit_code

    def answer(self) -> dict[str, Any]:
        final = self.state in FINAL
        answer = {
            "state": self.state,
            "exit_code": self.exit_code if final else None,
            "duration_ms": self.duration_ms,
            "ready_ms": self.ready_ms,
            "summary": self.summary if final else None,
            "log": self.log if final else None,
            "reason": self.reason if final else None,
            "workvm_id": self.workvm_id,
            "job_id": self.job_id,
        }
        if self.image_max is not None:  # a build: the answer of a check stays as it is
            answer["image"] = self.image if final else None
        return answer


@dataclass
class Area:
    workvms: WorkVms
    enqueue_audit: Callable[[Mapping[str, Any]], Awaitable[None]]
    log: Callable[[str], None]
    spool: Path | None = None
    """The controller's spool of head archives (`area.json`); None: no checks on this device."""
    capture: Capture | None = None
    """Stores a check's output as an encrypted log (`workvm.service.Capturer`); None: no log."""
    clock: Callable[[], float] = time.monotonic
    poll_s: float = POLL_S
    lost_s: float = LOST_S
    keep_s: float = KEEP_S
    checks: dict[str, Check] = field(default_factory=dict)
    browsers: Any = None
    """The device's platform browser (`workvm.browser.Browsers`) for `agent-ci setup`; None: not offered."""
    env: Any = None
    """The session environment the browser calls run with."""
    handover: Any = None
    """ADR-631 section 8: the handover of checks to a device with room (`agent_runner.handover.ci.CiHandover`); None:
    every check runs here."""
    defer_s: float = DEFER_S
    _deferred: dict[str, tuple[float, int]] = field(default_factory=dict)
    """ADR-631 section 8: size -> clock and hint epoch of the last refused handover (the back-off of `capacity`)."""
    _keys: dict[str, tuple[asyncio.Lock, int]] = field(default_factory=dict)
    """Key -> the lock a `check` of it holds across its handover and the number of `check` calls that hold or wait for
    it (`check`)."""
    _reports: set[asyncio.Future[None]] = field(default_factory=set)
    """Reports of taken checks cancelled before they began, each held only until it ran (its done callback removes
    it)."""
    app_login: str | None = None
    """`<slug>[bot]` of the app "DFX Agent" the controller named (`app`); None until it did."""
    pulls: Any = None
    """The pull requests other devices' sessions created (`ci.links.HubPulls`, spec 16 section 18.6); None: only this
    device's records count."""
    emit: Callable[[Owner, str, Mapping[str, Any]], Awaitable[None]] | None = None
    """Writes an event `ci.check` of the owner's session with `ref` = the run (`report`); None: no reports."""
    images: Path | None = None
    """Where a build's image archive goes (`area.json`, ADR-865); None: no builds on this device."""
    budgets: Callable[[Mapping[str, Any]], Awaitable[Mapping[str, Any] | None]] | None = None
    """Sends the controller's GitHub budgets to the hub and answers its view (`github.budgets.exchange`, ADR-1051);
    None: not offered (`unknown_op`)."""

    @property
    def db(self) -> Any:
        return self.workvms.deps.db

    async def handle(self, op: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        handlers: dict[str, Callable[[Mapping[str, Any]], Awaitable[Mapping[str, Any]]]] = {
            "pull": self.pull,
            "review": self.review,
            "capacity": self.capacity,
            "check": self.check,
            "result": self.result,
            "cancel": self.cancel,
            "audit": self.audit,
            "report": self.report,
            "vms": self.vms,
            "browser": self.browser,
            "app": self.app,
            "build": self.build,
            "budgets": self.github_budgets,
            "retry": self.retry,
        }
        handler = handlers.get(op)
        if handler is None:
            raise LinkRefused("unknown_op")
        return await handler(body)

    async def github_budgets(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """The controller's GitHub budgets, its App's webhook events and the open pull requests per owner to the hub
        (`github.budgets.exchange`, which raises the alarms); the hub's answer. `hub_unavailable` when the hub did not
        take it, `request_invalid` for a body without the three lists."""
        if self.budgets is None:
            raise LinkRefused("unknown_op")
        if not all(isinstance(body.get(name), list) for name in ("budgets", "apps", "owners")):
            raise LinkRefused("request_invalid")
        answer = await self.budgets({name: body[name] for name in ("budgets", "apps", "owners")})
        if answer is None:
            raise LinkRefused("hub_unavailable")
        return dict(answer)

    # -- lookups ---------------------------------------------------------------------------------------------------

    async def pull(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """The owner of the `github.create_pull_request` operation of this device that opened the pull request; a
        request that only found it already open (`existing`, `github/pulls.py`) is not its creator and never takes it
        over (D-12). Of several that opened one, the newest counts: a repository name reused after a deletion or a
        rename numbers its pull requests anew."""
        repo, number, org = repo_name(body.get("repo")), body.get("number"), body.get("org_id")
        if repo is None or not isinstance(number, int) or isinstance(number, bool) or not 0 < number <= NUMBER_MAX:
            raise LinkRefused("request_invalid")
        if org is not None and (not isinstance(org, str) or UUID.fullmatch(org) is None):
            raise LinkRefused("request_invalid")
        async with self.db.connection() as conn:
            cursor = conn.cursor(row_factory=dict_row)
            await cursor.execute(
                "SELECT org_id::text, wg_id::text, task_id::text, session_id::text FROM runner.operation"
                " WHERE type = 'github.create_pull_request' AND state = 'succeeded' AND org_id IS NOT NULL"
                " AND (result->'existing') IS DISTINCT FROM 'true'::jsonb"
                " AND jsonb_typeof(params->'repo') = 'string' AND lower(params->>'repo') = lower(%s)"
                " AND jsonb_typeof(result->'number') = 'number' AND (result->>'number')::bigint = %s"
                " ORDER BY updated_at DESC, id LIMIT 1",
                (repo, number),
            )
            row = await cursor.fetchone()
        if row is not None:
            return {"owner": Owner(row["org_id"], row["wg_id"], row["task_id"], row["session_id"]).body()}
        found = None if self.pulls is None else await self.pulls.find(repo, number, org)
        return {"owner": None if found is None else found.body()}

    async def review(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        repo, sha = repo_name(body.get("repo")), body.get("sha")
        if repo is None or not isinstance(sha, str) or SHA.fullmatch(sha) is None:
            raise LinkRefused("request_invalid")
        async with self.db.connection() as conn:
            return {"first": await full_suite.reviewed(conn, repo, sha)}

    async def capacity(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        size = body.get("size")
        if size not in SIZES:
            raise LinkRefused("request_invalid")
        if await self.workvms.can_start(str(size), kind=CI):
            return {"fits": True}
        if self.handover is not None and self.handover.waiting(str(size)):
            return {"fits": True}  # a handover of this size whose answer was lost: the next `check` sends it again
        # ADR-631 section 8: the hub hints that another device would take the check now (`handover_room`); `check`
        # hands it over, and a refused handover leaves it queued at the controller (`DEFERRED`)
        if self.handover is None or not self.handover.room() or self._held(str(size)):
            return {"fits": False}  # a held size: the hub refused it under the same hint, no upload per tick
        return {"fits": True}

    def _held(self, size: str) -> bool:
        """The hub refused a check of `size` within `defer_s` under the same hint (`DEFER_S`)."""
        held = self._deferred.get(size)
        return held is not None and self.clock() - held[0] < self.defer_s and held[1] == self.handover.room_epoch

    async def app(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        slug = body.get("slug")
        if not isinstance(slug, str) or SLUG.fullmatch(slug) is None:
            raise LinkRefused("request_invalid")
        self.app_login = f"{slug}[bot]"
        return {}

    async def retry(self, _body: Mapping[str, Any]) -> Mapping[str, Any]:
        """The hub's retry schedule of checks as the latest device state carries it (module docstring, **retry**).
        Before the first device state after a start of the runner (`desired` None) the answer is not known yet: the
        refusal `not_ready`, so the controller judges no `error` end without the hub's schedule (Review 1 of #1061)."""
        if self.env is None:
            return {"retry": None}
        desired = getattr(self.env, "desired", None)
        if desired is None:
            raise LinkRefused(NOT_READY)
        found = desired.get("ci_retry") if isinstance(desired, Mapping) else None
        return {"retry": schedule_of(found)}

    async def vms(self, _body: Mapping[str, Any]) -> Mapping[str, Any]:
        found = [vm for vm in await records.live(self.db) if vm.scope == CI_SCOPE]
        return {"vms": [{"workvm_id": vm.id, "state": vm.state} for vm in found]}

    # -- checks ----------------------------------------------------------------------------------------------------

    def _prune(self) -> None:
        now = self.clock()
        for ident, found in list(self.checks.items()):
            if found.ended_at is not None and now - found.ended_at >= self.keep_s:
                del self.checks[ident]

    def _check_of(self, body: Mapping[str, Any]) -> Check:
        ident = body.get("check_id")
        if not isinstance(ident, str) or CHECK_ID.fullmatch(ident) is None:
            raise LinkRefused("request_invalid")
        found = self.checks.get(ident)
        if found is None:
            raise LinkRefused("not_found")
        return found

    async def check(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        owner, spec, archive = owner_of(body.get("owner")), spec_of(body.get("check")), body.get("archive")
        head = body.get("head")
        head_env(head)  # refused before anything else; a head it takes is a dict with every key of `HEAD_KEYS`
        facts = {name: head[name] for name in HEAD_KEYS} if isinstance(head, dict) else None
        key = body.get("key")
        if (
            not isinstance(archive, str)
            or ARCHIVE.fullmatch(archive) is None
            or not isinstance(key, str)
            or KEY.fullmatch(key) is None
        ):
            raise LinkRefused("request_invalid")
        if self.spool is None:
            raise LinkRefused("checks_unavailable")
        spool = self.spool
        # the key is reserved across the awaited `_hand`: a second `check` of it (a controller that asks again before
        # the first answer) waits and then joins the check, so it is never handed or started twice; a refusal
        # (`handover_deferred`) releases the key with nothing kept, and the next `check` tries anew
        return await self._locked(key, lambda: self._check(key, owner, spec, spool / archive, facts))

    async def _locked(self, key: str, work: Callable[[], Awaitable[Mapping[str, Any]]]) -> Mapping[str, Any]:
        """`work` while it holds the key (`check`, `build`): a second call of the key waits and then joins."""
        lock, users = self._keys.get(key, (asyncio.Lock(), 0))
        self._keys[key] = (lock, users + 1)
        try:
            async with lock:
                return await work()
        finally:
            users = self._keys[key][1] - 1
            if users:
                self._keys[key] = (lock, users)
            else:
                del self._keys[key]

    async def build(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """An image build of a branch head (module docstring, **build**, ADR-865)."""
        owner, spec, archive, key = owner_of(body.get("owner")), body.get("build"), body.get("archive"), body.get("key")
        if not isinstance(spec, dict):
            raise LinkRefused("request_invalid")
        repo, branch, sha, size, timeout, limit = (
            spec.get(name) for name in ("repo", "branch", "sha", "size", "timeout_seconds", "max_bytes")
        )
        if (
            repo_name(repo) is None
            or not isinstance(branch, str)
            or REF.fullmatch(branch) is None
            or not isinstance(sha, str)
            or BUILD_SHA.fullmatch(sha) is None
            or size not in SIZES
            or not isinstance(timeout, int)
            or isinstance(timeout, bool)
            or not TIMEOUT_MIN <= timeout <= TIMEOUT_MAX
            or not isinstance(limit, int)
            or isinstance(limit, bool)
            or not BUILD_MAX_BYTES[0] <= limit <= BUILD_MAX_BYTES[1]
            or not isinstance(archive, str)
            or ARCHIVE.fullmatch(archive) is None
            or not isinstance(key, str)
            or KEY.fullmatch(key) is None
        ):
            raise LinkRefused("request_invalid")
        if self.spool is None or self.images is None:
            raise LinkRefused("builds_unavailable")
        spool, images = self.spool, self.images
        task = Spec(BUILD_NAME, build_command(sha), ".", str(size), timeout)
        return await self._locked(
            key, lambda: self._build(key, owner, task, path=spool / archive, images=images, limit=limit)
        )

    async def _build(
        self, key: str, owner: Owner, spec: Spec, *, path: Path, images: Path, limit: int
    ) -> Mapping[str, Any]:
        """`build` while it holds the key: a build of the key that runs or ran is joined (a restarted controller)."""
        self._prune()
        joined = next((found for found in self.checks.values() if found.key == key), None)
        if joined is not None:
            return {"check_id": joined.check_id}
        if not await bulkio.run(path.is_file):
            raise LinkRefused("archive_missing")
        found = Check(
            "ck-" + secrets.token_hex(6),
            key,
            owner,
            spec,
            path,
            image_max=limit,
            image_target=images / f"{secrets.token_hex(12)}.tar",
        )
        self.checks[found.check_id] = found
        self._start(found)
        self.log(f"runner.ci build_started check_id={found.check_id} task_id={owner.task_id}")
        return {"check_id": found.check_id}

    async def _check(
        self, key: str, owner: Owner, spec: Spec, path: Path, head: dict[str, Any] | None
    ) -> Mapping[str, Any]:
        """`check` while it holds the key; `head` as `check` took it (`head_env`)."""
        self._prune()
        # a restarted controller asks again for a check that runs or ran; one it superseded is wanted again (the head
        # or the base's definition came back) and runs anew, and so does one it stopped (`NOT_JOINED`)
        kept = (found for found in self.checks.values() if found.key == key and found.cancel not in NOT_JOINED)
        joined = next(kept, None)
        if joined is not None:
            await self._resume(joined)
            return {"check_id": joined.check_id}
        if not await bulkio.run(path.is_file):
            raise LinkRefused("archive_missing")
        found = Check("ck-" + secrets.token_hex(6), key, owner, spec, path, head_env(head), head)
        handed = await self._hand(found)
        self.checks[found.check_id] = found
        if handed is not None:
            found.handover_id = handed
            self.log(f"runner.ci check_handed check_id={found.check_id} handover_id={handed}")
            return {"check_id": found.check_id}
        self._start(found)
        self.log(f"runner.ci check_started check_id={found.check_id} task_id={owner.task_id}")
        return {"check_id": found.check_id}

    def _start(self, found: Check) -> None:
        found.task = asyncio.ensure_future(self._run(found))
        found.task.add_done_callback(lambda task: self._settled(found, task))

    async def _hand(self, found: Check) -> str | None:
        """ADR-631 section 8: a check whose VM the admission would not start now is handed to a device with room when
        the hub has one (`agent_runner.handover.ci`); None: it runs here."""
        if self.handover is None:
            return None
        if self.handover.unanswered(found.key):
            # a handover of its key whose answer was lost goes first, before the admission decides: the hub may hold
            # its booking, so it is sent again (or joined once listed) and never cancelled for a check started here
            repeated = cast(str | None, await self.handover.repeat(found.key))
            if repeated is not None:
                self._deferred.pop(found.spec.size, None)
                return repeated
            if self.handover.unanswered(found.key):  # lost again: kept, no back-off, the next `check` repeats it
                self.log(f"runner.ci check_deferred check_id={found.check_id} reason=unanswered")
                raise LinkRefused(DEFERRED)
            # refused (`4xx`: cancelled at the hub) or no target (nothing booked): decided as a new check below
        if await self.workvms.can_start(found.spec.size, kind=CI) or not self.handover.available():
            return None  # it runs here (without handed checks it waits for this device's VM as before ADR-631)
        owner = found.owner
        async with self.db.connection() as conn:
            local = bool(await known_ids(conn, [owner.session_id]))
        if not local:
            # spec 16 section 18.6: the owner's session is none of this device's (the runner's own records, which
            # outlive a restart of the runner and of the controller), and the hub's `room` and `hand` refuse it (403):
            # no request and no back-off of the size, which would delay the handable checks too. It stays queued at
            # the controller (not in this device's VM queue, which would end it `error` after `WORKVM_QUEUE_SECONDS`)
            # and starts here once `can_start` holds (the admission line above)
            self.log(f"runner.ci check_kept check_id={found.check_id} reason=remote_owner")
            raise LinkRefused(DEFERRED)
        size = found.spec.size
        if self.handover.waiting(size) and (not self.handover.room() or self._held(size)):
            # `capacity` let it through for a lost handover of its size only (`CiHandover.waiting`): no hint, or the
            # hub refused this size under the same hint - no request, no upload per tick
            self.log(f"runner.ci check_deferred check_id={found.check_id} reason=no_room")
            raise LinkRefused(DEFERRED)
        try:
            handed = cast(
                str | None,
                await self.handover.hand(
                    HandedOwner(owner.org_id, owner.wg_id, owner.task_id, owner.session_id),
                    # the head goes with the check (`take` gives its command `AGENT_CI_*`); none: an older controller
                    asdict(found.spec) | ({} if found.head is None else {"head": found.head}),
                    found.archive,
                    SIZES[found.spec.size][1],
                    key=found.key,
                ),
            )
        except Forbidden:  # the hub says so after all (403 of `room`): queued at the controller as above, no back-off
            self.log(f"runner.ci check_kept check_id={found.check_id} reason=forbidden")
            raise LinkRefused(DEFERRED) from None
        if handed is None:  # the hub has no device with room (or the handover failed): queued at the controller
            if not self.handover.unanswered(found.key):  # a lost answer is repeated by the next `check`, no back-off
                self._deferred[found.spec.size] = (self.clock(), self.handover.room_epoch)
            self.log(f"runner.ci check_deferred check_id={found.check_id}")
            raise LinkRefused(DEFERRED)
        self._deferred.pop(found.spec.size, None)
        return handed

    async def _resume(self, found: Check) -> None:
        """Start a check taken back from a handover once the admission would start its VM (module docstring)."""
        waiting = found.handover_id is None and found.task is None and found.state == "queued"
        if waiting and await self.workvms.can_start(found.spec.size, kind=CI):
            self._start(found)
            self.log(f"runner.ci check_started check_id={found.check_id} task_id={found.owner.task_id}")

    async def result(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        found = self._check_of(body)
        if found.handover_id is not None and self.handover.never_ran(found.handover_id):
            # no device ran it (a target without a CI area, or a booking the hub expired): it waits here, queued at
            # the controller until `can_start` holds - never in this device's VM queue (module docstring)
            self.log(f"runner.ci check_taken_back check_id={found.check_id} handover_id={found.handover_id}")
            found.handover_id = None
            if found.cancel is not None:
                found.end("cancelled", reason=found.cancel)
                found.ended_at = found.ended_at or self.clock()
        if found.handover_id is None:
            await self._resume(found)
            return found.answer()
        answer = self.handover.answer(found.handover_id)
        if answer is None:  # the target lost it in a restart, or the hub no longer lists it: as a check lost here
            found.ended_at = found.ended_at or self.clock()  # pruned with the ended checks
            raise LinkRefused("not_found")
        if answer.get("state") in FINAL and found.ended_at is None:
            found.ended_at = self.clock()  # pruned after `keep_s` like a local check
        return cast(Mapping[str, Any], answer)

    async def cancel(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        found, reason = self._check_of(body), body.get("reason")
        if reason not in CANCEL_REASONS:
            raise LinkRefused("request_invalid")
        if found.handover_id is not None:
            found.cancel = found.cancel or str(reason)
            await self.handover.cancel(found.handover_id, str(reason))  # repeated by `CiHandover` until it is taken
            found.ended_at = found.ended_at or self.clock()  # pruned after `keep_s` like an ended local check
            return {}
        if found.state not in FINAL:
            found.cancel = found.cancel or str(reason)
            if found.task is None:  # taken back from a handover, waiting for `can_start`: nothing ran
                found.end("cancelled", reason=found.cancel)
                found.ended_at = self.clock()
            elif found.workvm_id is None:
                found.task.cancel()  # still waiting for its VM: nothing ran
        return {}

    def _closed(self, found: Check) -> None:
        """The check ended now: monotonic for `KEEP_S`, wall clock for its report."""
        found.ended_at = self.clock()
        found.finished = format_time(self.workvms.deps.now())

    def _settled(self, found: Check, task: asyncio.Task[None]) -> None:
        """A check whose task was cancelled before it began ends `cancelled` too (nothing ran)."""
        if task.cancelled() and found.state not in FINAL:
            found.end("cancelled", reason=found.cancel or "stopped")
            self._closed(found)
            if found.report is not None:
                future = asyncio.ensure_future(self._report(found, "ended"))
                self._reports.add(future)
                future.add_done_callback(self._reports.discard)

    # -- checks another device handed over (ADR-631 section 8) ---------------------------------------------------

    async def take(
        self,
        handover: str,
        owner: HandedOwner,
        spec: Mapping[str, Any],
        archive: Path,
        report: Callable[[str, Mapping[str, Any]], Awaitable[None]],
    ) -> bool:
        """Run a check another device handed over like a local one (`agent_runner.handover.ci`), with the head the
        source packed next to it as the command's environment (`head_env`; none in the payload of an older source);
        False for a check whose spec or head this runner refuses."""
        try:
            checked = spec_of(dict(spec))
            env = head_env(spec.get("head"))
        except LinkRefused:
            return False
        found = Check(
            "ck-" + secrets.token_hex(6),
            f"handover/{handover}",
            Owner(owner.org_id, owner.wg_id, owner.task_id, owner.session_id),
            checked,
            archive,
            env,
            taken_for=handover,
            report=report,
        )
        self.checks[found.check_id] = found
        self._start(found)
        self.log(f"runner.ci check_taken check_id={found.check_id} handover_id={handover}")
        return True

    def _taken(self, handover: str) -> Check | None:
        return next((found for found in self.checks.values() if found.taken_for == handover), None)

    def taken_answer(self, handover: str) -> Mapping[str, Any]:
        """The answer of a handed check this device runs (`handed` is True)."""
        found = self._taken(handover)
        assert found is not None
        return found.answer()

    def handed(self, handover: str) -> bool:
        """This runner runs (or ran) the handed check."""
        return self._taken(handover) is not None

    def cancel_handed(self, handover: str, reason: str) -> None:
        """The source forwarded the controller's cancel (listed by the hub)."""
        found = self._taken(handover)
        if found is None or found.state in FINAL or found.cancel is not None:
            return
        found.cancel = reason
        if found.workvm_id is None and found.task is not None:
            found.task.cancel()  # still waiting for its VM: nothing ran

    async def _report(self, found: Check, state: str) -> None:
        if found.report is not None:
            await found.report(state, found.answer())

    async def _run(self, found: Check) -> None:
        begun = self.clock()
        try:
            vm = await self.workvms.obtain(
                bearer(found.owner, self.workvms.deps.now()), scope=CI_SCOPE, size=found.spec.size, kind=CI
            )
        except asyncio.CancelledError:
            found.end("cancelled", reason=found.cancel or "stopped")
            self._closed(found)
            await asyncio.shield(self._report(found, "ended"))
            return
        except OperationFailed as failed:
            # the refusal's own code (`upstream_error` of a start that failed, `device_short`, the task volume's
            # `volume_failed` behind `workvm_unavailable`), never one code for all of them: the commit status and the
            # `ci.job` audit name the real fault (the `ci.check` event reports a code off its list as `other`)
            code = failed.cause or failed.code
            found.end("error", reason=code)
            self._closed(found)
            self.log(f"runner.ci vm_refused check_id={found.check_id} code={code}")
            await self._report(found, "ended")
            return
        found.started = format_time(self.workvms.deps.now())
        found.workvm_id, found.ready_ms, found.state = vm.id, int((self.clock() - begun) * 1000), "running"
        self.log(f"runner.ci vm_ready check_id={found.check_id} workvm_id={vm.id} ready_ms={found.ready_ms}")
        try:  # from here on the VM goes on every path, also a cancel during the report of the start
            await self._report(found, "running")
            await self._execute(vm, found)
            if found.image_max is not None and found.state == "passed":
                await self._copy_image(vm, found)
        finally:
            await asyncio.shield(asyncio.ensure_future(self._finish(vm, found)))

    async def _execute(self, vm: WorkVm, found: Check) -> None:  # noqa: PLR0912 - one branch per way a check ends
        shell = self.workvms.deps.shell_for(vm)
        try:
            unpacked = await shell(
                ["sudo", "-n", "/bin/sh", "-c", UNPACK_SCRIPT, "sh", WORKSPACE],
                stdin=found.archive,
                timeout=SYNC_TIMEOUT,
                limit=4096,
            )
        except WorkVmError:
            unpacked = None
        if unpacked is None or unpacked.returncode != 0:
            found.end("error", reason="transfer_failed")
            return
        cwd = WORKSPACE if found.spec.cwd == "." else f"{WORKSPACE}/{found.spec.cwd}"
        job_id = jobs.new_job_id()
        try:
            started = await shell(
                jobs.start_argv(job_id, cwd, found.spec.timeout_seconds),
                stdin=jobs.start_input(
                    found.spec.command, [{"name": name, "value": value} for name, value in found.env], None
                ),
                timeout=30.0,
                limit=4096,
            )
        except WorkVmError:
            started = None
        if started is None or started.returncode != 0:
            found.end("error", reason="start_failed")
            return
        found.job_id, found.job_started_at = job_id, self.workvms.deps.now()
        deadline = self.clock() + found.spec.timeout_seconds
        heard = self.clock()
        while True:
            try:
                piece = jobs.parse_piece(
                    await shell(
                        jobs.wait_argv(job_id, None, 0, self.poll_s),
                        stdin=None,
                        timeout=self.poll_s + ANSWER_MARGIN,
                        limit=jobs.HEADER_LIMIT + 1,
                    ),
                    limit=0,
                )
            except WorkVmError as error:
                now = self.clock()
                if await self._unanswered(vm, found, error, silent=now - heard, late=now >= deadline):
                    return
                await self.workvms.deps.sleep(self.poll_s)
                continue
            heard = self.clock()
            self.workvms.heard(vm)
            found.output_bytes, found.duration_ms = piece.output_bytes, piece.duration_ms
            if piece.state != "running":
                if piece.state == "timed_out":
                    found.end("timed_out")
                elif piece.state == "exited" and piece.exit_code is not None:
                    found.end("passed" if piece.exit_code == 0 else "failed", exit_code=piece.exit_code)
                else:
                    found.end("cancelled", reason="cancelled", exit_code=piece.exit_code)
                return
            stop = found.cancel or ("credit_exhausted" if self.workvms.deps.exhausted(found.owner.org_id) else None)
            if stop is not None or self.clock() >= deadline:
                with contextlib.suppress(WorkVmError):
                    await shell(jobs.kill_argv(job_id, "KILL"), stdin=None, timeout=10.0, limit=4096)
                if stop is None:
                    found.end("timed_out")
                else:
                    found.end("cancelled", reason=stop)
                return
            await asyncio.sleep(0)  # a wait that answered at once still lets the other checks and `cancel` run

    async def _unanswered(self, vm: WorkVm, found: Check, error: WorkVmError, *, silent: float, late: bool) -> bool:
        """A poll without a usable answer; True when the check ended (module docstring step 3, HOT-45). A cancel or
        used-up credit ends it `cancelled` at once, a job the VM no longer knows or a VM whose row is no longer
        `running` `vm_lost` at once; silence only after `lost_s` (the VM may be busy: ask again and raise the alarm),
        or the time limit."""
        stop = found.cancel or ("credit_exhausted" if self.workvms.deps.exhausted(found.owner.org_id) else None)
        if stop is not None:
            found.end("cancelled", reason=stop)
            return True
        current = await records.get(self.db, vm.id)
        if error.code == "workvm_job_unknown" or current is None or current.state != "running":
            found.end("error", reason="vm_lost")
            return True
        await self.workvms.unheard(vm)
        if silent >= self.lost_s:
            self.log(f"runner.ci unresponsive check_id={found.check_id} silent_s={int(silent)}")
            found.end("error", reason="vm_lost")
            return True
        if late:
            found.end("timed_out")
            return True
        return False

    async def _keep(self, vm: WorkVm, found: Check, job_id: str) -> bool:
        """The summary and the stored log of the check's job (no log without output or when the capture fails); False
        when the VM did not answer for the job (HOT-45: its timeline is not asked for then)."""
        shell = self.workvms.deps.shell_for(vm)
        answered = True
        try:
            piece = jobs.parse_piece(
                await shell(
                    jobs.wait_argv(job_id, None, TAIL_CHARS * 4, 0),
                    stdin=None,
                    timeout=30.0,
                    limit=jobs.HEADER_LIMIT + TAIL_CHARS * 4 + 1,
                ),
                limit=TAIL_CHARS * 4,
            )
        except WorkVmError:
            answered = False
        else:
            found.summary = summarize(jobs.text(piece.body)[-TAIL_CHARS:])
            found.output_bytes = max(found.output_bytes, piece.output_bytes)
            found.duration_ms = max(found.duration_ms, piece.duration_ms)
        if found.output_bytes > 0 and self.capture is not None:
            owner = found.owner
            identity = Identity(owner.org_id, owner.wg_id, owner.task_id, owner.session_id)
            try:
                found.log = await asyncio.wait_for(  # the log's ref is the job ID (04-crypto.md section 4.12)
                    self.capture(vm, identity, job_id, found.output_bytes, job_id), CAPTURE_TIMEOUT
                )
            except Exception as error:  # the status keeps the state; the log line keeps the fact
                self.log(f"runner.ci capture_failed check_id={found.check_id} error={type(error).__name__}")
        return answered

    async def _remember(self, vm: WorkVm, found: Check, job_id: str, ended: datetime, *, silent: bool) -> None:
        """The memory timeline of the check's job to the hub before its VM goes (JOB-TIMELINE, `jobmemory`), under
        the session that bears the check: the runner's window is the job's start and `ended` (taken before the log
        capture, which may take minutes); without a start time it began `duration_ms` before `ended`. A VM whose alarm
        is raised, or that did not answer for the job just before (`silent`), is not asked (HOT-45, like
        `WorkVms._remember`): the check has no timeline, and the log line says why."""
        if silent or vm.id in self.workvms.alerted:
            self.log(f"runner.workvm job_memory_missing job_id={job_id} reason=unresponsive")
            return
        started = found.job_started_at or ended - timedelta(milliseconds=found.duration_ms)
        await jobmemory.remember(
            self.workvms.deps.shell_for(vm),
            self.workvms.deps.report_memory,
            self.log,
            job_id=job_id,
            run_id=None,
            workvm_id=vm.id,
            session_id=found.owner.session_id,
            started_at=min(started, ended),
            ended_at=ended,
        )

    async def _copy_image(self, vm: WorkVm, found: Check) -> None:
        """A build that passed: its archive out of the VM into `image_target`, bounded by `image_max` (module docstring,
        **build**); a copy that fails ends the build `error` and `_finish` removes the partial file."""
        assert found.image_target is not None
        assert found.image_max is not None
        shell = self.workvms.deps.shell_for(vm)
        handle: BinaryIO | None = None
        try:
            try:
                handle = await bulkio.run(_create_image, found.image_target)
                copied = await shell(
                    ["sudo", "-n", "/bin/sh", "-c", COPY_SCRIPT, "sh", IMAGE_PATH],
                    stdin=None,
                    timeout=IMAGE_COPY_TIMEOUT,
                    limit=found.image_max,
                    out=handle,  # through the open file, never by its name (`_create_image`)
                )
            except (WorkVmError, OSError):
                copied = None
            if handle is None or copied is None or copied.truncated or copied.returncode != 0:
                reason = IMAGE_TOO_LARGE if copied is not None and copied.truncated else IMAGE_MISSING
                found.end("error", reason=reason)
                self.log(f"runner.ci image_refused check_id={found.check_id} reason={reason}")
                return
            size, digest = await bulkio.run(_digest_image, handle)
            found.image = {"name": found.image_target.name, "bytes": size, "sha256": digest}
        finally:
            if handle is not None:
                handle.close()

    async def _finish(self, vm: WorkVm, found: Check) -> None:
        """Keep the log and the memory timeline, delete the VM (runs on every path, module docstring step 4); a build
        without its archive leaves no file behind."""
        if found.state not in FINAL:
            found.end("error", reason="vm_lost")  # the task was cancelled while the job ran
        if found.image_target is not None and found.image is None:
            if found.state == "passed":  # cancelled while its archive was copied
                found.end("cancelled", reason=found.cancel or "stopped")
            with contextlib.suppress(OSError):
                await bulkio.run(found.image_target.unlink, missing_ok=True)
        ended = self.workvms.deps.now()  # the job's end, before the log capture takes its time
        try:
            if found.job_id is not None:
                answered = await self._keep(vm, found, found.job_id)
                await self._remember(vm, found, found.job_id, ended, silent=not answered)
        finally:
            await self.workvms.delete(vm, reason="ci_ended")
            self._closed(found)
            self.log(
                f"runner.ci check_ended check_id={found.check_id} workvm_id={vm.id} state={found.state}"
                f" exit_code={found.exit_code} logged={int(found.log is not None)}"
            )
            await self._report(found, "ended")

    # -- the platform browser for `agent-ci setup` ----------------------------------------------------------------

    async def _fixed_session(self, owner: Owner) -> LocalSession:
        """The session of `owner` when it is the open main session of a fixed task of its workgroup on this device: its
        row in `runner.session` names the same task, workgroup and organization, has no parent and has not ended, and
        the workgroup's latest verified settings name the task in `fixed_tasks` (CI-04). Anything else is refused
        `owner_not_fixed` before the browser is touched."""
        async with self.db.connection() as conn:
            found = await session_records.get(conn, owner.session_id)
            if (
                found is None
                or (found.org_id, found.wg_id, found.task_id) != (owner.org_id, owner.wg_id, owner.task_id)
                or found.parent_id is not None
                or found.state in session_records.FINAL
            ):
                raise LinkRefused("owner_not_fixed")
            current = await workgroup_settings.load(conn, self.env.storage_key, found.wg_id)
        if not current.is_fixed_task(found.task_id):
            raise LinkRefused("owner_not_fixed")
        return found

    async def browser(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """One action of the platform browser session of the fixed task `owner` (`agent-ci setup`, spec 16 section
        17.9). `owner` is taken only when `_fixed_session` finds it. It is recorded and watched like every platform
        browser session; the record masks `code` and `state` of a URL (`workvm.browser.redact_url`). The answer to the
        controller carries the page's URL, title and outcome only, and nothing of it is logged here."""
        tool, arguments, owner = body.get("tool"), body.get("arguments"), owner_of(body.get("owner"))
        if tool not in BROWSER_TOOLS or not isinstance(arguments, dict):
            raise LinkRefused("request_invalid")
        if self.browsers is None:
            raise LinkRefused("browser_unavailable")
        session = await self._fixed_session(owner)
        try:
            answer = await self.browsers.call(self.env, session, str(tool), arguments)
        except CallFailed as failed:
            raise LinkRefused(failed.error) from None
        self.log(f"runner.ci browser tool={tool} ok={str(answer.get('ok') is True).lower()}")
        return {key: answer.get(key) for key in ("url", "title", "ok", "error")}

    # -- audit -----------------------------------------------------------------------------------------------------

    async def audit(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        task, target, result, detail = (
            body.get("task_id"),
            body.get("target_id"),
            body.get("result"),
            body.get("detail"),
        )
        if (
            not isinstance(task, str)
            or UUID.fullmatch(task) is None
            or not isinstance(target, str)
            or TARGET.fullmatch(target) is None
            or result not in RESULTS
            or not isinstance(detail, dict)
            or set(detail) not in (set(DETAIL_KEYS), set(DETAIL_KEYS) - {"job_id"})
            or not (detail.get("job_id") is None or jobs.JOB_ID_RE.fullmatch(str(detail["job_id"])))
        ):
            raise LinkRefused("request_invalid")
        item = {
            "action": "ci.job",
            "result": result,
            "task_id": task,
            "target_kind": "ci_job",
            "target_id": target,
            "detail": {key: detail[key] for key in DETAIL_KEYS if key in detail},
        }
        await self.enqueue_audit(item)
        return {}

    # -- the page of a head (ADR-691) ------------------------------------------------------------------------------

    async def report(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        """One state of one check as an event `ci.check` (module docstring, **report**)."""
        owner, run, head = owner_of(body.get("owner")), body.get("run"), body.get("head")
        name, state, reason = body.get("check"), body.get("state"), body.get("reason")
        check_id, queued_at = body.get("check_id"), body.get("queued_at")
        if not isinstance(head, dict):
            raise LinkRefused("request_invalid")
        repo, number, sha = repo_name(head.get("repo")), head.get("number"), head.get("sha")
        if (
            not isinstance(run, str)
            or UUID.fullmatch(run) is None
            or repo is None
            or not isinstance(number, int)
            or isinstance(number, bool)
            or not 0 < number <= NUMBER_MAX
            or not isinstance(sha, str)
            or SHA.fullmatch(sha) is None
            or not isinstance(name, str)
            or NAME.fullmatch(name) is None
            or state not in REPORT_STATES
            or (reason is not None and (not isinstance(reason, str) or REASON.fullmatch(reason) is None))
            or (check_id is not None and (not isinstance(check_id, str) or CHECK_ID.fullmatch(check_id) is None))
            or not isinstance(queued_at, str)
            or TIME.fullmatch(queued_at) is None
        ):
            raise LinkRefused("request_invalid")
        if self.emit is None:
            raise LinkRefused("checks_unavailable")
        found = None if check_id is None else self.checks.get(check_id)
        if found is not None and (found.owner != owner or found.spec.name != name):
            raise LinkRefused("request_invalid")  # a check of another task or name is never reported under this one
        final = state in REPORT_FINAL
        if final and found is not None and found.ended_at is None:
            # the area still keeps the check's log and deletes its VM: the controller asks again on its next tick
            raise LinkRefused(NOT_READY)
        ended = None
        if final:  # the area's own end when it has one, else now (a check that never ran, or ended at the controller)
            ended = found.finished if found is not None else None
            ended = ended or format_time(self.workvms.deps.now())
        event = {
            "repo": repo,
            "number": number,
            "sha": sha,
            "check": name,
            "state": state,
            "reason": None if reason is None else (reason if reason in REPORT_REASONS else "other"),
            "queued_at": queued_at,
            "ended_at": ended,
            **self._facts(found, final),
        }
        await self.emit(owner, run, event)
        self.log(f"runner.ci reported run={run} state={state} check_id={event['check_id']}")
        return {}

    def _facts(self, found: Check | None, final: bool) -> dict[str, Any]:
        """The facts of a reported check (`report`): the area's own record of it, or for a check handed to another
        device (ADR-631 section 8) the hub's listing - `started_at` the hub time the target reported it `running`,
        and once ended the target's result. That result names no job, so the event names no `job_id` for it. An open
        check has no duration yet (a report is not repeated while it runs)."""
        if found is None:
            return dict.fromkeys(("check_id", "job_id", "started_at", "duration_ms", "exit_code", "summary", "log"))
        if found.handover_id is None:
            started, job_id = found.started, found.job_id if found.log is not None else None
            result: Mapping[str, Any] = {
                "duration_ms": found.duration_ms,
                "exit_code": found.exit_code,
                "summary": found.summary,
                "log": found.log,
            }
        else:
            started, job_id = self.handover.started(found.handover_id), None
            answer = self.handover.answer(found.handover_id)
            result = answer if answer is not None and answer.get("state") in FINAL else {}
        if not final:
            return {"check_id": found.check_id, "started_at": started} | dict.fromkeys(
                ("job_id", "duration_ms", "exit_code", "summary", "log")
            )
        return {
            "check_id": found.check_id,
            "job_id": job_id,
            "started_at": started,
            "duration_ms": result.get("duration_ms") if started is not None else None,
            "exit_code": result.get("exit_code"),
            "summary": result.get("summary"),
            "log": result.get("log"),
        }

    async def close(self) -> None:
        """Stop the checks (daemon shutdown): each deletes its VM; the rest goes with the work VM reconciliation."""
        running = [found.task for found in self.checks.values() if found.task is not None and not found.task.done()]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
