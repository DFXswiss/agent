"""ADR-1191 section 6 for ADR-1316 work package P3 (`agent_hub.contexts.watch`, "The state from the hub's reader"):
`GET /v1/device/pr-watch`, whose assignment joins every link to its reader's row and lists the core repositories, and
`POST /v1/device/pr-watch` with items that name their pull request, answer every single request within 100 ms at a
volume like production's.

The volume, the timer and the measurement are those of `tests/platform/hub/automerge/reasons_timing.py` (its module
docstring: the core pull requests' timing seed of 50 repositories with 1,000 pull requests each, 6,000 links of the
workgroup and the report of `CANDIDATES` links); in addition the hub runs with the scene's organization as its core
organization, the reader keeps every repository current, and every link of the workgroup is joined to a pull request
of the seed (`JOIN`), so each assigned item carries `pull`. Marked `timing`: CI runs it without coverage tracing
(CONTRIBUTING, "Tests marked `timing`").
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import psycopg
import pytest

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
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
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
ANALYZE hub.pr_link_watch, hub.core_repo, hub.core_pull_task
"""
"""Every link of the workgroup joined to a pull request of the seed that the hub's records tie to the link's task
(`hub.core_pull_task`), every repository read by a reader that is `ok`."""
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
def test_the_watch_with_the_readers_state_stays_below_100_ms(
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
    values = {"org": str(scene.org), "wg": str(checkpoints.outbox.desk.wg)}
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
