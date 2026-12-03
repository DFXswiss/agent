"""U-HUB-monitoring (JOB-TIMELINE): `GET /v1/monitoring/job` reads the stored memory and CPU timeline of an ended job
by its job ID or test run ID, only for a reader of the session's workgroup (agent docs/platform/spec/08-monitoring.md
section 4.1, 03-api.md section 4.11).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.monitoring.read import parse_job
from agent_hub.monitoring.rollup import ROLLUP_RETENTION, roll_up
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.orgs.support import Actor

JOB = "j-0a1b2c3d4e5f"
RUN = "tr-0a1b2c3d4e5f"
WVM = "wvm-0a1b2c3d"
SAMPLES = [[0, 12582912, 7516192768, 0, 0, 1000], [5000, None, None, None, None, None]]


def store(watch: Watch, device: Actor, session: str, *, ended_ago: float = 60, **changes: Any) -> dict[str, Any]:
    """One row of `hub.job_memory` as the outbox item `job_memory` stores it; its values."""
    ended = watch.now() - timedelta(seconds=ended_ago)
    row: dict[str, Any] = {
        "device_id": device.id,
        "job_id": JOB,
        "run_id": RUN,
        "workvm_id": WVM,
        "session_id": session,
        "started_at": ended - timedelta(seconds=10),
        "ended_at": ended,
        "interval_ms": 5000,
        "step_ms": 5000,
        "peak_bytes": 12582912,
        "oom_kills": 0,
        "samples": SAMPLES,
    }
    row.update(changes)
    columns = list(row)
    params = [Jsonb(row[name]) if name == "samples" else row[name] for name in columns]
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute(
            f"INSERT INTO hub.job_memory ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})",
            params,
        )
    return row


def get(reader: Actor, ident: str) -> Any:
    return reader.browser.get("/v1/monitoring/job", params={"id": ident})


def test_a_timeline_is_read_by_its_job_id_and_by_its_run_id(watch: Watch) -> None:
    task, session = watch.session(watch.own, watch.mine.default_wg)
    row = store(watch, watch.own, session)
    expected = {
        "job_id": JOB,
        "run_id": RUN,
        "workvm_id": WVM,
        "session_id": session,
        "task_id": task,
        "wg_id": watch.mine.default_wg,
        "started_at": format_time(row["started_at"]),
        "ended_at": format_time(row["ended_at"]),
        "interval_ms": 5000,
        "step_ms": 5000,
        "peak_bytes": 12582912,
        "oom_kills": 0,
        "oom_killed": False,
        "samples": SAMPLES,
    }
    for ident in (JOB, RUN):
        response = get(watch.member, ident)
        assert response.status_code == 200, response.text
        assert response.json() == expected


def test_only_a_reader_of_the_sessions_workgroup_reads_it(watch: Watch) -> None:
    _, session = watch.session(watch.own, watch.hidden)
    store(watch, watch.own, session)
    # the member does not read the hidden workgroup, a stranger reads none of the org: both as if there were no job
    for reader in (watch.member, watch.other.founder):
        for ident in (JOB, RUN):
            response = get(reader, ident)
            assert (response.status_code, response.json()) == (404, {"error": "not_found"})
    assert get(watch.admin, JOB).status_code == 200


@pytest.mark.parametrize("params", [{}, {"id": None}, {"id": "x"}, {"id": "s-0a1b2c3d4e5f"}, {"id": "j-0A1B2C3D4E5F"}])
def test_a_missing_or_malformed_id_is_request_invalid(params: dict[str, str | None]) -> None:
    """The signed client checks `id` against the contract before it sends, so the hub's own check is tested directly:
    anything but a job ID or a test run ID is `400 request_invalid` at `/id`."""
    with pytest.raises(HubError) as caught:
        parse_job(params)
    assert (caught.value.code, caught.value.detail) == ("request_invalid", {"pointers": ["/id"]})


@pytest.mark.parametrize("ident", [JOB, RUN])
def test_a_job_id_or_run_id_is_taken(ident: str) -> None:
    assert parse_job({"id": ident}) == ident


def test_an_unknown_id(watch: Watch) -> None:
    _, session = watch.session(watch.own, watch.mine.default_wg)
    store(watch, watch.own, session)
    for ident in ("j-ffffffffffff", "tr-ffffffffffff"):
        response = get(watch.member, ident)
        assert (response.status_code, response.json()) == (404, {"error": "not_found"})


@pytest.mark.parametrize(("kills", "killed"), [(None, None), (0, False), (3, True)])
def test_the_oom_killer(watch: Watch, kills: int | None, killed: bool | None) -> None:
    """`oom_killed` follows `oom_kills`: unknown (the VM could not tell), none, or at least one kill."""
    _, session = watch.session(watch.own, watch.mine.default_wg)
    store(watch, watch.own, session, oom_kills=kills)
    body = get(watch.member, JOB).json()
    assert (body["oom_kills"], body["oom_killed"]) == (kills, killed)


def test_the_newest_readable_row_of_a_job_id_from_two_devices(watch: Watch) -> None:
    """Two devices may send rows under one job ID: the newest the reader may read wins, and a newer row of a workgroup
    the reader cannot read never hides it."""
    _, readable = watch.session(watch.shared, watch.mine.default_wg)
    _, hidden = watch.session(watch.own, watch.hidden)
    store(watch, watch.shared, readable, ended_ago=120, peak_bytes=1)
    store(watch, watch.own, hidden, ended_ago=30, peak_bytes=2)
    body = get(watch.member, JOB).json()
    assert (body["session_id"], body["peak_bytes"]) == (readable, 1)
    # the admin reads both workgroups: the newest row
    body = get(watch.admin, JOB).json()
    assert (body["session_id"], body["peak_bytes"]) == (hidden, 2)
    # a stranger of the org reads neither
    assert get(watch.other.founder, RUN).status_code == 404


def test_a_timeline_is_kept_90_days_after_its_job_ended(watch: Watch) -> None:
    """The rollup pass prunes the timelines of jobs that ended longer ago than the rollups' retention (90 days,
    `ROLLUP_RETENTION`); a younger one stays readable."""
    _, session = watch.session(watch.own, watch.mine.default_wg)
    day = 24 * 3600
    store(watch, watch.own, session, ended_ago=ROLLUP_RETENTION.total_seconds() + day, job_id="j-00000000000a")
    store(watch, watch.own, session, ended_ago=ROLLUP_RETENTION.total_seconds() - day, job_id=JOB, run_id=None)
    with watch.hub.pool.connection() as connection:
        done = roll_up(connection, watch.now())
        left = connection.execute("SELECT job_id FROM hub.job_memory ORDER BY job_id").fetchall()
    assert done.jobs_pruned == 1
    assert left == [(JOB,)]
    assert get(watch.member, JOB).status_code == 200
    assert get(watch.member, "j-00000000000a").status_code == 404
