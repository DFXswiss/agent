"""The review record of a `review.verdict` (docs/platform/pull-request-records.md, "How a review is recorded"; check
H3f of `agent_hub.operations.register`), behind the switch `pull_records`.

The parameters and the result of `review.verdict` are sealed for the hub. A session that gives a verdict with its
review's facts (`record` of the parameters: run, complete passes, the model number of each lane in lane order and per
finding its class, the harm of a merge blocker and the to-do it finds not done) has its runner name them in clear beside
the sealed parameters (`review_record` of the registration, `contracts/api/device-operations.request.json`, only toward
a hub of `limits.api` 12 or later): the repository as `owner/name`, the number, the head, run, passes, models and the
findings in their order. The hub never reads the sealed parameters; it counts the findings per class itself.

While `pull_records` is off the hub ignores the field: every registration is decided and answered as before. While it is
on, `decide` checks the field of a registration that passed the local checks, in this order, before anything is
written (ADR-1191: one statement by key or one bounded index range each, no call to GitHub):

- the repository is no listed, coordinated core repository of the task's organization (`REPO`, while
  `pull_records_all_repositories` is on `REPO_LISTED` in its place; `core_repo_listed_name`): `not_core`;
- the facts break the closed lists and limits (`agent_hub.records.store.check`): `review_facts` (run, passes, models),
  `findings_limit` (more than `MAX_FINDINGS`), `harm_missing` (a merge blocker without a harm of the closed list),
  `finding` (any other broken finding);
- the hub keeps no row of the pull request (`PULL_HELD`, key `core_pull_repo_id_number_key`): `not_kept`;
- the head is not the head the hub keeps for it: `stale_head` or `head_not_seen` ("A head the hub does not keep");
- the session's task has no link of the pull request (`hub.core_pull_task`, `core_pull_task_pull`, any role, as the
  hub ties every task that worked on, read or reviewed it): `not_reviewer`;
- the head adds nothing to its base by the reader's count of its changed files or by the kept facts of auto-merge, the
  newer of the two (`agent_hub.pulls.unchanged.known`), so there is nothing a review could pass: `no_change_yet`, for
  both runs, never while neither knows it of the head;
- a review record of the same run exists for the head (`store.review_recorded`, `pull_record_review`):
  `review_recorded`;
- last, after the to-dos of the findings (below), a Review 1 names a model none of its lanes ran (`RAN`, KONZEPT
  E-104): `review_model`. A lane is the session that gives the record or a direct child of it that worked, its model the
  one its device reported or the one it began with; while one is not known, or with more than `MAX_CHILDREN` children,
  nothing is refused. Review 1 runs the implementer's agent program, and so the model its record shows is one of it.

`not_core`, `not_kept` and `other_task` (`ACCEPTING`) refuse nothing. For the first two the hub keeps no row of the
pull request, so it has nowhere to store a record; for the third the row belongs to another task ("Outside the core
repositories"). After `not_core` the review stays a comment, after `other_task` only a record of the row's task or of an
admin's task counts, and after `not_kept` the session rules say what follows. The verdict is decided as without the
field and, accepted, answers the reason (`review_record: {refused}`) so the session
knows that no record was stored. Every other reason (`REFUSING`) is about
the facts the session named: the registration is `rejected` with `CODE` (`params_invalid`) and answers its reason, so
the session corrects them; nothing is stored. H3f decides after the dedupe slot
(`agent_hub.operations.register._decide`): a repetition of the same verdict under a new operation ID (the runner's
dedupe tag of repository, number, head and session) is the `duplicate` of the first, never `review_recorded`.

`PULL_HELD` holds the pull request's row (`FOR NO KEY UPDATE`) to the end of the registration, after the task's row
(`agent_hub.tasks.store.lock_task`), the lock order of every writer of both: a second review record of the head waits
and then finds the first.

**To-dos from findings** (switches `finding_classes` and `task_todos`, ADR-2294 point 6, `agent_hub.records.review`).
While both are on (`review.classes`), a `task_todo` finding of an accepted review record opens a to-do in the list of
the task responsible for the pull request (`hub.core_pull.responsible_task`; outside the core repositories the task of
its row, below), or opens the done to-do it names (`reopens`) again. The decision reads what the storage would check
before anything is written, so an accepted registration never meets a refusal of the storage. When a finding could
open a to-do (`review.opens`), the registration reads the responsible task by keys without a lock (`responsible`) and
holds its row with the session's task, both in one statement in the order of their IDs (`review.held_tasks`, at the
place the registration holds the session's task, `agent_hub.operations.register`); the decision then reads that
task's count of open to-dos and the named to-dos that are done to-dos of it (`review.todo_facts`), before the pull
request's row. The held row names the responsible task again (`PULL_RESPONSIBLE_HELD`, only then; every other path
holds it with `PULL_HELD` as before): when it is no longer the task read and held, the registration is
`503 unavailable` with `Retry-After` (`errors.busy`), nothing is stored, and the runner sends it again. After
`review_recorded` it refuses with `finding` a to-do to open again without a responsible task, of another task or not
done, and with `open_todos_limit` a list that would pass 200 open to-dos (`review.todo_refusal`). A pull request
without a responsible task keeps its `task_todo` findings in the record and opens nothing. With either switch off
the findings are stored without their `reopens`, nothing is read for them, and the statements are those of before the
switch. A repetition stores nothing again: the same
operation ID answers from its audit row, the same verdict under a new ID is the dedupe slot's `duplicate`, and a second
record of the run and head is `review_recorded`.

An accepted registration with a record writes, after the decision (`record`, in the registration's transaction): the
record, its findings and the to-dos they open (`records.review.store_review` with the task the decision held, which
calls `store.insert_record`; it computes the counts per class and the pull request's merge blockers and the to-dos it
left), and answers `review_record: {accepted: true}`; nothing compares the record with a review comment (one hard
switch, no comparison phase). While the switch `records_decide` is on, the record decides right after it is
stored, in the same transaction (`store.decide_review`, only in a listed coordinated repository): the row of
`hub.core_review` with the record as its source, the review columns of `hub.core_pull` from the records of the current
head and their change rows, and for a clean Review 1 the dispatch of the head's light checks as the flow's intent (only
while `hub_pr_orchestration` is on and the repository has a release chain); the frame `pulls` of the organization goes
out after the commit when the review columns changed, and the pull request goes into the reader's queue after the
commit when the review row was written (`agent_hub.pulls.signals.RECORDED`): the row moved its `changed_at`, nothing
on GitHub changed, and only the reader's next read lets the kept facts of the head be built fresh again, so the
sweep and the Ready decision no longer wait for a read by chance. The reader then parses no review comment into them
(`agent_hub.pulls.store.write_pull`). Off, the record writes no row of `hub.core_review` and no review column, which the
review comment alone keeps writing.

**The visual review as a record** (docs/platform/pull-request-records.md, "The visual review as a record"). A
`review.verdict` with the parameter `visual` (the visual review of screenshot baselines of ADR-1525, given by the
reviewing session) has its runner name `visual_record` (`VisualFacts`, only toward a hub of `limits.api` 13 or later):
repository, number, head, the reviewed head (`base_sha`), `approved` or `rejected`, its defects, the number of changed
baselines and their digest; the paths stay sealed. The kind has its own switch `pull_records_visual_review`: the record
is taken only while it and `pull_records` are on (`visual_taken`), and it decides while `records_decide` and the kind's
switch are on (`visual_decides`; both `agent_hub.records.kinds`); otherwise the field is ignored as while `pull_records`
is off. `decide_visual` checks it as a review record, in this order: `not_core`, `visual_facts` (`store.check_visual`:
the reviewed head is another full SHA, an approval names no defect and a rejection at least one, the limits of
`agent_hub.records.lists`), `not_kept`, `stale_head`, `not_reviewer`, `no_change_yet`. There is no `review_recorded`:
any number of visual records stand at a head, and the newest of a reviewed head decides (ADR-1525, a later rejection
withdraws an earlier approval); the operation's dedupe keeps one per session and head. An accepted one is stored by
`store.insert_record` (the one insert path of every kind, without a duplicate rule for this kind) and answers
`{accepted: true}`; while it decides (`visual_decides`) it answers `{accepted: true, decides: true}` (`DECIDES`): the
record alone counts, and the session posts no visual review comment.

A `github.comment` whose text is a visual review comment (`agent_cli.a38_visual`'s markers) has its runner name
`visual_comment` (`VisualComment`: repository and number, only toward a hub of `limits.api` 13 or later) beside the
sealed text; while the visual record decides (`visual_decides`, `decide_comment`), on a listed coordinated core
repository it is `rejected` with `CODE` and the reason `visual_recorded` (`review_record: {refused}` of the answer), so
no visual review comment is posted where the record decides. Otherwise, or for any other repository, it is decided as
without the field and answers none. Every answer of H3f is the field `review_record`, whichever form the registration
named.

**A comment without a record** (ADR-2925). What a task finds about a pull request is a note the hub keeps
(`agent_hub.records.notes`), no comment on GitHub. A `github.comment` whose text is no record, review or command has its
runner name `plain_comment` (`PlainComment`: repository and number, only toward a hub of `limits.api` 15 or later); on a
pull request of a listed coordinated core repository (`decide_plain`) it is `rejected` with `CODE` and the reason
`note_instead`, and nothing is posted. A comment on an issue, or in a repository whose own workflows read comments, is
decided as without the field.

Outside the core repositories (switch `pull_records_all_repositories`, acting only with `pull_records`,
`agent_hub.records.outside`): a repository the organization does not coordinate is decided against the row of
`hub.pull_record_pull` the registrations of `github.create_pull_request`, `github.push` and `github.rebase` wrote, in
the same order of reasons: a repository the organization lists only for the overview keeps its review comments
(`not_core`, its own workflows read them); the facts (`store.check`); no row, held `FOR NO KEY UPDATE` after the task
rows (`not_core`: accepted without a record, the review stays a comment); a session whose task is not the row's task
(`other_task`, accepted without a record as well, and the answer names the row's task); another head than the row's
(`stale_head` or `head_not_seen`, "A head the hub does not keep"); a head whose last read by the hub found no changed
file (`no_change_yet`, refused; a head the hub has not read yet is not held); a review record
of the run at the head (`store.review_recorded_outside`, `review_recorded`).

A task of an admin of the organization (`guard.giver`, the membership at the time of the registration) gives the record
of another task's pull request all the same (ADR-4405): GitHub lets an administrator's review count wherever the pull
request came from. The record is stored with the giving session and task, its to-dos open at the row's task, and it
decides as one of the row's task; the audit row names the row's task and the admin (`Decision.notes`).

While findings open to-dos (`review.classes`) a `task_todo` finding opens a to-do of the row's task by the path of
"To-dos from findings": `responsible` reads the row's
task (`review.RESPONSIBLE_OUTSIDE`, only after `review.RESPONSIBLE_LISTED` named no repository), the registration
holds it with the session's task, the decision reads its facts before the row and a row that names another task is
`errors.busy`. An accepted record names the row (`NewRecord.outside`), and its counts go into the row in the same
transaction (`store.insert_record`). The record decides nothing of Ready, CI or merge there: `record` calls no
`store.decide_review` and sends no frame `pulls`, which carries the core pull requests only. This step lands in two
pull requests, the second being #2399 (the prompts of the sessions); the owner decided that it goes first without the
hub's own access to those repositories, so a person marks Ready and merges there, and the hub's own way follows later
behind a switch of its own. While the switch is off such a repository answers `not_core` as before.

**A head the hub does not keep** (ADR-4405). The head the hub keeps may lag behind GitHub's, so another head alone
refuses nothing at once, and no verdict makes anybody read GitHub (KONZEPT E-93): it is decided by what the hub knows
and by the reads its background synchronizer makes anyway (`_outside_head`, `_core_head`).

- Outside the core repositories the hub first looks at what GitHub told it already: a webhook delivery or the reader of
  the covered repositories keeps GitHub's head of an open pull request (`hub.covered_pull`, ADR-4518). When that is the
  verdict's head, named later than every registration and read the row knows, the verdict waits for nothing
  (`outside.told_at`, one statement by keys), and an accepted one takes the head into the row (`outside.told`). It is
  GitHub's word and no device's, so it also outweighs an older observation that would answer `stale_head`.
  Known limit: a registration of an older push that reaches the hub after GitHub's time of the newer head, but before
  its verdict, is newer than that time, so the verdict waits as for a head the hub has not seen. That is the safe side.
- Outside the core repositories the registration may name a finished `github.get_pull_request` of the session's task
  that showed the verdict's head (`RecordFacts.read`). The hub proves by its own rows that it was a read of exactly this
  pull request and when it accepted it (`outside.READ`); the head is the word of the device, as the head of a registered
  push is. An accepted verdict takes it into the row by the rule of every read (`outside.seen`), and the hub's next read
  corrects it. This is the way for a repository the hub's App may not read.
- A read that named the head the row keeps already moves nothing. An accepted verdict keeps its time
  (`outside.confirm`), so an older read another verdict brings later, also one of another task, never moves the row
  back.
- Neither does a session's read older than the hub's newest read that showed a head, also one the hub before ADR-4405
  made (`outside._OBSERVED`). Such a read of the previous hub answers no `stale_head`: its verdict waits for the hub's
  next read as any other, and is `head_not_seen` without one.
- `stale_head` answers a verdict only when an observation of the hub's own that began after the verdict first came
  names another head: its read of the row (`head_read_at`), or a completed reconciliation of the core repository
  (`hub.core_repo.reconciled_at`).
- Until there is one the registration is `503 unavailable` with `Retry-After` (`Decision.again`): nothing of it is
  stored but when it first came (`agent_hub.records.awaited`, a row by its operation, so neither a restart nor other
  verdicts move the end of the wait), nothing waits inside the request, and the runner sends it again.
- `head_not_seen` answers the first repetition at or after `WAIT` since it first came, and at once where neither the hub
  reads the row nor the registration names a read that may still count: nobody the hub can rely on has named the head,
  which says nothing about it being outdated. Nothing is stored and no dedupe slot is held, so the same verdict given
  again is decided anew; with a read of the pull request that began `outside.GRACE` after the last registration it is
  taken.
- Both name the head the hub keeps, to a runner that reads it (`details`).

The waiting and the moved head are decided after the authorization and the dedupe slot (`refusal`): a refused verdict
and a repetition wait for nothing and move nothing, and `record` moves the head in the transaction of the accepted one,
whose audit row names the head the row left (`review_record_moved`).

The decision keeps what H3f decided (`outcome`): `accepted` for a stored record, else its reason, in the detail
`review_record` of the registration's audit row (`agent_hub.operations.steps.audit_step`, absent when H3f decided
nothing). A repetition answers exactly that (`field`), read with the audit row the repetition reads anyway: an earlier
check that refused with the same code named no reason of H3f and its repetition names none either, and a registration
accepted while the switch was off stored no record and answers without the field.

**One path for every kind.** Every record a registration names is decided, refused, kept and answered here, whichever
check decided it: H3f (this module's review and visual review records and the release record of
`agent_hub.operations.release_records`), H3g (`agent_hub.operations.local_ci_records`) and H3h
(`agent_hub.operations.notice_records`). A `Decision` names its field (`field`: the key of the registration, of its
answer and of the detail of its audit row, `ANSWERS`), the outcome an accepted one keeps (`accepted_as`) and whether its
reason refuses the registration (`refuses`, else every reason but `ACCEPTING` does); `misplaced` checks every field of
`RECORD_TYPES` against its types, `refusal`, `outcome`, `field` and `record` serve every kind, and a repetition answers
the one field its audit row keeps (`replayed`). Whether a kind is on is `agent_hub.records.kinds`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from pydantic import Field, StringConstraints

from agent_hub.auth.fields import Strict
from agent_hub.errors import HubError, busy
from agent_hub.features import PULL_RECORDS, Switches
from agent_hub.pulls import frames
from agent_hub.pulls import signals as pull_signals
from agent_hub.pulls.unchanged import NO_CHANGE_YET, known
from agent_hub.records import (
    awaited,
    guard,
    hub_records,
    kinds,
    lists,
    notes,
    outside,
    outside_hold,
    outside_light,
    outside_read,
    review,
    store,
)
from agent_hub.release import review_runs
from agent_hub.sessions.effects import Effects

Connection = psycopg.Connection[Any]
TYPE = "review.verdict"
COMMENT_TYPE = "github.comment"
"""The type of a comment whose registration may name a record of its own kind (H3g, H3f of a release record) or a
visual review comment the record replaces while it alone counts (`VisualComment`)."""
VISUAL_KIND = "visual_review"
FIELD = "review_record"
CODE = "params_invalid"
ACCEPTED = "accepted"
"""`outcome` of a registration that stored its record."""
DECIDES = "decides"
"""`outcome` of a registration that stored a visual review record while `records_decide` is on: the record alone
counts, and no visual review comment is posted."""
REASONS = (
    "not_core",
    "review_facts",
    "findings_limit",
    "harm_missing",
    "finding",
    "review_model",
    "visual_facts",
    "not_kept",
    "other_task",
    "stale_head",
    "head_not_seen",
    "not_reviewer",
    NO_CHANGE_YET,
    "review_recorded",
    "open_todos_limit",
    "visual_recorded",
    "note_instead",
)
"""Every reason H3f names (module docstring); the facts first, `finding` of a to-do to open again and
`open_todos_limit` after `review_recorded` (module docstring, "To-dos from findings", only while findings open to-dos,
`review.classes`), `review_model` of a Review 1 last; `visual_facts` only of a visual review record, `visual_recorded`
only of a visual review comment, `note_instead` only of a plain comment (`decide_plain`)."""
HEAD_NOTE, TASK_NOTE, ADMIN_NOTE = "review_record_head", "review_record_task", "review_record_admin"
MOVED_NOTE = "review_record_moved"
NOTES = (HEAD_NOTE, TASK_NOTE, ADMIN_NOTE, MOVED_NOTE)
"""The details of the registration's audit row beside the outcome (`Decision.notes`), in the order a repetition reads
them."""
SHOWN_NOTES = ((HEAD_NOTE, "head_sha"), (TASK_NOTE, "task_id"))
"""Those the answer to a verdict without a stored record names, each under its key (`field`)."""
OTHER_HEAD = ("stale_head", "head_not_seen")
"""The reasons of a verdict at another head than the kept one, whose answer names the kept one
(`Decision.kept_head`)."""
ACCEPTING = ("not_core", "not_kept", "other_task")
"""The reasons that store no record and refuse nothing: the verdict is accepted (module docstring)."""
REFUSING = tuple(reason for reason in REASONS if reason not in ACCEPTING)
"""The reasons that refuse the registration (`rejected` with `CODE`)."""
MAX_GIVEN_FINDINGS = 100
"""The most findings a registration may name: more than `lists.MAX_FINDINGS`, so the hub refuses a longer list with
its reason (`findings_limit`) instead of a malformed registration."""

REPO = (
    "SELECT id FROM hub.core_repo WHERE org_id = %(org)s AND full_name = lower(%(repo)s) AND unlisted_at IS NULL"
    " AND coordinated"
)
"""The listed core repository of the organization by its name (`core_repo_listed_name`; the hub keeps the name in lower
case, as GitHub's names compare); one the hub reads only for the overview (`coordinated` false) is none, as every read
of a pull request and its records (`agent_hub.pulls.read`, `agent_hub.records.store.pull_of`) leaves it out."""
REPO_LISTED = (
    "SELECT id, coordinated FROM hub.core_repo WHERE org_id = %(org)s AND full_name = lower(%(repo)s)"
    " AND unlisted_at IS NULL"
)
"""The listing of a repository of the organization by its name (`core_repo_listed_name`, the probe of `REPO`): its ID
and whether it is coordinated, no row when the organization does not list it. `decide` reads it in the place of `REPO`
only while `pull_records_all_repositories` is on, so one statement tells a coordinated core repository, one read only
for the overview and one the organization does not list at all apart; while the switch is off `REPO` is read."""
MAX_CHILDREN = 100
"""The most direct children of a reviewing session `RAN` judges by; a session with more is not judged. The read happens
while the pull request's row is held, so it never grows with the children a session ever had (KONZEPT E-87)."""
RAN = (
    "(SELECT true, model_id, bound_model_id FROM hub.session WHERE id = %(session)s)"
    " UNION ALL (SELECT first_working_at IS NOT NULL, model_id, bound_model_id FROM hub.session"
    " WHERE parent_session_id BETWEEN %(session)s AND %(session)s ORDER BY parent_session_id LIMIT %(children)s)"
)
"""The lanes of a review: the session that gives its record (primary key) and its direct children (`session_parent`), at
most one more than `MAX_CHILDREN`. The range with its order keeps the read in that index: with `=` and a limit
PostgreSQL scans the table once a session has thousands of children. Of each: whether it ever worked (the giving session
does), the model its device reported last and the one it was bound to, with which a session that worked began."""
PULL_HELD = guard.PULL + " FOR NO KEY UPDATE OF p"
"""The pull request's row as the one rule reads it (`agent_hub.records.guard.PULL`), held to the end of the registration
(module docstring)."""
PULL_RESPONSIBLE_HELD = (
    f"SELECT p.head_sha, {guard.LINKED}, p.responsible_task, {known('p')}"
    " FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.org_id = %(org)s"
    " FOR NO KEY UPDATE OF p"
)
"""`PULL_HELD` with the task responsible for the pull request, by the same key: only while findings open to-dos and a
finding of the record could open one (`_decide`), so the statement of every other path stays as it was."""

RECONCILED = "SELECT reconciled_at FROM hub.core_repo WHERE id = %s"
"""When the newest completed reconciliation of the core repository began (`agent_hub.pulls.reader`, primary key): every
open pull request GitHub listed with another head than the kept one was read and written since."""
WAIT = timedelta(minutes=3)
"""How long a verdict waits at least for an observation the hub makes anyway: an active row is read every minute and a
repository reconciled every one or five. It is no maximum of the elapsed time: nothing runs at the hub when it ends, and
the first repetition of the registration at or after it is decided. The runner takes the longer of `AGAIN_S` and its own
backoff (`agent_runner.operations.register.Registrar`, up to 30 s and a jitter of a fifth), so the decision comes up to
36 s later - after 196 s without jitter -, well within the 10 minutes it sends one registration again."""
AGAIN_S = 15
"""`Retry-After` of such a verdict in seconds, the shortest time to its next repetition."""

_NAME = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
_UUID7 = Annotated[
    str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
]
_MODEL = Annotated[str, StringConstraints(min_length=1, max_length=128)]
"""A model number of a lane; its form is the store's check (`store.MODEL_RE`, `review_facts`)."""


class GivenFinding(Strict):
    """One finding of `review_record`: its class, the harm of a merge blocker, and for a `task_todo` the done to-do it
    finds not done (`reopens`). The hub judges the class and the harm against its closed lists (`store.check`)."""

    cls: _NAME = Field(alias="class")
    harm: _NAME | None = None
    reopens: _UUID7 | None = None


class GivenRead(Strict):
    """A session's `github.get_pull_request` of the reviewed pull request and the head GitHub showed it."""

    operation_id: _UUID7
    head_sha: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]


