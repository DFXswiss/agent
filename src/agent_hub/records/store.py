"""The storage of the records of a pull request and the to-dos of a task (docs/platform/pull-request-records.md,
migration `20261223134000_pull_records`), shared by the parts that build on it. Each part calls it behind its switch
(`pull_records`, `task_todos`, `finding_classes`, `records_decide`): the to-do list of `task_todos` through
`agent_hub.records.todos`; the review records of `review.verdict` (`agent_hub.operations.review_records`) and the
record routes (`agent_hub.records.routes`) behind `pull_records`.

Every function is one bounded statement, or a fixed number of statements in one transaction (a savepoint when the
caller holds a transaction already), each served by an index of the migration; a refusal raises `HubError` before
anything stays written. Clear columns only: the texts of a record, a finding and a to-do are sealed events of the
workgroup whose reference is the row's ID, and nothing here reads one.

Writes
- `insert_record`: a record with its findings and the to-dos they open, in one transaction of at most eleven
  statements, in this order: the organization of the task the to-dos go to (`not_found` for another, before anything
  is written) and its count of open to-dos with its row (`quota_exceeded`, reason `open_todos_limit`, when the task
  would pass `MAX_OPEN_TODOS`; both only when findings open to-dos), the organization of the giver's task when it is
  another task (`not_found` for another organization), the pull request's
  row held to the end (`not_found` without it or of another organization, for every kind), the to-dos it opens again
  read by their keys without a lock (`not_found` for one that is missing or of another task or organization; only
  when a finding opens one again), the record (`conflict` with the reason `review_recorded` for a second review record
  of the same run and head), the to-dos it opens again, changed by their keys within the task and organization
  (`conflict`, reason `todo_state`, for one that is not done), the task's next position, the new to-dos and the
  findings, each one statement of several rows, and the pull request's counts. Only a review record has findings; a
  `task_todo` finding opens one to-do of `todo_task` (origin `review`), or opens the done to-do it names again; with
  no `todo_task` it opens none, and a `todo_task` of another organization is `not_found`.
  `core_pull.open_blockers` becomes the merge blockers of the review records of runs 1 and 2 at the pull request's
  current head when the record is of that head, `core_pull.todos_left` grows by the new to-dos it opened (a reopened
  one stays counted at the pull request that first left it, its origin); since the pull request's row is held before
  the record is written, a second record of the pull request waits and then reads the first. Lock order as every
  writer of `hub.task` and `hub.core_pull`: the task's row, then the pull request's row. The row of `hub.core_review`
  with the record as its source and the review columns of `hub.core_pull` are written by `decide_review` while the
  switch `records_decide` is on. A local CI record carries the facts of its run (`CiFacts`, migration
  `20261223200500_pull_record_local_ci`) in the columns of its row and has no findings; a second one of the same
  session and run at the head (`ran_at`) is `conflict` with the reason `local_ci_recorded` (`INSERT_LOCAL_CI`,
  `pull_record_local_ci`), and it changes no count of the pull request.
- `decide_review` (switch `records_decide`, docs/platform/pull-request-records.md, "What follows a record instead of a
  comment"): the review record `insert_record` just stored decides, in the caller's transaction right after that call,
  which holds the pull request's row already - only in a repository whose Ready, CI and merge the hub decides, a
  listed coordinated one (`COORDINATED`). It writes the row of `hub.core_review` with the record as its source
  (`INSERT_REVIEW`, one statement; a second call for the record writes nothing, `core_review_record`), the review
  columns of `hub.core_pull` from the review rows the hub keeps (`agent_hub.pulls.records.write_reviews`), and, for a
  Review 1 record without a merge blocker, records the dispatch of the head's light checks as an intent of the hub's
  flow (while `hub_pr_orchestration` is on), which the job `prflow.live` sends: planned before the review row is
  written, on the assessment of the head as the planner's own transitions take it, so nothing is dispatched while it
  holds the pull request or its light checks are not `missing` (`agent_hub.prflow.jobs.plan_record`), and recorded
  after (`record_planned`). It
  neither assesses nor queues the stored decision: the job `evaluation.decide` assesses every open pull request of a
  listed coordinated repository in every cycle, without a selection, so its next cycle recomputes the decision with
  Review 1 and Review 2 of the review columns (`agent_hub.automerge.review_columns`). The record's row of
  `hub.core_review` moves the pull request's `changed_at` (trigger `core_review_changed`), as a parsed review comment
  does, which makes the kept facts of the head stale until the reader reads the pull request again and builds them
  after that read (`agent_hub.automerge.hubfacts.fresh`: a build takes the reader's `read_at`, which the record does not
  move); until then the decision names the missing facts (fail closed). Nothing on GitHub changes with a record, so
  no delivery asks for that read: the answer says `read` when the row was written, and the caller puts the pull
  request into the reader's queue after its commit (the signal `agent_hub.pulls.signals.RECORDED`, E-93: the central
  reader alone reads). A fixed number of statements, each by a key or one index range; no GitHub call and no stored
  decision in the caller's transaction. The caller sends the frame `pulls` after its commit when the answer says
  `changed`.
- A review record of a head the hub does not keep yet (`NewRecord.unseen`, ADR-4405, migration
  `20261229201500_unseen_review`) is stored under a kind of its own (`lists.UNSEEN`) by the same path and answered as a
  review that is `unseen`: its findings and to-dos are written, and it decides nothing - `decide_review` writes nothing
  for it and asks for no read - until `agent_hub.records.unseen` writes the review beside it. Until then it changes no
  column of the pull request's row, its counts included: the row's `updated_at` outside the core repositories and its
  `changed_at` in them (`hub.core_pull_changed`) choose what the hub reads of GitHub next (KONZEPT E-93).
- `carry_record` (ADR-2930, migration `20261226150000_review_carry`): the copy of a clean review record for a later head
  that only takes the base branch in or changes only CSV files (ADR-3588), stored under a kind of its own
  (`lists.CARRIED`) and answered as a review that names the reviewed head (`Record.carried`); written by
  `agent_hub.pulls.review_carry` alone, two statements in its transaction, and it decides as a review record does
  (`decide_review`). It opens no to-do.
- `insert_visual` (migration `20261223202000_pull_record_visual`): a record of the kind `visual_review` with its clear
  facts (`Visual`, `check_visual`) on the one insert path (`insert_record` with `NewRecord.visual`) in one transaction
  of at most four statements - the organization of the giver's task, the pull request's row held to the end, the record,
  the pull request's `changed_at` by its key. Any number of them stand at a head; no count changes.
- `add_todo`, `finish_todo`, `drop_todo`, `reopen_todo`: a to-do of a task of an organization, both named by the
  caller and read by key (`not_found` for another), and the task's count, in one transaction, the task's row before
  the to-do's: `add_todo` four statements (the task's organization, its count, its next position, the to-do),
  `finish_todo` four (the to-do's task and organization, the organization of the repository that did it, `not_found`
  for another, the count, the to-do), `drop_todo` three (the to-do's task and organization, the count, the to-do),
  `reopen_todo` four (the to-do's task and organization, the task's organization, the count, the to-do); a transition
  from another state is `conflict` (reason `todo_state`), and opening one again respects `MAX_OPEN_TODOS`.
  `add_todo` takes the to-do's ID from its caller when it names one (`todo_id`: the operation of a session's
  `task.todo_add`, or the ID a person's client chose for the sealed text); an ID that exists already is `conflict`
  (reason `todo_exists`) and nothing is written.
- `add_order_todos`: the to-dos of origin `order` of a task its creation writes, in the transaction of `POST /v1/tasks`
  (switch `task_todos`, `agent_hub.tasks.service.create_task`): at most `MAX_ORDER_TODOS`, positions 1 to n, three
  statements (the task's organization, its count, the to-dos in one statement of several rows), each with the ID of
  its text's event (`text_event_id`) and the creation's signing author as `created_by`; an ID that exists already is
  `conflict` (reason `todo_exists`). `order_todos` reads them back by position with their text's event for a
  repetition of the creation (one range of `task_todo_item_position`).
- The count of a release pull request (switch `task_todos`, `agent_hub.records.contained`): every write that changes a
  task's count of open to-dos - `insert_record` when its findings open or reopen to-dos, `add_todo`, `finish_todo`,
  `drop_todo` and `reopen_todo` - queues the repositories the task has a link in as its last statement
  (`contained.TASK`), after the task's row and the pull request's row, when its caller passes `count_contained` (the
  switch on); without it, not one statement more. `add_order_todos` queues nothing: it writes the to-dos of a task
  that its caller's transaction creates, and no link names that task yet (a row of `hub.core_pull_task` names a task
  that exists: `agent_hub.pulls.tasks.link_operation`, `link_title`), so `contained.TASK` would find no repository.
  The task's later link of a merged pull request queues its repository - a device's link at the end of
  `agent_hub.contexts.involvement.register` (`contexts/involvement.py:274`), a title link at the end of the pull
  request's writer (`pulls/store.py:788`, `pulls/handoff.py:488`) - and a linked pull request that merges later
  reaches the count through its new stage row (`glance/check.py:292`).

Reads (`PAGE` rows a page, keyset pagination)
- `record` by its ID; `records_of_pull` newest first; `head_records` the review record of each run and the newest
  record of every other kind at a head (one statement, each row the first of a range of `pull_record_head`);
  `findings` of a record (at most `MAX_FINDINGS`); `todos_of_task` by position; `todos_of_pull` the to-dos a pull
  request left, newest first; `todo` one to-do by its ID (every to-do with its `text_event_id`, a column of its row,
  `TODO_COLUMNS`); `open_todos` the kept count of a task (its primary key, no read counts rows); `pull_of` a pull
  request of a listed core repository by `owner/name` and number, with its head and counts (two rows by key). Every
  read names the organization and answers only its rows. The ranges' indexes do not name the organization, so every
  read of a range first reads the organization of the row that owns the range by its key (the repository for the
  ranges of a pull request, the task for its to-dos, the record for its findings) and reads no range for another
  organization: two statements, an empty answer in one.
- `visual_of_heads`: the newest visual review records of the current heads of the pull requests the hub's facts build
  names, in one statement (`VISUAL_OF_HEADS`); the build names only the reader's own repositories.

Review records (switch `pull_records`; while `records_decide` is off the review comment decides)
- `review_recorded`: the review record of a run at a head, one probe of `pull_record_review`.
- A review record keeps the auto-merge class it confirms (`NewRecord.automerge_class`, migration
  `20261224090002_pull_record_automerge_class`), None for none, in a column of its row: written with the record and
  answered with it (`Record.api`); while `records_decide` is on, auto-merge takes it from the counted record of each
  run (`agent_hub.automerge.review_columns`), and while it is off auto-merge reads the confirmation line of the review
  comment.
- Nothing compares a review record with a review comment (docs/platform/pull-request-records.md, "The one
  activation": one hard switch, no comparison phase). The columns `core_pull.record_agreed` and `record_differed` of
  migration `20261223190000_pull_record_agreement` are retired: no code writes or reads them, and they keep their
  values.
- A release record (`agent_hub.operations.release_records`) is the result of a review a person started; `insert_record`
  stores it with `INSERT_RELEASE`, `conflict` with the reason `release_recorded` for a second one of the type, head and
  task (`pull_record_release`).

Pull requests outside the core repositories (switch `pull_records_all_repositories`, migration
`20261223213000_pull_record_pull`)
- A record names the row of `hub.pull_record_pull` instead of a repository (`NewRecord.outside`, `Record.outside`):
  `insert_record` holds that row (`LOCK_OUTSIDE`) instead of the row of `hub.core_pull` and writes its counts
  (`OUTSIDE_COUNTS`), its to-dos name the row (`task_todo_item.pull_id`); `records_of_pull` and `todos_of_pull` read
  the ranges of the row with `outside`; `outside_of` reads the row by key, `outside_names` names rows of a page of
  to-dos, `review_recorded_outside` probes the review record of a run. The registration calls no `decide_review` for
  such a record.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.records import contained, lists

MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}")
"""A model number of a lane, as `hub.core_review.model`."""
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
BASE_BYTES = 255
"""The bytes of `hub.pull_record.release_base` at most, as `hub.core_pull.base`."""
DIGEST_RE = re.compile(r"[0-9a-f]{64}")
"""The digest of the changed baselines of a visual review record (`agent_cli.a38_visual.files_digest`)."""

JOB_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,62}")
"""The ID of a job of a local CI record, as the report's machine block names it (`agent_cli.local_ci.ID_RE`)."""
EXIT_MIN, EXIT_MAX = -(2**31), 2**31 - 1
"""The exit code of a job: an `integer` of the database."""

