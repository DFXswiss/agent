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

- the repository is no listed, coordinated core repository of the task's organization (`REPO`,
  `core_repo_listed_name`): `not_core`;
- the facts break the closed lists and limits (`agent_hub.records.store.check`): `review_facts` (run, passes, models),
  `findings_limit` (more than `MAX_FINDINGS`), `harm_missing` (a merge blocker without a harm of the closed list),
  `finding` (any other broken finding);
- the hub keeps no row of the pull request (`PULL`, key `core_pull_repo_id_number_key`): `not_kept`;
- the head is not the head the hub keeps for it: `stale_head`;
- the session's task has no link of the pull request (`hub.core_pull_task`, `core_pull_task_pull`, any role, as the
  hub ties every task that worked on, read or reviewed it): `not_reviewer`;
- a review record of the same run exists for the head (`store.review_recorded`, `pull_record_review`):
  `review_recorded`.

`not_core` and `not_kept` (`ACCEPTING`) refuse nothing: the hub keeps no row of the pull request, so it has nowhere to
store a record and the review stays a comment, as it was before this part. The verdict is decided as without the field
and, accepted, answers the reason (`review_record: {refused}`) so the session knows that no record was stored. Every
other reason (`REFUSING`) is about the facts the session named: the registration is `rejected` with `CODE`
(`params_invalid`) and answers its reason, so the session corrects them; nothing is stored. H3f decides after the
dedupe slot (`agent_hub.operations.register._decide`): a repetition of the same verdict under a new operation ID (the
runner's dedupe tag of repository, number, head and session) is the `duplicate` of the first, never `review_recorded`.
`open_todos_limit` is listed for the to-dos of `task_todos` (`REASONS`), which this part never opens.

`PULL` holds the pull request's row (`FOR NO KEY UPDATE`) to the end of the registration, after the task's row
(`agent_hub.tasks.store.lock_task`), the lock order of every writer of both: a second review record of the head waits
and then finds the first.

An accepted registration with a record writes, after the decision (`record`, in the registration's transaction): the
record and its findings (`store.insert_record`, which computes the counts per class and the pull request's merge
blockers), the comparison with the review comment of the same head and run when the reader keeps one
(`store.compare_with_comment`; a comment read later is compared by the reader, `store.compare_with_record`), and
answers `review_record: {accepted: true}`. Only while `records_decide` is also on - the record decides - it writes the
row of `hub.core_review` with the record as its source and the review columns of `hub.core_pull` from the records of
the run (`_review_columns`, the reader's rules of `agent_hub.pulls.rules` and `derive` with the hand-off's repository
facts); while it is off the comment decides, and a row from the record beside the comment's would count the review
twice.

The decision keeps what H3f decided (`outcome`): `accepted` for a stored record, else its reason, in the detail
`review_record` of the registration's audit row (`agent_hub.operations.steps.audit_step`, absent when H3f decided
nothing). A repetition answers exactly that (`field`), read with the audit row the repetition reads anyway: an earlier
check that refused with the same code named no reason of H3f and its repetition names none either, and a registration
accepted while the switch was off stored no record and answers without the field.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Annotated, Any, cast
from uuid import UUID

import psycopg
from pydantic import Field, StringConstraints

from agent_hub.auth.fields import Strict
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.features import PULL_RECORDS, RECORDS_DECIDE, Switches
from agent_hub.pulls import derive, handoff, rules
from agent_hub.records import lists, store

Connection = psycopg.Connection[Any]
TYPE = "review.verdict"
FIELD = "review_record"
CODE = "params_invalid"
ACCEPTED = "accepted"
"""`outcome` of a registration that stored its record."""
REASONS = (
    "not_core",
    "review_facts",
    "findings_limit",
    "harm_missing",
    "finding",
    "not_kept",
    "stale_head",
    "not_reviewer",
    "review_recorded",
    "open_todos_limit",
)
"""Every reason H3f names (module docstring), in the order they are checked; `open_todos_limit` only once the to-dos of
`task_todos` are opened from findings."""
ACCEPTING = ("not_core", "not_kept")
"""The reasons that store no record and refuse nothing: the verdict is accepted (module docstring)."""
REFUSING = tuple(reason for reason in REASONS if reason not in ACCEPTING)
"""The reasons that refuse the registration (`rejected` with `CODE`)."""
MAX_GIVEN_FINDINGS = 100
"""The most findings a registration may name: more than `lists.MAX_FINDINGS`, so the hub refuses a longer list with
its reason (`findings_limit`) instead of a malformed registration."""
AUTHOR_PREFIX = "record:"
"""`hub.core_review.author` of a row with the record as its source: the prefix and the giving session's ID."""

REPO = (
    "SELECT id FROM hub.core_repo WHERE org_id = %(org)s AND full_name = lower(%(repo)s) AND unlisted_at IS NULL"
    " AND coordinated"
)
"""The listed core repository of the organization by its name (`core_repo_listed_name`; the hub keeps the name in lower
case, as GitHub's names compare); one the hub reads only for the overview (`coordinated` false) is none, as every read
of a pull request and its records (`agent_hub.pulls.read`, `agent_hub.records.store.pull_of`) leaves it out."""
PULL = (
    "SELECT p.head_sha, EXISTS (SELECT 1 FROM hub.core_pull_task ct WHERE ct.repo_id = p.repo_id"
    " AND ct.number = p.number AND ct.task_id = %(task)s)"
    " FROM hub.core_pull p WHERE p.repo_id = %(repo)s AND p.number = %(number)s AND p.org_id = %(org)s"
)
"""The kept head of the pull request and whether the session's task has a link of it (key
`core_pull_repo_id_number_key`, then the links of the pull request by `core_pull_task_pull`)."""
PULL_HELD = PULL + " FOR NO KEY UPDATE OF p"
"""`PULL`, the row held to the end of the registration (module docstring)."""
REVIEW_ROW = (
    "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, record_id, run, head_sha, result, defects,"
    " model, model_read, author, at, read_at, blocks_merge) VALUES (%(id)s, %(org)s, %(repo)s, %(number)s, NULL,"
    " %(record)s, %(run)s, %(head)s, %(result)s, %(defects)s, %(model)s, true, %(author)s, %(at)s, %(at)s,"
    " %(blocks)s)"
)
"""The row of `hub.core_review` with the record as its source (only with `records_decide`, `_review_columns`)."""
RUN_ROWS = (
    "SELECT record_id, result, head_sha, at FROM hub.core_review WHERE repo_id = %s AND number = %s AND run = %s"
    " AND record_id IS NOT NULL"
)
"""The rows of a run with a record as their source (`core_review_number`, the review rows of one pull request)."""
REVIEW1_COLUMNS = (
    "UPDATE hub.core_pull SET review1_count = %(count)s, review1_result = %(result)s, review1_head_sha = %(head)s,"
    " class = %(class)s, counted = %(counted)s, merge_ready = %(merge_ready)s, release = %(release)s,"
    " review1_on_head = %(review1_on_head)s, review2_on_head = %(review2_on_head)s, read_at = %(now)s"
    " WHERE repo_id = %(repo)s AND number = %(number)s"
)
REVIEW2_COLUMNS = (
    "UPDATE hub.core_pull SET review2_count = %(count)s, review2_result = %(result)s, review2_head_sha = %(head)s,"
    " class = %(class)s, counted = %(counted)s, merge_ready = %(merge_ready)s, release = %(release)s,"
    " review1_on_head = %(review1_on_head)s, review2_on_head = %(review2_on_head)s, read_at = %(now)s"
    " WHERE repo_id = %(repo)s AND number = %(number)s"
)
"""The review columns of a run and the derived columns of `hub.core_pull` (key), as the reader writes them."""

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


class RecordFacts(Strict):
    """`review_record` of a registration of `review.verdict` (module docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]
    number: Annotated[int, Field(ge=1, le=2**31 - 1)]
    head_sha: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")]
    run: Annotated[int, Field(ge=1, le=2)]
    passes: Annotated[int, Field(ge=1, le=lists.MAX_PASSES)]
    models: Annotated[list[_MODEL], Field(min_length=1, max_length=lists.MAX_LANES)]
    findings: Annotated[list[GivenFinding], Field(max_length=MAX_GIVEN_FINDINGS)]

    def new_record(
        self, *, org: UUID, wg: UUID, repo: UUID, session: UUID, task: UUID, at: datetime
    ) -> store.NewRecord:
        """The record the hub stores. A finding's `reopens` is not passed on: opening and reopening to-dos from
        findings is the part of the switch `task_todos` (module docstring of `agent_hub.records.store`); it passes
        `todo_task` and the findings with their `reopens` to `store.insert_record` here."""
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
            findings=tuple(store.Finding(finding.cls, finding.harm) for finding in self.findings),
        )

    def given_findings(self) -> tuple[store.Finding, ...]:
        """The findings as given, each with its `reopens`, which the hub checks (`store.check`) before it decides."""
        return tuple(
            store.Finding(finding.cls, finding.harm, None if finding.reopens is None else UUID(finding.reopens))
            for finding in self.findings
        )


@dataclass(frozen=True)
class Decision:
    """The hub's decision on one review record: the reason of a refusal, or the record an accepted one stores."""

    reason: str | None = None
    record: store.NewRecord | None = None


def taken(switches: Switches) -> bool:
    """The hub decides review records (`pull_records` on)."""
    return switches.enabled(PULL_RECORDS)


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
) -> Decision | None:
    """The decision of check H3f (module docstring), None for every other type, for a registration without
    `review_record` and while `pull_records` is off."""
    if operation_type != TYPE or facts is None or not taken(switches):
        return None
    return _decide(connection, facts, org=org, wg=wg, task=task, session=session, now=now)


