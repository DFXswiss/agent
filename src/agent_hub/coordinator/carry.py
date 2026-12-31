"""The carry-over of Review 1 and Review 2 in the working mode `coordinator` (ADR-1468; switch
`coordinator_review_carry` of `agent_hub.features`).

The owner's decision of 2026-12-17 (ADR-1153 amended): a carry-over record written by the hub counts as Review 1 /
Review 2 of a new head when the hub proves that the task's own diff did not change. This module writes that record.

- **Candidates** (`candidates`): for each review run the newest A38 review comment of the pull request's author on
  another head (`hub.core_review`, the author's comments only, as the guard counts them; a row of a review record has
  no comment and is none); a run whose newest comment reports no defect may carry over to the head. While
  `records_decide` is on the candidates are the review records instead (`RECORD_CANDIDATES`, docs/platform/
  pull-request-records.md, "With the record deciding"): per run the newest review record on another head, a clean one
  may carry over; no comment is a candidate then, also none from before the activation.
- **Judged** (`judge`): with the hub's read-only App (ADR-1137), never with a device. The comparison of each head with
  the base branch (`GET /repos/{repo}/compare/{base}...{sha}`) names its merge base and its own diff, the diff from the
  merge base to the head. The same tree of both heads (`GET /repos/{repo}/git/commits/{sha}`) on the same merge base -
  a message-only change, or a commit without a change - is `carried` with the evidence `tree`; the same tree on
  another merge base is no proof (a merge of the base resolved by keeping the own side keeps the tree and changes the
  own diff). Else the same `patch_id` of the own diffs is `carried` with the evidence `patch_id`, another one
  `changed`. So is a head that adds nothing to its base (`NOTHING`), whatever its tree: nothing of what was reviewed
  is left. A comparison that may be cut (`MAX_FILES` files, a next page) or a file without a patch (binary, too
  large, a mode change) proves no patch-id: `unproven`, unless tree and merge base prove it. Review 2 carries over
  only when its comment's block names the older head with the integer defects 0 and, where the approval policy names
  the model of Review 2 for the base, that model on every pass lane (ADR-1153) - else `unproven`; a Review 2 record
  is judged from its clear facts with no read (its clean review row of its own head and the lanes' model). A read
  the budget holds ends the pass (`HOLDING`); a transient failure (`TRANSIENT`) records nothing, so the next pass
  reads again; any other failure is `unproven`.
- **The patch-id** (`patch_id`): `git patch-id --stable --verbatim` on GitHub's patches - each file's hunks without
  their line numbers, every line with its whitespace (an indentation can change what code does), the files in the
  order of their names, hashed with SHA-256 together with each file's status and names. Two heads with the same
  patch-id show a reviewer the same diff; a change of the base inside a hunk's context changes it.
- **Kept** (`keep`): the judgement of each run in the mode's driver state of the task (`machine.State.carry`), only
  while the state is still at the judged head; the history of `hub.task_mode` keeps every earlier state (E-66). The hub
  keeps no code (E-67): tree SHAs, patch-ids, head SHAs and comment or record IDs only; a comparison is read without
  the ETag cache (`GitHubApp.rest` `keep` false), so its patches leave the process with the judgement.
- **Due** (`due`, `judge_due`): in the reader's pass, on its loop and budget, at most every `PASS_SECONDS` and
  `PER_PASS` tasks at a time, while the switch is on: the tasks with the mode on whose state is at the pull request's
  current head and lacks a judgement of a run that has a candidate and no review comment of the head. Each pass goes
  on after the last task the pass before looked at, so every task is looked at in turn. While `records_decide` is on
  only the judgements that name a record count toward a run (`RECORD_DUE`), so a head judged from comments before the
  activation is judged again from its records, and a new judgement replaces the old one of its run (`keep`).
- **Counted** (`covered`): a merge obligation of ADR-1153 counts a carried run as the review of the merged head
  (`agent_hub.tasks.obligations`): a record the hub wrote while the switch was on keeps counting for the head it names,
  in the driver state's own pull request or in one kept under `others` (ADR-1417 addendum "Every open pull request",
  also a merged one); the machine counts a record only while the switch is on (`machine.Facts.carry_on`), also in a
  kept state, and only a judgement of the source `records_decide` names (`machine.State.judged`): a comment while it
  is on, a record while it is off counts for nothing. Auto-merge and `github.merge` count no carried review (ADR-1468
  section 6): the closing comment says that a person merges such a head. No judgement counts for a head that adds
  nothing to its base (`agent_hub.pulls.unchanged`), also none kept before the hub judged such a head `changed`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, cast
from urllib.parse import quote
from uuid import UUID

import psycopg

from agent_hub import github_access
from agent_hub.agents import review2_fallback
from agent_hub.automerge.rules import policy
from agent_hub.automerge.rules.read import is_holding
from agent_hub.automerge.rules.review import models_named
from agent_hub.db.pool import transaction
from agent_hub.features import COORDINATOR_REVIEW_CARRY, RECORDS_DECIDE
from agent_hub.modes import store as modes
from agent_hub.pulls import review_source
from agent_hub.pulls.a38_reviews import ReviewError, parse_review_block
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError
from agent_hub.pulls.unchanged import unchanged
from agent_hub.sessions.taskstate import TaskRow

from . import machine, store
from .failing import readable
from .machine import CARRIED, CHANGED, PATCH_ID, TREE, UNPROVEN, Carry, State

Connection = psycopg.Connection[Any]
MAX_FILES = 300
"""GitHub's comparison lists at most this many files: a list that long may be cut."""
PER_PASS = 5
PASS_SECONDS = 30.0
TRANSIENT = frozenset({"unavailable", "timeout", "unreachable"})
"""Failures that record nothing: the next pass reads again (module docstring, "Judged")."""
SHA = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")
_CANDIDATES = (
    "SELECT DISTINCT ON (run) run, comment_id, head_sha, result, at FROM hub.core_review WHERE repo_id = %s"
    " AND number = %s AND author = %s AND comment_id IS NOT NULL AND head_sha IS NOT NULL AND head_sha <> %s"
    " ORDER BY run, at DESC, comment_id DESC"
)
"""The newest review of each run of the author on another head (module docstring, "Candidates"): rows with a
comment ID only - a row with a review record as its source (`hub.core_review.record_id`, written with the pull
request's author while `records_decide` is on) names no comment, and a candidate is a comment."""
RECORD_CANDIDATES = (
    "SELECT DISTINCT ON (x.run) x.run, x.id, x.head_sha, v.result, x.at, v.model FROM hub.pull_record x"
    " LEFT JOIN hub.core_review v ON v.record_id = x.id"
    " WHERE x.repo_id = %s AND x.number = %s AND x.kind = 'review' AND x.head_sha <> %s"
    " ORDER BY x.run, x.at DESC, x.id DESC"
)
"""The newest review record of each run on another head with the result and the model of its review row, while
`records_decide` is on (module docstring, "Candidates"; docs/platform/pull-request-records.md, "What follows a record
instead of a comment"): the records of the pull request by `pull_record_by_pull`, each review row by
`core_review_record`. No comment is a candidate then, also none from before the activation. A record stored while
the switch was off has no review row (`records.store.decide_review` writes it only while on): as the newest of its
run it names no result and is no candidate, and no older clean record takes its place (Review 2 of #2429)."""
OWN = {
    records: "SELECT DISTINCT run FROM hub.core_review v WHERE repo_id = %s AND number = %s AND head_sha = %s"
    f" AND {review_source.row(records)}"
    for records in (False, True)
}
"""The review runs that have a review of the head itself, by the switch `records_decide` (`review_source.row`): a row
with a review record as its source while on, a comment while off; nothing is carried onto a head that has its own
review of that run, and a row of the other source is history that counts for nothing."""
TASK_PULL = (
    "SELECT tm.task_id, tm.driver_state, x.full_name, x.repo_id, x.number, x.head_sha, x.base, x.author,"
    " t.org_id FROM hub.task_mode tm JOIN hub.task t ON t.id = tm.task_id JOIN LATERAL (SELECT r.full_name, p.repo_id,"
    " p.number, p.head_sha, p.base, p.author, p.state, coalesce(r.private, true) AS private FROM hub.core_pull_task ct"
    " JOIN hub.core_pull p ON p.repo_id = ct.repo_id AND p.number = ct.number JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE ct.task_id = tm.task_id AND r.org_id = t.org_id"
    " AND (ct.role = 'created' OR ct.source = 'title') AND r.full_name IS NOT NULL"
    " AND r.unlisted_at IS NULL AND r.coordinated"
    + store.UNHANDED
    + store.SOLE
    + " ORDER BY p.number DESC, p.read_at DESC"
    " LIMIT 1) x ON true"
    " WHERE tm.mode = %s AND tm.state = 'on' AND t.state <> 'closed' AND x.state = 'open'"
    " AND tm.driver_state->>'head' = x.head_sha AND tm.task_id > %s"
)
"""The tasks with the mode on whose driver state is at the open pull request's current head (the pull request of
`store.facts`, of a repository the task's own organization lists: never a core pull request of another organization,
ADR-1778, never one the task handed back, `store.UNHANDED`, and never one another task drives, `store.SOLE`), with the
task's organization, after the task `%s`; the caller adds its own conditions and the order by the task's ID
(`agent_hub.coordinator.scope` too)."""
_DUE = (
    TASK_PULL + " AND NOT x.private AND tm.driver_state->>'step' NOT IN ('done', 'closed')"
    " AND jsonb_array_length(coalesce(tm.driver_state->'carry', '[]'::jsonb)) < 2"
    " ORDER BY tm.task_id LIMIT %s"
)
"""The tasks of `due` (the pull request of `store.facts`), in turn by their IDs after the last one looked at."""
RECORD_DUE = (
    TASK_PULL + " AND NOT x.private AND tm.driver_state->>'step' NOT IN ('done', 'closed')"
    " AND (SELECT count(*) FROM jsonb_array_elements(CASE WHEN jsonb_typeof(tm.driver_state->'carry') = 'array'"
    " THEN tm.driver_state->'carry' ELSE '[]'::jsonb END) c WHERE c ? 'record_id') < 2"
    " ORDER BY tm.task_id LIMIT %s"
)
"""`_DUE` while `records_decide` is on: only judgements that name a review record count toward the two runs, so a head
whose judgements name comments from before the activation is judged again from its records."""


