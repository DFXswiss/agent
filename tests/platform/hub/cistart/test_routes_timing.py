"""U-HUB-cistart (timing, ADR-1191): every route of the starts of checks answers each call within the maximum in the
hub's process, on a real PostgreSQL, at a volume far above the real one, and so does every statement under it.

The estate is the core pull requests' timing seed (`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50
repositories with 1,000 pull requests each and their task links), the measured pull request `REPO#NUMBER` of it open
at `HEAD` with a defect-free Review 1 record of that head (`RECORDED`) and linked to the scene's task, and
`hub.ci_start` with:

- `HISTORY` ended starts of the scene's workgroup spread over 1,000 pull requests, and `MINE` of the measured one (the
  hub keeps every start, E-66), so the person's read takes the newest `store.SHOWN` of many;
- `EXPIRED` starts of the workgroup no controller ended (open, older than `store.OPEN_FOR_S`), which the device's
  read must pass over by its index; `SUPERSEDED` open starts of the last hour whose head is no longer the head of its
  pull request (`not_the_head`, derived from `hub.core_pull`), older than the rest, which the device's read must pass
  over by its join - more than people ask in an hour; and `OPEN` recent open starts of the current heads of other pull
  requests, more than `store.DEVICE_SHOWN`, so the device's read is cut;
- `OTHERS` ended starts of other organizations.

Measured, `CALLS` calls each, by the auto-fix timing test's timer around the hub app's whole ASGI stack (`Timer`,
`Bench`, ADR-1191 section 2), every one below the maximum (section 1); each call starts from its path's state, set
through the owner's connection before the call and outside the timer (`Bench.resets`):

- `POST /v1/workgroups/{wg}/ci-starts`: a new start and a rerun stored (the head's earlier start ended by the reset),
  an admin's start past the missing Review 1 of a head without one (`past_review`, ADR-4463), a start of a pull request
  outside the core repositories (`outside`, judged by its row among `KEPT` of `hub.pull_record_pull` and the links that
  name it), the refusal of a pull request of another workgroup (`other_workgroup`), and the
  `duplicate` refusal with its audit row in a transaction of its own;
- `GET /v1/workgroups/{wg}/ci-starts`: the newest starts of the measured pull request (`cut`), a page `before` one of
  them deep in its history and the largest page (`limit`), each with the total of its starts;
- `GET /v1/device/ci-starts`: the oldest open starts of the current heads in the device's workgroups (`cut`);
- `POST /v1/device/ci-starts/{start}`: the first end (`taken`), the same end again (the lost answer), and the end of a
  start whose head was pushed over (`409 not_the_head`, read by the second statement), and the report of a controller
  that does not serve the repository (`unserved`), that waits for its poll (`waiting`) or saw the pull request leave
  (`pull_request_left`).

The plans of the statements on the hub's own table are asserted to read by its indexes, never by a sequential scan."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import psycopg
import pytest

from agent_hub.cistart import store
from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, SEEDED_PULLS, Bench, Timer, figures, ok
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED
from tests.platform.hub.quiet import quiet

REPO, NUMBER = "dfxswiss/repo-25", 501
HEAD = "c" * 40
HISTORY, MINE, EXPIRED, SUPERSEDED, OPEN, OTHERS = 300_000, 5_000, 50_000, 2_000, 150, 200_000
VOLUME = """
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, reason, created_at,
  ended_at, device_id)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, 1 + n %% 1000, lpad(to_hex(n), 40, '0'), ARRAY['e2e'], %(user)s,
  'taken', NULL, %(now)s - interval '2 hours' - n * interval '1 second', %(now)s - interval '2 hours',
  gen_random_uuid() FROM generate_series(1, %(history)s) n;
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, reason, created_at,
  ended_at, device_id)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, %(number)s, lpad(to_hex(n), 40, '0'), ARRAY['e2e'], %(user)s,
  'refused', 'unknown_check', %(now)s - interval '3 hours' - n * interval '1 second', %(now)s - interval '3 hours',
  gen_random_uuid() FROM generate_series(1, %(mine)s) n;
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, 2000 + n, lpad(to_hex(n), 40, '0'), ARRAY[]::text[], %(user)s,
  'open', %(now)s - interval '2 hours' - n * interval '1 second' FROM generate_series(1, %(expired)s) n;
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, 1 + n %% 1000, lpad(to_hex(n), 40, '0'), ARRAY[]::text[],
  %(user)s, 'open', %(now)s - interval '20 minutes' - n * interval '1 second' FROM generate_series(1, %(superseded)s) n;
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, created_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, %(repo)s, n, repeat('b', 40), ARRAY[]::text[], %(user)s,
  'open', %(now)s - n * interval '1 second' FROM generate_series(1, %(open)s) n;
INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, actor_id, state, reason, created_at,
  ended_at, device_id)
SELECT gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), %(repo)s, 1 + n %% 1000, lpad(to_hex(n), 40, '0'),
  ARRAY['e2e'], gen_random_uuid(), 'taken', NULL, %(now)s - n * interval '1 second', %(now)s, gen_random_uuid()
  FROM generate_series(1, %(others)s) n;
ANALYZE hub.ci_start
"""
KEPT = 50_000
"""The pull requests outside the core repositories the hub keeps, each with one review record, the link its creating
device named and three involvements."""
OUTSIDE_VOLUME = """
INSERT INTO hub.pull_record_pull (id, org_id, wg_id, repo, number, head_sha, task_id, head_at, created_at, updated_at)
SELECT gen_random_uuid(), %(org)s, %(wg)s, 'example-org/outside-' || n %% 50, 1 + n / 50, %(head)s, %(task)s, %(now)s,
  %(now)s, %(now)s FROM generate_series(0, %(kept)s - 1) n;
INSERT INTO hub.pull_record (id, org_id, wg_id, pull_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT gen_random_uuid(), org_id, wg_id, id, number, 'review', head_sha, gen_random_uuid(), task_id, %(now)s, 1, 1,
  ARRAY['model-one'], 0, 0, 0 FROM hub.pull_record_pull;
INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)
SELECT gen_random_uuid(), CASE WHEN number = %(elsewhere)s THEN %(other)s ELSE wg_id END, 1,
  replace(id::text, '-', '') || repeat('a', 10) || 'A', task_id, gen_random_uuid(), role, repeat('S', 378) || 'Q',
  %(now)s, %(now)s FROM hub.pull_record_pull, unnest(ARRAY['created', 'pushed', 'reviewed']) role;
INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)
SELECT CASE WHEN number = %(elsewhere)s THEN %(other)s ELSE wg_id END, 1,
  replace(id::text, '-', '') || repeat('a', 10) || 'A', org_id, repo, number, 'device', %(now)s
  FROM hub.pull_record_pull;
