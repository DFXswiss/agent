"""The echo of the hub's own writes at GitHub, measured in comparison only (ADR-2032 package S1b, signal 4 of section
5.1 of `docs/platform/github-request-inventory.md`).

A write the platform makes at GitHub comes back as a delivery of its webhooks: a comment as `issue_comment`, a label or
a text change as `pull_request` (or `issues`), a ref update as `push`, a status as `status`, a check run as
`check_run`, a dispatch as `workflow_run`, a merge as `pull_request` `closed`. This module matches each write of the
hub to the delivery that echoes it and measures how long the echo takes and how often it is missing. It switches no
read off and feeds no health, gate or decision: a later package may take a state from the delivery instead of reading
GitHub again after a write only once these figures show that the echo holds (plan section 8, S1).

Which writes: every write the hub itself sends, at the one place every request of the hub leaves, the clients of S0's
exits (`agent_hub.github_calls.counted` hands each answered request to `Echo.sent`). The hub knows a write's repository
and object from the request's own method, path and body (`classify`). A session's write runs on a device, and its
parameters and result travel sealed (`agent_hub.operations.register`), so the hub cannot know its object and none is
measured here: those writes stay bounded by the reader's reconciliation of ADR-1137 as before (plan section 8, S1).

Which deliveries: the job `webhooks.relay` hands each delivery it relays to `Echo.arrived` after its own commit,
outside every request (`agent_hub.webhooks.relay.drain`), with the time the webhook route stored it
(`hub.github_delivery_raw.received_at`), so the relay's own lag does not enter the measured time. A delivery settles
the oldest open write of the same family and object (`keys_of`) that was sent before the delivery was stored. A
delivery the relay hands on before the answer of its write reached the hub waits `EARLY_SECONDS` for it. A delivery
that arrives through two hooks settles one write; the second copy finds none open.

The outcome of a write, counted once (`OUTCOMES`): `echoed` within `MISSING_SECONDS`, `late` after that and within
`MAX_AGE_SECONDS`, `missing` when none came by then, `unhooked` when none came and no delivery of the write's owner
arrived in the last `HOOKED_SECONDS` (an owner without a hook expects no echo), and `none` for a write that expects no
echo: a Git object (`git`), the merge queue's mutations, since no ruleset of develop applies a queue (`queue`), and
every other write (`other`), for which the plan names no echo. A write that changes nothing (a label the pull request
holds already, a pull request that is ready already) is not told apart and counts `missing`, which the figures carry
as noise. The time of a write is taken before its request is sent; a write GitHub refused (no `2xx`, or a GraphQL answer
with `errors`) changed nothing and is not counted.

When "none came by then" holds is decided on the relay's frontier, not on the clock alone (`Echo.judge`): the arrival
of the newest delivery the relay handed on, or the time of a pass that found nothing more to hand on. So a relay that
falls behind makes no write `missing`, while a hook that sends nothing at all does, since each caught-up pass moves
the frontier.

The figures live in the hub process only, like S0's counter: no table, no statement, nothing in any request of the
Agent API; a restart starts them anew and drops the open writes, which are then counted nowhere. At most `MAX_OPEN`
writes are open; a write beyond is counted in `agent_hub_github_echo_dropped_total` and not matched. The job
`storage.textfile` writes them every minute (`Echo.lines`):

- `agent_hub_github_echo_writes_total{exit,family,outcome}`: the counted writes;
- `agent_hub_github_echo_seconds{family}`: a histogram of the time from a write to its echo (`echoed` and `late`);
- `agent_hub_github_echo_overdue{family}`: the open writes whose echo is overdue by more than `MISSING_SECONDS` at the
  last pass, signal 4 of the plan as a figure;
- `agent_hub_github_echo_open` and `agent_hub_github_echo_dropped_total`.

Everything runs only while the switch `github_write_echo` is on (`agent_hub.features`); the relay reads it each pass
(`Echo.switch`). Off, nothing is recorded, the open writes and the figures are dropped and no line is written.
"""

from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

