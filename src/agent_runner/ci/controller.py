"""The CI controller `agent-ci` (decision D-3 (b), spec 16 section 18.1): a service of its own, under its own account,
next to `agent-runner` on a pool device. No GitHub Actions, no GitHub runner, no webhook (decision of 2026-11-30):
the controller asks GitHub itself and runs every check through `agent-runner`.

Every `poll_seconds` (`poll`), per repository of the configuration:

1. **Open pull requests** (`AppGitHub.open_pulls`). A head the controller follows whose pull request is no longer open
   ends: its checks are cancelled (`closed`). A pull request whose head moved on ends the old head's checks
   (`superseded`; their statuses become `error` "superseded by a newer head").
2. **A new head** is attributed (`attribution.attribute`, the runner's records of this device, else the hub's link of
   a pull request another device's session created; spec 16 section 18.6): a pull request that no session of the
   platform created is refused - audited when it is refused (`ci.job` `refused` under the repository's fixed task,
   result `denied`; the controller remembers the refused head in memory and does not audit it again while it
   does), counted, and nothing runs, no status is written. First, though, a
   release rule of the repository (`releases`, `attribution.release_attribution`; extension of D-12 of 2026-12-06):
   a pull request from the repository's own branch (equal repository IDs, no fork) with exactly a rule's head and
   base branch is served whoever opened it, attributed to the fixed task (audited `accepted` with basis
   `repository_task` and reason `release_rule`; the log line `ci.head_accepted` ends with `rule=release_rule`), and
   is never held for Review 1.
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
6. **Release pull requests** (`_releases`, spec 16 section 18.2, stage R4): for each release rule `(head, base)` of
   the repository, when the complete list of step 1 holds no open pull request of exactly that pair from the
   repository's own branch (equal repository IDs; a fork's pull request does not count, one a person opened does),
   the controller asks GitHub how many commits the head branch has that the base branch lacks
   (`AppGitHub.ahead`) and, when there are any, opens the pull request itself through the app
   (`AppGitHub.open_release`, title `Release: <head> -> <base>`, `release_body`). It never merges, pushes or touches a
   fork; a missing branch opens nothing (`ci.release_branch_missing rule=<index>`, logged once until it changes). The
   next poll serves the new pull request by its release rule (step 2), under the fixed task. GitHub keeps at most one
   open pull request per head and base, so a restart or a second controller opens no duplicate; GitHub's refusal is
   counted and logged like every failed call (`call=release_compare`, `call=release_open`).

7. **Build rules** (`builds`, ADR-865, spec 16 section 18.8): for each build rule `(branch, image, tag)` the head of
   the branch (`AppGitHub.branch_head`); a branch that does not exist builds nothing and is logged once until it
   changes (`ci.build_branch_missing rule=<index>`). A head the rule has not judged in this start of the controller is
   queued (`BuildRule`); a newer head replaces a queued one that has not started (`superseded`, counted, it never
   builds). One build per rule runs at a time and a running one is never cancelled for a newer head.

**Builds** (`_advance_build`, every tick, in the order of the waiting work: a build ranks with the checks of the release
pull requests, first): the waiting head of a rule becomes its active one only when no build of the rule is active. The
registry decides first (`publish.Publisher.state`, in a thread): the commit tag and the channel tag name the same
manifest -> nothing to do (`unchanged`); only the commit tag exists -> the channel tag is moved (`retagged`, no build);
else it builds. A registry that does not answer leaves the head waiting until the next poll. A build takes room like a
check of the repository's `build_size` (`capacity`); the head's archive goes into the spool as for a check, and the
runner's op `build` runs the platform's fixed command in a fresh CI VM. Its result names the image archive in `images`;
the controller checks it and pushes it (`publish.check_archive`, `publish.Publisher.publish`, in a task and a thread,
so a long upload holds no tick), then deletes it, whatever the outcome. The commit status `agent/image` of the head
says `pending` "building", then `success` "published <image>:<sha12> and :<tag>", `failure` (the build or the check of
the archive failed) or `error` (anything else), with the link of the fixed task; it gates nothing. A build belongs to
the repository's fixed task: audit rows `ci.job` (`accepted`, `ended`; event `push`, basis `repository_task`, target an
opaque `ci:<24 hex>` of repository, branch and head, `build_target`) and the log of the VM go there. A head that ended
in any way is not built again in this start of the controller (`BuildRule.judged`); the next head, or a restart, is.
Log lines of builds name the rule's index, never the image or the tag.

Every `TICK_S` seconds (`advance`), the controller first names its app to the runner (`announce`, op `app`: the slug
read once with `GET /app`), so the merge gate counts only the statuses of `<slug>[bot]`; then, for every check:

- **held** (ADR-655): a check of a head starts only once the defect-free Review 1 comment of that head exists: the
  runner's record of a `github.comment` of this device (`review`, asked once per tick while a check of the head is
  queued and the answer was no), else - a comment posted on another device - the pull request's comments at GitHub
  that the A38 guard's own check counts as the first run on that head (`AppGitHub.first_review`, at most once per
  `poll_seconds`; spec 16 section 18.6). Until then its status says "waiting for the defect-free Review 1 comment of
  this head" and it stays queued (`agent_ci_checks_held_total`); a runner or GitHub that does not answer holds it as
  well. A new head needs its own Review 1. The head of a release rule's pull request is not held (step 2): its
  commits were each reviewed in their own pull request.
- **queued**: started only while a CI VM of its size would start now (`capacity`, the device's admission) or the hub
  hints that another device would take it now (`handover_room`, ADR-631 section 8): the controller takes a check
  only for capacity there is (spec 16 section 6.6); otherwise it waits (`agent_ci_checks_deferred_total`). A check
  the runner refuses with `handover_deferred` (the hub took no handover after all) stays queued the same way.
  Started (`check`, with a key of repository, pull request, head, digest of the definition and name, so a restarted
  controller joins a check that still runs, and with the head it checks -
  repository, pull request number, head SHA and base branch - which the runner gives the check's command as the
  environment `AGENT_CI_*`, ADR-817), its status says "running". When room is short, the heads go in the order of
  `priority_of` (ADR-817): the release pull requests first, then those whose title starts with "Unblocks develop" or
  that carry the label `unblocks-develop` (a repair of the target branch every other pull request waits for), then the
  rest; within one rank the head whose Review 1 comment came first. The order is strict: once a check of a head finds
  no room, no later head starts a check in that tick, so a smaller check never takes the room a larger one ahead of it
  waits for (the head's own other checks may start).
- **running**: `result`; once final, the status becomes `success` (`passed`), `failure` (`failed`, `timed_out`) or
  `error` (`cancelled`, `error`) with a short description (state, duration, counts of the summary) and the link of
  the head's page (`target`, below); the check is audited `ended` with the state, the reason, the size, the duration
  and the VM. The output stays in the encrypted log of the task; GitHub gets no line of it. A check the runner no
  longer knows (`not_found`: the runner restarted) ends `error` (`runner_restarted`) and is never repeated silently.

Which of these statuses reach GitHub is the repository's setting `statuses` (`repos.py`, `aggregate.py`): the
statuses per check above on `agent/<name>` (`checks`), the aggregate of all checks of the head on `agent/ci` alone
(`aggregate`), or both (`both`, the default of the transition). The aggregate is `pending` while a check waits for
Review 1, is queued or runs, `failure`/`error` as soon as one check ended other than `passed` (naming it), `success`
only when every check passed, and `error` "superseded by a newer head" when its head is superseded while a check was
open (a superseded head whose checks had ended gets its final aggregate if GitHub had not taken it). That last word of
a superseded head is posted again every tick until GitHub takes it (`leftovers`), so it does not stay `pending`: at
most `LEFTOVER_KEEP_S` (1 h) and `LEFTOVER_MAX` (200) of them, and one GitHub refuses for good (`PERMANENT`: the
commit is gone, or the client refuses its text, ADR-657) is dropped (`ci.leftover_dropped
reason=<expired|full|kind>`). Its link is the head's page, as for every status of a check.

Every status of a check, the aggregate and the `error` on `agent/ci` start with the digest of the definition they
belong to (`[<digest>] queued`, `definition.stamped`): the merge gate counts a `success` only under the digest of the
base's current file, and leaves out the statuses of an earlier definition.

A status that GitHub did not take is posted again on the next tick (the migration status on the next poll). The app
writes only statuses on the commit of a head and the release pull requests of step 6.

**The page of a head** (ADR-691): every head the controller accepts gets a run ID (`Head.run`, a new UUIDv7). Each
change of a check's state as its page shows it (`shown`: `held` while waiting for Review 1, `queued`, `running`, the
final state, `superseded`) is reported to the runner (`report`), which writes it as an encrypted event `ci.check` of
the head's task with `ref` = the run; the web shows these on the task's tab "CI" and on the head's page
`<task_url>?tab=ci&run=<run>` (`CiConfig.page`, `page_of`), with the encrypted log of each ended check. Reports carry
names, states, closed reasons and times; never the command or a line of output. A final report waits while the runner
still keeps the check's log (`not_ready`), and the last reports of a head that ended are asked again for up to
`ENDING_KEEP_S`. A report that fails changes no check and no status. Every status of a check - `agent/<name>` and the
aggregate `agent/ci`, in each setting of `statuses` - links to that page (`target`); once the runner answered that it
takes no reports (`unknown_op`), to the task, since the page would stay empty. The status of an invalid definition
(step 3, no checks) links to the task.

Metrics: `<textfile dir>/agent_ci.prom` every tick (`Metrics.render`), labels are closed codes only - no repository,
branch or person names: `agent_ci_heads_accepted_total`, `agent_ci_heads_refused_total{reason}`,
`agent_ci_definitions_invalid_total`, `agent_ci_checks_deferred_total`, `agent_ci_checks_held_total`,
`agent_ci_checks_ended_total{state}`, `agent_ci_release_pulls_total{outcome}` (`opened`, `branch_missing`),
`agent_ci_check_failures_total{stage}`, `agent_ci_github_errors_total{call}`, `agent_ci_checks_running`,
`agent_ci_checks_waiting`, `agent_ci_oldest_waiting_seconds`, `agent_ci_oldest_room_wait_seconds` (only checks
whose Review 1 comment was found, ADR-817), `agent_ci_poll_age_seconds`,
`agent_ci_pickup_seconds_{sum,count}` (queued -> started) and `agent_ci_check_seconds_{sum,count}`; of the builds
`agent_ci_builds_total{outcome}` (`BUILD_OUTCOMES`), `agent_ci_build_seconds_sum` (from the start of a build's VM to
its end), `agent_ci_builds_waiting` (heads of build rules that wait) and `agent_ci_publish_errors_total{call}`
(`publish.CALLS`).

The controller never stores a token or the app key; its log lines carry IDs and codes only. The target of an audit row
is an opaque keyed ID of the head or check (`target_of`); only the controller's own log lines `ci.audit` and
`ci.audit_failed` (a failed call whose row the runner may still have taken) tie it to the pull request number.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import re
import secrets
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from cryptography.hazmat.primitives import hashes, hmac

from agent_runner.ci import aggregate
from agent_runner.ci.area import DEFERRED, IMAGE_FILE, IMAGE_MISSING, NOT_READY, Owner
from agent_runner.ci.attribution import RELEASE_RULE, Attribution, Pulls, Refusal, attribute, release_attribution
from agent_runner.ci.bounds import LINK_WAIT_S
from agent_runner.ci.definition import PATH, Check, DefinitionError, parse, stamped, version_of
from agent_runner.ci.github import VENDOR_NAMES, GitHubUnavailable, Pull
from agent_runner.ci.link import LinkDown, LinkRefused
from agent_runner.ci.migrations import MigrationGate
from agent_runner.ci.publish import (
    BUILD,
    RETAG,
    UNCHANGED,
    ArchiveRefused,
    Image,
    Publisher,
    PublishError,
    check_archive,
    read_credential,
)
from agent_runner.ci.repos import Build, CiConfig, Registry, Repository
from agent_runner.crypto.encoding import format_time
from agent_runner.crypto.ids import uuid7
from agent_runner.metrics.textfile import Metric, render

TICK_S = 10.0
ARCHIVE_KEEP_S = 6 * 3600.0
ENDING_KEEP_S = 900.0
"""How long the last reports of a head that ended are asked again (the runner keeps a check's log for up to 300 s)."""
METRICS_FILE = "agent_ci.prom"
DEFINITION_CONTEXT = aggregate.CONTEXT
NEWER_HEAD = aggregate.SUPERSEDED
NEW_DEFINITION = f"superseded by a changed {PATH} on the base"
EVENT = "pull_request"
HELD = aggregate.HELD
"""The pending status of a check held until its head's Review 1 comment exists (ADR-655)."""
STATUS_OF = {"passed": "success", "failed": "failure", "timed_out": "failure", "cancelled": "error", "error": "error"}
FINAL = frozenset(STATUS_OF)
PRIORITY_RELEASE, PRIORITY_UNBLOCKS, PRIORITY_OTHER = 0, 1, 2
"""The ranks of `priority_of`: a lower rank takes the room first (ADR-817)."""
BUILD_CONTEXT = "agent/image"
"""The commit status of a build rule's head (ADR-865 section 4); informational, it gates nothing."""
BUILD_EVENT = "push"
"""The event of a build's audit rows: a new head of a branch."""
BUILD_BASIS = "repository_task"
BUILD_OUTCOMES = ("published", "retagged", "unchanged", "failed", "error", "superseded")
IMAGE_SHA = re.compile(r"[0-9a-f]{64}")
UNKNOWN_FAILURE = "publish_unknown"
"""The reason of a publication that failed in a way the publisher does not name (`Controller._settle`)."""
UNBLOCKS_LABEL = "unblocks-develop"
UNBLOCKS_TITLE = re.compile(r"(?:[0-9a-f]{8} - )?unblocks develop\b", re.IGNORECASE)
"""A title that starts with "Unblocks develop", also behind the session prefix of CONTRIBUTING.md."""


def priority_of(pull: Pull, release: bool) -> int:
    """The rank of a head's checks when room is short (module docstring, "queued"): a release pull request, then a
    repair of the target branch, then every other. Title and labels decide only this order, never whether a check
    runs."""
    if release:
        return PRIORITY_RELEASE
    if UNBLOCKS_LABEL in pull.labels or UNBLOCKS_TITLE.match(pull.title):
        return PRIORITY_UNBLOCKS
    return PRIORITY_OTHER


class Link(Protocol):
    async def call(self, op: str, **body: Any) -> dict[str, Any]: ...


class GitHub(Protocol):
    async def open_pulls(self, repository: Repository) -> list[Pull]: ...

    async def definition(self, repository: Repository, ref: str) -> bytes | None: ...

    async def first_review(self, repository: Repository, number: int, sha: str) -> bool: ...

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

    async def ahead(self, repository: Repository, base: str, head: str) -> int | None: ...

    async def open_release(self, repository: Repository, head: str, base: str, *, title: str, body: str) -> int: ...

    async def branch_head(self, repository: Repository, branch: str) -> str | None: ...


def release_title(head: str, base: str) -> str:
    """The title of a release pull request the controller opens (module docstring step 6)."""
    return f"Release: {head} -> {base}"


def release_body(head: str, base: str, commits: int) -> str:
    """The text of a release pull request the controller opens: the commit count and the checklist of the release
    workflows it replaces (no personal names)."""
    target = "production" if base == "main" else base
    return "\n".join(
        [
            "## Automatic Release PR",
            "",
            f"This PR was opened by agent.dfx.swiss because {head} has commits that {base} lacks.",
            "",
            f"**Commits:** {commits} new commit(s)",
            "",
            "### Checklist",
            "- [ ] Review all changes",
            "- [ ] Verify CI passes",
            f"- [ ] Approve and merge when ready for {target}",
        ]
    )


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
    reported: str | None = None
    """The state of the last report the runner took, `running+` once with its start (`Controller._report`, ADR-691)."""
    ready: bool = False
    """The runner answered `running` for the check: its VM is ready and the command began."""


@dataclass
class Head:
    """The head of an open pull request the controller follows."""

    repository: Repository
    number: int
    sha: str
    attribution: Attribution | None
    runs: list[Run] = field(default_factory=list)
    run: str = field(default_factory=uuid7)
    """The run of the head on the platform (ADR-691): `ref` of its `ci.check` events and the key of its page; a new one
    for every head the controller accepts, also after a restart."""
    queued_at: str = ""
    """When the head's checks were queued (wall clock, `format_time`)."""
    archive: Path | None = None
    extra: list[tuple[str, str, str]] = field(default_factory=list)
    """Statuses of other contexts still to post: `(context, state, description)`."""
    definition: bytes | None = None
    """The base's `.agent/ci.json` the checks come from (None: the base has none)."""
    reviewed: bool = False
    """The defect-free Review 1 comment of this head was posted (`Controller._reviewed`); its checks start only then."""
    review_read_at: float | None = None
    """When GitHub's comments of the pull request were last read for the head's Review 1 comment."""
    summary_posted: tuple[str, str] | None = None
    """The aggregate status (`aggregate.aggregate`) GitHub took last for this head."""
    base_ref: str = ""
    """The pull request's base branch; the check's command gets it as `AGENT_CI_BASE_REF` (ADR-817)."""
    priority: int = PRIORITY_OTHER
    """The rank of the head's checks when room is short (`priority_of`)."""
    reviewed_at: float | None = None
    """When the controller found the head's Review 1 comment (its clock); within a rank the earlier goes first."""

    @property
    def order(self) -> tuple[int, float]:
        """The key of the order in which the heads' queued checks take free room (module docstring, "queued")."""
        return self.priority, float("inf") if self.reviewed_at is None else self.reviewed_at

    def facts(self) -> dict[str, Any]:
        """The head as the runner gives it to a check's command (`AGENT_CI_*`, `area.head_env`)."""
        return {"repo": self.repository.repo, "number": self.number, "sha": self.sha, "base_ref": self.base_ref}

    @property
    def done(self) -> bool:
        return all(run.state in FINAL for run in self.runs)

    @property
    def version(self) -> str:
        """The digest of `definition` (`definition.version_of`): part of each check's key, so a changed definition
        never joins a check of the earlier one in the runner, and in front of each status description of the head."""
        return version_of(self.definition)

    def summary(self) -> tuple[str, str]:
        """The aggregate status of the head's checks (`aggregate.aggregate`)."""
        return aggregate.aggregate([(run.check.name, run.state) for run in self.runs], held=not self.reviewed)


LEFTOVER_KEEP_S = 3600.0
"""How long the last aggregate of a superseded head is posted again at most (`Controller._flush`). Not `ENDING_KEEP_S`:
that bounds asking the runner for the reports of an ended head (by the runner's keep of a check's log); this bounds
posting a status to GitHub, which also ends at GitHub's permanent refusal (`PERMANENT`) or once the head is followed
again."""
LEFTOVER_MAX = 200
"""At most this many leftovers wait; a new one drops the oldest."""
PERMANENT = frozenset({"not_found", "unprocessable", "gone", VENDOR_NAMES})
"""Refusals that a later post does not change (the commit is gone, GitHub refuses the status for good, or the client
refuses its text, ADR-657)."""


@dataclass(frozen=True)
class Leftover:
    """A status of a head the controller no longer follows that GitHub has not taken yet (`Controller._flush`)."""

    repository: Repository
    sha: str
    context: str
    state: str
    description: str
    link: str | None
    since: float
    """When the head was superseded (the controller's clock)."""


@dataclass
class BuildRun:
    """One head of a build rule on its way (module docstring, **Builds**): `phase` is `queued` (waiting), `judging`
    (the registry is asked), `retagging`, `ready` (to build, waiting for room), `running` (its VM) or `publishing`."""

    sha: str
    queued_at: float
    phase: str = "queued"
    task: asyncio.Future[Any] | None = None
    """The registry work of `judging`, `retagging` or `publishing` (in a thread)."""
    retry_at: float | None = None
    """A registry that did not answer: asked again from then on."""
    archive: Path | None = None
    check_id: str | None = None
    started_at: float | None = None
    accepted: bool = False
    """The build was audited `accepted` (its VM was asked for)."""
    duration_ms: int | None = None
    workvm_id: str | None = None
    image: str | None = None
    """The name of its image archive in `images` while it is published."""


@dataclass
class BuildRule:
    """A build rule of a repository and the heads of its branch (module docstring step 7)."""

    repository: Repository
    index: int
    build: Build
    missing: bool = False
    """The branch was missing at the last look (logged once)."""
    active: BuildRun | None = None
    queued: BuildRun | None = None
    judged: set[str] = field(default_factory=set)
    """Heads that ended in any way in this start of the controller: never built again in it."""
    statuses: list[tuple[str, str, str]] = field(default_factory=list)
    """`agent/image` statuses still to post: `(sha, state, description)`."""

    @property
    def order(self) -> tuple[int, float]:
        """Its rank among the waiting work (`Head.order`): with the release pull requests, by when its head waits."""
        run = self.active or self.queued
        return PRIORITY_RELEASE, 0.0 if run is None else run.queued_at

    @property
    def waiting(self) -> int:
        """Its heads that wait: the queued one and an active one whose VM was not asked for yet."""
        started = self.active is not None and self.active.phase in ("running", "publishing")
        return int(self.queued is not None) + int(self.active is not None and not started)


@dataclass
class Metrics:
    accepted: int = 0
    invalid: int = 0
    deferred: int = 0
    held: int = 0
    refused: Counter[str] = field(default_factory=Counter)
    ended: Counter[str] = field(default_factory=Counter)
    releases: Counter[str] = field(default_factory=Counter)
    failures: Counter[str] = field(default_factory=Counter)
    github: Counter[str] = field(default_factory=Counter)
    pickup: list[float] = field(default_factory=lambda: [0.0, 0.0])
    duration: list[float] = field(default_factory=lambda: [0.0, 0.0])
    builds: Counter[str] = field(default_factory=Counter)
    """Builds by outcome (`BUILD_OUTCOMES`)."""
    build_seconds: float = 0.0
    publish_errors: Counter[str] = field(default_factory=Counter)
    """Failed calls at a registry, by call (`publish.CALLS`)."""
    polled_at: float | None = None
    started_at: float | None = None
    """When the controller started (its clock): before its first complete poll the poll age counts from here, so a
    controller that never completes one shows a growing age, not 0 (ADR-817, `ci-controller-polls-failing`)."""

    @staticmethod
    def observe(pair: list[float], seconds: float) -> None:
        pair[0] += max(0.0, seconds)
        pair[1] += 1

    def render(self, heads: Sequence[Head], now: float, builds: Sequence[BuildRule] = ()) -> str:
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
        # ADR-817: only checks whose Review 1 comment was found wait for room; the wait counts from the later of their
        # queueing and the finding (a check held for Review 1 waits for the review, not for the platform)
        room = max(
            (
                now - max(run.queued_at, head.reviewed_at if head.reviewed_at is not None else run.queued_at)
                for head in heads
                if head.reviewed
                for run in head.runs
                if run.state == "queued"
            ),
            default=0.0,
        )
        since = self.polled_at if self.polled_at is not None else self.started_at
        age = 0.0 if since is None else now - since
        metrics = [
            counter("agent_ci_heads_accepted_total", "Pull request heads whose checks run.", None, self.accepted),
            counter("agent_ci_heads_refused_total", "Heads not checked, by reason.", "reason", self.refused),
            counter("agent_ci_definitions_invalid_total", f"Heads with an invalid {PATH}.", None, self.invalid),
            counter("agent_ci_checks_deferred_total", "Ticks a queued check waited for capacity.", None, self.deferred),
            counter(
                "agent_ci_checks_held_total", "Ticks a queued check waited for the Review 1 comment.", None, self.held
            ),
            counter("agent_ci_checks_ended_total", "Checks that ended, by state.", "state", self.ended),
            counter(
                "agent_ci_release_pulls_total",
                "Release pull requests opened, and polls a release rule found a branch missing.",
                "outcome",
                self.releases,
            ),
            counter("agent_ci_check_failures_total", "Checks not started, by stage.", "stage", self.failures),
            counter("agent_ci_github_errors_total", "Calls at GitHub that failed, by call.", "call", self.github),
            gauge("agent_ci_checks_running", "Checks running in a CI VM.", sum(run.state == "running" for run in runs)),
            gauge("agent_ci_checks_waiting", "Checks queued for capacity.", len(waiting)),
            gauge("agent_ci_oldest_waiting_seconds", "Age of the oldest queued check.", round(oldest, 3)),
            gauge(
                "agent_ci_oldest_room_wait_seconds",
                "How long the oldest check whose Review 1 comment was found has waited for room.",
                round(room, 3),
            ),
            gauge("agent_ci_poll_age_seconds", "Seconds since the last complete poll.", round(age, 3)),
            counter("agent_ci_builds_total", "Heads of build rules that ended, by outcome.", "outcome", self.builds),
            counter("agent_ci_build_seconds_sum", "From the start of a build's VM to its end.", None, 0),
            gauge("agent_ci_builds_waiting", "Heads of build rules that wait.", sum(rule.waiting for rule in builds)),
            counter(
                "agent_ci_publish_errors_total",
                "Calls at a registry that failed, by call.",
                "call",
                self.publish_errors,
            ),
        ]
        metrics[-3].samples = [((), round(self.build_seconds, 3))]
        for name, text, pair in (
            ("agent_ci_pickup_seconds", "From queueing a check to its start.", self.pickup),
            ("agent_ci_check_seconds", "From a check's start to its end.", self.duration),
        ):
            metrics.append(counter(f"{name}_sum", text, None, 0))
            metrics[-1].samples = [((), round(pair[0], 3))]
            metrics.append(counter(f"{name}_count", text, None, int(pair[1])))
        return render(metrics)


def _keyed_digest(key: bytes, text: str) -> str:
    """HMAC-SHA-256 of `text` under `key` in hex, with the platform's one crypto library (04-crypto.md)."""
    mac = hmac.HMAC(key, hashes.SHA256())
    mac.update(text.encode())
    return mac.finalize().hex()


def target_of(key: bytes, repository: str, number: int, sha: str, name: str | None = None) -> str:
    """The audit target of a head (`ci:<24 hex>`) or of one of its checks (`ci:<24 hex>:<8 hex>`): HMAC-SHA-256 under
    the controller's own random key (`Controller.audit_key`, kept in memory only), so the hub learns no repository,
    pull request number, commit or check name. The controller's log lines `ci.audit` and `ci.audit_failed` name the
    target next to the pull request number (no repository: log lines carry IDs and codes only)."""
    head = f"{repository}#{number}@{sha}"
    target = "ci:" + _keyed_digest(key, head)[:24]
    if name is None:
        return target
    return target + ":" + _keyed_digest(key, f"{head}/{name}")[:8]


def build_target(key: bytes, repository: str, branch: str, sha: str) -> str:
    """The audit target of a build of a branch head (`ci:<24 hex>`), keyed like `target_of`: the hub learns no
    repository, branch or commit."""
    return "ci:" + _keyed_digest(key, f"{repository}>{branch}@{sha}")[:24]


def _image_of(value: object) -> tuple[str, int, str] | None:
    """`(name, bytes, sha256)` of the image archive a build's result names (`area.Area.build`), None when it does not
    fit."""
    if not isinstance(value, dict):
        return None
    name, size, digest = value.get("name"), value.get("bytes"), value.get("sha256")
    if not isinstance(name, str) or IMAGE_FILE.fullmatch(name) is None:
        return None
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        return None
    if not isinstance(digest, str) or IMAGE_SHA.fullmatch(digest) is None:
        return None
    return name, size, digest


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
    """The `Pulls` port over the runner's `pull` (pull requests a session of the platform created), naming the
    repository's organization so the runner asks the hub only in that organization's workgroups."""

    link: Link
    config: CiConfig

    async def find(self, repo: str, number: int) -> Owner | None:
        repository = self.config.repository(repo)
        org = {} if repository is None else {"org_id": repository.org_id}
        answer = await self.link.call("pull", repo=repo, number=number, **org)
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
    """Heads not checked: `(repository key, number)` -> head SHA (audited when it is refused, and not again while
    the entry names that head; the entries live in memory only)."""
    unattributed: set[tuple[str, int]] = field(default_factory=set)
    """Pull requests without an owner yet that are asked again until `LINK_WAIT_S` (logged once)."""
    missing: set[tuple[str, str, str]] = field(default_factory=set)
    """Release rules `(repository key, head, base)` whose branch was missing at the last look (logged once)."""
    metrics: Metrics = field(default_factory=Metrics)
    migrations: MigrationGate | None = None
    """Step 5 of the module docstring (None: not checked)."""
    audit_key: bytes = field(default_factory=lambda: secrets.token_bytes(32), repr=False)
    """The key of the audit targets (`target_of`), new with every start of the controller."""
    app: Callable[[], Awaitable[str]] | None = None
    """Reads the app's slug at GitHub (`AppGitHub.app_slug`) for `announce` (None: the runner gets no app named)."""
    slug: str | None = None
    leftovers: list[Leftover] = field(default_factory=list)
    """The last aggregate of superseded heads that GitHub has not taken yet, posted again every tick (`_flush`)."""
    reports: bool = True
    """The runner takes reports (`_report`); False once it answered `unknown_op` (an older runner)."""
    ending: list[tuple[Head, float]] = field(default_factory=list)
    """Heads that ended with reports the runner has not taken yet, and since when (`advance` asks again)."""
    build_rules: list[BuildRule] = field(default_factory=list)
    """The build rules of the configuration (module docstring step 7), in its order."""
    publisher_for: Callable[[Registry], Publisher] | None = None
    """Makes the publisher of a registry (None: `Publisher` with the credential file of the configuration)."""
    publishers: dict[str, Publisher] = field(default_factory=dict)
    """The publisher of each registry host, made once (it keeps its bearer tokens in memory)."""

    def __post_init__(self) -> None:
        if self.metrics.started_at is None:
            self.metrics.started_at = self.clock()
        if not self.build_rules:
            self.build_rules = [
                BuildRule(repository, index, build)
                for repository in self.config.repositories
                for index, build in enumerate(repository.builds)
            ]

    @property
    def pulls(self) -> Pulls:
        return RunnerPulls(self.link, self.config)

    # -- audit -----------------------------------------------------------------------------------------------------

    async def _audit(
        self,
        task_id: str,
        head: tuple[Repository, int, str],
        stage: str,
        *,
        check: str | None = None,
        result: str = "ok",
        reason: str | None = None,
        state: str | None = None,
        size: str | None = None,
        duration_ms: int | None = None,
        workvm_id: str | None = None,
        basis: str = "pull_request",
    ) -> bool:
        repository, number, sha = head
        target = target_of(self.audit_key, repository.key, number, sha, check)
        detail = {
            "stage": stage,
            "event": EVENT,
            "basis": None if stage == "refused" else basis,
            "reason": reason,
            "result": state,
            "size": size,
            "duration_ms": duration_ms,
            "workvm_id": workvm_id,
        }
        return await self._audit_row(task_id, target, f"number={number}", result, detail)

    async def _audit_row(self, task_id: str, target: str, place: str, result: str, detail: Mapping[str, Any]) -> bool:
        """One audit row `ci.job` through the runner; `place` names it in the controller's own log line (a pull
        request's number or a build rule's index)."""
        stage = detail["stage"]
        try:
            await self.link.call("audit", task_id=task_id, target_id=target, result=result, detail=dict(detail))
        except (LinkDown, LinkRefused) as error:
            self.log(f"ci.audit_failed {place} target={target} stage={stage} error={type(error).__name__}")
            return False
        self.log(f"ci.audit {place} target={target} stage={stage}")
        return True

    # -- polling ---------------------------------------------------------------------------------------------------

    async def poll(self) -> None:
        """Module docstring steps 1-6 for every repository."""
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
            await self._releases(repository, pulls)
        for rule in self.build_rules:  # step 7: also when the pull requests of the repository could not be read
            await self._branch(rule)
        if complete:
            self.metrics.polled_at = self.clock()
        self.sweep_spool()

    async def _releases(self, repository: Repository, pulls: Sequence[Pull]) -> None:
        """Module docstring step 6: open the release pull request of each rule that has none open and whose head
        branch has commits the base branch lacks. `pulls` is the complete list of the open pull requests (`open_pulls`
        fails rather than answer part of it)."""
        for index, (head_ref, base_ref) in enumerate(repository.releases):
            rule = (repository.key, head_ref, base_ref)
            if any(pull.same_repository and pull.head_ref == head_ref and pull.base_ref == base_ref for pull in pulls):
                self.missing.discard(rule)
                continue
            try:
                ahead = await self.github.ahead(repository, base_ref, head_ref)
            except GitHubUnavailable as error:
                self.metrics.github["release_compare"] += 1
                self.log(f"ci.github_failed call=release_compare error={error.kind}")
                continue
            if ahead is None:
                self.metrics.releases["branch_missing"] += 1
                if rule not in self.missing:
                    self.missing.add(rule)
                    self.log(f"ci.release_branch_missing rule={index}")
                continue
            self.missing.discard(rule)
            if ahead == 0:
                continue
            try:
                number = await self.github.open_release(
                    repository,
                    head_ref,
                    base_ref,
                    title=release_title(head_ref, base_ref),
                    body=release_body(head_ref, base_ref, ahead),
                )
            except GitHubUnavailable as error:
                self.metrics.github["release_open"] += 1
                self.log(f"ci.github_failed call=release_open error={error.kind}")
                continue
            self.metrics.releases["opened"] += 1
            self.log(f"ci.release_opened number={number} commits={ahead} task_id={repository.task_id}")

    async def _close_gone(self, repository: Repository, open_numbers: set[int]) -> None:
        for key, head in list(self.heads.items()):
            if head.repository.key == repository.key and head.number not in open_numbers:
                await self._end_head(head, "closed")
                del self.heads[key]
        for key in [key for key in self.refused if key[0] == repository.key and key[1] not in open_numbers]:
            del self.refused[key]
        self.unattributed -= {
            key for key in self.unattributed if key[0] == repository.key and key[1] not in open_numbers
        }

    async def _end_head(self, head: Head, reason: str, note: str = NEWER_HEAD) -> None:
        """Cancel the checks of a head that is no longer the head of an open pull request, or whose base changed its
        definition; a superseded head's open checks, and its aggregate while one was open, become `error` with `note`
        ("superseded by a newer head" or by a changed definition of the base). A superseded head whose checks had all
        ended gets its final aggregate when GitHub had not taken it yet. Each of these statuses carries the head's
        digest (`definition.stamped`)."""
        repository = head.repository
        superseded = reason == "superseded" and not head.done
        last = ("error", note) if superseded else head.summary()
        for run in head.runs:
            if run.state in FINAL:
                continue
            if run.check_id is not None:
                with contextlib.suppress(LinkDown, LinkRefused):
                    await self.link.call("cancel", check_id=run.check_id, reason=reason)
            run.state, run.reason = "cancelled", reason
            self.metrics.ended["cancelled"] += 1
            if superseded and repository.per_check:
                with contextlib.suppress(GitHubUnavailable):
                    await self.github.status(
                        repository,
                        head.sha,
                        state="error",
                        context=run.check.context,
                        description=stamped(head.version, note),
                        target_url=self.target(head),
                    )
            await self._audit_end(head, run, duration_ms=None, workvm_id=None)
        if reason == "superseded" and repository.aggregated and head.runs and last != head.summary_posted:
            # the last aggregate GitHub took may still be pending (its final post was refused): post the head's
            # last word, again on later ticks until GitHub takes it (`_flush`)
            state, description = last
            item = Leftover(
                repository,
                head.sha,
                aggregate.CONTEXT,
                state,
                stamped(head.version, description),
                self.target(head),
                self.clock(),
            )
            self.leftovers.append(item)
            if len(self.leftovers) > LEFTOVER_MAX:
                self._drop(self.leftovers[0], "full")
            await self._flush(item)
        if not await self._report(head):
            self.ending.append((head, self.clock()))  # its last reports are asked again (`advance`)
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
        release = release_attribution(repository, pull.number, pull.head_ref, pull.base_ref, pull.same_repository)
        if release is not None:
            await self._accept(repository, pull, release)
            return
        try:
            decision = await attribute(repository.repo, pull.number, self.config, self.pulls)
        except (LinkDown, LinkRefused) as error:
            self.log(f"ci.attribution_failed number={pull.number} error={type(error).__name__}")
            return  # asked again on the next poll
        if isinstance(decision, Refusal) and self._link_may_come(pull, decision):
            if key not in self.unattributed:
                self.unattributed.add(key)
                self.log(f"ci.head_unattributed number={pull.number} wait_s={int(LINK_WAIT_S)}")
            return  # asked again on the next poll: the creating device may not have registered its link yet
        self.unattributed.discard(key)
        if isinstance(decision, Refusal):
            self.refused[key] = pull.head_sha
            self.metrics.refused[decision.reason] += 1
            self.log(f"ci.head_refused number={pull.number} reason={decision.reason}")
            await self._audit(
                repository.task_id,
                (repository, pull.number, pull.head_sha),
                "refused",
                result="denied",
                reason=decision.reason,
            )
            return
        await self._accept(repository, pull, decision)

    def _link_may_come(self, pull: Pull, refusal: Refusal) -> bool:
        """A pull request without an owner yet that is younger than `LINK_WAIT_S`: the device that created it registers
        its hub link asynchronously (`contexts.prlinks`, retried with backoff), so "no link" is not final yet."""
        if refusal.reason != "pull_request_not_from_agent" or pull.created_at is None:
            return False
        return self.wall() - pull.created_at < LINK_WAIT_S

    def _store(self, head: Head) -> None:
        """Follow `head`; a head that comes back is followed anew, so the last word of its earlier turn (a leftover)
        no longer applies. Until then - also when its acceptance ends early - the leftover stays."""
        self.leftovers = [
            item for item in self.leftovers if (item.repository.key, item.sha) != (head.repository.key, head.sha)
        ]
        self.heads[(head.repository.key, head.number)] = head

    async def _accept(self, repository: Repository, pull: Pull, attribution: Attribution) -> None:
        read, raw = await self._definition(repository, pull.base_ref)
        if not read:
            return
        # a release rule's head is not held for a Review 1 comment (`attribution.release_attribution`)
        head = Head(
            repository,
            pull.number,
            pull.head_sha,
            attribution,
            definition=raw,
            reviewed=attribution.release,
            base_ref=pull.base_ref,
            priority=priority_of(pull, attribution.release),
            reviewed_at=self.clock() if attribution.release else None,
        )
        if raw is None:
            self._store(head)  # nothing to check
            self.log(f"ci.head_without_checks number={pull.number}")
            return
        try:
            checks = parse(raw, repository.size)
        except DefinitionError as error:
            self.metrics.invalid += 1
            head.extra.append((DEFINITION_CONTEXT, "error", stamped(head.version, str(error))))
            self._store(head)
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
        head.queued_at = format_time(datetime.fromtimestamp(self.wall(), UTC))
        head.runs = [Run(check, now, want=("pending", "queued")) for check in checks]
        self._store(head)
        self.metrics.accepted += 1
        rule = f" rule={RELEASE_RULE}" if attribution.release else ""
        self.log(
            f"ci.head_accepted number={pull.number} checks={len(checks)} task_id={attribution.owner.task_id}{rule}"
        )
        await self._audit(
            attribution.owner.task_id,
            (repository, pull.number, pull.head_sha),
            "accepted",
            basis=attribution.basis,
            reason=RELEASE_RULE if attribution.release else None,
        )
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
        """Name the app (`announce`), post the leftovers of superseded heads again (`_flush`), report again what heads
        that ended still owe (`ending`), start queued checks while there is capacity and their head has its Review 1
        comment, read the running ones, post the statuses."""
        await self.announce()
        await self._flush()
        ending: list[tuple[Head, float]] = []
        for head, since in self.ending:
            if await self._report(head):
                continue
            if self.clock() - since < ENDING_KEEP_S:
                ending.append((head, since))
            else:
                self.log(f"ci.report_dropped number={head.number}")
        self.ending = ending
        fits: dict[str, bool] = {}
        # by rank, then by the time of the Review 1 comment (`Head.order`); `sorted` keeps the order of acceptance. Once
        # a check of a head found no room, no later head starts a check in this tick: a smaller check of a lower rank
        # never takes the room a larger one ahead of it waits for (ADR-817); the head's own other checks may start.
        waiting = False
        # the build rules rank with the release pull requests (module docstring, **Builds**)
        work: list[Head | BuildRule] = [*self.heads.values(), *self.build_rules]
        for item in sorted(work, key=lambda found: found.order):
            if isinstance(item, BuildRule):
                waiting = await self._advance_build(item, fits, waiting) or waiting
                continue
            head = item
            if not head.reviewed and any(run.state == "queued" for run in head.runs):
                await self._review(head)
            waiting = await self._advance_runs(head, fits, waiting) or waiting
            await self._post(head)
            if head.done:
                self._drop_archive(head)

    async def _advance_runs(self, head: Head, fits: dict[str, bool], waiting: bool) -> bool:
        """Hold, start or follow each check of the head (`advance`); `waiting`: a check of an earlier head found no
        room, so none of this head starts. Whether a check of this head found no room."""
        deferred = False
        for run in head.runs:
            if run.state == "queued" and not head.reviewed:
                run.want = ("pending", HELD)
                self.metrics.held += 1
            elif run.state == "queued":
                if run.want == ("pending", HELD):
                    run.want = ("pending", "queued")  # Review 1 is there: the check waits for capacity only
                if waiting:
                    self.metrics.deferred += 1
                elif not await self._start(head, run, fits):
                    deferred = True
            elif run.state == "running":
                await self._follow(head, run)
        return deferred

    async def _review(self, head: Head) -> None:
        """Mark the head reviewed, and when, once its Review 1 comment exists (`_reviewed`)."""
        head.reviewed = await self._reviewed(head)
        if head.reviewed:
            head.reviewed_at = self.clock()

    async def _reviewed(self, head: Head) -> bool:
        """Whether the defect-free Review 1 comment of the head was posted (ADR-655): the runner's record of this device
        (`review`) every tick, else GitHub at most once per `poll_seconds` (`first_review`, a Review 1 comment posted
        on another device; spec 16 section 18.6). A runner or GitHub that does not answer holds the checks."""
        try:
            answer = await self.link.call("review", repo=head.repository.repo, sha=head.sha)
        except (LinkDown, LinkRefused) as error:
            self.log(f"ci.review_unknown number={head.number} error={type(error).__name__}")
            answer = {}
        if answer.get("first") is True:
            self.log(f"ci.review_found number={head.number} source=runner")
            return True
        now = self.clock()
        if head.review_read_at is not None and now - head.review_read_at < self.config.poll_seconds:
            return False
        head.review_read_at = now
        try:
            found = await self.github.first_review(head.repository, head.number, head.sha)
        except GitHubUnavailable as error:
            self.metrics.github["review"] += 1
            self.log(f"ci.github_failed call=review error={error.kind}")
            return False
        if found:
            self.log(f"ci.review_found number={head.number} source=github")
        return found

    async def _start(self, head: Head, run: Run, fits: dict[str, bool]) -> bool:
        """Start the check when a VM of its size fits; False when it waits for room (`advance` then starts no check of
        a later head in this tick)."""
        size = run.check.size
        if size not in fits:
            try:
                fits[size] = (await self.link.call("capacity", size=size)).get("fits") is True
            except (LinkDown, LinkRefused):
                fits[size] = False
        if not fits[size]:
            self.metrics.deferred += 1
            return False
        if head.archive is None or head.attribution is None:
            self.metrics.deferred += 1
            return True  # nothing this head could start: it holds no room the heads after it need
        fits.pop(size)  # this check takes the room: the next one asks again
        check = run.check
        try:
            answer = await self.link.call(
                "check",
                owner=head.attribution.owner.body(),
                archive=head.archive.name,
                key=f"{head.repository.key}#{head.number}@{head.sha}/{head.version}/{check.name}",
                head=head.facts(),
                check={
                    "name": check.name,
                    "command": check.command,
                    "cwd": check.cwd,
                    "size": check.size,
                    "timeout_seconds": check.timeout_seconds,
                },
            )
        except LinkDown:
            return True  # the runner is away: try again on the next tick (it answers no later head either)
        except LinkRefused as refused:
            if refused.code == DEFERRED:  # the hub would not take it now (ADR-631 section 8): still queued
                self.metrics.deferred += 1
                return False  # it waits for room like a check without capacity
            self.metrics.failures[refused.code] += 1
            self.log(f"ci.check_refused number={head.number} check={check.name} code={refused.code}")
            await self._ended(head, run, {"state": "error", "reason": refused.code})
            return True
        run.check_id, run.started_at, run.state = str(answer["check_id"]), self.clock(), "running"
        run.want = ("pending", "running")
        self.metrics.observe(self.metrics.pickup, run.started_at - run.queued_at)
        self.log(f"ci.check_started number={head.number} check={check.name} check_id={run.check_id}")
        return True

    async def _follow(self, head: Head, run: Run) -> None:
        try:
            answer = await self.link.call("result", check_id=run.check_id)
        except LinkDown:
            return
        except LinkRefused as refused:
            reason = "runner_restarted" if refused.code == "not_found" else refused.code
            await self._ended(head, run, {"state": "error", "reason": reason})
            return
        if answer.get("state") == "running":
            run.ready = True  # its VM is ready and the command began: the page shows its start (`_report`)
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
            (head.repository, head.number, head.sha),
            "ended",
            check=run.check.name,
            result="ok" if run.state == "passed" else "failed",
            reason=run.reason,
            state=run.state,
            size=run.check.size,
            duration_ms=duration_ms,
            workvm_id=workvm_id,
            basis=head.attribution.basis,
        )

    async def _post(self, head: Head) -> None:
        """Report the head's checks for its page (`_report`) first, then post every status of the head that GitHub does
        not have yet (module docstring): per check while the repository's `statuses` names them, the aggregate
        `agent/ci` while it names that. So the run's first event is normally on its way before a status can name its
        page; a runner that is away or refuses the report does not hold the statuses back (ADR-691 section 3). The
        statuses of the checks - `agent/<name>` and the aggregate - link to the head's page (`target`); a status of a
        head without checks (an invalid definition) links to the task."""
        await self._report(head)
        link = None if head.attribution is None else self.config.link(head.attribution.owner.task_id)
        for context, state, description in list(head.extra):
            if await self._status(head, context, state, description, link):
                head.extra.remove((context, state, description))
        page = self.target(head)
        if head.repository.per_check:
            for run in head.runs:
                if run.want is not None and run.want != run.posted:
                    state, description = run.want
                    if await self._status(head, run.check.context, state, stamped(head.version, description), page):
                        run.posted = run.want
        if head.repository.aggregated and head.runs:
            summary = head.summary()
            if summary != head.summary_posted and await self._status(
                head, aggregate.CONTEXT, summary[0], stamped(head.version, summary[1]), page
            ):
                head.summary_posted = summary

    def _drop(self, item: Leftover, reason: str) -> None:
        self.leftovers.remove(item)
        self.log(f"ci.leftover_dropped reason={reason}")

    async def _flush(self, only: Leftover | None = None) -> None:
        """Post the leftovers (`Leftover`), or `only` that one, again; each stays until GitHub takes it, refuses it for
        good (`PERMANENT`) or `LEFTOVER_KEEP_S` passed."""
        now = self.clock()
        for item in list(self.leftovers) if only is None else [only]:
            if now - item.since >= LEFTOVER_KEEP_S:
                self._drop(item, "expired")
                continue
            try:
                await self.github.status(
                    item.repository,
                    item.sha,
                    state=item.state,
                    context=item.context,
                    description=item.description,
                    target_url=item.link,
                )
            except GitHubUnavailable as error:
                self.metrics.github["status"] += 1
                self.log(f"ci.github_failed call=status error={error.kind}")
                if error.kind in PERMANENT:
                    self._drop(item, error.kind)
                continue
            self.leftovers.remove(item)

    # -- the page of a head (ADR-691) ------------------------------------------------------------------------------

    def page_of(self, head: Head) -> str | None:
        """The page of the head's checks on agent.dfx.swiss (`CiConfig.page`), the target URL of the statuses of the
        head's checks (`target`); None without an owner or without `task_url`."""
        return None if head.attribution is None else self.config.page(head.attribution.owner.task_id, head.run)

    def target(self, head: Head) -> str | None:
        """The target URL of the statuses of the head's checks, per check and aggregate: the head's page (`page_of`)
        while the runner takes reports; the task's link once it answered that it does not (`reports`, an older runner
        whose page would stay empty); None without an owner or without `task_url`."""
        if head.attribution is None:
            return None
        return self.page_of(head) if self.reports else self.config.link(head.attribution.owner.task_id)

    @staticmethod
    def shown(head: Head, run: Run) -> str:
        """The state of a check as its page shows it: `held` while it waits for its head's Review 1 comment (ADR-655),
        `superseded` when a newer head cancelled it, else its own state."""
        if run.state == "queued" and not head.reviewed:
            return "held"
        if run.state == "cancelled" and run.reason == "superseded":
            return "superseded"
        return run.state

    async def _report(self, head: Head) -> bool:
        """Report every check of the head whose shown state the runner has not taken yet (`report`, an event
        `ci.check` of the owner's session, ADR-691); True when every check is reported. A runner that is away, and a
        final report the runner answers `not_ready` (it still keeps the check's log), are asked again on the next tick -
        also for a head that ended meanwhile (`ending`, at most `ENDING_KEEP_S`); any other refusal is logged and not
        repeated; a runner without `report` (an older version, `unknown_op`) gets no report until the controller
        restarts. A running check is reported once more when its VM is ready (`Run.ready`), so the page gets its start.
        Nothing of this changes a check or a commit status."""
        if not self.reports or head.attribution is None:
            return True
        owner = head.attribution.owner.body()
        done = True
        place = {"repo": head.repository.repo, "number": head.number, "sha": head.sha}
        for run in head.runs:
            state = self.shown(head, run)
            seen = f"{state}+" if state == "running" and run.ready else state
            if seen == run.reported:
                continue
            try:
                await self.link.call(
                    "report",
                    owner=owner,
                    run=head.run,
                    head=place,
                    check=run.check.name,
                    state=state,
                    reason=run.reason,
                    check_id=run.check_id,
                    queued_at=head.queued_at,
                )
            except LinkDown:
                return False
            except LinkRefused as refused:
                if refused.code == "unknown_op":
                    self.reports = False
                    self.log("ci.report_unsupported")
                    return True
                if refused.code == NOT_READY:
                    done = False
                    continue
                self.log(f"ci.report_refused number={head.number} check={run.check.name} code={refused.code}")
            run.reported = seen
        return done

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

    # -- builds of branch heads (ADR-865) --------------------------------------------------------------------------

    async def _branch(self, rule: BuildRule) -> None:
        """Module docstring step 7: read the head of the rule's branch and queue it when it is new."""
        try:
            sha = await self.github.branch_head(rule.repository, rule.build.branch)
        except GitHubUnavailable as error:
            self.metrics.github["branch"] += 1
            self.log(f"ci.github_failed call=branch error={error.kind}")
            return
        if sha is None:
            if not rule.missing:
                rule.missing = True
                self.log(f"ci.build_branch_missing rule={rule.index}")
            return
        rule.missing = False
        known = [run.sha for run in (rule.active, rule.queued) if run is not None]
        if sha in rule.judged or sha in known:
            return
        if rule.active is not None and rule.active.phase in ("queued", "ready") and rule.active.task is None:
            self._supersede(rule, rule.active)  # nothing of it started: a newer head replaces it
            rule.active = None
        if rule.queued is not None:
            self._supersede(rule, rule.queued)
        rule.queued = BuildRun(sha, self.clock())
        self.log(f"ci.build_queued rule={rule.index}")

    def _supersede(self, rule: BuildRule, run: BuildRun) -> None:
        """A waiting head that a newer one replaces: it never builds (module docstring step 7)."""
        self.metrics.builds["superseded"] += 1
        self._drop_build_archive(run)
        self.log(f"ci.build_superseded rule={rule.index}")

    def _publisher(self, build: Build) -> Publisher:
        registry = self.config.registries[build.registry]
        found = self.publishers.get(registry.host)
        if found is None:
            if self.publisher_for is not None:
                found = self.publisher_for(registry)
            else:
                path = registry.credential_file
                found = Publisher(registry.host, registry.token_host, lambda: read_credential(path))
            self.publishers[registry.host] = found
        return found

    async def _advance_build(  # noqa: PLR0911 - one return per phase
        self, rule: BuildRule, fits: dict[str, bool], waiting: bool
    ) -> bool:
        """The rule's builds on this tick (module docstring, **Builds**); whether its build found no room (`advance`
        then starts nothing of a later rank)."""
        await self._post_build(rule)
        if rule.active is None and rule.queued is not None:
            rule.active, rule.queued = rule.queued, None
        run = rule.active
        if run is None:
            return False
        if run.task is not None:
            if not run.task.done():
                return False
            await self._settle(rule, run)
            if rule.active is not run or run.phase != "ready":
                return False
        if run.phase == "running":
            await self._follow_build(rule, run)
            return False
        if run.phase == "queued":
            if self._same_head_busy(rule, run):
                return False  # another rule of the image works on this head: judged once that one ended (a retag)
            if run.retry_at is None or self.clock() >= run.retry_at:
                publisher = self._publisher(rule.build)
                run.phase = "judging"
                run.task = asyncio.ensure_future(
                    asyncio.to_thread(publisher.state, rule.build.image, run.sha, rule.build.tag)
                )
            return False
        if waiting:
            return False
        return await self._start_build(rule, run, fits)

    def _same_head_busy(self, rule: BuildRule, run: BuildRun) -> bool:
        """Another rule of the same image works on the same head (judging, retagging, waiting for room, building or
        publishing): two rules whose branches stand on one commit (`develop` and `staging` after a release) would both
        build it and both write `<image>:<sha>` with different manifests. The second waits and is judged once the first
        ended - then the commit tag exists, and it only moves its own channel tag."""
        return any(
            other is not rule
            and other.build.image == rule.build.image
            and other.active is not None
            and other.active.sha == run.sha
            and other.active.phase != "queued"
            for other in self.build_rules
        )

    async def _settle(self, rule: BuildRule, run: BuildRun) -> None:
        """Take the result of the run's registry work (`BuildRun.task`)."""
        task, run.task = run.task, None
        assert task is not None
        phase = run.phase
        try:
            result = task.result()
        except PublishError as error:
            self.metrics.publish_errors[error.call] += 1
            self.log(f"ci.publish_failed rule={rule.index} call={error.call} reason={error.reason}")
            if phase == "judging":  # nothing changed at the registry: asked again from the next poll on
                run.phase, run.retry_at = "queued", self.clock() + self.config.poll_seconds
                return
            await self._end_build(rule, run, "error", f"publish_{error.call}")
            return
        except ArchiveRefused as refused:
            await self._end_build(rule, run, "failed", refused.reason)
            return
        except Exception as error:  # the service stays; the log names the class only
            self.log(f"ci.publish_failed rule={rule.index} error={type(error).__name__}")
            await self._end_build(rule, run, "error", UNKNOWN_FAILURE)
            return
        if phase == "judging" and result == UNCHANGED:
            await self._end_build(rule, run, "unchanged")
        elif phase == "judging" and result == RETAG:
            publisher = self._publisher(rule.build)
            run.phase = "retagging"
            run.task = asyncio.ensure_future(
                asyncio.to_thread(publisher.retag, rule.build.image, run.sha, rule.build.tag)
            )
        elif phase == "judging":
            assert result == BUILD
            run.phase = "ready"
        else:
            await self._end_build(rule, run, "retagged" if phase == "retagging" else "published")

    async def _start_build(self, rule: BuildRule, run: BuildRun, fits: dict[str, bool]) -> bool:
        """Start the build of `run` when a VM of the rule's size fits; True when it waits for room."""
        repository = rule.repository
        size = repository.build_size
        if size not in fits:
            try:
                fits[size] = (await self.link.call("capacity", size=size)).get("fits") is True
            except (LinkDown, LinkRefused):
                fits[size] = False
        if not fits[size]:
            return True
        if run.archive is None:
            target = self.config.spool / f"{secrets.token_hex(12)}.tar.gz"
            try:
                await self.github.archive(repository, run.sha, target)
            except GitHubUnavailable as error:
                self.metrics.github["archive"] += 1
                self.log(f"ci.github_failed call=archive error={error.kind}")
                return False  # asked again on the next tick; it holds no room
            run.archive = target
        fits.pop(size)  # this build takes the room: the next one asks again
        try:
            answer = await self.link.call(
                "build",
                owner=_owner_of(repository),
                archive=run.archive.name,
                key=f"{repository.key}/build/{rule.build.branch}@{run.sha}",
                build={
                    "repo": repository.repo,
                    "branch": rule.build.branch,
                    "sha": run.sha,
                    "size": size,
                    "timeout_seconds": repository.build_timeout_seconds,
                    "max_bytes": repository.build_max_bytes,
                },
            )
        except LinkDown:
            return True  # the runner is away: asked again on the next tick
        except LinkRefused as refused:
            self.log(f"ci.build_refused rule={rule.index} code={refused.code}")
            await self._end_build(rule, run, "error", refused.code)
            return False
        run.phase, run.check_id, run.started_at = "running", str(answer["check_id"]), self.clock()
        self.log(f"ci.build_started rule={rule.index} check_id={run.check_id} task_id={repository.task_id}")
        self._want_build(rule, run.sha, "pending", "building")
        run.accepted = True
        await self._audit_build(rule, run, "accepted")
        await self._post_build(rule)
        return False

    async def _follow_build(self, rule: BuildRule, run: BuildRun) -> None:
        """The runner's result of a running build; once it passed, its archive is checked and published in a task."""
        try:
            answer = await self.link.call("result", check_id=run.check_id)
        except LinkDown:
            return
        except LinkRefused as refused:
            await self._end_build(
                rule, run, "error", "runner_restarted" if refused.code == "not_found" else refused.code
            )
            return
        state = answer.get("state")
        if state not in FINAL:
            return
        duration, workvm = answer.get("duration_ms"), answer.get("workvm_id")
        run.duration_ms = duration if isinstance(duration, int) and not isinstance(duration, bool) else None
        run.workvm_id = workvm if isinstance(workvm, str) else None
        reason = answer.get("reason") if isinstance(answer.get("reason"), str) else None
        if state != "passed":  # `failed` (the command) and `timed_out` are failures, as for a check (`STATUS_OF`)
            outcome = "failed" if STATUS_OF[str(state)] == "failure" else "error"
            await self._end_build(rule, run, outcome, reason or (None if state == "failed" else str(state)))
            return
        image = _image_of(answer.get("image"))
        if image is None:
            await self._end_build(rule, run, "error", IMAGE_MISSING)
            return
        run.phase, run.image = "publishing", image[0]
        run.task = asyncio.ensure_future(self._publish(rule, run, image))

    async def _publish(self, rule: BuildRule, run: BuildRun, image: tuple[str, int, str]) -> None:
        """Check the archive and push it (`publish.py`, in a thread); the archive goes whatever the outcome."""
        path = self.config.image_dir / image[0]
        try:
            checked: Image = await asyncio.to_thread(check_archive, path, size=image[1], sha256=image[2])
            publisher = self._publisher(rule.build)
            await asyncio.to_thread(publisher.publish, rule.build.image, path, checked, run.sha, rule.build.tag)
        finally:
            with contextlib.suppress(OSError):
                await asyncio.to_thread(path.unlink, missing_ok=True)

    async def _end_build(self, rule: BuildRule, run: BuildRun, outcome: str, reason: str | None = None) -> None:
        """The active head ended (`BUILD_OUTCOMES`): never built again in this start; its status, audit and
        metrics."""
        rule.active = None
        rule.judged.add(run.sha)
        self.metrics.builds[outcome] += 1
        if run.started_at is not None:
            self.metrics.build_seconds += max(0.0, self.clock() - run.started_at)
        self._drop_build_archive(run)
        build = rule.build
        if outcome in ("published", "retagged"):
            self._want_build(rule, run.sha, "success", f"published {build.image}:{run.sha[:12]} and :{build.tag}")
        elif outcome != "unchanged":
            text = outcome if reason is None else f"{outcome} ({reason})"
            self._want_build(rule, run.sha, "failure" if outcome == "failed" else "error", text)
        if run.accepted:
            await self._audit_build(rule, run, "ended", outcome=outcome, reason=reason)
        self.log(f"ci.build_ended rule={rule.index} outcome={outcome} reason={reason or '-'}")
        await self._post_build(rule)

    async def _audit_build(
        self, rule: BuildRule, run: BuildRun, stage: str, *, outcome: str | None = None, reason: str | None = None
    ) -> None:
        repository = rule.repository
        target = build_target(self.audit_key, repository.key, rule.build.branch, run.sha)
        detail = {
            "stage": stage,
            "event": BUILD_EVENT,
            "basis": BUILD_BASIS,
            "reason": reason,
            "result": outcome,
            "size": repository.build_size,
            "duration_ms": run.duration_ms if stage == "ended" else None,
            "workvm_id": run.workvm_id if stage == "ended" else None,
        }
        result = "ok" if stage == "accepted" or outcome == "published" else "failed"
        await self._audit_row(repository.task_id, target, f"rule={rule.index}", result, detail)

    def _want_build(self, rule: BuildRule, sha: str, state: str, description: str) -> None:
        """The `agent/image` status of `sha` to post; it replaces an earlier one of the same head not posted yet."""
        rule.statuses = [item for item in rule.statuses if item[0] != sha] + [(sha, state, description)]

    async def _post_build(self, rule: BuildRule) -> None:
        """Post the rule's `agent/image` statuses; one GitHub did not take is posted again on the next tick, one it
        refuses for good (`PERMANENT`) is dropped."""
        link = self.config.link(rule.repository.task_id)
        for item in list(rule.statuses):
            sha, state, description = item
            try:
                await self.github.status(
                    rule.repository, sha, state=state, context=BUILD_CONTEXT, description=description, target_url=link
                )
            except GitHubUnavailable as error:
                self.metrics.github["status"] += 1
                self.log(f"ci.github_failed call=status error={error.kind}")
                if error.kind not in PERMANENT:
                    continue
            rule.statuses.remove(item)

    def _drop_build_archive(self, run: BuildRun) -> None:
        if run.archive is not None:
            with contextlib.suppress(OSError):
                run.archive.unlink()
            run.archive = None

    # -- the spool -------------------------------------------------------------------------------------------------

    def _drop_archive(self, head: Head) -> None:
        if head.archive is not None:
            with contextlib.suppress(OSError):
                head.archive.unlink()
            head.archive = None

    def sweep_spool(self) -> None:
        """Delete head archives (spool) and image archives (`images`, ADR-865) no head or build holds that are older
        than `ARCHIVE_KEEP_S` (left by a restart)."""
        held = {head.archive for head in self.heads.values() if head.archive is not None}
        runs = [run for rule in self.build_rules for run in (rule.active, rule.queued) if run is not None]
        held |= {run.archive for run in runs if run.archive is not None}
        held |= {self.config.image_dir / run.image for run in runs if run.image is not None}
        now = self.wall()
        for directory, pattern in ((self.config.spool, "*.tar.gz"), (self.config.image_dir, "*.tar")):
            with contextlib.suppress(OSError):
                for path in directory.glob(pattern):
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
            text = controller.metrics.render(
                list(controller.heads.values()), controller.clock(), controller.build_rules
            )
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