ANALYZE hub.pull_record_pull;
ANALYZE hub.pull_record;
ANALYZE hub.pr_involvement;
ANALYZE hub.pr_link_pull
"""
BARE = "f" * 40
"""A head of the measured pull request without a Review 1."""
OUTSIDE = {"repo": "example-org/outside-25", "number": 501, "head_sha": HEAD, "checks": ["ci"]}
ELSEWHERE = 502
"""A pull request of the same repository a session of another workgroup created."""
SEEDED = (
    *SEEDED_PULLS,
    "hub.ci_start",
    "hub.pull_record_pull",
    "hub.pull_record",
    "hub.pr_involvement",
    "hub.pr_link_pull",
)
"""The tables `seed` fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
WHERE = (
    "org_id = %(org)s AND number = %(number)s"
    " AND repo_id = (SELECT id FROM hub.core_repo WHERE org_id = %(org)s AND full_name = %(repo)s)"
)
"""The measured pull request in `hub.core_pull`, with the parameters `seed` answers."""
RECORDED = (
    "WITH r AS (INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id,"
    " at, run, passes, models, blockers, todos, hints) SELECT gen_random_uuid(), org_id, gen_random_uuid(), repo_id,"
    " number, 'review', %(head)s, gen_random_uuid(), gen_random_uuid(), %(now)s, 1, 1, ARRAY['model-one'], 0, 0, 0"
    " FROM hub.core_pull WHERE {where} RETURNING id, org_id, repo_id, number)"
    " INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author, at,"
    " read_at) SELECT gen_random_uuid(), org_id, repo_id, number, id, 1, %(head)s, 'no_defect', 0, 'dev-one', %(now)s,"
    " %(now)s FROM r"
)
"""The defect-free Review 1 record of the measured head with its review row: the source that counts while
`records_decide` is on, as in the test hub (`agent_hub.pulls.review_source.held`)."""
BODY = {"repo": REPO, "number": NUMBER, "head_sha": HEAD, "checks": ["e2e"]}
"""The start the writer asks for the measured head."""
ROUTES = {
    "POST /v1/workgroups/{wg}/ci-starts (stored)": ("create", "ended_open"),
    "POST /v1/workgroups/{wg}/ci-starts (rerun)": ("rerun", "ended_open"),
    "POST /v1/workgroups/{wg}/ci-starts (duplicate)": ("duplicate", "opened"),
    "POST /v1/workgroups/{wg}/ci-starts (past_review)": ("past_review", "unreviewed"),
    "POST /v1/workgroups/{wg}/ci-starts (outside)": ("outside", "ended_open"),
    "POST /v1/workgroups/{wg}/ci-starts (other_workgroup)": ("elsewhere", "ended_open"),
    "GET /v1/workgroups/{wg}/ci-starts": ("listed", "ended_open"),
    "GET /v1/workgroups/{wg}/ci-starts (before)": ("listed_before", "ended_open"),
    "GET /v1/workgroups/{wg}/ci-starts (limit)": ("listed_most", "ended_open"),
    "GET /v1/device/ci-starts": ("device_open", "ended_open"),
    "POST /v1/device/ci-starts/{start} (taken)": ("taken", "opened"),
    "POST /v1/device/ci-starts/{start} (repeated)": ("taken", "taken_before"),
    "POST /v1/device/ci-starts/{start} (not_the_head)": ("superseded_end", "pushed"),
    "POST /v1/device/ci-starts/{start} (unserved)": ("unserved", "opened"),
    "POST /v1/device/ci-starts/{start} (waiting)": ("waiting", "opened"),
    "POST /v1/device/ci-starts/{start} (pull_request_left)": ("left", "pushed"),
}
"""Each measured path: its call (`calls`) and the state it starts from (`resets`)."""


