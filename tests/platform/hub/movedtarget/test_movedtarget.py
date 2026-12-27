"""U-HUB-movedtarget: the moved-target check on the hub (ADR-497; ADR-1316 P9, decision D-5;
`agent_hub.movedtarget`, `agent_hub.notices.moved_target`), against a real PostgreSQL.

The guest of a main session reports a turn end whose final text matched the hub's rule (`session.target_moved`); the
hub decides it from its own state - the session, its operations and the task's pull requests in the hub's pull request
state - and answers through its notices, only to a runner of `MOVED_TARGET_RUNNER` (20) or later. Red on the old
state: the hub knew nothing of such a turn end, and the runner read the text and GitHub itself.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.autofix.delivery import prompt_id
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.device import runner_version
from agent_hub.errors import HubError, busy
from agent_hub.movedtarget import device_state, jobs, rule, store, texts
from agent_hub.notices import moved_target
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.stream.publish import MemoryPublisher
from agent_runner.github import events
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows


@pytest.fixture(autouse=True)
def _first_pass() -> None:
    """Every test starts the job at the first case (the cursor is the process's own)."""
    jobs._after[0] = store.FIRST


HEAD = "c" * 40
NUMBER = 41
RAISE_FILE = Path(__file__).resolve().parents[4] / "src" / "agent_hub" / runner_version.RAISES_DIR / "PR-1970.json"
"""The raise file of this change (ADR-1299, amendment of 2026-12-22), which gives `MOVED_TARGET_RUNNER`."""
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
    """ADR-1932: an older runner still checks its own sessions; the hub's answer goes only to `MOVED_TARGET_RUNNER`
    (20) or later, the version of the raise file `PR-1970.json`, and the minimum runner version does not rise for it."""
    _runner(ops, moved_target.MOVED_TARGET_RUNNER - 1)
    _case(ops)
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert _notices(ops) == []
    _runner(ops)
    assert len(_notices(ops)) == 1
    assert "PR-1970.json" in runner_version.raise_files()
    assert runner_version.read_raise(RAISE_FILE).kind == runner_version.RULE
    assert runner_version.FROZEN_VERSION < moved_target.MOVED_TARGET_RUNNER <= runner_version.RELEASE_VERSION
    assert moved_target.MOVED_TARGET_RUNNER not in runner_version.RAISES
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


def _mode(ops: Ops, task: str, mode: str, state: str = "on") -> None:
    """A working mode of the task in `state` (`hub.task_mode`)."""
    ops.desk.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at)"
        " VALUES (%s, %s, 1, %s, %s, 'web', now())",
        task,
        mode,
        state,
        ops.desk.scene.writer.id,
    )


@pytest.mark.parametrize(
    ("modes", "outcome"),
    [
        ([("coordinator", "on")], store.UNANSWERED),
        ([("coordinator", "off")], "ordered"),
        ([("auto_merge", "on")], "ordered"),
        ([("auto_merge", "on"), ("coordinator", "on")], store.UNANSWERED),
    ],
    ids=["coordinator-on", "coordinator-off", "other-mode", "both"],
)
def test_a_mode_that_answers_no_turn_end_leaves_the_case_counted_but_unanswered(
    ops: Ops, modes: list[tuple[str, str]], outcome: str
) -> None:
    """ADR-1417 addendum of 2026-12-21, carried out by the runner's check before P9b (`UNANSWERED` of #1948): where the
    hub's turn rules of a mode on for the task say `answer_turn_end` false (the coordinator mode), a case to answer is
    counted and audited, but the session gets no answer - the mode's next job continues it."""
    assert store.UNANSWERED_MODES == ("coordinator",)
    _runner(ops)
    task, session, _ended = _case(ops)
    for mode, state in modes:
        _mode(ops, task, mode, state)
    assert _decide(ops, _now(ops)) == {outcome: 1}
    if outcome == store.UNANSWERED:
        assert _events(ops, session)[-1] == ("final", store.UNANSWERED, None)
        assert _notices(ops) == []
        assert [row[3] for row in audit_rows(ops.desk, store.AUDIT)][-1]["reason"] == store.UNANSWERED
    else:
        assert len(_notices(ops)) == 1


