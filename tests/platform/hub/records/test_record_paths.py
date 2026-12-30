"""U-HUB-records without PostgreSQL (docs/platform/pull-request-records.md): the accepting path of the kinds `notice`,
`release` and `visual_review` from the runner's facts to the record the hub stores, each step the real one, with a
connection that answers the hub's statements by their text. The light check `platform-pr-check` runs it
(`tests/platform/light-consistency.json`), so an accepting path that never accepts fails before a merge; the same paths
with PostgreSQL, the stored row and its readers are the `test_the_accepting_path_*` tests of
`tests/platform/hub/operations/test_notice_records.py`, `test_release_records.py` and `test_visual_records.py`.

Per kind: the runner's formal check and facts (`agent_runner.operations.checks`, the kind's `field`), the hub's model
of the registration's field, the hub's decision (`notice_records.decide_for`, `release_records.decide`,
`review_records.decide_visual`), the one check of the complete record (`store.check`) and, for a session's notice, the
insert it writes (`hub_records.SessionNotice.store`). A refusal is decided before anything is stored."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.errors import HubError
from agent_hub.features import Switches
from agent_hub.operations import notice_records, release_records, review_records
from agent_hub.records import hub_records, store
from agent_hub.release import review_runs
from agent_runner.operations import checks, notice_record, release_record, review_record

REPO = "invented-org/invented-core"
HEAD = "a" * 40
REVIEWED = "b" * 40
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
ORG, WG, TASK, SESSION, REPO_ID, RECORD_ID, OPERATION = (UUID(int=index) for index in range(1, 8))
ALL = Switches("dev", frozenset(features.FEATURES))
"""Every switch on: each kind is stored and decides (`records_decide`)."""
IN_ADDITION = Switches("dev", frozenset(features.FEATURES) - {features.RECORDS_DECIDE})
"""`records_decide` off: each kind is stored beside its comment."""
CHANGES = [
    {"status": "modified", "path": "web/e2e/__screenshots__/home.png", "sha": "1" * 40},
    {"status": "added", "path": "web/e2e/__screenshots__/menu.png", "sha": "2" * 40},
]


class Answers:
    """A connection that answers each statement by its text (`rows`; a statement it does not know fails the test) and
    keeps every statement and its parameters in their order (`asked`)."""

    def __init__(self, rows: Mapping[str, tuple[Any, ...] | None]) -> None:
        self.rows = rows
        self.asked: list[tuple[str, Any]] = []
        self.row: tuple[Any, ...] | None = None

    def execute(self, query: str, params: Any = None) -> Answers:
        assert query in self.rows, query
        self.asked.append((query, params))
        self.row = self.rows[query]
        return self

    def fetchone(self) -> tuple[Any, ...] | None:
        return self.row

    def fetchall(self) -> list[tuple[Any, ...]]:
        return [] if self.row is None else [self.row]

    def statements(self) -> list[str]:
        return [query for query, _params in self.asked]


def connected(rows: Mapping[str, tuple[Any, ...] | None]) -> tuple[Answers, Any]:
    """The double and the same object as the hub's connection type (`psycopg.Connection`), which it stands in for."""
    answers = Answers(rows)
    return answers, cast(Any, answers)


@pytest.mark.parametrize(
    ("op_type", "params", "codes", "login"),
    [
        ("github.update_issue", {"state": "closed"}, ("closed",), None),
    ],
)
def test_a_notice_accepted_is_the_record_the_hub_writes(
    op_type: str, params: dict[str, Any], codes: tuple[str, ...], login: str | None
) -> None:
    given = {"repo": REPO, "number": 7, "notice": {"text": "Why."}, **params}
    checks.BETWEEN[op_type](given)
    facts = notice_records.NoticeFacts.model_validate(
        notice_record.field(op_type, given, enabled=True)["notice_record"]
    )
    answers, connection = connected({review_records.REPO: (REPO_ID,), review_records.PULL_HELD: (HEAD, True, False)})
    decision = notice_records.decide_for(
        connection, op_type, facts, switches=IN_ADDITION, org=ORG, task=TASK, session=SESSION, now=NOW
    )
    assert decision is not None
    assert (decision.reason, review_records.refusal(decision)) == (None, None)
    assert decision.notice is not None
    assert answers.statements() == [review_records.REPO, review_records.PULL_HELD]
    written, writer = connected({hub_records.INSERT: (RECORD_ID,)})
    assert decision.notice.store(writer) == RECORD_ID
    [(_query, values)] = written.asked
    assert (values["kind"], values["head"], values["session"], values["codes"], values["login"]) == (
        "notice",
        HEAD,
        SESSION,
        list(codes),
        login,
    )


