"""The prepared course of "net free" (ADR-1191 section 4, migration `20261222130258_subscription_course`): what the
request of `GET /v1/me/subscriptions/summary` reads instead of reading the samples and computing the course.

At 200 subscriptions over 90 days the course took 2.5 to 3.5 s per request on one core (the read of its 72,200
samples alone about 1 s, their keys and times alone 95 to 129 ms), so no request that reads the samples holds 100 ms.

**What is prepared** (`hub.subscription_course_series`): per series - a subscription record (`record_series`) or a
token file as an operator is shown it (`file_series`: per user, as the granted organizations of the user merge their
files) - and per step of `STEPS` the part of the series in its line's total at the end of every step
(`agent_hub.subscriptions.summary.series_steps`: whether a sample was there, whether it was a fresh measurement, and
the figure per variant). Such a part depends only on the series' own samples (`_free` reads no other field of a row
than its verdict), so it is the same for every caller whose row shows the series. The job
`subscriptions.prepare_courses` (`agent_hub.subscriptions.prepared`) keeps them up to date.

**What a request computes** (`read`, then `summary.course_values` in `summary.compute`): the caller's rows as before,
each row's parts from its series - a record named like a token file its granted organizations list now (`names` of the
request) takes the file's part in a step in which the record has no sample of its own, as `summary.sources` does - and
per line the mean of its rows' figures in the order of the rows, as the request computed it before. A step the series
does not hold yet has no sample. `prepared_at` of the answer is the oldest preparation of the series it used: steps
after it are those of then; a course that used no series (none of its rows had a sample) has the time of the last pass
that prepared every series with samples (`filled`), and none before the first such pass. The request reads exactly the
series of its rows and of the token files listed now, by their keys, never a file series by its prefix (a label no
longer listed, or one of a user who lost the role `operator`, stays stored and is never read).

**The grid** (`STEPS`, `window`): the four steps of the ranges of the web (`HISTORY_RANGES` of
`web/src/core/subscriptions/summary.ts`, the same in `agent_platform.subsummary.RANGES`), each prepared over the longest
range of its step and `LEAD_STEPS` steps before it, ending with the step that holds the job's now (as `historyWindow` of
the web). A span with another step is `400 request_invalid` (`/step`), one whose start is not on the step's grid (a
multiple of the step since the epoch) or before the window of its step at the request's now (`window`: a span longer
than the longest range of its step, or one that ended in the past beyond it) is `400 request_invalid` (`/since`): the
hub prepares no course for them. The web and the agent tool ask only these: the web from `to - range - step`
(`leadRange`), the tool from `to - range`, `to` the end of the step that holds their now - within the window while
their clock is less than a step behind the hub's (the second lead step).
"""

from __future__ import annotations

from array import array
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.errors import HubError
from agent_hub.subscriptions import history

Connection = psycopg.Connection[Any]

STEPS: dict[int, int] = {300: 86_400, 1800: 604_800, 7200: 2_592_000, 21_600: 7_776_000}
"""Per step of the web the length in seconds of its longest range (`HISTORY_RANGES` of the web)."""
LEAD_STEPS = 2
"""The steps prepared before the longest range of a step: the web's lead step (`leadRange`) and one for a client whose
clock is up to a step behind the hub's (module docstring, "The grid")."""

READ = (
    "SELECT series, since, prepared_at, codes, general, fable FROM hub.subscription_course_series"
    " WHERE step = %s AND series = ANY(%s)"
)
FILLED = "SELECT filled_at FROM hub.subscription_course_pass WHERE id = 1"
"""The hub's time of the last pass that prepared every series with samples (`filled`)."""


def record_series(record: str) -> str:
    """The series of a subscription record: its samples, whoever is shown them."""
    return f"r:{record}"


def file_series(user: UUID | str, label: str) -> str:
    """The series of a token file as `user` is shown it (the newest read of the user's granted organizations)."""
    return f"f:{user}:{label}"


def window(step: int, now: datetime) -> history.Query:
    """The span of the prepared course of `step` at `now`: the longest range of the step and `LEAD_STEPS` steps before
    it, ending with the step that holds `now` (module docstring)."""
    seconds = int(now.timestamp())
    until = datetime.fromtimestamp((seconds // step + 1) * step, UTC)
    return history.Query(until - timedelta(seconds=STEPS[step] + LEAD_STEPS * step), until, step)


def on_grid(moment: datetime, step: int) -> bool:
    """`moment` starts a step of the grid of `step`."""
    return moment.timestamp() % step == 0


def encode(codes: bytes, general: Sequence[float], fable: Sequence[float]) -> tuple[bytes, bytes, bytes]:
    """The stored form of a series' steps: one byte per code, one double per figure (NaN: none)."""
    return bytes(codes), array("d", general).tobytes(), array("d", fable).tobytes()


@dataclass(frozen=True)
class Series:
    """A prepared series of one step: the start of its first step, its preparation and its stored steps."""

    since: datetime
    prepared_at: datetime
    codes: bytes
    general: array[float]
    fable: array[float]
    """Per step from `since` on: its code (`summary.NO_SAMPLE`, `SAMPLED`, `FRESH`) and its figures (NaN: none)."""


def decoded(row: tuple[Any, ...]) -> tuple[str, Series]:
    """A stored series (`READ`) by its key."""
    series, since, prepared_at, codes, general, fable = row
    return str(series), Series(since, prepared_at, bytes(codes), array("d", bytes(general)), array("d", bytes(fable)))


def checked(span: history.Query, now: datetime) -> None:
    """A span the hub prepares the course of (module docstring, "The grid"); `400 request_invalid` with the pointer."""
    if span.step not in STEPS:
        raise HubError("request_invalid", detail={"pointers": ["/step"]})
    if not on_grid(span.since, span.step) or span.since < window(span.step, now).since:
        raise HubError("request_invalid", detail={"pointers": ["/since"]})


def read(connection: Connection, keys: list[str], span: history.Query) -> dict[str, Series]:
    """The prepared series of `keys` (a request's rows and the token files listed now) for the step of `span` (a span
    `checked` admits), by their key; a key without a prepared series is missing (module docstring)."""
    return dict(decoded(row) for row in connection.execute(READ, (span.step, sorted(set(keys)))).fetchall())


def filled(connection: Connection) -> datetime | None:
    """The time of the last pass that prepared every series with samples (None before the first): the time of a
    course none of whose rows has a series - then none of them had a sample (module docstring)."""
    found = connection.execute(FILLED).fetchone()
    return None if found is None else found[0]