@pytest.mark.parametrize(
    ("handed", "outcome"),
    [
        ({"repo": REPO, "number": NUMBER}, "ordered"),
        ({"repo": REPO, "number": NUMBER + 1}, store.UNANSWERED),
    ],
    ids=["own-pull-handed-back", "another-pull-handed-back"],
)
def test_a_coordinator_task_that_handed_its_pull_request_back_is_answered(
    ops: Ops, handed: dict[str, Any], outcome: str
) -> None:
    """ADR-1417 addendum "The hand-back" (#2144): a coordinator task that keeps a hand-back while the machine drives no
    open pull request of it gets the turn rules of a task without the mode (`coordinator.store.normal_turns`), so its
    case is answered; while the machine still drives its own pull request (another one was handed back) the mode's next
    job continues the session and the case stays unanswered."""
    _runner(ops)
    task, session, _ended = _case(ops)
    _mode(ops, task, "coordinator")
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s AND mode = 'coordinator'",
        Jsonb({"others": {"link:1:" + "h" * 43: handed}}),
        task,
    )
    assert _decide(ops, _now(ops)) == {outcome: 1}
    assert _events(ops, session)[-1][0] == ("ordered" if outcome == "ordered" else "final")
    assert len(_notices(ops)) == (1 if outcome == "ordered" else 0)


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


@pytest.mark.parametrize(("op_type", "op_state"), [("human.question", "succeeded"), ("person.request", "executing")])
def test_a_question_or_an_open_step_is_no_legitimate_end(ops: Ops, op_type: str, op_state: str) -> None:
    """ADR-2911 as amended by #3282: a session waits for no person."""
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=2))
    _operation(ops, (task, session), op_type, op_state, now - timedelta(seconds=90))
    _report(ops, session, now - timedelta(minutes=1))
    assert _decide(ops, now) == {"ordered": 1}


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


def _answered(ops: Ops, session: str, began: datetime) -> datetime:
    """The listed answer reaches the session in the real order: the session takes the prompt and its turn begins
    (`working` with the reason `platform_prompt` at `began`, the guest's clock), the device then reports `delivered`
    (the hub's clock, which may be anything), and the turn ends a minute later; the turn's end."""
    [notice] = _notices(ops)
    _session(ops, session, "working", began, "platform_prompt")
    # the report reaches the hub after the turn began: the hub's delivery time is later than the guest's turn start
    ops.hub.clock.advance(max(0.0, (began - _now(ops)).total_seconds()) + 5)
    assert _post(ops, notice["id"], session).json() == {"state": "delivered"}
    _session(ops, session, "idle", began + timedelta(minutes=1))
    return began + timedelta(minutes=1)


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
            ended = _answered(ops, session, now + timedelta(minutes=5 * round_ + 1))
        else:
            assert decided == {"exhausted": 1}
    assert [row for row in _events(ops, session) if row[0] in ("ordered", "final")] == [
        ("ordered", None, 1),
        ("ordered", None, 2),
        ("final", "exhausted", 3),
    ]


