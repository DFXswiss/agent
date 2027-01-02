"""The to-dos of a review record's findings, decided without a database (`agent_hub.records.review`, check H3f of
`agent_hub.operations.review_records`, ADR-2294 point 6).

The light check `platform-pr-check` runs no PostgreSQL, so the decisions that need none are pure functions of the
given facts and are tested here with a double of the connection that answers each statement from a table and keeps
their order: which findings open or reopen what (`given`, `opens`, `todo_task_of`), the refusals of H3f that the storage
would otherwise raise after the decision (`todo_refusal`), the four states of the switches `finding_classes` and
`task_todos` (`classes`) and the record and its findings in them (`RecordFacts.new_record`), the lock order (the two
task rows in the order of their IDs, `held_tasks` and `taskstate.lock_tasks`, read without a lock before, and the pull
request's row after them), the statements of the decision and what `record` hands to `store_review`, and outside the
core repositories the same path for the task of the pull request's row with the reasons of that row (#2434). The file is
listed in `tests/platform/light-consistency.json`; the paths through PostgreSQL are
`tests/platform/hub/records/test_review.py` and `tests/platform/hub/operations/test_review_records.py`.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.audit.chain import WAIT_AUDIT_LOCK
from agent_hub.automerge import admins
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.operations import review_records
from agent_hub.records import awaited, lists, outside, review, store
from agent_hub.records.store import Finding
from agent_hub.sessions import taskstate
from agent_hub.sessions.effects import Effects

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
ORG = UUID("0193002d-0000-7000-8000-000000000001")
WG = UUID("0193002d-0000-7000-8000-000000000002")
REPO = UUID("0193002d-0000-7000-8000-000000000003")
TASK = UUID("0193002d-0000-7000-8000-000000000004")
SESSION = UUID("0193002d-0000-7000-8000-000000000005")
RESPONSIBLE = UUID("0193002d-0000-7000-8000-000000000006")
DONE_TODO = UUID("0193002d-0000-7000-8000-000000000007")
OTHER_TODO = UUID("0193002d-0000-7000-8000-000000000008")
OPERATION = UUID("0193002d-0000-7000-8000-00000000000a")
OUTSIDE_PULL = UUID("0193002d-0000-7000-8000-000000000009")
"""The row of `hub.pull_record_pull` of a pull request outside the core repositories."""
HEAD = "a" * 40
ON = Switches("dev", frozenset({features.PULL_RECORDS, features.TASK_TODOS, features.FINDING_CLASSES}))
OFF = Switches("dev", frozenset({features.PULL_RECORDS, features.TASK_TODOS}))
LOWER = UUID("0193002d-0000-7000-8000-000000000000")
"""A task whose ID sorts before the session's task (`TASK`); `RESPONSIBLE` sorts after it."""


class Many(list[Any]):
    """Several rows as the answer of one statement of `Connection`."""


@dataclass
class Rows:
    row: Any

    def fetchone(self) -> Any:
        return self.row

    def fetchall(self) -> list[Any]:
        if isinstance(self.row, Many):
            return self.row
        return [] if self.row is None else [self.row]


@dataclass
class Connection:
    """A double of a connection: each statement answers the row of `answers` (None when absent), and `sent` keeps the
    statements in their order."""

    answers: Mapping[str, Any] = field(default_factory=dict)
    sent: list[str] = field(default_factory=list)

    def execute(self, statement: str, params: Any = None) -> Rows:
        self.sent.append(statement)
        return Rows(self.answers.get(statement))

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield


def facts(*findings: dict[str, Any], run: int = 1) -> review_records.RecordFacts:
    return review_records.RecordFacts.model_validate(
        {
            "repo": "invented-org/invented-core",
            "number": 7,
            "head_sha": HEAD,
            "run": run,
            "passes": 2,
            "models": ["model-a", "model-b"],
            "findings": list(findings),
        }
    )


TODO = {"class": "task_todo"}
REOPEN = {"class": "task_todo", "reopens": str(DONE_TODO)}
BLOCKER = {"class": "merge_blocker", "harm": "regression"}
HINT = {"class": "hint"}


# ------------------------------------------------------------------------------------------- the pure decisions


