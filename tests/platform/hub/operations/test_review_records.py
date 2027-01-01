"""U-HUB-operations (docs/platform/pull-request-records.md, "How a review is recorded"): check H3f of
`POST /v1/device/operations` - the review record of a `review.verdict`, named in clear by the runner beside the sealed
parameters (`review_record`), checked and stored by the hub in the accepting transaction, behind the switch
`pull_records`; nothing compares the record with a review comment. While `records_decide` is on the record decides in
the same transaction (`agent_hub.records.store.decide_review`): its row of `hub.core_review` and the review columns of
`hub.core_pull`; off, the comment decides.

The review claim and records (ADR-1145, docs/platform/pull-request-records.md, "What follows a record instead of a
comment"; `agent_hub.operations.reviews.claim` with `records`): while the switch `records_decide` is on, a review
comment of a pull request of a listed coordinated core repository claims nothing - the uniqueness of its review record
(`hub.pull_record`, `agent_hub.records.store.insert_record`) takes the claim's place; a comment of any other pull
request, and every comment while the switch is off, claims as before. The registration refuses such a comment while the
switch is on (`agent_hub.operations.reviews.ended`, "When the comments end"): the record replaces it."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_hub import features
from agent_hub.coordinator import carry, scope
from agent_hub.coordinator.machine import Found
from agent_hub.device import features as device_features
from agent_hub.errors import HubError
from agent_hub.evaluation import decide
from agent_hub.features import Switches
from agent_hub.operations import register, review_records, reviews
from agent_hub.operations.device_state import API
from agent_hub.pulls import a38_reviews, handoff
from agent_hub.pulls import signals as pull_signals
from agent_hub.pulls import store as pull_store
from agent_hub.pulls.a38_reviews import Review
from agent_hub.pulls.graphql import Comment, Pull
from agent_hub.pulls.queue import DirtyQueue, Item, Key
from agent_hub.records import lists, store
from agent_runner.operations import checks, failures, pull_note
from agent_runner.operations import review_record as runner_record
from agent_runner.operations.register import parse_decision
from agent_runner.subagents.guest_features import REVIEW_CODES
from tests.platform.hub.conftest import uuid7
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops, tag
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.records.test_store import HEAD as SCENE_HEAD
from tests.platform.hub.records.test_store import NOW, NUMBER, Explaining, Scene, make_scene

TYPE = "review.verdict"
REPO = "invented-org/invented-core"
HEAD = "a" * 40
OLD = "b" * 40
"""An earlier head of #7 with a clean Review 1 comment of the pull request's author."""
NEW = "d" * 40
"""The head #7 moves to after the records of `HEAD`."""
CLEAN_REVIEW2: dict[str, Any] = {"run": 2, "models": ["model-a", "model-a"], "findings": [{"class": "hint"}]}
"""A clean Review 2 whose lanes name one model."""
REVIEW_COLUMNS = (
    "SELECT review1_count, review1_result, review1_head_sha, review2_count, review2_result, review2_head_sha"
    " FROM hub.core_pull"
)
"""The review columns of #7, which the record writes while `records_decide` is on (`store.decide_review`)."""
REOPENS = "0193002d-0000-7000-8000-000000000042"
"""A done to-do a finding finds not done (`reopens`)."""
IN_ADDITION = Switches(
    "dev", frozenset(features.FEATURES) - {features.RECORDS_DECIDE, features.PULL_RECORDS_ALL_REPOSITORIES}
)
"""Records in addition: `pull_records` on, `records_decide` off - the comment decides; `pull_records_all_repositories`
off, so a repository outside the core repositories answers `not_core` as before (its records:
`tests/platform/hub/contexts/test_records_outside.py`)."""
RECORDS_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS, features.RECORDS_DECIDE})
"""Every feature on but the records: the hub as before this part."""
in_addition = pytest.mark.parametrize("switches", [IN_ADDITION], ids=["records-in-addition"])
records_off = pytest.mark.parametrize("switches", [RECORDS_OFF], ids=["records-off"])
FINDINGS = [
    {"class": "merge_blocker", "harm": "regression"},
    {"class": "task_todo"},
    {"class": "hint"},
]
CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "api" / "device-operations.response.json"
ACCEPTED = ("accepted", None, {"accepted": True}, False)
PLAIN = ("accepted", None, None, False)
DUPLICATE = ("duplicate", None, None, False)


def seed(ops: Ops, task: str | None, *, head: str = HEAD, listed: bool = True) -> UUID:
    """A coordinated core repository (unlisted for `listed` False) with pull request #7 at `head`, linked to `task`
    (`hub.core_pull_task`, none for None)."""
    repo = new_id()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at, reader, reconcile_seconds, private,"
        " coordinated) VALUES (%s, %s, %s, now(), %s, 'ok', 60, false, true)",
        repo,
        ops.desk.org,
        REPO,
        None if listed else ops.hub.clock(),
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 7,"
        " 'Invented change', 'dev-one', true, 'open', 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
        " false, %s, 'reconcile')",
        new_id(),
        ops.desk.org,
        repo,
        head,
        ops.hub.clock(),  # a later read by the hub's clock writes the row again (ADR-4716)
    )
    if task is not None:
        ops.desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role,"
            " source, at) VALUES (%s, %s, %s, 7, %s, NULL, %s, 'created', 'operation', now())",
            new_id(),
            ops.desk.org,
            repo,
            task,
            new_id(),
        )
    return UUID(str(repo))


def facts(**change: Any) -> dict[str, Any]:
    """The clear facts of a review record of #7 at `HEAD`: Review 1, two passes, two lanes, one finding per class."""
    found: dict[str, Any] = {
        "repo": REPO,
        "number": 7,
        "head_sha": HEAD,
        "run": 1,
        "passes": 2,
        "models": ["model-a", "model-b"],
        "findings": FINDINGS,
    }
    found.update(change)
    return found


def verdict(ops: Ops, session: str, *, dedupe: str | None = None, **change: Any) -> dict[str, Any]:
    """A registration of `review.verdict` with the facts of `facts`, with the dedupe tag of `dedupe` (none for None)."""
    body = ops.request(session, TYPE, dedupe=dedupe)
    body["review_record"] = facts(**change)
    return body


def told(answer: dict[str, Any]) -> tuple[Any, ...]:
    """What H3f decides of an answer: its state, code, field `review_record` and whether it is a repetition."""
    return answer["state"], answer.get("error_code"), answer.get("review_record"), answer.get("replayed", False)


def refused(reason: str) -> tuple[Any, ...]:
    return "rejected", "params_invalid", {"refused": reason}, False


def stored_none(reason: str) -> tuple[Any, ...]:
    """An accepted verdict for which the hub stored no record (`review_records.ACCEPTING`)."""
    return "accepted", None, {"refused": reason}, False


def audited(ops: Ops) -> list[tuple[Any, ...]]:
    """What H3f decided per registration of a verdict, as the decision's audit row keeps it, in their order."""
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT action, detail->>'review_record' FROM hub.audit WHERE target_kind = 'operation'"
            " AND detail->>'type' = 'review.verdict' ORDER BY seq"
        ),
    )


def records(ops: Ops) -> list[tuple[Any, ...]]:
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT kind, run, passes, models, blockers, todos, hints, head_sha FROM hub.pull_record ORDER BY at, id"
        ),
    )


def findings(ops: Ops) -> list[tuple[Any, ...]]:
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows("SELECT position, class, harm, todo_id FROM hub.pull_finding ORDER BY record_id, position"),
    )


def todo_rows(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    """The to-dos of `task` by position: ID, origin, state, the position of the finding that opened it, its number."""
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT id, origin, state, record_position, number FROM hub.task_todo_item WHERE task_id = %s"
            " ORDER BY position",
            task,
        ),
    )


def open_todos(ops: Ops, task: str) -> int:
    """The count of open to-dos the hub keeps for `task`."""
    return int(ops.desk.rows("SELECT open_todos FROM hub.task WHERE id = %s", task)[0][0])


