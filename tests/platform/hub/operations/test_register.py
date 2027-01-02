"""U-HUB-operations: `POST /v1/device/operations` - checks H1-H6 one by one and in their order, the stored rows,
transitions, audit rows (R-11.1, R-11.3, R-11.7), frames and idempotency (03-api.md section 8.3)."""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.config import DEFAULT_SUBAGENT_LIMITS, SubagentLimits
from agent_hub.crypto.encoding import format_time
from agent_hub.operations import register as register_module
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.operations.support import NO_IDENTITY, NOT_CONTRACT, Ops, tag
from tests.platform.hub.orgs.support import new_id


def _frames(published: MemoryPublisher, frame: str) -> list[dict[str, Any]]:
    return [dict(entry.data) for entry in published.items() if entry.frame == frame]


def _revoke_write(ops: Ops) -> None:
    ops.desk.execute(
        "UPDATE hub.wg_access SET access = 'read' WHERE wg_id = %s AND user_id = %s", ops.desk.wg, ops.scene.writer.id
    )


# --- accepted -------------------------------------------------------------------------------------------------------


def test_accepted_operation_rows_transitions_audit_and_frame(ops: Ops, published: MemoryPublisher) -> None:
    task, session = ops.session()
    published.clear()
    body = ops.request(session, "github.comment", dedupe="c1")
    response = ops.register(body)
    assert response.status_code == 200, response.text
    assert response.json() == {"state": "accepted"}
    operation = body["operation_id"]
    now = ops.hub.clock()
    rows = ops.desk.rows(
        "SELECT org_id::text, wg_id::text, task_id::text, session_id::text, device_id::text, actor_id::text, type,"
        " state, error_code, retryable, dedupe_epoch, dedupe_tag, duplicate_of, attempt, params_event_id::text,"
        " result_event_id, created_at, decided_at, started_at, finished_at FROM hub.operation WHERE id = %s",
        operation,
    )
    assert rows == [
        (
            ops.desk.org,
            ops.desk.wg,
            task,
            session,
            ops.device.id,
            ops.scene.writer.id,
            "github.comment",
            "accepted",
            None,
            False,
            1,
            tag("c1"),
            None,
            1,
            body["params_event"]["header"]["id"],
            None,
            now - timedelta(milliseconds=50),
            now,
            None,
            None,
        )
    ]
    assert ops.transitions(operation) == [(1, "received", None, ops.device.id), (2, "accepted", None, None)]
    assert ops.audit(operation) == []  # the one audit row comes with its end (ADR-063 section 4)
    assert ops.desk.rows(
        "SELECT kind, ref, task_id::text, session_id::text, author_id::text FROM hub.event WHERE id = %s",
        body["params_event"]["header"]["id"],
    ) == [("operation.params", operation, task, session, ops.device.id)]
    assert ops.slot_holder("c1") == operation
    frames = _frames(published, "operation")
    assert [frame["operation_id"] for frame in frames] == [operation]
    contracts_registry().validate("ws/sse/operation.json", frames[0])
    assert frames[0]["state"] == "accepted"


def test_types_without_dedupe_are_accepted_without_slot(ops: Ops) -> None:
    _task, session = ops.session()
    for op_type in (
        "github.list_repositories",
        "github.get_pull_request",
        "task.set_title",
        "github.comment",
        "github.list_issues",
        "github.get_issue",
        "github.update_issue",
        "github.list_pull_requests",
        "github.request_connection",
        "github.create_issue",
    ):
        operation, answer = ops.decide(session, op_type)
        assert answer == {"state": "accepted"}
        assert ops.operation(operation)[3:] == (None, None)
    assert ops.desk.rows("SELECT count(*) FROM hub.dedupe_slot") == [(0,)]


# --- a retired device (ADR-5845) --------------------------------------------------------------------------------------


def _retire(ops: Ops) -> None:
    """The mark of a retirement, as `agent_hub.platform.retire` stores it."""
    ops.desk.execute(
        "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'gone'"
        " WHERE id = %s",
        ops.hub.clock(),
        ops.scene.writer.id,
        ops.device.id,
    )


def test_a_retired_device_registers_nothing(ops: Ops) -> None:
    _task, session = ops.session()
    ops.decide(session)  # the same request of the device before its retirement
    before = ops.desk.rows("SELECT count(*) FROM hub.operation")
    _retire(ops)
    refused = ops.register(ops.request(session))
    assert (refused.status_code, refused.json()) == (401, {"error": "key_revoked"})
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == before == [(1,)]


