"""The CI area of `agent-runner`: what the CI controller asks over the local socket (spec 16 section 18.1).

No GitHub Actions and no GitHub runner (decision of 2026-11-30): a check is a command of `.agent/ci.json` that the
runner runs itself in a fresh work VM of scope `ci`, like a `test.run` (ADR-080), on the head of a pull request.

| Operation | Body | Answer |
|---|---|---|
| `pull` | `repo`, `number`, `org_id` (optional) | `owner`: task, workgroup, organization and creating session |
| `review` | `repo`, `sha` | `first`: the defect-free Review 1 comment of the head was posted (`full_suite.reviewed`) |
| `capacity` | `size` | `fits`: a CI VM of the size would start now (`WorkVms.can_start`, kind `ci`) |
| `check` | `owner`, `key`, `archive`, `check` (name, command, cwd, size, timeout_seconds), `head` | `check_id` |
| `result` | `check_id` | `state`; final: `exit_code`, `duration_ms`, `ready_ms`, `summary`, `log`, `reason`, VM, job |
| `cancel` | `check_id`, `reason` | the check ends `cancelled` within one poll |
| `audit` | `task_id`, `target_id` (opaque, `TARGET`), `result`, `detail` | an audit row `ci.job` through the outbox |
| `report` | `owner`, `run`, `head`, `check`, `state`, `reason`, `check_id`, `queued_at` | an event `ci.check` |
| `vms` | - | `vms`: the CI VMs that are not deleted, with their state |
| `browser` | `owner`, `tool`, `arguments` | `url`, `title`, `ok`, `error` of one platform browser action (setup) |
| `app` | `slug` | the app "agent CI" whose statuses the merge gate counts (`app_login`, `<slug>[bot]`) |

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
  back, so the check is wanted again), else the new check runs in its own task of the area:
  1. a fresh VM (`WorkVms.obtain` with scope `ci` and kind `ci`: the warm pool, else the device's queue and admission
     and a cold clone; an organization without credit gets none). Its row names the owner, so its runtime is billed
     along the pull request's chain (decision D-13). The bearer is a stand-in of the owner's session (`bearer`);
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
  `error` and never repeats a check silently (decision D-14 is open).
- **browser** acts only for the open main session of a task that the workgroup's latest verified `settings.workgroup`
  names in `fixed_tasks` (CI-04) and that this device runs; any other `owner` is refused `owner_not_fixed`.

Every step is a log line with IDs only (`runner.ci ...`); refusals and failures never carry the request's content.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from psycopg.rows import dict_row

from agent_runner.admission import CI
from agent_runner.ci.definition import COMMAND_MAX, CWD, NAME, TIMEOUT_MAX, TIMEOUT_MIN
from agent_runner.ci.github import REF
from agent_runner.ci.link import LinkRefused
from agent_runner.ci.repos import repo_name
from agent_runner.ci.setup import SLUG
from agent_runner.crypto.encoding import format_time
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import OperationFailed
from agent_runner.sessions import records as session_records
from agent_runner.sessions.records import LocalSession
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
CHECK_ID = re.compile(r"ck-[0-9a-f]{12}")
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
KEY = re.compile(r"[A-Za-z0-9._/#@-]{1,400}")
"""The controller's key of a check (repository, pull request, head, digest of the definition, name): a second `check`
with it joins."""
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
TARGET = re.compile(r"ci:[0-9a-f]{24}(?::[0-9a-f]{8})?")
"""The controller's opaque audit target of a head or check (`controller.target_of`); nothing else reaches the hub."""
SUPERSEDED = "superseded"
CANCEL_REASONS = frozenset({SUPERSEDED, "closed", "stopped"})
RESULTS = frozenset({"ok", "denied", "failed"})
DETAIL_KEYS = ("stage", "event", "basis", "reason", "result", "size", "duration_ms", "workvm_id", "job_id")
"""The keys of a `ci.job` detail; `job_id` (JOB-TIMELINE) may be absent (a controller of an earlier version)."""
REFUSALS = frozenset({"workvm_unavailable", "timeout", "limit_exceeded", "credit_exhausted"})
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
REASON = re.compile(r"[a-z_]{1,40}")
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


