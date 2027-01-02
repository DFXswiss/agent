"""U-HUB-operations (docs/platform/pull-request-records.md, "The local CI record"): check H3g of
`POST /v1/device/operations` - the local CI record of a `github.comment` that posts a local CI report, named in clear by
the runner beside the sealed parameters (`local_ci_record`), checked and stored by the hub in the accepting transaction.
The three states of the switches: `pull_records` or the switch of the kind, `pull_records_local_ci`, off, the field is
ignored and every registration is decided and answered as before, whatever `records_decide` says; both on, the record
is stored beside the comment and no reason of H3g refuses the comment; `records_decide` on as well, the record alone
counts - a stored one answers that no comment is posted, and every reason but `not_core` refuses the registration."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest

from agent_cli import local_ci, local_ci_gate
from agent_hub import features
from agent_hub.features import Switches
from agent_hub.operations import local_ci_records, review_records
from agent_hub.operations.device_state import API
from agent_hub.records import kinds, lists, store
from agent_runner.operations import local_ci_record as runner_ci
from agent_runner.operations.register import parse_decision
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.operations.test_review_records import HEAD, IN_ADDITION, RECORDS_OFF, REPO, seed

TYPE = "github.comment"
BASE = "e" * 40
RAN_AT = "2026-12-23T19:58:00Z"
RUNNER_VERSION = 47
"""The runner version the hub keeps for the registering device in these tests."""
DIGESTS = [
    local_ci_gate.job_digest("ruff", "Ruff lint", "ruff check .", 600.0),
    local_ci_gate.job_digest("pytest-unit", "Unit tests", "pytest -q", 1800.0),
]
"""The digests of the definitions of the two jobs of `body_of`, the only trace of their names and commands."""
SHOWN: list[dict[str, Any]] = [
    {"id": "ruff", "result": "pass", "exit_code": 0, "duration_ms": 4200, "timeout_ms": 600_000},
    {"id": "pytest-unit", "result": "fail", "exit_code": 1, "duration_ms": 91_000, "timeout_ms": 1_800_000},
]
"""The jobs as a page shows them: without the digest."""
JOBS: list[dict[str, Any]] = [{**job, "digest": digest} for job, digest in zip(SHOWN, DIGESTS, strict=True)]
"""The jobs as the runner registers them."""
CONTRACT = Path(__file__).resolve().parents[4] / "contracts" / "api" / "device-operations.response.json"
STORED = ("accepted", None, {"accepted": True}, False)
PLAIN = ("accepted", None, None, False)
DUPLICATE = ("duplicate", None, None, False)
ALONE = ("accepted", None, {"accepted": True, "post": False}, False)
"""A record stored while the record alone counts: the runner posts no comment."""
DECIDING = Switches("dev", frozenset(features.FEATURES))
"""`records_decide` on (with `pull_records` and `pull_records_local_ci`): the record alone counts."""
KIND_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS_LOCAL_CI})
"""`pull_records` and `records_decide` on, the switch of the kind off: the local CI report is as before."""
NO_PULL_RECORDS = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS})
"""`records_decide` and the switch of the kind on, `pull_records` off: no record is stored, the report is as before."""
AS_BEFORE = [RECORDS_OFF, KIND_OFF, NO_PULL_RECORDS]
"""Every state in which the local CI report is exactly as before."""
UNREADABLE = {"repo": REPO, "number": 7, "unreadable": True}
"""The field of a report whose machine block the runner cannot read."""
in_addition = pytest.mark.parametrize("switches", [IN_ADDITION], ids=["records-in-addition"])
records_decide = pytest.mark.parametrize("switches", [DECIDING], ids=["records-decide"])
three_states = pytest.mark.parametrize(
    "switches",
    [*AS_BEFORE, IN_ADDITION, DECIDING],
    ids=["records-off", "kind-off", "no-pull-records", "records-in-addition", "records-decide"],
)
as_before = pytest.mark.parametrize("switches", AS_BEFORE, ids=["records-off", "kind-off", "no-pull-records"])


def facts(**change: Any) -> dict[str, Any]:
    """The clear facts of a local CI record of #7 at `HEAD`: two jobs, one of them failed."""
    found: dict[str, Any] = {
        "repo": REPO,
        "number": 7,
        "head_sha": HEAD,
        "base_sha": BASE,
        "ran_at": RAN_AT,
        "private": True,
        "jobs": JOBS,
    }
    found.update(change)
    return found


