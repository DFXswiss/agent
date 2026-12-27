"""The echo of the hub's own writes at GitHub, measured in comparison only (ADR-2032 package S1b, signal 4 of section
5.1 of `docs/platform/github-request-inventory.md`).

A write the platform makes at GitHub comes back as a delivery of its webhooks: a comment as `issue_comment`, a label or
a text change as `pull_request` (or `issues`), a ref update as `push`, a status as `status`, a check run as
`check_run`, a dispatch as `workflow_run`, a merge as `pull_request` `closed`. This module matches each write of the
hub to the delivery that echoes it and measures how long the echo takes and how often it is missing. It switches no
read off and feeds no health, gate or decision: a later package may take a state from the delivery instead of reading
GitHub again after a write only once these figures show that the echo holds (plan section 8, S1).

Which writes: every write the hub itself sends, at the one place every request of the hub leaves, the clients of S0's
exits (`agent_hub.github_calls.counted` hands each answered request to `Echo.sent`). A write is known by what its
request and GitHub's answer name (`classify`). An answer the caller reads as a stream (the provider of "DFX Agent",
`dfx_app.provider.DfxAppProvider._exchange`, and the reader App, `pulls.github_app`) is not read here: the write waits,
tied weakly to its answer, until the caller has read the body itself and hands it over (`Echo.read`); nothing is
buffered and the caller receives exactly what it would without the echo. A write whose streamed answer is never read
to its end is counted nowhere. A session's write runs on a device, and its parameters and result travel sealed
(`agent_hub.operations.register`), so the hub cannot know its object and none is measured here: those writes stay
bounded by the reader's reconciliation of ADR-1137 as before (plan section 8, S1).

What a write and a delivery are matched by - what both of them name (`classify`, `keys_of`):

- a comment by its ID, from GitHub's answer, against `comment.id`;
- a label by the label's name and the action (`labeled` for an added, `unlabeled` for a removed one);
- a text change (a `PATCH` of a pull request or issue) by what its body changes: `edited` for a title, text or base,
  `closed` or `reopened` for a state, and a label delivery only when the `PATCH` carried labels; a merged `closed` is
  the merge's echo, never a text change's;
- a merge by the pull request's number with `merged`; Ready and draft by the pull request's node;
- a ref update by the ref and the commit it was set to (`after`, or `deleted`);
- a status by its ID from the answer, else by its commit and context;
- a check run by its ID (from the path or the answer), else by its commit and name;
- a dispatch by the workflow (its file or ID) and the branch, only for a run of the event `workflow_dispatch`; a re-run
  by the run with the action `requested`, a cancel by the run `completed` as `cancelled`.

A label's name is compared without its case (GitHub matches labels so and sends the repository's spelling). A write
is read from its request's raw path, and every part taken from it is decoded exactly once: a label's name
(`area%2Fhub` is the label `area/hub`) and a ref's name (`heads/f%C3%BCr` is `heads/für`, `heads/a%23b` is
`heads/a#b`); every other part is digits, a hexadecimal SHA or a workflow file of `[A-Za-z0-9._-]`, which holds no
encoded character. Where GitHub's answer names no ID (a body that is no JSON object), a comment falls back to its
issue's number.

Whose delivery: a delivery settles a write only when its `sender` is the account the write's exit writes as, its
actor (`Echo.actor`), so another account's action on the same object settles nothing. The hub learns an exit's actor
without a request of its own, from answers it gets anyway: `GET /app` of the provider's verification names the App's
slug, whose bot `<slug>[bot]` is the actor of the exit `dfx_app`; a comment's answer names its `user` and a status's
answer its `creator`, the actor of the exit that wrote it. The sender is not compared in these cases exactly:

- a write of an exit that has answered none of these since the hub started (or since the switch went on): today the
  exit `merge_writer`, whose merges and merge queue mutations name no actor in their answers - a merge's echo, the
  `closed` with `merged`, comes once per pull request, so no other account's delivery can be its echo - and every write
  of `dfx_app` before its first verification;
- a delivery without a `sender`;
- a cancel of a run: its echo, the run `completed` as `cancelled`, may name the run's starter as its sender rather than
  the account that cancelled it (`Write.any_sender`).

An exit writes as one actor; one that wrote as two accounts would be compared with the one it learned last. That the
echo's sender is the account that wrote is not verified for every family yet (V13 of
`github-request-inventory/webhook-facts.md`). A delivery that waits for its write's answer waits beside the deliveries
of other senders with the same key, so another account's delivery never pushes the own one out.

Which deliveries: the job `webhooks.relay` builds a delivery's arrival in the transaction of its step, from the payload
the relay parses there anyway, guarded so that a failure is counted and never reaches the step
(`agent_hub.webhooks.relay`), and hands it to `Echo.arrived` after the step's commit and after the step's reads went to
the pull reader. The time is the one the webhook route stored the delivery (`hub.github_delivery_raw.received_at`), so
the relay's own lag does not enter it. A delivery settles, of the open writes sent before it was stored, the one sent
first. A delivery the relay hands on before the answer of its write reached the hub waits `EARLY_SECONDS` for it. A
second copy of a delivery - the same event and action about the same object at the same update, as an `owner` and an
`app` hook of one owner both send it (ADR-2032 S2), each with its own delivery ID - settles nothing more (`identity`).

The outcome of a write, counted once (`OUTCOMES`): `echoed` within `MISSING_SECONDS`, `late` after that and within
`MAX_AGE_SECONDS`, `missing` when none came by then, `unhooked` when none came and no delivery of the write's owner
arrived in the last `HOOKED_SECONDS` (an owner without a hook expects no echo), `unseen` when another hub process
relayed deliveries this one did not see (below), and `none` for a write that expects no echo: a Git object (`git`),
the merge queue's mutations, since no ruleset of develop applies a queue (`queue`), and every other write (`other`),
for which the plan names no echo. A write that changes nothing (a label the pull request holds already, a pull request
that is ready already) is not told apart and counts `missing`, which the figures carry as noise. The time of a write
is taken before its request is sent; a write GitHub refused (no `2xx`, or a GraphQL answer with `errors`) changed
nothing and is not counted.

The owners the hub hears of are those of the deliveries this process relayed since its start, nothing read for it: so
a write to a hooked owner that sent nothing since the hub started, or nothing for more than `HOOKED_SECONDS`, counts
`unhooked`, not `missing`.

When "none came by then" holds is decided on the relay's frontier, not on the clock alone (`Echo.judge`): the arrival
of the newest delivery the relay handed on, or the time of a pass that found nothing more to hand on. So a relay that
falls behind makes no write `missing`, while a hook that sends nothing at all does, since each caught-up pass moves
the frontier. A second hub process on the same database may relay deliveries this one never sees: the echo keeps the
`seq` it relayed last, and when the next one is not the following `seq`, every open write sent before the delivery
that follows the gap is decided `unseen`, never `missing`; a pass that finds nothing more to hand on compares the
relay's position it read (`store.NEXT_RAW`, the same statement) with that `seq`, and a position past it decides every
open write `unseen` too.

The figures live in the hub process only, like S0's counter: no table, no statement, nothing in any request of the
Agent API; a restart starts them anew and drops the open writes, which are then counted nowhere. At most `MAX_OPEN`
writes are open; a write beyond is counted in `agent_hub_github_echo_dropped_total` and not matched. A failure of the
echo is counted and logged and never reaches the request, the relay or its step. The job `storage.textfile` writes
them every minute (`Echo.lines`), every series from zero while the switch is on:

- `agent_hub_github_echo_writes_total{exit,family,outcome}`: the counted writes, every exit with every family and its
  outcomes;
- `agent_hub_github_echo_seconds{family}`: a histogram of the time from a write to its echo (`echoed` and `late`);
- `agent_hub_github_echo_overdue{family}`: the open writes whose echo is overdue by more than `MISSING_SECONDS` at the
  last pass, signal 4 of the plan as a figure;
- `agent_hub_github_echo_open`, `agent_hub_github_echo_dropped_total` and
  `agent_hub_github_echo_failures_total{stage}`.

Everything runs only while the switch `github_write_echo` is on (`agent_hub.features`); the relay reads it each pass
(`Echo.switch`). Off, nothing is recorded, the open writes and the figures are dropped and no line is written.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import weakref
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote

import httpx

LOG = logging.getLogger("agent_hub.github_echo")
MISSING_SECONDS = 60
"""Signal 4 of the plan: an echo later than this is `late`, and an open write older than this is overdue."""
MAX_AGE_SECONDS = 300
"""The window of signal 4 (the own writes of the last 5 minutes): a write without its echo by then is decided; a
delivery's identity is kept as long, against its second copy."""
EARLY_SECONDS = 60
"""How long a delivery waits for the answer of the write it echoes (a write is recorded once GitHub answered it)."""
HOOKED_SECONDS = 86_400
"""An owner counts as hooked while a delivery that names it arrived within this time."""
MAX_OPEN = 10_000
"""Open writes kept at most; the plan measured about 650 write methods an hour for the whole platform."""
MAX_EARLY = 20_000
"""Keys of deliveries kept at most for a write whose answer has not arrived yet."""
MAX_SEEN = 20_000
"""Identities of deliveries kept at most against a second copy."""
MAX_OWNERS = 1_000
"""Owners kept at most as hooked; beyond, the one heard of longest ago is forgotten first."""
BUCKETS = (1, 2, 5, 10, 20, 30, 60, 120, 300)
"""The upper bounds of the histogram's buckets in seconds (`+Inf` beside them)."""
ECHOED, LATE, MISSING, UNHOOKED, UNSEEN, NONE = "echoed", "late", "missing", "unhooked", "unseen", "none"
DECIDED = (ECHOED, LATE, MISSING, UNHOOKED, UNSEEN)
"""The outcomes of a write that expects an echo."""
OUTCOMES = (*DECIDED, NONE)
"""The outcome of a counted write (module docstring)."""
COMMENT, LABELS, TEXT, READY, DRAFT, MERGE = "comment", "labels", "text", "ready", "draft", "merge"
REF, STATUS, CHECK_RUN, DISPATCH, RUN = "ref", "status", "check_run", "dispatch", "run"
ECHOING = (COMMENT, LABELS, TEXT, READY, DRAFT, MERGE, REF, STATUS, CHECK_RUN, DISPATCH, RUN)
"""The families of writes that expect an echo."""
GIT, QUEUE, OTHER = "git", "queue", "other"
SILENT = (GIT, QUEUE, OTHER)
"""The families of writes that expect no echo: counted `none` when sent."""
STAGES = ("sent", "read", "arrival", "switch", "arrived", "judge")
"""Where a failure of the echo is counted (`Echo.failed`)."""
WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
WRITES_NAME = "agent_hub_github_echo_writes_total"
SECONDS_NAME = "agent_hub_github_echo_seconds"
OVERDUE_NAME = "agent_hub_github_echo_overdue"
OPEN_NAME = "agent_hub_github_echo_open"
DROPPED_NAME = "agent_hub_github_echo_dropped_total"
FAILURES_NAME = "agent_hub_github_echo_failures_total"
Key = tuple[str, str, str]
"""What a write is matched by: its family, its repository (empty for a GraphQL node) and its object."""