class RecordFacts(Strict):
    """`review_record` of a registration of `review.verdict` (module docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]
    number: Annotated[int, Field(ge=1, le=2**31 - 1)]
    head_sha: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]
    run: Annotated[int, Field(ge=1, le=2)]
    passes: Annotated[int, Field(ge=1, le=lists.MAX_PASSES)]
    models: Annotated[list[_MODEL], Field(min_length=1, max_length=lists.MAX_LANES)]
    findings: Annotated[list[GivenFinding], Field(max_length=MAX_GIVEN_FINDINGS)]
    automerge_class: lists.AutomergeClass | None = None
    """The auto-merge class the review confirms, only from a runner toward a hub of `limits.api` 14 or later; None for
    none. A class outside the closed list is a malformed registration."""
    read: GivenRead | None = None
    """The newest read of the pull request by the session's task that the runner knows, only from a runner toward a hub
    of `limits.api` 21 or later; None without one."""
    details: Literal[True] | None = None
    """The runner reads the head and the task the answer names (`field`); from the same runners alone, because an older
    one refuses an answer with a field it does not know."""

    def new_record(
        self, *, org: UUID, wg: UUID, repo: UUID, session: UUID, task: UUID, at: datetime, todos: bool = False
    ) -> store.NewRecord:
        """The record the hub stores, its findings in their order: with their `reopens` while findings open to-dos
        (`todos`, `agent_hub.records.review.classes` and `given`), without them while they do not, so the record is
        stored as before the switches."""
        return store.NewRecord(
            org=org,
            wg=wg,
            repo=repo,
            number=self.number,
            kind="review",
            head=self.head_sha,
            session=session,
            task=task,
            at=at,
            run=self.run,
            passes=self.passes,
            models=tuple(self.models),
            findings=review.given(self.given_findings(), on=todos),
            automerge_class=self.automerge_class,
        )

    def given_findings(self) -> tuple[store.Finding, ...]:
        """The findings as given, each with its `reopens`, which the hub checks (`store.check`) before it decides."""
        return tuple(
            store.Finding(finding.cls, finding.harm, None if finding.reopens is None else UUID(finding.reopens))
            for finding in self.findings
        )


NOTICE_TYPES = frozenset({"github.update_issue", "github.update_pull_request"})
"""The types whose registration may name a session's notice record (check H3h, `agent_hub.operations.notice_records`),
which shares this module's decision, refusal, outcome and answer."""
NOTICE_FIELD = "notice_record"
LOCAL_CI_FIELD = "local_ci_record"
"""The field of a local CI record (H3g, `agent_hub.operations.local_ci_records`)."""
LOCAL_CI_ALONE = "recorded"
"""`outcome` of a local CI record stored while the record alone counts: the comment is not posted."""
RELEASE_FIELD = "release_record"
"""The field of a release record (H3f, `agent_hub.operations.release_records`)."""
RELEASE_ALONE = "alone"
"""`outcome` of a release record stored while the record alone counts: the comment is not posted."""
VISUAL_FIELD = "visual_record"
VISUAL_COMMENT_FIELD = "visual_comment"
"""The fields of a visual review record and of a visual review comment (H3f); both are answered and kept under
`review_record` (`FIELD`), as #2353 defined."""
PLAIN_COMMENT_FIELD = "plain_comment"
"""The field of a comment that is no record of any kind (ADR-2925, `decide_plain`), answered and kept under
`review_record` as well."""
RECORD_TYPES: Mapping[str, frozenset[str]] = {
    FIELD: frozenset({TYPE}),
    LOCAL_CI_FIELD: frozenset({COMMENT_TYPE}),
    NOTICE_FIELD: NOTICE_TYPES,
    RELEASE_FIELD: frozenset({COMMENT_TYPE}),
    VISUAL_FIELD: frozenset({TYPE}),
    VISUAL_COMMENT_FIELD: frozenset({COMMENT_TYPE}),
    PLAIN_COMMENT_FIELD: frozenset({COMMENT_TYPE}),
}
"""The fields of a registration that name a record, each with the types that take it (`misplaced`); a registration
names at most one of them."""
ANSWERS: Mapping[str, Mapping[str, Mapping[str, Any]]] = {
    FIELD: {ACCEPTED: {"accepted": True}, DECIDES: {"accepted": True, "decides": True}},
    LOCAL_CI_FIELD: {ACCEPTED: {"accepted": True}, LOCAL_CI_ALONE: {"accepted": True, "post": False}},
    NOTICE_FIELD: {ACCEPTED: {"accepted": True}},
    RELEASE_FIELD: {ACCEPTED: {"accepted": True, "post": True}, RELEASE_ALONE: {"accepted": True, "post": False}},
}
"""The answer of each field per outcome of a stored record (`field`); every other outcome is a reason, answered
`{"refused": <reason>}`. The order is the one of the audit details a repetition reads (`replayed`)."""


