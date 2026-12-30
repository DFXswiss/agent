"""A time over a bound in the hub volume tests is reported, never judged by a test run (ADR-3753; docs/a38.md "Response
times").

A test of the software never fails because a request, a statement or a step of a job took longer than a time bound:
the measurement of the response times (`scripts/response_times.py`, `scripts/measure_response_time.py`) alone judges
the rule of the maximum response time (ADR-1191). The volume tests keep measuring every request and statement by the
hub's own figures (`agent_hub.http.timing`) and name every overrun at the end of their output and in their JSON reports;
a check of what the software does, and a failure of the hub's measurement itself (`Timings.failures`), still fails them.

In a measuring run of the response times (`python scripts/measure_response_time.py --volume`, `statement_budget.JUDGES`)
the scenes are the measurement's tool, as every test marked `timing` is there: each overrun `report` names is kept
(`FOUND`), and the test fails at its end with all of them (`judge`, called by the fixture of `conftest.py` beside this
file), so the scene still measures everything after the first overrun."""

from __future__ import annotations

import contextlib
from collections.abc import Iterable, Iterator

import pytest

from tests.platform.hub import statement_budget

HEADING = "over the bound, reported and not judged by this test (ADR-3753)"
JUDGED = "over the bound in a measuring run of the response times (ADR-1191, ADR-3753)"
FOUND: list[str] = []
"""The overruns `report` named in the running test of a measuring run, each with what it is."""


def report(what: str, lines: Iterable[object]) -> list[str]:
    """Print every line of `lines` under `what` and `HEADING`, never fail; the lines as printed. In a measuring run
    they are kept for `judge` as well."""
    found = [str(line) for line in lines]
    if found:
        print(f"\n{what}: {HEADING}:\n" + "\n".join(found), flush=True)
        if statement_budget.JUDGES:
            FOUND.extend(f"{what}: {line}" for line in found)
    return found


def judge() -> None:
    """Fail the running test with every overrun kept since the last call, and forget them."""
    found = list(FOUND)
    FOUND.clear()
    if found:
        pytest.fail(f"{len(found)} {JUDGED}:\n" + "\n".join(found), pytrace=False)


@contextlib.contextmanager
def judged() -> Iterator[None]:
    """One test: it starts without an overrun of an earlier one, and its own are judged after it (`judge`); the
    autouse fixture of `conftest.py` beside this file runs every test of the scenes inside it."""
    FOUND.clear()
    yield
    judge()
