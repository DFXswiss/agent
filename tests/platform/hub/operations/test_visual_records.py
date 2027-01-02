"""U-HUB-operations (docs/platform/pull-request-records.md, "The visual review as a record"): check H3f of
`POST /v1/device/operations` for the kind `visual_review` - the clear facts of a visual review of screenshot baselines
named by the runner beside the sealed parameters of a `review.verdict` (`visual_record`), and the visual review comment
of a `github.comment` (`visual_comment`), in the states of the switches: both records switches off (everything as
before), `pull_records` alone (the record is stored and the comment is still posted), `records_decide` (the record
alone counts, the comment is refused), each with the kind's own switch `pull_records_visual_review` on, and that switch
off beside either (everything as before)."""

from __future__ import annotations

from typing import Any, cast
from uuid import UUID

import pytest

from agent_cli import a38_visual
from agent_hub import features
from agent_hub.automerge import visual_carry
from agent_hub.features import Switches
from agent_hub.operations import review_records
from agent_hub.operations.device_state import API
from agent_hub.records import store
from agent_runner.operations import checks, record_fields
from agent_runner.operations import review_record as runner_record
from agent_runner.operations.extensions import CheckFailed
from agent_runner.operations.register import parse_decision
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.operations.test_review_records import (
    ACCEPTED,
    DUPLICATE,
    HEAD,
    IN_ADDITION,
    PLAIN,
    RECORDS_OFF,
    REPO,
    TYPE,
    count_files,
    facts,
    reconciled_after,
    refused,
    seed,
    stored_none,
    told,
)

COMMENT = "github.comment"
REVIEWED = "b" * 40
"""The reviewed head whose code reviews the visual review carries."""
DIGEST = "e" * 64
DECIDES = ("accepted", None, {"accepted": True, "decides": True}, False)
COMMENT_REFUSED = refused("visual_recorded")
in_addition = pytest.mark.parametrize("switches", [IN_ADDITION], ids=["records-in-addition"])
records_off = pytest.mark.parametrize("switches", [RECORDS_OFF], ids=["records-off"])
KIND = features.PULL_RECORDS_VISUAL_REVIEW
KIND_OFF = Switches("dev", frozenset(features.FEATURES) - {KIND})
"""Every feature on but the kind's own switch: the records decide, the visual review is as before."""
KIND_OFF_IN_ADDITION = Switches("dev", IN_ADDITION.on - {KIND})
"""Records in addition without the kind's own switch: the visual review is as before."""
DECIDE_WITHOUT_STORE = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS})
"""`records_decide` and the kind's switch without `pull_records`: nothing is stored, the comment is still refused."""


def visual(**change: Any) -> dict[str, Any]:
    """The clear facts of an approved visual review of #7 at `HEAD` against `REVIEWED`: two baselines."""
    found: dict[str, Any] = {
        "repo": REPO,
        "number": 7,
        "head_sha": HEAD,
        "base_sha": REVIEWED,
        "result": "approved",
        "defects": 0,
        "files": 2,
        "digest": DIGEST,
    }
    found.update(change)
    return found


def visual_verdict(ops: Ops, session: str, *, dedupe: str | None = None, **change: Any) -> dict[str, Any]:
    body = ops.request(session, TYPE, dedupe=dedupe)
    body["visual_record"] = visual(**change)
    return body


def visual_comment(ops: Ops, session: str, *, repo: str = REPO) -> dict[str, Any]:
    body = ops.request(session, COMMENT)
    body["visual_comment"] = {"repo": repo, "number": 7}
    return body


def stored(ops: Ops) -> list[tuple[Any, ...]]:
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT kind, head_sha, visual_base_sha, visual_result, visual_defects, visual_files, visual_digest, run"
            " FROM hub.pull_record ORDER BY at, id"
        ),
    )


def audited(ops: Ops, op_type: str = TYPE) -> list[tuple[Any, ...]]:
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT action, detail->>'review_record' FROM hub.audit WHERE target_kind = 'operation'"
            " AND detail->>'type' = %s ORDER BY seq",
            op_type,
        ),
    )


ROW = ("visual_review", HEAD, REVIEWED, "approved", 0, 2, DIGEST, None)


@records_off
def test_with_both_switches_off_everything_is_as_before(ops: Ops) -> None:
    """Off: the facts are ignored, nothing is stored, the comment is accepted as every comment."""
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(visual_verdict(ops, session)).json()) == PLAIN
    assert told(ops.register(visual_comment(ops, session)).json()) == PLAIN
    assert stored(ops) == []
    assert audited(ops) == []  # a plain acceptance leaves no row of its own (ADR-063 section 4)