def record_reviews(ops: Ops) -> list[tuple[Any, ...]]:
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT run, head_sha, result, defects, model, blocks_merge FROM hub.core_review"
            " WHERE record_id IS NOT NULL ORDER BY run"
        ),
    )


def pull_counts(ops: Ops) -> tuple[Any, ...]:
    """The retired counters of the former comparison (never written any more) and the merge blockers."""
    return tuple(ops.desk.rows("SELECT record_agreed, record_differed, open_blockers FROM hub.core_pull")[0])


def comment(ops: Ops, repo: UUID, *, result: str, defects: int | None, run: int = 1) -> None:
    """A review comment of `run` at `HEAD` of #7, as the reader keeps it."""
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, 7, %s, %s, %s, %s, %s, 'someone', now(), now())",
        new_id(),
        ops.desk.org,
        repo,
        40 + run,
        run,
        HEAD,
        result,
        defects,
    )


@in_addition
def test_a_review_record_is_stored_beside_the_comment(ops: Ops) -> None:
    """The record and its findings in the accepting transaction, the counts per class computed by the hub; while the
    comment decides no row of `hub.core_review` comes from the record; a repetition answers the same."""
    task, session = ops.session()
    seed(ops, task)
    body = verdict(ops, session)
    assert told(ops.register(body).json()) == ACCEPTED
    assert records(ops) == [("review", 1, 2, ["model-a", "model-b"], 1, 1, 1, HEAD)]
    # `finding_classes` is on: the `task_todo` finding opened a to-do of the responsible task (the session's own)
    (todo,) = [row[0] for row in todo_rows(ops, task)]
    assert findings(ops) == [
        (1, "merge_blocker", "regression", None),
        (2, "task_todo", None, todo),
        (3, "hint", None, None),
    ]
    assert record_reviews(ops) == []
    assert pull_counts(ops) == (0, 0, 1)  # nothing compared; the merge blocker counts
    assert told(ops.register(body).json()) == (*ACCEPTED[:3], True)
    assert len(records(ops)) == 1
    assert len(todo_rows(ops, task)) == 1
    # the decision keeps what H3f decided, which the repetition answered
    assert audited(ops) == [("operation.accepted", "accepted")]


@in_addition
def test_the_same_verdict_under_a_new_operation_id_is_a_duplicate(ops: Ops) -> None:
    """H3f decides after the dedupe slot: the same verdict of the same session (the runner's tag of repository,
    number, head and session) under a new operation ID is the first one's `duplicate`, never `review_recorded`; with
    another tag the second record of the run is refused as before."""
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(verdict(ops, session, dedupe="one")).json()) == ACCEPTED
    assert told(ops.register(verdict(ops, session, dedupe="one")).json()) == DUPLICATE
    assert told(ops.register(verdict(ops, session, dedupe="two")).json()) == refused("review_recorded")
    assert len(records(ops)) == 1
    assert audited(ops) == [
        ("operation.accepted", "accepted"),
        ("operation.duplicate", None),
        ("operation.rejected", "review_recorded"),
    ]


@in_addition
@pytest.mark.parametrize(("result", "defects"), [("defects", 2), ("defects", 3), ("no_defect", 0), ("invalid", None)])
def test_nothing_compares_the_record_with_the_comment(ops: Ops, result: str, defects: int | None) -> None:
    """One hard switch, no comparison phase (contract change `PULL-RECORDS-NO-COMPARISON`): a record beside a review
    comment of its run and head compares nothing, and the retired counters keep the values they hold."""
    task, session = ops.session()
    repo = seed(ops, task)
    ops.desk.execute("UPDATE hub.core_pull SET record_agreed = 3, record_differed = 2 WHERE repo_id = %s", repo)
    comment(ops, repo, result=result, defects=defects)
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    assert pull_counts(ops) == (3, 2, 1)
    assert not hasattr(store, "compare_with_comment")
    assert not hasattr(store, "compare_with_record")
    assert not hasattr(store, "count_agreement")


def reconciled_after(ops: Ops, body: dict[str, Any]) -> None:
    """`body`, a verdict of another head than the kept one, came and waits (`503`, ADR-4405); a reconciliation of the
    core repository that began after it left the row at its head, so the next registration of it is decided."""
    waiting = ops.register(body)
    assert waiting.status_code == 503, waiting.text
    ops.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s", ops.hub.clock() + timedelta(seconds=1))


@in_addition
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"run": 2, "models": ["model-a", "bad model"]}, "review_facts"),
        ({"findings": [{"class": "hint"}] * 51}, "findings_limit"),
        ({"findings": [{"class": "merge_blocker"}]}, "harm_missing"),
        ({"findings": [{"class": "merge_blocker", "harm": "style"}]}, "harm_missing"),
        ({"findings": [{"class": "nit"}]}, "finding"),
        ({"findings": [{"class": "hint", "harm": "data"}]}, "finding"),
        ({"findings": [{"class": "hint", "reopens": REOPENS}]}, "finding"),
        ({"findings": [{"class": "task_todo", "reopens": REOPENS}] * 2}, "finding"),
        ({"head_sha": "b" * 40}, "stale_head"),
    ],
)
def test_a_record_out_of_the_rules_is_refused_with_its_reason(ops: Ops, change: dict[str, Any], reason: str) -> None:
    task, session = ops.session()
    seed(ops, task)
    body = verdict(ops, session, **change)
    if reason == "stale_head":
        reconciled_after(ops, body)
    assert told(ops.register(body).json()) == refused(reason)
    assert records(ops) == []
    assert findings(ops) == []
    # a repetition answers the reason the registration was refused with
    assert told(ops.register(body).json()) == (*refused(reason)[:3], True)
    assert audited(ops) == [("operation.rejected", reason)]


@in_addition
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"repo": "invented-org/elsewhere"}, "not_core"),
        # the facts break the rules too: the repository is checked first, and the hub keeps nothing of it
        ({"repo": "invented-org/elsewhere", "findings": [{"class": "nit"}]}, "not_core"),
        ({"number": 8}, "not_kept"),
    ],
)
def test_where_the_hub_keeps_no_row_the_verdict_stands_without_a_record(
    ops: Ops, change: dict[str, Any], reason: str
) -> None:
    """`not_core` and `not_kept` refuse nothing: the verdict is accepted as without the facts, no record is stored,
    and the answer names the reason - also on a repetition - so the session knows that no record was stored."""
    task, session = ops.session()
    seed(ops, task)
    body = verdict(ops, session, **change)
    assert told(ops.register(body).json()) == stored_none(reason)
    assert told(ops.register(body).json()) == (*stored_none(reason)[:3], True)
    assert records(ops) == []
    assert findings(ops) == []
    assert audited(ops) == [("operation.accepted", reason)]


@in_addition
def test_a_session_whose_task_has_no_link_of_the_pull_request_is_refused(ops: Ops) -> None:
    other_task, _other = ops.session()
    _task, session = ops.session()
    seed(ops, other_task)
    assert told(ops.register(verdict(ops, session)).json()) == refused("not_reviewer")
    assert records(ops) == []


def count_files(ops: Ops, repo: UUID, files: int, head: str) -> None:
    """The reader's count of the changed files of #7 at `head` (`agent_hub.pulls.store.write_pull`)."""
    ops.desk.execute(
        "UPDATE hub.core_pull SET changed_files = %s, changed_files_head = %s WHERE repo_id = %s", files, head, repo
    )