def report(ops: Ops, session: str, *, dedupe: str | None = None, **change: Any) -> dict[str, Any]:
    """A registration of `github.comment` of a local CI report with the facts of `facts`."""
    body = ops.request(session, TYPE, dedupe=dedupe)
    body["local_ci_record"] = facts(**change)
    return body


def told(answer: dict[str, Any]) -> tuple[Any, ...]:
    """What H3g decides of an answer: its state, code, field `local_ci_record` and whether it is a repetition."""
    return answer["state"], answer.get("error_code"), answer.get("local_ci_record"), answer.get("replayed", False)


def stored_none(reason: str) -> tuple[Any, ...]:
    return "accepted", None, {"refused": reason}, False


def rejected(reason: str) -> tuple[Any, ...]:
    """A registration H3g refused while the record alone counts: nothing posted, nothing stored."""
    return "rejected", "params_invalid", {"refused": reason}, False


def records(ops: Ops) -> list[tuple[Any, ...]]:
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT kind, head_sha, base_sha, runner_version, ci_private, ci_omitted, ci_jobs, ci_outcomes, ci_exits,"
            " ci_durations_ms, ci_timeouts_ms, ci_digests, run FROM hub.pull_record ORDER BY at, id"
        ),
    )


def audited(ops: Ops) -> list[tuple[Any, ...]]:
    """What H3g decided per registration of a comment, as the decision's audit row keeps it, in their order."""
    return cast(
        list[tuple[Any, ...]],
        ops.desk.rows(
            "SELECT action, detail->>'local_ci_record' FROM hub.audit WHERE target_kind = 'operation'"
            " AND detail->>'type' = 'github.comment' ORDER BY seq"
        ),
    )


def known_version(ops: Ops) -> None:
    ops.desk.execute("UPDATE hub.device SET runner_version = %s", RUNNER_VERSION)


ROW = (
    "local_ci",
    HEAD,
    BASE,
    RUNNER_VERSION,
    True,
    None,
    ["ruff", "pytest-unit"],
    ["pass", "fail"],
    [0, 1],
    [4200, 91_000],
    [600_000, 1_800_000],
    DIGESTS,
    None,
)


@in_addition
def test_a_local_ci_record_is_stored_beside_the_comment(ops: Ops) -> None:
    """The record with the runner version the hub keeps, in the accepting transaction; a repetition answers the same
    and stores nothing more; the decision's audit row keeps what H3g decided."""
    task, session = ops.session()
    seed(ops, task)
    known_version(ops)
    body = report(ops, session)
    assert told(ops.register(body).json()) == STORED
    assert records(ops) == [ROW]
    assert told(ops.register(body).json()) == (*STORED[:3], True)
    assert len(records(ops)) == 1
    assert audited(ops) == [("operation.accepted", "accepted")]


@in_addition
def test_the_record_is_served_with_the_records_of_the_head(ops: Ops) -> None:
    """`local_ci` of a record in an answer (`store.Record.api`, `contracts/api/objects.json`): the facts, whether the
    run passed and the jobs per result; a review record names none."""
    task, session = ops.session()
    seed(ops, task)
    known_version(ops)
    assert told(ops.register(report(ops, session)).json()) == STORED
    with ops.hub.pool.connection() as connection:
        found = store.pull_extension(connection, UUID(str(ops.desk.org)), REPO, 7, head=HEAD)["head_records"]
    assert [(item["kind"], item["review"]) for item in found] == [("local_ci", None)]
    assert found[0]["local_ci"] == {
        "base_sha": BASE,
        "ran_at": "2026-12-23T19:58:00.000Z",
        "runner_version": RUNNER_VERSION,
        "private": True,
        "omitted": None,
        "passed": False,
        "counts": {"pass": 1, "fail": 1, "error": 0, "timeout": 0, "not_applicable": 0},
        "jobs": SHOWN,
    }