VISUAL_COLUMNS: LiteralString = "visual_base_sha, visual_result, visual_defects, visual_files, visual_digest"
"""The clear facts of a visual review record (migration `20261223202000_pull_record_visual`), NULL on every other
kind; part of `INSERT_COLUMNS`."""
INSERT_COLUMNS: LiteralString = (
    "id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run, passes, models, blockers, todos,"
    " hints, base_sha, ran_at, runner_version, ci_private, ci_omitted, ci_jobs, ci_outcomes, ci_exits, ci_durations_ms,"
    " ci_timeouts_ms, ci_digests, release_type, release_outcome, release_findings, release_base, "
    + VISUAL_COLUMNS
    + ", automerge_class"
)
"""The columns `insert_record` writes, every kind's facts in columns of its own (`_record` reads them by position); the
codes and login of a closing or notice record are written by `agent_hub.records.hub_records` alone. `automerge_class`
(migration `20261224090002_pull_record_automerge_class`): the auto-merge class a review record confirms, NULL for none
and on every other kind."""
RECORD_COLUMNS: LiteralString = INSERT_COLUMNS + ", codes, login"
CARRIED_COLUMNS: LiteralString = "carried_from, carried_head, carried_proof"
"""Of a review record carried over (`carry_record`, migration `20261226150000_review_carry`): the record of the review,
the head that was reviewed and what proved it; NULL on every other kind."""
READ_COLUMNS: LiteralString = RECORD_COLUMNS + ", pull_id, " + CARRIED_COLUMNS
"""The columns a read of a record answers: `RECORD_COLUMNS`, the row of `hub.pull_record_pull` a record of a pull
request outside the core repositories names instead of a repository (migration `20261223213000_pull_record_pull`) and
`CARRIED_COLUMNS`."""
FINDING_COLUMNS: LiteralString = "record_id, position, class, harm, todo_id"
TODO_COLUMNS: LiteralString = (
    "id, task_id, position, origin, record_id, record_position, repo_id, number, session_id, created_by, created_at,"
    " state, state_at, done_repo_id, done_number, done_head_sha, done_session_id, done_by, dropped_by, pull_id,"
    " done_pull_id, text_event_id"
)
"""The columns of a to-do's row that every read and write of it answers (`Todo`), `text_event_id` last: the event
its creation stored as the text of a to-do of origin `order` (`add_order_todos`), null for every other origin."""

_INSERT_RECORD: LiteralString = (
    "INSERT INTO hub.pull_record (" + INSERT_COLUMNS + ") VALUES (%(id)s, %(org)s, %(wg)s, %(repo)s, %(number)s,"
    " %(kind)s, %(head)s, %(session)s, %(task)s, %(at)s, %(run)s, %(passes)s, %(models)s, %(blockers)s, %(todos)s,"
    " %(hints)s, %(base)s, %(ran_at)s, %(runner_version)s, %(private)s, %(omitted)s, %(jobs)s, %(outcomes)s,"
    " %(exits)s, %(durations)s, %(timeouts)s, %(digests)s, %(release_type)s, %(release_outcome)s,"
    " %(release_findings)s, %(release_base)s, %(visual_base)s, %(visual_result)s, %(visual_defects)s, %(visual_files)s,"
    " %(visual_digest)s, %(automerge_class)s)"
)
INSERT_RECORD: LiteralString = (
    _INSERT_RECORD + " ON CONFLICT (repo_id, number, head_sha, run) WHERE kind = 'review' DO NOTHING RETURNING id"
)
"""The record; nothing for a second review record of the run and head (`pull_record_review`)."""
INSERT_LOCAL_CI: LiteralString = (
    _INSERT_RECORD + " ON CONFLICT (repo_id, number, head_sha, ran_at, session_id) WHERE kind = 'local_ci' DO NOTHING"
    " RETURNING id"
)
"""A local CI record; nothing for a second record of the same session and run at the head (`pull_record_local_ci`)."""
INSERT_RELEASE: LiteralString = (
    _INSERT_RECORD + " ON CONFLICT (repo_id, number, head_sha, release_type, task_id) WHERE kind = 'release'"
    " DO NOTHING RETURNING id"
)
"""A release record; nothing for a second release record of the type, head and task (`pull_record_release`, migration
`20261226105959_release_review_run`)."""
INSERT_VISUAL: LiteralString = _INSERT_RECORD + " RETURNING id"
"""A visual review record; any number of them stand at a head, the newest of a reviewed head decides (no conflict
clause, so no duplicate rule)."""
INSERTS: dict[str, tuple[LiteralString, str]] = {
    "review": (INSERT_RECORD, "review_recorded"),
    "local_ci": (INSERT_LOCAL_CI, "local_ci_recorded"),
    "release": (INSERT_RELEASE, "release_recorded"),
    "visual_review": (INSERT_VISUAL, "visual_recorded"),
}
"""The one insert path of `insert_record`: per kind its statement and the reason of a duplicate (`conflict`); every
other kind takes the review's statement, whose conflict clause never applies to it."""
VISUAL_CHANGED: LiteralString = (
    "UPDATE hub.core_pull SET changed_at = %(at)s WHERE repo_id = %(repo)s AND number = %(number)s"
    " AND head_sha = %(head)s AND (changed_at IS NULL OR changed_at < %(at)s)"
)
"""A visual review record of the kept head moves the pull request's `changed_at`, as a review row does (trigger
`core_review_changed`), so the kept facts of that head are built again with it (`agent_hub.automerge.hubfacts`,
`_CHANGED`); one of a head the hub does not keep yet says nothing about the kept one and moves nothing (ADR-4405). Key
`core_pull_repo_id_number_key`, the row `LOCK_PULL` holds."""
VISUAL_OF_HEADS: LiteralString = (
    "SELECT k.repo_id, k.number, r.head_sha, r.visual_base_sha, r.visual_result, r.visual_defects, r.visual_files,"
    " r.visual_digest, r.at, r.id FROM unnest(%(repos)s::uuid[], %(numbers)s::integer[]) AS k(repo_id, number)"
    " JOIN hub.core_pull p ON p.repo_id = k.repo_id AND p.number = k.number"
    " CROSS JOIN LATERAL (SELECT x.head_sha, " + VISUAL_COLUMNS + ", x.at, x.id FROM hub.pull_record x"
    " WHERE x.repo_id = p.repo_id AND x.number = p.number AND x.head_sha = p.head_sha AND x.kind = 'visual_review'"
    " ORDER BY x.at DESC, x.id DESC LIMIT %(per)s) r"
)
"""The newest `lists.MAX_VISUAL_PER_HEAD` visual review records of the current head of each pull request named (the
facts build of `agent_hub.automerge.hubfacts.build_due`, at most `PER_PASS` pull requests): one probe of
`core_pull_repo_id_number_key` and one range of `pull_record_head` each."""
INSERT_OUTSIDE_RECORD: LiteralString = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at, run,"
    " passes, models, blockers, todos, hints, automerge_class) VALUES (%(id)s, %(org)s, %(wg)s, %(repo)s, %(number)s,"
    " %(kind)s, %(head)s, %(session)s, %(task)s, %(at)s, %(run)s, %(passes)s, %(models)s, %(blockers)s, %(todos)s,"
    " %(hints)s, %(automerge_class)s) ON CONFLICT (pull_id, head_sha, run) WHERE kind = 'review' DO NOTHING"
    " RETURNING id"
)
"""The record of a pull request outside the core repositories (`NewRecord.outside`: `repo` is its row of
`hub.pull_record_pull`); nothing for a second review record of the run and head (`pull_record_outside_review`)."""
INSERT_UNSEEN: LiteralString = INSERT_RECORD.replace("kind = 'review'", "kind = 'unseen_review'")
INSERT_UNSEEN_OUTSIDE: LiteralString = INSERT_OUTSIDE_RECORD.replace("kind = 'review'", "kind = 'unseen_review'")
"""A review record of a head the hub does not keep yet (`NewRecord.unseen`); nothing for a second one of the run and
head (`pull_record_unseen`, `pull_record_outside_unseen`)."""
INSERT_CARRIED: LiteralString = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
    " passes, models, blockers, todos, hints, automerge_class, pull_id, " + CARRIED_COLUMNS + ") SELECT %(id)s,"
    " r.org_id, r.wg_id, r.repo_id, r.number, 'carried_review', %(head)s, r.session_id, r.task_id,"
    " %(now)s, r.run, r.passes, r.models, 0, 0, 0, r.automerge_class, r.pull_id, r.id, r.head_sha, %(proof)s"
    " FROM hub.pull_record r WHERE r.id = %(record)s"
    " AND r.org_id = %(org)s AND r.kind = 'review' AND r.blockers = 0 RETURNING " + READ_COLUMNS
)
"""The copy of a clean review record for a later head (`carry_record`; the review by its primary key): its giver and
facts, no finding and no count of one - its to-dos and hints stay with the review -, at the time of the carry."""
REVIEW_CARRIES: LiteralString = (
    "SELECT run, reviewed_head, record_id, proof, reason, at FROM hub.pull_record_comparison WHERE repo_id = %s"
    " AND number = %s AND head_sha = %s ORDER BY run"
)
"""The comparisons of a head with its reviewed heads (`agent_hub.pulls.review_carry`), one per run: a range of at most
two rows of the unique key `pull_record_comparison_head`."""
COUNT_OPEN: LiteralString = (
    "UPDATE hub.task SET open_todos = open_todos + %(n)s WHERE id = %(task)s AND open_todos + %(n)s <= %(max)s"
    " RETURNING wg_id"
)
"""The task's count of open to-dos grows by `n` within the limit (primary key); the update holds the task's row to the
end. Run only for a task `TASK_ORG` found in the caller's organization."""
COUNT_CLOSED: LiteralString = (
    "UPDATE hub.task SET open_todos = open_todos - 1 WHERE id = %s AND open_todos > 0 RETURNING id"
)
TASK_ORG: LiteralString = "SELECT org_id FROM hub.task WHERE id = %s"
"""The organization of a task (primary key), compared by the caller before the task's count, a record or a to-do is
written, or before a range of the task is read."""
REPO_ORG: LiteralString = "SELECT org_id FROM hub.core_repo WHERE id = %s"
"""The organization of a repository (primary key), compared by the caller, also before a range of its pull request is
read (every record and to-do of a pull request references its repository)."""
NEXT_POSITION: LiteralString = "SELECT COALESCE(max(position), 0) FROM hub.task_todo_item WHERE task_id = %s"
"""The task's highest position (`task_todo_item_position`, one probe at its end): read by a write after the task's row
is held, and by the task's list as its total (`todos_total`)."""
TODO_OF: LiteralString = "SELECT task_id, org_id FROM hub.task_todo_item WHERE id = %s"
"""The task and organization of a to-do, by its key alone (primary key); the caller compares them."""
LOCK_PULL: LiteralString = "SELECT org_id FROM hub.core_pull WHERE repo_id = %s AND number = %s FOR NO KEY UPDATE"
"""The pull request's row, held to the end of the transaction before the record is written (key
`core_pull_repo_id_number_key`), so two records of one pull request are written one after the other and the second
statement after the wait reads the first's record; its organization, which the caller compares."""
LOCK_OUTSIDE: LiteralString = "SELECT org_id FROM hub.pull_record_pull WHERE id = %s FOR NO KEY UPDATE"
"""`LOCK_PULL` of a pull request outside the core repositories: its row of `hub.pull_record_pull` (primary key)."""
OUTSIDE_ORG: LiteralString = "SELECT org_id FROM hub.pull_record_pull WHERE id = %s"
"""The organization of a pull request outside the core repositories (primary key), compared before a range of its
records or to-dos is read."""
TODOS_OWNED: LiteralString = (
    "SELECT count(*) FROM hub.task_todo_item WHERE id = ANY(%(ids)s) AND task_id = %(task)s AND org_id = %(org)s"
)
"""How many of the to-dos that findings of a review record open again are to-dos of the named task and organization,
by their keys (primary key, at most `MAX_FINDINGS` probes); it reads without a lock, so a row of another task held by
another transaction does not hold it up, and the caller refuses a missing or foreign one before the record is
inserted or any to-do is changed."""
REOPEN_DONE: LiteralString = (
    "UPDATE hub.task_todo_item SET state = 'open', state_at = %(now)s, done_repo_id = NULL, done_number = NULL,"
    " done_head_sha = NULL, done_session_id = NULL, done_by = NULL, done_pull_id = NULL"
    " WHERE id = ANY(%(ids)s) AND task_id = %(task)s AND org_id = %(org)s AND state = 'done' RETURNING id"
)
"""The done to-dos of the named task and organization that findings of a review record find not done, by their keys
(primary key); the statement itself changes no row of another task or organization, and the caller refuses a to-do
that is not done (fewer rows than keys)."""
RECORD_ORG: LiteralString = "SELECT org_id FROM hub.pull_record WHERE id = %s"
"""The organization of a record (primary key), compared before its findings are read."""
INSERT_TODOS: LiteralString = (
    "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, record_id, record_position, repo_id,"
    " number, session_id, created_at, state, state_at, pull_id) SELECT u.id, %(org)s, %(wg)s, %(task)s, u.position,"
    " 'review', %(record)s, u.record_position, %(repo)s, %(number)s, %(session)s, %(now)s, 'open', %(now)s, %(pull)s"
    " FROM unnest(%(ids)s::uuid[], %(positions)s::integer[], %(record_positions)s::smallint[])"
    " AS u(id, position, record_position)"
)
"""The to-dos a review record opens; their pull request of origin is the record's repository (`repo`), or for a pull
request outside the core repositories its row of `hub.pull_record_pull` (`pull`), the other one null."""
INSERT_FINDINGS: LiteralString = (
    "INSERT INTO hub.pull_finding (record_id, position, org_id, class, harm, todo_id)"
    " SELECT %(record)s, u.position, %(org)s, u.class, u.harm, u.todo_id"
    " FROM unnest(%(positions)s::smallint[], %(classes)s::text[], %(harms)s::text[], %(todos)s::uuid[])"
    " AS u(position, class, harm, todo_id)"
)
PULL_COUNTS: LiteralString = (
    "UPDATE hub.core_pull p SET open_blockers = CASE WHEN p.head_sha = %(head)s THEN"
    " COALESCE((SELECT r.blockers FROM hub.pull_record r WHERE r.repo_id = p.repo_id AND r.number = p.number"
    " AND r.head_sha = p.head_sha AND r.kind = 'review' AND r.run = 1), 0)"
    " + COALESCE((SELECT r.blockers FROM hub.pull_record r WHERE r.repo_id = p.repo_id AND r.number = p.number"
    " AND r.head_sha = p.head_sha AND r.kind = 'review' AND r.run = 2), 0)"
    " ELSE p.open_blockers END, todos_left = p.todos_left + %(opened)s"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
)
"""The counts of the pull request whose row `LOCK_PULL` holds (key `core_pull_repo_id_number_key`; each run one probe
of `pull_record_review`, read in this statement's snapshot, taken after the lock). `open_blockers` is the sum of the
two records' counts: a finding has no identity across records, so a blocker both runs name counts twice. The merge
condition `merge_blockers` does not read it: it counts the same sum over the review records at exactly the head it
assesses (`agent_hub.mergepolicy.engine.HEAD_BLOCKERS`, ADR-2294 point 5), reads only whether that sum is above 0, and
is unknown while that head has no review record."""
_COUNTED_OUTSIDE: LiteralString = (
    " COALESCE((SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id AND r.head_sha = p.head_sha"
    " AND r.kind = 'review' AND r.run = 1), 0)"
    " + COALESCE((SELECT r.blockers FROM hub.pull_record r WHERE r.pull_id = p.id AND r.head_sha = p.head_sha"
    " AND r.kind = 'review' AND r.run = 2), 0)"
)
OUTSIDE_COUNTS: LiteralString = (
    "UPDATE hub.pull_record_pull p SET open_blockers = CASE WHEN p.head_sha = %(head)s THEN"
    + _COUNTED_OUTSIDE
    + " ELSE p.open_blockers END, todos_left = p.todos_left + %(opened)s, updated_at = %(now)s WHERE p.id = %(repo)s"
)
"""`PULL_COUNTS` of a pull request outside the core repositories, whose row `LOCK_OUTSIDE` holds (primary key; each run
one probe of `pull_record_outside_review`), for a review that counts: it is a change of the row."""
OUTSIDE_RECOUNTED: LiteralString = (
    "UPDATE hub.pull_record_pull p SET open_blockers ="
    + _COUNTED_OUTSIDE
    + ", todos_left = p.todos_left + %(opened)s WHERE p.id = %(repo)s"
)
"""The counts at the head the row keeps after `agent_hub.records.unseen` confirmed a record there (primary key). It
leaves `updated_at` alone, which would move the row's turn for a read of GitHub (`outside_read.DUE`, KONZEPT E-93): the
statement that moved the head decides that."""
INSERT_TODO: LiteralString = (
    "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, session_id, created_by, created_at,"
    " state, state_at) VALUES (%(id)s, %(org)s, %(wg)s, %(task)s, %(position)s, %(origin)s, %(session)s, %(by)s,"
    " %(now)s, 'open', %(now)s) ON CONFLICT (id) DO NOTHING RETURNING " + TODO_COLUMNS
)
"""The new to-do; nothing for an ID that exists already (primary key), which the caller refuses (`todo_exists`)."""
INSERT_ORDER_TODOS: LiteralString = (
    "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, created_by, created_at, state,"
    " state_at, text_event_id) SELECT u.id, %(org)s, %(wg)s, %(task)s, u.position, 'order', %(by)s, %(now)s, 'open',"
    " %(now)s, u.event FROM unnest(%(ids)s::uuid[], %(positions)s::integer[], %(events)s::uuid[])"
    " AS u(id, position, event) ON CONFLICT (id) DO NOTHING RETURNING id"
)
"""The to-dos of origin `order` of a task the caller creates, positions 1 to n, each with the ID of its text's event
(`add_order_todos`; at most `lists.MAX_ORDER_TODOS` rows, each one probe of the primary key and of
`task_todo_item_position`); nothing for an ID that exists already, which the caller refuses (`todo_exists`)."""
ORDER_TODOS: LiteralString = (
    "SELECT id, text_event_id FROM hub.task_todo_item WHERE task_id = %s AND position <= %s AND origin = 'order'"
    " ORDER BY position"
)
"""The to-dos of origin `order` of a task by position with their text's event (`order_todos`): written only by its
creation at positions 1 to n, so one range of `task_todo_item_position` of at most `lists.MAX_ORDER_TODOS` rows."""
FINISH: LiteralString = (
    "UPDATE hub.task_todo_item SET state = 'done', state_at = %(now)s, done_repo_id = %(repo)s,"
    " done_pull_id = %(pull)s, done_number = %(number)s, done_head_sha = %(head)s, done_session_id = %(session)s,"
    " done_by = %(by)s WHERE id = %(todo)s AND state = 'open' RETURNING " + TODO_COLUMNS
)
DROP: LiteralString = (
    "UPDATE hub.task_todo_item SET state = 'dropped', state_at = %(now)s, dropped_by = %(by)s"
    " WHERE id = %(todo)s AND state = 'open' RETURNING " + TODO_COLUMNS
)
REOPEN: LiteralString = (
    "UPDATE hub.task_todo_item SET state = 'open', state_at = %(now)s, done_repo_id = NULL, done_number = NULL,"
    " done_head_sha = NULL, done_session_id = NULL, done_by = NULL, dropped_by = NULL, done_pull_id = NULL"
    " WHERE id = %(todo)s AND state IN ('done', 'dropped') RETURNING " + TODO_COLUMNS
)