@in_addition
def test_with_records_in_addition_the_record_is_stored_and_the_comment_posted(ops: Ops) -> None:
    """`pull_records` alone: the record is stored with its clear facts, the pull request's `changed_at` moves (so the
    kept facts are built again), and the visual review comment is still accepted."""
    task, session = ops.session()
    repo = seed(ops, task)
    body = visual_verdict(ops, session)
    assert told(ops.register(body).json()) == ACCEPTED
    assert stored(ops) == [ROW]
    moved = ops.desk.rows(
        "SELECT p.changed_at >= r.at FROM hub.core_pull p JOIN hub.pull_record r ON r.repo_id = p.repo_id"
        " AND r.number = p.number WHERE p.repo_id = %s",
        repo,
    )
    assert moved == [(True,)]
    assert told(ops.register(body).json()) == (*ACCEPTED[:3], True)
    assert told(ops.register(visual_comment(ops, session)).json()) == PLAIN
    assert audited(ops) == [("operation.accepted", "accepted")]


def test_with_records_deciding_the_record_alone_counts_and_the_comment_is_refused(ops: Ops) -> None:
    """`records_decide` on (the test hub's own state, every feature on): the answer says `decides`, so the session
    posts no comment, and a visual review comment of the repository is refused; on a repository that is no listed core
    repository the comment is accepted as before."""
    task, session = ops.session()
    seed(ops, task)
    body = visual_verdict(ops, session)
    assert told(ops.register(body).json()) == DECIDES
    assert told(ops.register(body).json()) == (*DECIDES[:3], True)
    assert stored(ops) == [ROW]
    assert told(ops.register(visual_comment(ops, session)).json()) == COMMENT_REFUSED
    assert told(ops.register(visual_comment(ops, session, repo="invented-org/elsewhere")).json()) == PLAIN
    assert audited(ops) == [("operation.accepted", "decides")]
    assert audited(ops, COMMENT) == [("operation.rejected", "visual_recorded")]


@pytest.mark.parametrize(
    ("switches", "decides"), [(IN_ADDITION, False), (None, True)], ids=["records-in-addition", "records-decide"]
)
def test_the_accepting_path_from_the_session_to_the_carry(ops: Ops, decides: bool) -> None:
    """The whole accepting path of a visual review record, each step the real one: the runner's formal check of the
    verdict (`checks._schema`: `checks.VISUAL`, `checks.BETWEEN`), the kinds the hub's device state says it takes and
    the facts of the registration (`record_fields.taken`, `record_fields.fields`: `review_record.visual_field`), the
    hub's registration (H3f, `review_records.decide_visual`: the complete record checked once, stored by
    `review_records.record` through `store.insert_record`), the runner's reading of the answer and what the pipeline
    keeps (`parse_decision`, `record_fields.kept`: `decides` while the record alone counts), and the readers: the
    page's records of the pull request (`store.records_of_pull`, the work of `GET .../records`) and the hub's facts
    build of the carry (`store.visual_of_heads`, `visual_carry.recorded`, `agent_hub.automerge.hubfacts.build_due`)."""
    task, session = ops.session()
    repo = seed(ops, task)
    visual_review = {"base_sha": REVIEWED, "defects": 0, "files": CHANGES}
    params = {**VERDICT, "summary": "Both baselines approved.", "visual": visual_review}
    checks._schema(TYPE, params)
    checks.BETWEEN[TYPE](params)
    state = ops.fleet.client(ops.device).get("/v1/device/state").json()
    sent = record_fields.fields(TYPE, params, record_fields.taken(state))
    assert set(sent) == {"visual_record"}
    body = ops.request(session, TYPE)
    body.update(sent)
    decision = parse_decision(ops.register(body).json())
    assert (decision.state, decision.review_record, decision.record_decides) == ("accepted", True, decides)
    assert record_fields.kept(TYPE, decision) == runner_record.kept(True, None, decided=decides)
    org = UUID(str(ops.desk.org))
    with ops.hub.pool.connection() as connection:
        page = store.records_of_pull(connection, org, repo, 7)
        due = store.visual_of_heads(connection, [(repo, 7)])
    [record] = page.rows
    assert (record.kind, record.head, str(record.session), record.visual) == (
        "visual_review",
        HEAD,
        session,
        store.Visual(REVIEWED, "approved", 0, 2, sent["visual_record"]["digest"]),
    )
    assert [found.ident for found in visual_carry.recorded(due[(repo, 7)], HEAD)] == [str(record.id)]


