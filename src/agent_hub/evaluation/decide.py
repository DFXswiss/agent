"""The stored decision of every open pull request of a core repository (KONZEPT E-93 points 4 to 6, ADR-1869 part 1).

While the switch `e93_agent_db_authority` is on, every `INTERVAL_SECONDS` the job `evaluation.decide` (`sweep`):

1. reads at most `BATCH` open pull requests of the listed, coordinated core repositories after the pass's position, in
   the order of the partial index `core_pull_open_number` (as `agent_hub.prflow.store.candidates` does); a full batch
   moves the position on, a shorter one reached the end and the next pass starts a new cycle. So every open pull
   request is assessed again in every cycle, without exception and without a selection (point 5), and a change of the
   database is assessed within one cycle;
2. assesses each of them as the merge executor does (`agent_hub.mergepolicy.engine.inputs_of`, `assess` and
   `failing`): one statement by the pull request's key reads the reader's row (`hub.core_pull`, `hub.core_repo`) and
   the kept facts of its head (`hub.core_pull_facts`), which are taken only while they are fresh
   (`agent_hub.automerge.hubfacts.fresh`); missing, stale or failed facts are blockers of the decision and never
   trigger a read (point 4). While the switch `records_decide` is on, Review 1 and Review 2 are those of the pull
   request's review columns, which only review records set then (`agent_hub.automerge.review_columns`), never those
   the kept facts carry from the comments; the rest of the facts stays as built. Nothing here reads GitHub. The
   hub-wide gates of the executor's assessor that refuse every request (`gates`: `assessment_unavailable` without
   `merge_executor`, `merge_criteria` without `merge_criteria_hub` or the hub's kept-constraints check) come first
   among the blockers and turn `merge` and `person` into `blocked`.
   While the switch `finding_classes` is on, an open merge blocker of a review record at the head the statement reads
   (`engine.HEAD_BLOCKERS`, counted in the same statement, the executor's own count) is the blocker `merge_blockers`,
   as the executor's assessor asks it, and a head without a review record is an unknown count, which blocks as well
   (ADR-2294). While the switch `records_decide` is on, the same statement also reads the organization's merge freeze
   by its key (`hub.merge_freeze`; no row is no freeze): a frozen organization is the gate `frozen`, the first blocker
   before the hub-wide gates, and turns `merge` and `person` into `blocked` as they do (ADR-2363); and the revision of
   the repository's row (`r.decision_revision`), which orders the write. Each state of the
   two switches has its one statement (`row_statement`); with both off it is exactly the one from before both, and so
   is the decision. Every decision goes through `decided` (its verdict through `decide_switched`), the one function
   that reads the switches for it: the source of the review facts and the freeze is the switch `records_decide`'s, what
   blocks a merge the switch `finding_classes`'s.
   So the decision covers Review 1 and Review 2 of the newest head, the open merge blockers, the checks, the
   mergeability and, with `records_decide`, the freeze; open to-dos are no condition. What it does not cover: the
   conditions of one merge request - its origin (a person's request, a merge order, the hub's own paths), the
   workgroup's own kept constraints (ADR-1316 D-7, `engine.HubAssessor.criteria`) and the grant, scope and pin checks
   of the executor. So `merge` means "the pull request's own rules pass and no hub-wide gate is closed", never "a
   request would be merged"; the one consumer, the merge executor, adds these checks itself (ADR-1869 sections 3 and
   4, ADR-2363);
3. writes the decision by the key into `hub.core_pull_decision` (migration `20261222132748_e93_pull_decision`): the
   head, the head the facts named, the verdict, every failing rule (point 6, not only the first), the policy version
   the executor pins (`engine.VERSION`), the times it read and the outcome of every rule (`rules`, codes only,
   `agent_hub.mergepolicy.tree.stored`; the page of the pull request shows them as the tree of the merge conditions)
   with the admin's release where Review 2 follows by one, read in the same statement (`_RELEASE`), and
   with the condition that holds the head (`tree.HOLD`, `_hold`: no page and no command calls a pull request merge ready
   while the decision holds it: the job `evaluation.hold`, which each told change begins, stores it for them,
   `agent_hub.evaluation.hold`),
   and the head it found ready (`ready_sha`, `Decision.ready`), which stays while the next decisions of the head only
   wait for GitHub's state (`READY_KEPT`; read by the status of a resting task, `agent_hub.attention.pulls`). Beside
   them, for the page alone, stands the view of the merge conditions (`view_of`, KONZEPT E-101): the outcomes on the
   newest kept facts of the head in the form the page shows them, the checks the passed rule of all checks excused
   (`_EXCUSED`), the approvals, whether the hub reads these facts again, and their time, and, while the switch
   `records_decide` is on, the entries of Review 1, Review 2 and the reviews of a release by the review columns with the
   time they were read (`tree.reviewed`). It changes nothing of the decision, and an error while it is built costs only
   the view (`page_view`). So no request works any of it out, and the view turns to "read again" with the ageing step
   (below) or with a decision that finds the facts too old, whichever comes first.
   A verdict `merge` that does not name exactly the head or names a blocker is contradictory: it is stored as `unknown`
   with `decision_contradictory` first (fail closed).
   While the switch `records_decide` is off, the write has no guard (`_WRITE`) and the decision is always
   stored. While it is on - the only state in which the merge executor writes decisions too - the write, also the first
   one, stores the decision only while the head, `p.changed_at`, `f.built_at`, the freeze's revision (`z.revision`,
   which every change of the freeze moves forward) and the repository's revision (`r.decision_revision`, which every
   change of the reader's state, errors, default branch, name, organization or scope moves forward) it read are still
   current and not older than those of the stored decision, and of the same inputs only at a time not before the
   stored one's (`_WRITE_GUARDED`), so under concurrent writes a computation of older inputs, also of an older freeze
   or repository state, never replaces a newer one's and is answered `superseded`, and neither the freeze route nor
   the reader waits for it. A write with the switch off (`_WRITE`) leaves `freeze_revision` and `repo_revision` of the
   row as they are, so they do not describe such a decision;
4. ends, in one statement, at most `ENDED_BATCH` decisions whose pull request is no longer open or whose repository is
   no longer listed or coordinated (`verdict` `ended`, through the partial index `core_pull_decision_live`), and marks
   by its key each of their views that still says its facts are current as being read again (`end`): a pull request
   opened again at the same head then never shows old outcomes as current.

**The ageing step** (`age`) begins every pass, before any decision, over all live decisions and not only the batch: it
finds each stored view that still says its facts are current although they can no longer decide (`_STALE`, the
conditions of `hubfacts.current` in SQL: older than `hubfacts.MAX_AGE_S`, a newer change of the pull request or its
checks, another head, a failed build, a repository that is throttled or cannot be read) and stores it as being read
again with the transformation `end` uses (`_marked`, `tree.refreshed`). A view that is marked already is not found, so
the step repeats without an effect. It changes the view alone: neither the verdict nor the blockers nor their history,
and nothing that merges reads the view. A pull request whose view aged while the hub had built newer facts already is
decided in the same pass, so its page does not wait for its turn, and so is, in a pass of the batch or after `outdated`,
one whose marked view rests on facts that can decide again because its repository can be read again (`_readable`): a
view of these very facts is stored unmarked at once, a batch in one statement, and the decision follows. What
depends on the content of the facts and not on a time or a state (`hubfacts.evidenced`, `checks.ROWS`,
`review_columns.comment_decided`) changes only with a deployment and stays with the next decision.

**Every event names its pull request** (KONZEPT E-105). After its commit, whoever stored what the view would say
differently calls `again`: a build of the facts that was kept, renewed or failed (`agent_hub.automerge.hubfacts`), a
change of the pull request or its checks, its end and its reopening (`agent_hub.pulls.told.announce`) and a review
record (`agent_hub.pulls.signals.on_recorded`), and the level by which Review 2 follows its merge or a release
(`agent_hub.automerge.mergestore`). The next pass begins at once and decides these first; a running one does so before
its next pull request (`_Pass.events`). For a pull request that is not open any more nothing is decided: the
pass writes the entries of its reviews alone into the view it kept (`review_after_end`) and ends its decision (`end`).
The names are kept in memory only, at most `ASKED_MAX`. None is ever dropped: where more come, the next pass begins at
once and goes through every pull request a name can stand for (`_Pass.everything`), the open ones and the ended ones
with a kept view, in pages of `BATCH`, with what is named meanwhile before the next one. One that is opened later is
named itself and decided then, so the walk leaves its turn out. An event that changes for many pull requests whether
their facts decide names none and calls `outdated`.

**When a pass begins** (`run`): the batch and the end of the ended decisions run once per `INTERVAL_SECONDS`, whatever
woke the job. Between them a pass runs the ageing step and what `again` named alone: at once after `again`, when the
next stored view reaches `hubfacts.MAX_AGE_S` (`_expires_in`, handed to the job's loop with `jobs.next_pass`, so there
is no second timer), and after `outdated`, which begins at most one per `SPACING_SECONDS`. A pass `again` begins sooner
after the last look of the ageing step leaves that step out, unless a view is due or `outdated` was called as well: then
it looks at every view at once, so events that do both cost such a look with each pass they begin. Facts that age by
time have no event but that time.

**The job knows when each stored view reaches its age** (`_AGES`): it reads the times of all of them in one statement
(`_read_ages`), at its start before its first look and after a pass, and whoever stores a view says its time after the
commit (`stored`, `_keep_age`): the job's own decisions and restored views, the merge executor (`engine.HubAssessor`)
and the status of a resting task (`agent_hub.openpulls.jobs`). In memory: the two others run in a hub process and so
beside a job of their own, and the mirror process (`agent_hub.mirror`) stores no decision. A database has one hub
process (`docs/platform/runbooks/hub-operation.md` section 1), and one that starts knows nothing and reads first. Only
while a release replaces it two hubs run side by side: what one of them stores the other learns with its next read or
look, within `INTERVAL_SECONDS`. No look ends that knowledge: it takes out only the times that had passed when it began,
and only once it succeeded.

**The bound from that time to the mark.** Each step of the job - a look, the step back (`_readable`), a decision, the
read of the batch, the end of the ended ones, the read of the times - can begin right before a view ages, and nothing
interrupts it. What runs next - a look, what events named, a step, the read of the times, a further sweep or the
hand-over of the worker - one function decides from one snapshot of the times, the names and the clock (`_next`), taken
in one hold of the lock together with what the answer uses up (`_take`), so nothing said meanwhile is lost. Before each
step the job looks when a time has passed, and at the end of a pass it does not hand its worker back while a view is
due. So only a view that ages while nothing of the job runs waits for the runner to admit the pass
(`agent_hub.jobs.runner`), and never for a step as well. Two looks for views that aged begin at least `EXPIRY_SECONDS`
apart in a pass and `SPACING_SECONDS` apart across a wait. Two events bring one sooner: one that begins a pass while a
view is due, and `outdated` during a look of a pass that began `SPACING_SECONDS` ago, after which every view is looked
at once more without a pause. So the time is at most

    the greater of `EXPIRY_SECONDS` + the longest step and `SPACING_SECONDS` + the admission, + the look that marks it

which is 0.05 + 0.45 + 0.45 = 0.95 s while a step and a look take at most 0.45 s each and the admission at most 0.25 s
(`test_no_order_of_events_marks_a_view_a_second_late` holds every order of them to it). The order is what the code
enforces; nothing ends a step, a look or an admission that takes longer. `test_decide_timing.py` measures looks at
volume - one that marks close to 2,000 views at once takes longer - and the job itself measures in operation: each look
takes the time from the first known age it answers to its end, the admission with it, and logs more than `LATE_SECONDS`
(`_Pass._late`).

**No step waits for more than one look.** Views can age during every look, without end. One look goes ahead of a step
alone; when views aged during it, the next one runs beside the step, on a thread and a connection of its own
(`_beside`). The step is then no longer than the greater of the two, so the bound above stays, and what an event named
is decided however many views age. Such a name is asked for again after the look that goes ahead alone, so it waits for
the step or look that runs and one look more; behind other names for these and the one step they went ahead of. After
`outdated`, and when it comes during the ageing step of the batch, it waits for the look at every view, the step back
and, when a view aged meanwhile or the last look began `LOOK_SECONDS` ago, a second look.
Besides, a running pass looks every `LOOK_SECONDS` before a decision, whatever it knows.

**No stream of finds keeps a pass from its walks.** The looks can find pull requests to decide without end. The tail of
a sweep decides them one after the other and ends after the one during which the batch became due or more were named
than are kept. The next sweep follows on the same worker: it decides the names and what its own look finds, then it
walks. What is left and what the looks find meanwhile goes before the turns of the walk, one before each and, over every
pull request, one before each read of a page, whose pull requests may all have no turn. So besides what events name the
walk takes twice as many decisions at most and one for each page, and the tail after it decides the rest.

**After a failure** the bound does not hold, but nothing waits for the cycle: while the last look failed, the next one
is owed whatever is known, `SPACING_SECONDS` after the failed one began and then twice as long each time, at most
`RETRY_SECONDS` (`_retry`). The first read of the times is repeated in the same way. Whatever wakes the job, neither
runs before its time (`_Snapshot.held`, `_Snapshot.read_at`), so a database that fails is not asked with every event;
only the batch looks all the same, once per `INTERVAL_SECONDS`. Another statement that fails is a step like any other:
the pass goes on with the look while a view is due, keeps the bound, tells the pages what it stored and raises the error
at its end (`run`). What the looks found and the pass did not decide before the error counts as named from then on
(`_take`), also what a look marked before one of its own statements failed (`Unfinished`). A page of the walk over every
pull request that fails does not hold up the other statement's: the next pass goes on with that page, after `_retry`
like a look, whatever wakes it. A decision of that walk that did not write all it had to leaves it owed in the same way:
it goes there again and ends only when each one it listed had such a decision since it began, or an event named it after
its turn (`_Walk`).

The cycle is the safety net for a lost wake or a restart alone, within `INTERVAL_SECONDS`; what it finds changed in a
view that called its facts current is logged.

**The pages are told** by the live frame `pulls` of the organization (`agent_hub.pulls.frames`), after the commit and
only when what they show changed: a decision that differs from the stored one (`_said`, `Decision.tell`, also the one of
the merge executor), a view the ageing step marked or restored, an ended decision and the reviews of an ended pull
request. A decision that says the same again sends nothing. While a pass decides many, one frame names the changes of
many pull requests. One bound holds in every order: a stored change is told at the latest when the one step ends, with
the look beside it, that runs `TELL_SECONDS` after the last frame, or after the begin of the pass without one, and with
the end of the pass, also after an error; one stored later than that is told at the end of its own step. No look, step
or pause begins while a frame is due (`_Pass._tell_due`).

Every statement stays within the maximum on each call (ADR-1191, `tests/platform/hub/evaluation/test_decide_timing.py`).
Most are a point read or write by a key, or bounded by `LIMIT` on an index, in a transaction of their own pull request.
These are not:
- `_KEPT_VIEW` reads by the key without a `LIMIT`: one row always;
- `_EXCUSED` reads by the unique key of `hub.core_check` every check of two commits that did not succeed, without a
  `LIMIT`, since a cut would show an excused check as open;
- `_AGED`, `_READABLE` and `_NEXT_BUILT` walk the live decisions on the partial index `core_pull_decision_live`: the
  first two return at most `AGED_BATCH`, `_NEXT_BUILT` one row with a time per build, and all grow with the number of
  live decisions.

While the switches `records_decide` and `e93_agent_db_authority` are on, the merge executor
reads the decision instead of assessing on its own: right before its write it decides the request's pull request
through `decided` in its own transaction, stores that decision as the pass does and passes on it (ADR-2363,
`engine.HubAssessor`); otherwise the executor assesses every request itself right before its write (ADR-1688), and the
other consumers move onto the Agent DB with the work packages of ADR-2032 (ADR-1869 section 4). Off, the job reads and
writes nothing.
"""

