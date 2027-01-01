"""U-HUB-earlystop: the early-stop check on the hub (pull request #2194, the owner's order of 2026-12-23;
`agent_hub.earlystop`, `agent_hub.notices.early_stop`), against a real PostgreSQL.

The guest of a main session reports a turn end that stopped early - a question in plain text, an announced next step or
open work (`session.stopped_early`); the hub decides it from its own state - the session's place, the legitimate reasons
to stop and the bound of continuations per instruction of a person - and continues the session through its notices,
only while the switch `work_through` is on and only to the device that reported the case, whose runner carries the
change. Red on the old state: nothing continued a session that stopped early
(`agent_guest.hooks` answered `Stop` with `{}` and nothing else looked at the turn end).
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import jsonschema
import psycopg
import pytest
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from agent_hub import features
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.autofix.delivery import prompt_id
from agent_hub.coordinator import machine
from agent_hub.coordinator import store as coordinator
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.device import runner_version
from agent_hub.device.state import OMIT, StateRequest
from agent_hub.earlystop import device_state, jobs, routes, rule, store, texts
from agent_hub.errors import HubError, busy
from agent_hub.http.routing import served_routes
from agent_hub.notices import coordinator as coordinator_notices
from agent_hub.notices import early_stop
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.outbox import bodies
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.conftest import HubDatabase, switched_off
from tests.platform.hub.coordinator import test_coordinator as coordinated
from tests.platform.hub.coordinator.support import lead
from tests.platform.hub.coordinator.test_leads import _wrote
from tests.platform.hub.earlystop import test_earlystop_plan_timing as plans
from tests.platform.hub.movedtarget.test_movedtarget import NUMBER, REPO, _mode, _operation, _pull, _session, _turn
from tests.platform.hub.movedtarget.test_movedtarget_plan_timing import _plan
from tests.platform.hub.operations.support import Ops, open_step
from tests.platform.hub.tasks.support import audit_rows

ON = features.Switches("dev", frozenset({features.WORK_THROUGH}))
OFF = features.Switches("prd")
RAISE_FILE = Path(__file__).resolve().parents[4] / "src" / "agent_hub" / runner_version.RAISES_DIR / "ADR-2194.json"
"""The raise file of this change (ADR-1299, amendment of 2026-12-22): the rule and `question_rule` an older runner
ignores; the kind `early_stop` is gated by the reporting device, not by its version."""
SEQ = [0]


@pytest.fixture(autouse=True)
def _first_pass() -> None:
    """Every test starts the job at the first case with an empty note (both are the process's own)."""
    jobs._after[0] = store.FIRST
    jobs._noted.clear()


def _now(ops: Ops) -> datetime:
    now: datetime = ops.hub.app.state.hub.clock()
    return now


def _report(ops: Ops, session: str, at: datetime, cause: str = "question") -> list[tuple[int, str, str | None]]:
    """The runner's outbox audit of the guest's early stop (`agent_runner.sessions.journal.stopped_early`)."""
    SEQ[0] = ops.outbox.position() + 1
    detail = {"rule": rule.VERSION, "cause": cause, "at": format_time(at)}
    item = ops.outbox.audit(SEQ[0], "session.stopped_early", detail, session_id=session)
    found: list[tuple[int, str, str | None]] = ops.outbox.statuses(item)
    return found


def _decide(ops: Ops, now: datetime, switches: features.Switches = ON) -> dict[str, int]:
    context = SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=SimpleNamespace(features=switches))
    return jobs.decide_pass(context)


def _events(ops: Ops, session: str) -> list[tuple[Any, ...]]:
    # each case's report first: a test decides at a `now` it read before the hub stored the report
    found = ops.desk.rows(
        "SELECT event, reason, answers FROM hub.early_stop_event WHERE session_id = %s"
        " ORDER BY event <> 'found', at, id",
        session,
    )
    return cast(list[tuple[Any, ...]], found)


def _notices(ops: Ops) -> list[dict[str, Any]]:
    answer = ops.fleet.client(ops.device).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()["notices"] if item["kind"] == early_stop.KIND]


def _post(ops: Ops, key: str, session: str, outcome: str = "delivered") -> Any:
    body = {"kind": early_stop.KIND, "outcome": outcome, "session_id": session, "covers": [key]}
    return ops.fleet.client(ops.device).post(f"/v1/device/notices/{key}", json=body)


def _case(ops: Ops, cause: str = "question") -> tuple[str, str, datetime]:
    """A task with an idle main session whose turn, begun by a person's prompt, just ended early, reported: task,
    session and the time of the turn's end."""
    now = _now(ops)
    task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2))
    ended = now - timedelta(minutes=1)
    assert _report(ops, session, ended, cause) == [(SEQ[0], "ok", None)]
    return task, session, ended


def _continued(ops: Ops, session: str, began: datetime, *, work: bool = True) -> None:
    """The listed continuation reaches the session: it takes the prompt (`working` with the reason `platform_prompt`),
    the device reports `delivered`, the session works (an operation, unless `work` is false) and its turn ends."""
    [notice] = _notices(ops)
    _session(ops, session, "working", began, "platform_prompt")
    assert _post(ops, notice["id"], session).json() == {"state": "delivered"}
    if work:
        task = ops.desk.rows("SELECT task_id::text FROM hub.session WHERE id = %s", session)[0][0]
        _operation(ops, (task, session), "github.commit", "succeeded", _now(ops))
    _session(ops, session, "idle", began + timedelta(seconds=30))


def test_an_early_stop_is_continued_once_through_the_notices(ops: Ops, published: MemoryPublisher) -> None:
    _task, session, ended = _case(ops, "announced")
    assert _events(ops, session) == [("found", None, None)]
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert _events(ops, session) == [("found", None, None), ("ordered", None, 1)]
    assert str(ops.device.id) in [str(item.audience.id) for item in published.items() if item.frame == NOTICE_HINT]
    [notice] = _notices(ops)
    case = UUID(notice["id"])
    assert notice == {
        "id": str(case),
        "kind": "early_stop",
        "session_id": session,
        "prompt_id": str(prompt_id(case, UUID(session))),
        "text": texts.text("announced"),
        "line": early_stop.LINE,
        "covers": [str(case)],
    }
    assert "an announced next step" in notice["text"]
    assert "consistent with what exists, and professional" in notice["text"]
    assert rule.REPORT_LINE in notice["text"]
    assert "Open for a person" not in notice["text"]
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
    assert [row[3] for row in audit_rows(ops.desk, "session.stopped_early")][-1] == {
        "rule": rule.VERSION,
        "cause": "announced",
        "at": format_time(ended),
    }
    assert [row[3] for row in audit_rows(ops.desk, store.AUDIT)][-2:] == [
        {"case_id": str(case), "step": "ordered", "reason": "announced", "answers": 1},
        {"case_id": str(case), "step": "delivered", "reason": None, "answers": None},
    ]


@pytest.mark.parametrize("cause", ["question", "announced", "open"])
def test_each_cause_is_named_in_the_continuation(ops: Ops, cause: str) -> None:
    _case(ops, cause)
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    [notice] = _notices(ops)
    assert notice["text"] == texts.text(cause)
    assert texts.CAUSES[cause] in notice["text"]


def test_only_the_device_that_reported_the_case_is_listed_its_continuation(ops: Ops) -> None:
    """Review 1 of #2194 at 3ef9efb: a gate written as the runner version of an unmerged raise file went stale with
    every raise file develop merged first. The gate is the reporting device instead: only a runner that carries this
    change reports an early stop (`session.stopped_early`), and the continuation is listed only to the device that
    reported the case. A session that runs on another device by now - a failover or a move to a runner that may not
    know the kind `early_stop` - is listed nothing, and a case not decided yet is ended `superseded`. The raise file
    stays for the rule and `question_rule` (E-89), and the minimum runner version stays a frozen raise."""
    other = str(ops.scene.other_device.id)
    _task, session, _ended = _case(ops)
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert len(_notices(ops)) == 1
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", other, session)
    with transaction(ops.hub.pool) as connection:
        for device in (UUID(str(ops.device.id)), UUID(other)):
            assert early_stop.listed(connection, device, 10, _now(ops), ON) == []
    # a case whose session moved before the job decided it: the new device never reported it
    _task, moved, _ended = _case(ops)
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", other, moved)
    assert _decide(ops, _now(ops)) == {"superseded": 1}
    assert _events(ops, moved)[-1] == ("final", "superseded", None)
    assert "ADR-2194.json" in runner_version.raise_files()
    assert runner_version.read_raise(RAISE_FILE).kind == runner_version.RULE
    assert runner_version.MINIMUM in runner_version.RAISES