def test_a_delivery_reported_after_the_session_took_the_answer_keeps_the_bound(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1970 at 9319bb4: the first `delivered` of an answer is refused with `503` (the audit lock held),
    the session takes the prompt and works, so the hub lists the answer no more; the device reports the delivery again
    with its next fetch (`agent_runner.notices.delivery.REPORT_UNLISTED`) and the hub takes it whatever the session
    does now (`_ONE`). So the next case is the second answer in a row and the one after it is past the bound - not a
    third answer in a row - and the audit names the delivery."""
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=10))
    _report(ops, session, now - timedelta(minutes=9))
    assert _decide(ops, now) == {"ordered": 1}
    [notice] = _notices(ops)
    real_audit = store.audit

    def held(*_args: Any, **_kwargs: Any) -> None:
        raise psycopg.errors.LockNotAvailable("held")

    monkeypatch.setattr(store, "audit", held)
    lost = _post(ops, notice["id"], session)
    assert lost.status_code == 503, lost.text
    monkeypatch.setattr(store, "audit", real_audit)
    began = now + timedelta(minutes=1)
    _session(ops, session, "working", began, "platform_prompt")  # the session took the answer
    assert _notices(ops) == []  # no longer listed while it works
    ops.hub.clock.advance(65)
    taken = _post(ops, notice["id"], session)  # the device's repeated report, after the listing
    assert (taken.status_code, taken.json()) == (200, {"state": "delivered"}), taken.text
    _session(ops, session, "idle", began + timedelta(minutes=1))
    ended = began + timedelta(minutes=1)
    _report(ops, session, ended)
    assert _decide(ops, now + timedelta(minutes=5)) == {"ordered": 1}
    ended = _answered(ops, session, now + timedelta(minutes=6))
    _report(ops, session, ended)
    assert _decide(ops, now + timedelta(minutes=10)) == {"exhausted": 1}
    assert [row for row in _events(ops, session) if row[0] in ("ordered", "final", "delivered")] == [
        ("ordered", None, 1),
        ("delivered", None, None),
        ("ordered", None, 2),
        ("delivered", None, None),
        ("final", "exhausted", 3),
    ]
    steps = [row[3]["step"] for row in audit_rows(ops.desk, store.AUDIT)]
    assert steps.count("delivered") == 2


def _past_the_bound(ops: Ops) -> tuple[str, datetime, datetime]:
    """A session answered twice and then past the bound (`exhausted`, 3): the session, the exhausted case's turn end
    and the hub's time of its decision."""
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=10))
    ended = now - timedelta(minutes=9)
    for round_ in range(3):
        _report(ops, session, ended)
        _decide(ops, now + timedelta(minutes=5 * round_))
        if round_ < store.MAX_ANSWERS:
            ended = _answered(ops, session, now + timedelta(minutes=5 * round_ + 1))
    return session, ended, now + timedelta(minutes=10)


def test_past_the_bound_a_platform_prompts_case_stays_past_it_with_the_next_count(ops: Ops) -> None:
    """Review 1 of #1970 at 1353685: after `exhausted` nothing is answered, and the next case of a platform prompt's
    turn right after it is `exhausted` with the next count - the row does not start over (the runner counted on until
    a turn end that was no such case)."""
    session, ended, decided_at = _past_the_bound(ops)
    for count in (4, 5):
        began = ended + timedelta(minutes=1)
        _turn(ops, session, began, "platform_prompt")  # another prompt of the platform, ending for the same reason
        ended = began + timedelta(minutes=1)
        _report(ops, session, ended)
        decided_at += timedelta(minutes=5)
        assert _decide(ops, decided_at) == {"exhausted": 1}
        assert [row for row in _events(ops, session) if row[0] in ("ordered", "final")][-1] == (
            "final",
            "exhausted",
            count,
        )
    assert _notices(ops) == []


@pytest.mark.parametrize("platform_after", [False, True], ids=["persons-turn", "persons-turn-then-platform"])
def test_past_the_bound_a_persons_prompt_starts_the_count_over(ops: Ops, platform_after: bool) -> None:
    session, ended, decided_at = _past_the_bound(ops)
    _turn(ops, session, ended + timedelta(minutes=1))  # a person's prompt
    ended += timedelta(minutes=2)
    if platform_after:  # and a platform prompt's turn right after it
        _turn(ops, session, ended + timedelta(minutes=1), "platform_prompt")
        ended += timedelta(minutes=2)
    _report(ops, session, ended)
    assert _decide(ops, decided_at + timedelta(minutes=5)) == {"ordered": 1}
    assert [row for row in _events(ops, session) if row[0] in ("ordered", "final")][-1] == ("ordered", None, 1)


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
    # the row starts anew from here: the next answered turn that ends for the same reason is the second in a row
    _report(ops, session, _answered(ops, session, now + timedelta(minutes=6)))
    assert _decide(ops, now + timedelta(minutes=10)) == {"ordered": 1}
    assert [row[2] for row in _events(ops, session) if row[0] == "ordered"] == [1, 1, 2]


