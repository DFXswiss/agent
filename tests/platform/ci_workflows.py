"""What starts each workflow of the repository by itself, against the workflow files (.github/workflows/*.yml, *.yaml).

The CI workflow table (docs/ci-workflows.md, made by scripts/ci_workflow_table.py) shows a time where a workflow starts
by itself. This module records those starts, and its test holds the filled cells of the table against them
(columns_of). WORKFLOWS names for each of the branches main, staging and develop only automatic starts that do work, as
labels joined by ` + `, or `—`:
- `push`: a push to that branch that a job condition lets run;
- `PR`: a pull request into that branch (the target branch) that a job condition lets run; `release PR`: only the
  release pull request into it (develop -> staging, staging -> main), when every job condition that lets a pull request
  run provably refuses each other head (release_only), else `PR`; a trigger of the activity type `closed` alone starts
  no work on a pull request;
- `PR after Review 1`: a pull request into develop once its Review 1 exists. The reviews of this repository are records,
  and the hub of agent.dfx.swiss dispatches the light workflows (HUB_DISPATCHES) on the record itself; the gate
  ci-after-review-1.yml starts on a Review 1 comment and dispatches the same files. A dispatched file counts only while
  it declares the workflow_dispatch input `head`, without which neither dispatches it. The hub also dispatches them
  without a review for a pull request no task leads (ADR-1921, amendment of 2026-12-27) and for the pull request of a
  measuring run (ADR-2852), both into develop, so no other cell follows from it;
- `merge queue`: the merge queue of that branch (merge_group), only while the live setting MERGE_QUEUE says it is on;
- `schedule`, `comment`, `CI run`: schedule, issue_comment and workflow_run, which GitHub takes from the default
  branch's file only, so they belong to the develop cell, and only when a job condition lets the event run;
- `CI dispatch`: a dispatch by another workflow of this repository on that branch (DISPATCHES).
A reusable workflow (workflow_call) runs as jobs of its callers' runs, so its cells add the labels its callers give the
calling jobs.
Every cell of a workflow that starts only by hand (workflow_dispatch) and is dispatched by nothing, of a workflow
disabled on GitHub (STATES), of one whose every job is bound to another repository and of a canceller (every job skipped
on every trigger, or only calling a canceller) is `—`. The platform's light dispatch of ADR-1478 is behind a feature
switch and is not counted.

check_records() fails when
- a file has no WORKFLOWS or STATES entry, or an entry names no file;
- a state is recorded without the time it was read, or a file whose state was not read shows an automatic start;
- the digest of a file (digest_of) differs from WORKFLOWS: any change of an event, activity type, branch, path, cron,
  input, job condition, call or dispatched workflow fails until its cells are reviewed and its digest updated;
- the cells contradict the YAML by the rules of the labels above (check_entry);
- DISPATCHES or HUB_DISPATCHES differs from what the workflow files dispatch and accept (check_dispatches);
- a check of .agent/ci.json has no PLATFORM_CHECKS entry, an entry names no check, the kind of an entry differs from the
  file, or its cells differ from the controller's start rule (platform_labels).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from operator import contains, eq
from typing import Any, NamedTuple

Cells = dict[str, str]


class State(NamedTuple):
    """The state of a workflow's registration on GitHub and when it was read (None: not read)."""

    state: str
    read_at: str | None


class Setting(NamedTuple):
    """The repository-wide Actions switch, when it was read and by which call."""

    enabled: bool
    read_at: str
    call: str


REPOSITORY = "DFXswiss/agent"
DEFAULT_BRANCH = "develop"
BRANCHES = ("main", "staging", "develop")
RELEASE_HEADS = {"main": "staging", "staging": "develop"}
"""The head branch of the release pull request into each release branch (ADR-758)."""
NONE = "—"

# Live settings. They are no part of the repository. The session rules of the platform allow reads at GitHub only by the
# operations github.*, and none of them returns the state of a workflow, the Actions permissions or a branch rule.
# What is provable on 2026-12-28 follows from the runs of the current heads (github.get_job_logs); every other setting
# keeps its last recorded reading with its own date and was not read again on 2026-12-28 for that reason.

# GitHub starts workflows by push, pull_request and workflow_dispatch: develop cf8c728d, staging b8f7a476 and main
# 4f7fefbd each carry successful automatic runs of 2026-12-28.
REPOSITORY_ACTIONS = Setting(
    enabled=True,
    read_at="2026-12-28T16:12:28Z",
    call="github.get_job_logs of develop, staging and main: automatic runs on their current heads",
)

