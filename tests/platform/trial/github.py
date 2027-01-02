"""The stand-in of GitHub of a trial: one state of repositories, branches, commits, pull requests, checks and runs
behind `httpx.MockTransport` (`GitHub.handle`), in GitHub's current forms of REST and GraphQL.

A commit holds the whole map of its text files, so a comparison, a merge and a conflict follow from the commits and are
never set by hand. Two sides conflict when both changed one file since their merge base and not to the same text (Git
decides by lines; a trial that wants no conflict lets two pull requests touch different files).

Every request needs a live installation token of `POST /app/installations/{id}/access_tokens`; an expired one answers
401 as GitHub does. REST and GraphQL have a budget each per hour, and a request over it is refused. `fault` may answer a
request before the state sees it (GitHub down, a rate limit), `after_write` runs after GitHub took a write and before
the hub gets the answer. A request no rule here answers raises `UnknownRoute` and is kept in `unknown`: a trial with one
is no result. Every write is kept in `writes` with whether it changed anything, the base of the count of doubled writes.
Every run the hub itself starts again though it may not is kept in `forbidden` (`GitHub.repeats`).
Every name of a person here is invented.
"""

from __future__ import annotations

import base64
import difflib
import hashlib
import heapq
import json
import re
import threading
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx

from tests.platform.hub.dfx_app.support import ACCOUNT_ID, APP_ID, FULL, INSTALLATION, installation_of, iso
from tests.platform.trial.clock import START, VirtualClock

LOGIN = "DFXswiss"
REPO = f"{LOGIN}/agent"
DEFAULT = "develop"
BOT = "dfx-agent[bot]"
ACTIONS = {"id": 15368, "slug": "github-actions", "name": "GitHub Actions"}
OUR_APP = {"id": APP_ID, "slug": "dfx-agent", "name": "DFX Agent"}
TOKEN_SECONDS = 3600
PER_HOUR = 15000
JOBS: Mapping[str, tuple[str, ...]] = {
    "platform-pr-check.yml": (
        "earlier results",
        "platform tests",
        "platform consistency tests 1 of 2",
        "platform consistency tests 2 of 2",
        "web checks and release build",
        "check",
    ),
    "platform-static.yml": ("static",),
}
"""The jobs of each light workflow, the names of their check runs."""
LOST_RUNNER = (
    "The runner has received a shutdown signal. This can happen when the runner service is stopped, or a manually"
    " started runner is canceled.",
    "The operation was canceled.",
)
"""GitHub's annotations of a job whose runner ended (`agent_hub.coordinator.checks.RUNNER_LOST`); only by them the hub
tells such a run from one somebody cancelled."""
REPLACED_RUN = ("Canceling since a higher priority waiting request for the same branch exists",)
CANCELLED_RUN = (f"The run was canceled by @{BOT}.",)
FAILED_STEP = ("Process completed with exit code 1.",)
TIME_LIMIT = (
    "The job running on runner GitHub Actions 1 has exceeded the maximum execution time of 10 minutes.",
    "The operation was canceled.",
)
"""GitHub's annotations of a job its `timeout-minutes` stopped."""
NOT_THE_CHANGE = (LOST_RUNNER, TIME_LIMIT)
"""The ends of a job no check of the change brought about. The stand-in ended the job itself, so it compares what it
said and reads no text as the hub does."""
WITHOUT_JOB = ("startup_failure", "skipped")
"""The ends of a run none of whose jobs ran; such a run counts as none (ADR-1661 section 5)."""
RECOVERS_AFTER = 600.0
"""The seconds the hub must wait after a start that brought no run with a job before it starts the workflow once more,
written down from ADR-1661 section 5 and never asked of the hub: until then GitHub may still bring the run."""
OUTSIDE = f"{LOGIN}/outside"
"""An invented repository of the installation that is no core repository of the hub."""
DISPATCH, RERUN = "dispatch", "re-run"
RETRIES: Mapping[str, str] = {REPO.lower(): DISPATCH}
"""How the hub itself may repeat a run of each simulated repository (lower case); one that is not named allows no way.
It is written down from the documents and never asked of the hub, whose function may be the one that is wrong. In
DFXswiss/agent the one retry is a new start of the light workflow; a re-run of the run itself stays a person's
(`CONTRIBUTING.md`, "The one exception, where the hub leads"; ADR-1467 section 2; ADR-1661 section 5). In a repository
outside the core list the hub starts nothing."""
KEPT_FILES = (
    "CONTRIBUTING.md",
    "REVIEW.md",
    "docs/a38.md",
    ".agent/migrations.json",
    ".agent/migration-ids.json",
)
CONTEXT_LINES = 3
OBJECT = re.compile(r"\b(\w+): object\(oid: \$(\w+)\)")
"""A commit a GraphQL query asks for by its ID: the name of the field and the variable with the ID."""
FILE = re.compile(r"\b(\w+): file\(path: \$(\w+)\)")
"""A file it asks for at that commit."""
RETARGETED = "timelineItems(last: 1, itemTypes: [BASE_REF_CHANGED_EVENT,"
"""The part of a GraphQL query that asks whether the base branch of a pull request was ever another one."""
FILE_MODE, FOLDER_MODE = 0o100644, 0o040000
"""The modes of a tree's entries, which GraphQL names as numbers."""


class UnknownRoute(AssertionError):
    """The hub asked GitHub for something the stand-in does not know."""


def sha_of(*parts: object) -> str:
    return hashlib.sha1(repr(parts).encode(), usedforsecurity=False).hexdigest()


_BLOBS: dict[str, str] = {}


def blob_sha(text: str) -> str:
    """The Git blob ID of a text file."""
    found = _BLOBS.get(text)
    if found is None:
        data = text.encode()
        found = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()
        _BLOBS[text] = found
    return found


