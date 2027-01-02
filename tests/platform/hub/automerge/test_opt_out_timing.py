"""U-HUB-automerge (timing, ADR-695 section 1 amendment of 2026-12-22, ADR-1191; Review 2 of #2085): the statements
that hold an `off` for the pull request stay within the maximum at a volume like production's, with involvement rows -
the volume that made the first form of `store.PULL_OFF` cost the square of a pull request's involvement rows.

The workgroup of `test_pr_links_timing.py` (6,000 links, 400 open, 40 tasks), each link with `INVOLVEMENTS` involvement
rows and their task links of one core pull request, 30 links per pull request with two of them open (sessions of one
task), every `UNMAPPED_EVERY`-th link without task links (the worst case of a link's probe), a tenth of the links set
`off` and a tenth `on`, `ENDED_OFF` ended links of other workgroups set `off` on the same pull requests (Review 2
of #2085 at 2791950c: the cases its first form grew with), and `HELD_UNMAPPED` open links of other workgroups set `off`
without task links (Review 2 of #2085 at 982bf3ce: the case the set of every held pull request grew with). The links
of other workgroups lie in `OTHER_WORKGROUPS` workgroups and `MARKED` open links are marked with the other open link of
their pull request, as in production: the planner's estimate of a workgroup's links rests on both.

Measured, each call asserted below the maximum (ADR-1191 section 1): the facts of a batch of open links
(`contexts.linkstates._facts_sql`, a statement of the job `contexts.link_states`; the open list reads the rows it
stores) and what the rows show of their auto-merge (`store.views`), the links of a report of 50 links (`store.links`,
`_LINKS` with `PULL_OFF`), the executor's check before its write and the opt-out of `github.merge`
(`merging.requests.PULL_OFF`, `OPT_OUT`), the take-back of a person's `inherit` (`store._TAKE_BACK` and
`store._TAKE_BACK_NAMED`, each rolled back after each call), and a new involvement row with its task link of a link with
a setting row, whose trigger `core_pull_task_link_pull` keeps the row's pull request (rolled back after each call).
Every link with a task link has the name of its pull request as well (#5367). Every hub statement of the test is held to
the maximum by `tests/platform/hub/statement_budget.py` as well. The maximum, 99th percentile and median of each are
printed only as an aid for reports."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.attention import jobs, pulls
from agent_hub.automerge import store, unlinked
from agent_hub.contexts import linkstates
from agent_hub.contexts.store import NO_JIT
from agent_hub.coordinator import finish
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import requests
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_links_timing import LINKS, OPEN_EVERY, TASKS
from tests.platform.hub.quiet import quiet

INVOLVEMENTS = 120
"""Involvement rows per link: a session writes one per succeeded operation on the pull request (reads included)."""
UNMAPPED_EVERY = 3
"""Every third link has no task link of a core pull request (a repository the hub does not keep as core): its rows are
the worst case of the link's probe (Review 2 of #2085 at 2791950c)."""
ENDED_OFF = 20_000
"""Ended links set `off` beside the workgroup's own, each with its task link: `off_at` leaves out the `merged` ones at
the link's primary key and holds the `closed` ones (every `CLOSED_EVERY`-th, a `closed` may be stale)."""
CLOSED_EVERY = 10
HELD_UNMAPPED = 5_000
"""Open links of other workgroups set `off`, each with `NEWEST_ROWS` involvement rows and no task link (a repository the
hub does not keep as core): the set of every pull request held `off` walked all their rows; the probe of a pull request
never meets them (Review 2 of #2085 at 982bf3ce)."""
OTHER_WORKGROUPS = 5
"""The workgroups that hold the links of `ENDED_OFF` and `HELD_UNMAPPED`: a few with many links each."""
MARKED = 100
"""Open links marked with the older open link of their pull request (`same_epoch`, `same_tag`; PR-LINK-SAME)."""
HELD_MARKED = 100
"""Links of `HELD_UNMAPPED` marked same with another one of them, which is named as a pull request of the listed
repository: their `off` holds that one by the mark alone (`merging.requests.MARKED_PULLS`)."""
CALLS, WARM = 200, 20
V7 = "overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid"
SEEDED = (
    "hub.pr_link",
    "hub.pr_link_pull",
    "hub.pr_link_watch",
    "hub.pr_link_auto_merge",
    "hub.pr_involvement",
    "hub.core_pull_task",
    "hub.core_repo",
)
REPO = "invented-org/timed-core"


