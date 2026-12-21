"""U-HUB-movedtarget: the moved-target check on the hub (ADR-497; ADR-1316 P9, decision D-5;
`agent_hub.movedtarget`, `agent_hub.notices.moved_target`), against a real PostgreSQL.

The guest of a main session reports a turn end whose final text matched the hub's rule (`session.target_moved`); the
hub decides it from its own state - the session, its operations and the task's pull requests in the hub's pull request
state - and answers through its notices, only to a runner of version 8 or later. Red on the old state: the hub knew
nothing of such a turn end, and the runner read the text and GitHub itself.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.autofix.delivery import prompt_id
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.device import runner_version
from agent_hub.movedtarget import device_state, jobs, rule, store, texts
from agent_hub.notices import moved_target
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

HEAD = "c" * 40
NUMBER = 41
REPO = "invented-org/invented-core"
SEQ = [0]


def _now(ops: Ops) -> datetime:
    now: datetime = ops.hub.app.state.hub.clock()
    return now


def _runner(ops: Ops, version: int = moved_target.MOVED_TARGET_RUNNER) -> None:
    ops.desk.execute("UPDATE hub.device SET runner_version = %s WHERE id = %s", version, ops.device.id)


def _session(ops: Ops, session: str, state: str, at: datetime, reason: str | None = None) -> None:
    """The session moves to `state` at `at` with a transition of that time and reason."""
    ops.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)
    ops.desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at) SELECT %s,"
        " COALESCE(max(seq), 0) + 1, %s, %s, %s, %s FROM hub.session_transition WHERE session_id = %s",
        session,
        state,
        reason,
        at,
        at,
        session,
    )


def _pull(
    ops: Ops,
    task: str,
    *,
    draft: bool = True,
    state: str = "open",
    mergeable: str | None = "clean",
    current: bool = True,
    role: str | None = "created",
) -> None:
    """A pull request of a core repository linked to the task (ADR-1137), with its merge state; the first one of a
    test in `REPO`, every further one in a repository of its own."""
    repo = str(uuid7())
    known = ops.desk.rows("SELECT count(*) FROM hub.core_repo WHERE org_id = %s", ops.desk.org)[0][0]
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        repo,
        ops.desk.org,
        REPO if known == 0 else f"{REPO}-{known}",
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by, mergeable,"
        " mergeable_current) VALUES (%s, %s, %s, %s, 'Invented change', 'dev-one', %s, %s, 'develop', 'feature', %s,"
        " now(), now(), 'draft', true, false, false, now(), 'reconcile', %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        draft,
        state,
        HEAD,
        mergeable,
        current,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, role, source, operation_id, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now())",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        task,
        role,
        "title" if role is None else "operation",
        None if role is None else str(uuid7()),
    )


def _operation(ops: Ops, place: tuple[str, str], op_type: str, state: str, at: datetime) -> None:
    """An operation of the session `place` (task, session) in `state`, created at `at`."""
    task, session = place
    ops.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        str(uuid7()),
        ops.desk.org,
        ops.desk.wg,
        task,
        session,
        ops.device.id,
        ops.desk.scene.writer.id,
        op_type,
        state,
        at,
    )


def _turn(ops: Ops, session: str, at: datetime, reason: str | None = None) -> None:
    """A turn of the session: a prompt (of a person without `reason`) at `at`, its end a minute later."""
    _session(ops, session, "working", at, reason)
    _session(ops, session, "idle", at + timedelta(minutes=1))


def _report(ops: Ops, session: str, at: datetime, version: int = rule.VERSION) -> list[tuple[int, str, str | None]]:
    """The runner's outbox audit of the guest's match (`agent_runner.sessions.journal.target_moved`)."""
    SEQ[0] = ops.outbox.position() + 1
    detail = {"rule": version, "at": format_time(at)}
    item = ops.outbox.audit(SEQ[0], "session.target_moved", detail, session_id=session)
    found: list[tuple[int, str, str | None]] = ops.outbox.statuses(item)
    return found


def _decide(ops: Ops, now: datetime) -> dict[str, int]:
    return jobs.decide_pass(SimpleNamespace(pool=ops.hub.pool, clock=lambda: now))


def _events(ops: Ops, session: str) -> list[tuple[Any, ...]]:
    found = ops.desk.rows(
        "SELECT event, reason, answers FROM hub.moved_target_event WHERE session_id = %s ORDER BY at, id", session
    )
    return cast(list[tuple[Any, ...]], found)


def _notices(ops: Ops) -> list[dict[str, Any]]:
    answer = ops.fleet.client(ops.device).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()["notices"] if item["kind"] == moved_target.KIND]


def _post(ops: Ops, key: str, session: str, outcome: str = "delivered") -> Any:
    body = {"kind": moved_target.KIND, "outcome": outcome, "session_id": session, "covers": [key]}
    return ops.fleet.client(ops.device).post(f"/v1/device/notices/{key}", json=body)


def _case(ops: Ops, *, pull: bool = True, **pull_facts: Any) -> tuple[str, str, datetime]:
    """A task with an idle main session whose turn just ended with a matched final text, reported: task, session and
    the time of the turn's end."""
    now = _now(ops)
    task, session = ops.session()
    if pull:
        _pull(ops, task, **pull_facts)
    _turn(ops, session, now - timedelta(minutes=2))
    ended = now - timedelta(minutes=1)
    assert _report(ops, session, ended) == [(SEQ[0], "ok", None)]
    return task, session, ended


