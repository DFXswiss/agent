"""What a stored delivery of a check, a status, a workflow run or a job says to the mirror (ADR-2032 S4; plan sections
4.1 and 8 "S4", webhook-facts.md tables E and F). Pure functions, no database.

`read(event, payload)` gives the fact of one delivery of `check_suite`, `check_run`, `status`, `workflow_run` or
`workflow_job` (`CheckFacts`), for the actions `ACTIONS` names; `agent_hub.ghmirror.facts.read` calls it while the
switch `github_mirror_checks_model` is on and skips these events otherwise, as S3a did. Both hook kinds bring these
events with different actions (caps 9 and 10: an organization's webhook only `check_suite` `completed` and `check_run`
`created` and `completed`; the App's webhook also `requested`, `rerequested` and `requested_action`), and every action's
payload carries the whole object, so every documented action is projected and the order rules decide.

**The rank** of a status (`RANK`): requested 0, pending and waiting 1, queued 2, in_progress 3, completed 4. A status
GitHub adds later has no rank: the payload is refused as `field_missing` with the field `<object>.status`, so the
projector records it and a later version learns the word.

**The order key** (`Fact.order`, a tuple compared before the digest; `agent_hub.ghmirror.checkstore.decide`):

- a check run: its rank, then `as_of` (`completed_at`, else `started_at`, else its suite's `updated_at`);
- a check suite: `as_of` (its `updated_at`), then its rank, because GitHub resets a suite to `queued` under its ID on
  `rerequested`, so a later time must win over a higher rank;
- a status: GitHub's status ID (each new status of a context is a new ID), then `as_of`;
- a workflow run (one row per run and attempt): its rank, then `as_of` (`updated_at`);
- a job: its attempt, its rank, then `as_of` (`completed_at`, else `started_at`, else `created_at`; a job names no
  `updated_at`).

Texts are no facts: the output of a check run, the description of a status, a commit's message and every URL stay in
the stored delivery. `answers(event, payload, hook_kind, hook_app_id)` names the counters that answer V1, V4 and V5 of
webhook-facts.md from the stored deliveries (`hub.gh_count`, outcome `answer`).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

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
"""The rank of a check's or a run's status (module docstring)."""
STATUS_STATES = frozenset({"pending", "success", "failure", "error"})
"""The states of a commit status."""
ACTIONS: Mapping[str, frozenset[str] | None] = {
    "check_suite": frozenset({"completed", "requested", "rerequested"}),
    "check_run": frozenset({"created", "completed", "rerequested", "requested_action"}),
    "status": None,
    "workflow_run": frozenset({"requested", "in_progress", "completed"}),
    "workflow_job": frozenset({"queued", "waiting", "in_progress", "completed"}),
}
"""The events of S4 and their documented actions (webhook-facts.md tables E and F); `status` has none."""
EVENTS = frozenset(ACTIONS)
OBJECTS: Mapping[str, str] = {
    "check_suite": "check_suite",
    "check_run": "check_run",
    "workflow_run": "workflow_run",
    "workflow_job": "workflow_job",
}
"""The payload's key of each event's object; a status is the payload itself."""
NAME_BYTES = 1024
"""The longest name of a check, a context, a run or a job the mirror keeps, in UTF-8 bytes."""
APP_SLUG_BYTES = 100
ACTIONS_SLUG = "github-actions"


@dataclass(frozen=True)
class CheckSuiteFact:
    """A check suite (`hub.gh_check_suite`)."""

    id: int
    repository_id: int
    head_sha: str
    head_ref: str | None
    app_id: int | None
    app_slug: str | None
    status: str
    conclusion: str | None
    pull_numbers: tuple[int, ...]
    runs_count: int | None
    created_at: datetime | None
    as_of: datetime

    @property
    def order(self) -> tuple[Any, ...]:
        return (self.as_of, RANK[self.status])


@dataclass(frozen=True)
class CheckRunFact:
    """A check run (`hub.gh_check_run`); its output texts are not kept."""

    id: int
    repository_id: int
    head_sha: str
    name: str
    suite_id: int | None
    app_id: int | None
    app_slug: str | None
    status: str
    conclusion: str | None
    started_at: datetime | None
    completed_at: datetime | None
    pull_numbers: tuple[int, ...]
    annotations: int | None
    as_of: datetime

    @property
    def order(self) -> tuple[Any, ...]:
        return (RANK[self.status], self.as_of)


@dataclass(frozen=True)
class StatusFact:
    """The newest commit status of one context (`hub.gh_status`)."""

    repository_id: int
    sha: str
    context: str
    id: int
    state: str
    sender_id: int | None
    sender_login: str | None
    created_at: datetime | None
    as_of: datetime

    @property
    def order(self) -> tuple[Any, ...]:
        return (self.id, self.as_of)


@dataclass(frozen=True)
class WorkflowRunFact:
    """One attempt of a GitHub Actions run (`hub.gh_workflow_run`)."""

    id: int
    attempt: int
    repository_id: int
    head_sha: str
    head_ref: str | None
    head_repository_id: int | None
    workflow_id: int | None
    name: str | None
    workflow_file: str | None
    trigger_event: str
    run_number: int | None
    check_suite_id: int | None
    status: str
    conclusion: str | None
    pull_numbers: tuple[int, ...]
    actor_login: str | None
    triggering_login: str | None
    created_at: datetime | None
    run_started_at: datetime | None
    as_of: datetime

    @property
    def order(self) -> tuple[Any, ...]:
        return (RANK[self.status], self.as_of)


@dataclass(frozen=True)
class WorkflowJobFact:
    """A job of a run (`hub.gh_workflow_job`); its steps and logs are not kept."""

    id: int
    run_id: int
    attempt: int
    repository_id: int
    head_sha: str
    head_ref: str | None
    name: str
    workflow_name: str | None
    check_run_id: int | None
    status: str
    conclusion: str | None
    created_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    as_of: datetime

    @property
    def order(self) -> tuple[Any, ...]:
        return (self.attempt, RANK[self.status], self.as_of)


Fact = CheckSuiteFact | CheckRunFact | StatusFact | WorkflowRunFact | WorkflowJobFact


@dataclass(frozen=True)
class CheckFacts:
    """What one delivery of S4's events says: exactly one fact."""

    fact: Fact


