"""U-HUB-supervision: the job `supervision.sweep` on the hub's own state and its wakes as notices of the kind
`supervision` (ADR-1490; `agent_hub.supervision`, `agent_hub.notices.supervision`), against a real PostgreSQL.

The first test reproduces the incident of 2026-12-17 (task 01a27edc, from its audit rows): a person's instruction at
16:20:23 asked to fix the conflicts of two activation drafts and to review and test both; the session pushed the app
draft at 16:20:46, opened the backend draft at 16:21:18, resolved its conflicts at 16:21:35 and pushed it at 16:22:06,
only commented on the obsolete draft it replaced, two feature pull requests of the task merged, and the turn ended
normally at 16:22:14 (`idle` without a reason) with the reviews of both drafts outstanding. Nothing woke the session
until a person wrote again at 16:31:41, and the task showed "waiting for the merge". Repository names, numbers and
heads are invented.
"""

from __future__ import annotations

import itertools
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub import features
from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.autofix.delivery import prompt_id
from agent_hub.crypto.ids import uuid7
from agent_hub.monitorops.notices import LIST_MAX
from agent_hub.notices import routes
from agent_hub.notices import supervision as notice_supervision
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.supervision import facts, jobs, rules, store, texts
from tests.platform.hub.monitor.test_monitor import _on
from tests.platform.hub.monitorops.test_notices import _insert, _orchestrator
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

APP, BACKEND = "invented-org/invented-app", "invented-org/invented-backend"
HEAD_APP, HEAD_BACKEND, HEAD_OLD, HEAD_MERGED = "a" * 40, "b" * 40, "c" * 40, "d" * 40
GRACE = rules.GRACE.total_seconds()
_COMMENTS = itertools.count(1)


@dataclass(frozen=True)
class Scene:
    """The incident's task: its session, the time of the person's instruction and the turn end."""

    task: str
    session: str
    person: datetime
    ended: datetime
    repos: dict[str, str]


def _now(ops: Ops) -> datetime:
    now: datetime = ops.desk.hub.clock()
    return now


def _advance(ops: Ops, seconds: float) -> None:
    ops.desk.hub.clock.advance(seconds)


def _sweep(ops: Ops, switches: features.Switches | None = None) -> int:
    """One pass with `switches`, by default the test hub's without `records_decide`: the reviews of these cases are
    review comments, which count only while it is off (`agent_hub.pulls.review_source`)."""
    if switches is None:
        every = ops.hub.app.state.hub.config.features
        switches = features.Switches(every.environment, every.on - {features.RECORDS_DECIDE})
    config = SimpleNamespace(features=switches)
    now = _now(ops)
    return jobs.sweep(SimpleNamespace(pool=ops.hub.pool, clock=lambda: now, config=config))


def _repo(ops: Ops, name: str) -> str:
    """The listed repository of the organization by its name, created the first time."""
    known = ops.desk.rows(
        "SELECT id::text FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL",
        ops.desk.org,
        name,
    )
    if known:
        return str(known[0][0])
    repo = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        repo,
        ops.desk.org,
        name,
    )
    return repo


def _pull(ops: Ops, repo: str, number: int, head: str, *, state: str = "open") -> None:
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Invented change', 'dev-one', true, %s, 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
        " false, %s, 'reconcile')",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        state,
        head,
        _now(ops),
    )


def _link(ops: Ops, repo: str, number: int, task: str, *, role: str | None, at: datetime) -> None:
    source = "title" if role is None else "operation"
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        task,
        None if role is None else str(uuid7()),
        role,
        source,
        at,
    )


def _read(ops: Ops) -> None:
    """A reconciliation of every repository of the organization completes now and finds no pull request whose state
    differs: what `agent_hub.pulls.store.write_repo` writes after its first page and `store.write_reconciled` after its
    last read (ADR-1137, ADR-1490). The rows of the pull requests keep their `read_at`, as the reader leaves an
    unchanged row alone."""
    ops.desk.execute(
        "UPDATE hub.core_repo SET read_at = %s, reconciled_at = %s, read_error = NULL, read_failure = NULL,"
        " read_failure_at = NULL WHERE org_id = %s",
        _now(ops),
        _now(ops),
        ops.desk.org,
    )


def _first_page(ops: Ops, scene: Scene) -> None:
    """A reconciliation after the turn end wrote its first page (`store.write_repo`: `read_at` now, the failures
    cleared) while a pull request whose state differs stays in its queue, because the rate guard refused the read
    (`throttled`) and the pass ended: the reconciliation did not complete, `reconciled_at` stays before the turn end."""
    ops.desk.execute(
        "UPDATE hub.core_repo SET read_at = %s, reconciled_at = %s, read_error = NULL, read_failure = NULL,"
        " read_failure_at = NULL WHERE org_id = %s",
        _now(ops),
        scene.ended - timedelta(seconds=1),
        ops.desk.org,
    )


def _push(ops: Ops, number: int, head: str) -> None:
    """The reader rewrites a pull request whose head moved (`agent_hub.pulls.store.write_pull`): a new `read_at`."""
    ops.desk.execute("UPDATE hub.core_pull SET head_sha = %s, read_at = %s WHERE number = %s", head, _now(ops), number)


def _review(ops: Ops, repo: str, number: int, run: int, result: str, *, head: str) -> None:
    defects = {"no_defect": 0, "defects": 2, "invalid": None}[result]
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'dev-two', %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        next(_COMMENTS),
        run,
        head,
        result,
        defects,
        _now(ops),
        _now(ops),
    )


def _person(ops: Ops, task: str) -> datetime:
    [(at,)] = ops.desk.rows("SELECT max(received_at) FROM hub.event WHERE task_id = %s AND kind = 'prompt'", task)
    return at  # type: ignore[no-any-return]


def _prompt(ops: Ops, task: str) -> datetime:
    response = ops.desk.prompt(ops.scene.writer, task)
    assert response.status_code == 200, response.text
    return _person(ops, task)