def test_a_persons_prompt_between_two_cases_resets_the_count(ops: Ops) -> None:
    """The answer was delivered and the case's turn is a platform prompt's, but the answered turn ended without a case
    and a person's prompt began a turn between the two cases: the row starts anew."""
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=10))
    _report(ops, session, now - timedelta(minutes=9))
    assert _decide(ops, now) == {"ordered": 1}
    _answered(ops, session, now + timedelta(minutes=1))  # that turn ends without a case
    _turn(ops, session, now + timedelta(minutes=3))  # a person's turn
    _turn(ops, session, now + timedelta(minutes=5), "platform_prompt")  # another platform prompt's turn
    _report(ops, session, now + timedelta(minutes=6))
    assert _decide(ops, now + timedelta(minutes=10)) == {"ordered": 1}
    assert [row[2] for row in _events(ops, session) if row[0] == "ordered"] == [1, 1]


@pytest.mark.parametrize("between", [None, "typed_prompt"], ids=["no-turn-between", "typed-turn-between"])
def test_a_turn_end_without_a_case_resets_the_count(ops: Ops, between: str | None) -> None:
    """Review 1 of #1970 at 1221e83: answered and delivered, the answered turn ends without a case, a later platform
    prompt's turn ends for the same reason - the row starts anew (the runner's rule: reset by a turn end that is not
    such a case). Text typed into the pane between them resets it as well."""
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=10))
    _report(ops, session, now - timedelta(minutes=9))
    assert _decide(ops, now) == {"ordered": 1}
    _answered(ops, session, now + timedelta(minutes=1))  # the answered turn ends without a case
    if between is not None:
        _turn(ops, session, now + timedelta(minutes=3), between)
    _turn(ops, session, now + timedelta(minutes=5), "platform_prompt")  # a later platform prompt's turn
    _report(ops, session, now + timedelta(minutes=6))
    assert _decide(ops, now + timedelta(minutes=10)) == {"ordered": 1}
    assert [row[2] for row in _events(ops, session) if row[0] == "ordered"] == [1, 1]


@pytest.mark.parametrize("ending", ["report", "window"])
def test_a_next_case_before_the_repeated_delivery_waits_and_gives_no_third_answer(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """Review 1 of #1970 at 3f2e2d7: the first `delivered` is lost (`503`), the session takes the prompt and its turn
    ends with the next case, which the job (every 30 s) decides before the device's repeated report (with its next
    fetch, every 120 s). The case is not ordered as a first answer; it waits (`PENDING_DELIVERY`) until the report
    arrives (`report`) or `DELIVERY_HOLD_MAX` after the answer's order runs out (`window`, the answer then counts as
    delivered - also what a lost report of a restarted daemon gives). Either way it is the second answer in a row and
    the case after it is past the bound: no third answer in a row."""
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=10))
    _report(ops, session, now - timedelta(minutes=9))
    assert _decide(ops, now) == {"ordered": 1}
    [notice] = _notices(ops)
    real_audit = store.audit

    def held(*_args: Any, **_kwargs: Any) -> None:
        raise psycopg.errors.LockNotAvailable("held")

    monkeypatch.setattr(store, "audit", held)
    assert _post(ops, notice["id"], session).status_code == 503
    monkeypatch.setattr(store, "audit", real_audit)
    _turn(ops, session, now + timedelta(minutes=1), "platform_prompt")  # the session took the answer, its turn ended
    _report(ops, session, now + timedelta(minutes=2))
    assert _decide(ops, now + timedelta(minutes=2)) == {store.PENDING_DELIVERY: 1}
    assert _decide(ops, now + timedelta(minutes=3)) == {store.PENDING_DELIVERY: 1}  # still within the hold
    assert [row[2] for row in _events(ops, session) if row[0] == "ordered"] == [1]
    if ending == "report":
        ops.hub.clock.advance(200)
        assert _post(ops, notice["id"], session).json() == {"state": "delivered"}  # the device's repeated report
        decided_at = now + timedelta(minutes=4)
    else:
        decided_at = now + store.DELIVERY_HOLD_MAX + timedelta(seconds=1)
    assert _decide(ops, decided_at) == {"ordered": 1}
    assert [row[2] for row in _events(ops, session) if row[0] == "ordered"] == [1, 2]
    ended = _answered(ops, session, decided_at + timedelta(minutes=1))
    _report(ops, session, ended)
    assert _decide(ops, decided_at + timedelta(minutes=5)) == {"exhausted": 1}
    assert _events(ops, session)[-1] == ("final", "exhausted", 3)
    delivered = [row[0] for row in _events(ops, session)].count("delivered")
    assert delivered == (2 if ending == "report" else 1)


