"""Each statement of the jobs `contexts.link_states` and `contexts.link_states_fill` (`agent_hub.contexts.linkstates`)
at the volume of the largest organization (`test_pr_links_timing.seed`: 6,000 links of one workgroup, 400 of them open):
the first fill after the deployment, which works out every link, a pass that finds nothing to change, and one in which
every open pull request crosses an age bound. The slowest statement is the row `WORK contexts.link_states`
(`measured-work.csv`). Beside a fill, members link, assign and unlink pull requests: the slowest of these transactions,
with its wait for the job's locks, is the row `WORK contexts.link_writes_beside_fill`. And
`POST /v1/device/pr-outcomes` with as many reported ends as a request may hold, each of a link with a stored row: the
slowest request at the hub is the row `WORK pr_outcomes.page_at_volume`, the slowest statement or wait the row
`WORK pr_outcomes.statement_at_volume`. And one pull request of `GROUP` links, all marked same: the job works it out
with the statements of a pull request of two links, however many links it has, and the slowest of them is the row
`WORK contexts.link_states_one_group`."""

from __future__ import annotations

import contextlib
import threading
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.automerge import store as automerge
from agent_hub.contexts import linkstates, store
from agent_hub.contexts.linkstates import LinkStates
from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.tasks import completion
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints, merge_account
from tests.platform.hub.contexts.test_pr_links_timing import LINKS, OPEN_EVERY, SEEDED, TASKS, seed
from tests.platform.hub.contexts.test_pr_outcomes import item, report
from tests.platform.hub.contexts.test_pr_stale_people import BODY, tag
from tests.platform.hub.measured import measured
from tests.platform.hub.quiet import quiet

CONFIG = SimpleNamespace(device_online_seconds=90)


class Timed:
    """A connection of the job, each statement timed."""

    def __init__(self, connection: Any, taken: list[float]) -> None:
        self._connection, self._taken = connection, taken

    def __getattr__(self, name: str) -> Any:
        return getattr(self._connection, name)

    def execute(self, *values: Any, **named: Any) -> Any:
        began = time.perf_counter()
        answer = self._connection.execute(*values, **named)
        self._taken.append(time.perf_counter() - began)
        return answer


class Pool:
    """The hub's pool, whose connections are `Timed`."""

    def __init__(self, pool: Any) -> None:
        self._pool, self.taken = pool, list[float]()

    @contextlib.contextmanager
    def connection(self) -> Iterator[Any]:
        with self._pool.connection() as connection:
            yield Timed(connection, self.taken)


@pytest.fixture
def large(checkpoints: Checkpoints, owner: psycopg.Connection[Any]) -> int:
    """`seed` as marked fixture setup, then its links as the migration leaves them: without a row and without a figure;
    the number of open links."""
    tasks = [checkpoints.outbox.session()[0] for _ in range(TASKS)]  # requests: never inside the marker
    with statement_budget.fixture_setup("large"):
        opened = seed(checkpoints, tasks)
        owner.execute("DELETE FROM hub.pr_link_state")
        owner.execute("DELETE FROM hub.pr_link_figure")
    return opened


def stored(checkpoints: Checkpoints, age: int) -> list[tuple[Any, ...]]:
    query = "SELECT max(links) FROM hub.pr_link_figure WHERE figure = 'open' AND age_hours = %s"
    return checkpoints.outbox.desk.rows(query, age)