from __future__ import annotations

import contextvars
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import Enum
from functools import partial
from itertools import dropwhile
from typing import Any, cast
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.automerge import check_details, holds, hubfacts, mergereleases, review_columns
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.features import (
    E93_AGENT_DB_AUTHORITY,
    FINDING_CLASSES,
    MERGE_CRITERIA_HUB,
    MERGE_EXECUTOR,
    RECORDS_DECIDE,
    Switches,
)
from agent_hub.jobs import next_pass, wake
from agent_hub.mergepolicy import contract, engine, tree
from agent_hub.mergepolicy.assess import assess, branch_rules
from agent_hub.merging import policy
from agent_hub.merging.policy import Generation, Pinned
from agent_hub.pulls import frames
from agent_hub.pulls.review_source import HOLD_JOB

LOG = logging.getLogger("agent_hub.evaluation")

JOB = "evaluation.decide"
"""The job of the pass (`agent_hub.evaluation.jobs`), wakeable: `again` begins its next pass at once."""
INTERVAL_SECONDS = 60.0
BATCH = 100
"""The most open pull requests one pass assesses (step 1)."""
ENDED_BATCH = 100
"""The most decisions one pass ends (step 4)."""
AGED_BATCH = 100
"""The most views one statement of the ageing step finds and marks (`age`); the step repeats it until none is left."""
SPACING_SECONDS = 0.25
"""The least time between two passes `outdated` begins, and from the last look at every view to the pass an ageing view
begins (`run`): short enough that the decisions after it still reach the pages within a second (KONZEPT E-105), long
enough that a stream of either alone costs four looks a second at the live decisions at most. A pass that `again` begins
after `outdated` does not wait for it."""
RETRY_SECONDS = 5.0
"""The longest wait before a failed look, or the failed first read of the ages, is repeated (`_retry`)."""
LATE_SECONDS = 1.0
"""A mark later than this after the age of its view is logged (`_Pass._late`, KONZEPT E-105)."""
LOOK_SECONDS = 0.5
"""The longest a running pass decides on without a look at the views that reached their age meanwhile (`_next`),
whatever it knows of their times."""
EXPIRY_SECONDS = 0.05
"""The least time from the begin of a look to the next one in a running pass when a view reached its age meanwhile
(`_next`): so many views that age one after the other bring no look each between short decisions. What `outdated` brings
does not wait for it (`_Snapshot.walks`)."""
TELL_SECONDS = 0.25
"""The longest a pass keeps a stored change from its pages while it decides on, besides the step that runs then
(`_Pass._tell_due`): one frame then names the changes of many pull requests of an organization, and a frame per pull
request never floods its pages. It counts from the last frame that was sent, or from the begin of the pass."""
ASKED_MAX = 4096
"""The most pull requests `again` keeps for the next pass (`tests/platform/fixed_limits.json`): a process without the
job's loop never takes them. One more stands for all of them (`_EVERY`), so none is lost."""
FIRST = (UUID(int=0), 0)
"""The position before every pull request."""
ORIGIN = "evaluation"
"""The origin the assessment is given: no merge order, no person's request (`engine.inputs_of`)."""
ENDED = "ended"
AGED = "aged"
"""The count of the views a pass stored as being read again (`sweep`), beside the outcomes of its decisions."""
SUPERSEDED = "superseded"
"""The outcome of a computation whose write stored nothing: its inputs moved on, or a decision of newer inputs is stored
(`_WRITE_GUARDED` while the switch `records_decide` is on, `decide_switched`)."""
VERDICTS = frozenset((*contract.VERDICTS, ENDED))
CONTRADICTORY = "decision_contradictory"
FAILED = "assessment_failed"
UNASSESSED = "assessment_unavailable"
"""The reason of the fail-closed assessor `agent_hub.merging.policy.Unassessed`, in place while `merge_executor` is
off (`gates`)."""
FROZEN = policy.FROZEN
"""The gate of an organization whose merges are frozen (`agent_hub.merging.freeze`), the executor's own word for it
(`agent_hub.merging.executor.REQUEUED`); read only while the switch `records_decide` is on (`decision_of`)."""
GATES = frozenset((FROZEN, UNASSESSED, engine.CRITERIA))
"""The codes that come before the pull request's own rules among the blockers (`gates`, `FROZEN`)."""
MAX_BLOCKERS = 64
"""The most blockers a decision keeps (the table's CHECK)."""
_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

_OPEN = (
    "SELECT p.repo_id, p.number FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " WHERE p.state = 'open' AND r.unlisted_at IS NULL AND r.coordinated AND r.full_name IS NOT NULL"
    " AND (p.repo_id, p.number) > (%s, %s)"
    " ORDER BY p.repo_id, p.number LIMIT %s"
)
"""Step 1: the next open pull requests after the position, on `core_pull_open_number`."""
_COLUMNS = (
    "SELECT r.default_branch, p.head, p.head_sha, f.head_sha, "
    + holds.FACTS
    + ", f.checks_read, f.failure, f.built_at,"
    " f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure, r.id, p.number,"
    " r.org_id, r.full_name, p.base, p.state, (r.unlisted_at IS NULL AND r.coordinated)"
)
_FROM = (
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s"
)
_RELEASE = ", " + mergereleases.STANDING
"""The admin's release that stands as the decision reads whether Review 2 follows (`mergerules.FACT` in `holds.FACTS`):
the last column of every statement of step 2, of the same snapshot, so the outcomes are kept with the release they were
taken with (`tree.stored`; KONZEPT E-101)."""
_ROW = _COLUMNS + _RELEASE + _FROM
"""Step 2: the pull request, its repository and the kept facts of its head, by the pull request's key; the first 15
columns are those of `engine._ROW` after its origin, the last one is `_RELEASE`. The statement while the switches
`records_decide` and `finding_classes` are off."""
_FREEZE = ", z.frozen, COALESCE(z.revision, 0)"
"""The organization's freeze (`frozen_at`) and its revision (`revision_at`, 0 without a freeze row; ADR-2363)."""
_REPO_REVISION = ", r.decision_revision"
"""The revision of the repository's row the decision reads (`repo_revision_at`, migration
`20261223230115_core_repo_decision_revision`): the database moves it forward with every change of a column of
`hub.core_repo` that the decision reads - the reader's state and errors, the default branch, the name, the organization
and the scope -, none of which moves `p.changed_at` or `f.built_at` (#2383)."""
_FROM_FROZEN = _FROM.replace(" WHERE ", " LEFT JOIN hub.merge_freeze z ON z.org_id = r.org_id WHERE ", 1)
"""`_FROM` with the organization's merge freeze, a read by its key (`hub.merge_freeze`, primary key `org_id`)."""
_ROW_RECORDED = _COLUMNS + ", " + review_columns.COLUMNS + _FREEZE + _REPO_REVISION + _RELEASE + _FROM_FROZEN
"""`_ROW` with the review columns of the pull request from position `REVIEWS` on (`review_columns.COLUMNS`), the
organization's freeze and its revision (`frozen_at`, `revision_at`) and the repository's revision
(`repo_revision_at`) before its last column, read only while the switch `records_decide` is on and `finding_classes`
off."""
_ROW_BLOCKERS = _COLUMNS + ", " + engine.HEAD_BLOCKERS + _RELEASE + _FROM
"""`_ROW` with the merge blockers of the review records at the pull request's head (`engine.HEAD_BLOCKERS`, the
executor's own count) at `OPEN_BLOCKERS`, read only while the switch `finding_classes` is on and `records_decide` off
(ADR-2294)."""
_ROW_RECORDED_BLOCKERS = (
    _COLUMNS
    + ", "
    + engine.HEAD_BLOCKERS
    + ", "
    + review_columns.COLUMNS
    + _FREEZE
    + _REPO_REVISION
    + _RELEASE
    + _FROM_FROZEN
)
"""`_ROW` with the merge blockers of the head, then the review columns, the organization's freeze and its revision and
the repository's revision, read only while both switches are on."""
OPEN_BLOCKERS = 20
"""The index of the merge blockers of the head (`engine.HEAD_BLOCKERS`) in the statements of the switch
`finding_classes`; NULL (no review record of the head) is unknown, which holds the merge."""
REVIEWS = 20
"""The position of the review columns while `finding_classes` is off; one further on while it is on (`reviews_at`)."""


def row_statement(*, classes: bool, records: bool) -> str:
    """Step 2's one statement for the two switches (`classes`: `finding_classes`, `records`: `records_decide`): both
    off, exactly the one from before both."""
    if records:
        return _ROW_RECORDED_BLOCKERS if classes else _ROW_RECORDED
    return _ROW_BLOCKERS if classes else _ROW


def reviews_at(classes: bool) -> int:
    """The position of the first review column in the statement of the switches (`row_statement`)."""
    return REVIEWS + 1 if classes else REVIEWS


def frozen_at(classes: bool) -> int:
    """The position of `z.frozen` in the statements of the switch `records_decide`, after the review columns
    (`row_statement`)."""
    return reviews_at(classes) + review_columns.COUNT


def revision_at(classes: bool) -> int:
    """The position of the freeze's revision in the statements of the switch `records_decide`, right after `z.frozen`
    (`row_statement`)."""
    return frozen_at(classes) + 1


def repo_revision_at(classes: bool) -> int:
    """The position of the repository's revision (`_REPO_REVISION`) in the statements of the switch `records_decide`,
    right after the freeze's revision and before the release (`row_statement`)."""
    return revision_at(classes) + 1


