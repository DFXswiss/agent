"""U-HUB-monitoring (the used device capacity per hour, 08-monitoring.md section 6.3a, ADR-1291): the table
`runner_usage_hour` that the rollup pass keeps and back-fills - per hour exactly the sums the two-hour table
`runner_usage_2h` holds, a CI VM (`hub.ci_vm`) as its own kind - and `GET /v1/monitoring/runner-hours`, which reads it:
per hour everybody's core-seconds, one line per person (the first three and the rest beyond four) and one per kind,
each adding up to the hours, nothing before the back-fill's bound."""

from __future__ import annotations

import math
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.monitoring import capacity, rollup, runner_hours
from agent_hub.monitoring.rollup import (
    NEVER,
    backfill_hours,
    bucket_start,
    hour_start,
    roll_up,
)
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_runner_usage import (
    RANGES,
    back_fill_coarse,
    back_fill_usage,
    folded,
    raw,
    rolled_to,
    rollups,
    scene,
    sessions,
)
from tests.platform.hub.orgs.support import new_id

ROUTE = "/v1/monitoring/runner-hours"


def back_fill_hours(watch: Watch, limit: int | None = None) -> int:
    """Run the back-fill of the hours until it is done (or `limit` steps); its steps."""
    steps = 0
    with watch.hub.pool.connection() as connection:
        while runner_hours.hours_progress(connection) != NEVER and (limit is None or steps < limit):
            with connection.transaction():
                backfill_hours(connection, watch.now())
            steps += 1
    return steps


def everything(watch: Watch) -> None:
    back_fill_coarse(watch)
    back_fill_usage(watch)
    back_fill_hours(watch)


def answer(watch: Watch, actor: Any, range_id: str, *, org: str | None = None) -> dict[str, Any]:
    response = actor.browser.get(ROUTE, params={"org": org or watch.mine.id, "range": range_id})
    assert response.status_code == 200, response.text
    return dict(response.json())


def column(lines: list[list[float | None]], index: int) -> float | None:
    values = [line[index] for line in lines]
    return None if values[0] is None else math.fsum(value for value in values if value is not None)


def assert_adds_up(body: dict[str, Any]) -> None:
    """Every split adds up to the hours, and the hours to the total (to the rounding of a float sum)."""
    hours = [hour["core_seconds"] for hour in body["hours"]]
    people = [person["core_seconds"] for person in body["people"]]
    if body["people_rest"] is not None:
        people.append(body["people_rest"]["core_seconds"])
    kinds = [kind["core_seconds"] for kind in body["kinds"]]
    for index, value in enumerate(hours):
        if value is None:
            assert column(kinds, index) is None
            assert not people or column(people, index) is None
            continue
        assert column(kinds, index) == pytest.approx(value, rel=1e-12, abs=1e-9)
        if people:
            assert column(people, index) == pytest.approx(value, rel=1e-12, abs=1e-9)
    if body["total"] is not None:
        assert math.fsum(value for value in hours if value is not None) == pytest.approx(body["total"])
    for line in body["people"] + body["kinds"] + ([body["people_rest"]] if body["people_rest"] else []):
        if line["total"] is not None:
            assert math.fsum(v for v in line["core_seconds"] if v is not None) == pytest.approx(line["total"])