def test_with_the_switch_off_nothing_is_decided_listed_served_or_named(ops: Ops) -> None:
    """The switch `work_through` off behaves as before the change: the job reads nothing, no continuation is listed,
    the route of the rule does not exist and the device state does not name the rule."""
    _task, session, _ended = _case(ops)
    assert _decide(ops, _now(ops), OFF) == {}
    assert _events(ops, session) == [("found", None, None)]
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    with transaction(ops.hub.pool) as connection:
        device = UUID(str(ops.device.id))
        assert early_stop.listed(connection, device, 10, _now(ops), OFF) == []
        assert len(early_stop.listed(connection, device, 10, _now(ops), ON)) == 1
        assert early_stop.listed(connection, device, 0, _now(ops), ON) == []  # no room left in the answer
    assert served_routes(routes.router.routes, OFF) == []
    assert len(served_routes(routes.router.routes, ON)) == 1
    for switches, value in ((OFF, OMIT), (ON, rule.VERSION)):
        request = SimpleNamespace(config=SimpleNamespace(features=switches))
        assert device_state.provide(cast(StateRequest, request)) == {device_state.FIELD: value}


@switched_off
def test_with_the_switch_off_a_session_that_kept_its_rule_still_reports_and_the_case_is_stored(ops: Ops) -> None:
    """#2335, Review 2 of #2310 finding 10: a session the runner started with the rule keeps it until its next start,
    also when the switch goes off, and still reports its early stops; the hub with the switch off still stores such a
    case with its turn (the outbox handler has no switch) and decides and lists nothing."""
    now = _now(ops)
    _task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2))
    SEQ[0] = ops.outbox.position() + 1
    detail = {"rule": rule.VERSION, "cause": "open", "at": format_time(now - timedelta(minutes=1)), "turn": 3}
    item = ops.outbox.audit(SEQ[0], "session.stopped_early", detail, session_id=session)
    assert ops.outbox.statuses(item) == [(SEQ[0], "ok", None)]
    rows = ops.desk.rows("SELECT event, turn FROM hub.early_stop_event WHERE session_id = %s", session)
    assert rows == [("found", 3)]
    assert _decide(ops, _now(ops), OFF) == {}
    assert _events(ops, session) == [("found", None, None)]
    assert _notices(ops) == []


def test_the_harness_rules_name_the_report_and_the_line_the_rule_leaves_out() -> None:
    """`images/harness/RULES.md` tells the session the sentence for what a protection made impossible
    (`rule.REPORT_LINE`) and the one form of a line the rule leaves out, other work worth doing (`rule.OTHER_LINE`)."""
    rules = (RAISE_FILE.parents[3] / "images" / "harness" / "RULES.md").read_text(encoding="utf-8")
    flat = " ".join(rules.split())
    assert f"in one plain sentence, `{rule.REPORT_LINE}`" in flat
    assert "Open for a person" not in flat
    assert f"in a line that begins with `{rule.OTHER_LINE.removesuffix(' <what>')}`" in flat


def test_the_rule_and_its_version_for_the_device(ops: Ops) -> None:
    """The test hub has every feature on (`tests/platform/feature_switches.py`)."""
    answer = ops.fleet.client(ops.device).get("/v1/device/early-stop-rule")
    assert answer.status_code == 200, answer.text
    assert answer.json() == rule.RULE
    state = ops.fleet.client(ops.device).get("/v1/device/state")
    assert state.status_code == 200, state.text
    assert state.json()[device_state.FIELD] == rule.VERSION


# -- legitimate waits and stops ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("op_type", "op_state"),
    [
        ("task.complete", "succeeded"),  # a booked completion
        ("review.verdict", "succeeded"),
        ("test.run", "executing"),  # a running test
        ("github.get_checks", "executing"),  # checks it waits for with wait_seconds
        ("github.create_pull_request", "received"),  # an operation that answered pending and wakes the session
    ],
)
def test_a_legitimate_wait_is_left_alone(ops: Ops, op_type: str, op_state: str) -> None:
    now = _now(ops)
    task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2))
    _operation(ops, (task, session), op_type, op_state, now - timedelta(seconds=90))
    _report(ops, session, now - timedelta(minutes=1))
    assert _decide(ops, now) == {"legitimate": 1}
    assert _events(ops, session)[-1] == ("final", "legitimate", None)
    assert _notices(ops) == []


@pytest.mark.parametrize(
    ("op_type", "op_state"),
    [("human.question", "executing"), ("human.approval", "succeeded"), ("person.request", "succeeded")],
)
def test_a_question_or_an_open_step_is_no_wait(ops: Ops, op_type: str, op_state: str) -> None:
    """ADR-2911 as amended by #3282: nothing a session turned to a person with lets it stand still, also not one an
    earlier hub accepted; the session is sent back to work."""
    now = _now(ops)
    task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2))
    _operation(ops, (task, session), op_type, op_state, now - timedelta(seconds=90))
    if op_type == "person.request":
        open_step(ops, session, ops.scene.writer.id)
    _report(ops, session, now - timedelta(minutes=1), cause="open")
    assert _decide(ops, now) == {"ordered": 1}
    [notice] = _notices(ops)
    assert notice["text"] == texts.text("open")


def test_operations_that_did_nothing_count_for_nothing(ops: Ops) -> None:
    now = _now(ops)
    task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2))
    _operation(ops, (task, session), "human.question", "rejected", now - timedelta(seconds=90))
    _operation(ops, (task, session), "github.get_checks", "succeeded", now - timedelta(seconds=90))
    _report(ops, session, now - timedelta(minutes=1))
    assert _decide(ops, now) == {"ordered": 1}


def test_a_subagent_at_work_is_legitimate_and_a_subagents_report_is_refused(ops: Ops) -> None:
    now = _now(ops)
    task, session = ops.session()
    child = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 1, 'working', %s)",
        child,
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
    # a subagent reports to its main agent: its guest never reports, and a report of one is refused
    assert _report(ops, child, now) == [(SEQ[0], "rejected", "request_invalid")]
    assert _events(ops, child) == []


@pytest.mark.parametrize(
    ("mode", "reason"),
    [("coordinator", None), ("monitor", "monitor"), ("auto_merge", None)],
)
def test_a_mode_with_its_own_continuation_is_left_alone(ops: Ops, mode: str, reason: str | None) -> None:
    """A monitor rests until its check wakes it; another mode changes nothing - also the coordinator mode of a task
    without a pull request, which no job of the hub continues (ADR-1417 addendum "An early stop no job continues";
    before it, such a case was `unanswered` and the task lay still)."""
    task, session, _ended = _case(ops)
    _mode(ops, task, mode)
    assert _decide(ops, _now(ops)) == ({reason: 1} if reason else {"ordered": 1})
    if reason:
        assert _events(ops, session)[-1] == ("final", reason, None)


def test_a_hosted_orchestrator_and_a_process_analysis_are_left_alone(ops: Ops) -> None:
    task, session, _ended = _case(ops)
    ops.desk.execute(
        "INSERT INTO hub.hosted_orchestrator_task (task_id, user_id, created_at, number) VALUES (%s, %s, now(), 1)",
        task,
        str(uuid7()),
    )
    assert _decide(ops, _now(ops)) == {"orchestrator": 1}
    task, session, _ended = _case(ops)
    ops.desk.execute(
        'UPDATE hub.task SET analysis = \'{"scope": "wg"}\'::jsonb WHERE id = %s',
        task,
    )
    assert _decide(ops, _now(ops)) == {"analysis": 1}
    assert _events(ops, session)[-1] == ("final", "analysis", None)


def test_a_paused_session_is_left_alone(ops: Ops) -> None:
    now = _now(ops)
    # suspended (the platform paused it)
    _task, session, _ended = _case(ops)
    _session(ops, session, "suspended", now - timedelta(seconds=30))
    assert _decide(ops, now) == {"paused": 1}
    assert _events(ops, session)[-1] == ("final", "paused", None)
    # a turn that ended with a reason (a credit, budget or quota pause, a cut of the device)
    task, session = ops.session()
    _session(ops, session, "working", now - timedelta(minutes=2))
    _session(ops, session, "idle", now - timedelta(minutes=1), "credit_exhausted")
    _report(ops, session, now - timedelta(minutes=1))
    assert _decide(ops, now) == {"paused": 1}
    # held by urgency
    task, session, _ended = _case(ops)
    ops.desk.execute(
        "INSERT INTO hub.urgency_hold (id, session_id, task_id, org_id, urgency, threshold, variant, free_percent,"
        " measured_at, held_at) VALUES (%s, %s, %s, %s, 'low', 20, 'general', 10, %s, %s)",
        str(uuid7()),
        session,
        task,
        ops.desk.org,
        now,
        now,
    )
    assert _decide(ops, now) == {"paused": 1}