def test_a_matched_turn_end_with_an_open_draft_is_answered_once_through_the_notices(
    ops: Ops, published: MemoryPublisher
) -> None:
    _runner(ops)
    _task, session, _ended = _case(ops)
    assert _events(ops, session) == [("found", None, None)]
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert _events(ops, session) == [("found", None, None), ("ordered", None, 1)]
    assert str(ops.device.id) in [str(item.audience.id) for item in published.items() if item.frame == NOTICE_HINT]
    [notice] = _notices(ops)
    case = UUID(notice["id"])
    assert notice == {
        "id": str(case),
        "kind": "moved_target",
        "session_id": session,
        "prompt_id": str(prompt_id(case, UUID(session))),
        "text": texts.text([{"repo": REPO, "number": NUMBER}]),
        "line": moved_target.LINE,
        "covers": [str(case)],
    }
    assert f"{REPO}#{NUMBER}" in notice["text"]
    assert "is never a reason to wait" in notice["text"]
    assert _decide(ops, _now(ops)) == {}  # decided once
    held = _post(ops, notice["id"], session, "held")
    assert (held.status_code, held.json()) == (200, {"state": "open"})
    assert _post(ops, notice["id"], str(uuid7())).status_code == 404
    taken = _post(ops, notice["id"], session)
    assert (taken.status_code, taken.json()) == (200, {"state": "delivered"}), taken.text
    assert _post(ops, notice["id"], session).json() == {"state": "delivered"}
    assert _notices(ops) == []
    assert [row[0] for row in _events(ops, session)] == ["found", "ordered", "delivered"]
    # the device's report, the hub's decision and the delivery are in the session's audit; never the text
    assert [row[3] for row in audit_rows(ops.desk, "session.target_moved")][-1] == {
        "rule": rule.VERSION,
        "at": format_time(_ended),
    }
    assert [row[3] for row in audit_rows(ops.desk, store.AUDIT)][-2:] == [
        {"case_id": str(case), "step": "ordered", "reason": None, "answers": 1},
        {"case_id": str(case), "step": "delivered", "reason": None, "answers": None},
    ]


def _reported(ops: Ops, case: UUID, session: UUID, outcome: str) -> tuple[dict[str, Any], Any]:
    """The answer of the outcome in a transaction of its own, and that transaction's ID when it got one."""
    device = UUID(str(ops.device.id))
    with ops.hub.pool.connection() as connection, connection.transaction():
        answer = moved_target.outcome(connection, device, case, outcome, session=session, covers=[case], now=_now(ops))
        [(xid,)] = connection.execute("SELECT pg_catalog.pg_current_xact_id_if_assigned()").fetchall()
    return answer, xid