def test_the_findings_keep_their_reopens_only_while_the_switch_is_on() -> None:
    given = (Finding("task_todo", None, DONE_TODO), Finding("hint"))
    assert review.given(given, on=True) == given
    assert review.given(given, on=False) == (Finding("task_todo"), Finding("hint"))
    record = facts(REOPEN, HINT)
    new_on = record.new_record(org=ORG, wg=WG, repo=REPO, session=SESSION, task=TASK, at=NOW, todos=True)
    new_off = record.new_record(org=ORG, wg=WG, repo=REPO, session=SESSION, task=TASK, at=NOW, todos=False)
    assert new_on.findings == given
    assert new_off.findings == (Finding("task_todo"), Finding("hint"))
    # the check of the facts runs once on the findings as given, in both states
    assert review_records._facts_refused(record, new_off) is None


def test_only_a_task_todo_opens_anything() -> None:
    assert review.opens([Finding("task_todo")])
    assert not review.opens([Finding("merge_blocker", "data"), Finding("hint")])
    assert not review.opens([])
    assert review.reopened([Finding("task_todo", None, DONE_TODO), Finding("task_todo")]) == [DONE_TODO]


@pytest.mark.parametrize(
    ("findings", "found", "reason"),
    [
        # a pull request without a responsible task: the finding stays in the record and opens nothing
        ([Finding("task_todo")], review.NO_TASK, None),
        # ... and a to-do to open again has no task to hold it
        ([Finding("task_todo", None, DONE_TODO)], review.NO_TASK, "finding"),
        # a done to-do of the responsible task opens again
        ([Finding("task_todo", None, DONE_TODO)], review.TodoFacts(RESPONSIBLE, 3, 1), None),
        # one of another task, a missing one or one not done counts no done to-do of the responsible task
        ([Finding("task_todo", None, DONE_TODO)], review.TodoFacts(RESPONSIBLE, 3, 0), "finding"),
        (
            [Finding("task_todo", None, DONE_TODO), Finding("task_todo", None, OTHER_TODO)],
            review.TodoFacts(RESPONSIBLE, 3, 1),
            "finding",
        ),
        # the limit of open to-dos, a to-do opened again counting as one more open
        ([Finding("task_todo")], review.TodoFacts(RESPONSIBLE, lists.MAX_OPEN_TODOS - 1), None),
        ([Finding("task_todo")] * 2, review.TodoFacts(RESPONSIBLE, lists.MAX_OPEN_TODOS - 1), "open_todos_limit"),
        (
            [Finding("task_todo", None, DONE_TODO)],
            review.TodoFacts(RESPONSIBLE, lists.MAX_OPEN_TODOS, 1),
            "open_todos_limit",
        ),
        # a full list holds no record that opens nothing
        ([Finding("hint")], review.TodoFacts(RESPONSIBLE, lists.MAX_OPEN_TODOS), None),
    ],
)
def test_the_refusals_are_those_the_storage_would_raise(
    findings: list[Finding], found: review.TodoFacts, reason: str | None
) -> None:
    assert review.todo_refusal(findings, found) == reason


def test_the_task_of_the_todos() -> None:
    held = review.TodoFacts(RESPONSIBLE, 0)
    assert review.todo_task_of([Finding("task_todo")], held) == RESPONSIBLE
    assert review.todo_task_of([Finding("hint")], held) is None
    assert review.todo_task_of([Finding("task_todo")], review.NO_TASK) is None


@pytest.mark.parametrize(
    ("named", "opens"),
    [
        (frozenset({features.FINDING_CLASSES, features.TASK_TODOS}), True),
        (frozenset({features.FINDING_CLASSES}), False),
        (frozenset({features.TASK_TODOS}), False),
        (frozenset(), False),
    ],
)
def test_findings_open_todos_only_while_both_switches_are_on(named: frozenset[str], opens: bool) -> None:
    switches = Switches("dev", frozenset({features.PULL_RECORDS}) | named)
    assert review.classes(switches) is opens
    record = facts(REOPEN, TODO).new_record(
        org=ORG, wg=WG, repo=REPO, session=SESSION, task=TASK, at=NOW, todos=review.classes(switches)
    )
    assert (record.findings[0].reopens is not None) is opens
    # with either switch off nothing is read for the to-dos, and no task beside the session's is held
    connection = Connection({review.RESPONSIBLE_OF: (RESPONSIBLE,)})
    found = review_records.responsible(
        cast(Any, connection), review_records.TYPE, facts(REOPEN, TODO), switches=switches, org=ORG
    )
    assert (found, connection.sent) == ((RESPONSIBLE, [review.RESPONSIBLE_OF]) if opens else (None, []))