def test_the_hold_outlasts_two_fetches_of_the_device_and_a_margin() -> None:
    """`DELIVERY_HOLD_MAX` waits for the device's repeated `delivered`, which comes with its next fetch of the notices
    (`agent_runner.notices.delivery.run`, every `events.TICK_S`): at least two such ticks and a minute's margin, so
    one missed fetch still reports within the hold."""
    assert timedelta(seconds=2 * events.TICK_S + 60) <= store.DELIVERY_HOLD_MAX


def test_a_previous_answer_another_turn_follows_counts_for_nothing_without_the_hold(ops: Ops) -> None:
    """An undelivered answer followed by a turn of a person (not the platform's prompt) starts the row anew at once:
    the hold is only for the platform prompt's turn that may be the answer's."""
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=10))
    _report(ops, session, now - timedelta(minutes=9))
    assert _decide(ops, now) == {"ordered": 1}
    _turn(ops, session, now + timedelta(minutes=1))  # a person's prompt came first
    _report(ops, session, now + timedelta(minutes=2))
    assert _decide(ops, now + timedelta(minutes=2)) == {"ordered": 1}
    assert [row[2] for row in _events(ops, session) if row[0] == "ordered"] == [1, 1]


@pytest.mark.parametrize("page", [store.SCAN_PAGE_LIMIT, 1], ids=["one-page", "page-by-page"])
def test_cases_that_wait_for_the_pull_request_state_never_hold_up_newer_ones(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, page: int
) -> None:
    """More cases wait for a merge state that is not current than one pass takes: the pass goes on after its last case,
    so the newer case is answered in the second pass, not never. The same with pages of one case
    (`store.SCAN_PAGE_LIMIT`, Review 1 of #1970 at d1cbab4): a pass reads page after page, past the decided cases,
    until it has its cases or reaches the end."""
    _runner(ops)
    monkeypatch.setattr(jobs, "DECIDE_LIMIT", 2)
    monkeypatch.setattr(store, "SCAN_PAGE_LIMIT", page)
    for _ in range(3):
        _case(ops, current=False)
    _case(ops)
    now = _now(ops) + timedelta(minutes=1)
    assert _decide(ops, now) == {store.UNKNOWN: 2}
    assert _decide(ops, now) == {store.UNKNOWN: 1, "ordered": 1}
    assert _decide(ops, now) == {}  # nothing after the full pass's last case: the end is reached
    assert _decide(ops, now) == {store.UNKNOWN: 2}  # and the next pass starts at the first again
    assert _decide(ops, now) == {store.UNKNOWN: 1}  # the third waits; the answered case is read past to the end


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


def test_a_persons_newer_turn_before_the_job_runs_leaves_the_case_unanswered(ops: Ops) -> None:
    """Review 1 of #1970: a turn that began after the reported one ended - here a person's prompt that came first and
    whose turn ended as well - makes the case past, though the session is idle again when the job runs."""
    _runner(ops)
    _task, session, ended = _case(ops)
    _turn(ops, session, ended + timedelta(seconds=10))
    assert _decide(ops, _now(ops) + timedelta(minutes=5)) == {"newer_turn": 1}
    assert _notices(ops) == []


