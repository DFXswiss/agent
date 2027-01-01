"""What a stored delivery of a check run, a commit status or a workflow run says to the mirror (ADR-2032 S4; plan
sections 4.1 and 8 "S4", webhook-facts.md tables E and F). Pure functions, no database.

`read_all(event, payload, enabled=...)` gives the facts of one delivery: S3a's (`agent_hub.ghmirror.facts.read`), and
while the switch `github_mirror_checks_model` is on (`enabled`) the one fact of a `check_run`, `status` or
`workflow_run` (`CheckFacts`), for the actions `ACTIONS` names; off, these events are skipped as S3a skipped them. Both
hook kinds bring these events with different actions (cap 10: an organization's webhook brings `check_run` only as
`created` and `completed`, the App's webhook also `rerequested` and `requested_action`), and every action's payload
carries the whole object, so every documented action is projected and the order rules decide. A `check_suite` and a
`workflow_job` are skipped: no reader of the hub reads them.

Only the fields a reader of the hub reads are kept (the pull reader's rollup, the merge facts and the rules of
`agent_hub.automerge`): of a check run its name, suite, App, status and conclusion; of a status its context, state and
the account that posted it; of a workflow run its attempt, workflow file, check suite, status, conclusion, the pull
requests it names, its creation time and where it comes from: its event (read by `agent_hub.prflow.cistatus` too), its
branch, its head repository and, when it names exactly one pull request, the head and base commit it names for it
(`agent_hub.ghmirror.runs`). Texts are no facts: a run's output, a status's description, every URL.

**The rank** of a status (`RANK`): requested 0, pending and waiting 1, queued 2, in_progress 3, completed 4. A status
GitHub adds later has no rank: the payload is refused as `field_missing` with the field `<object>.status`. So is a check
run that names a check suite out of form (`check_run.check_suite.id`): kept as none it would pass for a run GitHub names
no suite of, which the rules judge more mildly (`agent_hub.automerge.hubfacts.ODD_SUITE`).

**The order key** (`Fact.order`, compared before the digest; `agent_hub.ghmirror.checkstore.decide`): a check run its
rank, then `as_of` (`completed_at`, else `started_at`, else its suite's `updated_at`); a workflow run, one row per run
and attempt, its rank, then `as_of` (`updated_at`). A status is written once: GitHub never changes a status, a new one
has a new ID. A reason of a workflow run names its run and attempt as its object (`reason_object`), as its row is keyed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.dfx_app import display
from agent_hub.ghmirror import reviews
from agent_hub.ghmirror.facts import (
    ACTION_RE,
    Facts,
    Missing,
    _id,
    _need,
    _number,
    _obj,
    _sha,
    _text,
    _time,
    repository,
)
from agent_hub.ghmirror.facts import named as facts_named
from agent_hub.ghmirror.facts import read as facts_read

RANK: Mapping[str, int] = {
    "requested": 0,
    "pending": 1,
    "waiting": 1,
    "queued": 2,
    "in_progress": 3,
    "completed": 4,
}
"""The rank of a check run's or a workflow run's status (module docstring)."""
STATUS_STATES = frozenset({"pending", "success", "failure", "error"})
"""The states of a commit status."""
ACTIONS: Mapping[str, frozenset[str] | None] = {
    "check_run": frozenset({"created", "completed", "rerequested", "requested_action"}),
    "status": None,
    "workflow_run": frozenset({"requested", "in_progress", "completed"}),
}
"""The events of S4 and their documented actions (webhook-facts.md tables E and F); `status` has none."""
EVENTS = frozenset(ACTIONS)
NAME_BYTES = 1024
"""The longest name of a check run, a context or a workflow file the mirror keeps, in UTF-8 bytes."""
LOGIN_BYTES = 100
ATTEMPTS = 1_000
"""The attempts of a workflow run the mirror keeps apart, 1 to 999 (GitHub allows far fewer re-runs); a reason of a
workflow run names its run and attempt as one number (`reason_object`)."""
RUN_ID_MAX = (2**63 - 1) // ATTEMPTS - 1
"""The largest workflow run ID whose reasons fit `gh_sync_reason.object_id` (a bigint); GitHub's are far below it."""


@dataclass(frozen=True)
class CheckRunFact:
    """A check run (`hub.gh_check_run`)."""

    id: int
    repository_id: int
    head_sha: str
    name: str
    suite_id: int | None
    app_id: int | None
    app_slug: str | None
    status: str
    conclusion: str | None
    as_of: datetime

    @property
    def order(self) -> tuple[Any, ...]:
        return (RANK[self.status], self.as_of)


@dataclass(frozen=True)
class StatusFact:
    """A commit status (`hub.gh_status`), written once."""

    id: int
    repository_id: int
    sha: str
    context: str
    state: str
    creator_login: str | None
    as_of: datetime