def _incident(ops: Ops, *, end: bool = True, end_reason: str | None = None, shift: int = 0) -> Scene:
    """The task of the incident up to the end of the instruction's turn (module docstring); `shift` moves the numbers
    of its pull requests, for a second task of the same organization."""
    task, session = ops.session()
    ops.desk.transition(session, "idle")  # the turn before the instruction
    _advance(ops, 5)
    person = _prompt(ops, task)
    ops.desk.transition(session, "working")  # the instruction's turn
    backend, app = _repo(ops, BACKEND), _repo(ops, APP)
    _pull(ops, app, 2184 + shift, HEAD_APP)
    _link(ops, app, 2184 + shift, task, role="resolved_conflicts", at=person - timedelta(seconds=8))
    _link(ops, app, 2184 + shift, task, role="pushed", at=person + timedelta(seconds=23))
    _pull(ops, backend, 7026 + shift, HEAD_BACKEND)
    for role, after in (("created", 55), ("resolved_conflicts", 72), ("pushed", 103)):
        _link(ops, backend, 7026 + shift, task, role=role, at=person + timedelta(seconds=after))
    _pull(ops, backend, 7024 + shift, HEAD_OLD)  # the obsolete draft #7026 replaced: only commented on
    _link(ops, backend, 7024 + shift, task, role="created", at=person - timedelta(hours=1))
    _link(ops, backend, 7024 + shift, task, role="commented", at=person + timedelta(seconds=72))
    _pull(ops, backend, 6979 + shift, HEAD_MERGED, state="merged")  # a feature pull request of the task that merged
    _link(ops, backend, 6979 + shift, task, role="pushed", at=person + timedelta(seconds=10))
    _advance(ops, 111)
    ended = _now(ops)
    if end:
        ops.desk.transition(session, "idle", end_reason)
        ended = _now(ops)
    _advance(ops, 30)
    _read(ops)
    return Scene(task, session, person, ended, {APP: app, BACKEND: backend})


def _rows(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    found: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT event, reason, session_id::text, jsonb_array_length(heads) FROM hub.task_supervision"
        " WHERE task_id = %s ORDER BY at, id",
        task,
    )
    return found


def _record(ops: Ops, task: str) -> tuple[str, str]:
    [(category, reason)] = ops.desk.rows("SELECT category, reason FROM hub.task_attention WHERE task_id = %s", task)
    return category, reason


def _notices(ops: Ops, device: Any = None) -> list[dict[str, Any]]:
    answer = ops.fleet.client(device or ops.device).get("/v1/device/notices")
    assert answer.status_code == 200, answer.text
    return [item for item in answer.json()["notices"] if item["kind"] == "supervision"]


WAITS_FOR_HOLDER = (
    "SELECT count(*) FROM pg_locks w JOIN pg_locks h ON h.pid = %s AND h.granted AND h.locktype = 'advisory'"
    " AND (w.database, w.classid, w.objid, w.objsubid) = (h.database, h.classid, h.objid, h.objsubid)"
    " WHERE NOT w.granted"
)
"""The waits for an advisory lock the backend of the parameter holds: of this test's own lock only, never one of
another test's database on the same server."""


def _post(ops: Ops, key: str, session: str, *, outcome: str = "delivered", covers: list[str] | None = None) -> Any:
    body = {"kind": "supervision", "outcome": outcome, "session_id": session, "covers": covers or [key]}
    return ops.fleet.client(ops.device).post(f"/v1/device/notices/{key}", json=body)


def _woken(ops: Ops, scene: Scene) -> dict[str, Any]:
    """The incident after the grace: the one wake, listed."""
    _advance(ops, GRACE)
    assert _sweep(ops) == 1
    [notice] = _notices(ops)
    return notice


def _deliver_and_stop(ops: Ops, scene: Scene, notice: dict[str, Any]) -> None:
    """The device hands the wake, the session works and stops again without changing a pull request."""
    response = _post(ops, notice["id"], scene.session)
    assert response.status_code == 200, response.text
    assert response.json() == {"state": "delivered"}
    _advance(ops, 1)
    ops.desk.transition(scene.session, "working", "platform_prompt")
    _advance(ops, 40)
    ops.desk.transition(scene.session, "idle")
    _advance(ops, GRACE)
    _read(ops)


def test_the_incident_wakes_the_session_once_for_both_changed_drafts(ops: Ops, published: MemoryPublisher) -> None:
    scene = _incident(ops)
    assert _record(ops, scene.task) == ("done", "idle")
    assert _sweep(ops) == 0  # within the grace after the turn end: nothing yet
    assert _rows(ops, scene.task) == []
    notice = _woken(ops, scene)
    assert _rows(ops, scene.task) == [("woken", None, scene.session, 2)]
    assert [str(item.audience.id) for item in published.items() if item.frame == NOTICE_HINT] == [str(ops.device.id)]
    assert notice["session_id"] == scene.session
    assert notice["line"] == texts.LINE
    assert notice["shared"] is True  # it may share its turn (ADR-5761)
    assert notice["covers"] == [notice["id"]]
    assert notice["prompt_id"] == str(prompt_id(_uuid(notice["id"]), _uuid(scene.session)))
    text = notice["text"]
    assert f"- {APP}#2184 at head {HEAD_APP[:8]}: Review 1 missing, Review 2 missing." in text
    assert f"- {BACKEND}#7026 at head {HEAD_BACKEND[:8]}: Review 1 missing, Review 2 missing." in text
    assert "#7024" not in text  # only commented on: no work
    assert "#6979" not in text  # merged: no work
    assert "say so in one sentence with the reason" in text
    assert _sweep(ops) == 0  # no duplicate wake
    assert len(_rows(ops, scene.task)) == 1
    [audit] = audit_rows(ops.desk, "task.supervision")  # checked against its detail contract
    assert (audit[0], audit[2], audit[3]) == ("hub", scene.task, {"event": "woken", "reason": None, "pulls": 2})
    assert _notices(ops, ops.scene.other_device) == []  # only the session's own device hands it


def _uuid(value: str) -> UUID:
    return UUID(value)


def test_a_wake_without_progress_is_escalated_once_and_the_next_instruction_lifts_it(ops: Ops) -> None:
    scene = _incident(ops)
    notice = _woken(ops, scene)
    _deliver_and_stop(ops, scene, notice)
    assert _post(ops, notice["id"], scene.session).json() == {"state": "delivered"}  # a repeated report
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "delivered"]
    delivered = [row for row in audit_rows(ops.desk, "task.supervision") if row[3]["event"] == "delivered"]
    assert [(row[0], str(row[1])) for row in delivered] == [("device", ops.device.id)]
    assert _notices(ops) == []
    assert _sweep(ops) == 0
    assert [row[:2] for row in _rows(ops, scene.task)] == [
        ("woken", None),
        ("delivered", None),
        ("escalated", "no_progress"),
    ]
    assert _record(ops, scene.task) == ("blocked", "pulls_unfinished")
    assert _sweep(ops) == 0  # escalated once: no wake, no second escalation
    assert len(_rows(ops, scene.task)) == 3
    _advance(ops, 5)
    _prompt(ops, scene.task)  # a person writes again: the escalation of the older instruction no longer shows
    assert _record(ops, scene.task) != ("blocked", "pulls_unfinished")


