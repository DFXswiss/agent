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

**Two series of a record, the scope of a series** (column `scope`): what its samples are, so the course stays the one
the request computed before for every caller. A record's own series (`record_series`) holds only the samples stored
under the record's owner at its preparation (`record_scope`; `subscription_sample.owner_id`), as the request read the
caller's own samples (`history.OWN_SAMPLES`, `p.owner_id = %(user)s`): a sample stored while the record had another
owner (an organization's transfer, `agent_hub.subscriptions.orgowned`, moves the record, not its samples) never enters
its owner's course, before the span as inside it (`history.OWN_BEFORE`, the fourth decided rule of #2028). A shared
record (`shared.SHAREABLE`: a further one with a `hub.subscription_use` or an
organization's login of a further program, the only ones `shared.usable_by` names to another caller) has a second
series (`shared_series`, scope `EVERY_SAMPLE`): every sample of the record, as the request read a subscription of
another owner (`history.SHARED_SAMPLES`, `history.SHARED_BEFORE`), also a former owner's, of every kind. A token
file's series holds the samples of
the devices of the operator's granted organizations that list the file (`file_scope`). An owner, a share or a file's
devices change without a sample, so the job computes a series whose scope changed again over its whole window
(and a shared series first when a record becomes shared), and a request reads its row's series only of the scope it
expects - its own record's series of the caller, a shared record's every sample, the file's scope now for a token file
-, else the row has no part until the series is computed. Every scope also names the version of the rule the parts are
computed by (`RULE`): a change of the rule computes every series again the same way.

**What a request computes** (`read`, then `summary.course_values` in `summary.compute`): the caller's rows as before,
each row's parts from its series - a record named like a token file its granted organizations list now (`names` of the
request) takes the file's part in a step in which the record has no sample of its own, as `summary.sources` does - and
per line the mean of its rows' figures in the order of the rows, as the request computed it before. A step the series
does not hold yet has no sample, and a record named like a token file takes the file's part there neither, nor in the
step that held the preparation of its own series while the file's series is of another pass (`summary.fold_steps`: that
step was evaluated at the record's preparation, the file's part at a later time).
`prepared_at` of the answer is the oldest preparation of the series it used: steps after it are those of then; a
course that used no series (none of its rows had a sample) has the time of the last pass that prepared every series
with samples (`filled`). Before the first such pass (`filled` None, right after the release)
every value of the course is null and the answer has no `prepared_at`: a pass that ran out of its budget leaves series
unprepared, and a course of the prepared ones only would be a partial one stamped as prepared. The request reads exactly
the series of its rows and of the token files listed now, by their keys, never a file series by its prefix (a label no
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

import hashlib
from array import array
from collections.abc import Mapping, Sequence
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
    "SELECT series, since, prepared_at, codes, general, fable, scope FROM hub.subscription_course_series"
    " WHERE step = %s AND series = ANY(%s)"
)
READ_PAGE = 100
"""The series one statement of `READ` reads (`read`): each is a row of the table through its primary key and, where its
parts do not compress to fit the row, two values of the TOAST table of two chunks each, so a page of a cold table each
(the review of c807b8df: 200 series with such parts 53.2 to 70.2 ms cold on a slower one-core VM; V11). A caller with
more rows reads them in more statements."""
FILLED = "SELECT filled_at FROM hub.subscription_course_pass WHERE id = 1"
"""The hub's time of the last pass that prepared every series with samples (`filled`)."""


def record_series(record: str) -> str:
    """The series of a subscription record: the samples stored under its owner (`record_scope`), whoever is shown
    them."""
    return f"r:{record}"


def file_series(user: UUID | str, label: str) -> str:
    """The series of a token file as `user` is shown it (the newest read of the user's granted organizations)."""
    return f"f:{user}:{label}"


def shared_series(record: UUID | str) -> str:
    """The series of a subscription record as a caller of another owner whose sessions may use it is shown it: every
    sample of the record, whoever stored it (`history.SHARED_SAMPLES`), kept only for a record that is shared
    (`agent_hub.subscriptions.shared.SHAREABLE`; module docstring)."""
    return f"a:{record}"


RULE = 1
"""The version of the rule a prepared part is computed by (`agent_hub.subscriptions.summary.series_steps` over the
reads of `history.record_rows` and `history.operator_label_rows`), part of every scope (`ruled`). A change of that rule
raises it: every stored series then has another scope, so the next passes compute each again over its whole window from
the samples (as a first fill, under the pass's budget), and until then a request reads none of it - its row has no
figure in those steps, never one of the old rule (module docstring)."""


def ruled(scope: str) -> str:
    """A scope with the version of the rule (`RULE`)."""
    return f"{RULE}|{scope}"


def every_scope() -> str:
    """The scope of a `shared_series`: every sample of the record, whatever its owner."""
    return ruled("*")


def record_scope(owner: UUID | str) -> str:
    """The scope of a record's series (module docstring): the owner whose samples it holds."""
    return ruled(str(owner))


def file_scope(orgs: Sequence[UUID | str], devices: Mapping[str, Mapping[str, Sequence[str]]], label: str) -> str:
    """The scope of a token file's series as an operator is shown it (module docstring): a fingerprint of the
    (organization, device) pairs of the operator's granted organizations `orgs` whose devices list `label` now
    (`devices`: per organization `history.file_devices`), the only samples `history.operator_label_rows` reads. A device
    that drops or adds the file, a device of the organization added or removed, or an organization granted or no longer
    granted changes it without any new sample."""
    pairs = sorted(
        f"{org}/{device}" for org in {str(org) for org in orgs} for device in devices.get(org, {}).get(label, ())
    )
    return ruled(hashlib.sha256("\n".join(pairs).encode()).hexdigest())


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
    scope: str = ""
    """What its samples are (module docstring, `record_scope`, `file_scope`)."""


def decoded(row: tuple[Any, ...]) -> tuple[str, Series]:
    """A stored series (`READ`) by its key."""
    series, since, prepared_at, codes, general, fable, scope = row
    return str(series), Series(
        since, prepared_at, bytes(codes), array("d", bytes(general)), array("d", bytes(fable)), str(scope)
    )


def of_scope(series: Series | None, scope: str) -> Series | None:
    """`series` when it was computed for `scope`, else None: a series of another scope is not the row's course
    (module docstring)."""
    return series if series is not None and series.scope == scope else None


def checked(span: history.Query, now: datetime) -> None:
    """A span the hub prepares the course of (module docstring, "The grid"); `400 request_invalid` with the pointer."""
    if span.step not in STEPS:
        raise HubError("request_invalid", detail={"pointers": ["/step"]})
    if not on_grid(span.since, span.step) or span.since < window(span.step, now).since:
        raise HubError("request_invalid", detail={"pointers": ["/since"]})


def read(connection: Connection, keys: list[str], span: history.Query) -> dict[str, Series]:
    """The prepared series of `keys` (a request's rows and the token files listed now) for the step of `span` (a span
    `checked` admits), by their key, `READ_PAGE` keys per statement; a key without a prepared series is missing (module
    docstring)."""
    ordered = sorted(set(keys))
    found: dict[str, Series] = {}
    for first in range(0, len(ordered), READ_PAGE):
        page = connection.execute(READ, (span.step, ordered[first : first + READ_PAGE])).fetchall()
        found.update(decoded(row) for row in page)
    return found


def filled(connection: Connection) -> datetime | None:
    """The time of the last pass that prepared every series with samples (None before the first): the time of a
    course none of whose rows has a series - then none of them had a sample (module docstring)."""
    found = connection.execute(FILLED).fetchone()
    return None if found is None else found[0]