@pytest.mark.parametrize(
    "switches", [KIND_OFF, KIND_OFF_IN_ADDITION], ids=["kind-off-records-decide", "kind-off-records-in-addition"]
)
def test_with_the_kinds_switch_off_the_visual_review_is_as_before(ops: Ops) -> None:
    """`pull_records_visual_review` off, whatever the other switches say: the facts are ignored, nothing is stored,
    and the visual review comment is accepted as every comment."""
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(visual_verdict(ops, session)).json()) == PLAIN
    assert told(ops.register(visual_comment(ops, session)).json()) == PLAIN
    assert stored(ops) == []
    assert audited(ops) == []  # a plain acceptance leaves no row of its own (ADR-063 section 4)
    assert audited(ops, COMMENT) == []


@pytest.mark.parametrize("switches", [DECIDE_WITHOUT_STORE], ids=["records-decide-without-pull-records"])
def test_the_comment_follows_records_decide_and_the_store_follows_pull_records(ops: Ops) -> None:
    """The kind's switch with `records_decide` but without `pull_records`: the verdict stores nothing and answers
    nothing, and the visual review comment is still refused, as the two pairs of switches say."""
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(visual_verdict(ops, session)).json()) == PLAIN
    assert stored(ops) == []
    assert told(ops.register(visual_comment(ops, session)).json()) == COMMENT_REFUSED


@pytest.mark.parametrize(
    ("on", "taken", "decides"),
    [
        (set(), False, False),
        ({features.PULL_RECORDS}, False, False),
        ({features.PULL_RECORDS, KIND}, True, False),
        ({features.RECORDS_DECIDE, KIND}, False, True),
        ({features.PULL_RECORDS, features.RECORDS_DECIDE}, False, False),
        ({features.PULL_RECORDS, features.RECORDS_DECIDE, KIND}, True, True),
        ({KIND}, False, False),
    ],
)
def test_the_two_pairs_of_switches(on: set[str], taken: bool, decides: bool) -> None:
    switches = Switches("dev", frozenset(on))
    assert (review_records.visual_taken(switches), review_records.visual_decides(switches)) == (taken, decides)


@in_addition
def test_a_later_visual_review_of_the_head_stands_beside_the_earlier(ops: Ops) -> None:
    """No uniqueness per head: a rejection after an approval is stored too (the newest of a reviewed head decides);
    the same verdict under a new operation ID is the dedupe slot's `duplicate`."""
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(visual_verdict(ops, session, dedupe="one")).json()) == ACCEPTED
    assert told(ops.register(visual_verdict(ops, session, dedupe="one")).json()) == DUPLICATE
    rejection = visual_verdict(ops, session, dedupe="two", result="rejected", defects=1)
    assert told(ops.register(rejection).json()) == ACCEPTED
    assert sorted(row[3] for row in stored(ops)) == ["approved", "rejected"]


@in_addition
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"base_sha": HEAD}, "visual_facts"),
        ({"defects": 1}, "visual_facts"),
        ({"result": "rejected"}, "visual_facts"),
        ({"result": "rejected", "defects": 51}, "visual_facts"),
        ({"files": 0}, "visual_facts"),
        ({"files": 101}, "visual_facts"),
        ({"head_sha": "c" * 40}, "stale_head"),
    ],
)
def test_a_visual_record_out_of_the_rules_is_refused_with_its_reason(
    ops: Ops, change: dict[str, Any], reason: str
) -> None:
    task, session = ops.session()
    seed(ops, task)
    body = visual_verdict(ops, session, **change)
    if reason == "stale_head":
        reconciled_after(ops, body)
    assert told(ops.register(body).json()) == refused(reason)
    assert told(ops.register(body).json()) == (*refused(reason)[:3], True)
    assert stored(ops) == []
    assert audited(ops) == [("operation.rejected", reason)]


@in_addition
def test_a_head_without_a_change_takes_no_visual_record(ops: Ops) -> None:
    task, session = ops.session()
    count_files(ops, seed(ops, task), 0, HEAD)
    assert told(ops.register(visual_verdict(ops, session)).json()) == refused("no_change_yet")
    assert stored(ops) == []


@in_addition
@pytest.mark.parametrize(
    ("change", "reason"), [({"repo": "invented-org/elsewhere"}, "not_core"), ({"number": 8}, "not_kept")]
)
def test_where_the_hub_keeps_no_row_the_visual_verdict_stands(ops: Ops, change: dict[str, Any], reason: str) -> None:
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(visual_verdict(ops, session, **change)).json()) == stored_none(reason)
    assert stored(ops) == []


