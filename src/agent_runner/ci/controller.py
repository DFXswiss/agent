"""The CI controller `agent-ci` (decision D-3 (b), spec 16 section 18.1): a service of its own, under its own account,
next to `agent-runner` on a pool device. No GitHub Actions, no GitHub runner, no webhook (decision of 2026-11-30):
the controller asks GitHub itself and runs every check through `agent-runner`.

Every `poll_seconds` (`poll`), per repository of the configuration:

1. **Open pull requests** (`AppGitHub.open_pulls`). A head the controller follows whose pull request is no longer open
   ends: its checks are cancelled (`closed`). A pull request whose head moved on ends the old head's checks
   (`superseded`; their statuses become `error` "superseded by a newer head").
2. **A new head** is attributed (`attribution.attribute`, the runner's records): a pull request that no session of the
   platform created is refused - audited once per head (`ci.job` `refused` under the repository's fixed task, result
   `denied`), counted, and nothing runs, no status is written.
3. **Definition**: `.agent/ci.json` on the base branch of the pull request (`definition.parse`): the checks and their
   commands are those the base defines, so a change of the file in a pull request takes effect after its merge.
   Without the file nothing runs. A file that does not fit gets the status `error` on the context `agent/ci` with the
   JSON pointer of the problem. The file is read again on every poll for each head the controller follows
   (conditional requests): when the base changed it, the head's unfinished checks end (`superseded`, their statuses
   `error` "superseded by a changed .agent/ci.json on the base") and the head is checked again as a new one. The key
   of each check carries a digest of the definition (`Head.version`), so the runner never joins a check of an
   earlier definition. Statuses an earlier definition left on the head stay until its next head; the merge gate does
   not count them.
4. **Archive**: the head's tarball into the spool (`<spool>/<random>.tar.gz`, `AppGitHub.archive`), deleted when every
   check of the head has ended. Each check gets the status `pending` ("queued") and the head is audited `accepted`.
5. **Migration numbers** (HOT-54, `migrations.MigrationGate`): every open pull request of a base that declares
   `.agent/migrations.json` gets the status `agent/migrations` - also one refused in step 2, since this reads names
   and runs nothing.

Every `TICK_S` seconds (`advance`), the controller first names its app to the runner (`announce`, op `app`: the slug
read once with `GET /app`), so the merge gate counts only the statuses of `<slug>[bot]`; then, for every check:

- **queued**: started only while a CI VM of its size would start now (`capacity`, the device's admission): the
  controller takes a check only for capacity it has (spec 16 section 6.6); otherwise it waits
  (`agent_ci_checks_deferred_total`). Started (`check`, with a key of repository, pull request, head, digest of the
  definition and name, so a restarted controller joins a check that still runs), its status says "running".
- **running**: `result`; once final, the status becomes `success` (`passed`), `failure` (`failed`, `timed_out`) or
  `error` (`cancelled`, `error`) with a short description (state, duration, counts of the summary) and the link of
  the task (`task_url`); the check is audited `ended` with the state, the reason, the size, the duration and the VM.
  The output stays in the encrypted log of the task; GitHub gets no line of it. A check the runner no longer knows
  (`not_found`: the runner restarted) ends `error` (`runner_restarted`) and is never repeated silently.

Every status of a check, and the `error` on `agent/ci`, starts with the digest of the definition it belongs to
(`[<digest>] queued`, `definition.stamped`): the merge gate counts a check's `success` only under the digest of the
base's current file, and leaves out the statuses of an earlier definition. A
status that GitHub did not take is posted again on the next tick (the migration status on the next poll). Statuses
are only ever written by the app on the commit of the head: the app has no other write right.

Metrics: `<textfile dir>/agent_ci.prom` every tick (`Metrics.render`), labels are closed codes only - no repository,
branch or person names: `agent_ci_heads_accepted_total`, `agent_ci_heads_refused_total{reason}`,
`agent_ci_definitions_invalid_total`, `agent_ci_checks_deferred_total`, `agent_ci_checks_ended_total{state}`,
`agent_ci_check_failures_total{stage}`, `agent_ci_github_errors_total{call}`, `agent_ci_checks_running`,
`agent_ci_checks_waiting`, `agent_ci_oldest_waiting_seconds`, `agent_ci_poll_age_seconds`,
`agent_ci_pickup_seconds_{sum,count}` (queued -> started) and `agent_ci_check_seconds_{sum,count}`.

The controller never stores a token or the app key; its log lines carry IDs and codes only.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import secrets
import tempfile
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from agent_runner.ci.area import Owner
from agent_runner.ci.attribution import Attribution, Pulls, Refusal, attribute
from agent_runner.ci.definition import PATH, Check, DefinitionError, parse, stamped, version_of
from agent_runner.ci.github import GitHubUnavailable, Pull
from agent_runner.ci.link import LinkDown, LinkRefused
from agent_runner.ci.migrations import MigrationGate
from agent_runner.ci.repos import CiConfig, Repository
from agent_runner.metrics.textfile import Metric, render

TICK_S = 10.0
ARCHIVE_KEEP_S = 6 * 3600.0
METRICS_FILE = "agent_ci.prom"
DEFINITION_CONTEXT = "agent/ci"
NEWER_HEAD = "superseded by a newer head"
NEW_DEFINITION = f"superseded by a changed {PATH} on the base"
EVENT = "pull_request"
STATUS_OF = {"passed": "success", "failed": "failure", "timed_out": "failure", "cancelled": "error", "error": "error"}
FINAL = frozenset(STATUS_OF)


class Link(Protocol):
    async def call(self, op: str, **body: Any) -> dict[str, Any]: ...


class GitHub(Protocol):
    async def open_pulls(self, repository: Repository) -> list[Pull]: ...

    async def definition(self, repository: Repository, ref: str) -> bytes | None: ...

    async def archive(self, repository: Repository, sha: str, target: Path) -> int: ...

    async def status(
        self,
        repository: Repository,
        sha: str,
        *,
        state: str,
        context: str,
        description: str,
        target_url: str | None = None,
    ) -> None: ...


@dataclass
class Run:
    """One check of a head."""

    check: Check
    queued_at: float
    check_id: str | None = None
    started_at: float | None = None
    state: str = "queued"
    reason: str | None = None
    want: tuple[str, str] | None = None
    """The status to post: `(state, description)`."""
    posted: tuple[str, str] | None = None
    audited: bool = False


@dataclass
class Head:
    """The head of an open pull request the controller follows."""

    repository: Repository
    number: int
    sha: str
    attribution: Attribution | None
    runs: list[Run] = field(default_factory=list)
    archive: Path | None = None
    extra: list[tuple[str, str, str]] = field(default_factory=list)
    """Statuses of other contexts still to post: `(context, state, description)`."""
    definition: bytes | None = None
    """The base's `.agent/ci.json` the checks come from (None: the base has none)."""

    @property
    def done(self) -> bool:
        return all(run.state in FINAL for run in self.runs)

    @property
    def version(self) -> str:
        """The digest of `definition` (`definition.version_of`): part of each check's key, so a changed definition
        never joins a check of the earlier one in the runner, and in front of each check's status description."""
        return version_of(self.definition)