def _carried(repo: str, number: str) -> str:
    """SQL of the carried judgements of the core pull request the expressions `repo` and `number` name."""
    return (
        "SELECT s.state->'carry' AS carry FROM hub.core_pull p JOIN hub.core_pull_task ct ON ct.repo_id = p.repo_id"
        " AND ct.number = p.number JOIN hub.core_repo r ON r.id = p.repo_id"
        " JOIN hub.task_mode tm ON tm.task_id = ct.task_id AND tm.mode = %s"
        # the driver state's own pull request and every one kept under `others` (ADR-1417 addendum "Every open pull
        # request"), each at its own head
        " CROSS JOIN LATERAL (SELECT tm.driver_state AS state UNION ALL SELECT o.value FROM"
        f" jsonb_each(coalesce(tm.driver_state->'{store.OTHERS}', '{{}}'::jsonb)) o) s"
        f" WHERE p.repo_id = {repo} AND p.number = {number} AND s.state->>'head' = p.head_sha"
        " AND s.state->>'number' = p.number::text AND s.state->>'repo' = r.full_name"
        # a judgement kept before `NOTHING` was known counts for no head that adds nothing to its base
        f" AND NOT {unchanged('p')}"
    )


_CARRIED = _carried("%s", "%s")
_CARRIED_NAMED = (
    "SELECT k.n, c.carry FROM unnest(%s::uuid[], %s::text[], %s::int[]) WITH ORDINALITY"
    " AS k(org_id, full_name, number, n) JOIN hub.core_repo l ON l.org_id = k.org_id AND l.full_name = k.full_name"
    f" AND l.unlisted_at IS NULL AND l.coordinated CROSS JOIN LATERAL ({_carried('l.id', 'k.number')} OFFSET 0) c"
)
"""`_CARRIED` of several core pull requests, each named by its organization, repository and number as a report of
merged pull requests names it, with its position (from 1); a name of no listed core repository has none. `OFFSET 0`
keeps the lookup of one pull request a query of its own, so the planner neither joins nine relations at once nor reads
the driver states of other tasks (ADR-1191)."""