@in_addition
def test_a_session_whose_task_has_no_link_gives_no_visual_record(ops: Ops) -> None:
    other_task, _other = ops.session()
    _task, session = ops.session()
    seed(ops, other_task)
    assert told(ops.register(visual_verdict(ops, session)).json()) == refused("not_reviewer")
    assert stored(ops) == []


@pytest.mark.parametrize("switches", [IN_ADDITION, RECORDS_OFF], ids=["records-in-addition", "records-off"])
@pytest.mark.parametrize("form", ["record-on-comment", "comment-on-verdict", "beside-review-record"])
def test_each_form_belongs_to_its_type_alone(ops: Ops, form: str) -> None:
    """`visual_record` only on a `review.verdict` and never beside `review_record`, `visual_comment` only on a
    `github.comment`: anything else is a malformed registration, in every state of the switches."""
    _task, session = ops.session()
    if form == "record-on-comment":
        body = ops.request(session, COMMENT)
        body["visual_record"] = visual()
    elif form == "comment-on-verdict":
        body = ops.request(session, TYPE)
        body["visual_comment"] = {"repo": REPO, "number": 7}
    else:
        body = visual_verdict(ops, session)
        body["review_record"] = facts()
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "request_invalid"


CHANGES = [
    {"status": "modified", "path": "web/e2e/__screenshots__/home.png", "sha": "1" * 40},
    {
        "status": "renamed",
        "path": "web/e2e/__screenshots__/menu.png",
        "sha": "2" * 40,
        "previous": "web/e2e/__screenshots__/nav.png",
    },
]


def test_the_runner_reads_the_answers_of_the_hub(ops: Ops) -> None:
    """The runner's fields (`review_record.visual_field`) are what the hub takes - the digest computed from the sealed
    list, no path in clear -, and its parser reads `decides` (the session posts no comment)."""
    task, session = ops.session()
    seed(ops, task)
    params = {
        "repo": REPO,
        "number": 7,
        "head_sha": HEAD.upper(),
        "outcome": "passed",
        "visual": {"base_sha": REVIEWED, "defects": 0, "files": CHANGES},
    }
    sent = runner_record.visual_field(TYPE, params, enabled=True)
    changes = [a38_visual.Change(row["status"], row["path"], row["sha"], row.get("previous", "")) for row in CHANGES]
    assert sent == {"visual_record": visual(digest=a38_visual.files_digest(changes))}
    assert "home.png" not in str(sent)
    assert runner_record.visual_field(TYPE, params, enabled=False) == {}
    assert runner_record.field(TYPE, params, enabled=True, visual=True) == sent
    body = ops.request(session, TYPE)
    body.update(sent)
    decided = parse_decision(ops.register(body).json())
    assert (decided.review_record, decided.record_decides, decided.record_refused) == (True, True, None)
    text = a38_visual.record_body(HEAD, REVIEWED, changes, approved=True)
    comment = {"repo": REPO, "number": 7, "body": text}
    assert runner_record.visual_field(COMMENT, comment, enabled=True) == {"visual_comment": {"repo": REPO, "number": 7}}
    assert runner_record.visual_field(COMMENT, {**comment, "body": "Looks good."}, enabled=True) == {}
    body = ops.request(session, COMMENT)
    body.update(runner_record.visual_field(COMMENT, comment, enabled=True))
    refusal = parse_decision(ops.register(body).json())
    assert (refusal.state, refusal.record_refused) == ("rejected", "visual_recorded")
    assert runner_record.message("visual_recorded").startswith("review_record=visual_recorded: ")
    assert runner_record.HUB_VISUAL <= API
    assert runner_record.hub_takes_visual({"limits": {"api": runner_record.HUB_VISUAL}})
    assert not runner_record.hub_takes_visual({"limits": {"api": runner_record.HUB_VISUAL - 1}})