INSERT_REVIEW: LiteralString = (
    "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, model,"
    " model_read, author, at, read_at, blocks_merge) SELECT %(id)s, p.org_id, p.repo_id, p.number, %(record)s,"
    " %(run)s, %(head)s, %(result)s, %(defects)s, %(model)s, true, p.author, %(at)s, %(now)s, %(blocks)s"
    " FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.org_id = %(org)s"
    " ON CONFLICT (record_id) WHERE record_id IS NOT NULL DO NOTHING RETURNING id"
)
"""The row of `hub.core_review` of a review record (`decide_review`; key `core_pull_repo_id_number_key`, unique index
`core_review_record`): its result is the record's merge blockers - `defects` with their count, else `no_defect` -, the
model of Review 2 when every lane names the same one, `blocks_merge` of Review 2 exactly when it has a merge blocker,
and the pull request's author as the author, so every reader that counts the author's review comments counts it."""
COORDINATED: LiteralString = (
    "SELECT 1 FROM hub.core_repo WHERE id = %s AND org_id = %s AND unlisted_at IS NULL AND coordinated"
)
"""The record's repository is one whose Ready, CI and merge the hub decides: listed and coordinated, the scope of the
flow (`agent_hub.prflow.store`) and of the stored decision (`agent_hub.evaluation.decide`); primary key."""