ACTIVE = "active"
UNREAD = "not read"
# ACTIVE at a time of 2026-12-28: a run of the file stands on a current head (github.get_job_logs of develop, staging,
# main and pull request 3758). A state of 2026-12-17: GET /repos/DFXswiss/agent/actions/workflows, the last reading of
# that list, which named the two agent-core files alone as disabled.
# UNREAD: the file is newer than that list and no run of it was seen on 2026-12-28; it starts only by hand or as a link
# of the canceller's chain, so no branch cell depends on its state.
STATES: dict[str, State] = {
    "agent-core-dev.yaml": State("disabled", "2026-12-17"),
    "agent-core-prd.yaml": State("disabled", "2026-12-17"),
    "auto-release-pr.yaml": State(ACTIVE, "2026-12-28T16:12:28Z"),
    "ci-after-review-1.yml": State(ACTIVE, "2026-12-17"),
    "ci-cancel-nothing.yml": State(ACTIVE, "2026-12-17"),
    "ci-cancel-platform-pr-check.yml": State(UNREAD, None),
    "ci-cancel-platform-static.yml": State(UNREAD, None),
    "ci-cancel.yml": State(ACTIVE, "2026-12-28T16:19:13Z"),
    "platform-heavy-results-check.yml": State(UNREAD, None),
    "platform-pr-check.yml": State(ACTIVE, "2026-12-28T16:12:28Z"),
    "platform-release-gate.yml": State(ACTIVE, "2026-12-28T16:12:31Z"),
    "platform-release-source.yml": State(ACTIVE, "2026-12-28T16:12:28Z"),
    "platform-static.yml": State(ACTIVE, "2026-12-28T16:12:28Z"),
}


def disabled_of(states: dict[str, State]) -> frozenset[str]:
    """The files whose registration was read as anything but active."""
    return frozenset(file for file, (state, _) in states.items() if state not in (ACTIVE, UNREAD))


DISABLED = disabled_of(STATES)
# The branches whose merge queue is on (ADR-1458, ADR-1471): none. GET /repos/DFXswiss/agent/rules/branches/develop
# named no merge_queue rule on 2026-12-17, its last reading; no merge queue is applied (the correction of ADR-1921).
MERGE_QUEUE: frozenset[str] = frozenset()
# The light workflows the hub dispatches on the head branch once the Review 1 record of the head exists (its job
# prflow.dispatch; `LIGHT` of src/agent_hub/coordinator/light.py, which a test keeps equal).
HUB_DISPATCHES = ("platform-pr-check.yml", "platform-static.yml")
# Dispatches of one workflow file by another (dispatcher, target, branch), those of the input `head` aside, which are
# `PR after Review 1`: the release automation starts the release source check on the head branch of each release pull
# request it opens, develop for the one into staging and staging for the one into main (ADR-943, addendum), and for the
# latter the release gate (ADR-1821, amendment of 2026-12-28). The release gate starts no workflow (default CI budget,
# ADR-1065 section 11).
DISPATCHES = (
    ("auto-release-pr.yaml", "platform-release-source.yml", "develop"),
    ("auto-release-pr.yaml", "platform-release-source.yml", "staging"),
    ("auto-release-pr.yaml", "platform-release-gate.yml", "staging"),
)


def _cells(main: str, staging: str, develop: str) -> Cells:
    return {"main": main, "staging": staging, "develop": develop}


OFF = _cells(NONE, NONE, NONE)