_AWAITED = "{" + ",".join(sorted(contract.BY_A_PERSON | contract.OPEN_CODES)) + "}"
READY_KEPT = (
    "ready_sha = COALESCE(EXCLUDED.ready_sha, CASE WHEN hub.core_pull_decision.ready_sha = EXCLUDED.head_sha"
    f" AND EXCLUDED.blockers <@ '{_AWAITED}'::text[] THEN EXCLUDED.head_sha END)"
)
"""The head the hub last found ready (`Decision.ready`) as the replacement of a decision keeps it: the new decision's
own, else the stored one while the same head only waits for GitHub's state (`contract.OPEN_CODES`)."""
SHOWN_KEPT = "shown_rules = EXCLUDED.shown_rules, shown_facts_built_at = EXCLUDED.shown_facts_built_at"
"""The view of the page (`view_of`) as the replacement of a decision stores it: always the new one, which already took
over what the stored one of the same head still says."""
_KEPT_VIEW = (
    "SELECT CASE WHEN f.built_at IS NOT DISTINCT FROM %(built)s::timestamptz THEN f.base_ref END, d.shown_rules,"
    " d.shown_facts_built_at, d.verdict, d.head_sha, d.blockers, d.rule_version, d.source_changed_at, d.rules"
    " FROM (SELECT %(repo)s::uuid AS repo_id, %(number)s::integer AS number) k"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = k.repo_id AND f.number = k.number"
    " LEFT JOIN hub.core_pull_decision d ON d.repo_id = k.repo_id AND d.number = k.number"
)
"""The base the kept facts the decision read (`built`) were built for, the stored view with the time of its facts, and
what else the pages show of the stored decision (`_said`), by the pull request's key; read for every decision: the base
decides whether its facts are shown (`view_of`), the rest whether its write changes a page (`Decision.tell`)."""
_KEPT_COLUMNS = 9
_EXCUSED = (
    "SELECT c.kind, c.name, c.workflow, c.status, c.conclusion, c.github_id, c.read_at FROM hub.core_check c"
    " WHERE c.repo_id = %(repo)s AND c.head_sha = ANY(ARRAY[%(head)s::text, (SELECT f.merge_sha"
    " FROM hub.core_pull_facts f WHERE f.repo_id = %(repo)s AND f.number = %(number)s AND f.head_sha = %(head)s"
    " AND f.built_at = %(built)s::timestamptz)])"
    " AND c.kind IN ('check_run', 'status') AND c.conclusion IS DISTINCT FROM 'success'"
    " AND (c.read_at <= %(built)s::timestamptz OR (%(fresh)s AND c.head_sha = %(head)s AND EXISTS (SELECT 1"
    " FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
    " AND p.changed_at IS NOT DISTINCT FROM %(changed)s::timestamptz)))"
    " ORDER BY c.github_id"
)
"""The checks of the head and of GitHub's merge commit that did not succeed and that the facts of the view already read,
by the unique key of `hub.core_check` (`repo_id`, `head_sha`, ...); read only when the rule of all checks passed on
these facts (`tree.excused`). A row not newer than the facts is one of them; with fresh facts so is every one of the
head while `p.changed_at`, which each change of a check of the head moves, is the one the decision read. All of them, as
the page reads all checks of these two commits (`agent_hub.merging.conditions.CHECKS`): a cut would show an excused
check as open."""
_WRITE = (
    "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers,"
    " rule_version, assessed_at, facts_built_at, source_changed_at, rules, ready_sha, shown_rules,"
    " shown_facts_built_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
    " ON CONFLICT (repo_id, number) DO UPDATE SET org_id = EXCLUDED.org_id, head_sha = EXCLUDED.head_sha,"
    " assessed_sha = EXCLUDED.assessed_sha, verdict = EXCLUDED.verdict, blockers = EXCLUDED.blockers,"
    " rule_version = EXCLUDED.rule_version, assessed_at = EXCLUDED.assessed_at,"
    " facts_built_at = EXCLUDED.facts_built_at, source_changed_at = EXCLUDED.source_changed_at,"
    " rules = EXCLUDED.rules, " + READY_KEPT + ", " + SHOWN_KEPT
)
"""Step 3: the decision, by the pull request's key, while the switch `records_decide` is off: the write without guards,
which always stores the decision (`decided`)."""
_STORED_ORDER = (
    "(COALESCE(EXCLUDED.source_changed_at, '-infinity'), COALESCE(EXCLUDED.facts_built_at, '-infinity'),"
    " COALESCE(EXCLUDED.freeze_revision, -1), COALESCE(EXCLUDED.repo_revision, -1), EXCLUDED.assessed_at)"
    " >= (COALESCE(hub.core_pull_decision.source_changed_at, '-infinity'),"
    " COALESCE(hub.core_pull_decision.facts_built_at, '-infinity'),"
    " COALESCE(hub.core_pull_decision.freeze_revision, -1),"
    " COALESCE(hub.core_pull_decision.repo_revision, -1), hub.core_pull_decision.assessed_at)"
)
"""The time of the computation as the last key of the stored decision's order (`_WRITE_GUARDED`): of two computations
of the same inputs, the later one's decision stays; a stored NULL is no bound."""
_WRITE_GUARDED = (
    "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers,"
    " rule_version, assessed_at, facts_built_at, source_changed_at, freeze_revision, repo_revision, rules,"
    " ready_sha, shown_rules, shown_facts_built_at)"
    " SELECT v.repo_id, v.number, v.org_id, v.head_sha, v.assessed_sha, v.verdict, v.blockers, v.rule_version,"
    " v.assessed_at, v.facts_built_at, v.source_changed_at, v.freeze_revision, v.repo_revision, v.rules, v.ready_sha,"
    " v.shown_rules, v.shown_facts_built_at"
    " FROM (VALUES (%s::uuid, %s::integer, %s::uuid, %s::text, %s::text, %s::text, %s::text[], %s::text,"
    " %s::timestamptz, %s::timestamptz, %s::timestamptz, %s::bigint, %s::bigint, %s::jsonb, %s::text, %s::jsonb,"
    " %s::timestamptz)) AS v (repo_id,"
    " number, org_id, head_sha, assessed_sha, verdict, blockers, rule_version, assessed_at, facts_built_at,"
    " source_changed_at, freeze_revision, repo_revision, rules, ready_sha, shown_rules, shown_facts_built_at)"
    " JOIN hub.core_pull p ON p.repo_id = v.repo_id AND p.number = v.number AND p.head_sha = v.head_sha"
    " AND p.changed_at IS NOT DISTINCT FROM v.source_changed_at"
    " JOIN hub.core_repo r ON r.id = p.repo_id AND r.decision_revision = v.repo_revision"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " LEFT JOIN hub.merge_freeze z ON z.org_id = v.org_id"
    " WHERE f.built_at IS NOT DISTINCT FROM v.facts_built_at AND COALESCE(z.revision, 0) = v.freeze_revision"
    " ON CONFLICT (repo_id, number) DO UPDATE SET org_id = EXCLUDED.org_id, head_sha = EXCLUDED.head_sha,"
    " assessed_sha = EXCLUDED.assessed_sha, verdict = EXCLUDED.verdict, blockers = EXCLUDED.blockers,"
    " rule_version = EXCLUDED.rule_version, assessed_at = EXCLUDED.assessed_at,"
    " facts_built_at = EXCLUDED.facts_built_at, source_changed_at = EXCLUDED.source_changed_at,"
    " freeze_revision = EXCLUDED.freeze_revision, repo_revision = EXCLUDED.repo_revision, rules = EXCLUDED.rules,"
    " " + READY_KEPT + ", " + SHOWN_KEPT + " WHERE (hub.core_pull_decision.source_changed_at IS NULL"
    " OR EXCLUDED.source_changed_at >= hub.core_pull_decision.source_changed_at)"
    " AND (hub.core_pull_decision.facts_built_at IS NULL"
    " OR EXCLUDED.facts_built_at >= hub.core_pull_decision.facts_built_at)"
    " AND (hub.core_pull_decision.freeze_revision IS NULL"
    " OR EXCLUDED.freeze_revision >= hub.core_pull_decision.freeze_revision)"
    " AND (hub.core_pull_decision.repo_revision IS NULL"
    " OR EXCLUDED.repo_revision >= hub.core_pull_decision.repo_revision)"
    " AND " + _STORED_ORDER
)
"""Step 3: the decision, by the pull request's key, while the switch `records_decide` is on (the merge executor writes
decisions too then), in one statement with two guards (ADR-2363, #2383).

- The inputs: the row to write comes from a join of its values with the pull request, its repository, its kept facts
  and the organization's freeze by their keys, so it exists only while the inputs the decision was computed from are
  still the current ones - the pull request's head (`p.head_sha`), the reader's time of its newest change
  (`p.changed_at`, which every write of the reader, a check, a review comment and a review record moves forward, never
  back), the repository's revision (`r.decision_revision`, which every change of a column of the repository the
  decision reads moves forward, migration `20261223230115_core_repo_decision_revision`: the reader's state, a read
  error or a failed read, the default branch, the name, the organization, the listing and the coordination), the time
  its kept facts were built (`f.built_at`) and the freeze's revision (`z.revision`, 0 without a row, which every change
  of the freeze moves forward, migration `20261223215905_merge_freeze_revision`). This guards the first decision of a
  pull request as well: a stale one inserts nothing.
- The stored decision's own inputs: an existing row is replaced only while the times and the two revisions the new
  decision read are not older than those the stored one read (`source_changed_at`, `facts_built_at`,
  `freeze_revision`, `repo_revision`; a stored NULL is no bound, a NULL against a stored time is older), and, when all
  of them are the same, only by a computation not older than the stored one (`assessed_at`, `_STORED_ORDER`: the
  assessment reads its own time, for example the age of the facts). The conflicting row is read at its newest
  version, also after waiting on the lock of a concurrent writer under READ COMMITTED, whose snapshot the join of the
  inputs cannot see; a repetition of the same inputs at the same or a later time still writes (`>=`).

So a computation of older inputs, also of an older freeze or repository state, never replaces the decision of a newer
one, in whichever order and however concurrently they write: the older one writes nothing (`rowcount` 0) and the newer
one stays. Nothing waits for a decision but another decision of the same pull request: the freeze route and the reader
only move the revision of their own row. The parameters are the first eleven values of `_WRITE`, the freeze revision
(`revision_at`) and the repository's revision (`repo_revision_at`) the decision read, the outcomes of its rules, the
head it found ready (`Decision.ready`) and the view of the page with the time of its facts (`view_of`), in the order of
the columns, each selected by its name."""
_END = (
    "UPDATE hub.core_pull_decision SET verdict = 'ended', assessed_sha = NULL, blockers = '{}', assessed_at = %s,"
    " ready_sha = NULL WHERE (repo_id, number) IN (SELECT d.repo_id, d.number FROM hub.core_pull_decision d"
    " JOIN hub.core_pull p ON p.repo_id = d.repo_id AND p.number = d.number JOIN hub.core_repo r ON r.id = d.repo_id"
    " WHERE d.verdict <> 'ended' AND (p.state <> 'open' OR r.unlisted_at IS NOT NULL OR NOT r.coordinated)"
    " ORDER BY d.repo_id, d.number LIMIT %s)"
    " RETURNING repo_id, number, CASE WHEN shown_rules -> 'refreshing' = 'false'::jsonb"
    " AND shown_facts_built_at IS NOT NULL THEN shown_rules END, org_id"
)
"""Step 4: the decisions whose pull request ended, on `core_pull_decision_live`; it returns each with its view while
that one still says that its facts are current (`end`), and its organization."""
_MARK = "UPDATE hub.core_pull_decision SET shown_rules = %s WHERE repo_id = %s AND number = %s"
"""The view of one ended decision, by its key (`end`, `review_after_end`)."""
_STALE = (
    "d.shown_facts_built_at < %(oldest)s OR f.head_sha IS DISTINCT FROM p.head_sha OR f.facts IS NULL"
    " OR f.failure IS NOT NULL OR r.reader IN ('throttled', 'not_configured') OR r.read_error IS NOT NULL"
    " OR (r.read_failure IS NOT NULL AND r.read_failure <> 'rate_limited')"
    " OR CASE WHEN f.built_at = d.shown_facts_built_at THEN p.changed_at > f.source_read_at"
    " ELSE p.changed_at IS DISTINCT FROM d.source_changed_at END"
)
"""Whether the facts behind a stored view can no longer decide, as `hubfacts.current` says it of a decision's
(`tests/platform/hub/evaluation/test_decide_db.py` holds the two equal). When the kept facts are a newer build than the
view's, the time at which the view's own were read is gone; the pull request then changed since when its `changed_at` is
no longer the one the decision read."""
_UNMARKED = "d.shown_rules -> 'refreshing' = 'false'::jsonb"
_LIVE = "d.verdict <> 'ended' AND d.shown_facts_built_at IS NOT NULL"
_AGED = (
    "SELECT d.repo_id, d.number, d.assessed_at, d.shown_rules,"
    " f.failure IS NULL AND f.head_sha = p.head_sha AND f.built_at > d.shown_facts_built_at, d.org_id"
    " FROM hub.core_pull_decision d JOIN hub.core_pull p ON p.repo_id = d.repo_id AND p.number = d.number"
    " JOIN hub.core_repo r ON r.id = d.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = d.repo_id AND f.number = d.number"
    f" WHERE {_LIVE} AND (d.repo_id, d.number) > (%(repo)s, %(number)s)"
    f" AND CASE WHEN {_STALE} THEN {_UNMARKED} ELSE false END"
    " ORDER BY d.repo_id, d.number LIMIT %(most)s"
)
"""The ageing step: the next stored views after a key that say their facts are current although these can no longer
decide, each with the time of its decision, whether the hub keeps newer facts of the head and its organization, on
`core_pull_decision_live`. The `CASE` reads the view, which is stored apart from its row when it is large, only where
the facts are stale. A view without a time of facts holds what the branches alone answer, which does not age."""
_MARK_AGED = (
    "UPDATE hub.core_pull_decision d SET shown_rules = v.view"
    " FROM unnest(%s::uuid[], %s::integer[], %s::timestamptz[], %s::jsonb[]) AS v (repo_id, number, assessed_at, view)"
    " WHERE d.repo_id = v.repo_id AND d.number = v.number AND d.assessed_at = v.assessed_at"
)
"""The marked views of one batch of `_AGED`, by their keys, each only while the decision it was read with is still the
stored one: the merge executor writes decisions too, and the view of a newer one stays."""
_NEXT_BUILT = (
    "SELECT COALESCE(array_agg(DISTINCT d.shown_facts_built_at ORDER BY d.shown_facts_built_at), '{}')"
    f" FROM hub.core_pull_decision d WHERE {_LIVE}"
    f" AND CASE WHEN d.shown_facts_built_at >= %s THEN {_UNMARKED} ELSE false END"
)
"""The times of the facts that stored views still call current, the oldest first, in one row (`_expires_in`), on
`core_pull_decision_live`. All of them: a cut would hide the time at which a view ages."""
_SAME_BUILD = (
    "f.built_at = d.shown_facts_built_at AND f.base_ref = p.base AND d.shown_rules ->> 'base' = p.base"
    " AND d.shown_rules ->> 'head' = p.head_sha"
)
_READABLE = (
    f"SELECT d.repo_id, d.number, d.assessed_at, CASE WHEN {_SAME_BUILD} THEN d.shown_rules END, d.org_id,"
    f" r.full_name, p.head_sha, f.head_sha, CASE WHEN {_SAME_BUILD} THEN f.facts END, f.failure, f.built_at,"
    " f.source_read_at, p.changed_at, r.reader, r.read_error, r.read_failure FROM hub.core_pull_decision d"
    " JOIN hub.core_repo r ON r.id = d.repo_id AND r.decision_revision > d.repo_revision"
    " JOIN hub.core_pull p ON p.repo_id = d.repo_id AND p.number = d.number AND p.state = 'open'"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = d.repo_id AND f.number = d.number"
    f" WHERE {_LIVE} AND r.unlisted_at IS NULL AND r.coordinated AND (d.repo_id, d.number) > (%(repo)s, %(number)s)"
    f" AND CASE WHEN {_STALE} THEN false ELSE d.shown_rules -> 'refreshing' = 'true'::jsonb END"
    " ORDER BY d.repo_id, d.number LIMIT %(most)s"
)
"""The other way round (`_readable`): the next marked views after a key whose facts can decide again because their
repository changed since the decision, for example a reader that is no longer throttled, on `core_pull_decision_live`. A
decision made since then read the repository's newest revision, so none is found twice; one the switch `records_decide`
did not write keeps no revision and waits for the cycle. With each come the time of its decision, its organization, the
repository's name and the row of `hubfacts.decidable`; the view and the facts only while the view is of exactly this
build and of the present head and base (`_SAME_BUILD`)."""
_DERIVED = "SELECT pg_catalog.set_config('synchronous_commit', 'off', true)"
"""The first statement of a decision of the pass, for its transaction alone (as `agent_hub.contexts.linkstates` does for
derived rows): the commit does not wait for the disk, so many decisions one after the other never add up the waits of a
slow one (KONZEPT E-105). Every reader sees the decision at once; one that a crash of the
database loses, the first cycle after it makes again. The merge executor's own transaction keeps waiting."""
_ENDED_REVIEWS = (
    "SELECT d.shown_rules, d.org_id, "
    + review_columns.COLUMNS
    + " FROM hub.core_pull p JOIN hub.core_pull_decision d ON d.repo_id = p.repo_id AND d.number = p.number"
    " WHERE p.repo_id = %s AND p.number = %s AND p.state <> 'open' AND d.head_sha = p.head_sha"
    " AND d.shown_rules IS NOT NULL FOR UPDATE OF d"
)
"""The view kept of a pull request that is not open any more, its organization and the review columns of its head, by
the key (`review_after_end`)."""
_ENDED_VIEWS = (
    "SELECT d.repo_id, d.number FROM hub.core_pull_decision d JOIN hub.core_pull p ON p.repo_id = d.repo_id"
    " AND p.number = d.number AND p.state <> 'open' AND p.head_sha = d.head_sha"
    " WHERE d.shown_rules IS NOT NULL AND (d.repo_id, d.number) > (%s, %s) ORDER BY d.repo_id, d.number LIMIT %s"
)
"""The next ended pull requests after a key whose kept view a review may still change (`_ENDED_REVIEWS`), by the primary
key of the decisions (`_Pass.everything`)."""

