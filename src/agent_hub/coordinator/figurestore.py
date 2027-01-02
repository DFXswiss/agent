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
  one before it is read there (`_before_merge`), and the attempts of a light workflow likewise (`_light_runs`). The
  setting of the repository, the releases of the pull request and its task (`_LATER`) and the kept facts of the merged
  head (`_FACTS`) are read with the values `hub.row_history` kept of them. The facts say what no other row does: that
  the aggregate of the light checks the platform runs was of the base's definition (`_aggregate`), that the change was
  result rows alone, and which reviews the visual baseline carry kept (`_carry_over`). What the hub knew then but keeps
  nowhere is `figures.Check.unknown` of a check and `figures.Pull.unsure` of a review. Neither hides what it does
  keep: a check that cannot have been green however it stood is read as a failed or missing one.
- **As the live decision**: whose run or status an entry is, and which entries are checks of the head, is decided as
  `agent_hub.automerge.hubfacts` does, by the same functions where they take stored rows (`dfx_app.display`).
- **Since when**: the waits for GitHub's budget are kept since the first hour of `hub.github_budget_hour`; a period that
  begins earlier has no such figure (`_FIRST_HOUR`).

The rows of the coordinator and the waits of a task for GitHub's budget come from `hub.audit` through the partial index
`audit_task_driver`, by task, action and time.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.automerge import heavyrows, mergerules, owners, selfmerge, visual_carry
from agent_hub.automerge.rules import checks as rules
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7, uuid7_ms
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import display
from agent_hub.errors import HubError
from agent_hub.jobs import Job
from agent_hub.orgs import rights
from agent_hub.pulls import leftovers, result_rows
from agent_hub.pulls.derive import APART, HUB_STATUSES, apart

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
TOGETHER = timedelta(seconds=60)
"""How far apart the CI controller's status and check run of one report may be: then the worse one counts, else the
later one (`agent_hub.automerge.hubfacts.APART_S`)."""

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


_KEYS = {
    "r": ("core_repo", ("id",)),
    "mr": ("core_merge_rule", ("org_id", "repo", "base")),
    "vr": ("core_merge_rule", ("org_id", "repo", "base")),
    "pm": ("core_pull_merge_release", ("repo_id", "number")),
    "tm": ("task_merge_release", ("task_id",)),
    "f": ("core_pull_facts", ("repo_id", "number")),
}
"""The tables read as they stood at a merge, by their alias, with the key `hub.row_history` names their rows by."""


def _value(row: str, column: str) -> str:
    """The value, as JSON, a column of `row` (an alias of `_KEYS`) had at the merge: the history keeps the old value of
    each column a later save changed (the rows of `changed`, those since the merge), so the first of them, else the
    present one."""
    table, keys = _KEYS[row]
    same = "".join(f" AND c.row_key ->> '{key}' = {row}.{key}::text" for key in keys)
    return (
        f"COALESCE((SELECT c.old_values -> '{column}' FROM changed c WHERE c.table_name = '{table}'"
        f" AND c.old_values ? '{column}'{same} ORDER BY c.changed_at LIMIT 1), to_jsonb({row}.{column}))"
    )


def _then(row: str, column: str) -> str:
    """`_value` as text, null where the column was null then."""
    return f"({_value(row, column)} #>> '{{}}')"


def _stood(row: str) -> str:
    """The release `row` was given before the merge and not taken back until then."""
    return f"{_then(row, 'released')} = 'true' AND {_then(row, 'set_at')}::timestamptz <= %(merged)s"