def test_a_registration_the_gate_let_in_before_the_retirement_is_refused(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retirement commits between the signature gate and the registration's read under the audit lock."""
    _task, session = ops.session()
    original = register_module._held_tasks

    def retired_first(*args: Any, **named: Any) -> Any:
        _retire(ops)
        return original(*args, **named)

    monkeypatch.setattr(register_module, "_held_tasks", retired_first)
    refused = ops.register(ops.request(session))
    assert (refused.status_code, refused.json()) == (401, {"error": "key_revoked"})
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == [(0,)]


# --- H1 ---------------------------------------------------------------------------------------------------------------


def test_h1_unknown_session_and_session_of_another_device(ops: Ops) -> None:
    _task, session = ops.session()
    _other_task, foreign = ops.session(ops.scene.other_device)
    body = ops.request(session)
    body["session_id"] = new_id()
    assert ops.register(body).json() == {"error": "not_found"}
    response = ops.register(ops.request(foreign))
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == [(0,)]
    assert ops.desk.rows("SELECT count(*) FROM hub.event WHERE kind = 'operation.params'") == [(0,)]


@pytest.mark.parametrize("ended", ["stopped", "failed"])
def test_h1_ended_session_is_denied_before_the_local_check(ops: Ops, ended: str) -> None:
    _task, session = ops.session()
    ops.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", ended, session)
    operation, answer = ops.decide(session, local_check="rejected", error_code="params_invalid")
    assert answer == {"state": "denied", "error_code": "rights_denied"}
    assert ops.audit(operation)[0][:2] == ("operation.denied", "denied")
    assert ops.audit(operation)[0][4]["local_check"] == "rejected"


def test_h1_closed_task_is_denied(ops: Ops) -> None:
    task, session = ops.session()
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    assert ops.decide(session)[1] == {"state": "denied", "error_code": "rights_denied"}


# --- local check ------------------------------------------------------------------------------------------------------


def test_local_rejection_is_stored_without_h2_to_h6(ops: Ops) -> None:
    _task, session = ops.session()
    holder, _answer = ops.decide(session, dedupe="same")
    _revoke_write(ops)
    operation, answer = ops.decide(
        session, "github.unknown", dedupe="same", local_check="rejected", error_code="params_invalid"
    )
    assert answer == {"state": "rejected", "error_code": "params_invalid"}
    assert ops.operation(operation) == ("rejected", "params_invalid", None, 1, tag("same"))
    assert ops.slot_holder("same") == holder
    assert ops.transitions(operation) == [(1, "received", None, ops.device.id), (2, "rejected", "params_invalid", None)]
    audit = ops.audit(operation)
    assert [(row[0], row[1]) for row in audit] == [("operation.rejected", "rejected")]
    assert audit[0][4] == {
        "type": "github.unknown",
        "error_code": "params_invalid",
        "duplicate_of": None,
        "local_check": "rejected",
        **NO_IDENTITY,
    }
    contracts_registry().validate("audit/operation.rejected.json", audit[0][4])


# --- H2 ---------------------------------------------------------------------------------------------------------------


def test_h2_owner_without_write_access_is_denied_before_h3(ops: Ops) -> None:
    _task, session = ops.session()
    _revoke_write(ops)
    operation, answer = ops.decide(session, "github.unknown")
    assert answer == {"state": "denied", "error_code": "rights_denied"}
    assert ops.audit(operation)[0][:2] == ("operation.denied", "denied")
    contracts_registry().validate("audit/operation.denied.json", ops.audit(operation)[0][4])


def test_h2_archived_workgroup_is_denied(ops: Ops) -> None:
    _task, session = ops.session()
    ops.desk.execute("UPDATE hub.wg SET archived_seq = 99 WHERE id = %s", ops.desk.wg)
    assert ops.decide(session)[1] == {"state": "denied", "error_code": "rights_denied"}


# --- H3 ---------------------------------------------------------------------------------------------------------------


def test_h3_unknown_type_is_rejected_before_h5(ops: Ops) -> None:
    _task, session = ops.session()
    holder, _answer = ops.decide(session, dedupe="t")
    operation, answer = ops.decide(session, "github.delete_repository", dedupe="t")
    assert answer == {"state": "rejected", "error_code": "unknown_type"}
    assert ops.slot_holder("t") == holder
    assert ops.audit(operation)[0][4]["local_check"] == "passed"


# --- H5 / H6 ----------------------------------------------------------------------------------------------------------


def test_h5_duplicate_inside_the_window_returns_the_original(ops: Ops, published: MemoryPublisher) -> None:
    _task, session = ops.session()
    original, _answer = ops.decide(session, dedupe="comment")
    ops.hub.clock.advance(86399)
    published.clear()
    duplicate, answer = ops.decide(session, dedupe="comment")
    assert answer == {"state": "duplicate", "duplicate_of": original, "original": {"state": "accepted"}}
    assert ops.operation(duplicate) == ("duplicate", None, original, 1, tag("comment"))
    assert ops.slot_holder("comment") == original
    audit = ops.audit(duplicate)
    assert [(row[0], row[1]) for row in audit] == [("operation.duplicate", "duplicate")]
    assert audit[0][4]["duplicate_of"] == original
    contracts_registry().validate("audit/operation.duplicate.json", audit[0][4])
    assert [frame["state"] for frame in _frames(published, "operation")] == ["duplicate"]
    result = ops.finish(original)
    assert ops.decide(session, dedupe="comment")[1] == {
        "state": "duplicate",
        "duplicate_of": original,
        "original": {"state": "succeeded", "result_event_id": result},
    }


def test_h6_after_the_window_takes_the_slot_over(ops: Ops) -> None:
    _task, session = ops.session()
    original, _answer = ops.decide(session, "github.checkout", dedupe="checkout")
    ops.hub.clock.advance(599)
    assert ops.decide(session, "github.checkout", dedupe="checkout")[1]["state"] == "duplicate"
    ops.hub.clock.advance(1)
    newer, answer = ops.decide(session, "github.checkout", dedupe="checkout")
    assert answer == {"state": "accepted"}
    assert ops.slot_holder("checkout") == newer
    assert ops.desk.rows(
        "SELECT expires_at - %s FROM hub.dedupe_slot WHERE operation_id = %s", ops.hub.clock(), newer
    ) == [(timedelta(seconds=600),)]
    assert ops.state(original) == "accepted"


@pytest.mark.parametrize(
    ("op_type", "seconds"),
    [
        ("github.create_branch", 86400),
        ("github.commit", 86400),
        ("github.push", 86400),
        ("github.create_pull_request", 604800),
        ("github.comment", 86400),
        ("github.create_issue", 86400),
        ("subagent.request", 600),
        ("subagent.instruct", 86400),
        ("subagent.stop", 86400),
        ("github.list_repositories", 86400),
        ("github.list_issues", 86400),
        ("github.update_issue", 86400),
    ],
)
def test_window_per_type(ops: Ops, op_type: str, seconds: int) -> None:
    _task, session = ops.session()
    operation, answer = ops.decide(session, op_type, dedupe="w")
    assert answer["state"] == "accepted"
    assert ops.desk.rows(
        "SELECT expires_at - %s FROM hub.dedupe_slot WHERE operation_id = %s", ops.hub.clock(), operation
    ) == [(timedelta(seconds=seconds),)]


@pytest.mark.parametrize("ending", ["failed", "expired"])
def test_slot_released_after_failure_or_expiry(ops: Ops, ending: str) -> None:
    _task, session = ops.session()
    original, _answer = ops.decide(session, dedupe="again")
    ops.finish(original, ending)
    assert ops.slot_holder("again") is None
    retry, answer = ops.decide(session, dedupe="again")
    assert answer == {"state": "accepted"}
    assert ops.slot_holder("again") == retry


def test_slot_of_an_operation_that_no_longer_holds_it_is_taken_over(ops: Ops) -> None:
    _task, session = ops.session()
    original, _answer = ops.decide(session, dedupe="stale")
    ops.desk.execute("UPDATE hub.operation SET state = 'failed' WHERE id = %s", original)
    newer, answer = ops.decide(session, dedupe="stale")
    assert answer == {"state": "accepted"}
    assert ops.slot_holder("stale") == newer


def test_slots_are_per_workgroup_and_epoch(ops: Ops) -> None:
    _task, session = ops.session()
    original, _answer = ops.decide(session, dedupe="scoped")
    ops.desk.execute("UPDATE hub.dedupe_slot SET wg_id = %s WHERE operation_id = %s", new_id(), original)
    assert ops.decide(session, dedupe="scoped")[1] == {"state": "accepted"}


# --- consistency of the request ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "pointers"),
    [
        ({"ref": "other"}, ["/params_event/header/ref"]),
        ({"task": "other"}, ["/params_event/header/task"]),
        ({"session": ""}, ["/params_event/header/session"]),
    ],
)
def test_params_event_header_must_name_the_operation(ops: Ops, change: dict[str, str], pointers: list[str]) -> None:
    _task, session = ops.session()
    header: dict[str, Any] = {key: (new_id() if value == "other" else value) for key, value in change.items()}
    response = ops.register(ops.request(session, **header))
    assert (response.status_code, response.json()) == (
        400,
        {"error": "request_invalid", "detail": {"pointers": pointers}},
    )
    assert ops.desk.rows("SELECT count(*) FROM hub.event WHERE kind = 'operation.params'") == [(0,)]
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == [(0,)]