def _control(ops: Ops, session: str, action: str) -> None:
    """A person's control of the session, as the hub audits it (`agent_hub.sessions.failover.held` reads it)."""
    with transaction(ops.hub.pool) as connection:
        append_audit(
            connection,
            AuditRow(
                at=_now(ops),
                actor_kind="user",
                actor_id=UUID(str(ops.desk.scene.writer.id)),
                action="session.control",
                result="ok",
                org_id=UUID(str(ops.desk.org)),
                wg_id=UUID(str(ops.desk.wg)),
                task_id=None,
                session_id=UUID(session),
                device_id=None,
                target_kind="session",
                target_id=session,
                detail={"action": action},
            ),
        )


@pytest.mark.parametrize("action", ["interrupt", "stop"])
def test_a_session_a_person_stopped_or_interrupted_is_left_alone(ops: Ops, action: str) -> None:
    _task, session, _ended = _case(ops)
    _control(ops, session, action)
    assert _decide(ops, _now(ops)) == {"stopped": 1}


def test_a_session_that_went_on_or_ended_is_not_continued(ops: Ops) -> None:
    _task, session, ended = _case(ops)
    _turn(ops, session, ended + timedelta(seconds=10))  # a person's prompt (or a wake) came first
    assert _decide(ops, _now(ops) + timedelta(minutes=5)) == {"newer_turn": 1}
    _task, other, _ended = _case(ops)
    ops.desk.execute(
        "UPDATE hub.task SET state = 'closed', closed_at = %s"
        " WHERE id = (SELECT task_id FROM hub.session WHERE id = %s)",
        _now(ops),
        other,
    )
    assert _decide(ops, _now(ops)) == {"task_closed": 1}
    task, _old, _ended = _case(ops)
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 0, 'idle', %s)",
        str(uuid7()),
        task,
        ops.desk.org,
        ops.desk.wg,
        ops.desk.scene.writer.id,
        ops.device.id,
        _now(ops) + timedelta(seconds=1),
    )
    assert _decide(ops, _now(ops)) == {"superseded": 1}


def test_a_continuation_is_not_listed_once_a_new_turn_began(ops: Ops) -> None:
    _task, session, _ended = _case(ops)
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    _turn(ops, session, _now(ops) + timedelta(seconds=5))  # a person's prompt came first and its turn ended
    assert _notices(ops) == []


@pytest.mark.parametrize("after", ["stop", "interrupt", "hold", "suspended"])
def test_a_continuation_is_not_listed_after_a_stop_an_interrupt_a_hold_or_a_pause(ops: Ops, after: str) -> None:
    """Review 2 at 60f3a92: what the decision read for `paused` and `stopped` can change between the decision and the
    listing; the listing reads it again, so a session a person stopped or whose turn a person interrupted, one an
    urgency hold holds and one the platform suspended is listed nothing."""
    task, session, _ended = _case(ops)
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert len(_notices(ops)) == 1
    now = _now(ops)
    if after in ("stop", "interrupt"):
        _control(ops, session, after)
    elif after == "hold":
        ops.desk.execute(
            "INSERT INTO hub.urgency_hold (id, session_id, task_id, org_id, urgency, threshold, variant, free_percent,"
            " measured_at, held_at) VALUES (%s, %s, %s, %s, 'low', 20, 'general', 10, %s, %s)",
            str(uuid7()),
            session,
            task,
            ops.desk.org,
            now,
            now,
        )
    else:
        _session(ops, session, "suspended", now)
    assert _notices(ops) == []


def test_a_session_without_a_persons_prompt_is_not_continued(ops: Ops) -> None:
    now = _now(ops)
    _task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2), "platform_prompt")
    _report(ops, session, now - timedelta(minutes=1))
    assert _decide(ops, now) == {"no_person": 1}


# -- the bound ------------------------------------------------------------------------------------------------------


def test_two_continuations_per_instruction_of_a_person_and_a_new_instruction_starts_over(ops: Ops) -> None:
    now = _now(ops)
    _task, session, _ended = _case(ops)
    assert _decide(ops, now) == {"ordered": 1}
    _continued(ops, session, now + timedelta(seconds=10))
    _report(ops, session, now + timedelta(seconds=40), "open")
    assert _decide(ops, now + timedelta(minutes=1)) == {"ordered": 1}
    assert _events(ops, session)[-1] == ("ordered", None, 2)
    _continued(ops, session, now + timedelta(minutes=2))
    _report(ops, session, now + timedelta(minutes=2, seconds=30))  # the end of that turn (`_continued`)
    assert _decide(ops, now + timedelta(minutes=4)) == {store.BOUND_REACHED: 1}
    assert _events(ops, session)[-1] == ("final", store.BOUND_REACHED, 2)
    assert _notices(ops) == []
    assert [row[3]["reason"] for row in audit_rows(ops.desk, store.AUDIT)][-1] == store.BOUND_REACHED  # counted
    # a new instruction of a person starts the count anew
    _turn(ops, session, now + timedelta(minutes=5))
    _report(ops, session, now + timedelta(minutes=6))
    assert _decide(ops, now + timedelta(minutes=7)) == {"ordered": 1}
    assert _events(ops, session)[-1] == ("ordered", None, 1)


def test_a_typed_instruction_of_a_person_starts_the_count_and_the_waits(ops: Ops) -> None:
    """Review 2 at 60f3a92: text a person typed into the pane (`typed_prompt`) is that person's instruction for this
    check, as the guest reads it: a first instruction typed is no `no_person`, and one typed after the bound was reached
    starts the count anew. The queue's count of delivered prompts does not change for it."""
    now = _now(ops)
    _task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2), "typed_prompt")
    _report(ops, session, now - timedelta(minutes=1))
    assert _decide(ops, now) == {"ordered": 1}
    _continued(ops, session, now + timedelta(seconds=10))
    _report(ops, session, now + timedelta(seconds=40))
    assert _decide(ops, now + timedelta(minutes=1)) == {"ordered": 1}
    _continued(ops, session, now + timedelta(minutes=2))
    _report(ops, session, now + timedelta(minutes=2, seconds=30))
    assert _decide(ops, now + timedelta(minutes=3)) == {store.BOUND_REACHED: 1}
    _turn(ops, session, now + timedelta(minutes=5), "typed_prompt")  # the person types the next order
    _report(ops, session, now + timedelta(minutes=6))
    assert _decide(ops, now + timedelta(minutes=7)) == {"ordered": 1}
    assert _events(ops, session)[-1] == ("ordered", None, 1)


def test_a_report_is_bound_to_its_own_turn_end_once(ops: Ops) -> None:
    """Review 2 at 60f3a92: a report names the device time of its own turn end's `idle` transition, and the case is
    bound to exactly that turn end - a late report never attaches to a later turn the session finished correctly, a
    report sent again under a new outbox sequence stores no second case, and a report of a turn end the hub does not
    hold stores nothing."""
    now = _now(ops)
    _task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=10))  # its end at now - 9 minutes
    _turn(ops, session, now - timedelta(minutes=3))  # a later turn of the person, finished correctly
    assert _report(ops, session, now - timedelta(minutes=9)) == [(SEQ[0], "ok", None)]  # the first turn's, late
    assert _decide(ops, now) == {"newer_turn": 1}
    assert _report(ops, session, now - timedelta(minutes=9)) == [(SEQ[0], "ok", None)]  # replayed
    assert _report(ops, session, now - timedelta(minutes=5)) == [(SEQ[0], "ok", None)]  # no such turn end
    assert _events(ops, session) == [("found", None, None), ("final", "newer_turn", None)]
    assert _decide(ops, now) == {}


def test_two_idle_transitions_of_the_same_millisecond_bind_no_case(ops: Ops) -> None:
    """#2310, Review 2 of #2194 finding 3: the runner stamps a page of journal records within one millisecond, so two
    turn ends of a session can carry the same device time; a report of that time names neither alone and stores no
    case (fail closed), instead of binding to the newer one."""
    now = _now(ops)
    _task, session = ops.session()
    ended = now - timedelta(minutes=4)
    _session(ops, session, "working", now - timedelta(minutes=5))
    _session(ops, session, "idle", ended)
    _session(ops, session, "working", ended, "platform_prompt")
    _session(ops, session, "idle", ended)  # the next turn's end, stamped within the same millisecond
    assert _report(ops, session, ended) == [(SEQ[0], "ok", None)]
    assert _events(ops, session) == []
    assert _decide(ops, now) == {}


def test_a_replay_after_a_second_idle_transition_of_the_same_millisecond_binds_nothing_new(ops: Ops) -> None:
    """The report came while its turn end was the only one of its time and stored its case; a second turn end of the
    same millisecond follows, and the report is replayed: the replay binds nothing - neither a second case nor the
    newer turn end."""
    now = _now(ops)
    _task, session = ops.session()
    ended = now - timedelta(minutes=4)
    _session(ops, session, "working", now - timedelta(minutes=5))
    _session(ops, session, "idle", ended)
    assert _report(ops, session, ended) == [(SEQ[0], "ok", None)]
    [(seq,)] = ops.desk.rows("SELECT turn_seq FROM hub.early_stop_event WHERE session_id = %s", session)
    _session(ops, session, "working", ended, "platform_prompt")
    _session(ops, session, "idle", ended)
    assert _report(ops, session, ended) == [(SEQ[0], "ok", None)]
    assert ops.desk.rows("SELECT event, turn_seq FROM hub.early_stop_event WHERE session_id = %s", session) == [
        ("found", seq)
    ]