# ------------------------------------------------------------------------------------------------ the lock order


def test_the_two_task_rows_are_held_in_the_order_of_their_ids() -> None:
    assert review.held_tasks(TASK, None) == [TASK]
    assert review.held_tasks(TASK, TASK) == [TASK]
    assert review.held_tasks(TASK, RESPONSIBLE) == [TASK, RESPONSIBLE]
    assert review.held_tasks(TASK, LOWER) == [LOWER, TASK]
    assert review.held_tasks(RESPONSIBLE, TASK) == review.held_tasks(TASK, RESPONSIBLE)


def test_the_task_rows_are_locked_in_one_statement_in_the_order_of_their_ids() -> None:
    connection = Connection()
    taskstate.lock_tasks(cast(Any, connection), review.held_tasks(TASK, LOWER))
    # the global audit lock right before the rows: the one lock order of `taskstate` (#2562)
    audit_lock, statement = connection.sent
    assert audit_lock == WAIT_AUDIT_LOCK
    assert statement.endswith("ORDER BY id FOR NO KEY UPDATE")


def test_the_responsible_task_is_read_without_a_lock() -> None:
    assert "FOR " not in review.RESPONSIBLE_OF
    assert "FOR " not in review.OPEN_TODOS
    assert "FOR " not in review.DONE
    connection = Connection({review.RESPONSIBLE_OF: (RESPONSIBLE,)})
    hint = facts(HINT)
    assert review_records.responsible(cast(Any, connection), review_records.TYPE, hint, switches=ON, org=ORG) is None
    assert (
        review_records.responsible(cast(Any, connection), "github.comment", facts(TODO), switches=ON, org=ORG) is None
    )
    assert connection.sent == []  # no finding that opens a to-do, or no review record: no statement
    alone = Connection()
    assert review_records.responsible(cast(Any, alone), review_records.TYPE, facts(TODO), switches=ON, org=ORG) is None
    assert alone.sent == [review.RESPONSIBLE_OF]


# ------------------------------------------------------------------------------- the statements of the decision


def test_the_facts_read_nothing_without_a_held_task_or_a_finding_that_opens_a_todo() -> None:
    connection = Connection()
    found = review.todo_facts(connection, [Finding("hint")], org=ORG, responsible=RESPONSIBLE)
    assert (found, connection.sent) == (review.NO_TASK, [])
    reopen = [Finding("task_todo", None, DONE_TODO)]
    assert review.todo_facts(connection, reopen, org=ORG, responsible=None) == review.NO_TASK
    assert connection.sent == []


def test_the_facts_read_the_held_task_and_count_the_done_todos() -> None:
    connection = Connection({review.OPEN_TODOS: (5,), review.DONE: (1,)})
    findings = [Finding("task_todo", None, DONE_TODO)]
    found = review.todo_facts(connection, findings, org=ORG, responsible=RESPONSIBLE)
    assert found == review.TodoFacts(RESPONSIBLE, 5, 1)
    assert connection.sent == [review.OPEN_TODOS, review.DONE]
    plain = Connection({review.OPEN_TODOS: (5,)})
    found = review.todo_facts(plain, [Finding("task_todo")], org=ORG, responsible=RESPONSIBLE)
    assert found == review.TodoFacts(RESPONSIBLE, 5)
    assert plain.sent == [review.OPEN_TODOS]


def test_the_facts_name_no_task_when_the_held_task_is_not_found() -> None:
    connection = Connection()
    found = review.todo_facts(connection, [Finding("task_todo")], org=ORG, responsible=RESPONSIBLE)
    assert found == review.NO_TASK
    assert connection.sent == [review.OPEN_TODOS]