# The canonical branch cells and the digest (digest_of) of every workflow file.
WORKFLOWS: dict[str, dict[str, str]] = {
    "agent-core-dev.yaml": {**OFF, "digest": "7224d6ff2d9e6ffb"},
    "agent-core-prd.yaml": {**OFF, "digest": "8f195b3f01cc9445"},
    "auto-release-pr.yaml": {**_cells(NONE, "push", "push"), "digest": "216c84cc35bc6c93"},
    # the label is the gate's own start, on a Review 1 comment; the reviews of this repository are records, so in the
    # ordinary case the hub starts the light checks on the record of Review 1 (HUB_DISPATCHES), not this gate
    "ci-after-review-1.yml": {**_cells(NONE, NONE, "PR after Review 1"), "digest": "73e046d6a4976351"},
    "ci-cancel-nothing.yml": {**OFF, "digest": "a26ebfd9dddd333e"},
    # the links of the canceller's chain (ADR-957, addendum "One canceller row"): called only, no runner
    "ci-cancel-platform-pr-check.yml": {**OFF, "digest": "f9ac74bbd42cdc6c"},
    "ci-cancel-platform-static.yml": {**OFF, "digest": "0b736fa1b02e9938"},
    "ci-cancel.yml": {**OFF, "digest": "eb41e013776724fc"},
    # the heavy results check of the release pull request develop -> staging: by hand only (ADR-2559)
    "platform-heavy-results-check.yml": {**OFF, "digest": "ebae5afee27fc93c"},
    "platform-pr-check.yml": {**_cells("push", "push", "push + PR after Review 1"), "digest": "dae1aebadbf1a6e8"},
    "platform-release-gate.yml": {
        **_cells("release PR", "CI dispatch", NONE),
        "digest": "1cb0e25a439f9a91",
    },
    "platform-release-source.yml": {**_cells("PR", "PR + CI dispatch", "CI dispatch"), "digest": "059e5365e0e3d83f"},
    "platform-static.yml": {**_cells("push", "push", "push + PR after Review 1"), "digest": "828e034239b08d7e"},
}

# The checks of the platform CI (.agent/ci.json, run by the CI controller of agent.dfx.swiss) are no GitHub Actions
# workflows: each is named by its commit status `agent/<name>`, and REPOSITORY_ACTIONS says nothing about it. While
# the controller serves this repository, its start rule
# (docs/platform/runbooks/ci-controller.md sections 10 and 11) starts a light check on a pull request once its Review 1
# exists, whatever its base, since the controller filters no base, and at once on the pull request of the one release
# rule the repository would get, develop>staging. The controller runs no heavy check, on nobody's order.
# PLATFORM_CI says whether the controller serves the repository: no. Its switch is an entry in the controller's
# configuration, no part of the repository. Read with github.get_checks on 2026-12-28 from 16:12Z to 16:13Z: no commit
# status agent/<check> of .agent/ci.json and no aggregate agent/ci stands on develop cf8c728d, staging b8f7a476, main
# 4f7fefbd or the heads of the pull requests 3605, 3707, 3726, 3758, 3778, 3780, 3789, 3801, 3802, 3803 and 3810; the
# light checks of 3726, 3780 and 3802 had ended. The status agent/light-checks on some is the hub's display (ADR-2915)
# and no check of the file.
PLATFORM_CI = False
CI_JSON = ".agent/ci.json"
# The canonical branch cells and the kind of every check of .agent/ci.json.
PLATFORM_CHECKS: dict[str, dict[str, str]] = {
    "agent/static": {**OFF, "kind": "light"},
}

LABELS = (
    "push",
    "PR",
    "release PR",
    "PR after Review 1",
    "merge queue",
    "schedule",
    "comment",
    "CI run",
    "CI dispatch",
)
PULLS = ("pull_request", "pull_request_target")


@dataclass(frozen=True)
class Records:
    """What check_records() compares the files with: by default the records of this module."""

    workflows: dict[str, dict[str, str]] = field(default_factory=lambda: WORKFLOWS)
    states: dict[str, State] = field(default_factory=lambda: STATES)
    merge_queue: frozenset[str] = MERGE_QUEUE
    dispatches: tuple[tuple[str, str, str], ...] = DISPATCHES
    hub: tuple[str, ...] = HUB_DISPATCHES
    ci: dict[str, Any] | None = None
    platform: dict[str, dict[str, str]] = field(default_factory=lambda: PLATFORM_CHECKS)
    platform_ci: bool = PLATFORM_CI


# --- the workflow files


def _is_time(value: object) -> bool:
    """A time as GitHub writes `created_at`; times of this form compare as text."""
    return isinstance(value, str) and bool(
        re.fullmatch(
            r"[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]Z", value
        )
    )


def triggers(doc: dict[Any, Any]) -> Any:
    """The `on` of a parsed workflow (PyYAML reads the key `on` as True)."""
    return doc.get("on", doc.get(True))


def events_of(doc: dict[Any, Any]) -> dict[str, Any]:
    on = triggers(doc)
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return dict.fromkeys(on)
    return dict(on or {})


def jobs_of(doc: dict[Any, Any]) -> dict[str, dict[str, Any]]:
    return {name: job or {} for name, job in (doc.get("jobs") or {}).items()}