@dataclass(frozen=True)
class WorkflowRunFact:
    """A GitHub Actions run at its attempt (`hub.gh_workflow_run`)."""

    id: int
    repository_id: int
    head_sha: str
    attempt: int
    workflow_file: str | None
    check_suite_id: int | None
    status: str
    conclusion: str | None
    linked_numbers: tuple[int, ...]
    """The numbers of the pull requests the run names (`pull_requests[].number`)."""
    created_at: datetime | None
    event: str | None
    """What started the run (`pull_request`, `push`, ...)."""
    head_branch: str | None
    head_repository_id: int | None
    """The repository the run's branch is in: a fork's for a fork's pull request."""
    linked_head_sha: str | None
    """The head the run names for its pull request; None unless it names exactly one (so is `linked_base_sha`)."""
    linked_base_sha: str | None
    workflow_name: str | None
    """The workflow's name as GitHub shows it (`workflow.name`, else the run's own `name`)."""
    as_of: datetime

    @property
    def order(self) -> tuple[Any, ...]:
        return (RANK[self.status], self.as_of)


Fact = CheckRunFact | StatusFact | WorkflowRunFact


@dataclass(frozen=True)
class CheckFacts:
    """What one delivery of S4's events says: exactly one fact."""

    fact: Fact


def _word(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    lowered = value.lower()
    return lowered if 0 < len(lowered) <= 32 and lowered.replace("_", "").isalpha() else None


def _numbers(value: object) -> tuple[int, ...]:
    """The numbers of the pull requests a payload names (`pull_requests[].number`), sorted and once each."""
    if not isinstance(value, list):
        return ()
    found = {_number(_obj(item).get("number")) for item in value}
    return tuple(sorted(number for number in found if number is not None))


def _linked(value: object) -> tuple[str | None, str | None]:
    """The head and base commit a run names for its pull request, when it names exactly one."""
    if not isinstance(value, list) or len(value) != 1:
        return None, None
    link = _obj(value[0])
    return _sha(_obj(link.get("head")).get("sha")), _sha(_obj(link.get("base")).get("sha"))


def _event(value: object) -> str | None:
    return value if isinstance(value, str) and ACTION_RE.fullmatch(value) else None


def _status(item: Mapping[str, Any], kind: str, object_id: int) -> str:
    status = _word(item.get("status"))
    if status is None or status not in RANK:
        raise Missing(f"{kind}.status", kind, object_id)
    return status


def _conclusion(item: Mapping[str, Any], status: str) -> str | None:
    return _word(item.get("conclusion")) if status == "completed" else None


def _app(item: Mapping[str, Any]) -> tuple[int | None, str | None]:
    """The ID and the slug of a check run's App: the run names it, or its suite where the run names no ID. Where one of
    them names the hub's ID or slug and one another App (`display.apart`), judged before anything is dropped, the App is
    what the contradicting source names, without its ID unless that alone shows the contradiction, and none where it
    cannot be read: so the row says that nothing proves who posted the run (`display.unproven`, ADR-3794)."""
    parts = item.get("app"), _obj(item.get("check_suite")).get("app")

    def read(named: object) -> tuple[int | None, str | None]:
        return _id(_obj(named).get("id")), _text(_obj(named).get("slug"), LOGIN_BYTES)

    found = read(parts[0])
    found = read(parts[1]) if found[0] is None else found
    if not display.apart(item) or display.unproven(*found):
        return found
    other = read(next(filter(display.foreign, parts)))
    if display.unproven(*other):
        return other
    return None, None if display.own(*other) else other[1]


def _run(payload: Mapping[str, Any], repository_id: int) -> CheckRunFact:
    item = _obj(payload.get("check_run"))
    run_id = _need(_id(item.get("id")), "check_run.id")

    def need(value: Any, field: str) -> Any:
        return _need(value, f"check_run.{field}", "check_run", run_id)

    status = _status(item, "check_run", run_id)
    given = item.get("check_suite")
    suite = _obj(given)
    absent = given is None or (isinstance(given, Mapping) and suite.get("id") is None)
    completed = _time(item.get("completed_at")) if status == "completed" else None
    return CheckRunFact(
        run_id,
        repository_id,
        need(_sha(item.get("head_sha")), "head_sha"),
        need(_text(item.get("name"), NAME_BYTES), "name"),
        None if absent else need(_id(suite.get("id")), "check_suite.id"),
        *_app(item),
        status,
        _conclusion(item, status),
        need(completed or _time(item.get("started_at")) or _time(suite.get("updated_at")), "started_at"),
    )


def sent_time(payload: Mapping[str, Any]) -> datetime | None:
    """The end of a check run that ended, else its start, as its delivery names it; None where GitHub sent none,
    whatever stands in for it in `CheckRunFact.as_of`."""
    item = _obj(payload.get("check_run"))
    return _time(item.get("completed_at" if _word(item.get("status")) == "completed" else "started_at"))


def _status_fact(payload: Mapping[str, Any], repository_id: int) -> StatusFact:
    status_id = _need(_id(payload.get("id")), "id")

    def need(value: Any, field: str) -> Any:
        return _need(value, field, "status", status_id)

    state = payload.get("state")
    return StatusFact(
        status_id,
        repository_id,
        need(_sha(payload.get("sha")), "sha"),
        need(_text(payload.get("context"), NAME_BYTES), "context"),
        need(state if state in STATUS_STATES else None, "state"),
        _text(_obj(payload.get("sender")).get("login"), LOGIN_BYTES),
        need(_time(payload.get("updated_at")), "updated_at"),
    )


def _attempt(item: Mapping[str, Any]) -> int | None:
    found = _number(item.get("run_attempt"))
    return found if found is not None and found < ATTEMPTS else None


def reason_object(run_id: int, attempt: int | None) -> int:
    """The object a reason of a workflow run names (`gh_sync_reason.object_id`): its run and attempt, as the row is
    keyed (`run_id * ATTEMPTS + attempt`), so a newer fact of one attempt closes and repairs only that attempt's
    reasons; an attempt that cannot be read names `attempt` 0, which no write closes, so its commit stays `unknown`."""
    return run_id * ATTEMPTS + (attempt or 0)


def _workflow_run(payload: Mapping[str, Any], repository_id: int) -> WorkflowRunFact:
    item = _obj(payload.get("workflow_run"))
    run_id = _need(_id(item.get("id")), "workflow_run.id")
    if run_id > RUN_ID_MAX:
        raise Missing("workflow_run.id")
    attempt = _need(_attempt(item), "workflow_run.run_attempt", "workflow_run", reason_object(run_id, None))
    found = reason_object(run_id, attempt)

    def need(value: Any, field: str) -> Any:
        return _need(value, f"workflow_run.{field}", "workflow_run", found)

    status = _status(item, "workflow_run", found)
    return WorkflowRunFact(
        run_id,
        repository_id,
        need(_sha(item.get("head_sha")), "head_sha"),
        attempt,
        _text(item.get("path"), NAME_BYTES),
        _id(item.get("check_suite_id")),
        status,
        _conclusion(item, status),
        _numbers(item.get("pull_requests")),
        _time(item.get("created_at")),
        _event(item.get("event")),
        _text(item.get("head_branch")),
        _id(_obj(item.get("head_repository")).get("id")),
        *_linked(item.get("pull_requests")),
        _text(_obj(payload.get("workflow")).get("name"), NAME_BYTES) or _text(item.get("name"), NAME_BYTES),
        need(_time(item.get("updated_at")), "updated_at"),
    )


READERS: Mapping[str, Callable[[Mapping[str, Any], int], Fact]] = {
    "check_run": _run,
    "status": _status_fact,
    "workflow_run": _workflow_run,
}
OBJECTS: Mapping[str, str] = {"check_run": "check_run", "workflow_run": "workflow_run"}
"""The payload's key of each event's object; a status is the payload itself."""


def known(event: str, action: object) -> bool:
    """Whether S4 projects this action of one of its events (`EVENTS`; a `status` has no action)."""
    actions = ACTIONS[event]
    return actions is None or (isinstance(action, str) and action in actions)


def named(event: str, payload: Mapping[str, Any]) -> tuple[str, int | None, int | None]:
    """What a delivery names as far as its payload can be read (`agent_hub.ghmirror.facts.named`), for the events of
    S4 too: the kind and ID of its object (`delivery` and None when it names none readable) and its repository's ID."""
    if event in reviews.EVENTS:
        return reviews.named(event, payload)
    if event not in EVENTS:
        return facts_named(event, payload)
    repository_id = _id(_obj(payload.get("repository")).get("id"))
    item = payload if event == "status" else _obj(payload.get(OBJECTS[event]))
    found = _id(item.get("id"))
    if found is not None and event == "workflow_run":  # its run and attempt (`reason_object`)
        found = reason_object(found, _attempt(item)) if found <= RUN_ID_MAX else None
    return (event, found, repository_id) if found is not None else ("delivery", None, repository_id)


def head_of(event: str, payload: Mapping[str, Any]) -> str | None:
    """The commit a delivery of S4 names as far as its payload can be read (the reason of a delivery the projector could
    not apply names it, which keeps it `unknown` for the delivery's owner, `agent_hub.ghmirror.ci.UNHELD`); None for
    every other event and where none can be read."""
    if event == "status":
        return _sha(payload.get("sha"))
    return _sha(_obj(payload.get(OBJECTS[event])).get("head_sha")) if event in OBJECTS else None


def read_all(event: str, payload: Mapping[str, Any], *, enabled: bool, classes: bool = False) -> Facts:
    """The facts of one delivery (module docstring); `Missing` for a payload of S4 without a field the mirror needs;
    `classes`: the switch `finding_classes` (ADR-2294), with which S3a reads a comment's review. The events of the
    reviews are read whatever `enabled` says (`agent_hub.ghmirror.reviews`, behind the switch `github_mirror` alone)."""
    if event in reviews.EVENTS:
        return reviews.read(event, payload)
    if not enabled or event not in EVENTS:
        return facts_read(event, payload, **({"classes": True} if classes else {}))
    action = payload.get("action")
    repo = repository(payload)
    if not known(event, action):
        name = action if isinstance(action, str) and ACTION_RE.fullmatch(action) else "unknown"
        return Facts(repo=repo, skipped=f"{event}.{name}")
    found = _need(repo, "repository")
    return Facts(repo=found, checks=CheckFacts(READERS[event](payload, found.id)))
