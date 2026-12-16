"""ADR-1191 section 6 for ADR-1316 P5 (`agent_hub.automerge.reads`): the hub calls whose work the reasons without facts
change answer every single request within 100 ms at a volume like production's.

- `POST /v1/device/pr-watch`: `decide` reads `reads.why` for every candidate whose report carries no facts (one
  statement over the link's newest involvement row with a core pull request's task link, the repository and the pull
  request) and writes the reason with its `reason_detail`; measured with a report without facts, with facts, and one
  that alternates between them (every call a new reason: the state row, its audit row and the notice change).
- `GET /v1/workgroups/{wg}/pr-links` and `GET /v1/device/pr-watch`: the link reads, which select `reason_detail`.
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge`: a person's setting, which answers the link's
  `auto_merge` with its detail.

The volume is the core pull requests' own timing seed (`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50
repositories with 1,000 pull requests each, 500,000 changes, about 303,000 task links of 2,000 tasks), an involvement
row of the workgroup for every one of those task links (the probe of `reads.rows` walks `pr_involvement_pull`), and the
6,000 links of `tests/platform/hub/contexts/test_pr_links_timing.py`, each with a state of auto-merge. The measured
link is tied to the seed's pull request `dfxswiss/repo-25#501`, read by the hub's reader.

Each call is measured by the timer around the hub app's whole ASGI stack of
`tests/platform/hub/autofix/test_autofix_timing.py` (ADR-1191 section 2): `WARM` calls of each route first, a full
collection of the seeding's garbage, then `CALLS` calls, every one below 100 ms (ADR-1191 section 1). The maximum, the
99th percentile and the median are printed for the pull request's figures; the same measurement on the base (without
the assertion of the reason, which is `unread` there and reads and writes no detail) gave the figures before. Marked
`timing`: CI runs it without coverage tracing (CONTRIBUTING, "Tests marked `timing`").
"""

from __future__ import annotations

import gc
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import Timer, figures
from tests.platform.hub.automerge.test_decision import facts, merge_item, ready, setting
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.contexts.test_pr_links import TAG
from tests.platform.hub.contexts.test_pr_links_timing import seed as seed_links
from tests.platform.hub.contexts.test_pr_watch import TARGET
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED

CALLS = 200
WARM = 20
BOUND_SECONDS = 0.100
"""ADR-1191 section 1, for every single call."""
REPO, NUMBER = "dfxswiss/repo-25", 501
"""The measured link's pull request, one of the seed's."""
SEALED = "A" * 379
INVOLVEMENT = """
INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)
SELECT t.id, %(wg)s, 1, substr(md5(t.id::text) || md5(t.number::text), 1, 42) || 'A', %(task)s, %(session)s, 'pushed',
  %(sealed)s, t.at, t.at FROM hub.core_pull_task t WHERE t.org_id = %(org)s;
ANALYZE hub.pr_involvement
"""
"""An involvement row under the ID of every task link of the seed (as `contexts.involvement.register` writes them)."""
STATES = """
INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, refusals, updated_at)
SELECT wg_id, epoch, tag, 'waiting', 'checks', 0, now() FROM hub.pr_link WHERE wg_id = %(wg)s AND tag <> %(tag)s
ON CONFLICT DO NOTHING;
ANALYZE hub.auto_merge_state
"""


def ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def prepare(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> tuple[Timer, dict[str, Callable[[], Any]]]:
    """Seed the volume, make the measured link a candidate tied to its core pull request, put the timer around the
    app; the calls of each route (module docstring)."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    org, now = str(scene.org), hub.clock()
    for statement in SEED.split(";"):
        if statement.strip():
            params = {"org": org, "user": scene.reader.id, "now": now} if "%(" in statement else None
            owner.execute(statement, params)
    task, session, _identity = ready(checkpoints)
    wg = str(checkpoints.outbox.desk.wg)
    values = {"org": org, "wg": wg, "task": task, "session": session, "sealed": SEALED, "tag": TAG}
    for statement in INVOLVEMENT.split(";"):
        owner.execute(statement, values)
    seed_links(checkpoints)
    for statement in STATES.split(";"):
        owner.execute(statement, values)
    # the measured link's newest involvement row carries the task link of its core pull request
    tie = uuid7()
    owner.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%(id)s, %(wg)s, 1, %(tag)s, %(task)s, %(session)s, 'pushed', %(sealed)s, now(), now())",
        {**values, "id": tie},
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) SELECT %(id)s, org_id, repo_id, number, %(task)s, %(session)s, %(id)s, 'pushed', 'operation', now()"
        " FROM hub.core_pull WHERE org_id = %(org)s AND number = %(number)s"
        " AND repo_id = (SELECT id FROM hub.core_repo WHERE full_name = %(repo)s)",
        {**values, "id": tie, "number": NUMBER, "repo": REPO},
    )
    device, reader = checkpoints.client(), scene.reader.browser
    links = f"/v1/workgroups/{wg}/pr-links"
    unread = {"items": [merge_item(None)]}
    read = {"items": [merge_item(facts(checks="pending"))]}
    turns = iter([unread, read] * 1_000_000)
    flips = iter(["inherit", "on"] * 1_000_000)
    first = ok(device.post(TARGET, json=unread))["items"][0]["auto_merge"]
    # tied to its read core pull request: the hub's records say the device's read failed (`reads`, rule 8)
    assert (first["state"], first["reason"]) == ("waiting", "read_failed"), first

    def report(body: dict[str, Any] | None = None) -> Callable[[], Any]:
        def call() -> Any:
            hub.clock.advance(1)
            sent = next(turns) if body is None else body
            answer = ok(device.post(TARGET, json=sent, extensions=NOT_CONTRACT))
            assert answer["items"][0]["auto_merge"]["state"] == "waiting", answer

        return call

    def flip() -> Any:
        assert setting(checkpoints, next(flips), extensions=NOT_CONTRACT)[0] == 200

    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    routes = {
        "POST /v1/device/pr-watch (no facts)": report(unread),
        "POST /v1/device/pr-watch (facts)": report(read),
        "POST /v1/device/pr-watch (no facts and facts in turn)": report(),
        "GET /v1/workgroups/{wg}/pr-links": lambda: ok(reader.get(links, extensions=NOT_CONTRACT)),
        "GET /v1/workgroups/{wg}/pr-links?state=open&limit=200": lambda: ok(
            reader.get(links, params={"state": "open", "limit": "200"}, extensions=NOT_CONTRACT)
        ),
        "GET /v1/device/pr-watch": lambda: ok(device.get(TARGET, extensions=NOT_CONTRACT)),
        "PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge": flip,
    }
    return timer, routes


def measure(timer: Timer, call: Callable[[], Any]) -> list[float]:
    """The durations of `CALLS` calls in seconds, after `WARM` calls not counted and a full collection of the garbage
    left before the loop."""
    for _ in range(WARM):
        call()
    gc.collect()
    found = []
    for _ in range(CALLS):
        before = len(timer.seen)
        call()
        assert len(timer.seen) == before + 1
        found.append(timer.seen[-1])
    return found


@pytest.mark.timing
def test_the_calls_of_the_reasons_without_facts_stay_below_100_ms(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    timer, routes = prepare(checkpoints, owner, monkeypatch)
    measured = {name: measure(timer, call) for name, call in routes.items()}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