_ENTERPRISE_PREFIX = "/api/v3"
_REPO_PATH = re.compile(r"^/repos/([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9._-]{1,100})(/.*)?$")
_COMMENTS = re.compile(r"^/issues/([0-9]{1,10})/comments$")
_LABELS = re.compile(r"^/issues/([0-9]{1,10})/labels$")
_LABEL = re.compile(r"^/issues/([0-9]{1,10})/labels/([^/]+)$")
_PATCHED = re.compile(r"^/(?:issues|pulls)/([0-9]{1,10})$")
_MERGE = re.compile(r"^/pulls/([0-9]{1,10})/merge$")
_STATUS = re.compile(r"^/statuses/([0-9a-fA-F]{40})$")
_CHECK_RUN = re.compile(r"^/check-runs/([0-9]{1,20})$")
_DISPATCH = re.compile(r"^/actions/workflows/([A-Za-z0-9._-]{1,100})/dispatches$")
_RUN = re.compile(r"^/actions/runs/([0-9]{1,20})/(cancel|rerun|rerun-failed-jobs|approve)$")
_REF = re.compile(r"^/git/(refs/.+)$")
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
_EDITED_FIELDS = ("title", "body", "base")
"""The fields of a `PATCH` of a pull request or issue that come back as `edited`."""


