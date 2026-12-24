"""U-HUB-operations (docs/platform/pull-request-records.md, "Closing and notice records"): check H3h of
`POST /v1/device/operations` - a session's notice record, named in clear by the runner beside the sealed parameters of
`github.update_issue` (a close) or `github.update_pull_request` (a person-wait label) as `notice_record`, checked and
stored by the hub in the accepting transaction while `pull_records` is on; off, the field is ignored. The runner's
side: the form of `notice`, its rule, the field it sends and how it reads the hub's answers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.features import Switches
from agent_hub.operations import notice_records, review_records
from agent_hub.operations.device_state import API
from agent_hub.records import store
from agent_runner.github import issues
from agent_runner.operations import checks, record_fields
from agent_runner.operations import notice_record as runner_notice
from agent_runner.operations.extensions import CheckFailed
from agent_runner.operations.register import parse_decision
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.operations.test_review_records import HEAD, REPO, seed

CLOSE, WAIT = "github.update_issue", "github.update_pull_request"
STORED = Switches("dev", frozenset(features.FEATURES) - {features.RECORDS_DECIDE})
"""`pull_records` on, `records_decide` off: the record beside the comment a session may still post."""
RECORDS_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS, features.RECORDS_DECIDE})
NOTICE_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS_NOTICE})
"""Every feature on but the kind's own `pull_records_notice`: H3h ignores the field as with the records off."""
stored = pytest.mark.parametrize("switches", [STORED], ids=["records-stored"])
records_off = pytest.mark.parametrize("switches", [RECORDS_OFF, NOTICE_OFF], ids=["records-off", "notice-off"])
CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "api" / "device-operations.response.json"
ACCEPTED = ("accepted", None, {"accepted": True}, False)
PLAIN = ("accepted", None, None, False)


def facts(**change: Any) -> dict[str, Any]:
    """The clear facts of a close of #7."""
    return {"repo": REPO, "number": 7, "closes": True, "waits_for": None, **change}


def update(ops: Ops, session: str, op_type: str = CLOSE, **change: Any) -> dict[str, Any]:
    body = ops.request(session, op_type)
    body["notice_record"] = facts(**change)
    return body


def told(answer: dict[str, Any]) -> tuple[Any, ...]:
    return answer["state"], answer.get("error_code"), answer.get("notice_record"), answer.get("replayed", False)


def records(ops: Ops) -> list[tuple[Any, ...]]:
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT kind, head_sha, session_id::text, codes, login FROM hub.pull_record ORDER BY at, id",
        ),
    )


def audited(ops: Ops) -> list[tuple[Any, ...]]:
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT action, detail->>'notice_record', detail->>'review_record' FROM hub.audit"
            " WHERE target_kind = 'operation' AND detail->>'type' IN ('github.update_issue',"
            " 'github.update_pull_request') ORDER BY seq"
        ),
    )


@stored
def test_a_close_with_its_notice_is_kept_as_the_session_s_record(ops: Ops) -> None:
    """The record of the head the hub keeps, with the session and the code `closed`; a repetition answers the same
    and stores nothing more; the audit keeps the outcome under its own key, never as a review record."""
    task, session = ops.session()
    seed(ops, task)
    body = update(ops, session)
    assert told(ops.register(body).json()) == ACCEPTED
    assert records(ops) == [("notice", HEAD, session, ["closed"], None)]
    assert told(ops.register(body).json()) == (*ACCEPTED[:3], True)
    assert len(records(ops)) == 1
    assert audited(ops) == [("operation.accepted", "accepted", None)]


@stored
def test_a_person_wait_with_its_notice_names_the_login(ops: Ops) -> None:
    task, session = ops.session()
    seed(ops, task)
    body = update(ops, session, WAIT, closes=False, waits_for="owner-login")
    assert told(ops.register(body).json()) == ACCEPTED
    assert records(ops) == [("notice", HEAD, session, ["waits_for"], "owner-login")]
    # a pull request update never closes: facts that say so are refused before anything is stored
    closing = update(ops, session, WAIT, waits_for="owner-login")
    assert told(ops.register(closing).json()) == ("rejected", "params_invalid", {"refused": "notice_facts"}, False)
    assert len(records(ops)) == 1


