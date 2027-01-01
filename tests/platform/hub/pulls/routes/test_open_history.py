"""U-HUB-open-history (ADR-1516 section 8): the history of the open pull requests of the overview setting.

The job `pulls.open_history` writes at most one snapshot per organization and slot of 30 minutes, counted from the open
pull requests themselves at that moment and never from the stored figures of `open-counts`, and what the chart shows of
it; `GET /v1/orgs/{org}/pulls/open-history` answers the stored points, one per slot - the stock at that time, a partial
or a missing slot as null, never a zero or a line across a gap - for everyone, a workgroup or a responsible person in
one. Checked here: open, close and reopen move the stock; nothing is counted twice; a missing or partial count is no
point; the person of a point is the one of its time; another workgroup's pull requests stay out of a person's line; a
complete snapshot equals the page's total at the same time; the slots, gaps and points answered are the stored ones."""

from __future__ import annotations

import itertools
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.coordinator import nextstep, nextstore
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.pulls import every, history, overview, shown
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import Seed
from tests.platform.hub.pulls.routes.test_pull_overview import count

Json = dict[str, Any]
SLOT = history.SLOT_SECONDS


def path(desk: Desk) -> str:
    return f"/v1/orgs/{desk.scene.org}/pulls/open-history"


def get(desk: Desk, query: str = "", status: int = 200, actor: Any = None) -> Json:
    """The answer to the present client, which names its form with a person."""
    query += f"&form={every.FORM_WG}" if "person=" in query else ""
    extensions = NOT_CONTRACT if status != 200 else {}
    response = (actor or desk.scene.reader).browser.get(path(desk) + query, extensions=extensions)
    assert response.status_code == status, response.text
    return dict(response.json())


def now(desk: Desk) -> datetime:
    return desk.hub.clock()


def job(desk: Desk) -> int:
    """One pass of the job alone at the hub's time."""
    return history.run_job(SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock))


def run(desk: Desk) -> int:
    """One pass of the job at the hub's time, after one of the job that stores the figures."""
    count(desk)
    return job(desk)


def next_slot(desk: Desk, slots: int = 1) -> None:
    """The hub's clock a few seconds into the slot `slots` after the current one."""
    target = history.slot_of(now(desk)) + timedelta(seconds=slots * SLOT + 5)
    desk.hub.clock.advance((target - now(desk)).total_seconds())


def counts(desk: Desk) -> Json:
    with desk.hub.pool.connection() as connection:
        return overview.counts(connection, UUID(str(desk.scene.org)))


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
    count(desk)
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
        "counts": {"wg": None, "person": None, "age": None},
        "first_at": None,
        "latest_at": None,
        "slots": 0,
        "complete": 0,
        "gaps": 0,
        "absent": 0,
        "stale": False,
        "points": [],
        "coverage": [],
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
    # some seconds after its end the missing slot is still open: another hub may commit the snapshot it took in it, and
    # a settled slot never changes. Red before: it was settled as missing at once (Review 1 of #4386)
    assert values(get(desk, "?days=1")) == [(4, "complete"), (3, "complete"), (5, "complete")]
    desk.hub.clock.advance(history.GRACE.total_seconds())
    assert run(desk) == 0
    answer = get(desk, "?days=1")
    assert values(answer) == [(4, "complete"), (3, "complete"), (5, "complete"), (None, "missing"), (5, "complete")]
    assert [answer[name] for name in ("slots", "complete", "gaps", "absent", "stale")] == [5, 4, 1, 0, False]
    # the slots follow each other without a hole
    times = [datetime.fromisoformat(point["at"].replace("Z", "+00:00")) for point in answer["points"]]
    assert all(b - a == timedelta(seconds=SLOT) for a, b in itertools.pairwise(times))
    # the newest complete snapshot is the page's total at the same database state
    assert answer["points"][-1]["open"] == counts(desk)["total"]