@dataclass(frozen=True)
class Write:
    """What a write is about: its family, repository (`owner/name` in lower case, None for a GraphQL node) and the
    objects any one of which its echo names (`classify`); a write without one expects no echo."""

    family: str
    repo: str | None = None
    keys: tuple[str, ...] = ()

    @property
    def matches(self) -> tuple[Key, ...]:
        return tuple((self.family, self.repo or "", key) for key in self.keys)

    @property
    def owner(self) -> str | None:
        return None if self.repo is None else self.repo.split("/", 1)[0]

    @property
    def any_sender(self) -> bool:
        """A cancel: its echo, the run `completed` as `cancelled`, may name the run's starter as its sender, not the
        account that cancelled it, so the sender is not compared (module docstring)."""
        return self.family == RUN and any(key.endswith(":cancelled") for key in self.keys)


@dataclass(frozen=True)
class Arrival:
    """A relayed delivery as the echo sees it: the owner it names, when the hub stored it, the keys of the writes it
    may echo (`keys_of`), its identity against a second copy (`identity`) and its `sender`'s login in lower case."""

    owner: str | None
    received_at: datetime
    keys: tuple[Key, ...]
    identity: str | None = None
    sender: str | None = None


@dataclass(eq=False)
class _Open:
    exit: str
    write: Write
    sent_at: datetime
    done: bool = False


def _path(path: str) -> str:
    return path[len(_ENTERPRISE_PREFIX) :] if path.startswith(_ENTERPRISE_PREFIX + "/") else path