def decide(
    connection: Connection, record: review_records.RecordFacts, *, todos: bool, held: UUID | None = RESPONSIBLE
) -> review_records.Decision:
    return review_records._decide(
        cast(Any, connection),
        record,
        repo=REPO,
        org=ORG,
        wg=WG,
        task=TASK,
        session=SESSION,
        now=NOW,
        todos=todos,
        operation=OPERATION,
        switches=OFF,
        held=held,
    )


def test_the_decision_reads_the_held_task_before_the_pull_request_and_names_it() -> None:
    row = (HEAD, True, RESPONSIBLE, False)
    connection = Connection({review.OPEN_TODOS: (0,), review.DONE: (1,), review_records.PULL_RESPONSIBLE_HELD: row})
    decided = decide(connection, facts(REOPEN, TODO, BLOCKER), todos=True)
    assert decided.reason is None
    assert decided.todo_task == RESPONSIBLE
    assert decided.record is not None
    assert decided.record.findings[0] == Finding("task_todo", None, DONE_TODO)
    assert connection.sent == [
        review.OPEN_TODOS,
        review.DONE,
        review_records.PULL_RESPONSIBLE_HELD,
        store.REVIEW_RECORDED,
        review_records.RAN,  # a Review 1: last, the models its lanes ran
    ]


A, B = "model-a", "model-b"
FAILED_START = (False, None, None)
"""A child that ended before it worked: no model was ever reported of it."""


@pytest.mark.parametrize(
    ("run", "lanes", "reason"),
    [
        (1, [(True, A, B)], None),  # the model it runs on now and the one it began with
        (1, [(True, A, A), (True, B, B)], None),
        (1, [(True, A, A)], "review_model"),
        (1, [(True, None, None)], None),  # not reported yet: nothing to judge by
        (1, [(True, A, A), (True, None, B)], None),
        (1, [(True, A, A), FAILED_START], "review_model"),  # a failed start keeps nothing open
        (1, [(True, A, A), FAILED_START, (True, B, B)], None),  # its next attempt worked
        (1, [(True, A, A), (False, B, B)], "review_model"),  # bound to the model, never worked with it
        (1, [(True, A, A)] * (review_records.MAX_CHILDREN + 1), "review_model"),
        (1, [(True, A, A)] * (review_records.MAX_CHILDREN + 2), None),  # more children than the read judges
        (2, [(True, A, A)], None),
    ],
)
@pytest.mark.parametrize("outside_core", [False, True])
def test_a_review_1_names_only_models_its_lanes_ran(
    run: int, lanes: list[tuple[bool, str | None, str | None]], reason: str | None, outside_core: bool
) -> None:
    """KONZEPT E-104: the record names `model-a` and `model-b`; in a core repository and outside one alike."""
    rows = {review_records.PULL_HELD: (HEAD, True, False), outside.HELD: outside_row(), review_records.RAN: Many(lanes)}
    connection = Connection(rows)
    decided = (decide_outside if outside_core else decide)(connection, facts(HINT, run=run), todos=False)
    assert (decided.reason, decided.record is None) == (reason, reason is not None)
    assert (connection.sent[-1] == review_records.RAN) is (run == 1)


@pytest.mark.parametrize(
    ("answers", "held", "reason"),
    [
        ({review_records.PULL_RESPONSIBLE_HELD: (HEAD, True, None, False)}, None, "finding"),  # no responsible task
        (
            {
                review.OPEN_TODOS: (0,),
                review.DONE: (0,),
                review_records.PULL_RESPONSIBLE_HELD: (HEAD, True, RESPONSIBLE, False),
            },
            RESPONSIBLE,
            "finding",
        ),
        (
            {
                review.OPEN_TODOS: (lists.MAX_OPEN_TODOS,),
                review.DONE: (1,),
                review_records.PULL_RESPONSIBLE_HELD: (HEAD, True, RESPONSIBLE, False),
            },
            RESPONSIBLE,
            "open_todos_limit",
        ),
        # the reasons of the pull request come first
        ({review.OPEN_TODOS: (0,), review.DONE: (0,)}, RESPONSIBLE, "not_kept"),
        (
            {
                review.OPEN_TODOS: (0,),
                review.DONE: (0,),
                review_records.PULL_RESPONSIBLE_HELD: ("b" * 40, True, RESPONSIBLE, False),
            },
            RESPONSIBLE,
            "head_not_seen",  # while it waits, and after it: no reconciliation named another head yet
        ),
        (
            {
                review.OPEN_TODOS: (0,),
                review.DONE: (1,),
                review_records.PULL_RESPONSIBLE_HELD: (HEAD, True, RESPONSIBLE, True),
            },
            RESPONSIBLE,
            "no_change_yet",
        ),
    ],
)
def test_the_decision_refuses_what_the_storage_would_refuse(
    answers: dict[str, Any], held: UUID | None, reason: str
) -> None:
    decided = decide(Connection(answers), facts(REOPEN), todos=True, held=held)
    assert (decided.reason, decided.record) == (reason, None)