@pytest.mark.parametrize("switches", [IN_ADDITION, Switches("dev", frozenset(features.FEATURES))])
@pytest.mark.parametrize("run", [1, 2])
@pytest.mark.parametrize("findings", [[], FINDINGS], ids=["clean", "with-a-todo"])
def test_a_head_without_a_change_is_never_recorded_as_reviewed(
    ops: Ops, run: int, findings: list[dict[str, str]]
) -> None:
    """#4190 and #4195: the head adds nothing to its base, so the record of either run is refused with its reason,
    nothing is stored and no review counts for the head; a repetition answers the same."""
    task, session = ops.session()
    repo = seed(ops, task)
    count_files(ops, repo, 0, HEAD)
    body = verdict(ops, session, run=run, findings=findings)
    assert told(ops.register(body).json()) == refused("no_change_yet")
    assert told(ops.register(body).json()) == (*refused("no_change_yet")[:3], True)
    assert records(ops) == []
    assert record_reviews(ops) == []
    assert ops.desk.rows(REVIEW_COLUMNS)[0][1] is None
    assert audited(ops) == [("operation.rejected", "no_change_yet")]


@in_addition
@pytest.mark.parametrize(
    ("head", "base", "counted", "empty"),
    [
        (HEAD, "develop", None, True),
        (HEAD, "develop", OLD, True),
        (HEAD, "develop", HEAD, False),
        (OLD, "develop", None, False),
        (HEAD, "staging", None, False),
    ],
)
def test_the_kept_facts_name_a_head_without_a_change_before_the_reader_counted(
    ops: Ops, head: str, base: str, counted: str | None, empty: bool
) -> None:
    """The build of the facts may read GitHub's count first; facts of another head or base say nothing of this one, and
    against a count of the head itself they are too old here: the base moved on since."""
    task, session = ops.session()
    repo = seed(ops, task)
    if counted is not None:
        count_files(ops, repo, 1, counted)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, number, org_id, %s, %s, '{\"no_change_yet\": true}', true, read_at, read_at"
        " FROM hub.core_pull WHERE repo_id = %s",
        head, base, repo,
    )  # fmt: skip
    wanted = refused("no_change_yet") if empty else ACCEPTED
    assert told(ops.register(verdict(ops, session)).json()) == wanted


@in_addition
@pytest.mark.parametrize(
    ("after", "failure", "empty"),
    [("1 minute", None, True), ("-1 minute", None, False), ("1 minute", "unavailable", False)],
    ids=["newer facts", "older facts", "a failed build after older facts"],
)
def test_the_newer_of_the_count_and_the_kept_facts_decides(
    ops: Ops, after: str, failure: str | None, empty: bool
) -> None:
    """The base took the head's change in after the reader had counted it, and the build of the facts read that first;
    a build that failed left the facts of an earlier one."""
    task, session = ops.session()
    repo = seed(ops, task)
    count_files(ops, repo, 1, HEAD)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, failure,"
        " built_at, source_read_at) SELECT repo_id, number, org_id, head_sha, base, '{\"no_change_yet\": true}', true,"
        " %s, read_at + %s::interval, read_at FROM hub.core_pull WHERE repo_id = %s",
        failure, after, repo,
    )  # fmt: skip
    wanted = refused("no_change_yet") if empty else ACCEPTED
    assert told(ops.register(verdict(ops, session)).json()) == wanted


@in_addition
@pytest.mark.parametrize(("files", "head"), [(1, HEAD), (0, OLD), (None, None)])
def test_a_head_with_a_change_or_without_a_count_of_its_own_is_recorded(
    ops: Ops, files: int | None, head: str | None
) -> None:
    """Only a count of exactly the reviewed head says that it adds nothing: the count of an earlier head, for example
    of the empty first commit, refuses no review of the head that brought the change."""
    task, session = ops.session()
    repo = seed(ops, task)
    if files is not None and head is not None:
        count_files(ops, repo, files, head)
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED


@in_addition
def test_an_unlisted_repository_is_no_core_repository(ops: Ops) -> None:
    task, session = ops.session()
    seed(ops, task, listed=False)
    assert told(ops.register(verdict(ops, session)).json()) == stored_none("not_core")
    assert records(ops) == []


@in_addition
def test_a_second_record_of_a_run_and_head_is_refused_and_the_other_run_passes(ops: Ops) -> None:
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    assert told(ops.register(verdict(ops, session, findings=[])).json()) == refused("review_recorded")
    assert told(ops.register(verdict(ops, session, run=2)).json()) == ACCEPTED
    # both records carry the fixed clock's millisecond, so their IDs (`store._new_id`) do not order them
    assert sorted(row[1] for row in records(ops)) == [1, 2]


@in_addition
def test_a_repetition_answers_the_refusal_it_was_given_never_an_acceptance(ops: Ops) -> None:
    """The facts would pass now: the repetition still answers the reason the registration was refused with (the
    decision keeps it), stores nothing and decides nothing anew."""
    task, session = ops.session()
    repo = seed(ops, task, head="b" * 40)
    body = verdict(ops, session)
    reconciled_after(ops, body)
    assert told(ops.register(body).json()) == refused("stale_head")
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", HEAD, repo)
    assert told(ops.register(body).json()) == (*refused("stale_head")[:3], True)
    assert records(ops) == []


