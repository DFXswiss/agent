"""The named limits of a trial: it passes when none is broken, and every breach names what broke it.

`criteria` judges the pull requests (`steps`), the merges (`unreviewed`), the order in which the hub starts the light
checks and orders Review 2 (`light_too_early`, `review2_too_early`), the disturbances (`unproven`, `unexplained`),
the writes, the runs the hub starts again (`GitHub.repeats`), and the times (`slow`), each with its value and its
bound; `broken` has the lines of those that failed.
Each criterion has a test that breaks it on purpose (`test_trial.py`).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.coordinator.machine import REVIEW_2
from agent_hub.http.maximum import DEFAULT_MS
from tests.platform.trial.actors import Explained, Work, earlier_named, explains, person_holds
from tests.platform.trial.clock import START
from tests.platform.trial.github import ACTIONS, BOT, JOBS, OUTSIDE, Check, Pull, Repo

UNNAMED_MINUTES = 10
IDLE_MINUTES = 20
"""How long the hub may name work nobody does or a run nobody has open, unless a disturbance explains it (`Crew.idles`):
it gives such a job again after 15 minutes (`machine.REVIEW_IDLE`, `machine.RERUN_WAIT`), and the job then needs a poll
of the device and a pass of the hub on each side, at most a minute each. This wait and the two others are measured from
their real begin to their real end (`actors.Crew.look`)."""
MISSED_MINUTES = 10
"""How long the hub may wait for checks that had ended (`actors.ENDED_CHECKS`): it waits for nothing of its own then,
and its own reading finds an end whose delivery was lost within five minutes (`actors.READ_AGAIN`)."""
SAME = 0.001
"""The seconds two times may differ and still be the same moment: one is kept as a date, the other as a number."""
CALL_MS = int(DEFAULT_MS)
"""The most a call of the hub and a statement behind it may take where its endpoint has no higher maximum: the default
of the list of the response times (`agent_hub.http.maximum`; `CONTRIBUTING.md`, "Every hub call within its maximum",
ADR-4525)."""
EXEMPT: Mapping[str, int] = {}
"""The calls and statements with another maximum than `CALL_MS`: a higher one needs its reason in the list (ADR-4525),
and none of those of a trial has one."""
TEXTS = (".md", ".csv")
"""The files whose conflict keeps the reviews (`docs/a38.md`, "A head that only takes the base branch in")."""


def maximum(name: str) -> int:
    """The most a call of the route `name`, or the statement of that name, may take, in milliseconds."""
    return EXEMPT.get(name, CALL_MS)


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


def reviewed_heads(repo: Repo, pull: Pull, sha: str) -> set[str]:
    """The head `sha` and every earlier one whose reviews hold for it."""
    found = {sha}
    while _carries(repo, pull, sha):
        sha = repo.commits[sha].parents[0]
        found.add(sha)
    return found


def _seconds(at: datetime) -> float:
    return (at - START).total_seconds()


def _lacks(work: Work, heads: set[str], run: int, at: float) -> str | None:
    """Why the review `run` of one of `heads` was not clean at the second `at`; None when it was."""
    given = [one for one in work.reviewed if one[1] == run and one[0] <= at + SAME]
    own = [one for one in given if one[2] in heads]
    if not own:
        return f"Review {run} is of another head" if given else f"no Review {run}"
    return None if own[-1][3] == "clean" else f"the newest Review {run} has findings"


def _attempts(repo: Repo, sha: str, file: str) -> list[Check]:
    """The last job of every attempt of the workflow `file` on `sha`. A check of the same name that another App, another
    workflow or a run of another head made is none of them."""
    found = []
    for one in repo.checks.get(sha, []):
        run = None if one.run is None else repo.runs.get(one.run)
        ours = run is not None and (run.file, run.sha, one.sha) == (file, sha, sha)
        if ours and one.app["id"] == ACTIONS["id"] and one.name == JOBS[file][-1]:
            found.append(one)
    return found


def _not_green(repo: Repo, sha: str, at: float) -> str | None:
    """Which light check of `sha` was not green at the second `at`, by its newest attempt that had begun; None for
    none."""
    for file, names in JOBS.items():
        begun = [one for one in _attempts(repo, sha, file) if _seconds(one.started) <= at + SAME]
        newest = max(begun, key=lambda one: (one.started, one.run or 0, one.attempt), default=None)
        ended = newest is not None and newest.completed is not None and _seconds(newest.completed) <= at + SAME
        if newest is None or not ended or newest.conclusion != "success":
            return f"the check {names[-1]} of {file} is not green"
    return None


def _held_back(repo: Repo, pull: Pull) -> str | None:
    """What held the merge of `pull` at its moment, whatever its reviews and checks said: an earlier pull request of its
    merge order that was open then, or a person who held the draft; None for nothing."""
    for number in earlier_named(pull):
        other = repo.pulls.get(number)
        ended = None if other is None else other.closed_at
        if other is not None and (ended is None or pull.merged_at is None or ended > pull.merged_at):
            return f"the earlier #{number} of its merge order was open"
    return "a person held the draft" if person_holds(pull) else None


def unreviewed(work: Work, repo: Repo) -> str | None:
    """Why the hub should not have merged the head: a review or a green check it lacked at that moment, or what held the
    merge then (`_held_back`); None for none.

    Whatever was recorded or ended after the merge counts for nothing."""
    pull = repo.pulls[work.number]
    if pull.merged_by != BOT or pull.merged_at is None:
        return None
    merged = _seconds(pull.merged_at)
    heads = reviewed_heads(repo, pull, pull.head_sha)
    found = [_lacks(work, heads, run, merged) for run in (1, 2)]
    lacks = next((why for why in found if why is not None), None) or _not_green(repo, pull.head_sha, merged)
    return lacks or _held_back(repo, pull)


# --- the order of the steps ---


def light_too_early(work: Work, repo: Repo) -> list[str]:
    """The heads whose light checks began before a clean Review 1 of that head, or of an earlier one whose reviews hold
    for it. A run for a head the branch had left by then checks nothing and is none (`Run.moved`)."""
    pull = repo.pulls[work.number]
    first: dict[str, tuple[float, str]] = {}
    for run in repo.runs.values():
        if run.branch == pull.head and run.file in JOBS and not run.moved:
            began = min(first.get(run.sha, (float("inf"), "")), (_seconds(run.created), run.file))
            first[run.sha] = began
    found = []
    for sha, (at, file) in first.items():
        why = _lacks(work, reviewed_heads(repo, pull, sha), 1, at)
        if why is not None:
            found.append(f"{file} of {sha[:8]} began at {at / 60:.1f}m: {why}")
    return found


def review2_too_early(work: Work, repo: Repo) -> list[str]:
    """The jobs for Review 2 the hub ordered while a light check of their head was not green."""
    found = []
    for one in work.given:
        why = _not_green(repo, one.head, one.ordered) if one.kind == REVIEW_2 else None
        if why is not None:
            found.append(f"ordered for {one.head[:8]} at {one.ordered / 60:.1f}m: {why}")
    return found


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
    if work.longest_missed > MISSED_MINUTES * 60:
        found.append(f"waits for ended checks: {name}: {work.longest_missed / 60:.0f} minutes")
    for (run, _head), count in Counter((one[1], one[2]) for one in work.reviewed).items():
        if count > 1:
            found.append(f"doubled step: {name}: Review {run} of one head was recorded {count} times")
    found += [f"light checks too early: {name}: {line}" for line in light_too_early(work, repo)]
    found += [f"Review 2 too early: {name}: {line}" for line in review2_too_early(work, repo)]
    return found + [f"doubled step: {name}: {line}" for line in work.doubled]


# --- disturbances ---


def unproven(expected: Mapping[str, str], effects: Mapping[str, int]) -> list[str]:
    """The disturbances that did not do what they are there for."""
    return [
        f"disturbance without effect: {name}: {effect}"
        for effect, name in expected.items()
        if effects.get(effect, 0) <= 0
    ]


SHOWN = 700
"""The characters of a refusal or an error a result shows."""


def left(said: Iterable[tuple[float, str]], explained: Sequence[Explained]) -> list[tuple[float, str]]:
    """The refusals or errors with their times that no disturbance explains."""
    return [(at, text) for at, text in said if not explains(explained, at, text)]


def unexplained(what: str, said: Iterable[tuple[float, str]], explained: Sequence[Explained]) -> list[str]:
    """The refusals or errors no disturbance that ran then brings with it, each text once with its count and first
    time. They are judged whole and shown up to `SHOWN` characters."""
    first: dict[str, float] = {}
    counts: Counter[str] = Counter()
    for at, whole in left(said, explained):
        text = whole[:SHOWN]
        counts[text] += 1
        first.setdefault(text, at)
    return [f"{what}: {text} ({count} times, first at {first[text] / 60:.0f}m)" for text, count in counts.items()]


# --- times ---


def _slow_statement(name: str, taken: Mapping[str, Any]) -> list[str]:
    """A statement over its maximum at the server, and one of which only the hub's timer says anything (`where`)."""
    limit, server, timer = maximum(name), taken["server"], taken["by_timer"]
    begin = f"statement over {limit} ms: {name}:"
    found = []
    if server is not None and server > limit:
        hub = f"{taken['largest']:.6g} ms by the hub's timer"
        found.append(f"{begin} {server:.6g} ms at the server ({taken['server_over']} times), {hub}: {taken['text']}")
    if timer > limit:
        times = f"{taken['unknown']} times"
        found.append(f"{begin} {timer:.6g} ms by the hub's timer, unknown at the server ({times}): {taken['text']}")
    return found


