"""U-HUB-monitoring (runner usage per person and bucket, 08-monitoring.md section 6.3; Review 2 of #1234, defect 1):
the tables `runner_usage_entity` and `runner_usage_2h` that the rollup pass keeps and back-fills, and
`agent_hub.monitoring.capacity.measured`, which reads them per person and bucket - with exactly the answer of the
per-session read `measured_entities` on the same data, for every range, before and after the rollup pass reached the
newest buckets, and while the back-fill is still on its way (restartable, read per session until it reached the
window)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_encode, canonical, format_time
from agent_hub.monitoring import capacity, read
from agent_hub.monitoring.rollup import (
    COARSE_SECONDS,
    NEVER,
    backfill_coarse,
    backfill_usage,
    bucket_start,
    coarse_start,
    owned,
    owners,
    roll_up,
)
from tests.platform.hub.monitoring.support import Watch, insert_sample
from tests.platform.hub.orgs.support import new_id

RANGES = tuple(capacity.RANGES)


def sessions(watch: Watch, wg: str, owner: str, lifetimes: list[tuple[float, float | None]]) -> list[str]:
    """Sessions in `wg` for `owner`, each created and ended (None: still running) the given hours before the clock."""
    now = watch.now()
    found = []
    for created, ended in lifetimes:
        _, session = watch.session(watch.own, wg)
        watch.desk.execute(
            "UPDATE hub.session SET owner_id = %s, created_at = %s, ended_at = %s WHERE id = %s",
            owner,
            now - timedelta(hours=created),
            None if ended is None else now - timedelta(hours=ended),
            session,
        )
        found.append(session)
    return found


def rollups(watch: Watch, kind: str, entity: str, since: float, until: float, *, seed: int) -> None:
    """5-minute rollups of the entity every 5 minutes from `since` to `until` hours before the clock, with CPU averages
    that are no round numbers, 1 to 25 samples and some buckets without a CPU value."""
    now = bucket_start(watch.now())
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg,"
            " mem_used_bytes_avg, reachable, state)"
            " SELECT %s, %s, %s::timestamptz - g * interval '300 seconds', %s, 1 + (g + %s) %% 25,"
            " CASE WHEN (g + %s) %% 9 = 4 THEN NULL ELSE ((g * 0.173 + %s::numeric) %% 3.1)::real END, 1000, true,"
            " 'running' FROM generate_series(%s::int, %s::int) g",
            (
                kind,
                entity,
                now,
                watch.own.id,
                seed,
                seed,
                seed * 0.37,
                int(since * 12),
                int(until * 12),
            ),
        )


def folded(watch: Watch, workvm: str, session: str) -> None:
    """The totals of the work VM folded for the session (its raw samples are gone)."""
    now = watch.now()
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            "INSERT INTO hub.metric_total (entity_kind, entity_id, session_id, task_id, samples, measured_seconds,"
            " cpu_seconds, mem_seconds, first_at, last_at) SELECT 'workvm', %s, id, task_id, 1, 15, 15, 15, %s, %s"
            " FROM hub.session WHERE id = %s",
            (workvm, now - timedelta(days=90), now, session),
        )


def raw(watch: Watch, kind: str, entity: str, minutes: float, cpu: float | None, **options: Any) -> None:
    insert_sample(
        watch.hub, kind, entity, watch.now() - timedelta(minutes=minutes), watch.own.id, cpu_ratio=cpu, **options
    )


def rolled_to(watch: Watch, moment: datetime) -> None:
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET received_through = %s WHERE id = 1", moment)


def back_fill_coarse(watch: Watch) -> None:
    with watch.hub.pool.connection() as connection:
        while capacity.progress(connection)[1] != NEVER:
            with connection.transaction():
                backfill_coarse(connection, watch.now())


def back_fill_usage(watch: Watch, limit: int | None = None) -> int:
    """Run the back-fill of the runner usage until it is done (or `limit` steps); its steps."""
    steps = 0
    with watch.hub.pool.connection() as connection:
        while capacity.usage_progress(connection) != NEVER and (limit is None or steps < limit):
            with connection.transaction():
                backfill_usage(connection, watch.now())
            steps += 1
    return steps


def both(watch: Watch, user: str, range_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """The people of the range by the per-session read and by the read per person and bucket, on the same plan."""
    window = capacity.parse_window(range_id, watch.now())
    org = UUID(watch.mine.id)
    with watch.hub.pool.connection() as connection, connection.transaction():
        wgs = read.readable_wgs(connection, org, UUID(user))
        plan = capacity.usage_plan(window, watch.now(), *capacity.progress(connection))
        old = capacity.measured_entities(connection, org, wgs, window, plan)
        new = capacity.measured(connection, org, wgs, window, plan)
    return capacity.people_of(old, window.seconds), capacity.people_of(new, window.seconds)


def answer(watch: Watch, actor: Any, range_id: str) -> dict[str, Any]:
    response = actor.browser.get("/v1/monitoring/runner-usage", params={"org": watch.mine.id, "range": range_id})
    assert response.status_code == 200, response.text
    return dict(response.json())


def scene(watch: Watch) -> dict[str, list[str]]:
    """Sessions and work VMs of two people in two workgroups over 91 days: short and long lifetimes, one that paused
    for days, one measured only in the partial bucket of the rollup pass, work VMs found by their folded totals and by
    their raw samples, raw samples after the pass (also of a stopped work VM and without a CPU value), and a session of
    another organization."""
    admin, member = watch.admin.id, watch.member.id
    default, hidden = watch.mine.default_wg, watch.hidden
    found = {
        "admin": sessions(watch, default, admin, [(2000, 1990), (300, 250), (30, None), (2, None)]),
        "member": sessions(watch, default, member, [(1000, 900), (170, 160), (26, 20)]),
        "hidden": sessions(watch, hidden, member, [(400, None)]),
        "paused": sessions(watch, default, member, [(2100, None)]),
    }
    for seed, session in enumerate(found["admin"] + found["member"] + found["hidden"]):
        lifetime = watch.desk.rows("SELECT created_at, ended_at FROM hub.session WHERE id = %s", session)[0]
        start = (watch.now() - lifetime[0]).total_seconds() / 3600
        end = 0 if lifetime[1] is None else (watch.now() - lifetime[1]).total_seconds() / 3600
        rollups(watch, "session", session, max(end, 1 / 12), min(start, 2150), seed=seed)
    # measured 80 days ago and in the newest buckets only: paused over every shorter window
    rollups(watch, "session", found["paused"][0], 1910, 1920, seed=7)
    rollups(watch, "session", found["paused"][0], 0, 0.5, seed=8)
    # work VMs: one of an ended session found by its folded totals, one of a running session with raw samples
    rollups(watch, "workvm", "wvm-0a0a0a0a", 255, 290, seed=11)
    folded(watch, "wvm-0a0a0a0a", found["admin"][1])
    rollups(watch, "workvm", "wvm-0b0b0b0b", 1 / 12, 20, seed=12)
    folded(watch, "wvm-0b0b0b0b", found["admin"][2])
    for minute in range(0, 9, 1):
        raw(watch, "workvm", "wvm-0b0b0b0b", minute + 0.25, 1.5 + minute / 10, session_id=found["admin"][2])
        raw(watch, "session", found["admin"][3], minute + 0.5, 0.25 * minute)
    raw(watch, "workvm", "wvm-0c0c0c0c", 3, 2.0, session_id=found["member"][2], state="stopped")
    raw(watch, "workvm", "wvm-0d0d0d0d", 2, 0.75, session_id=found["hidden"][0])
    raw(watch, "session", found["member"][0], 2, None)
    _, foreign = watch.session(watch.shared, watch.other.default_wg, watch.other)
    rollups(watch, "session", foreign, 0, 30, seed=13)
    raw(watch, "session", foreign, 1, 3.0)
    return found


def test_both_statements_of_the_ownership_rule_name_the_same_sessions(watch: Watch) -> None:
    """#2752: `rollup.owners` (the read per session) and `rollup.owned` (the rollup pass) state one rule in two
    statements: a session is its own, a work VM belongs to the session of its newest raw sample, else to the one its
    totals were folded for, and an entity without a session row has none."""
    one, two = sessions(watch, watch.mine.default_wg, watch.admin.id, [(9, None), (9, None)])
    gone = new_id()
    # the newest sample decides, not the first one and not the totals
    raw(watch, "workvm", "wvm-00000001", 5, 1.0, session_id=one)
    raw(watch, "workvm", "wvm-00000001", 2, 1.0, session_id=two)
    folded(watch, "wvm-00000001", one)
    raw(watch, "workvm", "wvm-00000002", 2, 1.0, session_id=one)
    folded(watch, "wvm-00000003", two)
    # the newest sample names a session without a row: the totals do not stand in for it
    raw(watch, "workvm", "wvm-00000004", 2, 1.0, session_id=gone)
    folded(watch, "wvm-00000004", one)
    named = {
        ("session", one): one,
        ("session", two): two,
        ("workvm", "wvm-00000001"): two,
        ("workvm", "wvm-00000002"): one,
        ("workvm", "wvm-00000003"): two,
    }
    unnamed = [
        ("workvm", "wvm-00000004"),
        ("workvm", "wvm-00000005"),  # neither samples nor totals
        ("workvm", one),
        ("session", gone),
        ("session", "wvm-00000002"),
        ("session", f"{{{one}}}"),  # PostgreSQL reads it as the UUID, but it is not the ID's text
        ("device", one),
    ]
    entities = [*named, *unnamed]
    asked = "WITH c AS (SELECT * FROM unnest(%s::text[], %s::text[]) AS u (entity_kind, entity_id)) "
    params = ([kind for kind, _ in entities], [entity for _, entity in entities])
    with watch.hub.pool.connection() as connection:
        by_owners = connection.execute(asked + owners("c") + " ORDER BY 1, 2", params).fetchall()
        by_owned = connection.execute(
            f"{asked}SELECT c.entity_kind, c.entity_id, s.session_id, s.task_id FROM c{owned('c')} ORDER BY 1, 2",
            params,
        ).fetchall()
        task = dict(connection.execute("SELECT id::text, task_id FROM hub.session").fetchall())
    assert by_owned == by_owners
    assert {(kind, entity): (str(session), its) for kind, entity, session, its in by_owners} == {
        entity: (session, task[session]) for entity, session in named.items()
    }
    assert len(by_owners) == len(named)


def test_the_read_per_person_equals_the_read_per_session(watch: Watch) -> None:
    """Every range, for a caller who reads both workgroups and one who reads only one, with the rollup pass ten minutes
    and three hours back: the same people with the same figures, bit for bit, also through the hub."""
    scene(watch)
    back_fill_coarse(watch)
    back_fill_usage(watch)
    for moment in (bucket_start(watch.now()) - timedelta(minutes=10), bucket_start(watch.now()) - timedelta(hours=3)):
        rolled_to(watch, moment)
        for range_id in RANGES:
            for user in (watch.admin, watch.member):
                old, new = both(watch, user.id, range_id)
                assert new == old, (range_id, user.id, moment)
                body = answer(watch, user, range_id)
                assert {"people": body["people"], "total": body["total"]} == old
                # the pass 10 minutes back, as production runs: nothing pending in any range, also in `30d` and
                # `90d`, whose window ends hours after the clock (Review 2 of #1437)
                if moment > bucket_start(watch.now()) - timedelta(hours=1):
                    assert body["pending"] is None, range_id
        old_90, _ = both(watch, watch.admin.id, "90d")
        assert {person["user_id"] for person in old_90["people"]} == {watch.admin.id, watch.member.id}
        assert old_90["total"]["workvms"] >= 2
    # the paused session counts in 90 days, not in 24 hours with the pass 3 hours back
    old_24, _ = both(watch, watch.member.id, "24h")
    old_90, _ = both(watch, watch.member.id, "90d")
    member_24 = next(person for person in old_24["people"] if person["user_id"] == watch.member.id)
    member_90 = next(person for person in old_90["people"] if person["user_id"] == watch.member.id)
    assert member_90["sessions"] > member_24["sessions"]


def test_the_rollup_pass_keeps_the_runner_usage(watch: Watch) -> None:
    """The pass merges the buckets of the samples it received into `runner_usage_entity` and recomputes their
    two-hour sums - equal to the read per session afterwards; an entity without a session row and a bucket without a
    CPU value count for nobody."""
    admin = watch.admin.id
    (session,) = sessions(watch, watch.mine.default_wg, admin, [(30, None)])
    # measured the day before (26 hours back), back-filled: one entity whose last bucket lies on that day
    rollups(watch, "session", session, 26, 26, seed=3)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())  # the first pass: the back-fills start
    back_fill_coarse(watch)
    back_fill_usage(watch)
    now = watch.now()
    today, yesterday = now.date(), (now - timedelta(hours=26)).date()
    days = "SELECT day, entity_kind, entities FROM hub.runner_usage_last ORDER BY day, entity_kind"
    assert watch.desk.rows(days) == [(yesterday, "session", 1)]
    for minute in range(0, 20, 2):
        raw(watch, "session", session, 30 + minute, 1.25)
        raw(watch, "workvm", "wvm-0e0e0e0e", 30 + minute, 0.5, session_id=session)
    raw(watch, "session", session, 70, None)
    # a work VM whose session has no row: nobody's
    raw(watch, "workvm", "wvm-0f0f0f0f", 31, 0.5, session_id="01930014-0000-7000-8000-0000000000ee")
    with watch.hub.pool.connection() as connection:
        result = roll_up(connection, now)
    assert result.usage >= 2
    assert result.usage_backfilled == 0
    # the session moved to today, the work VM came new
    assert watch.desk.rows(days) == [(yesterday, "session", 0), (today, "session", 1), (today, "workvm", 1)]
    entities = watch.desk.rows(
        "SELECT entity_kind, entity_id, session_id::text, owner_id::text, wg_id::text, first_at, last_at"
        " FROM hub.runner_usage_entity ORDER BY entity_kind"
    )
    assert [row[:5] for row in entities] == [
        ("session", session, session, admin, watch.mine.default_wg),
        ("workvm", "wvm-0e0e0e0e", session, admin, watch.mine.default_wg),
    ]
    assert entities[0][5] == bucket_start(now - timedelta(hours=26))
    assert entities[0][6] == bucket_start(now - timedelta(minutes=30))
    assert entities[1][5] == bucket_start(now - timedelta(minutes=48))
    sums = watch.desk.rows(
        "SELECT entity_kind, sum(core_seconds), sum(cpu_seconds) FROM hub.runner_usage_2h GROUP BY 1 ORDER BY 1"
    )
    rolled = watch.desk.rows(
        "SELECT entity_kind, sum(cpu_core_seconds), sum(cpu_seconds) FROM hub.metric_rollup_2h"
        " WHERE entity_id IN (%s, 'wvm-0e0e0e0e') GROUP BY 1 ORDER BY 1",
        session,
    )
    assert sums == rolled
    day_sums = watch.desk.rows(
        "SELECT entity_kind, sum(core_seconds), sum(cpu_seconds) FROM hub.runner_usage_day GROUP BY 1 ORDER BY 1"
    )
    assert day_sums == sums
    for range_id in ("1h", "5h", "24h"):
        old, new = both(watch, admin, range_id)
        assert new == old
    assert old["total"]["sessions"] == 1
    assert old["total"]["workvms"] == 1


def test_the_back_fill_is_bounded_restartable_and_read_per_session_until_it_reached_the_window(
    watch: Watch,
) -> None:
    """The back-fill waits for the two-hour rollups, goes back two days per step, keeps nothing of a step that did not
    commit, and the route reads per session until it reached the window - with the same answer all along."""
    scene(watch)
    rolled_to(watch, bucket_start(watch.now()) - timedelta(minutes=10))
    # before the two-hour rollups are complete there: nothing
    with watch.hub.pool.connection() as connection, connection.transaction():
        assert backfill_usage(connection, watch.now()) == 0
        assert capacity.usage_progress(connection) is None
    expected = {range_id: answer(watch, watch.admin, range_id) for range_id in RANGES}
    back_fill_coarse(watch)
    assert back_fill_usage(watch, limit=2) == 2
    with watch.hub.pool.connection() as connection:
        bound = capacity.usage_progress(connection)
        assert bound == coarse_start(watch.now()) + timedelta(seconds=COARSE_SECONDS) - timedelta(days=4)
        # a step whose transaction does not commit leaves the bound and the rows as they were
        rows = connection.execute("SELECT count(*) FROM hub.runner_usage_entity").fetchone()
        with connection.transaction(force_rollback=True):
            assert backfill_usage(connection, watch.now()) > 0
        assert capacity.usage_progress(connection) == bound
        assert connection.execute("SELECT count(*) FROM hub.runner_usage_entity").fetchone() == rows
    # the short ranges read the tables already, the long ones still per session: the same answers
    assert {range_id: answer(watch, watch.admin, range_id) for range_id in RANGES} == expected
    assert back_fill_usage(watch) >= 30
    with watch.hub.pool.connection() as connection, connection.transaction():
        assert backfill_usage(connection, watch.now()) == 0
    assert {range_id: answer(watch, watch.admin, range_id) for range_id in RANGES} == expected
    # a second run of the whole back-fill changes nothing
    tables = ("runner_usage_entity", "runner_usage_last", "runner_usage_2h", "runner_usage_day")
    # every day row holds the sums of the two-hour rows of its day
    assert watch.desk.rows(
        "SELECT wg_id, (ts AT TIME ZONE 'UTC')::date, owner_id, entity_kind, sum(core_seconds), sum(cpu_seconds)"
        " FROM hub.runner_usage_2h GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4"
    ) == watch.desk.rows("SELECT * FROM hub.runner_usage_day ORDER BY 1, 2, 3, 4")
    before = {table: watch.desk.rows(f"SELECT * FROM hub.{table} ORDER BY 1, 2, 3, 4") for table in tables}
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET usage_before = NULL WHERE id = 1")
    back_fill_usage(watch)
    assert {table: watch.desk.rows(f"SELECT * FROM hub.{table} ORDER BY 1, 2, 3, 4") for table in tables} == before
    # every entity on the day of its last bucket, once
    assert watch.desk.rows(
        "SELECT wg_id, (last_at AT TIME ZONE 'UTC')::date, owner_id, entity_kind, count(*) FROM hub.runner_usage_entity"
        " GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4"
    ) == watch.desk.rows(
        "SELECT wg_id, day, owner_id, entity_kind, entities FROM hub.runner_usage_last WHERE entities <> 0"
        " ORDER BY 1, 2, 3, 4"
    )


@pytest.mark.parametrize("rolled", [None, "inside"])
def test_the_raw_part_counts_a_work_vm_by_the_cores_of_its_guest(watch: Watch, rolled: str | None) -> None:
    """The raw part of both reads (`_RAW_CORE`, `_RAW_SECONDS`): a work VM without a host value counts the guest's busy
    share times its vCPUs (`rollup.cores`), a host value wins over the guest's, and a sample with neither adds no
    core-seconds and no seconds - per session and per person alike, also through the hub."""
    (session,) = sessions(watch, watch.mine.default_wg, watch.admin.id, [(3, None)])
    guest = {"session_id": session, "cpus": 4, "cpu_probe": "ok"}
    for minute in range(0, 50, 5):
        raw(watch, "session", session, minute + 1, 1.0)
        raw(watch, "workvm", "wvm-1a1a1a1a", minute + 1, None, cpu_busy_ratio=0.5, **guest)
        raw(watch, "workvm", "wvm-1b1b1b1b", minute + 1, 3.0, cpu_busy_ratio=0.5, **guest)
        raw(watch, "workvm", "wvm-1c1c1c1c", minute + 1, None, cpu_busy_ratio=None, **guest)
    rolled_to(watch, NEVER if rolled is None else watch.now() - timedelta(hours=2))
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET usage_before = %s, coarse_before = %s", NEVER, NEVER)
    old, new = both(watch, watch.admin.id, "1h")
    assert new == old
    (person,) = old["people"]
    # 10 samples of 15 s each: the session at 1 core, the work VMs at 2 (guest) and 3 (host) cores
    assert person["session_core_seconds"] == pytest.approx(10 * 15 * 1.0)
    assert person["workvm_core_seconds"] == pytest.approx(10 * 15 * (2.0 + 3.0))
    assert person["measured_seconds"] == 3 * 10 * 15
    assert answer(watch, watch.admin, "1h")["people"] == old["people"]


@pytest.mark.parametrize("rolled", [None, "lagging"])
def test_a_raw_part_longer_than_an_hour_is_pending(watch: Watch, rolled: str | None) -> None:
    """The rollup pass never ran, or it stalled 3 hours back, over a `5h` window (hub-call-inventory V34): the raw
    samples are read for the window's newest hour only (`RAW_SPAN`); the span between the bucket the pass reached and
    that hour counts nothing and is named as `pending` - per session and per person alike, through the hub too - and a
    work VM with samples only in that span is neither counted nor found."""
    (session,) = sessions(watch, watch.mine.default_wg, watch.admin.id, [(6, None)])
    guest = {"session_id": session, "cpus": 4, "cpu_probe": "ok"}
    for minute in range(0, 280, 5):
        raw(watch, "session", session, minute + 1, 1.0)
        raw(watch, "workvm", "wvm-2b2b2b2b", minute + 1, None, cpu_busy_ratio=0.5, **guest)
    raw(watch, "workvm", "wvm-2c2c2c2c", 150, 3.0, **guest)  # only in the pending span
    reached = None if rolled is None else bucket_start(watch.now() - timedelta(hours=3))
    rolled_to(watch, NEVER if reached is None else reached)
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET usage_before = %s, coarse_before = %s", NEVER, NEVER)
    window = capacity.parse_window("5h", watch.now())
    raw_from = window.end - timedelta(seconds=capacity.RAW_SPAN)
    # the samples of the newest hour, each of 15 s
    newest = sum(1 for minute in range(0, 280, 5) if watch.now() - timedelta(minutes=minute + 1) >= raw_from)
    old, new = both(watch, watch.admin.id, "5h")
    assert new == old
    (person,) = old["people"]
    assert person["session_core_seconds"] == pytest.approx(newest * 15 * 1.0)
    assert person["workvm_core_seconds"] == pytest.approx(newest * 15 * 2.0)
    assert (person["sessions"], person["workvms"], person["measured_seconds"]) == (1, 1, 2 * newest * 15)
    body = answer(watch, watch.admin, "5h")
    assert body["people"] == old["people"]
    assert body["pending"] == {"from": format_time(reached or window.start), "to": format_time(raw_from)}
    # a raw part within the newest hour is read whole: nothing pending
    assert answer(watch, watch.admin, "1h")["pending"] is None


@pytest.mark.parametrize("rolled", [None, "inside"])
def test_a_window_without_a_rolled_up_part_reads_the_raw_samples(watch: Watch, rolled: str | None) -> None:
    """The rollup pass before the window (or never run): the whole window from the raw samples, the counts too."""
    (session,) = sessions(watch, watch.mine.default_wg, watch.admin.id, [(3, None)])
    for minute in range(0, 50, 5):
        raw(watch, "session", session, minute + 1, 1.0)
    rolled_to(watch, NEVER if rolled is None else watch.now() - timedelta(hours=2))
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET usage_before = %s, coarse_before = %s", NEVER, NEVER)
    old, new = both(watch, watch.admin.id, "1h")
    assert new == old
    assert old["total"]["sessions"] == 1


def test_the_people_page_by_page_with_the_total_of_everybody(watch: Watch) -> None:
    """The pages hold every person once in the order of the whole answer; `total` counts everybody on each."""
    scene(watch)
    whole = answer(watch, watch.admin, "30d")
    assert len(whole["people"]) == whole["total"]["people"] == 2
    assert "next_before" not in whole

    def page(**params: str) -> dict[str, Any]:
        response = watch.admin.browser.get(
            "/v1/monitoring/runner-usage", params={"org": watch.mine.id, "range": "30d", **params}
        )
        assert response.status_code == 200, response.text
        return dict(response.json())

    first = page(limit="1")
    last = page(limit="1", before=first["next_before"])
    assert [*first["people"], *last["people"]] == whole["people"]
    assert (first["total"], last["total"]) == (whole["total"], whole["total"])
    assert last["next_before"] is None
    assert page(limit="10") == {**whole, "next_before": None}
    # without `limit` a page has the default size
    assert page(before=first["next_before"]) == last


def test_the_page_of_the_people_orders_equal_figures_by_the_user() -> None:
    first, second = sorted((new_id(), new_id()))
    people: list[dict[str, Any]] = [
        {"user_id": user, "core_seconds": used} for user, used in ((new_id(), 0.1 + 0.2), (first, 0.1), (second, 0.1))
    ]
    usage: dict[str, Any] = {"people": people, "total": {"people": 3}}
    seen: list[dict[str, Any]] = []
    before: str | None = None
    for _ in people:
        parsed = capacity.parse_page(before, "1")
        assert parsed is not None
        found = capacity.people_page(usage, parsed)
        seen += found["people"]
        before = found["next_before"]
    assert (seen, before) == (people, None)
    assert capacity.parse_page(None, None) is None


@pytest.mark.parametrize(
    "before",
    [
        "",
        "x",
        b64u_encode(b"[]"),
        # an integer beyond the floats: `float` raises `OverflowError`
        b64u_encode(b'{"core_seconds":' + b"9" * 400 + b',"id":"01930014-0000-7000-8000-000000000011"}'),
        b64u_encode(canonical({"core_seconds": "9" * 400, "id": "01930014-0000-7000-8000-000000000011"})),
        b64u_encode(canonical({"core_seconds": "1.0"})),
        b64u_encode(canonical({"core_seconds": 1, "id": "01930014-0000-7000-8000-000000000011"})),
        b64u_encode(canonical({"core_seconds": "nan", "id": "01930014-0000-7000-8000-000000000011"})),
        b64u_encode(canonical({"core_seconds": "1.0", "id": "someone"})),
        b64u_encode(canonical({"core_seconds": "1.0", "id": 7})),
        pytest.param(b64u_encode(b"[" * 12000), id="nested deeper than the decoder reads"),
        pytest.param("A" * 257, id="longer than the contract"),
    ],
)
def test_a_malformed_cursor_of_the_people_is_refused(watch: Watch, before: str) -> None:
    params = {"org": watch.mine.id, "range": "1h", "before": before}
    url = "/v1/monitoring/runner-usage"
    response = watch.admin.browser.get(url, params=params, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert response.json()["detail"]["pointers"] == ["/before"]


@pytest.mark.parametrize(
    "limit", ["", "0", "01", "201", "x", pytest.param("1" * 4301, id="more digits than Python converts")]
)
def test_a_malformed_limit_of_the_people_is_refused(watch: Watch, limit: str) -> None:
    params = {"org": watch.mine.id, "range": "1h", "limit": limit}
    url = "/v1/monitoring/runner-usage"
    response = watch.admin.browser.get(url, params=params, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
