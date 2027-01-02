"""Support of the timing tests of ADR-1191 section 6 for ADR-1316 P5 (`agent_hub.automerge.reads`): the hub calls
whose work the reasons without facts change answer every single request within the maximum at a volume like
production's.

- `POST /v1/device/pr-watch`: the report's prefetch reads `reads.rows` for its candidates (one statement for every
  link, over each link's newest involvement row with a core pull request's task link, the repository and the pull
  request) and writes the reason with its `reason_detail`; measured with a report without facts, with facts, and one
  that alternates between them (every call a new reason: the state row, its audit row and the notice change), and with
  facts that are only too old of a head that waits for the release of its rules documents (the reason stays).
- `GET /v1/workgroups/{wg}/pr-links` and `GET /v1/device/pr-watch`: the link reads, which select `reason_detail`.
- `PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge`: a person's setting, which answers the link's
  `auto_merge` with its detail; set by an admin without write access of their own. Measured with `inherit` and `on` in
  turn, with `off` and back in turn, and of a link that an `off` of another workgroup holds (`held_elsewhere`). Of that
  link also `PUT .../assignee`, the renew of a row by another request (`linkstates._renewed`), and the read of it, which
  asks whether its reader is a member (`automerge.holding.for_reader`). Of these routes (`HELD`) every call counts, the
  cold first ones as well.

The volume is the core pull requests' own timing seed (`tests/platform/hub/pulls/routes/test_pulls_read_timing.py`: 50
repositories with 1,000 pull requests each, 500,000 changes, about 303,000 task links of 2,000 tasks), an involvement
row of the workgroup for every one of those task links (the probe of `reads.rows` walks `pr_involvement_pull`), and the
6,000 links of `tests/platform/hub/contexts/test_pr_links_timing.py`, each with a state of auto-merge. The measured
link is tied to the seed's pull request `dfxswiss/repo-25#501`, read by the hub's reader. The switch `records_decide`
is on, as the hub binds it, so the measured statements are those that count a review by its record
(`review_columns.COLUMNS`): the pull requests of the measured link and of the other candidates carry a defect-free
review record of each run at exactly their head with its review row and review columns (`RECORDED`), and the kept facts
the mark of such a build (`review_columns.mark`).

Each call is measured by the timer around the hub app's whole ASGI stack of
`tests/platform/hub/autofix/test_autofix_timing.py` (ADR-1191 section 2): `WARM` calls of each route first, a full
collection of the seeding's garbage, then `CALLS` calls, every one below the maximum (ADR-1191 section 1). The maximum,
the 99th percentile and the median are printed for the pull request's figures; the same measurement on the base (without
the assertion of the reason, which is `unread` there and reads and writes no detail) gave the figures before. Marked
`timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`").

The routes are measured one per test, each on its own seed (`measured_route`), in four files so each fits a run of
its own: `test_read_reasons_timing.py` (the reports),
`test_read_reasons_candidates_timing.py` (the report of `CANDIDATES` links), `test_read_reasons_links_timing.py` (the
link reads of a person) and `test_read_reasons_watch_timing.py` (the device's read, a person's setting and `HELD`).
"""

from __future__ import annotations

import gc
import itertools
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.automerge import review_columns
from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits, maximum
from tests.platform.hub.autofix.test_autofix_timing import SEEDED_PULLS, Timer, figures
from tests.platform.hub.automerge.support import LINK_ONLY, by_admin
from tests.platform.hub.automerge.test_decision import facts, merge_item, ready, setting
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, link_pass, stored_states
from tests.platform.hub.contexts.test_pr_links import TAG, sealed
from tests.platform.hub.contexts.test_pr_links_timing import seed as seed_links
from tests.platform.hub.contexts.test_pr_watch import TARGET
from tests.platform.hub.pulls.routes.test_pulls_read_timing import SEED
from tests.platform.hub.quiet import quiet