_REPO_NAME = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]
_NUMBER = Annotated[int, Field(ge=1, le=2**31 - 1)]
_SHA = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]
MAX_GIVEN_COUNT = 1000
"""The most defects or baselines a visual review record may name: more than the limits of `agent_hub.records.lists`,
so the hub refuses a larger count with its reason (`visual_facts`) instead of a malformed registration."""


class VisualFacts(Strict):
    """`visual_record` of a registration of `review.verdict`: the clear facts of a visual review record (module
    docstring, "The visual review as a record")."""

    repo: _REPO_NAME
    number: _NUMBER
    head_sha: _SHA
    base_sha: _SHA
    result: Literal["approved", "rejected"]
    defects: Annotated[int, Field(ge=0, le=MAX_GIVEN_COUNT)]
    files: Annotated[int, Field(ge=0, le=MAX_GIVEN_COUNT)]
    digest: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    details: Literal[True] | None = None
    """As of `RecordFacts`."""

    def visual(self) -> store.Visual:
        return store.Visual(self.base_sha, self.result, self.defects, self.files, self.digest)


class VisualComment(Strict):
    """`visual_comment` of a registration of `github.comment` whose text is a visual review comment (module
    docstring): the pull request it is posted on."""

    repo: _REPO_NAME
    number: _NUMBER