@dataclass
class Metrics:
    accepted: int = 0
    invalid: int = 0
    deferred: int = 0
    refused: Counter[str] = field(default_factory=Counter)
    ended: Counter[str] = field(default_factory=Counter)
    failures: Counter[str] = field(default_factory=Counter)
    github: Counter[str] = field(default_factory=Counter)
    pickup: list[float] = field(default_factory=lambda: [0.0, 0.0])
    duration: list[float] = field(default_factory=lambda: [0.0, 0.0])
    polled_at: float | None = None

    @staticmethod
    def observe(pair: list[float], seconds: float) -> None:
        pair[0] += max(0.0, seconds)
        pair[1] += 1

    def render(self, heads: Sequence[Head], now: float) -> str:
        def counter(name: str, text: str, label: str | None, values: Mapping[str, int] | int) -> Metric:
            metric = Metric(name, "counter", text)
            if isinstance(values, int):
                metric.add((), values)
            else:
                for key, value in sorted(values.items()):
                    metric.add(((str(label), key),), value)
            return metric

        def gauge(name: str, text: str, value: float) -> Metric:
            metric = Metric(name, "gauge", text)
            metric.add((), value)
            return metric

        runs = [run for head in heads for run in head.runs]
        waiting = [run for run in runs if run.state == "queued"]
        oldest = max((now - run.queued_at for run in waiting), default=0.0)
        age = 0.0 if self.polled_at is None else now - self.polled_at
        metrics = [
            counter("agent_ci_heads_accepted_total", "Pull request heads whose checks run.", None, self.accepted),
            counter("agent_ci_heads_refused_total", "Heads not checked, by reason.", "reason", self.refused),
            counter("agent_ci_definitions_invalid_total", f"Heads with an invalid {PATH}.", None, self.invalid),
            counter("agent_ci_checks_deferred_total", "Ticks a queued check waited for capacity.", None, self.deferred),
            counter("agent_ci_checks_ended_total", "Checks that ended, by state.", "state", self.ended),
            counter("agent_ci_check_failures_total", "Checks not started, by stage.", "stage", self.failures),
            counter("agent_ci_github_errors_total", "Calls at GitHub that failed, by call.", "call", self.github),
            gauge("agent_ci_checks_running", "Checks running in a CI VM.", sum(run.state == "running" for run in runs)),
            gauge("agent_ci_checks_waiting", "Checks queued for capacity.", len(waiting)),
            gauge("agent_ci_oldest_waiting_seconds", "Age of the oldest queued check.", round(oldest, 3)),
            gauge("agent_ci_poll_age_seconds", "Seconds since the last complete poll.", round(age, 3)),
        ]
        for name, text, pair in (
            ("agent_ci_pickup_seconds", "From queueing a check to its start.", self.pickup),
            ("agent_ci_check_seconds", "From a check's start to its end.", self.duration),
        ):
            metrics.append(counter(f"{name}_sum", text, None, 0))
            metrics[-1].samples = [((), round(pair[0], 3))]
            metrics.append(counter(f"{name}_count", text, None, int(pair[1])))
        return render(metrics)