def _word(value: object) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= 32 and value.replace("_", "").isalpha() else None


def _lower_word(value: object) -> str | None:
    return _word(value.lower()) if isinstance(value, str) else None


def _numbers(value: object) -> tuple[int, ...]:
    """The numbers of the pull requests a payload names (`pull_requests[].number`), sorted and once each."""
    if not isinstance(value, list):
        return ()
    found = {_number(_obj(item).get("number")) for item in value}
    return tuple(sorted(number for number in found if number is not None))


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**31 else None


def _status(item: Mapping[str, Any], field: str, kind: str, object_id: int) -> str:
    status = _lower_word(item.get("status"))
    if status is None or status not in RANK:
        raise Missing(field, kind, object_id)
    return status


def _conclusion(item: Mapping[str, Any], status: str) -> str | None:
    return _lower_word(item.get("conclusion")) if status == "completed" else None


def _app(item: Mapping[str, Any]) -> tuple[int | None, str | None]:
    app = _obj(item.get("app"))
    return _id(app.get("id")), _text(app.get("slug"), APP_SLUG_BYTES)


def _suite(payload: Mapping[str, Any], repository_id: int) -> CheckSuiteFact:
    item = _obj(payload.get("check_suite"))
    suite_id = _need(_id(item.get("id")), "check_suite.id")

    def need(value: Any, field: str) -> Any:
        return _need(value, f"check_suite.{field}", "check_suite", suite_id)

    status = _status(item, "check_suite.status", "check_suite", suite_id)
    app_id, app_slug = _app(item)
    return CheckSuiteFact(
        suite_id,
        repository_id,
        need(_sha(item.get("head_sha")), "head_sha"),
        _text(item.get("head_branch")),
        app_id,
        app_slug,
        status,
        _conclusion(item, status),
        _numbers(item.get("pull_requests")),
        _count(item.get("latest_check_runs_count")),
        _time(item.get("created_at")),
        need(_time(item.get("updated_at")), "updated_at"),
    )


