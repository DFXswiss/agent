"""The questions for the figures of `figures`, their answers, and the job that computes them
(docs/platform/coordinator-figures.md; hub migration `20261231080000_coordinator_figures`).

- **Asked** (`ask`, `POST /v1/workgroups/{wg}/coordinator-figures`, `wg:read`): the request computes nothing. It answers
  the newest stored answer to the same question while that is no older than `KEPT`; else it stores the question, once
  while it waits, and says that it is being computed. Every task has to be one of the workgroup. A workgroup stores one
  question at a time (`ADMISSION_LOCK`), so two requests cannot both take the last of its `WAITING` places; the second
  is answered `rate_limited` at once and comes again.
- **Withheld** (`_seen`): the waits of the whole hub for GitHub's budget count every identity and organization, so only
  a platform admin (`platform:admin`) sees them. They are never stored with an answer, which every reader of the
  workgroup gets and the export of its organization holds: the stored figure is `withheld`, and an answer to an admin
  reads them from the hours.
- **Computed** (`run_pass`, the job `coordinator.figures`, woken by a new question): one question after the other, each
  task and each pull request in a transaction of its own. Every statement reads a range of an index and at most `ROWS`
  rows; what is longer is `cut`, and a figure it may make too small is not measured (`figures.TOO_SMALL`).
- **Kept** (rule E-66): an answer is never changed; asking again later stores a new question beside it. A question
  whose computing failed `TRIES` times is `failed`, and may be asked again.

- **As of the merge**: what a merge lacked is judged by what stood then. `hub.core_check` keeps one row per name, which
  a run begun after the merge replaces; the mirror of GitHub keeps every run and status under an ID of its own, so the
  one before it is read there (`_before_merge`), and the attempts of a light workflow likewise (`_light_runs`). What
  the hub knew then but keeps nowhere is `figures.Pull.unknown`.
- **Since when**: the waits for GitHub's budget are kept since the first hour of `hub.github_budget_hour`; a period that
  begins earlier has no such figure (`_FIRST_HOUR`).

The rows of the coordinator and the waits of a task for GitHub's budget come from `hub.audit` through the partial index
`audit_task_driver`, by task, action and time.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.automerge import owners
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7, uuid7_ms
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.jobs import Job
from agent_hub.orgs import rights
from agent_hub.pulls.derive import APART, HUB_STATUSES

from . import carry, figures, light, store

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.coordinator")
JOB_NAME = "coordinator.figures"
INTERVAL_SECONDS = 30.0
"""How often the job looks for a question nobody woke it for: one of an earlier process, or one that failed."""
KEPT = timedelta(minutes=5)
"""How long an answer is given again before the same question is computed anew."""
PERIOD = timedelta(days=62)
"""The longest period of one question."""
WAITING = 10
"""The questions of one workgroup that may wait at a time."""
ADMISSION_LOCK = 742184694
"""The advisory lock, with the workgroup, under which `ask` counts the waiting questions and stores one more."""
TRIES = 3
ROWS = 2000
"""The rows one statement reads at most; one more says that there are more."""
HEADS = 100
"""The heads of one pull request whose checks are read."""
PER_PASS = 5
"""The questions of one pass."""

_KNOWN = "SELECT count(*) FROM hub.task WHERE id = ANY(%s) AND wg_id = %s"
_NEWEST = (
    "SELECT state, asked_at, computed_at, figures FROM hub.coordinator_figures WHERE wg_id = %s AND question = %s"
    " ORDER BY asked_at DESC LIMIT 1"
)
_ADMIT = "SELECT pg_catalog.pg_try_advisory_xact_lock(%s, hashtext(%s))"
"""Without waiting: a second request at the same moment is told to come again."""
_ASK = (
    "INSERT INTO hub.coordinator_figures (id, org_id, wg_id, question, tasks, since, until, asked_by, asked_at, state)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'asked')"
    " ON CONFLICT (wg_id, question) WHERE state = 'asked' DO NOTHING"
)
_CLAIM = (
    "UPDATE hub.coordinator_figures SET attempts = attempts + 1 WHERE id = (SELECT id FROM hub.coordinator_figures"
    " WHERE state = 'asked' ORDER BY asked_at, id LIMIT 1) RETURNING id, wg_id, tasks, since, until, attempts"
)
"""The question asked first; the try counts before the computing begins, so one that ends the process ends too."""
_END = "UPDATE hub.coordinator_figures SET state = %s, computed_at = %s, figures = %s WHERE id = %s AND state = 'asked'"

_PULLS = (
    "SELECT DISTINCT p.created_at, p.repo_id, p.number, r.full_name, r.github_id, p.head_sha, p.merged_at, p.closed_at,"
    " p.release, p.review2_model FROM hub.core_pull_task ct"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number"
    " JOIN hub.core_repo r ON r.id = p.repo_id WHERE ct.task_id = %s AND (ct.role = 'created' OR ct.source = 'title')"
    " AND p.created_at < %s ORDER BY p.created_at, p.repo_id, p.number LIMIT %s"
)
_HEADS_OF = (
    "SELECT c.repo_id, c.number, c.from_value, c.to_value FROM unnest(%s::uuid[], %s::integer[]) AS o (repo_id, number)"
    " JOIN hub.core_pull_change c ON c.repo_id = o.repo_id AND c.number = o.number WHERE c.kind = 'head' LIMIT %s"
)
"""The changes of the head of the named pull requests, by the partial index `core_pull_change_head`."""
_STEPS = (
    "SELECT at, actor_kind, detail FROM hub.audit WHERE task_id = %s AND action = 'task.mode_driver' AND at >= %s"
    " AND at < %s ORDER BY at, seq LIMIT %s"
)
_WAITS = (
    "SELECT detail FROM hub.audit WHERE task_id = %s AND action = 'github.quota_wait' AND at >= %s AND at < %s"
    " ORDER BY at, seq LIMIT %s"
)
"""Both name their action as a literal, so a generic plan too reads the partial index `audit_task_driver`."""
_MODE = "SELECT 1 FROM hub.task_mode WHERE task_id = %s AND mode = %s AND state = 'on'"
_MAINS = "SELECT id, created_at FROM hub.session WHERE task_id = %s AND depth = 0 ORDER BY created_at, id LIMIT %s"
_TURNS = (
    "SELECT 1 FROM hub.session_transition WHERE session_id = ANY(%s) AND state = 'working' AND received_at >= %s"
    " AND received_at < %s LIMIT %s"
)
_CHANGES = (
    "SELECT at, kind, from_value, to_value FROM hub.core_pull_change WHERE repo_id = %s AND number = %s"
    " AND kind IN ('opened', 'head', 'draft', 'review', 'merged', 'closed', 'reopened') ORDER BY at, id LIMIT %s"
)
_REVIEWS = (
    "SELECT v.at, v.run, v.head_sha, v.result, v.record_id IS NOT NULL, COALESCE(s.first_working_at, s.created_at),"
    " v.model, v.model_read FROM hub.core_review v LEFT JOIN hub.pull_record c ON c.id = v.record_id"
    " LEFT JOIN hub.session s ON s.id = c.session_id WHERE v.repo_id = %s AND v.number = %s AND v.head_sha IS NOT NULL"
    " ORDER BY v.at LIMIT %s"
)
_REVIEW_SESSIONS = (
    "SELECT DISTINCT s.id, s.created_at FROM hub.core_pull_task ct JOIN hub.session s ON s.id = ct.session_id"
    " WHERE ct.repo_id = %s AND ct.number = %s AND ct.role = 'reviewed' AND s.agent_profile ->> 'name' = 'review'"
    " LIMIT %s"
)
_SAME = (
    "SELECT DISTINCT head_sha FROM hub.pull_record_comparison WHERE repo_id = %s AND number = %s AND proof IS NOT NULL"
    " LIMIT %s"
)
_CARRIED = (
    "SELECT run, min(at) FROM hub.pull_record WHERE repo_id = %s AND number = %s AND head_sha = %s"
    " AND kind = 'carried_review' GROUP BY run"
)
_MEASURED = (
    "SELECT EXISTS (SELECT 1 FROM hub.measuring_run WHERE repo_id = %s AND number = %s AND state = 'done'"
    " AND commit_sha = %s AND ended_at <= %s)"
)
"""Whether a measuring run wrote the merged head itself: a commit after it, or one before, is no measured one."""


def _then(column: str) -> str:
    """The value a column of the rule `mr` had at the merge: the history keeps the old value of each column a later
    save changed (`changed` of `_LATER`), so the first of them, else the present one."""
    return (
        f"COALESCE((SELECT c.old_values ->> '{column}' FROM changed c WHERE c.old_values ? '{column}'"
        " AND c.row_key ->> 'org_id' = mr.org_id::text AND c.row_key ->> 'repo' = mr.repo"
        f" AND c.row_key ->> 'base' = mr.base ORDER BY c.changed_at LIMIT 1), mr.{column}::text)"
    )


_LATER = (
    "WITH changed AS MATERIALIZED (SELECT changed_at, row_key, old_values FROM hub.row_history"
    " WHERE table_name = 'core_merge_rule' AND changed_at > %(merged)s)"
    " SELECT 1 FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id JOIN hub.core_merge_rule mr"
    " ON mr.org_id = r.org_id AND mr.repo = lower(r.full_name) AND mr.base = p.base"
    f" WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND {_then('merge_after')} = 'review1'"
    f" AND ({_then('set_at')})::timestamptz <= %(merged)s"
    f" AND ({_then('pulls')} = 'all' OR {owners.ADMIN_OR_OWNER})"
)
"""Whether the setting of the repository let Review 2 follow the merge when the pull request was merged
(`agent_hub.automerge.mergerules`; its `FACT` knows only the present setting)."""
_ORDERED = (
    "SELECT created_at, head_sha, checks, actor_id IS NULL FROM hub.ci_start"
    " WHERE wg_id = %s AND repo = %s AND number = %s AND state IN ('open', 'taken') AND rerun IS NOT TRUE"
    " ORDER BY created_at DESC, id DESC LIMIT %s"
)
_RESTARTS = (
    "SELECT i.head_sha, i.recorded_at FROM hub.core_pull_intent i WHERE i.repo_id = %s AND i.number = %s"
    " AND (i.kind = 'ci_recover' OR (i.kind = 'ci_dispatch' AND COALESCE(i.detail ->> 'cycle', '0') <> '0'))"
    " AND EXISTS (SELECT 1 FROM hub.core_pull_intent_run x WHERE x.org_id = i.org_id AND x.key = i.key)"
    " AND NOT EXISTS (SELECT 1 FROM hub.core_pull_intent_run x WHERE x.org_id = i.org_id AND x.key = i.key"
    " AND split_part(x.outcome, ':', 1) IN ('stale', 'refused')) ORDER BY i.recorded_at, i.id LIMIT %s"
)
"""The hub's further starts of the light checks of a head that it carried out: its recovery, and the start after the
pull request was opened again (`agent_hub.prflow.plan`)."""
_WORKFLOW = (
    "CASE WHEN c.app_slug <> 'github-actions' THEN 'app ' || c.app_slug ELSE COALESCE((SELECT w.workflow_name"
    " FROM hub.gh_workflow_run w WHERE w.repository_id = c.repository_id AND w.check_suite_id = c.suite_id"
    " AND w.owner = c.owner ORDER BY w.id DESC, w.attempt DESC LIMIT 1), '') END"
)
"""The workflow of the mirror's check run `c`, by its check suite. Empty while the mirror does not know it; the run of
another App has none, and the App stands for it."""
_NO_WORKFLOW = "'commit status'"
"""What stands for the workflow of a commit status, which has none."""
_CHECKS = (
    "SELECT k.name, k.conclusion, COALESCE(k.started_at, k.updated_at), COALESCE(k.completed_at, CASE WHEN k.status ="
    " 'completed' THEN COALESCE(k.updated_at, k.started_at) END), CASE WHEN k.workflow <> '' THEN k.workflow"
    f" WHEN k.kind = 'status' THEN {_NO_WORKFLOW} ELSE COALESCE((SELECT {_WORKFLOW} FROM hub.gh_check_run c"
    " WHERE c.id = k.github_id AND c.owner = %s), '') END, k.github_id, k.kind, k.id FROM hub.core_check k"
    " WHERE k.repo_id = %s AND k.head_sha = %s AND (k.kind = 'check_run' OR (k.kind = 'status' AND k.name <> ALL(%s)))"
    " LIMIT %s"
)
"""The check runs and the commit statuses of a head without the hub's own (`HUB_STATUSES`). A status has no time of its
completion: its last update is it. A run the hub learned of by a delivery may name no workflow: the mirror tells it,
whose key is the run and its owner."""
_EARLIER_RUNS = (
    f"SELECT c.name, c.conclusion, CASE WHEN c.status = 'completed' THEN c.as_of END, c.id, {_WORKFLOW}, c.as_of"
    " FROM hub.gh_check_run c WHERE c.repository_id = %s AND c.head_sha = %s AND c.owner = %s AND c.name = ANY(%s)"
    " ORDER BY c.id DESC LIMIT %s"
)
"""The runs of a name as the mirror keeps them, the newest first, with the time each was last seen: the mirror keeps no
time a run began."""
_EARLIER_STATUSES = (
    "SELECT context, CASE WHEN state <> 'pending' THEN state END, CASE WHEN state <> 'pending' THEN as_of END, id,"
    f" {_NO_WORKFLOW}, as_of FROM hub.gh_status WHERE repository_id = %s AND sha = %s AND owner = %s"
    " AND context = ANY(%s) AND as_of <= %s ORDER BY id DESC LIMIT %s"
)
"""The statuses of a name that stood at the merge, the newest first. Each is of one moment, so a later one changes
nothing of what stood then."""
_LIGHT = (
    "SELECT workflow_file, id, attempt, conclusion, created_at, as_of FROM hub.gh_workflow_run WHERE repository_id = %s"
    " AND head_sha = %s AND owner = %s AND workflow_file = ANY(%s) AND created_at <= %s"
    " AND conclusion IS DISTINCT FROM 'skipped' ORDER BY workflow_file, id DESC, attempt DESC LIMIT %s"
)
"""The attempts of the light workflows' runs created at the merged head until the merge, the newest first: a check run
the hub learned of by a delivery names no workflow. A re-run is a further attempt with the time the run was created."""
_RUNS = (
    "SELECT created_at, workflow_file FROM hub.gh_workflow_run WHERE repository_id = %s AND head_sha = %s"
    " AND owner = %s AND attempt = 1 AND event = 'workflow_dispatch' AND workflow_file IS NOT NULL"
    " AND conclusion IS DISTINCT FROM 'skipped' LIMIT %s"
)
_HUB = (
    "SELECT COALESCE(sum(held_write + held_read + held_background), 0),"
    " max(GREATEST(longest_write, longest_read, longest_background)) FROM hub.github_budget_hour"
    " WHERE hour > %s AND hour < %s"
)
_FIRST_HOUR = "SELECT min(hour) FROM hub.github_budget_hour"
"""The first hour the hub kept waits for: the hours and the audit rows of the sessions' waits came with one migration
(`20261221151506_github_capacity`)."""


@dataclass(frozen=True)
class Period:
    """The period of a question and the workgroup its tasks belong to; `until` is no later than the present."""

    wg: UUID
    since: datetime
    until: datetime


@dataclass(frozen=True)
class _Row:
    """A pull request of a task (`_PULLS`)."""

    created: datetime
    repo: UUID
    number: int
    name: str
    github_id: int | None
    head: str
    merged: datetime | None
    closed: datetime | None
    release: bool
    model: str | None
    """The model the hub counted its Review 2 by (`hub.core_pull.review2_model`)."""

    @property
    def owner(self) -> str:
        """The repository's owner as the mirror of GitHub keeps it (`hub.gh_workflow_run.owner`): in lower case."""
        return self.name.partition("/")[0].lower()