@in_addition
def test_the_same_report_under_a_new_operation_id_is_a_duplicate(ops: Ops) -> None:
    """H3g decides after the dedupe slot: the same report under a new operation ID is the first one's `duplicate`;
    the same run under another tag stores nothing and answers `local_ci_recorded`, and the comment stands."""
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(report(ops, session, dedupe="one")).json()) == STORED
    assert told(ops.register(report(ops, session, dedupe="one")).json()) == DUPLICATE
    assert told(ops.register(report(ops, session, dedupe="two")).json()) == stored_none("local_ci_recorded")
    assert len(records(ops)) == 1
    assert audited(ops) == [
        ("operation.accepted", "accepted"),
        ("operation.duplicate", None),
        ("operation.accepted", "local_ci_recorded"),
    ]


@in_addition
def test_a_second_run_of_the_session_and_a_run_of_another_session_are_recorded(ops: Ops) -> None:
    task, session = ops.session()
    other_task, other = ops.session()
    seed(ops, task)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) SELECT gen_random_uuid(), org_id, repo_id, 7, %s, NULL, gen_random_uuid(), 'reviewed', 'operation', now()"
        " FROM hub.core_pull_task LIMIT 1",
        other_task,
    )
    assert told(ops.register(report(ops, session)).json()) == STORED
    assert told(ops.register(report(ops, session, ran_at="2026-12-23T20:30:00Z")).json()) == STORED
    assert told(ops.register(report(ops, other)).json()) == STORED
    assert len(records(ops)) == 3


@in_addition
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"repo": "invented-org/elsewhere"}, "not_core"),
        # a time of the form of the report that is no date
        ({"ran_at": "2026-02-30T12:00:00Z"}, "ci_facts"),
        ({"number": 8}, "not_kept"),
        ({"head_sha": "b" * 40}, "stale_head"),
    ],
)
def test_a_record_the_hub_cannot_store_leaves_the_comment_standing(
    ops: Ops, change: dict[str, Any], reason: str
) -> None:
    """Every reason of H3g refuses nothing: the comment is accepted as without the facts, no record is stored, and
    the answer names the reason - also on a repetition - so the session knows its report stays a comment alone."""
    task, session = ops.session()
    seed(ops, task)
    body = report(ops, session, **change)
    assert told(ops.register(body).json()) == stored_none(reason)
    assert told(ops.register(body).json()) == (*stored_none(reason)[:3], True)
    assert records(ops) == []
    assert audited(ops) == [("operation.accepted", reason)]


@in_addition
def test_a_session_whose_task_has_no_link_of_the_pull_request_records_nothing(ops: Ops) -> None:
    other_task, _other = ops.session()
    _task, session = ops.session()
    seed(ops, other_task)
    assert told(ops.register(report(ops, session)).json()) == stored_none("not_linked")
    assert records(ops) == []


@in_addition
def test_an_omitted_run_without_jobs_is_recorded_and_passes(ops: Ops) -> None:
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(report(ops, session, jobs=[], omitted="markdown")).json()) == STORED
    with ops.hub.pool.connection() as connection:
        found = store.pull_extension(connection, UUID(str(ops.desk.org)), REPO, 7, head=HEAD)["head_records"]
    ci = found[0]["local_ci"]
    assert (ci["omitted"], ci["passed"], ci["jobs"]) == ("markdown", True, [])


@as_before
def test_with_the_switch_off_the_field_is_ignored_and_nothing_is_stored(ops: Ops) -> None:
    """While `pull_records` or `pull_records_local_ci` is off the comment is decided and answered as before, with or
    without the field and whatever `records_decide` says, and no audit row names anything of H3g."""
    task, session = ops.session()
    seed(ops, task)
    body = report(ops, session)
    assert told(ops.register(body).json()) == PLAIN
    assert told(ops.register(body).json()) == (*PLAIN[:3], True)
    assert told(ops.register(report(ops, session, head_sha="b" * 40)).json()) == PLAIN
    assert told(ops.register(report(ops, session, number=8)).json()) == PLAIN
    assert records(ops) == []
    assert audited(ops) == []  # a plain acceptance leaves no row of its own (ADR-063 section 4)