def test_an_outcome_that_changes_nothing_writes_nothing(ops: Ops) -> None:
    """ADR-1191: `held`, `refused` and a repeated `delivered` are answered from reads, so their transaction gets no
    transaction ID and its commit waits for no flush of the write-ahead log; only the first `delivered` writes."""
    _runner(ops)
    _task, session, _ended = _case(ops)
    _decide(ops, _now(ops))
    [notice] = _notices(ops)
    case = UUID(notice["id"])
    assert _reported(ops, case, UUID(session), "held") == ({"state": "open"}, None)
    assert _reported(ops, case, UUID(session), "refused") == ({"state": "open"}, None)
    answer, xid = _reported(ops, case, UUID(session), "delivered")
    assert (answer, xid is not None) == ({"state": "delivered"}, True)
    assert _reported(ops, case, UUID(session), "delivered") == ({"state": "delivered"}, None)


def test_an_older_runner_is_listed_no_answer(ops: Ops) -> None:
    """ADR-1932: an older runner still checks its own sessions; the hub's answer goes only to version 8 or later, and
    the minimum runner version does not rise for it."""
    _runner(ops, moved_target.MOVED_TARGET_RUNNER - 1)
    _case(ops)
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert _notices(ops) == []
    _runner(ops)
    assert len(_notices(ops)) == 1
    assert runner_version.RAISES[moved_target.MOVED_TARGET_RUNNER].kind == runner_version.RULE
    assert runner_version.MINIMUM < moved_target.MOVED_TARGET_RUNNER


@pytest.mark.parametrize(
    ("facts", "reason"),
    [
        ({"pull": False}, "no_pull_state"),
        ({"state": "merged"}, "nothing_open"),
        ({"mergeable": "conflict"}, "conflict"),
        ({"draft": False}, "ready"),
        ({"role": "read"}, "no_pull_state"),  # a pull request the task only read is not its own work
    ],
)
def test_what_the_hubs_pull_request_state_says_decides_the_case(ops: Ops, facts: dict[str, Any], reason: str) -> None:
    _runner(ops)
    _task, session, _ended = _case(ops, **facts)
    assert _decide(ops, _now(ops)) == {reason: 1}
    assert _events(ops, session)[-1] == ("final", reason, None)
    assert _notices(ops) == []


def test_a_title_link_is_the_tasks_own_pull_request(ops: Ops) -> None:
    _runner(ops)
    _case(ops, role=None)
    assert _decide(ops, _now(ops)) == {"ordered": 1}


def test_a_merge_state_that_is_not_current_waits_then_expires(ops: Ops) -> None:
    _runner(ops)
    _task, session, _ended = _case(ops, current=False)
    now = _now(ops)
    assert _decide(ops, now) == {store.UNKNOWN: 1}
    assert _events(ops, session) == [("found", None, None)]
    assert _decide(ops, now + store.DECIDE_WINDOW + timedelta(seconds=1)) == {"expired": 1}


@pytest.mark.parametrize(
    ("op_type", "op_state", "since_turn"),
    [
        ("human.question", "succeeded", False),
        ("person.request", "executing", False),
        ("task.complete", "succeeded", True),
        ("review.verdict", "succeeded", True),
        ("test.run", "executing", False),
    ],
)
def test_a_legitimate_end_is_left_alone(ops: Ops, op_type: str, op_state: str, since_turn: bool) -> None:
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=2))
    _operation(ops, (task, session), op_type, op_state, now - timedelta(seconds=90))
    _report(ops, session, now - timedelta(minutes=1))
    assert _decide(ops, now) == {"legitimate": 1}


def test_operations_that_did_nothing_and_older_ones_count_for_nothing(ops: Ops) -> None:
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _operation(ops, (task, session), "task.complete", "succeeded", now - timedelta(minutes=10))  # before the turn
    _turn(ops, session, now - timedelta(minutes=2))
    _operation(ops, (task, session), "human.question", "rejected", now - timedelta(seconds=90))
    _operation(ops, (task, session), "test.run", "succeeded", now - timedelta(seconds=90))
    _report(ops, session, now - timedelta(minutes=1))
    assert _decide(ops, now) == {"ordered": 1}