def _decide(  # noqa: PLR0911 - one check, its answers in their order
    connection: Connection,
    facts: RecordFacts,
    *,
    org: UUID,
    wg: UUID,
    task: UUID,
    session: UUID,
    now: datetime,
) -> Decision:
    repo = connection.execute(REPO, {"org": org, "repo": facts.repo}).fetchone()
    if repo is None:
        return Decision(reason="not_core")
    new = facts.new_record(org=org, wg=wg, repo=repo[0], session=session, task=task, at=now)
    try:
        # the findings with their `reopens`, so its rules hold (at most once, only on a `task_todo`); the record is
        # stored without them (`RecordFacts.new_record`)
        store.check(replace(new, findings=facts.given_findings()))
    except HubError as error:
        return Decision(reason=str((error.detail or {}).get("reason", "finding")))
    params = {"org": org, "repo": repo[0], "number": facts.number, "task": task}
    pull = connection.execute(PULL_HELD, params).fetchone()
    if pull is None:
        return Decision(reason="not_kept")
    if pull[0] != facts.head_sha:
        return Decision(reason="stale_head")
    if not pull[1]:
        return Decision(reason="not_reviewer")
    if store.review_recorded(connection, repo[0], facts.number, facts.head_sha, facts.run) is not None:
        return Decision(reason="review_recorded")
    return Decision(record=new)