@records_decide
def test_with_records_decide_the_record_alone_counts_and_no_comment_is_posted(ops: Ops) -> None:
    """The record is stored as with `pull_records`, and the answer says that no comment is posted (`post: false`),
    also on a repetition; the decision's audit row keeps `recorded`."""
    task, session = ops.session()
    seed(ops, task)
    known_version(ops)
    body = report(ops, session)
    assert told(ops.register(body).json()) == ALONE
    assert records(ops) == [ROW]
    assert told(ops.register(body).json()) == (*ALONE[:3], True)
    assert len(records(ops)) == 1
    assert audited(ops) == [("operation.accepted", local_ci_records.ALONE)]


@records_decide
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"ran_at": "2026-02-30T12:00:00Z"}, "ci_facts"),
        ({"number": 8}, "not_kept"),
        ({"head_sha": "b" * 40}, "stale_head"),
    ],
)
def test_with_records_decide_a_report_that_cannot_become_a_record_is_refused(
    ops: Ops, change: dict[str, Any], reason: str
) -> None:
    """A report that cannot become a record counts for nothing, so the registration is refused (`params_invalid`)
    with the reason, also on a repetition: nothing is posted and nothing is stored."""
    task, session = ops.session()
    seed(ops, task)
    body = report(ops, session, **change)
    assert told(ops.register(body).json()) == rejected(reason)
    assert told(ops.register(body).json()) == (*rejected(reason)[:3], True)
    assert records(ops) == []
    assert audited(ops) == [("operation.rejected", reason)]


@records_decide
def test_with_records_decide_an_unlinked_session_and_a_second_report_of_the_run_are_refused(ops: Ops) -> None:
    _other_task, other = ops.session()
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(report(ops, other)).json()) == rejected("not_linked")
    assert told(ops.register(report(ops, session, dedupe="one")).json()) == ALONE
    assert told(ops.register(report(ops, session, dedupe="two")).json()) == rejected("local_ci_recorded")
    assert len(records(ops)) == 1


@records_decide
def test_with_records_decide_a_repository_outside_the_core_keeps_its_comment(ops: Ops) -> None:
    """The records decide only for a listed coordinated core repository: elsewhere the comment is posted as before."""
    task, session = ops.session()
    seed(ops, task)
    body = report(ops, session, repo="invented-org/elsewhere")
    assert told(ops.register(body).json()) == stored_none("not_core")
    body = ops.request(session, TYPE)
    body["local_ci_record"] = {**UNREADABLE, "repo": "invented-org/elsewhere"}
    assert told(ops.register(body).json()) == stored_none("not_core")
    assert records(ops) == []


@three_states
def test_an_unreadable_report_in_the_three_states(ops: Ops, switches: Switches) -> None:
    """A report whose machine block the runner cannot read: ignored while the hub takes no local CI record, a comment
    without a record while it takes them, refused while the record alone counts."""
    task, session = ops.session()
    seed(ops, task)
    body = ops.request(session, TYPE)
    body["local_ci_record"] = dict(UNREADABLE)
    if local_ci_records.deciding(switches):
        expected = rejected("ci_facts")
    else:
        expected = stored_none("ci_facts") if local_ci_records.taken(switches) else PLAIN
    assert told(ops.register(body).json()) == expected
    assert records(ops) == []


@three_states
def test_a_comment_without_the_field_is_decided_as_before_in_the_three_states(ops: Ops) -> None:
    """A comment that is no local CI report names no field and is posted in every state."""
    task, session = ops.session()
    seed(ops, task)
    assert told(ops.register(ops.request(session, TYPE)).json()) == PLAIN
    assert records(ops) == []
    assert audited(ops) == []  # a plain acceptance leaves no row of its own (ADR-063 section 4)