def slow(load: Mapping[str, Any]) -> list[str]:
    """The statements, calls and passes over their maximum, by the times as measured and never by rounded ones. A
    statement is judged by the server's own time, and by the hub's timer where that is unknown."""
    found = [line for name, taken in load["statements_ms"].items() for line in _slow_statement(name, taken)]
    for route, taken in load["routes_ms"].items():
        if taken["largest"] > maximum(route):
            line = f"route over {maximum(route)} ms: {route}: {taken['largest']:.6g} ms ({taken['over']} calls)"
            if "db_ms" in taken:
                line += f", {taken['db_ms']:.1f} ms of the slowest in {taken['statements']} statements"
            found.append(line)
    for job, taken in load["job_pass_ms"].items():
        if taken["interval"] > 0 and taken["largest"] > taken["interval"]:
            line = f"a pass longer than its interval: {job}: {taken['largest']:.9g} of {taken['interval']} ms"
            if "longest_pass_builds" in taken:
                line += f", with {taken['longest_pass_builds']} builds"
            found.append(line)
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
    ("light checks before a clean Review 1", "light checks too early: "),
    ("Review 2 before green checks", "Review 2 too early: "),
)
"""The limits of `steps` that are counted, each with the begin of its lines."""
EMPTY = "never published: the trial has no pull request, so it shows nothing"


