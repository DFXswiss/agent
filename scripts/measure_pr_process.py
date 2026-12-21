#!/usr/bin/env python3
"""The figures of the pull request process of a period, before and after a cut date, with and without the working mode
`coordinator` (ADR-1417), from public GitHub data and from platform reads a person exports
(docs/pr-process-measurement.md).

Run by hand only; nothing runs it automatically. GitHub's answers are kept in `--cache` (one file per URL), so a run
that stops at the rate limit goes on where it stopped when started again with the same arguments.

GitHub reads (REST, unauthenticated or with `GITHUB_TOKEN`):

- `pulls`: the pull requests created in the period, their creation, merge and head;
- `issues/{n}/comments`: the A38 review comments (`<!-- A38-REVIEW:v1 -->`), their run, head and defects; the heads a
  review names, in the order of their first review, are the rounds of a pull request (its "later heads": every head
  after the first);
- `git/commits/{sha}` (the tree of a head) and `compare/{base}...{head}` (the own diff against the merge base: its
  lines and the patch-id of every file), `compare/{previous}...{head}` (a merge commit between two heads);
- `actions/runs` with their attempts and `jobs` (the failed light check runs: a stale head that fails in the first step,
  a flake that a plain re-run of the same head turned green, or a real failure; the push runs of the base branch).

agent-resources: cpus=1
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any, cast

API = "https://api.github.com"
REVIEW_BEGIN = "<!-- A38-REVIEW:v1 -->"
REVIEW_END = "<!-- /A38-REVIEW:v1 -->"
SECOND_RUN = frozenset({"conformity-b", "logic-b"})
STALE_SECONDS = 45
"""A light check run that fails in its first step within this time failed on purpose: its head moved after the gate's
check (CONTRIBUTING.md, "the branch moved after the gate's check")."""
PER_PAGE = 100
COMPARE_FILES_MAX = 300
"""GitHub lists at most this many files of a comparison; a longer own diff has no patch-id."""
PR_EVENTS = ("workflow_dispatch", "pull_request")
LONG_LIVED = frozenset({"develop", "staging", "main", "master"})
"""Branches whose runs check no pull request head (the release gate's suites, a person's dispatch on develop)."""
RED = frozenset({"failure", "timed_out", "startup_failure"})
"""The conclusions of a red push run of the base branch."""
RUNS_MAX = 1000
"""GitHub lists at most this many workflow runs of one query (`total_count` may name more)."""
DEFAULT_REPOS = ("DFXswiss/agent", "DFXswiss/app")
COORDINATOR = "coordinator"
SPLIT_SOURCE = (
    "task links of `agent-platform pr list --org <org> --all` (links), the modes of `agent-platform task show`"
    " (modes) and the audit action `task.mode_driver` with the mode coordinator (audit), from --platform"
)
_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_FENCE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)
_PATH = re.compile(
    r"`((?:[\w.\-]+/)+[\w.\-]+"  # a path with a directory
    r"|[\w.\-]+\.(?:md|py|pyi|ts|tsx|js|mjs|json|yml|yaml|toml|sql|sh|txt|ini|cfg|lock|html|css)"  # a root file
    r"|Makefile|Dockerfile)(?::\d+(?:-\d+)?)?`"
)
"""A file a review's text names in backticks, optionally with a line (`src/x.py:12`, `CONTRIBUTING.md`)."""

Json = Any


class RateLimited(RuntimeError):
    """GitHub's rate limit is spent for longer than the run may wait; start again later to resume from the cache."""


class TooManyRuns(RuntimeError):
    """More workflow runs were created within one second than GitHub lists for one query."""