def target_of(number: int, sha: str, name: str | None = None) -> str:
    """The audit target of a head or check: pull request number, short head and check name (no repository name)."""
    return f"pull:{number}:{sha[:12]}" + ("" if name is None else f":{name}")


def describe(state: str, reason: str | None, duration_ms: int, summary: object) -> str:
    """The status description of a final check (no output of the check)."""
    seconds = max(0, duration_ms // 1000)
    took = f"{seconds // 60}m{seconds % 60:02d}s"
    text = {
        "passed": f"passed in {took}",
        "failed": f"failed in {took}",
        "timed_out": f"timed out after {took}",
        "cancelled": f"cancelled ({reason or 'stopped'})",
        "error": f"error ({reason or 'unknown'})",
    }[state]
    if isinstance(summary, dict):
        counts = [
            f"{value} {word}"
            for word in ("passed", "failed", "skipped", "errors")
            if isinstance(value := summary.get(word), int) and not isinstance(value, bool)
        ]
        if counts:
            text += ": " + ", ".join(counts)
    return text


@dataclass
class RunnerPulls:
    """The `Pulls` port over the runner's `pull` (only pull requests a session of the device created)."""

    link: Link

    async def find(self, repo: str, number: int) -> Owner | None:
        answer = await self.link.call("pull", repo=repo, number=number)
        value = answer.get("owner")
        if not isinstance(value, dict):
            return None
        ids = [value.get(key) for key in ("org_id", "wg_id", "task_id", "session_id")]
        texts = [ident for ident in ids if isinstance(ident, str)]
        return Owner(*texts) if len(texts) == len(ids) else None


@dataclass
class Controller:
    config: CiConfig
    link: Link
    github: GitHub
    log: Callable[[str], None]
    clock: Callable[[], float] = time.monotonic
    wall: Callable[[], float] = time.time
    heads: dict[tuple[str, int], Head] = field(default_factory=dict)
    refused: dict[tuple[str, int], str] = field(default_factory=dict)
    """Heads not checked: `(repository key, number)` -> head SHA (audited once per head)."""
    metrics: Metrics = field(default_factory=Metrics)
    migrations: MigrationGate | None = None
    """Step 5 of the module docstring (None: not checked)."""
    app: Callable[[], Awaitable[str]] | None = None
    """Reads the app's slug at GitHub (`AppGitHub.app_slug`) for `announce` (None: the runner gets no app named)."""
    slug: str | None = None

    @property
    def pulls(self) -> Pulls:
        return RunnerPulls(self.link)

    # -- audit -----------------------------------------------------------------------------------------------------

    async def _audit(
        self,
        task_id: str,
        target: str,
        stage: str,
        *,
        result: str = "ok",
        reason: str | None = None,
        state: str | None = None,
        size: str | None = None,
        duration_ms: int | None = None,
        workvm_id: str | None = None,
    ) -> bool:
        detail = {
            "stage": stage,
            "event": EVENT,
            "basis": None if stage == "refused" else "pull_request",
            "reason": reason,
            "result": state,
            "size": size,
            "duration_ms": duration_ms,
            "workvm_id": workvm_id,
        }
        try:
            await self.link.call("audit", task_id=task_id, target_id=target, result=result, detail=detail)
        except (LinkDown, LinkRefused) as error:
            self.log(f"ci.audit_failed target={target} stage={stage} error={type(error).__name__}")
            return False
        return True

    # -- polling ---------------------------------------------------------------------------------------------------

    async def poll(self) -> None:
        """Module docstring steps 1-4 for every repository."""
        complete = True
        for repository in self.config.repositories:
            try:
                pulls = await self.github.open_pulls(repository)
            except GitHubUnavailable as error:
                self.metrics.github["open_pulls"] += 1
                self.log(f"ci.github_failed call=open_pulls error={error.kind}")
                complete = False
                continue
            await self._close_gone(repository, {pull.number for pull in pulls})
            for pull in pulls:
                await self._pull(repository, pull)
            if self.migrations is not None:
                await self.migrations.poll(repository, pulls)
        if complete:
            self.metrics.polled_at = self.clock()
        self.sweep_spool()

    async def _close_gone(self, repository: Repository, open_numbers: set[int]) -> None:
        for key, head in list(self.heads.items()):
            if head.repository.key == repository.key and head.number not in open_numbers:
                await self._end_head(head, "closed")
                del self.heads[key]
        for key in [key for key in self.refused if key[0] == repository.key and key[1] not in open_numbers]:
            del self.refused[key]

    async def _end_head(self, head: Head, reason: str, note: str | None = None) -> None:
        """Cancel the checks of a head that is no longer the head of an open pull request, or whose base changed its
        definition; with `note`, each cancelled check's status becomes `error` with it."""
        for run in head.runs:
            if run.state in FINAL:
                continue
            if run.check_id is not None:
                with contextlib.suppress(LinkDown, LinkRefused):
                    await self.link.call("cancel", check_id=run.check_id, reason=reason)
            run.state, run.reason = "cancelled", reason
            self.metrics.ended["cancelled"] += 1
            if note is not None:
                with contextlib.suppress(GitHubUnavailable):
                    await self.github.status(
                        head.repository,
                        head.sha,
                        state="error",
                        context=run.check.context,
                        description=stamped(head.version, note),
                    )
            await self._audit_end(head, run, duration_ms=None, workvm_id=None)
        self._drop_archive(head)
        self.log(f"ci.head_ended number={head.number} reason={reason}")

    async def _definition(self, repository: Repository, ref: str) -> tuple[bool, bytes | None]:
        """`(read, file)`: `.agent/ci.json` on `ref`; a failed read is `(False, None)`, counted and asked again."""
        try:
            return True, await self.github.definition(repository, ref)
        except GitHubUnavailable as error:
            self.metrics.github["definition"] += 1
            self.log(f"ci.github_failed call=definition error={error.kind}")
            return False, None

    async def _pull(self, repository: Repository, pull: Pull) -> None:
        key = (repository.key, pull.number)
        head = self.heads.get(key)
        if head is not None:
            if head.sha == pull.head_sha:
                read, raw = await self._definition(repository, pull.base_ref)
                if not read or raw == head.definition:
                    return
                await self._end_head(head, "superseded", NEW_DEFINITION)
            else:
                await self._end_head(head, "superseded", NEWER_HEAD)
            del self.heads[key]
        if self.refused.get(key) == pull.head_sha:
            return
        try:
            decision = await attribute(repository.repo, pull.number, self.config, self.pulls)
        except (LinkDown, LinkRefused) as error:
            self.log(f"ci.attribution_failed number={pull.number} error={type(error).__name__}")
            return  # asked again on the next poll
        if isinstance(decision, Refusal):
            self.refused[key] = pull.head_sha
            self.metrics.refused[decision.reason] += 1
            self.log(f"ci.head_refused number={pull.number} reason={decision.reason}")
            await self._audit(
                repository.task_id,
                target_of(pull.number, pull.head_sha),
                "refused",
                result="denied",
                reason=decision.reason,
            )
            return
        await self._accept(repository, pull, decision)

    async def _accept(self, repository: Repository, pull: Pull, attribution: Attribution) -> None:
        read, raw = await self._definition(repository, pull.base_ref)
        if not read:
            return
        head = Head(repository, pull.number, pull.head_sha, attribution, definition=raw)
        if raw is None:
            self.heads[(repository.key, pull.number)] = head  # nothing to check
            self.log(f"ci.head_without_checks number={pull.number}")
            return
        try:
            checks = parse(raw, repository.size)
        except DefinitionError as error:
            self.metrics.invalid += 1
            head.extra.append((DEFINITION_CONTEXT, "error", stamped(head.version, str(error))))
            self.heads[(repository.key, pull.number)] = head
            self.log(f"ci.definition_invalid number={pull.number} pointer={error.pointer or '/'}")
            await self._post(head)
            return
        target = self.config.spool / f"{secrets.token_hex(12)}.tar.gz"
        try:
            await self.github.archive(repository, pull.head_sha, target)
        except GitHubUnavailable as error:
            self.metrics.github["archive"] += 1
            self.log(f"ci.github_failed call=archive error={error.kind}")
            return
        now = self.clock()
        head.archive = target
        head.runs = [Run(check, now, want=("pending", "queued")) for check in checks]
        self.heads[(repository.key, pull.number)] = head
        self.metrics.accepted += 1
        self.log(f"ci.head_accepted number={pull.number} checks={len(checks)} task_id={attribution.owner.task_id}")
        await self._audit(attribution.owner.task_id, target_of(pull.number, pull.head_sha), "accepted")
        await self._post(head)

    # -- checks ----------------------------------------------------------------------------------------------------

    async def announce(self) -> None:
        """Name the app to the runner (`app`): the merge gate counts only the statuses of `<slug>[bot]`. The slug is
        read at GitHub once; the runner keeps it in memory only, so it is named again on every tick."""
        if self.app is None:
            return
        if self.slug is None:
            try:
                self.slug = await self.app()
            except GitHubUnavailable as error:
                self.metrics.github["app"] += 1
                self.log(f"ci.github_failed call=app error={error.kind}")
                return
        try:
            await self.link.call("app", slug=self.slug)
        except (LinkDown, LinkRefused):
            return  # the runner is away or refuses: the gate refuses until a later tick names the app

    async def advance(self) -> None:
        """Name the app, start queued checks while there is capacity, read the running ones, post the statuses."""
        await self.announce()
        fits: dict[str, bool] = {}
        for head in list(self.heads.values()):
            for run in head.runs:
                if run.state == "queued":
                    await self._start(head, run, fits)
                elif run.state == "running":
                    await self._follow(head, run)
            await self._post(head)
            if head.done:
                self._drop_archive(head)

    async def _start(self, head: Head, run: Run, fits: dict[str, bool]) -> None:
        size = run.check.size
        if size not in fits:
            try:
                fits[size] = (await self.link.call("capacity", size=size)).get("fits") is True
            except (LinkDown, LinkRefused):
                fits[size] = False
        if not fits[size] or head.archive is None or head.attribution is None:
            self.metrics.deferred += 1
            return
        fits.pop(size)  # this check takes the room: the next one asks again
        check = run.check
        try:
            answer = await self.link.call(
                "check",
                owner=head.attribution.owner.body(),
                archive=head.archive.name,
                key=f"{head.repository.key}#{head.number}@{head.sha}/{head.version}/{check.name}",
                check={
                    "name": check.name,
                    "command": check.command,
                    "cwd": check.cwd,
                    "size": check.size,
                    "timeout_seconds": check.timeout_seconds,
                },
            )
        except LinkDown:
            return  # the runner is away: try again on the next tick
        except LinkRefused as refused:
            self.metrics.failures[refused.code] += 1
            self.log(f"ci.check_refused number={head.number} check={check.name} code={refused.code}")
            await self._ended(head, run, {"state": "error", "reason": refused.code})
            return
        run.check_id, run.started_at, run.state = str(answer["check_id"]), self.clock(), "running"
        run.want = ("pending", "running")
        self.metrics.observe(self.metrics.pickup, run.started_at - run.queued_at)
        self.log(f"ci.check_started number={head.number} check={check.name} check_id={run.check_id}")

    async def _follow(self, head: Head, run: Run) -> None:
        try:
            answer = await self.link.call("result", check_id=run.check_id)
        except LinkDown:
            return
        except LinkRefused as refused:
            reason = "runner_restarted" if refused.code == "not_found" else refused.code
            await self._ended(head, run, {"state": "error", "reason": reason})
            return
        if answer.get("state") in FINAL:
            await self._ended(head, run, answer)

    async def _ended(self, head: Head, run: Run, answer: Mapping[str, Any]) -> None:
        state = str(answer.get("state"))
        reason = answer.get("reason") if isinstance(answer.get("reason"), str) else None
        duration = answer.get("duration_ms")
        duration_ms = duration if isinstance(duration, int) and not isinstance(duration, bool) else 0
        run.state, run.reason = state, reason
        run.want = (STATUS_OF[state], describe(state, reason, duration_ms, answer.get("summary")))
        self.metrics.ended[state] += 1
        if run.started_at is not None:
            self.metrics.observe(self.metrics.duration, self.clock() - run.started_at)
        workvm = answer.get("workvm_id")
        self.log(f"ci.check_ended number={head.number} check={run.check.name} state={state}")
        await self._audit_end(head, run, duration_ms=duration_ms, workvm_id=workvm if isinstance(workvm, str) else None)

    async def _audit_end(self, head: Head, run: Run, *, duration_ms: int | None, workvm_id: str | None) -> None:
        if run.audited or head.attribution is None:
            return
        run.audited = True
        await self._audit(
            head.attribution.owner.task_id,
            target_of(head.number, head.sha, run.check.name),
            "ended",
            result="ok" if run.state == "passed" else "failed",
            reason=run.reason,
            state=run.state,
            size=run.check.size,
            duration_ms=duration_ms,
            workvm_id=workvm_id,
        )

    async def _post(self, head: Head) -> None:
        """Post every status of the head that GitHub does not have yet (module docstring)."""
        link = None if head.attribution is None else self.config.link(head.attribution.owner.task_id)
        for context, state, description in list(head.extra):
            if await self._status(head, context, state, description, link):
                head.extra.remove((context, state, description))
        for run in head.runs:
            if run.want is not None and run.want != run.posted:
                state, description = run.want
                if await self._status(head, run.check.context, state, stamped(head.version, description), link):
                    run.posted = run.want

    async def _status(self, head: Head, context: str, state: str, description: str, link: str | None) -> bool:
        try:
            await self.github.status(
                head.repository, head.sha, state=state, context=context, description=description, target_url=link
            )
        except GitHubUnavailable as error:
            self.metrics.github["status"] += 1
            self.log(f"ci.github_failed call=status error={error.kind}")
            return False
        return True

    # -- the spool -------------------------------------------------------------------------------------------------

    def _drop_archive(self, head: Head) -> None:
        if head.archive is not None:
            with contextlib.suppress(OSError):
                head.archive.unlink()
            head.archive = None

    def sweep_spool(self) -> None:
        """Delete archives no head holds that are older than `ARCHIVE_KEEP_S` (left by a restart)."""
        held = {head.archive for head in self.heads.values() if head.archive is not None}
        now = self.wall()
        with contextlib.suppress(OSError):
            for path in self.config.spool.glob("*.tar.gz"):
                with contextlib.suppress(OSError):
                    if path not in held and now - path.stat().st_mtime >= ARCHIVE_KEEP_S:
                        path.unlink()


def write_metrics(directory: Path, text: str) -> None:
    """`<directory>/agent_ci.prom`, written atomically like the runner's textfile."""
    descriptor, temporary = tempfile.mkstemp(prefix=".agent_ci.prom.", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, directory / METRICS_FILE)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


# -- the service -------------------------------------------------------------------------------------------------


async def serve(
    controller: Controller,
    *,
    stopping: asyncio.Event,
    textfile_dir: Path | None,
    tick_s: float = TICK_S,
) -> None:
    """Poll every `poll_seconds` and advance every `tick_s` until `stopping`; a tick that fails is a log line and the
    next tick tries again."""
    polled: float | None = None
    while not stopping.is_set():
        try:
            now = controller.clock()
            if polled is None or now - polled >= controller.config.poll_seconds:
                polled = now
                await controller.poll()
            await controller.advance()
        except Exception as error:  # the service stays; the log names the class only
            controller.log(f"ci.tick_failed error={type(error).__name__}")
        if textfile_dir is not None:
            text = controller.metrics.render(list(controller.heads.values()), controller.clock())
            with contextlib.suppress(OSError):
                write_metrics(textfile_dir, text)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stopping.wait(), tick_s)


