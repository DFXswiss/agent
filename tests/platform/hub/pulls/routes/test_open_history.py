"""U-HUB-open-history (ADR-1516 section 8): the history of the open pull requests of the overview setting.

The job `pulls.open_history` writes at most one snapshot per organization and slot of 30 minutes, from the counts of
`open-counts` read in the same transaction; `GET /v1/orgs/{org}/pulls/open-history` answers one point per slot - the
stock at that time, a partial or a missing slot as null, never a zero or a line across a gap - for everyone or for one
responsible person within the workgroups the reader reads. Checked here: open, close and reopen move the stock;
nothing is counted twice; a missing or partial count is no point; the person of a point is the one of its time; another
workgroup's pull requests stay out of a person's line; a complete snapshot equals the page's total at the same time."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.pulls import history, overview
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed

Json = dict[str, Any]
SLOT = history.SLOT_SECONDS


def path(desk: Desk) -> str:
    return f"/v1/orgs/{desk.scene.org}/pulls/open-history"


def get(desk: Desk, query: str = "", status: int = 200, actor: Any = None) -> Json:
    extensions = NOT_CONTRACT if status != 200 else {}
    response = (actor or desk.scene.reader).browser.get(path(desk) + query, extensions=extensions)
    assert response.status_code == status, response.text
    return dict(response.json())


def now(desk: Desk) -> datetime:
    return desk.hub.clock()


def run(desk: Desk) -> int:
    """One pass of the job at the hub's time."""
    return history.run_job(SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock))


def next_slot(desk: Desk, slots: int = 1) -> None:
    """The hub's clock a few seconds into the slot `slots` after the current one."""
    target = history.slot_of(now(desk)) + timedelta(seconds=slots * SLOT + 5)
    desk.hub.clock.advance((target - now(desk)).total_seconds())


def counts(desk: Desk) -> Json:
    with desk.hub.pool.connection() as connection:
        return overview.counts(connection, UUID(str(desk.scene.org)), now(desk))


def read_all(desk: Desk, *repos: str) -> None:
    """Every repository read at the hub's time: their counts are current."""
    for repo in repos:
        desk.fleet.rows("UPDATE hub.core_repo SET read_at = %s WHERE id = %s RETURNING id", now(desk), repo)


def set_state(desk: Desk, repo: str, number: int, state: str) -> None:
    closed = None if state == "open" else now(desk)
    desk.fleet.rows(
        "UPDATE hub.core_pull SET state = %s, closed_at = %s, updated_at = %s WHERE repo_id = %s AND number = %s"
        " RETURNING id",
        state,
        closed,
        now(desk),
        repo,
        number,
    )


def scene_of(desk: Desk) -> Any:
    """The open pull requests of the scene: repository `app` with three (two more merged and closed), `docs` with
    one. The person of app#1 is the writer (the owner of its task), of app#2 the reader (its task's assignee); app#3 has
    no task; docs#1 is the writer's in a workgroup nobody of the scene reads."""
    seed = Seed(desk.hub.pool, desk.scene.org, now(desk))
    writer, reader = str(desk.scene.writer.id), str(desk.scene.reader.id)
    own = seed.task(desk.scene.wg, writer)
    assigned = seed.task(desk.scene.wg, writer)
    desk.fleet.rows("UPDATE hub.task SET assignee_id = %s WHERE id = %s RETURNING id", reader, assigned)
    hidden = seed.task(str(uuid4()), writer)
    # read and reconciled once (`reconciled_at`, ADR-1490): only then does open-counts count a repository
    app = seed.repo("example-org/app", read_at=now(desk), reconciled_at=now(desk))
    docs = seed.repo("example-org/docs", read_at=now(desk), reconciled_at=now(desk))
    seed.pull(app, 1)
    seed.pull(app, 2, draft=True, **{"class": "draft"})
    seed.pull(app, 3)
    seed.pull(app, 4, state="merged", merged_by="someone", merged_at=now(desk), closed_at=now(desk))
    seed.pull(app, 5, state="closed", closed_at=now(desk))
    seed.pull(docs, 1)
    # the responsible task of each by a link row of its title (`agent_hub.pulls.tasks`, source 2); the merged app#4
    # has a task too and counts nowhere
    for repo, number, task in ((app, 1, own), (app, 2, assigned), (docs, 1, hidden), (app, 4, own)):
        seed.insert(
            "core_pull_task",
            {
                "id": seed.id(),
                "org_id": seed.org,
                "repo_id": repo,
                "number": number,
                "task_id": task,
                "source": "title",
                "at": now(desk),
            },
        )
    response = desk.scene.admin.browser.put(
        f"/v1/orgs/{desk.scene.org}/pull-overview", json={"repos": ["Example-Org/App", "example-org/docs"]}
    )
    assert response.status_code == 200, response.text
    return SimpleNamespace(app=app, docs=docs, writer=writer, reader=reader, assigned=assigned, seed=seed)


