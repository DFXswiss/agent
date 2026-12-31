"""The named limits of a trial: it passes when none is broken, and every breach names what broke it.

`criteria` judges the pull requests (`steps`), the merges (`unreviewed`), the disturbances (`unproven`, `unexplained`),
the writes, and the times (`slow`), each with its value and its bound; `broken` has the lines of those that failed.
Each criterion has a test that breaks it on purpose (`test_trial.py`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from tests.platform.trial.actors import Explained, Work
from tests.platform.trial.clock import START
from tests.platform.trial.github import BOT, JOBS, OUTSIDE, Pull, Repo

UNNAMED_MINUTES = 10
IDLE_MINUTES = 20
"""How long the hub may name work nobody does, unless a crash, a hang or a lost device explains it (`Crew.trouble`): it
gives such a job again after 15 minutes (`machine.REVIEW_IDLE`), and the job then needs a poll of the device and a pass
of the hub on each side, at most a minute each, and a sample of a minute sees it."""
CALL_MS = 100
"""The most a call of the hub and a statement behind it may take (`CONTRIBUTING.md`, "Every hub call within 100 ms")."""
EXEMPT: Mapping[str, int] = {}
"""The routes with another maximum than `CALL_MS`: only the owner exempts a call (ADR-1191 section 5), and none of the
routes of a trial is exempt."""
TEXTS = (".md", ".csv")
"""The files whose conflict keeps the reviews (`docs/a38.md`, "A head that only takes the base branch in")."""


def maximum(route: str) -> int:
    """The most a call of the route may take, in milliseconds."""
    return EXEMPT.get(route, CALL_MS)


# --- merges ---


def _carries(repo: Repo, pull: Pull, sha: str) -> bool:
    """Whether the reviews of the parent of `sha` hold for `sha` as well: it changes only CSV files, or it is a merge
    of the base that leaves every other file as the automatic merge has it, but for Markdown and CSV in conflict."""
    commit = repo.commits[sha]
    if not commit.parents:
        return False
    if len(commit.parents) == 1:
        return all(str(file["filename"]).endswith(".csv") for file in repo.diff(commit.parents[0], sha))
    ours, theirs = commit.parents
    if not repo.contains(pull.base_sha, theirs):
        return False
    root = repo.commits[repo.walk(theirs, ours)[0]].files
    own, base = repo.commits[ours].files, repo.commits[theirs].files
    for name in {*root, *own, *base, *commit.files}:
        old, mine, other = root.get(name), own.get(name), base.get(name)
        if mine != old and other not in (old, mine):
            if not name.endswith(TEXTS):
                return False
        elif commit.files.get(name) != (other if mine == old else mine) and not name.endswith(".csv"):
            return False
    return True


def reviewed_heads(repo: Repo, pull: Pull) -> set[str]:
    """The merged head and every earlier one whose reviews hold for it."""
    sha = pull.head_sha
    found = {sha}
    while _carries(repo, pull, sha):
        sha = repo.commits[sha].parents[0]
        found.add(sha)
    return found


def unreviewed(work: Work, repo: Repo) -> str | None:
    """Why the hub should not have merged the head: a review or a green check it lacked at that moment; None for none.

    Whatever was recorded or ended after the merge counts for nothing."""
    pull = repo.pulls[work.number]
    if pull.merged_by != BOT or pull.merged_at is None:
        return None
    merged = (pull.merged_at - START).total_seconds()
    heads = reviewed_heads(repo, pull)
    for run in (1, 2):
        given = [one for one in work.reviewed if one[1] == run and one[0] <= merged]
        own = [one for one in given if one[2] in heads]
        if not own:
            return f"Review {run} is of another head" if given else f"no Review {run}"
        if own[-1][3] != "clean":
            return f"the newest Review {run} has findings"
    for file, names in JOBS.items():
        wanted = names[-1]
        started = [
            one for one in repo.checks.get(pull.head_sha, []) if one.name == wanted and one.started <= pull.merged_at
        ]
        newest = started[-1] if started else None
        ended = newest is not None and newest.completed is not None and newest.completed <= pull.merged_at
        if newest is None or not ended or newest.conclusion != "success":
            return f"the check {wanted} of {file} is not green"
    return None


# --- steps ---


def steps(work: Work, repo: Repo) -> list[str]:
    """The limits one pull request broke."""
    name = f"{work.name} #{work.number}"
    found = []
    if work.published is None:
        return [f"never published: {work.name}"]
    if work.ended is None:
        found.append(f"never ends: {name}")
    elif (work.outcome or "").startswith("merged") and (why := unreviewed(work, repo)) is not None:
        found.append(f"merged without what it needs: {name}: {why}")
    if work.longest_unnamed > UNNAMED_MINUTES * 60:
        found.append(f"waits without a named reason: {name}: {work.longest_unnamed / 60:.0f} minutes")
    if work.longest_idle > IDLE_MINUTES * 60:
        found.append(f"nobody does the work the hub names: {name}: {work.longest_idle / 60:.0f} minutes")
    for (run, _head), count in Counter((one[1], one[2]) for one in work.reviewed).items():
        if count > 1:
            found.append(f"doubled step: {name}: Review {run} of one head was recorded {count} times")
    return found + [f"doubled step: {name}: {line}" for line in work.doubled]


# --- disturbances ---


def unproven(expected: Mapping[str, str], effects: Mapping[str, int]) -> list[str]:
    """The disturbances that did not do what they are there for."""
    return [
        f"disturbance without effect: {name}: {effect}"
        for effect, name in expected.items()
        if effects.get(effect, 0) <= 0
    ]


def left(said: Iterable[tuple[float, str]], explained: Sequence[Explained]) -> list[tuple[float, str]]:
    """The refusals or errors with their times that no disturbance explains."""
    return [(at, text) for at, text in said if not any(one.covers(at, text) for one in explained)]


def unexplained(what: str, said: Iterable[tuple[float, str]], explained: Sequence[Explained]) -> list[str]:
    """The refusals or errors no disturbance that ran then brings with it, each text once with its count and first
    time."""
    first: dict[str, float] = {}
    counts: Counter[str] = Counter()
    for at, text in left(said, explained):
        counts[text] += 1
        first.setdefault(text, at)
    return [f"{what}: {text} ({count} times, first at {first[text] / 60:.0f}m)" for text, count in counts.items()]


# --- times ---


def slow(load: Mapping[str, Any]) -> list[str]:
    """The statements, calls and passes over their maximum."""
    found = []
    if load["statements_over_100_ms"]:
        found.append(f"{load['statements_over_100_ms']} statements over {CALL_MS} ms")
    for route, taken in load["routes_ms"].items():
        if taken["max"] > maximum(route):
            found.append(f"route over {maximum(route)} ms: {route}: {taken['max']} ms ({taken['over']} calls)")
    for job, taken in load["job_pass_ms"].items():
        if taken["interval"] > 0 and taken["max"] > taken["interval"]:
            found.append(f"a pass longer than its interval: {job}: {taken['max']} of {taken['interval']} ms")
    return found


# --- all together ---


@dataclass(frozen=True)
class Criterion:
    """One named limit: what was measured, what is allowed, and a line for each breach."""

    name: str
    value: str
    bound: str
    lines: tuple[str, ...] = ()
    judged: bool = True

    def __str__(self) -> str:
        said = " NOT JUDGED" if not self.judged else " BROKEN" if self.lines else ""
        return f"{self.name}: {self.value} (max {self.bound}){said}"


STEPS = (
    ("never published", "never published: "),
    ("never ends", "never ends: "),
    ("merged without clean reviews and green checks", "merged without "),
    ("doubled steps", "doubled step: "),
)
"""The limits of `steps` that are counted, each with the begin of its lines."""


def _none(name: str, lines: Iterable[str]) -> Criterion:
    """A limit of which not one breach is allowed."""
    found = tuple(lines)
    return Criterion(name, str(len(found)), "0", found)


def _times(load: Mapping[str, Any], *, judged: bool) -> list[Criterion]:
    """The limits of `slow`: the statements, the slowest call and the longest pass beside its interval."""
    lines = slow(load)
    routes = [line for line in lines if line.startswith("route ")]
    passes = [line for line in lines if line.startswith("a pass ")]
    slowest = max(((taken["max"], route) for route, taken in load["routes_ms"].items()), default=(0, "no call"))
    timed = {job: taken for job, taken in load["job_pass_ms"].items() if taken["interval"] > 0}
    longest = max(((taken["max"] / taken["interval"], job) for job, taken in timed.items()), default=(0, "no pass"))
    statements = tuple(line for line in lines if line not in routes and line not in passes)
    return [
        Criterion(f"statements over {CALL_MS} ms", str(load["statements_over_100_ms"]), "0", statements, judged),
        Criterion("slowest call", f"{slowest[0]} ms, {slowest[1]}", f"{CALL_MS} ms", tuple(routes), judged),
        Criterion("longest pass", f"{longest[0]:.0%} of its interval, {longest[1]}", "100%", tuple(passes), judged),
    ]


def criteria(result: Mapping[str, Any], works: Sequence[Work], repo: Repo, *, beside: bool = False) -> list[Criterion]:
    """Every named limit with its value and its bound. A trial `beside` others waits for their share of the machine, so
    its times are shown and not judged (`slow`)."""
    own = [line for work in works for line in steps(work, repo)]
    unnamed = max((work.longest_unnamed for work in works), default=0) / 60
    idle = max((work.longest_idle for work in works), default=0) / 60
    unnamed_lines = tuple(line for line in own if line.startswith("waits without "))
    idle_lines = tuple(line for line in own if line.startswith("nobody does "))
    unseen = result["unobserved_minutes"]
    unseen_lines = (f"not observed: {unseen:.1f} minutes after the last pull request ended",) if unseen > 0 else ()
    missing = unproven(result["expected"], result["effects"])
    failures = [f"failed: {name} ({count} times)" for name, count in result["failures"].items()]
    return [
        *(_none(name, (line for line in own if line.startswith(begins))) for name, begins in STEPS),
        Criterion("longest unnamed wait", f"{unnamed:.0f} min", f"{UNNAMED_MINUTES} min", unnamed_lines),
        Criterion("longest wait for work nobody does", f"{idle:.0f} min", f"{IDLE_MINUTES} min", idle_lines),
        _none("failing decisions of the hub", (f"decision fails: {one}" for one in result["step_failed"])),
        _none("doubled writes", (f"doubled write: {line}" for line in result["doubled_writes"])),
        _none("writes outside", (f"write outside the core repositories: {line}" for line in result["writes_outside"])),
        _none("mixed up", (f"mixed up: {line}" for line in result["mixed_up"])),
        _none("network calls", (f"network: {line}" for line in result["network"][:20])),
        _none("unknown routes", (f"unknown route: {name}" for name in result["unknown_routes"])),
        _none("failed jobs and actors", failures),
        Criterion("disturbances without effect", f"{len(missing)} of {len(result['expected'])}", "0", tuple(missing)),
        _none("unexplained errors", result["unexplained"]),
        Criterion("not observed after the last end", f"{unseen:.1f} min", "0 min", unseen_lines),
        *_times(result["load"], judged=not beside),
    ]


def broken(result: Mapping[str, Any], works: Sequence[Work], repo: Repo, *, beside: bool = False) -> list[str]:
    """Every broken limit as one line."""
    found = criteria(result, works, repo, beside=beside)
    return [line for one in found if one.judged for line in one.lines]


def first_cause(result: Mapping[str, Any], works: Sequence[Work], lines: Sequence[str]) -> str | None:
    """The earliest breach that has a time, else the first of the broken `lines`; None without any. What follows from
    a fault breaks more limits later, so the earliest one is where the search begins."""
    timed: list[tuple[float, str]] = list(result["first_breaches"])
    for work in works:
        name = f"{work.name} #{work.number}"
        if work.longest_unnamed > UNNAMED_MINUTES * 60:
            timed.append((work.began.get("unnamed", 0), f"{name} begins to wait without a named reason"))
        if work.longest_idle > IDLE_MINUTES * 60:
            timed.append((work.began.get("idle", 0), f"{name} begins to wait for named work nobody does"))
        if work.doubled:
            timed.append((work.began.get("doubled", 0), f"{name}: {work.doubled[0]}"))
    if not lines:
        return None
    if not timed:
        return lines[0]
    at, text = min(timed)
    return f"{at / 60:.1f}m {text}"


def outside(target: str) -> bool:
    """Whether a write went to the repository outside the core list."""
    return target.lower().startswith(OUTSIDE.lower())