@pytest.mark.parametrize(
    ("op_type", "facts"),
    [
        ("github.update_issue", {"closes": True, "waits_for": "owner-login"}),  # an issue update writes no label
        ("github.update_issue", {"closes": False, "waits_for": "owner-login"}),
        ("github.update_pull_request", {"closes": True, "waits_for": "owner-login"}),  # it never closes
        ("github.update_pull_request", {"closes": True, "waits_for": None}),
    ],
)
def test_a_notice_the_executor_does_not_carry_out_is_refused_before_anything_is_stored(
    op_type: str, facts: dict[str, Any]
) -> None:
    named = notice_records.NoticeFacts.model_validate({"repo": REPO, "number": 7, **facts})
    answers, connection = connected({review_records.REPO: (REPO_ID,)})
    decision = notice_records.decide_for(
        connection, op_type, named, switches=IN_ADDITION, org=ORG, task=TASK, session=SESSION, now=NOW
    )
    assert decision is not None
    assert (decision.reason, decision.notice, review_records.refusal(decision)) == (
        "notice_facts",
        None,
        ("rejected", review_records.CODE),
    )
    assert answers.statements() == [review_records.REPO]


def release_facts() -> release_records.ReleaseFacts:
    given = {"head_sha": HEAD, "type": "release_review", "outcome": "pass", "findings": 0}
    params = {"repo": REPO, "number": 7, "body": "Release review: no findings.", "release_record": given}
    checks._schema("github.comment", params)
    sent = release_record.field("github.comment", params, enabled=True)["release_record"]
    return release_records.ReleaseFacts.model_validate(sent)


def decided(connection: Any, switches: Switches) -> review_records.Decision:
    """The hub's decision on the comment of a main session with the facts of `release_facts`."""
    found = release_records.decide(
        connection,
        "github.comment",
        release_facts(),
        switches=switches,
        org=ORG,
        task=TASK,
        session=SESSION,
        main=True,
        now=NOW,
    )
    assert found is not None
    return found


@pytest.mark.parametrize("switches", [IN_ADDITION, ALL])
def test_a_release_accepted_is_the_complete_record_the_store_takes(switches: Switches) -> None:
    """The result of a review a person started with this task; its comment is never posted."""
    row = (TASK, ORG, WG, REPO_ID, REPO, 7, "release_review", "main", HEAD, "running")
    answers, connection = connected({review_runs._OF_TASK: row})
    decision = decided(connection, switches)
    assert (decision.reason, decision.accepted_as, review_records.refusal(decision)) == (
        None,
        release_records.ALONE,
        None,
    )
    assert decision.run == review_runs.Run(*row)
    assert decision.record is not None
    assert decision.record.release == store.Release("release_review", "pass", 0, "main")
    store.check(decision.record)  # the one check `insert_record` makes before it writes: it passes
    assert answers.statements() == [review_runs._OF_TASK]


def test_a_release_record_of_a_task_nobody_started_a_review_with_is_refused() -> None:
    rows = {review_runs._OF_TASK: None, review_records.REPO: (REPO_ID,), release_records.PULL: (HEAD, True)}
    answers, connection = connected(rows)
    decision = decided(connection, ALL)
    assert (decision.reason, decision.record, review_records.refusal(decision)) == (
        "not_started",
        None,
        ("rejected", review_records.CODE),
    )
    assert answers.statements() == list(rows)