def test_a_snapshot_another_hub_commits_after_the_end_of_its_slot_is_drawn(desk: Desk) -> None:
    """The other hub took it in the last seconds of the slot and committed it after this one's pass in the next slot.
    Red before: this one had settled the slot as missing, for ever (Review 1 of #4386)."""
    scene = scene_of(desk)
    assert run(desk) == 1
    next_slot(desk, 2)
    read_all(desk, scene.app, scene.docs)
    assert run(desk) == 1
    older_snapshot(desk, scene, 1)
    assert run(desk) == 0
    assert values(get(desk, "?days=1")) == [(4, "complete"), (9, "complete"), (4, "complete")]


def test_a_missing_count_is_no_point_and_is_written_partial_only_at_the_end_of_its_slot(desk: Desk) -> None:
    scene = scene_of(desk)
    # `docs` was read too long ago: its count is null, the page's total covers `app` alone
    desk.fleet.rows(
        "UPDATE hub.core_repo SET read_at = %s WHERE id = %s RETURNING id",
        now(desk) - timedelta(seconds=shown.STALE_SECONDS + 1),
        scene.docs,
    )
    count(desk)
    assert (counts(desk)["total"], counts(desk)["uncounted"]) == (3, 1)
    assert run(desk) == 0  # early in the slot: a later pass may find the count again
    assert rows(desk) == []
    desk.hub.clock.advance((history.slot_of(now(desk)) + timedelta(seconds=SLOT - 60) - now(desk)).total_seconds())
    read_all(desk, scene.app)
    assert run(desk) == 1
    assert [row[1:] for row in rows(desk)] == [(False, 3, 1, None)]
    assert persons(desk) == []  # no person's figure of a partial slot either
    for query in ("?days=1", f"?days=1&wg={desk.scene.wg}&person={scene.writer}"):
        answer = get(desk, query)
        assert values(answer) == [(None, "partial")]
        assert (answer["slots"], answer["complete"], answer["gaps"]) == (1, 0, 1)


def last_minute(desk: Desk) -> None:
    """The hub's clock a minute before the end of the slot."""
    end = history.slot_of(now(desk)) + timedelta(seconds=SLOT - 60)
    desk.hub.clock.advance((end - now(desk)).total_seconds())