_RULE = (
    "EXISTS (SELECT 1 FROM hub.core_merge_rule mr WHERE mr.org_id = r.org_id AND mr.repo = lower(r.full_name)"
    f" AND mr.base = p.base AND {_then('mr', 'merge_after')} = 'review1'"
    f" AND {_then('mr', 'set_at')}::timestamptz <= %(merged)s"
    f" AND ({_then('mr', 'pulls')} = 'all' OR {owners.ADMIN_OR_OWNER}) OFFSET 0)"
)
_OF_PULL = (
    "EXISTS (SELECT 1 FROM hub.core_pull_merge_release pm WHERE pm.repo_id = p.repo_id AND pm.number = p.number"
    f" AND {_stood('pm')} AND "
)
_OF_TASK = (
    "EXISTS (SELECT 1 FROM hub.core_pull_task lt JOIN hub.task_merge_release tm ON tm.task_id = lt.task_id"
    " AND tm.org_id = p.org_id WHERE lt.repo_id = p.repo_id AND lt.number = p.number AND lt.source = 'operation'"
    f" AND lt.at <= %(merged)s AND {_stood('tm')} AND "
)
_NODE = _then("pm", "pull_node_id")
_LISTED = f"{_then('r', 'unlisted_at')} IS NULL AND {_then('r', 'coordinated')} = 'true'"
"""The repository was a listed and coordinated one at the merge, without which neither a setting nor a release holds."""
_VERIFIED = (
    "EXISTS (SELECT 1 FROM hub.core_merge_rule vr WHERE vr.org_id = r.org_id AND vr.repo = lower(r.full_name)"
    f" AND {_then('vr', 'verified_rows')} = 'true' AND {_then('vr', 'set_at')}::timestamptz <= %(merged)s OFFSET 0)"
)
"""The setting of then, for any base of the repository, asked for the verdict of a run on the rows of the heavy runs
(`mergerules.verified_rows`)."""
_FORK = "(SELECT n.facts ->> 'fork' FROM hub.core_pull_facts n WHERE n.repo_id = p.repo_id AND n.number = p.number)"
"""Whether the head is one of a fork, which never changes, so the facts of now say it too."""
_LATER = (
    "WITH changed AS MATERIALIZED (SELECT table_name, changed_at, row_key, old_values FROM hub.row_history"
    " WHERE table_name IN ('core_merge_rule', 'core_pull_merge_release', 'task_merge_release')"
    " AND changed_at > %(merged)s UNION ALL SELECT table_name, changed_at, row_key, old_values FROM hub.row_history"
    " WHERE table_name = 'core_repo' AND changed_at > %(merged)s AND row_key ->> 'id' = %(repo)s::text"
    " AND (old_values ? 'unlisted_at' OR old_values ? 'coordinated'))"
    f" SELECT {_LISTED} AND ({_RULE} OR ({mergerules.RELEASABLE} AND ({_OF_PULL}{_NODE} = p.node_id OFFSET 0)"
    f" OR {_OF_TASK}lt.pull_id = p.github_id AND lt.role IN {owners.WRITES} OFFSET 0)))),"
    f" {_LISTED} AND {mergerules.RELEASABLE} AND ({_OF_PULL}({_NODE} IS NULL OR p.node_id IS NULL) OFFSET 0)"
    f" OR {_OF_TASK}(lt.pull_id IS NULL OR p.github_id IS NULL) AND lt.role IN ('created', 'adopted') OFFSET 0)),"
    f" {_VERIFIED}, p.head, {_FORK} FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
)
"""Whether Review 2 could follow the merge when the pull request was merged, by the setting of the repository or by an
admin's release of the pull request or of a task of it (docs/a38.md, "Which reviews Ready and a merge need";
`agent_hub.automerge.mergerules`, whose `FACT` knows only the present rows). Then whether a release stood that the hub
cannot prove to be of this pull request: a row or a link that names no ID of GitHub, as those from before the IDs were
kept (`mergerules.released_to`, `TASK_RELEASE`). Last what says whether the head owed the verdict on its heavy runs
(`heavyrows.owes`): the setting (`_VERIFIED`), the branch and whether it is one of a fork (`_FORK`).
`OFFSET 0` keeps PostgreSQL from answering a part by hashing."""
_FACTS = (
    "WITH changed AS MATERIALIZED (SELECT c.table_name, c.changed_at, c.row_key, c.old_values"
    " FROM hub.core_pull_facts f JOIN hub.row_history c ON c.table_name = 'core_pull_facts'"
    " AND c.changed_at > %(merged)s AND c.changed_at < f.built_at + interval '1 hour'"
    " AND c.row_key ->> 'repo_id' = f.repo_id::text AND c.row_key ->> 'number' = f.number::text"
    " WHERE f.repo_id = %(repo)s AND f.number = %(number)s)"
    f" SELECT k.built, k.facts -> 'checks', k.facts -> 'light_missing', k.facts -> '{rules.ROWS}',"
    f" k.facts -> '{result_rows.KEY}', k.facts -> '{visual_carry.KEY}', k.facts -> '{leftovers.KEY}'"
    f" FROM (SELECT {_then('f', 'head_sha')} AS head, {_then('f', 'base_ref')} AS target, {_then('f', 'failure')}"
    f" AS failure, {_then('f', 'built_at')}::timestamptz AS built, {_value('f', 'facts')} AS facts, p.head_sha, p.base"
    " FROM hub.core_pull_facts f JOIN hub.core_pull p ON p.repo_id = f.repo_id AND p.number = f.number"
    " WHERE f.repo_id = %(repo)s AND f.number = %(number)s OFFSET 0) k"
    " WHERE k.head = k.head_sha AND k.target = k.base AND k.failure IS NULL AND k.built <= %(merged)s"
)
"""The kept facts of exactly the merged head and base as they stood at the merge (`agent_hub.automerge.hubfacts`); no
row where the hub held none then. `built_at` is when a build was taken; it is kept some minutes later, which only the
history tells: its row names the moment the facts before it were replaced. So the history is read from the merge until
an hour after the newest build was taken, and a build taken before the merge but kept after it gives way to the facts
before it. One case leaves no row there: the very first facts of a pull request, taken before the merge and kept after
it, count as those of the merge. They say what the hub read of the head, only not that it knew it by then."""
_VISUAL = (
    "SELECT DISTINCT v.run, r.at, r.visual_base_sha, r.id::text FROM (SELECT DISTINCT ON (visual_base_sha) id, at,"
    " visual_base_sha, visual_result FROM hub.pull_record WHERE repo_id = %s AND number = %s AND head_sha = %s"
    " AND kind = 'visual_review' AND at <= %s ORDER BY visual_base_sha, at DESC, id DESC) r"
    " JOIN hub.pull_record x ON x.repo_id = %s AND x.number = %s AND x.head_sha = r.visual_base_sha"
    " AND x.kind = 'review' AND x.at <= %s JOIN hub.core_review v ON v.record_id = x.id AND v.result = 'no_defect'"
    " WHERE r.visual_result = 'approved' LIMIT %s"
)
"""The clean review runs of a reviewed head whose newest visual review at the merged head, as of the merge, approved it:
what the visual baseline carry may have kept (`agent_hub.automerge.review_columns`, `_CARRIED`)."""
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
_APP = "app "
"""How the workflow of a run of another App than GitHub Actions begins (`_WORKFLOW`)."""
_WORKFLOW = (
    f"CASE WHEN c.app_slug <> 'github-actions' THEN '{_APP}' || c.app_slug ELSE COALESCE((SELECT w.workflow_name"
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
    " WHERE c.id = k.github_id AND c.owner = %s), '') END, k.github_id, k.kind, k.id, k.started_at"
    " FROM hub.core_check k WHERE k.repo_id = %s AND k.head_sha = %s"
    " AND (k.kind = 'check_run' OR (k.kind = 'status' AND k.name <> ALL(%s)))"
    " LIMIT %s"
)
"""The check runs and the commit statuses of a head without the hub's own (`HUB_STATUSES`). A status has no time of its
completion: its last update is it. A run the hub learned of by a delivery may name no workflow: the mirror tells it,
whose key is the run and its owner. Last the start GitHub named, for which nothing stands in."""
_EARLIER_RUNS = (
    f"SELECT c.name, c.conclusion, CASE WHEN c.status = 'completed' THEN c.as_of END, c.id, {_WORKFLOW}, c.as_of"
    " FROM hub.gh_check_run c WHERE c.repository_id = %s AND c.head_sha = %s AND c.owner = %s AND c.name = ANY(%s)"
    " ORDER BY c.id DESC LIMIT %s"
)
"""The runs of a name as the mirror keeps them, the newest first, with their time: the end of one that ended, else its
start (`agent_hub.ghmirror.checks.CheckRunFact.as_of`). When an ended one began the mirror does not keep."""
_EARLIER_STATUSES = (
    "SELECT context, CASE WHEN state <> 'pending' THEN state END, CASE WHEN state <> 'pending' THEN as_of END, id,"
    f" {_NO_WORKFLOW}, as_of FROM hub.gh_status WHERE repository_id = %s AND sha = %s AND owner = %s"
    " AND context = ANY(%s) AND as_of <= %s ORDER BY id DESC LIMIT %s"
)
"""The statuses of a name that stood at the merge, the newest first. Each is of one moment, so a later one changes
nothing of what stood then."""
_AGGREGATE = (
    "SELECT 'status', CASE WHEN state <> 'pending' THEN state END, as_of, id, creator_login, NULL::bigint, NULL, NULL"
    " FROM hub.gh_status WHERE repository_id = %(github)s AND sha = %(head)s AND owner = %(owner)s"
    " AND context = %(name)s AND as_of <= %(merged)s UNION ALL"
    " SELECT 'check_run', CASE WHEN c.status = 'completed' THEN c.conclusion END, c.as_of, c.id, NULL, c.app_id,"
    f" c.app_slug, {_WORKFLOW} FROM hub.gh_check_run c WHERE c.repository_id = %(github)s AND c.head_sha = %(head)s"
    " AND c.owner = %(owner)s AND c.name = %(name)s ORDER BY 4 DESC LIMIT %(limit)s"
)
"""Every status and check run named like the aggregate of the light checks the platform runs, the newest first: a
status with the account that wrote it, a check run with the ID and the slug of its App and its workflow."""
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

    def named(self, sql: str, **params: Any) -> list[tuple[Any, ...]]:
        """`rows` of a statement with named parameters, whose bound is `limit`."""
        found = self.connection.execute(sql, {**params, "limit": ROWS + 1}).fetchall()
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