def test_two_cases_of_one_session_in_one_pass_give_one_answer(ops: Ops) -> None:
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=10))
    _report(ops, session, now - timedelta(minutes=9))
    _turn(ops, session, now - timedelta(minutes=5))
    _report(ops, session, now - timedelta(minutes=4))
    assert _decide(ops, now) == {"newer_turn": 1, "ordered": 1}
    assert len(_notices(ops)) == 1
    assert [row[:2] for row in _events(ops, session) if row[0] in ("ordered", "final")] == [
        ("final", "newer_turn"),
        ("ordered", None),
    ]


def _undecided_of(ops: Ops, session: str, now: datetime) -> store.Case:
    with transaction(ops.hub.pool) as connection:
        [case] = [found for found in store.undecided(connection, now, 100)[0] if str(found.session_id) == session]
    return case


def test_a_case_whose_session_is_gone_or_no_longer_the_newest_is_superseded(ops: Ops) -> None:
    _runner(ops)
    now = _now(ops)
    task, _session, ended = _case(ops)
    # a newer main session of the same task: the case's session is no longer the one that works on it
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 0, 'idle', %s)",
        str(uuid7()),
        task,
        ops.desk.org,
        ops.desk.wg,
        ops.desk.scene.writer.id,
        ops.device.id,
        now + timedelta(seconds=1),
    )
    assert _decide(ops, now) == {"superseded": 1}
    # a report of a session the hub holds no turn end of is bound to nothing and stored as no case
    gone = store.Report(UUID(ops.desk.org), UUID(ops.desk.wg), UUID(task), uuid7_uuid(), 1)
    with transaction(ops.hub.pool) as connection:
        assert store.record(connection, gone, now) is None
    # a case whose session the hub no longer knows
    lost = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.moved_target_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, turn_at,"
        " turn_seq, at) VALUES (%s, %s, %s, %s, %s, %s, 'found', 1, %s, 1, %s)",
        lost,
        lost,
        ops.desk.org,
        ops.desk.wg,
        task,
        str(gone.session_id),
        ended,
        now,
    )
    assert _decide(ops, now) == {"superseded": 1}


def _moved(
    ops: Ops, session: str, state: str, at: datetime, *, received_at: datetime, reason: str | None = None
) -> None:
    """A transition of `state` whose device time `at` is not the hub's time it was received (`received_at`)."""
    ops.desk.execute("UPDATE hub.session SET state = %s WHERE id = %s", state, session)
    ops.desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, reason, at, received_at) SELECT %s,"
        " COALESCE(max(seq), 0) + 1, %s, %s, %s, %s FROM hub.session_transition WHERE session_id = %s",
        session,
        state,
        reason,
        at,
        received_at,
        session,
    )


@pytest.mark.parametrize("guest_skew", [timedelta(days=-1), timedelta(days=1)], ids=["guest-behind", "guest-ahead"])
def test_a_skewed_guest_clock_binds_the_case_to_the_turn_end_the_hub_holds(ops: Ops, guest_skew: timedelta) -> None:
    """Review 2 of b188234, item 2: the case is bound to the session's `idle` transition (`turn_seq`), never to the
    guest's time of its record, so a guest clock a day behind or ahead neither makes the case past nor leaves a newer
    turn unseen."""
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _turn(ops, session, now - timedelta(minutes=2))
    assert _report(ops, session, now + guest_skew) == [(SEQ[0], "ok", None)]
    [(turn_seq, turn_at)] = ops.desk.rows(
        "SELECT turn_seq, turn_at FROM hub.moved_target_event WHERE session_id = %s AND event = 'found'", session
    )
    assert (turn_seq, turn_at) == (2, now - timedelta(minutes=1))  # the idle transition, its device time
    assert _decide(ops, now) == {"ordered": 1}