def test_a_snapshot_needs_no_figure_of_the_page(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first pass cannot work out any page, then one pull request alone has no row: the page counts none of them and
    the chart counts what is open. Red before: a first fill that failed was a complete 0 for good (Review 2 of
    #4386)."""
    real = nextstep.read

    def fail(*_args: Any) -> Any:
        raise ValueError("invented")

    monkeypatch.setattr(nextstep, "read", fail)
    scene = scene_of(desk)
    assert (counts(desk)["total"], counts(desk)["uncounted"]) == (None, 2)
    assert job(desk) == 1
    assert [row[1:] for row in rows(desk)] == [(True, 4, 0, 1)]
    monkeypatch.setattr(nextstep, "read", real)
    count(desk)
    next_slot(desk)
    read_all(desk, scene.app, scene.docs)
    new = UUID(scene.seed.pull(scene.app, 6))

    def fail_new(connection: Any, pulls: Any, at: Any) -> Any:
        return fail() if new in pulls else real(connection, pulls, at)

    monkeypatch.setattr(nextstep, "read", fail_new)
    assert run(desk) == 1
    # half an hour after the last pass that covered it, the repository of the failing one has no count on the page
    assert (counts(desk)["total"], counts(desk)["uncounted"]) == (1, 1)
    assert [row[1:] for row in rows(desk)][1:] == [(True, 5, 0, 2)]
    assert values(get(desk, "?days=1")) == [(4, "complete"), (5, "complete")]


def test_a_pull_request_that_came_during_the_pass_is_in_the_snapshot(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is stored after the pass listed the open ones and before it settles the figures. Red before: the snapshot was
    a complete 4 with five open ones (Review 2 of #4386)."""
    scene = scene_of(desk)
    settle = nextstore._settle
    came: list[str] = []

    def come(*args: Any, **named: Any) -> None:
        if not came:
            came.append(scene.seed.pull(scene.app, 6))
        settle(*args, **named)

    monkeypatch.setattr(nextstore, "_settle", come)
    before = counts(desk)["counted_at"]
    desk.hub.clock.advance(5)
    assert run(desk) == 1
    # the page keeps the four it can show and says that they were not checked
    assert (counts(desk)["total"], counts(desk)["uncounted"], counts(desk)["counted_at"]) == (4, 0, before)
    assert [row[1:] for row in rows(desk)] == [(True, 5, 0, 2)]


def setting(desk: Desk, *repos: str) -> None:
    """The organization's setting, saved while no pass of the job that stores the figures follows."""
    response = desk.scene.admin.browser.put(f"/v1/orgs/{desk.scene.org}/pull-overview", json={"repos": list(repos)})
    assert response.status_code == 200, response.text


def unlist(desk: Desk, *repos: str) -> None:
    """The core repositories leave the list: one that only leaves the setting stays on the page (`shown.setting`)."""
    for repo in repos:
        desk.fleet.rows("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s RETURNING id", now(desk), repo)


def moved(desk: Desk, scene: Any, change: str) -> int:
    """`change` after the figures were settled, 4 and complete; the open pull requests of the setting after it."""
    if change == "opened":
        scene.seed.pull(scene.app, 6)
        return 5
    if change == "closed":
        set_state(desk, scene.app, 1, "closed")
        return 3
    if change == "removed":
        unlist(desk, scene.docs)
        setting(desk, "example-org/app")
        return 3
    if change == "read_failed":
        desk.fleet.rows("UPDATE hub.core_repo SET read_error = 'forbidden' WHERE id = %s RETURNING id", scene.docs)
        return 3
    lib = scene.seed.repo("example-org/lib", read_at=now(desk), reconciled_at=now(desk))
    scene.seed.pull(lib, 1)
    if change == "replaced":
        unlist(desk, scene.docs)
    names = {"added": ("example-org/app", "example-org/docs"), "replaced": ("example-org/app",)}[change]
    setting(desk, *names, "example-org/lib")
    return 5 if change == "added" else 4


@pytest.mark.parametrize("change", ["opened", "closed", "added", "removed", "replaced"])
def test_a_change_after_the_figures_were_stored_is_in_the_snapshot(desk: Desk, change: str) -> None:
    """The stored figures are of some seconds before. Red before: the snapshot copied a complete 4 for good (Review 2 of
    #4386), also where one repository replaced another and the number stayed the same."""
    scene = scene_of(desk)
    desk.hub.clock.advance(5)
    expected = moved(desk, scene, change)
    assert job(desk) == 1
    assert [(row[1], row[2]) for row in rows(desk)] == [(True, expected)]
    assert values(get(desk, "?days=1")) == [(expected, "complete")]


def test_a_read_that_failed_after_the_figures_were_stored_makes_no_complete_count(desk: Desk) -> None:
    scene = scene_of(desk)
    desk.hub.clock.advance(5)
    moved(desk, scene, "read_failed")
    assert (job(desk), rows(desk)) == (0, [])
    last_minute(desk)
    read_all(desk, scene.app, scene.docs)
    assert job(desk) == 1
    assert [row[1:] for row in rows(desk)] == [(False, 3, 1, None)]
    assert persons(desk) == []
    assert values(get(desk, "?days=1")) == [(None, "partial")]


def own(desk: Desk, scene: Any) -> dict[str, tuple[int, ...]]:
    """The figures of the newest snapshot: of the whole setting, and of the writer and the reader in the scene's
    workgroup, each all open ones and those older than 24 hours, 3 days and 7 days; `none` without a person."""
    named = {scene.writer: "writer", scene.reader: "reader"}
    figures = "older_24h, older_3d, older_7d"
    newest = "slot = (SELECT max(slot) FROM hub.core_pull_open_snapshot)"
    [(none, *whole)] = desk.fleet.rows(
        f"SELECT unattributed, total, {figures} FROM hub.core_pull_open_snapshot WHERE {newest} AND complete"
    )
    people = desk.fleet.rows(
        f"SELECT person_id::text, open, {figures} FROM hub.core_pull_open_person WHERE {newest} AND wg_id = %s",
        desk.scene.wg,
    )
    return {"whole": tuple(whole), "none": (none,), **{named[person]: tuple(found) for person, *found in people}}


@pytest.mark.parametrize("change", ["person", "task", "age"])
@pytest.mark.parametrize("failing", [False, True], ids=["seconds-later", "never-worked-out-again"])
def test_a_persons_figures_and_the_ages_are_those_of_the_moment_of_the_snapshot(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, change: str, *, failing: bool
) -> None:
    """The person of a task, the responsible task or a bound crossed changes between the pass of the figures and the
    snapshot; or that pull request cannot be worked out again, so the page keeps its last facts through every pass.
    Red before: the append-only rows kept the old person and age for good (Review 1 of #4386)."""
    scene = scene_of(desk)
    scene.seed.run("UPDATE hub.core_pull SET created_at = %(at)s", {"at": now(desk) - timedelta(hours=1)})
    scene.seed.run(
        "UPDATE hub.core_pull SET created_at = %(at)s WHERE repo_id = %(repo)s AND number IN (2, 3)",
        {"at": now(desk) - timedelta(hours=72) + timedelta(seconds=3), "repo": scene.app},
    )
    count(desk)
    before = counts(desk)
    pulls = dict(desk.fleet.rows("SELECT number, id FROM hub.core_pull WHERE repo_id = %s", scene.app))
    real = nextstep.read

    def read(connection: Any, asked: Any, at: Any) -> Any:
        if {pulls[2], pulls[3]} & set(asked):
            raise ValueError("invented")
        return real(connection, asked, at)

    assert job(desk) == 1
    young = {"whole": (4, 2, 0, 0), "none": (1,), "writer": (1, 0, 0, 0), "reader": (1, 1, 0, 0)}
    assert own(desk, scene) == young
    if failing:
        monkeypatch.setattr(nextstep, "read", read)
    if change == "person":
        # app#2 is the writer's now
        desk.fleet.rows("UPDATE hub.task SET assignee_id = NULL WHERE id = %s RETURNING id", scene.assigned)
        expected = {"whole": (4, 2, 0, 0), "none": (1,), "writer": (2, 1, 0, 0)}
    elif change == "task":
        # app#3 had no task and has the reader's now
        row = {"id": scene.seed.id(), "org_id": scene.seed.org, "repo_id": scene.app, "number": 3}
        scene.seed.insert("core_pull_task", {**row, "task_id": scene.assigned, "source": "title", "at": now(desk)})
        expected = {**young, "none": (0,), "reader": (2, 2, 0, 0)}
    else:
        # some seconds later app#2 and app#3 are open for more than three days
        expected = {**young, "whole": (4, 2, 2, 0), "reader": (1, 1, 1, 0)}
    # the next slot: the bound of three days is crossed only where it is the change
    if change != "age":
        scene.seed.run(
            "UPDATE hub.core_pull SET created_at = created_at + interval '1 hour' WHERE repo_id = %(repo)s",
            {"repo": scene.app},
        )
    next_slot(desk)
    read_all(desk, scene.app, scene.docs)
    if failing:
        count(desk)  # a pass that works out every other one
        assert counts(desk)["counted_at"] == before["counted_at"]
    assert job(desk) == 1
    assert own(desk, scene) == expected
    assert values(get(desk, "?days=1")) == [(4, "complete")] * 2


def test_a_setting_that_was_emptied_after_the_check_has_no_snapshot(desk: Desk) -> None:
    scene = scene_of(desk)
    setting(desk)
    unlist(desk, scene.app, scene.docs)
    last_minute(desk)
    assert (job(desk), rows(desk)) == (0, [])


def test_a_history_another_hub_works_on_is_left_to_a_later_pass(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    """The other hub holds it in an open transaction, here on the same thread: a statement that waited for it would wait
    for ever. Red before: the job waited for the other's snapshot at the unique key of the slot (Review 2 of #4386)."""
    scene = scene_of(desk)
    org = UUID(scene.seed.org)
    with transaction(desk.hub.pool) as other:
        other.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        history.lock(other, org)
        assert history.snapshot(other, org, now(desk))
        assert (job(desk), rows(desk)) == (0, [])
    # what the other hub committed is settled by the next pass
    assert job(desk) == 0
    assert values(get(desk, "?days=1")) == [(4, "complete")]
    # and so is a snapshot that was committed while this job settled the slots before it
    next_slot(desk)
    read_all(desk, scene.app, scene.docs)
    count(desk)
    with transaction(desk.hub.pool) as other:
        history.lock(other, org)
        assert not history.settle(other, org, now(desk))
        assert (job(desk), len(rows(desk))) == (0, 1)
    assert job(desk) == 1
    assert values(get(desk, "?days=1")) == [(4, "complete")] * 2
    assert "open pull request history" not in caplog.text


def test_a_slot_another_hub_committed_since_the_snapshot_keeps_its_row(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The other hub commits after this one's database snapshot and before its insert, so this one does not see it."""
    scene = scene_of(desk)
    lock = history.lock
    committed: list[bool] = []

    def overtaken(connection: Any, org_id: UUID) -> None:
        lock(connection, org_id)
        if not committed:
            committed.append(True)
            older_snapshot(desk, scene, 0)

    monkeypatch.setattr(history, "lock", overtaken)
    assert job(desk) == 0
    assert [row[1:3] for row in rows(desk)] == [(True, 9)]
    assert job(desk) == 0
    assert values(get(desk, "?days=1")) == [(9, "complete")]
    assert "failed" not in caplog.text


def test_a_snapshot_is_right_while_the_job_of_the_figures_stands_still(desk: Desk) -> None:
    scene = scene_of(desk)
    set_state(desk, scene.app, 1, "closed")
    last_minute(desk)
    read_all(desk, scene.app, scene.docs)
    assert job(desk) == 1
    assert counts(desk)["total"] == 4
    assert [row[1:] for row in rows(desk)] == [(True, 3, 0, 1)]


def agent_of(desk: Desk, scene: Any, user: str) -> str:
    """An agent account of the user."""
    agent = str(scene.seed.id())
    desk.fleet.rows(
        "INSERT INTO hub.agent (id, user_id, kem_pub, sig_pub, state, label_ct, claim_hash, created_at, expires_at,"
        " confirmed_at, revoked_at) VALUES (%s, %s, %s, %s, 'revoked', %s, %s, %s, %s, %s, %s) RETURNING id",
        agent,
        user,
        b"k" * 32,
        b"s" * 32,
        b"l" * 48,
        b"h" * 32,
        now(desk),
        now(desk) + timedelta(days=1),
        now(desk),
        now(desk),
    )
    return agent


def test_a_persons_line_is_theirs_at_each_time_and_only_of_the_workgroup_asked(desk: Desk) -> None:
    scene = scene_of(desk)
    # a task whose owner is an agent account of the reader: it is the reader's, as the page's table reads it
    agent = agent_of(desk, scene, scene.reader)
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

    wg = f"wg={desk.scene.wg}"

    def line(person: str, actor: Any = None) -> list[Any]:
        return [value for value, _ in values(get(desk, f"?days=1&{wg}&person={person}", actor=actor))]

    # the writer's app#1 (and app#2 from the second slot) count; docs#1 lies in another workgroup
    assert line(scene.writer) == [1, 2]
    # the reader's app#2 (first slot only) and the agent's app#7
    assert line(scene.reader) == [2, 1]
    assert line(scene.writer, actor=desk.scene.writer) == [1, 2]
    # a person without any pull request: a real zero on a complete slot, never a missing one
    assert line(scene.seed.id()) == [0, 0]
    # the workgroup's own line, and everyone's: the total, also of another workgroup and those without a task
    assert [value for value, _ in values(get(desk, f"?days=1&{wg}"))] == [3, 3]
    assert [value for value, _ in values(get(desk, "?days=1"))] == [5, 5]
    # the answer names whom it counts
    answer = get(desk, f"?{wg}&person={scene.reader}")
    assert answer["person"] == scene.reader
    assert answer["counts"] == {"wg": str(desk.scene.wg), "person": scene.reader, "age": None}
    # "mine" of the page's filter is the caller: the reader's own line, named by the reader's ID
    mine = get(desk, f"?days=1&{wg}&person=mine")
    assert mine["person"] == scene.reader
    assert [value for value, _ in values(mine)] == [2, 1]
    assert line("mine", actor=desk.scene.writer) == [1, 2]


def older_snapshot(desk: Desk, scene: Any, slots: int, *people: tuple[str, int]) -> None:
    """A complete snapshot `slots` slots before the hub's, as the hub code before the stored figures wrote it, with the
    open pull requests of each of `people` in the scene's workgroup."""
    slot = history.slot_of(now(desk)) - timedelta(seconds=slots * SLOT)
    older = {"older_24h": 1, "older_3d": 0, "older_7d": 0}
    row = {"id": scene.seed.id(), "org_id": scene.seed.org, "slot": slot, "at": slot, "repos": ["example-org/app"]}
    figures = {"total": 9, "uncounted": 0, "complete": True, "unattributed": 9 - sum(found for _, found in people)}
    scene.seed.insert("core_pull_open_snapshot", {**row, **figures, **older})
    for person, found in people:
        scene.seed.insert(
            "core_pull_open_person",
            {
                "snapshot_id": row["id"],
                "org_id": scene.seed.org,
                "slot": slot,
                "person_id": person,
                "wg_id": str(desk.scene.wg),
                "open": found,
                **older,
            },
        )


def test_the_snapshots_from_before_the_stored_points_are_settled_by_the_first_pass(desk: Desk) -> None:
    """More than one transaction's slots; a row that names an agent counts for its user, beside the user's own."""
    scene = scene_of(desk)
    desk.hub.clock.advance(history.GRACE.total_seconds())  # the slot before is over for good
    older_snapshot(desk, scene, 60, (scene.reader, 2), (agent_of(desk, scene, scene.reader), 1), (scene.writer, 4))
    assert history.SETTLED < 60
    assert run(desk) == 1
    whole = get(desk, "?days=7")
    assert values(whole) == [(9, "complete"), *[(None, "missing")] * 59, (4, "complete")]
    assert (whole["slots"], whole["complete"], whole["gaps"]) == (61, 2, 59)
    assert whole["first_at"] == whole["points"][0]["at"]
    wg = f"?days=7&wg={desk.scene.wg}"
    assert [values(get(desk, wg + query))[0][0] for query in ("", "&person=mine", f"&person={scene.writer}")] == [
        7,
        3,
        4,
    ]
    assert values(get(desk, wg + "&person=mine&age=24h"))[0] == (2, "complete")


def test_the_read_answers_exactly_the_stored_points_and_window(desk: Desk) -> None:
    """KONZEPT E-101: a point and the figures beside the line, changed in the database alone, are answered as stored.
    Red before: the request counted the slots, gaps and points itself."""
    scene = scene_of(desk)
    assert run(desk) == 1
    stranger, slot = str(desk.scene.stranger.id), history.slot_of(now(desk))
    query = f"?days=1&wg={desk.scene.wg}&person={stranger}"
    assert values(get(desk, query)) == [(0, "complete")]
    scene.seed.insert(
        "core_pull_open_point",
        {"org_id": scene.seed.org, "wg_id": str(desk.scene.wg), "person_id": stranger, "slot": slot, "open": 40},
    )
    at = now(desk) - timedelta(hours=9)
    scene.seed.run(
        "UPDATE hub.core_pull_open_window SET slots = 48, complete = 41, gaps = 7, absent = 3, stale = true,"
        " latest_at = %(at)s WHERE days = 1 AND age = 'all'",
        {"at": at},
    )
    answer = get(desk, query)
    assert values(answer) == [(40, "complete")]
    assert [answer[name] for name in ("slots", "complete", "gaps", "absent", "stale")] == [48, 41, 7, 3, True]
    assert answer["latest_at"] == format_time(at)


def test_the_read_answers_the_stored_state_of_a_slot_for_an_age(desk: Desk) -> None:
    """KONZEPT E-101: a slot whose stored state for the age filter alone says `absent` is answered as such. Red before:
    the request worked that state out of two others (Review 1 of #4386)."""
    scene = scene_of(desk)
    assert run(desk) == 1
    before = history.slot_of(now(desk)) - timedelta(seconds=SLOT)
    stored = {"org_id": scene.seed.org, "slot": before, "state": "complete", "state_aged": "absent"}
    scene.seed.insert("core_pull_open_slot", stored)
    scene.seed.run("UPDATE hub.core_pull_open_window SET begins = %(at)s", {"at": before})
    assert values(get(desk, "?days=1&age=24h"))[0] == (None, "absent")
    assert values(get(desk, "?days=1"))[0] == (0, "complete")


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


def test_a_snapshot_that_fails_leaves_the_chart_its_gaps(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The slots that are over are settled all the same, and the page says that its newest point is old. Red before: the
    failure ended the pass of the organization, so the chart stood as if nothing were missing (Review 1 of #4386)."""
    scene_of(desk)
    assert run(desk) == 1

    def broken(*_args: Any) -> bool:
        raise RuntimeError("invented")

    monkeypatch.setattr(history, "snapshot", broken)
    next_slot(desk, 4)
    assert job(desk) == 0
    assert "open pull request history: the pass of organization" in caplog.text
    found = get(desk, "?days=1")
    assert values(found) == [(4, "complete"), *[(None, "missing")] * 2]
    assert (found["gaps"], found["stale"]) == (2, True)


def test_the_window_is_bounded_and_starts_at_the_first_snapshot(desk: Desk) -> None:
    scene_of(desk)
    assert run(desk) == 1
    assert get(desk)["stale"] is False
    # two days without a snapshot: the job settles each slot that is over as missing and says that the line stands
    desk.hub.clock.advance(2 * 86400 + history.GRACE.total_seconds())
    assert job(desk) == 0
    # read as the route reads it: the browser sign-in of the scene ended within these two days
    with desk.hub.pool.connection() as connection:
        answers = {days: history.history(connection, UUID(str(desk.scene.org)), days=days) for days in history.DAYS}
    assert [answer["stale"] for answer in answers.values()] == [True] * 3
    # one day back from the newest settled slot: the first snapshot lies before it, every slot is missing
    assert values(answers[1]) == [(None, "missing")] * 48
    assert (answers[1]["slots"], answers[1]["complete"], answers[1]["gaps"]) == (48, 0, 48)
    # a window that reaches back past the first snapshot starts there
    for days in (7, 30):
        assert values(answers[days])[0] == (4, "complete")
        assert len(answers[days]["points"]) == answers[days]["slots"] == 2 * 48


def test_the_longest_window_holds_at_most_1440_points(desk: Desk) -> None:
    scene = scene_of(desk)
    desk.hub.clock.advance(history.GRACE.total_seconds())
    older_snapshot(desk, scene, 31 * 48)
    assert run(desk) == 1
    answer = get(desk, "?days=30")
    assert (len(answer["points"]), answer["slots"], answer["gaps"]) == (1440, 1440, 1439)
    assert answer["first_at"] < answer["points"][0]["at"]


def test_the_tables_are_append_only(desk: Desk) -> None:
    scene_of(desk)
    assert run(desk) == 1
    for statement in (
        "UPDATE hub.core_pull_open_snapshot SET total = 0",
        "DELETE FROM hub.core_pull_open_snapshot",
        "DELETE FROM hub.core_pull_open_person",
        "UPDATE hub.core_pull_open_slot SET state = 'missing'",
        "DELETE FROM hub.core_pull_open_slot",
        "UPDATE hub.core_pull_open_point SET open = 1",
        "DELETE FROM hub.core_pull_open_point",
    ):
        with pytest.raises(psycopg.Error, match=r"append-only|permission denied"):
            desk.fleet.rows(statement + " RETURNING 1")
    assert len(rows(desk)) == 1