@stored
@pytest.mark.parametrize(
    ("change", "seeded", "answer"),
    [
        ({"closes": False}, True, ("rejected", "params_invalid", {"refused": "notice_facts"}, False)),
        # an issue update writes no label on a pull request: a close with a login is not what it carries out
        ({"waits_for": "owner-login"}, True, ("rejected", "params_invalid", {"refused": "notice_facts"}, False)),
        ({"repo": "invented-org/elsewhere"}, True, ("accepted", None, {"refused": "not_core"}, False)),
        ({"number": 8}, True, ("accepted", None, {"refused": "not_kept"}, False)),
        ({}, False, ("rejected", "params_invalid", {"refused": "not_worker"}, False)),
    ],
)
def test_a_notice_the_hub_does_not_keep_names_its_reason(
    ops: Ops, change: dict[str, Any], seeded: bool, answer: tuple[Any, ...]
) -> None:
    """`notice_facts` and `not_worker` refuse the update; `not_core` and `not_kept` refuse nothing, store nothing and
    name the reason, which the update's result passes on to the session."""
    other_task, _other = ops.session()
    task, session = ops.session()
    seed(ops, task if seeded else other_task)
    body = update(ops, session, **change)
    assert told(ops.register(body).json()) == answer
    assert told(ops.register(body).json()) == (*answer[:3], True)
    assert records(ops) == []
    reason = answer[2]["refused"]
    assert audited(ops) == [(f"operation.{answer[0]}", reason, None)]


@records_off
def test_with_the_switch_off_the_field_is_ignored_and_nothing_is_stored(ops: Ops) -> None:
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(update(ops, session)).json()) == PLAIN
    assert told(ops.register(update(ops, session, closes=False)).json()) == PLAIN
    assert records(ops) == []


@stored
def test_an_update_without_a_notice_is_decided_as_before(ops: Ops) -> None:
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(ops.request(session, CLOSE)).json()) == PLAIN
    assert records(ops) == []


@pytest.mark.parametrize("switches", [STORED, RECORDS_OFF], ids=["records-stored", "records-off"])
def test_the_field_belongs_to_the_two_updates_alone(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, "github.comment")
    body["notice_record"] = facts()
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "request_invalid"


@stored
def test_the_runner_reads_the_answers_of_the_hub(ops: Ops) -> None:
    """The runner's field is the one the hub takes, and its parser reads the hub's real answers."""
    task, session = ops.session()
    seed(ops, task)
    params = {"repo": REPO, "number": 7, "state": "closed", "notice": {"text": "Replaced by another change."}}
    sent = runner_notice.field(CLOSE, params, enabled=True)
    assert sent == {"notice_record": facts()}
    assert runner_notice.field(CLOSE, params, enabled=False) == {}
    assert runner_notice.field("github.comment", params, enabled=True) == {}
    assert runner_notice.field(CLOSE, {"repo": REPO, "number": 7, "state": "closed"}, enabled=True) == {}
    body = ops.request(session, CLOSE)
    body.update(sent)
    accepted = parse_decision(ops.register(body).json())
    assert (accepted.state, accepted.notice_refused) == ("accepted", None)
    body = ops.request(session, CLOSE)
    body.update(runner_notice.field(CLOSE, {**params, "number": 8}, enabled=True))
    unkept = parse_decision(ops.register(body).json())
    assert (unkept.state, unkept.notice_refused) == ("accepted", "not_kept")
    assert runner_notice.result(runner_notice.kept(unkept.notice_refused)) == {
        "notice_record": {"refused": "not_kept", "message": runner_notice.message("not_kept")}
    }
    assert runner_notice.result(runner_notice.kept(None)) == {}
    labelled = {"repo": REPO, "number": 7, "labels": ["ci", "Waits-For: owner-login"], "notice": {"text": "x"}}
    assert runner_notice.field(WAIT, labelled, enabled=True)["notice_record"]["waits_for"] == "owner-login"
    body = ops.request(session, WAIT)
    body.update(runner_notice.field(WAIT, {**labelled, "labels": ["ci"]}, enabled=True))
    refused = parse_decision(ops.register(body).json())
    assert (refused.state, refused.notice_refused) == ("rejected", "notice_facts")
    assert set(runner_notice.REFUSED_SENTENCES) == set(notice_records.REASONS)
    assert runner_notice.HUB_API <= API  # 13; the hub's 14 adds the auto-merge class of a review record