class _Reads:
    """The bounded reads of one task or pull request in one transaction; `cut` once one of them had more rows."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        self.cut = False

    def rows(self, sql: str, *params: Any) -> list[tuple[Any, ...]]:
        found = self.connection.execute(sql, (*params, ROWS + 1)).fetchall()
        self.cut = self.cut or len(found) > ROWS
        return found[:ROWS]


def question_of(tasks: Sequence[UUID], since: datetime, until: datetime) -> str:
    """The digest of a question: the same tasks in any order and the same period are the same one."""
    named = [*sorted(str(task) for task in set(tasks)), format_time(since), format_time(until)]
    return hashlib.sha256("\n".join(named).encode()).hexdigest()


def _waits_kept(connection: Connection, since: datetime) -> bool:
    """The hub kept the waits for GitHub's budget since the beginning of the period (`_FIRST_HOUR`)."""
    row = connection.execute(_FIRST_HOUR).fetchone()
    return row is not None and row[0] is not None and row[0] <= since


def _seen(connection: Connection, user: UUID, period: tuple[datetime, datetime], answer: Any) -> Any:
    """The stored figures, for a platform admin with the waits of the whole hub by the hours that touch the period
    (module docstring, "Withheld")."""
    from agent_hub.platform.fleet import is_admin  # noqa: PLC0415 - the platform area imports the device area

    if answer is None or not is_admin(connection, user):
        return answer
    since, until = period
    row = connection.execute(_HUB, (since - timedelta(hours=1), until)).fetchone()
    count, longest = (0, None) if row is None else row
    waits = figures.hub_waits(int(count), longest if count else None)
    if not _waits_kept(connection, since):
        waits = figures.not_stored()
    return {**answer, "hub": {**answer["hub"], "github_waits": waits}}