class PlainComment(Strict):
    """`plain_comment` of a registration of `github.comment` whose text is no record, no review and no command
    (module docstring, "A comment without a record"): the issue or pull request it is posted on."""

    repo: _REPO_NAME
    number: _NUMBER


@dataclass(frozen=True)
class Decision:
    """The hub's decision on the one record of a registration (module docstring, "One path for every kind"): the reason
    of a refusal, or what an accepted one stores - a record of `store` (`record`) or a session's notice record
    (`notice`) - with the field it decides (`field`), the outcome an accepted one keeps (`accepted_as`) and whether its
    reason refuses the registration (`refuses`; None: every reason but `ACCEPTING`)."""

    reason: str | None = None
    record: store.NewRecord | None = None
    field: str = FIELD
    accepted_as: str = ACCEPTED
    refuses: bool | None = None
    notice: hub_records.SessionNotice | None = None
    todo_task: UUID | None = None
    """The task whose list the `task_todo` findings of an accepted review record open (`review.todo_task_of`), held
    since the decision; None when none opens a to-do (module docstring, "To-dos from findings")."""
    run: review_runs.Run | None = None
    """The review a person started whose result the release record is (`agent_hub.release.review_runs`), held."""
    slotless: bool = False
    """The dedupe slot does not decide the registration (`agent_hub.operations.dedupe`): the comment of a started
    review's task, which the review itself keeps to one result (`agent_hub.operations.release_records`)."""
    kept_head: str | None = None
    """The head the hub keeps, of a verdict refused with a reason of `OTHER_HEAD`."""
    kept_task: UUID | None = None
    """The task the pull request belongs to when the verdict comes from another one: with `other_task`, and with a
    record an admin's task gave (`by_admin`)."""
    by_admin: UUID | None = None
    """The admin of the organization who owns the session's task, when that task gave the record of a pull request of
    another task."""
    again: awaited.Waiting | None = None
    """The verdict waits for the hub's next observation, and the runner sends the registration again (module docstring,
    "A head the hub does not keep")."""
    moved: tuple[str, datetime] | None = None
    """The head the row leaves for that of the record, and when the hub accepted the session's read that named the
    new one (`record`), or when GitHub named it (`told`)."""
    told: bool = False
    """Whether `moved` is the time GitHub named the head, which the hub held already (`outside.told_at`)."""
    confirmed: datetime | None = None
    """When the hub accepted the session's read that named the head of the record while the row kept it already, later
    than every read and registration the row knows it by (`record`); None without one."""

    def notes(self) -> dict[str, str]:
        """What the audit row keeps beside the outcome (`NOTES`), so a repetition answers the same."""
        found = {
            HEAD_NOTE: self.kept_head,
            TASK_NOTE: self.kept_task,
            ADMIN_NOTE: self.by_admin,
            MOVED_NOTE: None if self.moved is None else self.moved[0],
        }
        return {name: str(value) for name, value in found.items() if value is not None}