@in_addition
def test_a_repetition_of_a_registration_that_stored_no_record_is_not_told_accepted(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A registration accepted while the hub took no records (the switch off) stored none: its repetition, once the
    switch is on, answers without `review_record` instead of claiming a stored record."""
    task, session = ops.session()
    seed(ops, task)
    body = verdict(ops, session)
    monkeypatch.setattr(review_records, "taken", lambda switches: False)
    assert told(ops.register(body).json()) == PLAIN
    monkeypatch.undo()
    assert told(ops.register(body).json()) == (*PLAIN[:3], True)
    assert records(ops) == []


@in_addition
def test_a_refusal_of_an_earlier_check_names_no_reason_of_the_record(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only H3f itself names its reason: a registration an earlier check refuses with the same code answers without
    `review_record`, although its facts would be refused too."""
    task, session = ops.session()
    seed(ops, task, head="b" * 40)
    monkeypatch.setattr(register, "_person_refusal", lambda *_, **__: ("rejected", "params_invalid"))
    body = verdict(ops, session)
    assert told(ops.register(body).json()) == ("rejected", "params_invalid", None, False)
    # nor does its repetition: the decision kept no reason of H3f
    assert told(ops.register(body).json()) == ("rejected", "params_invalid", None, True)
    assert records(ops) == []
    assert audited(ops) == [("operation.rejected", None)]


@in_addition
def test_the_reader_compares_no_comment_with_a_record(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reader's write of the pull request (`agent_hub.pulls.store.write_pull`) keeps a review comment new to the
    hub as before and compares it with nothing: the record of its run and head and the retired counters stay as
    they are."""
    task, session = ops.session()
    repo = seed(ops, task)
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    parsed = {"agrees": Review(1, HEAD, "defects", 2), "differs": Review(1, HEAD, "no_defect", 0)}
    monkeypatch.setattr(a38_reviews, "read_comment_once", lambda body, **_: parsed.get(body))
    read_pull(ops, repo, "agrees", "differs")
    assert pull_counts(ops) == (0, 0, 1)
    assert ops.desk.rows("SELECT count(*) FROM hub.core_review WHERE comment_id IS NOT NULL") == [(2,)]


def read_pull(
    ops: Ops, repo: UUID, *bodies: str, records_decide: bool = False, head: str = HEAD, changed: int | None = None
) -> None:
    """The reader's write of #7 at `head` (`agent_hub.pulls.store.write_pull`) with one review comment per body, under
    the switch the reader passes (`records_decide` for a coordinated repository); `changed` the changed files GitHub
    counted (None: none counted)."""
    now = ops.hub.clock()
    kept = pull_store.Repo(repo, UUID(str(ops.desk.org)), REPO, None, "develop", None, "ok", 60, None, ())
    comments = tuple(Comment(comment_id=500 + n, author="reviewer", at=now, body=body) for n, body in enumerate(bodies))
    pull = Pull(
        number=7,
        title="Invented change",
        author="dev-one",
        draft=True,
        labels=(),
        state="open",
        base="develop",
        head="feature",
        head_sha=head,
        base_sha=HEAD,
        merged_by=None,
        created_at=now,
        updated_at=now,
        merged_at=None,
        closed_at=None,
        review_decision=None,
        mergeable="MERGEABLE",
        rollup=None,
        comment_count=len(comments),
        comments=comments,
        comments_cursor=None,
        checks=(),
        checks_cursor=None,
        changed_files=changed,
    )
    context = pull_store.Context(records_decide=records_decide)
    with ops.hub.pool.connection() as connection, connection.transaction():
        pull_store.write_pull(connection, kept, pull, context, cause="read", now=now)


@in_addition
def test_while_the_comment_decides_the_record_writes_no_review_row_and_no_review_column(ops: Ops) -> None:
    """`records_decide` off: an accepted record writes the record, its findings and the counts only - no row of
    `hub.core_review` and no review column of `hub.core_pull`, which the review comment alone keeps writing."""
    task, session = ops.session()
    repo = seed(ops, task)
    comment(ops, repo, result="defects", defects=2)
    before = ops.desk.rows(REVIEW_COLUMNS)
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    assert told(ops.register(verdict(ops, session, **CLEAN_REVIEW2)).json()) == ACCEPTED
    assert sorted(row[1] for row in records(ops)) == [1, 2]
    assert pull_counts(ops) == (0, 0, 1)  # nothing compared with the comment; the merge blocker counts
    assert record_reviews(ops) == []
    assert ops.desk.rows("SELECT count(*) FROM hub.core_review") == [(1,)]  # the comment's row alone
    assert ops.desk.rows(REVIEW_COLUMNS) == before


def test_with_records_decide_the_record_writes_its_review_row_and_the_review_columns(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`records_decide` on (the test hub's own state, every feature on): in the registration's transaction the record
    decides (`store.decide_review`) - its row of `hub.core_review` without a comment ID and the review columns of
    `hub.core_pull` from the records of the head; the counts stay, nothing is compared with the comment, and the
    comment's row stays as history."""
    monkeypatch.setattr(pull_store, "review2_model", lambda repo, base: None)  # the policy names no model here
    task, session = ops.session()
    repo = seed(ops, task)
    comment(ops, repo, result="defects", defects=2)
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    assert ops.desk.rows(REVIEW_COLUMNS) == [(1, "defects", HEAD, 0, None, None)]
    assert told(ops.register(verdict(ops, session, **CLEAN_REVIEW2)).json()) == ACCEPTED
    assert pull_counts(ops) == (0, 0, 1)  # nothing compared with the comment; the merge blocker counts
    assert record_reviews(ops) == [
        (1, HEAD, "defects", 1, None, None),
        (2, HEAD, "no_defect", 0, "model-a", False),
    ]
    assert ops.desk.rows(REVIEW_COLUMNS) == [(1, "defects", HEAD, 1, "no_defect", HEAD)]
    assert ops.desk.rows("SELECT count(*) FROM hub.core_review WHERE comment_id IS NOT NULL") == [(1,)]


@pytest.mark.parametrize("switches", [None, IN_ADDITION], ids=["records-decide-on", "records-decide-off"])
def test_a_record_puts_its_pull_request_into_the_readers_queue_after_its_commit(
    ops: Ops, switches: Switches | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cause 2 of #2474 (develop e539dff8a): the record's review row moves the pull request's `changed_at`, which makes
    the kept facts of the head stale (`hubfacts.fresh`), and nothing on GitHub changes after a record, so the sweep said
    `assessment_pending` until the reader read the pull request by chance. With `records_decide` on, the accepted
    record puts the pull request into the central reader's queue after the commit (`pulls.signals.RECORDED`, reason
    `review`) and nothing more; a repetition writes no row and queues nothing, nor does a record while the comment
    decides."""
    monkeypatch.setattr(pull_store, "review2_model", lambda repo, base: None)
    waiting = DirtyQueue()
    monkeypatch.setattr(handoff, "QUEUE", waiting)
    task, session = ops.session()
    repo = seed(ops, task)
    first = verdict(ops, session)
    assert told(ops.register(first).json()) == ACCEPTED
    queued = [Item(Key.pull(repo, 7), frozenset({"review"}))] if switches is None else []
    assert waiting.take() == queued
    for item in queued:
        waiting.done(item.key)
    assert told(ops.register(first).json()) == (*ACCEPTED[:3], True)
    assert waiting.stats() == {"waiting": 0, "reading": 0, "dropped": 0}


def test_the_signal_of_a_record_queues_the_pull_request_and_nothing_more(monkeypatch: pytest.MonkeyPatch) -> None:
    """`pulls.signals.on_recorded`, as `agent_hub.signals` delivers it: the key of the pull request with the reason
    `review` into the dirty queue (`handoff.enqueue`) and once to the next pass of the stored decisions
    (`decide.again`, KONZEPT E-101), in memory, no statement; the signal is the area's subscriber."""
    waiting = DirtyQueue()
    monkeypatch.setattr(handoff, "QUEUE", waiting)
    named: list[tuple[UUID, int]] = []
    monkeypatch.setattr(decide, "again", lambda repo_id, number: named.append((repo_id, number)))
    repo = UUID(str(uuid7()))
    pull_signals.on_recorded(pull_signals.RECORDED, {"repo_id": repo, "number": 7})
    pull_signals.on_recorded(pull_signals.RECORDED, {"repo_id": repo, "number": 7})  # coalesced into one read
    assert waiting.take() == [Item(Key.pull(repo, 7), frozenset({"review"}))]
    assert named == [(repo, 7)] * 2
    assert dict(pull_signals.SUBSCRIBERS) == {pull_signals.RECORDED: [pull_signals.on_recorded]}


@pytest.mark.parametrize("switches", [None, IN_ADDITION], ids=["records-decide-on", "records-decide-off"])
def test_a_reader_refresh_without_a_matching_comment_keeps_the_columns_of_the_record(
    ops: Ops, switches: Switches | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Defect 4 of Review 2: after a record decided through the registration, an ordinary read of the pull request
    without a review comment of its own (`write_pull` with `records_decide`, as the reader passes it for a coordinated
    repository) keeps the review columns the record wrote; off, neither the record nor the read writes any."""
    monkeypatch.setattr(pull_store, "review2_model", lambda repo, base: None)
    decided = switches is None
    task, session = ops.session()
    repo = seed(ops, task)
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    written = [(1, "defects", HEAD, 0, None, None) if decided else (0, None, None, 0, None, None)]
    assert ops.desk.rows(REVIEW_COLUMNS) == written
    read_pull(ops, repo, records_decide=decided)
    assert ops.desk.rows(REVIEW_COLUMNS) == written
    assert len(record_reviews(ops)) == int(decided)


@pytest.mark.parametrize("switches", [None, IN_ADDITION], ids=["records-decide-on", "records-decide-off"])
def test_the_coordinator_scope_names_review_comments_only(ops: Ops, switches: Switches | None) -> None:
    """Defect 2 of Review 2: a clean Review 1 comment of the author on an earlier head, then on the head a Review 1
    record with a merge blocker and a clean Review 2 record accepted through the registration - with `records_decide`
    on each writes its row of `hub.core_review` with the author and no comment ID. After a push the scope of a later
    Review 1 (`agent_hub.coordinator.scope`, ADR-1476) still answers comment IDs only: the reviewed head is the
    comment's (`carry.candidates`), and no row of a record is a finding."""
    task, session = ops.session()
    repo = seed(ops, task)
    earlier = ops.hub.clock() - timedelta(hours=1)
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, 7, 901, 1, %s, 'no_defect', 0, 'dev-one', %s, %s)",
        new_id(),
        ops.desk.org,
        repo,
        OLD,
        earlier,
        earlier,
    )
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    assert told(ops.register(verdict(ops, session, **CLEAN_REVIEW2)).json()) == ACCEPTED
    rows = [(1, HEAD, "defects"), (2, HEAD, "no_defect")] if switches is None else []
    assert [row[:3] for row in record_reviews(ops)] == rows
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", NEW, repo)
    with ops.hub.pool.connection() as connection:
        assert carry.candidates(connection, repo, 7, NEW, "dev-one") == {1: carry.Candidate(1, 901, OLD)}
        assert scope.findings(connection, repo, 7, NEW, earlier) == ()


def test_with_the_records_deciding_the_coordinator_reads_the_records_and_no_comment(ops: Ops) -> None:
    """docs/platform/pull-request-records.md, "With the record deciding" (ADR-1468 and ADR-1476 with the records): a
    clean Review 1 comment of the author on `OLD` from before the activation, then a clean Review 1 record of `OLD` and
    a Review 2 record of `HEAD` with a merge blocker. After a push the candidates of the carry-over and of the scope
    with `records` are the review records - the clean Review 1 record, never the comment - and the scope's findings
    are the records with merge blockers, Review 2 included, by their clear facts; without `records` both read as
    before."""
    task, session = ops.session()
    repo = seed(ops, task, head=OLD)
    earlier = ops.hub.clock() - timedelta(hours=1)
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, 7, 901, 1, %s, 'no_defect', 0, 'dev-one', %s, %s)",
        new_id(),
        ops.desk.org,
        repo,
        OLD,
        earlier,
        earlier,
    )
    clean = verdict(ops, session, head_sha=OLD, findings=[{"class": "hint"}])
    assert told(ops.register(clean).json()) == ACCEPTED
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", HEAD, repo)
    assert told(ops.register(verdict(ops, session, run=2, models=["model-a", "model-a"])).json()) == ACCEPTED
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", NEW, repo)
    kept: list[tuple[Any, ...]] = ops.desk.rows("SELECT run, id, at FROM hub.pull_record ORDER BY run")
    (_one, first, at), (_two, second, _at) = kept
    with ops.hub.pool.connection() as connection:
        found = carry.candidates(connection, repo, 7, NEW, "dev-one", records=True)
        assert found == {1: carry.Candidate(1, None, OLD, record_id=first)}
        assert carry.candidates(connection, repo, 7, NEW, "dev-one") == {1: carry.Candidate(1, 901, OLD)}
        assert scope.record_findings(connection, repo, 7, NEW, at) == (Found(str(second), 2, HEAD, 1),)
        assert scope.record_findings(connection, repo, 7, HEAD, at) == ()  # a record of the head is no earlier one
        assert scope.findings(connection, repo, 7, NEW, earlier) == ()