MISSING_SECONDS = 60
"""Signal 4 of the plan: an echo later than this is `late`, and an open write older than this is overdue."""
MAX_AGE_SECONDS = 300
"""The window of signal 4 (the own writes of the last 5 minutes): a write without its echo by then is decided."""
EARLY_SECONDS = 60
"""How long a delivery waits for the answer of the write it echoes (a write is recorded once GitHub answered it)."""
HOOKED_SECONDS = 86_400
"""An owner counts as hooked while a delivery that names it arrived within this time."""
MAX_OPEN = 10_000
"""Open writes kept at most; the plan measured about 650 write methods an hour for the whole platform."""
MAX_EARLY = 20_000
"""Keys of deliveries kept at most for a write whose answer has not arrived yet."""
MAX_OWNERS = 1_000
"""Owners kept at most as hooked; beyond, the one heard of longest ago is forgotten first."""
BUCKETS = (1, 2, 5, 10, 20, 30, 60, 120, 300)
"""The upper bounds of the histogram's buckets in seconds (`+Inf` beside them)."""
ECHOED, LATE, MISSING, UNHOOKED, NONE = "echoed", "late", "missing", "unhooked", "none"
OUTCOMES = (ECHOED, LATE, MISSING, UNHOOKED, NONE)
"""The outcome of a counted write (module docstring)."""
COMMENT, LABELS, TEXT, READY, DRAFT, MERGE = "comment", "labels", "text", "ready", "draft", "merge"
REF, STATUS, CHECK_RUN, DISPATCH, RUN = "ref", "status", "check_run", "dispatch", "run"
ECHOING = (COMMENT, LABELS, TEXT, READY, DRAFT, MERGE, REF, STATUS, CHECK_RUN, DISPATCH, RUN)
"""The families of writes that expect an echo."""
GIT, QUEUE, OTHER = "git", "queue", "other"
SILENT = (GIT, QUEUE, OTHER)
"""The families of writes that expect no echo: counted `none` when sent."""
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
WRITES_NAME = "agent_hub_github_echo_writes_total"
SECONDS_NAME = "agent_hub_github_echo_seconds"
OVERDUE_NAME = "agent_hub_github_echo_overdue"
OPEN_NAME = "agent_hub_github_echo_open"
DROPPED_NAME = "agent_hub_github_echo_dropped_total"
Key = tuple[str, str, str]
"""What a write is matched by: its family, its repository (empty for a GraphQL node) and its object."""

_ENTERPRISE_PREFIX = "/api/v3"
_REPO_PATH = re.compile(r"^/repos/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100})(/.*)?$")
_NUMBERED = (COMMENT, LABELS, TEXT, MERGE)
"""The families whose object is an issue or pull request number, keyed `#<number>`."""
_PATHS: tuple[tuple[frozenset[str], re.Pattern[str], str], ...] = (
    (frozenset({"POST"}), re.compile(r"^/issues/([0-9]{1,10})/comments$"), COMMENT),
    (frozenset({"POST", "PUT", "DELETE"}), re.compile(r"^/issues/([0-9]{1,10})/labels(?:/[^/]+)?$"), LABELS),
    (frozenset({"PATCH"}), re.compile(r"^/(?:issues|pulls)/([0-9]{1,10})$"), TEXT),
    (frozenset({"PUT"}), re.compile(r"^/pulls/([0-9]{1,10})/merge$"), MERGE),
    (frozenset({"POST"}), re.compile(r"^/statuses/([0-9a-fA-F]{40})$"), STATUS),
    (frozenset({"PATCH"}), re.compile(r"^/check-runs/([0-9]{1,20})$"), CHECK_RUN),
    (frozenset({"POST"}), re.compile(r"^/actions/workflows/([A-Za-z0-9._-]{1,100})/dispatches$"), DISPATCH),
    (frozenset({"POST"}), re.compile(r"^/actions/runs/([0-9]{1,20})/(?:cancel|rerun|rerun-failed-jobs)$"), RUN),
    (frozenset({"PATCH", "DELETE"}), re.compile(r"^/git/(refs/.+)$"), REF),
)
"""A write whose path below its repository names its object: the methods, the path and the family; the first group of
the path is the object."""
_GIT_OBJECTS = re.compile(r"^/git/(?:blobs|trees|commits|tags)$")
_MUTATIONS = {
    "markPullRequestReadyForReview": READY,
    "convertPullRequestToDraft": DRAFT,
    "enqueuePullRequest": QUEUE,
    "dequeuePullRequest": QUEUE,
}
"""The GraphQL mutations the hub sends (`agent_hub.dfx_app.provider.MUTATIONS`) with their family; the node ID of the
pull request is the variable `id`."""
_MUTATION_RE = re.compile(r"\bmutation\b[^{]*\{\s*([A-Za-z]+)")
_TEXT_ACTIONS = frozenset({"edited", "closed", "reopened", "labeled", "unlabeled"})
"""The actions of `pull_request` and `issues` a change of a title, a text, the state or the labels comes back as."""