def test_a_wake_reported_delivered_only_after_its_turn_is_still_escalated(ops: Ops) -> None:
    """The device's report `delivered` failed (here a `503` of a held task row; a transport error is the same): the
    session took the prompt, worked and ended its turn normally, the wake was listed again and reported delivered only
    after that turn end. The report's late time is no bound of the turn: the case is escalated `no_progress`."""
    scene = _incident(ops)
    notice = _woken(ops, scene)
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (scene.task,))
        assert _post(ops, notice["id"], scene.session).status_code == 503  # the report fails
    _advance(ops, 1)
    ops.desk.transition(scene.session, "working", "platform_prompt")  # the guest took the prompt anyway
    _advance(ops, 40)
    ops.desk.transition(scene.session, "idle")  # and ended its turn normally without changing a pull request
    _advance(ops, 5)
    assert [item["id"] for item in _notices(ops)] == [notice["id"]]  # listed again: no delivery was reported
    assert _post(ops, notice["id"], scene.session).json() == {"state": "delivered"}  # the late report
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "delivered"]
    _advance(ops, GRACE)
    _read(ops)
    assert _sweep(ops) == 0
    assert [row[:2] for row in _rows(ops, scene.task)][-1] == ("escalated", "no_progress")
    assert _record(ops, scene.task) == ("blocked", "pulls_unfinished")


def test_a_delivery_reported_after_the_escalation_is_kept_and_never_escalates_again(ops: Ops) -> None:
    """The device listed the wake just before the sweep escalated it, and its report `delivered` committed after the
    escalation. The report is kept (E-66), but the escalation stays the task's newest row: the record stays
    `blocked/pulls_unfinished` and the next sweep writes no second escalation (ADR-1490 section 2)."""
    scene = _incident(ops)
    notice = _woken(ops, scene)
    _advance(ops, 1)
    ops.desk.transition(scene.session, "working", "platform_prompt")  # the guest took the prompt, not reported yet
    _advance(ops, 40)
    ops.desk.transition(scene.session, "idle")  # and ended its turn normally without changing a pull request
    _advance(ops, GRACE)
    _read(ops)
    assert _sweep(ops) == 0
    assert [row[:2] for row in _rows(ops, scene.task)] == [("woken", None), ("escalated", "no_progress")]
    assert _record(ops, scene.task) == ("blocked", "pulls_unfinished")
    assert _post(ops, notice["id"], scene.session).json() == {"state": "delivered"}  # the late report
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "escalated", "delivered"]
    assert _record(ops, scene.task) == ("blocked", "pulls_unfinished")
    assert _notices(ops) == []  # a delivered row never lists a wake again
    _advance(ops, 60)
    assert _sweep(ops) == 0
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "escalated", "delivered"]  # one escalation
    escalations = [row for row in audit_rows(ops.desk, "task.supervision") if row[3]["event"] == "escalated"]
    assert len(escalations) == 1
    assert _record(ops, scene.task) == ("blocked", "pulls_unfinished")
    for repo, number, head in ((APP, 2184, HEAD_APP), (BACKEND, 7026, HEAD_BACKEND)):
        for run in (1, 2):
            _review(ops, scene.repos[repo], number, run, "no_defect", head=head)
    _read(ops)
    assert _sweep(ops) == 0
    assert _rows(ops, scene.task)[-1][:3] == ("cleared", None, scene.session)  # cleared under the escalation's row
    assert _record(ops, scene.task) == ("done", "idle")


def test_finished_reviews_clear_the_escalation(ops: Ops) -> None:
    scene = _incident(ops)
    _deliver_and_stop(ops, scene, _woken(ops, scene))
    _sweep(ops)
    assert _record(ops, scene.task) == ("blocked", "pulls_unfinished")
    for repo, number, head in ((APP, 2184, HEAD_APP), (BACKEND, 7026, HEAD_BACKEND)):
        for run in (1, 2):
            _review(ops, scene.repos[repo], number, run, "no_defect", head=head)
    _read(ops)
    assert _sweep(ops) == 0
    assert _rows(ops, scene.task)[-1][:2] == ("cleared", None)
    assert _record(ops, scene.task) == ("done", "idle")
    assert _sweep(ops) == 0
    assert _rows(ops, scene.task)[-1][:2] == ("cleared", None)


def test_new_heads_get_a_second_wake_and_a_third_case_is_shown_to_people(ops: Ops) -> None:
    scene = _incident(ops)
    first = _woken(ops, scene)
    _post(ops, first["id"], scene.session)
    ops.desk.transition(scene.session, "working", "platform_prompt")
    _push(ops, 2184, "e" * 40)
    _link(ops, scene.repos[APP], 2184, scene.task, role="pushed", at=_now(ops))
    _advance(ops, 30)
    ops.desk.transition(scene.session, "idle")
    _advance(ops, GRACE)
    _read(ops)
    assert _sweep(ops) == 1  # a new head is progress: one more wake under the same instruction
    [second] = _notices(ops)
    assert f"{APP}#2184 at head eeeeeeee" in second["text"]
    _post(ops, second["id"], scene.session)
    ops.desk.transition(scene.session, "working", "platform_prompt")
    _push(ops, 2184, "f" * 40)
    _link(ops, scene.repos[APP], 2184, scene.task, role="pushed", at=_now(ops))
    _advance(ops, 30)
    ops.desk.transition(scene.session, "idle")
    _advance(ops, GRACE)
    _read(ops)
    assert _sweep(ops) == 0
    assert [row[:2] for row in _rows(ops, scene.task)][-1] == ("escalated", "limit")
    assert _record(ops, scene.task) == ("blocked", "pulls_unfinished")


def test_a_wake_that_is_never_delivered_is_shown_to_people_after_its_bound(ops: Ops) -> None:
    scene = _incident(ops)
    notice = _woken(ops, scene)
    held = _post(ops, notice["id"], scene.session, outcome="held")
    assert (held.status_code, held.json()) == (200, {"state": "open"})
    assert [item["id"] for item in _notices(ops)] == [notice["id"]]  # still listed
    _advance(ops, rules.DELIVERY_BOUND.total_seconds() - GRACE)
    assert _sweep(ops) == 0
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken"]
    _advance(ops, GRACE)
    _sweep(ops)
    assert _rows(ops, scene.task)[-1][:2] == ("escalated", "undelivered")
    assert _notices(ops) == []  # the escalation is the task's newest row: nothing is listed any more