def head_env(value: object) -> tuple[tuple[str, str], ...]:
    """The environment of a check's command from the head the controller names (module docstring step 3); none when it
    names none (an older controller). Every value is checked, so nothing but a repository name, a number, a commit SHA
    and a branch name reaches the VM."""
    if value is None:
        return ()
    if not isinstance(value, dict):
        raise LinkRefused("request_invalid")
    repo, number, sha, base = (value.get(key) for key in ("repo", "number", "sha", "base_ref"))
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

    def end(self, state: str, *, reason: str | None = None, exit_code: int | None = None) -> None:
        self.state, self.reason, self.exit_code = state, reason, exit_code

    def answer(self) -> dict[str, Any]:
        final = self.state in FINAL
        return {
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
    app_login: str | None = None
    """`<slug>[bot]` of the app "agent CI" the controller named (`app`); None until it did."""
    pulls: Any = None
    """The pull requests other devices' sessions created (`ci.links.HubPulls`, spec 16 section 18.6); None: only this
    device's records count."""
    emit: Callable[[Owner, str, Mapping[str, Any]], Awaitable[None]] | None = None
    """Writes an event `ci.check` of the owner's session with `ref` = the run (`report`); None: no reports."""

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
        }
        handler = handlers.get(op)
        if handler is None:
            raise LinkRefused("unknown_op")
        return await handler(body)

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
        return {"fits": await self.workvms.can_start(str(size), kind=CI)}

    async def app(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        slug = body.get("slug")
        if not isinstance(slug, str) or SLUG.fullmatch(slug) is None:
            raise LinkRefused("request_invalid")
        self.app_login = f"{slug}[bot]"
        return {}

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
        env = head_env(body.get("head"))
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
        self._prune()
        # a restarted controller asks again for a check that runs or ran; one it superseded is wanted again (the head
        # or the base's definition came back) and runs anew
        kept = (found for found in self.checks.values() if found.key == key and found.cancel != SUPERSEDED)
        joined = next(kept, None)
        if joined is not None:
            return {"check_id": joined.check_id}
        path = self.spool / archive
        if not path.is_file():
            raise LinkRefused("archive_missing")
        found = Check("ck-" + secrets.token_hex(6), key, owner, spec, path, env)
        self.checks[found.check_id] = found
        found.task = asyncio.ensure_future(self._run(found))
        found.task.add_done_callback(lambda task: self._settled(found, task))
        self.log(f"runner.ci check_started check_id={found.check_id} task_id={owner.task_id}")
        return {"check_id": found.check_id}

    async def result(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._check_of(body).answer()

    async def cancel(self, body: Mapping[str, Any]) -> Mapping[str, Any]:
        found, reason = self._check_of(body), body.get("reason")
        if reason not in CANCEL_REASONS:
            raise LinkRefused("request_invalid")
        if found.state not in FINAL:
            found.cancel = found.cancel or str(reason)
            if found.workvm_id is None and found.task is not None:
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

    async def _run(self, found: Check) -> None:
        begun = self.clock()
        try:
            vm = await self.workvms.obtain(
                bearer(found.owner, self.workvms.deps.now()), scope=CI_SCOPE, size=found.spec.size, kind=CI
            )
        except asyncio.CancelledError:
            found.end("cancelled", reason=found.cancel or "stopped")
            self._closed(found)
            return
        except OperationFailed as failed:
            code = failed.code if failed.code in REFUSALS else "workvm_unavailable"
            found.end("error", reason=code)
            self._closed(found)
            self.log(f"runner.ci vm_refused check_id={found.check_id} code={code}")
            return
        found.started = format_time(self.workvms.deps.now())
        found.workvm_id, found.ready_ms, found.state = vm.id, int((self.clock() - begun) * 1000), "running"
        self.log(f"runner.ci vm_ready check_id={found.check_id} workvm_id={vm.id} ready_ms={found.ready_ms}")
        try:  # from here on the VM goes on every path
            await self._execute(vm, found)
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

    async def _finish(self, vm: WorkVm, found: Check) -> None:
        """Keep the log and the memory timeline, delete the VM (runs on every path, module docstring step 4)."""
        if found.state not in FINAL:
            found.end("error", reason="vm_lost")  # the task was cancelled while the job ran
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
            "check_id": None if found is None else found.check_id,
            "job_id": found.job_id if found is not None and found.log is not None and final else None,
            "queued_at": queued_at,
            "started_at": None if found is None else found.started,
            "ended_at": ended,
            # an open check has no duration yet (a report is not repeated while it runs)
            "duration_ms": found.duration_ms if found is not None and found.started is not None and final else None,
            "exit_code": found.exit_code if found is not None and final else None,
            "summary": found.summary if found is not None and final else None,
            "log": found.log if found is not None and final else None,
        }
        await self.emit(owner, run, event)
        self.log(f"runner.ci reported run={run} state={state} check_id={event['check_id']}")
        return {}

    async def close(self) -> None:
        """Stop the checks (daemon shutdown): each deletes its VM; the rest goes with the work VM reconciliation."""
        running = [found.task for found in self.checks.values() if found.task is not None and not found.task.done()]
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)