def test_the_hours_hold_exactly_the_two_hour_sums_and_the_route_adds_up(watch: Watch) -> None:
    """After the back-fill every two-hour bucket of `runner_usage_2h` equals the sum of its hours, bit for bit; every
    range answers every hour of its window with the splits adding up, for the admin (both workgroups) and the member
    (one), and nothing of another organization."""
    scene(watch)
    rolled_to(watch, bucket_start(watch.now()) - timedelta(minutes=10))
    everything(watch)
    by_bucket = watch.desk.rows(
        "SELECT wg_id, to_timestamp(floor(extract(epoch FROM ts) / 7200) * 7200), owner_id,"
        " CASE kind WHEN 'session' THEN 'session' ELSE 'workvm' END, sum(core_seconds) FROM hub.runner_usage_hour"
        " GROUP BY 1, 2, 3, 4 HAVING sum(core_seconds) > 0 ORDER BY 1, 2, 3, 4"
    )
    assert by_bucket
    assert by_bucket == watch.desk.rows(
        "SELECT wg_id, ts, owner_id, entity_kind, core_seconds FROM hub.runner_usage_2h WHERE core_seconds > 0"
        " ORDER BY 1, 2, 3, 4"
    )
    # every kind row holds the sum of its hour's rows of the people
    assert watch.desk.rows(
        "SELECT wg_id, ts, kind, sum(core_seconds) FROM hub.runner_usage_hour GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
    ) == watch.desk.rows("SELECT * FROM hub.runner_usage_hour_kind ORDER BY 1, 2, 3")
    assert_person_hours(watch)
    # every person's day holds the sum of its hours
    assert watch.desk.rows(
        "SELECT wg_id, (ts AT TIME ZONE 'UTC')::date, owner_id, sum(core_seconds) FROM hub.runner_usage_hour"
        " GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
    ) == watch.desk.rows("SELECT * FROM hub.runner_usage_person_day ORDER BY 1, 2, 3")
    for range_id in RANGES:
        window = capacity.parse_window(range_id, watch.now())
        for user in (watch.admin, watch.member):
            body = answer(watch, user, range_id)
            since = hour_start(window.start)
            assert body["since"] == since.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            assert len(body["hours"]) == math.ceil((window.end - since) / timedelta(hours=1))
            assert body["complete_from"] == body["since"]
            assert [kind["kind"] for kind in body["kinds"]] == ["session", "workvm", "ci", "test_run"]
            assert_adds_up(body)
    # the admin reads both workgroups, the member only the default one: the member's 90 days are less
    admin, member = answer(watch, watch.admin, "90d"), answer(watch, watch.member, "90d")
    assert {person["user_id"] for person in admin["people"]} == {watch.admin.id, watch.member.id}
    assert member["total"] < admin["total"]
    # the totals of the 90 days are those of the hour table over the window's hours
    window = capacity.parse_window("90d", watch.now())
    (expected,) = watch.desk.rows(
        "SELECT sum(core_seconds)::float8 FROM hub.runner_usage_hour WHERE wg_id = ANY(%s::uuid[])"
        " AND ts >= %s AND ts < %s",
        [watch.mine.default_wg, watch.hidden],
        hour_start(window.start),
        window.end,
    )[0]
    assert admin["total"] == pytest.approx(expected)


def assert_person_hours(watch: Watch) -> None:
    """Every person's hour of `runner_usage_person_hour` holds the sum of the person's rows of the hour over the kinds
    (`rollup.PERSON_HOURS_FILL` of the pass and of the back-fill), one row per key of the hours."""
    found = watch.desk.rows("SELECT * FROM hub.runner_usage_person_hour ORDER BY 1, 2, 3")
    assert found
    assert (
        watch.desk.rows(
            "SELECT wg_id, ts, owner_id, sum(core_seconds) FROM hub.runner_usage_hour GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
        )
        == found
    )


@pytest.mark.parametrize(
    "since",
    [
        datetime(2026, 11, 21, 0, tzinfo=UTC),
        datetime(2026, 11, 21, 23, tzinfo=UTC),
        datetime(2028, 2, 28, 17, tzinfo=UTC),  # across a leap day
        datetime(2026, 12, 31, 22, tzinfo=UTC),  # across the year's end
    ],
)
def test_the_hours_are_named_by_the_hub_time_of_their_start(since: datetime) -> None:
    """`runner_hours._starts` names each hour of the answer as `format_time` names its start, the day's part formatted
    once per day: no hour, part of a day, a whole day, past a day's end and the 90 days of the longest range."""
    for count in (0, 1, 3, 24, 25, 2160):
        assert runner_hours._starts(since, count) == [
            format_time(since + index * runner_hours.HOUR) for index in range(count)
        ]


KINDS_SQL = "SELECT kind, sum(core_seconds) > 0 FROM hub.runner_usage_hour GROUP BY 1 ORDER BY 1"


def ci_scene(watch: Watch) -> str:
    """A session and its work VM measured over the last 20 minutes and rolled up, the VM not known as a CI VM yet."""
    (session,) = sessions(watch, watch.mine.default_wg, watch.admin.id, [(3, None)])
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())  # the first pass: the back-fills start
    everything(watch)
    for minute in range(0, 20, 2):
        raw(watch, "session", session, minute + 1, 1.25)
        raw(watch, "workvm", "wvm-0c1c1c1c", minute + 1, 2.0, session_id=session)
    with watch.hub.pool.connection() as connection:
        assert roll_up(connection, watch.now()).hours >= 2
    assert watch.desk.rows(KINDS_SQL) == [("session", True), ("workvm", True)]
    return session


def assert_moved_to_ci(watch: Watch) -> None:
    """The VM's core-seconds are CI's now, its old key kept with 0 (no row deleted), and every split adds up."""
    assert watch.desk.rows(KINDS_SQL) == [("ci", True), ("session", True), ("workvm", False)]
    body = answer(watch, watch.admin, "1h")
    found = {kind["kind"]: kind["total"] for kind in body["kinds"]}
    assert found["workvm"] == 0
    assert found["ci"] > 0
    assert found["session"] > 0
    assert_adds_up(body)
    assert watch.desk.rows(
        "SELECT wg_id, ts, kind, sum(core_seconds) FROM hub.runner_usage_hour GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
    ) == watch.desk.rows("SELECT * FROM hub.runner_usage_hour_kind ORDER BY 1, 2, 3")
    assert_person_hours(watch)