def test_the_outcome_route_takes_only_the_sessions_own_wake(ops: Ops) -> None:
    scene = _incident(ops)
    notice = _woken(ops, scene)
    assert _post(ops, notice["id"], scene.session, covers=[str(uuid7())]).status_code == 400
    assert _post(ops, notice["id"], str(uuid7())).status_code == 404
    assert _post(ops, str(uuid7()), scene.session).status_code == 404
    refused = ops.fleet.client(ops.device).post(
        f"/v1/device/notices/{notice['id']}",
        json={
            "kind": "supervision",
            "outcome": "refused",
            "session_id": scene.session,
            "covers": [notice["id"]],
            "code": "guest_unsupported",
        },
    )
    assert (refused.status_code, refused.json()) == (200, {"state": "open"})
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken"]


def test_a_held_task_is_decided_by_the_next_pass_and_a_held_delivery_is_reported_again(ops: Ops) -> None:
    scene = _incident(ops)
    _advance(ops, GRACE)
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (scene.task,))
        with ops.hub.pool.connection() as connection, connection.transaction():
            assert store.step(connection, UUID(scene.task), _now(ops), Effects()) is None  # skipped, nothing waits
    assert _rows(ops, scene.task) == []
    assert _sweep(ops) == 1
    [notice] = _notices(ops)
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (scene.task,))
        busy = _post(ops, notice["id"], scene.session)
        assert (busy.status_code, busy.headers.get("retry-after")) == (503, "1")
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken"]
    assert _post(ops, notice["id"], scene.session).json() == {"state": "delivered"}


def _reported(ops: Ops, key: str, session: str, outcome: str) -> tuple[dict[str, Any], Any]:
    """The answer of the outcome in a transaction of its own, and that transaction's ID when it got one (a row it locked
    or wrote: its commit waits for a flush of the write-ahead log)."""
    wake, device = UUID(key), UUID(str(ops.device.id))
    with ops.hub.pool.connection() as connection, connection.transaction():
        answer = notice_supervision.outcome(
            connection, device, wake, outcome, session=UUID(session), covers=[wake], now=_now(ops)
        )
        [(xid,)] = connection.execute("SELECT pg_catalog.pg_current_xact_id_if_assigned()").fetchall()
    return answer, xid


def test_an_outcome_that_changes_nothing_takes_no_row_lock(ops: Ops) -> None:
    """ADR-1191: `held`, `refused` and a repeated `delivered` take neither the task's row nor write a row, so their
    transaction gets no transaction ID and its commit waits for no flush of the write-ahead log (staging run
    50334678209: the repeated `delivered` 278.4, 142.2 and 100.8 ms on GitHub's runners); only the first `delivered`
    takes the task's row and writes. A repeated report is answered while another transaction holds the task's row."""
    scene = _incident(ops)
    notice = _woken(ops, scene)
    assert _reported(ops, notice["id"], scene.session, "held") == ({"state": "open"}, None)
    assert _reported(ops, notice["id"], scene.session, "refused") == ({"state": "open"}, None)
    answer, xid = _reported(ops, notice["id"], scene.session, "delivered")
    assert (answer, xid is not None) == ({"state": "delivered"}, True)
    assert _reported(ops, notice["id"], scene.session, "delivered") == ({"state": "delivered"}, None)
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.task WHERE id = %s FOR UPDATE", (scene.task,))
        again = _post(ops, notice["id"], scene.session)
        assert (again.status_code, again.json()) == (200, {"state": "delivered"})  # no wait, no 503
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "delivered"]
    delivered = [row for row in audit_rows(ops.desk, "task.supervision") if row[3]["event"] == "delivered"]
    assert len(delivered) == 1


def test_a_second_report_of_a_delivery_waits_for_the_first_and_writes_nothing(ops: Ops) -> None:
    """The first `delivered` takes the task's row before it writes: a second report that read the wake undelivered
    while the first was not committed waits for the row and then finds the delivery - one row and one audit row."""
    scene = _incident(ops)
    notice = _woken(ops, scene)
    wake, session, device = UUID(notice["id"]), UUID(scene.session), UUID(str(ops.device.id))
    waiting = (
        "SELECT count(*) FROM pg_catalog.pg_stat_activity WHERE datname = pg_catalog.current_database()"
        " AND wait_event_type = 'Lock'"
    )
    answers: list[Any] = []
    with ops.hub.pool.connection() as first, first.transaction():
        answer = notice_supervision.outcome(
            first, device, wake, "delivered", session=session, covers=[wake], now=_now(ops)
        )
        assert answer == {"state": "delivered"}
        second = threading.Thread(target=lambda: answers.append(_post(ops, notice["id"], scene.session)))
        second.start()
        deadline = time.monotonic() + 10
        while ops.desk.rows(waiting) == [(0,)]:  # the second report waits for the task's row (within 50 ms)
            assert time.monotonic() < deadline
            if not second.is_alive():
                break
            time.sleep(0.002)
    second.join(timeout=30)
    [again] = answers
    # it waited for the first and found its delivery, or (past the route's 50 ms lock wait) answered busy
    assert (again.status_code, again.json() if again.status_code == 200 else None) in (
        (200, {"state": "delivered"}),
        (503, None),
    )
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "delivered"]
    delivered = [row for row in audit_rows(ops.desk, "task.supervision") if row[3]["event"] == "delivered"]
    assert len(delivered) == 1
    assert _post(ops, notice["id"], scene.session).json() == {"state": "delivered"}