def refusal(decision: Decision | None) -> tuple[str, str] | None:
    """The refusal of H3f as `(state, code)`, None when it passes or its reason refuses nothing (`ACCEPTING`)."""
    if decision is None or decision.reason is None or decision.reason in ACCEPTING:
        return None
    return "rejected", CODE


def outcome(decision: Decision | None, *, state: str, refused: bool) -> str | None:
    """What H3f decided for the registration's decision `state` (module docstring): its reason when H3f itself refused
    (`refused`), `ACCEPTED` for an accepted registration that stores its record, the reason of an accepted one that
    stores none (`ACCEPTING`); None when H3f decided nothing or another check decided."""
    if decision is None:
        return None
    if refused:
        return decision.reason
    if state != "accepted":
        return None
    return ACCEPTED if decision.record is not None else decision.reason


def field(found: str | None) -> dict[str, Any]:
    """The answer's field of an `outcome`, of the registration and of its repetition alike: `{"review_record":
    {"accepted": true}}`, `{"review_record": {"refused": <reason>}}`, empty for None."""
    if found is None:
        return {}
    if found == ACCEPTED:
        return {FIELD: {"accepted": True}}
    return {FIELD: {"refused": found}}


def record(connection: Connection, decision: Decision | None, *, switches: Switches, now: datetime) -> None:
    """Store the record of an accepted decision (module docstring); nothing for a decision without one."""
    if decision is None or decision.record is None:
        return
    # to-dos from findings (`task_todos`, a part of its own): it passes the task whose list a `task_todo` finding
    # opens (`todo_task`) and the findings with their `reopens` here; until then the findings are stored as rows only
    stored = store.insert_record(connection, decision.record)
    found = stored.record
    counts = found.counts or {}
    facts: store.ReviewFacts = (
        counts.get("merge_blocker", 0),
        counts.get("task_todo", 0),
        tuple(found.models or ()),
    )
    run = int(found.run or 0)
    store.compare_with_comment(connection, found.repo, found.number, found.head, run=run, record=facts)
    if switches.enabled(RECORDS_DECIDE):
        _review_columns(connection, found, facts, now)