@dataclass(frozen=True)
class _Head:
    """What the hub knows of a verdict's head it does not keep (module docstring, "A head the hub does not keep"): the
    reason it is `refused` with (of `OTHER_HEAD`), while it waits the one it ends with (`again`), or None for a head the
    session's read, or GitHub's own word the hub holds (`told`), moves the row to (`began`)."""

    refused: str | None = None
    again: awaited.Waiting | None = None
    began: datetime | None = None
    told: bool = False


@dataclass(frozen=True)
class _Asked:
    """The registration that names another head than the hub keeps: its operation, organization, session's task, the
    hub's time and the switches."""

    operation: UUID
    org: UUID
    task: UUID
    now: datetime
    switches: Switches

    def since(self, connection: Connection) -> datetime:
        """When the verdict first came (`awaited.since`)."""
        return awaited.since(connection, self.operation, self.org, self.now)

    def waits(self) -> _Head:
        """The verdict goes on waiting."""
        return _Head("head_not_seen", again=awaited.Waiting(self.operation, self.org, self.now, AGAIN_S))


def misplaced(operation_type: str, local_check: str, named: Mapping[str, object | None]) -> str | None:
    """The pointer of a field of `RECORD_TYPES` the registration names out of place (`RegistrationRequest.check_form`):
    with a local check that did not pass, for a type that does not take it, or beside another one; None when every
    named field fits."""
    given = [name for name, facts in named.items() if facts is not None]
    for name in given:
        if local_check != "passed" or operation_type not in RECORD_TYPES[name]:
            return f"/{name}"
    return f"/{given[1]}" if len(given) > 1 else None


def taken(switches: Switches) -> bool:
    """The hub decides review records (`pull_records` on)."""
    return switches.enabled(PULL_RECORDS)


def visual_taken(switches: Switches) -> bool:
    """The hub stores visual review records (`pull_records` and `pull_records_visual_review` on, `kinds.stored`)."""
    return kinds.stored(switches, VISUAL_KIND)


def visual_decides(switches: Switches) -> bool:
    """The visual review record alone counts (`records_decide` and `pull_records_visual_review` on, `kinds.ends`)."""
    return kinds.ends(switches, VISUAL_KIND)


def responsible(
    connection: Connection, operation_type: str, facts: RecordFacts | None, *, switches: Switches, org: UUID
) -> UUID | None:
    """The task responsible for the reviewed pull request, whose row the registration holds together with the
    session's task, both in the order of their IDs (`review.held_tasks`; module docstring, "To-dos from findings"): only
    for a review record H3f takes (`taken`) whose findings open to-dos there (`review.responsible_of`, one statement by
    keys, no lock; while `pull_records_all_repositories` is on `review.RESPONSIBLE_LISTED` in its place, and after it
    `review.RESPONSIBLE_OUTSIDE` only for a repository the organization does not list at all); None without a statement
    otherwise."""
    if operation_type != TYPE or facts is None or not taken(switches):
        return None
    given = facts.given_findings()
    beyond = outside.on(switches)
    return review.responsible_of(
        connection, given, switches=switches, org=org, repo=facts.repo, number=facts.number, beyond=beyond
    )


def decide(
    connection: Connection,
    operation_type: str,
    facts: RecordFacts | None,
    *,
    switches: Switches,
    org: UUID,
    wg: UUID,
    task: UUID,
    session: UUID,
    now: datetime,
    operation: UUID,
    held: UUID | None = None,
) -> Decision | None:
    """The decision of check H3f (module docstring), None for every other type, for a registration without
    `review_record` and while `pull_records` is off. `operation` is the verdict's operation, by which a verdict that
    waits for a read of GitHub is known again. `held` is the responsible task the registration holds
    (`responsible`), None when it holds none. While `pull_records_all_repositories` is on `REPO_LISTED` is read in the
    place of `REPO`, so a repository the organization lists but does not coordinate needs no read more."""
    if operation_type != TYPE or facts is None or not taken(switches):
        return None
    beyond = outside.on(switches)
    repo = connection.execute(REPO_LISTED if beyond else REPO, {"org": org, "repo": facts.repo}).fetchone()
    todos = review.classes(switches)
    if repo is None and beyond:
        return _decide_outside(
            connection,
            facts,
            org=org,
            wg=wg,
            task=task,
            session=session,
            now=now,
            todos=todos,
            operation=operation,
            switches=switches,
            held=held,
        )
    if repo is None or (beyond and not repo[1]):
        return Decision(reason="not_core")  # also one read only for the overview: its workflows read review comments
    return _decide(
        connection,
        facts,
        repo=repo[0],
        org=org,
        wg=wg,
        task=task,
        session=session,
        now=now,
        todos=todos,
        operation=operation,
        switches=switches,
        held=held,
    )