def parse_time(text: str) -> datetime:
    """An ISO time of GitHub or of a platform export (`Z` or an offset; a bare date is midnight UTC)."""
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def iso(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --- GitHub ---


Opener = Callable[[urllib.request.Request], Any]


@dataclass
class GitHub:
    """GitHub's REST API with a cache of one file per URL (`cache`); `opener` and `sleep` are replaced by the tests."""

    cache: Path
    token: str | None = None
    opener: Opener = urllib.request.urlopen
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    max_wait: float = 900.0
    calls: int = 0

    def _file(self, url: str) -> Path:
        return self.cache / f"{hashlib.sha256(url.encode()).hexdigest()}.json"

    def get(self, path: str, params: Mapping[str, str | int] | None = None) -> Json:
        """The JSON answer of `path`; None for 404 and 422 (a commit GitHub no longer has). Kept in the cache."""
        query = f"?{urllib.parse.urlencode(sorted(params.items()))}" if params else ""
        url = f"{API}{path}{query}"
        kept = self._file(url)
        if kept.is_file():
            return json.loads(kept.read_text(encoding="utf-8"))["body"]
        body = self._fetch(url)
        self.cache.mkdir(parents=True, exist_ok=True)
        kept.write_text(json.dumps({"url": url, "body": body}), encoding="utf-8")
        return body

    def _fetch(self, url: str) -> Json:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "measure-pr-process"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        while True:
            self.calls += 1
            try:
                with self.opener(urllib.request.Request(url, headers=headers)) as answer:
                    return json.loads(answer.read().decode("utf-8"))
            except urllib.error.HTTPError as error:
                if error.code in (404, 422):
                    return None
                wait = self._limit_wait(error)
                if wait is None:
                    raise
                if wait > self.max_wait:
                    until = iso(datetime.fromtimestamp(self.clock() + wait, UTC))
                    raise RateLimited(f"rate limit until {until}") from None
                self.sleep(wait)

    def _limit_wait(self, error: urllib.error.HTTPError) -> float | None:
        """Seconds until GitHub takes requests again for a rate-limit answer (403 or 429); None for another error."""
        if error.code not in (403, 429):
            return None
        headers = error.headers
        retry = headers.get("Retry-After") if headers is not None else None
        if retry is not None:
            return float(retry)
        if headers is not None and headers.get("X-RateLimit-Remaining") == "0":
            return max(0.0, float(headers.get("X-RateLimit-Reset", "0")) - self.clock()) + 1
        return None

    def pages(self, path: str, params: Mapping[str, str | int] | None = None, key: str | None = None) -> Iterator[Json]:
        """Every item of a listing, page by page (`key`: the list inside an object answer, as `workflow_runs`)."""
        page = 1
        while True:
            answer = self.get(path, {**(params or {}), "per_page": PER_PAGE, "page": page})
            items = (answer or {}).get(key, []) if key else (answer or [])
            yield from items
            if len(items) < PER_PAGE:
                return
            page += 1


# --- A38 review comments ---


@dataclass(frozen=True)
class Review:
    """One A38 review comment: its run (1 or 2), the head it names, its defects, and the files its text names."""

    run: int
    head: str
    defects: int
    at: datetime
    files: tuple[str, ...] = ()


def parse_review(body: str | None, at: datetime) -> Review | None:
    """The review of an A38 review comment; None for any other comment or one whose block does not read."""
    if not body or body.count(REVIEW_BEGIN) != 1 or body.count(REVIEW_END) != 1:
        return None
    begin, end = body.index(REVIEW_BEGIN), body.index(REVIEW_END)
    fences = _FENCE.findall(body[begin:end])
    if len(fences) != 1:
        return None
    try:
        payload = json.loads(fences[0])
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    head, defects, lanes = payload.get("head"), payload.get("defects"), payload.get("lanes")
    if not isinstance(head, str) or not _SHA.match(head) or type(defects) is not int or not isinstance(lanes, list):
        return None
    ids = {lane.get("id") for lane in lanes if isinstance(lane, dict)}
    files = tuple(dict.fromkeys(_PATH.findall(body[:begin])))
    return Review(run=2 if ids == SECOND_RUN else 1, head=head, defects=defects, at=at, files=files)


# --- the own diff of a head ---


@dataclass(frozen=True)
class OwnDiff:
    """The diff of a head against its merge base with the base branch: lines, and each file's normalised patch."""

    lines: int
    files: dict[str, tuple[str, ...]]
    complete: bool

    @property
    def patch_id(self) -> str | None:
        """A patch-id of the whole diff (git's idea: the changed lines without positions); None when incomplete."""
        if not self.complete:
            return None
        text = "\n".join(f"{name}\0{chr(1).join(self.files[name])}" for name in sorted(self.files))
        return hashlib.sha256(text.encode()).hexdigest()


def normalised(entry: Mapping[str, Any]) -> tuple[str, ...]:
    """The changed lines of one file of a comparison, without positions and white space (its patch-id input); a file
    without a patch (binary or too large) is named by its status and blob."""
    patch = entry.get("patch")
    if not isinstance(patch, str):
        return (f"{entry.get('status')}:{entry.get('sha')}",)
    return tuple(
        line[0] + "".join(line[1:].split())
        for line in patch.splitlines()
        if line.startswith(("+", "-"))  # GitHub's patch of a file has no `---`/`+++` header lines
    )


def own_diff(answer: Json) -> OwnDiff | None:
    """The own diff of a `compare/{base}...{head}` answer; None when GitHub had no answer."""
    if not isinstance(answer, dict):
        return None
    entries = answer.get("files") or []
    files = {str(entry["filename"]): normalised(entry) for entry in entries}
    lines = sum(int(entry.get("additions", 0)) + int(entry.get("deletions", 0)) for entry in entries)
    return OwnDiff(lines=lines, files=files, complete=len(entries) < COMPARE_FILES_MAX)


def interdiff(before: OwnDiff, after: OwnDiff) -> tuple[int, tuple[str, ...]]:
    """What changed between two own diffs: the changed lines (each line in one diff and not the other) and the files."""
    names = sorted(name for name in {*before.files, *after.files} if before.files.get(name) != after.files.get(name))
    lines = 0
    for name in names:
        old, new = Counter(before.files.get(name, ())), Counter(after.files.get(name, ()))
        lines += sum(((old - new) + (new - old)).values())
    return lines, tuple(names)


# --- the records ---


@dataclass
class Head:
    """One round of a pull request: a head named by a review, or the final head."""

    sha: str
    reviews: list[Review] = field(default_factory=list)
    tree: str | None = None
    own_lines: int | None = None
    patch_id: str | None = None
    contains_merge: bool | None = None
    interdiff_lines: int | None = None
    interdiff_files: tuple[str, ...] | None = None


@dataclass
class Pull:
    repo: str
    number: int
    created: datetime
    merged: datetime | None
    heads: list[Head]

    @property
    def key(self) -> str:
        return f"{self.repo}#{self.number}"

    @property
    def first_review(self) -> datetime | None:
        times = [review.at for head in self.heads for review in head.reviews]
        return min(times) if times else None


@dataclass(frozen=True)
class Attempt:
    """One failed attempt of a light check run on a pull request head, with its kind: stale, flake or real."""

    repo: str
    workflow: str
    head: str
    created: datetime
    kind: str


@dataclass(frozen=True)
class PushRun:
    """One completed push run of a check on the base branch."""

    repo: str
    workflow: str
    created: datetime
    conclusion: str


def collect_pull(gh: GitHub, repo: str, pr: Mapping[str, Any]) -> Pull:
    """The record of one pull request (module docstring)."""
    number = int(pr["number"])
    heads: dict[str, Head] = {}
    for comment in gh.pages(f"/repos/{repo}/issues/{number}/comments"):
        review = parse_review(comment.get("body"), parse_time(comment["created_at"]))
        if review is not None:
            heads.setdefault(review.head, Head(review.head)).reviews.append(review)
    final = str(pr["head"]["sha"])
    # the final head is the last round, also when an older head's review came later
    last = heads.pop(final, Head(final))
    ordered = [*sorted(heads.values(), key=lambda head: min(review.at for review in head.reviews)), last]
    base = str(pr["base"]["ref"])
    previous: tuple[Head, OwnDiff | None] | None = None
    for head in ordered:
        commit = gh.get(f"/repos/{repo}/git/commits/{head.sha}")
        head.tree = commit["tree"]["sha"] if isinstance(commit, dict) else None
        diff = own_diff(gh.get(f"/repos/{repo}/compare/{base}...{head.sha}"))
        if diff is not None:
            head.own_lines, head.patch_id = diff.lines, diff.patch_id
        if previous is not None:
            between = gh.get(f"/repos/{repo}/compare/{previous[0].sha}...{head.sha}")
            if isinstance(between, dict):
                head.contains_merge = any(len(c.get("parents", [])) > 1 for c in between.get("commits", []))
            if diff is not None and previous[1] is not None and diff.complete and previous[1].complete:
                head.interdiff_lines, head.interdiff_files = interdiff(previous[1], diff)
        previous = (head, diff)
    merged = pr.get("merged_at")
    return Pull(repo, number, parse_time(pr["created_at"]), parse_time(merged) if merged else None, ordered)


def list_pulls(gh: GitHub, repo: str, since: datetime, until: datetime) -> Iterator[Mapping[str, Any]]:
    """The pull requests created in [since, until), newest first."""
    for pr in gh.pages(f"/repos/{repo}/pulls", {"state": "all", "sort": "created", "direction": "desc"}):
        created = parse_time(pr["created_at"])
        if created < since:
            return
        if created < until:
            yield pr


def list_runs(gh: GitHub, repo: str, since: datetime, until: datetime) -> Iterator[Mapping[str, Any]]:
    """Every workflow run created in [since, until): a window GitHub counts more than `RUNS_MAX` runs for is halved
    until each part holds at most that many (GitHub lists no more of one query); a window of one second that still
    holds more stops the run (`TooManyRuns`), so no run is left out unnoticed."""
    path = f"/repos/{repo}/actions/runs"
    window = f"{iso(since)}..{iso(until - timedelta(seconds=1))}"
    first = gh.get(path, {"created": window, "per_page": PER_PAGE, "page": 1})
    total = int((first or {}).get("total_count", 0))
    if total > RUNS_MAX:
        half = timedelta(seconds=(until - since).total_seconds() // 2)
        if half < timedelta(seconds=1):
            raise TooManyRuns(f"{repo}: {total} runs created at {iso(since)}, more than GitHub lists")
        yield from list_runs(gh, repo, since, since + half)
        yield from list_runs(gh, repo, since + half, until)
        return
    yield from gh.pages(path, {"created": window}, key="workflow_runs")


def first_step_failure(jobs: Sequence[Mapping[str, Any]]) -> bool:
    """Whether a failed job failed in its first own step (after GitHub's `Set up job`) within `STALE_SECONDS`."""
    for job in jobs:
        if job.get("conclusion") != "failure":
            continue
        steps = [step for step in job.get("steps") or [] if step.get("name") != "Set up job"]
        if not steps or steps[0].get("conclusion") != "failure":
            continue
        began, ended = job.get("started_at"), job.get("completed_at")
        if began and ended and (parse_time(ended) - parse_time(began)).total_seconds() < STALE_SECONDS:
            return True
    return False


def run_attempts(gh: GitHub, repo: str, run: Mapping[str, Any]) -> list[tuple[str, datetime, list[Json]]]:
    """Every attempt of a run with its conclusion, its start (`run_started_at`; the run's creation when GitHub names
    none) and the jobs of each failed one."""
    found: list[tuple[str, datetime, list[Json]]] = []
    last = int(run.get("run_attempt") or 1)
    for number in range(1, last + 1):
        answer = run if number == last else gh.get(f"/repos/{repo}/actions/runs/{run['id']}/attempts/{number}")
        conclusion = str((answer or {}).get("conclusion"))
        started = parse_time((answer or {}).get("run_started_at") or run["created_at"])
        jobs: list[Json] = []
        if conclusion == "failure":
            jobs = list(gh.pages(f"/repos/{repo}/actions/runs/{run['id']}/attempts/{number}/jobs", key="jobs"))
        found.append((conclusion, started, jobs))
    return found


def collect_runs(
    gh: GitHub, repo: str, since: datetime, until: datetime, *, base: str, light: frozenset[str]
) -> tuple[list[Attempt], list[PushRun]]:
    """The failed attempts of light check runs on pull request heads, classified, and the push runs of the base. A
    dispatched run on the base or another long-lived branch (`LONG_LIVED`) checks no pull request head and is left
    out."""
    failed: list[tuple[str, str, datetime, bool]] = []
    green: dict[tuple[str, str], list[datetime]] = {}
    pushes: list[PushRun] = []
    for run in list_runs(gh, repo, since, until):
        name, event, branch = str(run.get("name")), run.get("event"), run.get("head_branch")
        if light and name not in light:
            continue
        if event == "push" and branch == base and run.get("status") == "completed":
            pushes.append(PushRun(repo, name, parse_time(run["created_at"]), str(run.get("conclusion"))))
            continue
        if event not in PR_EVENTS or branch == base or branch in LONG_LIVED:
            continue
        for conclusion, moment, jobs in run_attempts(gh, repo, run):
            if conclusion == "success":
                green.setdefault((name, str(run["head_sha"])), []).append(moment)
            elif conclusion == "failure":
                failed.append((name, str(run["head_sha"]), moment, first_step_failure(jobs)))
    attempts = [
        Attempt(repo, name, head, moment, classify(stale, moment, green.get((name, head), [])))
        for name, head, moment, stale in failed
    ]
    return attempts, pushes


def classify(stale: bool, moment: datetime, greens: Sequence[datetime]) -> str:
    """`stale` (first step, on purpose), `flake` (the same head turned green later in the same check) or `real`."""
    if stale:
        return "stale"
    return "flake" if any(green > moment for green in greens) else "real"


# --- platform exports ---


@dataclass
class Platform:
    """What a person exported from the platform (docs/pr-process-measurement.md); empty without `--platform`."""

    tasks: dict[str, str] = field(default_factory=dict)
    coordinator: set[str] = field(default_factory=set)
    operations: list[Mapping[str, Any]] = field(default_factory=list)
    audit: list[Mapping[str, Any]] = field(default_factory=list)
    present: bool = False


def row_time(row: Mapping[str, Any]) -> datetime | None:
    for name in ("at", "created_at", "created", "time"):
        value = row.get(name)
        if isinstance(value, str):
            return parse_time(value)
    return None


def row_details(row: Mapping[str, Any]) -> Mapping[str, Any]:
    for name in ("details", "detail", "data"):
        value = row.get(name)
        if isinstance(value, dict):
            return value
    return {}


def error_code(row: Mapping[str, Any]) -> str:
    error = row.get("error")
    code = row.get("error_code") or (error.get("code") if isinstance(error, dict) else error) or row.get("code")
    return str(code) if code else "none"


def load_platform(path: Path | None) -> Platform:
    if path is None:
        return Platform()
    data = json.loads(path.read_text(encoding="utf-8"))
    links = data.get("links")
    links = links.get("links", []) if isinstance(links, dict) else links or []
    found = Platform(present=True)
    for link in links:
        if link.get("repo") and link.get("number") is not None and link.get("task_id"):
            found.tasks[f"{str(link['repo']).lower()}#{int(link['number'])}"] = str(link["task_id"])
    for task, modes in (data.get("modes") or {}).items():
        if COORDINATOR in modes:
            found.coordinator.add(str(task))
    found.audit = [row for row in data.get("audit") or [] if isinstance(row, dict)]
    for row in found.audit:
        driver = row.get("action") == "task.mode_driver" and row_details(row).get("mode") == COORDINATOR
        if driver and row.get("task_id"):
            found.coordinator.add(str(row["task_id"]))
    found.operations = [row for row in data.get("operations") or [] if isinstance(row, dict)]
    return found


def mode_of(platform: Platform, key: str) -> str | None:
    """`mode` or `no_mode` for a pull request (`repo#number`); None when the platform names no task for it."""
    task = platform.tasks.get(key.lower())
    if task is None:
        return None
    return "mode" if task in platform.coordinator else "no_mode"


# --- the figures ---


def median(values: Sequence[float]) -> float | None:
    return round(statistics.median(values), 2) if values else None


def share(part: int, whole: int) -> float | None:
    return round(part / whole, 4) if whole else None


def lead_time(pulls: Sequence[Pull]) -> dict[str, Any]:
    """Creation to merge of the merged pull requests, and the part of it after the first A38 review comment."""
    merged = [pull for pull in pulls if pull.merged is not None]
    hours = [(cast(datetime, p.merged) - p.created).total_seconds() / 3600 for p in merged]
    after = 0.0
    for pull in merged:
        first = pull.first_review
        if first is not None and first < cast(datetime, pull.merged):
            after += (cast(datetime, pull.merged) - max(first, pull.created)).total_seconds() / 3600
    total = sum(hours)
    return {
        "merged": len(merged),
        "median_hours": median(hours),
        "after_first_review_share": round(after / total, 4) if total else None,
    }


def later_heads(pulls: Sequence[Pull]) -> list[Head]:
    return [head for pull in pulls for head in pull.heads[1:]]


def unchanged_own_diff(pulls: Sequence[Pull]) -> dict[str, Any]:
    """Later heads whose own diff did not change: the same tree, or the same patch-id against the merge base."""
    same_tree = same_patch = with_findings = 0
    for pull in pulls:
        for before, head in pairwise(pull.heads):
            tree = head.tree is not None and head.tree == before.tree
            patch = not tree and head.patch_id is not None and head.patch_id == before.patch_id
            same_tree += tree
            same_patch += patch
            if (tree or patch) and any(review.defects > 0 for review in head.reviews):
                with_findings += 1
    heads = len(later_heads(pulls))
    return {
        "later_heads": heads,
        "same_tree": same_tree,
        "same_patch_id": same_patch,
        "unchanged_share": share(same_tree + same_patch, heads),
        "unchanged_with_findings": with_findings,
    }


def base_merges(pulls: Sequence[Pull]) -> dict[str, Any]:
    known = [head for head in later_heads(pulls) if head.contains_merge is not None]
    merges = sum(1 for head in known if head.contains_merge)
    return {"later_heads_known": len(known), "with_base_merge": merges, "share": share(merges, len(known))}


def interdiffs(pulls: Sequence[Pull]) -> dict[str, Any]:
    """The interdiff of later rounds against their own diff, and where the blocking Review 2 findings of later heads
    lay: the files their text names, inside or outside the interdiff's files."""
    heads = [head for head in later_heads(pulls) if head.interdiff_lines is not None]
    inter = [float(cast(int, head.interdiff_lines)) for head in heads]
    own = [float(head.own_lines) for head in heads if head.own_lines is not None]
    named = outside = blocking = 0
    for head in heads:
        for review in head.reviews:
            if review.run == 2 and review.defects > 0:
                blocking += review.defects
                named += len(review.files)
                outside += sum(1 for name in review.files if name not in (head.interdiff_files or ()))
    middle, whole = median(inter), median(own)
    return {
        "later_heads": len(heads),
        "median_interdiff_lines": middle,
        "median_own_diff_lines": whole,
        "ratio_of_medians": round(middle / whole, 4) if middle is not None and whole else None,
        "review2_blocking_defects": blocking,
        "review2_named_files": named,
        "review2_named_files_outside_interdiff": outside,
    }


def light_failures(attempts: Sequence[Attempt]) -> dict[str, Any]:
    kinds = Counter(attempt.kind for attempt in attempts)
    total = len(attempts)
    return {
        "failed": total,
        **{kind: kinds[kind] for kind in ("stale", "flake", "real")},
        **{f"{kind}_share": share(kinds[kind], total) for kind in ("stale", "flake", "real")},
    }


def red_after_review1(pulls: Sequence[Pull], attempts: Sequence[Attempt]) -> dict[str, Any]:
    """Failed light check attempts on a head that started at or after its first clean Review 1 comment."""
    clean: dict[tuple[str, str], datetime] = {}
    for pull in pulls:
        for head in pull.heads:
            times = [review.at for review in head.reviews if review.run == 1 and review.defects == 0]
            if times:
                clean[(pull.repo, head.sha)] = min(times)
    rounds = [
        attempt
        for attempt in attempts
        if (attempt.repo, attempt.head) in clean and attempt.created >= clean[(attempt.repo, attempt.head)]
    ]
    return {"rounds": len(rounds), "real": sum(1 for attempt in rounds if attempt.kind == "real")}


def guard(pulls: Sequence[Pull]) -> dict[str, Any]:
    """Merged pull requests with a Review 2 on their final head, and those whose Review 2 there reported defects."""
    judged = defects = 0
    for pull in pulls:
        if pull.merged is None:
            continue
        final = [review for review in pull.heads[-1].reviews if review.run == 2]
        if final:
            judged += 1
            defects += any(review.defects > 0 for review in final)
    return {"merged_with_review2": judged, "review2_defects": defects, "rate": share(defects, judged)}


def merge_queue(pulls: Sequence[Pull], pushes: Sequence[PushRun]) -> dict[str, Any]:
    """Red push runs of the base, and the repairs: a green push run right after a red one of the same check. Only red
    (`RED`) and green runs count; a cancelled or skipped run (a newer run replaced it) is no result and is left out."""
    red = repairs = 0
    by_check: dict[tuple[str, str], list[PushRun]] = {}
    for run in pushes:
        if run.conclusion in RED or run.conclusion == "success":
            by_check.setdefault((run.repo, run.workflow), []).append(run)
    for runs in by_check.values():
        ordered = sorted(runs, key=lambda run: run.created)
        red += sum(1 for run in ordered if run.conclusion in RED)
        repairs += sum(1 for a, b in pairwise(ordered) if a.conclusion in RED and b.conclusion == "success")
    merged = sum(1 for pull in pulls if pull.merged is not None)
    return {
        "base_red_push_runs": red,
        "base_repairs": repairs,
        "merged": merged,
        "repair_share": share(repairs, merged),
    }


def merge_base_operations(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The platform's `github.merge_base` operations by state and error code."""
    picked = [row for row in rows if row.get("type") == "github.merge_base"]
    codes = Counter(f"{row.get('state')}:{error_code(row)}" for row in picked)
    return {"operations": len(picked), "by_state_and_code": dict(sorted(codes.items()))}


def audit_steps(rows: Sequence[Mapping[str, Any]], actions: Mapping[str, str]) -> dict[str, Any]:
    """The coordinator mode's steps (`task.mode_driver`), its reasons (a row with `reason`: the reason of `start`, of a
    wait without a job or of a job, written once per new reason in a row of its own after the row of the step or job,
    ADR-1417 section 2 and the addenda of 2026-12-21) and the records of each named hook, counted."""
    driver = [
        row_details(row)
        for row in rows
        if row.get("action") == "task.mode_driver" and row_details(row).get("mode") == COORDINATOR
    ]
    steps = Counter(str(found.get("step")) for found in driver if "reason" not in found)
    reasons = Counter(str(found["reason"]) for found in driver if "reason" in found)
    hooks = {name: sum(1 for row in rows if row.get("action") == action) for name, action in sorted(actions.items())}
    return {
        "mode_driver_steps": dict(sorted(steps.items())),
        "mode_driver_reasons": dict(sorted(reasons.items())),
        "hooks": hooks,
    }


# --- groups ---


@dataclass
class Data:
    pulls: list[Pull]
    attempts: list[Attempt]
    pushes: list[PushRun]
    platform: Platform
    by_mode: bool = False
    """A group of the mode split: the base branch's push runs belong to no task, so the merge queue is left out."""


Group = tuple[str, Callable[[datetime], bool], str | None]


def groups(cut: datetime, split: bool) -> list[Group]:
    """The groups of every figure: all, before and after the cut, and with and without the mode."""
    always: Callable[[datetime], bool] = lambda moment: True  # noqa: E731
    found: list[Group] = [
        ("all", always, None),
        ("before", lambda moment: moment < cut, None),
        ("after", lambda moment: moment >= cut, None),
    ]
    if split:
        found += [
            ("mode", always, "mode"),
            ("no_mode", always, "no_mode"),
            ("after_mode", lambda moment: moment >= cut, "mode"),
            ("after_no_mode", lambda moment: moment >= cut, "no_mode"),
        ]
    return found


def subset(data: Data, group: Group) -> Data:
    """The data of one group: pull requests by creation, runs and operations by their time, each with the mode of the
    pull request or task it belongs to."""
    _, when, mode = group
    heads = {(pull.repo, head.sha): pull.key for pull in data.pulls for head in pull.heads}

    def fits(moment: datetime | None, key: str | None) -> bool:
        if moment is None or not when(moment):
            return False
        return mode is None or (key is not None and mode_of(data.platform, key) == mode)

    def fits_row(row: Mapping[str, Any]) -> bool:
        moment = row_time(row)
        if moment is None or not when(moment):
            return False
        task = row.get("task_id")
        if mode is None:
            return True
        return bool(task) and ("mode" if str(task) in data.platform.coordinator else "no_mode") == mode

    return Data(
        pulls=[pull for pull in data.pulls if fits(pull.created, pull.key)],
        attempts=[a for a in data.attempts if fits(a.created, heads.get((a.repo, a.head)))],
        pushes=[run for run in data.pushes if when(run.created)],
        by_mode=mode is not None,
        platform=Platform(
            tasks=data.platform.tasks,
            coordinator=data.platform.coordinator,
            operations=[row for row in data.platform.operations if fits_row(row)],
            audit=[row for row in data.platform.audit if fits_row(row)],
            present=data.platform.present,
        ),
    )


def figures(data: Data, hooks: Mapping[str, str]) -> dict[str, Any]:
    found: dict[str, Any] = {
        "lead_time": lead_time(data.pulls),
        "light_failures": light_failures(data.attempts),
        "unchanged_own_diff": unchanged_own_diff(data.pulls),
        "base_merges": base_merges(data.pulls),
        "interdiff": interdiffs(data.pulls),
        "red_after_review1": red_after_review1(data.pulls, data.attempts),
        "guard_review2_final_head": guard(data.pulls),
    }
    if not data.by_mode:
        found["merge_queue"] = merge_queue(data.pulls, data.pushes)
    if data.platform.present:
        found["merge_base_operations"] = merge_base_operations(data.platform.operations)
        found["coordinator_records"] = audit_steps(data.platform.audit, hooks)
    return found


def measure(data: Data, cut: datetime, hooks: Mapping[str, str]) -> dict[str, Any]:
    split = data.platform.present and bool(data.platform.tasks)
    return {group[0]: figures(subset(data, group), hooks) for group in groups(cut, split)}


def table(result: Mapping[str, Mapping[str, Any]]) -> str:
    """One line per figure value, one column per group."""
    names = list(result)
    rows: list[list[str]] = [["figure", *names]]
    first = result[names[0]]
    for figure, values in first.items():
        for metric, value in values.items():
            if isinstance(value, dict):
                continue
            cells = (str(result[name].get(figure, {}).get(metric, "-")) for name in names)
            rows.append([f"{figure}.{metric}", *cells])
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    lines = ("  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip() for row in rows)
    return "\n".join(lines)


# --- the command ---


def hook_actions(values: Sequence[str]) -> dict[str, str]:
    """`NAME=ACTION` pairs: the audit action a later record of the mode is kept under (a hook until it exists)."""
    found: dict[str, str] = {}
    for value in values:
        name, sep, action = value.partition("=")
        if not sep or not name or not action:
            raise SystemExit(f"--hook-action needs NAME=ACTION, not {value!r}")
        found[name] = action
    return found


def arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--since", required=True, help="start of the period (ISO date or time, UTC)")
    parser.add_argument("--until", required=True, help="end of the period, exclusive")
    parser.add_argument("--cut", help="the cut date of before/after (default: the middle of the period)")
    parser.add_argument("--repo", action="append", help="owner/name, repeatable (default: DFXswiss/agent and app)")
    parser.add_argument("--base", default="develop", help="the base branch of the push runs (default develop)")
    parser.add_argument("--light-workflow", action="append", default=[], help="only these workflow names, repeatable")
    parser.add_argument("--platform", type=Path, help="the platform export (docs/pr-process-measurement.md)")
    parser.add_argument("--hook-action", action="append", default=[], help="NAME=ACTION of a later record")
    cache = Path.home() / ".cache" / "measure-pr-process"
    parser.add_argument("--cache", type=Path, default=cache, help="the response cache (default ~/.cache/...)")
    parser.add_argument("--max-pulls", type=int, help="at most this many pull requests per repository (a sample)")
    parser.add_argument("--no-runs", action="store_true", help="skip the Actions runs (fewer requests)")
    parser.add_argument("--out", type=Path, help="write the JSON here instead of standard output")
    return parser.parse_args(argv)


Collected = tuple[list[Pull], list[Attempt], list[PushRun]]


def collect(gh: GitHub, args: argparse.Namespace, since: datetime, until: datetime) -> Collected:
    pulls: list[Pull] = []
    attempts: list[Attempt] = []
    pushes: list[PushRun] = []
    for repo in args.repo or DEFAULT_REPOS:
        for count, pr in enumerate(list_pulls(gh, repo, since, until)):
            if args.max_pulls is not None and count >= args.max_pulls:
                break
            pulls.append(collect_pull(gh, repo, pr))
        if not args.no_runs:
            found, base = collect_runs(gh, repo, since, until, base=args.base, light=frozenset(args.light_workflow))
            attempts += found
            pushes += base
    return pulls, attempts, pushes


def main(argv: Sequence[str] | None = None, gh: GitHub | None = None) -> int:
    args = arguments(argv)
    since, until = parse_time(args.since), parse_time(args.until)
    cut = parse_time(args.cut) if args.cut else since + (until - since) / 2
    hooks = hook_actions(args.hook_action)
    platform = load_platform(args.platform)
    gh = gh or GitHub(args.cache, token=os.environ.get("GITHUB_TOKEN") or None)
    try:
        pulls, attempts, pushes = collect(gh, args, since, until)
    except RateLimited as error:
        print(f"stopped: {error}; start again with the same arguments to resume from {args.cache}", file=sys.stderr)
        return 2
    except TooManyRuns as error:
        print(f"stopped: {error}; measure without the runs (--no-runs)", file=sys.stderr)
        return 2
    result = measure(Data(pulls, attempts, pushes, platform), cut, hooks)
    document = {
        "period": {"since": iso(since), "until": iso(until), "cut": iso(cut)},
        "repos": list(args.repo or DEFAULT_REPOS),
        "pull_requests": len(pulls),
        "github_requests": gh.calls,
        "split": SPLIT_SOURCE if "mode" in result else None,
        "groups": result,
    }
    text = json.dumps(document, indent=2, sort_keys=True)
    if args.out is not None:
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    print(table(result), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