def test_a_ci_vm_known_late_moves_to_ci_on_the_next_pass_without_a_new_sample(watch: Watch) -> None:
    """A work VM that `hub.ci_vm` names counts as `ci`: one whose first `runtime` item reaches `reservation_counter`
    after the last pass of its hours, with no sample since, is taken into `hub.ci_vm` by the next pass, which moves it
    from `workvm` to `ci` by recomputing every hour of its rollups; a pass after that adds nothing."""
    session = ci_scene(watch)
    # what the handler of the `runtime` item counts (`agent_hub.consumption.outbox.record_reservation`)
    watch.desk.execute(
        "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
        " VALUES (%s, 'wvm-0c1c1c1c', 'ci', 'held', 0, 60000)",
        session,
    )
    with watch.hub.pool.connection() as connection:
        assert roll_up(connection, watch.now()).hours >= 3
    assert watch.desk.rows("SELECT vm_id, session_id::text FROM hub.ci_vm") == [("wvm-0c1c1c1c", session)]
    assert_moved_to_ci(watch)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
    assert watch.desk.rows("SELECT count(*) FROM hub.ci_vm") == [(1,)]
    assert_moved_to_ci(watch)


PASS_TABLES = (
    "metric_sample",
    "metric_sample_removed",
    "metric_rollup",
    "metric_rollup_2h",
    "device_capacity_step",
    "runner_usage_entity",
    "runner_usage_last",
    "runner_usage_2h",
    "runner_usage_day",
    "runner_usage_hour",
    "runner_usage_hour_kind",
    "runner_usage_person_hour",
    "runner_usage_person_day",
    "metric_total",
    "reservation_counter",
    "cost_hour",
    "ci_vm",
)
"""Every table a rollup pass writes, but its cursor and the archive of the rollups (90 days)."""
OF_THE_RUN = ["received_through", "recorded_at", "removed_at", "removed_seq"]
"""The columns that hold the database's clock at the pass, or the archive's running number, which no rollback resets."""


def pass_scene(watch: Watch) -> None:
    """The scene with CI VMs named late and raw samples past their retention: those of a session without a rollup there
    yet, whose egress the fold takes, of a work VM whose rollups there are complete, and of the device."""
    found = scene(watch)
    for minute in range(0, 60, 7):
        raw(watch, "session", found["admin"][3], 8 * 60 + minute, 0.5, net_tx_bytes=9000 - minute * 100)
        raw(watch, "workvm", "wvm-0b0b0b0b", 8 * 60 + minute, 0.75, session_id=found["admin"][2])
        raw(watch, "device", watch.own.id, 8 * 60 + minute, 0.25)
    for number, session in enumerate(found["admin"] + found["member"]):
        watch.desk.execute(
            "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
            " VALUES (%s, %s, 'ci', 'vcpu', 1, 5), (%s, %s, 'ci', 'memory', 1, 5)",
            session,
            "wvm-0b0b0b0b" if session == found["admin"][2] else f"wvm-1000000{number}",
            session,
            "wvm-0b0b0b0b" if session == found["admin"][2] else f"wvm-1000000{number}",
        )


ROWS_BLOCKS = 25
"""The blocks of a table one statement of `rows_of` reads: the scene's rollups in one statement took 108.6 ms on a test
VM with 2 cores, and every statement on the hub's connection has the maximum, the test's own as well."""


def rows_of(connection: Any, tables: tuple[str, ...]) -> dict[str, list[str]]:
    """Every row of `tables` without `OF_THE_RUN`, in one order. The core-seconds of `metric_total` are a sum of floats
    whose last bits depend on the order of adding, so they are taken to a millionth."""
    rounded = " || jsonb_build_object('cpu_core_seconds', round(t.cpu_core_seconds::numeric, 6))"
    found: dict[str, list[str]] = {}
    for table in tables:
        (blocks,) = connection.execute(
            "SELECT pg_relation_size(%s::regclass) / current_setting('block_size')::int", (f"hub.{table}",)
        ).fetchone()
        rows: list[str] = []
        for block in range(0, blocks, ROWS_BLOCKS):
            part = connection.execute(
                f"SELECT ((to_jsonb(t) - %s::text[]){rounded if table == 'metric_total' else ''})::text"
                f" FROM hub.{table} t WHERE t.ctid >= %s::tid AND t.ctid < %s::tid",
                (OF_THE_RUN, f"({block},0)", f"({block + ROWS_BLOCKS},0)"),
            ).fetchall()
            rows += [row[0] for row in part]
        found[table] = sorted(rows)
    return found