def _shown(state: str, asked: datetime, computed: datetime | None, answer: Any) -> dict[str, Any]:
    return {
        "state": "computing" if state == "asked" else state,
        "asked_at": format_time(asked),
        "computed_at": None if computed is None else format_time(computed),
        "figures": answer,
    }


def ask(
    connection: Connection, user: UUID, wg: UUID, asked: dict[str, Any], now: datetime
) -> tuple[dict[str, Any], bool]:
    """The answer of the route (module docstring) and whether a question waits, so that the caller wakes the job after
    the commit. `asked` holds `tasks`, `since` and `until`."""
    rights.require(connection, user, rights.WG_READ, wg_id=wg)
    tasks, since, until = sorted(set(asked["tasks"])), asked["since"], asked["until"]
    if not timedelta(0) < until - since <= PERIOD:
        raise HubError("request_invalid")
    known = connection.execute(_KNOWN, (tasks, wg)).fetchone()
    org = rights.wg_org(connection, wg)
    if known is None or known[0] != len(tasks) or org is None:
        raise HubError("not_found")
    question = question_of(tasks, since, until)
    row = connection.execute(_NEWEST, (wg, question)).fetchone()
    if row is not None and (row[0] == "asked" or row[2] > now - KEPT):
        state, at, computed, answer = row
        return _shown(state, at, computed, _seen(connection, user, (since, until), answer)), state == "asked"
    admitted = connection.execute(_ADMIT, (ADMISSION_LOCK, str(wg))).fetchone()
    if admitted is None or not admitted[0]:
        raise HubError("rate_limited")
    # a statement after the lock, so it sees what the request that held it before has committed
    waiting = connection.execute(
        "SELECT count(*) FROM hub.coordinator_figures WHERE wg_id = %s AND state = 'asked'", (wg,)
    ).fetchone()
    if waiting is not None and waiting[0] >= WAITING:
        raise HubError("rate_limited")
    connection.execute(_ASK, (UUID(uuid7()), org, wg, question, tasks, since, until, user, now))
    return _shown("asked", now, None, None), True