def test_dedupe_epoch_must_be_the_params_epoch(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, dedupe="e")
    body["dedupe"]["epoch"] = 2
    response = ops.register(body)
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/dedupe/epoch"]}}


def test_workgroup_must_be_the_sessions(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session)
    body["wg_id"] = new_id()
    response = ops.register(body)
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/params_event/header/scope_id"]}}


def test_task_must_be_the_sessions(ops: Ops) -> None:
    _task, session = ops.session()
    other_task, _other = ops.session()
    body = ops.request(session, task=other_task)
    body["task_id"] = other_task
    response = ops.register(body)
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/task_id"]}}


@pytest.mark.parametrize(("local_check", "error_code"), [("passed", "params_invalid"), ("rejected", None)])
def test_error_code_exactly_with_a_local_rejection(ops: Ops, local_check: str, error_code: str | None) -> None:
    _task, session = ops.session()
    body = ops.request(session, local_check=local_check, error_code=error_code)
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/error_code"]}}


def test_params_event_of_another_author_is_refused(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, device=ops.scene.other_device)
    response = ops.register(body)
    assert (response.status_code, response.json()) == (403, {"error": "forbidden"})
    assert ops.desk.rows("SELECT count(*) FROM hub.operation") == [(0,)]


# --- idempotency ------------------------------------------------------------------------------------------------------


def test_repetition_returns_the_original_decision(ops: Ops) -> None:
    _task, session = ops.session()
    holder, _answer = ops.decide(session, dedupe="r")
    body = ops.request(session, dedupe="r")
    first = ops.register(body).json()
    result = ops.finish(holder, "failed")
    actions = "SELECT count(*) FROM hub.audit WHERE action NOT LIKE 'request.%%'"
    audit_count = ops.desk.rows(actions)
    again = ops.register(body)
    assert again.status_code == 200
    assert first == {"state": "duplicate", "duplicate_of": holder, "original": {"state": "accepted"}}
    assert again.json() == {**first, "original": {"state": "failed", "result_event_id": result}, "replayed": True}
    assert ops.desk.rows(actions) == audit_count  # the repeat leaves only the pipeline's generic row (ADR-063)
    assert ops.desk.rows("SELECT count(*) FROM hub.audit WHERE action = 'request.write'") == [(1,)]
    assert len(ops.transitions(body["operation_id"])) == 2
    rejected = ops.request(session, local_check="rejected", error_code="size_exceeded")
    assert ops.register(rejected).json() == {"state": "rejected", "error_code": "size_exceeded"}
    assert ops.register(rejected).json() == {"state": "rejected", "error_code": "size_exceeded", "replayed": True}
    accepted = ops.request(session, "task.set_title")
    ops.register(accepted)
    assert ops.register(accepted).json() == {"state": "accepted", "replayed": True}


def test_an_accepted_operation_leaves_one_audit_row_and_repeats_its_acceptance(ops: Ops) -> None:
    """ADR-063 section 4: the acceptance and the start leave no audit row, also none of the pipeline in their place; the
    row of the end names both times. A repetition of the registration answers the acceptance before and after it."""
    _task, session = ops.session()
    rows = (
        "SELECT count(*) FROM hub.audit WHERE action LIKE 'operation.%%' OR detail->>'route' = '/v1/device/operations'"
    )
    body = ops.request(session)
    operation = str(body["operation_id"])
    assert ops.register(body).json() == {"state": "accepted"}
    assert ops.desk.rows(rows) == [(0,)]
    # a row another area wrote about the operation is no decision
    assert ops.scene.reader.browser.get(f"/v1/operations/{operation}").status_code == 200
    assert [row[0] for row in ops.audit(operation)] == ["read.operation"]
    assert ops.register(body).json() == {"state": "accepted", "replayed": True}
    ops.finish(operation)
    [_read, (action, result, _kind, _actor, detail)] = ops.audit(operation)
    assert (action, result) == ("operation.succeeded", "ok")
    ((accepted, started),) = ops.desk.rows("SELECT decided_at, started_at FROM hub.operation WHERE id = %s", operation)
    assert (detail["accepted_at"], detail["started_at"]) == (format_time(accepted), format_time(started))
    assert [row[1] for row in ops.transitions(operation)] == ["received", "accepted", "executing", "succeeded"]
    assert ops.register(body).json() == {"state": "accepted", "replayed": True}
    assert len(ops.audit(operation)) == 2


def test_repetition_with_other_content_is_a_conflict(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, dedupe="x")
    ops.register(body)
    for change in ({"type": "github.push"}, {"dedupe": None}, {"requested_at": "2026-01-01T00:00:00.000Z"}):
        response = ops.register({**body, **change})
        assert (response.status_code, response.json()) == (409, {"error": "id_conflict"}), change
    other_event = ops.request(session, operation=body["operation_id"], dedupe="x")
    response = ops.register(other_event)
    assert (response.status_code, response.json()) == (409, {"error": "id_conflict"})
    assert ops.desk.rows("SELECT count(*) FROM hub.event WHERE kind = 'operation.params'") == [(1,)]


def test_repetition_with_another_local_check_is_a_conflict(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session, "github.unknown")
    assert ops.register(body).json() == {"state": "rejected", "error_code": "unknown_type"}
    local = {**body, "local_check": "rejected", "error_code": "unknown_type"}
    assert ops.register(local).json() == {"error": "id_conflict"}
    other = ops.request(session, local_check="rejected", error_code="size_exceeded")
    ops.register(other)
    assert ops.register({**other, "error_code": "params_invalid"}).json() == {"error": "id_conflict"}