async def setup(
    config: CiConfig,
    config_path: Path,
    link: Link,
    line: Callable[[str], None],
    api: Any = None,
    *,
    name: str | None = None,
) -> int:
    """`agent-ci setup [--name <app name>]` (`setup.py`): create the app in the first repository's organisation,
    install it in every organisation of the configuration and write client ID and installation IDs into the
    configuration."""
    from agent_runner.ci.setup import AppApi, AppSetup, RunnerBrowser, SetupFailed, update_config  # noqa: PLC0415

    flow = AppSetup(
        RunnerBrowser(link, _owner_of(config.repositories[0])),
        api or AppApi(config.api_url),
        config.key_file,
        line,
    )
    organisations = config.organisations
    try:
        app = await flow.create(organisations[0], public=len(organisations) > 1, name=name)
        installations = await flow.install(app, organisations)
    except (SetupFailed, LinkDown, LinkRefused) as error:
        line(f"ci.setup failed code={getattr(error, 'code', type(error).__name__)}")
        return 1
    update_config(config_path, app, installations)
    line("ci.setup done")
    return 0


async def operator_setup(
    config: CiConfig,
    config_path: Path,
    args: argparse.Namespace,
    line: Callable[[str], None],
    read: Callable[[], str],
    *,
    api: Any = None,
) -> int:
    """`agent-ci setup manifest|convert|finish` (`setup.py`, "By the operator"): the app made by the operator without
    the platform browser."""
    from agent_runner.ci.setup import AppApi, SetupFailed, begin, convert, finish  # noqa: PLC0415

    client = api or AppApi(config.api_url)
    organisations = config.organisations
    try:
        if args.step == "manifest":
            begin(organisations, config_path, args.org or organisations[0], line, form=args.form, name=args.name)
        elif args.step == "convert":
            await convert(organisations, config_path, config.key_file, read(), line=line, api=client)
        else:
            await finish(organisations, config.client_id, config_path, config.key_file, line=line, api=client)
            line("ci.setup done")
    except (SetupFailed, OSError) as error:
        line(f"ci.setup failed code={getattr(error, 'code', type(error).__name__)}")
        return 1
    return 0