def _step(at: datetime, actor: str, detail: dict[str, Any]) -> figures.Step:
    return figures.Step(
        at=at,
        step=str(detail.get("step")),
        job=detail.get("job"),
        head=detail.get("head"),
        number=detail.get("number"),
        reason=detail.get("reason"),
        delivery=actor == "device",
        mid=detail.get("mid") is True,
        cause=detail.get("cause"),
    )


def _at_merge(connection: Connection, row: _Row, merged: datetime) -> dict[str, Any]:
    """What decides whether the merge lacked something: the reviews carried over to the merged head and what the rules
    of the repository permitted then (`figures.Pull`)."""
    key = (row.repo, row.number)
    own = connection.execute(_CARRIED, (*key, row.head)).fetchall()
    later = connection.execute(_LATER, {"merged": merged, "repo": row.repo, "number": row.number}).fetchone()
    measured = connection.execute(_MEASURED, (*key, row.head, merged)).fetchone()
    return {
        "carried": (*carry.carried_at(connection, *key), *((int(run), at) for run, at in own)),
        "later": later is not None,
        "measured": measured is not None and bool(measured[0]),
    }


AtMerge = tuple[list[figures.Check], bool]
"""Checks of the merged head as they stood at the merge, and whether one is missing the hub keeps no longer."""