def _obj(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _json(content: bytes | None) -> Mapping[str, Any]:
    if not content:
        return {}
    try:
        found = json.loads(content)
    except (ValueError, RecursionError):
        return {}
    return _obj(found)


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _number(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _branch(ref: str) -> str:
    return ref.removeprefix("refs/heads/")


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
    return Write(OTHER) if node is None else Write(family, None, ("node:" + node,))


def classify(method: str, path: str, content: bytes, answer: bytes | None = None) -> Write | None:
    """What a request of the hub writes at GitHub, from its method, path and body and GitHub's answer (module
    docstring): None for a read and for a request that changes no repository (the App's token exchange, every path
    below `/app`), else the write with its family and the objects its echo names."""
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
    repo, rest = f"{found.group(1)}/{found.group(2)}".lower(), found.group(3) or ""
    family, keys = _repository_write(method, rest, _json(content), _json(answer))
    return Write(family, repo, keys) if keys else Write(family if family in SILENT else OTHER, repo)


def _labels(body: Mapping[str, Any]) -> list[str]:
    """The label names of a body's `labels` (names, or objects with a `name`)."""
    found = body.get("labels")
    items = found if isinstance(found, list) else []
    names = (item if isinstance(item, str) else _obj(item).get("name") for item in items)
    return [name.lower() for name in names if isinstance(name, str) and name]


def _patched(number: str, body: Mapping[str, Any]) -> tuple[str, ...]:
    """The keys of a `PATCH` of a pull request or issue: what its body changes (module docstring)."""
    keys = [f"edited:#{number}"] if any(field in body for field in _EDITED_FIELDS) else []
    state = body.get("state")
    if state in ("closed", "open"):
        keys.append(f"{'closed' if state == 'closed' else 'reopened'}:#{number}")
    if "labels" in body:
        keys.append(f"labels:#{number}")
    return tuple(keys)


def _repository_write(  # noqa: PLR0911 - one answer per kind of write below a repository
    method: str, rest: str, body: Mapping[str, Any], answer: Mapping[str, Any]
) -> tuple[str, tuple[str, ...]]:
    """The family and keys of a write below a repository (`classify`); `rest` is its path below the repository."""
    answered = _number(answer.get("id"))
    if (found := _COMMENTS.fullmatch(rest)) and method == "POST":
        return COMMENT, (f"id:{answered}",) if answered else (f"#{found.group(1)}",)
    if (found := _LABELS.fullmatch(rest)) and method in ("POST", "PUT"):
        return LABELS, tuple(f"labeled:#{found.group(1)}:{name}" for name in _labels(body))
    if (found := _LABEL.fullmatch(rest)) and method == "DELETE":
        return LABELS, (f"unlabeled:#{found.group(1)}:{unquote(found.group(2)).lower()}",)
    if (found := _PATCHED.fullmatch(rest)) and method == "PATCH":
        return TEXT, _patched(found.group(1), body)
    if (found := _MERGE.fullmatch(rest)) and method == "PUT":
        return MERGE, (f"#{found.group(1)}",)
    if (found := _STATUS.fullmatch(rest)) and method == "POST":
        context = _text(body.get("context")) or "default"
        return STATUS, (f"id:{answered}",) if answered else (f"{found.group(1).lower()}:{context}",)
    if (found := _CHECK_RUN.fullmatch(rest)) and method == "PATCH":
        return CHECK_RUN, (f"id:{found.group(1)}",)
    if rest == "/check-runs" and method == "POST":
        sha, name = _text(body.get("head_sha")), _text(body.get("name"))
        fallback = (f"sha:{sha.lower()}:{name}",) if sha and name else ()
        return CHECK_RUN, (f"id:{answered}",) if answered else fallback
    if (found := _DISPATCH.fullmatch(rest)) and method == "POST":
        ref = _text(body.get("ref"))
        return DISPATCH, () if ref is None else (f"{found.group(1)}@{_branch(ref)}",)
    if (found := _RUN.fullmatch(rest)) and method == "POST":
        return RUN, (f"{found.group(1)}:{'cancelled' if found.group(2) == 'cancel' else 'requested'}",)
    return _ref_write(method, rest, body)


def _ref_write(method: str, rest: str, body: Mapping[str, Any]) -> tuple[str, tuple[str, ...]]:
    """A ref update (by the ref and the commit it is set to) or a Git object; anything else is `other`."""
    sha = _text(body.get("sha"))
    if (found := _REF.fullmatch(rest)) and method in ("PATCH", "DELETE"):
        after = "deleted" if method == "DELETE" else sha and sha.lower()
        return REF, () if after is None else (f"{unquote(found.group(1))}@{after}",)
    if rest == "/git/refs" and method == "POST":
        ref = _text(body.get("ref"))
        return REF, (f"{ref}@{sha.lower()}",) if ref and sha else ()
    if method == "POST" and _GIT_OBJECTS.fullmatch(rest) is not None:
        return GIT, ()
    return OTHER, ()


def _issue_keys(event: str, action: str | None, payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The keys of a `pull_request` or `issues` delivery (`keys_of`)."""
    item = _obj(payload.get("pull_request" if event == "pull_request" else "issue"))
    keys: list[tuple[str, str]] = []
    number = _number(item.get("number")) or _number(payload.get("number"))
    merged = event == "pull_request" and item.get("merged") is True
    if number is not None:
        label = _text(_obj(payload.get("label")).get("name"))
        label = None if label is None else label.lower()  # GitHub matches labels without case
        if action in ("labeled", "unlabeled"):
            keys.append((TEXT, f"labels:#{number}"))
            if label is not None:
                keys.append((LABELS, f"{action}:#{number}:{label}"))
        elif action == "closed" and merged:
            keys.append((MERGE, f"#{number}"))
        elif action in ("edited", "closed", "reopened"):
            keys.append((TEXT, f"{action}:#{number}"))
    node = _text(item.get("node_id"))
    if event == "pull_request" and node is not None and action in ("ready_for_review", "converted_to_draft"):
        keys.append((READY if action == "ready_for_review" else DRAFT, "node:" + node))
    return keys


def _run_keys(action: str | None, payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The keys of a `workflow_run` delivery (`keys_of`): a re-run by its run `requested`, a cancel by its run
    `completed` as `cancelled`, and a dispatch by the workflow and branch of a new run of `workflow_dispatch`."""
    run = _obj(payload.get("workflow_run"))
    keys: list[tuple[str, str]] = []
    run_id = _number(run.get("id"))
    if run_id is not None and action == "requested":
        keys.append((RUN, f"{run_id}:requested"))
    if run_id is not None and action == "completed" and run.get("conclusion") == "cancelled":
        keys.append((RUN, f"{run_id}:cancelled"))
    branch = _text(run.get("head_branch"))
    if action == "requested" and run.get("event") == "workflow_dispatch" and branch is not None:
        path = _text(run.get("path"))
        if path is not None:
            keys.append((DISPATCH, f"{path.rsplit('/', 1)[-1]}@{branch}"))
        workflow = _number(run.get("workflow_id"))
        if workflow is not None:
            keys.append((DISPATCH, f"{workflow}@{branch}"))
    return keys


def _status_keys(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    status_id, sha, context = _number(payload.get("id")), _text(payload.get("sha")), _text(payload.get("context"))
    keys = [] if status_id is None else [(STATUS, f"id:{status_id}")]
    return keys if sha is None or context is None else [*keys, (STATUS, f"{sha.lower()}:{context}")]


def _check_keys(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    run = _obj(payload.get("check_run"))
    run_id, sha, name = _number(run.get("id")), _text(run.get("head_sha")), _text(run.get("name"))
    keys = [] if run_id is None else [(CHECK_RUN, f"id:{run_id}")]
    return keys if sha is None or name is None else [*keys, (CHECK_RUN, f"sha:{sha.lower()}:{name}")]


def _push_keys(payload: Mapping[str, Any]) -> list[tuple[str, str]]:
    ref, after = _text(payload.get("ref")), _text(payload.get("after"))
    if ref is None:
        return []
    if payload.get("deleted") is True:
        return [(REF, f"{ref}@deleted")]
    return [] if after is None else [(REF, f"{ref}@{after.lower()}")]


def keys_of(event: str, action: str | None, repo: str | None, payload: Mapping[str, Any]) -> tuple[Key, ...]:
    """The writes a delivery of `event` may echo, by what both name (module docstring); a GraphQL node is keyed without
    its repository, which its write does not name."""
    keys: list[tuple[str, str]] = []
    if event == "issue_comment" and action == "created":
        comment_id = _number(_obj(payload.get("comment")).get("id"))
        number = _number(_obj(payload.get("issue")).get("number"))
        keys = [(COMMENT, f"id:{comment_id}")] if comment_id else []
        keys += [(COMMENT, f"#{number}")] if number else []
    elif event in ("pull_request", "issues"):
        keys = _issue_keys(event, action, payload)
    elif event == "push":
        keys = _push_keys(payload)
    elif event == "status":
        keys = _status_keys(payload)
    elif event == "check_run":
        keys = _check_keys(payload)
    elif event == "workflow_run":
        keys = _run_keys(action, payload)
    return tuple((family, "" if key.startswith("node:") else repo or "", key) for family, key in keys)


def _stamp(item: Mapping[str, Any], *fields: str) -> str | None:
    """The object's own ID and the given fields of it as one text, None without the ID."""
    object_id = item.get("id")
    if not isinstance(object_id, int | str) or isinstance(object_id, bool):
        return None
    return ":".join(str(part) for part in (object_id, *(item.get(field) for field in fields)))


def identity(event: str, action: str | None, payload: Mapping[str, Any]) -> str | None:
    """What makes two copies of a delivery the same delivery across hooks (module docstring): the event, the action,
    the object's identity and its update; None where the payload names no object."""
    if event == "push":
        ref, before, after = payload.get("ref"), payload.get("before"), payload.get("after")
        stamp = None if not isinstance(ref, str) else f"{ref}:{before}:{after}"
    elif event == "status":
        stamp = _stamp(payload, "state", "updated_at")
    elif event == "issue_comment":
        stamp = _stamp(_obj(payload.get("comment")), "updated_at")
    elif event in ("pull_request", "issues"):
        item = _stamp(_obj(payload.get("pull_request" if event == "pull_request" else "issue")), "updated_at")
        label = _obj(payload.get("label")).get("name")
        stamp = None if item is None else f"{item}:{label}"
    elif event == "check_run":
        stamp = _stamp(_obj(payload.get("check_run")), "status", "conclusion", "started_at", "completed_at")
    elif event == "workflow_run":
        stamp = _stamp(_obj(payload.get("workflow_run")), "run_attempt", "status", "updated_at")
    else:
        stamp = None
    return None if stamp is None else f"{event}:{action}:{stamp}"


def arrival_of(
    event: str, action: str | None, repo: str | None, payload: Mapping[str, Any], received_at: datetime
) -> Arrival:
    """The arrival of one relayed delivery (`Echo.arrived`); its owner is its repository's."""
    owner = None if repo is None else repo.split("/", 1)[0]
    keys, same = keys_of(event, action, repo, payload), identity(event, action, payload)
    return Arrival(owner, received_at, keys, same, _login(payload.get("sender")))


def _login(value: Any) -> str | None:
    """The login of a user object in lower case, None without one."""
    login = _text(_obj(value).get("login"))
    return None if login is None else login.lower()


def _errors(content: bytes) -> bool:
    """Whether a GraphQL answer names errors (the mutation changed nothing)."""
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
        self._open: list[_Open] = []
        self._pending = 0
        self._by_key: dict[Key, list[_Open]] = {}
        self._early: OrderedDict[tuple[Key, str | None], datetime] = OrderedDict()
        self._senders: dict[Key, dict[str | None, None]] = {}
        self._actors: dict[str, str] = {}
        self._seen: OrderedDict[str, datetime] = OrderedDict()
        self._owners: OrderedDict[str, datetime] = OrderedDict()
        self._streamed: weakref.WeakKeyDictionary[httpx.Response, tuple[str, datetime]] = weakref.WeakKeyDictionary()
        self._frontier: datetime | None = None
        self._last_seq: int | None = None
        self._writes: dict[tuple[str, str, str], int] = {}
        self._seconds: dict[str, list[float]] = {}
        self._buckets: dict[str, list[int]] = {}
        self._overdue: dict[str, int] = {}
        self._failures: dict[str, int] = {}
        self.dropped = 0

    def switch(self, on: bool) -> None:
        """The switch `github_write_echo` of this pass: off drops every open write and every figure."""
        with self._lock:
            if not on:
                self._reset()
            self.on = on

    def failed(self, stage: str, error: BaseException) -> None:
        """A failure of the echo at `stage` (`STAGES`): counted and logged, never raised."""
        with self._lock:
            self._failures[stage] = self._failures.get(stage, 0) + 1
        LOG.warning("github_echo stage=%s failed (%s)", stage, type(error).__name__)

    def started(self) -> datetime | None:
        """The time a request is sent, taken before it is sent; None while the switch is off."""
        return self.clock() if self.on else None

    def sent(self, exit_name: str, request: httpx.Request, response: httpx.Response, at: datetime | None) -> None:
        """A request of the hub that GitHub answered (`agent_hub.github_calls.counted`), sent at `at` (`started`): a
        write with its answer is recorded, and `GET /app` names the actor of the exit; one whose answer the caller
        still streams waits for `read`; anything else is left alone. Never raises: the measurement never reaches the
        request."""
        if at is None:
            return
        try:
            method = request.method.upper()
            learns = method == "GET" and _path(request.url.path) == "/app"
            if (method not in WRITE_METHODS and not learns) or not 200 <= response.status_code < 300:
                return
            try:
                answer = response.content
            except httpx.ResponseNotRead:
                with self._lock:
                    self._streamed[response] = (exit_name, at)
                return
            self._answered(exit_name, request, answer, at)
        except Exception as error:
            self.failed("sent", error)

    def read(self, response: httpx.Response, body: bytes) -> None:
        """The body of a streamed answer, as its caller read it (module docstring): a write that waited for it is
        recorded now. Never raises, and never touches the answer."""
        try:
            with self._lock:
                waiting = self._streamed.pop(response, None)
            if waiting is not None:
                self._answered(waiting[0], response.request, body, waiting[1])
        except Exception as error:
            self.failed("read", error)

    def _answered(self, exit_name: str, request: httpx.Request, answer: bytes, at: datetime) -> None:
        """A request's answer (`sent`, `read`): `GET /app` names the exit's actor, the App's bot (`<slug>[bot]`); a
        write is classified by its raw path, decoded once by `classify`, and a comment's `user` or a status's
        `creator` in its answer names the exit's actor too."""
        if request.method.upper() == "GET":  # `GET /app`, the one read `sent` hands on
            slug = _text(_json(answer).get("slug"))
            if slug is not None:
                self.actor(exit_name, f"{slug}[bot]")
            return
        try:
            content = request.content
        except httpx.RequestNotRead:
            content = b""
        path = request.url.raw_path.decode("ascii", "replace").split("?", 1)[0]
        write = classify(request.method, path, content, answer)
        if write is None or (_path(path) == "/graphql" and _errors(answer)):
            return
        named = {COMMENT: "user", STATUS: "creator"}.get(write.family)
        actor = None if named is None else _login(_json(answer).get(named))
        if actor is not None:
            self.actor(exit_name, actor)
        self.record(exit_name, write, at)

    def actor(self, exit_name: str, login: str) -> None:
        """The account the writes of `exit_name` are made as (module docstring), in lower case."""
        with self._lock:
            if self.on:
                self._actors[exit_name] = login.lower()

    def _from(self, exit_name: str, write: Write, sender: str | None) -> bool:
        """Whether a delivery of `sender` may echo `write` of `exit_name`: its actor's own, or the actor or the sender
        is not known, or the write is a cancel (`Write.any_sender`)."""
        actor = self._actors.get(exit_name)
        return actor is None or sender is None or sender == actor or write.any_sender

    def _wait(self, key: Key, sender: str | None, at: datetime) -> None:
        """A delivery of `sender` with `key` that settled nothing waits `EARLY_SECONDS`, beside those of other senders
        with the same key; at most `MAX_EARLY` wait, the oldest forgotten first."""
        found = (key, sender)
        self._early.pop(found, None)
        self._early[found] = at
        self._senders.setdefault(key, {})[sender] = None
        if len(self._early) > MAX_EARLY:
            self._forget(next(iter(self._early)))

    def _forget(self, found: tuple[Key, str | None]) -> None:
        del self._early[found]
        senders = self._senders[found[0]]
        del senders[found[1]]
        if not senders:
            del self._senders[found[0]]

    def record(self, exit_name: str, write: Write, at: datetime) -> None:
        """One write of `exit_name` sent at `at`: counted `none` when it expects no echo, settled at once by the
        earliest delivery of its actor that waits for it, else open until its echo arrives or `judge` decides it."""
        with self._lock:
            if not self.on:
                return
            if not write.keys:
                self._count(exit_name, write.family, NONE)
                return
            entry = _Open(exit_name, write, at)
            early = [
                (self._early[(key, sender)], (key, sender))
                for key in write.matches
                for sender in self._senders.get(key, ())
                if self._early[(key, sender)] >= at and self._from(exit_name, write, sender)
            ]
            if early:
                when, found = min(early, key=lambda item: item[0])
                self._forget(found)
                self._settle(entry, when)
                return
            if self._pending >= self._max_open:
                self.dropped += 1
                return
            self._open.append(entry)
            self._pending += 1
            for key in write.matches:
                self._by_key.setdefault(key, []).append(entry)

    def arrived(self, seq: int, received_at: datetime | None, arrival: Arrival | None) -> None:
        """The relayed delivery `seq`, stored at `received_at` (module docstring): its keys settle, each, the open
        write sent first before it was stored, or wait `EARLY_SECONDS` for a write not recorded yet; a second copy of
        a delivery settles nothing; a `seq` that does not follow the one relayed before decides every open write sent
        up to this delivery `unseen`."""
        with self._lock:
            if not self.on:
                return
            gap = self._last_seq is not None and seq != self._last_seq + 1
            self._last_seq = seq
            if arrival is not None:
                self._arrive(arrival)
            if gap and received_at is not None:
                for entry in list(self._open):
                    if not entry.done and entry.sent_at <= received_at:
                        self._decide(entry, UNSEEN)

    def _arrive(self, arrival: Arrival) -> None:
        at = arrival.received_at
        if arrival.owner is not None:
            self._owners.pop(arrival.owner, None)
            self._owners[arrival.owner] = at
            if len(self._owners) > MAX_OWNERS:
                self._owners.popitem(last=False)
        self._frontier = at if self._frontier is None else max(self._frontier, at)
        if arrival.identity is not None:
            if arrival.identity in self._seen:
                return
            self._seen[arrival.identity] = at
            if len(self._seen) > MAX_SEEN:
                self._seen.popitem(last=False)
        for key in arrival.keys:
            if not self._match(key, at, arrival.sender):
                self._wait(key, arrival.sender, at)

    def _match(self, key: Key, at: datetime, sender: str | None) -> bool:
        """Settle, of the open writes of `key` sent by `at` whose actor `sender` may be (`_from`), the one sent
        first."""
        candidates = [
            entry
            for entry in self._by_key.get(key, ())
            if entry.sent_at <= at and self._from(entry.exit, entry.write, sender)
        ]
        if not candidates:
            return False
        entry = min(candidates, key=lambda item: item.sent_at)
        self._drop(entry)
        self._settle(entry, at)
        return True

    def _drop(self, entry: _Open) -> None:
        """Take an open write out of the queue of each of its keys, by identity."""
        entry.done = True
        self._pending -= 1
        for key in entry.write.matches:
            waiting = [item for item in self._by_key[key] if item is not entry]
            if waiting:
                self._by_key[key] = waiting
            else:
                del self._by_key[key]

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

    def _decide(self, entry: _Open, outcome: str) -> None:
        self._drop(entry)
        self._count(entry.exit, entry.write.family, outcome)

    def _count(self, exit_name: str, family: str, outcome: str) -> None:
        key = (exit_name, family, outcome)
        self._writes[key] = self._writes.get(key, 0) + 1

    def judge(self, now: datetime, caught_up: bool, position: int | None = None) -> None:
        """Decide the open writes on the relay's frontier (module docstring): `now` when the pass found nothing more to
        hand on (`caught_up`), else the arrival of the newest delivery it handed on. A caught-up pass names the relay's
        `position`: past the `seq` this process relayed last, another process handed deliveries on, and every open
        write is decided `unseen` first. A write sent more than `MAX_AGE_SECONDS` before the frontier without its echo
        is `missing`, or `unhooked` when its owner sent nothing in `HOOKED_SECONDS`; the writes overdue by more than
        `MISSING_SECONDS` are counted per family."""
        with self._lock:
            if not self.on:
                return
            if position is not None:
                self._reached(position, now)
            if caught_up:
                self._frontier = now if self._frontier is None else max(self._frontier, now)
            frontier = self._frontier
            if frontier is None:
                return
            decided = frontier - timedelta(seconds=MAX_AGE_SECONDS)
            overdue = frontier - timedelta(seconds=MISSING_SECONDS)
            self._overdue = {}
            for entry in self._open:
                if entry.done:
                    continue
                if entry.sent_at < decided:
                    self._decide(entry, MISSING if self._hooked(entry.write, frontier) else UNHOOKED)
                elif entry.sent_at < overdue:
                    self._overdue[entry.write.family] = self._overdue.get(entry.write.family, 0) + 1
            self._open = [entry for entry in self._open if not entry.done]
            waited = frontier - timedelta(seconds=EARLY_SECONDS)
            while self._early and next(iter(self._early.values())) < waited:
                self._forget(next(iter(self._early)))
            kept = frontier - timedelta(seconds=MAX_AGE_SECONDS)
            while self._seen and next(iter(self._seen.values())) < kept:
                self._seen.popitem(last=False)

    def _reached(self, position: int, now: datetime) -> None:
        """The relay's position a caught-up pass read (`judge`): past the `seq` this process relayed last, another
        process handed deliveries on, so every open write sent by `now` is `unseen`."""
        if self._last_seq is not None and position > self._last_seq:
            for entry in self._open:
                if not entry.done and entry.sent_at <= now:
                    self._decide(entry, UNSEEN)
        self._last_seq = position if self._last_seq is None else max(self._last_seq, position)

    def _hooked(self, write: Write, frontier: datetime) -> bool:
        owner = write.owner
        if owner is None:  # a node names no owner: the hub writes only to repositories it reads
            return True
        heard = self._owners.get(owner)
        return heard is not None and heard >= frontier - timedelta(seconds=HOOKED_SECONDS)

    def open_count(self) -> int:
        """The writes waiting for their echo."""
        with self._lock:
            return self._pending

    def writes(self) -> dict[tuple[str, str, str], int]:
        """A copy of the counted writes by `(exit, family, outcome)`."""
        with self._lock:
            return dict(self._writes)

    def lines(self, exits: Iterable[str] | None = None) -> list[str]:
        """The figures in the Prometheus text format (module docstring), every series from zero; none while the switch
        is off. `exits` are the exits of `agent_hub.github_calls` (`EXITS`) unless named."""
        if exits is None:
            from agent_hub.github_calls import EXITS  # noqa: PLC0415 - that module hands its writes to this one

            exits = EXITS
        with self._lock:
            if not self.on:
                return []
            writes = dict(self._writes)
            seconds = {family: list(total) for family, total in self._seconds.items()}
            buckets = {family: list(counts) for family, counts in self._buckets.items()}
            overdue, pending, dropped = dict(self._overdue), self._pending, self.dropped
            failures = dict(self._failures)
        grid = {
            (exit_name, family, outcome): 0
            for exit_name in exits
            for family in (*ECHOING, *SILENT)
            for outcome in (DECIDED if family in ECHOING else (NONE,))
        }
        rows = [
            f"# HELP {WRITES_NAME} The hub's own writes at GitHub by exit, family and the outcome of their echo"
            " (echoed, late, missing, unhooked, unseen, none; ADR-2032 S1b).",
            f"# TYPE {WRITES_NAME} counter",
            *(
                f'{WRITES_NAME}{{exit="{e}",family="{f}",outcome="{o}"}} {n}'
                for (e, f, o), n in sorted({**grid, **writes}.items())
            ),
            f"# HELP {SECONDS_NAME} Seconds from a write of the hub to the delivery that echoes it, by family"
            " (ADR-2032 S1b).",
            f"# TYPE {SECONDS_NAME} histogram",
        ]
        for family in ECHOING:
            total, count = seconds.get(family, [0.0, 0.0])
            rows.extend(
                f'{SECONDS_NAME}_bucket{{family="{family}",le="{bound}"}} {n}'
                for bound, n in zip(BUCKETS, buckets.get(family, [0] * len(BUCKETS)), strict=True)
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
            f"# HELP {FAILURES_NAME} Failures of the echo of the hub's writes by stage; none reached a request or the"
            " relay (ADR-2032 S1b).",
            f"# TYPE {FAILURES_NAME} counter",
            *(f'{FAILURES_NAME}{{stage="{stage}"}} {failures.get(stage, 0)}' for stage in STAGES),
        ]


ECHO = Echo()
"""The figures of the hub process (`Echo`)."""