def test_a_replay_whose_turn_end_left_the_window_binds_no_newer_turn_end_of_the_same_millisecond(ops: Ops) -> None:
    """#2335, Review 2 of #2310 finding 3: the `idle` transitions 2 and 4 share a millisecond, and the session's newest
    transition is 67, so 2 lies outside the newest `TURN_SCAN_LIMIT` transitions and 4 inside. A replay of the report
    of 2 names neither alone: the ambiguity is judged over every `idle` transition of that time, not only over the
    newest, so the replay stores no case and never binds to 4."""
    now = _now(ops)
    _task, session = ops.session()
    ended = now - timedelta(minutes=90)
    _session(ops, session, "working", ended - timedelta(minutes=1))
    _session(ops, session, "idle", ended)
    assert _report(ops, session, ended) == [(SEQ[0], "ok", None)]
    [(seq,)] = ops.desk.rows("SELECT turn_seq FROM hub.early_stop_event WHERE session_id = %s", session)
    assert seq == 2
    _session(ops, session, "working", ended, "platform_prompt")
    _session(ops, session, "idle", ended)  # transition 4, stamped within the same millisecond as 2
    for index in range(31):  # transitions 5 to 66
        _turn(ops, session, ended + timedelta(minutes=1 + 2 * index))
    _session(ops, session, "working", ended + timedelta(minutes=70))  # transition 67, the newest
    [(newest,)] = ops.desk.rows("SELECT max(seq) FROM hub.session_transition WHERE session_id = %s", session)
    assert newest == store.TURN_SCAN_LIMIT + 3
    assert _report(ops, session, ended) == [(SEQ[0], "ok", None)]  # the replay under a fresh outbox sequence
    rows = ops.desk.rows("SELECT event, turn_seq FROM hub.early_stop_event WHERE session_id = %s", session)
    assert rows == [("found", 2)]


def test_the_runners_turn_is_stored_and_listed_with_the_continuation(ops: Ops) -> None:
    """#2310, Review 2 of #2194 finding 1: the report names the runner's number of its turn (`turn`); the hub stores it
    with the case, keeps it off every other event and lists it with the continuation, so the runner hands it only at
    exactly that turn. The audit keeps the detail as sent."""
    now = _now(ops)
    _task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2))
    SEQ[0] = ops.outbox.position() + 1
    detail = {"rule": rule.VERSION, "cause": "open", "at": format_time(now - timedelta(minutes=1)), "turn": 7}
    item = ops.outbox.audit(SEQ[0], "session.stopped_early", detail, session_id=session)
    assert ops.outbox.statuses(item) == [(SEQ[0], "ok", None)]
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    rows = ops.desk.rows("SELECT event, turn FROM hub.early_stop_event WHERE session_id = %s ORDER BY at, id", session)
    assert sorted(rows) == [("found", 7), ("ordered", None)]
    [notice] = _notices(ops)
    assert notice["turn"] == 7
    assert [row[3] for row in audit_rows(ops.desk, "session.stopped_early")][-1] == detail


def test_a_report_of_a_stored_turn_end_with_another_turn_number_changes_nothing(ops: Ops) -> None:
    """#2335, Review 2 of #2310 finding 12: a second report of a turn end whose case is stored, naming another turn
    number, stores no second case and leaves the first case's turn as it was (one case per turn end,
    `early_stop_event_turn`); the item itself is taken (`ok`)."""
    now = _now(ops)
    _task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2))
    detail = {"rule": rule.VERSION, "cause": "open", "at": format_time(now - timedelta(minutes=1)), "turn": 7}
    for turn in (7, 8):
        SEQ[0] = ops.outbox.position() + 1
        item = ops.outbox.audit(SEQ[0], "session.stopped_early", {**detail, "turn": turn}, session_id=session)
        assert ops.outbox.statuses(item) == [(SEQ[0], "ok", None)]
    rows = ops.desk.rows("SELECT event, turn FROM hub.early_stop_event WHERE session_id = %s", session)
    assert rows == [("found", 7)]


@pytest.mark.parametrize("turn", [0, -1, 2**31, "7", 1.5])
def test_a_report_with_a_turn_out_of_form_never_reaches_a_case(ops: Ops, turn: Any) -> None:
    """The outbox contract refuses a turn out of its form (the hub's detail schema names the same,
    `agent_hub.audit.detail_schemas`), as for an unknown kind."""
    assert rule.VERSION in rule.VERSIONS
    now = _now(ops)
    _task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2))
    seq = ops.outbox.position() + 1
    detail = {"rule": rule.VERSION, "cause": "question", "at": format_time(now - timedelta(minutes=1)), "turn": turn}
    item = ops.outbox.audit(seq, "session.stopped_early", detail, session_id=session)
    with pytest.raises(jsonschema.ValidationError):
        ops.outbox.statuses(item)
    assert _events(ops, session) == []


def test_the_hubs_model_takes_a_turn_absent_or_named_never_null() -> None:
    """`bodies.StoppedEarly` (#2310, Review 1): `turn` may be left out (a runner before #2310) or name a turn, never be
    `null` (`bodies._absent_not_null`): the hub's own model refuses what the outbox contract has no form for."""
    base = {"rule": rule.VERSION, "cause": "open", "at": "2026-12-23T12:00:00.000Z"}
    assert bodies.StoppedEarly.model_validate(base).turn is None
    assert bodies.StoppedEarly.model_validate({**base, "turn": 7}).turn == 7
    with pytest.raises(ValidationError):
        bodies.StoppedEarly.model_validate({**base, "turn": None})


@pytest.mark.parametrize("version", [1, 2, 3, 4, 5, 6, 7])
def test_a_report_of_an_earlier_version_of_the_rule_is_still_taken(ops: Ops, version: int) -> None:
    """A released hub may have sent version 1 before #2310 raised it, version 2 before #2335 raised it, version 3
    before #2454 raised it, version 4 before #3282 raised it, version 5 before #3561 raised it, version 6
    before #3587 raised it, and version 7 before its follow-up raised it: a guest that still holds one of them
    reports a case the hub stores (`rule.VERSIONS`)."""
    assert rule.VERSION == 8
    assert frozenset({1, 2, 3, 4, 5, 6, 7, 8}) == rule.VERSIONS
    now = _now(ops)
    _task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2))
    seq = ops.outbox.position() + 1
    detail = {"rule": version, "cause": "question", "at": format_time(now - timedelta(minutes=1))}
    item = ops.outbox.audit(seq, "session.stopped_early", detail, session_id=session)
    assert ops.outbox.statuses(item) == [(seq, "ok", None)]
    assert _events(ops, session) == [("found", None, None)]


def test_a_report_of_a_turn_end_beyond_the_newest_transitions_is_no_case(ops: Ops) -> None:
    """`store.TURN_SCAN_LIMIT`: a report reaches the hub right after its own transition, so a turn end further back
    than the session's newest `TURN_SCAN_LIMIT` transitions is a report so late that newer turns ended since - it
    stores nothing; the same turn end within them stores its case."""
    now = _now(ops)
    _task, session = ops.session()
    first = now - timedelta(minutes=80)
    _turn(ops, session, first)  # its end at first + 1 minute
    for index in range(store.TURN_SCAN_LIMIT // 2):  # two transitions each: the first turn's end falls out of the scan
        _turn(ops, session, first + timedelta(minutes=2 + 2 * index))
    assert _report(ops, session, first + timedelta(minutes=1)) == [(SEQ[0], "ok", None)]
    assert _events(ops, session) == []
    last = first + timedelta(minutes=2 * (store.TURN_SCAN_LIMIT // 2) + 1)  # the newest turn's end
    assert _report(ops, session, last) == [(SEQ[0], "ok", None)]
    assert _events(ops, session) == [("found", None, None)]


@pytest.mark.parametrize("version", [rule.VERSION + 1, 2**31 - 1])
def test_a_report_of_a_rule_version_the_hub_never_wrote_is_refused(ops: Ops, version: int) -> None:
    now = _now(ops)
    _task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2))
    seq = ops.outbox.position() + 1
    detail = {"rule": version, "cause": "question", "at": format_time(now - timedelta(minutes=1))}
    item = ops.outbox.audit(seq, "session.stopped_early", detail, session_id=session)
    assert ops.outbox.statuses(item) == [(seq, "rejected", "request_invalid")]
    assert _events(ops, session) == []


def test_a_decision_never_waits_for_the_session_s_lock_and_a_later_pass_decides_it_once(ops: Ops) -> None:
    """Review 2 at 60f3a92 and ADR-2194 point 17: the bound is counted under the session's transaction lock
    (`store.SESSION_LOCK`), which a decision only tries, so no statement waits for it (the 100 ms bound of every hub
    statement). While another decision of the session holds it, a decision returns at once without reading or writing
    (`Decided.locked`), and the job's pass neither decides nor counts the case; once the lock is free, the next pass
    decides it exactly once. Two decisions of one session never count its continuations at the same time."""
    _task, session, _ended = _case(ops)
    now = _now(ops)
    with transaction(ops.hub.pool) as connection:
        [case] = [found for found in store.undecided(connection, now, 100)[0] if str(found.session_id) == session]
    with transaction(ops.hub.pool) as holder:  # another decision of the session holds its lock
        holder.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (store.SESSION_LOCK, session))
        with transaction(ops.hub.pool) as connection:
            assert store.decide(connection, case, now) == store.Decided(None, locked=True)
        assert _decide(ops, now) == {}  # neither decided nor failed: the case stays undecided
        assert [row[0] for row in _events(ops, session)] == ["found"]
    assert jobs._after[0] == store.FIRST
    assert list(jobs._noted) == [case.id]  # the next pass reads the case first (ADR-2194 point 18)
    assert _decide(ops, now) == {"ordered": 1}
    assert _decide(ops, now) == {}  # decided exactly once
    assert [row[0] for row in _events(ops, session)] == ["found", "ordered"]