def _run(payload: Mapping[str, Any], repository_id: int) -> CheckRunFact:
    item = _obj(payload.get("check_run"))
    run_id = _need(_id(item.get("id")), "check_run.id")

    def need(value: Any, field: str) -> Any:
        return _need(value, f"check_run.{field}", "check_run", run_id)

    status = _status(item, "check_run.status", "check_run", run_id)
    suite = _obj(item.get("check_suite"))
    started, completed = _time(item.get("started_at")), _time(item.get("completed_at"))
    app_id, app_slug = _app(item)
    if app_id is None:  # an App names itself on the run or on its suite
        app_id, app_slug = _app(suite)
    return CheckRunFact(
        run_id,
        repository_id,
        need(_sha(item.get("head_sha")), "head_sha"),
        need(_text(item.get("name"), NAME_BYTES), "name"),
        _id(suite.get("id")),
        app_id,
        app_slug,
        status,
        _conclusion(item, status),
        started,
        completed if status == "completed" else None,
        _numbers(item.get("pull_requests")),
        _count(_obj(item.get("output")).get("annotations_count")),
        need((completed if status == "completed" else None) or started or _time(suite.get("updated_at")), "started_at"),
    )


def _status_fact(payload: Mapping[str, Any], repository_id: int) -> StatusFact:
    status_id = _need(_id(payload.get("id")), "id")

    def need(value: Any, field: str) -> Any:
        return _need(value, field, "status", status_id)

    state = payload.get("state")
    sender = _obj(payload.get("sender"))
    return StatusFact(
        repository_id,
        need(_sha(payload.get("sha")), "sha"),
        need(_text(payload.get("context"), NAME_BYTES), "context"),
        status_id,
        need(state if state in STATUS_STATES else None, "state"),
        _id(sender.get("id")),
        _text(sender.get("login"), 100),
        _time(payload.get("created_at")),
        need(_time(payload.get("updated_at")), "updated_at"),
    )


def _trigger(value: object) -> str | None:
    if not isinstance(value, str) or not 0 < len(value) <= 64:
        return None
    return value if value[0].isalpha() and value.islower() and value.replace("_", "").isalnum() else None


def _workflow_run(payload: Mapping[str, Any], repository_id: int) -> WorkflowRunFact:
    item = _obj(payload.get("workflow_run"))
    run_id = _need(_id(item.get("id")), "workflow_run.id")

    def need(value: Any, field: str) -> Any:
        return _need(value, f"workflow_run.{field}", "workflow_run", run_id)

    status = _status(item, "workflow_run.status", "workflow_run", run_id)
    return WorkflowRunFact(
        run_id,
        need(_number(item.get("run_attempt")), "run_attempt"),
        repository_id,
        need(_sha(item.get("head_sha")), "head_sha"),
        _text(item.get("head_branch")),
        _id(_obj(item.get("head_repository")).get("id")),
        _id(item.get("workflow_id")),
        _text(item.get("name"), NAME_BYTES),
        _text(item.get("path"), NAME_BYTES),
        need(_trigger(item.get("event")), "event"),
        _number(item.get("run_number")),
        _id(item.get("check_suite_id")),
        status,
        _conclusion(item, status),
        _numbers(item.get("pull_requests")),
        _text(_obj(item.get("actor")).get("login"), 100),
        _text(_obj(item.get("triggering_actor")).get("login"), 100),
        _time(item.get("created_at")),
        _time(item.get("run_started_at")),
        need(_time(item.get("updated_at")), "updated_at"),
    )


def _check_run_of(url: object) -> int | None:
    """The check run's ID at the end of a job's `check_run_url`."""
    if not isinstance(url, str) or "/check-runs/" not in url:
        return None
    tail = url.rsplit("/", 1)[-1]
    return _id(int(tail)) if tail.isdigit() and len(tail) <= 18 else None


def _job(payload: Mapping[str, Any], repository_id: int) -> WorkflowJobFact:
    item = _obj(payload.get("workflow_job"))
    job_id = _need(_id(item.get("id")), "workflow_job.id")

    def need(value: Any, field: str) -> Any:
        return _need(value, f"workflow_job.{field}", "workflow_job", job_id)

    status = _status(item, "workflow_job.status", "workflow_job", job_id)
    created, started, completed = (_time(item.get(name)) for name in ("created_at", "started_at", "completed_at"))
    completed = completed if status == "completed" else None
    return WorkflowJobFact(
        job_id,
        need(_id(item.get("run_id")), "run_id"),
        need(_number(item.get("run_attempt")), "run_attempt"),
        repository_id,
        need(_sha(item.get("head_sha")), "head_sha"),
        _text(item.get("head_branch")),
        need(_text(item.get("name"), NAME_BYTES), "name"),
        _text(item.get("workflow_name"), NAME_BYTES),
        _check_run_of(item.get("check_run_url")),
        status,
        _conclusion(item, status),
        created,
        started,
        completed,
        need(completed or started or created, "created_at"),
    )