def _light_runs(reads: _Reads, row: _Row, merged: datetime) -> AtMerge:
    """The newest run of each light workflow at the merged head as a check by the workflow's name (`_LIGHT`): its newest
    attempt that ended or was last seen until the merge, else its first one, which began with the run."""
    files = [f".github/workflows/{file}" for file in light.workflows_of(row.name)]
    names = dict(zip(files, light.runs_of(row.name), strict=True))
    if not names:
        return [], False
    runs: dict[str, tuple[int, list[tuple[Any, ...]]]] = {}
    for file, run, *rest in reads.rows(_LIGHT, row.github_id, row.head, row.owner, files, merged):
        newest, attempts = runs.setdefault(file, (run, []))
        if run == newest:
            attempts.append(tuple(rest))
    checks: list[figures.Check] = []
    unknown = False
    for file, (_, attempts) in runs.items():
        attempt, conclusion, began, seen = next((one for one in attempts if one[3] <= merged), attempts[-1])
        if seen > merged and attempt != 1:
            unknown = True
            continue
        ended = None if conclusion is None else seen
        checks.append(figures.Check(row.head, names[file], conclusion, began, ended, names[file]))
    return checks, unknown


def _before_merge(reads: _Reads, row: _Row, merged: datetime, kept: list[tuple[Any, ...]]) -> AtMerge:
    """For each check of the merged head whose row (`kept`, `_CHECKS`) is of a run begun after the merge, the newest one
    of its name and workflow that stood at the merge. A run between that one and the row's that was seen after the merge
    may have been running at the merge (`_EARLIER_RUNS`), so it is unknown how the check stood. So it is when the newest
    one stood then but its workflow or the row's is not known: it may be the run of another workflow. Without one that
    stood then the check did not exist yet if the row is younger than the merge, else that is unknown too."""
    late = [one for one in kept if one[2] is not None and one[2] > merged and not one[4].startswith(APART)]
    if not late:
        return [], False
    key = (row.github_id, row.head, row.owner, [one[0] for one in late])
    known = {"check_run": reads.rows(_EARLIER_RUNS, *key), "status": reads.rows(_EARLIER_STATUSES, *key, merged)}
    checks: list[figures.Check] = []
    unknown = False
    for name, _, _, _, workflow, number, kind, own in late:
        before = [one for one in known[kind] if one[0] == name and one[3] < number]
        same = [one for one in before if not workflow or one[4] in ("", workflow)]
        stood = next((one for one in same if one[5] <= merged), None)
        if stood is not None and (stood is not same[0] or "" in (workflow, stood[4])):
            unknown = True
        elif stood is not None:
            _, conclusion, ended, run, *_ = stood
            checks.append(figures.Check(row.head, name, conclusion, None, ended, workflow, run))
        elif uuid7_ms(str(own)) <= merged.timestamp() * 1000:
            unknown = True
    return checks, unknown