def test_a_continuation_that_changed_nothing_ends_the_row(ops: Ops) -> None:
    now = _now(ops)
    _task, session, _ended = _case(ops)
    assert _decide(ops, now) == {"ordered": 1}
    _continued(ops, session, now + timedelta(seconds=10), work=False)
    _report(ops, session, now + timedelta(seconds=40))
    assert _decide(ops, now + timedelta(minutes=1)) == {store.NO_PROGRESS: 1}
    assert _events(ops, session)[-1] == ("final", store.NO_PROGRESS, 1)
    assert _notices(ops) == []


# -- the job and the route's edges ----------------------------------------------------------------------------------


def test_a_decision_another_decider_wrote_first_writes_nothing(ops: Ops) -> None:
    now = _now(ops)
    _task, session, _ended = _case(ops)
    with transaction(ops.hub.pool) as connection:
        [case] = [found for found in store.undecided(connection, now, 100)[0] if str(found.session_id) == session]
    with transaction(ops.hub.pool) as connection:
        assert store.decide(connection, case, now).event == store.ORDERED
    with transaction(ops.hub.pool) as connection:
        # the second decider reads the first one's continuation as the bound's and writes nothing
        assert store.decide(connection, case, now).event is None
    assert sorted(row[0] for row in _events(ops, session)) == ["found", "ordered"]


def test_a_failing_case_is_logged_and_the_pass_goes_on(ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: Any) -> None:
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
    with caplog.at_level("ERROR", logger="agent_hub.earlystop"):
        assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert f"earlystop.decide case={calls[0]} failed" in caplog.text
    monkeypatch.setattr(store, "decide", original)
    assert _decide(ops, _now(ops)) == {"ordered": 1}  # the failed case is decided by the next pass


def test_an_outcome_of_other_covers_is_refused(ops: Ops) -> None:
    _task, session, _ended = _case(ops)
    _decide(ops, _now(ops))
    [notice] = _notices(ops)
    body = {"kind": early_stop.KIND, "outcome": "delivered", "session_id": session, "covers": [str(uuid7())]}
    answer = ops.fleet.client(ops.device).post(f"/v1/device/notices/{notice['id']}", json=body)
    assert answer.status_code == 400, answer.text


def test_a_report_without_a_session_or_an_unknown_cause_is_refused(ops: Ops) -> None:
    seq = ops.outbox.position() + 1
    detail = {"rule": rule.VERSION, "cause": "question", "at": format_time(_now(ops))}
    assert ops.outbox.statuses(ops.outbox.audit(seq, "session.stopped_early", detail)) == [
        (seq, "rejected", "request_invalid")
    ]
    _task, session = ops.session()
    _turn(ops, session, _now(ops) - timedelta(minutes=2))
    # an unknown kind never reaches the hub: the outbox contract refuses it (the hub's detail schema names the same)
    other = ops.outbox.audit(seq + 1, "session.stopped_early", {**detail, "cause": "tired"}, session_id=session)
    with pytest.raises(jsonschema.ValidationError):
        ops.outbox.statuses(other)
    assert _events(ops, session) == []


# -- the branches Review 1 of #2194 at d05281e named, and the ones beside them --------------------------------------


def _reported(ops: Ops, case: UUID, session: UUID, outcome: str) -> tuple[dict[str, Any], Any]:
    """The answer of the outcome in a transaction of its own, and that transaction's ID when it got one
    (`tests/platform/hub/movedtarget/test_movedtarget._reported`)."""
    device = UUID(str(ops.device.id))
    with ops.hub.pool.connection() as connection, connection.transaction():
        answer = early_stop.outcome(connection, device, case, outcome, session=session, covers=[case], now=_now(ops))
        [(xid,)] = connection.execute("SELECT pg_catalog.pg_current_xact_id_if_assigned()").fetchall()
    return answer, xid


def test_a_case_whose_session_is_gone_or_no_longer_the_newest_is_superseded(ops: Ops) -> None:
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
    # a report of a session the hub holds no turn end of is bound to nothing and stored as no case (`store.record`)
    device = UUID(str(ops.device.id))
    gone = store.Report(
        UUID(ops.desk.org), UUID(ops.desk.wg), UUID(task), UUID(str(uuid7())), 1, "question", device, now
    )
    with transaction(ops.hub.pool) as connection:
        assert store.record(connection, gone, now) is None
    assert _events(ops, str(gone.session_id)) == []
    # a case whose session the hub no longer knows (`store._session_reason`: no row)
    lost = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.early_stop_event (id, case_id, org_id, wg_id, task_id, session_id, event, rule, cause,"
        " turn_at, turn_seq, device_id, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 'found', 1, 'question', %s, 1, %s, %s)",
        lost,
        lost,
        ops.desk.org,
        ops.desk.wg,
        task,
        str(gone.session_id),
        ended,
        ops.device.id,
        now,
    )
    assert _decide(ops, now) == {"superseded": 1}
    assert _events(ops, str(gone.session_id))[-1] == ("final", "superseded", None)


def test_a_delivery_that_raced_another_one_writes_it_once(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two reports that both read the continuation undelivered: the unique index keeps one delivery and one audit
    row, and the second writes nothing (`written is None`)."""
    _task, session, _ended = _case(ops)
    _decide(ops, _now(ops))
    [notice] = _notices(ops)
    case = UUID(notice["id"])
    monkeypatch.setattr(early_stop, "_DELIVERED", "SELECT 1 WHERE %s::uuid IS NULL")  # neither sees the other
    assert _reported(ops, case, UUID(session), "delivered")[0] == {"state": "delivered"}
    assert _reported(ops, case, UUID(session), "delivered") == ({"state": "delivered"}, None)
    assert [row[0] for row in _events(ops, session)].count("delivered") == 1
    assert [row[3]["step"] for row in audit_rows(ops.desk, store.AUDIT)].count("delivered") == 1


def test_a_held_audit_lock_answers_busy_and_writes_nothing(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The delivery waits for the global audit lock at most `LOCK_WAIT_MS`: a held lock answers `503` busy, and the
    transaction writes nothing, so the device reports the delivery again (ADR-1191)."""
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
    monkeypatch.undo()
    assert _post(ops, notice["id"], session).json() == {"state": "delivered"}  # the device's report again


@pytest.mark.parametrize("page", [store.SCAN_PAGE_LIMIT, 1], ids=["one-page", "page-by-page"])
def test_a_pass_takes_at_most_its_limit_and_the_next_goes_on_after_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, page: int
) -> None:
    """More cases than one pass takes: the pass goes on after its last case (`jobs._after`), reading page after page
    past the decided cases (`store.undecided`), and starts at the first again once it reached the end."""
    monkeypatch.setattr(jobs, "DECIDE_LIMIT", 2)
    monkeypatch.setattr(store, "SCAN_PAGE_LIMIT", page)
    for _ in range(3):
        _case(ops)
    now = _now(ops) + timedelta(minutes=1)
    assert _decide(ops, now) == {"ordered": 2}
    assert _decide(ops, now) == {"ordered": 1}
    assert _decide(ops, now) == {}  # every case is decided; the cursor is back at the first case
    assert jobs._after[0] == store.FIRST