def rows(desk: Desk) -> list[tuple[Any, ...]]:
    return desk.fleet.rows(
        "SELECT slot, complete, total, uncounted, unattributed FROM hub.core_pull_open_snapshot ORDER BY slot"
    )


def persons(desk: Desk) -> list[tuple[Any, ...]]:
    return desk.fleet.rows(
        "SELECT person_id::text, wg_id::text, open FROM hub.core_pull_open_person ORDER BY slot, person_id, wg_id"
    )


def values(answer: Json) -> list[tuple[Any, str]]:
    return [(point["open"], point["state"]) for point in answer["points"]]


def test_no_snapshot_is_an_honest_empty_history(desk: Desk) -> None:
    assert get(desk) == {
        "slot_seconds": 1800,
        "days": 30,
        "person": None,
        "first_at": None,
        "latest_at": None,
        "points": [],
    }
    # a stranger reads nothing; a malformed window or person is refused
    assert desk.scene.stranger.browser.get(path(desk), extensions=NOT_CONTRACT).status_code == 404
    assert get(desk, "?days=90", status=400) == {"error": "request_invalid", "detail": {"pointers": ["/days"]}}
    assert get(desk, "?person=nobody", status=400) == {"error": "request_invalid", "detail": {"pointers": ["/person"]}}
    # a setting without a repository has nothing to count: no snapshot
    response = desk.scene.admin.browser.put(f"/v1/orgs/{desk.scene.org}/pull-overview", json={"repos": []})
    assert response.status_code == 200, response.text
    assert run(desk) == 0


def test_one_snapshot_per_slot_equals_the_pages_total_and_counts_nothing_twice(desk: Desk) -> None:
    scene = scene_of(desk)
    page = counts(desk)
    assert (page["total"], page["uncounted"]) == (4, 0)
    assert run(desk) == 1
    # a second pass in the same slot writes nothing: one point per slot
    desk.hub.clock.advance(300)
    assert run(desk) == 0
    assert rows(desk) == [(history.slot_of(now(desk)), True, 4, 0, 1)]
    # per person and workgroup at the time of the snapshot; with app#3 (no task) they add up to the page's total
    assert sorted((person, count) for person, _, count in persons(desk)) == sorted(
        [(scene.writer, 1), (scene.writer, 1), (scene.reader, 1)]
    )
    assert sum(count for _, _, count in persons(desk)) + 1 == page["total"]
    answer = get(desk, "?days=1")
    assert answer["first_at"] == answer["points"][0]["at"]
    assert values(answer) == [(4, "complete")]
    assert answer["latest_at"] is not None


def test_open_close_and_reopen_move_the_stock_and_a_gap_stays_a_gap(desk: Desk) -> None:
    scene = scene_of(desk)
    assert run(desk) == 1  # 4 open
    next_slot(desk)
    read_all(desk, scene.app, scene.docs)
    set_state(desk, scene.app, 1, "closed")
    assert run(desk) == 1  # 3 open
    next_slot(desk)
    read_all(desk, scene.app, scene.docs)
    set_state(desk, scene.app, 1, "open")  # reopened
    scene.seed.now = now(desk)
    scene.seed.pull(scene.app, 6)  # a new one
    assert run(desk) == 1  # 5 open
    # one slot without a pass of the job: missing, no point
    next_slot(desk, 2)
    read_all(desk, scene.app, scene.docs)
    assert run(desk) == 1  # 5 open
    answer = get(desk, "?days=1")
    assert values(answer) == [(4, "complete"), (3, "complete"), (5, "complete"), (None, "missing"), (5, "complete")]
    # the slots follow each other without a hole
    times = [datetime.fromisoformat(point["at"].replace("Z", "+00:00")) for point in answer["points"]]
    assert all(b - a == timedelta(seconds=SLOT) for a, b in itertools.pairwise(times))
    # the newest complete snapshot is the page's total at the same database state
    assert answer["points"][-1]["open"] == counts(desk)["total"]