def test_a_held_audit_lock_answers_the_delivery_busy_and_writes_nothing(ops: Ops) -> None:
    """Review 2 finding 8 of #1490: the audit row of `store.delivered` waits for the global audit lock as well; while
    another transaction holds it, the report answers `503` with `Retry-After` and writes nothing, as for a held task
    row, and the device's next report is taken. The pipeline's own `request.refused` row of the `503` waits for the
    audit lock in a transaction of its own (`agent_hub.http.writelog.settle`), so the holder lets it go once a wait
    for its lock has outlasted the route's 50 ms (60 ms): a route that still waited would then write and answer
    `200`."""
    scene = _incident(ops)
    notice = _woken(ops, scene)
    audits = len(audit_rows(ops.desk, "task.supervision"))
    answers: list[Any] = []
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        report = threading.Thread(target=lambda: answers.append(_post(ops, notice["id"], scene.session)))
        report.start()
        # held until a wait for the audit lock has lasted longer than the route's lock timeout (50 ms): only the
        # pipeline's `request.refused` row waits that long, so the route has answered busy by then. A fixed sleep of
        # one second made that wait a hub statement over the budget (`tests/platform/hub/statement_budget.py`).
        deadline = time.monotonic() + 10
        with ops.hub.pool.connection() as probe:
            while (
                probe.execute(
                    WAITS_FOR_HOLDER + " AND w.waitstart < clock_timestamp() - interval '60 milliseconds'",
                    (holder.info.backend_pid,),
                ).fetchone()
                or (0,)
            )[0] == 0:
                assert time.monotonic() < deadline, "no wait for the audit lock outlasted the route's lock timeout"
                time.sleep(0.002)
    report.join(timeout=30)
    [busy] = answers
    assert (busy.status_code, busy.headers.get("retry-after")) == (503, "1")
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken"]
    assert len(audit_rows(ops.desk, "task.supervision")) == audits
    assert _post(ops, notice["id"], scene.session).json() == {"state": "delivered"}
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "delivered"]


def test_a_cleared_escalation_is_not_escalated_again_when_its_case_comes_back(ops: Ops) -> None:
    """Review 2 finding 6 of #1490: woken, delivered, escalated, cleared; then newer reviews with defects at the same
    heads under the same instruction bring the same case back. One escalation per case: no second escalation, the
    attention record does not flip, and a clean result again clears nothing more; a new head is a new case."""
    scene = _incident(ops)
    _deliver_and_stop(ops, scene, _woken(ops, scene))
    assert _sweep(ops) == 0
    _advance(ops, 5)
    _reviewed(ops, scene)
    _read(ops)
    assert _sweep(ops) == 0
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "delivered", "escalated", "cleared"]
    assert _record(ops, scene.task) == ("done", "idle")
    for flip in range(2):
        _advance(ops, 5)
        result = "defects" if flip == 0 else "no_defect"
        for repo, number, head in ((APP, 2184, HEAD_APP), (BACKEND, 7026, HEAD_BACKEND)):
            _review(ops, scene.repos[repo], number, 1, result, head=head)
        _read(ops)
        assert _sweep(ops) == 0
        assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "delivered", "escalated", "cleared"]
        assert _record(ops, scene.task) == ("done", "idle")
    _advance(ops, 5)
    _review(ops, scene.repos[APP], 2184, 1, "defects", head=HEAD_APP)
    _push(ops, 7026, "e" * 40)  # a new head of the backend draft: a new case, the second wake of the instruction
    _link(ops, scene.repos[BACKEND], 7026, scene.task, role="pushed", at=_now(ops))
    _read(ops)
    assert _sweep(ops) == 1
    assert [row[0] for row in _rows(ops, scene.task)][-1] == "woken"


def _mergeable(ops: Ops, value: str, *, current: bool) -> None:
    """GitHub's stored answer for every pull request at its head: `current` false is the state after a push to the
    base (`agent_hub.pulls.handoff`) until GitHub answers again."""
    ops.desk.execute(
        "UPDATE hub.core_pull SET mergeable = %s, mergeable_head_sha = head_sha, mergeable_current = %s"
        " WHERE org_id = %s",
        value,
        current,
        ops.desk.org,
    )


def test_a_stored_conflict_that_is_not_current_holds_the_decision_until_github_answers(ops: Ops) -> None:
    """Review 2 finding 7 of #1490: a push to the base makes every stored answer not current; a conflict at the current
    head then holds the decision (no wake on a conflict ADR-608 and ADR-1088 own), a current conflict leaves the pull
    requests out, after `READ_BOUND` the stored conflict decides as a current one, and GitHub's clean answer wakes."""
    scene = _incident(ops)
    _advance(ops, GRACE)
    _read(ops)
    _mergeable(ops, "conflict", current=False)
    with ops.hub.pool.connection() as connection:
        found = facts.read(connection, UUID(scene.task), _now(ops))
    assert found is not None
    assert sorted((pull.number, pull.conflicted) for pull in found.pulls) == [(2184, True), (7026, True)]
    assert rules.case(found, _now(ops)) == rules.WAIT
    assert _sweep(ops) == 0
    assert _rows(ops, scene.task) == []
    _mergeable(ops, "conflict", current=True)  # GitHub answers: still in conflict
    assert _sweep(ops) == 0
    assert _rows(ops, scene.task) == []
    _mergeable(ops, "conflict", current=False)  # the base moved again
    _advance(ops, (scene.ended + rules.READ_BOUND - _now(ops)).total_seconds())
    _read(ops)
    assert _sweep(ops) == 0  # after the bound the stored conflict decides: still no wake
    assert _rows(ops, scene.task) == []
    _mergeable(ops, "clean", current=True)  # GitHub answers clean
    assert _sweep(ops) == 1
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken"]
    [notice] = _notices(ops)
    assert f"{APP}#2184" in notice["text"]
    assert f"{BACKEND}#7026" in notice["text"]


def _stop(ops: Ops, scene: Scene) -> None:
    response = ops.scene.writer.browser.post(f"/v1/sessions/{scene.session}/control", json={"action": "stop"})
    assert response.status_code == 200, response.text


def _question(ops: Ops, scene: Scene) -> None:
    ops.desk.transition(scene.session, "working")
    operation = ops.asked(scene.session)
    ops.finish(operation, "succeeded")
    ops.desk.transition(scene.session, "idle")


def _close(ops: Ops, scene: Scene) -> None:
    response = ops.scene.writer.browser.post(f"/v1/tasks/{scene.task}/close", json={})
    assert response.status_code == 200, response.text


def _pause(ops: Ops, scene: Scene) -> None:
    """A person's next instruction (for example "pause here"), answered without a change of a pull request."""
    _prompt(ops, scene.task)
    ops.desk.transition(scene.session, "working")
    _advance(ops, 10)
    ops.desk.transition(scene.session, "idle")


def _waiting_prompt(ops: Ops, scene: Scene) -> None:
    _prompt(ops, scene.task)  # not delivered yet: the person comes first


def _reviewed(ops: Ops, scene: Scene) -> None:
    for repo, number, head in ((APP, 2184, HEAD_APP), (BACKEND, 7026, HEAD_BACKEND)):
        for run in (1, 2):
            _review(ops, scene.repos[repo], number, run, "no_defect", head=head)


def _conflict(ops: Ops, scene: Scene) -> None:
    ops.desk.execute(
        "UPDATE hub.core_pull SET mergeable = 'conflict', mergeable_head_sha = head_sha, mergeable_current = true"
        " WHERE org_id = %s",
        ops.desk.org,
    )