@in_addition
def test_the_pull_requests_records_of_an_unknown_pull_request_are_not_found(ops: Ops) -> None:
    """`store.pull_extension`, which the pull request's route calls after its own read found the pull request in the
    same transaction, with the head that read returned: one it does not find (an unlisting between the two reads) is
    `not_found`, as the route answers it, never a part of an answer."""
    task, _session = ops.session()
    seed(ops, task)
    org = UUID(str(ops.desk.org))
    with ops.hub.pool.connection() as connection:
        assert set(store.pull_extension(connection, org, REPO, 7, head=HEAD)) == {
            "counts",
            "head_records",
            "review_carry",
        }
        with pytest.raises(HubError) as missing:
            store.pull_extension(connection, org, REPO, 8, head=HEAD)
    assert missing.value.code == "not_found"


@in_addition
def test_the_pull_requests_records_are_those_of_the_head_it_is_given(ops: Ops) -> None:
    """`store.pull_extension` reads the records of the head it is given, never the head it reads again: after a push
    that moved the kept head, a read that returned the old head answers the old head's records and merge blockers."""
    task, session = ops.session()
    repo = seed(ops, task)
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", "b" * 40, repo)
    org = UUID(str(ops.desk.org))
    with ops.hub.pool.connection() as connection:
        old = store.pull_extension(connection, org, REPO, 7, head=HEAD)
        new = store.pull_extension(connection, org, REPO, 7, head="b" * 40)
    assert [(item["kind"], item["head_sha"]) for item in old["head_records"]] == [("review", HEAD)]
    assert old["counts"]["open_blockers"] == 1
    assert (new["head_records"], new["counts"]["open_blockers"]) == ([], 0)


@records_off
def test_with_the_switch_off_the_field_is_ignored_and_nothing_is_stored(ops: Ops) -> None:
    """While `pull_records` is off the verdict is decided and answered as before, with or without the field."""
    task, session = ops.session()
    seed(ops, task)
    body = verdict(ops, session)
    assert told(ops.register(body).json()) == PLAIN
    assert told(ops.register(body).json()) == (*PLAIN[:3], True)
    assert told(ops.register(verdict(ops, session, head_sha="b" * 40)).json()) == PLAIN
    assert told(ops.register(ops.request(session, TYPE)).json()) == PLAIN
    assert records(ops) == []
    assert pull_counts(ops) == (0, 0, 0)


@in_addition
def test_a_verdict_without_a_record_is_decided_as_before(ops: Ops) -> None:
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(ops.request(session, TYPE)).json()) == PLAIN
    assert records(ops) == []


@pytest.mark.parametrize("switches", [IN_ADDITION, RECORDS_OFF], ids=["records-in-addition", "records-off"])
def test_the_field_belongs_to_a_verdict_alone(ops: Ops) -> None:
    """`review_record` on another type is a malformed registration, in both states of the switch."""
    _task, session = ops.session()
    body = ops.request(session, "github.comment")
    body["review_record"] = facts()
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "request_invalid"


# ------------------------------------------------------------ to-dos from findings (ADR-2294 point 6, finding_classes)

TODOS_OFF = Switches("dev", IN_ADDITION.on - {features.FINDING_CLASSES})
"""Records in addition with `finding_classes` off: no finding opens a to-do."""
todos_off = pytest.mark.parametrize("switches", [TODOS_OFF], ids=["finding-classes-off"])
TODO_FINDING = [{"class": "task_todo"}]


def task_todos(ops: Ops, task: str) -> list[dict[str, Any]]:
    """The task's to-do list as the page reads it (`GET /v1/tasks/{task}/todos`)."""
    response = ops.scene.writer.browser.get(f"/v1/tasks/{task}/todos")
    assert response.status_code == 200, response.text
    return list(response.json()["todos"])


def pull_todos(ops: Ops) -> list[dict[str, Any]]:
    """The to-dos #7 left, as the pull request's page reads them
    (`GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos`)."""
    response = ops.scene.writer.browser.get(f"/v1/orgs/{ops.desk.org}/pulls/{REPO}/7/todos")
    assert response.status_code == 200, response.text
    return list(response.json()["todos"])


def left(ops: Ops, head: str = HEAD) -> int:
    """The to-dos #7 left, as the pull request's page counts them (`store.pull_extension`, `counts.todos_left`)."""
    with ops.hub.pool.connection() as connection:
        found = store.pull_extension(connection, UUID(str(ops.desk.org)), REPO, 7, head=head)
    return int(found["counts"]["todos_left"])


def mark_done(ops: Ops, session: str, todo: str, head: str = HEAD) -> None:
    """The session marks the to-do done by #7 at `head` (`task.todo_done`)."""
    fields: dict[str, Any] = {"todo_id": todo, "repo": REPO, "number": 7, "head_sha": head}
    answer = ops.register({**ops.request(session, "task.todo_done"), "task_todo": fields}).json()
    assert answer["state"] == "accepted", answer