@dataclass(frozen=True)
class _Facts:
    """What the hub's kept facts of the merged head said at the merge (`_FACTS`)."""

    built: datetime
    """When the build was taken: it read no check before this moment."""
    passed: bool
    """Every check passed, and the aggregate of the light checks counted under the base's definition."""
    alone: bool
    """The whole change is result rows (`agent_hub.pulls.result_rows`)."""
    judged: bool
    """The check of the rows of the heavy runs was green, which such a change needs in place of a review."""
    carried: frozenset[tuple[Any, Any]]
    """The reviewed heads the visual baseline carry kept, each with the visual record that decided it."""
    heavy: frozenset[str]
    """The heavy checks of the base, of which a report left on the head counts for nothing (`leftovers`)."""


def _facts(connection: Connection, row: _Row, merged: datetime) -> _Facts | None:
    """The facts as they stood at the merge, None where the hub held none of exactly the merged head then."""
    values = {"merged": merged, "repo": row.repo, "number": row.number}
    found = connection.execute(_FACTS, values).fetchone()
    if found is None:
        return None
    built, checks, missing, judged, alone, carried, heavy = found
    entries = carried if isinstance(carried, list) else []
    return _Facts(
        built=built,
        passed=checks == "success" and missing is False,
        alone=alone is True,
        judged=judged == "success",
        carried=frozenset((one.get("base"), one.get("record")) for one in entries if isinstance(one, Mapping)),
        heavy=leftovers.of_facts({leftovers.KEY: heavy}),
    )