def test_a_pass_in_small_steps_writes_what_one_in_large_steps_writes(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2752: where a statement's chunk, slice, page or hours end changes nothing: three passes (two days of the
    back-fills each) over `pass_scene` write the same rows to every table with the smallest steps as with the usual
    ones."""
    pass_scene(watch)

    def passes() -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
        """What three passes answer and the rows they leave, rolled back."""
        with watch.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
            done = [asdict(roll_up(connection, watch.now())) for _ in range(3)]
            rows = rows_of(connection, PASS_TABLES)
        for figures in done:
            figures.pop("usage")  # an entity touched in two buckets counts once per chunk that holds one of them
        return done, rows

    done, rows = passes()
    assert done[0]["samples_pruned"] >= 27
    assert done[0]["folded"] > 0
    assert [table for table in PASS_TABLES if not rows[table]] == []  # nothing is compared empty
    steps = {"CHUNK": 2, "SLICE_ROWS": 3, "FOLD_ROWS": 50, "PRUNE_CHUNK": 2, "CI_PAGE": 2, "HOURS_CHUNK": 1}
    for name, value in steps.items():
        monkeypatch.setattr(rollup, name, value)
    small, small_rows = passes()
    assert small == done
    assert [table for table in PASS_TABLES if small_rows[table] != rows[table]] == []


def test_a_backlog_of_the_fold_goes_in_steps_and_the_raw_samples_wait_for_it(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2752: a pass folds at most about `FOLD_BATCH` rollups. The passes that fold the history step by step leave the
    totals, the egress and the raw samples one pass leaves, and no raw sample goes before its bucket was folded."""
    pass_scene(watch)
    tables = ("metric_total", "reservation_counter", "cost_hour", "metric_sample", "metric_sample_removed")
    through = "SELECT folded_through FROM hub.metric_rollup_cursor"

    def passes() -> tuple[list[rollup.RollupPass], dict[str, list[str]]]:
        """The passes until the fold reached the raw retention's edge, and the rows they leave, rolled back."""
        done: list[rollup.RollupPass] = []
        edge = bucket_start(watch.now() - rollup.RAW_RETENTION)
        with watch.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
            while not done or connection.execute(through).fetchone() != (edge,):
                done.append(roll_up(connection, watch.now()))
                assert len(done) < 50, "the fold must end"
            return done, rows_of(connection, tables)

    done, rows = passes()
    assert len(done) == 1
    monkeypatch.setattr(rollup, "FOLD_ROWS", 50)
    monkeypatch.setattr(rollup, "FOLD_BATCH", 500)
    steps, step_rows = passes()
    assert len(steps) > 3
    assert steps[0].samples_pruned == 0  # the oldest rollups come first, so these samples are not folded yet
    assert sum(step.samples_pruned for step in steps) == done[0].samples_pruned
    assert [table for table in tables if step_rows[table] != rows[table]] == []