@dataclass(frozen=True)
class Candidate:
    """The newest clean review comment of a run on another head (module docstring, "Candidates"), or while
    `records_decide` is on the newest clean review record (`record_id`, `comment_id` None)."""

    run: int
    comment_id: int | None
    head: str
    at: datetime | None = field(default=None, compare=False)
    """When the comment was posted (the scope of a later Review 1 names the findings after it, ADR-1476)."""
    record_id: UUID | None = None
    """The review record of the candidate while the records decide; None for a comment."""
    model: str | None = field(default=None, compare=False)
    """The model every pass lane of the record names (its review row's `model`, None for lanes of several models), so
    a Review 2 record is judged from its clear facts (`Reads.review2_counts`)."""


def candidates(
    connection: Connection, repo_id: UUID, number: int, head: str, author: str, *, records: bool = False
) -> dict[int, Candidate]:
    """The runs whose newest review comment of the pull request's author on another head reports no defect, with it;
    with `records` (the switch `records_decide`) the runs whose newest review record on another head is clean
    (`RECORD_CANDIDATES`), and no comment counts."""
    if records:
        found = connection.execute(RECORD_CANDIDATES, (repo_id, number, head)).fetchall()
        return {
            int(row[0]): Candidate(int(row[0]), None, str(row[2]), row[4], cast(UUID, row[1]), row[5])
            for row in found
            if row[3] == machine.NO_DEFECT
        }
    rows = connection.execute(_CANDIDATES, (repo_id, number, author, head)).fetchall()
    return {
        int(row[0]): Candidate(int(row[0]), int(row[1]), str(row[2]), row[4])
        for row in rows
        if row[3] == machine.NO_DEFECT
    }