def _coordinator(ops: Ops, scene: Scene) -> None:
    response = ops.scene.writer.browser.put(f"/v1/tasks/{scene.task}/modes/coordinator", json={})
    assert response.status_code == 200, response.text


def _coordinator_of_another_task(ops: Ops, scene: Scene) -> None:
    """The hub drives both pull requests for another task, which their titles name: its session gets the jobs."""
    other, _session = ops.session()
    for name, number in ((APP, 2184), (BACKEND, 7026)):
        _link(ops, scene.repos[name], number, other, role=None, at=_now(ops))
    response = ops.scene.writer.browser.put(f"/v1/tasks/{other}/modes/coordinator", json={})
    assert response.status_code == 200, response.text


def _running(ops: Ops, scene: Scene) -> None:
    ops.desk.transition(scene.session, "working")
    ops.decide(scene.session, "github.get_checks")  # an operation of the task still runs after the turn
    ops.desk.transition(scene.session, "idle")


def _unread(ops: Ops, scene: Scene) -> None:
    """The reader has not reconciled the repositories since the turn end (its interval has not come yet)."""
    before = scene.ended - timedelta(seconds=1)
    ops.desk.execute(
        "UPDATE hub.core_repo SET read_at = %s, reconciled_at = %s WHERE org_id = %s", before, before, ops.desk.org
    )


def _read_failed(ops: Ops, scene: Scene) -> None:
    """A reconciliation after the turn end started and failed (`agent_hub.pulls.store.set_read_failure`): the time of
    the last success may be fresh, but the read did not finish."""
    ops.desk.execute(
        "UPDATE hub.core_repo SET read_failure = 'unavailable', read_failure_at = %s WHERE org_id = %s",
        _now(ops),
        ops.desk.org,
    )


def _read_refused(ops: Ops, scene: Scene) -> None:
    """GitHub does not let the App read the repositories (`agent_hub.pulls.store.set_read_error` writes `read_at`)."""
    ops.desk.execute(
        "UPDATE hub.core_repo SET read_error = 'forbidden', read_at = %s WHERE org_id = %s", _now(ops), ops.desk.org
    )


UNREAD = {
    "state_not_read_since_the_turn_end": _unread,
    "reconciliation_ended_after_its_first_page": _first_page,
    "reconciliation_failed": _read_failed,
    "reconciliation_refused": _read_refused,
}
NEGATIVE = {
    "stopped_by_a_person": _stop,
    "open_question": _question,
    "closed_task": _close,
    "intentional_pause": _pause,
    "person_prompt_waits": _waiting_prompt,
    "reviews_done": _reviewed,
    "conflict_told_elsewhere": _conflict,
    "coordinator_mode": _coordinator,
    "coordinator_mode_of_another_task": _coordinator_of_another_task,
    "operation_runs": _running,
    **UNREAD,
}


@pytest.mark.parametrize("case", sorted(NEGATIVE))
def test_no_wake_where_a_person_or_another_rule_decides(ops: Ops, case: str) -> None:
    scene = _incident(ops)
    NEGATIVE[case](ops, scene)
    _advance(ops, GRACE)
    if case not in UNREAD:
        _read(ops)
    assert _sweep(ops) == 0
    assert _rows(ops, scene.task) == []
    assert _notices(ops) == []


def test_an_unchanged_draft_is_read_by_the_reconciliation_of_its_repository(ops: Ops) -> None:
    """The regression of the third review of #1490: the reader rewrites a pull request's row only when its state
    differs, so the unreviewed drafts of the incident keep a `read_at` before the turn end. The repository's successful
    reconciliation after the turn end is the read: the session is woken."""
    scene = _incident(ops)
    _advance(ops, GRACE)
    _read(ops)
    pulls = ops.desk.rows("SELECT max(read_at) FROM hub.core_pull WHERE org_id = %s", ops.desk.org)
    assert pulls[0][0] < scene.ended  # no row was written since the turn end
    assert _sweep(ops) == 1
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken"]


def _review2(ops: Ops, repo: str, number: int, *, head: str, model: str | None, read: bool) -> None:
    """A clean Review 2 comment of the head as the reader keeps it with its model (`model_read`: the model was read)."""
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, comment_id, run, head_sha, result, defects, model,"
        " model_read, author, at, read_at) VALUES (%s, %s, %s, %s, %s, 2, %s, 'no_defect', 0, %s, %s, 'dev-two', %s,"
        " %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        next(_COMMENTS),
        head,
        model,
        read,
        _now(ops),
        _now(ops),
    )