@pytest.mark.parametrize(
    ("switches", "reason", "refused"),
    [
        (IN_ADDITION, "not_kept", None),  # the comment is posted, as without the record
        (ALL, release_records.NOT_SYNCED, ("rejected", review_records.CODE)),  # the record alone would count
    ],
)
def test_a_release_of_a_pull_request_not_read_yet(switches: Switches, reason: str, refused: Any) -> None:
    rows = {review_runs._OF_TASK: None, review_records.REPO: (REPO_ID,), release_records.PULL: None}
    answers, connection = connected(rows)
    decision = decided(connection, switches)
    assert (decision.reason, decision.record, review_records.refusal(decision)) == (reason, None, refused)
    assert answers.statements() == list(rows)
    outside, elsewhere = connected({review_runs._OF_TASK: None, review_records.REPO: None})
    found = decided(elsewhere, switches)
    assert (found.reason, review_records.refusal(found)) == ("not_core", None)  # outside the core as before
    assert outside.statements() == [review_runs._OF_TASK, review_records.REPO]


def visual_facts(**change: Any) -> review_records.VisualFacts:
    visual = {"base_sha": REVIEWED, "defects": 0, "files": CHANGES}
    params = {"repo": REPO, "number": 7, "head_sha": HEAD, "outcome": "passed", "summary": "Fine.", "visual": visual}
    checks._schema("review.verdict", params)
    checks.BETWEEN["review.verdict"](params)
    sent = review_record.visual_field("review.verdict", params, enabled=True)["visual_record"]
    return review_records.VisualFacts.model_validate({**sent, **change})


@pytest.mark.parametrize(("switches", "outcome"), [(IN_ADDITION, "accepted"), (ALL, review_records.DECIDES)])
def test_a_visual_review_accepted_is_the_complete_record_the_store_takes(switches: Switches, outcome: str) -> None:
    """The record is built complete, with its visual facts, before its one check: a valid visual review is accepted
    (it was refused with `visual_facts` while the facts came after the check)."""
    facts = visual_facts()
    answers, connection = connected({review_records.REPO: (REPO_ID,), review_records.PULL_HELD: (HEAD, True, False)})
    decision = review_records.decide_visual(
        connection,
        "review.verdict",
        facts,
        switches=switches,
        org=ORG,
        wg=WG,
        task=TASK,
        session=SESSION,
        operation=OPERATION,
        now=NOW,
    )
    assert decision is not None
    assert (decision.reason, decision.accepted_as, review_records.refusal(decision)) == (None, outcome, None)
    assert decision.record is not None
    assert decision.record.visual == facts.visual()
    store.check(decision.record)  # the one check `insert_record` makes before it writes: it passes
    assert answers.statements() == [review_records.REPO, review_records.PULL_HELD]


def test_a_visual_review_out_of_the_rules_is_refused_before_the_pull_request_is_read() -> None:
    answers, connection = connected({review_records.REPO: (REPO_ID,)})
    decision = review_records.decide_visual(
        connection,
        "review.verdict",
        visual_facts(defects=1),  # an approval with a defect
        switches=ALL,
        org=ORG,
        wg=WG,
        task=TASK,
        session=SESSION,
        operation=OPERATION,
        now=NOW,
    )
    assert decision is not None
    assert (decision.reason, decision.record) == ("visual_facts", None)
    assert answers.statements() == [review_records.REPO]


@pytest.mark.parametrize(
    "kind", ["local_ci", "notice", "review", "release", "closing"], ids=lambda kind: f"{kind}-is-no-visual-review"
)
def test_the_visual_helper_refuses_another_kind_with_its_own_reason(kind: str) -> None:
    """`store.insert_visual` refuses a record of another kind with the reason `kind`, before any statement."""
    answers, connection = connected({})
    new = store.NewRecord(
        org=ORG, wg=WG, repo=REPO_ID, number=7, kind=kind, head=HEAD, session=SESSION, task=TASK, at=NOW
    )
    with pytest.raises(HubError) as refused:
        store.insert_visual(connection, new, visual_facts().visual())
    assert (refused.value.code, (refused.value.detail or {}).get("reason")) == ("params_invalid", "kind")
    assert answers.asked == []
    complete = replace(new, kind="visual_review", visual=visual_facts().visual())
    store.check(complete)