def test_a_missing_count_is_no_point_and_is_written_partial_only_at_the_end_of_its_slot(desk: Desk) -> None:
    scene = scene_of(desk)
    # `docs` was read too long ago: its count is null, the page's total covers `app` alone
    desk.fleet.rows(
        "UPDATE hub.core_repo SET read_at = %s WHERE id = %s RETURNING id",
        now(desk) - timedelta(seconds=overview.STALE_SECONDS + 1),
        scene.docs,
    )
    assert (counts(desk)["total"], counts(desk)["uncounted"]) == (3, 1)
    assert run(desk) == 0  # early in the slot: a later pass may find the count again
    assert rows(desk) == []
    desk.hub.clock.advance((history.slot_of(now(desk)) + timedelta(seconds=SLOT - 60) - now(desk)).total_seconds())
    read_all(desk, scene.app)
    assert run(desk) == 1
    assert [row[1:] for row in rows(desk)] == [(False, 3, 1, None)]
    assert persons(desk) == []  # no person's figure of a partial slot either
    for query in ("?days=1", f"?days=1&person={scene.writer}"):
        assert values(get(desk, query)) == [(None, "partial")]


def test_a_persons_line_is_theirs_at_each_time_and_only_of_the_workgroups_the_reader_reads(desk: Desk) -> None:
    scene = scene_of(desk)
    # a task whose owner is an agent account of the reader: it is the reader's, as the page's table reads it
    agent = scene.seed.id()
    desk.fleet.rows(
        "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, label_ct, claim_hash, created_at, expires_at,"
        " confirmed_at, revoked_at) VALUES (%s, %s, %s, %s, 'revoked', %s, %s, %s, %s, %s, %s) RETURNING id",
        agent,
        scene.reader,
        b"k" * 32,
        b"s" * 32,
        b"l" * 48,
        b"h" * 32,
        now(desk),
        now(desk) + timedelta(days=1),
        now(desk),
        now(desk),
    )
    by_agent = scene.seed.task(desk.scene.wg, agent)
    scene.seed.pull(scene.app, 7)
    scene.seed.insert(
        "core_pull_task",
        {
            "id": scene.seed.id(),
            "org_id": scene.seed.org,
            "repo_id": scene.app,
            "number": 7,
            "task_id": by_agent,
            "source": "title",
            "at": now(desk),
        },
    )
    assert run(desk) == 1
    # the person of app#2 changes afterwards: the point already taken stays the reader's
    next_slot(desk)
    read_all(desk, scene.app, scene.docs)
    desk.fleet.rows("UPDATE hub.task SET assignee_id = %s WHERE id = %s RETURNING id", scene.writer, scene.assigned)
    assert run(desk) == 1

    def line(person: str, actor: Any = None) -> list[Any]:
        return [value for value, _ in values(get(desk, f"?days=1&person={person}", actor=actor))]

    # the writer's app#1 (and app#2 from the second slot) count; docs#1 lies in a workgroup the reader does not read
    assert line(scene.writer) == [1, 2]
    # the reader's app#2 (first slot only) and the agent's app#7
    assert line(scene.reader) == [2, 1]
    assert line(scene.writer, actor=desk.scene.writer) == [1, 2]
    # a person without any pull request: a real zero on a complete slot, never a missing one
    assert line(scene.seed.id()) == [0, 0]
    # everyone: the total, also the pull requests of a workgroup the reader does not read and those without a task
    assert [value for value, _ in values(get(desk, "?days=1"))] == [5, 5]
    # the answer names the person it is for
    assert get(desk, f"?person={scene.reader}")["person"] == scene.reader
    # "mine" of the page's filter is the caller: the reader's own line, named by the reader's ID
    mine = get(desk, "?days=1&person=mine")
    assert mine["person"] == scene.reader
    assert [value for value, _ in values(mine)] == [2, 1]
    assert [value for value, _ in values(get(desk, "?days=1&person=mine", actor=desk.scene.writer))] == [1, 2]