def _counted(row: _Row, changes: Sequence[figures.Change], run: int, model: str | None, read: bool) -> bool:
    """Whether the review is of a model the hub counts. The model it counts by (`_Row.model`) may be newer than the
    merge, so a Review 2 of another one counts as none only if the hub's own word about the reviews at the merge
    (`agent_hub.pulls.store.review_text`) shows no clean Review 2 of the head; without that word the rule of then is
    not known."""
    if run != 2 or not read or row.merged is None or row.model in (None, model):
        return True
    word = next((one.after for one in reversed(changes) if one.kind == "review" and one.at <= row.merged), None)
    return word is None or f"2:{figures.CLEAN}@head" in word


def _pull(connection: Connection, period: Period, row: _Row) -> figures.Pull:
    """Everything kept of one pull request (`figures.Pull`)."""
    reads, key = _Reads(connection), (row.repo, row.number)
    changes = tuple(figures.Change(*change) for change in reads.rows(_CHANGES, *key))
    named = [sha for change in changes if change.kind == "head" for sha in (change.before, change.after) if sha]
    heads = list(dict.fromkeys([*named, row.head]))
    checks: list[figures.Check] = []
    starts = [
        figures.Start(at, head, ",".join(sorted(names)) or "every_heavy_check", ordered=True, hub=hub)
        for at, head, names, hub in reads.rows(_ORDERED, period.wg, row.name.lower(), row.number)
    ]
    merge: dict[str, Any] = {} if row.merged is None else _at_merge(connection, row, row.merged)
    for head in heads[:HEADS]:
        kept = reads.rows(_CHECKS, row.owner, row.repo, head, [*HUB_STATUSES])
        checks += [figures.Check(head, *check[:6]) for check in kept]
        runs = reads.rows(_RUNS, row.github_id, head, row.owner)
        starts += [figures.Start(at, head, str(file)) for at, file in runs]
        if row.merged is not None and head == row.head:
            stood = (_before_merge(reads, row, row.merged, kept), _light_runs(reads, row, row.merged))
            checks += [check for found, _ in stood for check in found]
            merge["unknown"] = any(unknown for _, unknown in stood)
    return figures.Pull(
        name=f"{row.name}#{row.number}",
        number=row.number,
        created=row.created,
        head=row.head,
        merged=row.merged,
        closed=row.closed,
        release=row.release,
        changes=changes,
        reviews=tuple(
            replace(figures.Review(*review), counts=_counted(row, changes, review[1], model, read))
            for *review, model, read in reads.rows(_REVIEWS, *key)
        ),
        review_sessions=tuple(created for _, created in reads.rows(_REVIEW_SESSIONS, *key)),
        same=frozenset(str(head) for (head,) in reads.rows(_SAME, *key)),
        light=(light.STATUS,) if light.platform_runs(row.name) else light.runs_of(row.name),
        checks=tuple(checks),
        starts=tuple(sorted(starts, key=lambda start: start.at)),
        restarts=tuple((str(head), at) for head, at in reads.rows(_RESTARTS, *key)),
        cut=reads.cut or len(heads) > HEADS,
        **merge,
    )