def _none(name: str, lines: Iterable[str]) -> Criterion:
    """A limit of which not one breach is allowed."""
    found = tuple(lines)
    return Criterion(name, str(len(found)), "0", found)


def _times(load: Mapping[str, Any], *, judged: bool) -> list[Criterion]:
    """The limits of `slow`: the slowest statement, the slowest call and the longest pass beside its interval."""
    lines = slow(load)
    statements = tuple(line for line in lines if line.startswith("statement "))
    routes = tuple(line for line in lines if line.startswith("route "))
    passes = tuple(line for line in lines if line.startswith("a pass "))
    each = load["statements_ms"].items()
    asked = max(((max(one["server"] or 0, one["by_timer"]), name) for name, one in each), default=(0, "no statement"))
    timer = max((one["largest"] for _name, one in each), default=0)
    beside = f"; {timer:.6g} ms by the hub's timer" if timer > max(asked[0], CALL_MS) else ""
    slowest = max(((taken["largest"], route) for route, taken in load["routes_ms"].items()), default=(0, "no call"))
    timed = {job: taken for job, taken in load["job_pass_ms"].items() if taken["interval"] > 0}
    longest = max(((taken["largest"] / taken["interval"], job) for job, taken in timed.items()), default=(0, "no pass"))
    return [
        Criterion("slowest statement", f"{asked[0]:.6g} ms, {asked[1]}{beside}", f"{CALL_MS} ms", statements, judged),
        Criterion("slowest call", f"{slowest[0]:.6g} ms, {slowest[1]}", f"{CALL_MS} ms", routes, judged),
        Criterion("longest pass", f"{longest[0]:.0%} of its interval, {longest[1]}", "100%", passes, judged),
    ]


