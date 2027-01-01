"""The open pull requests of a workgroup answer within 100 ms (owner order of 2026-12-12: "Das Abrufen der offenen PR
hat viel zu lange gedauert, das darf nicht mehr als 100 ms benötigen."): `GET /v1/workgroups/{wg}/pr-links?state=open`
with the volume of the largest organization - thousands of links, most of them ended, a few hundred open across many
tasks - read page by page as `agent-platform pr list` and the web's "Pull requests" view read it.

The bound holds for every single request of `WARMUP` and `RUNS` reads, each read the whole open list (every page of
`LIMIT`), in one round without a repetition, by the hub's own clock and not rounded (ADR-1191 section 2: the time in the
hub counts, the client's does not; `agent_hub.http.timing`). So does every page of the links of one task, newest and
oldest first. The seed is the test's own bulk SQL, written by the
fixture `opened` before the test's call as marked fixture setup (`tests/platform/hub/statement_budget.py`). Marked
`timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import timing
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, held_open, link_pass, merge_account
from tests.platform.hub.quiet import quiet

LINKS = 6000
"""Every link the workgroup ever had."""
CHUNK = 250
"""Links the seed writes with one statement."""
OPEN_EVERY = 15
"""One link in `OPEN_EVERY` is open: 400 of 6000, like the open pull requests of the largest organization."""
TASKS = 40
LIMIT = 200
WARMUP, RUNS = 5, 40
BUDGET_MS = 100.0
ROUTE = "GET /v1/workgroups/{wg}/pr-links"
SEEDED = (
    *("hub.pr_link", "hub.pr_link_watch", "hub.task_mode", "hub.pr_link_auto_merge", "hub.auto_merge_state"),
    *("hub.pr_link_pull", "hub.pr_link_state", "hub.pr_link_figure", "hub.pr_link_task_total"),
)
"""The tables `seed` fills, quieted before the first timed read (`tests/platform/hub/quiet.py`, CONTRIBUTING)."""


@pytest.fixture
def opened(checkpoints: Checkpoints, migrated_db: HubDatabase) -> int:
    """`seed` before the test's call as marked fixture setup; the number of open links."""
    tasks = [checkpoints.outbox.session()[0] for _ in range(TASKS)]  # requests: never inside the marker
    with statement_budget.fixture_setup("opened"):
        found = seed(checkpoints, tasks)
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return found


