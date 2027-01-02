"""U-HUB-openpulls-events (timing, ADR-1191, ADR-1517 section 12): a pass of the job `openpulls.step` beside `PULLS`
open pull requests, each with a task and an idle session of its own, and `LINKS` links of other pull requests. Measured
are one event of a task at work, one of a resting task, the end of a turn that names the task alone, so its pull
requests are found among its links (`noted.note_task`), the same of every task at once, and one push to the base that
changed every open pull request.
The figures are printed and judged by no test (ADR-3753)."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.coordinator import noted as coordinator_noted
from agent_hub.crypto.ids import uuid7
from agent_hub.http import timing
from agent_hub.openpulls import jobs, noted
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.openpulls.test_openpulls import LATER, _now
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.quiet import quiet

PULLS = 50
LINKS = 200_000
ROUNDS = 20
SEEDED = ("core_repo", "core_pull", "core_pull_facts", "core_pull_task", "session", "session_transition", "task")


def _seed(ops: Ops, owner: psycopg.Connection[Any]) -> tuple[str, list[str], list[UUID]]:
    """The repository, and the sessions and the tasks of its `PULLS` open pull requests, by their number."""
    now, repo = _now(ops), str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, 'invented-org/invented-volume', now(), 'ok', 60, false)",
        repo,
        ops.desk.org,
    )
    sessions, tasks = [], []
    for number in range(1, PULLS + 1):
        task, session = ops.session()
        ops.desk.transition(session, "idle")
        sessions.append(session)
        tasks.append(UUID(str(task)))
        ops.desk.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head,"
            " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s,"
            " %s, %s, %s, 'Invented change', 'dfx-agent[bot]', true, 'open', 'develop', 'feature', %s, now(), now(),"
            " 'draft', true, false, false, now(), 'reconcile')",
            str(uuid7()),
            ops.desk.org,
            repo,
            number,
            f"{number:040x}",
        )
        ops.desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
            " VALUES (%s, %s, %s, %s, %s, %s, 'created', 'operation', %s)",
            str(uuid7()),
            ops.desk.org,
            repo,
            number,
            task,
            str(uuid7()),
            now,
        )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT p.repo_id, p.number, p.org_id, p.head_sha, 'develop', jsonb_build_object("
        " 'heavy_rows_v2', 'success', 'more', (SELECT jsonb_agg(md5(n::text)) FROM generate_series(1, 1000) n)), true,"
        " now(), now() FROM hub.core_pull p WHERE p.repo_id = %s",
        (repo,),
    )
    # the links of a grown hub: every task also worked on many pull requests that ended
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
        " SELECT gen_random_uuid(), c.org_id, c.repo_id, 1000 + n, c.task_id, gen_random_uuid(), 'pushed', 'operation',"
        " now() - interval '1 day' FROM hub.core_pull_task c, generate_series(1, %s) n WHERE c.repo_id = %s",
        (LINKS // PULLS, repo),
    )
    return repo, sessions, tasks


@pytest.mark.timing
def test_what_a_pass_after_an_event_costs(
    ops: Ops, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo, sessions, tasks = _seed(ops, owner)
    owner.execute("ANALYZE")
    quiet(migrated_db, *(f"hub.{table}" for table in SEEDED))
    monkeypatch.setattr(noted, "NOTED", coordinator_noted.Noted())
    monkeypatch.setattr(noted, "DUE", noted.Deadlines())
    hub = ops.hub.app.state.hub
    context = SimpleNamespace(pool=hub.pool, config=hub.config, clock=lambda: _now(ops) + LATER)
    step = timing.owned("job", noted.JOB, jobs.step_noted)
    everything = [(UUID(repo), number) for number in range(1, PULLS + 1)]
    noted.note_pulls(everything)
    assert step(context) == {"notice": PULLS}  # the orders and the stored next steps of the scene
    ops.desk.transition(sessions[0], "working")  # the task of the first one works, and its status says so

    cases: tuple[tuple[str, list[tuple[UUID, int]], list[UUID], dict[str, int]], ...] = (
        ("one event of a task at work", everything[:1], [], {}),
        ("one event of a resting task", everything[1:2], [], {"told": 1}),
        ("the end of a turn, by its task", [], tasks[1:2], {"told": 1}),
        ("the ends of a turn of every task", [], tasks, {"told": PULLS - 1}),
        ("a push to the base of every pull request", everything, [], {"told": PULLS - 1}),
    )
    for what, keys, ended, decided in cases:
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        spent: list[float] = []
        for _ in range(ROUNDS):
            noted.note_pulls(keys)
            for task in ended:
                noted.note_task(task)
            began = time.perf_counter()
            assert step(context) == decided
            spent.append(time.perf_counter() - began)
        spent.sort()
        found = [kept for kept in figures.snapshot().statements if kept.owner == f"job {noted.JOB}"]
        slowest = max(found, key=lambda kept: kept.largest)
        print(
            f"\n{what}: {sum(kept.count for kept in found) / ROUNDS:.1f} statements a pass, pass median"
            f" {spent[ROUNDS // 2] * 1000:.1f} ms, largest {spent[-1] * 1000:.1f} ms, slowest statement"
            f" {slowest.largest * 1000:.1f} ms over {ROUNDS} passes"
        )
