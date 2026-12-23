"""U-HUB-operations (docs/platform/pull-request-records.md, "How a review is recorded"): check H3f of
`POST /v1/device/operations` - the review record of a `review.verdict`, named in clear by the runner beside the sealed
parameters (`review_record`), checked and stored by the hub in the accepting transaction, behind the switch
`pull_records`; the record decides only with `records_decide`, else the comment does and the two are compared."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.features import Switches
from agent_hub.operations import register, review_records
from agent_hub.operations.device_state import API
from agent_hub.pulls import a38_reviews
from agent_hub.pulls import store as pull_store
from agent_hub.pulls.a38_reviews import Review
from agent_hub.pulls.graphql import Comment, Pull
from agent_hub.records import store
from agent_runner.operations import checks
from agent_runner.operations import review_record as runner_record
from agent_runner.operations.register import parse_decision
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.orgs.support import new_id

TYPE = "review.verdict"
REPO = "invented-org/invented-core"
HEAD = "a" * 40
IN_ADDITION = Switches("dev", frozenset(features.FEATURES) - {features.RECORDS_DECIDE})
"""Records in addition: `pull_records` on, `records_decide` off - the comment decides."""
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
        " false, now(), 'reconcile')",
        new_id(),
        ops.desk.org,
        repo,
        head,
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


def verdict(ops: Ops, session: str, **change: Any) -> dict[str, Any]:
    body = ops.request(session, TYPE)
    body["review_record"] = facts(**change)
    return body


def told(answer: dict[str, Any]) -> tuple[Any, ...]:
    """What H3f decides of an answer: its state, code, field `review_record` and whether it is a repetition."""
    return answer["state"], answer.get("error_code"), answer.get("review_record"), answer.get("replayed", False)


def refused(reason: str) -> tuple[Any, ...]:
    return "rejected", "params_invalid", {"refused": reason}, False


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


def record_reviews(ops: Ops) -> list[tuple[Any, ...]]:
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT run, head_sha, result, defects, model, blocks_merge FROM hub.core_review"
            " WHERE record_id IS NOT NULL ORDER BY run"
        ),
    )


def pull_counts(ops: Ops) -> tuple[Any, ...]:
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
    assert findings(ops) == [
        (1, "merge_blocker", "regression", None),
        (2, "task_todo", None, None),
        (3, "hint", None, None),
    ]
    assert record_reviews(ops) == []
    assert pull_counts(ops) == (0, 0, 1)  # no comment of the head yet: nothing compared; the merge blocker counts
    assert told(ops.register(body).json()) == (*ACCEPTED[:3], True)
    assert len(records(ops)) == 1


@in_addition
@pytest.mark.parametrize(
    ("result", "defects", "agreement"),
    [
        ("defects", 2, (1, 0)),  # a merge blocker and a to-do are two defects; a hint is none
        ("defects", 3, (0, 1)),
        ("no_defect", 0, (0, 1)),
        ("invalid", None, (0, 1)),
    ],
)
def test_the_record_is_compared_with_the_comment_the_reader_keeps(
    ops: Ops, result: str, defects: int | None, agreement: tuple[int, int]
) -> None:
    task, session = ops.session()
    repo = seed(ops, task)
    comment(ops, repo, result=result, defects=defects)
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    assert pull_counts(ops)[:2] == agreement


@in_addition
def test_a_comment_read_after_the_record_is_compared_by_the_reader(ops: Ops) -> None:
    """The reader's side (`store.compare_with_record`, called for a comment new to the hub): a Review 2 comment names
    its model, which must be the model of every lane of the record."""
    task, session = ops.session()
    repo = seed(ops, task)
    one_model = {"run": 2, "models": ["model-a", "model-a"], "findings": [{"class": "hint"}]}
    assert told(ops.register(verdict(ops, session, **one_model)).json()) == ACCEPTED
    with ops.hub.pool.connection() as connection:
        assert store.compare_with_record(connection, repo, 7, HEAD, run=2, comment=("no_defect", 0, "model-a")) is True
        assert store.compare_with_record(connection, repo, 7, HEAD, run=2, comment=("no_defect", 0, "model-b")) is False
        # no record of Review 1
        assert store.compare_with_record(connection, repo, 7, HEAD, run=1, comment=("no_defect", 0, None)) is None
    assert pull_counts(ops)[:2] == (1, 1)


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
        ({"head_sha": "b" * 40}, "stale_head"),
        ({"repo": "invented-org/elsewhere"}, "not_core"),
        ({"number": 8}, "not_kept"),
    ],
)
def test_a_record_out_of_the_rules_is_refused_with_its_reason(ops: Ops, change: dict[str, Any], reason: str) -> None:
    task, session = ops.session()
    seed(ops, task)
    body = verdict(ops, session, **change)
    assert told(ops.register(body).json()) == refused(reason)
    assert records(ops) == []
    assert findings(ops) == []
    # a repetition keeps the refusal with the reason the facts give now
    assert told(ops.register(body).json())[:3] == refused(reason)[:3]


@in_addition
def test_a_session_whose_task_has_no_link_of_the_pull_request_is_refused(ops: Ops) -> None:
    other_task, _other = ops.session()
    _task, session = ops.session()
    seed(ops, other_task)
    assert told(ops.register(verdict(ops, session)).json()) == refused("not_reviewer")
    assert records(ops) == []


@in_addition
def test_an_unlisted_repository_is_no_core_repository(ops: Ops) -> None:
    task, session = ops.session()
    seed(ops, task, listed=False)
    assert told(ops.register(verdict(ops, session)).json()) == refused("not_core")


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
def test_a_refusal_that_would_pass_now_is_replayed_never_accepted(ops: Ops) -> None:
    task, session = ops.session()
    repo = seed(ops, task, head="b" * 40)
    body = verdict(ops, session)
    assert told(ops.register(body).json()) == refused("stale_head")
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s WHERE repo_id = %s", HEAD, repo)
    assert told(ops.register(body).json())[:3] == refused("replayed")[:3]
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
    monkeypatch.setattr(register, "_person_refusal", lambda connection, request, task: ("rejected", "params_invalid"))
    assert told(ops.register(verdict(ops, session)).json()) == ("rejected", "params_invalid", None, False)
    assert records(ops) == []


@in_addition
def test_the_reader_compares_each_new_comment_once(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reader's write of the pull request (`agent_hub.pulls.store.write_pull` with `records`) compares a review
    comment new to the hub with the record of its run and head, once: a second read of the same comment counts
    nothing; a reader without the switch compares nothing."""
    task, session = ops.session()
    repo = seed(ops, task)
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    reviews = {
        "agrees": Review(1, HEAD, "defects", 2),
        "differs": Review(1, HEAD, "no_defect", 0),
    }
    monkeypatch.setattr(a38_reviews, "read_comment_once", reviews.get)
    now = ops.hub.clock()
    kept = pull_store.Repo(repo, UUID(str(ops.desk.org)), REPO, None, "develop", None, "ok", 60, None, ())

    def read(*bodies: str, records: bool = True) -> None:
        comments = tuple(
            Comment(comment_id=500 + n, author="reviewer", at=now, body=body) for n, body in enumerate(bodies)
        )
        pull = Pull(
            number=7,
            title="Invented change",
            author="dev-one",
            draft=True,
            labels=(),
            state="open",
            base="develop",
            head="feature",
            head_sha=HEAD,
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
        )
        context = pull_store.Context(frozenset(), (), records=records)
        with ops.hub.pool.connection() as connection, connection.transaction():
            pull_store.write_pull(connection, kept, pull, context, cause="read", now=now)

    read("agrees")
    assert pull_counts(ops)[:2] == (1, 0)
    read("agrees")  # the same comment again: compared once
    assert pull_counts(ops)[:2] == (1, 0)
    read("agrees", "differs")  # a new comment of the same run and head
    assert pull_counts(ops)[:2] == (1, 1)
    read("agrees", "differs", "agrees", records=False)  # without the switch nothing is compared
    assert pull_counts(ops)[:2] == (1, 1)