def test_a_turn_the_device_applies_late_is_newer_by_the_hubs_order_whatever_its_times(ops: Ops) -> None:
    """Review 2 of b188234, item 2: a turn that began after the case's turn end in the hub's order of the session's
    transitions makes the case past and the answer unlisted, also when the device stamped it earlier than that end
    (a whole turn applied late in a batch, or a device clock that jumped back)."""
    _runner(ops)
    now = _now(ops)
    _task, session, ended = _case(ops)
    _moved(ops, session, "working", ended - timedelta(minutes=10), received_at=now, reason="platform_prompt")
    _moved(ops, session, "idle", ended - timedelta(minutes=9), received_at=now)
    assert _decide(ops, now) == {"newer_turn": 1}
    # an answer ordered before the late turn arrived is listed no longer once the hub holds it
    _task2, other, ended2 = _case(ops)
    assert _decide(ops, now) == {"ordered": 1}
    assert len(_notices(ops)) == 1
    _moved(ops, other, "working", ended2 - timedelta(minutes=10), received_at=now)
    _moved(ops, other, "idle", ended2 - timedelta(minutes=9), received_at=now)
    assert _notices(ops) == []


def test_the_operations_of_step_2_are_bounded_by_the_hubs_time_of_the_person_s_prompt(ops: Ops) -> None:
    """Review 2 of b188234, item 3: `hub.operation.created_at` is the hub's time, so the person's prompt bounds them
    by the hub's time it was received (`received_at`), not by the device's time of the transition (here an hour
    ahead, which hid a verdict given in the turn)."""
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _moved(ops, session, "working", now + timedelta(hours=1), received_at=now - timedelta(minutes=3))
    _moved(ops, session, "idle", now + timedelta(hours=1, minutes=1), received_at=now - timedelta(minutes=1))
    _operation(ops, (task, session), "review.verdict", "succeeded", now - timedelta(minutes=2))
    assert _report(ops, session, now) == [(SEQ[0], "ok", None)]
    assert _decide(ops, now) == {"legitimate": 1}


def test_a_finished_task_is_bounded_by_the_hubs_time_its_turn_began(ops: Ops) -> None:
    """Review 2 of b188234, item 3: `task.complete` since the turn began, by the hub's time that turn's start was
    received (`received_at`), not by its device time (here an hour ahead)."""
    _runner(ops)
    now = _now(ops)
    task, session = ops.session()
    _pull(ops, task)
    _moved(
        ops,
        session,
        "working",
        now + timedelta(hours=1),
        received_at=now - timedelta(minutes=3),
        reason="platform_prompt",
    )
    _moved(ops, session, "idle", now + timedelta(hours=1, minutes=1), received_at=now - timedelta(minutes=1))
    _operation(ops, (task, session), "task.complete", "succeeded", now - timedelta(minutes=2))
    assert _report(ops, session, now) == [(SEQ[0], "ok", None)]
    assert _decide(ops, now) == {"legitimate": 1}


def uuid7_uuid() -> UUID:
    return UUID(str(uuid7()))


def test_a_decision_another_decider_wrote_first_writes_nothing(ops: Ops) -> None:
    _runner(ops)
    now = _now(ops)
    _task, session, _ended = _case(ops)
    case = _undecided_of(ops, session, now)
    with transaction(ops.hub.pool) as connection:
        assert store.decide(connection, case, now).event == store.ORDERED
    with transaction(ops.hub.pool) as connection:  # the same case, read before the first decision committed
        assert store.decide(connection, case, now) == store.Decided(None, None, None)
    assert sorted(row[0] for row in _events(ops, session)) == ["found", "ordered"]
    assert len(audit_rows(ops.desk, store.AUDIT)) == 1