RECORD: LiteralString = "SELECT " + READ_COLUMNS + " FROM hub.pull_record WHERE id = %s AND org_id = %s"
RECORDS_OF_PULL: LiteralString = (
    "SELECT " + READ_COLUMNS + " FROM hub.pull_record WHERE repo_id = %(repo)s AND number = %(number)s"
    " AND org_id = %(org)s ORDER BY at DESC, id DESC LIMIT %(limit)s"
)
RECORDS_OF_PULL_BEFORE: LiteralString = (
    "SELECT " + READ_COLUMNS + " FROM hub.pull_record WHERE repo_id = %(repo)s AND number = %(number)s"
    " AND org_id = %(org)s AND (at, id) < (%(at)s, %(id)s) ORDER BY at DESC, id DESC LIMIT %(limit)s"
)
"""A page of the records of a pull request, newest first (`pull_record_by_pull`, read backwards)."""
RECORDS_OF_OUTSIDE: LiteralString = (
    "SELECT " + READ_COLUMNS + " FROM hub.pull_record WHERE pull_id = %(repo)s AND org_id = %(org)s"
    " ORDER BY at DESC, id DESC LIMIT %(limit)s"
)
RECORDS_OF_OUTSIDE_BEFORE: LiteralString = (
    "SELECT " + READ_COLUMNS + " FROM hub.pull_record WHERE pull_id = %(repo)s AND org_id = %(org)s"
    " AND (at, id) < (%(at)s, %(id)s) ORDER BY at DESC, id DESC LIMIT %(limit)s"
)
"""A page of the records of a pull request outside the core repositories, newest first (`pull_record_outside_by_pull`,
read backwards; `repo` is its row of `hub.pull_record_pull`)."""
EARLIER: LiteralString = " AND head_sha <> %(head)s"
"""The records of the earlier heads: every head but the pull request's current one (`records_of_pull`, `head`)."""
RECORDS_OF_EARLIER: LiteralString = (
    "SELECT " + READ_COLUMNS + " FROM hub.pull_record WHERE repo_id = %(repo)s AND number = %(number)s"
    " AND org_id = %(org)s" + EARLIER + " ORDER BY at DESC, id DESC LIMIT %(limit)s"
)
RECORDS_OF_EARLIER_BEFORE: LiteralString = (
    "SELECT " + READ_COLUMNS + " FROM hub.pull_record WHERE repo_id = %(repo)s AND number = %(number)s"
    " AND org_id = %(org)s" + EARLIER + " AND (at, id) < (%(at)s, %(id)s) ORDER BY at DESC, id DESC LIMIT %(limit)s"
)
"""A page of the records of the earlier heads, newest first: the range of `RECORDS_OF_PULL`, passing over the records of
the current head, however many these are (docs/platform/hub-call-inventory/P-PR2360.md has the worst case)."""
RECORDS_OF_EARLIER_OUTSIDE: LiteralString = (
    "SELECT "
    + READ_COLUMNS
    + " FROM hub.pull_record WHERE pull_id = %(repo)s AND org_id = %(org)s"
    + EARLIER
    + " ORDER BY at DESC, id DESC LIMIT %(limit)s"
)
RECORDS_OF_EARLIER_OUTSIDE_BEFORE: LiteralString = (
    "SELECT "
    + READ_COLUMNS
    + " FROM hub.pull_record WHERE pull_id = %(repo)s AND org_id = %(org)s"
    + EARLIER
    + " AND (at, id) < (%(at)s, %(id)s) ORDER BY at DESC, id DESC LIMIT %(limit)s"
)
"""`RECORDS_OF_EARLIER` of a pull request outside the core repositories."""
TOTAL: LiteralString = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.pull_record WHERE repo_id = %(repo)s AND number = %(number)s"
    " ORDER BY at DESC, id DESC LIMIT %(bound)s) AS c"
)
TOTAL_OUTSIDE: LiteralString = (
    "SELECT count(*) FROM (SELECT 1 FROM hub.pull_record WHERE pull_id = %(repo)s"
    " ORDER BY at DESC, id DESC LIMIT %(bound)s) AS c"
)
"""The records of a pull request, counted up to `bound` (`records_of_pull`): on a vacuumed table at most `bound` entries
of the index of its pages, in the index's order; near the bound, on a table not yet vacuumed, the planner may scan and
sort instead. The statement names no organization, which the index does not hold; the caller has checked the row that
owns the range (`_owns`)."""
TOTAL_EARLIER: LiteralString = (
    "SELECT count(*) FROM ((SELECT 1 FROM hub.pull_record WHERE repo_id = %(repo)s AND number = %(number)s"
    " AND head_sha < %(head)s ORDER BY head_sha, kind, at, id LIMIT %(bound)s) UNION ALL"
    " (SELECT 1 FROM hub.pull_record WHERE repo_id = %(repo)s AND number = %(number)s"
    " AND head_sha > %(head)s ORDER BY head_sha, kind, at, id LIMIT %(bound)s) LIMIT %(bound)s) AS c"
)
TOTAL_EARLIER_OUTSIDE: LiteralString = (
    "SELECT count(*) FROM ((SELECT 1 FROM hub.pull_record WHERE pull_id = %(repo)s"
    " AND head_sha < %(head)s ORDER BY head_sha, kind, at, id LIMIT %(bound)s) UNION ALL"
    " (SELECT 1 FROM hub.pull_record WHERE pull_id = %(repo)s"
    " AND head_sha > %(head)s ORDER BY head_sha, kind, at, id LIMIT %(bound)s) LIMIT %(bound)s) AS c"
)
"""The records of the earlier heads, counted up to `bound`: the two ranges of `pull_record_head` (outside the core
repositories `pull_record_outside_head`) beside the current head, whose own records are never read."""
_PAGES: dict[tuple[bool, bool], tuple[LiteralString, LiteralString, LiteralString]] = {
    (False, False): (RECORDS_OF_PULL, RECORDS_OF_PULL_BEFORE, TOTAL),
    (False, True): (RECORDS_OF_EARLIER, RECORDS_OF_EARLIER_BEFORE, TOTAL_EARLIER),
    (True, False): (RECORDS_OF_OUTSIDE, RECORDS_OF_OUTSIDE_BEFORE, TOTAL_OUTSIDE),
    (True, True): (RECORDS_OF_EARLIER_OUTSIDE, RECORDS_OF_EARLIER_OUTSIDE_BEFORE, TOTAL_EARLIER_OUTSIDE),
}
"""The first page, a later page and the total of `records_of_pull` by `outside` and whether only the earlier heads are
read."""
HEAD_RECORDS: LiteralString = (
    "SELECT r.* FROM unnest(%(kinds)s::text[], %(runs)s::smallint[], %(types)s::text[]) AS k(kind, run, type)"
    " CROSS JOIN LATERAL (SELECT " + READ_COLUMNS + " FROM hub.pull_record p WHERE p.repo_id = %(repo)s"
    " AND p.number = %(number)s AND p.head_sha = %(head)s AND p.kind = k.kind AND (k.run = 0 OR p.run = k.run)"
    " AND (k.type = '' OR p.release_type = k.type) AND p.org_id = %(org)s ORDER BY p.at DESC, p.id DESC LIMIT 1) r"
)
"""The review record of each run, the one carried over of each run, the release record of each type and the newest
record of every other kind at a head: at most ten rows, each the first of a range of `pull_record_head` (a review range
and a carried range hold at most their two runs, a release range the reviews of its two types)."""
HEAD_RECORDS_OUTSIDE: LiteralString = (
    "SELECT r.* FROM unnest(%(kinds)s::text[], %(runs)s::smallint[], %(types)s::text[]) AS k(kind, run, type)"
    " CROSS JOIN LATERAL (SELECT " + READ_COLUMNS + " FROM hub.pull_record p WHERE p.pull_id = %(repo)s"
    " AND p.head_sha = %(head)s AND p.kind = k.kind AND (k.run = 0 OR p.run = k.run)"
    " AND (k.type = '' OR p.release_type = k.type) AND p.org_id = %(org)s ORDER BY p.at DESC, p.id DESC LIMIT 1) r"
)
"""`HEAD_RECORDS` of a pull request outside the core repositories (`repo` is its row of `hub.pull_record_pull`), with
the same slots: at most ten rows, each the first of a range of `pull_record_outside_head`."""
FINDINGS: LiteralString = (
    "SELECT " + FINDING_COLUMNS + " FROM hub.pull_finding WHERE record_id = %s AND org_id = %s ORDER BY position"
    " LIMIT %s"
)
TODOS_OF_TASK: LiteralString = (
    "SELECT " + TODO_COLUMNS + ", (SELECT r.run FROM hub.pull_record r WHERE r.id = t.record_id)"
    " FROM hub.task_todo_item t WHERE t.task_id = %s AND t.org_id = %s AND t.position > %s"
    " ORDER BY t.position LIMIT %s"
)
"""A page of a task's to-dos by position (`task_todo_item_position`), each with the run of the review record it came
from (`Todo.run`): one probe of the primary key `pull_record_pkey` per to-do with a record, null without one."""
TODOS_OF_PULL: LiteralString = (
    "SELECT " + TODO_COLUMNS + " FROM hub.task_todo_item WHERE repo_id = %(repo)s AND number = %(number)s"
    " AND org_id = %(org)s ORDER BY id DESC LIMIT %(limit)s"
)
TODOS_OF_PULL_BEFORE: LiteralString = (
    "SELECT " + TODO_COLUMNS + " FROM hub.task_todo_item WHERE repo_id = %(repo)s AND number = %(number)s"
    " AND org_id = %(org)s AND id < %(id)s ORDER BY id DESC LIMIT %(limit)s"
)
"""A page of the to-dos a pull request left, newest first (`task_todo_item_pull`, read backwards; the to-dos of one
record take ascending IDs in the order of their findings)."""
TODOS_OF_OUTSIDE: LiteralString = (
    "SELECT " + TODO_COLUMNS + " FROM hub.task_todo_item WHERE pull_id = %(repo)s AND org_id = %(org)s"
    " ORDER BY id DESC LIMIT %(limit)s"
)
TODOS_OF_OUTSIDE_BEFORE: LiteralString = (
    "SELECT " + TODO_COLUMNS + " FROM hub.task_todo_item WHERE pull_id = %(repo)s AND org_id = %(org)s"
    " AND id < %(id)s ORDER BY id DESC LIMIT %(limit)s"
)
"""`TODOS_OF_PULL` of a pull request outside the core repositories (`task_todo_item_outside`, read backwards)."""
OUTSIDE_PULL: LiteralString = (
    "SELECT id, repo, number, head_sha, task_id, open_blockers, todos_left, created_at, updated_at,"
    " CASE WHEN state = 'open' AND merge_head = head_sha AND merge_base = facts ->> 'base_ref'"
    " AND starts_with(merge_failure, 'held:') THEN merge_failure END, merge_built_at, COALESCE(created_wg_id, wg_id)"
    " FROM hub.pull_record_pull WHERE org_id = %s AND repo = %s AND number = %s"
)
"""The row of a pull request outside the core repositories of the organization by `owner/name` in lower case and number
(one row by the key `pull_record_pull_key`), with why the hub does not merge it and the time of the build that says so:
only while it is open, for exactly its head and the base GitHub names now (`agent_hub.records.outside_merge`)."""
OUTSIDE_NAMES: LiteralString = "SELECT id, repo FROM hub.pull_record_pull WHERE id = ANY(%s)"
"""`owner/name` of the rows of pull requests outside the core repositories a page of to-dos names (primary key)."""
REVIEW_RECORDED_OUTSIDE: LiteralString = (
    "SELECT blockers, todos, models FROM hub.pull_record WHERE pull_id = %s AND head_sha = %s AND run = %s"
    " AND kind = 'review'"
)
"""`REVIEW_RECORDED` of a pull request outside the core repositories (`pull_record_outside_review`, one probe)."""
TODO: LiteralString = "SELECT " + TODO_COLUMNS + " FROM hub.task_todo_item WHERE id = %s AND org_id = %s"
"""One to-do of the organization by its ID (primary key)."""
OPEN_TODOS: LiteralString = "SELECT open_todos FROM hub.task WHERE id = %s AND org_id = %s"
"""The kept count of open to-dos of a task of the organization (primary key): no read counts rows."""
REVIEW_RECORDED: LiteralString = (
    "SELECT blockers, todos, models FROM hub.pull_record WHERE repo_id = %s AND number = %s AND head_sha = %s"
    " AND run = %s AND kind = 'review'"
)
"""The review record of a run at a head, if any (`pull_record_review`, one probe): the check of a new review record."""
UNSEEN_RECORDED: LiteralString = (
    "SELECT id, blockers, todos, hints, task_id FROM hub.pull_record WHERE repo_id = %s AND number = %s"
    " AND head_sha = %s AND run = %s AND kind = 'unseen_review'"
)
UNSEEN_RECORDED_OUTSIDE: LiteralString = (
    "SELECT id, blockers, todos, hints, task_id FROM hub.pull_record WHERE pull_id = %s AND head_sha = %s AND run = %s"
    " AND kind = 'unseen_review'"
)
"""The review record of a run given for a head before the hub kept it (`pull_record_unseen`,
`pull_record_outside_unseen`, one probe): read only for a verdict that names such a head."""
PULL_OF: LiteralString = (
    "SELECT p.repo_id, p.head_sha, p.open_blockers, p.todos_left, p.contained_open_todos"
    " FROM hub.core_repo r JOIN hub.core_pull p ON p.repo_id = r.id"
    " WHERE r.org_id = %s AND r.full_name = %s AND r.unlisted_at IS NULL AND r.coordinated AND p.number = %s"
)
"""A pull request of a listed core repository of the organization, by `owner/name` in lower case and number, with its
head and the counts of its records: two rows by key (`core_repo_listed_name`, `core_pull_repo_id_number_key`), the
same pull requests the route `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` answers
(`agent_hub.pulls.read.PULL`)."""


# ---------------------------------------------------------------------------------------------------------- shapes


@dataclass(frozen=True)
class Finding:
    """A finding a review record brings: its class, the harm exactly of a merge blocker, and for a `task_todo` the done
    to-do of the responsible task it finds not done (`reopens`, else it opens a new one)."""

    cls: str
    harm: str | None = None
    reopens: UUID | None = None


@dataclass(frozen=True)
class CiJob:
    """One job of a local CI record: its ID from the repository's job set, its result, its exit code, its duration and
    its time limit in milliseconds, and the digest of the job's definition the run executed (SHA-256 in hex,
    `agent_cli.local_ci_gate.job_digest`), the only trace of its name and command the hub keeps."""

    job: str
    outcome: str
    exit: int
    duration_ms: int
    timeout_ms: int
    digest: str

    def passed(self, *, omitted: bool) -> bool:
        """The job passed as the report's check counts it (`agent_cli.local_ci.evaluate`): a pass with exit code 0
        within its limit, or a job the report omitted for its change set (`not_applicable` with exit code 0)."""
        if self.outcome == "not_applicable":
            return omitted and self.exit == 0
        return self.outcome == "pass" and self.exit == 0 and self.duration_ms <= self.timeout_ms


@dataclass(frozen=True)
class CiFacts:
    """The clear facts of a local CI record (docs/platform/pull-request-records.md, "The local CI record"; migration
    `20261223200500_pull_record_local_ci`): the base and the time of the run the report names, the runner version of
    the registering device as the hub keeps it (None while unknown), whether the report says the repository is private,
    why it omitted its jobs (`lists.CI_OMITTED`, None for none) and its jobs in the report's order."""

    base: str
    ran_at: datetime
    runner_version: int | None
    private: bool
    omitted: str | None
    jobs: tuple[CiJob, ...]

    def passed(self) -> bool:
        """Every job passed (`CiJob.passed`); a report of a repository that is not private passes as not applicable,
        and one without jobs passes only when it omitted them."""
        if not self.private:
            return True
        if not self.jobs:
            return self.omitted is not None
        return all(job.passed(omitted=self.omitted is not None) for job in self.jobs)

    def api(self) -> dict[str, Any]:
        """The facts in an answer of the Agent API (`local_ci` of a record, `contracts/api/objects.json`)."""
        counts = {name: sum(1 for job in self.jobs if job.outcome == name) for name in lists.CI_OUTCOMES}
        return {
            "base_sha": self.base,
            "ran_at": format_time(self.ran_at),
            "runner_version": self.runner_version,
            "private": self.private,
            "omitted": self.omitted,
            "passed": self.passed(),
            "counts": counts,
            "jobs": [
                {
                    "id": job.job,
                    "result": job.outcome,
                    "exit_code": job.exit,
                    "duration_ms": job.duration_ms,
                    "timeout_ms": job.timeout_ms,
                }
                for job in self.jobs
            ],
        }


@dataclass(frozen=True)
class Release:
    """The facts of a release record (`hub.pull_record.release_*`): its type, its outcome, the count of findings it
    reports against the head and the base branch the hub kept for the release pull request."""

    type: str
    outcome: str
    findings: int
    base: str

    def api(self) -> dict[str, Any]:
        return {"type": self.type, "outcome": self.outcome, "findings": self.findings, "base": self.base}


@dataclass(frozen=True)
class NewRecord:
    """The clear half of a record (docs/platform/pull-request-records.md, "What a record is"); the facts of a review
    (`run`, `passes`, `models`, `findings`) only for `review`, the facts of a local CI run (`ci`) only for `local_ci`,
    those of a release (`release`) only for `release`, those of a visual review (`visual`) only for `visual_review`. Its
    sealed half is the giver's event of the workgroup with the record's ID as its reference (for a local CI or release
    record the sealed parameters of the `github.comment` that gave it). `outside`: a pull request outside the core
    repositories, whose row of `hub.pull_record_pull` `repo` names instead of a row of `hub.core_repo` (switch
    `pull_records_all_repositories`)."""

    org: UUID
    wg: UUID
    repo: UUID
    number: int
    kind: str
    head: str
    session: UUID | None
    task: UUID | None
    at: datetime
    run: int | None = None
    passes: int | None = None
    models: tuple[str, ...] = ()
    findings: tuple[Finding, ...] = ()
    ci: CiFacts | None = None
    release: Release | None = None
    visual: Visual | None = None
    outside: bool = False
    automerge_class: str | None = None
    """The auto-merge class a review record confirms (`lists.AUTOMERGE_CLASSES`), None for none and for every other
    kind."""
    unseen: bool = False
    """A review record of a head the hub does not keep yet (ADR-4405): stored as `lists.UNSEEN`, so it counts for
    nothing."""


@dataclass(frozen=True)
class Visual:
    """The clear facts of a visual review record (migration `20261223202000_pull_record_visual`): the reviewed head
    whose code reviews it carries (`base`), `approved` or `rejected`, its defects, the number of changed baselines and
    their digest (`agent_cli.a38_visual.files_digest`); the paths stay sealed."""

    base: str
    result: str
    defects: int
    files: int
    digest: str

    def api(self) -> dict[str, Any]:
        return {
            "base_sha": self.base,
            "result": self.result,
            "defects": self.defects,
            "files": self.files,
            "digest": self.digest,
        }


@dataclass(frozen=True)
class Carried:
    """What a review record carried over to a later head names (ADR-2930): the record of the review, the head that was
    reviewed and what proved that the pull request's own change is the same (`lists.CARRY_PROOFS`)."""

    record: UUID
    head: str
    proof: str

    def api(self) -> dict[str, Any]:
        return {"record_id": str(self.record), "head_sha": self.head, "proof": self.proof}


