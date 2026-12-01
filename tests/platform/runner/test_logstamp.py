"""HOT-42: every line of the daemon log carries its time (`logstamp.Stamped`)."""

from __future__ import annotations

import io
import re
from datetime import UTC, datetime

from agent_runner.logstamp import Stamped, stamp

WALL = datetime(2026, 12, 1, 11, 25, 3, 127_000, tzinfo=UTC).timestamp()


def test_every_line_starts_with_its_time() -> None:
    target = io.StringIO()
    log = Stamped(target, wall=lambda: WALL)
    log.write("runner.subagents query_failed tool=get_operation error=PoolTimeout\nrunner.session resumed\n")
    log.flush()
    assert target.getvalue() == (
        "ts=2026-12-01T11:25:03.127Z runner.subagents query_failed tool=get_operation error=PoolTimeout\n"
        "ts=2026-12-01T11:25:03.127Z runner.session resumed\n"
    )


def test_a_line_written_in_parts_gets_one_stamp() -> None:
    target = io.StringIO()
    times = iter([WALL, WALL + 1.5])
    log = Stamped(target, wall=lambda: next(times))
    assert log.write("runner.vm ") == len("runner.vm ")
    log.write("placement reason=room\nrunner.vm")
    log.write(" deleted\n")
    assert target.getvalue().splitlines() == [
        "ts=2026-12-01T11:25:03.127Z runner.vm placement reason=room",
        "ts=2026-12-01T11:25:04.627Z runner.vm deleted",
    ]
    log.write("")
    assert target.getvalue().endswith("deleted\n")


def test_the_stamp_is_rfc3339_utc_with_milliseconds() -> None:
    assert re.fullmatch(r"ts=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z ", stamp(0.0005))
    assert stamp(0.0) == "ts=1970-01-01T00:00:00.000Z "
