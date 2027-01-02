"""U-HUB-covered-pulls (timing, ADR-1191, rule E-87): the page "Pull Requests" at the size it has with every repository
of the GitHub owners with a webhook - 150 repositories, 30 core ones and 120 others, with 1,000 open pull requests, 200
and 800, every state and one in five with a task, beside 20 ended ones per repository and 30 days of snapshots.

Measured, `ROUNDS` times each, every single request through the hub app as a member's signed request:

- every page of `open-all` in each order and by each filter, `open-counts` whole and as a preview, `open-list` of a core
  repository and of another one, `open-history` over its longest window, and every page of `states`;
- every statement of the hub behind them and of the jobs `coordinator.next_steps` and `pulls.open_history`: the first
  fill, a pass with every covered row due, one with nothing due, and a snapshot with its settlement.

Each request and each statement holds the bound; no percentile and no second round excuses one.

A second scene adds 30,000 ended pull requests and 1,700 repositories outside the figures and measures `open-counts` and
`states` as whole requests at the hub, for an admin with the stored lists at their bounds and for a member (ADR-4518
section 7); it prints its figures and judges no time."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.coordinator import nextstore
from agent_hub.http import limits, maximum, timing
from agent_hub.pulls import every, history, persons, shown
from agent_hub.stream import publish
from agent_hub.webhooks import relay
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.covered_support import CoveredSeed
from tests.platform.hub.pulls.routes.test_covered_pulls import repository_delivery
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

CORE, COVERED, CORE_OPEN, COVERED_OPEN, ENDED = 30, 120, 200, 800, 20
ROUNDS = 5
BOUND_MS = maximum.DEFAULT_MS
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
COLUMNS = (
    "id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha, created_at, updated_at,"
    " changed_at, ci, mergeable, mergeable_current, review1_result, review1_head_sha, review1_on_head, merge_ready,"
    " release, read_at, responsible_task"
)
CORE_COLUMNS = (", class, counted, written_by", ", 'waiting', true, 'reconcile'")
"""What a row of `hub.core_pull` holds besides, and its values."""


def pulls_of(table: str, repos: str, count: int, opened: int, more: tuple[str, str] = ("", "")) -> str:
    """The pull requests of the repositories `repos`: `opened` open ones over all of them, then `ENDED` ended each."""
    each = -(-opened // count)
    return f"""
INSERT INTO hub.{table} ({COLUMNS}{more[0]}, closed_at)
SELECT {V7}, %(org)s, r.id, n, 'Pull ' || n, 'author-' || (n %% 9), n %% 7 = 0, ARRAY['label'],
  CASE WHEN n > {each} THEN 'closed' ELSE 'open' END, 'develop', 'feature-' || n, repeat('b', 40),
  %(now)s - make_interval(hours => (r.position * 37 + n * 13)::integer %% 900, mins => 30), %(now)s,
  %(now)s - make_interval(mins => (r.position * 7 + n)::integer %% 600),
  (ARRAY['success', 'failure', 'pending', 'none'])[1 + n %% 4], CASE WHEN n %% 11 = 0 THEN 'conflict' ELSE 'clean' END,
  n %% 13 <> 0, 'no_defect', repeat('b', 40), n %% 2 = 0, false, n %% 25 = 1, %(now)s,
  CASE WHEN n %% 5 = 0 THEN %(task)s::uuid END{more[1]}, CASE WHEN n > {each} THEN %(now)s END
FROM (SELECT x.id, row_number() OVER (ORDER BY x.full_name) AS position FROM hub.{repos} x WHERE x.org_id = %(org)s) r
CROSS JOIN generate_series(1, {each + ENDED}) n WHERE n > {each} OR (r.position - 1) * {each} + n <= {opened}"""


SEED = f"""
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)
VALUES (%(task)s, %(org)s, %(wg)s, %(writer)s, 'working', %(now)s, %(now)s, %(now)s);
INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, read_at, reconciled_at, reader, reconcile_seconds)
SELECT {V7}, %(org)s, 'example-org/core-' || r, %(now)s, %(now)s, %(now)s, 'ok', 60 FROM generate_series(1, {CORE}) r;
INSERT INTO hub.covered_repo (id, org_id, full_name, github_id, private, archived, default_branch, state, read_at,
  reconciled_at, interval_seconds, due_at, first_seen_at)