def test_an_expired_rollup_stays_until_the_fold_took_it(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """#2752: a pass prunes the rollups past `ROLLUP_RETENTION` only up to what it folded. Over a backlog of expired
    ones each pass deletes no more than the passes took into the totals, so many passes leave the totals, the live
    rollups and the archive one pass leaves; pruned by the retention alone, the rest would be missing in the totals."""
    (session,) = sessions(watch, watch.mine.default_wg, watch.admin.id, [(2175, None)])
    rollups(watch, "session", session, 2155, 2170, seed=5)  # the retention ends 2,160 hours back
    expired = watch.desk.rows(
        "SELECT count(*) FROM hub.metric_rollup WHERE ts < %s", watch.now() - rollup.ROLLUP_RETENTION
    )[0][0]
    assert expired > 100
    tables = ("metric_total", "metric_rollup", "metric_rollup_removed")
    not_folded = (
        "SELECT count(*) FROM hub.metric_rollup_removed r JOIN hub.metric_rollup_cursor c ON r.ts >= c.folded_through"
    )

    def passes() -> tuple[list[rollup.RollupPass], dict[str, list[str]]]:
        """The passes until the fold reached the raw retention's edge, and the rows they leave, rolled back."""
        done: list[rollup.RollupPass] = []
        edge = bucket_start(watch.now() - rollup.RAW_RETENTION)
        through = None
        with watch.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
            while through != (edge,):
                done.append(roll_up(connection, watch.now()))
                assert len(done) < 50, "the fold must end"
                assert connection.execute(not_folded).fetchone() == (0,)
                through = connection.execute("SELECT folded_through FROM hub.metric_rollup_cursor").fetchone()
            return done, rows_of(connection, tables)

    done, rows = passes()
    assert [one.rollups_pruned for one in done] == [expired]
    assert [table for table in tables if not rows[table]] == []  # nothing is compared empty
    monkeypatch.setattr(rollup, "FOLD_ROWS", 20)
    monkeypatch.setattr(rollup, "FOLD_BATCH", 40)
    steps, step_rows = passes()
    assert 0 < steps[0].rollups_pruned < expired
    assert sum(step.rollups_pruned for step in steps) == expired
    assert [table for table in tables if step_rows[table] != rows[table]] == []


def test_the_back_fill_moves_a_ci_vm_known_since_and_counts_it_once(watch: Watch) -> None:
    """An hour written live while the VM counted as a work VM, the VM known as a CI VM since (as the migration records
    the earlier ones: `recorded_at` the epoch, so no pass recomputes it), then the back-fill passes that hour: the
    VM's core-seconds move to CI and the old key is kept with 0, never counted twice."""
    session = ci_scene(watch)
    watch.desk.execute(
        "INSERT INTO hub.ci_vm (vm_id, session_id, recorded_at) VALUES ('wvm-0c1c1c1c', %s, '1970-01-01T00:00:00Z')",
        session,
    )
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET hours_before = NULL WHERE id = 1")
    back_fill_hours(watch)
    assert_moved_to_ci(watch)


def test_a_work_vm_with_the_id_of_a_ci_vm_of_another_session_stays_a_work_vm(watch: Watch) -> None:
    """`hub.ci_vm` names a CI VM with its session: a work VM of another session that drew the same random ID counts
    as a work VM."""
    ci_scene(watch)
    (other,) = sessions(watch, watch.mine.default_wg, watch.admin.id, [(3, None)])
    watch.desk.execute(
        "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
        " VALUES (%s, 'wvm-0c1c1c1c', 'ci', 'held', 0, 60000)",
        other,
    )
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
    assert watch.desk.rows("SELECT vm_id, session_id::text FROM hub.ci_vm") == [("wvm-0c1c1c1c", other)]
    assert watch.desk.rows(KINDS_SQL) == [("session", True), ("workvm", True)]


def test_two_ci_vms_with_one_id_are_both_recorded(watch: Watch) -> None:
    """A CI VM that drew the random ID of an earlier CI VM of another session is a CI VM of its own: the pass records
    it beside the earlier one (one row per VM ID and session) and moves its hours to CI."""
    session = ci_scene(watch)
    (other,) = sessions(watch, watch.mine.default_wg, watch.admin.id, [(3, None)])
    for owner in (other, session):
        watch.desk.execute(
            "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
            " VALUES (%s, 'wvm-0c1c1c1c', 'ci', 'held', 0, 60000)",
            owner,
        )
        with watch.hub.pool.connection() as connection:
            roll_up(connection, watch.now())
    assert sorted(watch.desk.rows("SELECT vm_id, session_id::text FROM hub.ci_vm")) == sorted(
        [("wvm-0c1c1c1c", other), ("wvm-0c1c1c1c", session)]
    )
    assert_moved_to_ci(watch)


def test_an_hour_with_a_session_a_work_vm_and_a_ci_run_has_three_kinds(watch: Watch) -> None:
    """The work VMs and CI VMs of a device with slot accounts carry no host `cpu_ratio`, only the busy share of their
    vCPUs measured inside the guest and their vCPUs (`agent_runner.metrics.workvm`); they count with those cores
    (`rollup.cores`) beside a session: the hour holds three kinds, each with its own core-seconds, and a host value
    wins over the guest's where a sample has both."""
    (session,) = sessions(watch, watch.mine.default_wg, watch.admin.id, [(3, None)])
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())  # the first pass: the back-fills start
    everything(watch)
    watch.desk.execute(
        "INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)"
        " VALUES (%s, 'wvm-0d1d1d1d', 'ci', 'held', 0, 60000)",
        session,
    )
    guest = {"cpu_probe": "ok", "session_id": session, "cpus": 4}
    for minute in range(0, 20, 2):
        raw(watch, "session", session, minute + 1, 1.25)
        # 2 of 4 vCPUs busy: 2 cores; a CI VM with 1 of 4: 1 core
        raw(watch, "workvm", "wvm-0c1c1c1c", minute + 1, None, cpu_busy_ratio=0.5, **guest)
        raw(watch, "workvm", "wvm-0d1d1d1d", minute + 1, None, cpu_busy_ratio=0.25, **guest)
        # the host value wins: 3 cores, not 4 x 0.5
        raw(watch, "workvm", "wvm-0e1e1e1e", minute + 1, 3.0, cpu_busy_ratio=0.5, **guest)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
    body = answer(watch, watch.admin, "1h")
    found = {kind["kind"]: kind["total"] for kind in body["kinds"]}
    assert found["session"] > 0
    assert found["workvm"] == pytest.approx(found["session"] * (2.0 + 3.0) / 1.25)
    assert found["ci"] == pytest.approx(found["session"] * 1.0 / 1.25)
    # in the hour of the samples each of the three kinds has its own part, none 0; the answer names every kind
    # (`HOUR_KINDS`, ADR-1836), and `test_run`, of which this hour has no VM, holds nothing
    assert [kind["kind"] for kind in body["kinds"]] == ["session", "workvm", "ci", "test_run"]
    for kind in body["kinds"]:
        if kind["kind"] == "test_run":
            assert found["test_run"] == 0
            assert all(not value for value in kind["core_seconds"]), kind["kind"]
        else:
            assert any(value is not None and value > 0 for value in kind["core_seconds"]), kind["kind"]
    assert_adds_up(body)