def test_the_statements_of_a_pass_over_a_large_workgroup(checkpoints: Checkpoints, large: int) -> None:
    opened, hub = large, checkpoints.outbox.hub
    now = datetime.now(UTC)  # the seed's links are made at the database's time

    def run(job: Any, what: str, hours: int = 0) -> int:
        pool, began = Pool(hub.pool), time.perf_counter()
        changed = job(SimpleNamespace(pool=pool, clock=lambda: now + timedelta(hours=hours), config=CONFIG))
        print(f"{what}: {time.perf_counter() - began:.1f} s for {changed} links")
        measured("contexts.link_states", max(pool.taken), f"{what}: the slowest of {len(pool.taken)} statements")
        return int(changed)

    assert run(linkstates.fill, "the first fill") == LINKS
    assert stored(checkpoints, 0) == [(LINKS // OPEN_EVERY,)] == [(opened,)]
    a_pass = LinkStates()
    assert run(a_pass, "nothing changed") == 0
    named = "SELECT epoch, tag FROM hub.pr_link WHERE wg_id = %s ORDER BY tag LIMIT %s"
    some = checkpoints.outbox.desk.rows(named, checkpoints.scene.wg, linkstates.BATCH)
    linkstates.SETTINGS.leave(UUID(checkpoints.scene.wg), [(row[0], row[1]) for row in some])
    assert run(a_pass, "the links of the pull requests of a batch of settings") == 0
    assert run(a_pass, "every open pull request crosses a bound", 200) >= opened
    assert stored(checkpoints, 168) == [(opened,)]


def test_the_switch_of_a_large_workgroup(checkpoints: Checkpoints, large: int) -> None:
    """The workgroup's auto-merge switched off and on with every open link stored in the same transaction."""
    hub, scene, now = checkpoints.outbox.hub, checkpoints.scene, datetime.now(UTC)
    linkstates.fill(SimpleNamespace(pool=hub.pool, clock=lambda: now, config=CONFIG))
    merge_account(checkpoints)
    wg, admin = UUID(scene.wg), UUID(scene.admin.id)
    [(account,)] = checkpoints.outbox.desk.rows("SELECT identity_id FROM hub.auto_merge_release WHERE wg_id = %s", wg)
    taken: list[float] = []
    for turn in range(20):
        began = time.perf_counter()
        with transaction(hub.pool) as connection:
            automerge.set_release(connection, admin, wg, enabled=bool(turn % 2), identity_id=account, now=now)
        taken.append((time.perf_counter() - began) * 1000)
    taken.sort()
    print(f"switch of {large} open links: median {taken[10]:.1f} ms, slowest {taken[-1]:.1f} ms")
    assert stored(checkpoints, 0) == [(large,)]


REPORTING = 10
"""The sessions, each of a task of its own, that report the open links."""


def test_full_reports_of_ends_in_a_large_workgroup(
    checkpoints: Checkpoints, large: int, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Reports of `MAX_ITEMS` ends each until every open link has ended, merged with a missing review and closed by
    turns; every link has its stored row, every report ends pull requests of all the sessions. Then reports of as many
    links whose groups say different pull requests, which the report works out by all rules, a batch before its
    answer."""
    hub, desk, now = checkpoints.outbox.hub, checkpoints.outbox.desk, datetime.now(UTC)
    sessions = [checkpoints.outbox.session() for _ in range(REPORTING)]
    query = "SELECT tag FROM hub.pr_link WHERE outcome IS NULL AND linked_by IS NULL ORDER BY tag"
    links = [str(row[0]) for row in desk.rows(query)]
    owners = [sessions[place % REPORTING] for place in range(len(links))]
    desk.execute(
        "UPDATE hub.pr_link l SET task_id = n.task, session_id = n.session"
        " FROM unnest(%s::text[], %s::uuid[], %s::uuid[]) n(tag, task, session) WHERE l.tag = n.tag",
        *(links, [task for task, _session in owners], [session for _task, session in owners]),
    )
    linkstates.fill(SimpleNamespace(pool=hub.pool, clock=lambda: now, config=CONFIG))
    assert (len(links), stored(checkpoints, 0)) == (large, [(large,)])
    quiet(migrated_db, *SEEDED)
    timer, figures = Timer(hub.app.middleware_stack), timing.Timings()
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    monkeypatch.setattr(timing, "TIMINGS", figures)
    storing: list[float] = []
    store_report = linkstates.store_report

    def timed(*values: Any, **named: Any) -> None:
        began = time.perf_counter()
        store_report(*values, **named)
        storing.append((time.perf_counter() - began) * 1000)

    monkeypatch.setattr(linkstates, "store_report", timed)
    reviews = {"review1": "ok", "review2": "missing"}
    for first in range(0, len(links), completion.MAX_ITEMS):
        items = [
            item(owners[place][1], "closed", tag=links[place])
            if place % 2
            else {**item(owners[place][1], "merged", tag=links[place]), "reviews": reviews}
            for place in range(first, first + completion.MAX_ITEMS)
        ]
        status, answer = report(checkpoints, *items)
        assert (status, [each["found"] for each in answer["items"]]) == (200, [True] * completion.MAX_ITEMS)
        assert stored(checkpoints, 0) == [(large - first - completion.MAX_ITEMS,)]
    owed = "SELECT links FROM hub.pr_link_figure WHERE figure = 'obligation' AND age_hours = 0 AND links > 0"
    assert max(desk.rows(owed)) == (large // 2,)

    # the closed links again, two and two marked as one although each says a pull request of its own, all closed by
    # their watch and read as open since: each report names one link of `MAX_ITEMS` such pull requests
    closed, clock = links[1::2], hub.clock()
    roots = [closed[place - place % 2] for place in range(len(closed))]
    desk.execute(
        "UPDATE hub.pr_link l SET outcome = NULL, outcome_at = NULL, outcome_seen_at = NULL,"
        " same_epoch = CASE WHEN n.root <> n.tag THEN 1 END, same_tag = nullif(n.root, n.tag)"
        " FROM unnest(%s::text[], %s::text[]) n(tag, root) WHERE l.tag = n.tag",
        *(closed, roots),
    )
    desk.execute(
        "UPDATE hub.pr_link_watch SET state = 'closed', conflict_key = NULL, conflict_since = NULL, conflict_at = NULL,"
        " checked_at = %s WHERE tag = ANY(%s)",
        *(clock - timedelta(hours=1), closed),
    )
    read = "UPDATE hub.pr_link_pull SET state = 'open', read_at = %s WHERE tag = ANY(%s)"
    desk.execute(read, clock - timedelta(minutes=1), closed)
    with hub.pool.connection() as connection:
        linkstates.refresh(connection, UUID(checkpoints.scene.wg), [(1, link) for link in closed], clock, 90)
    pulls = len(closed) // 2
    assert stored(checkpoints, 0) == [(pulls,)]
    quiet(migrated_db, *SEEDED)
    session_of = dict(zip(links, (session for _task, session in owners), strict=True))
    split = [link for link in closed if link not in roots]
    for turn, first in enumerate(range(0, pulls, completion.MAX_ITEMS), start=1):
        named = split[first : first + completion.MAX_ITEMS]
        assert report(checkpoints, *(item(session_of[link], "closed", tag=link) for link in named))[0] == 200
        assert stored(checkpoints, 0) == [(pulls - turn * (linkstates.BATCH // 2),)]  # the others in the woken pass
    assert len(timer.seen) == len(storing) == (large + pulls) // completion.MAX_ITEMS
    kept = [each for each in figures.snapshot().statements if each.owner == "POST /v1/device/pr-outcomes"]
    longest = max(kept, key=lambda each: each.largest)
    what = f"the slowest of {len(timer.seen)} reports of {completion.MAX_ITEMS} ends, {LINKS} links"
    measured("pr_outcomes.page_at_volume", max(timer.seen), what)
    measured("pr_outcomes.statement_at_volume", longest.largest, f"of {len(kept)} shapes: {longest.shape.text[:60]!r}")
    print(f"storing the ends: median {sorted(storing)[len(storing) // 2]:.1f} ms, slowest {max(storing):.1f} ms")


GROUP = 200
"""The links of the one large pull request."""
ONE_GROUP = "contexts.link_states_one_group"
"""The row `WORK contexts.link_states_one_group` of the response times (`measured-work.csv` names the test)."""
STATEMENTS = 19
"""The statements of `linkstates.refresh` for one pull request asked by one of its links, at most: those that plan the
batch, the snapshot with its facts and what its rows show, and the write with the figures."""


class Named(Timed):
    """A connection of the job, each statement timed and kept with its text."""

    def __init__(self, connection: Any) -> None:
        self.seconds, self.texts = list[float](), list[str]()
        super().__init__(connection, self.seconds)

    def execute(self, *values: Any, **named: Any) -> Any:
        self.texts.append(values[0] if values and isinstance(values[0], str) else "")
        return super().execute(*values, **named)


def test_one_pull_request_of_200_links_takes_the_statements_of_one_of_two(checkpoints: Checkpoints, large: int) -> None:
    """Two links marked as one pull request and `GROUP` links marked as another, each worked out by
    `linkstates.refresh` as a pass of the job does it: asked by one link when its rows change and when nothing changes,
    then asked by every link. The large pull request runs exactly the statements of the small one, so none of them runs
    once per link; asked by every link, only the look for the links of the pull requests runs again, once per
    `PASS_BATCH` links asked. The slowest statement for the large one is measured."""
    hub, desk, scene = checkpoints.outbox.hub, checkpoints.outbox.desk, checkpoints.scene
    wg, now = UUID(scene.wg), datetime.now(UTC)  # the seed's links are made at the database's time
    linkstates.fill(SimpleNamespace(pool=hub.pool, clock=lambda: now, config=CONFIG))
    assert stored(checkpoints, 0) == [(large,)]
    going = "SELECT tag FROM hub.pr_link WHERE wg_id = %s AND outcome IS NULL AND linked_by IS NULL ORDER BY tag"
    going += " LIMIT %s"
    links = [str(row[0]) for row in desk.rows(going, scene.wg, GROUP + 2)]
    assert len(links) == GROUP + 2
    pair, group = links[:2], links[2:]
    for members in (pair, group):  # the first link is the root of its pull request
        marked = "UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE wg_id = %s AND tag = ANY(%s)"
        desk.execute(marked, members[0], scene.wg, members[1:])

    def worked_out(asked: Sequence[str], what: str) -> tuple[int, list[str]]:
        """The rows `refresh` changed for the links `asked`, and its statements."""
        with hub.pool.connection() as connection:
            job: Any = Named(connection)
            keys = [(1, link) for link in asked]
            changed, _ends = linkstates.refresh(job, wg, keys, now, CONFIG.device_online_seconds)
        texts: list[str] = job.texts
        print(f"{what}: {len(texts)} statements, {sum(job.seconds) * 1000:.1f} ms, {changed} rows changed")
        slow = sorted(zip(job.seconds, texts, strict=True), reverse=True)[:3]
        print("  the slowest:", [(round(seconds * 1000, 1), text[:70]) for seconds, text in slow])
        if asked[0] == group[0]:
            seconds, text = slow[0]
            measured(ONE_GROUP, seconds, f"{what}: the slowest of {len(texts)} statements, {text[:60]!r}")
        return int(changed), texts

    # asked by one link: the rows change, the pull request counts once from now on
    few, small = worked_out(pair[:1], "a pull request of 2 links, asked by one")
    many, big = worked_out(group[:1], f"a pull request of {GROUP} links, asked by one")
    assert (few > 0, many > 0) == (True, True)
    assert big == small
    assert len(big) <= STATEMENTS
    assert stored(checkpoints, 0) == [(large - GROUP,)]  # 202 links, two pull requests
    rows = "SELECT count(*) FROM hub.pr_link_state WHERE wg_id = %s AND tag = ANY(%s)"
    assert desk.rows(rows, scene.wg, group) == [(GROUP,)]

    # asked by one link again: nothing changes
    few, small = worked_out(pair[:1], "a pull request of 2 links again")
    many, big = worked_out(group[:1], f"a pull request of {GROUP} links again")
    assert (few, many) == (0, 0)
    assert big == small
    assert len(big) <= STATEMENTS

    # asked by every link: the plan looks for the links of the pull requests once per `PASS_BATCH` links asked
    _few, each = worked_out(pair, "a pull request of 2 links, asked by both")
    _many, every = worked_out(group, f"a pull request of {GROUP} links, asked by every one")
    assert each == small
    more = -(-GROUP // linkstates.PASS_BATCH) - 1
    assert Counter(every) - Counter(big) == {linkstates._GROUPS: more}
    assert Counter(big) - Counter(every) == {}
    assert stored(checkpoints, 0) == [(large - GROUP,)]


def test_members_write_beside_the_fill(checkpoints: Checkpoints, large: int) -> None:
    """While the fill of 6,000 links runs, a member links a pull request, assigns its person and removes it again, one
    after the other: every write succeeds, the slowest is measured, and the figures are right at the end."""
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    wg, user, now = UUID(scene.wg), UUID(scene.writer.id), datetime.now(UTC)
    task = checkpoints.outbox.session()[0]
    failed: list[BaseException] = []

    def fill() -> None:
        try:
            linkstates.fill(SimpleNamespace(pool=hub.pool, clock=lambda: now, config=CONFIG))
        except BaseException as error:  # told by the test's own thread
            failed.append(error)

    taken: dict[str, list[float]] = {"link": [], "assign": [], "unlink": []}
    thread = threading.Thread(target=fill)
    thread.start()
    number = LINKS * 10
    while thread.is_alive():
        number += 1
        mine = tag(number)
        began = time.perf_counter()
        with transaction(hub.pool) as connection:
            store.link_by_user(connection, user, wg, epoch=1, tag=mine, sealed=BODY, task_id=task, now=now)
        linked = time.perf_counter()
        with transaction(hub.pool) as connection:
            store.set_assignee(connection, user, wg, epoch=1, tag=mine, assignee=user, now=now)
        assigned = time.perf_counter()
        with transaction(hub.pool) as connection:
            store.unlink(connection, user, wg, epoch=1, tag=mine, now=now)
        taken["link"].append(linked - began)
        taken["assign"].append(assigned - linked)
        taken["unlink"].append(time.perf_counter() - assigned)
        time.sleep(0.02)
    thread.join()
    assert failed == []
    for what, durations in taken.items():
        durations.sort()
        median, slowest = durations[len(durations) // 2] * 1000, durations[-1] * 1000
        print(f"{what} beside the fill: {len(durations)} writes, median {median:.1f} ms, slowest {slowest:.1f} ms")
    assert stored(checkpoints, 0) == [(large,)]
    slow = max(taken, key=lambda what: taken[what][-1])
    writes = sum(len(durations) for durations in taken.values())
    measured("contexts.link_writes_beside_fill", taken[slow][-1], f"{slow}, the slowest of {writes} writes")