SELECT {V7}, %(org)s, 'example-org/other-' || r, 5000 + r, false, false, 'develop', 'covered', %(now)s, %(now)s, 300,
  %(now)s, %(now)s FROM generate_series(1, {COVERED}) r;
{pulls_of("core_pull", "core_repo", CORE, CORE_OPEN, CORE_COLUMNS)};
{pulls_of("covered_pull", "covered_repo", COVERED, COVERED_OPEN)};
INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)
SELECT {V7}, %(org)s, p.repo_id, p.number, %(task)s, {V7}, 'created', 'operation', %(now)s
FROM hub.core_pull p WHERE p.org_id = %(org)s AND p.number %% 5 = 0;
INSERT INTO hub.core_pull_open_snapshot (id, org_id, slot, at, repos, total, uncounted, complete, unattributed)
SELECT {V7}, %(org)s, %(first)s::timestamptz + s * interval '{history.SLOT_SECONDS} seconds',
  %(first)s::timestamptz + s * interval '{history.SLOT_SECONDS} seconds' + interval '5 seconds',
  (SELECT array_agg('example-org/repository-' || n) FROM generate_series(1, 140 + s / 200) n), 900, 0, true, 900
FROM generate_series(0, %(slots)s - 1) s
"""
SEEDED = (
    "hub.task",
    "hub.core_repo",
    "hub.covered_repo",
    "hub.core_pull",
    "hub.covered_pull",
    "hub.core_pull_task",
    "hub.core_pull_open_snapshot",
)
STORED = (
    "hub.core_pull_shown",
    "hub.covered_pull_shown",
    "hub.core_pull_figure",
    "hub.core_pull_person_figure",
    "hub.core_pull_counted",
)
SETTING = [f"example-org/core-{r}" for r in range(1, 8)]
JOBS = {"next_steps": (nextstore.JOB.name, nextstore.run_job), "history": ("pulls.open_history", history.run_job)}


def a_pass(desk: Desk, job: str) -> int:
    """One pass of the job, its statements under its own name as in the hub."""
    name, run = JOBS[job]
    return timing.owned("job", name, run)(desk.hub.app.state.hub)


def seeded(desk: Desk, owner: psycopg.Connection[Any], database: HubDatabase) -> None:
    """The volume of the module docstring and the setting of 7 core repositories."""
    now, slots = desk.hub.clock(), 30 * 86_400 // history.SLOT_SECONDS
    params = {
        "org": desk.scene.org,
        "wg": desk.scene.wg,
        "writer": str(desk.scene.writer.id),
        "task": "abcdef01-0000-7000-8000-000000000001",
        "now": now,
        "slots": slots,
        "first": history.slot_of(now) - slots * history.SLOT,
    }
    for statement in SEED.split(";"):
        owner.execute(statement, params)
    saved = desk.scene.admin.browser.put(f"/v1/orgs/{desk.scene.org}/pull-overview", json={"repos": SETTING})
    assert saved.status_code == 200, saved.text
    quiet(database, *SEEDED)


def read(desk: Desk, route: str, times: dict[str, list[float]], **query: str) -> list[Any]:
    """Every page of one read, each request's time in ms under the name of the route; the answers."""
    pages: list[Any] = []
    after: str | None = None
    while True:
        asked = {**query, **({} if after is None else {"after": after})}
        started = time.perf_counter()
        response = desk.scene.reader.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/{route}", params=asked)
        times.setdefault(route, []).append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200, response.text
        pages.append(response.json())
        after = pages[-1].get("next")
        if after is None:
            return pages
        after = str(after)


def questions(desk: Desk) -> list[tuple[str, dict[str, str]]]:
    """Every read the test measures (module docstring)."""
    form = {"form": every.FORM}
    person = {"person": str(desk.scene.writer.id)}
    scope = {"wg": str(desk.scene.wg), **person, "form": every.FORM_WG}
    found: list[tuple[str, dict[str, str]]] = [("open-all", {"kind": "all", "sort": s, **form}) for s in every.SORTS]
    found += [("open-all", {"limit": "10", **form}), ("open-all", {"person": "none", **form}), ("open-all", scope)]
    found += [("open-all", {"state": state, **form}) for state in shown.STATES]
    found += [("open-all", {"repo": f"example-org/other-{COVERED // 2}", **form})]
    found += [("open-counts", {}), ("open-counts", {"limit": "10"}), ("open-counts", scope)]
    # one bar over every workgroup the caller reads (`agent_hub.pulls.persons`)
    for bar in (person, {"person": persons.NOBODY}, {"person": persons.HIDDEN}):
        found += [("open-all", {"kind": "all", **bar, **form}), ("open-counts", {"age": "24h", **bar, **form})]
        found += [("open-list", {"repo": "example-org/core-1", **bar, **form})]
    found += [("open-list", {"repo": repo}) for repo in ("example-org/core-1", "example-org/other-1")]
    found += [("open-history", {"days": "30"}), ("open-history", {"days": "30", **scope}), ("states", {})]
    return found