def test_a_test_vm_known_late_moves_to_its_kind_and_counts_once(watch: Watch) -> None:
    """ADR-1836: a work VM `hub.test_vm` names with the purpose `test_run` counts as `test_run`, one with the purpose
    `ci` as `ci`; a purpose recorded after the last pass of the VM's hours moves them on the next pass, the old key kept
    with 0, and every split adds up - each VM in exactly one kind."""
    session = ci_scene(watch)
    for minute in range(0, 20, 2):
        raw(watch, "workvm", "wvm-0f1f1f1f", minute + 1, 1.0, session_id=session)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
    watch.desk.execute(
        "INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at)"
        " VALUES ('wvm-0c1c1c1c', %s, 'test_run', %s, 8, now()), ('wvm-0f1f1f1f', %s, 'ci', %s, 2, now())",
        session,
        watch.own.id,
        session,
        watch.own.id,
    )
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
    assert watch.desk.rows(KINDS_SQL) == [("ci", True), ("session", True), ("test_run", True), ("workvm", False)]
    body = answer(watch, watch.admin, "1h")
    found = {kind["kind"]: kind["total"] for kind in body["kinds"]}
    assert found["workvm"] == 0
    assert found["test_run"] == pytest.approx(found["session"] * 2.0 / 1.25)
    assert found["ci"] == pytest.approx(found["session"] * 1.0 / 1.25)
    assert_adds_up(body)
    assert watch.desk.rows(
        "SELECT wg_id, ts, kind, sum(core_seconds) FROM hub.runner_usage_hour GROUP BY 1, 2, 3 ORDER BY 1, 2, 3"
    ) == watch.desk.rows("SELECT * FROM hub.runner_usage_hour_kind ORDER BY 1, 2, 3")
    assert_person_hours(watch)


def test_a_work_vm_with_the_id_of_a_test_vm_of_another_session_stays_a_work_vm(watch: Watch) -> None:
    ci_scene(watch)
    (other,) = sessions(watch, watch.mine.default_wg, watch.admin.id, [(3, None)])
    watch.desk.execute(
        "INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at)"
        " VALUES ('wvm-0c1c1c1c', %s, 'test_run', %s, 8, now())",
        other,
        watch.own.id,
    )
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
    assert watch.desk.rows(KINDS_SQL) == [("session", True), ("workvm", True)]


def test_a_rollup_stored_before_the_rule_keeps_its_value(watch: Watch) -> None:
    """A new formula, old data: a 5-minute rollup of a work VM written before the cores of the guest counted (no
    `cpu_ratio_avg`, only `cpu_busy_ratio_avg`) is not recomputed by a pass or the back-fill of the hours - its raw
    samples are gone and it holds no vCPUs - so its hour keeps no core-seconds of it, never an estimate."""
    (session,) = sessions(watch, watch.mine.default_wg, watch.admin.id, [(5, None)])
    at = bucket_start(watch.now()) - timedelta(hours=3)
    watch.desk.execute(
        "INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg, cpu_ratio_max,"
        " cpu_busy_ratio_avg, reachable, state) VALUES ('workvm', 'wvm-2a2a2a2a', %s, %s, 20, NULL, NULL, 0.5, true,"
        " 'running')",
        at,
        watch.own.id,
    )
    folded(watch, "wvm-2a2a2a2a", session)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())  # the first pass: the back-fills start
    everything(watch)
    raw(watch, "session", session, 1, 1.0)
    with watch.hub.pool.connection() as connection:
        roll_up(connection, watch.now())
    assert watch.desk.rows(
        "SELECT cpu_ratio_avg, cpu_ratio_max, cpu_busy_ratio_avg FROM hub.metric_rollup"
        " WHERE entity_id = 'wvm-2a2a2a2a'"
    ) == [(None, None, 0.5)]
    assert watch.desk.rows("SELECT count(*) FROM hub.runner_usage_hour WHERE kind <> 'session'") == [(0,)]
    body = answer(watch, watch.admin, "5h")
    assert {kind["kind"]: kind["total"] for kind in body["kinds"]} == {
        "session": pytest.approx(15.0),
        "workvm": 0.0,
        "ci": 0.0,
        "test_run": 0.0,
    }