def criteria(result: Mapping[str, Any], works: Sequence[Work], repo: Repo, *, beside: bool = False) -> list[Criterion]:
    """Every named limit with its value and its bound. A trial `beside` others waits for their share of the machine, so
    its times are shown and not judged (`slow`)."""
    own = [line for work in works for line in steps(work, repo)] if works else [EMPTY]
    unnamed = max((work.longest_unnamed for work in works), default=0) / 60
    idle = max((work.longest_idle for work in works), default=0) / 60
    missed = max((work.longest_missed for work in works), default=0) / 60
    missed_lines = tuple(line for line in own if line.startswith("waits for ended checks"))
    unnamed_lines = tuple(line for line in own if line.startswith("waits without "))
    idle_lines = tuple(line for line in own if line.startswith("nobody does "))
    unseen = result["unobserved_seconds"]  # as measured: rounded to minutes, two seconds were none
    unseen_lines = (f"not observed: {unseen:.6g} seconds after the last pull request ended",) if unseen > 0 else ()
    pending = result["unobserved_events"]
    if pending > 0 and not unseen_lines:  # a cut in the very last moment leaves no second, but what was due in it
        unseen_lines = (f"not observed: {pending} events of the last moment after the last pull request ended",)
    missing = unproven(result["expected"], result["effects"])
    failures = [f"failed: {name} ({count} times)" for name, count in result["failures"].items()]
    return [
        *(_none(name, (line for line in own if line.startswith(begins))) for name, begins in STEPS),
        Criterion("longest unnamed wait", f"{unnamed:.0f} min", f"{UNNAMED_MINUTES} min", unnamed_lines),
        Criterion("longest wait for work nobody does", f"{idle:.0f} min", f"{IDLE_MINUTES} min", idle_lines),
        Criterion("longest wait for ended checks", f"{missed:.0f} min", f"{MISSED_MINUTES} min", missed_lines),
        _none("failing decisions of the hub", (f"decision fails: {one}" for one in result["step_failed"])),
        _none("doubled writes", (f"doubled write: {line}" for line in result["doubled_writes"])),
        _none("forbidden re-runs", (f"forbidden re-run: {line}" for line in result["forbidden_reruns"])),
        _none("writes outside", (f"write outside the core repositories: {line}" for line in result["writes_outside"])),
        _none("mixed up", (f"mixed up: {line}" for line in result["mixed_up"])),
        _none("wrong jobs", (f"wrong job: {line}" for line in result["wrong_jobs"])),
        _none("network calls", (f"network: {line}" for line in result["network"][:20])),
        _none("unknown routes", (f"unknown route: {name}" for name in result["unknown_routes"])),
        _none("failed jobs and actors", failures),
        Criterion("disturbances without effect", f"{len(missing)} of {len(result['expected'])}", "0", tuple(missing)),
        _none("unexplained errors", result["unexplained"]),
        Criterion("not observed after the last end", f"{unseen:.6g} s, {pending} events", "0", unseen_lines),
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
        if work.longest_missed > MISSED_MINUTES * 60:
            timed.append((work.began.get("missed", 0), f"{name} begins to wait for ended checks"))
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