CALLS = 200
WARM = 20
BOUND_SECONDS = maximum.DEFAULT_SECONDS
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
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
RECORDED = f"""
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run, passes,
  models, blockers, todos, hints)
SELECT {V7}, p.org_id, %(wg)s, p.repo_id, p.number, 'review', p.head_sha, %(session)s, %(task)s, %(at)s, k, 1,
  ARRAY['model-a'], 0, 0, 0
FROM hub.core_pull p CROSS JOIN generate_series(1, 2) k
WHERE p.org_id = %(org)s AND p.number > %(number)s - %(count)s AND p.number <= %(number)s
  AND p.repo_id = (SELECT id FROM hub.core_repo WHERE full_name = %(repo)s);
INSERT INTO hub.core_review (id, org_id, repo_id, number, record_id, run, head_sha, result, defects, author, at,
  read_at)
SELECT {V7}, x.org_id, x.repo_id, x.number, x.id, x.run, x.head_sha, 'no_defect', 0, p.author, x.at, x.at
FROM hub.pull_record x JOIN hub.core_pull p ON p.repo_id = x.repo_id AND p.number = x.number
WHERE x.org_id = %(org)s AND x.kind = 'review';
UPDATE hub.core_pull p SET review1_count = 1, review1_result = 'no_defect', review1_head_sha = p.head_sha,
  review1_on_head = true, review2_count = 1, review2_result = 'no_defect', review2_head_sha = p.head_sha,
  review2_on_head = true
FROM hub.pull_record x WHERE x.org_id = %(org)s AND x.kind = 'review' AND x.run = 1 AND p.repo_id = x.repo_id
  AND p.number = x.number AND p.head_sha = x.head_sha;
ANALYZE hub.pull_record, hub.core_review, hub.core_pull
"""
"""A defect-free review record of each run at exactly the head of the measured link's pull request and of every other
candidate's (`CANDIDATES`, the numbers up to `NUMBER` of `REPO`), with its review row and the pull request's review
columns, as `agent_hub.records.store.decide_review` and the reader write them: with the switch `records_decide` on
(`prepare` holds it on), the hub counts a run only by such a record (`review_columns.COLUMNS`), so without them every
candidate waits `review1`. One set-based statement each, at the seed's volume."""
STATES = """
INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, refusals, updated_at)
SELECT wg_id, epoch, tag, 'waiting', 'checks', 0, now() FROM hub.pr_link WHERE wg_id = %(wg)s AND tag <> %(tag)s
ON CONFLICT DO NOTHING;
ANALYZE hub.auto_merge_state
"""
SEEDED = (
    *SEEDED_PULLS,
    "hub.core_pull_facts",
    "hub.pull_record",
    "hub.core_review",
    "hub.pr_involvement",
    "hub.pr_link",
    "hub.pr_link_watch",
    "hub.pr_link_auto_merge",
    "hub.task_mode",
    "hub.auto_merge_state",
)
"""The tables `prepare` fills, quieted before the first call of `measure` (`tests/platform/hub/quiet.py`)."""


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
    # the statements measured are those of the switch `records_decide` on, as the hub binds it (`create_app`), whatever
    # the folder's `checkpoints` pinned (as `test_hubfacts_lifecycle.py` pins it)
    monkeypatch.setattr(review_columns, "_BOUND", [True])
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    org, now = str(scene.org), hub.clock()
    for statement in SEED.split(";"):
        if statement.strip():
            params = {"org": org, "user": scene.reader.id, "now": now} if "%(" in statement else None
            owner.execute(statement, params)
    task, session, _identity = ready(checkpoints)
    # every pull request is an admin's (`agent_hub.automerge.admins`), so the reasons after `not_admin` are measured:
    # the owner of the links' task is one, and so is the owner of the seed's tasks, the organization's own ID
    by_admin(checkpoints, task)
    owner.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%(org)s, %(org)s, 'user', 'admin', 0)",
        {"org": org},
    )
    wg = str(checkpoints.outbox.desk.wg)
    values = {"org": org, "wg": wg, "task": task, "session": session, "sealed": SEALED, "tag": TAG}
    recorded = {**values, "at": now, "number": NUMBER, "count": CANDIDATES, "repo": REPO}
    for statement in RECORDED.split(";"):
        owner.execute(statement, recorded)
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
        " at) SELECT %(id)s, org_id, repo_id, number, %(task)s, %(session)s, %(id)s, 'created', 'operation', now()"
        " FROM hub.core_pull WHERE org_id = %(org)s AND number = %(number)s"
        " AND repo_id = (SELECT id FROM hub.core_repo WHERE full_name = %(repo)s)",
        {**values, "id": tie, "number": NUMBER, "repo": REPO},
    )
    device, reader = checkpoints.client(), scene.reader.browser
    links = f"/v1/workgroups/{wg}/pr-links"
    # ADR-1316 P5: the hub decides on the facts it built and kept itself (`hub.core_pull_facts`); a report carries only
    # the attempt's outcome, and a runner before this change its facts, which the hub ignores
    sent = {"items": [merge_item(None)]}
    # with the mark of a build of the switch `records_decide` while it is on (`review_columns.mark`)
    kept = {name: value for name, value in facts(checks="pending").items() if name not in LINK_ONLY}
    kept |= review_columns.mark()
    # built at the hub's time after the reader's newest change of each pull request (`hubfacts.fresh`)
    build = (
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT repo_id, number, org_id, head_sha, 'develop', %(facts)s, true, %(at)s,"
        " GREATEST(read_at, changed_at) FROM hub.core_pull WHERE org_id = %(org)s AND number = ANY(%(numbers)s)"
        " AND repo_id = (SELECT id FROM hub.core_repo WHERE full_name = %(repo)s)"
        " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha"
    )
    owner.execute(
        build,
        {
            **values,
            "facts": Jsonb({"heavy_rows_v2": "success", **kept}),
            "at": hub.clock(),
            "numbers": [NUMBER],
            "repo": REPO,
        },
    )
    # the measured link's build of its current head, or only one of another head; every build as of the hub's time
    built = (
        "UPDATE hub.core_pull_facts SET head_sha = CASE WHEN number = ANY(%(numbers)s) THEN %(head)s ELSE head_sha END,"
        " built_at = %(at)s"
    )
    current = (
        "SELECT head_sha FROM hub.core_pull WHERE number = %(number)s"
        " AND repo_id = (SELECT id FROM hub.core_repo WHERE full_name = %(repo)s)"
    )
    [(head,)] = owner.execute(current, {"number": NUMBER, "repo": REPO}).fetchall()
    many = candidates(checkpoints, owner, values, build=build, kept=kept)
    turns = iter([True, False] * 1_000_000)
    first = ok(device.post(TARGET, json=sent))["items"][0]["auto_merge"]
    # tied to its read core pull request with kept facts of its head: decided on them (the check still runs)
    assert (first["state"], first["reason"]) == ("waiting", "checks"), first

    def report(facts_kept: bool | None = None, body: dict[str, Any] = sent) -> Callable[[], Any]:
        def call() -> Any:
            hub.clock.advance(1)
            keep = next(turns) if facts_kept is None else facts_kept
            # the build of the current head kept, or only one of another head (outside the timer)
            owner.execute(built, {"head": head if keep else "0" * 40, "numbers": [NUMBER], "at": hub.clock()})
            answer = ok(device.post(TARGET, json=body, extensions=NOT_CONTRACT))
            assert answer["items"][0]["auto_merge"]["state"] == "waiting", answer

        return call

    persons = setting_routes(checkpoints, owner, links)
    stored_states(checkpoints)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    routes = {
        "POST /v1/device/pr-watch (no facts)": report(False),
        "POST /v1/device/pr-watch (facts)": report(True),
        "POST /v1/device/pr-watch (no facts and facts in turn)": report(),
        "POST /v1/device/pr-watch (rules documents, facts too old)": rules(checkpoints, owner, head, kept),
        f"POST /v1/device/pr-watch ({len(many['items'])} candidates)": report(True, many),
        "GET /v1/workgroups/{wg}/pr-links": lambda: ok(reader.get(links, extensions=NOT_CONTRACT)),
        "GET /v1/workgroups/{wg}/pr-links?state=open&limit=200": lambda: ok(
            reader.get(links, params={"state": "open", "limit": "200"}, extensions=NOT_CONTRACT)
        ),
        "GET /v1/device/pr-watch": lambda: ok(device.get(TARGET, extensions=NOT_CONTRACT)),
        **persons,
    }
    return timer, routes