READERS: Mapping[str, Callable[[Mapping[str, Any], int], Fact]] = {
    "check_suite": _suite,
    "check_run": _run,
    "status": _status_fact,
    "workflow_run": _workflow_run,
    "workflow_job": _job,
}


def known(event: str, action: object) -> bool:
    """Whether S4 projects this event and action (a `status` has no action)."""
    if event not in ACTIONS:
        return False
    actions = ACTIONS[event]
    return actions is None or (isinstance(action, str) and action in actions)


def read(event: str, payload: Mapping[str, Any], repository_id: int) -> CheckFacts:
    """The fact of one delivery of a known event and action (`known`) of the repository `repository_id`; `Missing` for
    a payload without a field the mirror needs."""
    return CheckFacts(READERS[event](payload, repository_id))


def named(event: str, payload: Mapping[str, Any]) -> tuple[str, int | None, int | None]:
    """What a delivery names as far as its payload can be read (`agent_hub.ghmirror.facts.named`), for the events of
    S4 too: the kind and ID of its object (`delivery` and None when it names none readable) and its repository's ID."""
    if event not in EVENTS:
        return facts_named(event, payload)
    repository_id = _id(_obj(payload.get("repository")).get("id"))
    found = _id(payload.get("id")) if event == "status" else _id(_obj(payload.get(OBJECTS[event])).get("id"))
    return (event, found, repository_id) if found is not None else ("delivery", None, repository_id)


def read_all(event: str, payload: Mapping[str, Any], *, enabled: bool) -> Facts:
    """The facts of one delivery: S3a's (`agent_hub.ghmirror.facts.read`), and while `enabled` (the switch
    `github_mirror_checks_model`) those of S4's events, whose repository is kept like every other; an action S4 does
    not project is skipped by its name, as S3a skips one."""
    if not enabled or event not in EVENTS:
        return facts_read(event, payload)
    action = payload.get("action")
    repo = repository(payload)
    if not known(event, action):
        name = action if isinstance(action, str) and ACTION_RE.fullmatch(action) else "unknown"
        return Facts(repo=repo, skipped=f"{event}.{name}")
    found = _need(repo, "repository")
    return Facts(repo=found, checks=read(event, payload, found.id))


# --- the answers to V1, V4 and V5 ----------------------------------------------------------------------------------


def answers(event: str, payload: Mapping[str, Any], hook_kind: str | None, hook_app_id: int | None) -> tuple[str, ...]:
    """The names a delivery is counted by under the outcome `answer` (`hub.gh_count`), each a question of
    webhook-facts.md and what this delivery answers to it:

    - V1, whether an App's webhook gets the check runs of other Apps: `v1.<hook kind>.<action>.<whose>` of every
      `check_run`, `<whose>` `own` for a run of the hook's own App, `actions` for one of GitHub Actions, else `other`;
    - V4, whether a re-run sends new events: `v4.<event>.<action>.<first|later>` of every `workflow_run` and
      `workflow_job`, `later` for an attempt above 1;
    - V5, whether `workflow_run.pull_requests` is filled for a fork's run:
      `v5.<fork|same>.<trigger>.<with|without>_pulls` of every `workflow_run`.

    The hook kind is `app` or `owner` (`hub.github_hook.kind`), `unknown` for a delivery whose hook the hub no longer
    names."""
    action = payload.get("action")
    act = action if isinstance(action, str) and _trigger(action) is not None else "unknown"
    kind = hook_kind if hook_kind in ("app", "owner") else "unknown"
    if event == "check_run":
        app_id, slug = _app(_obj(payload.get("check_run")))
        whose = (
            "own" if app_id is not None and app_id == hook_app_id else "actions" if slug == ACTIONS_SLUG else "other"
        )
        return (f"v1.{kind}.{act}.{whose}",)
    if event not in ("workflow_run", "workflow_job"):
        return ()
    item = _obj(payload.get(event))
    attempt = _number(item.get("run_attempt"))
    found = [f"v4.{event}.{act}.{'later' if attempt is not None and attempt > 1 else 'first'}"]
    if event == "workflow_run":
        head, own = _id(_obj(item.get("head_repository")).get("id")), _id(_obj(payload.get("repository")).get("id"))
        fork = "fork" if head is not None and own is not None and head != own else "same"
        trigger = _trigger(item.get("event")) or "unknown"
        pulls = "with_pulls" if _numbers(item.get("pull_requests")) else "without_pulls"
        found.append(f"v5.{fork}.{trigger}.{pulls}")
    return tuple(found)