def seed(checkpoints: Checkpoints, owner: psycopg.Connection[Any]) -> dict[str, Any]:
    """Seed the volume and make the measured pull request (module docstring); answers the parameters of `WHERE`."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    org, wg, now = str(scene_.org), str(scene_.wg), hub.clock()
    for statement in SEED.split(";"):
        if statement.strip():
            params = {"org": org, "user": scene_.reader.id, "now": now} if "%(" in statement else None
            owner.execute(statement, params)
    task, _session = checkpoints.outbox.session()
    values = {"org": org, "wg": wg, "number": NUMBER, "repo": REPO, "task": task, "head": HEAD, "now": now}
    owner.execute(
        "UPDATE hub.core_pull SET state = 'open', head_sha = %(head)s, review1_count = 1, review1_result = 'no_defect',"
        f" review1_head_sha = %(head)s WHERE {WHERE}",
        values,
    )
    owner.execute(RECORDED.format(where=WHERE), values)
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at) SELECT gen_random_uuid(),"
        f" org_id, repo_id, number, %(task)s, 'title', %(now)s FROM hub.core_pull WHERE {WHERE}",
        values,
    )
    seeded = {"org": org, "wg": wg, "repo": REPO, "number": NUMBER, "user": scene_.writer.id, "now": now} | {
        "history": HISTORY,
        "mine": MINE,
        "expired": EXPIRED,
        "superseded": SUPERSEDED,
        "open": OPEN,
        "others": OTHERS,
    }
    for statement in VOLUME.split(";"):
        owner.execute(statement, seeded)
    other = str(scene_.draft.default_wg)
    for statement in OUTSIDE_VOLUME.split(";"):
        owner.execute(statement, {**values, "kept": KEPT, "elsewhere": ELSEWHERE, "other": other})
    return values


def calls(checkpoints: Checkpoints, owner: psycopg.Connection[Any], start: str) -> dict[str, Callable[[], Any]]:
    """The measured calls by their names in `ROUTES`; `start` is the measured start of the head."""
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    writer, reader, device = scene_.writer.browser, scene_.reader.browser, checkpoints.client()
    path = f"/v1/workgroups/{scene_.wg}/ci-starts"
    deep = owner.execute(
        "SELECT id FROM hub.ci_start WHERE wg_id = %s AND repo = %s AND number = %s ORDER BY created_at DESC, id DESC"
        " OFFSET %s LIMIT 1",
        (str(scene_.wg), REPO, NUMBER, MINE // 2),
    ).fetchone()
    assert deep is not None
    anchor = str(deep[0])

    def create() -> Any:
        hub.clock.advance(1)  # no two signed requests carry the same time
        assert ok(writer.post(path, json=BODY))["state"] == "open"

    def rerun() -> Any:
        hub.clock.advance(1)
        assert ok(writer.post(path, json={**BODY, "rerun": True}))["rerun"] is True

    def duplicate() -> Any:
        hub.clock.advance(1)
        refused = writer.post(path, json=BODY, extensions=NOT_CONTRACT)
        assert refused.status_code == 409, refused.text

    def listed() -> Any:
        hub.clock.advance(1)
        page = ok(reader.get(path, params={"repo": REPO, "number": str(NUMBER)}, extensions=NOT_CONTRACT))
        assert (len(page["starts"]), page["cut"]) == (store.SHOWN, True)

    def listed_before() -> Any:
        hub.clock.advance(1)
        query = {"repo": REPO, "number": str(NUMBER), "before": anchor}
        page = ok(reader.get(path, params=query, extensions=NOT_CONTRACT))
        assert (len(page["starts"]), page["cut"]) == (store.SHOWN, True)

    def listed_most() -> Any:
        hub.clock.advance(1)
        query = {"repo": REPO, "number": str(NUMBER), "limit": str(store.SHOWN_MAX)}
        page = ok(reader.get(path, params=query, extensions=NOT_CONTRACT))
        assert (len(page["starts"]), page["cut"]) == (store.SHOWN_MAX, True)
        assert page["total"] >= MINE

    def device_open() -> Any:
        hub.clock.advance(1)
        page = ok(device.get("/v1/device/ci-starts", extensions=NOT_CONTRACT))
        assert (len(page["starts"]), page["cut"]) == (store.DEVICE_SHOWN, True)

    named = (create, rerun, duplicate, listed, listed_before, listed_most, device_open)
    others = (*device_ends(checkpoints, start), *other_starts(checkpoints))
    return {call.__name__: call for call in (*named, *others)}


def device_ends(checkpoints: Checkpoints, start: str) -> tuple[Callable[[], Any], ...]:
    """The ends of the measured start and the reports about it by the scene's device."""
    hub, device, end = checkpoints.outbox.hub, checkpoints.client(), f"/v1/device/ci-starts/{start}"

    def taken() -> Any:
        hub.clock.advance(1)
        answer = device.post(end, json={"outcome": "taken", "reason": None}, extensions=NOT_CONTRACT)
        assert ok(answer) == {"state": "taken", "automatic": False}

    def superseded_end() -> Any:
        hub.clock.advance(1)
        answer = device.post(end, json={"outcome": "taken", "reason": None}, extensions=NOT_CONTRACT)
        assert (answer.status_code, answer.json()["detail"]["reason"]) == (409, "not_the_head"), answer.text

    def unserved() -> Any:
        hub.clock.advance(1)
        body = {"outcome": "refused", "reason": store.NOT_SERVED}
        assert ok(device.post(end, json=body, extensions=NOT_CONTRACT))["state"] == "open"

    def waiting() -> Any:
        hub.clock.advance(1)
        body = {"outcome": "refused", "reason": store.WAITING[0]}
        assert ok(device.post(end, json=body, extensions=NOT_CONTRACT))["state"] == "open"

    def left() -> Any:
        hub.clock.advance(1)
        body = {"outcome": "refused", "reason": store.PULL_LEFT}
        assert ok(device.post(end, json=body, extensions=NOT_CONTRACT))["state"] == "refused"

    return taken, superseded_end, unserved, waiting, left