def hour_rows(watch: Watch, wg: str, user: str, at: Any, core: float, *, kind: str = "session") -> None:
    """A row of `runner_usage_hour` and its rows of the kind, the person's hour and the person's day, as the rollup pass
    writes them."""
    watch.desk.execute(
        "INSERT INTO hub.runner_usage_hour (wg_id, ts, owner_id, kind, core_seconds) VALUES (%s, %s, %s, %s, %s)",
        wg,
        at,
        user,
        kind,
        core,
    )
    watch.desk.execute(
        "INSERT INTO hub.runner_usage_hour_kind (wg_id, ts, kind, core_seconds) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (wg_id, ts, kind) DO UPDATE SET core_seconds = hub.runner_usage_hour_kind.core_seconds"
        " + EXCLUDED.core_seconds",
        wg,
        at,
        kind,
        core,
    )
    watch.desk.execute(
        "INSERT INTO hub.runner_usage_person_hour (wg_id, ts, owner_id, core_seconds) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (wg_id, ts, owner_id) DO UPDATE SET core_seconds = hub.runner_usage_person_hour.core_seconds"
        " + EXCLUDED.core_seconds",
        wg,
        at,
        user,
        core,
    )
    watch.desk.execute(
        "INSERT INTO hub.runner_usage_person_day (wg_id, day, owner_id, core_seconds) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (wg_id, day, owner_id) DO UPDATE SET core_seconds = hub.runner_usage_person_day.core_seconds"
        " + EXCLUDED.core_seconds",
        wg,
        at.date(),
        user,
        core,
    )


@pytest.mark.parametrize("people", [4, 6])
def test_the_people_beyond_four_are_one_part(watch: Watch, people: int) -> None:
    """At most four people: each a part; six: the first three by their total and the hub's sum of the three others,
    per hour everybody's hour less the three shown; the ranking takes the whole UTC days from the day sums."""
    users = [new_id() for _ in range(people)]
    wg = watch.mine.default_wg
    now = hour_start(watch.now())
    for index, user in enumerate(users):
        for hour in range(3):
            hour_rows(watch, wg, user, now - timedelta(hours=hour), (index + 1) * 100 + hour)
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET hours_before = %s", NEVER)
    body = answer(watch, watch.admin, "5h")
    assert body["people_count"] == people
    if people == 4:
        assert [person["user_id"] for person in body["people"]] == list(reversed(users))
        assert body["people_rest"] is None
    else:
        assert [person["user_id"] for person in body["people"]] == list(reversed(users))[:3]
        rest = body["people_rest"]
        assert rest is not None
        assert rest["count"] == 3
        assert rest["total"] == pytest.approx(sum((index + 1) * 300 + 3 for index in range(3)))
        assert rest["core_seconds"][-1] == pytest.approx(100 + 200 + 300)
    assert_adds_up(body)


def test_the_ranking_takes_whole_days_from_the_day_sums(watch: Watch) -> None:
    """Over 7 days a person whose use lies on whole UTC days before the newest one counts by `runner_usage_person_day`,
    and the hours of the window's first and last day by `runner_usage_hour`."""
    users = [new_id() for _ in range(5)]
    wg = watch.mine.default_wg
    day = hour_start(watch.now()).replace(hour=0) - timedelta(days=3)
    for index, user in enumerate(users):
        hour_rows(watch, wg, user, day + timedelta(hours=5), 10.0 * (index + 1))
    # the edges: the newest hour of today counts for the last person only
    hour_rows(watch, wg, users[0], hour_start(watch.now()), 100.0)
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET hours_before = %s", NEVER)
    body = answer(watch, watch.admin, "7d")
    assert [person["user_id"] for person in body["people"]] == [users[0], users[4], users[3]]
    assert [person["total"] for person in body["people"]] == [110.0, 50.0, 40.0]
    assert body["people_rest"]["total"] == pytest.approx(50.0)
    assert_adds_up(body)


