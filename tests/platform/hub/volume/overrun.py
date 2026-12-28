"""A time over a bound in the hub volume tests is reported, never judged (ADR-3753; docs/a38.md "Response times").

A test of the software never fails because a request, a statement or a step of a job took longer than a time bound:
the measurement of the response times (`scripts/response_times.py`, `scripts/measure_response_time.py`) alone judges
the rule of 100 ms (ADR-1191). The volume tests keep measuring every request and statement by the hub's own figures
(`agent_hub.http.timing`) and name every overrun at the end of their output and in their JSON reports; a check of what
the software does, and a failure of the hub's measurement itself (`Timings.failures`), still fails them."""

from __future__ import annotations

from collections.abc import Iterable

HEADING = "over the bound, reported and not judged by this test (ADR-3753)"


def report(what: str, lines: Iterable[object]) -> list[str]:
    """Print every line of `lines` under `what` and `HEADING`, never fail; the lines as printed."""
    found = [str(line) for line in lines]
    if found:
        print(f"\n{what}: {HEADING}:\n" + "\n".join(found), flush=True)
    return found