def test_only_a_newest_review_2_of_the_policy_s_model_finishes_a_head(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #1947 on ea74672f, through `facts.read` on the stored rows: where the policy names the model of
    Review 2 for the base, a newest valid Review 2 of another model leaves the head unfinished, one whose model was
    never read leaves the pull request unread (no case on data not read yet), and one of the model finishes it."""
    from agent_hub.coordinator import texts as coordinator_texts  # noqa: PLC0415 - the policy reader of the facts

    monkeypatch.setattr(coordinator_texts, "review2_model", lambda repo, base: "model-a" if base == "develop" else None)
    scene = _incident(ops)
    for repo, number, head in ((APP, 2184, HEAD_APP), (BACKEND, 7026, HEAD_BACKEND)):
        _review(ops, scene.repos[repo], number, 1, "no_defect", head=head)
    _review2(ops, scene.repos[APP], 2184, head=HEAD_APP, model="model-b", read=True)
    _review2(ops, scene.repos[BACKEND], 7026, head=HEAD_BACKEND, model="model-a", read=True)

    def read() -> tuple[dict[int, str | None], bool]:
        with ops.hub.pool.connection() as connection:
            found = facts.read(connection, UUID(scene.task), _now(ops))
        assert found is not None
        return {pull.number: pull.review2 for pull in found.pulls}, found.unread

    assert read() == ({2184: None, 7026: "no_defect"}, False)  # another model: the app head stays unfinished
    _advance(ops, 1)
    _review2(ops, scene.repos[APP], 2184, head=HEAD_APP, model=None, read=False)  # newest, written before the column
    assert read() == ({2184: None, 7026: "no_defect"}, True)  # its model is unknown: the pull request is unread
    ops.desk.execute("UPDATE hub.core_review SET model = 'model-a', model_read = true WHERE run = 2 AND NOT model_read")
    assert read() == ({2184: "no_defect", 7026: "no_defect"}, False)  # the newest of the model counts


def _recorded(ops: Ops, repo: str, number: int, run: int, *, head: str) -> None:
    """A clean review record of the run at `head` with its review row, as `agent_hub.records.store.decide_review` writes
    it (`record_id`, no comment)."""
    record = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) VALUES (%s, %s, gen_random_uuid(), %s, %s, 'review', %s,"
        " gen_random_uuid(), gen_random_uuid(), %s, %s, 1, ARRAY['model-one'], 0, 0, 0)",
        record,
        ops.desk.org,
        repo,
        number,
        head,
        _now(ops),
        run,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author,"
        " at, read_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'no_defect', 0, 'dev-two', %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        record,
        run,
        head,
        _now(ops),
        _now(ops),
    )


def test_the_reviews_of_a_head_are_those_of_the_source_the_switch_counts(ops: Ops) -> None:
    """docs/platform/pull-request-records.md, "With the record deciding": while `records_decide` is on (`facts.read`'s
    `records`) the clean review comments of a head parsed before the activation are history and finish nothing, its
    review records finish it; after the way back the records' rows count for nothing and the comments decide again
    (`review_source.row`), and the sweep reads the switch from its features."""
    scene = _incident(ops)
    for run in (1, 2):
        _review(ops, scene.repos[APP], 2184, run, "no_defect", head=HEAD_APP)  # comments, before the activation
        _recorded(ops, scene.repos[BACKEND], 7026, run, head=HEAD_BACKEND)  # records, before the way back

    def read(records: bool) -> dict[int, tuple[str | None, str | None]]:
        with ops.hub.pool.connection() as connection:
            found = facts.read(connection, UUID(scene.task), _now(ops), records=records)
        assert found is not None
        return {pull.number: (pull.review1, pull.review2) for pull in found.pulls}

    clean, none = ("no_defect", "no_defect"), (None, None)
    assert read(records=True) == {2184: none, 7026: clean}
    assert read(records=False) == {2184: clean, 7026: none}
    every = ops.hub.app.state.hub.config.features
    assert every.enabled(features.RECORDS_DECIDE)
    _advance(ops, GRACE)
    assert _sweep(ops, every) == 1  # on: the app's head is not reviewed - a case of one pull request, and its wake
    assert _rows(ops, scene.task) == [("woken", None, scene.session, 1)]
    [notice] = _notices(ops)
    assert f"{APP}#2184 at head {HEAD_APP[:8]}: Review 1 missing, Review 2 missing." in notice["text"]
    assert f"{BACKEND}#7026" not in notice["text"]


def test_a_reconciliation_that_stopped_after_its_first_page_is_no_read_and_the_completed_one_is(ops: Ops) -> None:
    """Review 1 finding 1 of #1490: the reader writes `hub.core_repo.read_at` with the repository's facts after the
    first page, and a hold of the rate guard can end the pass with the pull requests whose state differs still queued.
    That is no read of the pull requests (no wake from an old head or old reviews); the completed reconciliation
    (`reconciled_at` since the turn end) is."""
    scene = _incident(ops)
    _advance(ops, GRACE)
    _first_page(ops, scene)
    assert _sweep(ops) == 0
    assert _rows(ops, scene.task) == []
    with ops.hub.pool.connection() as connection:
        found = facts.read(connection, UUID(scene.task), _now(ops))
    assert found is not None
    assert found.unread
    _advance(ops, 60)
    _read(ops)  # the next pass completes the reconciliation
    assert _sweep(ops) == 1
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken"]


def test_a_wake_whose_case_resolved_is_ended_listed_no_more_and_leaves_the_candidates(ops: Ops) -> None:
    """Review 1 finding 2 of #1490: the reviews exist before the device handed the wake. The sweep ends the wake with
    one `resolved` row (audited, the attention record untouched), the wake is no longer listed at the next turn end,
    and after `LOOKBACK` the task is no candidate any more; the same heads under the same instruction are never woken
    again, a new head is."""
    scene = _incident(ops)
    notice = _woken(ops, scene)
    _reviewed(ops, scene)
    _read(ops)
    assert _sweep(ops) == 0
    assert [row[:3] for row in _rows(ops, scene.task)] == [
        ("woken", None, scene.session),
        ("resolved", None, scene.session),
    ]
    ended = [row for row in audit_rows(ops.desk, "task.supervision") if row[3]["event"] == "resolved"]
    assert [(row[0], row[2], row[3]) for row in ended] == [
        ("hub", scene.task, {"event": "resolved", "reason": None, "pulls": 0})
    ]
    assert _record(ops, scene.task) == ("done", "idle")
    ops.desk.transition(scene.session, "working")
    ops.desk.transition(scene.session, "idle")  # a later turn end: the ended wake is not handed
    assert _notices(ops) == []
    assert _post(ops, notice["id"], scene.session).json() == {"state": "delivered"}  # a late report is still kept
    assert _sweep(ops) == 0
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "resolved", "delivered"]
    _advance(ops, store.LOOKBACK.total_seconds() + 60)
    with ops.hub.pool.connection() as connection:
        assert UUID(scene.task) not in store.candidates(connection, 100, _now(ops))
    # newer reviews with defects at the same heads: the same heads under the same instruction, no second wake
    for repo, number, head in ((APP, 2184, HEAD_APP), (BACKEND, 7026, HEAD_BACKEND)):
        _review(ops, scene.repos[repo], number, 1, "defects", head=head)
    _read(ops)
    assert _sweep(ops) == 0
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "resolved", "delivered"]
    with ops.hub.pool.connection() as connection, connection.transaction():
        assert store.step(connection, UUID(scene.task), _now(ops), Effects()) is None
    # a new head is new work: one wake
    _push(ops, 2184, "e" * 40)
    _link(ops, scene.repos[APP], 2184, scene.task, role="pushed", at=_now(ops))
    _read(ops)
    assert _sweep(ops) == 1
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken", "resolved", "delivered", "woken"]
    [second] = _notices(ops)
    assert f"{APP}#2184 at head eeeeeeee" in second["text"]


@pytest.mark.parametrize("case", sorted(UNREAD))
def test_an_unread_state_holds_the_decision_only_until_its_bound(ops: Ops, case: str) -> None:
    """A reader that is not configured, failing or refused never holds the task silently for good: after
    `READ_BOUND` the stored state decides (ADR-1490 section 2)."""
    scene = _incident(ops)
    _advance(ops, GRACE)
    UNREAD[case](ops, scene)
    _advance(ops, (scene.ended + rules.READ_BOUND - _now(ops)).total_seconds() - 1)
    assert _sweep(ops) == 0
    _advance(ops, 1)
    assert _sweep(ops) == 1
    assert [row[0] for row in _rows(ops, scene.task)] == ["woken"]


def test_an_interrupt_of_a_person_ends_the_supervision_of_that_turn(ops: Ops) -> None:
    scene = _incident(ops, end=False)
    response = ops.scene.writer.browser.post(f"/v1/sessions/{scene.session}/control", json={"action": "interrupt"})
    assert response.status_code == 200, response.text
    ops.desk.transition(scene.session, "idle")
    _advance(ops, GRACE)
    _read(ops)
    assert _sweep(ops) == 0
    assert _rows(ops, scene.task) == []


def test_a_turn_ended_for_credit_is_no_normal_turn_end(ops: Ops) -> None:
    scene = _incident(ops, end_reason="credit_exhausted")
    _advance(ops, GRACE)
    _read(ops)
    assert _sweep(ops) == 0
    assert _rows(ops, scene.task) == []


def test_a_turn_the_model_provider_refused_is_a_turn_end_the_supervision_wakes_after(ops: Ops) -> None:
    """ADR-4581: the runner now names the class of a refused turn as the reason of its `idle`. Before, such a turn
    ended without a reason and the supervision woke the task; it still does, under the record
    `needs_decision/model_refused`."""
    scene = _incident(ops, end_reason="model_billing_error")
    assert _record(ops, scene.task) == ("needs_decision", "model_refused")
    assert _sweep(ops) == 0  # within the grace after the turn end: nothing yet
    _woken(ops, scene)
    assert _rows(ops, scene.task) == [("woken", None, scene.session, 2)]


def test_links_the_task_only_read_or_commented_are_no_work(ops: Ops) -> None:
    task, session = ops.session()
    ops.desk.transition(session, "idle")
    _advance(ops, 5)
    person = _prompt(ops, task)
    ops.desk.transition(session, "working")
    repo = _repo(ops, BACKEND)
    _pull(ops, repo, 7024, HEAD_OLD)
    _link(ops, repo, 7024, task, role="created", at=person - timedelta(hours=1))  # its own draft, changed before
    for role in ("read", "commented", "reviewed"):
        _link(ops, repo, 7024, task, role=role, at=person + timedelta(seconds=5))
    _link(ops, repo, 7024, task, role=None, at=person + timedelta(seconds=6))  # a link by the title
    ops.desk.transition(session, "idle")
    _advance(ops, GRACE + 30)
    _read(ops)
    assert _sweep(ops) == 0
    assert _rows(ops, task) == []


def test_a_repository_read_only_for_the_overview_is_not_supervised(ops: Ops) -> None:
    """ADR-1516: a repository moved from the core list into the overview setting (`coordinated` false) keeps its task
    links (E-66), but no coordination of A38 takes it - the guard of ADR-1517 neither: the supervision names only the
    pull requests of coordinated repositories, and none at all when no coordinated one is left."""
    scene = _incident(ops)
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", scene.repos[APP])
    _advance(ops, GRACE)
    _read(ops)  # the reader reconciles a repository of the overview too: its mark alone makes nothing supervised
    with ops.hub.pool.connection() as connection:
        found = facts.read(connection, UUID(scene.task), _now(ops))
    assert found is not None
    assert [pull.number for pull in found.pulls] == [7026]
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", scene.repos[BACKEND])
    assert _sweep(ops) == 0
    assert _rows(ops, scene.task) == []
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = true WHERE id = %s", scene.repos[BACKEND])
    assert _sweep(ops) == 1
    [notice] = _notices(ops)
    assert f"{BACKEND}#7026" in notice["text"]
    assert f"{APP}#2184" not in notice["text"]


def test_the_facts_of_an_unknown_task_and_of_a_task_no_person_wrote_to(ops: Ops) -> None:
    task, _session = ops.session()  # started without a prompt event: no input of a person
    with ops.hub.pool.connection() as connection:
        assert facts.read(connection, UUID(str(uuid7())), _now(ops)) is None
        found = facts.read(connection, UUID(task), _now(ops))
    assert found is not None
    assert (found.person_at, found.pulls, found.unread) == (None, (), False)
    assert rules.case(found, _now(ops)) == rules.RESOLVED


def test_the_switch_off_reads_and_writes_nothing(ops: Ops) -> None:
    scene = _incident(ops)
    _advance(ops, GRACE)
    assert _sweep(ops, features.Switches("stg")) == 0
    assert _rows(ops, scene.task) == []


def test_a_failing_task_does_not_stop_the_pass(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    first = _incident(ops)
    second = _incident(ops, shift=1)
    _advance(ops, GRACE)
    original = store.step

    def step(connection: Any, task_id: Any, now: datetime, effects: Any, **switches: bool) -> Any:
        if str(task_id) == first.task:
            raise RuntimeError("invented failure")
        return original(connection, task_id, now, effects, **switches)

    monkeypatch.setattr(store, "step", step)
    assert _sweep(ops) == 1
    assert _rows(ops, first.task) == []
    assert [row[0] for row in _rows(ops, second.task)] == ["woken"]


def test_one_answer_holds_at_most_the_list_s_maximum_and_the_rest_follow(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wakes take the room the monitor's prompt leaves of `LIST_MAX`, the bound of the contract
    (`contracts/api/device-notices.response.json`); the rest is listed once these are delivered."""
    assert vars(routes)["LIST_MAX"] == LIST_MAX == 100  # the route's own name, which is lowered below
    for index in range(3):
        _incident(ops, shift=10 * (index + 1))
    _advance(ops, GRACE)
    assert _sweep(ops) == 3
    monitored, _session_id = _on(ops)
    _orchestrator(ops)
    _insert(ops, monitored, "degraded", _now(ops))
    monkeypatch.setattr(routes, "LIST_MAX", 3)

    def answer() -> list[dict[str, Any]]:
        response = ops.fleet.client(ops.device).get("/v1/device/notices")
        assert response.status_code == 200, response.text
        return list(response.json()["notices"])

    listed = answer()
    assert [item["kind"] for item in listed] == ["monitor", "supervision", "supervision"]
    for item in listed[1:]:
        assert _post(ops, item["id"], item["session_id"]).json() == {"state": "delivered"}
    rest = answer()
    assert [item["kind"] for item in rest] == ["monitor", "supervision"]
    assert rest[1]["id"] not in {item["id"] for item in listed}