def _parser() -> argparse.ArgumentParser:
    from agent_runner.ci.install import ACCOUNT, BASE, PROGRAM_DIR, RUNNER_ACCOUNT  # noqa: PLC0415

    parser = argparse.ArgumentParser(prog="agent-ci")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--textfile-dir", type=Path, default=None)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve", help="the controller service (default; launchd starts it)")
    setup_parser = commands.add_parser("setup", help="create and install the GitHub App")
    setup_parser.add_argument("step", nargs="?", choices=("manifest", "convert", "finish"), default=None)
    setup_parser.add_argument("--org", default=None)
    setup_parser.add_argument("--form", type=Path, default=None)
    setup_parser.add_argument("--name", default=None, help='the app\'s name (default "agent CI")')
    install_parser = commands.add_parser("install", help="install the controller on this pool device (root)")
    install_parser.add_argument("--repository", action="append", default=[])
    install_parser.add_argument("--task-url", default=None)
    install_parser.add_argument("--poll-seconds", type=int, default=None)
    install_parser.add_argument("--account", default=ACCOUNT)
    install_parser.add_argument("--runner-account", default=RUNNER_ACCOUNT)
    install_parser.add_argument("--runner-home", type=Path, default=None)
    install_parser.add_argument("--base", type=Path, default=BASE)
    program = install_parser.add_mutually_exclusive_group()
    program.add_argument("--program", type=Path, default=None)
    program.add_argument("--source", default=None)
    install_parser.add_argument("--python", type=Path, default=None)
    install_parser.add_argument("--program-dir", type=Path, default=PROGRAM_DIR)
    install_parser.add_argument("--start", action="store_true")
    install_parser.add_argument("--dry-run", action="store_true")
    uninstall_parser = commands.add_parser("uninstall", help="remove what install created (root)")
    uninstall_parser.add_argument("--base", type=Path, default=BASE)
    uninstall_parser.add_argument("--purge", action="store_true")
    uninstall_parser.add_argument("--dry-run", action="store_true")
    registry_parser = commands.add_parser("registry", help="the registry token of the build rules (root)")
    registry_parser.add_argument("action", choices=("set",))
    registry_parser.add_argument("--host", required=True)
    registry_parser.add_argument("--username", required=True)
    return parser