@stored
@pytest.mark.parametrize(
    ("op_type", "params", "codes", "login"),
    [
        (CLOSE, {"state": "closed"}, ["closed"], None),
        (WAIT, {"labels": ["ci", "waits-for:owner-login"]}, ["waits_for"], "owner-login"),
    ],
)
def test_the_accepting_path_from_the_session_to_the_page(
    ops: Ops, op_type: str, params: dict[str, Any], codes: list[str], login: str | None
) -> None:
    """The whole accepting path of a session's notice record, each step the real one: the runner's formal check
    (`checks._schema`, `checks.BETWEEN`: `notice_record.fits`), the kinds the hub's device state says it takes and the
    facts of the registration (`record_fields.taken`, `record_fields.fields`), the hub's registration (H3h,
    `notice_records.decide`, stored by `review_records.record`), the runner's reading of the answer and what the
    pipeline keeps for the executor's result (`parse_decision`, `record_fields.kept`, `notice_record.result`), and the
    page's read of the pull request's records (`store.records_of_pull`, the work of `GET .../records`). Nothing decides
    on a notice record, so the page is its only reader."""
    task, session = ops.session()
    repo = seed(ops, task)
    given = {"repo": REPO, "number": 7, "notice": {"text": "Why."}, **params}
    checks._schema(op_type, given)
    checks.BETWEEN[op_type](given)
    state = ops.fleet.client(ops.device).get("/v1/device/state").json()
    sent = record_fields.fields(op_type, given, record_fields.taken(state))
    assert set(sent) == {"notice_record"}
    body = ops.request(session, op_type)
    body.update(sent)
    decision = parse_decision(ops.register(body).json())
    assert (decision.state, decision.notice_refused) == ("accepted", None)
    assert runner_notice.result(record_fields.kept(op_type, decision)) == {}
    with ops.hub.pool.connection() as connection:
        page = store.records_of_pull(connection, UUID(str(ops.desk.org)), repo, 7)
    assert [(row.kind, row.head, str(row.session), list(row.codes or ())) for row in page.rows] == [
        ("notice", HEAD, session, codes)
    ]
    assert page.rows[0].api()["login"] == login


@pytest.mark.parametrize(
    ("op_type", "params", "valid"),
    [
        (CLOSE, {"state": "closed"}, True),
        (CLOSE, {"state": "open"}, False),
        (CLOSE, {"labels": ["waits-for:owner-login"]}, False),  # the executor writes no label on a pull request
        (CLOSE, {"state": "closed", "labels": ["waits-for:owner-login"]}, False),
        (CLOSE, {"state": "closed", "state_reason": "completed"}, False),
        (CLOSE, {"state": "closed", "title": "Replaced"}, False),
        (WAIT, {"labels": ["ci", "waits-for:owner-login"]}, True),
        (WAIT, {"labels": ["ci", "waits-for: "]}, False),
        (WAIT, {"title": "A new title"}, False),
    ],
)
def test_the_runner_takes_a_notice_only_with_what_it_records(op_type: str, params: dict[str, Any], valid: bool) -> None:
    """`notice_record.fits`: exactly what the executor carries out - the close alone of `github.update_issue` (on a
    pull request it writes only the state, `issues.PULL_FIELDS`), the person-wait label of
    `github.update_pull_request`; the form of `notice` itself is checked by its rule. The formal check refuses every
    other one with `params_invalid` before anything is registered, never with a `TypeError`."""
    assert runner_notice.fits(op_type, params) is valid
    assert issues.UPDATE_FIELDS is runner_notice.ISSUE_FIELDS
    assert issues.PULL_FIELDS == ["state"]
    given = {"repo": REPO, "number": 7, "notice": {"text": "why"}, **params}
    if valid:
        checks.BETWEEN[op_type](given)
    else:
        with pytest.raises(CheckFailed) as refused:
            checks.BETWEEN[op_type](given)
        assert (refused.value.code, refused.value.pointers) == ("params_invalid", ["/params/notice"])
    assert runner_notice.notice({"text": "why"})
    assert not runner_notice.notice({"text": ""})
    assert not runner_notice.notice({"text": "x" * (runner_notice.TEXT_MAX + 1)})
    assert not runner_notice.notice({"text": "why", "extra": 1})
    assert checks.TYPES[op_type].fields["notice"] is runner_notice.notice


def test_the_reasons_are_those_of_the_contract() -> None:
    """The accepting reasons of an accepted answer and the refusing ones of a rejection, as the contract lists them,
    and the same in the audit details with `accepted` for a stored record."""
    response = json.loads(CONTRACT.read_text())
    found: list[list[str]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            field = node.get("notice_record")
            if isinstance(field, dict):
                for shape in [field, *field.get("oneOf", [])]:
                    reasons = shape.get("properties", {}).get("refused", {}).get("enum")
                    if reasons is not None:
                        found.append(reasons)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(response)
    refusing = tuple(reason for reason in notice_records.REASONS if reason not in notice_records.ACCEPTING)
    assert [tuple(reasons) for reasons in found] == [notice_records.ACCEPTING, refusing]
    audit = CONTRACT.parents[1] / "audit"
    accepted = json.loads((audit / "operation.accepted.json").read_text())["properties"]["notice_record"]["enum"]
    rejected = json.loads((audit / "operation.rejected.json").read_text())["properties"]["notice_record"]["enum"]
    assert tuple(accepted) == (review_records.ACCEPTED, *notice_records.ACCEPTING)
    assert tuple(rejected) == refusing