def _locked(
    monkeypatch: pytest.MonkeyPatch, sessions: set[str], *, once: bool = False, tried: list[str] | None = None
) -> set[str]:
    """`store.decide` answers `Decided.locked` for the cases of `sessions` - as while another decision of the
    session holds its lock, without holding one, so no hub statement waits (the 100 ms bound) - and decides the
    others; with `once` a session leaves `sessions` at its first skip, and `tried` collects the session of every
    case tried. `sessions` is returned: a test empties it to free the lock."""
    original = store.decide

    def decide(connection: Any, case: store.Case, now: datetime) -> store.Decided:
        if tried is not None:
            tried.append(str(case.session_id))
        if str(case.session_id) not in sessions:
            return original(connection, case, now)
        if once:
            sessions.discard(str(case.session_id))
        return store.Decided(None, locked=True)

    monkeypatch.setattr(store, "decide", decide)
    return sessions


def _found(ops: Ops, session: str) -> tuple[UUID, datetime]:
    """The ID and the stored time of the session's case."""
    [(case, at)] = ops.desk.rows(
        "SELECT id, at FROM hub.early_stop_event WHERE session_id = %s AND event = 'found'", session
    )
    return UUID(str(case)), at


def test_a_case_a_full_pass_skipped_is_decided_first_by_the_very_next_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2335 at 217e299, point 1 (ADR-2194 point 18): a pass that reached its limit with newer
    cases leaves its cursor after its last case, past a case it skipped as locked; the job notes that case, and
    the very next pass decides it first, before the cases of its scan, within the same limit."""
    monkeypatch.setattr(jobs, "DECIDE_LIMIT", 2)
    sessions = [_case(ops)[1] for _ in range(4)]
    now = _now(ops) + timedelta(minutes=1)
    _locked(monkeypatch, {sessions[0]}, once=True)
    assert _decide(ops, now) == {"ordered": 1}  # the first case skipped, the second decided
    last, last_at = _found(ops, sessions[1])
    assert jobs._after[0] == (last_at, last)  # a full pass: the scan goes on after its last case
    assert list(jobs._noted) == [_found(ops, sessions[0])[0]]
    assert _decide(ops, now) == {"ordered": 2}  # the noted case, then one case of the scan
    assert [row[0] for row in _events(ops, sessions[0])] == ["found", "ordered"]
    assert [row[0] for row in _events(ops, sessions[2])] == ["found", "ordered"]
    assert [row[0] for row in _events(ops, sessions[3])] == ["found"]  # the limit of the pass held
    assert jobs._noted == {}


def test_a_skipped_case_is_decided_by_the_next_pass_also_once_the_window_passed_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2335 at 217e299, point 1: a case skipped at the edge of `store.SCAN_WINDOW` is outside the
    window at the next pass's time, so that pass's scan no longer reads it; the job's note still has it decided,
    once."""
    _task, session, _ended = _case(ops)
    case, at = _found(ops, session)
    edge = at + store.SCAN_WINDOW - timedelta(seconds=1)
    _locked(monkeypatch, {session}, once=True)
    assert _decide(ops, edge) == {}  # inside the window, skipped
    assert list(jobs._noted) == [case]
    later = at + store.SCAN_WINDOW + timedelta(minutes=1)
    with transaction(ops.hub.pool) as connection:
        assert case not in [found.id for found in store.undecided(connection, later, 100)[0]]  # out of the scan
    assert sum(_decide(ops, later).values()) == 1
    assert [row[0] for row in _events(ops, session)].count("found") == 1
    assert len(_events(ops, session)) == 2  # one decision, `final` or `ordered`
    assert jobs._noted == {}
    assert _decide(ops, later) == {}