def _owner_of(repository: Repository) -> dict[str, str]:
    return {
        "org_id": repository.org_id,
        "wg_id": repository.wg_id,
        "task_id": repository.task_id,
        "session_id": repository.session_id,
    }


async def setup(config: CiConfig, config_path: Path, link: Link, line: Callable[[str], None], api: Any = None) -> int:
    """`agent-ci setup` (`setup.py`): create the app in the first repository's organisation, install it in every
    organisation of the configuration and write client ID and installation IDs into the configuration."""
    from agent_runner.ci.setup import AppApi, AppSetup, RunnerBrowser, SetupFailed, update_config  # noqa: PLC0415

    flow = AppSetup(
        RunnerBrowser(link, _owner_of(config.repositories[0])),
        api or AppApi(config.api_url),
        config.key_file,
        line,
    )
    organisations = config.organisations
    try:
        app = await flow.create(organisations[0], public=len(organisations) > 1)
        installations = await flow.install(app, organisations)
    except (SetupFailed, LinkDown, LinkRefused) as error:
        line(f"ci.setup failed code={getattr(error, 'code', type(error).__name__)}")
        return 1
    update_config(config_path, app, installations)
    line("ci.setup done")
    return 0


def main(argv: Sequence[str] | None = None, *, run: Callable[[Coroutine[Any, Any, Any]], Any] = asyncio.run) -> int:
    """`agent-ci --config <file> [--textfile-dir <dir>]`: the controller service (launchd starts it);
    `agent-ci --config <file> setup`: create and install the GitHub App (`setup`)."""
    from agent_runner.ci.github import AppGitHub  # noqa: PLC0415 - the service only
    from agent_runner.ci.link import RunnerLink  # noqa: PLC0415
    from agent_runner.ci.repos import ConfigError, load  # noqa: PLC0415

    parser = argparse.ArgumentParser(prog="agent-ci")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--textfile-dir", type=Path, default=None)
    parser.add_argument("command", nargs="?", choices=("serve", "setup"), default="serve")
    args = parser.parse_args(argv)
    try:
        config = load(args.config)
    except ConfigError as error:
        print(f"agent-ci: {error}", flush=True)
        return 2

    def line(text: str) -> None:
        print(text, flush=True)

    if args.command == "setup":
        return int(run(setup(config, args.config, RunnerLink(config.socket), line)))
    if not config.ready:
        line("agent-ci: the GitHub App is not set up; run `agent-ci --config <file> setup` first")
        return 2

    github = AppGitHub(config, config.key_file.read_bytes)
    controller = Controller(config, RunnerLink(config.socket), github, line, app=github.app_slug)
    controller.migrations = MigrationGate(github, line, failed=lambda call: controller.metrics.github.update([call]))

    async def service() -> None:
        stopping = asyncio.Event()
        loop = asyncio.get_running_loop()
        for name in ("SIGTERM", "SIGINT"):
            import signal  # noqa: PLC0415

            loop.add_signal_handler(getattr(signal, name), stopping.set)
        await serve(controller, stopping=stopping, textfile_dir=args.textfile_dir)

    run(service())
    return 0