def link(ops: Ops, repo: UUID, task: str, role: str) -> None:
    """A link of `task` to #7 in `role` (`hub.core_pull_task`)."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) VALUES (%s, %s, %s, 7, %s, NULL, %s, %s, 'operation', now())",
        new_id(),
        ops.desk.org,
        repo,
        task,
        new_id(),
        role,
    )


@in_addition
def test_a_registered_record_puts_its_todo_on_the_task_list_and_the_pull_page(ops: Ops) -> None:
    """The registration of an accepted review record opens a to-do of the task responsible for the pull request for its
    `task_todo` finding: the task's list and the pull request's page show it, with the record and the finding that
    opened it, and the pull request counts the to-do it left. A repetition opens nothing twice."""
    task, session = ops.session()
    seed(ops, task)
    body = verdict(ops, session, dedupe="one")
    assert told(ops.register(body).json()) == ACCEPTED
    listed = task_todos(ops, task)
    assert [(item["origin"], item["state"], item["finding_position"], item["pull"]) for item in listed] == [
        ("review", "open", 2, {"repo": REPO, "number": 7})
    ]
    assert listed[0]["record_id"] is not None
    assert [item["id"] for item in pull_todos(ops)] == [listed[0]["id"]]
    assert [row[3] for row in findings(ops)] == [None, UUID(listed[0]["id"]), None]
    assert (open_todos(ops, task), left(ops)) == (1, 1)
    # the same operation, the same verdict under a new operation ID, another record of the run and head
    assert told(ops.register(body).json()) == (*ACCEPTED[:3], True)
    assert told(ops.register(verdict(ops, session, dedupe="one")).json()) == DUPLICATE
    assert told(ops.register(verdict(ops, session, dedupe="two")).json()) == refused("review_recorded")
    assert [item["id"] for item in task_todos(ops, task)] == [listed[0]["id"]]
    assert (open_todos(ops, task), left(ops)) == (1, 1)


@in_addition
def test_the_todo_goes_to_the_responsible_task_not_to_the_reviewing_one(ops: Ops) -> None:
    """A reviewer whose task only reviewed the pull request opens the to-do in the list of the task responsible for
    it; the reviewer's own list stays empty."""
    author, _author_session = ops.session()
    reviewer, session = ops.session()
    repo = seed(ops, author)
    link(ops, repo, reviewer, "reviewed")
    assert told(ops.register(verdict(ops, session, findings=TODO_FINDING)).json()) == ACCEPTED
    assert [row[1:] for row in todo_rows(ops, author)] == [("review", "open", 1, 7)]
    assert todo_rows(ops, reviewer) == []
    assert (open_todos(ops, author), open_todos(ops, reviewer)) == (1, 0)


@in_addition
def test_a_finding_opens_a_done_todo_of_the_responsible_task_again(ops: Ops) -> None:
    """A `task_todo` finding that names a done to-do of the responsible task opens it again (`reopens`); one that is
    not done, or of another task, is refused with `finding` before anything is written."""
    task, session = ops.session()
    repo = seed(ops, task)
    assert told(ops.register(verdict(ops, session, findings=TODO_FINDING)).json()) == ACCEPTED
    ((todo, *_rest),) = todo_rows(ops, task)
    again = [{"class": "task_todo", "reopens": str(todo)}]
    # still open: nothing to open again
    assert told(ops.register(verdict(ops, session, run=2, findings=again)).json()) == refused("finding")
    mark_done(ops, session, str(todo))
    assert open_todos(ops, task) == 0
    assert told(ops.register(verdict(ops, session, run=2, findings=again)).json()) == ACCEPTED
    assert [row[:3] for row in todo_rows(ops, task)] == [(todo, "review", "open")]
    assert open_todos(ops, task) == 1
    assert left(ops) == 1  # a to-do opened again is no new to-do the pull request left
    assert sorted(str(row[3]) for row in findings(ops)) == [str(todo), str(todo)]
    # a to-do of another task is no to-do of the responsible task, whatever its state
    _other, other_session = ops.session()
    no_fields: dict[str, Any] = {}
    added = ops.register({**ops.request(other_session, "task.todo_add"), "task_todo": no_fields}).json()
    assert added["state"] == "accepted", added
    named = [{"class": "task_todo", "reopens": str(added["todo"]["todo"]["id"])}]
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", NEW, repo)
    assert told(ops.register(verdict(ops, session, head_sha=NEW, findings=named)).json()) == refused("finding")
    assert open_todos(ops, task) == 1
    assert len(records(ops)) == 2


@in_addition
def test_without_a_responsible_task_a_task_todo_finding_opens_nothing(ops: Ops) -> None:
    """A pull request without a responsible task keeps its `task_todo` findings in the record and opens no to-do; a
    finding that names a to-do to open again is refused with `finding`, since no task is there to hold it."""
    task, session = ops.session()
    repo = seed(ops, None)
    link(ops, repo, task, "reviewed")  # a link of the reviewer that makes no task responsible
    assert ops.desk.rows("SELECT responsible_task FROM hub.core_pull WHERE repo_id = %s", repo) == [(None,)]
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    assert [row[3] for row in findings(ops)] == [None, None, None]
    assert todo_rows(ops, task) == []
    named = [{"class": "task_todo", "reopens": REOPENS}]
    assert told(ops.register(verdict(ops, session, run=2, findings=named)).json()) == refused("finding")
    assert len(records(ops)) == 1


@in_addition
def test_a_full_list_refuses_the_record_before_anything_is_written(ops: Ops) -> None:
    """The decision refuses a record whose `task_todo` findings would pass the limit of open to-dos
    (`open_todos_limit`) before anything is written; a record that opens nothing is stored all the same."""
    task, session = ops.session()
    seed(ops, task)
    ops.desk.execute("UPDATE hub.task SET open_todos = %s WHERE id = %s", lists.MAX_OPEN_TODOS, task)
    assert told(ops.register(verdict(ops, session)).json()) == refused("open_todos_limit")
    assert (records(ops), findings(ops), todo_rows(ops, task)) == ([], [], [])
    assert audited(ops) == [("operation.rejected", "open_todos_limit")]
    assert told(ops.register(verdict(ops, session, findings=[{"class": "hint"}])).json()) == ACCEPTED
    assert open_todos(ops, task) == lists.MAX_OPEN_TODOS


@todos_off
def test_with_finding_classes_off_no_finding_opens_a_todo(ops: Ops) -> None:
    """Off, the record is stored as before the switch: its findings without their `reopens`, no to-do, nothing read
    for them, and a named to-do refuses nothing."""
    task, session = ops.session()
    seed(ops, task)
    named = [{"class": "task_todo"}, {"class": "task_todo", "reopens": REOPENS}]
    assert told(ops.register(verdict(ops, session, findings=named)).json()) == ACCEPTED
    assert findings(ops) == [(1, "task_todo", None, None), (2, "task_todo", None, None)]
    assert todo_rows(ops, task) == []
    assert open_todos(ops, task) == 0