def test_the_note_is_bounded_keeps_a_case_locked_again_and_drops_one_decided_meanwhile(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #2335 at 217e299, point 1: the note holds at most `jobs.NOTED_MAX` cases; a case skipped while
    it is full is left to the scan, a noted case skipped again stays noted, a noted case the scan returns as well
    is tried once in the pass, and a noted case decided meanwhile leaves the note."""
    monkeypatch.setattr(jobs, "NOTED_MAX", 1)
    sessions = [_case(ops)[1] for _ in range(2)]
    now = _now(ops) + timedelta(minutes=1)
    tried: list[str] = []
    locked = _locked(monkeypatch, set(sessions), tried=tried)
    assert _decide(ops, now) == {}
    first = _found(ops, sessions[0])[0]
    assert list(jobs._noted) == [first]  # the second skipped case found the note full
    assert _decide(ops, now) == {}  # both locked again
    assert tried == [sessions[0], sessions[1], sessions[0], sessions[1]]  # the noted case first, each once a pass
    assert list(jobs._noted) == [first]
    locked.discard(sessions[0])
    with transaction(ops.hub.pool) as connection:  # another pass of the hub decides the noted case meanwhile
        [case] = store.noted(connection, [first])
        assert store.decide(connection, case, now).event == store.ORDERED
    with transaction(ops.hub.pool) as connection:
        assert store.noted(connection, [first]) == []
    locked.clear()
    assert _decide(ops, now) == {"ordered": 1}  # the second case, by the scan
    assert jobs._noted == {}
    assert [row[0] for row in _events(ops, sessions[0])] == ["found", "ordered"]
    assert [row[0] for row in _events(ops, sessions[1])] == ["found", "ordered"]


def test_a_hub_without_switches_decides_nothing(ops: Ops) -> None:
    _case(ops)
    context = SimpleNamespace(pool=ops.hub.pool, clock=lambda: _now(ops), config=SimpleNamespace(features=None))
    assert jobs.decide_pass(context) == {}
    with transaction(ops.hub.pool) as connection:
        assert early_stop.listed(connection, UUID(str(ops.device.id)), 10, _now(ops), features.Switches("prd")) == []


def test_a_legitimate_wait_counts_also_without_a_turn_start_the_hub_holds(ops: Ops) -> None:
    """A session whose reported turn end has no `working` transition before it (its start reached the hub with an
    older runner): the legitimate reasons are read from the case's own record time (`moved.legitimate`, `start` None),
    and a running test of the task still keeps the session at rest."""
    now = _now(ops)
    task, session = ops.session()
    _session(ops, session, "idle", now - timedelta(minutes=1))
    _operation(ops, (task, session), "test.run", "executing", now - timedelta(minutes=5))
    _report(ops, session, now - timedelta(minutes=1))
    assert _decide(ops, now) == {"legitimate": 1}


def _handed(
    ops: Ops, task: str, at: datetime, *, mode: str = "coordinator", kind: str = "device", **detail: Any
) -> None:
    """The audit row of a job of the mode `mode` at `at`: by the device that handed it to the session
    (`agent_hub.modes.store.keep_hub_driver`, `delivered`), or the hub's own row of a step (`kind` `hub`)."""
    device = UUID(str(ops.device.id)) if kind == "device" else None
    with transaction(ops.hub.pool) as connection:
        append_audit(
            connection,
            AuditRow(
                at=at,
                actor_kind=kind,
                actor_id=device,
                action="task.mode_driver",
                result="ok",
                org_id=UUID(str(ops.desk.org)),
                wg_id=UUID(str(ops.desk.wg)),
                task_id=UUID(task),
                session_id=None,
                device_id=device,
                target_kind="task",
                target_id=task,
                detail={"mode": mode, "step": "review_1", **detail},
            ),
        )


@pytest.mark.parametrize(
    ("row", "outcome"),
    [
        (None, "ordered"),
        ({"at": 30}, "ordered"),
        ({"at": -30, "kind": "hub"}, "ordered"),
        ({"at": -30, "mode": "test"}, "ordered"),
        ({"at": -30, "mid": True}, "ordered"),
        ({"at": -30}, "ordered"),
        ({"at": -90, "kind": "hub"}, "ordered"),
        ({"at": -90}, store.UNANSWERED),
        ({"at": -90, "begun": True}, "ordered"),
    ],
    ids=[
        "no-job",
        "before-the-instruction",
        "only-the-hubs-step",
        "another-modes-driver",
        "into-the-turn",
        "since",
        "only-the-hubs-step-after-the-turn",
        "after-the-turn",
        "reported-after-its-own-turn",
    ],
)
def test_a_changed_draft_is_left_to_the_hub_only_when_a_job_came_after_the_turn(
    ops: Ops, row: dict[str, Any] | None, outcome: str
) -> None:
    """ADR-1417 addendum "An early stop no job continues": a task whose draft has changes already and whose session
    stops early while it carries out a person's instruction is continued like any other, for no job of the hub finishes
    that instruction, also not one handed since; only a job handed after the turn ended continues the session, with its
    own turn. `at`: seconds the row lies before (else after) the start of the turn, which the person's prompt began and
    which lasted a minute."""
    task, session, ended = _case(ops)
    _pull(ops, task)
    _mode(ops, task, "coordinator")
    if row is not None:
        _handed(ops, task, ended - timedelta(seconds=60 + row.pop("at")), **row)
    assert _decide(ops, _now(ops)) == {outcome: 1}
    assert _events(ops, session)[-1][0] == ("ordered" if outcome == "ordered" else "final")
    assert len(_notices(ops)) == (1 if outcome == "ordered" else 0)


def test_the_rest_of_an_instruction_is_continued_after_a_job_of_the_hub(ops: Ops) -> None:
    """A person's instruction names several things. The session pushes the first, the hub's review job begins a turn of
    its own, and that turn ends with the rest named as open: while the job's review runs the stop is a legitimate wait,
    and once no job runs the rest is continued. Red on the old state: any job since the instruction ended the case
    `unanswered`, and the rest was never done."""
    lead(ops.desk)
    now = _now(ops)
    task, session = ops.session()
    repo = coordinated._pull(ops, task)
    _mode(ops, task, "coordinator")
    _turn(ops, session, now - timedelta(minutes=30))  # the person's prompt; its end is no early stop
    _wrote(ops, task, session, repo, number=coordinated.NUMBER, at=now - timedelta(minutes=29))
    assert coordinated._sweep(ops, now - timedelta(minutes=28)) == 1
    [job] = coordinated._jobs(ops)
    _session(ops, session, "working", now - timedelta(minutes=27), "platform_prompt")
    assert coordinated._post(ops, job["id"], session).json() == {"state": "delivered"}
    # the hub stamps the delivery with its own time: the turn of the job goes on until after it
    ended = _now(ops) + timedelta(minutes=1)
    _session(ops, session, "idle", ended)
    reviewer = coordinated._helper(ops, session, now)
    _report(ops, session, ended, "open")
    assert _decide(ops, ended) == {"legitimate": 1}
    ops.desk.execute("UPDATE hub.session SET state = 'stopped' WHERE id = %s", reviewer)
    _turn(ops, session, ended + timedelta(minutes=1), "platform_prompt")  # the end of the review woke the session
    _report(ops, session, ended + timedelta(minutes=2), "open")
    assert _decide(ops, ended + timedelta(minutes=3)) == {"ordered": 1}
    [notice] = _notices(ops)
    assert notice["text"] == texts.text("open")


@pytest.mark.parametrize("began", [True, False], ids=["after-the-jobs-turn", "before-the-jobs-turn"])
def test_a_late_delivery_report_belongs_to_the_turn_of_its_job(ops: Ops, began: bool) -> None:
    """The session takes the job from its rest, and the delivery report reaches the hub only after the job's own turn
    ended early: that job continues nothing, so the rest of the person's instruction is continued. Reported before its
    turn began, the job is the session's next turn. Red on the old state: both ended the case `unanswered`."""
    lead(ops.desk)
    now = _now(ops)
    task, session = ops.session()
    repo = coordinated._pull(ops, task)
    _mode(ops, task, "coordinator")
    _turn(ops, session, now - timedelta(minutes=30))  # the person's prompt
    _wrote(ops, task, session, repo, number=coordinated.NUMBER, at=now - timedelta(minutes=29))
    assert coordinated._sweep(ops, now - timedelta(minutes=28)) == 1
    [job] = coordinated._jobs(ops)
    ended = now - timedelta(minutes=29)
    if began:
        _session(ops, session, "working", now - timedelta(minutes=27), "platform_prompt")
        ended = now - timedelta(minutes=1)
        _session(ops, session, "idle", ended)
    assert coordinated._post(ops, job["id"], session).json() == {"state": "delivered"}
    [row] = [detail for actor, *_, detail in audit_rows(ops.desk, "task.mode_driver") if actor == "device"]
    assert (row.get("begun"), row.get("mid")) == (True if began else None, None)
    _report(ops, session, ended, "open")
    assert _decide(ops, _now(ops)) == {"ordered" if began else store.UNANSWERED: 1}
    assert len(_notices(ops)) == (1 if began else 0)


def test_a_changed_draft_without_an_instruction_of_a_person_is_left_to_the_hub(ops: Ops) -> None:
    """Without an instruction of a person every turn of the session is the platform's own: the hub's jobs lead it."""
    now = _now(ops)
    task, session = ops.session()
    _turn(ops, session, now - timedelta(minutes=2), "platform_prompt")
    _report(ops, session, now - timedelta(minutes=1))
    _pull(ops, task)
    _mode(ops, task, "coordinator")
    assert _decide(ops, now) == {store.UNANSWERED: 1}


def _pending(ops: Ops, session: str, now: datetime) -> bool:
    with transaction(ops.hub.pool) as connection:
        assert store.pending(connection, [], now) == set()
        return store.pending(connection, [UUID(str(uuid7())), UUID(session)], now) == {UUID(session)}


def test_a_case_is_pending_until_its_end_its_next_turn_or_the_bound(ops: Ops) -> None:
    now = _now(ops)
    _task, session, _ended = _case(ops)
    assert _pending(ops, session, now)  # not decided yet
    assert not _pending(ops, session, now + store.PENDING_MAX + timedelta(minutes=1))
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert _pending(ops, session, now)  # ordered, the continuation's turn has not begun
    [notice] = _notices(ops)
    assert _post(ops, notice["id"], session).json() == {"state": "delivered"}
    assert _pending(ops, session, now)  # delivered, its turn still unknown to the hub
    _session(ops, session, "working", now, "platform_prompt")
    assert not _pending(ops, session, now)
    # a case ended without a continuation
    task, resting, _ended = _case(ops)
    _mode(ops, task, "monitor")
    assert _decide(ops, _now(ops)) == {"monitor": 1}
    assert not _pending(ops, resting, now)
    # a session that never stopped early
    _task, other = ops.session()
    assert not _pending(ops, other, now)


def test_the_hubs_next_job_waits_for_the_continuation_of_an_early_stop(ops: Ops) -> None:
    """The device takes a job before a continuation, and either one makes the other obsolete: without the wait the
    review of a half-finished head was ordered before the session finished it. The hub ties the session to the pull
    request it wrote (ADR-3486), which it reads only while the hub leads the pull requests of the task's workgroup
    (`lead`). Without a case, with the switch off or after the continuation's turn the job is ordered as before."""
    lead(ops.desk)
    task, session, ended = _case(ops)
    repo = coordinated._pull(ops, task)
    _wrote(ops, task, session, repo, number=coordinated.NUMBER, at=ended - timedelta(minutes=1))
    _mode(ops, task, "coordinator")
    now = _now(ops)
    assert coordinated._sweep(ops, now) == 0
    assert coordinated._jobs(ops) == []
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert coordinated._sweep(ops, now) == 0  # ordered: the continuation comes first
    _continued(ops, session, now)
    assert coordinated._sweep(ops, now + timedelta(minutes=1)) == 1
    assert len(coordinated._jobs(ops)) == 1


@pytest.mark.parametrize("kind", ["hand_back", "conflict", "review_2"])
@pytest.mark.parametrize("other", [False, True], ids=["own-pull", "other-pull"])
def test_a_job_that_waits_for_no_turn_end_is_listed_after_the_continuation(ops: Ops, kind: str, other: bool) -> None:
    """Review 1 of #2683: a hand-back, an urgent job and a job ordered before the person's instruction do not wait for
    the end of the turn, and the device takes a job first. The hub lists none of them while the session's early stop may
    still be continued, and lists them again after the continuation's turn or with the switch off."""
    task, session, ended = _case(ops)
    _mode(ops, task, "coordinator")
    at = ended - timedelta(hours=1)
    order = machine.Order(id=UUID(str(uuid7())), kind=kind, head=coordinated.HEAD, at=at)
    if kind == "review_2":
        order = replace(order, run=2, records=True)
    state = machine.State(step="review_1", repo=REPO, number=NUMBER, head=coordinated.HEAD, order=order)
    kept = state.json(_now(ops))
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s AND mode = 'coordinator'",
        Jsonb({"others": {"other": kept}} if other else kept),
        task,
    )
    device = UUID(str(ops.device.id))

    def kinds() -> list[str]:
        answer = ops.fleet.client(ops.device).get("/v1/device/notices")
        assert answer.status_code == 200, answer.text
        return [item["kind"] for item in answer.json()["notices"]]

    assert kinds() == []  # not decided yet
    with transaction(ops.hub.pool) as connection:
        assert len(coordinator_notices.listed(connection, device, 10, _now(ops))) == 1  # the switch off: as before
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert kinds() == ["early_stop"]
    _continued(ops, session, _now(ops))
    assert kinds() == ["coordinator"]


def test_only_a_resting_session_under_the_switch_holds_the_next_job(ops: Ops) -> None:
    now = _now(ops)
    task, session, _ended = _case(ops)
    with transaction(ops.hub.pool) as connection:
        newest = coordinator.newest_main(connection, UUID(task))
        assert newest is not None
        assert str(newest[0]) == session
        assert coordinator.continuing(connection, newest, ON, now)
        for other, switches in (
            (None, ON),
            ((newest[0], "suspended", *newest[2:]), ON),
            (newest, OFF),
            (newest, None),
        ):
            assert not coordinator.continuing(connection, cast(Any, other), switches, now)