def patch_id(files: object) -> str | None:
    """The patch-id of an own diff from GitHub's file list of a comparison (module docstring, "The patch-id"); None
    when the list may be cut or a file names no patch: nothing is proven then. A rename without a change has no patch
    and counts with an empty one."""
    if not isinstance(files, list) or len(files) >= MAX_FILES:
        return None
    parts: list[tuple[str, str]] = []
    for item in files:
        if not isinstance(item, dict):
            return None
        name, status, previous, patch = (item.get(key) for key in ("filename", "status", "previous_filename", "patch"))
        if not isinstance(name, str) or not isinstance(status, str) or not isinstance(previous, str | None):
            return None
        if patch is None and status == "renamed" and item.get("changes") == 0:
            patch = ""
        if not isinstance(patch, str):
            return None
        lines = ("@@" if _HUNK.match(line) else line for line in patch.split("\n"))
        text = "\0".join((status, previous or "", name, *lines))
        parts.append((name, hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()))
    joined = "\n".join(f"{name}\0{digest}" for name, digest in sorted(parts))
    return hashlib.sha256(joined.encode("utf-8", "surrogatepass")).hexdigest()


NOTHING = patch_id([])
"""The patch-id of a head that adds nothing to its base."""


@dataclass(frozen=True)
class Due:
    """A task whose head lacks the judgement of a run (module docstring, "Due")."""

    task_id: UUID
    repo: str
    repo_id: UUID
    number: int
    base: str
    head: str
    runs: tuple[Candidate, ...]
    org_id: UUID | None = None
    """The task's organization: only its own installation reads for it (`judge_due`, ADR-1778)."""
    fell_back: bool = False
    """A task of the pull request fell back to the base's Review 2 model (ADR-1882 amendment of 2026-12-23,
    `agent_hub.agents.review2_fallback.for_pull`): a Review 2 of that model counts as well (`review2_counts`)."""