@pytest.mark.parametrize(
    ("change", "valid"),
    [
        ({}, True),
        ({"defects": 51}, False),
        ({"files": []}, False),
        ({"files": CHANGES * 51}, False),
        ({"files": [{**CHANGES[0], "status": "copied"}]}, False),
        # a status of another type is no member of the closed list: refused, never a `TypeError` of the set lookup
        ({"files": [{**CHANGES[0], "status": ["modified"]}]}, False),
        ({"files": [{**CHANGES[0], "status": {"modified": True}}]}, False),
        ({"files": [{key: value for key, value in CHANGES[0].items() if key != "status"}]}, False),
        ({"files": ["web/e2e/__screenshots__/home.png"]}, False),
        ({"files": [{**CHANGES[0], "sha": "x" * 40}]}, False),
        ({"files": [{**CHANGES[0], "note": "text"}]}, False),
        ({"base_sha": "bad"}, False),
        ({"extra": 1}, False),
    ],
)
def test_the_runner_checks_the_form_of_the_visual_review(change: dict[str, Any], valid: bool) -> None:
    """The local check of `visual` (`agent_runner.operations.checks.VISUAL`, the form of
    `contracts/ops/objects.json#/$defs/visual_review`)."""
    value = {"base_sha": REVIEWED, "defects": 0, "files": CHANGES, **change}
    assert checks.VISUAL(value) is valid


VERDICT = {"repo": REPO, "number": 7, "head_sha": HEAD, "outcome": "passed"}


@pytest.mark.parametrize(
    ("params", "message"),
    [
        ({"record": {}, "visual": {"base_sha": REVIEWED, "defects": 0}}, "A verdict names record or visual, not both."),
        ({"visual": {"base_sha": HEAD.upper(), "defects": 0}}, "never head_sha itself"),
        ({"visual": {"base_sha": REVIEWED, "defects": 1}}, "A passed visual review names no defect"),
        ({"outcome": "rejected", "visual": {"base_sha": REVIEWED, "defects": 0}}, "a rejected one at least one"),
    ],
)
def test_the_runner_refuses_a_verdict_out_of_the_rules_of_a_visual_review(params: dict[str, Any], message: str) -> None:
    """`checks.BETWEEN["review.verdict"]`: `record` and `visual` never together, the reviewed head is another head,
    and the outcome is the result (`passed` without a defect, `rejected` with at least one)."""
    with pytest.raises(CheckFailed) as refused:
        checks.BETWEEN[TYPE]({**VERDICT, **params})
    assert (refused.value.code, message in str(refused.value.message)) == ("params_invalid", True)


def test_the_runner_lets_a_verdict_in_the_rules_pass() -> None:
    between = checks.BETWEEN[TYPE]
    between(VERDICT)
    between({**VERDICT, "visual": {"base_sha": REVIEWED, "defects": 0}})
    between({**VERDICT, "outcome": "rejected", "visual": {"base_sha": REVIEWED, "defects": 2}})


def test_the_runner_names_the_facts_only_of_a_visual_review() -> None:
    """`review_record.visual_field`: a rejection names `rejected` with its defects; a verdict without `visual`, another
    type and a comment without a visual review comment name nothing."""
    rejected = {**VERDICT, "outcome": "rejected", "visual": {"base_sha": REVIEWED, "defects": 2, "files": CHANGES}}
    sent = runner_record.visual_field(TYPE, rejected, enabled=True)["visual_record"]
    assert (sent["result"], sent["defects"], sent["files"]) == ("rejected", 2, 2)
    assert runner_record.visual_field(TYPE, VERDICT, enabled=True) == {}
    assert runner_record.visual_field("github.get_issue", rejected, enabled=True) == {}
    assert runner_record.visual_field(COMMENT, {"repo": REPO, "number": 7}, enabled=True) == {}
    assert runner_record.field(TYPE, VERDICT, enabled=True, visual=True) == {}


@pytest.mark.parametrize(
    "value", [{"accepted": True, "decides": True, "more": 1}, {"accepted": True, "decides": "yes"}, {"decides": True}]
)
def test_the_runner_refuses_an_answer_out_of_form(value: dict[str, Any]) -> None:
    assert not runner_record.decides(value)
    with pytest.raises(ValueError, match="decision"):
        runner_record.parse(value)


def test_the_outcome_and_field_of_a_deciding_record() -> None:
    decided = review_records.Decision(record=cast(Any, object()), accepted_as=review_records.DECIDES)
    assert review_records.outcome(decided, state="accepted", refused=False) == review_records.DECIDES
    assert review_records.field(review_records.DECIDES) == {"review_record": {"accepted": True, "decides": True}}
    assert runner_record.parse({"accepted": True, "decides": True}) == (True, None)
    assert runner_record.decides({"accepted": True, "decides": True})
    assert not runner_record.decides({"accepted": True})
    with pytest.raises(ValueError, match="decision"):
        runner_record.parse({"accepted": True, "decides": False})
    assert runner_record.result(runner_record.kept(True, None, decided=True)) == {
        "review_record": {"accepted": True, "decides": True}
    }