def _outside(reads: _Reads, rows: Sequence[_Row], since: datetime) -> tuple[figures.Outside, ...]:
    """The pull requests of the task created before the period. One with the number of a pull request in it has every
    head it had as well (`_HEADS_OF`): a row of the coordinator names a head, and both may have had the same one."""
    numbers = {row.number for row in rows if row.created >= since}
    older = [row for row in rows if row.created < since]
    heads = {(row.repo, row.number): {row.head} for row in older if row.number in numbers}
    if heads:
        keys = [repo for repo, _ in heads], [number for _, number in heads]
        for repo, number, *values in reads.rows(_HEADS_OF, *keys):
            heads[repo, number].update(sha for sha in values if sha)
    return tuple(
        figures.Outside(
            row.number,
            row.created,
            f"{row.name}#{row.number}",
            frozenset(heads.get((row.repo, row.number), ())),
        )
        for row in older
    )


def read_task(pool: Any, period: Period, task: UUID) -> figures.Task:
    """The task as `figures.compute` takes it: its own rows in one transaction, then one for each pull request."""
    span = (period.since, period.until)
    with transaction(pool) as connection:
        steps, pulls, mains, turns, waits = (_Reads(connection) for _ in range(5))
        rows = [_Row(*row) for row in pulls.rows(_PULLS, task, period.until)]
        outside = _outside(pulls, rows, period.since)
        led = [row for row in steps.rows(_STEPS, task, *span) if row[2].get("mode") == store.MODE]
        on = connection.execute(_MODE, (task, store.MODE)).fetchone() is not None
        sessions = mains.rows(_MAINS, task)
        begun = turns.rows(_TURNS, [session for session, _ in sessions], *span)
        held = waits.rows(_WAITS, task, *span)
        waits_kept = _waits_kept(connection, period.since)
        named = {"pulls": pulls, "steps": steps, "sessions": mains, "prompts": turns, "github_waits": waits}
        cut = [name for name, read in named.items() if read.cut]
    inside = [row for row in rows if row.created >= period.since]
    found = []
    for row in inside:
        with transaction(pool) as connection:
            pull = _pull(connection, period, row)
        found.append(replace(pull, cut=True) if steps.cut else pull)  # without its rows no wait or job is known
    return figures.Task(
        id=str(task),
        mode=on or bool(led),
        pulls=tuple(found),
        outside=outside,
        steps=tuple(_step(*row) for row in led),
        replaced=sum(period.since <= created < period.until for _, created in sessions[1:]),
        turns=len(begun),
        waits=tuple((int(detail["held"]), int(detail["seconds"])) for (detail,) in held),
        waits_kept=waits_kept,
        cut=tuple(cut),
    )