@pytest.mark.parametrize("named", [OTHER_TODO, None])
def test_a_responsible_task_that_moved_after_it_was_read_writes_nothing_and_is_sent_again(named: UUID | None) -> None:
    """The held row of the pull request names another responsible task than the one read and held (a link that
    changed in between): `503 unavailable` with `Retry-After` (`errors.busy`), before any reason or write."""
    row = (HEAD, True, named, False)
    answers = {review.OPEN_TODOS: (0,), review.DONE: (1,), review_records.PULL_RESPONSIBLE_HELD: row}
    connection = Connection(answers)
    with pytest.raises(HubError) as raised:
        decide(connection, facts(REOPEN, TODO), todos=True)
    assert (raised.value.code, raised.value.headers) == ("unavailable", {"Retry-After": "1"})
    assert connection.sent == [review.OPEN_TODOS, review.DONE, review_records.PULL_RESPONSIBLE_HELD]


def test_a_record_whose_findings_open_no_todo_holds_the_row_as_every_other_path() -> None:
    connection = Connection({review_records.PULL_HELD: (HEAD, True, False)})
    decided = decide(connection, facts(HINT), todos=True)
    assert decided.reason is None
    assert decided.todo_task is None
    # the row is held by the statement of every other path, without the responsible task
    assert connection.sent == [review_records.PULL_HELD, store.REVIEW_RECORDED, review_records.RAN]


def test_with_the_switch_off_the_decision_reads_nothing_for_the_todos() -> None:
    connection = Connection({review_records.PULL_HELD: (HEAD, True, False)})
    decided = decide(connection, facts(REOPEN, TODO), todos=False)
    assert decided.reason is None
    assert decided.todo_task is None
    assert decided.record is not None
    assert decided.record.findings == (Finding("task_todo"), Finding("task_todo"))
    assert connection.sent == [review_records.PULL_HELD, store.REVIEW_RECORDED, review_records.RAN]


def test_a_pull_request_without_a_responsible_task_keeps_its_todo_findings() -> None:
    connection = Connection({review_records.PULL_RESPONSIBLE_HELD: (HEAD, True, None, False)})
    decided = decide(connection, facts(TODO, HINT), todos=True, held=None)
    assert (decided.reason, decided.todo_task) == (None, None)
    assert decided.record is not None
    assert decided.record.findings == (Finding("task_todo"), Finding("hint"))


def outside_row(
    head: str = HEAD, task: UUID = TASK, *, unchanged: bool = False, named: str = HEAD, state: str | None = None
) -> tuple[Any, ...]:
    """A row as `outside.HELD` reads it, whose newest read by the hub named `named` (`unchanged`: without a change)."""
    return (OUTSIDE_PULL, head, task, unchanged, None, named, state, None, NOW, NOW)


def decide_outside(
    connection: Connection, record: review_records.RecordFacts, *, todos: bool, held: UUID | None = TASK
) -> review_records.Decision:
    return review_records._decide_outside(
        cast(Any, connection),
        record,
        org=ORG,
        wg=WG,
        task=TASK,
        session=SESSION,
        now=NOW,
        todos=todos,
        operation=OPERATION,
        switches=OFF,
        held=held,
    )