def _refused_enums(node: Any) -> list[list[str]]:
    """Every list of reasons of a `review_record.refused` in the schema."""
    found: list[list[str]] = []
    if isinstance(node, dict):
        field = node.get("review_record")
        if isinstance(field, dict):
            for shape in [field, *field.get("oneOf", [])]:
                reasons = shape.get("properties", {}).get("refused", {}).get("enum")
                if reasons is not None:
                    found.append(reasons)
        for value in node.values():
            found.extend(_refused_enums(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_refused_enums(value))
    return found


@in_addition
def test_the_runner_reads_the_answers_of_the_hub(ops: Ops) -> None:
    """The runner's parser (`agent_runner.operations.register.parse_decision`) reads the hub's real answers and the
    session's sentence names the reason; the field it sends is the one the hub takes."""
    task, session = ops.session()
    seed(ops, task)
    record = {"run": 1, "passes": 2, "models": ["model-a", "model-b"], "findings": FINDINGS}
    params = {"repo": REPO, "number": 7, "head_sha": HEAD.upper(), "record": record}
    sent = runner_record.field(TYPE, params, enabled=True)
    assert sent == {"review_record": facts()}
    assert runner_record.field(TYPE, params, enabled=False) == {}
    assert runner_record.field("github.comment", params, enabled=True) == {}
    body = ops.request(session, TYPE)
    body.update(sent)
    accepted = parse_decision(ops.register(body).json())
    assert (accepted.review_record, accepted.record_refused) == (True, None)
    body = ops.request(session, TYPE)
    body.update(sent)
    refusal = parse_decision(ops.register(body).json())
    assert (refusal.review_record, refusal.record_refused) == (False, "review_recorded")
    assert runner_record.message("review_recorded").startswith("review_record=review_recorded: ")
    body = ops.request(session, TYPE)
    body.update(runner_record.field(TYPE, {**params, "number": 8}, enabled=True))
    unrecorded = parse_decision(ops.register(body).json())
    assert (unrecorded.state, unrecorded.review_record, unrecorded.record_refused) == ("accepted", False, "not_kept")
    assert set(runner_record.REFUSED_SENTENCES) == set(review_records.REASONS)
    assert runner_record.HUB_API <= runner_record.HUB_VISUAL < runner_record.HUB_CLASS < pull_note.HUB_API < API


@pytest.mark.parametrize(
    ("change", "valid"),
    [
        ({}, True),
        ({"findings": []}, True),
        ({"findings": [{"class": "task_todo", "reopens": "0193002d-0000-7000-8000-000000000042"}]}, True),
        ({"findings": [{"class": "merge_blocker"}]}, True),  # the hub refuses it with its reason (`harm_missing`)
        ({"findings": [{"class": "hint"}] * 51}, True),  # the hub refuses it with its reason (`findings_limit`)
        ({"findings": [{"class": "hint"}] * 101}, False),
        ({"findings": [{"class": "nit"}]}, False),
        ({"findings": [{"class": "merge_blocker", "harm": "style"}]}, False),
        ({"findings": [{"class": "hint", "note": "text"}]}, False),
        # a value of another type is out of form, never an error of the check
        ({"findings": [{"class": ["hint"]}]}, False),
        ({"findings": [{"class": "merge_blocker", "harm": {"data": 1}}]}, False),
        ({"run": 3}, False),
        ({"run": True}, False),
        ({"passes": 6}, False),
        ({"models": []}, False),
        ({"models": ["bad model"]}, False),
        ({"extra": 1}, False),
    ],
)
def test_the_runner_checks_the_form_of_the_record(change: dict[str, Any], valid: bool) -> None:
    """The local check of `record` (`agent_runner.operations.checks.RECORD`, the form of
    `contracts/ops/objects.json#/$defs/review_record`); the hub checks the rest of the closed lists with its reasons."""
    value = {"run": 1, "passes": 2, "models": ["model-a"], "findings": FINDINGS, **change}
    assert checks.RECORD(value) is valid


def test_the_reasons_are_those_of_the_contract() -> None:
    """The reasons of an accepted answer and of a rejection, in that order of the contract; the audit details list the
    same with `accepted` for a stored record."""
    found = [tuple(reasons) for reasons in _refused_enums(json.loads(CONTRACT.read_text()))]
    assert found == [review_records.ACCEPTING, review_records.REFUSING]
    assert set(review_records.ACCEPTING) | set(review_records.REFUSING) == set(review_records.REASONS)
    audit = CONTRACT.parents[1] / "audit"
    accepted = json.loads((audit / "operation.accepted.json").read_text())["properties"]["review_record"]["enum"]
    rejected = json.loads((audit / "operation.rejected.json").read_text())["properties"]["review_record"]["enum"]
    assert tuple(accepted) == (review_records.ACCEPTED, review_records.DECIDES, *review_records.ACCEPTING)
    assert tuple(rejected) == review_records.REFUSING


def test_the_outcome_and_its_field() -> None:
    """What H3f decided for a decision (`review_records.outcome`) and the field of the answer and of a repetition
    (`review_records.field`)."""
    new = review_records.Decision(record=cast(Any, object()))
    soft = review_records.Decision(reason="not_kept")
    hard = review_records.Decision(reason="stale_head")
    assert review_records.outcome(None, state="accepted", refused=False) is None
    assert review_records.outcome(new, state="accepted", refused=False) == review_records.ACCEPTED
    assert review_records.outcome(soft, state="accepted", refused=False) == "not_kept"
    assert review_records.outcome(hard, state="rejected", refused=True) == "stale_head"
    # another check decided: H3f decided nothing of the written decision
    assert review_records.outcome(hard, state="rejected", refused=False) is None
    assert review_records.outcome(new, state="duplicate", refused=False) is None
    assert review_records.refusal(soft) is None
    assert review_records.refusal(hard) == ("rejected", "params_invalid")
    assert review_records.field(None) == {}
    assert review_records.field(review_records.ACCEPTED) == {"review_record": {"accepted": True}}
    assert review_records.field("not_core") == {"review_record": {"refused": "not_core"}}


# --------------------------------------------------------------------------------- the review claim and records

KEPT = tag("dfxswiss/agent#7")
UNWATCHED = tag("dfxswiss/agent#8")


def watch(owner: psycopg.Connection[Any], scene: Scene, link: str, repo: UUID | None) -> None:
    """The workgroup's link of a pull request and its watch, naming the core pull request it resolved to."""
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, 1, %s, %s, %s, %s)",
        (scene.wg, link, scene.task, scene.session, NOW),
    )
    owner.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
        " VALUES (%s, 1, %s, 'clean', %s, %s, %s, %s)",
        (scene.wg, link, NOW, NOW, repo, None if repo is None else NUMBER),
    )


def claim_facts(link: str) -> reviews.ReviewFacts:
    return reviews.ReviewFacts.model_validate(
        {
            "review": True,
            "run": "first",
            "head": SCENE_HEAD,
            "defects": 0,
            "blocks_merge": None,
            "posted": [],
            "pull": {"epoch": 1, "tag": link},
        }
    )


def claim(writer: psycopg.Connection[Any], scene: Scene, link: str, *, records: bool) -> bool:
    with writer.transaction():
        return reviews.claim(
            writer, "github.comment", claim_facts(link), wg_id=scene.wg, operation=uuid7(), now=NOW, records=records
        )


def claims(writer: psycopg.Connection[Any], scene: Scene) -> int:
    row = writer.execute("SELECT count(*) FROM hub.review_claim WHERE wg_id = %s", (scene.wg,)).fetchone()
    assert row is not None
    return int(row[0])