def decide_visual(
    connection: Connection,
    operation_type: str,
    facts: VisualFacts | None,
    *,
    switches: Switches,
    org: UUID,
    wg: UUID,
    task: UUID,
    session: UUID,
    now: datetime,
    operation: UUID,
) -> Decision | None:
    """The decision of H3f on a visual review record (module docstring, "The visual review as a record"), None for
    every other type, for a registration without `visual_record` and unless `visual_taken`."""
    if operation_type != TYPE or facts is None or not visual_taken(switches):
        return None
    return _decide_visual(
        connection,
        facts,
        org=org,
        wg=wg,
        task=task,
        session=session,
        now=now,
        decides=visual_decides(switches),
        operation=operation,
        switches=switches,
    )


def decide_comment(
    connection: Connection, operation_type: str, facts: VisualComment | None, *, switches: Switches, org: UUID
) -> Decision | None:
    """The decision of H3f on a visual review comment (module docstring), None for every other type, for a
    registration without `visual_comment` and while the visual record does not decide (`visual_decides`)."""
    if operation_type != COMMENT_TYPE or facts is None:
        return None
    return _comment(connection, facts, decides=visual_decides(switches), org=org)


def _comment(connection: Connection, facts: VisualComment, *, decides: bool, org: UUID) -> Decision | None:
    """A visual review comment is refused (`visual_recorded`) on a listed coordinated core repository while the visual
    record decides (`decides`, module docstring); one statement by key (`REPO`), none while it does not."""
    if not decides:
        return None
    if connection.execute(REPO, {"org": org, "repo": facts.repo}).fetchone() is None:
        return None
    return Decision(reason="visual_recorded")


def decide_plain(
    connection: Connection, operation_type: str, facts: PlainComment | None, *, org: UUID
) -> Decision | None:
    """The decision on a comment without a record (module docstring), None for every other type, for a registration
    without `plain_comment` and for a number that is no pull request of a listed coordinated core repository
    (`agent_hub.records.notes.kept`, one statement by key)."""
    if operation_type != COMMENT_TYPE or facts is None or notes.kept(connection, org, facts.repo, facts.number) is None:
        return None
    return Decision(reason="note_instead")


def _decide_visual(
    connection: Connection,
    facts: VisualFacts,
    *,
    org: UUID,
    wg: UUID,
    task: UUID,
    session: UUID,
    now: datetime,
    decides: bool,
    operation: UUID,
    switches: Switches,
) -> Decision:
    """H3f of a visual review record (module docstring, "The visual review as a record")."""
    repo = connection.execute(REPO, {"org": org, "repo": facts.repo}).fetchone()
    if repo is None:
        return Decision(reason="not_core")
    new = store.NewRecord(
        org=org,
        wg=wg,
        repo=repo[0],
        number=facts.number,
        kind=VISUAL_KIND,
        head=facts.head_sha,
        session=session,
        task=task,
        at=now,
        visual=facts.visual(),
    )
    try:
        store.check(new)  # the complete record, its visual facts with it (`store._check`, `check_visual`)
    except HubError as error:
        return Decision(reason=str((error.detail or {}).get("reason", "visual_facts")))
    params = {"org": org, "repo": repo[0], "number": facts.number, "task": task}
    pull = connection.execute(PULL_HELD, params).fetchone()
    asked = _Asked(operation, org, task, now, switches)
    refused, head = _pull_refused(connection, pull, repo[0], facts, run=None, asked=asked)
    if refused is not None:
        return Decision(reason=refused, kept_head=_kept_head(refused, pull), again=head.again)
    return Decision(record=new, accepted_as=DECIDES if decides else ACCEPTED)


def _facts_refused(facts: RecordFacts, new: store.NewRecord) -> str | None:
    """The reason the facts break the closed lists and limits (`store.check`), None when they hold. The check runs
    once, on the complete record with the findings as given - each with its `reopens`, so its rules hold (at most once,
    only on a `task_todo`) also while the record is stored without them (`finding_classes` or `task_todos`
    off, `RecordFacts.new_record`)."""
    try:
        store.check(replace(new, findings=facts.given_findings()))
    except HubError as error:
        return str((error.detail or {}).get("reason", "finding"))
    return None


def _model_refused(connection: Connection, facts: RecordFacts, session: UUID) -> str | None:
    """`review_model` of a Review 1 that names a model no lane of it ran (`RAN`, module docstring); None for a Review 2,
    which names its model when it is requested, while the model of a lane that worked is not known, and for a session
    with more than `MAX_CHILDREN` children. A child that never worked, as a failed start, ran no model: its binding says
    nothing, and its missing model keeps nothing open."""
    if facts.run != 1:
        return None
    found = connection.execute(RAN, {"session": session, "children": MAX_CHILDREN + 1}).fetchall()
    lanes = [models for worked, *models in found if worked]
    if not lanes or len(found) > MAX_CHILDREN + 1 or any(reported is None for reported, _bound in lanes):
        return None
    ran = {model for models in lanes for model in models}
    return None if ran.issuperset(facts.models) else "review_model"


_KNOWN = _Head()


def _pull_refused(
    connection: Connection,
    pull: tuple[Any, ...] | None,
    repo: UUID,
    facts: RecordFacts | VisualFacts,
    *,
    run: int | None,
    asked: _Asked,
) -> tuple[str | None, _Head]:
    """The reason the pull request's row (`PULL_HELD` or `PULL_RESPONSIBLE_HELD`) refuses a review record of `run` or a
    visual one (`run` None), in the order of the reasons (module docstring): no row is `not_kept`, another head than the
    one of `facts` a reason of `OTHER_HEAD` (`_core_head`; until the hub's own reconciliation decides, the verdict
    waits, `_Head`), then the one rule of a record that counts (`agent_hub.records.guard.core`); None when the row takes
    it."""
    if pull is None:
        return "not_kept", _KNOWN
    if pull[0] != facts.head_sha:
        head = _core_head(connection, repo, asked)
        return head.refused, head
    return guard.core(connection, pull, repo, facts.number, head=facts.head_sha, run=run), _KNOWN


