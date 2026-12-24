"""The scope of Review 1 of a later round in the working mode `coordinator` (ADR-1476; switch
`coordinator_review1_scope` of `agent_hub.features`).

The owner's decision of 2026-12-17: from round 2 on, Review 1 gets its scope from the hub - the interdiff since the last
reviewed head, the touched files and the open findings; Review 2 stays a full review. This module writes that scope.

- **Due** (`due`, `judge_due`): in the reader's pass after the carry-over (`agent_hub.coordinator.carry`), on its loop
  and budget, at most every `carry.PASS_SECONDS` and `carry.PER_PASS` tasks at a time, while the switch is on: the tasks
  with the mode on whose state is at the pull request's current head (not `done` or `closed`), with no scope yet, no
  Review 1 comment of the head, and an earlier head with a clean Review 1 of the pull request's author
  (`carry.candidates`: the last reviewed head). A head whose Review 1 the hub carried over is scoped too: when its light
  checks do not start, it gets its own Review 1 (`machine.State.own_review1`), and that job names the scope. Each pass
  goes on after the last task it looked at.
- **Findings** (`findings`): the review comments with defects on other heads of the pull request since that Review 1,
  newest first, at most `FINDINGS_MAX` - a Review 2 that found defects, or a record a person posted; Review 1 posts only
  clean records, so its findings went to the session in the review job and are fixed in the head. Only rows with a
  comment ID count: a review row whose source is a review record (pull request records) names no comment.
- **Judged** (`judge`), with the hub's read-only App (ADR-1137): three comparisons, read without the ETag cache
  (`GitHubApp.rest` `keep` false, E-67) - the interdiff (`compare/{reviewed}...{head}`) and the own diff of each head
  against the base branch (`compare/{base}...{sha}`, which names its merge base). The touched files are the files of
  the interdiff that the pull request's own diff changes at the head or changed at the reviewed head (a name or a
  former name of a rename), so a file the new head reverted to the base is touched too; what came in only with a
  merge of the moved base is no change of the pull request (ADR-1193). `scoped` names them with the changed lines of
  the interdiff in them and of the whole own diff, the merge bases and the findings; `full` - Review 1 reviews the
  whole diff as before - when a comparison may be cut (`carry.MAX_FILES` files, a next page) or out of form
  (`cut`), when more than `FILES_MAX` files are touched (`wide`), or when a read failed (`unread`). A read the budget
  holds ends the pass; a transient failure records nothing, so the next pass reads again.
- **Kept** (`keep`): in the mode's driver state of the task (`machine.State.scope`), only while the state is still at
  the judged head and has no scope; the history of `hub.task_mode` keeps every earlier state (E-66). Paths, counts,
  SHAs and comment IDs only (E-67).
- **Measured**: the driver state's history holds per later head the scope with `interdiff_lines` and `own_lines`, the
  job names the scope, and the Review 1 comment of a scoped round carries the line of `texts.SCOPE_LINE`; the cost of a
  Review 1 run is the usage of the review session the job starts (ADR-1476, "Measurement").
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, cast
from urllib.parse import quote
from uuid import UUID

import psycopg

from agent_hub import github_access
from agent_hub.automerge.rules.read import is_holding
from agent_hub.db.pool import transaction
from agent_hub.features import COORDINATOR_REVIEW1_SCOPE
from agent_hub.modes import store as modes
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError
from agent_hub.sessions.taskstate import TaskRow

from . import carry, store
from .machine import FULL, SCOPED, Scope, State

Connection = psycopg.Connection[Any]
FILES_MAX = 100
"""The most touched files a scope names; more is a wide change, and Review 1 reviews the whole diff (`wide`)."""
FINDINGS_MAX = 20
"""The most earlier review comments with findings a scope names, the newest first."""
CUT, WIDE, UNREAD = "cut", "wide", "unread"
REASONS = (CUT, WIDE, UNREAD)
"""Why a scope is `full` (module docstring, "Judged")."""
_DUE = (
    carry.TASK_PULL + " AND tm.driver_state->>'step' NOT IN ('done', 'closed')"
    " AND coalesce(tm.driver_state->'scope', 'null'::jsonb) = 'null'::jsonb"
    " ORDER BY tm.task_id LIMIT %s"
)
_FINDINGS = (
    "SELECT comment_id FROM hub.core_review WHERE repo_id = %s AND number = %s AND result = 'defects'"
    " AND comment_id IS NOT NULL AND head_sha IS DISTINCT FROM %s AND at >= %s"
    " ORDER BY at DESC, comment_id DESC LIMIT %s"
)
"""The review comments with defects (module docstring, "Findings"): rows with a comment ID only - a row with a review
record as its source (`hub.core_review.record_id`, pull request records) names no comment."""


@dataclass(frozen=True)
class Due:
    """A task whose later head lacks the scope of its Review 1 (module docstring, "Due")."""

    task_id: UUID
    repo: str
    base: str
    head: str
    reviewed: carry.Candidate
    findings: tuple[int, ...]
    org_id: UUID | None = None
    """The task's organization: only its own installation reads for it (`judge_due`, ADR-1778)."""