_after: list[tuple[UUID, int]] = [FIRST]
"""The position of the cycle (step 1), in this process's memory: a restart starts a new cycle."""
_ASKED: dict[tuple[UUID, int], None] = {}
"""The pull requests the next pass decides before its batch (`again`), in this process's memory, the oldest first."""
_ASKED_LOCK = threading.Lock()
_EVERY = [False]
"""Whether more were named than `ASKED_MAX` and no pass over all began since (`again`, under `_ASKED_LOCK`)."""


@dataclass
class _Walk:
    """What is left of a walk over every pull request (`_Pass.everything`). It is over only when each one it listed had
    a whole decision since it began (`_Pass._count`), or an event named it after its turn."""

    ranges: dict[str, tuple[UUID, int]]
    """The statements that are not done yet, each with the last key whose turn came: its next page begins after it."""
    decided: dict[tuple[UUID, int], str] = field(default_factory=dict)
    """Those decided otherwise since the walk began, by their name, as a find or in the batch, each with the statement
    that lists it, which did not pass it yet, and those decided in their own turn behind one that was `missed`; at most
    `ASKED_MAX`: one more has its turn all the same. A later decision that fails or stores nothing takes its key out
    (`_Pass._count`)."""
    missed: dict[str, tuple[UUID, int]] = field(default_factory=dict)
    """For each statement the position before the first key whose own turn was not whole: its range goes on to its end,
    or to a page that fails, and then again from there (`again`). One key each, whatever the number of such turns."""

    def ahead(self, key: tuple[UUID, int], statement: str) -> bool:
        """Whether the turn of `key` in the range of `statement` can still come, also once more after one that was
        `missed`. One that ends after its turn among the open ones is named by that event."""
        return statement in self.ranges and key > self.missed.get(statement, self.ranges[statement])

    def passed(self, key: tuple[UUID, int], statement: str, *, whole: bool) -> None:
        """The turn of `key` in the range of `statement` came. Behind one that was missed each `whole` one is kept in
        `decided`, so the range that goes there again leaves its turn out."""
        if not whole:
            self.missed.setdefault(statement, self.ranges[statement])
        self.ranges[statement] = key
        if statement not in self.missed and self.decided.get(key) == statement:
            del self.decided[key]

    def again(self, statement: str) -> None:
        """The range of `statement` came to its end or to a page that failed: back to the first turn it missed."""
        if statement in self.missed:
            self.ranges[statement] = self.missed.pop(statement)


_WALK: list[_Walk | None] = [None]
"""The walk that began and did not end, also one an error left for the next pass. Only the job's own thread uses it."""
_WALK_BEGAN = [float("-inf")]
"""When the last try of the walk began, or ended with turns that were not whole, by `_monotonic`. Only the job's own
thread uses it."""
_UNWALKED = [0]
"""How many tries of it did not end it since the last walk that ended. Only the job's own thread uses it."""
_monotonic = time.monotonic
"""The clock of the spacing and of the batch (a test replaces it)."""
_sleep = time.sleep
"""What is left of `EXPIRY_SECONDS` before a further look of the same pass (`run`; a test replaces it)."""
_LOOKER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="evaluation-look")
"""The thread of a look beside another step (`_beside`): one, since a pass has one at a time."""
_OUTDATED = [False]
"""Whether `outdated` woke the job and no pass began since (under `_ASKED_LOCK`)."""
_BEGAN = [-SPACING_SECONDS]
"""When the last pass began, by `_monotonic` (under `_ASKED_LOCK`)."""
NO_LOOK: tuple[float, datetime | None] = (float("-inf"), None)
_LOOKED = [NO_LOOK]
"""When the ageing step began its last look at every view, by `_monotonic` and also when that failed, and its last look
that succeeded, by the hub's clock (`_Pass.seen`): before the first look `NO_LOOK`. Only the job's own thread writes
it."""
_FAILED = [0]
"""How many looks failed since the last one that succeeded (under `_ASKED_LOCK`)."""
_AGES: list[float] = []
"""By `_monotonic`, when the stored views that call their facts current reach their age, the next one first, as
`_read_ages` read them last; a look that succeeded takes out those that had passed when it began (under
`_ASKED_LOCK`)."""
_TOLD: list[float] = []
"""The same of the views stored since (`_keep_age`), in the order they were said, until `_read_ages` reads them or a
look takes them out (under `_ASKED_LOCK`)."""
_KNOWN = [False]
"""Whether this process read the times once (`_read_ages`). Only the job's own thread uses it."""
_READ_BEGAN = [float("-inf")]
"""When the last read of the times began, by `_monotonic`. Only the job's own thread uses it."""
_UNREAD = [0]
"""How many reads of the times failed since the last one that succeeded. Only the job's own thread uses it."""
_BEGINS = [float("-inf")]
"""By `_monotonic`, when the waiting job begins its next pass; minus infinity while a pass runs, which needs no wake for
a stored view (under `_ASKED_LOCK`)."""
_BATCH_AT = [0.0]
"""When the next batch is due, by `_monotonic` (`run`): at once after a start."""
_EARLY = 0.05
"""A batch this near is run at once instead of in a pass of its own."""


@dataclass(frozen=True)
class Decision:
    """The decision of one head (module docstring, step 3). `method` and `stage` are not stored: `method` is the merge
    method the facts allow (`conditions.method_of`), None unless the verdict is `merge` or `person`; `stage` is the
    assessment's stage, None when the assessment failed. The merge executor reads both (`engine.HubAssessor`)."""

    verdict: str
    assessed_sha: str | None
    blockers: tuple[str, ...]
    method: str | None = field(default=None, compare=False)
    stage: str | None = field(default=None, compare=False)
    stored: bool = field(default=True, compare=False)
    """Whether `decided` stored it; false when its write stored nothing because its inputs are no longer the pull
    request's current ones or a decision of newer inputs is stored (`_WRITE_GUARDED`, only while the switch
    `records_decide` is on), so this one is stale and nobody may act on it."""
    rules: dict[str, Any] | None = field(default=None, compare=False)
    """The outcome of every rule of the assessment (`agent_hub.mergepolicy.tree.stored`) and, while it holds the head,
    the condition that does (`tree.HOLD`); None when the assessment failed."""
    owned: bool = field(default=False, compare=False)
    """The assessment found the pull request to be a merge owner's and lifted that person's exemption (provenance
    `from_owner`); not stored, the merge executor reads it (`engine.judged`, `executor._owner_gone`)."""
    follows: bool = field(default=False, compare=False)
    """Review 2 is not there yet and follows the merge (`engine.follows`); not stored, the merge executor reads it
    (`engine.judged`, `executor._follow_gone`)."""
    shown: dict[str, Any] | None = field(default=None, compare=False)
    """The outcomes of the rules on the newest kept facts of the head whatever their age, with the approvals these count
    (`tree.shown`), for the page alone: those of `rules` when the decision judged the head, else `shown_of`; None when
    the hub keeps no facts of it. Nothing that merges, hands over or orders a Ready reads them."""
    aged: bool = field(default=False, compare=False)
    """The decision judged no fresh facts: what `shown` says is read again (`view_of`)."""
    branches: dict[str, Any] | None = field(default=None, compare=False)
    """The outcomes the branches alone answer, without any facts of the head (`assess.branch_rules`), for the page."""
    reviews: tuple[str, str, str] | None = field(default=None, compare=False)
    """Review 1 and Review 2 of the review columns (`review_columns.words`) and the time they were read, for the page
    (`tree.reviewed`); None while the switch `records_decide` is off."""
    tell: UUID | None = field(default=None, compare=False)
    """The organization whose pages show something else since `decided` stored it (`_said`): whoever committed it sends
    them the frame `pulls` (`agent_hub.pulls.frames`). None when they show the same or nothing was stored."""
    ages: datetime | None = field(default=None, compare=False)
    """With `tell`, the time of the facts behind the stored view while it calls them current: whoever committed it says
    so (`stored`). None when the view does not age; without `tell` it is the one of the view stored before."""
    found: bool = field(default=False, compare=False)
    """It changed a view that called its facts current, at the same head and rules: without an event that named the pull
    request, the cycle found what the event path missed (`_Pass.decide`)."""
    generation: Generation | None = field(default=None, compare=False)
    """The generation of the kept facts in the very row the decision was taken on (`decided`), None without a build:
    the merge executor writes only while exactly these are kept (`merging.policy.Assessment.generation`)."""

    def ready(self) -> str | None:
        """The head when the decision found it ready, as `agent_hub.attention.pulls` reads it: nothing is open, or only
        what keeps the hub from merging and no person (`contract.BY_A_PERSON`); else None."""
        judged = self.verdict in ("merge", "person") or (self.verdict != "unknown" and bool(self.blockers))
        return self.assessed_sha if judged and contract.BY_A_PERSON.issuperset(self.blockers) else None

    def unread(self) -> bool:
        """The head was not judged for want of fresh facts: the verdict is `unknown` and the first blocker after the
        gates (`GATES`) is the rule `facts` (`agent_hub.mergepolicy.assess`)."""
        rules = tuple(dropwhile(GATES.__contains__, self.blockers))
        return self.verdict == "unknown" and rules[:1] == ("facts",)


def _blockers(codes: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(str(code) for code in codes))[:MAX_BLOCKERS]


def gates(switches: Switches) -> tuple[str, ...]:
    """The hub-wide gates of the executor's assessor that refuse every request whatever the pull request (step 2), as
    the hub's start installs it (`agent_hub.mergepolicy.engine.install`): without the switch `merge_executor` the
    assessor stays `policy.Unassessed` (`assessment_unavailable`); without the owner's switch `merge_criteria_hub` or
    without the hub's check of the kept constraints (`engine.keeps_criteria`) every request fails on `merge_criteria`
    (ADR-1316 D-7, `engine.HubAssessor.assess`)."""
    found: list[str] = []
    if not switches.enabled(MERGE_EXECUTOR):
        found.append(UNASSESSED)
    if not switches.enabled(MERGE_CRITERIA_HUB) or not engine.keeps_criteria():
        found.append(engine.CRITERIA)
    return tuple(found)


def _hold(
    rules: dict[str, Any],
    blockers: Sequence[str],
    repo: str,
    base: str,
    row: Sequence[Any],
    *,
    now: datetime,
    classes: bool,
) -> dict[str, Any] | None:
    """The condition that holds the head, as every page and the command line name it (`tree.held`), from the same row
    the decision is on. It is only the name of the first blocker: one that cannot be given is left out, a page then says
    that the hub has not judged the head (`agent_hub.evaluation.hold`), and the decision stays."""
    facts = row[4] if isinstance(row[4], dict) else {}
    try:
        details = tree.details_of(facts.get(check_details.KEY))
        count = row[OPEN_BLOCKERS] if classes else None
        return tree.held(rules, blockers, base=base, now=now, facts_at=row[7], details=details, count=count)
    except Exception as error:
        LOG.warning("evaluation.decide hold repo=%s number=%s failed: %s", repo, row[14], type(error).__name__)
        return None


def _for_page[T](what: str, repo: str, number: int, made: Callable[[], T]) -> T | None:
    """What `made` gives for the page alone, None when it fails: the decision stands without it, so an error is logged
    by its type and never raised."""
    try:
        return made()
    except Exception as error:
        LOG.warning("evaluation.decide %s repo=%s number=%s failed: %s", what, repo, number, type(error).__name__)
        return None