UNREADABLE, PENDING, ENDED_MORE, WHOLE_ROUNDS = 600, 1100, 225, 20
"""More repositories outside the figures than the answers name (500 and 1,000), further ended pull requests per covered
repository (30,000 in all with the seed's), and how often each actor asks."""
OUTSIDE = f"""
INSERT INTO hub.covered_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head, head_sha,
  created_at, updated_at, changed_at, ci, merge_ready, release, read_at, closed_at)
SELECT {V7}, %(org)s, r.id, 100000 + n, 'Ended ' || n, 'author-1', false, ARRAY['label'], 'closed', 'develop',
  'ended-' || n, repeat('c', 40), %(now)s, %(now)s, %(now)s, 'none', false, false, %(now)s, %(now)s
FROM hub.covered_repo r CROSS JOIN generate_series(1, {ENDED_MORE}) n WHERE r.org_id = %(org)s;
INSERT INTO hub.covered_repo (id, org_id, full_name, github_id, private, archived, default_branch, state, read_at,
  reconciled_at, interval_seconds, due_at, first_seen_at)
SELECT {V7}, %(org)s, 'example-org/away-' || r, 9000 + r, false, r %% 2 = 0, 'develop',
  CASE WHEN r %% 2 = 0 THEN 'archived' ELSE 'not_installed' END, NULL, NULL, 1800, %(now)s, %(now)s
FROM generate_series(1, {UNREADABLE}) r;
INSERT INTO hub.covered_repo (id, org_id, full_name, github_id, private, archived, default_branch, state, read_at,
  reconciled_at, interval_seconds, due_at, first_seen_at)
SELECT {V7}, %(org)s, 'example-org/new-' || r, 20000 + r, false, false, 'develop', 'covered', NULL, NULL, 300,
  %(now)s, %(now)s FROM generate_series(1, {PENDING}) r
"""
"""After `SEED`: the ended pull requests of the 120 counted covered repositories, then the repositories the hub cannot
read and those it has not read completely yet, none of which has a pull request."""
WHOLE = ("open-counts", "states")


def whole_requests(desk: Desk, browser: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[float, float, str]]:
    """`WHOLE_ROUNDS` times `open-counts` and every page of `states` as `browser`, each request whole. Per route the
    slowest single request as the hub measured it (`agent_hub.http.timing`, the figure of its line `hub.request`,
    ADR-1191), and its slowest single statement with its text, in ms."""
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    for _ in range(WHOLE_ROUNDS):
        for route in WHOLE:
            after: str | None = None
            while True:
                asked = {} if after is None else {"after": after}
                response = browser.get(f"/v1/orgs/{desk.scene.org}/pulls/{route}", params=asked)
                assert response.status_code == 200, response.text
                after = response.json().get("next")
                if after is None:
                    break
                after = str(after)
    snapshot = figures.snapshot()
    assert snapshot.failures == 0
    found: dict[str, tuple[float, float, str]] = {}
    for route in WHOLE:
        [request] = [one for one in snapshot.routes if one.route.endswith(f"/pulls/{route}")]
        statements = [one for one in snapshot.statements if f"/pulls/{route}" in one.owner]
        slowest = max(statements, key=lambda one: one.largest)
        text = " ".join(slowest.shape.text.split())[:110]
        found[route] = (request.largest * 1000, slowest.largest * 1000, f"{request.count} requests; {text}")
    return found