def _targets(script: str) -> list[str]:
    """The workflow files a step script dispatches: by the CLI or the REST call naming the file, or by a list, which is
    `LIGHT = {"<file>": ...}` of a script that runs the CLI and `const WORKFLOWS = [...]` of one that calls
    createWorkflowDispatch. A comment line dispatches nothing."""
    text = "\n".join(line for line in script.split("\n") if not line.lstrip().startswith(("#", "//")))
    file = r"([\w.-]+\.ya?ml)"
    targets = re.findall(rf"\bgh workflow run {file}", text)
    targets += re.findall(rf"/actions/workflows/{file}/dispatches", text)
    if re.search(r"""["']workflow["'], ["']run["']""", text):
        for block in re.findall(r"\bLIGHT = \{(.*?)\n\s*\}", text, re.DOTALL):
            targets += re.findall(rf"""^\s*["']{file}["']:""", block, re.MULTILINE)
    if "createWorkflowDispatch" in text:
        for block in re.findall(r"\bconst WORKFLOWS = \[([^\]]*)\]", text):
            targets += re.findall(rf"""["']{file}["']""", block)
    return targets


def dispatches_of(doc: dict[Any, Any]) -> list[str]:
    """The workflow files the steps of a workflow dispatch, each once."""
    found: set[str] = set()
    for job in jobs_of(doc).values():
        for step in job.get("steps") or []:
            for script in (step.get("run"), (step.get("with") or {}).get("script")):
                found.update(_targets(script) if isinstance(script, str) else [])
    return sorted(found)


def takes_head(doc: dict[Any, Any]) -> bool:
    """The file declares the workflow_dispatch input `head`: a light workflow that checks one head."""
    dispatch = events_of(doc).get("workflow_dispatch") or {}
    return "head" in (dispatch.get("inputs") or {})


def dispatched_files(files: dict[str, Any], hub: tuple[str, ...] = HUB_DISPATCHES) -> set[str]:
    """The files the hub or a workflow of the repository dispatches for a reviewed head."""
    targets = {*hub, *(target for doc in files.values() for target in dispatches_of(doc))}
    return {target for target in targets if target in files and takes_head(files[target])}