@dataclass(frozen=True)
class Record:
    """A row of `hub.pull_record`; `outside` as of `NewRecord` (`repo` its row of `hub.pull_record_pull`). A review
    record carried over (stored kind `lists.CARRIED`) has the kind `review` and `carried`."""

    id: UUID
    org: UUID
    wg: UUID
    repo: UUID
    number: int
    kind: str
    head: str
    session: UUID | None
    task: UUID | None
    at: datetime
    run: int | None
    passes: int | None
    models: tuple[str, ...] | None
    counts: dict[str, int] | None
    ci: CiFacts | None = None
    codes: tuple[str, ...] | None = None
    """The codes of a closing or notice record (`lists.RECORD_CODES`), None for every other kind and for one written
    without codes."""
    login: str | None = None
    """The GitHub login a person-wait names (codes `waits_for`, `waits_for_person`)."""
    release: Release | None = None
    visual: Visual | None = None
    outside: bool = False
    automerge_class: str | None = None
    """As of `NewRecord`."""
    carried: Carried | None = None
    """The review a carried record comes from, None for a review of the head itself and every other kind."""
    unseen: bool = False
    """As of `NewRecord`: the stored kind is `lists.UNSEEN`, the record counts for nothing."""

    def api(self) -> dict[str, Any]:
        """The record in an answer of the Agent API (docs/platform/pull-request-records.md, "Shapes"); a review names
        the auto-merge class it confirms, null for none, and `carried` the review it was carried over from; one given
        for a head the hub did not keep yet says `unseen`."""
        review = None
        if self.kind == "review":
            review = {
                "run": self.run,
                "passes": self.passes,
                "models": list(self.models or ()),
                "counts": self.counts,
                "automerge_class": self.automerge_class,
                "carried": None if self.carried is None else self.carried.api(),
                **({"unseen": True} if self.unseen else {}),
            }
        return {
            "codes": None if self.codes is None else list(self.codes),
            "login": self.login,
            "id": str(self.id),
            "number": self.number,
            "kind": self.kind,
            "head_sha": self.head,
            "session_id": None if self.session is None else str(self.session),
            "task_id": None if self.task is None else str(self.task),
            "at": format_time(self.at),
            "review": review,
            "local_ci": None if self.ci is None else self.ci.api(),
            "release": None if self.release is None else self.release.api(),
            "visual": None if self.visual is None else self.visual.api(),
        }


@dataclass(frozen=True)
class FindingRow:
    """A row of `hub.pull_finding`."""

    record: UUID
    position: int
    cls: str
    harm: str | None
    todo: UUID | None

    def api(self) -> dict[str, Any]:
        return {
            "record_id": str(self.record),
            "position": self.position,
            "class": self.cls,
            "harm": self.harm,
            "todo_id": None if self.todo is None else str(self.todo),
        }


@dataclass(frozen=True)
class Todo:
    """A row of `hub.task_todo_item`."""

    id: UUID
    task: UUID
    position: int
    origin: str
    record: UUID | None
    record_position: int | None
    repo: UUID | None
    number: int | None
    session: UUID | None
    created_by: UUID | None
    created_at: datetime
    state: str
    state_at: datetime
    done_repo: UUID | None
    done_number: int | None
    done_head: str | None
    done_session: UUID | None
    done_by: UUID | None
    dropped_by: UUID | None
    pull: UUID | None = None
    """The pull request of origin outside the core repositories (its row of `hub.pull_record_pull`), else None."""
    done_pull: UUID | None = None
    """The pull request outside the core repositories a done to-do is done by (its row of `hub.pull_record_pull`;
    `done_repo` is None then), else None."""
    text_event: UUID | None = None
    """The event `task.todo` the creation stored as the text of a to-do of origin `order` (`text_event_id`), else
    None."""
    run: int | None = None
    """The run of the review record the to-do came from, read only by a page of the task (`TODOS_OF_TASK`), else None;
    not part of `api`: the route of the task's list names it by record (`operations.listed`, `review_runs`)."""

    def api(self) -> dict[str, Any]:
        """The to-do in an answer of the Agent API; the route names `repo` and `done.repo` by `owner/name` (the pull
        request of origin outside the core repositories by the name of its row, `agent_hub.records.todos.shown`)."""

        def text(value: UUID | None) -> str | None:
            return None if value is None else str(value)

        origin_pull = None
        if self.repo is not None or self.pull is not None:
            origin_pull = {"repo_id": text(self.repo), "number": self.number}
        done = None
        if self.state == "done":
            done = {
                "repo_id": text(self.done_repo),
                "number": self.done_number,
                "head_sha": self.done_head,
                "session_id": text(self.done_session),
                "by": text(self.done_by),
            }
        return {
            "id": str(self.id),
            "task_id": str(self.task),
            "position": self.position,
            "origin": self.origin,
            "record_id": text(self.record),
            "finding_position": self.record_position,
            "pull": origin_pull,
            "session_id": text(self.session),
            "created_by": text(self.created_by),
            "created_at": format_time(self.created_at),
            "state": self.state,
            "state_at": format_time(self.state_at),
            "done": done,
            "dropped_by": text(self.dropped_by),
            "text_event_id": text(self.text_event),
        }


@dataclass(frozen=True)
class Stored:
    """What `insert_record` wrote: the record, its findings, the to-dos it opened and those it opened again."""

    record: Record
    findings: list[FindingRow]
    opened: list[UUID] = field(default_factory=list)
    reopened: list[UUID] = field(default_factory=list)


@dataclass(frozen=True)
class Page:
    """One page of rows and the cursor of the next one (None at the end); `total` of a page of records only: the
    records of every page, counted up to a bound (`records_of_pull`)."""

    rows: list[Any]
    next: Any = None
    total: int = 0


def _record(row: Sequence[Any]) -> Record:
    """A record of `READ_COLUMNS`: a row without a repository names its row of `hub.pull_record_pull` (`outside`), a
    carried review is a `review` that names where it comes from (`carried`), one of a head the hub did not keep yet a
    `review` that is `unseen`."""
    counts = None
    kind = "review" if row[5] in (lists.CARRIED, lists.UNSEEN) else row[5]
    if kind == "review":
        counts = {"merge_blocker": int(row[13]), "task_todo": int(row[14]), "hint": int(row[15])}
    outside = row[3] is None
    return Record(
        id=row[0],
        org=row[1],
        wg=row[2],
        repo=row[39] if outside else row[3],
        number=int(row[4]),
        kind=kind,
        head=row[6],
        session=row[7],
        task=row[8],
        at=row[9],
        run=None if row[10] is None else int(row[10]),
        passes=None if row[11] is None else int(row[11]),
        models=None if row[12] is None else tuple(row[12]),
        counts=counts,
        ci=_ci(row[16:27]) if row[5] == "local_ci" else None,
        release=None if row[27] is None else Release(row[27], row[28], int(row[29]), row[30]),
        visual=_visual(row[31:36]) if row[5] == "visual_review" else None,
        codes=None if row[37] is None else tuple(row[37]),
        login=row[38],
        outside=outside,
        automerge_class=row[36],
        carried=None if row[40] is None else Carried(row[40], row[41], row[42]),
        unseen=row[5] == lists.UNSEEN,
    )


def record_of(row: Sequence[Any]) -> Record:
    """`_record` for `agent_hub.records.unseen`, which writes a record by a statement of its own."""
    return _record(row)


def _ci(row: Sequence[Any]) -> CiFacts:
    """The facts of a local CI record from its columns (`base_sha` to `ci_digests` of `RECORD_COLUMNS`)."""
    base, ran_at, version, private, omitted, jobs, outcomes, exits, durations, timeouts, digests = row
    return CiFacts(
        base=base,
        ran_at=ran_at,
        runner_version=None if version is None else int(version),
        private=bool(private),
        omitted=omitted,
        jobs=tuple(
            CiJob(str(job), str(outcome), int(exit_code), int(duration), int(timeout), str(digest))
            for job, outcome, exit_code, duration, timeout, digest in zip(
                jobs, outcomes, exits, durations, timeouts, digests, strict=True
            )
        ),
    )


def _visual(row: Sequence[Any]) -> Visual:
    """The clear facts of a visual review record: `VISUAL_COLUMNS` in their order."""
    return Visual(base=row[0], result=row[1], defects=int(row[2]), files=int(row[3]), digest=row[4])


def _finding(row: Sequence[Any]) -> FindingRow:
    return FindingRow(record=row[0], position=int(row[1]), cls=row[2], harm=row[3], todo=row[4])


def _todo(row: Sequence[Any]) -> Todo:
    return Todo(*row)


def _refuse(code: str, reason: str) -> HubError:
    return HubError(code, detail={"reason": reason})


def _new_id(at: datetime) -> UUID:
    return UUID(uuid7(int(at.timestamp() * 1000)))


# ---------------------------------------------------------------------------------------------------------- writes


def check(new: NewRecord) -> None:
    """The clear facts of `new` against the closed lists and limits, as `insert_record` checks them first
    (`params_invalid` with the reason); for a caller that decides before it writes (`agent_hub.operations.
    review_records`)."""
    _check(new)


def _check(new: NewRecord) -> None:
    """The clear facts of `new` against the closed lists and limits (`params_invalid` with the reason)."""
    if new.kind not in lists.RECORD_KINDS:
        raise _refuse("params_invalid", "kind")
    if new.number <= 0 or SHA_RE.fullmatch(new.head) is None:
        raise _refuse("params_invalid", "pull")
    # a `closing` has no session, a `notice` may have one (a session's notice), every other kind has one
    given = new.kind == "notice" or (new.kind == "closing") == (new.session is None)
    if not given or (new.session is not None and new.task is None):
        raise _refuse("params_invalid", "giver")
    if (new.kind == "local_ci") != (new.ci is not None):
        raise _refuse("params_invalid", "ci_facts")
    if new.ci is not None:
        _check_ci(new.ci)
    if (new.kind == "release") != (new.release is not None) or not release_valid(new.release):
        raise _refuse("params_invalid", "release_facts")
    if (new.kind == "visual_review") != (new.visual is not None):
        raise _refuse("params_invalid", "visual_facts")
    if new.visual is not None:
        check_visual(new.head, new.visual)
    if new.kind != "review":
        given = new.run is not None or new.passes is not None or new.automerge_class is not None
        if given or new.models or new.findings:
            raise _refuse("params_invalid", "review_facts")
        return
    _check_review(new)


def _check_review(new: NewRecord) -> None:
    """The facts of a review record: run, complete passes, the model number of each lane and the auto-merge class it
    confirms, None or one of `lists.AUTOMERGE_CLASSES` (`params_invalid`, reason `review_facts`), then its findings."""
    if new.run not in lists.REVIEW_RUNS or new.passes is None or not 1 <= new.passes <= lists.MAX_PASSES:
        raise _refuse("params_invalid", "review_facts")
    if not 1 <= len(new.models) <= lists.MAX_LANES or not all(MODEL_RE.fullmatch(model) for model in new.models):
        raise _refuse("params_invalid", "review_facts")
    if new.automerge_class is not None and new.automerge_class not in lists.AUTOMERGE_CLASSES:
        raise _refuse("params_invalid", "review_facts")
    _check_findings(new.findings)


def _check_ci(ci: CiFacts) -> None:
    """The facts of a local CI record against the closed lists and limits of its columns (`params_invalid`, reason
    `ci_facts`): the base a SHA, a time with its zone, at most `MAX_JOBS` jobs of distinct IDs, each of a result of the
    closed list, an exit code, a duration from 0 and a limit from 1 millisecond of an `integer` and a SHA-256 in hex
    as the digest of its definition."""
    valid = (
        SHA_RE.fullmatch(ci.base) is not None
        and ci.ran_at.tzinfo is not None
        and (ci.runner_version is None or ci.runner_version >= 0)
        and (ci.omitted is None or ci.omitted in lists.CI_OMITTED)
        and len(ci.jobs) <= lists.MAX_JOBS
        and len({job.job for job in ci.jobs}) == len(ci.jobs)
    )
    for job in ci.jobs:
        valid = (
            valid
            and JOB_RE.fullmatch(job.job) is not None
            and job.outcome in lists.CI_OUTCOMES
            and EXIT_MIN <= job.exit <= EXIT_MAX
            and 0 <= job.duration_ms <= lists.MAX_JOB_MS
            and 1 <= job.timeout_ms <= lists.MAX_JOB_MS
            and DIGEST_RE.fullmatch(job.digest) is not None
        )
    if not valid:
        raise _refuse("params_invalid", "ci_facts")


def release_valid(release: Release | None) -> bool:
    """The facts of a release record within the closed lists and limits of migration
    `20261223201500_pull_record_release` (a `pass` has no finding); True without facts."""
    if release is None:
        return True
    return (
        release.type in lists.RELEASE_TYPES
        and release.outcome in lists.RELEASE_OUTCOMES
        and 0 <= release.findings <= lists.MAX_RELEASE_FINDINGS
        and (release.outcome != "pass" or release.findings == 0)
        and 1 <= len(release.base.encode()) <= BASE_BYTES
    )


def _check_findings(found: Sequence[Finding]) -> None:
    """The findings of a review record: at most `MAX_FINDINGS`, each of a class, a merge blocker with its harm."""
    if len(found) > lists.MAX_FINDINGS:
        raise _refuse("params_invalid", "findings_limit")
    reopens = [finding.reopens for finding in found if finding.reopens is not None]
    if len(set(reopens)) != len(reopens):
        raise _refuse("params_invalid", "finding")
    for finding in found:
        if finding.cls not in lists.FINDING_CLASSES:
            raise _refuse("params_invalid", "finding")
        if finding.cls == "merge_blocker" and finding.harm not in lists.HARMS:
            raise _refuse("params_invalid", "harm_missing")
        if finding.cls != "merge_blocker" and finding.harm is not None:
            raise _refuse("params_invalid", "finding")
        if finding.reopens is not None and finding.cls != "task_todo":
            raise _refuse("params_invalid", "finding")