Carried = tuple[list[tuple[int, datetime]], set[int]]
"""The runs a carry kept, each with its time, and those of which the hub does not keep whether it did."""


def _carry_over(reads: _Reads, row: _Row, merged: datetime, facts: _Facts | None) -> Carried:
    """The reviews the visual baseline carry kept for the merged head at the merge: the facts of then named the
    reviewed head with the visual record that was its newest then, so a rejection recorded later changes nothing.
    Without those facts an approval alone does not say that the hub carried the review."""
    key = (row.repo, row.number)
    kept: list[tuple[int, datetime]] = []
    unsure: set[int] = set()
    for run, at, base, record in reads.rows(_VISUAL, *key, row.head, merged, *key, merged):
        if facts is None:
            unsure.add(int(run))
        elif (base, record) in facts.carried:
            kept.append((int(run), at))
    return kept, unsure


@dataclass(frozen=True)
class _Rules:
    """What the rules of the repository said at the merge (`_LATER`)."""

    follows: bool = False
    """Review 2 could follow the merge."""
    unproven: bool = False
    """Whether it could, the hub does not keep."""
    verified: bool = False
    """The verdict of a run on the rows of the heavy runs decided, never the commit status of that name."""


def _rules(connection: Connection, row: _Row, merged: datetime) -> _Rules:
    """The rules as they stood at the merge. A setting and a release act only while the hub merges by itself
    (`selfmerge.review2_after`), and no row keeps the course of that switch, which changes with a deployment alone:
    while it is off, what they permitted is not proven, and while it is on, it is taken as on at the merge as well
    (docs/platform/coordinator-figures.md, `permitted`). Whether the head owed the verdict on its heavy runs says the
    live rule. Without any facts nobody knows whether the head is one of a fork: then it is taken as one, which owes it,
    so how that check stood stays unknown."""
    found = connection.execute(_LATER, {"merged": merged, "repo": row.repo, "number": row.number}).fetchone()
    follows, unproven, asked, branch, fork = found or (None, None, None, None, None)
    acts = selfmerge.on()
    head = {"ref": branch, "repo": {"full_name": row.name} if fork == "false" else None}
    return _Rules(
        follows=follows is True and acts,
        unproven=unproven is True or (follows is True and not acts),
        verified=heavyrows.owes(row.name, {"head": head}, asked=asked is True),
    )


def _at_merge(reads: _Reads, row: _Row, merged: datetime, facts: _Facts | None, ruled: _Rules) -> dict[str, Any]:
    """What decides whether the merge lacked something: the reviews carried over to the merged head and what the rules
    of the repository permitted then (`figures.Pull`)."""
    connection, key = reads.connection, (row.repo, row.number)
    own = connection.execute(_CARRIED, (*key, row.head)).fetchall()
    measured = connection.execute(_MEASURED, (*key, row.head, merged)).fetchone()
    visual, unsure = _carry_over(reads, row, merged, facts)
    if ruled.unproven:
        unsure.add(2)
    if facts is None and row.name.lower() in result_rows.RULED:
        unsure.update((1, 2))  # nothing else the hub keeps says which files the merged head changed
    if facts is not None and facts.alone and not facts.judged:
        # the check of the rows may have turned green after the facts were built; a red one is among the checks
        unsure.update((1, 2))
    return {
        "carried": (*carry.carried_at(connection, *key), *((int(run), at) for run, at in own), *visual),
        "later": ruled.follows,
        "measured": measured is not None and bool(measured[0]),
        "rows": facts is not None and facts.alone and facts.judged,
        "unsure": frozenset(unsure),
    }