@pytest.mark.parametrize(("todos", "reason"), [(True, "finding"), (False, None)])
def test_outside_the_core_repositories_a_todo_to_open_again_is_refused_while_findings_open_todos(
    todos: bool, reason: str | None
) -> None:
    """The row's task holds no done to-do the finding names (its count of open to-dos is read, `DONE` finds none)."""
    connection = Connection({outside.HELD: outside_row()})
    decided = decide_outside(connection, facts(REOPEN), todos=todos)
    assert decided.reason == reason
    assert (decided.record is None) is todos
    read = [review.OPEN_TODOS] if todos else []
    ran = [] if todos else [review_records.RAN]  # last, only for a record nothing else refuses
    assert connection.sent == [*read, outside.HELD, store.REVIEW_RECORDED_OUTSIDE, *ran]


def test_outside_the_core_repositories_a_todo_opens_for_the_task_of_the_row() -> None:
    """#2434, D5: the path of a core repository - the row's task held (`held`), its facts read before the row, the row
    held after them - and the record names it as the task of its to-dos."""
    row = outside_row()
    connection = Connection({review.OPEN_TODOS: (0,), review.DONE: (1,), outside.HELD: row})
    decided = decide_outside(connection, facts(REOPEN, TODO, BLOCKER), todos=True)
    assert (decided.reason, decided.todo_task) == (None, TASK)
    assert decided.record is not None
    assert (decided.record.outside, decided.record.repo) == (True, OUTSIDE_PULL)
    assert decided.record.findings[0] == Finding("task_todo", None, DONE_TODO)
    read = [review.OPEN_TODOS, review.DONE, outside.HELD, store.REVIEW_RECORDED_OUTSIDE]
    assert connection.sent == [*read, review_records.RAN]


def test_outside_the_core_repositories_the_full_list_of_the_row_s_task_refuses_the_record() -> None:
    row = outside_row()
    connection = Connection({review.OPEN_TODOS: (lists.MAX_OPEN_TODOS,), outside.HELD: row})
    decided = decide_outside(connection, facts(TODO), todos=True)
    assert (decided.reason, decided.record) == ("open_todos_limit", None)


@pytest.mark.parametrize("named", [OTHER_TODO, None])
def test_outside_a_row_whose_task_moved_after_it_was_read_writes_nothing_and_is_sent_again(named: UUID | None) -> None:
    """The held row names another task than the one read and held (a push of another task in between, or no row any
    more): `errors.busy`, before any reason or write, as on a core repository."""
    answers = {review.OPEN_TODOS: (0,), outside.HELD: None if named is None else outside_row(task=named)}
    connection = Connection(answers)
    with pytest.raises(HubError) as raised:
        decide_outside(connection, facts(TODO), todos=True)
    assert (raised.value.code, raised.value.headers) == ("unavailable", {"Retry-After": "1"})
    assert connection.sent == [review.OPEN_TODOS, outside.HELD]


@pytest.mark.parametrize(
    ("row", "reason"),
    [
        (None, "not_core"),  # D1: no row of the pull request
        (outside_row(task=RESPONSIBLE), "other_task"),  # D2: a session of another task than the row's
        (outside_row("b" * 40, named="b" * 40, state="merged"), "stale_head"),  # D3: merged at another head
        (outside_row(unchanged=True), "no_change_yet"),  # the head changes no file: nothing to review
        (outside_row("b" * 40, unchanged=True), "no_change_yet"),  # also before the row keeps that head
    ],
)
def test_outside_the_reasons_of_the_row(row: Any, reason: str) -> None:
    """#2434, ADR-4405: without a row (`not_core`) and for a session of another task whose owner is no admin
    (`other_task`) the verdict is accepted without a record (`ACCEPTING`), another head than the one the hub read the
    pull request merged at is refused (`stale_head`), as is a head without a change (`no_change_yet`); none of them
    probes a review record."""
    connection = Connection({outside.HELD: row})
    decided = decide_outside(connection, facts(HINT), todos=True, held=None)
    assert (decided.reason, decided.record) == (reason, None)
    accepting = reason in review_records.ACCEPTING
    assert review_records.refusal(decided) == (None if accepting else ("rejected", "params_invalid"))
    expected = [admins.OWNER] if reason == "other_task" else []
    if row is not None and row[1] != HEAD:
        # another head: what GitHub named already is read, unless the hub read a merge, then when the verdict first came
        expected = [awaited.SINCE] if reason == "stale_head" else [outside.TOLD_AT, awaited.SINCE]
    assert connection.sent == [outside.HELD, *expected]