TAG = "left(md5({i}::text) || md5(({i} + 7)::text), 42) || 'A'"
"""The tag of seeded link `{i}`."""


def seed(checkpoints: Checkpoints, owner: psycopg.Connection[Any]) -> int:
    """The links, their involvement rows and task links, their watch rows and settings (module docstring), written by
    the database's owner as the other timing tests seed (no hub statement); the number of open links."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    tasks = [checkpoints.outbox.session()[0] for _ in range(TASKS)]
    wg, org, repo = str(scene.wg), str(desk.org), str(uuid7())
    others = [str(uuid7()) for _ in range(OTHER_WORKGROUPS)]
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
        " VALUES (%s, %s, %s, now(), 'ok', 60)",
        (repo, org, REPO),
    )
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at,"
        f" outcome_seen_at) SELECT %s, 1, {TAG.format(i='i')}, (%s::uuid[])[1 + (i / 2) %% %s], {V7},"
        " now() - make_interval(secs => i), CASE WHEN i %% %s = 0 THEN NULL WHEN i %% 2 = 0 THEN 'merged'"
        " ELSE 'closed' END, CASE WHEN i %% %s = 0 THEN NULL ELSE now() END,"
        " CASE WHEN i %% %s = 0 THEN NULL ELSE now() END FROM generate_series(1, %s) i",
        (wg, tasks, TASKS, OPEN_EVERY, OPEN_EVERY, OPEN_EVERY, LINKS),
    )
    # the two open links of a pull request are `2 * OPEN_EVERY * k` and the older one `OPEN_EVERY` after it
    first = f"{2 * OPEN_EVERY} * k"
    owner.execute(
        f"UPDATE hub.pr_link l SET same_epoch = 1, same_tag = m.root FROM (SELECT {TAG.format(i=f'({first})')} AS tag,"
        f" {TAG.format(i=f'({first} + {OPEN_EVERY})')} AS root FROM generate_series(1, %s) k) m"
        " WHERE l.wg_id = %s AND l.epoch = 1 AND l.tag = m.tag",
        (MARKED, wg),
    )
    owner.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
        " SELECT wg_id, epoch, tag, COALESCE(outcome, 'clean'), now(), now() FROM hub.pr_link WHERE wg_id = %s",
        (wg,),
    )
    # every watch row names the pull request of its link, as the devices report it, also of the links without task links
    # (`UNMAPPED_EVERY`): those are known by their watch row alone (`merging.requests.settings_of`)
    owner.execute(
        f"UPDATE hub.pr_link_watch w SET repo_id = %s, number = 1 + s.i / {2 * OPEN_EVERY} FROM generate_series(1, %s)"
        f" s(i) WHERE w.wg_id = %s AND w.epoch = 1 AND w.tag = {TAG.format(i='s.i')}",
        (repo, LINKS, wg),
    )
    # every link with its involvement rows, the rows a device writes for each succeeded operation
    owner.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        f" SELECT {V7}, l.wg_id, l.epoch, l.tag, l.task_id, l.session_id, 'pushed', repeat('A', 379),"
        " now() - make_interval(secs => j), now() FROM hub.pr_link l CROSS JOIN generate_series(1, %s) j"
        " WHERE l.wg_id = %s",
        (INVOLVEMENTS, wg),
    )
    # their task links: the links `i` of one `2 * OPEN_EVERY` name the same pull request (`1 + i / 30`), so two open
    # links share each pull request, as sessions of one task; every `UNMAPPED_EVERY`-th link has none. No setting row
    # exists yet, so the trigger `core_pull_task_link_pull` would change nothing here: the bulk insert skips it (each
    # setting row below takes its pull request from its insert trigger, as the hub's writes do)
    owner.execute("ALTER TABLE hub.core_pull_task DISABLE TRIGGER core_pull_task_link_pull")
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        f" at) SELECT v.id, %s, %s, 1 + s.i / {2 * OPEN_EVERY}, v.task_id, v.session_id, {V7}, 'pushed', 'operation',"
        " v.at"
        f" FROM generate_series(1, %s) s(i) JOIN hub.pr_involvement v ON v.wg_id = %s AND v.epoch = 1"
        f" AND v.tag = {TAG.format(i='s.i')} WHERE s.i %% %s <> 1",
        (org, repo, LINKS, wg, UNMAPPED_EVERY),
    )
    # the ended links set `off` of other workgroups, one involvement and task link each
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at,"
        f" outcome_seen_at) SELECT (%s::uuid[])[1 + i %% %s], 1, {TAG.format(i='(i + 1000000)')},"
        f" (%s::uuid[])[1 + i %% %s], {V7}, now(), CASE WHEN i %% %s = 0 THEN 'closed' ELSE 'merged' END, now(), now()"
        " FROM generate_series(1, %s) i",
        (others, OTHER_WORKGROUPS, tasks, TASKS, CLOSED_EVERY, ENDED_OFF),
    )
    owner.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        f" SELECT {V7}, wg_id, epoch, tag, task_id, session_id, 'pushed', repeat('A', 379), now(), now()"
        " FROM hub.pr_link WHERE outcome IS NOT NULL AND wg_id <> %s",
        (wg,),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        f" at) SELECT v.id, %s, %s, 1 + (ascii(v.tag) %% 2000), v.task_id, v.session_id, {V7}, 'pushed', 'operation',"
        " v.at FROM hub.pr_involvement v WHERE v.wg_id <> %s",
        (org, repo, wg),
    )
    owner.execute("ALTER TABLE hub.core_pull_task ENABLE TRIGGER core_pull_task_link_pull")
    owner.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " SELECT wg_id, epoch, tag, 'off', '{}', %s, now() FROM hub.pr_link WHERE outcome IS NOT NULL AND wg_id <> %s",
        (scene.writer.id, wg),
    )
    # every link with a task link also has the name its device gave it, so the search by the name (`requests.off_at`)
    # meets them all: those of other workgroups are some hundred `off` of one pull request, most of them `merged`
    owner.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        " SELECT n.wg_id, n.epoch, n.tag, %s, %s, n.number, 'device', now() FROM (SELECT DISTINCT v.wg_id, v.epoch,"
        " v.tag, ct.number FROM hub.core_pull_task ct JOIN hub.pr_involvement v ON v.id = ct.id) n",
        (org, REPO),
    )
    # the open links of other workgroups held `off` without task links (`HELD_UNMAPPED`)
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        f" SELECT (%s::uuid[])[1 + i %% %s], 1, {TAG.format(i='(i + 2000000)')}, (%s::uuid[])[1 + i %% %s], {V7}, now()"
        " FROM generate_series(1, %s) i",
        (others, OTHER_WORKGROUPS, tasks, TASKS, HELD_UNMAPPED),
    )
    # the first `HELD_MARKED` of them are marked with the link `HELD_MARKED` after them, of the same workgroup
    child, root = (TAG.format(i=f"(i + {2_000_000 + more})") for more in (0, HELD_MARKED))
    owner.execute(
        f"UPDATE hub.pr_link l SET same_epoch = 1, same_tag = m.root FROM (SELECT {child} AS tag, {root} AS root"
        " FROM generate_series(1, %s) i) m WHERE l.epoch = 1 AND l.tag = m.tag",
        (HELD_MARKED,),
    )
    owner.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        f" SELECT (%s::uuid[])[1 + i %% %s], 1, {root}, %s, %s, i, 'device', now() FROM generate_series(1, %s) i",
        (others, OTHER_WORKGROUPS, org, REPO, HELD_MARKED),
    )
    owner.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        f" SELECT {V7}, l.wg_id, l.epoch, l.tag, l.task_id, l.session_id, 'pushed', repeat('A', 379),"
        " now() - make_interval(secs => j), now() FROM hub.pr_link l CROSS JOIN generate_series(1, %s) j"
        " WHERE l.wg_id <> %s AND l.outcome IS NULL",
        (requests.NEWEST_ROWS, wg),
    )
    owner.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " SELECT wg_id, epoch, tag, 'off', '{}', %s, now() FROM hub.pr_link WHERE outcome IS NULL AND wg_id <> %s",
        (scene.writer.id, wg),
    )
    owner.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " SELECT wg_id, epoch, tag, CASE WHEN ascii(substr(tag, 2, 1)) %% 2 = 0 THEN 'off' ELSE 'on' END, '{}', %s,"
        " now() FROM hub.pr_link WHERE wg_id = %s AND ascii(substr(tag, 3, 1)) %% 5 = 0",
        (scene.writer.id, wg),
    )
    return LINKS // OPEN_EVERY


MANY_LINKS = 500_000
"""Ended links of one task without a name, a watch row or an involvement row."""


@pytest.mark.timing
def test_the_links_of_a_settings_pull_request_are_found_beside_many_links_of_its_task(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """Review 2 of #5255: the links known by their watch row alone were looked for among all links of the tasks of the
    pull request (`contexts.linkstates._PEERS`), so the statement grew with the links of a task."""
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    seed(checkpoints, owner)
    rows = desk.rows(
        "SELECT epoch, tag, task_id FROM hub.pr_link WHERE wg_id = %s AND outcome IS NULL ORDER BY tag LIMIT %s",
        scene.wg,
        linkstates.BATCH,
    )
    owner.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, outcome, outcome_at,"
        f" outcome_seen_at) SELECT %s, 1, {TAG.format(i='(i + 3000000)')}, %s, {V7}, now(), 'merged', now(), now()"
        " FROM generate_series(1, %s) i",
        (scene.wg, rows[0][2], MANY_LINKS),
    )
    quiet(migrated_db, *SEEDED)
    names = desk.rows("SELECT org_id, repo, number FROM hub.pr_link_pull ORDER BY number, tag LIMIT %s", len(rows))
    over: dict[str, float] = {}
    for some in (rows[:1], rows):
        keys = {"wg": scene.wg, "epochs": [int(row[0]) for row in some], "tags": [str(row[1]) for row in some]}
        left = {name: [row[at] for row in names] for at, name in enumerate(("orgs", "repos", "numbers"))}
        for name in ("_PEERS", "_PEERS_OFF", "_HELD_PULLS", "_LEFT_PEERS"):
            asked = left if name == "_LEFT_PEERS" else keys
            found: list[int] = []

            def peers(name: str = name, asked: dict[str, Any] = asked, found: list[int] = found) -> None:
                statement = getattr(linkstates, name)
                with desk.hub.pool.connection() as connection, connection.transaction():
                    connection.execute(NO_JIT)
                    found.append(len(connection.execute(statement, asked, prepare=False).fetchall()))

            durations = timed(peers)
            print(f"ms max/p99/median {name} of {len(some)}", [round(each, 1) for each in figures(durations)])
            if name in ("_PEERS", "_LEFT_PEERS"):
                assert min(found) >= len(some)
            if max(durations) >= BOUND_SECONDS:
                over[f"{name} of {len(some)}"] = round(max(durations) * 1000, 1)
    assert over == {}


def timed(call: Any) -> list[float]:
    for _ in range(WARM):
        call()
    durations = []
    for _ in range(CALLS):
        started = time.perf_counter()
        call()
        durations.append(time.perf_counter() - started)
    return durations


@pytest.mark.timing
@pytest.mark.timeout(600)
def test_holding_an_off_for_the_pull_request_stays_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    opened = seed(checkpoints, owner)
    quiet(migrated_db, *SEEDED)
    every_open = [
        (str(wg), int(epoch), str(tag))
        for wg, epoch, tag in desk.rows(
            "SELECT wg_id, epoch, tag FROM hub.pr_link WHERE wg_id = %s AND outcome IS NULL", scene.wg
        )
    ]
    assert len(every_open) == opened
    with desk.hub.pool.connection() as connection:
        held = sum(1 for link in store.links(connection, every_open).values() if link.setting == "off")
    own = desk.rows(
        "SELECT count(*) FROM hub.pr_link l JOIN hub.pr_link_auto_merge s USING (wg_id, epoch, tag)"
        " WHERE l.wg_id = %s AND l.outcome IS NULL AND s.setting = 'off'",
        scene.wg,
    )[0][0]
    assert held > own  # the rule does its work at this volume: links held by another link's `off` show `off`
    keys = [
        (str(wg), int(epoch), str(tag))
        for wg, epoch, tag in desk.rows(
            "SELECT wg_id, epoch, tag FROM hub.pr_link WHERE wg_id = %s AND outcome IS NULL ORDER BY tag LIMIT 50",
            scene.wg,
        )
    ]
    numbers = [int(row[0]) for row in desk.rows("SELECT DISTINCT number FROM hub.core_pull_task LIMIT 20")]
    measured: dict[str, list[float]] = {}
    with desk.hub.pool.connection() as connection:
        batch = every_open[: linkstates.BATCH]
        of_open = {
            "wg": scene.wg,
            "epochs": [epoch for _wg, epoch, _tag in batch],
            "tags": [tag for _wg, _epoch, tag in batch],
        }
        measured["the facts of a batch of open links"] = timed(
            lambda: connection.execute(linkstates._facts_sql(), of_open, prepare=False).fetchall()
        )
        shown = [(epoch, tag) for _wg, epoch, tag in batch]
        measured["the auto-merge of a batch of open links"] = timed(
            lambda: store.views(connection, UUID(str(scene.wg)), shown)
        )
        measured["the links of a report of 50"] = timed(lambda: store.links(connection, keys))
        found = iter(range(10**6))

        def executor_check() -> Any:
            number = numbers[next(found) % len(numbers)]
            params = {"org": desk.org, "repo": REPO, "number": number}
            return connection.execute(f"SELECT {requests.PULL_OFF}", params).fetchone()

        measured["the executor's check"] = timed(executor_check)

        def opt_out() -> Any:
            number = numbers[next(found) % len(numbers)]
            params = {"org": desk.org, "repo": REPO, "number": number, "task": None, "wg": scene.wg, "epoch": 1}
            return connection.execute(requests.OPT_OUT, {**params, "tag": keys[0][2]}).fetchone()

        measured["the opt-out of github.merge"] = timed(opt_out)

        def take_back(statement: Any) -> Any:
            wg, epoch, tag = keys[next(found) % len(keys)]
            with connection.transaction():
                connection.execute(
                    statement,
                    {"setting": "inherit", "user": scene.writer.id, "now": datetime.now(UTC), "wg": wg,
                     "epoch": epoch, "tag": tag},
                ).fetchall()  # fmt: skip
                raise psycopg.Rollback  # each call measures the same rows

        measured["the take-back of a person's inherit"] = timed(lambda: take_back(store._TAKE_BACK))
        measured["the take-back by the names and ties"] = timed(lambda: take_back(store._TAKE_BACK_NAMED))
        held_keys = [
            (str(wg), int(epoch), str(tag))
            for wg, epoch, tag in desk.rows(
                "SELECT wg_id, epoch, tag FROM hub.pr_link_auto_merge WHERE wg_id = %s ORDER BY tag LIMIT 50", scene.wg
            )
        ]
        repo_id = desk.rows("SELECT id FROM hub.core_repo WHERE full_name = %s", REPO)[0][0]

        def task_link() -> Any:
            # a new involvement row and its task link of a link with a setting row: the trigger
            # `core_pull_task_link_pull` sets the row's pull request anew (rolled back after each call)
            wg, epoch, tag = held_keys[next(found) % len(held_keys)]
            row = uuid7()
            with connection.transaction():
                connection.execute(
                    "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at,"
                    " created_at) SELECT %s, wg_id, epoch, tag, task_id, session_id, 'pushed', repeat('A', 379), now(),"
                    " now() FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s",
                    (row, wg, epoch, tag),
                )
                connection.execute(
                    "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id,"
                    " role, source, at) SELECT id, %s, %s, 9999, task_id, session_id, id, 'pushed', 'operation', at"
                    " FROM hub.pr_involvement WHERE id = %s",
                    (desk.org, repo_id, row),
                )
                raise psycopg.Rollback  # each call measures the same rows

        measured["the task link of a link with a setting row"] = timed(task_link)
    below_the_maximum(measured)


def below_the_maximum(measured: dict[str, list[float]]) -> None:
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}


@pytest.mark.timing
@pytest.mark.timeout(600)
def test_an_off_known_by_a_name_or_a_mark_is_read_below_the_maximum(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    """The other statements that ask for an `off` of one pull request (`merging.requests.off_at`) beside every named
    link and every unnamed `off` of the seed: the hold of a finished pull request, the decision of one without a link,
    and what the open pull requests of a batch of tasks lack."""
    scene, desk = checkpoints.scene, checkpoints.outbox.desk
    seed(checkpoints, owner)
    repo = desk.rows("SELECT id FROM hub.core_repo WHERE full_name = %s", REPO)[0][0]
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, review1_count, review1_result, review1_on_head, review2_count, review2_result,"
        " review2_on_head, class, counted, merge_ready, release, read_at, written_by)"
        f" SELECT {V7}, %s, %s, i, 'A change', 'someone', false, 'open', 'develop', 'feature/x',"
        " lpad(to_hex(i), 40, '0'), now(), now(), 1, 'no_defect', true, 1, 'no_defect', true, 'waiting', false, false,"
        " false, now(), 'reconcile' FROM generate_series(1, %s) i",
        (desk.org, repo, LINKS // (2 * OPEN_EVERY)),
    )
    quiet(migrated_db, *SEEDED, "hub.core_pull")
    tasks = [row[0] for row in desk.rows("SELECT id FROM hub.task ORDER BY id")]
    found = iter(range(10**6))

    def number() -> int:
        return 1 + next(found) % 20

    measured: dict[str, list[float]] = {}
    with desk.hub.pool.connection() as connection:
        asks = f"SELECT {requests.off_at('q', '%(repo)s::uuid', '%(number)s')}"
        # the links of this workgroup hold some of them; what is marked or named elsewhere holds the first ones
        assert connection.execute(asks, {"repo": repo, "number": 1}).fetchone() == (True,)
        measured["the hold of a finished pull request"] = timed(
            lambda: connection.execute(finish._SET, (repo, number(), tasks[0])).fetchone()
        )
        measured["the decision of a pull request without a link"] = timed(
            lambda: connection.execute(unlinked.ROW, {"repo": repo, "number": number()}).fetchone()
        )

        def lacks() -> Any:
            with connection.transaction():
                return pulls.lacks_sent(connection, tasks[: jobs.BATCH], datetime.now(UTC))()

        assert lacks()  # the open pull requests of the tasks
        measured["what the pull requests of a batch of tasks lack"] = timed(lacks)

        def marks() -> Any:
            return connection.execute(requests.MARKED_ROOTS, {"wg": scene.wg}).fetchall()

        measured["the groups a take-back looks at"] = timed(marks)
        measured["every pull request an off holds by its mark"] = timed(
            lambda: connection.execute(requests.MARKED_PULLS).fetchall()
        )
    below_the_maximum(measured)