def test_a_subagent_at_work_is_legitimate(ops: Ops) -> None:
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'working', %s)",
        str(uuid7()),
        task,
        ops.desk.org,
        ops.desk.wg,
        ops.desk.scene.writer.id,
        ops.device.id,
        session,
        now,
    )
    _turn(ops, session, now - timedelta(minutes=2))
    _report(ops, session, now - timedelta(minutes=1))
    assert _decide(ops, now) == {"legitimate": 1}


def test_a_session_that_went_on_or_ended_is_not_answered(ops: Ops) -> None:
    _runner(ops)
    _task, session, _ended = _case(ops)
    _session(ops, session, "working", _now(ops))
    assert _decide(ops, _now(ops)) == {"newer_turn": 1}
    _task, other, _ended = _case(ops)
    ops.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = %s"
        " WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)",
        _now(ops),
        other,
    )
    assert _decide(ops, _now(ops)) == {"task_closed": 1}


def test_an_answer_is_not_listed_once_a_new_turn_began(ops: Ops) -> None:
    _runner(ops)
    _task, session, _ended = _case(ops)
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    _turn(ops, session, _now(ops) + timedelta(seconds=5))  # a person's prompt came first and its turn ended
    assert _notices(ops) == []


def test_the_answers_stop_after_two_in_a_row(ops: Ops) -> None:
    """The bound of the runner before P9b: a session that ends its turns for the same reason again after the
    platform's answers is answered twice, then left to the people who see the cases in its audit."""
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=10))
    ended = now - timedelta(minutes=9)
    for round_ in range(3):
        _report(ops, session, ended)
        decided = _decide(ops, now + timedelta(minutes=5 * round_))
        if round_ < store.MAX_ANSWERS:
            assert decided == {"ordered": 1}
            [notice] = _notices(ops)
            assert _post(ops, notice["id"], session).json() == {"state": "delivered"}
            # the answer starts the session's next turn, which ends for the same reason
            began = now + timedelta(minutes=5 * round_ + 1)
            _turn(ops, session, began, "platform_prompt")
            ended = began + timedelta(minutes=1)
        else:
            assert decided == {"exhausted": 1}
    assert [row for row in _events(ops, session) if row[0] in ("ordered", "final")] == [
        ("ordered", None, 1),
        ("ordered", None, 2),
        ("final", "exhausted", 3),
    ]


def test_a_person_s_prompt_resets_the_count(ops: Ops) -> None:
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=10))
    _report(ops, session, now - timedelta(minutes=9))
    assert _decide(ops, now) == {"ordered": 1}
    [notice] = _notices(ops)
    _post(ops, notice["id"], session)
    _turn(ops, session, now + timedelta(minutes=1))  # a person's prompt, not the answer, began this turn
    _report(ops, session, now + timedelta(minutes=2))
    assert _decide(ops, now + timedelta(minutes=5)) == {"ordered": 1}
    assert [row[2] for row in _events(ops, session) if row[0] == "ordered"] == [1, 1]


def test_a_subagent_s_report_is_refused(ops: Ops) -> None:
    now = _now(ops)
    task, session = ops.session()
    child = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'idle', %s)",
        child,
        task,
        ops.desk.org,
        ops.desk.wg,
        ops.desk.scene.writer.id,
        ops.device.id,
        session,
        now,
    )
    assert _report(ops, child, now) == [(SEQ[0], "rejected", "request_invalid")]
    assert _events(ops, child) == []


def test_the_rule_and_its_version_for_the_device(ops: Ops) -> None:
    answer = ops.fleet.client(ops.device).get("/v1/device/moved-target-rule")
    assert answer.status_code == 200, answer.text
    assert answer.json() == rule.RULE
    state = ops.fleet.client(ops.device).get("/v1/device/state")
    assert state.status_code == 200, state.text
    assert state.json()[device_state.FIELD] == rule.VERSION