def test_a_failing_case_is_logged_and_the_pass_goes_on(ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: Any) -> None:
    _runner(ops)
    _case(ops)
    _case(ops)
    original = store.decide
    calls: list[str] = []

    def decide(connection: Any, case: store.Case, now: datetime) -> store.Decided:
        calls.append(str(case.id))
        if len(calls) == 1:
            raise RuntimeError("bug")
        return original(connection, case, now)

    monkeypatch.setattr(store, "decide", decide)
    with caplog.at_level("ERROR", logger="agent_hub.movedtarget"):
        assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert f"movedtarget.decide case={calls[0]} failed" in caplog.text
    monkeypatch.setattr(store, "decide", original)
    assert _decide(ops, _now(ops)) == {"ordered": 1}  # the failed case is decided by the next pass


def test_an_outcome_of_other_covers_is_refused(ops: Ops) -> None:
    _runner(ops)
    _task, session, _ended = _case(ops)
    _decide(ops, _now(ops))
    [notice] = _notices(ops)
    body = {"kind": moved_target.KIND, "outcome": "delivered", "session_id": session, "covers": [str(uuid7())]}
    answer = ops.fleet.client(ops.device).post(f"/v1/device/notices/{notice['id']}", json=body)
    assert answer.status_code == 400, answer.text


def test_a_delivery_that_raced_another_one_writes_it_once(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two reports that both read the answer undelivered: the unique index keeps one delivery and one audit row."""
    _runner(ops)
    _task, session, _ended = _case(ops)
    _decide(ops, _now(ops))
    [notice] = _notices(ops)
    case = UUID(notice["id"])
    monkeypatch.setattr(moved_target, "_DELIVERED", "SELECT 1 WHERE %s::uuid IS NULL")  # neither sees the other
    assert _reported(ops, case, UUID(session), "delivered")[0] == {"state": "delivered"}
    assert _reported(ops, case, UUID(session), "delivered") == ({"state": "delivered"}, None)
    assert [row[0] for row in _events(ops, session)].count("delivered") == 1
    assert [row[3]["step"] for row in audit_rows(ops.desk, store.AUDIT)].count("delivered") == 1


def test_a_held_audit_lock_answers_busy_and_writes_nothing(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    _runner(ops)
    _task, session, _ended = _case(ops)
    _decide(ops, _now(ops))
    [notice] = _notices(ops)

    def held(*_args: Any, **_kwargs: Any) -> None:
        raise psycopg.errors.LockNotAvailable("held")

    monkeypatch.setattr(store, "audit", held)
    with pytest.raises(HubError) as refused:
        _reported(ops, UUID(notice["id"]), UUID(session), "delivered")
    assert refused.value.code == busy().code
    assert "delivered" not in [row[0] for row in _events(ops, session)]


def test_no_room_lists_nothing(ops: Ops) -> None:
    _runner(ops)
    _case(ops)
    _decide(ops, _now(ops))
    with transaction(ops.hub.pool) as connection:
        assert moved_target.listed(connection, UUID(str(ops.device.id)), 0, _now(ops)) == []


def test_other_audits_pass_and_a_report_without_a_session_is_refused(ops: Ops) -> None:
    seq = ops.outbox.position() + 1
    detail = {"rule": rule.VERSION, "at": format_time(_now(ops))}
    assert ops.outbox.statuses(ops.outbox.audit(seq, "session.target_moved", detail)) == [
        (seq, "rejected", "request_invalid")
    ]
    _task, session = ops.session()
    fact = {"fact": "turn_finished", "at": format_time(_now(ops))}
    other = ops.outbox.audit(seq + 1, "session.context_fact", fact, session_id=session)
    assert ops.outbox.statuses(other) == [(seq + 1, "ok", None)]
    assert _events(ops, session) == []


def test_the_rule_and_its_version_for_the_device(ops: Ops) -> None:
    answer = ops.fleet.client(ops.device).get("/v1/device/moved-target-rule")
    assert answer.status_code == 200, answer.text
    assert answer.json() == rule.RULE
    state = ops.fleet.client(ops.device).get("/v1/device/state")
    assert state.status_code == 200, state.text
    assert state.json()[device_state.FIELD] == rule.VERSION
