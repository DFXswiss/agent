"""ADR-1191 section 6 for ADR-1316 work package P3 (`agent_hub.contexts.watch`, "The state from the hub's reader"):
`GET /v1/device/pr-watch`, whose assignment joins every link to its reader's row and lists the core repositories, and
`POST /v1/device/pr-watch` with items that name their pull request, answer every single request within the maximum at a
volume like production's.

The volume, the timer and the measurement are those of `tests/platform/hub/automerge/reasons_timing.py` (its module
docstring: the core pull requests' timing seed of 50 repositories with 1,000 pull requests each, 6,000 links of the
workgroup and the report of `CANDIDATES` links); in addition the hub runs with the scene's organization as its core
organization, the reader keeps every repository current, and every link of the workgroup is joined to a pull request
of the seed (`JOIN`), so each assigned item carries `pull`. Marked `timing`: it runs only in a measuring run
(CONTRIBUTING, "Tests marked `timing`").
"""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.contexts import watch as hub_watch
from tests.platform.hub.autofix.test_autofix_timing import figures
from tests.platform.hub.automerge.reasons_timing import (
    BOUND_SECONDS,
    CANDIDATES,
    NUMBER,
    REPO,
    SEEDED,
    measure,
    ok,
    prepare,
    tag_of,
)
from tests.platform.hub.automerge.test_decision import merge_item
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, stored_states
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_watch import TARGET
from tests.platform.hub.quiet import quiet

JOIN = """
UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60, reader_reset_at = NULL, read_error = NULL,
  read_failure = NULL, read_failure_at = NULL WHERE org_id = %(org)s AND full_name IS NOT NULL;
INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)
SELECT l.wg_id, l.epoch, l.tag, 'clean', now(), now(), p.repo_id, p.number
FROM (SELECT wg_id, epoch, tag, row_number() OVER (ORDER BY tag) AS n FROM hub.pr_link WHERE wg_id = %(wg)s) l
JOIN (SELECT repo_id, number, row_number() OVER (ORDER BY repo_id, number) AS n FROM hub.core_pull
  WHERE org_id = %(org)s) p ON p.n = l.n
ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET repo_id = EXCLUDED.repo_id, number = EXCLUDED.number;
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)
SELECT gen_random_uuid(), %(org)s, w.repo_id, w.number, l.task_id, 'title', now() FROM hub.pr_link_watch w
JOIN hub.pr_link l ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag
WHERE w.wg_id = %(wg)s AND w.repo_id IS NOT NULL;
INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,
  source_read_at)
SELECT p.repo_id, p.number, p.org_id, p.head_sha, p.base, jsonb_build_object('wording', true,
  'summary_both', true, 'text_check', 'summary-links',
  'filling', (SELECT jsonb_agg(md5(p.number || '-' || i)) FROM generate_series(1, 120) i)), true,
  now(), now()
FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id
WHERE p.org_id = %(org)s AND r.full_name <> %(repo)s ON CONFLICT (repo_id, number) DO NOTHING;
ANALYZE hub.pr_link_watch, hub.core_repo, hub.core_pull_task, hub.core_pull_facts
"""
"""Every pull request of the seed outside the measured report's repository with the hub's kept facts
(`hub.core_pull_facts`, about 5 kB each). Every link of the workgroup joined to a pull request of the seed that the
hub's records tie to the link's task (`hub.core_pull_task`), every repository read by a reader that is `ok`."""
ROUTES = (
    "GET /v1/device/pr-watch",
    "POST /v1/device/pr-watch (one item that names its pull request)",
    f"POST /v1/device/pr-watch ({CANDIDATES} items that name their pull requests)",
    "POST /v1/device/pr-watch (one link named twice, item by item, with a judgement under the hub's mark)",
)
MARK = "c" * 64


def pulled(number: int, mark: str | None = None, **item: Any) -> dict[str, Any]:
    named = {"repo": REPO, "number": number, **({} if mark is None else {"text_mark": mark})}
    return {**merge_item(None), **item, "pull": named}