def base_tree(root: Path) -> dict[str, str]:
    """The files of the checkout the hub's rules read: `.github`, the rules and a few invented source files."""
    names = [root / name for name in KEPT_FILES]
    names += [path for path in sorted((root / ".github").rglob("*")) if path.is_file()]
    found = {}
    for path in names:
        try:
            found[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue
    found["README.md"] = "# An invented tree of the trial\n"
    found["src/trial/shared.py"] = "SHARED = 0\n"
    return found


@dataclass(frozen=True, eq=False)
class Commit:
    sha: str
    index: int
    parents: tuple[str, ...]
    files: Mapping[str, str]
    at: datetime
    message: str
    author: str


@dataclass
class Check:
    """A check run of a commit; the run it belongs to where a workflow made it."""

    id: int
    sha: str
    name: str
    app: Mapping[str, Any]
    suite: int
    started: datetime
    status: str = "queued"
    conclusion: str | None = None
    completed: datetime | None = None
    run: int | None = None
    attempt: int = 1
    """The attempt of the run it belongs to."""
    output: dict[str, Any] = field(default_factory=dict)
    external_id: str = ""
    notes: tuple[str, ...] = ()
    """The messages of its annotations."""


@dataclass
class Run:
    id: int
    sha: str
    branch: str
    file: str
    event: str
    suite: int
    created: datetime
    status: str = "in_progress"
    conclusion: str | None = None
    attempt: int = 1
    checks: list[int] = field(default_factory=list)
    pull: int | None = None
    moved: bool = False
    """It was started for another head than the branch had by then, so its first step ended it (`_dispatch`)."""


@dataclass
class Status:
    id: int
    sha: str
    context: str
    state: str
    description: str
    creator: str
    at: datetime


@dataclass
class Pull:
    number: int
    title: str
    body: str
    author: str
    base: str
    head: str
    base_sha: str
    created: datetime
    updated: datetime
    draft: bool = True
    state: str = "open"
    head_sha: str = ""
    """The head once it is closed or merged; the branch's tip counts before."""
    merged_at: datetime | None = None
    closed_at: datetime | None = None
    merged_by: str | None = None
    merge_sha: str | None = None
    labels: list[str] = field(default_factory=list)
    comments: list[dict[str, Any]] = field(default_factory=list)
    timeline: list[dict[str, Any]] = field(default_factory=list)


@dataclass(frozen=True)
class Write:
    """One write GitHub was asked for: what it did, on which pull request or commit, and whether it changed anything."""

    at: float
    kind: str
    target: str
    detail: str
    effect: bool
    refused: str | None = None
    """Why GitHub took it not, though what it asks for was not there already: such a write did nothing twice. Asked
    once more for the same reason it is doubled all the same (`GitHub._refuse`)."""


@dataclass
class Repo:
    """One repository and its Git history."""

    name: str
    id: int
    clock: VirtualClock
    commits: dict[str, Commit] = field(default_factory=dict)
    branches: dict[str, str] = field(default_factory=dict)
    pulls: dict[int, Pull] = field(default_factory=dict)
    checks: dict[str, list[Check]] = field(default_factory=dict)
    statuses: dict[str, list[Status]] = field(default_factory=dict)
    runs: dict[int, Run] = field(default_factory=dict)
    activity: list[dict[str, Any]] = field(default_factory=list)
    blobs: dict[str, str] = field(default_factory=dict)
    trees: dict[str, tuple[Mapping[str, str], str]] = field(default_factory=dict)
    _diffs: dict[tuple[str, str], list[dict[str, Any]]] = field(default_factory=dict)
    _merges: dict[tuple[str, str], dict[str, str] | None] = field(default_factory=dict)
    _tests: dict[tuple[str, str], str] = field(default_factory=dict)

    # --- history ---

    def commit(
        self, files: Mapping[str, str], parents: tuple[str, ...], message: str, author: str, at: datetime | None = None
    ) -> Commit:
        when = at or self.clock()
        index = len(self.commits)
        made = Commit(sha_of(self.name, index, parents, message), index, parents, dict(files), when, message, author)
        self.commits[made.sha] = made
        for text in made.files.values():
            self.blobs[blob_sha(text)] = text
        return made

    def move(self, branch: str, sha: str) -> None:
        """The branch gets a new tip. As at GitHub, an open pull request takes the tip of its base as its `base_sha`
        only with a push to its own head, never when the base moves: the hub knows that (`agent_hub.automerge.hubfacts`,
        `agent_hub.pulls.store`), and one that read `base.sha` as the tip of the base must fail here."""
        before = self.branches.get(branch, "0" * 40)
        self.branches[branch] = sha
        self.activity.append({"before": before, "after": sha, "ref": f"refs/heads/{branch}", "at": self.clock()})
        for pull in self.pulls.values():
            if pull.state == "open" and pull.head == branch:
                pull.updated = self.clock()
                pull.base_sha = self.branches[pull.base]

    def push(self, branch: str, changes: Mapping[str, str | None], message: str, author: str) -> str:
        """One commit on `branch` with the changed files (None deletes one)."""
        tip = self.commits[self.branches[branch]]
        files = {**tip.files, **{name: text for name, text in changes.items() if text is not None}}
        for name in (name for name, text in changes.items() if text is None):
            files.pop(name, None)
        made = self.commit(files, (tip.sha,), message, author)
        self.move(branch, made.sha)
        return made.sha

    def walk(self, base: str, head: str) -> tuple[str, list[str], list[str]]:
        """The merge base of two commits, those only `head` has and those only `base` has, the newest first."""
        marks = {base: 1}
        marks[head] = marks.get(head, 0) | 2
        queue = [(-self.commits[sha].index, sha) for sha in marks]
        heapq.heapify(queue)
        ahead: list[str] = []
        behind: list[str] = []
        merge_base = ""
        done: set[str] = set()
        while queue and any(marks[sha] != 3 for _, sha in queue):
            _, sha = heapq.heappop(queue)
            if sha in done:
                continue
            done.add(sha)
            mark = marks[sha]
            if mark == 3:
                merge_base = merge_base or sha
            else:
                (behind if mark == 1 else ahead).append(sha)
            for parent in self.commits[sha].parents:
                if parent not in marks or marks[parent] | mark != marks[parent]:
                    marks[parent] = marks.get(parent, 0) | mark
                    heapq.heappush(queue, (-self.commits[parent].index, parent))
        if not merge_base:
            left = [entry for entry in queue if entry[1] not in done]
            if not left:
                raise ValueError("two commits without a common history")
            merge_base = min(left)[1]
        return merge_base, ahead, behind

    def contains(self, tip: str, sha: str) -> bool:
        return not self.walk(tip, sha)[1]

    def diff(self, before: str, after: str) -> list[dict[str, Any]]:
        """The changed files of two trees as GitHub lists them."""
        key = (before, after)
        if key not in self._diffs:
            old, new = self.commits[before].files, self.commits[after].files
            names = sorted(name for name in old.keys() | new.keys() if old.get(name) != new.get(name))
            self._diffs[key] = [_changed(name, old.get(name), new.get(name)) for name in names]
        return self._diffs[key]

    def merged(self, base: str, head: str) -> dict[str, str] | None:
        """The files of the merge of `head` into `base`; None on a conflict."""
        key = (base, head)
        if key not in self._merges:
            root = self.commits[self.walk(base, head)[0]].files
            ours, theirs = self.commits[base].files, self.commits[head].files
            files: dict[str, str] | None = dict(ours)
            for name in theirs.keys() | root.keys():
                mine, other, old = ours.get(name), theirs.get(name), root.get(name)
                if other in (old, mine):
                    continue
                if mine != old:
                    files = None
                    break
                assert files is not None
                if other is None:
                    files.pop(name, None)
                else:
                    files[name] = other
            self._merges[key] = files
        return self._merges[key]

    def test_merge(self, pull: Pull) -> str | None:
        """The merge commit GitHub makes of an open pull request to test it; None on a conflict."""
        key = (self.branches[pull.base], self.branches[pull.head])
        files = self.merged(*key)
        if files is None:
            return None
        if key not in self._tests:
            self._tests[key] = self.commit(files, key, f"Merge {key[1]} into {key[0]}", pull.author).sha
        return self._tests[key]

    def take_base(self, pull: Pull, author: str, resolved: Mapping[str, str] | None = None) -> str:
        """Merge the base into the head of `pull`; a conflict needs the resolved texts of its files."""
        base, head = self.branches[pull.base], self.branches[pull.head]
        files = self.merged(base, head)
        if files is None:
            root = self.commits[self.walk(base, head)[0]].files
            ours, theirs = self.commits[base].files, self.commits[head].files
            files = dict(ours)
            for name in theirs.keys() | root.keys():
                if theirs.get(name) == root.get(name):
                    continue
                if ours.get(name) != root.get(name) and ours.get(name) != theirs.get(name):
                    files[name] = (resolved or {}).get(name, _both(ours.get(name) or "", theirs.get(name) or ""))
                elif name in theirs:
                    files[name] = theirs[name]
                else:
                    files.pop(name, None)
        made = self.commit(files, (head, base), f"Merge {pull.base} into {pull.head}.", author)
        self.move(pull.head, made.sha)
        return made.sha

    # --- pull requests ---

    def head_of(self, pull: Pull) -> str:
        return pull.head_sha if pull.state != "open" else self.branches[pull.head]

    def conflicts(self, pull: Pull) -> bool:
        return self.merged(self.branches[pull.base], self.branches[pull.head]) is None

    def files_of(self, pull: Pull) -> list[dict[str, Any]]:
        head = self.head_of(pull)
        base = self.branches[pull.base] if pull.state == "open" else pull.base_sha
        return self.diff(self.walk(base, head)[0], head)

    def newest_statuses(self, sha: str) -> list[Status]:
        found: dict[str, Status] = {}
        for status in self.statuses.get(sha, []):
            found[status.context] = status
        return list(found.values())

    def newest_checks(self, sha: str) -> list[Check]:
        """The newest check run of each name and App (GitHub's `filter=latest`)."""
        found: dict[tuple[str, int], Check] = {}
        for check in self.checks.get(sha, []):
            found[(check.name, int(check.app["id"]))] = check
        return list(found.values())

    def rollup(self, sha: str) -> str | None:
        """GraphQL's state of the head's checks and statuses together."""
        checks, statuses = self.newest_checks(sha), self.newest_statuses(sha)
        if not checks and not statuses:
            return None
        bad = {"failure", "cancelled", "timed_out", "action_required", "startup_failure"}
        if any(check.conclusion in bad for check in checks) or any(s.state in ("failure", "error") for s in statuses):
            return "FAILURE"
        if any(check.status != "completed" for check in checks) or any(s.state == "pending" for s in statuses):
            return "PENDING"
        return "SUCCESS"

    def merge_state(self, pull: Pull) -> str:
        if self.conflicts(pull):
            return "dirty"
        if pull.draft:
            return "draft"
        return "clean" if self.rollup(self.head_of(pull)) in (None, "SUCCESS") else "unstable"


def _both(ours: str, theirs: str) -> str:
    """The lines of both sides of a conflict, each line once: the file grows by what is new, not by all it had."""
    held = ours.splitlines(keepends=True)
    known = set(held)
    return "".join([*held, *(line for line in theirs.splitlines(keepends=True) if line not in known)])


def _changed(name: str, old: str | None, new: str | None) -> dict[str, Any]:
    before, after = (old or "").splitlines(), (new or "").splitlines()
    lines = list(difflib.unified_diff(before, after, lineterm="", n=CONTEXT_LINES))[2:]
    added = sum(line.startswith("+") for line in lines)
    removed = sum(line.startswith("-") for line in lines)
    return {
        "filename": name,
        "status": "added" if old is None else "removed" if new is None else "modified",
        "sha": blob_sha(new if new is not None else old or ""),
        "additions": added,
        "deletions": removed,
        "changes": added + removed,
        "patch": "\n".join(lines),
    }


Answer = tuple[int, Any]
Route = Callable[["GitHub", Repo, "re.Match[str]", "Asked"], Answer]


@dataclass(frozen=True)
class Asked:
    """A request as the routes read it."""

    query: Mapping[str, str]
    body: Any

    def listed(self, items: list[Any], key: str | None = None) -> Answer:
        """One page of `items`; `handle` adds the `Link` header from `_next`."""
        size, page = int(self.query.get("per_page", 30)), int(self.query.get("page", 1))
        found = items[(page - 1) * size : page * size]
        more = page * size < len(items)
        value: Any = found if key is None else {"total_count": len(items), key: found}
        return (206 if more else 200), value


ROUTES: list[tuple[str, re.Pattern[str], Route]] = []


def route(method: str, pattern: str) -> Callable[[Route], Route]:
    """Register a route below `/repos/{owner}/{name}`; `{x}` is one path segment, `{x+}` the rest of the path."""
    text = re.sub(r"\{(\w+)\+\}", r"(?P<\1>.+)", pattern)
    text = re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", text)

    def keep(found: Route) -> Route:
        ROUTES.append((method, re.compile(text), found))
        return found

    return keep


NOT_FOUND: Answer = (404, {"message": "Not Found"})


class GitHub:
    """The stand-in (module docstring)."""

    def __init__(self, clock: VirtualClock, tree: Mapping[str, str], outside: tuple[str, ...] = ()) -> None:
        self.clock = clock
        self.leads = True
        """Whether the hub leads the pull requests, the setting under trial (`process.HubProcess` sets it): only then
        may it retry a light run (`repeats`)."""
        self.lock = threading.RLock()
        self.repos: dict[str, Repo] = {}
        self.tokens: dict[str, float] = {}
        self.minted = 0
        self.ids = 10_000
        self.requests: Counter[str] = Counter()
        self.unchanged = 0
        self.unauthorized = 0
        """The requests refused for an expired token."""
        self.on_expired: Callable[[], None] | None = None
        """Told of each of them."""
        self.writes: list[Write] = []
        self.repeated: dict[tuple[str, str, bool], tuple[float, set[str]]] = {}
        """The first start again of each repository and head: its time and its workflows. One of runs without a job
        (True) is kept apart from the retry (`repeats`)."""
        self.forbidden: list[tuple[float, str]] = []
        """The runs the hub started again though it may not, each with its time and the reason (`repeats`)."""
        self.unknown: list[str] = []
        self.fault: Callable[[httpx.Request], httpx.Response | None] | None = None
        self.after_write: Callable[[Write], None] | None = None
        self.on_run: Callable[[Repo, Run], None] | None = None
        self.on_change: Callable[[Repo, int, str], None] | None = None
        self.window = 0
        self.used: Counter[str] = Counter()
        """The points used of each budget in the hour `window`: REST (`core`) and GraphQL have one each."""
        self.over_budget = 0
        """The requests refused because a budget was used up."""
        for index, name in enumerate((REPO, *outside)):
            repo = Repo(name, 700_000 + index, clock)
            first = repo.commit(tree, (), "The start of the trial.", "dev-one", clock() - timedelta(days=1))
            repo.branches[DEFAULT] = first.sha
            for branch in ("main", "staging"):
                repo.branches[branch] = first.sha
            self.repos[name.lower()] = repo

    def next_id(self) -> int:
        self.ids += 1
        return self.ids

    def changed(self, repo: Repo, number: int, reason: str) -> None:
        """A change of a pull request GitHub would deliver as a webhook."""
        if self.on_change is not None:
            self.on_change(repo, number, reason)

    def changed_head(self, repo: Repo, sha: str, reason: str) -> None:
        for pull in repo.pulls.values():
            if pull.state == "open" and repo.head_of(pull) == sha:
                self.changed(repo, pull.number, reason)

    def _refuse(self, kind: str, target: str, detail: str, why: str) -> None:
        """Keep a write GitHub refused. The same one refused before for the same reason is a doubled write."""
        asked = (kind, target, detail, why)
        again = any((one.kind, one.target, one.detail, one.refused) == asked for one in self.writes)
        self._wrote(kind, target, detail, False, None if again else why)

    def _wrote(self, kind: str, target: str, detail: str, effect: bool, refused: str | None = None) -> None:
        write = Write(self.clock.elapsed(), kind, target, detail, effect, refused)
        self.writes.append(write)
        if self.after_write is not None:
            self.after_write(write)

    # --- what actors do on GitHub ---

    def open_pull(self, repo: Repo, branch: str, title: str, body: str, author: str) -> Pull:
        base = DEFAULT
        with self.lock:
            number = 5000 + len(repo.pulls) + 1
            now = self.clock()
            pull = Pull(number, title, body, author, base, branch, repo.branches[base], now, now)
            repo.pulls[number] = pull
            self.changed(repo, number, "pull_request")
            return pull

    def pushed(self, repo: Repo, branch: str) -> None:
        """The webhooks of a push: each open pull request of the branch, and each one on it as its base."""
        with self.lock:
            for pull in repo.pulls.values():
                if pull.state == "open" and pull.head == branch:
                    self.changed(repo, pull.number, "pull_request")
                elif pull.state == "open" and pull.base == branch:
                    self.changed(repo, pull.number, "base_moved")

    def close(self, repo: Repo, pull: Pull) -> None:
        with self.lock:
            pull.head_sha = repo.head_of(pull)
            pull.base_sha = repo.branches[pull.base]
            pull.state, pull.closed_at, pull.updated = "closed", self.clock(), self.clock()
            self.changed(repo, pull.number, "pull_request")

    def merge(self, repo: Repo, pull: Pull, by: str) -> str:
        with self.lock:
            base, head = repo.branches[pull.base], repo.head_of(pull)
            files = repo.merged(base, head)
            assert files is not None, "a merge of a conflict"
            made = repo.commit(files, (base, head), f"Merge pull request #{pull.number}.", by)
            pull.head_sha, pull.base_sha = head, base
            pull.state, pull.merged_by, pull.merge_sha = "closed", by, made.sha
            pull.merged_at = pull.closed_at = pull.updated = self.clock()
            repo.move(pull.base, made.sha)
            self.changed(repo, pull.number, "pull_request")
            self.pushed(repo, pull.base)
            return made.sha

    def start_run(self, repo: Repo, file: str, branch: str, event: str, pull: int | None = None) -> Run:
        """Start a workflow on the tip of `branch`; a running one of the same branch and file is cancelled (its
        concurrency group)."""
        sha = repo.branches[branch]
        for old in repo.runs.values():
            if (old.file, old.branch, old.status) == (file, branch, "in_progress"):
                self.end_run(repo, old, "cancelled", REPLACED_RUN)
        run = Run(self.next_id(), sha, branch, file, event, self.next_id(), self.clock(), pull=pull)
        repo.runs[run.id] = run
        self._jobs(repo, run)
        self.changed_head(repo, sha, "check")
        if self.on_run is not None:
            self.on_run(repo, run)
        return run

    def _jobs(self, repo: Repo, run: Run) -> None:
        run.checks = []
        for name in JOBS[run.file]:
            check = Check(self.next_id(), run.sha, name, ACTIONS, run.suite, self.clock(), "in_progress")
            check.run, check.attempt = run.id, run.attempt
            repo.checks.setdefault(run.sha, []).append(check)
            run.checks.append(check.id)

    def rerun(self, repo: Repo, run: Run) -> None:
        """The next attempt of an ended run."""
        with self.lock:
            run.status, run.conclusion, run.attempt = "in_progress", None, run.attempt + 1
            self._jobs(repo, run)
            self.changed_head(repo, run.sha, "check")
            if self.on_run is not None:
                self.on_run(repo, run)

    def repeats(self, repo: Repo, file: str, sha: str, way: str) -> None:
        """The hub asks for a run of `file` on `sha` in the way `way`: judge it before it begins, when it repeats one.

        Only a hub that leads the pull requests (`leads`) may retry a run, by the rule below. Where the sessions lead,
        each retry is forbidden, whatever ended the run. A start that brought no run is no retry and may be made up for
        either way.

        A light run may be started once more per head, and only when the time limit or a failure of a runner or of
        GitHub ended every red light run of the head (`RETRIES` names the documents). The first start of a workflow and
        one after a start that brought no run repeat nothing. A run that a newer one replaced or that somebody
        cancelled proves nothing. Only the requests of the hub come here: a session's re-run (`rerun`) is judged by the
        text of its job (`jobtext.NO_RETRY`). No pull request of a trial is reopened, which would allow a new start.

        The one retry is the head's, whatever workflows it starts. The hub starts them with one request each in one
        pass, in which the clock stands still: requests for different workflows at one time are one retry, a second
        request for the same workflow or one at a later time is another.

        A run that ended without a job (`WITHOUT_JOB`) counts as no run, so its next start is not the retry and leaves
        the head that one. It is the recovery of a lost start, which the hub has once per head as well, and no sooner
        than `RECOVERS_AFTER` after that start: a further or an earlier one is forbidden too. Once any run of the
        workflow had a job at this head, each further start is a retry, whatever the newest run came to."""
        own = [run for run in repo.runs.values() if run.sha == sha and not run.moved]
        newest = {run.file: run for run in own}
        before = newest.get(file)
        if before is None and way == DISPATCH:
            return
        no_job = before is not None and all(run.conclusion in WITHOUT_JOB for run in own if run.file == file)
        if not self.leads and not no_job:
            not_led = f"{file} of {repo.name}@{sha[:8]}: the hub does not lead the pull request"
            self.forbidden.append((self.clock.elapsed(), not_led))
            return
        ended = [run for run in newest.values() if run.status == "completed" and run.conclusion != "success"]
        failed = [run.file for run in ended if not self._not_the_change(repo, run)]
        now = self.clock.elapsed()
        began, files = self.repeated.setdefault((repo.name, sha, no_job), (now, set()))
        had = "the head had its one recovery of a start" if no_job else "the head had its one retry"
        waited = 0.0 if before is None else (self.clock() - before.created).total_seconds()
        early = f"a start that brought no run is made up for after {RECOVERS_AFTER:.0f} s, not after {waited:.0f}"
        rules = (
            (RETRIES.get(repo.name.lower()) != way, f"the repository allows the hub no {way}"),
            (began != now or file in files, had),
            (no_job and waited < RECOVERS_AFTER, early),
            (before is None or before.status != "completed", "the run before has not ended"),
            (before is not None and before.conclusion == "success", "the run before had passed"),
            (bool(failed), f"neither a failure of the runner nor a time limit ended {', '.join(failed)}"),
        )
        files.add(file)
        why = next((reason for broken, reason in rules if broken), None)
        if why is not None:
            self.forbidden.append((now, f"{file} of {repo.name}@{sha[:8]}: {why}"))

    def _not_the_change(self, repo: Repo, run: Run) -> bool:
        """Whether every job of the red run `run` ended by its time limit or by a failure of its runner or of GitHub, or
        none of them ran."""
        red = [one for one in repo.checks[run.sha] if one.id in run.checks and one.conclusion != "success"]
        return run.conclusion in WITHOUT_JOB or all(one.notes in NOT_THE_CHANGE for one in red)

    def edit(self, repo: Repo, pull: Pull, body: str) -> None:
        """An author changes the text of a pull request."""
        with self.lock:
            pull.body, pull.updated = body, self.clock()
            self.changed(repo, pull.number, "pull_request")

    def end_run(self, repo: Repo, run: Run, conclusion: str, notes: tuple[str, ...] = ()) -> None:
        """End a run; a failure is one of its last job. `notes` are the annotations of the jobs that did not pass, by
        default a failed step's; a run that was skipped has none."""
        with self.lock:
            if run.status == "completed":
                return
            run.status, run.conclusion = "completed", conclusion
            last = JOBS[run.file][-1]
            for check in repo.checks[run.sha]:
                if check.id in run.checks:
                    check.status, check.completed = "completed", self.clock()
                    check.conclusion = conclusion if conclusion != "failure" or check.name == last else "success"
                    if check.conclusion not in ("success", "skipped"):
                        check.notes = notes or FAILED_STEP
            if run.file == "platform-pr-check.yml" and conclusion in ("success", "failure"):
                context = "platform-static / static (workflow_dispatch)"
                creator = "github-actions[bot]"
                self.status(repo, run.sha, context, conclusion, "the static checks", creator=creator)
            self.changed_head(repo, run.sha, "check")

    def status(self, repo: Repo, sha: str, context: str, state: str, description: str, *, creator: str) -> Status:
        made = Status(self.next_id(), sha, context, state, description, creator, self.clock())
        repo.statuses.setdefault(sha, []).append(made)
        self.changed_head(repo, sha, "check")
        return made

    # --- requests ---

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        with self.lock:
            return self._handle(request)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path)
        self.requests[f"{request.method} {_shape(path)}"] += 1
        if self.fault is not None:
            answer = self.fault(request)
            if answer is not None:
                return answer
        if path == "/app" or path.startswith("/app/"):
            return self._app(request.method, path, request)
        token = request.headers.get("authorization", "").rpartition(" ")[2]
        if self.tokens.get(token, 0.0) <= self.clock.epoch():
            self.unauthorized += 1
            if self.on_expired is not None:
                self.on_expired()
            return httpx.Response(401, json={"message": "Bad credentials"})
        resource = "graphql" if path == "/graphql" else "core"
        if self._left(resource) == 0:
            return self._spent(resource)
        body: Any = json.loads(request.content) if request.content else None
        asked = Asked(dict(request.url.params), body)
        if path == "/graphql":
            return httpx.Response(200, json=self._graphql(body), headers=self._rate("graphql"))
        if path == "/installation/repositories":
            listed = [self._repository(repo) for repo in self.repos.values()]
            status, value = asked.listed(listed, "repositories")
        else:
            status, value = self._rest(request.method, path, asked)
        return self._answer(request, status, value)

    def _answer(self, request: httpx.Request, status: int, value: Any) -> httpx.Response:
        headers = {}
        if status == 206:  # `Asked.listed`: there is a next page
            status = 200
            page = int(request.url.params.get("page", 1)) + 1
            headers["Link"] = f'<{request.url.copy_set_param("page", page)}>; rel="next"'
        if status == 204:
            return httpx.Response(204, headers=self._rate("core"))
        data = json.dumps(value).encode()
        if request.method == "GET" and status == 200:
            etag = f'"{hashlib.sha256(data).hexdigest()}"'
            headers["ETag"] = etag
            if request.headers.get("if-none-match") == etag:
                self.unchanged += 1
                return httpx.Response(304, headers={**headers, **self._rate("core", 0)})
        headers["Content-Type"] = "application/json; charset=utf-8"
        return httpx.Response(status, content=data, headers={**headers, **self._rate("core")})

    def _left(self, resource: str) -> int:
        """What is left of the budget `resource` in this hour."""
        window = int(self.clock.epoch()) // 3600
        if window != self.window:
            self.window = window
            self.used.clear()
        return max(0, PER_HOUR - self.used[resource])

    def _rate(self, resource: str, cost: int = 1) -> dict[str, str]:
        """The headers of an answer that costs `cost` points of its budget."""
        self._left(resource)  # a new hour begins with nothing used
        self.used[resource] += cost
        return {
            "x-ratelimit-limit": str(PER_HOUR),
            "x-ratelimit-remaining": str(self._left(resource)),
            "x-ratelimit-used": str(self.used[resource]),
            "x-ratelimit-reset": str((self.window + 1) * 3600),
            "x-ratelimit-resource": resource,
        }

    def _spent(self, resource: str) -> httpx.Response:
        """The answer to a request over its budget, which does nothing: REST refuses it with 403, GraphQL names the
        error in an answer with 200."""
        self.over_budget += 1
        text = "API rate limit exceeded for installation."
        headers = self._rate(resource, 0)
        if resource == "graphql":
            return httpx.Response(200, json={"errors": [{"type": "RATE_LIMITED", "message": text}]}, headers=headers)
        return httpx.Response(403, json={"message": text}, headers=headers)

    def _app(self, method: str, path: str, request: httpx.Request) -> httpx.Response:
        if (method, path) == ("GET", "/app"):
            owner = {"login": LOGIN, "type": "Organization"}
            return httpx.Response(200, json={"id": APP_ID, "slug": "dfx-agent", "name": "DFX Agent", "owner": owner})
        if (method, path) == ("GET", f"/app/installations/{INSTALLATION}"):
            return httpx.Response(200, json=installation_of(INSTALLATION, LOGIN, ACCOUNT_ID, FULL))
        if (method, path) == ("POST", f"/app/installations/{INSTALLATION}/access_tokens"):
            body = json.loads(request.content) if request.content else {}
            self.minted += 1
            token = f"ghs_{self.minted:06d}" + "x" * 34
            self.tokens[token] = self.clock.epoch() + TOKEN_SECONDS
            names = body.get("repositories") or []
            answer = {
                "token": token,
                "expires_at": iso(self.tokens[token]),
                "permissions": body.get("permissions") or FULL,
                "repository_selection": "selected",
                "repositories": [{"full_name": f"{LOGIN}/{name}"} for name in names],
            }
            return httpx.Response(201, json=answer)
        self.unknown.append(f"{method} {path}")
        raise UnknownRoute(f"{method} {path}")

    def expire_tokens(self) -> None:
        """Every token issued so far is refused from now on, though its answer named a later end."""
        with self.lock:
            self.tokens = {}

    def _rest(self, method: str, path: str, asked: Asked) -> Answer:
        found = re.fullmatch(r"/repos/([^/]+/[^/]+)(/.*)?", path)
        if found is None:
            self.unknown.append(f"{method} {path}")
            raise UnknownRoute(f"{method} {path}")
        repo = self.repos.get(found[1].lower())
        if repo is None:
            return NOT_FOUND
        rest = found[2] or ""
        for verb, pattern, answer in ROUTES:
            if verb == method and (match := pattern.fullmatch(rest)) is not None:
                return answer(self, repo, match, asked)
        self.unknown.append(f"{method} {path}")
        raise UnknownRoute(f"{method} {path}")

    def _repository(self, repo: Repo) -> dict[str, Any]:
        owner, name = repo.name.split("/")
        return {
            "id": repo.id,
            "name": name,
            "full_name": repo.name,
            "private": False,
            "archived": False,
            "default_branch": DEFAULT,
            "owner": {"login": owner, "type": "Organization"},
            "allow_merge_commit": True,
            "allow_squash_merge": False,
            "allow_rebase_merge": False,
            "allow_auto_merge": True,
            "delete_branch_on_merge": False,
        }

    # --- GraphQL ---

    def _graphql(self, body: Mapping[str, Any]) -> dict[str, Any]:
        query, variables = str(body["query"]), dict(body.get("variables") or {})
        if "mutation" in query.split("{", 1)[0]:
            return self._mutation(query, variables)
        operation = query.removeprefix("query").strip().partition("(")[0].lower()
        left = max(0, self._left("graphql") - 1)  # with this query
        rate = {"remaining": left, "resetAt": iso((self.window + 1) * 3600)}
        repo = self.repos.get(f"{variables.get('owner')}/{variables.get('name')}".lower())
        if repo is None:
            error = {"type": "NOT_FOUND", "path": ["repository"], "message": "Could not resolve to a Repository."}
            return {"data": {"rateLimit": rate, "repository": None}, "errors": [error]}
        if "mergeCommitAllowed" in query:
            allowed = {"mergeCommitAllowed": True, "squashMergeAllowed": False, "rebaseMergeAllowed": False}
            return {"data": {"rateLimit": rate, "repository": allowed}}
        if not operation and "entries { name mode oid }" in query:
            return {"data": {"rateLimit": rate, "repository": self._directories(repo, variables)}}
        if not operation and OBJECT.search(query) is not None:  # the named ones ask for objects of their own
            found, errors = self._entries_at(repo, query, variables)
            answer: dict[str, Any] = {"data": {"rateLimit": rate, "repository": found}}
            return answer | ({"errors": errors} if errors else {})
        if not operation and RETARGETED in query:
            operation = "retargets"
        answers = {
            "reconcile": self._reconcile,
            "pull": self._pull,
            "lists": self._lists,
            "retargets": self._retargets,
        }
        if operation not in answers:
            self.unknown.append(f"graphql {operation or query[:200]}")
            raise UnknownRoute(f"graphql {operation or query[:200]}")
        data = answers[operation](repo, variables)
        if data is None:
            error = {
                "type": "NOT_FOUND",
                "path": ["repository", "pullRequest"],
                "message": "Could not resolve to a PullRequest.",
            }
            return {"data": {"rateLimit": rate, "repository": {"pullRequest": None}}, "errors": [error]}
        return {"data": {"rateLimit": rate, "repository": data}}

    def _mutation(self, query: str, variables: Mapping[str, Any]) -> dict[str, Any]:
        node = str(variables.get("id"))
        found = [
            (repo, pull) for repo in self.repos.values() for pull in repo.pulls.values() if _node(repo, pull) == node
        ]
        if not found:
            return {"data": None, "errors": [{"type": "NOT_FOUND", "message": "Could not resolve to a node."}]}
        repo, pull = found[0]
        if "markPullRequestReadyForReview" in query:
            name, draft = "markPullRequestReadyForReview", False
        elif "convertPullRequestToDraft" in query:
            name, draft = "convertPullRequestToDraft", True
        else:
            self.unknown.append(f"mutation {query[:200]}")
            raise UnknownRoute(f"mutation {query[:200]}")
        effect = pull.draft != draft and pull.state == "open"
        if effect:
            self.set_draft(repo, pull, draft, BOT)
        kind = "draft" if draft else "ready"
        self._wrote(kind, f"{repo.name}#{pull.number}", repo.head_of(pull), effect)
        shown = {"headRefOid": repo.head_of(pull), "isDraft": pull.draft}
        return {"data": {name: {"pullRequest": shown, "clientMutationId": None}}}

    def set_draft(self, repo: Repo, pull: Pull, draft: bool, by: str) -> None:
        with self.lock:
            pull.draft, pull.updated = draft, self.clock()
            event = "convert_to_draft" if draft else "ready_for_review"
            pull.timeline.append(
                {"id": self.next_id(), "event": event, "actor": _user(by), "created_at": _iso(self.clock())}
            )
            self.changed(repo, pull.number, "pull_request")

    def _listed(self, repo: Repo, pull: Pull) -> dict[str, Any]:
        head = repo.head_of(pull)
        open_now = pull.state == "open"
        rollup = repo.rollup(head)
        return {
            "number": pull.number,
            "title": pull.title,
            "isDraft": pull.draft,
            "state": "OPEN" if open_now else "MERGED" if pull.merged_at else "CLOSED",
            "createdAt": _iso(pull.created),
            "updatedAt": _iso(pull.updated),
            "baseRefName": pull.base,
            "headRefName": pull.head,
            "headRefOid": head,
            "mergeable": ("CONFLICTING" if repo.conflicts(pull) else "MERGEABLE") if open_now else "UNKNOWN",
            "reviewDecision": None,
            "author": _actor(pull.author),
            "labels": {"nodes": [{"name": name} for name in pull.labels]},
            "comments": {"totalCount": len(pull.comments)},
            "commits": {
                "nodes": [{"commit": {"statusCheckRollup": None if rollup is None else {"state": rollup}}}],
            },
        }

    def _contexts(self, repo: Repo, sha: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for check in repo.newest_checks(sha):
            run = None if check.run is None else repo.runs[check.run]
            conclusion = None if check.conclusion is None else check.conclusion.upper()
            suite = {
                "databaseId": check.suite,
                "status": check.status.upper() if run is None else run.status.upper(),
                "conclusion": conclusion if run is None else run.conclusion and run.conclusion.upper(),
                "app": {"databaseId": check.app["id"], "name": check.app["name"]},
                "workflowRun": None if run is None else {"workflow": {"name": run.file.removesuffix(".yml")}},
            }
            found.append(
                {
                    "__typename": "CheckRun",
                    "databaseId": check.id,
                    "name": check.name,
                    "status": check.status.upper(),
                    "conclusion": conclusion,
                    "startedAt": _iso(check.started),
                    "completedAt": _iso(check.completed),
                    "checkSuite": suite,
                }
            )
        for status in repo.newest_statuses(sha):
            found.append(
                {
                    "__typename": "StatusContext",
                    "id": f"SC_{status.id}",
                    "context": status.context,
                    "state": status.state.upper(),
                    "createdAt": _iso(status.at),
                }
            )
        return found

    def _reconcile(self, repo: Repo, variables: dict[str, Any]) -> dict[str, Any]:
        open_pulls = [pull for pull in repo.pulls.values() if pull.state == "open"]
        nodes, info = _page(open_pulls, variables.get("cursor"))
        data: dict[str, Any] = {
            "databaseId": repo.id,
            "isPrivate": False,
            "pullRequests": {"pageInfo": info, "nodes": [self._listed(repo, pull) for pull in nodes]},
        }
        if variables.get("guard"):
            place, _, path = str(variables["guardPath"]).partition(":")
            text = self._tip(repo, place).files.get(path)
            data["guardFile"] = None if text is None else {"text": text}
        if not variables.get("first"):
            return data
        data["issues"] = {"totalCount": 0}
        tip = repo.branches[DEFAULT]
        default: dict[str, Any] = {"name": DEFAULT, "target": {"oid": tip}}
        data["defaultBranchRef"] = default
        for name, value in variables.items():
            if re.fullmatch(r"branch\d+", name):
                data[name] = self._branch(repo, str(value).removeprefix("refs/heads/"))
            elif re.fullmatch(r"base\d+", name):
                default[name] = self._compared(repo, tip, str(value))
            elif re.fullmatch(r"(list|entries|production)\d+", name):
                place, _, path = str(value).partition(":")
                branch = place.removeprefix("refs/heads/")
                oid = None if branch not in repo.branches else self._object(repo, repo.branches[branch], path)
                data[name] = None if oid is None else {"oid": oid}
        return data

    def _tip(self, repo: Repo, place: str) -> Commit:
        branch = DEFAULT if place == "HEAD" else place.removeprefix("refs/heads/")
        return repo.commits[repo.branches.get(branch, branch)]

    @staticmethod
    def _compared(repo: Repo, tip: str, sha: str) -> dict[str, Any] | None:
        if sha not in repo.commits:
            return None
        ahead, behind = repo.walk(tip, sha)[1:]
        status = "DIVERGED" if ahead and behind else "AHEAD" if ahead else "BEHIND" if behind else "IDENTICAL"
        return {
            "status": status,
            "aheadBy": len(ahead),
            "baseTarget": {"oid": tip},
            "headTarget": {"oid": sha},
        }

    def _branch(self, repo: Repo, name: str) -> dict[str, Any] | None:
        sha = repo.branches.get(name)
        if sha is None:
            return None
        rollup, state = None, repo.rollup(sha)
        if state is not None:
            contexts = {"pageInfo": {"hasNextPage": False}, "nodes": self._contexts(repo, sha)[:100]}
            rollup = {"state": state, "contexts": contexts}
        return {"target": {"oid": sha, "statusCheckRollup": rollup}}

    def _object(self, repo: Repo, sha: str, path: str) -> str | None:
        text = repo.commits[sha].files.get(path)
        return blob_sha(text) if text is not None else self.tree(repo, sha, path)

    def tree(self, repo: Repo, sha: str, path: str) -> str | None:
        """The ID of a folder of a commit; None without a file below it."""
        prefix = f"{path}/" if path else ""
        return self._tree(repo, repo.commits[sha].files, prefix)

    @staticmethod
    def _tree(repo: Repo, whole: Mapping[str, str], prefix: str) -> str | None:
        files = {name: text for name, text in whole.items() if name.startswith(prefix)}
        if not files:
            return None
        found = sha_of("tree", sorted((name, blob_sha(text)) for name, text in files.items()))
        repo.trees[found] = (files, prefix)
        return found

    def _directories(self, repo: Repo, variables: Mapping[str, Any]) -> dict[str, Any]:
        """Commits with the ID of their tree and folders with their entries, by their IDs
        (`agent_hub.pulls.review_carry`); null for an ID nothing has."""
        data: dict[str, Any] = {}
        for alias, sha in variables.items():
            if alias in ("owner", "name"):
                continue
            if sha in repo.commits:
                data[alias] = {"oid": sha, "tree": {"oid": self.tree(repo, sha, "")}}
                continue
            files, prefix = repo.trees.get(sha, ({}, ""))
            entries: dict[str, dict[str, Any]] = {}
            for name, text in files.items():
                first, _, below = name.removeprefix(prefix).partition("/")
                if not below:
                    entries[first] = {"name": first, "mode": FILE_MODE, "oid": blob_sha(text)}
                elif first not in entries:
                    oid = self._tree(repo, files, f"{prefix}{first}/")
                    entries[first] = {"name": first, "mode": FOLDER_MODE, "oid": oid}
            data[alias] = {"oid": sha, "entries": list(entries.values())} if files else None
        return data

    @staticmethod
    def _lists(repo: Repo, variables: dict[str, Any]) -> dict[str, Any]:
        data: dict[str, Any] = {}
        for name, sha in variables.items():
            if re.fullmatch(r"(list|production)\d+", name):
                text = repo.blobs.get(sha)
                data[name] = None if text is None else {"isTruncated": False, "text": text}
            elif re.fullmatch(r"entries\d+", name):
                held = repo.trees.get(sha)
                if held is None:
                    data[name] = {} if sha in repo.blobs else None
                    continue
                files, prefix = held
                inside = {file.removeprefix(prefix): text for file, text in files.items()}
                entries = [
                    {"name": file, "object": {"isTruncated": False, "text": text}}
                    for file, text in inside.items()
                    if "/" not in file
                ]
                data[name] = {"entries": entries}
        return data

    def _entries_at(
        self, repo: Repo, query: str, variables: Mapping[str, Any]
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """The mode and the ID of files at commits (`agent_hub.pulls.review_carry`), as GitHub answers: null for a
        commit it does not have, and for a path a commit does not have null with an error that names the place."""
        data: dict[str, Any] = {}
        errors: list[dict[str, Any]] = []
        parts = OBJECT.split(query)[1:]
        for alias, variable, fields in zip(parts[::3], parts[1::3], parts[2::3], strict=True):
            sha = str(variables[variable])
            if sha not in repo.commits:
                data[alias] = None
                continue
            shown: dict[str, Any] = {"__typename": "Commit", "oid": sha}
            for name, asked in FILE.findall(fields):
                path = str(variables[asked])
                oid = self._object(repo, sha, path)
                mode = FILE_MODE if path in repo.commits[sha].files else FOLDER_MODE
                shown[name] = None if oid is None else {"mode": mode, "oid": oid}
                if oid is None:
                    place, text = ["repository", alias, name], f"Could not resolve file for path '{path}'."
                    errors.append({"type": "NOT_FOUND", "path": place, "message": text})
            data[alias] = shown
        return data, errors

    @staticmethod
    def _retargets(repo: Repo, variables: dict[str, Any]) -> dict[str, Any] | None:
        """The changes of the base branch of a pull request: none, since nothing in a trial retargets one or rewrites or
        deletes its base."""
        return {"pullRequest": {"timelineItems": {"nodes": []}}} if variables["number"] in repo.pulls else None

    def _pull(self, repo: Repo, variables: dict[str, Any]) -> dict[str, Any] | None:
        pull = repo.pulls.get(variables["number"])
        if pull is None:
            return None
        head = repo.head_of(pull)
        node = self._listed(repo, pull)
        node |= {
            "id": _node(repo, pull),
            "baseRefOid": pull.base_sha,
            "merged": pull.merged_at is not None,
            "mergedAt": _iso(pull.merged_at),
            "closedAt": _iso(pull.closed_at),
            "changedFiles": len(repo.files_of(pull)),
            "mergedBy": _actor(pull.merged_by),
        }
        if variables["withComments"]:
            nodes, info = _page(pull.comments, variables.get("comments"))
            shown = [
                {
                    "databaseId": one["id"],
                    "createdAt": one["created_at"],
                    "body": one["body"],
                    "author": _actor(one["user"]["login"]),
                }
                for one in nodes
            ]
            node["allComments"] = {"pageInfo": info, "nodes": shown}
        if variables["withContexts"]:
            rollup = None
            if repo.rollup(head) is not None:
                contexts, info = _page(self._contexts(repo, head), variables.get("contexts"))
                rollup = {"contexts": {"pageInfo": info, "nodes": contexts}}
            node["head"] = {"nodes": [{"commit": {"oid": head, "statusCheckRollup": rollup}}]}
        return {"pullRequest": node}


def _page(items: list[Any], cursor: str | None, size: int = 100) -> tuple[list[Any], dict[str, Any]]:
    start = 0 if cursor is None else int(cursor)
    end = start + size
    return items[start:end], {"hasNextPage": end < len(items), "endCursor": str(end) if end < len(items) else None}


def _shape(path: str) -> str:
    """The path with its IDs left out, for the count of requests."""
    path = re.sub(r"^/repos/[^/]+/[^/]+", "", path)
    path = re.sub(r"[0-9a-f]{40}", "{sha}", path)
    path = re.sub(r"/\d+", "/{n}", path)
    return re.sub(r"^/(contents|git/ref|rules/branches|collaborators)/.+", r"/\1/…", path) or "/"


def _node(repo: Repo, pull: Pull) -> str:
    return f"PR_{repo.id}_{pull.number}"


def _iso(at: datetime | None) -> str | None:
    return None if at is None else at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _actor(login: str | None) -> dict[str, Any] | None:
    if login is None:
        return None
    if login.endswith("[bot]"):
        return {"__typename": "Bot", "login": login.removesuffix("[bot]")}
    return {"__typename": "User", "login": login}


def _user(login: str) -> dict[str, Any]:
    number = int(sha_of(login)[:7], 16) + 1
    return {"login": login, "id": number, "type": "Bot" if login.endswith("[bot]") else "User"}


def _rest_pull(github: GitHub, repo: Repo, pull: Pull) -> dict[str, Any]:
    head = repo.head_of(pull)
    files = repo.files_of(pull)
    open_now = pull.state == "open"
    shown = github._repository(repo)
    return {
        "number": pull.number,
        "node_id": _node(repo, pull),
        "state": pull.state,
        "merged": pull.merged_at is not None,
        "draft": pull.draft,
        "locked": False,
        "mergeable": not repo.conflicts(pull) if open_now else None,
        "mergeable_state": repo.merge_state(pull) if open_now else "unknown",
        "changed_files": len(files),
        "additions": sum(file["additions"] for file in files),
        "deletions": sum(file["deletions"] for file in files),
        "commits": len(repo.walk(pull.base_sha, head)[1]),
        "merge_commit_sha": repo.test_merge(pull) if open_now else pull.merge_sha,
        "title": pull.title,
        "body": pull.body,
        "user": _user(pull.author),
        "labels": [{"name": name} for name in pull.labels],
        "created_at": _iso(pull.created),
        "updated_at": _iso(pull.updated),
        "merged_at": _iso(pull.merged_at),
        "closed_at": _iso(pull.closed_at),
        "merged_by": None if pull.merged_by is None else _user(pull.merged_by),
        "auto_merge": None,
        "comments": len(pull.comments),
        "head": {"sha": head, "ref": pull.head, "repo": shown, "user": _user(pull.author)},
        "base": {"sha": pull.base_sha, "ref": pull.base, "repo": shown},
    }


def _rest_check(check: Check) -> dict[str, Any]:
    return {
        "id": check.id,
        "name": check.name,
        "head_sha": check.sha,
        "external_id": check.external_id,
        "status": check.status,
        "conclusion": check.conclusion,
        "started_at": _iso(check.started),
        "completed_at": _iso(check.completed),
        "app": dict(check.app),
        "check_suite": {"id": check.suite},
        "output": {"title": None, "summary": None, "annotations_count": len(check.notes), **check.output},
        "details_url": f"https://github.com/{REPO}/actions/runs/{check.run or 0}/job/{check.id}",
        "html_url": f"https://github.com/{REPO}/actions/runs/{check.run or 0}/job/{check.id}",
    }


def _rest_status(status: Status) -> dict[str, Any]:
    return {
        "id": status.id,
        "context": status.context,
        "state": status.state,
        "description": status.description,
        "target_url": None,
        "creator": _user(status.creator),
        "created_at": _iso(status.at),
        "updated_at": _iso(status.at),
    }


def _rest_run(run: Run) -> dict[str, Any]:
    return {
        "id": run.id,
        "name": run.file.removesuffix(".yml"),
        "display_title": f"{run.file.removesuffix('.yml')} for {run.sha}",
        "path": f".github/workflows/{run.file}",
        "status": run.status,
        "conclusion": run.conclusion,
        "created_at": _iso(run.created),
        "updated_at": _iso(run.created),
        "run_started_at": _iso(run.created),
        "check_suite_id": run.suite,
        "run_attempt": run.attempt,
        "head_sha": run.sha,
        "head_branch": run.branch,
        "event": run.event,
        "pull_requests": [] if run.pull is None else [{"number": run.pull}],
        "actor": _user(BOT),
        "triggering_actor": _user(BOT),
    }


def _rest_commit(repo: Repo, commit: Commit) -> dict[str, Any]:
    person = {"name": commit.author, "email": "dev@example.org", "date": _iso(commit.at)}
    return {
        "sha": commit.sha,
        "commit": {
            "message": commit.message,
            "author": person,
            "committer": person,
            "tree": {"sha": sha_of("root", commit.sha)},
            "verification": {"verified": True, "reason": "valid"},
        },
        "author": _user(commit.author),
        "committer": _user(commit.author),
        "parents": [{"sha": sha} for sha in commit.parents],
    }


# --- REST routes below /repos/{owner}/{name} ---


def _ref(repo: Repo, text: str) -> str | None:
    """The commit a ref names: a SHA, a branch, `refs/heads/<branch>` or `HEAD`; None for none."""
    name = text.removeprefix("refs/").removeprefix("heads/")
    name = DEFAULT if name == "HEAD" else name
    return repo.branches.get(name, name if name in repo.commits else None)


@route("GET", "")
def _get_repository(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    return 200, github._repository(repo)


@route("GET", "/pulls")
def _get_pulls(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    state = asked.query.get("state", "open")
    pulls = [
        pull
        for pull in repo.pulls.values()
        if state in ("all", pull.state)
        and asked.query.get("base") in (None, pull.base)
        and asked.query.get("head") in (None, f"{LOGIN}:{pull.head}")
    ]
    return asked.listed([_rest_pull(github, repo, pull) for pull in pulls])


@route("GET", r"/pulls/(?P<number>\d+)")
def _get_pull(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    pull = repo.pulls.get(int(found["number"]))
    return NOT_FOUND if pull is None else (200, _rest_pull(github, repo, pull))


@route("PATCH", r"/pulls/(?P<number>\d+)")
def _patch_pull(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    pull = repo.pulls[int(found["number"])]
    before = (pull.title, pull.body)
    pull.title, pull.body = asked.body.get("title", pull.title), asked.body.get("body", pull.body)
    pull.updated = github.clock()
    github._wrote("text", f"{repo.name}#{pull.number}", sha_of(asked.body), before != (pull.title, pull.body))
    github.changed(repo, pull.number, "pull_request")
    return 200, _rest_pull(github, repo, pull)


@route("PUT", r"/pulls/(?P<number>\d+)/merge")
def _merge_pull(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    pull = repo.pulls[int(found["number"])]
    target, head = f"{repo.name}#{pull.number}", repo.head_of(pull)
    if pull.merged_at is not None:
        github._wrote("merge", target, head, False)  # it is merged already: the one refusal that is a doubled write
        return 405, {"message": "Pull Request is not mergeable"}
    if pull.state != "open" or pull.draft or repo.conflicts(pull):
        why = "closed" if pull.state != "open" else "a draft" if pull.draft else "a conflict"
        github._refuse("merge", target, head, why)
        return 405, {"message": "Pull Request is not mergeable"}
    if asked.body.get("sha") not in (None, head):
        github._refuse("merge", target, str(asked.body["sha"]), "another head")
        return 409, {"message": "Head branch was modified. Review and try the merge again."}
    made = github.merge(repo, pull, BOT)
    github._wrote("merge", target, head, True)
    return 200, {"merged": True, "sha": made, "message": "Pull Request successfully merged"}


@route("PUT", r"/pulls/(?P<number>\d+)/update-branch")
def _update_branch(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    """GitHub merges the base into the head (`repo.take_base`), only into the expected one and never over a conflict."""
    pull = repo.pulls.get(int(found["number"]))
    if pull is None:
        return NOT_FOUND
    target, head = f"{repo.name}#{pull.number}", repo.head_of(pull)
    expected = (asked.body or {}).get("expected_head_sha") or head
    why, text = "", ""
    if pull.state != "open":
        why, text = "closed", "Cannot update a closed pull request."
    elif expected != head:
        why, text = "another head", "expected head sha didn't match current head ref."
    elif repo.contains(head, repo.branches[pull.base]):
        why, text = "nothing new", "There are no new commits on the base branch."
    elif repo.conflicts(pull):
        why, text = "a conflict", "merge conflict between base and head"
    if why:
        github._refuse("base", target, str(expected), why)
        return 422, {"message": text}
    repo.take_base(pull, BOT)
    github.pushed(repo, pull.head)
    github._wrote("base", target, head, True)
    url = f"https://github.com/{repo.name}/pull/{pull.number}"
    return 202, {"message": "Updating pull request branch.", "url": url}


@route("GET", r"/pulls/(?P<number>\d+)/files")
def _get_files(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    return asked.listed(repo.files_of(repo.pulls[int(found["number"])]))


@route("GET", r"/pulls/(?P<number>\d+)/commits")
def _get_pull_commits(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    pull = repo.pulls[int(found["number"])]
    own = repo.walk(pull.base_sha, repo.head_of(pull))[1]
    return asked.listed([_rest_commit(repo, repo.commits[sha]) for sha in reversed(own)])


@route("GET", r"/pulls/(?P<number>\d+)/(?:reviews|comments|requested_reviewers)")
def _get_reviews(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    return 200, []


@route("GET", r"/issues/(?P<number>\d+)/comments")
def _get_comments(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    return asked.listed(repo.pulls[int(found["number"])].comments)


@route("GET", r"/issues/comments/(?P<ident>\d+)")
def _get_comment(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    for pull in repo.pulls.values():
        for comment in pull.comments:
            if comment["id"] == int(found["ident"]):
                return 200, comment
    return NOT_FOUND


@route("POST", r"/issues/(?P<number>\d+)/comments")
def _post_comment(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    pull, now = repo.pulls[int(found["number"])], _iso(github.clock())
    body = asked.body["body"]
    repeated = any(one["body"] == body for one in pull.comments)
    made = {
        "id": github.next_id(),
        "body": body,
        "user": _user(BOT),
        "author_association": "MEMBER",
        "created_at": now,
        "updated_at": now,
    }
    pull.comments.append(made)
    pull.updated = github.clock()
    github._wrote("comment", f"{repo.name}#{pull.number}", sha_of(body), not repeated)
    github.changed(repo, pull.number, "comment")
    return 201, made


@route("GET", r"/issues/(?P<number>\d+)/labels")
def _get_labels(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    return 200, [{"name": name} for name in repo.pulls[int(found["number"])].labels]


@route("POST", r"/issues/(?P<number>\d+)/labels")
def _post_labels(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    pull = repo.pulls[int(found["number"])]
    new = [name for name in asked.body["labels"] if name not in pull.labels]
    pull.labels += new
    for name in new:
        event = {"event": "labeled", "label": {"name": name}, "actor": _user(BOT), "created_at": _iso(github.clock())}
        pull.timeline.append({"id": github.next_id(), **event})
    github._wrote("label", f"{repo.name}#{pull.number}", ",".join(asked.body["labels"]), bool(new))
    github.changed(repo, pull.number, "pull_request")
    return 200, [{"name": name} for name in pull.labels]


@route("GET", r"/issues/(?P<number>\d+)/(?:timeline|events)")
def _get_timeline(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    return asked.listed(repo.pulls[int(found["number"])].timeline)


@route("GET", "/commits")
def _get_commits(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    sha = _ref(repo, asked.query.get("sha", DEFAULT))
    listed: list[dict[str, Any]] = []
    while sha is not None and len(listed) < 200:
        listed.append(_rest_commit(repo, repo.commits[sha]))
        sha = next(iter(repo.commits[sha].parents), None)
    return asked.listed(listed)


@route("GET", "/commits/{sha}")
def _get_commit(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    sha = _ref(repo, found["sha"])
    if sha is None:
        return NOT_FOUND
    commit = repo.commits[sha]
    files = repo.diff(commit.parents[0], sha) if commit.parents else []
    changes = sum(file["changes"] for file in files)
    return 200, {**_rest_commit(repo, commit), "files": files, "stats": {"total": changes}}


@route("GET", "/git/commits/{sha}")
def _get_git_commit(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    commit = repo.commits.get(found["sha"])
    if commit is None:
        return NOT_FOUND
    shown = _rest_commit(repo, commit)
    return 200, {"sha": commit.sha, "parents": shown["parents"], **shown["commit"]}


@route("GET", "/commits/{sha}/pulls")
def _get_commit_pulls(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    pulls = [pull for pull in repo.pulls.values() if repo.head_of(pull) == found["sha"]]
    return asked.listed([_rest_pull(github, repo, pull) for pull in pulls])


@route("GET", "/commits/{sha+}/check-runs")
def _get_check_runs(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    sha = _ref(repo, found["sha"])
    if sha is None:
        return NOT_FOUND
    every = asked.query.get("filter") == "all"
    checks = repo.checks.get(sha, []) if every else repo.newest_checks(sha)
    checks = [
        check
        for check in checks
        if asked.query.get("check_name") in (None, check.name)
        and asked.query.get("status") in (None, check.status)
        and asked.query.get("app_id") in (None, str(check.app["id"]))
    ]
    return asked.listed([_rest_check(check) for check in reversed(checks)], "check_runs")


@route("GET", "/commits/{sha+}/check-suites")
def _get_check_suites(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    sha = _ref(repo, found["sha"])
    if sha is None:
        return NOT_FOUND
    suites = {check.suite: check for check in repo.checks.get(sha, [])}
    shown = [
        {
            "id": suite,
            "head_sha": sha,
            "status": check.status,
            "conclusion": check.conclusion,
            "app": dict(check.app),
            "latest_check_runs_count": 1,
        }
        for suite, check in suites.items()
    ]
    return asked.listed(shown, "check_suites")


@route("GET", "/commits/{sha+}/status")
def _get_status(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    sha = _ref(repo, found["sha"])
    if sha is None:
        return NOT_FOUND
    newest = repo.newest_statuses(sha)
    states = {status.state for status in newest}
    state = "pending" if "pending" in states or not states else "success"
    state = "failure" if states & {"failure", "error"} else state
    code, value = asked.listed([_rest_status(status) for status in newest], "statuses")
    return code, {**value, "sha": sha, "state": state}


@route("GET", "/commits/{sha+}/statuses")
def _get_statuses(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    sha = _ref(repo, found["sha"])
    if sha is None:
        return NOT_FOUND
    return asked.listed([_rest_status(status) for status in reversed(repo.statuses.get(sha, []))])


@route("POST", "/statuses/{sha}")
def _post_status(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    sha, body = found["sha"], asked.body
    text = str(body.get("description") or "")
    held = [status for status in repo.newest_statuses(sha) if status.context == body["context"]]
    effect = not held or (held[0].state, held[0].description) != (body["state"], text)
    made = github.status(repo, sha, body["context"], body["state"], text, creator=BOT)
    detail = f"{sha}:{body['context']}:{body['state']}:{sha_of(text)}"
    github._wrote("status", f"{repo.name}@{sha}", detail, effect)
    return 201, _rest_status(made)


@route("POST", "/check-runs")
def _post_check_run(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    sha, name = asked.body["head_sha"], asked.body["name"]
    again = any(
        (check.name, check.app["id"]) == (name, APP_ID) and check.status != "completed"
        for check in repo.checks.get(sha, [])
    )
    made = Check(github.next_id(), sha, name, OUR_APP, github.next_id(), github.clock())
    _set_check(github, made, asked.body)
    repo.checks.setdefault(sha, []).append(made)
    github._wrote("check_run", f"{repo.name}@{sha}", f"{sha}:{name}", not again)
    github.changed_head(repo, sha, "check")
    return 201, _rest_check(made)


@route("PATCH", r"/check-runs/(?P<ident>\d+)")
def _patch_check_run(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    for checks in repo.checks.values():
        for check in checks:
            if check.id == int(found["ident"]):
                before = (check.status, check.conclusion, dict(check.output))
                _set_check(github, check, asked.body)
                effect = before != (check.status, check.conclusion, dict(check.output))
                github._wrote("check_run_change", f"{repo.name}@{check.sha}", str(check.id), effect)
                github.changed_head(repo, check.sha, "check")
                return 200, _rest_check(check)
    return NOT_FOUND


def _set_check(github: GitHub, check: Check, body: Mapping[str, Any]) -> None:
    check.status = str(body.get("status") or ("completed" if body.get("conclusion") else check.status))
    check.conclusion = body.get("conclusion", check.conclusion)
    check.completed = github.clock() if check.status == "completed" else None
    check.output = dict(body.get("output") or check.output)
    check.external_id = str(body.get("external_id") or check.external_id)


@route("GET", r"/check-runs/(?P<ident>\d+)")
def _get_check_run(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    for checks in repo.checks.values():
        for check in checks:
            if check.id == int(found["ident"]):
                return 200, _rest_check(check)
    return NOT_FOUND


@route("GET", r"/check-runs/(?P<ident>\d+)/annotations")
def _get_annotations(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    held = [check for checks in repo.checks.values() for check in checks if check.id == int(found["ident"])]
    if not held:
        return NOT_FOUND
    place = {"path": ".github", "start_line": 1, "end_line": 1, "annotation_level": "failure", "title": ""}
    return asked.listed([{**place, "message": note} for note in held[0].notes])


@route("GET", "/actions/runs")
def _get_runs(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    query = asked.query
    runs = [
        run
        for run in repo.runs.values()
        if query.get("head_sha") in (None, run.sha)
        and query.get("check_suite_id") in (None, str(run.suite))
        and query.get("branch") in (None, run.branch)
        and query.get("event") in (None, run.event)
        and query.get("status") in (None, run.status, run.conclusion)
    ]
    return asked.listed([_rest_run(run) for run in reversed(runs)], "workflow_runs")


@route("GET", r"/actions/runs/(?P<ident>\d+)")
def _get_run(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    run = repo.runs.get(int(found["ident"]))
    return NOT_FOUND if run is None else (200, _rest_run(run))


@route("GET", r"/actions/runs/(?P<ident>\d+)(?:/attempts/\d+)?/jobs")
def _get_jobs(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    run = repo.runs.get(int(found["ident"]))
    if run is None:
        return NOT_FOUND
    held = [check for check in repo.checks.get(run.sha, []) if check.id in run.checks]
    shown = [{**_rest_check(check), "run_id": run.id, "run_attempt": run.attempt, "steps": []} for check in held]
    return asked.listed(shown, "jobs")


@route("POST", r"/actions/runs/(?P<ident>\d+)/(?P<verb>cancel|rerun-failed-jobs|rerun|approve)")
def _post_run(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    run, verb = repo.runs.get(int(found["ident"])), found["verb"]
    if run is None:
        return NOT_FOUND
    running = run.status != "completed"
    effect = running if verb == "cancel" else not running
    if verb != "cancel":
        github.repeats(repo, run.file, run.sha, RERUN)
    if effect and verb == "cancel":
        github.end_run(repo, run, "cancelled", CANCELLED_RUN)
    elif effect:
        github.rerun(repo, run)
    github._wrote(f"run_{verb}", f"{repo.name}@{run.sha}", f"{run.id}:{run.attempt}", effect)
    return (202 if verb == "cancel" else 201) if effect else 409, {}


@route("POST", "/actions/workflows/{file}/dispatches")
def _dispatch(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    file, branch = found["file"], str(asked.body["ref"]).removeprefix("refs/heads/")
    if file not in JOBS or branch not in repo.branches:
        return NOT_FOUND
    inputs = asked.body.get("inputs") or {}
    sha = repo.branches[branch]
    held = [run for run in repo.runs.values() if (run.file, run.sha) == (file, sha)]
    again = any(run.status != "completed" or run.conclusion == "success" for run in held)
    pull = int(inputs["pr"]) if str(inputs.get("pr") or "").isdigit() else None
    if inputs.get("head") in (None, sha):  # a start for a head the branch left repeats no run of this one
        github.repeats(repo, file, sha, DISPATCH)
    run = github.start_run(repo, file, branch, "workflow_dispatch", pull)
    if inputs.get("head") not in (None, sha):  # the first step of the light workflows refuses another head
        moved = f"the branch moved after the gate's check ({inputs['head']} -> {sha})"
        run.moved = True
        github.end_run(repo, run, "failure", (moved,))
    github._wrote("dispatch", f"{repo.name}@{sha}", f"{sha}:{file}", not again)
    return 204, None


def _content(path: str, text: str) -> dict[str, Any]:
    data = text.encode()
    return {
        "type": "file",
        "encoding": "base64",
        "content": base64.encodebytes(data).decode(),
        "sha": blob_sha(text),
        "name": path.rpartition("/")[2],
        "path": path,
        "size": len(data),
    }


@route("GET", r"/contents(?:/(?P<path>.*))?")
def _get_contents(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    sha, path = _ref(repo, asked.query.get("ref", DEFAULT)), (found["path"] or "").strip("/")
    if sha is None:
        return NOT_FOUND
    text = repo.commits[sha].files.get(path)
    if text is not None:
        return 200, _content(path, text)
    entries = _entries(github, repo, sha, path)
    if not entries:
        return NOT_FOUND
    return 200, [
        {
            "type": "dir" if entry["type"] == "tree" else "file",
            "name": entry["path"],
            "path": f"{path}/{entry['path']}" if path else entry["path"],
            "sha": entry["sha"],
            "size": entry.get("size", 0),
        }
        for entry in entries
    ]


def _entries(github: GitHub, repo: Repo, sha: str, path: str) -> list[dict[str, Any]]:
    """The direct entries of a folder of a commit as a Git tree lists them."""
    prefix = f"{path}/" if path else ""
    found: dict[str, dict[str, Any]] = {}
    for name, text in sorted(repo.commits[sha].files.items()):
        if not name.startswith(prefix):
            continue
        first, _, below = name.removeprefix(prefix).partition("/")
        if below:
            if first not in found:
                tree = github.tree(repo, sha, prefix + first)
                found[first] = {"path": first, "mode": "040000", "type": "tree", "sha": tree}
        else:
            size = len(text.encode())
            found[first] = {"path": first, "mode": "100644", "type": "blob", "sha": blob_sha(text), "size": size}
    return list(found.values())


@route("GET", "/git/trees/{sha+}")
def _get_tree(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    name = found["sha"]
    if name in repo.trees:
        files, prefix = repo.trees[name]
        holder = Commit(name, -1, (), {file.removeprefix(prefix): text for file, text in files.items()}, START, "", "")
        repo.commits[name] = holder
        try:
            entries = _entries(github, repo, name, "")
        finally:
            del repo.commits[name]
    else:
        roots = {sha_of("root", sha): sha for sha in repo.commits} if _ref(repo, name) is None else {}
        sha = roots.get(name) or _ref(repo, name)
        if sha is None:
            return NOT_FOUND
        if asked.query.get("recursive"):
            entries = [
                {"path": file, "mode": "100644", "type": "blob", "sha": blob_sha(text), "size": len(text.encode())}
                for file, text in sorted(repo.commits[sha].files.items())
            ]
        else:
            entries = _entries(github, repo, sha, "")
    return 200, {"sha": name, "tree": entries, "truncated": False}


@route("GET", "/git/blobs/{sha}")
def _get_blob(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    text = repo.blobs.get(found["sha"])
    return NOT_FOUND if text is None else (200, _content("blob", text))


@route("GET", "/git/ref/heads/{branch+}")
def _get_ref(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    sha = repo.branches.get(found["branch"])
    if sha is None:
        return NOT_FOUND
    return 200, {"ref": f"refs/heads/{found['branch']}", "object": {"sha": sha, "type": "commit"}}


@route("GET", "/branches/{branch+}")
def _get_branch(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    sha = repo.branches.get(found["branch"])
    if sha is None:
        return NOT_FOUND
    return 200, {"name": found["branch"], "commit": _rest_commit(repo, repo.commits[sha]), "protected": False}


@route("GET", "/compare/{spec+}")
def _get_compare(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    left, dots, right = found["spec"].partition("...")
    base, head = _ref(repo, left), _ref(repo, right)
    if not dots or base is None or head is None:
        return NOT_FOUND
    root, ahead, behind = repo.walk(base, head)
    status = "diverged" if ahead and behind else "ahead" if ahead else "behind" if behind else "identical"
    size, page = int(asked.query.get("per_page", 250)), int(asked.query.get("page", 1))
    commits = list(reversed(ahead))[(page - 1) * size : page * size]
    more = page * size < len(ahead)
    return (206 if more else 200), {
        "status": status,
        "ahead_by": len(ahead),
        "behind_by": len(behind),
        "total_commits": len(ahead),
        "base_commit": _rest_commit(repo, repo.commits[base]),
        "merge_base_commit": _rest_commit(repo, repo.commits[root]),
        "commits": [_rest_commit(repo, repo.commits[sha]) for sha in commits],
        "files": repo.diff(root, head) if page == 1 else [],
    }


@route("GET", "/activity")
def _get_activity(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    ref = asked.query.get("ref")
    listed = [
        {
            "id": index + 1,
            "before": move["before"],
            "after": move["after"],
            "ref": move["ref"],
            "timestamp": _iso(move["at"]),
            "activity_type": "push",
            "actor": _user("dev-one"),
        }
        for index, move in enumerate(repo.activity)
        if ref in (None, move["ref"], move["ref"].removeprefix("refs/heads/"))
    ]
    return asked.listed(list(reversed(listed)))


@route("GET", "/rules/branches/{branch+}")
def _get_rules(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    return 200, []


@route("GET", "/rulesets")
def _get_rulesets(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    return 200, []


@route("GET", "/collaborators/{login}/permission")
def _get_permission(github: GitHub, repo: Repo, found: re.Match[str], asked: Asked) -> Answer:
    return 200, {"permission": "write", "role_name": "write", "user": _user(found["login"])}