def seed(checkpoints: Checkpoints, tasks: list[str] | None = None) -> int:
    """The links of the workgroup over `TASKS` tasks (`tasks`, else those of new sessions) with their kept states; the
    number of open ones. Of every `OPEN_EVERY` links one is open (watched `clean`, every fourth of those `conflict`),
    one is a person's link whose pull request the watch read `closed` (no outcome), the others ended with an outcome
    (`merged` or `closed`, watched alike)."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    tasks = tasks or [checkpoints.outbox.session()[0] for _ in range(TASKS)]
    session = uuid7()
    for start in range(1, LINKS + 1, CHUNK):  # each link gets its stored state by a trigger: no statement over 100 ms
        desk.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, linked_by, created_at, outcome,"
            " outcome_at, outcome_seen_at) SELECT %s, 1, substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'A',"
            " (%s::uuid[])[1 + i %% %s], CASE WHEN i %% %s = 1 THEN NULL ELSE %s::uuid END,"
            " CASE WHEN i %% %s = 1 THEN %s::uuid END, now() - make_interval(secs => i),"
            " CASE WHEN i %% %s IN (0, 1) THEN NULL WHEN i %% 2 = 0 THEN 'merged' ELSE 'closed' END,"
            " CASE WHEN i %% %s IN (0, 1) THEN NULL ELSE now() END,"
            " CASE WHEN i %% %s IN (0, 1) THEN NULL ELSE now() END FROM generate_series(%s::int, %s::int) i",
            scene.wg,
            tasks,
            TASKS,
            OPEN_EVERY,
            session,
            OPEN_EVERY,
            scene.writer.id,
            OPEN_EVERY,
            OPEN_EVERY,
            OPEN_EVERY,
            start,
            min(start + CHUNK - 1, LINKS),
        )
    for part in range(4):
        desk.execute(
            "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, conflict_key, checked_at, polled_at,"
            " conflict_since) SELECT wg_id, epoch, tag, s.state,"
            " CASE WHEN s.state = 'conflict' THEN repeat('A', 43) END, now(), now(),"
            " CASE WHEN s.state = 'conflict' THEN now() END FROM hub.pr_link,"
            " LATERAL (SELECT CASE WHEN outcome IS NOT NULL THEN outcome WHEN linked_by IS NOT NULL THEN 'closed'"
            " WHEN ascii(tag) %% 4 = 0 THEN 'conflict' ELSE 'clean' END AS state) s"
            " WHERE wg_id = %s AND ascii(substr(tag, 5, 1)) %% 4 = %s",
            scene.wg,
            part,
        )
    # auto-merge at its most (review 1 of #1311): every task has the working mode `auto_merge` on, so every open link
    # is wanted and the figure `waiting` has every open link to decide; a fifth of the open links carry a setting of
    # their own (`on` or `off`) and a third a stored state `waiting`
    desk.execute(
        "INSERT INTO hub.task_mode (task_id, mode, version, state, chosen_by, way, changed_at, changed_by)"
        " SELECT t, 'auto_merge', 1, 'on', %s, 'web', now(), %s FROM unnest(%s::uuid[]) t",
        scene.writer.id,
        scene.writer.id,
        tasks,
    )
    desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " SELECT wg_id, epoch, tag, CASE WHEN ascii(tag) %% 2 = 0 THEN 'on' ELSE 'off' END, '{}', %s, now()"
        " FROM hub.pr_link WHERE wg_id = %s AND outcome IS NULL AND ascii(substr(tag, 2, 1)) %% 5 = 0",
        scene.writer.id,
        scene.wg,
    )
    desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, refusals, updated_at)"
        " SELECT wg_id, epoch, tag, 'waiting', 'checks', 0, now()"
        " FROM hub.pr_link WHERE wg_id = %s AND outcome IS NULL AND ascii(substr(tag, 3, 1)) %% 3 = 0",
        scene.wg,
    )
    for table in ("pr_link", "pr_link_watch", "task_mode", "pr_link_auto_merge", "auto_merge_state"):
        desk.execute(f"ANALYZE hub.{table}")
    merge_account(checkpoints)
    held_open(checkpoints)
    link_pass(checkpoints)
    return LINKS // OPEN_EVERY


def read_all(
    client: Any, path: str, query: dict[str, str], times: dict[str, list[float]] | None = None
) -> list[dict[str, Any]]:
    """Every row of the list, page by page; with `times` the time of each request in ms, by `first` (the first page,
    which carries `counts`) and `later` (the pages after it)."""
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        params = {**query, "limit": str(LIMIT), **({"cursor": cursor} if cursor else {})}
        start = time.perf_counter()
        response = client.get(path, params=params, extensions=NOT_CONTRACT)
        if times is not None:
            times["later" if cursor else "first"].append((time.perf_counter() - start) * 1000)
        assert response.status_code == 200, response.text
        answer = response.json()
        rows += answer["items"]
        cursor = answer["next_cursor"]
        if cursor is None:
            return rows


def job_summary(line: str) -> None:
    """Append `line` to the job summary of the GitHub Actions step that runs the test (the file `GITHUB_STEP_SUMMARY`
    names), nothing outside such a step: the heavy suite runs pytest without `-rP`, so the printed figures of a passing
    test never reach its log, while the job summary of the run shows them (ADR-1191 section 2: the time of each
    request)."""
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with Path(target).open("a", encoding="utf-8") as summary:
            summary.write(line + "\n")


@pytest.mark.timing
def test_the_open_pull_requests_of_a_large_workgroup_answer_within_100_ms(
    checkpoints: Checkpoints, opened: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = checkpoints.scene
    path = f"/v1/workgroups/{scene.wg}/pr-links"
    rows = read_all(scene.reader.browser, path, {"state": "open"})
    assert len(rows) == opened
    assert {row["outcome"] for row in rows} == {None}
    assert {row["watch"]["state"] for row in rows} == {"clean", "conflict"}
    first = scene.reader.browser.get(path, params={"state": "open", "limit": str(LIMIT)}, extensions=NOT_CONTRACT)
    counts = first.json()["counts"]
    assert counts["open"] == opened
    assert counts["conflict"] == sum(1 for row in rows if row["watch"]["state"] == "conflict") > 0
    # the measure of ADR-1191 section 2 is each request at the hub; the client's maxima, by the first page (with
    # `counts`) and the later pages, are printed beside it and written to the job summary of the run
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    times: dict[str, list[float]] = {"first": [], "later": []}
    for _ in range(WARMUP + RUNS):
        read_all(scene.reader.browser, path, {"state": "open"}, times)
    [route] = [kept for kept in figures.snapshot().routes if f"{kept.method} {kept.route}" == ROUTE]
    slowest = route.largest * 1000
    maxima = {kind: round(max(each), 1) for kind, each in times.items()}
    line = f"at the hub {slowest:.1f}; at the client (first page with counts, later pages) {maxima}"
    print("per request, the maximum in ms:", line)
    job_summary(
        "`test_pr_links_timing.py` (the open pull requests of a workgroup, `pr-links?state=open`), per request the"
        f" maximum in ms: {line}"
    )
    assert route.count == sum(len(each) for each in times.values())  # the hub measured every request
    assert slowest <= BUDGET_MS, line


@pytest.mark.timing
def test_every_link_of_a_task_answers_within_100_ms_in_both_orders(
    checkpoints: Checkpoints, opened: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene, size = checkpoints.scene, 50
    path = f"/v1/workgroups/{scene.wg}/pr-links"
    [(task,)] = checkpoints.outbox.desk.rows("SELECT task_id::text FROM hub.pr_link WHERE wg_id = %s LIMIT 1", scene.wg)
    for sort in ("newest", "oldest"):
        figures = timing.Timings()
        monkeypatch.setattr(timing, "TIMINGS", figures)
        for _ in range(RUNS):
            cursor, rows = None, 0
            while cursor is not None or rows == 0:
                asked = {"task": task, "limit": str(size), "sort": sort, **({"cursor": cursor} if cursor else {})}
                answer = scene.reader.browser.get(path, params=asked, extensions=NOT_CONTRACT).json()
                rows, cursor = rows + len(answer["items"]), answer["next_cursor"]
            assert rows == LINKS // TASKS
        snapshot = figures.snapshot()
        [route] = [kept for kept in snapshot.routes if f"{kept.method} {kept.route}" == ROUTE]
        statements = [kept for kept in snapshot.statements if kept.owner == ROUTE]
        longest = max(kept.largest for kept in statements) * 1000
        line = (
            f"every link of a task, {sort}: {route.count} requests, slowest {route.largest * 1000:.1f} ms,"
            f" {sum(kept.count for kept in statements)} statements, slowest {longest:.1f} ms"
        )
        print(line)
        job_summary(line)
        assert max(route.largest * 1000, longest) <= BUDGET_MS, line