@pytest.mark.timing
def test_the_counts_and_the_states_as_whole_requests_with_every_list_at_its_bound(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #4615: the figures of ADR-4518 section 7 were those of statements, not of whole calls. Here
    `GET /v1/orgs/{org}/pulls/open-counts` and `GET /v1/orgs/{org}/pulls/states` are measured as whole requests at the
    hub, at 150 counted repositories with 1,000 open and 30,000 ended pull requests and 1,700 more repositories outside
    the figures, so the lists of an admin's answer stand at their bounds of 500 and 1,000 names; once for an admin, who
    gets the stored lists, and once for a member, who gets the numbers alone. The figures are printed; the test judges
    no time (ADR-3753) and asserts what holds on every machine: the answers stand at their bounds."""
    monkeypatch.setitem(limits.PER_MINUTE, "session", 100_000)
    seeded(desk, owner, migrated_db)
    for statement in OUTSIDE.split(";"):
        owner.execute(statement, {"org": desk.scene.org, "now": desk.hub.clock()})
    quiet(migrated_db, "hub.covered_repo", "hub.covered_pull")
    while a_pass(desk, "next_steps"):
        pass
    keep = getattr(shown, "keep_outside", None)  # the row the job `pulls.covered_repos` stores for the requests
    if keep is not None:
        with desk.hub.pool.connection() as connection, connection.transaction():
            keep(connection, UUID(str(desk.scene.org)))
    quiet(migrated_db, *STORED, "hub.covered_cursor")
    actors = {"admin": desk.scene.admin.browser, "member": desk.scene.reader.browser}
    path = f"/v1/orgs/{desk.scene.org}/pulls/"
    for route in WHOLE:
        admin, member = (actors[who].get(path + route).json() for who in ("admin", "member"))
        assert (admin["unreadable_total"], admin["pending_total"]) == (UNREADABLE, PENDING), route
        assert (len(admin["unreadable"]), len(admin["pending"])) == (500, 1000), route
        assert (member["unreadable_total"], member["pending_total"]) == (UNREADABLE, PENDING), route
        assert (member["unreadable"], member["pending"]) == (None, None), route
    counts = actors["member"].get(path + "open-counts").json()
    assert (counts["total"], len(counts["repos"])) == (CORE_OPEN + COVERED_OPEN, CORE + COVERED)
    lines = []
    for who, browser in actors.items():
        for route, (request, slowest, said) in whole_requests(desk, browser, monkeypatch).items():
            took = f"slowest request {request:.1f} ms, slowest statement {slowest:.1f} ms"
            lines.append(f"{who} {route}: {took} ({said})")
    print("\nwhole requests at the hub:\n" + "\n".join(lines))
    job_summary("`routes/test_covered_pulls_timing.py` (whole requests at the hub): " + "; ".join(lines))


RUN = 40
"""Repository deliveries of one pass of the relay in the measurement below, each of another repository."""


@pytest.mark.timing
def test_a_run_of_repository_deliveries_settles_the_figures_once_at_the_end_of_the_relay_s_pass(
    desk: Desk,
    owner: psycopg.Connection[Any],
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    published: publish.MemoryPublisher,
) -> None:
    """Review 1 of #4657: every `repository` delivery that changed a state settled the figures of its organization
    inside the relay's pass, before the next delivery was handed on. Now the pass hands every delivery on first and
    settles each organization once at its end. Measured at 150 counted repositories with 1,000 open pull requests: a
    pass of one delivery, as the delivery's wake-up begins it, and a pass of `RUN` deliveries, each with the time its
    deliveries took to be handed on and the time of the one settlement after them. The figures are printed; the test
    judges no time (ADR-3753) and asserts what holds on every machine: one settlement and one frame per pass, after
    the last delivery, and the figures without the archived repositories."""
    seeded(desk, owner, migrated_db)
    while a_pass(desk, "next_steps"):
        pass
    org, context = UUID(str(desk.scene.org)), desk.hub.app.state.hub
    with desk.hub.pool.connection() as connection, connection.transaction():
        shown.keep_outside(connection, org)
    quiet(migrated_db, *STORED, "hub.covered_cursor")
    seed = CoveredSeed(desk.hub.pool, desk.scene.org, desk.hub.clock())
    hook = uuid4()
    made = {"id": hook, "owner": "example-org", "secret": b"\x01" * 32, "created_by": uuid4(), "kind": "owner"}
    seed.insert("github_hook", {**made, "created_at": seed.now - timedelta(days=9)})
    settled: list[tuple[float, float, int]] = []  # when it began, how long it took in ms, of how many organizations
    settle = nextstore.settle_between

    def timed(given: Any, orgs: Any) -> Any:
        began = time.perf_counter()
        behind = settle(given, orgs)
        settled.append((began, (time.perf_counter() - began) * 1000, len(orgs)))
        return behind

    monkeypatch.setattr(nextstore, "settle_between", timed)
    lines: list[str] = []
    seq = 0
    for size in (1, RUN):
        for _ in range(size):
            seq += 1
            repository_delivery(desk, seed, hook, f"example-org/other-{seq}", "archived", seq=seq)
        settled.clear()
        published.clear()
        began = time.perf_counter()
        assert timing.owned("job", "webhooks.relay", relay.drain)(context) == size
        whole = (time.perf_counter() - began) * 1000
        [(at, took, orgs)] = settled  # once, however many deliveries of the pass changed a state
        assert orgs == 1
        assert [item.data for item in published.items() if item.frame == "pulls"] == [{"org_id": str(org)}]
        handed = (at - began) * 1000
        lines.append(
            f"a pass of {size} deliveries: {whole:.1f} ms in all, {handed:.1f} ms until the last one was handed on"
            f" ({handed / size:.1f} ms each), then {took:.1f} ms for the one settlement"
        )
    counts = desk.scene.admin.browser.get(f"/v1/orgs/{desk.scene.org}/pulls/open-counts").json()
    assert (len(counts["repos"]), counts["unreadable_total"]) == (CORE + COVERED - RUN - 1, RUN + 1)
    assert counts["total"] < CORE_OPEN + COVERED_OPEN
    print("\nthe relay with repository deliveries at the size of the page:\n" + "\n".join(lines))
    job_summary("`routes/test_covered_pulls_timing.py` (repository deliveries in the relay): " + "; ".join(lines))


@pytest.mark.timing
def test_the_page_of_150_repositories_and_1000_open_pull_requests_stays_below_the_maximum(
    desk: Desk, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", 100_000)
    seeded(desk, owner, migrated_db)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    # the first fill: a pass works out at most `COVERED_MAX` of the covered ones
    assert a_pass(desk, "next_steps") == CORE_OPEN + nextstore.COVERED_MAX
    assert a_pass(desk, "next_steps") == COVERED_OPEN - nextstore.COVERED_MAX
    quiet(migrated_db, *STORED)
    assert a_pass(desk, "next_steps") == 0
    desk.hub.clock.advance(shown.AGE_SECONDS + 5)
    assert a_pass(desk, "next_steps") == 0
    assert a_pass(desk, "history") == 1
    times: dict[str, list[float]] = {}
    warm: dict[str, list[float]] = {}
    total = CORE_OPEN + COVERED_OPEN
    counts = read(desk, "open-counts", warm)[0]
    assert (len(counts["repos"]), counts["total"], counts["uncounted"]) == (CORE + COVERED, total, 0)
    pages = read(desk, "open-all", warm, kind="all", form=every.FORM)
    assert {page["total"] for page in pages} == {total} == {sum(len(page["pulls"]) for page in pages)}
    stored = read(desk, "states", warm)
    assert (sum(len(page["pulls"]) for page in stored), len(stored)) == (total, total // 100)
    drawn = read(desk, "open-history", warm, days="30")[0]
    assert (drawn["points"][-1]["open"], drawn["coverage"][-1]["repos"]) == (total, CORE + COVERED)
    for _ in range(ROUNDS):
        for route, query in questions(desk):
            read(desk, route, times, **query)
    snapshot = figures.snapshot()
    maxima = {route: round(max(taken), 1) for route, taken in times.items()}
    print(f"per request at the client, the maximum in ms: {maxima} of {sum(map(len, times.values()))} requests")
    slowest: dict[str, tuple[float, str]] = {}
    for one in snapshot.statements:
        took = one.largest * 1000
        if took > slowest.get(one.owner, (0.0, ""))[0]:
            slowest[one.owner] = (took, one.shape.text[:110])
    for name, (took, text) in sorted(slowest.items()):
        if "/pulls/" in name or name.startswith("job "):
            print(f"  {name}: the longest statement {took:.1f} ms ({text!r})")
    job_summary(f"`routes/test_covered_pulls_timing.py`: per request the maximum in ms {maxima}")
    assert snapshot.failures == 0
    assert max(maxima.values()) <= BOUND_MS, maxima
    assert max(took for took, _text in slowest.values()) <= BOUND_MS, slowest
    assert timedelta(seconds=nextstore.INTERVAL_SECONDS) * (COVERED_OPEN / nextstore.COVERED_MAX) < timedelta(
        seconds=shown.AGE_SECONDS
    )