def due(
    connection: Connection, limit: int = PER_PASS, after: UUID = store.FIRST, *, records: bool = False
) -> tuple[list[Due], UUID]:
    """The due tasks among at most `limit` tasks with the mode from the one after `after` on (module docstring, "Due"),
    and where the next pass goes on: after the last task looked at when `limit` were looked at, else from the first.
    With `records` (the switch `records_decide`) the candidates are the review records (`RECORD_CANDIDATES`)."""
    found: list[Due] = []
    rows = connection.execute(RECORD_DUE if records else _DUE, (store.MODE, after, limit)).fetchall()
    # while the records decide a judgement that names a comment is none: the run is judged again (`State.judged`)
    source = True if records else None
    for row in rows:
        task_id, state, repo, repo_id, number, head, base, author, org_id = row
        judged = readable(state)
        if judged is None:
            continue  # the coordinator's own pass counts and shows it (`failing`); the other tasks go on
        own = {int(run[0]) for run in connection.execute(OWN[records], (repo_id, number, head)).fetchall()}
        found_runs = candidates(connection, repo_id, number, head, author, records=records)
        runs = tuple(
            candidate
            for run, candidate in sorted(found_runs.items())
            if run not in own and judged.judged(run, source) is None
        )
        if runs:
            # ADR-1882 amendment of 2026-12-23: read only for a run of Review 2 to judge
            fell_back = any(found_run.run == 2 for found_run in runs) and review2_fallback.for_pull(
                connection, cast(UUID, repo_id), int(number)
            )
            found.append(
                Due(
                    cast(UUID, task_id),
                    str(repo),
                    cast(UUID, repo_id),
                    int(number),
                    str(base),
                    head,
                    runs,
                    org_id,
                    fell_back,
                )
            )
    return found, cast(UUID, rows[-1][0]) if len(rows) == limit else store.FIRST


class Reads:
    """The reads of one task's judgement over the reader's App client, each address once (`judge`)."""

    def __init__(self, app: GitHubApp, item: Due) -> None:
        self.app = app
        self.item = item
        self.trees: dict[str, str | None] = {}
        self.diffs: dict[str, tuple[str | None, str | None]] = {}

    async def tree(self, sha: str) -> str | None:
        """The tree SHA of a commit, None out of form."""
        if sha not in self.trees:
            data = (await self.app.rest(f"/repos/{self.item.repo}/git/commits/{sha}")).data
            tree = data.get("tree") if isinstance(data, dict) else None
            value = tree.get("sha") if isinstance(tree, dict) else None
            self.trees[sha] = value if isinstance(value, str) and SHA.fullmatch(value) else None
        return self.trees[sha]

    async def diff(self, sha: str) -> tuple[str | None, str | None]:
        """The merge base of the head with the base branch and the patch-id of its own diff against it (`patch_id`),
        read without the ETag cache; None for what does not read."""
        if sha not in self.diffs:
            base = quote(self.item.base, safe="")
            answer = await self.app.rest(f"/repos/{self.item.repo}/compare/{base}...{sha}", keep=False)
            data = answer.data if isinstance(answer.data, dict) else {}
            merge_base = data.get("merge_base_commit")
            found = merge_base.get("sha") if isinstance(merge_base, dict) else None
            files = data.get("files")
            if answer.has_next and files != []:  # the first page names every file: without one there is none
                files = None
            self.diffs[sha] = (found if isinstance(found, str) and SHA.fullmatch(found) else None, patch_id(files))
        return self.diffs[sha]

    async def review2_counts(self, found: Candidate) -> bool:
        """Review 2's comment names the older head with the integer defects 0 and, where the approval policy names the
        model of Review 2 for the base, that model on every pass lane (module docstring, "Judged"). A Review 2 record
        is judged from its clear facts, with no read: its review row is clean and names its own head (`candidates`),
        so only the model remains (`_record_counts`)."""
        if found.record_id is not None:
            return self._record_counts(found)
        data = (await self.app.rest(f"/repos/{self.item.repo}/issues/comments/{found.comment_id}")).data
        body = data.get("body") if isinstance(data, dict) else None
        try:
            payload = parse_review_block(body if isinstance(body, str) else "")
        except ReviewError:
            return False
        defects, named = payload.get("defects"), payload.get("head")
        if type(defects) is not int or defects != 0 or not isinstance(named, str):
            return False
        if named.lower() != found.head.lower():
            return False
        model = _model(self.item.repo, self.item.base)
        fallback = _fallback(self.item.repo, self.item.base) if self.item.fell_back else None
        return model is None or models_named(payload, model, fallback)

    def _record_counts(self, found: Candidate) -> bool:
        """Every pass lane of the Review 2 record names the policy's model of the base, or the fallback of a pull
        request whose task fell back (`models_named` of the clear facts: the review row's `model` is the lanes' one
        model, None for lanes of several); no policy model counts every record."""
        return record_counts(self.item.repo, self.item.base, found.model, lambda: self.item.fell_back)