def test_deadlock_victim_is_registered_once_more(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    _task, session = ops.session()
    calls: list[int] = []
    real = register_module.register

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise psycopg.errors.DeadlockDetected()
        return real(*args, **kwargs)

    monkeypatch.setattr("agent_hub.operations.routes.register", flaky)
    assert ops.decide(session)[1] == {"state": "accepted"}
    assert len(calls) == 2


# --- ADR-014, ADR-1137 --------------------------------------------------------------------------------------------


CORE_PULL_TABLES = (
    # ADR-1137 section 4 (the owner's decision of 2026-12-14): the hub keeps the current pull request state of the
    # core repositories of `docs/a38.md`, in the clear
    "core_branch",
    "core_check",
    "core_pull",
    "core_pull_change",
    "core_pull_task",
    "core_repo",
    "core_review",
    # TASK-GLANCE, the follow-up of ADR-1137 section 9 (migration `20261214173809_core_pull_stages`): the stages and
    # reverts of a merged core pull request
    "core_pull_revert",
    "core_pull_stage",
    # ADR-1035 amendment 1 (migration `20261214222314_core_pull_ignore`): the pull requests a person ignores, each by
    # its row of `hub.core_pull` (bound to a listed core repository through that row)
    "core_pull_ignore",
    # ADR-1316 P5 (migration `20261215213012_core_pull_facts`, #1325): the facts of auto-merge the hub builds itself for
    # a pull request of a listed core repository (`repo_id` references `hub.core_repo`, `org_id` set)
    "core_pull_facts",
    # E-93, ADR-1869 part 1 (migration `20261222132748_e93_pull_decision`): the stored decision of a pull request of a
    # listed core repository (`repo_id` references `hub.core_repo`, `org_id` set), codes and words only
    "core_pull_decision",
    # ADR-1517 (migration `20261217203000_core_pull_orders`): the orders of the guard of open pull requests for a pull
    # request of a listed core repository (`repo_id` references `hub.core_repo`, `org_id` set)
    "core_pull_order",
    # ADR-1661, built on ADR-1137 (migration `20261218175158_pr_flow_intent`): the intents the hub's pull request
    # orchestration records for a pull request of a listed core repository (`repo_id` references `hub.core_repo`,
    # `org_id` set), metadata only
    "core_pull_intent",
    # ADR-2915 (migration `20261226132046_core_head_light`): the state of the light checks the hub posted last on a head
    # of a pull request of a listed core repository (`repo_id` references `hub.core_repo`, `org_id` set)
    "core_head_light",
    # ADR-3368, KONZEPT E-101 (migration `20261228113748_core_pull_next`): what happens next on an open pull request, as
    # the list shows it, by its row of `hub.core_pull` (`org_id` set)
    "core_pull_next",
    # ADR-1516 section 13, KONZEPT E-101 (migration `20261229140500_pull_figures`): what a list shows of an open pull
    # request and selects it by, by its row of `hub.core_pull` (`org_id` set)
    "core_pull_shown",
    # ADR-1153, KONZEPT E-101 (migration `20261231233800_merge_after_stored`): by which level Review 2 follows the merge
    # of a pull request, as its page shows it, by its row of `hub.core_pull` (`org_id` set)
    "core_pull_merge_after",
    # ADR-1517 section 10 (migration `20261231071500_core_pull_order_limit`): what the next step of an open pull request
    # waits for and since when, by its row of `hub.core_pull` (`org_id` set)
    "core_pull_wait",
    # ADR-3726, KONZEPT E-101 (migration `20261228164000_person_offers`): what a person may do on a pull request, as its
    # page shows it, by its row of `hub.core_pull` (`org_id` set)
    "core_pull_acts",
    # ADR-3794 (migration `20261228095911_core_run_check`): the check run that shows a dispatched run on a head of a
    # pull request of a listed core repository (`repo_id` references `hub.core_repo`, `org_id` set)
    "core_run_check",
    # ADR-3826, fourth amendment (migration `20261231205000_core_base_move`): the newest move of a branch of a listed
    # core repository (`repo_id` references `hub.core_repo`, `org_id` set), its name and a number only
    "core_base_move",
    # ADR-4716 (migration `20270102084109_core_pull_awaited`): the check results the pull readers wait for on a pull
    # request of a listed core repository (`repo_id` references `hub.core_repo`, `org_id` set)
    "core_pull_awaited",
    # ADR-695, addendum of 2026-12-29 (migrations `20261229120000_owner_head_writes` and
    # `20261229160000_core_default_head`): the heads the platform's writes published on a branch of a listed core
    # repository and the line of its default branch's delivered heads (`repo_id` references `hub.core_repo`, `org_id`
    # set), branch and SHAs only
    "core_head_write",
    "core_default_head",
    # HOT-33, addendum of 2026-12-31 (migration `20270101060000_core_branch_place`): whether a branch is in a listed
    # core repository after its last delivered push or deletion (`repo_id` references `hub.core_repo`, `org_id` set)
    "core_branch_place",
    # ADR-695, addendum of 2026-12-30 (migration `20261230100000_core_default_ancestry`): whether GitHub names a commit
    # a push was built on contained in the default branch of a listed core repository (`repo_id` references
    # `hub.core_repo`, `org_id` set), with the number of the pull request whose walk asked, SHAs and times only
    "core_default_answer",
    # ADR-1516 section 13, CONTRIBUTING E-105 (migration `20270101172000_core_repo_worked`): when a pass last worked out
    # every open pull request of a listed core repository (`repo_id` references `hub.core_repo`, `org_id` set), a time
    # only
    "core_repo_worked",
)
"""The only plaintext pull request tables of the hub: those of ADR-1137 (2026-12-14) and its follow-ups."""
BOUND_BY_PULL = frozenset(
    {
        "core_pull_acts",
        "core_pull_ignore",
        "core_pull_merge_after",
        "core_pull_next",
        "core_pull_shown",
    }
)
"""The tables of `CORE_PULL_TABLES` that reference `hub.core_pull` instead of `hub.core_repo`."""
NAMES_PULL = frozenset({"core_pull_wait"})
"""The tables of `CORE_PULL_TABLES` that name their row of `hub.core_pull` without a foreign key, whose check would lock
that row (migration `20261231233500_core_pull_wait_reference`)."""
CORE_REPO_REFERRERS = (
    # ADR-1153 (migration `20261214132141_merge_obligation`): the obligation a merge without complete and clean reviews
    # opens names the core pull request `(repo_id, number)` it was opened for, bound to a listed core repository
    "merge_obligation",
    # docs/platform/pull-request-records.md, "Data model" (migration `20261223134000_pull_records`): a record of the
    # platform names the core pull request `(repo_id, number)` and head it is about, a to-do of a task the pull request
    # of its origin and the one that did it, each bound to a listed core repository; their texts are sealed events
    "pull_record",
    "pull_record_comparison",
    "task_todo_item",
    # docs/platform/pull-request-records.md, "Releases" (migration `20261224090000_release_todos_due`): the queue of the
    # count of open to-dos of a release, one row per listed core repository of one organization, no pull request state
    "release_todos_due",
    # ADR-2778 (migration `20261225111114_entry_repair`): who repairs an ignored entry of a core repository's lists - a
    # task, or a pull request of that repository by its number - with the entry's name in the clear
    "entry_repair",
    # ADR-2852 (migration `20261226105500_measuring_runs`): a measuring run of develop of a core repository, with the
    # number of the pull request of that repository it ended with
    "measuring_run",
    # ADR-2852 (migration `20261230102058_measuring_nights`): the nights a measuring run of a core repository is due and
    # why one had none, no pull request
    "measuring_night",
    # ADR-2925 (migration `20261226153000_pull_note`): the notes of tasks about a pull request - its number, a head, the
    # class and who wrote it - with the text sealed in the operation's event, no pull request state
    "pull_note",
    # docs/platform/pull-request-records.md, "Releases" (migration `20261226105959_release_review_run`): a review of a
    # release a person started, by its task - the release pull request of a listed core repository by its number
    "release_review_run",
    # ADR-3726 (migration `20261228123000_person_acts`): the role GitHub gives a named account in a listed core
    # repository, no pull request state
    "github_right",
    # ADR-4767 (migration `20261231140500_rules_release`): who released a pull request of a listed core repository that
    # changes rules documents, by its number and the head released, no pull request state
    "rules_release",
    # the hub's own light checks (migration `20261230133000_hub_ci_controller`): a head of a pull request of a listed
    # core repository the hub checks - number, head, base and the task that bears it -, no state of the pull request
    "ci_head",
)
"""The tables outside `CORE_PULL_TABLES` that reference `hub.core_repo`: no pull request table, but each names a core
pull request only of a listed core repository of one organization (`org_id`)."""
LINK_PULLS = {
    # ADR-1316 P3 (migration `20261221213001_pr_watch_pull`): the core pull request of a watched link, null for a
    # repository the hub does not keep as core (ADR-1137 section 8)
    "pr_link_watch": ("repo_id", "number"),
    # ADR-695 section 1 amendment of 2026-12-22 (migration `20261222193551_pr_link_auto_merge_pull`): the core pull
    # request of a link's auto-merge setting, so an opt-out holds its pull request, null as above
    "pr_link_auto_merge": ("repo_id", "number"),
}
"""The link tables that keep beside a sealed link the core pull request it names - the row ID of a listed core
repository (`hub.core_repo`) and the number - and no other name of a pull request."""
NAMED_PULLS = {
    # ADR-1316 D-2 (migration `20261222193000_pr_link_pull`, ADR-014 amendment of 2026-12-22): the pull request of a
    # linked tag of any repository in the clear - `owner/name` and number - and the hub's own read of whether it ended
    "pr_link_pull": ("repo", "number"),
}
"""The link tables that name the pull request of a tag of any repository in the clear: exactly these columns name it,
no title, head, path or address."""
CORE_SETTINGS = {
    # ADR-1516 section 1 (migration `20261217195912_pull_overview`): an organization's setting of the open pull request
    # overview, at most one row per organization with the ordered `owner/name` of its repositories as an admin wrote
    # them; its counts are read from `hub.core_pull` (section 3), so it keeps no state of a pull request itself; how
    # many entries it has, stored for the reads before the first pass (migration `20261231082400_pull_overview_size`),
    # and the entry of each name as those reads answer it (migration `20270101235000_pull_overview_unsettled`)
    "core_pull_overview": ("org_id", "repos", "set_by", "set_at", "size", "unsettled"),
    # ADR-1153, amendment of 2026-12-26 (migration `20261227090552_core_merge_rule`): when the hub merges, one row per
    # organization, repository and base as an admin wrote it; it names no pull request
    "core_merge_rule": (
        "org_id",
        "repo",
        "base",
        "merge_after",
        "pulls",
        "set_by",
        "set_at",
        "repair_ignores",
        "verified_rows",
        "database_notice",
    ),
    # ADR-1153, amendment of 2026-12-30 (migration `20261230231200_merge_release`): one pull request an admin released
    # to merge after Review 1, by its number, with who set it and when, and which pull request it was given to
    # (migration `20270101234500_merge_release_identity`); no state of the pull request itself
    "core_pull_merge_release": (
        "repo_id",
        "number",
        "org_id",
        "released",
        "set_by",
        "set_at",
        "pull_node_id",
    ),
    # ADR-4679 (migration `20261231070500_core_branch_red`): what the check names of a repository mean for the judge of
    # the red branches, one row per organization and repository and one for every organization; it names no pull request
    "core_branch_rule": (
        "id",
        "org_id",
        "repo",
        "tests_check",
        "times_check",
        "list_branches",
        "carriers",
        "ignored_checks",
        "stuck_minutes",
        "lists_after_checks",
        "set_at",
    ),
}
"""The `hub.core_*` tables that are no pull request table: an organization's setting, each with exactly these columns
and no foreign key, so none can come to hold a second copy of the pull request state of `CORE_PULL_TABLES`."""
CORE_RECORDS = {
    # ADR-1661 (migration `20261218193540_core_pull_intent_run`): one run of an intent of the hub's pull request
    # orchestration, by the intent's key hash and its outcome
    "core_pull_intent_run": ("id", "org_id", "key", "outcome", "ran_at"),
    # ADR-1516 (migration `20261219191842_core_pull_open_history`): the open pull request counts of an organization per
    # slot and per person and workgroup, numbers only; with the counts of the open pull requests older than 24 hours,
    # 3 days and 7 days of the age filter (#2045, migration `20261222132551_core_pull_open_history_age`)
    "core_pull_open_snapshot": (
        "id",
        "org_id",
        "slot",
        "at",
        "repos",
        "total",
        "uncounted",
        "complete",
        "unattributed",
        "older_24h",
        "older_3d",
        "older_7d",
    ),
    "core_pull_open_person": (
        "snapshot_id",
        "org_id",
        "slot",
        "person_id",
        "wg_id",
        "open",
        "older_24h",
        "older_3d",
        "older_7d",
    ),
    # ADR-1516 section 13 (migration `20261229140500_pull_figures`): which repositories of the setting have a current
    # read, the figures of the page and what its chart shows, per workgroup and person; numbers and fixed words only
    "core_pull_counted": ("org_id", "repos", "size", "uncounted", "known", "counted_at"),
    "core_pull_figure": (
        "id",
        "org_id",
        "wg_id",
        "person_id",
        "age",
        "kind",
        "name",
        "key",
        "value",
        "stored_at",
    ),
    # ADR-1516 section 16 (migration `20261231092500_pull_person_figures`): the same per responsible person
    "core_pull_person_figure": (
        "id",
        "org_id",
        "reach",
        "who",
        "age",
        "kind",
        "name",
        "key",
        "value",
        "stored_at",
    ),
    "core_pull_open_slot": ("org_id", "slot", "state", "state_aged"),
    "core_pull_open_point": (
        "id",
        "org_id",
        "wg_id",
        "person_id",
        "slot",
        "open",
        "older_24h",
        "older_3d",
        "older_7d",
    ),
    "core_pull_open_window": (
        "org_id",
        "days",
        "age",
        "first_at",
        "latest_at",
        "begins",
        "ends",
        "slots",
        "complete",
        "gaps",
        "absent",
        "stale",
        "age_since",
        "coverage",
    ),
}
"""The `hub.core_*` tables that are no pull request table either: an organization's records of counts and runs, each
with exactly these columns and a foreign key only to another table of `CORE_RECORDS`, so no number, title, head, state
or check of a pull request and no row of `hub.core_repo` or `hub.core_pull`."""
CORE_COUNTS: dict[str, tuple[str, ...]] = {
    # ADR-2939 (migration `20261227154315_core_pull_build_hour`): the builds of the facts of auto-merge and their
    # requests to GitHub per hour, by fixed words of the hub
    "core_pull_build_hour": (
        "hour",
        "job",
        "trigger",
        "mirror",
        "reason",
        "missing",
        "outcome",
        "builds",
        "requests",
        "counted",
        "not_modified",
    ),
}
"""The `hub.core_*` tables of hub-wide counts, no pull request table: each with exactly these columns and no foreign
key, so it names no organization, no repository and no pull request."""
CORE_BRANCHES = {
    "core_branch_head": ("core_branch",),
    "core_branch_red": ("core_branch",),
    "core_branch_red_cause": ("core_branch_red",),
    "core_branch_notice": ("core_branch_red",),
    "core_branch_repair": ("core_branch_red_cause", "core_repo", "measuring_run"),
    "core_branch_repair_order": ("core_branch_repair", "task"),
    "core_branch_repair_owner": ("core_repo",),
}
"""The `hub.core_*` tables of the red branches (ADR-4679, migration `20261231070500_core_branch_red`), of their notices
(ADR-4979, `20270101040000_core_branch_notice`) and of their repairs (ADR-4983, `20270101035000_core_branch_repair`)
with the tables each references: no pull request table. A cause names the numbers of the pull requests merged between
two commits."""
CORE_LISTS = ("core_list", "core_list_row", "core_skip", "core_skip_read")
"""The `hub.core_*` tables of the lists of test runs and response times (ADR-2784, migration
`20261226090000_core_lists`) and of the tests the code skips (ADR-3234, `20261227094500_core_skips`): no pull request
table. A list and a read name their listed core repository (`repo_id` references `hub.core_repo`), a row its list, a
marker its read."""
HUB_RELATIONS = (
    "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
    " WHERE n.nspname = 'hub' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
)
"""Every table and view of the schema `hub`, from the catalog: `information_schema` lists only the relations the test's
role holds a privilege on, so a pull request table granted to no role, or to another one, would pass unseen."""
HUB_COLUMNS = (
    "SELECT c.relname, a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
    " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'hub' AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
    " AND a.attnum > 0 AND NOT a.attisdropped"
)
"""Every column of `HUB_RELATIONS` as (table, column), from the catalog for the same reason."""
ADR_2032_MIRROR_DEVIATION = ("gh_pull", "gh_pull_event")
"""A declared deviation from ADR-014, not a table ADR-014 allows: the whole mirror of GitHub's pull request facts of
ADR-2032 (Proposed), merged with ADR-2032 S3a (#2110, migration `20261222201947_github_mirror`) and written only while
the switch `github_mirror` is on: every `hub.gh_*` table that migration creates - `gh_repo`, `gh_pull`,
`gh_pull_event`, `gh_label`, `gh_comment`, `gh_a38_review`, `gh_sync_reason`, `gh_count`, `gh_position`, `gh_compare`
and `gh_total`. It keeps pull request data in the clear of every repository of a hooked owner, not only of the core
repositories. The name filter of this test catches `gh_pull` (among them repository_id, number, state, merged, draft,
head_ref, base_ref, head_sha, base_sha, merge_sha, labels, author_login, merged_by, declared_class and
declared_switches) and `gh_pull_event` (among them pull_id, repository_id, number, action, actor_login and detail).
Outside the filter `gh_repo` (among them owner_login and full_name, which resolve a repository_id), `gh_label` (among
them repository_id and name), `gh_comment` (among them repository_id, number, target `pull` and author_login),
`gh_a38_review` (among them repository_id, number, head_sha and author_login) and `gh_sync_reason` (among them
repository_id and object_id, a pull request's GitHub id for kind `pull`) hold the same kind of data; `gh_count`,
`gh_position`, `gh_compare` and `gh_total` hold counts, positions and causes. Keeping every repository's facts in the
clear is the open owner decision O-2 of ADR-2032 (section 10); once O-2 is decided this entry goes, or ADR-014 is
amended to allow the mirror."""


def test_no_pull_request_table(ops: Ops) -> None:
    """ADR-014: no pull request table at the hub, except what later decisions name.

    The owner's decision of 2026-12-14 (ADR-1137, amendment of ADR-014) supersedes ADR-014 for the pull requests of the
    core repositories: exactly the `hub.core_*` tables of ADR-1137 and its follow-up are allowed, and each keeps state
    only of a listed core repository (`repo_id` references `hub.core_repo`) of one organization (`org_id`). Beside them
    the organization settings of `CORE_SETTINGS` (ADR-1516) and the hub-wide counts of `CORE_COUNTS` (ADR-2939) carry
    the prefix, each with exactly its columns and no reference, so no pull request state. Of the outcome comparison of
    ADR-1316 P8, `pr_link_outcome_compare` keys its rows by a link's opaque tag, `pr_link_outcome_compare_day` by day
    and kind and `pr_link_outcome_compare_cycle` by the job's name. ADR-1316 D-2 (ADR-014 amendment of 2026-12-22) names
    one link table of any repository, `pr_link_pull`, with exactly its repository and number in the clear
    (`NAMED_PULLS`). Everywhere else ADR-014 still holds, with two declared exceptions: `pr_link_pull` and the GitHub
    mirror of ADR-2032 (`ADR_2032_MIRROR_DEVIATION`), which keeps plaintext pull request data while the owner's decision
    O-2 of ADR-2032 is open. The records of docs/platform/pull-request-records.md (`pull_record`, `pull_finding`, and
    `task_todo_item` outside the name filter) keep clear facts of a pull request of a listed core repository
    (`CORE_REPO_REFERRERS`), and from the concept's last step also of a pull request outside them, by its row of
    `pull_record_pull`. ADR-3819 names one more table, `person_pull`: a pull request of any repository a person named
    for an act of their own, with the facts of one read. ADR-4518 names two more, `covered_pull` and
    `covered_pull_shown`: the display state of the pull requests of every other repository of an owner whose webhook
    posts to the hub. ADR-1516 section 17 names `pull_life` and `pull_life_repo`, when the pull requests of both kinds
    of repositories were open, and `pull_course` and `pull_course_line`, the counts of them over time. Beside these
    there is no other pull request table, and the other link tables hold no plaintext pull request data."""
    tables = ops.desk.rows(
        HUB_RELATIONS + " AND (c.relname LIKE '%%pull%%' OR c.relname LIKE 'pr\\_%%' OR c.relname LIKE '%%\\_pr')"
        " AND c.relname NOT LIKE 'core\\_%%'"
    )
    # `pr_link` holds only an opaque HMAC tag of a pull request and its task (KOR-33, ADR-072 section 8); its watch
    # state and kept notice (ADR-608) only that tag, an HMAC conflict key and a sealed notice body;
    # `pr_involvement` the same tag with the task, session and role of an operation that touched it (ADR-650);
    # `pr_link_auto_merge` the same tag with the link's auto-merge setting and its extra conditions (ADR-695 section
    # 10); `milestone_pr` names such link rows by their tag (ADR-1049); `pr_fix`, `pr_fix_setting` and `pr_fix_state`
    # hold auto-fix of a conflict only for a pull request of ADR-1137's central state (`pull_id` of `hub.core_pull`,
    # named without a foreign key, migration `20261214082911_pr_auto_fix`, ADR-1088), so of a core repository;
    # `pr_link_outcome_compare` is keyed by a link's opaque tag and epoch (a foreign key to `pr_link`, like
    # `pr_link_watch`) and holds task_id, kind, covered, left_reason, the hub's and the booked outcome with their times,
    # hub_since, kind_since and changed_at - no repository, number, branch, title or URL; `pr_link_outcome_compare_day`
    # holds counts per UTC day and kind, `pr_link_outcome_compare_cycle` the job's name and the start and end of its
    # newest complete cycle (ADR-1316 P8, migration `20261223040233_pr_outcome_compare`); `pr_link_outcome_booking`
    # holds a link's workgroup, epoch and tag (a foreign key to `pr_link`) with the outcome the hub booked and its
    # times, `pr_link_outcome_report_day` counts per UTC day and kind - no repository, number, branch or URL (ADR-1316
    # P8, second slice, migration `20261223171153_pr_outcome_booking`);
    # `pr_link_pull` the repository and number of a tag in the clear (ADR-1316 D-2, `NAMED_PULLS`, ADR-014 amendment)
    allowed = [
        ("milestone_pr",),
        ("pr_fix",),
        ("pr_fix_setting",),
        ("pr_fix_state",),
        ("pr_involvement",),
        ("pr_link",),
        ("pr_link_auto_merge",),
        # figures per workgroup, person and age bound, and per task, worked out from the links (migration
        # `20261229143000_pr_link_state`): counts alone
        ("pr_link_figure",),
        ("pr_link_task_total",),
        # the stored state of each link by its opaque tag; `repo_id` and `number` name only a pull request the hub's
        # own reader keeps (ADR-1137), by which the job finds a closed one that was opened again
        ("pr_link_state",),
        ("pr_link_notice",),
        ("pr_link_outcome_booking",),
        ("pr_link_outcome_compare",),
        ("pr_link_outcome_compare_cycle",),
        ("pr_link_outcome_compare_day",),
        ("pr_link_outcome_report_day",),
        ("pr_link_pull",),
        ("pr_link_watch",),
        # the records of a core pull request and their findings in the clear facts of
        # docs/platform/pull-request-records.md (`pull_record.repo_id` references `hub.core_repo`,
        # `CORE_REPO_REFERRERS`), their texts sealed
        ("pull_finding",),
        ("pull_record",),
        # the comparison of a new head with the head a review record names (ADR-2930, migration
        # `20261226150000_review_carry`): SHAs and codes of a pull request that is listed or a
        # row of the last table below
        ("pull_record_comparison",),
        # the last step of docs/platform/pull-request-records.md (migration `20261223213000_pull_record_pull`): one row
        # per pull request outside the core repositories a task created, pushed to or rebased through the platform, with
        # repository, number, head and task in the clear, of one organization and behind the switch
        # `pull_records_all_repositories`; its records and to-dos name that row instead of a core repository
        ("pull_record_pull",),
        # when a verdict that waits for its head first came (ADR-4405, migration `20261229224200_pull_record_wait`): the
        # operation and its organization, no repository, number or head
        ("pull_record_wait",),
        # the notes of tasks about such a pull request (ADR-2925, `CORE_REPO_REFERRERS`), their texts sealed
        ("pull_note",),
        # who a pull request waits for (`agent_hub.personwaits`, migration `20261227120033_pull_person_wait`): the hub's
        # own row ID of a pull request of the two kinds above and the GitHub login, no state of the pull request
        ("pull_person_wait",),
        # a pull request a person named for an act of their own in a repository the hub does not keep (ADR-3819,
        # migration `20261228191500_person_acts_any_repository`): repository and number in the clear with the facts
        # of one read, each row one person's own and of one organization
        ("person_pull",),
        # the pull requests of every repository of a GitHub owner with an active webhook, beside the core repositories
        # (ADR-4518, migration `20261230120622_covered_pulls`): the state a list shows, in the clear, each of one
        # organization and by its row of `hub.covered_repo`, and what the list shows of it
        ("covered_pull",),
        ("covered_pull_shown",),
        # when each pull request of the counted repositories was open, and the course counted from it (ADR-1516 section
        # 17, migration `20261231104300_pull_course`): repository, number, times and the task's ID, no title or name
        ("pull_course",),
        ("pull_course_line",),
        ("pull_life",),
        ("pull_life_repo",),
    ]
    # the declared deviation of the GitHub mirror (`ADR_2032_MIRROR_DEVIATION`), compared exactly with the rest
    assert sorted(tables) == sorted([*allowed, *((name,) for name in ADR_2032_MIRROR_DEVIATION)])
    # the core repositories' tables of ADR-1137, the settings of `CORE_SETTINGS`, the records of `CORE_RECORDS`, the
    # lists of `CORE_LISTS`, the red branches of `CORE_BRANCHES`, the hub-wide counts of `CORE_COUNTS`, and no other
    # `core_*` table
    core = ops.desk.rows(HUB_RELATIONS + " AND c.relname LIKE 'core\\_%%'")
    every = sorted((*CORE_PULL_TABLES, *CORE_SETTINGS, *CORE_RECORDS, *CORE_LISTS, *CORE_BRANCHES))
    assert sorted(name for (name,) in core) == sorted((*every, *CORE_COUNTS))
    for table, targets in CORE_BRANCHES.items():
        assert ops.desk.rows(
            "SELECT r.relname FROM pg_constraint c JOIN pg_class r ON r.oid = c.confrelid"
            " WHERE c.contype = 'f' AND c.conrelid = %s::regclass ORDER BY r.relname",
            f"hub.{table}",
        ) == [(target,) for target in targets], table
    listed = ops.desk.rows(
        "SELECT r.relname FROM pg_constraint c JOIN pg_class r ON r.oid = c.confrelid"
        " WHERE c.contype = 'f' AND c.conrelid = 'hub.core_list_row'::regclass"
    )
    assert listed == [("core_list",)]
    marked = ops.desk.rows(
        "SELECT r.relname FROM pg_constraint c JOIN pg_class r ON r.oid = c.confrelid"
        " WHERE c.contype = 'f' AND c.conrelid = 'hub.core_skip'::regclass"
    )
    assert marked == [("core_skip_read",)]
    # a record holds exactly its columns and references only another record
    for table, expected in CORE_RECORDS.items():
        columns = ops.desk.rows(
            "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped"
            " ORDER BY attnum",
            f"hub.{table}",
        )
        assert tuple(name for (name,) in columns) == expected, table
        referenced = ops.desk.rows(
            "SELECT n.nspname, r.relname FROM pg_constraint c JOIN pg_class r ON r.oid = c.confrelid"
            " JOIN pg_namespace n ON n.oid = r.relnamespace WHERE c.contype = 'f' AND c.conrelid = %s::regclass",
            f"hub.{table}",
        )
        assert {schema for (schema, _) in referenced} <= {"hub"}, table
        assert {name for (_, name) in referenced} <= set(CORE_RECORDS), table
    # a setting and a count hold exactly their columns and reference nothing: no number, title, head, state or check of
    # a pull request, and no row of `hub.core_repo` or `hub.core_pull`
    for table, expected in {**CORE_SETTINGS, **CORE_COUNTS}.items():
        columns = ops.desk.rows(
            "SELECT attname FROM pg_attribute WHERE attrelid = %s::regclass AND attnum > 0 AND NOT attisdropped"
            " ORDER BY attnum",
            f"hub.{table}",
        )
        assert tuple(name for (name,) in columns) == expected, table
        references = ops.desk.rows(
            "SELECT conname FROM pg_constraint WHERE contype = 'f' AND conrelid = %s::regclass", f"hub.{table}"
        )
        assert references == [], table
    # each keeps state only of a listed core repository and names its organization
    bound = ops.desk.rows(
        "SELECT r.relname FROM pg_constraint c JOIN pg_class r ON r.oid = c.conrelid"
        " WHERE c.contype = 'f' AND c.confrelid = 'hub.core_repo'::regclass"
    )
    # a table may reference it twice (`task_todo_item`: the pull request of origin and the one that did it)
    assert sorted({name for (name,) in bound}) == sorted(
        (set(CORE_PULL_TABLES) - {"core_repo"} - BOUND_BY_PULL - NAMES_PULL)
        | set(CORE_REPO_REFERRERS)
        | set(LINK_PULLS)
        | {"core_list", "core_skip_read"}
        | {table for table, targets in CORE_BRANCHES.items() if "core_repo" in targets}
    )
    by_pull = ops.desk.rows(
        "SELECT r.relname FROM pg_constraint c JOIN pg_class r ON r.oid = c.conrelid"
        " WHERE c.contype = 'f' AND c.confrelid = 'hub.core_pull'::regclass"
    )
    assert {name for (name,) in by_pull} >= BOUND_BY_PULL
    assert not {name for (name,) in by_pull} & NAMES_PULL
    owned = ops.desk.rows(HUB_COLUMNS + " AND c.relname LIKE 'core\\_%%' AND a.attname = 'org_id' AND a.attnotnull")
    # `core_branch_rule` alone may have a row without one, which holds for every organization (ADR-4679)
    assert sorted(name for (name, _) in owned) == [name for name in every if name != "core_branch_rule"]
    referrers_owned = ops.desk.rows(
        HUB_COLUMNS + " AND c.relname = ANY(%s) AND a.attname = 'org_id' AND a.attnotnull", list(CORE_REPO_REFERRERS)
    )
    assert sorted(name for (name, _) in referrers_owned) == sorted(CORE_REPO_REFERRERS)
    watched = ops.desk.rows(HUB_COLUMNS + " AND c.relname IN ('pr_link_watch', 'pr_link_notice', 'pr_link_auto_merge')")
    assert {table for (table, _) in watched} == {"pr_link_watch", "pr_link_notice", "pr_link_auto_merge"}
    assert not any(
        word in name
        for (table, name) in watched
        if name not in LINK_PULLS.get(table, ())
        for word in ("url", "title", "repo", "path", "number")
    )
    named = ops.desk.rows(HUB_COLUMNS + " AND c.relname = ANY(%s)", list(NAMED_PULLS))
    assert {table for (table, _) in named} == set(NAMED_PULLS)
    assert [
        (table, name)
        for (table, name) in named
        for word in ("url", "title", "repo", "path", "number", "head", "branch")
        if word in name and name not in NAMED_PULLS[table]
    ] == []
    assert all(name in {column for (_, column) in named} for names in NAMED_PULLS.values() for name in names)
    operation = ops.desk.rows(HUB_COLUMNS + " AND c.relname = 'operation'")
    assert operation
    assert not any("pull" in name or "url" in name or "title" in name for (_, name) in operation)


def test_params_event_must_be_of_kind_operation_params(ops: Ops) -> None:
    task, session = ops.session()
    body = ops.request(session)
    body["params_event"] = ops.scene.wg_event(
        ops.device, "operation.result", task=task, session=session, ref=body["operation_id"]
    )
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/params_event/header/kind"]}}
    assert ops.desk.rows("SELECT count(*) FROM hub.event WHERE kind LIKE 'operation.%%'") == [(0,)]


def test_requested_at_at_most_120_seconds_ahead(ops: Ops) -> None:
    _task, session = ops.session()
    body = ops.request(session)
    body["requested_at"] = format_time(ops.hub.clock() + timedelta(seconds=121))
    response = ops.register(body)
    assert response.json() == {"error": "request_invalid", "detail": {"pointers": ["/requested_at"]}}
    body["requested_at"] = format_time(ops.hub.clock() + timedelta(seconds=120))
    assert ops.register(body).json() == {"state": "accepted"}


# --- concurrency ------------------------------------------------------------------------------------------------------


def _parallel(
    ops: Ops, first: dict[str, Any], second: dict[str, Any], *, limits: SubagentLimits = DEFAULT_SUBAGENT_LIMITS
) -> list[dict[str, Any]]:
    """Register `first` in an open transaction, start `second` in another thread (it must wait for the first one's
    locks), then commit the first; both answers."""
    device, now, root = UUID(ops.device.id), ops.hub.clock(), ops.hub.config.platform_root_key
    answers: dict[str, dict[str, Any]] = {}

    def register(connection: Any, body: dict[str, Any]) -> dict[str, Any]:
        request = register_module.RegistrationRequest.model_validate(body)
        return register_module.register(
            connection, device, request, now=now, root_key=root, subagent_limits=limits
        ).body

    def run(name: str, body: dict[str, Any]) -> None:
        with ops.hub.pool.connection() as connection, connection.transaction():
            answers[name] = register(connection, body)

    with ops.hub.pool.connection() as connection:
        with connection.transaction():
            answers["first"] = register(connection, first)
            thread = threading.Thread(target=run, args=("second", second))
            thread.start()
            until_waiting(ops.hub.pool, what="the second registration")  # not a fixed sleep (`lock_waits`)
            assert thread.is_alive()
        thread.join(30)
    return [answers["first"], answers["second"]]


def test_parallel_registrations_of_one_tag_accept_exactly_one(ops: Ops) -> None:
    _task, session = ops.session()
    first, second = ops.request(session, dedupe="race"), ops.request(session, dedupe="race")
    assert _parallel(ops, first, second) == [
        {"state": "accepted"},
        {"state": "duplicate", "duplicate_of": first["operation_id"], "original": {"state": "accepted"}},
    ]


def test_parallel_subagent_requests_take_the_last_place_once(ops: Ops) -> None:
    task, session = ops.session()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s::uuid, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', now()"
        " FROM hub.session WHERE id = %s UNION ALL SELECT %s::uuid, task_id, org_id, wg_id, owner_id, device_id, id, 1,"
        " 'working', now() FROM hub.session WHERE id = %s",
        new_id(),
        session,
        new_id(),
        session,
    )
    requests = ops.request(session, "subagent.request"), ops.request(session, "subagent.request")
    # the hub's settings (ADR-088 section 2): 3 children per task
    answers = _parallel(ops, *requests, limits=SubagentLimits(max_depth=2, max_total=3))
    assert answers[0]["state"] == "accepted"
    assert answers[1] == {"state": "denied", "error_code": "limit_exceeded"}
    assert ops.desk.rows("SELECT count(*) FROM hub.session WHERE task_id = %s AND depth = 1", task) == [(3,)]