def test_nothing_before_the_back_fill_and_none_while_it_has_not_started(watch: Watch) -> None:
    """Before the back-fill's first step every hour is null; once it reached part of the window, the hours before its
    bound are null and those after it are counted; the back-fill waits for the bound of the entities."""
    scene(watch)
    rolled_to(watch, bucket_start(watch.now()) - timedelta(minutes=10))
    with watch.hub.pool.connection() as connection, connection.transaction():
        # the entities are not back-filled yet: the hours wait for them
        assert backfill_hours(connection, watch.now()) == 0
        assert runner_hours.hours_progress(connection) is None
    pending = answer(watch, watch.admin, "7d")
    assert pending["complete_from"] is None
    assert pending["total"] is None
    assert all(hour["core_seconds"] is None for hour in pending["hours"])
    assert all(kind["total"] is None for kind in pending["kinds"])
    assert pending["people"] == []
    assert pending["people_rest"] is None
    back_fill_coarse(watch)
    back_fill_usage(watch)
    assert back_fill_hours(watch, limit=1) == 1
    with watch.hub.pool.connection() as connection:
        bound = runner_hours.hours_progress(connection)
        assert bound is not None
        # a step that does not commit leaves the bound as it was
        with connection.transaction(force_rollback=True):
            assert backfill_hours(connection, watch.now()) > 0
        assert runner_hours.hours_progress(connection) == bound
    part = answer(watch, watch.admin, "7d")
    assert part["complete_from"] == bound.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    first = next(index for index, hour in enumerate(part["hours"]) if hour["core_seconds"] is not None)
    assert part["hours"][first]["start"] == part["complete_from"]
    assert part["total"] is not None
    assert_adds_up(part)
    # a window wholly after the bound is complete
    assert answer(watch, watch.admin, "1h")["total"] is not None
    back_fill_hours(watch)
    with watch.hub.pool.connection() as connection, connection.transaction():
        assert backfill_hours(connection, watch.now()) == 0
    # a second run of the whole back-fill changes nothing
    before = watch.desk.rows("SELECT * FROM hub.runner_usage_hour ORDER BY 1, 2, 3, 4")
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET hours_before = NULL WHERE id = 1")
    back_fill_hours(watch)
    assert watch.desk.rows("SELECT * FROM hub.runner_usage_hour ORDER BY 1, 2, 3, 4") == before


@pytest.mark.parametrize("range_id", ["30d", "90d"])
def test_an_hour_not_begun_by_the_hub_clock_has_no_figure(watch: Watch, range_id: str) -> None:
    """The windows of `30d` and `90d` end with a step of 2 or 6 hours that holds the clock: their hours after the one
    holding it are null, never 0, in every line; the hour holding it counts."""
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET hours_before = %s", NEVER)
    body = answer(watch, watch.admin, range_id)
    now = hour_start(watch.now())
    starts = [hour["start"] for hour in body["hours"]]
    holding = starts.index(now.isoformat(timespec="milliseconds").replace("+00:00", "Z"))
    assert holding < len(starts) - 1  # the window reaches past the clock
    assert body["hours"][holding]["core_seconds"] == 0
    assert all(hour["core_seconds"] is None for hour in body["hours"][holding + 1 :])
    assert all(value is None for kind in body["kinds"] for value in kind["core_seconds"][holding + 1 :])
    assert body["total"] == 0


def test_a_bound_after_the_window_leaves_every_hour_unknown(watch: Watch) -> None:
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET hours_before = %s", watch.now() + timedelta(hours=2))
    body = answer(watch, watch.admin, "1h")
    assert body["total"] is None
    assert all(hour["core_seconds"] is None for hour in body["hours"])


def test_without_rollups_the_back_fill_ends_at_once(watch: Watch) -> None:
    watch.desk.execute("UPDATE hub.metric_rollup_cursor SET usage_before = %s", NEVER)
    assert back_fill_hours(watch) == 1
    with watch.hub.pool.connection() as connection:
        assert runner_hours.hours_progress(connection) == NEVER
        with connection.transaction():
            assert backfill_hours(connection, watch.now()) == 0


def test_the_route_checks_its_query_and_the_membership(watch: Watch) -> None:
    """A malformed org or range is `400 request_invalid` with its pointer; another organization `404 not_found`."""
    for params, pointer in (
        ({"org": "nope", "range": "1h"}, "/org"),
        ({"org": watch.mine.id, "range": "2h"}, "/range"),
    ):
        response = watch.admin.browser.get(ROUTE, params=params, extensions={"contract": False})
        assert (response.status_code, response.json()) == (
            400,
            {"error": "request_invalid", "detail": {"pointers": [pointer]}},
        )
    response = watch.admin.browser.get(ROUTE, params={"org": watch.other.id, "range": "1h"})
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    # every read is logged
    with watch.hub.pool.connection() as connection:
        found = connection.execute(
            "SELECT count(*) FROM hub.audit WHERE action = 'read.monitoring.runner_hours'"
        ).fetchone()
    assert found is not None
    assert found[0] >= 1


@switched_off
def test_the_route_does_not_exist_while_the_switch_is_off(watch: Watch) -> None:
    response = watch.member.browser.get(ROUTE, params={"org": watch.mine.id, "range": "1h"})
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert watch.hub.anon.get("/v1/config").json()["features"]["start_device_capacity"] is False


def test_without_a_cursor_row_nothing_is_complete(watch: Watch) -> None:
    """A database whose cursor row the first pass has not inserted yet (in a test transaction only)."""
    with watch.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        connection.execute("DELETE FROM hub.metric_rollup_cursor")
        assert runner_hours.hours_progress(connection) is None