def _count_open(connection: Any, org: UUID, task: UUID, n: int) -> UUID:
    """The count of open to-dos of the task of the organization grows by `n` and its row is held; its workgroup.
    A task of another organization is `not_found`, whatever its count, and nothing is written for it."""
    _task_of(connection, org, task)
    row = connection.execute(COUNT_OPEN, {"n": n, "task": task, "max": lists.MAX_OPEN_TODOS}).fetchone()
    if row is None:
        raise _refuse("quota_exceeded", "open_todos_limit")
    wg: UUID = row[0]
    return wg


def _task_of(connection: Any, org: UUID, task: UUID) -> None:
    """`not_found` unless `task` is a task of the organization `org`."""
    row = connection.execute(TASK_ORG, (task,)).fetchone()
    if row is None or row[0] != org:
        raise HubError("not_found")


def _repo_of(connection: Any, org: UUID, repo: UUID) -> None:
    """`not_found` unless `repo` is a repository of the organization `org`."""
    row = connection.execute(REPO_ORG, (repo,)).fetchone()
    if row is None or row[0] != org:
        raise HubError("not_found")


def _owned(connection: Any, org: UUID, task: UUID | None, todos: list[UUID]) -> None:
    """`not_found` unless every to-do of `todos` is a to-do of the task `task` of the organization `org`, read by their
    keys without a lock before the record is inserted or any to-do is changed."""
    owned = connection.execute(TODOS_OWNED, {"ids": todos, "task": task, "org": org}).fetchone()
    if int(owned[0]) != len(todos):
        raise HubError("not_found")


def _reopen_done(connection: Any, org: UUID, task: UUID, todos: list[UUID], now: datetime) -> None:
    """The done to-dos `todos` of the task `task` of the organization `org` open again; `conflict` (reason
    `todo_state`) for one that is not done."""
    found = connection.execute(REOPEN_DONE, {"now": now, "ids": todos, "task": task, "org": org}).fetchall()
    if len(found) != len(todos):
        raise _refuse("conflict", "todo_state")


def _open_todos(
    connection: Any, new: NewRecord, *, task: UUID, wg: Any, record: UUID, opening: list[int]
) -> dict[int, UUID]:
    """The new to-dos of the findings at the indexes `opening` of the record `record` of `new`, at the end of the open
    to-dos of the task `task` (`NEXT_POSITION`, `INSERT_TODOS`, in the transaction of `insert_record`): each finding's
    index with the ID of its to-do; nothing and no statement without such a finding."""
    if not opening:
        return {}
    start = int(connection.execute(NEXT_POSITION, (task,)).fetchone()[0])
    ids = sorted(_new_id(new.at) for _ in opening)
    connection.execute(
        INSERT_TODOS,
        {
            "org": new.org,
            "wg": wg,
            "task": task,
            "record": record,
            "repo": None if new.outside else new.repo,
            "pull": new.repo if new.outside else None,
            "number": new.number,
            "session": new.session,
            "now": new.at,
            "ids": ids,
            "positions": [start + 1 + n for n in range(len(opening))],
            "record_positions": [i + 1 for i in opening],
        },
    )
    return dict(zip(opening, ids, strict=True))


def insert_record(
    connection: Any, new: NewRecord, *, todo_task: UUID | None = None, count_contained: bool = False
) -> Stored:
    """Store a record with its findings and the to-dos they open (module docstring), every kind on this one path
    (`INSERTS`); a visual review record also moves the pull request's `changed_at` (`VISUAL_CHANGED`). With
    `count_contained` (switch `task_todos`) a record whose findings open or reopen to-dos queues the count of the
    release pull requests last."""
    _check(new)
    counts = {name: sum(1 for finding in new.findings if finding.cls == name) for name in lists.FINDING_CLASSES}
    review = new.kind == "review"
    record_id = _new_id(new.at)
    if todo_task is None and any(finding.reopens is not None for finding in new.findings):
        raise _refuse("params_invalid", "finding")
    todo_findings = [i for i, finding in enumerate(new.findings) if finding.cls == "task_todo"] if todo_task else []
    todo_of: dict[int, UUID] = {i: reopens for i in todo_findings if (reopens := new.findings[i].reopens) is not None}
    reopened = list(todo_of.values())
    opening = [i for i in todo_findings if i not in todo_of]
    with connection.transaction():
        wg = counted = None
        if todo_task is not None and todo_findings:
            wg = _count_open(connection, new.org, todo_task, len(todo_findings))  # the task's row first
            counted = todo_task
        if new.task is not None and new.task != counted:
            _task_of(connection, new.org, new.task)  # the giver's task is one of the record's organization
        # a pull request outside the core repositories: its row of `hub.pull_record_pull` (`NewRecord.outside`)
        locked = LOCK_OUTSIDE if new.outside else LOCK_PULL
        pull = connection.execute(locked, (new.repo,) if new.outside else (new.repo, new.number)).fetchone()
        if pull is None or pull[0] != new.org:
            raise HubError("not_found")
        if reopened:  # only with a `todo_task` (checked above)
            _owned(connection, new.org, todo_task, reopened)
        # outside the core repositories only review records (`INSERT_OUTSIDE_RECORD`), every other kind on its own path
        statement, duplicate = _insert_of(new)
        inserted = connection.execute(statement, _record_params(new, record_id, counts)).fetchone()
        if inserted is None:
            raise _refuse("conflict", duplicate)
        if new.visual is not None:
            changed = {"at": new.at, "repo": new.repo, "number": new.number, "head": new.head}
            connection.execute(VISUAL_CHANGED, changed)
        if todo_task is not None and todo_findings:
            if reopened:
                _reopen_done(connection, new.org, todo_task, reopened, new.at)
            todo_of.update(_open_todos(connection, new, task=todo_task, wg=wg, record=record_id, opening=opening))
        findings = [
            FindingRow(record_id, i + 1, finding.cls, finding.harm, todo_of.get(i))
            for i, finding in enumerate(new.findings)
        ]
        if findings:
            connection.execute(
                INSERT_FINDINGS,
                {
                    "record": record_id,
                    "org": new.org,
                    "positions": [row.position for row in findings],
                    "classes": [row.cls for row in findings],
                    "harms": [row.harm for row in findings],
                    "todos": [row.todo for row in findings],
                },
            )
        if review and not new.unseen:  # an unseen record changes nothing of the pull request's row (module docstring)
            connection.execute(
                OUTSIDE_COUNTS if new.outside else PULL_COUNTS,
                {"head": new.head, "opened": len(opening), "repo": new.repo, "number": new.number, "now": new.at},
            )
        if count_contained and todo_task is not None and todo_findings:
            contained.queue_task(connection, todo_task, new.at)  # last: after the task's and the pull request's rows
    record = Record(
        id=record_id,
        org=new.org,
        wg=new.wg,
        repo=new.repo,
        number=new.number,
        kind=new.kind,
        head=new.head,
        session=new.session,
        task=new.task,
        at=new.at,
        run=new.run,
        passes=new.passes,
        models=tuple(new.models) if review else None,
        counts=counts if review else None,
        ci=new.ci,
        release=new.release,
        visual=new.visual,
        outside=new.outside,
        automerge_class=new.automerge_class,
        unseen=new.unseen,
    )
    return Stored(record, findings, [todo_of[i] for i in opening], reopened)


def _insert_of(new: NewRecord) -> tuple[LiteralString, str]:
    """The statement that writes `new` and the reason of a duplicate (`INSERTS`): a review record of a head the hub does
    not keep yet (`unseen`) by its own, every other kind by the one of its kind."""
    if new.kind == "review" and new.unseen:
        return (INSERT_UNSEEN_OUTSIDE if new.outside else INSERT_UNSEEN), "review_recorded"
    return (INSERT_OUTSIDE_RECORD, "review_recorded") if new.outside else INSERTS.get(new.kind, INSERTS["review"])


def _record_params(new: NewRecord, record_id: UUID, counts: dict[str, int]) -> dict[str, Any]:
    """The parameters of every statement of `INSERTS`: the facts of a review only on a review record, the facts of a
    local CI run only on a local CI record, those of a release or a visual review only on such a record (`_check`)."""
    review = new.kind == "review"
    ci = new.ci
    release = new.release
    visual = new.visual
    jobs = () if ci is None else ci.jobs
    return {
        "id": record_id,
        "org": new.org,
        "wg": new.wg,
        "repo": new.repo,
        "number": new.number,
        "kind": lists.UNSEEN if review and new.unseen else new.kind,
        "head": new.head,
        "session": new.session,
        "task": new.task,
        "at": new.at,
        "run": new.run,
        "passes": new.passes,
        "models": list(new.models) if review else None,
        "blockers": counts["merge_blocker"] if review else None,
        "todos": counts["task_todo"] if review else None,
        "hints": counts["hint"] if review else None,
        "base": None if ci is None else ci.base,
        "ran_at": None if ci is None else ci.ran_at,
        "runner_version": None if ci is None else ci.runner_version,
        "private": None if ci is None else ci.private,
        "omitted": None if ci is None else ci.omitted,
        "jobs": None if ci is None else [job.job for job in jobs],
        "outcomes": None if ci is None else [job.outcome for job in jobs],
        "exits": None if ci is None else [job.exit for job in jobs],
        "durations": None if ci is None else [job.duration_ms for job in jobs],
        "timeouts": None if ci is None else [job.timeout_ms for job in jobs],
        "digests": None if ci is None else [job.digest for job in jobs],
        "release_type": None if release is None else release.type,
        "release_outcome": None if release is None else release.outcome,
        "release_findings": None if release is None else release.findings,
        "release_base": None if release is None else release.base,
        "visual_base": None if visual is None else visual.base,
        "visual_result": None if visual is None else visual.result,
        "visual_defects": None if visual is None else visual.defects,
        "visual_files": None if visual is None else visual.files,
        "visual_digest": None if visual is None else visual.digest,
        "automerge_class": new.automerge_class if review else None,
    }


def carry_record(connection: Any, org: UUID, record_id: UUID, *, head: str, proof: str, now: datetime) -> Stored:
    """The clean review record `record_id` of the organization carried over to `head`, whose comparison proved `proof`
    (`agent_hub.pulls.review_carry.keep`, which holds the pull request's row and checked that `head` is its head and has
    no review of the run): the copy (`INSERT_CARRIED`) and the pull request's counts, two statements. `not_found` for a
    record that is no clean review of the organization. The caller lets it decide (`decide_review`)."""
    values = {"id": _new_id(now), "head": head, "now": now, "proof": proof, "record": record_id, "org": org}
    with connection.transaction():
        row = connection.execute(INSERT_CARRIED, values).fetchone()
        if row is None:
            raise HubError("not_found")
        record = _record(row)
        params = {"head": head, "opened": 0, "repo": record.repo, "number": record.number, "now": now}
        connection.execute(OUTSIDE_COUNTS if record.outside else PULL_COUNTS, params)
    return Stored(record, [])


def check_visual(head: str, visual: Visual) -> None:
    """The clear facts of a visual review record of `head` against the closed list and the limits (`params_invalid`,
    reason `visual_facts`): another full SHA as the reviewed head, `approved` exactly without a defect, at most
    `lists.MAX_VISUAL_DEFECTS` defects, 1 to `lists.MAX_VISUAL_FILES` baselines and a SHA-256 in hex."""
    if SHA_RE.fullmatch(visual.base) is None or visual.base == head or visual.result not in lists.VISUAL_RESULTS:
        raise _refuse("params_invalid", "visual_facts")
    if not 0 <= visual.defects <= lists.MAX_VISUAL_DEFECTS or (visual.result == "approved") != (visual.defects == 0):
        raise _refuse("params_invalid", "visual_facts")
    if not 1 <= visual.files <= lists.MAX_VISUAL_FILES or DIGEST_RE.fullmatch(visual.digest) is None:
        raise _refuse("params_invalid", "visual_facts")


def insert_visual(connection: Any, new: NewRecord, visual: Visual) -> Record:
    """Store a visual review record (`new` of the kind `visual_review`, without the facts of a review) on the one insert
    path (`insert_record` with `NewRecord.visual`): the organization of the giver's task (`not_found` for another), the
    pull request's row held to the end (`not_found` without it or of another organization), the record and the pull
    request's `changed_at` (`VISUAL_CHANGED`). No uniqueness: a newer visual record of a head stands beside the older
    one, and the newest of a reviewed head decides (ADR-1525); the operation's dedupe keeps one per session and head.
    `new` of another kind is refused with the reason `kind` before anything is read; the complete record (`new` with
    `visual`) is then checked once by `insert_record` (`_check`)."""
    if new.kind != "visual_review":
        raise _refuse("params_invalid", "kind")
    return insert_record(connection, replace(new, visual=visual)).record


@dataclass(frozen=True)
class HeadVisual:
    """A visual review record of the current head of a pull request (`visual_of_heads`)."""

    repo: UUID
    number: int
    head: str
    visual: Visual
    at: datetime
    id: UUID