@dataclass(frozen=True)
class Write:
    """What a write is about: its family, repository (`owner/name` in lower case, None for a GraphQL node), object."""

    family: str
    repo: str | None = None
    key: str | None = None

    @property
    def match(self) -> Key:
        return (self.family, self.repo or "", self.key or "")

    @property
    def owner(self) -> str | None:
        return None if self.repo is None else self.repo.split("/", 1)[0]


@dataclass(frozen=True)
class Arrival:
    """A relayed delivery as the echo sees it: the owner it names, when the hub stored it, and the keys of the writes it
    may echo (`keys_of`)."""

    owner: str | None
    received_at: datetime
    keys: tuple[Key, ...]


@dataclass
class _Open:
    exit: str
    write: Write
    sent_at: datetime
    done: bool = False


def _path(path: str) -> str:
    return path[len(_ENTERPRISE_PREFIX) :] if path.startswith(_ENTERPRISE_PREFIX + "/") else path


def _obj(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _json(content: bytes) -> Mapping[str, Any]:
    try:
        found = json.loads(content)
    except (ValueError, RecursionError):
        return {}
    return _obj(found)


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _graphql(content: bytes) -> Write | None:
    """The write of a GraphQL request: None for a query (a read), else the family of its mutation (`_MUTATIONS`;
    `other` for any other one, and for a lifecycle mutation without its node)."""
    if b"mutation" not in content:
        return None
    body = _json(content)
    query = _text(body.get("query"))
    found = None if query is None else _MUTATION_RE.search(query)
    if found is None:
        return None
    family = _MUTATIONS.get(found.group(1), OTHER)
    if family not in (READY, DRAFT):
        return Write(family)
    node = _text(_obj(body.get("variables")).get("id"))
    return Write(OTHER) if node is None else Write(family, None, "node:" + node)


def classify(method: str, path: str, content: bytes) -> Write | None:
    """What a request of the hub writes at GitHub (module docstring): None for a read and for a request that changes no
    repository (the App's token exchange, every path below `/app`), else the write with its family and object."""
    method = method.upper()
    if method not in WRITE_METHODS:
        return None
    path = _path(path)
    if path == "/graphql":
        return _graphql(content) if method == "POST" else Write(OTHER)
    if path == "/app" or path.startswith("/app/"):
        return None
    found = _REPO_PATH.fullmatch(path)
    if found is None:
        return Write(OTHER)
    return _repository_write(method, f"{found.group(1)}/{found.group(2)}".lower(), found.group(3) or "", content)


def _repository_write(method: str, repo: str, rest: str, content: bytes) -> Write:
    """The write of a request below the repository `repo` (`classify`); `rest` is its path below the repository."""
    for methods, pattern, family in _PATHS:
        matched = pattern.fullmatch(rest)
        if matched is not None and method in methods:
            key = matched.group(1)
            return Write(family, repo, "#" + key if family in _NUMBERED else key.lower() if family == STATUS else key)
    if method == "POST" and rest == "/git/refs":
        ref = _text(_json(content).get("ref"))
        return Write(OTHER, repo) if ref is None else Write(REF, repo, ref)
    if method == "POST" and rest == "/check-runs":
        sha = _text(_json(content).get("head_sha"))
        return Write(OTHER, repo) if sha is None else Write(CHECK_RUN, repo, "sha:" + sha.lower())
    if method == "POST" and _GIT_OBJECTS.fullmatch(rest) is not None:
        return Write(GIT, repo)
    return Write(OTHER, repo)


def _issue_keys(event: str, action: str | None, payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The keys of a `pull_request` or `issues` delivery (`keys_of`)."""
    item = _obj(payload.get("pull_request" if event == "pull_request" else "issue"))
    keys: list[tuple[str, str]] = []
    number = _number(item.get("number")) or _number(payload.get("number"))
    if number is not None and action in _TEXT_ACTIONS:
        keys.append((TEXT, f"#{number}"))
        if action in ("labeled", "unlabeled"):
            keys.append((LABELS, f"#{number}"))
        if event == "pull_request" and action == "closed" and item.get("merged") is True:
            keys.append((MERGE, f"#{number}"))
    node = _text(item.get("node_id"))
    if event == "pull_request" and node is not None and action in ("ready_for_review", "converted_to_draft"):
        keys.append((READY if action == "ready_for_review" else DRAFT, "node:" + node))
    return keys


def _run_keys(action: str | None, payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The keys of a `workflow_run` delivery (`keys_of`): the run for a re-run or a cancel, and for a new run the
    workflow's file and ID for a dispatch."""
    run = _obj(payload.get("workflow_run"))
    keys: list[tuple[str, str]] = []
    run_id = _number(run.get("id"))
    if run_id is not None:
        keys.append((RUN, f"{run_id}"))
    if action == "requested":
        path = _text(run.get("path"))
        if path is not None:
            keys.append((DISPATCH, path.rsplit("/", 1)[-1]))
        workflow = _number(run.get("workflow_id"))
        if workflow is not None:
            keys.append((DISPATCH, f"{workflow}"))
    return keys


def _check_keys(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The keys of a `check_run` delivery (`keys_of`): its ID for an update, its head for a new check run."""
    run = _obj(payload.get("check_run"))
    run_id, sha = _number(run.get("id")), _text(run.get("head_sha"))
    return [
        *([] if run_id is None else [(CHECK_RUN, f"{run_id}")]),
        *([] if sha is None else [(CHECK_RUN, "sha:" + sha.lower())]),
    ]


def keys_of(event: str, action: str | None, repo: str | None, payload: Mapping[str, Any]) -> tuple[Key, ...]:
    """The writes a delivery of `event` may echo (module docstring); a GraphQL node is keyed without its repository,
    which its write does not name."""
    keys: list[tuple[str, str]] = []
    if event == "issue_comment" and action == "created":
        number = _number(_obj(payload.get("issue")).get("number"))
        keys = [] if number is None else [(COMMENT, f"#{number}")]
    elif event in ("pull_request", "issues"):
        keys = _issue_keys(event, action, payload)
    elif event == "push":
        ref = _text(payload.get("ref"))
        keys = [] if ref is None else [(REF, ref)]
    elif event == "status":
        sha = _text(payload.get("sha"))
        keys = [] if sha is None else [(STATUS, sha.lower())]
    elif event == "check_run":
        keys = _check_keys(payload)
    elif event == "workflow_run":
        keys = _run_keys(action, payload)
    return tuple((family, "" if key.startswith("node:") else repo or "", key) for family, key in keys)


def arrival_of(
    event: str, action: str | None, repo: str | None, payload: Mapping[str, Any], received_at: datetime
) -> Arrival:
    """The arrival of one relayed delivery (`Echo.arrived`); its owner is its repository's."""
    owner = None if repo is None else repo.split("/", 1)[0]
    return Arrival(owner, received_at, keys_of(event, action, repo, payload))


def _errors(response: httpx.Response) -> bool:
    """Whether a GraphQL answer names errors (the mutation changed nothing); an answer not read names none."""
    try:
        content = response.content
    except httpx.ResponseNotRead:
        return False
    return b'"errors"' in content and bool(_json(content).get("errors"))


class Echo:
    """The figures of the hub process (module docstring); safe for the hub's threads and its event loop."""

    def __init__(self, clock: Callable[[], datetime] | None = None, max_open: int = MAX_OPEN) -> None:
        self.clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self._max_open = max_open
        self._lock = threading.Lock()
        self.on = False
        self._reset()

    def _reset(self) -> None:
        self._open: deque[_Open] = deque()
        self._pending = 0
        self._by_key: dict[Key, deque[_Open]] = {}
        self._early: OrderedDict[Key, datetime] = OrderedDict()
        self._owners: OrderedDict[str, datetime] = OrderedDict()
        self._frontier: datetime | None = None
        self._writes: dict[tuple[str, str, str], int] = {}
        self._seconds: dict[str, list[float]] = {}
        self._buckets: dict[str, list[int]] = {}
        self._overdue: dict[str, int] = {}
        self.dropped = 0

    def switch(self, on: bool) -> None:
        """The switch `github_write_echo` of this pass: off drops every open write and every figure."""
        with self._lock:
            if not on:
                self._reset()
            self.on = on

    def started(self) -> datetime | None:
        """The time a request is sent, taken before it is sent; None while the switch is off."""
        return self.clock() if self.on else None

    def sent(self, exit_name: str, request: httpx.Request, response: httpx.Response, at: datetime | None) -> None:
        """A request of the hub that GitHub answered (`agent_hub.github_calls.counted`), sent at `at` (`started`): a
        write is recorded, anything else is left alone. Never raises: the measurement never reaches the request."""
        if at is None:
            return
        try:
            if request.method.upper() not in WRITE_METHODS or not 200 <= response.status_code < 300:
                return
            try:
                content = request.content
            except httpx.RequestNotRead:
                content = b""
            write = classify(request.method, request.url.path, content)
            if write is None or (_path(request.url.path) == "/graphql" and _errors(response)):
                return
            self.record(exit_name, write, at)
        except Exception:
            return

    def record(self, exit_name: str, write: Write, at: datetime) -> None:
        """One write of `exit_name` sent at `at`: counted `none` when its family expects no echo, settled at once by a
        delivery that waits for it, else open until its echo arrives or `judge` decides it."""
        with self._lock:
            if not self.on:
                return
            if write.family in SILENT:
                self._count(exit_name, write.family, NONE)
                return
            entry = _Open(exit_name, write, at)
            early = self._early.get(write.match)
            if early is not None and early >= at:
                del self._early[write.match]
                self._settle(entry, early)
                return
            if self._pending >= self._max_open:
                self.dropped += 1
                return
            self._open.append(entry)
            self._pending += 1
            self._by_key.setdefault(write.match, deque()).append(entry)

    def arrived(self, arrival: Arrival | None) -> None:
        """A delivery the relay handed on (module docstring): each of its keys settles the oldest open write sent before
        the delivery was stored, or waits `EARLY_SECONDS` for a write not recorded yet."""
        if arrival is None:
            return
        with self._lock:
            if not self.on:
                return
            at = arrival.received_at
            if arrival.owner is not None:
                self._owners.pop(arrival.owner, None)
                self._owners[arrival.owner] = at
                if len(self._owners) > MAX_OWNERS:
                    self._owners.popitem(last=False)
            self._frontier = at if self._frontier is None else max(self._frontier, at)
            for key in arrival.keys:
                if not self._match(key, at):
                    self._early.pop(key, None)
                    self._early[key] = at
                    if len(self._early) > MAX_EARLY:
                        self._early.popitem(last=False)

    def _match(self, key: Key, at: datetime) -> bool:
        waiting = self._by_key.get(key)
        if waiting is None or waiting[0].sent_at > at:
            return False
        entry = waiting.popleft()
        if not waiting:
            del self._by_key[key]
        self._pending -= 1
        self._settle(entry, at)
        return True

    def _settle(self, entry: _Open, at: datetime) -> None:
        entry.done = True
        seconds = max((at - entry.sent_at).total_seconds(), 0.0)
        family = entry.write.family
        self._count(entry.exit, family, ECHOED if seconds <= MISSING_SECONDS else LATE)
        total = self._seconds.setdefault(family, [0.0, 0.0])
        total[0] += seconds
        total[1] += 1
        counts = self._buckets.setdefault(family, [0] * len(BUCKETS))
        for index, bound in enumerate(BUCKETS):
            if seconds <= bound:
                counts[index] += 1

    def _count(self, exit_name: str, family: str, outcome: str) -> None:
        key = (exit_name, family, outcome)
        self._writes[key] = self._writes.get(key, 0) + 1

    def judge(self, now: datetime, caught_up: bool) -> None:
        """Decide the open writes on the relay's frontier (module docstring): `now` when the pass found nothing more to
        hand on (`caught_up`), else the arrival of the newest delivery it handed on. A write sent more than
        `MAX_AGE_SECONDS` before the frontier without its echo is `missing`, or `unhooked` when its owner sent nothing
        in `HOOKED_SECONDS`; the writes overdue by more than `MISSING_SECONDS` are counted per family."""
        with self._lock:
            if not self.on:
                return
            if caught_up:
                self._frontier = now if self._frontier is None else max(self._frontier, now)
            frontier = self._frontier
            if frontier is None:
                return
            decided = frontier - timedelta(seconds=MAX_AGE_SECONDS)
            while self._open and (self._open[0].done or self._open[0].sent_at < decided):
                entry = self._open.popleft()
                if not entry.done:
                    self._decide(entry, frontier)
            overdue = frontier - timedelta(seconds=MISSING_SECONDS)
            self._overdue = {}
            for entry in self._open:
                if not entry.done and entry.sent_at < overdue:
                    self._overdue[entry.write.family] = self._overdue.get(entry.write.family, 0) + 1
            early = frontier - timedelta(seconds=EARLY_SECONDS)
            while self._early and next(iter(self._early.values())) < early:
                self._early.popitem(last=False)

    def _decide(self, entry: _Open, frontier: datetime) -> None:
        """An open write without its echo at the end of its window: `missing` or `unhooked` (`judge`); it is the oldest
        open write of its key, so it leaves the front of its key's queue."""
        entry.done = True
        self._pending -= 1
        key = entry.write.match
        waiting = self._by_key[key]
        waiting.popleft()
        if not waiting:
            del self._by_key[key]
        owner = entry.write.owner
        heard = None if owner is None else self._owners.get(owner)
        hooked = owner is None or (heard is not None and heard >= frontier - timedelta(seconds=HOOKED_SECONDS))
        self._count(entry.exit, entry.write.family, MISSING if hooked else UNHOOKED)

    def open_count(self) -> int:
        """The writes waiting for their echo."""
        with self._lock:
            return self._pending

    def writes(self) -> dict[tuple[str, str, str], int]:
        """A copy of the counted writes by `(exit, family, outcome)`."""
        with self._lock:
            return dict(self._writes)

    def lines(self) -> list[str]:
        """The figures in the Prometheus text format (module docstring); none while the switch is off."""
        with self._lock:
            if not self.on:
                return []
            writes = sorted(self._writes.items())
            seconds = {family: list(total) for family, total in self._seconds.items()}
            buckets = {family: list(counts) for family, counts in self._buckets.items()}
            overdue, pending, dropped = dict(self._overdue), self._pending, self.dropped
        rows = [
            f"# HELP {WRITES_NAME} The hub's own writes at GitHub by exit, family and the outcome of their echo"
            " (echoed, late, missing, unhooked, none; ADR-2032 S1b).",
            f"# TYPE {WRITES_NAME} counter",
            *(f'{WRITES_NAME}{{exit="{e}",family="{f}",outcome="{o}"}} {n}' for (e, f, o), n in writes),
            f"# HELP {SECONDS_NAME} Seconds from a write of the hub to the delivery that echoes it, by family"
            " (ADR-2032 S1b).",
            f"# TYPE {SECONDS_NAME} histogram",
        ]
        for family in sorted(seconds):
            total, count = seconds[family]
            rows.extend(
                f'{SECONDS_NAME}_bucket{{family="{family}",le="{bound}"}} {n}'
                for bound, n in zip(BUCKETS, buckets[family], strict=True)
            )
            rows.append(f'{SECONDS_NAME}_bucket{{family="{family}",le="+Inf"}} {int(count)}')
            rows.append(f'{SECONDS_NAME}_sum{{family="{family}"}} {round(total, 3)}')
            rows.append(f'{SECONDS_NAME}_count{{family="{family}"}} {int(count)}')
        return [
            *rows,
            f"# HELP {OVERDUE_NAME} Open writes of the hub whose echo is overdue by more than {MISSING_SECONDS} s, by"
            " family (signal 4, ADR-2032 S1b).",
            f"# TYPE {OVERDUE_NAME} gauge",
            *(f'{OVERDUE_NAME}{{family="{family}"}} {overdue.get(family, 0)}' for family in ECHOING),
            f"# HELP {OPEN_NAME} Writes of the hub waiting for their echo (ADR-2032 S1b).",
            f"# TYPE {OPEN_NAME} gauge",
            f"{OPEN_NAME} {pending}",
            f"# HELP {DROPPED_NAME} Writes of the hub not matched because {MAX_OPEN} were open (ADR-2032 S1b).",
            f"# TYPE {DROPPED_NAME} counter",
            f"{DROPPED_NAME} {dropped}",
        ]


ECHO = Echo()
"""The figures of the hub process (`Echo`)."""