def findings(connection: Connection, repo_id: UUID, number: int, head: str, since: datetime) -> tuple[int, ...]:
    """The review comments with defects on other heads since `since` (module docstring, "Findings")."""
    rows = connection.execute(_FINDINGS, (repo_id, number, head, since, FINDINGS_MAX)).fetchall()
    return tuple(int(row[0]) for row in rows)


def due(connection: Connection, limit: int = carry.PER_PASS, after: UUID = store.FIRST) -> tuple[list[Due], UUID]:
    """The due tasks among at most `limit` tasks from the one after `after` on (module docstring, "Due"), and where the
    next pass goes on: after the last task looked at when `limit` were looked at, else from the first."""
    found: list[Due] = []
    rows = connection.execute(_DUE, (store.MODE, after, limit)).fetchall()
    for row in rows:
        task_id, _state, repo, repo_id, number, head, base, author, org_id = row
        own = {int(run[0]) for run in connection.execute(carry.OWN, (repo_id, number, head)).fetchall()}
        reviewed = carry.candidates(connection, repo_id, number, head, author).get(1)
        if reviewed is None or 1 in own:
            continue
        noted = findings(connection, repo_id, number, head, cast(datetime, reviewed.at))
        found.append(Due(cast(UUID, task_id), str(repo), str(base), head, reviewed, noted, org_id))
    return found, cast(UUID, rows[-1][0]) if len(rows) == limit else store.FIRST


def _files(answer: Any) -> list[dict[str, Any]] | None:
    """The file list of a comparison, None when it may be cut or is out of form."""
    data = answer.data if isinstance(answer.data, dict) else {}
    files = data.get("files")
    if answer.has_next or not isinstance(files, list) or len(files) >= carry.MAX_FILES:
        return None
    if not all(isinstance(item, dict) and isinstance(item.get("filename"), str) for item in files):
        return None
    return cast(list[dict[str, Any]], files)


def _merge_base(answer: Any) -> str | None:
    data = answer.data if isinstance(answer.data, dict) else {}
    found = data.get("merge_base_commit")
    sha = found.get("sha") if isinstance(found, dict) else None
    return sha if isinstance(sha, str) and carry.SHA.fullmatch(sha) else None


def _changes(item: Mapping[str, Any]) -> int:
    value = item.get("changes")
    return value if type(value) is int and value >= 0 else 0


