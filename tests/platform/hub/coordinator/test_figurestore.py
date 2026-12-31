"""U-HUB-coordinator: the figures of the pull request process asked for by the route and computed by the job
(`agent_hub.coordinator.figurestore`), against a real PostgreSQL: a small invented history of a task with the mode and
one without it, who may ask, and how a question waits, is kept and fails."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.coordinator import figurestore
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.coordinator.test_coordinator import NUMBER, REPO, _helper, _now, _on, _pull, _review
from tests.platform.hub.operations.support import Ops

EMPTY, FIRST, SECOND = "0" * 40, "a" * 40, "b" * 40
GITHUB = 4711


def _path(ops: Ops, wg: str | None = None) -> str:
    return f"/v1/workgroups/{wg or ops.desk.wg}/coordinator-figures"


def _period(ops: Ops) -> tuple[datetime, datetime]:
    """A day that ended an hour ago."""
    until = _now(ops).replace(microsecond=0) - timedelta(hours=1)
    return until - timedelta(days=1), until


def _ask(ops: Ops, tasks: list[str], *, actor: Any = None, wg: str | None = None, **changes: Any) -> tuple[int, Any]:
    since, until = _period(ops)
    body = {"tasks": tasks, "since": format_time(since), "until": format_time(until)} | changes
    return error((actor or ops.scene.reader).browser.post(_path(ops, wg), json=body, extensions=NOT_CONTRACT))


def _context(ops: Ops, now: datetime | None = None) -> Any:
    return SimpleNamespace(pool=ops.hub.pool, clock=lambda: now or _now(ops))


def _audit(ops: Ops, task: str, at: datetime, action: str, **detail: Any) -> None:
    device = detail.pop("device", False)
    row = AuditRow(
        at=at,
        actor_kind="device" if device else "hub",
        actor_id=UUID(ops.device.id) if device else None,
        action=action,
        result="ok",
        org_id=UUID(ops.desk.org),
        wg_id=UUID(ops.desk.wg),
        task_id=UUID(task),
        detail=detail,
    )
    with transaction(ops.hub.pool) as connection:
        append_audit(connection, row)


def _change(ops: Ops, repo: str, number: int, at: datetime, kind: str, *values: str) -> None:
    before, after = values or (None, None)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, from_value, to_value, cause)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'reconcile')",
        str(uuid7()),
        ops.desk.org,
        repo,
        number,
        at,
        kind,
        before,
        after,
    )


def _check(ops: Ops, repo: str, head: str, began: datetime, ended: datetime) -> None:
    ops.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, workflow, name, status, conclusion,"
        " github_id, started_at, completed_at, read_at) VALUES (%s, %s, %s, %s, 'check_run', 'ci', 'ci', 'completed',"
        " 'success', 1, %s, %s, %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        head,
        began,
        ended,
        ended,
    )


def _dispatched(ops: Ops, head: str, at: datetime) -> None:
    ops.desk.execute(
        "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id, status,"
        " conclusion, linked_numbers, created_at, fact_digest, seq, as_of, written_at, source, owner, event)"
        " VALUES (%s, %s, %s, 1, '.github/workflows/ci.yml', 1, 'completed', 'success', '{}', %s, sha256('x'), 1, %s,"
        " %s, 'delivery', %s, 'workflow_dispatch')",
        9001,
        GITHUB,
        head,
        at,
        at,
        at,
        REPO.split("/", maxsplit=1)[0],
    )


def _led(ops: Ops, since: datetime) -> tuple[str, str]:
    """A task with the mode: published after 10 minutes, a doubled job, merged after 110 without a Review 2."""

    def at(minutes: float) -> datetime:
        return since + timedelta(minutes=minutes)

    task, session = _on(ops)
    repo = _pull(ops, task, created_at=at(0), head_sha=SECOND, state="merged", merged_at=at(110), closed_at=at(110))
    ops.desk.execute("UPDATE hub.core_repo SET github_id = %s WHERE id = %s", GITHUB, repo)
    _change(ops, repo, NUMBER, at(10), "head", EMPTY, FIRST)
    _change(ops, repo, NUMBER, at(60), "head", FIRST, SECOND)
    _change(ops, repo, NUMBER, at(110), "merged")
    first, second = _helper(ops, session, at(12), state="stopped"), _helper(ops, session, at(62), state="stopped")
    _review(ops, repo, 1, "defects", comment=None, at=at(40), head=FIRST, record=(task, first))
    _review(ops, repo, 1, "no_defect", comment=None, at=at(80), head=SECOND, record=(task, second))
    _check(ops, repo, SECOND, at(81), at(95))
    _dispatched(ops, SECOND, at(81))
    rows: list[tuple[float, dict[str, Any]]] = [
        (10, {"step": "review_1", "job": "review_1", "head": FIRST}),
        (40, {"step": "review_1", "job": "fix_review", "head": FIRST}),
        (60, {"step": "review_1", "job": "review_1", "head": SECOND}),
        (65, {"step": "review_1", "job": "review_1", "head": SECOND}),
        (80, {"step": "review_2", "job": "review_2", "head": SECOND}),
        (95, {"step": "checks"}),
    ]
    for minutes, detail in rows:
        _audit(ops, task, at(minutes), "task.mode_driver", mode="coordinator", **detail)
    _audit(ops, task, at(11), "task.mode_driver", mode="coordinator", step="review_1", mid=True, device=True)
    wait = {"source": "session", "lane": "read", "identity": None, "resource": None, "held": 2, "seconds": 30}
    _audit(ops, task, at(50), "github.quota_wait", **wait)
    ops.desk.execute("UPDATE hub.session SET created_at = %s WHERE id = %s", at(-60), session)
    ops.desk.execute(
        "INSERT INTO hub.session_transition (session_id, seq, state, at, received_at) VALUES (%s, 1000, 'working', %s,"
        " %s)",
        session,
        at(5),
        at(5),
    )
    return task, repo


def _alone(ops: Ops, repo: str, since: datetime) -> str:
    """A task without the mode: a Review 1 by a comment after 30 minutes, still open."""
    task, _session = ops.session()
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at) VALUES (%s, %s, %s, 42, %s,"
        " 'title', %s)",
        str(uuid7()),
        ops.desk.org,
        repo,
        task,
        since,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 42,"
        " 'Another invented change', 'dev-one', true, 'open', 'develop', 'other', %s, %s, now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        str(uuid7()),
        ops.desk.org,
        repo,
        FIRST,
        since,
    )
    _review(ops, repo, 1, "no_defect", comment=77, at=since + timedelta(minutes=30), head=FIRST, number=42)
    return task


def test_the_figures_of_a_history_with_and_without_the_mode(ops: Ops) -> None:
    since, until = _period(ops)
    led, repo = _led(ops, since)
    alone = _alone(ops, repo, since)
    ops.desk.execute(
        "INSERT INTO hub.github_budget_hour (identity, resource, hour, rate_limit, remaining_min, held_write,"
        " held_read, held_background, longest_write, longest_read, longest_background) VALUES ('installation:1',"
        " 'core', %s, 5000, 0, 1, 2, 0, 5, 70, 0)",
        since.replace(minute=0, second=0),
    )
    status, asked = _ask(ops, [led, alone])
    assert (status, asked["state"], asked["computed_at"], asked["figures"]) == (200, "computing", None, None)
    assert _ask(ops, [alone, led, led])[1] == asked  # the same question waits once
    assert ops.desk.rows("SELECT count(*) FROM hub.coordinator_figures") == [(1,)]
    assert figurestore.run_pass(_context(ops)) == 1
    body = {"tasks": [led, alone], "since": format_time(since), "until": format_time(until)}
    answer = ops.scene.reader.browser.post(_path(ops), json=body).json()  # its form is the contract's
    assert (answer["state"], answer["asked_at"]) == ("computed", asked["asked_at"])
    assert answer["computed_at"] is not None
    found = answer["figures"]
    mode, no_mode = found["mode"]["figures"], found["no_mode"]["figures"]
    assert {name: (figure["count"], figure["max"], figure["not_measured"]) for name, figure in mode.items()} == {
        "review_start": (1, 120, None),
        "merge": (1, 6000, None),
        "fix_merge": (1, 3000, None),
        "waits": (1, 900, None),  # after the step without a job or a reason
        "doubled": (1, None, None),
        "skipped": (1, None, None),
        "lost": (0, None, None),
        "jobs_at_once": (5, 1, None),
        "jobs_told_again": (0, None, None),
        "sessions_replaced": (0, None, None),
        "prompts": (2, 2, None),
        "github_waits": (2, 30, None),
    }
    assert (no_mode["review_start"]["not_measured"], no_mode["merge"]["not_measured"]) == ("not_stored", "no_merge")
    assert (no_mode["waits"]["count"], no_mode["lost"]["not_measured"]) == (2, "no_mode")
    assert [(item["kind"], item["pull"], item["what"]) for item in found["items"]] == [
        ("skipped", f"{REPO}#{NUMBER}", "merge"),
        ("doubled", f"{REPO}#{NUMBER}", "job_review_1"),
        ("wait", f"{REPO}#42", None),
        ("wait", f"{REPO}#42", None),
        ("wait", f"{REPO}#{NUMBER}", None),
    ]
    assert found["items"][0]["missing"] == ["review_2"]
    assert (found["hub"]["github_waits"]["count"], found["hub"]["github_waits"]["max"]) == (3, 70)
    assert found["hub"]["sweep_passes"]["not_measured"] == "not_stored"
    # the row stays with who asked, and its history keeps every state before
    assert ops.desk.rows("SELECT asked_by::text, state, attempts FROM hub.coordinator_figures") == [
        (ops.scene.reader.id, "computed", 1)
    ]


def test_a_carried_review_an_equal_head_and_an_order_are_read(ops: Ops) -> None:
    since, until = _period(ops)
    task, repo = _led(ops, since)
    ops.desk.execute(
        "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, ARRAY['two', 'one'], %s, 'open', %s)",
        str(uuid7()),
        ops.desk.org,
        ops.desk.wg,
        REPO,
        NUMBER,
        SECOND,
        ops.scene.writer.id,
        since + timedelta(minutes=82),
    )
    [(record,)] = ops.desk.rows("SELECT id FROM hub.pull_record WHERE head_sha = %s", FIRST)
    ops.desk.execute(
        "INSERT INTO hub.pull_record_comparison (org_id, repo_id, number, head_sha, run, reviewed_head, record_id,"
        " proof, old_base, new_base, at) VALUES (%s, %s, %s, %s, 1, %s, %s, 'patch', %s, %s, %s)",
        ops.desk.org,
        repo,
        NUMBER,
        SECOND,
        FIRST,
        record,
        "c" * 40,
        "d" * 40,
        since + timedelta(minutes=60),
    )
    period = figurestore.Period(UUID(ops.desk.wg), since, until)
    [pull] = figurestore.read_task(ops.hub.pool, period, UUID(task)).pulls
    assert pull.same == {SECOND}
    assert [(start.what, start.ordered) for start in pull.starts] == [
        (".github/workflows/ci.yml", False),
        ("one,two", True),
    ]
    assert (pull.carried, pull.cut) == (frozenset(), False)


def test_only_a_reader_of_the_workgroup_sees_figures_and_only_of_its_tasks(ops: Ops) -> None:
    task, _session = ops.session()
    for member in (ops.scene.reader, ops.scene.writer, ops.scene.admin):
        assert _ask(ops, [task], actor=member)[0] == 200
    assert _ask(ops, [task], actor=ops.scene.stranger) == (404, {"error": "not_found"})
    assert _ask(ops, [task], wg=str(uuid7())) == (404, {"error": "not_found"})
    assert _ask(ops, [task, str(uuid7())]) == (404, {"error": "not_found"})
    assert ops.desk.rows("SELECT count(*) FROM hub.coordinator_figures") == [(1,)]


@pytest.mark.parametrize(
    "changes",
    [
        {"tasks": []},
        {"tasks": ["x"]},
        {"since": "2026-02-30T00:00:00.000Z"},
        {"since": "2026-12-01"},
        {"since": "2020-01-01T00:00:00.000Z"},  # longer than one question may be
        {"since": "2099-01-01T00:00:00.000Z"},
        {"more": 1},
    ],
)
def test_a_question_out_of_form_is_refused(ops: Ops, changes: dict[str, Any]) -> None:
    task, _session = ops.session()
    asked: dict[str, Any] = {"tasks": [task], **changes}
    status, answer = _ask(ops, **asked)
    assert (status, answer["error"]) == (400, "request_invalid")
    assert ops.desk.rows("SELECT count(*) FROM hub.coordinator_figures") == [(0,)]


def test_an_answer_is_kept_for_a_while_and_then_asked_anew(ops: Ops) -> None:
    task, _session = ops.session()
    _ask(ops, [task])
    assert figurestore.run_pass(_context(ops)) == 1
    assert _ask(ops, [task])[1]["state"] == "computed"
    assert figurestore.run_pass(_context(ops)) == 0  # nothing waits
    ops.desk.execute("UPDATE hub.coordinator_figures SET computed_at = computed_at - interval '1 hour'")
    assert _ask(ops, [task])[1]["state"] == "computing"
    assert ops.desk.rows("SELECT state, count(*) FROM hub.coordinator_figures GROUP BY state ORDER BY state") == [
        ("asked", 1),
        ("computed", 1),
    ]


def test_a_period_that_has_not_ended_counts_up_to_now(ops: Ops) -> None:
    task, _session = ops.session()
    since, until = _now(ops) + timedelta(hours=1), _now(ops) + timedelta(hours=2)
    assert _ask(ops, [task], since=format_time(since), until=format_time(until))[0] == 200
    assert figurestore.run_pass(_context(ops)) == 1
    answer = _ask(ops, [task], since=format_time(since), until=format_time(until))[1]
    assert (answer["state"], answer["figures"]["all"]["pulls"]) == ("computed", 0)


def test_a_question_that_fails_is_tried_again_and_then_ends(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    task, _session = ops.session()
    _ask(ops, [task])

    def broken(*_: Any) -> Any:
        raise RuntimeError("invented")

    monkeypatch.setattr(figurestore, "compute", broken)
    for _ in range(figurestore.TRIES):
        assert figurestore.run_pass(_context(ops)) == 0
        assert _ask(ops, [task])[1]["state"] == "computing"
    assert figurestore.run_pass(_context(ops)) == 1
    answer = _ask(ops, [task])[1]
    assert (answer["state"], answer["figures"]) == ("failed", None)


def test_a_workgroup_has_only_so_many_questions_waiting(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(figurestore, "WAITING", 1)
    task, other = ops.session()[0], ops.session()[0]
    assert _ask(ops, [task])[0] == 200
    assert _ask(ops, [other]) == (429, {"error": "rate_limited"})
    assert _ask(ops, [task])[0] == 200  # it waits already


def test_a_pass_answers_only_so_many_questions(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(figurestore, "PER_PASS", 1)
    for _ in range(2):
        _ask(ops, [ops.session()[0]])
    assert figurestore.run_pass(_context(ops)) == 1
    assert figurestore.run_pass(_context(ops)) == 1
    assert figurestore.run_pass(_context(ops)) == 0


def test_a_read_that_reached_its_bound_is_named_and_counts_nothing(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    since, until = _period(ops)
    task, _repo = _led(ops, since)
    monkeypatch.setattr(figurestore, "ROWS", 1)
    found = figurestore.compute(ops.hub.pool, figurestore.Period(UUID(ops.desk.wg), since, until), [UUID(task)])
    assert found["tasks"][0]["cut"] == ["pulls", "steps"]
    assert found["all"]["figures"]["merge"] == {
        "count": None,
        "median": None,
        "p90": None,
        "max": None,
        "not_measured": "cut",
        "left_out": 1,
    }


def test_the_audit_is_read_through_its_partial_index(ops: Ops) -> None:
    """A generic plan too reads the rows of a task and a period through `audit_task_driver`, never the task's every
    audit row."""
    task, _session = ops.session()
    since, until = _period(ops)
    for name, sql in (("steps", figurestore._STEPS), ("waits", figurestore._WAITS)):
        with transaction(ops.hub.pool) as connection:
            connection.execute("SET LOCAL enable_seqscan = off")
            connection.execute("SET LOCAL plan_cache_mode = force_generic_plan")
            rows = connection.execute(f"EXPLAIN {sql}", (UUID(task), since, until, 10), prepare=False).fetchall()
        plan = "\n".join(row[0] for row in rows)
        assert "audit_task_driver" in plan, (name, plan)