def _decide(
    connection: Connection,
    facts: RecordFacts,
    *,
    repo: UUID,
    org: UUID,
    wg: UUID,
    task: UUID,
    session: UUID,
    now: datetime,
    todos: bool,
    operation: UUID,
    switches: Switches,
    held: UUID | None = None,
) -> Decision:
    """H3f for a listed coordinated core repository `repo` (module docstring). While findings open to-dos (`todos`,
    `review.classes`) the facts of their to-dos are read of the responsible task the registration holds (`held`,
    `responsible`) before the pull request's row is held (`review.todo_facts`), and judged after `review_recorded`
    (`review.todo_refusal`)."""
    new = facts.new_record(org=org, wg=wg, repo=repo, session=session, task=task, at=now, todos=todos)
    refused = _facts_refused(facts, new)
    if refused is not None:
        return Decision(reason=refused)
    found = review.todo_facts(connection, new.findings, org=org, responsible=held) if todos else review.NO_TASK
    params = {"org": org, "repo": repo, "number": facts.number, "task": task}
    watched = todos and review.opens(new.findings)
    pull = connection.execute(PULL_RESPONSIBLE_HELD if watched else PULL_HELD, params).fetchone()
    if watched and pull is not None and pull[2] != held:
        # the responsible task changed after it was read without a lock (`responsible`): the held row names another
        # one, so nothing is written on stale facts and the runner sends the registration again (`errors.busy`)
        raise busy()
    asked = _Asked(operation, org, task, now, switches)
    refused, head = _pull_refused(connection, pull, repo, facts, run=facts.run, asked=asked)
    if refused is None:
        refused = review.todo_refusal(new.findings, found) or _model_refused(connection, facts, session)
    if refused is not None:
        return Decision(reason=refused, kept_head=_kept_head(refused, pull), again=head.again)
    return Decision(record=new, todo_task=review.todo_task_of(new.findings, found))


def _kept_head(refused: str, pull: tuple[Any, ...] | None) -> str | None:
    """The head the hub keeps of a core pull request, which the answer to a reason of `OTHER_HEAD` names; None for
    another reason."""
    return str(pull[0]) if refused in OTHER_HEAD and pull is not None else None


def _decide_outside(
    connection: Connection,
    facts: RecordFacts,
    *,
    org: UUID,
    wg: UUID,
    task: UUID,
    session: UUID,
    now: datetime,
    todos: bool,
    operation: UUID,
    switches: Switches,
    held: UUID | None = None,
) -> Decision:
    """H3f for a repository the organization does not list at all, while `pull_records_all_repositories` is on (module
    docstring, "Outside the core repositories"). While findings open to-dos (`todos`) a `task_todo` finding opens a
    to-do of the task of the pull request's row, on the path of a core repository (`_decide`): the registration holds
    that task (`held`, `responsible`), its facts are read before the row is held (`review.todo_facts`), the held row
    names its task again - another one than the task held is `errors.busy` -, and they are judged after
    `review_recorded` (`review.todo_refusal`)."""
    # `store.check` reads no repository: the row is read after the facts, in the order of the reasons; `repo=task` is
    # a placeholder for that check only, never stored (the stored record names the row, below)
    placeholder = facts.new_record(org=org, wg=wg, repo=task, session=session, task=task, at=now, todos=todos)
    refused = _facts_refused(facts, placeholder)
    if refused is not None:
        return Decision(reason=refused)
    found = review.todo_facts(connection, placeholder.findings, org=org, responsible=held) if todos else review.NO_TASK
    pull = outside.held(connection, org, facts.repo, facts.number)
    if todos and review.opens(placeholder.findings) and (None if pull is None else pull.task) != held:
        # the row's task changed after it was read without a lock (`responsible`): nothing is written on stale facts,
        # and the runner sends the registration again (`errors.busy`), as on a core repository
        raise busy()
    if pull is None:
        return Decision(reason="not_core")
    # another task's pull request: only a task of an admin of the organization gives its record as well (ADR-4405)
    given = guard.giver(connection, pull, org=org, task=task)
    if given.refused is not None:
        return Decision(reason=given.refused, kept_task=pull.task)
    refused, head = _outside_refused(connection, pull, given, facts, _Asked(operation, org, task, now, switches))
    if refused is None:
        refused = review.todo_refusal(placeholder.findings, found) or _model_refused(connection, facts, session)
    if refused is not None:
        return Decision(reason=refused, kept_head=pull.head if refused in OTHER_HEAD else None, again=head.again)
    new = facts.new_record(org=org, wg=wg, repo=pull.id, session=session, task=task, at=now, todos=todos)
    return Decision(
        record=replace(new, outside=True),
        todo_task=review.todo_task_of(placeholder.findings, found),
        kept_task=None if given.admin is None else pull.task,
        by_admin=given.admin,
        moved=None if head.began is None else (pull.head, head.began),
        told=head.told,
        confirmed=None if head.began is not None else _confirmed(connection, pull, facts, org=org, task=task),
    )


def _confirmed(
    connection: Connection, pull: outside.Held, facts: RecordFacts, *, org: UUID, task: UUID
) -> datetime | None:
    """The time of the session's read that named the head of `facts` the row keeps already (`outside.confirming`), when
    it is newer than what the row knows; no statement for a verdict without such a read."""
    if facts.read is None or facts.read.head_sha != pull.head:
        return None
    began = outside.confirming(connection, pull.id, facts.read.operation_id, org=org, task=task)
    return began if began is not None and began > pull.newest else None


def _outside_refused(
    connection: Connection, pull: outside.Held, given: guard.Giver, facts: RecordFacts, asked: _Asked
) -> tuple[str | None, _Head]:
    """The reason the row of a pull request outside the core repositories (`outside.held`) takes no review record of
    the head and run of `facts`, in the order of the reasons (module docstring, "Outside the core repositories"):
    another head than the row's a reason of `OTHER_HEAD` (`_outside_head`), then the one rule of a record that counts
    (`agent_hub.records.guard.outside`); None when the row takes it. A head that is not outdated and that the hub's
    newest read found without a change waits for nothing: that rule refuses it."""
    head = _KNOWN if pull.head == facts.head_sha else _outside_head(connection, pull, facts, asked)
    if head.refused == "head_not_seen" and pull.no_change(facts.head_sha):
        head = _KNOWN
    if head.refused is not None:
        return head.refused, head
    return guard.outside(connection, pull, given, facts.head_sha, facts.run), head


def _outside_head(connection: Connection, pull: outside.Held, facts: RecordFacts, asked: _Asked) -> _Head:
    """What the hub knows of the head `facts` names while the row keeps another one (module docstring, "A head the hub
    does not keep"); nothing is written. Taken first when GitHub named this head after everything the row knows
    (`outside.told_at`), unless the hub read the pull request as merged. `stale_head` once a read of the hub that began
    after the verdict first came named the row's head, or the hub read the pull request as merged at another one. Taken
    with a session's read that moves the row. Else it waits, until the first repetition at or after `WAIT`, while the
    hub reads the row or the read the registration names may still end, and then it is `head_not_seen`."""
    named_at = None if pull.state == "merged" else outside.told_at(connection, pull.id, facts.head_sha)
    if named_at is not None and pull.newest < named_at:
        return _Head(began=named_at, told=True)
    since = asked.since(connection)
    if pull.named != facts.head_sha and (
        pull.state == "merged" or (pull.head_read_at is not None and pull.head_read_at >= since)
    ):
        return _Head("stale_head")
    named = facts.read is not None and facts.read.head_sha == facts.head_sha
    began = (
        outside.read_of(connection, pull.id, facts.read.operation_id, org=asked.org, task=asked.task)
        if facts.read is not None and named
        else None
    )
    if began is not None and pull.moves(began):
        return _Head(began=began)
    reads = outside_read.acting(asked.switches) and outside_read.readable(pull, asked.now)
    if (reads or (named and began is None)) and asked.now - since < WAIT:
        return asked.waits()
    return _Head("head_not_seen")