def test_outside_a_head_nobody_reads_is_refused_at_once_with_the_kept_one() -> None:
    """The switch off, the hub reads no pull request outside the core repositories: no wait could decide the head."""
    connection = Connection({outside.HELD: outside_row("b" * 40, named="b" * 40)})
    decided = decide_outside(connection, facts(HINT), todos=True, held=None)
    assert (decided.reason, decided.record, decided.again, decided.moved) == ("head_not_seen", None, None, None)
    assert decided.kept_head == "b" * 40
    assert review_records.refusal(decided) == ("rejected", "params_invalid")


OUTSIDE_ON = Switches(
    "dev",
    frozenset(
        {
            features.PULL_RECORDS,
            features.PULL_RECORDS_ALL_REPOSITORIES,
            features.TASK_TODOS,
            features.FINDING_CLASSES,
        }
    ),
)


@pytest.mark.parametrize(
    ("switches", "row", "found"), [(OUTSIDE_ON, (TASK,), TASK), (OUTSIDE_ON, None, None), (ON, (TASK,), None)]
)
def test_the_task_of_the_row_is_read_only_for_a_repository_the_organization_does_not_list(
    switches: Switches, row: Any, found: UUID | None
) -> None:
    """#2434, D5: for a repository the organization does not list at all (`RESPONSIBLE_LISTED` finds none) the task of
    the row is read by keys without a lock (`RESPONSIBLE_OUTSIDE`) - only while `pull_records_all_repositories` is on;
    off the registration reads `RESPONSIBLE_OF` alone, as on develop."""
    assert "FOR " not in review.RESPONSIBLE_OUTSIDE
    assert "FOR " not in review.RESPONSIBLE_LISTED
    beyond = switches == OUTSIDE_ON
    connection = Connection({review.RESPONSIBLE_OUTSIDE: row})
    assert _responsible(connection, switches) == found
    assert connection.sent == (
        [review.RESPONSIBLE_LISTED, review.RESPONSIBLE_OUTSIDE] if beyond else [review.RESPONSIBLE_OF]
    )
    core = Connection({review.RESPONSIBLE_LISTED: (True, RESPONSIBLE), review.RESPONSIBLE_OF: (RESPONSIBLE,)})
    assert _responsible(core, switches) == RESPONSIBLE
    assert core.sent == [review.RESPONSIBLE_LISTED if beyond else review.RESPONSIBLE_OF]


def _responsible(connection: Connection, switches: Switches) -> UUID | None:
    return review_records.responsible(
        cast(Any, connection), review_records.TYPE, facts(TODO), switches=switches, org=ORG
    )


OF, CORE, RAN = review.RESPONSIBLE_OF, review_records.REPO, review_records.RAN
TODOS_HELD, HELD, RECORDED = review_records.PULL_RESPONSIBLE_HELD, review_records.PULL_HELD, store.REVIEW_RECORDED
SWAPPED = {OF: review.RESPONSIBLE_LISTED, CORE: review_records.REPO_LISTED}
"""The statements `pull_records_all_repositories` replaces on a listed repository, each at its place."""


@pytest.mark.parametrize(
    ("coordinated", "pull", "given", "develop"),
    [
        # a core pull request, no responsible task
        (True, (HEAD, True, None, False), TODO, [OF, CORE, TODOS_HELD, RECORDED, RAN]),
        (True, (HEAD, True, None, False), HINT, [CORE, HELD, RECORDED, RAN]),
        (True, None, TODO, [OF, CORE, TODOS_HELD]),  # a core pull request without a row of `hub.core_pull`
        (True, None, HINT, [CORE, HELD]),
        (False, None, TODO, [OF, CORE]),  # a repository listed only for the overview, not coordinated
        (False, None, HINT, [CORE]),
    ],
)
def test_a_listed_repository_sends_develop_s_statements_with_the_switch_off(
    coordinated: bool, pull: Any, given: dict[str, Any], develop: list[str]
) -> None:
    """#2434, Review 2: with `pull_records_all_repositories` off a listed repository sends exactly develop's statements
    in develop's order (`REPO`, before it `RESPONSIBLE_OF` when a finding opens a to-do); on, the same count in the same
    order, `REPO_LISTED` and `RESPONSIBLE_LISTED` each in the place of the statement it replaces, and no statement of
    the outside path."""
    assert _sent(coordinated, pull, facts(given), ON) == develop
    switched_on = _sent(coordinated, pull, facts(given), OUTSIDE_ON)
    assert switched_on == [SWAPPED.get(statement, statement) for statement in develop]
    assert {review.RESPONSIBLE_OUTSIDE, outside.LISTED, outside.HELD}.isdisjoint(switched_on)