def scoped(
    item: Due,
    interdiff: Sequence[Mapping[str, Any]],
    owns: tuple[Sequence[Mapping[str, Any]], Sequence[Mapping[str, Any]]],
    bases: tuple[Any, Any],
    at: Any,
) -> Scope:
    """The scope of the comparisons (module docstring, "Judged"): the touched files - of the own diff of the head or of
    the reviewed head (`owns`), so a file the new head reverted to the base is touched too -, the changed lines and the
    merge bases."""
    own, reviewed_own = owns
    names = {
        str(entry[key])
        for entry in (*own, *reviewed_own)
        for key in ("filename", "previous_filename")
        if entry.get(key)
    }
    touched = [entry for entry in interdiff if entry["filename"] in names or entry.get("previous_filename") in names]
    files = tuple(sorted({str(entry["filename"]) for entry in touched}))
    reviewed = item.reviewed
    if len(files) > FILES_MAX:
        return Scope(FULL, reviewed.head, reviewed.comment_id, at, reason=WIDE)
    return Scope(
        SCOPED,
        reviewed.head,
        reviewed.comment_id,
        at,
        base_from=bases[0],
        base_to=bases[1],
        files=files,
        interdiff_lines=sum(_changes(entry) for entry in touched),
        own_lines=sum(_changes(entry) for entry in own),
        findings=item.findings,
    )


async def judge(app: GitHubApp, item: Due, now: datetime) -> Scope | None:
    """The scope of `item` (module docstring, "Judged"); None after a transient failure (nothing is recorded); a failure
    the budget holds is raised."""
    reviewed = item.reviewed
    full = Scope(FULL, reviewed.head, reviewed.comment_id, now)
    prefix, base = f"/repos/{item.repo}/compare/", quote(item.base, safe="")
    try:
        interdiff = await app.rest(f"{prefix}{reviewed.head}...{item.head}", keep=False)
        mine = await app.rest(f"{prefix}{base}...{item.head}", keep=False)
        theirs = await app.rest(f"{prefix}{base}...{reviewed.head}", keep=False)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None if error.code in carry.TRANSIENT else replace(full, reason=UNREAD)
    files, own, reviewed_own = _files(interdiff), _files(mine), _files(theirs)
    if files is None or own is None or reviewed_own is None:
        return replace(full, reason=CUT)
    return scoped(item, files, (own, reviewed_own), (_merge_base(theirs), _merge_base(mine)), now)


def keep(connection: Connection, task_id: UUID, head: str, found: Scope, now: datetime) -> bool:
    """Keep the scope in the task's driver state while it is at `head` and has none (module docstring, "Kept"); whether
    it changed. A row another transaction holds is left to the next pass."""
    row = connection.execute(store.ROW, (task_id, store.MODE)).fetchone()
    if row is None:
        return False
    state = State.of(row[0])
    if state.head != head or state.scope is not None:
        return False
    after = replace(state, scope=found)
    kept = store.with_others(row[0], after.json(now))  # the other open pull requests' states stay
    modes.keep_hub_driver(connection, TaskRow(*row[1:]), store.MODE, kept, now=now)
    return True


_last: list[float | None] = [None]
"""The time of this process's last pass (`judge_due`); a new process judges at its first pass."""
_after: list[UUID] = [store.FIRST]
"""Where the next pass goes on (`due`), so every task is looked at in turn."""


async def judge_due(context: Any, app: GitHubApp) -> int:
    """One pass of scopes in the reader's pass (module docstring, "Due"); the number of tasks it changed."""
    if not context.config.features.enabled(COORDINATOR_REVIEW1_SCOPE):
        return 0
    now = store.in_ms(context.clock())
    last = _last[0]
    if last is not None and now.timestamp() - last < carry.PASS_SECONDS:
        return 0
    _last[0] = now.timestamp()
    with transaction(context.pool) as connection:
        found, _after[0] = due(connection, carry.PER_PASS, _after[0])
    kept = 0
    allowed = github_access.scope_of(context)
    for item in found:
        if allowed is not None and not allowed.permits(item.org_id, item.repo):
            continue  # the task's organization holds no installation here, or not this repository (ADR-1778)
        scope = await judge(app, item, now)
        if scope is None:
            continue
        with transaction(context.pool) as connection:
            kept += keep(connection, item.task_id, item.head, scope, now)
    return kept