def test_the_attribution_reads_page_by_page_and_counts_each_pull_request_once(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene = scene_of(desk)
    # pages of two: app's three open pull requests take two pages, docs' one a page of its own
    monkeypatch.setattr(history, "PAGE", 2)
    assert run(desk) == 1
    assert rows(desk) == [(history.slot_of(now(desk)), True, 4, 0, 1)]
    assert sorted((person, count) for person, _, count in persons(desk)) == sorted(
        [(scene.writer, 1), (scene.writer, 1), (scene.reader, 1)]
    )


def test_a_snapshot_whose_reads_disagree_with_the_count_is_refused(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    scene_of(desk)
    real = history._attribute

    def twice(
        connection: Any,
        org_id: UUID,
        repo_id: UUID,
        *,
        now: datetime,
        persons: dict[tuple[UUID, UUID], history.Tally],
        every: history.Tally,
    ) -> None:
        # a pull request read twice: more read than the count holds
        real(connection, org_id, repo_id, now=now, persons=persons, every=every)
        every.open += 1

    monkeypatch.setattr(history, "_attribute", twice)
    assert run(desk) == 0
    assert rows(desk) == []
    assert persons(desk) == []
    # the direct call names the disagreement
    with (
        desk.hub.pool.connection() as connection,
        connection.transaction(),
        pytest.raises(RuntimeError, match=r"read, .* attributed, 4 counted"),
    ):
        history.snapshot(connection, UUID(str(desk.scene.org)), now(desk))


def test_a_reader_of_no_workgroup_sees_no_persons_count(desk: Desk) -> None:
    scene = scene_of(desk)
    assert run(desk) == 1
    nobody = UUID(scene.seed.id())  # reads no workgroup of the organization
    with desk.hub.pool.connection() as connection:
        answer = history.history(
            connection, UUID(str(desk.scene.org)), nobody, days=1, person=UUID(scene.writer), now=now(desk)
        )
    assert values(answer) == [(0, "complete")]


def test_a_failing_organization_leaves_the_others_snapshots(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    scene_of(desk)
    # another organization with a setting, first in the job's order, whose snapshot fails
    failing = UUID("00000000-0000-7000-8000-000000000001")
    desk.fleet.rows(
        "INSERT INTO hub.core_pull_overview (org_id, repos, set_by, set_at) VALUES (%s, %s, %s, %s) RETURNING org_id",
        failing,
        ["example-org/other"],
        desk.scene.admin.id,
        now(desk),
    )
    real = history.snapshot

    def snapshot(connection: Any, org_id: UUID, at: datetime) -> bool:
        if org_id == failing:
            raise RuntimeError("broken organization")
        return real(connection, org_id, at)

    monkeypatch.setattr(history, "snapshot", snapshot)
    assert run(desk) == 1
    assert desk.fleet.rows("SELECT org_id FROM hub.core_pull_open_snapshot") == [(UUID(str(desk.scene.org)),)]


def test_the_window_is_bounded_and_starts_at_the_first_snapshot(desk: Desk) -> None:
    scene_of(desk)
    assert run(desk) == 1
    later = now(desk) + timedelta(days=2)
    user = UUID(str(desk.scene.reader.id))
    with desk.hub.pool.connection() as connection:
        answers = {
            days: history.history(connection, UUID(str(desk.scene.org)), user, days=days, person=None, now=later)
            for days in history.DAYS
        }
    # one day back from the newest slot: the first snapshot lies before it, every slot is missing
    assert values(answers[1]) == [(None, "missing")] * 48
    # a window that reaches back past the first snapshot starts there
    for days in (7, 30):
        assert values(answers[days])[0] == (4, "complete")
        assert len(answers[days]["points"]) == 2 * 48 + 1
    # the longest window holds at most 1,440 points
    assert len(history.points(*history._window(30, later), {}, {}, False)) == 1440


def test_the_tables_are_append_only(desk: Desk) -> None:
    scene_of(desk)
    assert run(desk) == 1
    for statement in (
        "UPDATE hub.core_pull_open_snapshot SET total = 0",
        "DELETE FROM hub.core_pull_open_snapshot",
        "DELETE FROM hub.core_pull_open_person",
    ):
        with pytest.raises(psycopg.Error, match=r"append-only|permission denied"):
            desk.fleet.rows(statement + " RETURNING 1")
    assert len(rows(desk)) == 1