def digest_of(doc: dict[Any, Any]) -> str:
    """SHA-256 (first 16 hex digits) of the canonical JSON of `on`, the `if` and `uses` of every job and, where the
    workflow dispatches others, their files."""
    jobs = {name: {"if": job.get("if"), "uses": job.get("uses")} for name, job in jobs_of(doc).items()}
    content: dict[str, Any] = {"on": triggers(doc), "jobs": jobs}
    if dispatches := dispatches_of(doc):
        content["dispatches"] = dispatches
    text = json.dumps(content, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def called_file(job: dict[str, Any]) -> str | None:
    uses = job.get("uses")
    if isinstance(uses, str) and uses.startswith("./.github/workflows/"):
        return uses.removeprefix("./.github/workflows/")
    return None


def is_canceller(doc: dict[Any, Any], files: dict[str, Any], seen: frozenset[str] = frozenset()) -> bool:
    """Every job is skipped (`if: false`) or only calls a canceller: no job takes a runner."""
    jobs = jobs_of(doc)
    if not jobs:
        return False
    for job in jobs.values():
        if job.get("if") is False or str(job.get("if")).strip().lower() == "false":
            continue
        target = called_file(job)
        if target is None or target in seen or target not in files:
            return False
        if not is_canceller(files[target], files, seen | {target}):
            return False
    return True


def other_repository(doc: dict[Any, Any]) -> bool:
    """Every job is bound to another repository by `github.repository == '<name>'`."""
    jobs = jobs_of(doc)
    names = [re.fullmatch(r"\s*github\.repository == '([^']+)'\s*", str(job.get("if"))) for job in jobs.values()]
    return bool(jobs) and all(name is not None and name.group(1) != REPOSITORY for name in names)


def is_manual_only(doc: dict[Any, Any]) -> bool:
    events = set(events_of(doc))
    return bool(events) and events <= {"workflow_dispatch"}


def matches(cfg: Any, branch: str) -> bool:
    """Whether the branch filter of a push, pull_request or merge_group trigger matches `branch`."""
    cfg = cfg if isinstance(cfg, dict) else {}
    if "branches" in cfg:
        hit = False
        for pattern in cfg["branches"]:
            negate = pattern.startswith("!")
            if fnmatchcase(branch, pattern.lstrip("!").replace("**", "*")):
                hit = not negate
        return hit
    return branch not in cfg.get("branches-ignore", [])


# --- job conditions


@dataclass(frozen=True)
class OtherHead:
    """The head branch of any pull request but the one from `name`: all that is known of it is that it is not `name`."""

    name: str


@dataclass(frozen=True)
class PullRef:
    """The `github.ref` of a pull request, `refs/pull/<number>/merge`, whose number is not known."""

    def compared(self, text: str, holds: Callable[[str, str], bool]) -> bool | None:
        """`holds(ref, text)` without case: decided when `text` names no number, else false when no number of `text`
        makes it hold, and not known when one does."""
        text = text.casefold()
        numbers = re.findall(r"[0-9]+", text)
        if not numbers:
            return holds("refs/pull/1/merge", text)
        return None if any(holds(f"refs/pull/{number}/merge", text) for number in numbers) else False


Value = str | bool | list[Any] | OtherHead | PullRef | None
"""A value of a condition; None: not known from the event and the branch alone."""
_TOKEN = re.compile(r"'(?:[^']|'')*'|&&|\|\||[=!<>]=|[!<>(),]|[\w.*-]+")


def _truth(value: Value) -> bool | None:
    return None if value is None else bool(value)


def _join(left: Value, right: Value, wins: bool) -> bool | None:
    """`||` (True wins) or `&&` (False wins) of two values, one of which may be unknown."""
    sides = (_truth(left), _truth(right))
    if wins in sides:
        return wins
    return None if None in sides else not wins


def _equal(left: Value, right: Value) -> bool | None:
    """`left == right` without case, as GitHub compares texts; another head than `name` differs from `name` and may be
    every other text, and the ref of a pull request may hold every number."""
    if isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    for value, text in ((left, right), (right, left)):
        if isinstance(value, OtherHead) and isinstance(text, str) and text.casefold() == value.name.casefold():
            return False
        if isinstance(value, PullRef) and isinstance(text, str):
            return value.compared(text, eq)
    return None


class _Condition:
    """Reads a condition of GitHub Actions with the `known` contexts (lower case); what is not known stays None."""

    def __init__(self, text: str, known: dict[str, Value]) -> None:
        if _TOKEN.sub("", text).strip():
            raise ValueError(f"unreadable condition: {text}")
        self.tokens: list[str] = _TOKEN.findall(text)
        self.known = known

    def read(self) -> bool | None:
        value = _truth(self._any())
        if self.tokens:
            raise ValueError(f"unread rest of a condition: {self.tokens}")
        return value

    def _take(self) -> str:
        if not self.tokens:
            raise ValueError("a condition ends early")
        return self.tokens.pop(0)

    def _next(self, token: str) -> bool:
        if self.tokens and self.tokens[0] == token:
            self.tokens.pop(0)
            return True
        return False

    def _any(self) -> Value:
        value = self._all()
        while self._next("||"):
            value = _join(value, self._all(), True)
        return value

    def _all(self) -> Value:
        value = self._compared()
        while self._next("&&"):
            value = _join(value, self._compared(), False)
        return value

    def _compared(self) -> Value:
        left = self._one()
        if not self.tokens or self.tokens[0] not in ("==", "!=", "<", ">", "<=", ">="):
            return left
        operator = self._take()
        equal = _equal(left, self._one())
        if operator not in ("==", "!=") or equal is None:
            return None
        return equal is (operator == "==")

    def _one(self) -> Value:
        token = self._take()
        if token == "!":
            value = _truth(self._one())
            return None if value is None else not value
        if token == "(":
            inner = self._any()
            if not self._next(")"):
                raise ValueError("a bracket of a condition is not closed")
            return inner
        if token.startswith("'"):
            return token[1:-1].replace("''", "'")
        name = token.casefold()
        if not re.fullmatch(r"[\w.*-]+", name):
            raise ValueError(f"unexpected {token} in a condition")
        if self._next("("):
            return self._call(name)
        return name == "true" if name in ("true", "false") else self.known.get(name)

    def _call(self, name: str) -> Value:
        values: list[Value] = []
        while not self._next(")"):
            values.append(self._any())
            self._next(",")
        match name, values:
            case "always", []:
                return True
            case "fromjson", [str(text)]:
                loaded = json.loads(text)
                return loaded if isinstance(loaded, list) else None
            case "contains", [list(items), str(item)]:
                return item.casefold() in [str(one).casefold() for one in items]
            case "contains", [str(text), str(item)]:
                return item.casefold() in text.casefold()
            case "startswith", [str(text), str(start)]:
                return text.casefold().startswith(start.casefold())
        return _pull_ref_call(name, values)


def _pull_ref_call(name: str, values: list[Value]) -> bool | None:
    """`contains` and `startsWith` with the ref of a pull request; None for every other call."""
    match name, values:
        case "contains", [list(items), PullRef() as ref]:
            return None if any(ref.compared(str(one), eq) is None for one in items) else False
        case "contains", [PullRef() as ref, str(item)]:
            return ref.compared(item, contains)
        case "startswith", [PullRef() as ref, str(start)]:
            return ref.compared(start, str.startswith)
    return None


def _known(event: str, branch: str, head: str | OtherHead | None) -> dict[str, Value]:
    """The contexts an event gives for a branch: the pushed or dispatched branch, or the base of a pull request, whose
    head is `head` (None: any) and whose number is not known."""
    ref: Value = f"refs/heads/{branch}"
    if event == "pull_request":
        ref = PullRef()
    elif event == "merge_group":
        ref = f"refs/heads/gh-readonly-queue/{branch}/pr-1"
    known: dict[str, Value] = {"github.repository": REPOSITORY, "github.event_name": event, "github.ref": ref}
    base, source = (branch, head) if event in PULLS else ("", "")
    known |= {"github.base_ref": base, "github.event.pull_request.base.ref": base}
    if source is not None:
        known |= {"github.head_ref": source, "github.event.pull_request.head.ref": source}
    return known


def condition_allows(condition: Any, event: str, branch: str, head: str | OtherHead | None = None) -> bool:
    """Whether a job condition lets the job run on an event for a branch. What the event and the branch do not decide
    counts as allowed, and so does a condition this reader cannot read: a start is shown rather than hidden."""
    if condition is None or isinstance(condition, bool):
        return condition is not False
    text = re.sub(r"^\s*\$\{\{(.*)\}\}\s*$", r"\1", str(condition), flags=re.DOTALL)
    try:
        return _Condition(text, _known(event, branch, head)).read() is not False
    except ValueError:
        return True


def release_only(condition: Any, event: str, branch: str) -> bool:
    """Whether a job condition lets the release pull request into `branch` run and provably no other: it is false for
    every head but the release head. What is not decided for each of them (another head it names, the number of a pull
    request in its ref, startsWith, contains, an unreadable condition) is no proof."""
    head = RELEASE_HEADS.get(branch)
    return (
        head is not None
        and condition_allows(condition, event, branch, head)
        and not condition_allows(condition, event, branch, OtherHead(head))
    )


# --- the labels of a branch cell


def _pull_label(cfg: Any, conditions: list[Any], event: str, branch: str) -> set[str]:
    """`PR` or `release PR` of a pull request trigger, or nothing."""
    types = (cfg if isinstance(cfg, dict) else {}).get("types")
    if not matches(cfg, branch) or types in ("closed", ["closed"]):
        return set()
    allowed = [condition for condition in conditions if condition_allows(condition, event, branch)]
    if not allowed:
        return set()
    return {"release PR" if all(release_only(condition, event, branch) for condition in allowed) else "PR"}


def _branch_labels(on: dict[str, Any], conditions: list[Any], branch: str, merge_queue: frozenset[str]) -> set[str]:
    """The labels of the triggers that name a branch: push, the pull request events and merge_group."""

    def runs(event: str) -> bool:
        return (
            event in on
            and matches(on[event], branch)
            and any(condition_allows(condition, event, branch) for condition in conditions)
        )

    labels = {"push"} if runs("push") else set()
    for event in PULLS:
        if event in on:
            labels |= _pull_label(on[event], conditions, event, branch)
    if branch in merge_queue and runs("merge_group"):
        labels.add("merge queue")
    return labels


def _default_branch_labels(on: dict[str, Any], conditions: list[Any], dispatched: bool) -> set[str]:
    """The labels of the develop cell from the events GitHub takes from the default branch's file, and of the gate."""
    gate = any("First review with " in str(condition) for condition in conditions)
    events = {"schedule": "schedule", "workflow_run": "CI run"} | ({} if gate else {"issue_comment": "comment"})
    labels = {
        label
        for event, label in events.items()
        if event in on and any(condition_allows(condition, event, DEFAULT_BRANCH) for condition in conditions)
    }
    return labels | ({"PR after Review 1"} if gate or dispatched else set())


def expected_labels(
    file: str,
    files: dict[str, Any],
    branch: str,
    *,
    disabled: frozenset[str] = DISABLED,
    merge_queue: frozenset[str] = MERGE_QUEUE,
    dispatches: tuple[tuple[str, str, str], ...] = DISPATCHES,
    hub: tuple[str, ...] = HUB_DISPATCHES,
    seen: frozenset[str] = frozenset(),
    calling: str | None = None,
) -> set[str]:
    """The labels the YAML gives a branch cell, by the rules of the module docstring; with `calling` only those of the
    jobs that call that file."""
    doc = files[file]
    if file in disabled or is_canceller(doc, files) or other_repository(doc):
        return set()
    on = events_of(doc)
    conditions = [job.get("if") for job in jobs_of(doc).values() if calling is None or called_file(job) == calling]
    labels = _branch_labels(on, conditions, branch, merge_queue)
    if (
        "workflow_dispatch" in on
        and (file, branch) in {(target, on_branch) for _, target, on_branch in dispatches}
        and any(condition_allows(condition, "workflow_dispatch", branch) for condition in conditions)
    ):
        labels.add("CI dispatch")
    if branch == DEFAULT_BRANCH:
        labels |= _default_branch_labels(on, conditions, takes_head(doc) and file in dispatched_files(files, hub))
    if "workflow_call" not in on:
        return labels
    settings: dict[str, Any] = {
        "disabled": disabled,
        "merge_queue": merge_queue,
        "dispatches": dispatches,
        "hub": hub,
        "seen": seen | {file},
    }
    for caller, caller_doc in sorted(files.items()):
        if caller not in seen | {file} and any(called_file(job) == file for job in jobs_of(caller_doc).values()):
            labels |= expected_labels(caller, files, branch, **settings, calling=file)
    return labels


def parse_cell(cell: str) -> tuple[set[str], str | None]:
    if cell == NONE:
        return set(), None
    parts = cell.split(" + ")
    bad = next((part for part in parts if part not in LABELS), None)
    if bad is not None:
        return set(), f'unknown label "{bad}" (allowed: {", ".join(LABELS)}, {NONE})'
    if len(set(parts)) != len(parts):
        return set(), f'a label repeats in "{cell}"'
    return set(parts), None


def check_entry(file: str, files: dict[str, Any], entry: dict[str, str], **settings: Any) -> list[str]:
    """The errors of a WORKFLOWS entry against its YAML."""
    errors = []
    actual = digest_of(files[file])
    if entry.get("digest") != actual:
        errors.append(
            f"{file}: triggers, job conditions, calls or dispatches changed (digest {actual}); "
            "review its cells and digest"
        )
    for branch in BRANCHES:
        got, error = parse_cell(entry[branch])
        if error:
            errors.append(f"{file} {branch}: {error}")
            continue
        want = " + ".join(sorted(expected_labels(file, files, branch, **settings)))
        have = " + ".join(sorted(got))
        if want != have:
            errors.append(f'{file} {branch}: the YAML gives "{want or NONE}", the cell "{entry[branch]}"')
    return errors


def check_dispatches(
    files: dict[str, Any], dispatches: tuple[tuple[str, str, str], ...], hub: tuple[str, ...]
) -> list[str]:
    """The errors of DISPATCHES and HUB_DISPATCHES against what the workflow files dispatch and accept."""
    errors = [
        f"HUB_DISPATCHES names {file}, which declares no workflow_dispatch input head"
        for file in hub
        if file not in files or not takes_head(files[file])
    ]
    found = {
        (file, target)
        for file, doc in files.items()
        for target in dispatches_of(doc)
        if target not in files or not takes_head(files[target])
    }
    recorded = {(file, target) for file, target, _ in dispatches}
    errors += [f"DISPATCHES lacks {file} -> {target}" for file, target in sorted(found - recorded)]
    errors += [
        f"DISPATCHES names {file} -> {target}, which {file} does not dispatch"
        for file, target in sorted(recorded - found)
    ]
    for file, target, branch in dispatches:
        if branch not in BRANCHES:
            errors.append(f"DISPATCHES names the branch {branch} for {file} -> {target}")
        if "workflow_dispatch" not in events_of(files.get(target, {})):
            errors.append(f"DISPATCHES names {target}, which has no workflow_dispatch trigger")
    return errors


# --- the checks of the platform CI


def platform_labels(kind: str, branch: str, *, on: bool = PLATFORM_CI) -> set[str]:
    """The labels of a check of .agent/ci.json for a branch cell, by the controller's start rule (PLATFORM_CHECKS)."""
    if not on or kind != "light":
        return set()
    return {"PR after Review 1", "release PR"} if branch == "staging" else {"PR after Review 1"}


def check_platform(
    ci: dict[str, Any] | None, platform: dict[str, dict[str, str]], *, on: bool = PLATFORM_CI
) -> list[str]:
    """The errors of PLATFORM_CHECKS against .agent/ci.json: a missing or extra check, a changed kind, a wrong cell."""
    if ci is None:
        return [f"{CI_JSON} is needed to check PLATFORM_CHECKS"] if platform else []
    kinds = {f"agent/{check['name']}": check.get("kind", "heavy") for check in ci.get("checks", [])}
    errors = [f"PLATFORM_CHECKS entry {key} has no check in {CI_JSON}" for key in platform if key not in kinds]
    for key, kind in kinds.items():
        entry = platform.get(key)
        if entry is None:
            errors.append(f"PLATFORM_CHECKS has no entry for {key} of {CI_JSON}")
            continue
        if entry["kind"] != kind:
            errors.append(f"{key}: kind {kind} in {CI_JSON}, {entry['kind']} in PLATFORM_CHECKS; review its cells")
        for branch in BRANCHES:
            got, error = parse_cell(entry[branch])
            want = platform_labels(kind, branch, on=on)
            if error or got != want:
                shown = " + ".join(sorted(want)) or NONE
                errors.append(f'{key} {branch}: the controller gives "{shown}", the cell "{entry[branch]}"')
    return errors


# --- the whole record


def columns_of(cells: Cells) -> set[str]:
    """The columns of the CI workflow table (`PR` and the branches) in which a workflow with these cells has a time. A
    pull request into develop is a feature pull request, one into staging or main the release into that branch, and a
    workflow another one dispatches on the head of a release belongs to the branch the release goes into."""
    bases = {head: base for base, head in RELEASE_HEADS.items()}
    columns = set()
    for branch in BRANCHES:
        for label in parse_cell(cells[branch])[0]:
            if label == "PR after Review 1":
                columns.add("PR")
            elif label in ("PR", "release PR"):
                columns.add("PR" if branch == DEFAULT_BRANCH else branch)
            else:
                columns.add(bases[branch] if label == "CI dispatch" else branch)
    return columns


def check_records(files: dict[str, Any], **records: Any) -> list[str]:
    """Every error of the records of this module, each of which `records` may replace (Records), against `files`
    ({file name: parsed YAML} of .github/workflows); `ci` is the parsed .agent/ci.json."""
    using = Records(**records)
    errors = _check_entries(files, using)
    errors += _check_states(files, using)
    errors += check_dispatches(files, using.dispatches, using.hub)
    errors += check_platform(using.ci, using.platform, on=using.platform_ci)
    return errors


def _check_entries(files: dict[str, Any], using: Records) -> list[str]:
    """The errors of WORKFLOWS against the files."""
    errors = [f"WORKFLOWS entry {file} has no file" for file in using.workflows if file not in files]
    settings: dict[str, Any] = {
        "disabled": disabled_of(using.states),
        "merge_queue": using.merge_queue,
        "dispatches": using.dispatches,
        "hub": using.hub,
    }
    for file in files:
        if file in using.workflows:
            errors += check_entry(file, files, using.workflows[file], **settings)
        else:
            errors.append(f"WORKFLOWS has no entry for {file}")
    return errors


def _check_states(files: dict[str, Any], using: Records) -> list[str]:
    """The errors of STATES: a file without an entry, an entry without a file, a reading without its time, and an
    automatic cell that rests on a state nobody read."""
    errors = [f"STATES has no entry for {file}" for file in files if file not in using.states]
    for file, (state, read_at) in using.states.items():
        if file not in files:
            errors.append(f"STATES entry {file} has no file")
        if state == UNREAD:
            cells = using.workflows.get(file, OFF)
            if read_at is not None:
                errors.append(f"STATES entry {file} was not read, but names {read_at}")
            if any(cells[branch] != NONE for branch in BRANCHES):
                errors.append(f"STATES entry {file} was not read, but its cells name an automatic start")
        elif not state or not (_is_time(read_at) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", read_at or "")):
            errors.append(f"STATES entry {file} needs a state and the time it was read")
    return errors