def shown_of(
    row: tuple[Any, ...],
    request: Pinned,
    now: datetime,
    *,
    classes: bool,
    records: bool,
    release: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """The outcomes of the rules on the kept facts of exactly the head although they are too old to decide on
    (`hubfacts.of_head`), as `tree.shown` keeps them, for the tree of the merge conditions, which shows them with the
    time of these facts as being read again. The same assessment as the decision's, whose verdict nobody reads here;
    None without such facts. Facts of an older hub the assessment cannot read raise, which never costs the decision
    itself (`_for_page`)."""
    inputs, _origin = engine.inputs_of(row, request, now, classes=classes, records=records, shown=True)
    if inputs.facts is None:
        return None
    return tree.shown(tree.stored(assess(inputs), inputs, request.head_sha, request.base, release), inputs.facts)


Kept = Sequence[Any]
"""A row of `_KEPT_VIEW`: the base of the kept facts, the stored view, its facts' time, then what `_said` reads."""
View = tuple[dict[str, Any] | None, datetime | None]
"""A view of the page and the time of the facts behind it (`view_of`)."""
_UNSEEN = ("reviews_at", tree.BEFORE, tree.BEFORE_FORMER)
"""The keys of a view that differ without a change on the page: the time the job read the reviews, which every decision
moves, and the form for a pull request that is not open, which the page of an open one does not show."""


def _said(view: Any, view_at: datetime | None, *decision: Any, rules: Any) -> tuple[Any, ...]:
    """What the pages show of a stored decision, to compare it with the one before (`Decision.tell`): the view with the
    time of its facts, the verdict, the head, the blockers, the version of the rules, the pull request's change it read
    and the outcomes of its rules. The time of the decision itself is no change: it moves with every pass, while the
    time of the facts moves only with a build."""
    shown = {key: value for key, value in view.items() if key not in _UNSEEN} if isinstance(view, Mapping) else None
    return (json.loads(json.dumps([shown, rules])), view_at, *decision)  # both as the database gives them back


def _known(kept: Kept, head_sha: str, base: str) -> Mapping[str, Any]:
    """The stored view of `kept` when it is one of facts of exactly the head and base, else nothing."""
    _facts_base, stored, stored_at = kept[:3]
    if stored_at is None or not isinstance(stored, Mapping) or "refreshing" not in stored:
        return {}
    return stored if (stored.get("head"), stored.get("base")) == (head_sha, base) else {}


def view_of(
    decision: Decision,
    head_sha: str,
    base: str,
    built_at: datetime | None,
    kept: Kept,
    *,
    checks: Sequence[tree.Check] = (),
) -> View:
    """The view the page shows of the pull request (`tree.view`, `tree.refreshed`) and the time of the facts behind it
    (KONZEPT E-101): the decision's own outcomes; else, marked as being read again, those of the newest kept facts of
    exactly the head and base, or those the stored view of the same head and base still names, for example after a
    failed build; else, without a time, what the branches alone answer. Facts built for another base count as none here,
    also fresh ones the decision itself was made on: then the view says so by its missing time, empty where the branches
    answer nothing, so the page shows nothing of the rules of that decision either (`tree.Tree`). The decision is
    unchanged by it. `built_at` is the time of the kept facts, `kept` the row of `_KEPT_VIEW`, `checks` the rows of
    `_EXCUSED`: the view keeps those the passed rule excused, and for the facts of the stored view those that one
    already names. Whatever the view is, the entries of its reviews are those of the review columns the decision read
    (`Decision.reviews`), also for a head the hub keeps nothing else of."""
    found, at = _outcomes_of(decision, head_sha, base, built_at, kept, checks=checks)
    if decision.reviews is None:
        return found, at
    first, second, read_at = decision.reviews
    view = tree.view(tree.of_branches((), head_sha), base) if found is None else found
    return tree.reviewed(view, (first, second), read_at), at


def _outcomes_of(
    decision: Decision,
    head_sha: str,
    base: str,
    built_at: datetime | None,
    kept: Kept,
    *,
    checks: Sequence[tree.Check],
) -> View:
    """`view_of` without the entries of the reviews."""
    ours = decision.shown is not None and kept[0] == base
    if decision.shown is not None and ours and not decision.aged:
        return tree.view(decision.shown, base, tree.excused(decision.shown, checks)), built_at
    known = _known(kept, head_sha, base)
    if decision.shown is not None and ours:
        excused = tree.excused(decision.shown, checks)
        if known and kept[2] == built_at and tree.excuses(decision.shown):
            excused = tree.before(known).get("excused", excused)
        return tree.refreshed(tree.view(decision.shown, base, excused)), built_at
    if known:
        return tree.refreshed(known), kept[2]
    if decision.branches is not None:
        return tree.view(decision.branches, base), None
    if not decision.aged and decision.shown is not None:
        return tree.view(tree.of_branches((), head_sha), base), None
    return None, None


Made = tuple[View, Kept]
"""A view to store and the row of `_KEPT_VIEW` it was made with."""


def _kept(connection: Any, repo_id: UUID, number: int, row: Sequence[Any]) -> Kept:
    keys = {"repo": repo_id, "number": number, "built": row[7]}
    return cast(Kept, connection.execute(_KEPT_VIEW, keys).fetchone())


def _new_view(connection: Any, repo_id: UUID, number: int, row: Sequence[Any], decision: Decision) -> Made:
    """`view_of` for the decision on `row`, with the reads it needs."""
    head_sha, base, built_at = str(row[2]), str(row[17]), row[7]
    keys = {"repo": repo_id, "number": number}
    kept = _kept(connection, repo_id, number, row)
    checks: tuple[tree.Check, ...] = ()
    if decision.shown is not None and tree.excuses(decision.shown):
        read = {**keys, "head": head_sha, "built": built_at, "fresh": not decision.aged, "changed": row[9]}
        checks = tuple(tree.Check(*found) for found in connection.execute(_EXCUSED, read).fetchall())
    return view_of(decision, head_sha, base, built_at, kept, checks=checks), kept


def _kept_view(connection: Any, repo_id: UUID, number: int, row: Sequence[Any], _decision: Decision) -> Made:
    """The stored view of the same head and base with its own time, marked as being read again; what the page keeps when
    the new one could not be built. Without one it is none where the kept facts are of the base of now, so the page
    takes the decision's own rules, else the empty one (`_nothing`): those rules may be of the base before."""
    head_sha, base = str(row[2]), str(row[17])
    kept = _kept(connection, repo_id, number, row)
    known = _known(kept, head_sha, base)
    if known:
        return (tree.refreshed(known), kept[2]), kept
    return ((None, None) if kept[0] == base else _nothing(head_sha, base)), kept


def _nothing(head_sha: str, base: str) -> View:
    """The view that says nothing of the head, also not the rules of the decision beside it, by its missing time
    (`view_of`, `tree.Tree`). Written out, since a function of `tree` may be what failed."""
    outcomes: dict[str, Any] = {"head": head_sha, "stage": None, "authorization": None, "rules": []}
    return {**outcomes, "base": base, "excused": [], "refreshing": False}, None


def page_view(connection: Any, repo_id: UUID, number: int, row: Sequence[Any], decision: Decision) -> Made:
    """The view to store with the decision on `row`: the new one, else the kept one, else one that says nothing
    (`_nothing`), since nobody knows then for which base the facts were built; with it the row of what is stored so
    far, empty when it could not be read. It is for the page alone, so whatever fails here, also a
    statement, whose savepoint it ends, neither loses nor changes the decision; the error is logged by its type."""

    def built(make: Callable[[Any, UUID, int, Sequence[Any], Decision], Made]) -> Made:
        with connection.transaction():
            return make(connection, repo_id, number, row, decision)

    for what, make in (("view", _new_view), ("kept view", _kept_view)):
        found = _for_page(what, str(row[16]), number, partial(built, make))
        if found is not None:
            return found
    return _nothing(str(row[2]), str(row[17])), ()


def decision_of(
    row: Sequence[Any],
    repo: str,
    base: str,
    now: datetime,
    hub_gates: Sequence[str] = (),
    *,
    classes: bool = False,
    records: bool = False,
    release: Mapping[str, Any] | None = None,
) -> Decision:
    """The decision on `row` (the row of `row_statement` for the same switches: the columns of `engine._ROW` after its
    origin, then the pull request's own, the merge blockers of the head with `classes`, the review columns with
    `records`) for the pull request's current head, fail closed: a failed assessment is `unknown` with
    `assessment_failed`, a contradictory `merge` is `unknown`, and the closed `hub_gates` (`gates`) come first among
    the blockers and turn `merge` and `person` into `blocked`. With `classes` (the switch `finding_classes`, ADR-2294)
    an open merge blocker of the head, or no review record of it (NULL at `OPEN_BLOCKERS`), is the blocker
    `merge_blockers`, as the executor's assessor asks it. With
    `records` (the switch `records_decide`) Review 1 and Review 2 are those of the review columns, which only review
    records set then, never those the kept facts carry from the comments (`engine.inputs_of`), and a frozen
    organization (`z.frozen` true at `frozen_at`) is the gate `FROZEN`, first among the blockers, before `hub_gates`;
    no freeze row (NULL) is no freeze, as `agent_hub.merging.freeze.frozen` defines it. `release` is the admin's
    release the row was read with (`mergereleases.shown`), which decides nothing and is kept with the outcomes
    (`tree.stored`)."""
    head_sha = str(row[2])
    request = Pinned("", repo, int(row[14]), base, head_sha, engine.VERSION, 0, origin=ORIGIN, person=False)
    count = (row[OPEN_BLOCKERS],) if classes else ()
    at = reviews_at(classes)
    reviews = tuple(row[at : at + review_columns.COUNT]) if records else ()
    frozen = records and row[frozen_at(classes)] is True
    hub_gates = (FROZEN, *hub_gates) if frozen else tuple(hub_gates)
    # the executor's row of the same switches (`engine.row_statement`): its origin, the 15 columns, then the merge
    # blockers at the head (`engine.HEAD_BLOCKERS`) and the review columns as the switches add them
    read = (ORIGIN, *row[:15], *count, *reviews)
    of_reviews = (*review_columns.words(reviews), format_time(now)) if records else None
    try:
        inputs, _origin = engine.inputs_of(read, request, now, classes=classes, records=records)
        found = assess(inputs)
        rules = tree.stored(found, inputs, head_sha, base, release)
    except Exception as error:  # an assessment that fails is no decision: it blocks (point 4)
        # one line, no traceback: the same kept facts fail again in every cycle until the reader builds them anew
        LOG.warning("evaluation.decide assessment repo=%s number=%s failed: %s", repo, row[14], type(error).__name__)
        return Decision("unknown", None, _blockers((*hub_gates, FAILED)), reviews=of_reviews)
    judged = inputs.facts is not None

    def on_facts() -> dict[str, Any] | None:
        if inputs.facts is not None:
            return tree.shown(rules, inputs.facts)
        return shown_of(read, request, now, classes=classes, records=records, release=release)

    def on_branches() -> dict[str, Any] | None:
        named = branch_rules(inputs)  # also of judged facts: they may be those of another base (`view_of`)
        return tree.of_branches(named, head_sha) if named else None

    assessed = found.head_sha if isinstance(found.head_sha, str) and _SHA.fullmatch(found.head_sha) else None
    blockers: tuple[str, ...] = tuple(engine.failing(found))
    verdict = found.verdict if found.verdict in contract.VERDICTS else "unknown"
    if verdict == "merge" and (assessed != head_sha or blockers):
        verdict, blockers = "unknown", (CONTRADICTORY, *blockers)
    if hub_gates:
        # the executor refuses every request on these before the pull request's own rules (`engine.HubAssessor`)
        blockers = (*hub_gates, *blockers)
        verdict = "blocked" if verdict in ("merge", "person") else verdict
    method = found.provenance.get("merge_method") if verdict in ("merge", "person") else None
    hold = _hold(rules, blockers, repo, base, row, now=now, classes=classes)
    # a dict of its own: `on_facts` builds `shown` from `rules`, and the view of the page never holds the hold
    kept = rules if hold is None else {**rules, tree.HOLD: hold}
    return Decision(
        verdict,
        assessed,
        _blockers(blockers),
        method=method if isinstance(method, str) else None,
        stage=found.stage,
        rules=kept,
        owned=found.provenance.get("from_owner") is True,
        follows=engine.follows(found),
        shown=_for_page("shown", repo, request.number, on_facts),
        aged=not judged,
        branches=_for_page("branches", repo, request.number, on_branches),
        reviews=of_reviews,
    )


def decided(connection: Any, repo_id: UUID, number: int, now: datetime, switches: Switches) -> Decision | None:
    """Assess one pull request and store its decision (steps 2 and 3) in `connection`'s transaction; the decision, or
    None for a pull request that is gone, closed or whose repository is no longer listed or coordinated (step 4 ends its
    decision). The hub's `switches` decide the statement and the gates as `decide_switched` describes; the merge
    executor reads the decision through it while the switches `records_decide` and `e93_agent_db_authority` are on
    (`engine.HubAssessor`), so the decision it acts on is the one stored.

    While the switch `records_decide` is off, it reads and writes as before (`_WRITE`) and the decision is always
    stored. While it is on, it writes with both guards and the freeze's and the repository's revisions it read
    (`_WRITE_GUARDED`, `revision_at`, `repo_revision_at`): a write that stored nothing returns the decision with
    `stored` false (ADR-2363). After the commit the caller sends the frame `pulls` where the decision names an
    organization to `tell` (KONZEPT E-105)."""
    classes, records = switches.enabled(FINDING_CLASSES), switches.enabled(RECORDS_DECIDE)
    row = connection.execute(row_statement(classes=classes, records=records), (repo_id, number)).fetchone()
    if row is None or row[18] != "open" or not row[19]:
        return None
    decision = decision_of(
        row,
        str(row[16]),
        str(row[17]),
        now,
        gates(switches),
        classes=classes,
        records=records,
        release=mergereleases.shown(row[-1]),
    )
    # the row lacks the origin the executor's row begins with (`decision_of`)
    decision = replace(decision, generation=engine.generation_of((ORIGIN, *row)))
    params = (
        repo_id,
        number,
        row[15],
        row[2],
        decision.assessed_sha,
        decision.verdict,
        list(decision.blockers),
        engine.VERSION,
        now,
        row[7],
        row[9],
    )
    rules = None if decision.rules is None else Jsonb(decision.rules)
    ready = decision.ready()
    (view, view_at), kept = page_view(connection, repo_id, number, row, decision)
    shown = (None if view is None else Jsonb(view), view_at)
    said = (decision.verdict, row[2], list(decision.blockers), engine.VERSION, row[9])
    if len(kept) < _KEPT_COLUMNS or _said(*kept[1:-1], rules=kept[-1]) != _said(
        view, view_at, *said, rules=decision.rules
    ):
        current = len(kept) == _KEPT_COLUMNS and isinstance(kept[1], Mapping) and kept[1].get("refreshing") is False
        missed = current and (kept[4], kept[6]) == (row[2], engine.VERSION)
        ages = view_at if view is not None and view.get("refreshing") is False else None
        decision = replace(decision, tell=row[15], found=missed, ages=ages)
    if not records:
        connection.execute(_WRITE, (*params, rules, ready, *shown))
        return decision
    revisions = (row[revision_at(classes)], row[repo_revision_at(classes)])
    written = connection.execute(_WRITE_GUARDED, (*params, *revisions, rules, ready, *shown)).rowcount
    return decision if written == 1 else replace(decision, stored=False, tell=None, found=False, ages=None)


def decide_switched(
    connection: Any,
    repo_id: UUID,
    number: int,
    now: datetime,
    switches: Switches,
    *,
    told: Callable[[Decision], None] | None = None,
) -> str:
    """The one way to decide a pull request (steps 2 and 3) for its verdict, through `decided`, which alone reads the
    hub's `switches` for the decision - the hub-wide gates (`gates`), the rule `merge_blockers` of the switch
    `finding_classes` (ADR-2294) and the review columns and the freeze of the switch `records_decide` (the source of
    Review 1 and Review 2). The job's pass calls it for each pull request, and so does every caller that decides one
    pull request outside the pass, so the decision of every path is the one the next pass stores; its verdict,
    `not_open` (`decided` None) or `superseded` when its write stored nothing because its inputs moved on or a decision
    of newer inputs is stored (`Decision.stored`). `told` gets the decision when its write changed what the pages show
    (`Decision.tell`), before the commit."""
    found = decided(connection, repo_id, number, now, switches)
    if found is None:
        return "not_open"
    if told is not None and found.tell is not None:
        told(found)
    return found.verdict if found.stored else SUPERSEDED


def _marked(what: str, repo_id: UUID, number: int, view: Mapping[str, Any]) -> Jsonb | None:
    """The stored `view` as being read again (`tree.refreshed`), for `end` and `age`; None, which drops it, when it
    cannot be marked, so no view says that its facts are current when they are not."""
    marked = _for_page(what, str(repo_id), number, partial(tree.refreshed, view))
    return None if marked is None else Jsonb(marked)


class Unfinished(Exception):
    """A later batch of `age` or `_readable` failed (the cause): what the ones before it committed, which no later call
    finds again, and when the last of them ended, by `_monotonic`."""

    def __init__(self, count: int, found: list[tuple[UUID, int]], ended_at: float) -> None:
        super().__init__(f"failed after {count} stored views")
        self.count, self.found, self.ended_at = count, found, ended_at


def age(pool: Any, now: datetime) -> tuple[int, list[tuple[UUID, int]]]:
    """The ageing step (module docstring): the number of views it stored as being read again, and the pull requests
    among them whose newer facts the hub already keeps. `AGED_BATCH` views per transaction, which reads them, marks them
    in one statement and ends; after it the frame `pulls` tells their pages. Each batch begins after the key of the one
    before, so the step always ends. An error after the first batch is raised as `Unfinished`."""
    after, count, renewed, ended_at = FIRST, 0, list[tuple[UUID, int]](), _monotonic()
    while True:
        try:
            marked, rows = _age_batch(pool, now, after)
            count, ended_at = count + marked, _monotonic()
            renewed += [(row[0], row[1]) for row in rows if row[4]]
            if marked:
                frames.send({row[5] for row in rows})
        except Exception as error:
            if count or renewed:
                raise Unfinished(count, renewed, ended_at) from error
            raise
        if len(rows) < AGED_BATCH:
            return count, renewed
        after = (rows[-1][0], rows[-1][1])


def _age_batch(pool: Any, now: datetime, after: tuple[UUID, int]) -> tuple[int, list[Any]]:
    """One transaction of `age`: how many views it marked, and the rows of `_AGED` it found."""
    oldest = now - timedelta(seconds=hubfacts.MAX_AGE_S)
    keys = {"oldest": oldest, "repo": after[0], "number": after[1], "most": AGED_BATCH}
    with transaction(pool) as connection:
        rows = connection.execute(_AGED, keys).fetchall()
        if not rows:
            return 0, rows
        views = [_marked("aged view", row[0], row[1], row[3]) for row in rows]
        params = ([row[0] for row in rows], [row[1] for row in rows], [row[2] for row in rows], views)
        return connection.execute(_MARK_AGED, params).rowcount, rows


def _restored(row: Sequence[Any], now: datetime, *, records: bool) -> Jsonb | None:
    """The view of a row of `_READABLE` as it was before it was marked (`tree.before`), when the facts behind it are
    `hubfacts.decidable` again, the decision's own test (`engine.inputs_of`); None when they are not, or when the row
    holds no view of theirs."""
    view, repo, facts = row[3], row[5], row[6:]
    if view is None or not hubfacts.decidable(facts, now, records=records, repo=repo):
        return None
    before = tree.before(view)
    return Jsonb(dict(before)) if before.get("refreshing") is False else None


def _readable(
    pool: Any, now: datetime, *, records: bool, ages: Callable[[datetime], None] | None = None
) -> list[tuple[UUID, int]]:
    """The way back of the ageing step: the pull requests whose marked view rests on facts that decide again since their
    repository changed (`_READABLE`), for the pass to decide. Before that, each view of the very same facts is stored
    unmarked, `AGED_BATCH` per transaction in one statement, and the frame `pulls` tells their pages: so all pages of a
    repository follow the event within a second however long its decisions take (KONZEPT E-105). `ages` gets the time of
    the facts of the restored views after their commit. An error after the first batch is raised as `Unfinished`."""
    after, count, found, ended_at = FIRST, 0, list[tuple[UUID, int]](), _monotonic()
    while True:
        try:
            rows, views = _restore_batch(pool, now, after, records=records)
            ended_at = _monotonic()
            found += [(row[0], row[1]) for row in rows]
            count += len(views)
            if views:
                if ages is not None:
                    for built in {row[10] for row in views}:
                        ages(built)  # before the frame, whose failure then loses no time
                frames.send({row[4] for row in views})
        except Exception as error:
            if found:
                raise Unfinished(count, found, ended_at) from error
            raise
        if len(rows) < AGED_BATCH:
            return found
        after = found[-1]


def _restore_batch(pool: Any, now: datetime, after: tuple[UUID, int], *, records: bool) -> tuple[list[Any], list[Any]]:
    """One transaction of `_readable`: the rows of `_READABLE` it found, and those whose views it stored unmarked."""
    oldest = now - timedelta(seconds=hubfacts.MAX_AGE_S)
    keys = {"oldest": oldest, "repo": after[0], "number": after[1], "most": AGED_BATCH}
    with transaction(pool) as connection:
        rows = connection.execute(_READABLE, keys).fetchall()
        made = [
            (row, _for_page("restored view", str(row[0]), row[1], partial(_restored, row, now, records=records)))
            for row in rows
        ]
        views = [(row, view) for row, view in made if view is not None]
        if not views:
            return rows, []
        params = (*([row[at] for row, _view in views] for at in (0, 1, 2)), [view for _row, view in views])
        restored = connection.execute(_MARK_AGED, params).rowcount
    return rows, [row for row, _view in views] if restored else []


def _expires_in(pool: Any, now: datetime, *, since: datetime | None = None) -> list[float]:
    """The seconds from `now` until each stored view that calls its facts current reaches `hubfacts.MAX_AGE_S`, the next
    one first. `since` is the time of the last look that succeeded: a view that reached its age after it is still
    unmarked, so its seconds are negative then. One that was older already is left out: that look marked it, and before
    the first one the look that follows does."""
    valid = timedelta(seconds=hubfacts.MAX_AGE_S)
    with transaction(pool) as connection:
        [(found,)] = connection.execute(_NEXT_BUILT, (min(now, since or now) - valid,)).fetchall()
    return [(built + valid - now).total_seconds() for built in found]


def _first_age() -> float:
    """When the next stored view reaches its age, by `_monotonic` (infinite: none does, minus infinity: the last look
    failed, so whatever it was to mark still waits); under `_ASKED_LOCK`."""
    return float("-inf") if _FAILED[0] else min([*_AGES[:1], *_TOLD], default=float("inf"))


def _retry(failures: int) -> float:
    """The least seconds from the begin of the last of so many `failures` in a row to the next try: `SPACING_SECONDS`,
    then twice as long each time up to `RETRY_SECONDS`; 0 without one."""
    return min(RETRY_SECONDS, SPACING_SECONDS * 2.0 ** min(failures - 1, 10)) if failures else 0.0


def _walk_at() -> float:
    """When the walk over every pull request may be tried, by `_monotonic`: at once, or `_retry` after it failed."""
    return _WALK_BEGAN[0] + _retry(_UNWALKED[0]) if _UNWALKED[0] else float("-inf")


class _At(Enum):
    """Where a pass stands when it asks what runs next (`_next`)."""

    START = "before its first sweep"
    SWEEP = "a sweep begins"
    BACK = "before the step back of the ageing step"
    STATEMENT = "before another statement that is no decision"
    DECISION = "before a decision of what was named"
    FOUND = "before a decision of what a look found"
    TURN = "before the turn of a pull request of the batch or of the walk over all"
    TAIL = "after a find at the end of a sweep"
    END = "after a sweep, with the ages to read"
    READ = "after that read"
    RAISED = "after an error that ends the pass"


class _Next(Enum):
    """What runs next (`_next`)."""

    AGES = "the read of the ages"
    LOOK = "a look alone"
    EVENTS = "what events named or outdated meanwhile"
    STEP = "the step the pass stands before"
    BESIDE = "that step, with a look beside it"
    AGAIN = "a further sweep on the same worker"
    REST = "the hand-over of the worker until the next pass"


@dataclass(frozen=True)
class _Snapshot:
    """All that decides what runs next, as it stood in one hold of `_ASKED_LOCK` (`_take`); times by `_monotonic`."""

    at: _At
    now: float
    first: float
    """`_first_age`."""
    told: int = 0
    """How many ages were said since the last read of them (`_TOLD`)."""
    looked_at: float = float("-inf")
    failed: int = 0
    known: bool = True
    named: tuple[tuple[UUID, int], ...] = ()
    outdated: bool = False
    began: float = float("-inf")
    batch_at: float = float("inf")
    read_at: float = float("inf")
    """When the first read of the ages may run, `_retry` after the last one that failed; infinite once one succeeded."""
    batch: bool = False
    """Whether the sweep has its batch."""
    looked: bool = False
    """Whether a look alone, or what events named, went ahead of the step already."""
    renewed: bool = False
    """Whether a look found pull requests to decide."""
    every: bool = False
    """Whether a walk over every pull request is owed: more were named than are kept (`_EVERY`), or one did not end
    (`_WALK`)."""
    walk_at: float = float("-inf")
    """When that walk may be tried again, `_retry` after the last try that failed."""

    @property
    def held(self) -> bool:
        """Whether the last look failed and its `_retry` is not over: no event brings the next one sooner."""
        return self.failed > 0 and self.now < self.looked_at + _retry(self.failed)

    @property
    def walks(self) -> bool:
        """Whether every view is to be looked at again after `outdated`: at once when a sweep begins, in a running pass
        `SPACING_SECONDS` after that or the last such look at the earliest, so a stream of events costs no look each
        there, but without a space to a look for a view that aged; and not while it is `held`, except with the batch,
        which looks at every view anyway."""
        spaced = self.at is _At.SWEEP or self.now >= self.began + SPACING_SECONDS
        return self.outdated and (self.batch or (spaced and not self.held))

    @property
    def owes(self) -> bool:
        """Whether the batch is due or the walk over every pull request is owed and may run: both begin with a sweep."""
        return (self.every and self.now >= self.walk_at) or self.now >= self.batch_at - _EARLY

    @property
    def rests_until(self) -> float:
        """When the next pass begins: with the next age, the batch, the read, the walk that is owed or what `outdated`
        left for a pass, `SPACING_SECONDS` after the last look at the earliest, or `_retry` after one that failed. A
        look before a decision marks views but does not step back, so it leaves `outdated` to that pass. At once after
        an error that left finds undecided (`_take`): the next sweep takes them, so a statement that keeps failing is
        no loop."""
        if self.at is _At.RAISED and self.named:
            return self.now
        spaced_at = self.looked_at + max(SPACING_SECONDS, _retry(self.failed))
        walks_at = self.began + SPACING_SECONDS if self.outdated else float("inf")
        walk_at = self.walk_at if self.every else float("inf")
        return max(spaced_at, min(self.batch_at, self.read_at, self.first, walks_at, walk_at))


def _next(seen: _Snapshot) -> _Next:
    """What runs next: the one place that decides the order of looks, named events, steps, reads of the ages and the
    hand-over of the worker (module docstring). A look is due when a view reached its age, `EXPIRY_SECONDS` after the
    last look began, or `_retry` after one that failed. One look alone goes before a step; when views aged during it,
    the next one runs beside the step, so no step waits for a second one. What events named goes before each of the
    other steps, once, so a stream of them never keeps the pass: also before each decision of what a look found, which
    may have no end, and right after a look alone. Only the step back does not ask, since it is part of their work. The
    finds have no end either, so the tail of a sweep leaves them after any of them for a further sweep on the same
    worker when that `owes` a walk, but not after an error, whose repeat is for the next pass. The worker is handed back
    only while no view is due, also after an error."""
    owed = seen.first < seen.now
    due = owed and seen.now - seen.looked_at >= max(EXPIRY_SECONDS, _retry(seen.failed))
    at_once = owed and not seen.failed  # a failed look waits for its time without the worker
    found = _Next.STEP
    match seen.at:
        case _At.START:
            found = _Next.AGES if not seen.known and seen.now >= seen.read_at else found
        case _At.SWEEP:
            # named events begin sweeps without a pause: the walk over every view keeps its spacing (the sum of
            # `rests_until`, so a pass begun at that time is spaced), unless a view is due
            spaced = seen.now >= seen.looked_at + SPACING_SECONDS and not seen.held
            found = _Next.LOOK if seen.batch or seen.walks or spaced or at_once else found
        case _At.TAIL:
            found = _Next.AGAIN if seen.owes else found
        case _At.END | _At.READ | _At.RAISED if at_once or (seen.owes and seen.at is not _At.RAISED):
            found = _Next.AGAIN
        case _At.END | _At.READ | _At.RAISED:
            found = _Next.AGES if seen.at is _At.END and not owed else _Next.REST
        case _At.TURN | _At.FOUND | _At.STATEMENT if seen.named or seen.walks:
            found = _Next.EVENTS
        case _At.TURN if seen.renewed and not seen.looked:
            found = _Next.EVENTS
        case _ if seen.looked:
            found = _Next.BESIDE if due else found
        case _:
            decides = seen.at not in (_At.BACK, _At.STATEMENT)
            long_ago = decides and seen.now - seen.looked_at >= LOOK_SECONDS and not seen.held
            found = _Next.LOOK if due or long_ago else found
    return found


def _take(
    at: _At,
    *,
    batch: bool = False,
    looked: bool = False,
    renewed: bool = False,
    left: Iterable[tuple[UUID, int]] = (),
) -> tuple[_Next, _Snapshot]:
    """One snapshot and what runs next by it (`_next`), with what that uses up in the same hold of the lock: a sweep and
    `EVENTS` take the names and, when its look runs, `outdated`; `REST` says when the next pass begins, so a view said
    after it finds that time and wakes the job (`_keep_age`). The pass adds what it knows itself. What an error `left`
    undecided of the finds counts as named from here on, since no later look finds a view that is marked."""
    with _ASKED_LOCK:
        _ASKED.update(dict.fromkeys(left))
        seen = _Snapshot(
            at,
            _monotonic(),
            _first_age(),
            told=len(_TOLD),
            looked_at=_LOOKED[0][0],
            failed=_FAILED[0],
            known=_KNOWN[0],
            named=tuple(_ASKED),
            outdated=_OUTDATED[0],
            began=_BEGAN[0],
            batch_at=_BATCH_AT[0],
            read_at=float("inf") if _KNOWN[0] else _READ_BEGAN[0] + _retry(_UNREAD[0]),
            batch=batch,
            looked=looked,
            renewed=renewed,
            every=_EVERY[0] or _WALK[0] is not None,
            walk_at=_walk_at(),
        )
        found = _next(seen)
        if at is _At.SWEEP or found is _Next.EVENTS:
            _ASKED.clear()
            if at is _At.SWEEP or seen.walks:
                _BEGAN[0] = seen.now
            if seen.walks:
                _OUTDATED[0] = False
        if at is _At.START:
            _BEGINS[0] = float("-inf")
        elif found is _Next.REST:
            _BEGINS[0] = seen.rests_until
    return found, seen


def _read_ages(context: Any, seen: _Snapshot) -> None:
    """Read when each stored view reaches its age (`_AGES`), after the snapshot `seen` that called for it; a failure is
    logged and leaves what is known, and `run` repeats the first read of the process soon, since without it nobody knows
    the views stored before. The times count from before the statement, and the hub's clock is read first, so none is
    too early for the look at it. What was said before the snapshot and was not due then the statement sees itself.
    All else stays (`_TOLD`) until a look that covers it: what was said since, and what was due already, which the
    statement may leave out (`_expires_in`). The latter is there only at the first read of the process or its repeat."""
    now, asked_at = context.clock(), _monotonic()
    _READ_BEGAN[0] = asked_at
    try:
        found = _expires_in(context.pool, now, since=_LOOKED[0][1])
    except Exception:
        _UNREAD[0] += 1
        LOG.exception("evaluation.decide reading the ages of the stored views failed")
        return
    with _ASKED_LOCK:
        _AGES[:] = [asked_at + seconds for seconds in found]
        _TOLD[: seen.told] = [ages_at for ages_at in _TOLD[: seen.told] if ages_at <= seen.now]
    _KNOWN[0], _UNREAD[0] = True, 0


def stored(decision: Decision, clock: Callable[[], datetime]) -> None:
    """After the commit of a `decision`, whoever stored it: when its view reaches its age (module docstring)."""
    if decision.ages is not None:
        _keep_age(decision.ages, clock)


def _keep_age(built: datetime, clock: Callable[[], datetime]) -> None:
    """A view of facts of the time `built` was committed: keep when it reaches its age. A running pass looks then
    (`_next`), and a job that waits for longer begins its next pass at that time, at least `SPACING_SECONDS` after its
    last look. One committed after its age counts from now. Memory only, no statement; the clock is read first, so the
    time is never too early for the look at it."""
    left = built + timedelta(seconds=hubfacts.MAX_AGE_S) - clock()
    ages_at = _monotonic() + max(0.0, left.total_seconds())
    with _ASKED_LOCK:
        _TOLD.append(ages_at)
        begins_at = max(ages_at, _LOOKED[0][0] + max(SPACING_SECONDS, _retry(_FAILED[0])))
        sooner = begins_at < _BEGINS[0]
        if sooner:
            _BEGINS[0] = begins_at
    if sooner:
        wake(JOB, after=max(0.0, begins_at - _monotonic()))


def end(connection: Any, now: datetime, orgs: set[UUID] | None = None) -> int:
    """Step 4 in `connection`'s transaction; the number of decisions it ended, whose organizations it adds to `orgs`, to
    be told after the commit. A view that says its facts are current is stored as being read again (`tree.refreshed`):
    a pull request opened again at the same head never shows old outcomes as current before its next decision; one that
    is not open shows the form from before (`tree.BEFORE`). A view that cannot be marked is dropped."""
    ended = connection.execute(_END, (now, ENDED_BATCH)).fetchall()
    for repo_id, number, view, org_id in ended:
        if view is not None:
            connection.execute(_MARK, (_marked("ended view", repo_id, number, view), repo_id, number))
        if orgs is not None:
            orgs.add(org_id)
    return len(ended)


def review_after_end(connection: Any, repo_id: UUID, number: int, now: datetime) -> UUID | None:
    """Write what the review columns say now into the view kept of a pull request that is not open any more, in
    `connection`'s transaction: no decision follows its end, but a review recorded after the merge still changes what
    its page shows. The organization to tell when these entries changed; without a change, or without such a view,
    nothing is written."""
    row = connection.execute(_ENDED_REVIEWS, (repo_id, number)).fetchone()
    if row is None:
        return None
    view, org_id, *columns = row
    found = tree.reviewed(view, review_columns.words(columns), format_time(now), opened=False)
    before = tree.before(view).get("reviews")  # what the page of an ended one shows
    if (view.get("reviews"), before) == (found["reviews"], tree.before(found)["reviews"]):
        return None
    connection.execute(_MARK, (Jsonb(found), repo_id, number))
    return cast(UUID, org_id)


def again(repo_id: UUID, number: int) -> None:
    """After the commit of an event that changes what the view of the pull request would say - facts of its head kept or
    failed, a change of it or its checks, a review record, its end or reopening -: the next pass begins at once and
    decides it first, or the running one does before its next pull request (module docstring). Above `ASKED_MAX` names
    that pass decides every pull request instead (`_Pass.everything`), so none is lost. Memory only, no statement, so it
    costs the writer nothing (ADR-1191)."""
    with _ASKED_LOCK:
        _ASKED[(repo_id, number)] = None
        if len(_ASKED) > ASKED_MAX:
            _ASKED.clear()
            _EVERY[0] = True
    wake(JOB)


def _overrun() -> bool:
    """Whether more were named than `ASKED_MAX` since the last call; taken."""
    with _ASKED_LOCK:
        found, _EVERY[0] = _EVERY[0], False
    return found


def outdated() -> None:
    """After the commit of what changes whether kept facts can decide: a pass begins at once, or `SPACING_SECONDS` after
    the last one began, marks the views that rest on facts that cannot any more (`age`) and decides those again whose
    facts can once more (`_readable`). A pass that `again` begins meanwhile does so as well, without that wait. It takes
    no names, since the step looks at every view, and until that pass begins any further call only finds that it is
    coming. Memory only, no statement, so neither a request nor the reader waits
    for it."""
    with _ASKED_LOCK:
        if _OUTDATED[0]:
            return
        _OUTDATED[0] = True
        after = max(0.0, _BEGAN[0] + SPACING_SECONDS - _monotonic())
    if not wake(JOB, after=after):
        with _ASKED_LOCK:
            _OUTDATED[0] = False


def _begin_walk() -> None:
    """After an overrun of the names, begin the walk over every pull request, anew when one is left (`_WALK`)."""
    if _overrun():
        _WALK[0] = _Walk(dict.fromkeys((_OPEN, _ENDED_VIEWS), FIRST))


def run(context: Any) -> dict[str, int]:
    """The pass of the job (module docstring, "When a pass begins"): sweeps (`_Pass.sweep`), each with its batch when
    that is due, until at the end of one neither a view is due nor a walk owed (`_next`), and the wait until the next
    pass (`_Pass.rests`), so the time the decisions or a statement took is no wait on top. The times are read before the
    first sweep of the process, until that succeeded, and at the end of a pass, unless an error ended it or its last
    sweep began without knowing them. A view stored meanwhile (`stored`) begins the next pass sooner. A failed look,
    first read or walk is repeated after `_retry`. After a sweep that raised, a further one follows only while a view is
    due. The pass asks for its next one all the same, tells the pages what it stored and raises the last error, so the
    runner counts it; each error before that one is logged."""
    on, work = context.config.features.enabled(E93_AGENT_DB_AUTHORITY), _Pass(context)
    first, seen = _take(_At.START)
    if on and first is _Next.AGES:
        _read_ages(context, seen)
    knew = seen.known
    error: Exception | None = None
    while True:
        batch_at = _BATCH_AT[0]
        batch = _monotonic() >= batch_at - _EARLY
        at = _At.END if knew else _At.READ
        try:
            work.sweep(batch=batch)
        except Exception as raised:
            if error is not None:
                LOG.error("evaluation.decide a sweep failed before another one", exc_info=error)
            at, error = _At.RAISED, raised
        if batch and _BATCH_AT[0] == batch_at:  # the sweep did not come as far as its tail
            _BATCH_AT[0] = _monotonic() + INTERVAL_SECONDS
        if not on or work.rests(at):
            if error is not None:
                try:
                    work.tell()  # no later pass does: nothing of it changes again
                finally:
                    raise error
            return work.counted
        knew = _KNOWN[0]


def _beside[T](look: Callable[[], None], work: Callable[[], T]) -> T:
    """`work` on this thread while `look` runs on its own, in a copy of this context, so its statements keep their owner
    (`agent_hub.http.timing.attributed`); both have ended when this returns or raises."""
    looking = _LOOKER.submit(contextvars.copy_context().run, look)
    try:
        return work()
    finally:
        looking.result()


class _Look:
    """One look at every view (`age`). It takes out the times that had passed when it began, and only once it succeeded
    (`_Pass.seen`); what was said since stays, since it may have missed that view."""

    def __init__(self, context: Any) -> None:
        self.pool = context.pool
        self.begins_at, self.now = _monotonic(), context.clock()
        with _ASKED_LOCK:
            self.told = len(_TOLD)
            self.passed = [ages_at for ages_at in (*_AGES, *_TOLD) if ages_at < self.begins_at]
        _LOOKED[0] = (self.begins_at, _LOOKED[0][1])
        self.aged, self.renewed = 0, list[tuple[UUID, int]]()
        self.failed, self.ended_at = False, self.begins_at

    def run(self) -> None:
        """The statements, on any thread; nothing of the pass is touched here."""
        try:
            self.aged, self.renewed = age(self.pool, self.now)
            self.ended_at = _monotonic()
        except Exception as error:
            if isinstance(error, Unfinished):
                self.aged, self.renewed, self.ended_at = error.count, error.found, error.ended_at
            self.failed = True
            LOG.exception("evaluation.decide ageing of the stored views failed")


class _Pass:
    """One running pass (`run`): its counts, and the organizations whose pages it still has to tell."""

    def __init__(self, context: Any) -> None:
        self.context = context
        self.switches: Switches = context.config.features
        self.counted: dict[str, int] = {}
        self.orgs: set[UUID] = set()
        self.told_at = _monotonic()
        """When the last frame was sent (`tell`), or the pass began."""
        self.over = False
        """An event named a pull request that is not open any more: the pass ends its decision too."""
        self.renewed: list[tuple[UUID, int]] = []
        """The pull requests the looks and the step back found to decide, until their turn."""
        self.undecided: dict[tuple[UUID, int], None] = {}
        """All of them that were not decided yet and whose own turn did not come, wherever the pass keeps them: what an
        error would lose."""
        self.answered: set[tuple[UUID, int]] = set()
        """The finds of this pass whose last decision was whole, whatever made it: their own turn, a name, the batch,
        the walk or the step beside the look that found them. Each is a find again when a later one is not
        (`_count`)."""
        self.decided: set[tuple[UUID, int]] = set()
        """Those decided since the sweep began, for the turns of its batch, while the last decision was whole."""
        self.looked = False
        """Whether a look alone, or what events named, went ahead of the next step already, so it runs beside any
        further look (`_next`)."""
        self.settled: set[tuple[UUID, int]] = set()
        """Those whose decision in the step that runs stored a view of facts that can decide, for the look beside it
        (`seen`)."""

    def look(self) -> None:
        """One look at every view, alone, after a frame that is due."""
        self._tell_due()
        look = _Look(self.context)
        look.run()
        self.seen(look)
        self.looked = True

    def seen(self, look: _Look, settled: Container[tuple[UUID, int]] = ()) -> None:
        """What a look that ended found, also before it failed; one that failed took nothing out and is owed
        (`_first_age`). It found a view beside newer facts; when the decision beside this look stored a view of facts
        that can decide (`settled`), it read those, whichever of the two committed first, and facts built since name
        their pull request themselves. So that one is a find already decided."""
        if look.aged:
            self.counted[AGED] = self.counted.get(AGED, 0) + look.aged
            self._late(look)
        self.find([key for key in look.renewed if key not in settled])
        self.answered.update(key for key in look.renewed if key in settled)
        if look.failed:
            with _ASKED_LOCK:
                _FAILED[0] += 1
            return
        with _ASKED_LOCK:
            _AGES[:] = [ages_at for ages_at in _AGES if ages_at >= look.begins_at]
            _TOLD[: look.told] = [ages_at for ages_at in _TOLD[: look.told] if ages_at >= look.begins_at]
            _FAILED[0] = 0
        _LOOKED[0] = (look.begins_at, look.now)

    def find(self, found: list[tuple[UUID, int]]) -> None:
        """Keep what a look or the step back found, or what is to be decided once more (`_count`), until it is."""
        self.renewed.extend(found)
        self.undecided.update(dict.fromkeys(found))
        self.answered.difference_update(found)

    @staticmethod
    def _late(look: _Look) -> None:
        """After a look that marked views: the time from the first of the known ages it answers (`passed`), or from the
        commit of a view that was older then, to its end, logged when it is longer than `LATE_SECONDS`. It is the
        longest of them, since the look ends after each of its marks; one that failed counts to the end of the last
        batch it committed, and the age may be that of a view it did not reach. Without a known age nothing is measured:
        the views changed otherwise, or aged before this process began."""
        late = look.ended_at - min(look.passed, default=float("inf"))
        if late > LATE_SECONDS:
            said = "evaluation.decide late: %d stored views marked %.2f s after the first one aged"
            LOG.error(said, look.aged, late)

    def next(self, at: _At, *, batch: bool = False) -> tuple[_Next, _Snapshot]:
        """What runs next (`_take`); after an error the finds it left go over to the names."""
        left: dict[tuple[UUID, int], None] = {}
        if at is _At.RAISED:
            left, self.undecided, self.renewed = self.undecided, {}, []
        return _take(at, batch=batch, looked=self.looked, renewed=bool(self.renewed), left=left)

    def step[T](self, work: Callable[[], T], at: _At = _At.STATEMENT) -> T:
        """`work`, a step of the pass that is no look, after what goes before it (`_next`): one look at most, and what
        events named, once, also during that look. After either a further look runs beside it. What the pages still have
        to hear goes before a statement that is no decision, and what waited `TELL_SECONDS` before each look and each
        step begins (`_tell_due`): so a look before each decision brings no frame each."""
        if at is _At.STATEMENT:
            self.tell()
        found, seen = self.next(at)
        if found is _Next.LOOK:
            self.look()
            found, seen = self.next(at)
        if found is _Next.EVENTS:
            self.events(seen)
            self.looked = True
            found, seen = self.next(_At.DECISION)
        self.looked = False
        self._tell_due()
        if found is not _Next.BESIDE:
            return work()
        look = _Look(self.context)
        self.settled.clear()
        try:
            return _beside(look.run, work)
        finally:
            self.seen(look, self.settled)

    def rests(self, at: _At) -> bool:
        """At the end of a sweep: read the ages, then hand the worker back and ask for the next pass, or answer False
        for a further sweep on this worker, once its look may begin (`_next`)."""
        found, seen = self.next(at)
        if found is _Next.AGES:
            _read_ages(self.context, seen)
            found, seen = self.next(_At.READ)
        if found is _Next.AGAIN:
            self._tell_due()  # an error leaves what its sweep stored to this one
            _sleep(max(0.0, seen.looked_at + EXPIRY_SECONDS - _monotonic()))
            return False
        next_pass(JOB, max(0.0, seen.rests_until - _monotonic()))
        return True

    def age(self, *, look: bool) -> list[tuple[UUID, int]]:
        """The ageing step, whose failure never stops the decisions; the pull requests to decide after it: those beside
        newer facts and, with `look`, those whose facts can decide again."""
        self.look()
        if look:
            self.find(self.step(self._back, _At.BACK))
        found, self.renewed = self.renewed, []
        return found

    def _back(self) -> list[tuple[UUID, int]]:
        try:
            records = self.switches.enabled(RECORDS_DECIDE)
            ages = partial(_keep_age, clock=self.context.clock)
            return _readable(self.context.pool, self.context.clock(), records=records, ages=ages)
        except Exception as error:
            LOG.exception("evaluation.decide restoring the stored views failed")
            return error.found if isinstance(error, Unfinished) else []

    def decide(self, key: tuple[UUID, int]) -> None:
        """Decide a pull request an event named, in its own transaction, and tell its pages when that changed what they
        show, at most every `TELL_SECONDS`."""
        self.step(partial(self._decide, key, named=True, event=True), _At.DECISION)

    def turn(self, key: tuple[UUID, int], decided: Container[tuple[UUID, int]], *, named: bool) -> bool:
        """The turn of a pull request in the batch, or `named` in the walk over every one, after what happened since.
        Not when it is among those `decided` since that began, as a find or by its name, also right before this step:
        that decision read all that the turn stands for, unless a later one was not whole (`_count`). Whether the last
        decision is whole now."""

        def work() -> bool:
            return key in decided or self._decide(key, named=named)

        return key in decided or self.step(work, _At.TURN)

    def found(self, key: tuple[UUID, int], at: _At) -> None:
        """The own turn of a pull request a look found: decide it, unless an event named it and the pass decided it
        since, also when that happened right before this step. When that decision stored nothing, this one repeats it
        once."""

        def work() -> None:
            if key in self.undecided:
                self._decide(key, named=True, own=True)

        if key in self.undecided:
            self.step(work, at)

    def _decide(self, key: tuple[UUID, int], *, named: bool, event: bool = False, own: bool = False) -> bool:
        """One decision, whose failure is logged and counted, and what it means for the turns still to come (`_count`).
        It is `named` when an event named the pull request or can have: that `event` itself, a walk over every one or
        the `own` turn of a find. The answer is whether it is whole, so that it wrote everything it had to: not when it
        failed, in either transaction, nor `SUPERSEDED`, whose write stored nothing, nor in the batch for an ended one,
        whose reviews only a `named` one writes."""
        changed: list[Decision] = []
        reviewed: UUID | None = None
        repo_id, number = key
        try:
            with transaction(self.context.pool) as connection:
                connection.execute(_DERIVED)
                now = self.context.clock()
                outcome = decide_switched(connection, repo_id, number, now, self.switches, told=changed.append)
            if outcome == "not_open" and named:
                self.over = True
                if self.switches.enabled(RECORDS_DECIDE):
                    with transaction(self.context.pool) as connection:  # no cycle writes these again: it waits
                        reviewed = review_after_end(connection, repo_id, number, now)
        except Exception:  # one pull request's failure never stops the pass
            LOG.exception("evaluation.decide repo=%s number=%d failed", repo_id, number)
            outcome, changed, reviewed = "failed", [], None
        if any(decision.ages is not None for decision in changed):
            self.settled.add(key)
        ended = outcome == "not_open"
        whole = outcome not in ("failed", SUPERSEDED) and (named or not ended)
        self._count(key, _ENDED_VIEWS if ended else _OPEN, whole=whole, retries=event and outcome != SUPERSEDED)
        if own:  # its turn has come, whatever became of it: the next event or the cycle follows, so it is no loop
            self.undecided.pop(key, None)
        self.counted[outcome] = self.counted.get(outcome, 0) + 1
        self.orgs |= {org for org in (reviewed, *(decision.tell for decision in changed)) if org is not None}
        for decision in changed:
            stored(decision, self.context.clock)
        if not named and any(decision.found for decision in changed):
            # the cycle is the safety net alone: what it finds is a defect of the event path (KONZEPT E-105)
            LOG.warning("evaluation.decide repo=%s number=%d changed without an event that named it", repo_id, number)
        self._tell_due()
        return whole

    def _count(self, key: tuple[UUID, int], lists: str, *, whole: bool, retries: bool) -> None:
        """The one place where a decision leaves out turns of its pull request, which the statement `lists` names now,
        or gives them back: only while the last one was `whole` has it none as a find, in the batch and in the walk. One
        that was not takes the key out of each, and a find the pass decided before is one again. So is, with `retries`,
        one an event named whose turn among the ended ones a walk that is left has passed: no other turn would write its
        reviews. One that was `SUPERSEDED` is open, so the batch covers it; a failure does not say whether it is. The
        walk repeats a turn of its own that was not whole itself (`_Walk.missed`)."""
        walk = _WALK[0]
        if whole:
            if key in self.undecided:
                del self.undecided[key]
                self.answered.add(key)
            self.decided.add(key)
            if walk is not None and len(walk.decided) < ASKED_MAX and walk.ahead(key, lists):
                walk.decided[key] = lists
            return
        self.decided.discard(key)
        passed = False
        if walk is not None:
            walk.decided.pop(key, None)
            passed = retries and not walk.ahead(key, _ENDED_VIEWS)
        if key not in self.undecided and (passed or key in self.answered):
            self.find([key])

    def events(self, seen: _Snapshot) -> None:
        """What happened since the pass began, before its next pull request: those named meanwhile are decided now, and
        after `outdated` every view is looked at once more (`_Snapshot.walks`). At a `TURN` the
        first of what the looks found follows, and the others wait for the next one: so a stream of finds makes a walk
        twice as long at most."""
        if seen.walks:
            self.renewed = self.age(look=True)
        for key in sorted(seen.named):
            self.decide(key)
        self.renewed = [key for key in self.renewed if key in self.undecided]
        if seen.at is _At.TURN:
            self.late(one=True)
        self.tell()

    def late(self, *, one: bool = False) -> None:
        """Decide what the looks found so far, or the first `one` of it; each has newer facts. What they find meanwhile
        waits for the next call, and what events name goes before each of them, since a stream of finds may have no end:
        for that reason the rest waits too once a walk is owed (`_At.TAIL`)."""
        found, self.renewed = [key for key in dict.fromkeys(self.renewed) if key in self.undecided], []
        for at, key in enumerate(found, 1):
            self.found(key, _At.FOUND)
            if one or self.next(_At.TAIL)[0] is _Next.AGAIN:
                self.renewed[:0] = found[at:]
                break

    def page(self, statement: str, after: tuple[UUID, int]) -> list[tuple[UUID, int]]:
        """A page of `BATCH` pull requests after a key, as a step."""

        def read() -> list[tuple[UUID, int]]:
            with transaction(self.context.pool) as connection:
                rows = connection.execute(statement, (*after, BATCH)).fetchall()
            return [(cast(UUID, row[0]), int(row[1])) for row in rows]

        return self.step(read)

    def everything(self) -> None:
        """After an overrun of the names (`again`): every pull request one of them can have named, the open ones and
        then the ended ones whose kept view a review still changes, each as one an event named, in pages of `BATCH`
        from the first key to the last, so it holds no more than a page of them. What is named meanwhile is decided
        before the next one; what was decided since the walk began has no turn while its last decision was whole
        (`_count`), so those opened meanwhile, each named by its event, do not prolong it. After an error the other
        statement follows all the same, and the next pass goes on after the last turn (`_WALK`), or from the first one
        that was not whole (`_Walk.missed`), after `_retry` at the earliest; only a further overrun begins anew. Such a
        turn alone leaves the walk owed in the same way, without an error and with `_retry` from its end, so a decision
        that keeps failing is repeated every `RETRY_SECONDS` and the pass hands its worker back in between."""
        _begin_walk()
        walk = _WALK[0]
        if walk is None or _monotonic() < _walk_at():
            return
        _WALK_BEGAN[0] = _monotonic()
        failed: Exception | None = None
        for statement in tuple(walk.ranges):
            try:
                self._range(walk, statement)
            except Exception as error:
                if failed is not None:
                    LOG.error("evaluation.decide a range of the walk failed before another one", exc_info=failed)
                failed = error
            walk.again(statement)
        if failed is not None:
            _UNWALKED[0] += 1
            raise failed
        if walk.ranges:
            _UNWALKED[0] += 1
            _WALK_BEGAN[0] = _monotonic()
            return
        _WALK[0], _UNWALKED[0] = None, 0

    def _range(self, walk: _Walk, statement: str) -> None:
        """What is left of one statement of the `walk`. One of what the looks found goes before each read, since a page
        may have no turn: so the first of them waits for one read at most."""
        while True:
            self.late(one=True)
            found = self.page(statement, walk.ranges[statement])
            for key in found:
                walk.passed(key, statement, whole=self.turn(key, walk.decided, named=True))
            if len(found) < BATCH and statement not in walk.missed:
                del walk.ranges[statement]
            walk.decided = {key: lists for key, lists in walk.decided.items() if walk.ahead(key, lists)}
            self.decided.clear()  # the turns of the batch are over
            if len(found) < BATCH:
                return

    def end(self) -> None:
        """Step 4, the ended decisions."""
        over: set[UUID] = set()
        with transaction(self.context.pool) as connection:
            ended = end(connection, self.context.clock(), over)
        self.orgs |= over
        if ended:
            self.counted[ENDED] = self.counted.get(ENDED, 0) + ended

    def _tell_due(self) -> None:
        """Tell the pages when the last frame is `TELL_SECONDS` ago. Whatever of the pass takes time - a look, a step,
        the pause before a further sweep - begins only after this (`look`, `step`, `rests`) or `tell`, and a decision
        ends with it. So no order of them keeps a stored change longer than `TELL_SECONDS` after the last frame, or
        after the begin of the pass, and the one step that runs then, with the look beside it
        (`test_no_order_keeps_a_change_from_its_pages`)."""
        if _monotonic() - self.told_at >= TELL_SECONDS:
            self.tell()

    def tell(self) -> None:
        """Send the frame `pulls` of the organizations whose pages show something else since the last call, and begin
        the job that stores what holds their merges. Without one nothing is sent, and the next change waits no longer
        for that."""
        orgs, self.orgs = self.orgs, set()
        if orgs:
            self.told_at = _monotonic()
            frames.send(orgs)
            wake(HOLD_JOB)  # what holds the merge follows at once (`agent_hub.evaluation.hold`)

    def sweep(self, *, batch: bool) -> None:
        """It ages the stored views first (`age`), whose failure never stops the decisions. Every pull request is
        decided through `decide_switched`, those an event named first (`again`), then those whose view aged beside newer
        facts or whose facts can decide again, then the batch; what an event names meanwhile goes before the next one
        (`events`). Where more were named than are kept, every pull request follows (`everything`), with or without the
        batch. Without `batch` neither the batch follows nor, unless an event named an ended one, the end of the ended
        ones. Its tail decides what the looks found since, until nothing is left or a walk is owed (`_At.TAIL`); the
        time of the next batch counts from before it. What the tail of the last sweep left waits for the turns."""
        first, seen = self.next(_At.SWEEP, batch=batch)
        named = sorted(seen.named)
        if not self.switches.enabled(E93_AGENT_DB_AUTHORITY):
            return
        self.decided.clear()
        _begin_walk()  # before the first decision, so none of this sweep is repeated in the walk
        left, self.renewed = self.renewed, []
        rest = self.age(look=batch or seen.walks) if first is _Next.LOOK else []
        self.renewed[:0] = left
        for key in named:
            self.decide(key)
        self.tell()
        turns: list[tuple[UUID, int]] = []
        if batch:
            turns = self.page(_OPEN, _after[0])
            _after[0] = turns[-1] if len(turns) == BATCH else FIRST
        for key in dict.fromkeys(rest):
            self.found(key, _At.TURN)
        for key in turns:
            self.turn(key, self.decided, named=False)
        self.everything()
        if batch:
            _BATCH_AT[0] = _monotonic() + INTERVAL_SECONDS
        ends = batch
        while self.renewed or ends or self.over:
            self.late()
            if ends or self.over:
                ends = self.over = False
                self.step(self.end)
            if self.next(_At.TAIL)[0] is _Next.AGAIN:
                break  # the walk over every pull request and the batch end decisions too
        self.tell()


def sweep(context: Any, *, batch: bool = True) -> dict[str, int]:
    """One sweep of the job `evaluation.decide` (`_Pass.sweep`); the count of each outcome, empty while off."""
    work = _Pass(context)
    work.sweep(batch=batch)
    return work.counted