def test_with_records_a_review_of_a_core_pull_request_claims_nothing(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    scene = make_scene(writer)
    watch(owner, scene, KEPT, scene.repo)
    assert claim(writer, scene, KEPT, records=True)
    assert claim(writer, scene, KEPT, records=True)  # the record's uniqueness refuses a second one, not the claim
    assert claims(writer, scene) == 0
    pull = claim_facts(KEPT).pull
    assert pull is not None
    assert reviews.recorded(writer, pull, scene.wg)


def test_off_or_for_another_pull_request_the_claim_holds_as_before(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    scene = make_scene(writer)
    watch(owner, scene, KEPT, scene.repo)
    watch(owner, scene, UNWATCHED, None)  # a pull request the watch did not resolve to a core pull request
    assert claim(writer, scene, KEPT, records=False)
    assert not claim(writer, scene, KEPT, records=False)  # ADR-1145: the second review of the head is refused
    assert claim(writer, scene, UNWATCHED, records=True)
    assert not claim(writer, scene, UNWATCHED, records=True)
    unknown = tag("dfxswiss/agent#9")  # a tag no link of the workgroup names
    assert claim(writer, scene, unknown, records=True)
    assert claims(writer, scene) == 3


def test_a_repository_the_hub_does_not_coordinate_or_no_longer_lists_keeps_the_claim(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    for change in ("coordinated = false", "unlisted_at = now()"):
        scene = make_scene(writer)
        watch(owner, scene, KEPT, scene.repo)
        owner.execute(f"UPDATE hub.core_repo SET {change} WHERE id = %s", (scene.repo,))
        assert claim(writer, scene, KEPT, records=True)
        assert not claim(writer, scene, KEPT, records=True)
        assert claims(writer, scene) == 1


def test_the_recorded_pull_statement_reads_by_keys(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """`reviews.RECORDED_PULL` (ADR-1191: every statement under an endpoint within the maximum): with scans off it finds
    the watch by its primary key and the repository by its key - no sequential scan, no sort."""
    scene = make_scene(writer)
    watch(owner, scene, KEPT, scene.repo)
    pull = claim_facts(KEPT).pull
    assert pull is not None
    with writer.transaction():
        for setting in ("enable_seqscan", "enable_bitmapscan"):
            writer.execute(f"SET LOCAL {setting} = off")
        explaining: Any = Explaining(writer)
        assert reviews.recorded(explaining, pull, scene.wg)
    [(query, plan)] = explaining.plans
    assert query == reviews.RECORDED_PULL
    assert "Seq Scan" not in plan, plan
    assert "Sort" not in plan, plan
    assert "pr_link_watch_pkey" in plan, plan
    assert "core_repo_pkey" in plan, plan


# --------------------------------------------------------------------------------- the end of the review comments


def test_with_records_a_review_comment_of_a_core_pull_request_is_ended(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any]
) -> None:
    """`reviews.ended` (docs/platform/pull-request-records.md, "When the comments end"): with `records_decide` a review
    comment of a pull request whose review the record decides; off, of another pull request, not a review, without
    facts or of another type, never."""
    scene = make_scene(writer)
    watch(owner, scene, KEPT, scene.repo)
    watch(owner, scene, UNWATCHED, None)
    found = claim_facts(KEPT)
    with writer.transaction():
        assert reviews.ended(writer, "github.comment", found, wg_id=scene.wg, records=True)
        assert not reviews.ended(writer, "github.comment", found, wg_id=scene.wg, records=False)
        unknown, plain = claim_facts(tag("dfxswiss/agent#9")), found.model_copy(update={"review": False})
        for other in (claim_facts(UNWATCHED), unknown, plain):
            assert not reviews.ended(writer, "github.comment", other, wg_id=scene.wg, records=True)
        assert not reviews.ended(writer, "github.comment", None, wg_id=scene.wg, records=True)
        assert not reviews.ended(writer, "task.set_title", found, wg_id=scene.wg, records=True)
    assert reviews.ENDED_CODE == "params_invalid"
    assert reviews.ENDED_CODE in REVIEW_CODES.values()  # a code every guest knows


ENDED = tag(f"{REPO}#7")
"""The link tag of #7 of the coordinated core repository `seed` writes."""


def linked(ops: Ops, task: str, session: str, repo: UUID, link: str) -> None:
    """The workgroup's link of `link` and its watch, naming #7 of the core repository `repo` (`reviews.recorded`)."""
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        ops.desk.wg,
        link,
        task,
        session,
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
        " VALUES (%s, 1, %s, 'clean', now(), now(), %s, 7)",
        ops.desk.wg,
        link,
        repo,
    )


def comment_facts(link: str) -> dict[str, Any]:
    """`review_once` of a clean Review 1 comment of `link` at `HEAD` whose head holds no review yet."""
    pull = {"epoch": 1, "tag": link}
    found: dict[str, Any] = {"review": True, "run": "first", "head": HEAD, "defects": 0, "blocks_merge": None}
    return {**found, "posted": [], "pull": pull}


def ended_detail(ops: Ops, operation: object) -> list[tuple[Any, ...]]:
    """The `review_ended` detail of the decision's audit row of `operation` (null when the row names none)."""
    rows: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT detail->>'review_ended' FROM hub.audit WHERE target_kind = 'operation' AND target_id = %s"
        " AND action = 'operation.rejected'",
        str(operation),
    )
    return rows


def test_with_records_the_hub_refuses_the_review_comment_and_the_record_replaces_it(ops: Ops) -> None:
    """The test hub's state, `records_decide` on: H3b refuses a review comment of a pull request whose review the record
    decides with `params_invalid`, recorded like every refusal with the detail `review_ended`, and claims nothing. A
    device that did not announce `review.ended` gets no flag (an older runner's parser refuses every field it does not
    know), so its runner names the neutral reason of the code. A review comment of a pull request the record does not
    decide passes as before."""
    task, session = ops.session()
    repo = seed(ops, task)
    linked(ops, task, session, repo, ENDED)
    body = ops.request(session, "github.comment", review_once=comment_facts(ENDED))
    response = ops.register(body)
    assert response.status_code == 200, response.text
    assert response.json() == {"state": "rejected", "error_code": reviews.ENDED_CODE}
    assert ops.operation(str(body["operation_id"]))[:2] == ("rejected", reviews.ENDED_CODE)
    assert ended_detail(ops, body["operation_id"]) == [("true",)]
    assert ops.desk.rows("SELECT count(*) FROM hub.review_claim WHERE wg_id = %s", ops.desk.wg) == [(0,)]
    other = ops.request(session, "github.comment", review_once=comment_facts(tag(f"{REPO}#8")))
    assert ops.register(other).json() == {"state": "accepted"}
    neutral = failures.hub_reason("github.comment", "rejected", reviews.ENDED_CODE)
    assert "review.verdict" not in neutral
    assert not hasattr(failures, "ended_review")  # the runner never guesses the end from the code and the facts


def announce_ended(ops: Ops) -> None:
    """The scene's device announces `review.ended` (a runner that reads the flag)."""
    ops.desk.execute(
        "UPDATE hub.device SET features = array_append(features, %s) WHERE id = %s",
        device_features.REVIEW_ENDED,
        ops.device.id,
    )


@pytest.mark.parametrize("op_type", sorted(reviews.REVIEW_TYPES))
def test_a_device_that_announced_review_ended_gets_the_flag_also_on_a_repetition(ops: Ops, op_type: str) -> None:
    """`records_decide` on, a device that announced `review.ended`: the refusal of H3b names `review_ended: true` for
    `github.comment` and `web.request` alike, and a repetition of the registration answers the same from the audit row;
    its runner then names `review.verdict` (`failures.REVIEW_ENDED`)."""
    task, session = ops.session()
    repo = seed(ops, task)
    linked(ops, task, session, repo, ENDED)
    announce_ended(ops)
    body = ops.request(session, op_type, review_once=comment_facts(ENDED))
    expected = {"state": "rejected", "error_code": reviews.ENDED_CODE, "review_ended": True}
    assert ops.register(body).json() == expected
    assert ops.register(body).json() == {**expected, "replayed": True}
    assert ended_detail(ops, body["operation_id"]) == [("true",)]
    assert "review.verdict" in failures.REVIEW_ENDED


def test_a_merge_signal_of_the_wrong_shape_names_no_flag(ops: Ops) -> None:
    """A Review 2 whose merge signal is not in the shape of the switch `finding_classes` (on in the test hub:
    `blocks_merge` in place of `merge_blockers`, ADR-2294) is refused with the same `params_invalid` and the same kind
    of facts, also for a pull request whose review the record decides and from a device that announced `review.ended`:
    no flag and no detail, so the runner keeps the neutral reason."""
    task, session = ops.session()
    repo = seed(ops, task)
    linked(ops, task, session, repo, ENDED)
    announce_ended(ops)
    wrong = {**comment_facts(ENDED), "run": "second", "blocks_merge": False}
    body = ops.request(session, "github.comment", review_once=wrong)
    assert ops.register(body).json() == {"state": "rejected", "error_code": reviews.OUTDATED_CODE}
    assert ended_detail(ops, body["operation_id"]) == [(None,)]


@in_addition
def test_with_records_off_the_review_comment_is_accepted_and_claimed_as_before(ops: Ops) -> None:
    """`records_decide` off: the same review comment is accepted and claims its row (ADR-1145), as before."""
    task, session = ops.session()
    repo = seed(ops, task)
    linked(ops, task, session, repo, ENDED)
    body = ops.request(session, "github.comment", review_once=comment_facts(ENDED))
    assert ops.register(body).json() == {"state": "accepted"}
    assert ops.desk.rows("SELECT count(*) FROM hub.review_claim WHERE wg_id = %s", ops.desk.wg) == [(1,)]