def _sent(coordinated: bool, pull: Any, record: review_records.RecordFacts, switches: Switches) -> list[str]:
    """The statements of one registration of `record` through `responsible` and `decide`, the order of `register`."""
    answers: dict[str, Any] = {
        CORE: (REPO,) if coordinated else None,
        review_records.REPO_LISTED: (REPO, coordinated),
        review.RESPONSIBLE_LISTED: (coordinated, None),
        TODOS_HELD: pull,
        HELD: pull,
    }
    connection = Connection(answers)
    held = review_records.responsible(cast(Any, connection), review_records.TYPE, record, switches=switches, org=ORG)
    review_records.decide(
        cast(Any, connection),
        review_records.TYPE,
        record,
        switches=switches,
        org=ORG,
        wg=WG,
        task=TASK,
        session=SESSION,
        operation=OPERATION,
        now=NOW,
        held=held,
    )
    return connection.sent


# ----------------------------------------------------------------------------------- what the record hands over


def test_the_record_stores_a_review_record_through_store_review(monkeypatch: pytest.MonkeyPatch) -> None:
    handed: list[tuple[Any, ...]] = []
    new = facts(TODO).new_record(org=ORG, wg=WG, repo=REPO, session=SESSION, task=TASK, at=NOW, todos=True)
    stored = store.Stored(
        store.Record(
            id=SESSION,
            org=ORG,
            wg=WG,
            repo=REPO,
            number=7,
            kind="review",
            head=HEAD,
            session=SESSION,
            task=TASK,
            at=NOW,
            run=1,
            passes=2,
            models=("model-a",),
            counts={"merge_blocker": 0, "task_todo": 1, "hint": 0},
        ),
        [],
    )

    def store_review(connection: Any, record: store.NewRecord, *, switches: Switches, todo_task: Any) -> store.Stored:
        handed.append((record, switches, todo_task))
        return stored

    monkeypatch.setattr(review, "store_review", store_review)
    monkeypatch.setattr(store, "decide_review", lambda *args, **kwargs: store.Decided(False))
    decision = review_records.Decision(record=new, todo_task=RESPONSIBLE)
    review_records.record(cast(Any, Connection()), decision, switches=ON, now=NOW, effects=Effects())
    assert handed == [(new, ON, RESPONSIBLE)]


def test_store_review_gives_no_task_with_the_switch_off(monkeypatch: pytest.MonkeyPatch) -> None:
    given: list[tuple[UUID | None, bool]] = []

    def insert_record(
        connection: Any, new: store.NewRecord, *, todo_task: UUID | None = None, count_contained: bool = False
    ) -> None:
        given.append((todo_task, count_contained))

    monkeypatch.setattr(store, "insert_record", insert_record)
    new = facts(TODO).new_record(org=ORG, wg=WG, repo=REPO, session=SESSION, task=TASK, at=NOW)
    connection = Connection({review.RESPONSIBLE: (RESPONSIBLE,)})
    review.store_review(connection, new, switches=OFF, todo_task=RESPONSIBLE)
    review.store_review(connection, new, switches=ON, todo_task=None)
    review.store_review(connection, new, switches=ON, todo_task=RESPONSIBLE)
    assert connection.sent == []  # the decided task is never read again
    review.store_review(connection, new, switches=ON)
    assert connection.sent == [review.RESPONSIBLE]
    # off, no task and no count of the releases; on, the count whenever `task_todos` is on (`contained.on`)
    assert given == [(None, False), (None, True), (RESPONSIBLE, True), (RESPONSIBLE, True)]