def other_starts(checkpoints: Checkpoints) -> tuple[Callable[[], Any], ...]:
    """The starts of ADR-4463: an admin's one past the missing Review 1, one outside the core repositories, and the
    refusal of one whose pull request another workgroup created."""
    clock, scene_ = checkpoints.outbox.hub.clock, checkpoints.scene
    path = f"/v1/workgroups/{scene_.wg}/ci-starts"
    bare = {**BODY, "head_sha": BARE, "past_review": True}

    def past_review() -> Any:
        clock.advance(1)
        assert ok(scene_.admin.browser.post(path, json=bare))["past_review"] is True

    def outside() -> Any:
        clock.advance(1)
        assert ok(scene_.writer.browser.post(path, json=OUTSIDE))["repo"] == OUTSIDE["repo"]

    def elsewhere() -> Any:
        clock.advance(1)
        refused = scene_.admin.browser.post(path, json={**OUTSIDE, "number": ELSEWHERE}, extensions=NOT_CONTRACT)
        assert (refused.status_code, refused.json()["detail"]["reason"]) == (409, "other_workgroup"), refused.text

    return past_review, outside, elsewhere


def resets(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], values: dict[str, Any], start: str
) -> dict[str, Callable[[], Any]]:
    """The states the calls start from by their names in `ROUTES`, set through the owner's connection outside the
    timer (`Bench.resets`); `values` are the parameters of `WHERE`, `start` the measured start."""
    clock, device_id = checkpoints.outbox.hub.clock, checkpoints.outbox.device.id

    def ended_open() -> None:
        """Every start of the measured head ended, so a new one may be asked, and the measured head the head of its
        pull request."""
        owner.execute(f"UPDATE hub.core_pull SET head_sha = %(head)s WHERE {WHERE}", values)
        for repo, number in ((REPO, NUMBER), (OUTSIDE["repo"], OUTSIDE["number"])):
            owner.execute(
                "UPDATE hub.ci_start SET state = 'taken', ended_at = %s, device_id = %s"
                " WHERE org_id = %s AND repo = %s AND number = %s AND state = 'open'",
                (clock(), device_id, values["org"], repo, number),
            )

    def opened() -> None:
        """The measured start open again, as asked a moment ago."""
        ended_open()
        owner.execute(
            "UPDATE hub.ci_start SET state = 'open', ended_at = NULL, device_id = NULL, reason = NULL,"
            " unserved_by = NULL, waiting = NULL, created_at = %s WHERE id = %s",
            (clock(), start),
        )

    def pushed() -> None:
        """The measured start open, its head pushed over a moment ago."""
        opened()
        owner.execute(f"UPDATE hub.core_pull SET head_sha = %(pushed)s WHERE {WHERE}", values | {"pushed": "d" * 40})

    def unreviewed() -> None:
        """The measured head the current one without a Review 1 of it, and no start of it open."""
        ended_open()
        owner.execute(f"UPDATE hub.core_pull SET head_sha = %(bare)s WHERE {WHERE}", values | {"bare": BARE})

    def taken_before() -> None:
        """The measured start taken by the scene's device a moment ago (the lost answer)."""
        opened()
        owner.execute(
            "UPDATE hub.ci_start SET state = 'taken', ended_at = %s, device_id = %s WHERE id = %s",
            (clock(), device_id, start),
        )

    return {reset.__name__: reset for reset in (ended_open, opened, pushed, unreviewed, taken_before)}