def setting_routes(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], links: str
) -> dict[str, Callable[[], Any]]:
    """The calls of a person's setting and of `HELD` by their routes; `links`: the address of the workgroup's links."""
    scene = checkpoints.scene
    # set by an admin without write access of their own, the longest check of `merging.grants.may_ask`
    owner.execute(
        "UPDATE hub.wg_access SET access = 'read' WHERE wg_id = %(wg)s AND user_id = %(user)s",
        {"wg": str(checkpoints.outbox.desk.wg), "user": scene.admin.id},
    )
    flips, offs = itertools.cycle(["inherit", "on"]), itertools.cycle(["off", "inherit"])
    persons = itertools.cycle([scene.reader.id, None])

    def flip(values: Iterator[str] = flips) -> Any:
        assert setting(checkpoints, next(values), actor=scene.admin, extensions=NOT_CONTRACT)[0] == 200

    def assign() -> Any:
        body = {"assignee_id": next(persons)}
        ok(scene.writer.browser.put(f"{links}/1/{TAG}/assignee", json=body, extensions=NOT_CONTRACT))

    def read_held() -> Any:
        found = ok(scene.reader.browser.get(f"{links}/1/{TAG}", extensions=NOT_CONTRACT))
        assert found["auto_merge_held"]["link"] == "other_workgroup", found

    off_and_back, held, assignee, one = HELD
    return {SETTING: flip, off_and_back: lambda: flip(offs), held: flip, assignee: assign, one: read_held}