def record_counts(repo: str, base: str, named: str | None, fell_back: Callable[[], bool]) -> bool:
    """Whether a Review 2 record of the model `named` counts for the base (`Reads._record_counts`; `store.reviewed_of`,
    ADR-3099); `fell_back`, whether a task of the pull request fell back, is asked only for the fallback's model."""
    model = _model(repo, base)
    if model is None or named == model:
        return True
    fallback = _fallback(repo, base)
    return fallback is not None and named == fallback and fell_back()


def _model(repo: str, base: str) -> str | None:
    """The model of Review 2 the approval policy names for the base (`rules.guard._model`); None when it names none or
    does not load."""
    try:
        return policy.load().review2_model(repo, base)
    except ValueError:
        return None


def _fallback(repo: str, base: str) -> str | None:
    """The model a Review 2 may name instead of `_model` for a pull request whose task fell back (ADR-1882 amendment
    of 2026-12-23, `policy.Policy.review2_fallback`); None when there is none or the policy does not load."""
    try:
        return policy.load().review2_fallback(repo, base)
    except ValueError:
        return None


def _unproven(found: Candidate, now: datetime) -> Carry:
    """The judgement `unproven` of a candidate, naming its comment or, while the records decide, its record."""
    record = None if found.record_id is None else str(found.record_id)
    return Carry(found.run, UNPROVEN, found.head, found.comment_id, now, record_id=record)


async def _judged(reads: Reads, found: Candidate, now: datetime) -> Carry:
    """The judgement of one run (module docstring, "Judged")."""
    head = reads.item.head
    judged = _unproven(found, now)
    if found.run == 2 and not await reads.review2_counts(found):
        return judged
    (base, mine), (their_base, theirs) = await reads.diff(head), await reads.diff(found.head)
    if mine == NOTHING:
        return replace(judged, outcome=CHANGED, evidence=PATCH_ID)
    tree = await reads.tree(head)
    if tree is not None and tree == await reads.tree(found.head) and base is not None and base == their_base:
        return replace(judged, outcome=CARRIED, evidence=TREE, value=tree)
    if mine is None or theirs is None:
        return judged
    if mine == theirs:
        return replace(judged, outcome=CARRIED, evidence=PATCH_ID, value=mine)
    return replace(judged, outcome=CHANGED, evidence=PATCH_ID)


async def judge(app: GitHubApp, item: Due, now: datetime) -> list[Carry] | None:
    """The judgement of each run of `item` (module docstring, "Judged"); None after a transient failure (nothing is
    recorded); a failure the budget holds is raised."""
    reads = Reads(app, item)
    try:
        return [await _judged(reads, found, now) for found in item.runs]
    except GitHubAppError as error:
        if is_holding(error):
            raise
        if error.code in TRANSIENT:
            return None
        return [_unproven(found, now) for found in item.runs]


def keep(connection: Connection, task_id: UUID, head: str, judged: Sequence[Carry], now: datetime) -> bool:
    """Keep the judgements in the task's driver state while it is at `head` (module docstring, "Kept"); whether it
    changed. A row another transaction holds is left to the next pass. A judgement that names a review record
    (`records_decide`) replaces one of its run that names a comment, which no longer counts (`State.judged`); the
    history of `hub.task_mode` keeps the replaced one (E-66)."""
    row = connection.execute(store.ROW, (task_id, store.MODE)).fetchone()
    if row is None:
        return False
    state = State.of(row[0])
    new = tuple(found for found in judged if state.judged(found.run, found.record_id is not None or None) is None)
    if state.head != head or not new:
        return False
    runs = {found.run for found in new}
    after = replace(state, carry=tuple(found for found in state.carry if found.run not in runs) + new)
    kept = store.with_others(row[0], after.json(now))  # the other open pull requests' states stay
    modes.keep_hub_driver(connection, TaskRow(*row[1:]), store.MODE, kept, now=now)
    return True