def prepare(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], database: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> Bench:
    """Seed the volume, let the server work it off, ask the measured start and put the timer around the app (module
    docstring). The quiet stands before the first call of the hub: a measuring run judges every statement of the test,
    and the `COMMIT` of a call right after the seed waits behind the seed's own writes."""
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    values = seed(checkpoints, owner)
    quiet(database, *SEEDED)
    hub = checkpoints.outbox.hub
    hub.clock.advance(1)
    asked = checkpoints.scene.writer.browser.post(f"/v1/workgroups/{values['wg']}/ci-starts", json=BODY)
    start = str(ok(asked)["id"])
    call, reset = calls(checkpoints, owner, start), resets(checkpoints, owner, values, start)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    bench = Bench(checkpoints, timer)
    bench.routes = {name: call[made] for name, (made, _reset) in ROUTES.items()}
    bench.resets = {name: reset[back] for name, (_call, back) in ROUTES.items()}
    return bench


def plans(owner: psycopg.Connection[Any], org: str, wg: str, now: Any) -> dict[str, str]:
    """`EXPLAIN` of the statements on `hub.ci_start` with the routes' parameters (`EXPLAIN` without `ANALYZE` changes
    nothing, also of the conditional end)."""
    since = now - timedelta(seconds=store.OPEN_FOR_S)
    start = owner.execute("SELECT id, created_at FROM hub.ci_start WHERE repo = %s LIMIT 1", (REPO,)).fetchone()
    assert start is not None
    ident, at = start
    device = "00000000-0000-7000-8000-000000000000"
    statements: dict[str, tuple[str, tuple[Any, ...]]] = {
        "OPEN_HEAD": (store.OPEN_HEAD, (org, REPO, NUMBER, HEAD, since, False, False, wg)),
        "OPEN_RERUN": (store.OPEN_RERUN, (org, REPO, NUMBER, HEAD, since, ["e2e"], wg, False)),
        "ANCHOR": (store.ANCHOR, (ident, wg, REPO, NUMBER)),
        "OF_PULL": (store.OF_PULL, (wg, REPO, NUMBER, store.SHOWN + 1)),
        "OF_PULL_BEFORE": (store.OF_PULL_BEFORE, (wg, REPO, NUMBER, at, ident, store.SHOWN + 1)),
        "TOTAL": (store.TOTAL, (wg, REPO, NUMBER, store.STARTS_TOTAL_MAX + 1)),
        "OPEN_OF_WGS": (store.OPEN_OF_WGS, ([wg], since, store.DEVICE_READ)),
        "END": (store.END, ("taken", None, now, device, ident, [wg], since)),
        "UNSERVED": (store.UNSERVED, (device, ident, [wg], since)),
        "ONE": (store.ONE, (ident, [wg])),
    }
    found = {name: owner.execute("EXPLAIN " + sql, params).fetchall() for name, (sql, params) in statements.items()}
    return {name: "\n".join(str(row[0]) for row in rows) for name, rows in found.items()}


@pytest.mark.timing
def test_every_route_of_the_starts_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = prepare(checkpoints, owner, migrated_db, monkeypatch)
    scene_ = checkpoints.scene
    for name, plan in plans(owner, str(scene_.org), str(scene_.wg), checkpoints.outbox.hub.clock()).items():
        print(f"plan {name}\n{plan}")
        assert "seq scan on ci_start" not in plan.lower(), (name, plan)
    measured = {name: bench.measure(name) for name in bench.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