@three_states
@pytest.mark.parametrize("op_type", ["review.verdict", "github.create_issue"])
def test_the_field_belongs_to_a_comment_alone(ops: Ops, op_type: str) -> None:
    """`local_ci_record` on another type is a malformed registration, in the three states of the switches."""
    _task, session = ops.session()
    body = ops.request(session, op_type)
    body["local_ci_record"] = facts()
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "request_invalid"


@three_states
@pytest.mark.parametrize(
    "change",
    [
        {"jobs": [{**JOBS[0], "command": "ruff check ."}]},
        {"jobs": [{**JOBS[0], "id": f"job-{index}"} for index in range(lists.MAX_JOBS + 1)]},
        {"jobs": [{**JOBS[0], "result": "skipped"}]},
        {"jobs": [{**JOBS[0], "digest": "D" * 64}]},
        {"jobs": [SHOWN[0]]},
        {"ran_at": "2026-12-23T19:58:00.000Z"},
        {"omitted": "docs"},
    ],
)
def test_facts_out_of_the_form_are_a_malformed_registration(ops: Ops, change: dict[str, Any]) -> None:
    """The form of `contracts/api/device-operations.request.json`: no command or name of a job, at most 32 jobs, the
    closed lists, the digest of each job's definition in lower-case hex, the report's time in whole seconds."""
    _task, session = ops.session()
    response = ops.register(report(ops, session, **change), extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["error"] == "request_invalid"


# ------------------------------------------------------------------------------------------------- the runner side


def body_of(**change: Any) -> str:
    """The text of a local CI report of #7 as `agent a38 run` writes it (`agent_cli.local_ci.render_block`)."""
    runs = (
        local_ci.LocalCiRun("ruff", "Ruff lint", "ruff check .", "pass", 0, 4.2, 600.0),
        local_ci.LocalCiRun("pytest-unit", "Unit tests", "pytest -q", "fail", 1, 91.0, 1800.0),
    )
    fields: dict[str, Any] = {
        "schema": local_ci.SCHEMA_V2,
        "repo": REPO,
        "head": HEAD,
        "private": True,
        "recorded_at": RAN_AT,
        "required": tuple(run.id for run in runs),
        "runs": runs,
        "base": BASE,
        "policy_path": local_ci.POLICY_PATH,
        "policy_sha": BASE,
    }
    fields.update(change)
    return "Local CI\n\n" + local_ci.render_block(local_ci.LocalCiReport(**fields))


def test_the_runner_names_the_facts_of_a_report() -> None:
    """`local_ci_record.field`: the clear facts of a report of schema v2 of the same repository, never a command or
    a job's name; nothing for another type, a comment that is no report or toward a hub that does not take them; for a
    report it cannot carry only that the comment is an unreadable report."""
    params = {"repo": REPO, "number": 7, "body": body_of()}
    sent = runner_ci.field(TYPE, params, enabled=True)
    assert sent == {"local_ci_record": facts()}
    assert "ruff check ." not in json.dumps(sent)
    assert runner_ci.field(TYPE, params, enabled=False) == {}
    assert runner_ci.field("review.verdict", params, enabled=True) == {}
    assert runner_ci.field(TYPE, {**params, "body": "A plain comment."}, enabled=True) == {}
    unreadable = {"local_ci_record": UNREADABLE}
    v1 = body_of(schema=local_ci.SCHEMA_ID, base=None, policy_path=None, policy_sha=None)
    assert runner_ci.field(TYPE, {**params, "body": v1}, enabled=True) == unreadable
    elsewhere = runner_ci.field(TYPE, {**params, "repo": "invented-org/elsewhere"}, enabled=True)
    assert elsewhere == {"local_ci_record": {**UNREADABLE, "repo": "invented-org/elsewhere"}}
    many = tuple(
        local_ci.LocalCiRun(f"job-{index}", "Job", "true", "pass", 0, 1.0, 60.0)
        for index in range(runner_ci.MAX_JOBS + 1)
    )
    crowded = body_of(runs=many, required=tuple(run.id for run in many))
    assert runner_ci.field(TYPE, {**params, "body": crowded}, enabled=True) == unreadable
    broken = body_of().replace(local_ci.SCHEMA_V2, "dfx-local-ci/v9")
    assert runner_ci.field(TYPE, {**params, "body": broken}, enabled=True) == unreadable
    omitted = body_of(runs=(), required=(), markdown_only=True, omitted="markdown-only change set")
    assert runner_ci.field(TYPE, {**params, "body": omitted}, enabled=True) == {
        "local_ci_record": facts(jobs=[], omitted="markdown")
    }


@in_addition
def test_the_runner_reads_the_answers_of_the_hub(ops: Ops) -> None:
    """The runner's parser (`agent_runner.operations.register.parse_decision`) reads the hub's real answers, the
    comment's result names them with the session's sentence, and the field it sends is the one the hub takes."""
    task, session = ops.session()
    seed(ops, task)
    sent = runner_ci.field(TYPE, {"repo": REPO, "number": 7, "body": body_of()}, enabled=True)
    body = ops.request(session, TYPE)
    body.update(sent)
    accepted = parse_decision(ops.register(body).json())
    assert (accepted.state, accepted.ci_record, accepted.ci_refused) == ("accepted", True, None)
    kept = runner_ci.kept(accepted.ci_record, accepted.ci_refused)
    assert runner_ci.result(kept) == {"local_ci_record": {"accepted": True}}
    body = ops.request(session, TYPE)
    body.update(sent)
    again = parse_decision(ops.register(body).json())
    assert (again.state, again.ci_record, again.ci_refused) == ("accepted", False, "local_ci_recorded")
    assert runner_ci.result(runner_ci.kept(again.ci_record, again.ci_refused)) == {
        "local_ci_record": {"refused": "local_ci_recorded", "message": runner_ci.message("local_ci_recorded")}
    }
    assert runner_ci.message("not_kept").startswith("local_ci_record=not_kept: ")
    assert runner_ci.result(None) == {}
    assert set(runner_ci.SENTENCES) == set(local_ci_records.REASONS)
    assert runner_ci.HUB_API <= API  # 13; the hub's 14 adds the auto-merge class of a review record


@records_decide
def test_the_runner_reads_the_answers_while_the_record_alone_counts(ops: Ops) -> None:
    """A stored record answers `post: false`: the runner keeps it (`alone`), posts no comment and the comment's result
    says so (`posted: false`); a refused one is a rejection whose reason the runner reads with its sentence."""
    task, session = ops.session()
    seed(ops, task)
    sent = runner_ci.field(TYPE, {"repo": REPO, "number": 7, "body": body_of()}, enabled=True)
    body = ops.request(session, TYPE)
    body.update(sent)
    accepted = parse_decision(ops.register(body).json())
    assert (accepted.state, accepted.ci_record, accepted.ci_alone) == ("accepted", True, True)
    kept = runner_ci.kept(accepted.ci_record, accepted.ci_refused, alone=accepted.ci_alone)
    assert runner_ci.alone(kept)
    assert runner_ci.result(kept) == {"local_ci_record": {"accepted": True, "posted": False}}
    body = ops.request(session, TYPE)
    body.update(sent)
    again = parse_decision(ops.register(body).json())
    assert (again.state, again.error_code, again.ci_refused) == ("rejected", "params_invalid", "local_ci_recorded")
    sentence = runner_ci.refusal("local_ci_recorded")
    assert sentence == f"{runner_ci.message('local_ci_recorded')} {runner_ci.ALONE_SENTENCE}"
    unreadable = ops.request(session, TYPE)
    unreadable["local_ci_record"] = dict(UNREADABLE)
    assert parse_decision(ops.register(unreadable).json()).ci_refused == "ci_facts"
    assert not runner_ci.alone(runner_ci.kept(True, None))


def test_the_switch_of_the_kind_takes_and_decides_with_the_records_switches() -> None:
    """`pull_records_local_ci` is a switch of its own, off without the file: the hub takes local CI records only with
    `pull_records`, and the record alone counts only with `records_decide` as well."""
    assert features.PULL_RECORDS_LOCAL_CI == "pull_records_local_ci"
    assert features.PULL_RECORDS_LOCAL_CI in features.FEATURES
    assert not features.OFF.enabled(features.PULL_RECORDS_LOCAL_CI)
    found = [(local_ci_records.taken(state), local_ci_records.deciding(state)) for state in (*AS_BEFORE, IN_ADDITION)]
    assert found == [(False, False)] * 3 + [(True, False)]
    assert (local_ci_records.taken(DECIDING), local_ci_records.deciding(DECIDING)) == (True, True)
    # the flags the device state publishes beside the switches (`device_state.provide`): a runner follows these states
    states = (*AS_BEFORE, IN_ADDITION, DECIDING)
    published = [(kinds.stored(state, "local_ci"), kinds.decides(state, "local_ci")) for state in states]
    assert published == [*found, (True, True)]


def test_the_reasons_and_bounds_are_those_of_the_contracts_and_the_store() -> None:
    """The reasons of the answer and of the audit detail, and the closed lists and bounds the runner, the hub's form
    and its columns share."""
    response = json.loads(CONTRACT.read_text())
    shapes = response["oneOf"][0]["properties"]["local_ci_record"]["oneOf"]
    assert tuple(shapes[1]["properties"]["refused"]["enum"]) == local_ci_records.REASONS
    audit = json.loads((CONTRACT.parents[1] / "audit" / "operation.accepted.json").read_text())
    accepted = (review_records.ACCEPTED, local_ci_records.ALONE, *local_ci_records.REASONS)
    assert tuple(audit["properties"]["local_ci_record"]["enum"]) == accepted
    refusing = json.loads((CONTRACT.parents[1] / "audit" / "operation.rejected.json").read_text())
    assert tuple(refusing["properties"]["local_ci_record"]["enum"]) == local_ci_records.ALONE_REFUSING
    assert shapes[0]["properties"]["post"]["const"] is False
    rejection = response["oneOf"][2]["properties"]["local_ci_record"]["properties"]["refused"]["enum"]
    assert tuple(rejection) == local_ci_records.ALONE_REFUSING
    assert runner_ci.MAX_JOBS == lists.MAX_JOBS
    assert runner_ci.MILLIS_MAX == lists.MAX_JOB_MS
    assert tuple(runner_ci.OMITTED.values()) == lists.CI_OMITTED
    assert frozenset(runner_ci.OMITTED) == local_ci.OMITTED_REASONS
    assert frozenset(lists.CI_OUTCOMES) == local_ci.RESULTS


@pytest.mark.parametrize(
    ("constraint", "values"),
    [("pull_record_ci_outcomes", lists.CI_OUTCOMES), ("pull_record_ci_omitted", lists.CI_OMITTED)],
)
def test_the_closed_lists_equal_the_checks(
    owner: psycopg.Connection[Any], constraint: str, values: tuple[str, ...]
) -> None:
    found = owner.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = %s", (constraint,))
    (definition,) = found.fetchone() or ("",)
    assert tuple(re.findall(r"'([^']*)'::text", definition)) == values


def test_the_digests_are_checked_per_job(owner: psycopg.Connection[Any]) -> None:
    """`pull_record_ci_digests` holds 64 lower-case hex digits per element, and the facts' check holds one digest per
    job (migration `20261223200500_pull_record_local_ci`)."""
    found = owner.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'pull_record_ci_digests'"
    )
    (definition,) = found.fetchone() or ("",)
    assert "[0-9a-f]{64}" in definition
    found = owner.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'pull_record_local_ci_facts'"
    )
    (facts_check,) = found.fetchone() or ("",)
    assert "cardinality(ci_digests) = cardinality(ci_jobs)" in facts_check


def test_the_job_limit_equals_the_check(owner: psycopg.Connection[Any]) -> None:
    found = owner.execute("SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname = 'pull_record_ci_jobs'")
    (definition,) = found.fetchone() or ("",)
    assert f"<= {lists.MAX_JOBS}" in definition