_last: list[float | None] = [None]
"""The time of this process's last pass (`judge_due`); a new process judges at its first pass."""
_after: list[UUID] = [store.FIRST]
"""Where the next pass goes on (`due`), so every task is looked at in turn, also behind tasks with nothing to judge."""


async def judge_due(context: Any, app: GitHubApp) -> int:
    """One pass of judgements in the reader's pass (module docstring, "Due"); the number of tasks it changed."""
    switches = context.config.features
    if not switches.enabled(COORDINATOR_REVIEW_CARRY):
        return 0
    now = store.in_ms(context.clock())
    last = _last[0]
    if last is not None and now.timestamp() - last < PASS_SECONDS:
        return 0
    _last[0] = now.timestamp()
    records = bool(switches.enabled(RECORDS_DECIDE))
    with transaction(context.pool) as connection:
        found, _after[0] = due(connection, PER_PASS, _after[0], records=records)
    kept = 0
    scope = github_access.scope_of(context)
    for item in found:
        if scope is not None and not scope.permits(item.org_id, item.repo):
            continue  # the task's organization holds no installation here, or not this repository (ADR-1778)
        judged = await judge(app, item, now)
        if judged is None:
            continue
        with transaction(context.pool) as connection:
            kept += keep(connection, item.task_id, item.head, judged, now)
    return kept


def carried_runs(connection: Connection, repo_id: UUID, number: int) -> frozenset[int]:
    """The review runs the hub carried over to the current head of a core pull request - for a merged one the merged
    head - in the driver state of a task with the mode that links it, its own pull request's or one kept under
    `others` (module docstring, "Counted")."""
    rows = connection.execute(_CARRIED, (store.MODE, repo_id, number)).fetchall()
    return frozenset(run for (carry,) in rows for run in _runs(carry))


def _runs(carry: Any) -> list[int]:
    """The runs the `carry` of a driver state names as carried over."""
    return [
        int(found["run"]) for found in carry or () if isinstance(found, Mapping) and found.get("outcome") == CARRIED
    ]


def carried_runs_sent(
    connection: Connection, names: tuple[Sequence[UUID], Sequence[str], Sequence[int]]
) -> Callable[[], dict[int, frozenset[int]]]:
    """`carried_runs` of the core pull requests `names` (their organizations, repositories and numbers) by position
    (from 0), those without a carried run left out: one statement for all of them (`_CARRIED_NAMED`), sent now and read
    by the returned function, so in the pipeline of a report it waits with the report's other reads (ADR-1191)."""
    sent = connection.execute(_CARRIED_NAMED, (*names, store.MODE))

    def read() -> dict[int, frozenset[int]]:
        found: dict[int, set[int]] = {}
        for position, carry in sent.fetchall():
            for run in _runs(carry):
                found.setdefault(int(position) - 1, set()).add(run)
        return {position: frozenset(runs) for position, runs in found.items()}

    return read


UNCOVERED = ("missing", "stale")
"""The words of a review fact a carried run replaces (`covered`)."""


def covered(connection: Connection, pull: tuple[UUID, int], review1: str, review2: str) -> tuple[str, str]:
    """The review facts of a merged core pull request with its carried runs counted (module docstring, "Counted"): a
    Review 1 or Review 2 that is `missing` or `stale` at the merged head is `ok` / `clean` where the hub carried that
    run over to the head; every other word stays."""
    if review1 not in UNCOVERED and review2 not in UNCOVERED:
        return review1, review2
    return covered_by(carried_runs(connection, *pull), review1, review2)


def covered_by(runs: Collection[int], review1: str, review2: str) -> tuple[str, str]:
    """`covered` with the carried runs of the pull request already read (`carried_runs_sent`)."""
    if 1 in runs and review1 in UNCOVERED:
        review1 = "ok"
    if 2 in runs and review2 in UNCOVERED:
        review2 = "clean"
    return review1, review2