def visual_of_heads(connection: Any, pulls: Sequence[tuple[UUID, int]]) -> dict[tuple[UUID, int], list[HeadVisual]]:
    """The newest `lists.MAX_VISUAL_PER_HEAD` visual review records of the current head of each pull request of
    `pulls`, newest first, in one statement (`VISUAL_OF_HEADS`); a pull request without one is absent. For the hub's
    own facts build (`agent_hub.automerge.hubfacts.build_due`), which names only pull requests of the reader's
    repositories."""
    wanted = list(dict.fromkeys(pulls))
    if not wanted:
        return {}
    rows = connection.execute(
        VISUAL_OF_HEADS,
        {
            "repos": [repo for repo, _number in wanted],
            "numbers": [number for _repo, number in wanted],
            "per": lists.MAX_VISUAL_PER_HEAD,
        },
    ).fetchall()
    found: dict[tuple[UUID, int], list[HeadVisual]] = {}
    for row in rows:
        key = (row[0], int(row[1]))
        found.setdefault(key, []).append(HeadVisual(row[0], int(row[1]), row[2], _visual(row[3:8]), row[8], row[9]))
    return found


def add_todo(
    connection: Any,
    org: UUID,
    task: UUID,
    *,
    origin: str,
    now: datetime,
    session: UUID | None = None,
    by: UUID | None = None,
    todo_id: UUID | None = None,
    count_contained: bool = False,
) -> Todo:
    """A new open to-do at the end of the list of the task of the organization (`order`, `person` with `by`, `session`
    with `session`; a `review` to-do comes only from `insert_record`); a task of another organization is
    `not_found`. `todo_id` is the to-do's ID when the caller names one (module docstring), an ID that exists already is
    `conflict` (reason `todo_exists`). `count_contained` (switch `task_todos`): the count of the release pull requests
    is queued last (module docstring)."""
    if origin not in lists.TODO_ORIGINS or origin == "review":
        raise _refuse("params_invalid", "origin")
    if (origin == "person" and by is None) or (origin == "session" and session is None):
        raise _refuse("params_invalid", "origin")
    with connection.transaction():
        wg = _count_open(connection, org, task, 1)
        position = int(connection.execute(NEXT_POSITION, (task,)).fetchone()[0]) + 1
        row = connection.execute(
            INSERT_TODO,
            {
                "id": _new_id(now) if todo_id is None else todo_id,
                "org": org,
                "wg": wg,
                "task": task,
                "position": position,
                "origin": origin,
                "session": session,
                "by": by,
                "now": now,
            },
        ).fetchone()
        if row is None:
            raise _refuse("conflict", "todo_exists")
        if count_contained:
            contained.queue_task(connection, task, now)
    return _todo(row)


def add_order_todos(
    connection: Any, org: UUID, task: UUID, todos: Sequence[tuple[UUID, UUID]], *, by: UUID, now: datetime
) -> None:
    """The to-dos of origin `order` of the task `task` of the organization, which the caller creates in its transaction
    (`POST /v1/tasks`, `agent_hub.tasks.service.create_task`): positions 1 to n in the order of `todos`, each pair the
    to-do's ID and the ID of the event `task.todo` the creation stored as its text (`text_event_id`), written by `by`,
    the signing author of the creation and of every one of its events (the person, or the person's agent with its own
    identity), and the task's count, in three statements (the task's organization, its count, the to-dos). The task
    has no to-do yet, so the positions start at 1 without a read of the highest one. At most `MAX_ORDER_TODOS`
    (`params_invalid` with the reason `order_todos_limit` beyond, before anything is written); an ID that exists already
    is `conflict` (reason `todo_exists`) and nothing stays written. It queues no count of a release pull request: the
    new task has no link yet, and its later link queues one (module docstring, the count of a release pull request)."""
    if not todos or len(todos) > lists.MAX_ORDER_TODOS:
        raise _refuse("params_invalid", "order_todos_limit")
    with connection.transaction():
        wg = _count_open(connection, org, task, len(todos))
        params = {
            "org": org,
            "wg": wg,
            "task": task,
            "by": by,
            "now": now,
            "ids": [todo for todo, _ in todos],
            "positions": list(range(1, len(todos) + 1)),
            "events": [event for _, event in todos],
        }
        if len(connection.execute(INSERT_ORDER_TODOS, params).fetchall()) != len(todos):
            raise _refuse("conflict", "todo_exists")


def order_todos(connection: Any, task: UUID) -> list[tuple[UUID, UUID]]:
    """The to-dos of origin `order` of a task by position, each with the ID of its text's event (`ORDER_TODOS`, at most
    `MAX_ORDER_TODOS` rows): what a repetition of its creation is compared with."""
    rows = connection.execute(ORDER_TODOS, (task, lists.MAX_ORDER_TODOS)).fetchall()
    return [(row[0], row[1]) for row in rows]


def _todo_of(connection: Any, org: UUID, task: UUID, todo: UUID) -> None:
    """`not_found` unless `todo` is a to-do of the task `task` of the organization `org`."""
    row = connection.execute(TODO_OF, (todo,)).fetchone()
    if row is None or (row[0], row[1]) != (task, org):
        raise HubError("not_found")


def _close(
    connection: Any,
    org: UUID,
    task: UUID,
    todo: UUID,
    *,
    statement: LiteralString,
    params: dict[str, Any],
    repo: UUID | None = None,
    pull: UUID | None = None,
    count_contained: bool = False,
) -> Todo:
    """An open to-do done or dropped and the task's count, the task's row first; a done to-do names a repository of
    the organization, or a row of `hub.pull_record_pull` of the organization (`pull`). `count_contained` (switch
    `task_todos`): the count of the release pull requests is queued last (module docstring)."""
    with connection.transaction():
        _todo_of(connection, org, task, todo)
        if repo is not None:
            _repo_of(connection, org, repo)
        if pull is not None and not _owns(connection, OUTSIDE_ORG, pull, org):
            raise HubError("not_found")
        if connection.execute(COUNT_CLOSED, (task,)).fetchone() is None:
            raise _refuse("conflict", "todo_state")
        row = connection.execute(statement, {**params, "todo": todo}).fetchone()
        if row is None:
            raise _refuse("conflict", "todo_state")
        if count_contained:
            contained.queue_task(connection, task, params["now"])
    return _todo(row)


def finish_todo(
    connection: Any,
    org: UUID,
    task: UUID,
    todo: UUID,
    *,
    repo: UUID | None,
    number: int,
    head: str,
    now: datetime,
    session: UUID | None = None,
    by: UUID | None = None,
    pull: UUID | None = None,
    count_contained: bool = False,
) -> Todo:
    """An open to-do done by the pull request `number` of `repo` at `head` - or, outside the core repositories, by the
    pull request of the row `pull` of `hub.pull_record_pull` (`repo` None) -, marked by a session or a person."""
    named = (repo is None) != (pull is None)  # exactly one of the two (`task_todo_item_done`)
    if (session is None and by is None) or number <= 0 or SHA_RE.fullmatch(head) is None or not named:
        raise _refuse("params_invalid", "done")
    params = {"now": now, "repo": repo, "pull": pull, "number": number, "head": head, "session": session, "by": by}
    return _close(
        connection,
        org,
        task,
        todo,
        statement=FINISH,
        params=params,
        repo=repo,
        pull=pull,
        count_contained=count_contained,
    )


def drop_todo(
    connection: Any, org: UUID, task: UUID, todo: UUID, *, by: UUID, now: datetime, count_contained: bool = False
) -> Todo:
    """An open to-do dropped by the person `by`."""
    params = {"now": now, "by": by}
    return _close(connection, org, task, todo, statement=DROP, params=params, count_contained=count_contained)


def reopen_todo(
    connection: Any, org: UUID, task: UUID, todo: UUID, *, now: datetime, count_contained: bool = False
) -> Todo:
    """A done or dropped to-do open again, within the task's limit of open to-dos."""
    with connection.transaction():
        _todo_of(connection, org, task, todo)
        _count_open(connection, org, task, 1)
        row = connection.execute(REOPEN, {"now": now, "todo": todo}).fetchone()
        if row is None:
            raise _refuse("conflict", "todo_state")
        if count_contained:
            contained.queue_task(connection, task, now)
    return _todo(row)


@dataclass(frozen=True)
class Decided:
    """What `decide_review` did: whether the review columns of the pull request changed (the caller sends the frame
    `pulls` after its commit), and whether it wrote the record's row of `hub.core_review` (`read`): that row moved the
    pull request's `changed_at`, so the caller puts the pull request into the reader's queue after its commit
    (`agent_hub.pulls.signals.RECORDED`). The dispatch of the light checks of a clean Review 1 is planned and recorded
    inside it (`prflow.jobs.plan_record` and `prflow.jobs.record_planned`); its outcome is no part of the answer."""

    changed: bool
    read: bool = False


def decide_review(connection: Any, stored: Stored, *, switches: Any, now: datetime) -> Decided:
    """The review record `stored` decides (module docstring, `decide_review`); `switches` are the hub's features. Run in
    the transaction of `insert_record` (a savepoint when the caller holds one) after it; a record of another kind, a
    record of a repository the hub does not coordinate (`COORDINATED`) or a call while `records_decide` is off writes
    nothing."""
    from agent_hub.features import RECORDS_DECIDE  # noqa: PLC0415
    from agent_hub.prflow import jobs as flow  # noqa: PLC0415 - the flow imports the coordinator and the merge queue
    from agent_hub.pulls import records as kept  # noqa: PLC0415

    record = stored.record
    if record.kind != "review" or record.counts is None or not switches.enabled(RECORDS_DECIDE):
        return Decided(False)
    if record.unseen:  # it counts for nothing until the hub keeps its head (`agent_hub.records.unseen`)
        return Decided(False)
    if connection.execute(COORDINATED, (record.repo, record.org)).fetchone() is None:
        return Decided(False)
    clean_review1 = record.run == 1 and record.counts["merge_blocker"] == 0
    with connection.transaction():
        # planned on the facts of the head as they are before the record's review row makes them stale
        planned = (
            flow.plan_record(connection, record.repo, record.number, record.head, switches=switches, now=now)
            if clean_review1
            else None
        )
        if not write_review_row(connection, record, now):
            return Decided(False)
        changed = kept.write_reviews(connection, record.repo, record.number, now)
        if planned is not None:
            flow.record_planned(connection, planned, switches=switches, now=now)
    return Decided(changed, read=True)


def write_review_row(connection: Any, record: Record, now: datetime) -> bool:
    """The row of `hub.core_review` of the review record (`INSERT_REVIEW`); False when it has one already."""
    blockers = (record.counts or {}).get("merge_blocker", 0)
    run, models = int(record.run or 0), set(record.models or ())
    values = {
        "id": _new_id(now),
        "record": record.id,
        "run": run,
        "head": record.head,
        "result": "defects" if blockers else "no_defect",
        "defects": blockers,
        "model": next(iter(models)) if run == 2 and len(models) == 1 else None,
        "at": record.at,
        "now": now,
        "blocks": (blockers > 0) if run == 2 else None,
        "repo": record.repo,
        "number": record.number,
        "org": record.org,
    }
    return connection.execute(INSERT_REVIEW, values).fetchone() is not None


# ----------------------------------------------------------------------------------------------------------- reads


def _owns(connection: Any, statement: LiteralString, key: UUID, org: UUID) -> bool:
    """Whether the row `key` read by `statement` (one primary-key lookup of its organization) is of the organization
    `org`; a read answers nothing else before it reads a range, so a range of another organization is never walked."""
    row = connection.execute(statement, (key,)).fetchone()
    return row is not None and bool(row[0] == org)


def record(connection: Any, org: UUID, record_id: UUID) -> Record | None:
    """The record `record_id` of the organization (primary key)."""
    row = connection.execute(RECORD, (record_id, org)).fetchone()
    return None if row is None else _record(row)


def coordinated(connection: Any, org: UUID, repo: UUID) -> bool:
    """Whether the repository `repo` of the organization is listed and coordinated (`COORDINATED`, primary key): the
    repositories whose records the routes answer, as `PULL_OF` holds for the records of a pull request."""
    return connection.execute(COORDINATED, (repo, org)).fetchone() is not None


def records_of_pull(
    connection: Any,
    org: UUID,
    repo: UUID,
    number: int,
    before: tuple[datetime, UUID] | None = None,
    *,
    outside: bool = False,
    limit: int | None = None,
    head: str | None = None,
) -> Page:
    """A page of the records of a pull request of the organization, newest first; `before` is the `next` of the page
    before. A repository of another organization is an empty page, read by its key alone. `outside`: `repo` is the row
    of a pull request outside the core repositories (`hub.pull_record_pull`, `RECORDS_OF_OUTSIDE`). `limit`: the
    records of the page, `lists.PAGE` without it. `head`: only the records of the other heads (`EARLIER`). `total` of
    the page counts the records of every page (`TOTAL`), at most `lists.RECORDS_TOTAL_MAX` + 1, which says "more than
    `lists.RECORDS_TOTAL_MAX`"."""
    if not _owns(connection, OUTSIDE_ORG if outside else REPO_ORG, repo, org):
        return Page([])
    size = lists.PAGE if limit is None else limit
    params: dict[str, Any] = {"org": org, "repo": repo, "number": number, "limit": size + 1, "head": head}
    first, later, total = _PAGES[outside, head is not None]
    if before is None:
        rows = connection.execute(first, params).fetchall()
    else:
        rows = connection.execute(later, {**params, "at": before[0], "id": before[1]}).fetchall()
    counted = connection.execute(total, {**params, "bound": lists.RECORDS_TOTAL_MAX + 1}).fetchone()
    found = [_record(row) for row in rows[:size]]
    return Page(found, (found[-1].at, found[-1].id) if len(rows) > size else None, int(counted[0]))