def _load() -> dict[str, Any]:
    """The hub's load as it is stored: its waits for GitHub's budget are only in an answer to an admin (`_seen`), and
    the duration of the coordinator's passes and the requests over their maximum are kept nowhere."""
    return {
        "github_waits": figures.withheld(),
        "sweep_passes": figures.not_stored(),
        "requests_over_maximum": figures.not_stored(),
    }


def compute(pool: Any, period: Period, tasks: Sequence[UUID]) -> dict[str, Any]:
    """The figures of the tasks in the period, read in small steps (module docstring)."""
    return figures.compute([read_task(pool, period, task) for task in tasks], period.until, _load())


def run_pass(context: Any) -> int:
    """Answer the questions that wait, `PER_PASS` at most; the number of those that ended."""
    ended = 0
    for _ in range(PER_PASS):
        with transaction(context.pool) as connection:
            row = connection.execute(_CLAIM).fetchone()
        if row is None:
            break
        question, wg, tasks, since, until, attempts = row
        state, answer, now = "failed", None, context.clock()
        if attempts <= TRIES:
            try:
                answer = Jsonb(compute(context.pool, Period(wg, since, max(since, min(until, now))), tasks))
                state = "computed"
            except Exception:
                LOG.exception("coordinator.figures question=%s failed", question)
                break  # it stays asked; the next pass tries it again
        with transaction(context.pool) as connection:
            connection.execute(_END, (state, now, answer, question))
        ended += 1
    return ended


JOB = Job(JOB_NAME, INTERVAL_SECONDS, run_pass, wakeable=True)