@pytest.mark.parametrize(
    ("handed", "outcome"),
    [
        ({"repo": REPO, "number": NUMBER}, "ordered"),
        ({"repo": REPO, "number": NUMBER + 1}, store.UNANSWERED),
    ],
    ids=["own-pull-handed-back", "another-pull-handed-back"],
)
def test_a_coordinator_task_is_left_to_its_jobs_only_while_the_hub_drives_its_pull_request(
    ops: Ops, handed: dict[str, Any], outcome: str
) -> None:
    """Review 1 of #2194 at d05281e: the coordinator mode is left alone only while its machine drives an open pull
    request of the task (its next job continues the session); after a hand-back with no open pull request driven the
    task gets the turn rules of a task without the mode (`coordinator.store.normal_turns`), as for the moved-target
    answer, and its early stop is continued like any other (images/harness/RULES.md says exactly that)."""
    task, _session, ended = _case(ops)
    _pull(ops, task)
    _mode(ops, task, "coordinator")
    _handed(ops, task, ended + timedelta(seconds=30))
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s AND mode = 'coordinator'",
        Jsonb({"others": {"link:1:" + "h" * 43: handed}}),
        task,
    )
    assert _decide(ops, _now(ops)) == {outcome: 1}
    assert len(_notices(ops)) == (1 if outcome == "ordered" else 0)


def test_a_coordinator_task_whose_draft_has_no_change_yet_is_continued(ops: Ops) -> None:
    """Review 1 of #2620: the machine gives a draft on its empty first commit no job, so an early stop before the first
    push is continued like that of any other task."""
    task, _session, _ended = _case(ops)
    _pull(ops, task)
    ops.desk.execute(
        "UPDATE hub.core_pull SET changed_files = 0, changed_files_head = head_sha WHERE org_id = %s", ops.desk.org
    )
    _mode(ops, task, "coordinator")
    assert _decide(ops, _now(ops)) == {"ordered": 1}
    assert len(_notices(ops)) == 1


VOLUME = {
    "tasks": 10_000,
    "devices": plans.DEVICES,
    "cases": 26_000,
    "transitions": 10_000,
    "moving": 250,
    "operations": 10_000,
    "listed": plans.LISTED,
}
"""The measured scene's volume (`test_earlystop_plan_timing.py`) as small as its plans allow: the last two hours must
hold clearly more undecided cases than one page (`store.SCAN_PAGE_LIMIT`), and the page must be cheaper by the index."""
SMALL_HOLDS, SMALL_AUDITS, SMALL_STEPS = 5_100, 20_000, 1_000
INDEXES = {**plans.INDEXES, "store._PROGRESS": ("operation_session",), "store._RUNNING": ("operation_session",)}
KEYS = {
    "audit_org_target_action_newest": ("(org_id = ", "(target_id = ", "(action = "),
    "audit_session_action": ("(session_id = ", "(action = "),
    "early_stop_event_decided": ("(case_id = ",),
    "early_stop_event_delivered": ("(case_id = ",),
    "early_stop_event_found": ("(ROW(at, id) > ",),
    "early_stop_event_pkey": ("(id = ",),
    "early_stop_event_session": ("(session_id = ", "(at >"),
    "early_stop_event_turn": ("(session_id = ", "(turn_seq > "),
    "operation_session": ("(session_id = ", "(created_at >"),
    "session_transition_idle": ("(session_id = ", "(at >"),
    "urgency_hold_open": ("(session_id = ",),
}
"""What the index condition of each index of `INDEXES` holds: by less of its key the index would still be named, but
give the rows of other sessions or cases too."""
OWN_OPERATIONS = (
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at)"
    " SELECT gen_random_uuid(), %(org)s, %(wg)s, md5('mt0')::uuid, md5('ms0')::uuid, %(device)s, %(owner)s,"
    " (ARRAY['github.commit', 'human.question', 'test.run', 'task.complete', 'review.verdict'])[1 + g %% 5],"
    " (ARRAY['succeeded', 'failed', 'rejected'])[1 + g %% 3], %(now)s - interval '3 days' + make_interval(secs => g)"
    " FROM generate_series(1, %(own_operations)s) g"
)
"""The long history of the measured session, all of it ended before its newest turn: 1,000 of the 11,000 operations,
every eleventh, are its own, so its values alone make a scan of the whole table look cheap (the measured scene of
`test_earlystop_timing.py` has such a history too)."""


def _filled(database: HubDatabase, now: datetime, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The rows of the measured scene at `VOLUME`, with their statistics; the measured IDs."""
    monkeypatch.setattr(plans, "HOLDS", SMALL_HOLDS)
    monkeypatch.setattr(plans, "audit_rows", lambda: SMALL_AUDITS)
    org, wg, owner, device = (str(uuid7()) for _ in range(4))
    values = {"org": org, "wg": wg, "owner": owner, "device": device, "now": now, **VOLUME}
    task, case = (UUID(hashlib.md5(name).hexdigest()) for name in (b"mt0", b"mc0"))
    sessions = [str(UUID(hashlib.md5(f"ms{index}".encode()).hexdigest())) for index in range(plans.LISTED)]
    with database.admin() as admin:
        for statement in plans._SEED:
            admin.execute(statement, values)
        plans.seed_holds_and_controls(
            admin,
            org=org,
            wg=wg,
            owner=owner,
            now=now,
            before=now - timedelta(hours=1),  # the measured sessions' turn began ten minutes ago
            prefixes=("s", "t"),
            sessions_count=VOLUME["tasks"],
            measured=sessions,
        )
        admin.execute(plans._OWN_STEPS, {**values, "steps": SMALL_STEPS})
        admin.execute(OWN_OPERATIONS, {**values, "own_operations": SMALL_STEPS})
        admin.execute(f"VACUUM ANALYZE {', '.join(plans._SEEDED)}")
    measured = {"session": UUID(sessions[0]), "task": task, "case": case, "sessions": sessions}
    return {"device": device, "org": org, **measured}


def test_every_read_of_the_check_names_its_index_in_its_generic_plan(
    migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the server keeps a generic plan for a prepared statement of the check, that plan still reads none of the
    large tables in a sequential scan and reads the statement's index (`INDEXES`) by its key (`KEYS`); both plans answer
    the same. So do the custom plans of the listing and of the reads that bound a session with a long history of
    operations. The job's read of undecided cases stops at one page, bounded by its index condition alone."""
    now = datetime.now().astimezone() - timedelta(seconds=1)
    ids = _filled(migrated_db, now, monkeypatch)
    statements = plans._statements(ids, now)
    assert set(INDEXES) <= set(statements)
    custom = {name: statements[name][1] for name in (*plans.CUSTOM, "store._ORDERED", "store._RUNNING")}
    # the whole history came after this time
    custom["store._PROGRESS"] = (ids["session"], now - timedelta(days=4), list(store.REFUSED))
    with (
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as default,
        migrated_db.connect(migrated_db.writer_role, autocommit=True) as forced,
    ):
        forced.execute("SET plan_cache_mode = force_generic_plan")
        for name, statement in plans.INSERTS.items():
            plan = _plan(forced, statement)
            assert not plans._SCANNED.search(plan), f"{name}\n{plan}"
        answered = {}
        for name, (statement, params) in statements.items():
            shown = [_plan(forced, statement)]
            if name in custom:
                rows = default.execute("EXPLAIN " + statement, custom[name]).fetchall()
                shown.append("\n".join(row[0] for row in rows))
            for plan in shown:
                assert not plans._SCANNED.search(plan), f"{name}\n{plan}"
                for index in INDEXES.get(name, ()):
                    assert index in plan, f"{name} does not name {index}\n{plan}"
                    # the line below each scan of the index is its condition
                    conditions = re.findall(rf" (?:using|on) {index}\b.*\n +Index Cond: (.*)", plan)
                    assert len(conditions) == plan.count(index), f"{name} reads all of {index}\n{plan}"
                    for condition in conditions:
                        assert all(part in condition for part in KEYS[index]), f"{name}, {index}\n{plan}"
            answered[name] = len(default.execute(statement, params).fetchall())
            assert len(forced.execute(statement, params, prepare=True).fetchall()) == answered[name], name
        # the read of the reported turn end finds exactly the turn end the measured case names
        assert answered["store._TURN_END"] == 1
        assert answered["notices._LISTED"] == plans.LISTED
        assert answered["store._PENDING"] == plans.LISTED  # each continuation is ordered and its turn has not begun
        assert answered["store._UNDECIDED"] == store.SCAN_PAGE_LIMIT
        listing = _plan(forced, statements["notices._LISTED"][0])
        assert any(index in listing for index in plans.DEVICE_INDEXES), listing
        statement, params = statements["store._UNDECIDED"]
        assert plans.UNDECIDED_COND in _plan(forced, statement)
        plans._one_page(default, statement, params, generic=False)
        plans._one_page(forced, statement, params, generic=True)