def _unknown(row: _Row, name: str, workflow: str, number: int = 0, kind: str = "check_run") -> figures.Check:
    """A check of the merged head of which the hub does not keep how it stood at the merge."""
    return figures.Check(row.head, name, None, None, None, workflow, number, kind, unknown=True)


def _light_files(row: _Row) -> list[str]:
    """The files of the light workflows of the repository as the mirror of GitHub names them."""
    return [f".github/workflows/{file}" for file in light.workflows_of(row.name)]


def _light_runs(reads: _Reads, row: _Row, merged: datetime, kept: Sequence[figures.Check]) -> list[figures.Check]:
    """The newest run of each light workflow at the merged head as a check of the workflow's file (`_LIGHT`): its newest
    attempt that ended or was last seen until the merge, else its first one, which began with the run, else unknown.
    Another workflow may have the same name. So where the mirror knows no run of the file, a job among the `kept` checks
    whose workflow has the name proves no more than that there may have been one."""
    files = _light_files(row)
    names = dict(zip(files, light.runs_of(row.name), strict=True))
    if not names:
        return []
    runs: dict[str, tuple[int, list[tuple[Any, ...]]]] = {}
    for file, run, *rest in reads.rows(_LIGHT, row.github_id, row.head, row.owner, files, merged):
        newest, attempts = runs.setdefault(file, (run, []))
        if run == newest:
            attempts.append(tuple(rest))
    checks: list[figures.Check] = []
    for file, (_, attempts) in runs.items():
        attempt, conclusion, began, seen = next((one for one in attempts if one[3] <= merged), attempts[-1])
        if seen > merged and attempt != 1:
            checks.append(_unknown(row, names[file], file))
            continue
        ended = None if conclusion is None else seen
        checks.append(figures.Check(row.head, names[file], conclusion, began, ended, file))
    begun = [one for one in kept if one.head == row.head and (one.started is None or one.started <= merged)]
    named = {one.workflow for one in begun if one.conclusion != "skipped"}
    checks += [_unknown(row, name, file) for file, name in names.items() if file not in runs and name in named]
    return checks


def _own_workflow() -> str | None:
    """What stands for the workflow of a check run of the CI controller (`_WORKFLOW`); None while its App is unknown."""
    login = light.controller()
    return None if login is None else f"{_APP}{login.removesuffix('[bot]')}"


def _failed(run: tuple[Any, ...], merged: datetime) -> bool:
    """Whether a run of the mirror (`_EARLIER_RUNS`) was red or unfinished at the merge if it was there. One whose time
    is after the merge had not ended at it, whatever it said then. That proves nothing of a run of another App, which
    may end its run a second time, nor of one whose workflow nobody knows."""
    _, conclusion, _, _, workflow, seen = run
    if seen > merged:
        return bool(workflow and (workflow == _own_workflow() or not workflow.startswith((APART, _APP))))
    return conclusion is None or conclusion in figures.RED


def _before_merge(reads: _Reads, row: _Row, merged: datetime, kept: list[tuple[Any, ...]]) -> list[figures.Check]:
    """For each check of the merged head whose row (`kept`, `_CHECKS`) is of a run begun after the merge, the newest one
    of its name and workflow that stood at the merge. A run between that one and the row's that ended after the merge
    may have been running at it (`_EARLIER_RUNS`), so it is unknown how the check stood. So it is when the newest
    one stood then but its workflow or the row's is not known: it may be the run of another workflow. Neither matters
    where that one failed and so did every newer run of the name (`_failed`): whichever counted then, it was red.
    Without one that stood then the check did not exist yet if the row is younger than the merge, else that is unknown
    too."""
    late = [one for one in kept if one[2] is not None and one[2] > merged and not one[4].startswith(APART)]
    if not late:
        return []
    key = (row.github_id, row.head, row.owner, [one[0] for one in late])
    known = {"check_run": reads.rows(_EARLIER_RUNS, *key), "status": reads.rows(_EARLIER_STATUSES, *key, merged)}
    checks: list[figures.Check] = []
    for name, _, _, _, workflow, number, kind, own, _ in late:
        before = [one for one in known[kind] if one[0] == name and one[3] < number]
        same = [one for one in before if not workflow or one[4] in ("", workflow)]
        stood = next((one for one in same if one[5] <= merged), None)
        if stood is None:
            if uuid7_ms(str(own)) <= merged.timestamp() * 1000:
                checks.append(_unknown(row, name, workflow, number, kind))
            continue
        _, conclusion, ended, run, of, _ = stood
        sure = stood is same[0] and "" not in (workflow, of)
        if sure or all(_failed(one, merged) for one in before[: before.index(stood) + 1]):
            checks.append(figures.Check(row.head, name, conclusion, None, ended, workflow if sure else of, run, kind))
        else:
            checks.append(_unknown(row, name, workflow, number, kind))
    return checks


