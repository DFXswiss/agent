"""A figure of the hub's work that no endpoint row gives, measured by a test for the list of the response times.

A test of the software never fails for a time over a bound (docs/a38.md, ADR-3753). Where a test measures what no
endpoint row gives, such as a statement of a job, or routes in a state their own rows' tests do not build, such as the
counter routes at a backlog, it hands each figure to `measured`: the figure is printed, and it is
written as one line `hub.measured work=<name> ms=<ms> kind=work` on the hub's timing logger at INFO. Only a measuring
run of the response times records that line (`scripts/response_times_recorder.py`, started by
`scripts/measure_response_time.py "WORK <name>"`); the row `WORK <name>` of the list
(`docs/platform/measurements/response-times.csv`) takes the slowest figure of the test, and the list alone judges it at
the maximum. `measured-work.csv` beside the list names the test of each piece of work.
"""

from __future__ import annotations

import logging

from agent_hub.http import timing

MARK = "hub.measured"
"""The start of the line (`scripts/response_times.py`, `WORK_LINE`)."""


def measured(work: str, seconds: float, what: str = "") -> None:
    """Print the figure of `work` (with `what` it measured, when given) and write its line `MARK`; it judges nothing.
    Only the print is rounded: the line carries the figure at full precision, so 100.004 ms stays over the maximum."""
    ms = seconds * 1000
    print(f"{work}{f' ({what})' if what else ''}: {ms:.2f} ms")
    logging.getLogger(timing.LOGGER).info("%s work=%s ms=%r kind=work", MARK, work, ms)