def _core_head(connection: Connection, repo: UUID, asked: _Asked) -> _Head:
    """What the hub knows of a head that is not the one the row of the core pull request keeps (module docstring, "A
    head the hub does not keep"): `stale_head` once a reconciliation that began after the verdict first came left the
    row at its head, `head_not_seen` at the first repetition at or after `WAIT`."""
    since = asked.since(connection)
    row = connection.execute(RECONCILED, (repo,)).fetchone()
    if row is not None and row[0] is not None and row[0] >= since:
        return _Head("stale_head")
    return _Head("head_not_seen") if asked.now - since >= WAIT else asked.waits()


def refusal(decision: Decision | None) -> tuple[str, str] | None:
    """The refusal of the record's check as `(state, code)`, None when it passes or its reason refuses nothing
    (`Decision.refuses`, else `ACCEPTING`). A verdict that waits for the hub's next read (`Decision.again`) raises
    `awaited.Waits` here, after the authorization and the dedupe slot: the transaction and the slot go back."""
    if decision is None or decision.reason is None:
        return None
    if decision.again is not None:
        raise awaited.Waits(decision.again)
    refuses = decision.reason not in ACCEPTING if decision.refuses is None else decision.refuses
    return ("rejected", CODE) if refuses else None


def outcome(decision: Decision | None, *, state: str, refused: bool) -> str | None:
    """What the record's check decided for the registration's decision `state` (module docstring): its reason when it
    itself refused (`refused`), the decision's `accepted_as` for an accepted registration that stores its record, the
    reason of an accepted one that stores none (`ACCEPTING`); None when it decided nothing or another check decided."""
    if decision is None:
        return None
    if refused:
        return decision.reason
    if state != "accepted":
        return None
    stores = decision.record is not None or decision.notice is not None
    return decision.accepted_as if stores else decision.reason


def field(
    found: str | None, name: str = FIELD, notes: Mapping[str, str | None] | None = None, *, details: bool = False
) -> dict[str, Any]:
    """The answer's field `name` of an `outcome`, of the registration and of its repetition alike: the answer of a
    stored record (`ANSWERS`, for example `{"review_record": {"accepted": true}}`), `{name: {"refused": <reason>}}`,
    empty for None. To a runner that reads them (`details`, `RecordFacts.details`) a reason also names the head the hub
    keeps (`head_sha`) and the task the pull request belongs to (`task_id`), where the audit row keeps them
    (`notes`)."""
    if found is None:
        return {}
    answer = ANSWERS.get(name, {}).get(found)
    if answer is not None:
        return {name: dict(answer)}
    shown = notes if details and notes is not None else {}
    return {name: {"refused": found} | {key: value for note, key in SHOWN_NOTES if (value := shown.get(note))}}


def replayed(
    kept: Mapping[str, str | None], notes: Mapping[str, str | None] | None = None, *, details: bool = False
) -> dict[str, Any]:
    """The answer's field of a repetition: the one field of `ANSWERS` its audit row keeps (`kept`, by field), with what
    it keeps beside it (`notes`, `field`); empty when it keeps none."""
    return next((field(found, name, notes, details=details) for name, found in kept.items() if found is not None), {})


def record(
    connection: Connection, decision: Decision | None, *, switches: Switches, now: datetime, effects: Effects
) -> None:
    """Store the record of an accepted decision (module docstring); nothing for a decision without one. It writes the
    record, its findings, the to-dos they open while findings open to-dos (`records.review.store_review`,
    "To-dos from findings") and the counts, and while `records_decide` is on the record decides (`store.decide_review`):
    the frame `pulls` of the organization goes out after the commit (`effects`) when the review columns changed, and the
    signal `pulls.recorded` puts the pull request into the reader's queue when its review row was written; nothing
    compares it with a review comment. A record of another kind writes its row alone (`store.insert_record`)
    and decides nothing, but the release record of a review a person started (`Decision.run`) is that review's result
    and sends the frame `pulls` as well; a session's notice record (H3h) is one statement
    (`hub_records.SessionNotice.store`)."""
    if decision is None:
        return
    if decision.notice is not None:
        decision.notice.store(connection)
        return
    if decision.record is None:
        return
    if decision.record.kind != "review":
        kept = store.insert_record(connection, decision.record).record
        if decision.run is not None and kept.release is not None and kept.session is not None:
            review_runs.finish(
                connection,
                decision.run,
                passed=kept.release.outcome == "pass",
                findings=kept.release.findings,
                record=kept.id,
                session=kept.session,
                now=now,
            )
            effects.org_frame(kept.org, frames.FRAME, {"org_id": str(kept.org)})
        return
    if decision.moved is not None:
        # the row takes the head of the session's read, or the one GitHub named, before the record is stored there, so
        # its counts are the row's
        given, take = decision.record, outside.told if decision.told else outside.seen
        take(connection, given.repo, given.head, began=decision.moved[1])
    elif decision.confirmed is not None:
        # the row keeps this head already: only how late a session's read named it, so no older read moves it back
        outside.confirm(connection, decision.record.repo, decision.record.head, began=decision.confirmed)
    # the review record with the to-dos of its findings (`records.review.store_review`): while findings open to-dos
    # (`review.classes`) the task the registration held (`todo_task`, None when no finding opens a to-do) and the
    # findings with their `reopens`; off neither, and the statements are those of before the switches
    stored = review.store_review(connection, decision.record, switches=switches, todo_task=decision.todo_task)
    found = stored.record
    if found.outside:
        # outside the core repositories (`pull_records_all_repositories`) the review is stored as a record only: no
        # decision of the hub (`store.decide_review` coordinates nothing there); the frame `pulls` goes out when the
        # head it names changed the hold the page shows (`outside_hold`). By the owner's decision
        # the step goes first without the hub's own access to those repositories: a person marks Ready and merges
        # there, and the hub's own way follows later behind a switch of its own. With the switch
        # `pull_records_outside_hub` a clean Review 1 record of the row's head marks the hub's start of its light checks
        # (`outside_light.mark`, one statement by the row's primary key); off it writes nothing
        outside_light.mark(connection, found, switches=switches, now=now)
        outside_hold.tell(connection, effects)
        # its task is now one that worked on the pull request, so an `off` of its link may hold it; and it may have
        # finished a head without any check, whose hold the same job writes (`outside_merge.finished_later`); the signal
        # also wakes the hub's read, for which the record made the row due (`records.signals`)
        effects.signal(outside_hold.FOLLOW_SIGNAL)
        return
    # the record decides (switch `records_decide`, a listed coordinated repository): the row of `hub.core_review` with
    # the record as its source and the review columns of `hub.core_pull`, in this transaction; off it writes nothing and
    # nothing below follows
    decided = store.decide_review(connection, stored, switches=switches, now=now)
    if decided.changed:
        effects.org_frame(found.org, frames.FRAME, {"org_id": str(found.org)})
    if decided.read:
        # the review row made the kept facts of the head stale and nothing on GitHub changed: after the commit the
        # pull request goes into the central reader's queue, nothing more in this request (`pulls.signals.RECORDED`)
        effects.signal(pull_signals.RECORDED, repo_id=found.repo, number=found.number)