def held_elsewhere(checkpoints: Checkpoints, owner: psycopg.Connection[Any]) -> None:
    """A link of another workgroup tied to the measured link's pull request and set `off`, and the pass that stores who
    holds the measured link (`automerge.holding`)."""
    tie, wg = uuid7(), uuid7()
    values = {"id": tie, "wg": wg, "tag": "H" * 42 + "A", "own": checkpoints.scene.wg, "of": TAG, "sealed": SEALED}
    for statement in (
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " SELECT %(wg)s, 1, %(tag)s, task_id, session_id, now() FROM hub.pr_link"
        " WHERE wg_id = %(own)s AND epoch = 1 AND tag = %(of)s",
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " SELECT %(id)s, wg_id, epoch, tag, task_id, session_id, 'pushed', %(sealed)s, now(), now() FROM hub.pr_link"
        " WHERE wg_id = %(wg)s",
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) SELECT %(id)s, p.org_id, p.repo_id, p.number, l.task_id, l.session_id, %(id)s, 'pushed', 'operation',"
        " now() FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id AND r.full_name = %(repo)s"
        " CROSS JOIN hub.pr_link l WHERE p.number = %(number)s AND l.wg_id = %(wg)s",
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at, set_via)"
        " VALUES (%(wg)s, 1, %(tag)s, 'off', '{}', %(user)s, now(), 'session')",
    ):
        more = {"repo": REPO, "number": NUMBER, "user": checkpoints.scene.writer.id}
        assert owner.execute(statement, {**values, **more}).rowcount == 1
    link_pass(checkpoints)


def rules(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], head: str, kept: dict[str, Any]
) -> Callable[[], Any]:
    """A report of the measured link whose head changes only rules documents: the first one decides on fresh facts,
    every later one on facts that are only too old, which keep the reason (`store._holds_rules`) after the read of the
    head's release."""
    device, clock = checkpoints.client(), checkpoints.outbox.hub.clock
    sent = {"items": [merge_item(None)]}
    only = Jsonb({"heavy_rows_v2": "success", **kept, "checks": "success", "rules_files": "only"})
    ages = itertools.chain([timedelta(0)], itertools.repeat(timedelta(days=1)))

    def call() -> Any:
        clock.advance(1)
        owner.execute(
            "UPDATE hub.core_pull_facts SET facts = %(facts)s, head_sha = %(head)s, built_at = %(at)s"
            " WHERE number = %(number)s AND repo_id = (SELECT id FROM hub.core_repo WHERE full_name = %(repo)s)",
            {"facts": only, "head": head, "at": clock() - next(ages), "number": NUMBER, "repo": REPO},
        )
        answer = ok(device.post(TARGET, json=sent, extensions=NOT_CONTRACT))["items"][0]["auto_merge"]
        assert (answer["state"], answer["reason"]) == ("waiting", "rules_release"), answer

    return call


CANDIDATES = 50
PER_LINK_SECONDS = 0.010
"""The median cost of one candidate of the many-links report: the base's (about 7 ms) with room for the machine."""
"""The candidates of one report of the many-links case: the measured link and 49 more of the same task, every one tied
to a pull request of the seed, half of them with kept facts of their head (the rest decided without facts)."""


def tag_of(index: int) -> str:
    return f"{index:02d}" + "M" * 40 + "A"