def _install(args: argparse.Namespace, line: Callable[[str], None], host: Any) -> int:
    from agent_runner.ci import install  # noqa: PLC0415

    if args.command == "uninstall":
        return install.uninstall(args.base, args.config, line, purge=args.purge, dry_run=args.dry_run, host=host)
    try:
        repositories = tuple(install.repository_option(text) for text in args.repository)
    except install.InstallFailed as error:
        line(f"agent-ci install failed: {error.code} {error.detail}")
        return 2
    options = install.Options(
        config=args.config,
        program=None if args.program is None else (str(args.program.absolute()),),
        source=args.source,
        python=args.python,
        program_dir=args.program_dir,
        repositories=repositories,
        task_url=args.task_url,
        poll_seconds=args.poll_seconds,
        account=args.account,
        runner_account=args.runner_account,
        runner_home=args.runner_home,
        base=args.base,
        textfile_dir=args.textfile_dir,
        start=args.start,
        dry_run=args.dry_run,
    )
    return install.install(options, line, host)


def main(  # noqa: PLR0911 - one return per command
    argv: Sequence[str] | None = None,
    *,
    run: Callable[[Coroutine[Any, Any, Any]], Any] = asyncio.run,
    host: Any = None,
    read: Callable[[], str] | None = None,
) -> int:
    """`agent-ci --config <file> [--textfile-dir <dir>]`: the controller service (launchd starts it);
    `agent-ci --config <file> setup [manifest|convert|finish]`: create and install the GitHub App (`setup`, or the
    operator's steps `operator_setup`); `install` / `uninstall`: the controller on this pool device (`install.py`);
    `registry set --host <host> --username <name>`: the registry token of the build rules, from standard input
    (`install.registry_set`, ADR-865).
    `python -m agent_runner.ci.controller` is the same program without the console script `agent-ci`."""
    from agent_runner.ci.github import AppGitHub  # noqa: PLC0415 - the service only
    from agent_runner.ci.link import RunnerLink  # noqa: PLC0415
    from agent_runner.ci.repos import ConfigError, load  # noqa: PLC0415

    args = _parser().parse_args(argv)

    def line(text: str) -> None:
        print(text, flush=True)

    if args.command in ("install", "uninstall"):
        return _install(args, line, host)
    if args.command == "registry":
        from agent_runner.ci.install import registry_set  # noqa: PLC0415

        return registry_set(args.config, args.host, args.username, line, read or sys.stdin.read, system=host)
    try:
        config = load(args.config)
    except ConfigError as error:
        print(f"agent-ci: {error}", flush=True)
        return 2

    if args.command == "setup" and args.step is not None:
        return int(run(operator_setup(config, args.config, args, line, read or sys.stdin.read)))
    if args.command == "setup":
        return int(run(setup(config, args.config, RunnerLink(config.socket), line, name=args.name)))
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


if __name__ == "__main__":
    sys.exit(main())