def test_with_records_deciding_the_record_writes_the_review_row_and_columns(ops: Ops) -> None:
    """The test hub's own state: every feature on, `records_decide` too - the record is the source of a row of
    `hub.core_review` and of the run's review columns of `hub.core_pull`, by the reader's rules."""
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(verdict(ops, session)).json()) == ACCEPTED
    assert record_reviews(ops) == [(1, HEAD, "defects", 2, None, None)]
    clean = {"run": 2, "models": ["model-a", "model-a"], "findings": [{"class": "hint"}]}
    assert told(ops.register(verdict(ops, session, **clean)).json()) == ACCEPTED
    assert record_reviews(ops) == [(1, HEAD, "defects", 2, None, None), (2, HEAD, "no_defect", 0, "model-a", False)]
    columns = ops.desk.rows(
        "SELECT review1_count, review1_result, review1_head_sha, review2_count, review2_result, review2_head_sha"
        " FROM hub.core_pull"
    )
    assert columns == [(1, "defects", HEAD, 1, "no_defect", HEAD)]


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


def _refused_enums(node: Any) -> list[list[str]]:
    """Every list of reasons of a `review_record.refused` in the schema."""
    found: list[list[str]] = []
    if isinstance(node, dict):
        field = node.get("review_record")
        if isinstance(field, dict):
            reasons = field.get("properties", {}).get("refused", {}).get("enum")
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
    assert runner_record.message(refusal.record_refused).startswith("review_record=review_recorded: ")
    assert set(runner_record.REFUSED_SENTENCES) == set(review_records.REASONS)
    assert runner_record.HUB_API == API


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
    assert [tuple(found) for found in _refused_enums(json.loads(CONTRACT.read_text()))] == [review_records.REASONS]