@pytest.mark.timing
@pytest.mark.parametrize("route", ROUTES)
def test_the_watch_with_the_readers_state_stays_below_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    timer, _routes = prepare(checkpoints, owner, monkeypatch)
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    state = hub.app.state
    monkeypatch.setattr(
        state, "hub", replace(state.hub, config=replace(state.hub.config, core_repos_org=str(scene.org)))
    )
    values = {"org": str(scene.org), "wg": str(checkpoints.outbox.desk.wg), "repo": REPO}
    for statement in JOIN.split(";"):
        if statement.strip():
            owner.execute(statement, values)
    device = checkpoints.client()
    found = ok(device.get(TARGET, extensions=NOT_CONTRACT))
    assert REPO in found["core_repos"]
    assert sum("pull" in item for item in found["items"]) >= len(found["items"]) - 1, (
        "every link joined (the measured one aside)"
    )
    one = {"items": [pulled(NUMBER)]}
    many = {"items": [pulled(NUMBER)] + [pulled(NUMBER - index, tag=tag_of(index)) for index in range(1, CANDIDATES)]}
    twice = {"items": [pulled(NUMBER), pulled(NUMBER, MARK, text=[])]}

    def report(body: dict[str, Any]) -> Any:
        def call() -> Any:
            hub.clock.advance(1)
            answer = ok(device.post(TARGET, json=body, extensions=NOT_CONTRACT))
            assert all(item["found"] for item in answer["items"]), answer

        return call

    calls = {
        ROUTES[0]: lambda: ok(device.get(TARGET, extensions=NOT_CONTRACT)),
        ROUTES[1]: report(one),
        ROUTES[2]: report(many),
        ROUTES[3]: report(twice),
    }
    quiet(migrated_db, *SEEDED, "hub.core_repo")
    durations = measure(timer, calls[route])
    print("ms max/p99/median", route, len(found["items"]), [round(value, 1) for value in figures(durations)])
    over = [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
    assert not over, {route: over}


FAILING = """
UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = %(reset)s,
  read_failure = 'rate_limited', read_failure_status = 403, read_failure_words = 'API rate limit exceeded',
  read_failure_at = %(at)s, read_failure_remaining = 0, read_failure_reset_at = %(reset)s
  WHERE org_id = %(org)s AND full_name IS NOT NULL;
UPDATE hub.pr_link_watch SET reason = 'pending', checked_at = %(at)s, polled_at = %(at)s,
  conflict_at = CASE WHEN state = 'conflict' THEN %(at)s END,
  conflict_since = CASE WHEN state = 'conflict' THEN %(at)s END
  WHERE wg_id = %(wg)s;
ANALYZE hub.pr_link_watch, hub.core_repo
"""
"""D2 of Review 2: the reader throttles every repository of the seed, and every link of the workgroup was last read, or
became a conflict nobody was told of, past the bound (its stored state kept, reported with `pending` since), so each one
is `untold` with the hub's reason `reader` and its `read` (`watch._reader`)."""
UNTIE = """
UPDATE hub.pr_link_watch SET state = 'conflict', conflict_key = repeat('A', 43), conflict_since = now()
  WHERE wg_id = %(wg)s AND ascii(substr(tag, 2, 1)) %% 3 = 0;
UPDATE hub.pr_link_watch SET number = number + 1000000 WHERE wg_id = %(wg)s AND ascii(substr(tag, 2, 1)) %% 2 = 0
"""
"""D2 and D3 of the post-merge Review 1 of #1968: about every second link names a pull request of its repository that
the hub's records do not tie to the link's task (`hub.core_pull_task` is append-only, so the link's kept number moves
instead), so it is `untold` with the hub's reason `untied` (`watch._UNTOLD`, `UNTIED_COLUMN`),
and about every third link is in a conflict nobody was told of, which the attention's scope (`watch.TASKS_SCOPE`)
reads; run before `FAILING`, which counts each conflict from its time."""
UNTOLD_ROUTES = (
    "GET /v1/workgroups/{wg}/pr-links",
    "GET /v1/workgroups/{wg}/pr-links?state=open&limit=200",
    "GET /v1/workgroups/{wg}/pr-links/{epoch}/{tag}",
    "POST /v1/device/pr-watch (one item that names its pull request)",
)
EXECUTIONS = 16
"""Executions of the scan's statement per connection (`test_untold_scan_plan_timing.py`): the first five custom, from
the sixth prepared on the server, then generic plans."""


def _untold_seed(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, dict[str, Any]]:
    """The volume of `test_the_watch_with_the_readers_state_stays_below_the_maximum` with every link covered (`JOIN`),
    the reader failing for every repository, every link past the bound (`FAILING`) and about half of them untied
    (`UNTIE`); the timer and the parameters."""
    timer, _routes = prepare(checkpoints, owner, monkeypatch)
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    state = hub.app.state
    monkeypatch.setattr(
        state, "hub", replace(state.hub, config=replace(state.hub.config, core_repos_org=str(scene.org)))
    )
    values = {"org": str(scene.org), "wg": str(checkpoints.outbox.desk.wg), "repo": REPO}
    for statement in JOIN.split(";"):
        if statement.strip():
            owner.execute(statement, values)
    at = hub.clock()
    failing = {**values, "at": at, "reset": at + timedelta(hours=1)}
    for statement in UNTIE.split(";"):
        if statement.strip():
            owner.execute(statement, values)
    for statement in FAILING.split(";"):
        if statement.strip():
            owner.execute(statement, failing)
    hub.clock.advance(hub_watch.BOUND_S + 60)
    return timer, values


@pytest.mark.timing
@pytest.mark.parametrize("route", UNTOLD_ROUTES)
def test_the_untold_of_links_whose_reader_fails_stays_below_the_maximum(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    """D2 of Review 2: the link reads and the report's frames read `untold` with the reader's state of each covered
    link (`watch._COVERED`) in the statement they read `untold` with, no statement per link."""
    timer, values = _untold_seed(checkpoints, owner, monkeypatch)
    stored_states(checkpoints)
    reader, device = checkpoints.scene.reader.browser, checkpoints.client()
    links = f"/v1/workgroups/{values['wg']}/pr-links"
    page = ok(reader.get(links, params={"state": "open", "limit": "200"}, extensions=NOT_CONTRACT))
    # every link is past the bound; the seed's links carry no sealed body, so the hub's `unsealed` comes first, while
    # the statement reads the reader's state of each covered link all the same (the generic-plan test counts them)
    assert page["items"]
    assert all(row.get("untold") for row in page["items"]), page["items"][:3]

    def report() -> Any:
        checkpoints.outbox.hub.clock.advance(1)
        answer = ok(device.post(TARGET, json={"items": [pulled(NUMBER)]}, extensions=NOT_CONTRACT))
        assert all(item["found"] for item in answer["items"]), answer

    calls = {
        UNTOLD_ROUTES[0]: lambda: ok(reader.get(links, extensions=NOT_CONTRACT)),
        UNTOLD_ROUTES[1]: lambda: ok(
            reader.get(links, params={"state": "open", "limit": "200"}, extensions=NOT_CONTRACT)
        ),
        UNTOLD_ROUTES[2]: lambda: ok(reader.get(f"{links}/1/{TAG}", extensions=NOT_CONTRACT)),
        UNTOLD_ROUTES[3]: report,
    }
    quiet(migrated_db, *SEEDED, "hub.core_repo")
    durations = measure(timer, calls[route])
    print("ms max/p99/median", route, len(page["items"]), [round(value, 1) for value in figures(durations)])
    over = [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
    assert not over, {route: over}


@pytest.mark.timing
def test_the_untold_statements_with_the_readers_state_stay_below_the_maximum_in_a_generic_plan(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D2 of Review 2: `_UNTOLD` with the reader's state, in the scope of a page of links (`watch.untold`), of the
    job's scan over every link (`watch.untold_scan`) and of the attention's tasks (`watch.tasks_untold`, every task of
    the workgroup's links at once), each execution on one connection below the maximum with the hub's defaults and with
    `plan_cache_mode = force_generic_plan` (a setting of that test connection alone); with the untied links of `UNTIE`
    (D2 and D3 of the post-merge Review 1 of #1968)."""
    _timer, values = _untold_seed(checkpoints, owner, monkeypatch)
    now = checkpoints.outbox.hub.clock()
    pairs = owner.execute(
        "SELECT epoch, tag FROM hub.pr_link WHERE wg_id = %s ORDER BY created_at DESC LIMIT 200", (values["wg"],)
    ).fetchall()
    found = owner.execute("SELECT DISTINCT task_id FROM hub.pr_link WHERE wg_id = %s", (values["wg"],)).fetchall()
    tasks = [row[0] for row in found]
    page = (
        "l.wg_id = %(wg)s AND l.tag = ANY(%(tags)s::text[])"
        " AND (l.epoch, l.tag) IN (SELECT * FROM unnest(%(epochs)s::int[], %(tags)s::text[]))"
    )
    statements = {
        "page of 200 links (untold)": (
            hub_watch._UNTOLD.format(scope=page),
            {
                "wg": values["wg"],
                "epochs": [row[0] for row in pairs],
                "tags": [row[1] for row in pairs],
                "online": now,
            },
        ),
        "every link (untold_scan)": (hub_watch._UNTOLD.format(scope="TRUE"), {"online": now}),
        f"{len(tasks)} tasks (tasks_untold)": (
            hub_watch._UNTOLD.format(scope=hub_watch.TASKS_SCOPE),
            {"tasks": tasks, "online": now},
        ),
    }
    quiet(migrated_db, *SEEDED, "hub.core_repo")
    over: dict[str, list[float]] = {}
    for name, (sql, params) in statements.items():
        for forced in (False, True):
            with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
                if forced:
                    connection.execute("SET plan_cache_mode = force_generic_plan")
                took: list[float] = []
                rows: list[Any] = []
                for _ in range(EXECUTIONS):
                    started = time.perf_counter()
                    rows = connection.execute(sql, params, prepare=True).fetchall()
                    took.append((time.perf_counter() - started) * 1000)
                covered = sum(hub_watch._reader(tuple(row)) is not None for row in rows)
                untied = sum(bool(row[16]) for row in rows)
                label = f"{name}, {'force_generic_plan' if forced else 'hub defaults'}"
                counts = f"{len(rows)} rows, {covered} reader, {untied} untied"
                print(f"\nms per execution, {label} ({counts}):", [round(v, 1) for v in took])
                # the reader's failing state of covered links and the untied links are read
                assert (covered > 0, untied > 0) == (True, True), label
                over[label] = [round(v, 1) for v in took if v >= BOUND_SECONDS * 1000]
    assert not any(over.values()), over