def _left_over(row: _Row, facts: _Facts | None, check: tuple[Any, ...]) -> bool:
    """Whether the row `check` (`_CHECKS`) of the merged head of a repository whose light checks the platform runs is no
    check of it: a status, or a check run of the CI controller, of a heavy check, as the live decision leaves them out
    (`checks.without_heavy`, `without_heavy_runs`). The facts of the merge name these checks. Without them every name of
    the controller's checks may be one but those the hub knows as light; the aggregate is unknown or failed then, so
    leaving it out never makes a merge pass."""
    name, workflow, kind = check[0], check[4], check[6]
    if kind != "status" and workflow != _own_workflow():
        return False
    if facts is not None:
        return name in facts.heavy
    known = {f"{leftovers.PREFIX}{one}" for one in light.PLATFORM.get(row.name.lower(), ())}
    return bool(name.startswith(leftovers.PREFIX)) and name not in known


def _maybe_later(reads: _Reads, row: _Row, merged: datetime, kept: Sequence[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    """The check runs of the CI controller among the rows `kept` that began before the merge and ended after it while an
    older one of the name was green. The controller may create a run later than the start it names
    (`cicontrol.checkruns._create`), so nobody knows which of the two counted at the merge. Without such an older one
    the check was unfinished or not yet shown, which no merge may have."""
    ours = _own_workflow()
    open_then = [
        one
        for one in kept
        if (one[4], one[6]) == (ours, "check_run")
        and one[8] is not None
        and one[8] <= merged
        and (one[3] is None or one[3] > merged)
    ]
    if not open_then:
        return []
    names = [one[0] for one in open_then]
    older = [run for run in reads.rows(_EARLIER_RUNS, row.github_id, row.head, row.owner, names) if run[4] == ours]
    found = []
    for one in open_then:
        stood = next((run for run in older if run[0] == one[0] and run[3] < one[5] and run[5] <= merged), None)
        if stood is not None and not _failed(stood, merged):
            found.append(one)
    return found


def _foreign(
    row: _Row, merged: datetime, runs: Sequence[tuple[Any, ...]], kept: Sequence[tuple[Any, ...]]
) -> list[figures.Check]:
    """The check runs named like the aggregate that are not the controller's (`runs`, the newest first, each in the form
    of `_EARLIER_RUNS`) as the ordinary checks of the head they are (`hubfacts.Aggregate.others`): of each workflow the
    newest one at the merge. The hub's own rows (`kept`, `_CHECKS`) say when a run began. One that ended after the merge
    whose begin nobody kept may have been running at it, so how the check stood is unknown, unless every run that may
    have counted was red (`_failed`)."""
    begun = {one[5]: one for one in kept if one[6] == "check_run" and one[8] is not None}
    sources: dict[str, list[tuple[Any, ...]]] = {}
    for run in runs:
        number, of = run[3], run[4]
        if number not in begun or begun[number][2] <= merged:
            sources.setdefault(of or f"#{number}", []).append(run)
    checks: list[figures.Check] = []
    for found in sources.values():
        _, _, _, newest, of, _ = found[0]
        place = next((at for at, run in enumerate(found) if run[5] <= merged), None)
        if place != 0 and newest in begun:
            name, conclusion, began, ended, *_ = begun[newest]
            checks.append(figures.Check(row.head, name, conclusion, began, ended, of, newest))
        elif place is not None and (place == 0 or all(_failed(run, merged) for run in found[: place + 1])):
            name, conclusion, ended, number, _, _ = found[place]
            checks.append(figures.Check(row.head, name, conclusion, None, ended, of, number))
        else:
            checks.append(_unknown(row, light.STATUS, of, newest))
    return checks


@dataclass(frozen=True)
class _Entry:
    """A status or check run that may be the controller's aggregate, as it stood at the merge."""

    check: figures.Check
    at: datetime
    """The time the live decision compares two forms by: its end, of an unfinished one its start."""
    sure: bool = True
    """It was there at the merge. Of an unfinished check run that is not proven (`_run_then`)."""

    @property
    def green(self) -> bool:
        """It passed, or nobody knows that it did not (`_kept_alone`)."""
        return self.check.conclusion == "success"


def _entry(row: _Row, kind: str, conclusion: str | None, at: datetime, number: int) -> _Entry:
    ended = None if conclusion is None else at
    return _Entry(figures.Check(row.head, light.STATUS, conclusion, None, ended, figures.AGGREGATE, number, kind), at)


def _run_then(
    row: _Row, merged: datetime, run: tuple[str | None, datetime, int], kept: tuple[Any, ...] | None
) -> _Entry | None:
    """A check run of the aggregate (its conclusion, its time and its number, as in `_EARLIER_RUNS`) as it stood at the
    merge; `kept` is the hub's own row of it (`_CHECKS`), which alone says when it began. None for one that began after
    the merge. The controller writes the end of a run only with its result and never changes it again, so one that ended
    later was unfinished at the merge, whatever it said then. It may also not have been there yet: the controller may
    create a run later than the start it names (`cicontrol.checkruns._create`)."""
    conclusion, seen, number = run
    ended = None if conclusion is None else seen
    if kept is not None and conclusion is None:
        conclusion, ended = kept[1], kept[3]
    if ended is not None and ended <= merged:
        return _entry(row, "check_run", conclusion, ended, number)
    began = None if kept is None else kept[8]
    if began is not None and began > merged:
        return None
    unfinished = _entry(row, "check_run", None, min(seen, merged) if began is None else began, number)
    return replace(unfinished, sure=False)


def _kept_alone(row: _Row, merged: datetime, kept: Sequence[tuple[Any, ...]], forms: Collection[str]) -> list[_Entry]:
    """The entries of the hub's own rows `kept` that the mirror does not know, of which nobody kept whose they are, or
    that began after the merge. One that began until the merge is taken as it stood at it. One that began later replaced
    what the row held before: where the mirror has none of the controller in this form (`forms`) and the hub kept the
    row before the merge, there was one, of which nothing is known. It is taken as green, the best it can have been."""
    entries: list[_Entry] = []
    for one in kept:
        _, conclusion, began, ended, _, number, kind, own, _ = one
        found = None
        if began is not None and kind == "check_run":
            found = _run_then(row, merged, (conclusion, ended or began, number or 0), one)
        elif began is not None and began <= merged:
            found = _entry(row, kind, conclusion, began, number or 0)
        if found is None and kind not in forms and uuid7_ms(str(own)) <= merged.timestamp() * 1000:
            found = _entry(row, kind, "success", merged, number or 0)
        if found is not None:
            entries.append(found)
    return entries


def _stands(red: _Entry, hopes: Sequence[_Entry]) -> bool:
    """Whether the red entry, if it was there, counted although each of `hopes` may have been green, as
    `hubfacts._deciding` decides: of one form the newer entry counts, of two forms the red one unless the other is more
    than `TOGETHER` later."""
    return all(
        hope.check.id < red.check.id if hope.check.kind == red.check.kind else hope.at <= red.at + TOGETHER
        for hope in hopes
    )


def _aggregate(
    reads: _Reads, row: _Row, merged: datetime, kept: list[tuple[Any, ...]], facts: _Facts | None
) -> list[figures.Check]:
    """The aggregate `light.STATUS` of the merged head at the merge, for a repository whose light checks the platform
    runs (`agent_hub.automerge.hubfacts`, "Light checks the platform runs"), with the other checks of its name. Only the
    CI controller's own newest status (`light.controller`) and check run (`display.own`) count. A status of another
    account neither passes nor fails the head; a check run of another App is a check of the head like any other
    (`_foreign`), and one whose App contradicts itself stands apart (`display.unproven`).

    A red entry of the controller is decided first (`_stands`). A green one counts only under the digest of the base's
    definition, which no row of the mirror holds: the facts that stood at the merge prove it when they were built after
    it and said that everything passed. Without that proof it is unknown how the aggregate stood. So it is while a newer
    entry names nobody, or is one the hub's own rows alone know (`_kept_alone`): it may be the controller's. Such a red
    check run counts like one of the controller, since a foreign one is a red check as well. Of the controller's check
    runs the older ones count too until one that surely stood at the merge (`_run_then`): an unfinished newer one that
    may not have been there yet leaves the aggregate unknown only beside a green one. Where no entry can have been green
    the aggregate was red, unfinished or missing, whoever wrote them."""
    values = {"github": row.github_id, "head": row.head, "owner": row.owner, "name": light.STATUS, "merged": merged}
    found = reads.named(_AGGREGATE, **values)
    login, rows = light.controller(), {one[5]: one for one in kept if one[6] == "check_run"}
    own: list[_Entry] = []
    nameless: list[_Entry] = []
    foreign: list[tuple[Any, ...]] = []
    surely: dict[str, int] = {}  # of each form the number of the controller's newest entry that stood at the merge
    gone: set[int] = set()  # the check runs begun after the merge
    for kind, conclusion, seen, number, account, app, slug, workflow in found:
        proven = login is not None and any((account, app, slug))
        if proven and not (account == login if kind == "status" else display.own(app, slug)):
            if kind == "check_run":
                of = apart(number) if slug is None or display.unproven(app, slug) else workflow
                foreign.append((light.STATUS, conclusion, None if conclusion is None else seen, number, of, seen))
            continue
        entry: _Entry | None = _entry(row, kind, conclusion, seen, number)
        if kind == "check_run":
            entry = _run_then(row, merged, (conclusion, seen, number), rows.get(number))
        if entry is None:
            gone.add(number)
        elif not proven:
            nameless.append(entry)
        elif kind not in surely:
            own.append(entry)
            if entry.sure:
                surely[kind] = number
    known = {(kind, number) for kind, _, _, number, *_ in found}
    unseen = [one for one in kept if (one[6], one[5]) not in known]
    named = [one for one in unseen if one[6] == "check_run" and one[4]]  # another App or a workflow of GitHub wrote it
    checks = [*_foreign(row, merged, foreign, kept), *_before_merge(reads, row, merged, named)]
    checks += [figures.Check(row.head, *one[:7]) for one in named]
    alone = [one for one in unseen if one not in named]
    alone += [rows[number] for number in gone]  # such a row may have held an older run at the merge
    nameless += _kept_alone(row, merged, alone, {one.check.kind for one in own})
    later = [one for one in nameless if one.check.id > surely.get(one.check.kind, -1)]
    # an older status is replaced whoever wrote it, an older red check run only if it is the controller's
    runs = [one for one in nameless if one.check.kind == "check_run" and not one.green]
    greens = [one for one in own if one.green]
    hopes = [*greens, *(one for one in later if one.green)]
    reds = [*(one for one in own if not one.green), *(one for one in runs if one in later)]
    stands = [one for one in reds if _stands(one, hopes)]
    sure = [one.check for one in stands if one.sure]
    if sure or not hopes:
        return [*checks, *sure]
    doubted = later or runs or stands
    if greens and not doubted and facts is not None and facts.passed and max(one.at for one in greens) <= facts.built:
        return [*checks, *(one.check for one in greens)]
    return [*checks, _unknown(row, light.STATUS, figures.AGGREGATE)]


def _heavy_rows(row: _Row, ruled: _Rules, facts: _Facts | None) -> list[figures.Check]:
    """What stands for the commit status `rules.HEAVY_ROWS` of a merged head that owed the verdict of a run on its heavy
    runs: then that status only showed the verdict and decided nothing (`hubfacts._check_facts`). The facts of the merge
    keep the verdict. Where they name no green one, a later run may have passed, so how it stood is unknown."""
    if not ruled.verified or (facts is not None and facts.judged):
        return []
    return [_unknown(row, rules.HEAVY_ROWS, "commit status", kind="status")]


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
    facts = None if row.merged is None else _facts(connection, row, row.merged)
    ruled = _Rules() if row.merged is None else _rules(connection, row, row.merged)
    merge: dict[str, Any] = {} if row.merged is None else _at_merge(reads, row, row.merged, facts, ruled)
    platform = light.platform_runs(row.name)
    for head in heads[:HEADS]:
        every = reads.rows(_CHECKS, row.owner, row.repo, head, [*HUB_STATUSES])
        reported = [check for check in every if platform and check[0] == light.STATUS]  # `_aggregate` judges them
        rows = ruled.verified, rules.HEAVY_ROWS, "status"  # `_heavy_rows` judges these
        judged = [*reported, *(check for check in every if (True, check[0], check[6]) == rows)]
        kept = [check for check in every if check not in judged]
        if platform and row.merged is not None and head == row.head:
            judged += [check for check in kept if _left_over(row, facts, check)]
            unclear = _maybe_later(reads, row, row.merged, [check for check in kept if check not in judged])
            checks += [_unknown(row, check[0], check[4], check[5]) for check in unclear]
            judged += unclear
            kept = [check for check in kept if check not in judged]
        checks += [figures.Check(head, *check[:7]) for check in kept]
        checks += [replace(figures.Check(head, *check[:7]), counts=False) for check in judged]
        runs = reads.rows(_RUNS, row.github_id, head, row.owner)
        starts += [figures.Start(at, head, str(file)) for at, file in runs]
        if row.merged is not None and head == row.head:
            checks += [*_before_merge(reads, row, row.merged, kept), *_heavy_rows(row, ruled, facts)]
            checks += _light_runs(reads, row, row.merged, checks)
            if platform:
                checks += _aggregate(reads, row, row.merged, reported, facts)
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
        light=(figures.AGGREGATE,) if platform else tuple(_light_files(row)),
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