def _review_columns(connection: Connection, found: store.Record, facts: store.ReviewFacts, now: datetime) -> None:
    """With `records_decide` (module docstring): the row of `hub.core_review` with the record as its source - result
    `no_defect` without a merge blocker or to-do, else `defects` with their count; the model of a Review 2 whose lanes
    all ran one model; for a Review 2 whether it blocks the merge (a merge blocker) - and the run's review columns and
    the derived columns of `hub.core_pull` from the run's rows with a record as their source, by the reader's rules
    (`rules.reviews`, `handoff.derived`). The columns stay as they are for a repository the hand-off no longer holds in
    effect (`handoff.listed_repo`: one a save of the overview setting or an unlisting committed after `REPO` read it);
    the pull request's row is the one `PULL_HELD` holds since the decision, and the hub deletes none."""
    blockers, todos, models = facts
    run = int(found.run or 0)
    defects = blockers + todos
    connection.execute(
        REVIEW_ROW,
        {
            "id": UUID(uuid7()),
            "org": found.org,
            "repo": found.repo,
            "number": found.number,
            "record": found.id,
            "run": run,
            "head": found.head,
            "result": "defects" if defects else "no_defect",
            "defects": defects,
            "model": models[0] if run == 2 and len(set(models)) == 1 else None,
            "author": f"{AUTHOR_PREFIX}{found.session}",
            "at": found.at,
            "blocks": blockers > 0 if run == 2 else None,
        },
    )
    repo = handoff.listed_repo(connection, found.repo)
    if repo is None:
        return
    old = cast(dict[str, Any], handoff.pull_row(connection, repo, found.number))
    rows = connection.execute(RUN_ROWS, (found.repo, found.number, run)).fetchall()
    comments = [rules.ReviewComment(0, run, row[2], row[1], row[3]) for row in rows]
    first, second = rules.reviews(comments)
    state = first if run == 1 else second
    row = {**old, f"review{run}_result": state.result, f"review{run}_head_sha": state.head}
    facts_of = derive.Facts(
        state=row["state"],
        draft=row["draft"],
        title=row["title"],
        labels=row["labels"],
        base=row["base"],
        head=row["head"],
        head_sha=row["head_sha"],
        mergeable=row["mergeable"],
        mergeable_current=row["mergeable_current"],
        ci=row["ci"],
        review1_result=row["review1_result"],
        review1_head_sha=row["review1_head_sha"],
        review2_result=row["review2_result"],
        review2_head_sha=row["review2_head_sha"],
    )
    derived = handoff.derived(facts_of, repo, row["author"], old)
    connection.execute(
        REVIEW1_COLUMNS if run == 1 else REVIEW2_COLUMNS,
        {
            **derived,
            "count": state.count,
            "result": state.result,
            "head": state.head,
            "now": now,
            "repo": found.repo,
            "number": found.number,
        },
    )