def candidates(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    values: dict[str, Any],
    *,
    build: str,
    kept: dict[str, Any],
) -> dict[str, Any]:
    """`CANDIDATES` links of the scene's task, each tied to a pull request of `REPO` (an involvement row with its task
    link), every second one with kept facts of its head; the report body that names all of them."""
    device, task, session = checkpoints.client(), values["task"], values["session"]
    tags, numbers = [], []
    for index in range(1, CANDIDATES):
        tag, number = tag_of(index), NUMBER - index
        body = {"session_id": session, "epoch": 1, "tag": tag, "sealed": sealed(task, f"device:{session}", tag=tag)}
        assert device.post("/v1/device/pr-links", json=body).status_code == 200
        tie = uuid7()
        owner.execute(
            "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
            " VALUES (%(id)s, %(wg)s, 1, %(tag)s, %(task)s, %(session)s, 'pushed', %(sealed)s, now(), now())",
            {**values, "id": tie, "tag": tag},
        )
        owner.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role,"
            " source, at) SELECT %(id)s, org_id, repo_id, number, %(task)s, %(session)s, %(id)s, 'created',"
            " 'operation', now() FROM hub.core_pull WHERE org_id = %(org)s AND number = %(number)s"
            " AND repo_id = (SELECT id FROM hub.core_repo WHERE full_name = %(repo)s)",
            {**values, "id": tie, "number": number, "repo": REPO},
        )
        tags.append(tag)
        if index % 2 == 0:
            numbers.append(number)
    at = checkpoints.outbox.hub.clock()
    owner.execute(
        build,
        {**values, "facts": Jsonb({"heavy_rows_v2": "success", **kept}), "at": at, "numbers": numbers, "repo": REPO},
    )
    owner.execute("ANALYZE hub.pr_involvement, hub.core_pull_task, hub.core_pull_facts")
    item = merge_item(None)
    return {"items": [item] + [{**item, "tag": tag} for tag in tags]}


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


REPORTS = (
    "POST /v1/device/pr-watch (no facts)",
    "POST /v1/device/pr-watch (facts)",
    "POST /v1/device/pr-watch (no facts and facts in turn)",
    "POST /v1/device/pr-watch (rules documents, facts too old)",
)
MANY = "POST /v1/device/pr-watch ("
"""The beginning of the name of the report of `CANDIDATES` links (its count follows)."""
LINKS = ("GET /v1/workgroups/{wg}/pr-links", "GET /v1/workgroups/{wg}/pr-links?state=open&limit=200")
SETTING = "PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/auto-merge"
WATCH = ("GET /v1/device/pr-watch", SETTING)
ELSEWHERE = "(held elsewhere)"
"""The end of the name of a route measured with the link held by an `off` of another workgroup (`held_elsewhere`)."""
HELD = (
    f"{SETTING} (off and back)",
    f"{SETTING} {ELSEWHERE}",
    f"PUT /v1/workgroups/{{wg}}/pr-links/{{epoch}}/{{tag}}/assignee {ELSEWHERE}",
    f"GET /v1/workgroups/{{wg}}/pr-links/{{epoch}}/{{tag}} {ELSEWHERE}",
)
"""The routes that store or read a link somebody set `off`, every call of which counts, the first ones included."""


def measured_route(
    checkpoints: Checkpoints,
    owner: psycopg.Connection[Any],
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    database: HubDatabase,
) -> None:
    """Seed the volume (`prepare`), quiet the database (`tests/platform/hub/quiet.py`), measure the one route `route`
    (`measure`), print its figures and hold its bound: every call below `BOUND_SECONDS`, the report of `CANDIDATES`
    links included, and for that report also the median per link below `PER_LINK_SECONDS`. Of a route of `HELD` the
    calls before the measured ones count as well, and the first one is printed."""
    timer, routes = prepare(checkpoints, owner, monkeypatch)
    if route.endswith(ELSEWHERE):
        held_elsewhere(checkpoints, owner)
    quiet(database, *SEEDED)
    many = next(name for name in routes if name.startswith(MANY) and "candidates" in name)
    name = many if route == MANY else route
    durations = measure(timer, routes[name])
    if name in HELD:
        durations = list(timer.seen)
        print("ms first", name, round(durations[0] * 1000, 1))
    print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    if name == many:
        # the hub's facts, reasons and links of a report are read in one statement each for all of its candidates
        # (`store.prefetch`), and the links' `untold` once per workgroup before and after the items
        # (`agent_hub.contexts.watch._frames`): read per link, their plans alone put this report over 100 ms (#1794)
        assert sorted(durations)[len(durations) // 2] / CANDIDATES < PER_LINK_SECONDS
    over = [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
    assert not over, {name: over}