def head_records(
    connection: Any, org: UUID, repo: UUID, number: int, head: str, *, outside: bool = False
) -> list[Record]:
    """The review record of each run, the release record of each type and the newest record of every other kind at
    `head` of a pull request of the organization, in the order of `RECORD_KINDS` (Review 1 before Review 2, the types
    of a release in the order of `RELEASE_TYPES`); none for a repository of another organization, read by its key
    alone. A run without a review of the head itself is the one carried over to it, if any (`lists.DECIDING`).
    `outside` as of `records_of_pull` (`HEAD_RECORDS_OUTSIDE`)."""
    if not _owns(connection, OUTSIDE_ORG if outside else REPO_ORG, repo, org):
        return []
    slots = [
        (kind, run, kind_type)
        for kind in lists.STORED_KINDS
        if kind != lists.UNSEEN  # it counts for nothing at any head; once the head is kept its `review` is there
        for run in (lists.REVIEW_RUNS if kind in ("review", lists.CARRIED) else (0,))
        for kind_type in _types(kind)
    ]
    rows = connection.execute(
        HEAD_RECORDS_OUTSIDE if outside else HEAD_RECORDS,
        {
            "kinds": [slot[0] for slot in slots],
            "runs": [slot[1] for slot in slots],
            "types": [slot[2] for slot in slots],
            "org": org,
            "repo": repo,
            "number": number,
            "head": head,
        },
    ).fetchall()
    found = [_record(row) for row in rows]
    own = {item.run for item in found if item.kind == "review" and item.carried is None}
    return sorted((item for item in found if item.carried is None or item.run not in own), key=_head_order)


def _types(kind: str) -> tuple[str, ...]:
    """The types of a kind `head_records` reads one record of each: those of a release, else one slot of any type."""
    return lists.RELEASE_TYPES if kind == "release" else ("",)


def _head_order(item: Record) -> tuple[int, int, int]:
    """The order of `head_records`: by kind, then run, then type of a release."""
    release = 0 if item.release is None else lists.RELEASE_TYPES.index(item.release.type)
    return lists.RECORD_KINDS.index(item.kind), item.run or 0, release


def findings(connection: Any, org: UUID, record_id: UUID) -> list[FindingRow]:
    """The findings of a record of the organization by position, at most `MAX_FINDINGS` (primary key); none for a
    record of another organization, read by its key alone."""
    if not _owns(connection, RECORD_ORG, record_id, org):
        return []
    rows = connection.execute(FINDINGS, (record_id, org, lists.MAX_FINDINGS)).fetchall()
    return [_finding(row) for row in rows]


@dataclass(frozen=True)
class Counts:
    """The counts of the records of a pull request (`hub.core_pull`): merge blockers at the head, to-dos left and open
    to-dos of the contained tasks."""

    open_blockers: int
    todos_left: int
    contained_open_todos: int

    def api(self) -> dict[str, Any]:
        """The counts in an answer of the Agent API (docs/platform/pull-request-records.md, "Shapes")."""
        return {
            "open_blockers": self.open_blockers,
            "todos_left": self.todos_left,
            "contained_open_todos": self.contained_open_todos,
        }


@dataclass(frozen=True)
class PullOf:
    """A pull request the record routes read (`pull_of`): its repository's row, its head and its counts."""

    repo: UUID
    head: str
    counts: Counts


def pull_of(connection: Any, org: UUID, full_name: str, number: int) -> PullOf | None:
    """The pull request `number` of the listed core repository `full_name` (`owner/name` in lower case) of the
    organization with its head and counts (`PULL_OF`), None for an unknown one."""
    row = connection.execute(PULL_OF, (org, full_name, number)).fetchone()
    if row is None:
        return None
    return PullOf(row[0], row[1], Counts(*(int(value) for value in row[2:])))


def pull_extension(connection: Any, org: UUID, full_name: str, number: int, *, head: str) -> dict[str, Any]:
    """The fields `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` adds while `pull_records` is on: `counts`,
    `head_records`, the review record of each run and the newest record of every other kind at `head`, and
    `review_carry`, its comparisons with the reviewed heads (`pull_of`, `head_records`, `review_carries`: three rows by
    key, one statement of at most ten rows and one of at most two). `head` is the head the route's own
    read returned (`head_sha` of its answer), never the head `pull_of` reads again: a push that moves the head between
    the two statements (each reads the rows committed when it starts) would otherwise answer the records of the new
    head beside the old head. The stored decision (`hub.core_pull_decision`) is not served: serving it is the change
    of its own that ADR-1869 names. `not_found` for an unknown pull request, as the route's own read answers it."""
    pull = pull_of(connection, org, full_name, number)
    if pull is None:
        raise HubError("not_found")
    found = head_records(connection, org, pull.repo, number, head)
    # the merge blockers at the answer's head: those of its review records, so a kept count of an older head
    # (the column is written only for a record at the current head) is never served
    blockers = sum((item.counts or {}).get("merge_blocker", 0) for item in found if item.kind == "review")
    counts = replace(pull.counts, open_blockers=blockers)
    return {
        "counts": counts.api(),
        "head_records": [item.api() for item in found],
        "review_carry": review_carries(connection, pull.repo, number, head),
    }


def review_carries(connection: Any, repo: UUID, number: int, head: str) -> list[dict[str, Any]]:
    """The comparisons of `head` with the heads its reviews name, by run (`REVIEW_CARRIES`, at most two rows): `proof`
    when the review was carried over, else the `reason` it lapsed; empty for a head that was reviewed itself or not
    compared yet."""
    rows = connection.execute(REVIEW_CARRIES, (repo, number, head)).fetchall()
    return [
        {
            "run": int(row[0]),
            "reviewed_head": row[1],
            "record_id": str(row[2]),
            "proof": row[3],
            "reason": row[4],
            "at": format_time(row[5]),
        }
        for row in rows
    ]


@dataclass(frozen=True)
class Outside:
    """A pull request outside the core repositories (`outside_of`): its row of `hub.pull_record_pull`."""

    id: UUID
    repo: str
    number: int
    head: str
    task: UUID
    open_blockers: int
    todos_left: int
    created_at: datetime
    updated_at: datetime
    hold: str | None = None
    """Why the hub does not merge it (`held:<reason>`), None without a hold."""
    built_at: datetime | None = None
    wg: UUID | None = None
    """The workgroup in which its checks are started (`agent_hub.cistart.store`): the one whose session created the pull
    request, else the one of the row."""

    def api(self, merged_by: str | None) -> dict[str, Any]:
        """The row in the first page of the records route (docs/platform/pull-request-records.md, "Shapes"), its `hold`
        with who can merge it (`agent_hub.records.outside_merge.merger_of`); None shows no hold."""
        hold = None
        if merged_by is not None and self.hold is not None and self.built_at is not None:
            reason = self.hold.partition(":")[2]
            hold = {"reason": reason, "merged_by": merged_by, "at": format_time(self.built_at)}
        return {
            "hold": hold,
            "repo": self.repo,
            "number": self.number,
            "head_sha": self.head,
            "task_id": str(self.task),
            "wg_id": str(self.wg),
            "counts": {"open_blockers": self.open_blockers, "todos_left": self.todos_left},
            "created_at": format_time(self.created_at),
            "updated_at": format_time(self.updated_at),
        }


def outside_of(connection: Any, org: UUID, full_name: str, number: int) -> Outside | None:
    """The pull request `number` of `full_name` (`owner/name` in lower case) outside the core repositories of the
    organization (`OUTSIDE_PULL`, one row by key), None without its row."""
    row = connection.execute(OUTSIDE_PULL, (org, full_name, number)).fetchone()
    if row is None:
        return None
    return Outside(row[0], row[1], int(row[2]), row[3], row[4], int(row[5]), int(row[6]), *row[7:])


def outside_names(connection: Any, pulls: Sequence[UUID]) -> dict[UUID, str]:
    """`owner/name` of rows of `hub.pull_record_pull` (`OUTSIDE_NAMES`, at most a page of keys)."""
    if not pulls:
        return {}
    return {row[0]: row[1] for row in connection.execute(OUTSIDE_NAMES, (list(pulls),)).fetchall()}


UnseenFacts = tuple[UUID, int, int, int, UUID | None]
"""A review record of a head the hub does not keep yet: its ID, merge blockers, to-dos and hints, and its task."""
ReviewFacts = tuple[int, int, tuple[str, ...]]
"""The facts of a review record: merge blockers, to-dos and the model of each lane."""


def review_recorded(connection: Any, repo: UUID, number: int, head: str, run: int) -> ReviewFacts | None:
    """The review record of `run` at `head` of a pull request (`REVIEW_RECORDED`), None without one."""
    row = connection.execute(REVIEW_RECORDED, (repo, number, head, run)).fetchone()
    return None if row is None else (int(row[0]), int(row[1]), tuple(row[2]))


def unseen_recorded(connection: Any, repo: UUID, number: int, head: str, run: int) -> UnseenFacts | None:
    """The review record of `run` given for `head` before the hub kept it (`UNSEEN_RECORDED`), None without one."""
    return _unseen_facts(connection.execute(UNSEEN_RECORDED, (repo, number, head, run)).fetchone())


def unseen_recorded_outside(connection: Any, pull: UUID, head: str, run: int) -> UnseenFacts | None:
    """`unseen_recorded` of a pull request outside the core repositories, by its row (`UNSEEN_RECORDED_OUTSIDE`)."""
    return _unseen_facts(connection.execute(UNSEEN_RECORDED_OUTSIDE, (pull, head, run)).fetchone())


def _unseen_facts(row: Sequence[Any] | None) -> UnseenFacts | None:
    return None if row is None else (row[0], int(row[1]), int(row[2]), int(row[3]), row[4])


def review_recorded_outside(connection: Any, pull: UUID, head: str, run: int) -> ReviewFacts | None:
    """`review_recorded` of a pull request outside the core repositories, by its row (`REVIEW_RECORDED_OUTSIDE`)."""
    row = connection.execute(REVIEW_RECORDED_OUTSIDE, (pull, head, run)).fetchone()
    return None if row is None else (int(row[0]), int(row[1]), tuple(row[2]))


def todos_of_task(connection: Any, org: UUID, task: UUID, after: int = 0, limit: int = lists.PAGE) -> Page:
    """A page of at most `limit` to-dos of a task of the organization by position, each with the run of its review
    record (`Todo.run`); `after` is the `next` of the page before (a position). A task of another organization is an
    empty page, read by its key alone."""
    if not _owns(connection, TASK_ORG, task, org):
        return Page([])
    rows = connection.execute(TODOS_OF_TASK, (task, org, after, limit + 1)).fetchall()
    found = [_todo(row) for row in rows[:limit]]
    return Page(found, found[-1].position if len(rows) > limit else None)


def todos_total(connection: Any, task: UUID) -> int:
    """The number of to-dos `todos_of_task` lists over all its pages - open, done and dropped ones alike -: the task's
    highest position (`NEXT_POSITION`, one probe of `task_todo_item_position`), not a count over the rows. It is exact:
    every insert takes the next positions from 1 while it holds the task's row, a position is unique in its task, and
    no to-do is ever deleted (the hub's roles hold no DELETE on the table). The caller read the task's right."""
    return int(connection.execute(NEXT_POSITION, (task,)).fetchone()[0])


def todos_of_pull(
    connection: Any, org: UUID, repo: UUID, number: int, before: UUID | None = None, *, outside: bool = False
) -> Page:
    """A page of the to-dos a pull request of the organization left, with their state, newest first; `before` is the
    `next` of the page before (a to-do's ID). A repository of another organization is an empty page, read by its key
    alone. `outside` as of `records_of_pull` (`TODOS_OF_OUTSIDE`)."""
    if not _owns(connection, OUTSIDE_ORG if outside else REPO_ORG, repo, org):
        return Page([])
    params: dict[str, Any] = {"org": org, "repo": repo, "number": number, "limit": lists.PAGE + 1}
    first, later = (TODOS_OF_OUTSIDE, TODOS_OF_OUTSIDE_BEFORE) if outside else (TODOS_OF_PULL, TODOS_OF_PULL_BEFORE)
    if before is None:
        rows = connection.execute(first, params).fetchall()
    else:
        rows = connection.execute(later, {**params, "id": before}).fetchall()
    found = [_todo(row) for row in rows[: lists.PAGE]]
    return Page(found, found[-1].id if len(rows) > lists.PAGE else None)


def todo(connection: Any, org: UUID, todo_id: UUID) -> Todo | None:
    """The to-do `todo_id` of the organization (primary key), None for an unknown one or one of another
    organization."""
    row = connection.execute(TODO, (todo_id, org)).fetchone()
    return None if row is None else _todo(row)


def open_todos(connection: Any, org: UUID, task: UUID) -> int | None:
    """The kept count of open to-dos of the task of the organization (primary key), None for an unknown task or one of
    another organization."""
    row = connection.execute(OPEN_TODOS, (task, org)).fetchone()
    return None if row is None else int(row[0])
