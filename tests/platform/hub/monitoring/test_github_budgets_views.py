"""ADR-1191 for `POST /v1/device/github-budgets`: the views of a report are read in a fixed number of statements, and
the route no longer reads the device row a second time.

Before, `store.views` read the minutes of each budget and the sessions of each budget's window one statement each
(2 per budget), and the route read the device row again to check its kind, which the key lookup had read already
(`keys.resolve_device`). Now the windows are computed from the words first and the minutes of every budget and the
sessions of every window are one statement each (`store.VIEW_COUNTS`, `store.VIEW_SESSIONS`), and the kind comes from
the principal.

- The views are equal to those of the code as it was (`views_before`, a copy of the loop it replaced) in one snapshot,
  over budgets with and without a window row, with and without minutes in the range, minutes before the range, a
  daemon whose own word is of another window, an ended window, a word without any minute, names the store has no word
  of, and with and without `names` and `own` - as objects and as the bytes of their answers.
- `views` runs at most three statements whatever the number of budgets.
- The minutes are added up in the database: with every minute of more than an hour the views are still those of the
  single minutes, at every second of a minute, and a budget is read in a few rows instead of one per minute.
- The route, counted at the hub's timer line (`hub.request ... statements=N`), against the route as it was (its
  device row read and the views per budget, restored here): `2b - 1` statements less with `b` budgets, and a budget
  more costs one statement now (its word), on the reading side none.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

import pytest

from agent_hub.github_budgets import routes, store, view
from agent_hub.http.timing import LOGGER
from agent_hub.models import dfx
from agent_hub.webhooks.deliveries import EVENTS
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_budgets import PATH, SESSION_A, SESSION_B, item
from tests.platform.hub.monitoring.test_github_webhooks import create

HUB_LINE = re.compile(r"hub\.request method=POST route=/v1/device/github-budgets .* statements=(\d+) ")
SESSION_C = "01930099-0000-7000-8000-0000000000c3"


def views_before(
    connection: Any,
    now: datetime,
    names: Iterable[tuple[str, str]] | None = None,
    own: Mapping[tuple[str, str], view.Word] | None = None,
) -> list[view.View]:
    """`store.views` as it was before ADR-1191's repair: the minutes and the window's sessions per budget."""
    fresh = now - timedelta(seconds=view.FRESH_S)
    words: dict[tuple[str, str], list[view.Word]] = {}
    for identity, resource, device, received, limit, remaining, reset, seen in store._words(connection, names, fresh):
        words.setdefault((identity, resource), []).append(
            view.Word(
                str(device), received.timestamp(), int(limit), int(remaining), reset.timestamp(), seen.timestamp()
            )
        )
    found: list[view.View] = []
    since = now - timedelta(seconds=max(view.RATE_S, view.HELD_S))
    wall = now.timestamp()
    for (identity, resource), listed in sorted(words.items()):
        rows = connection.execute(
            "SELECT minute, counted_write, counted_read, counted_background, held_write, held_read, held_background,"
            " longest_write, longest_read, longest_background FROM hub.github_budget_count"
            " WHERE identity = %s AND resource = %s AND minute >= %s ORDER BY minute",
            (identity, resource, since),
        ).fetchall()
        counts = [
            view.Count(
                row[0].timestamp(),
                dict(zip(store.LANES, (int(value) for value in row[1:4]), strict=True)),
                dict(zip(store.LANES, (int(value) for value in row[4:7]), strict=True)),
                dict(zip(store.LANES, (float(value) for value in row[7:10]), strict=True)),
            )
            for row in rows
        ]
        mine = None if own is None else own.get((identity, resource))
        reset = view.window_for(listed, wall, mine)
        sessions = 0
        if reset is not None:
            row = connection.execute(
                "SELECT cardinality(sessions) FROM hub.github_budget_window"
                " WHERE identity = %s AND resource = %s AND reset_at = %s",
                (identity, resource, store._time(reset)),
            ).fetchone()
            sessions = 0 if row is None else int(row[0])
        merged = view.merge(identity, resource, listed, counts, sessions=sessions, now=wall, own=mine)
        if merged is not None:
            found.append(merged)
    return found


class Counted:
    """A connection that counts its statements."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection
        self.statements = 0

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        self.statements += 1
        return self.connection.execute(*args, **kwargs)


def _post(watch: Watch, device: Any, *items: dict[str, Any]) -> None:
    answer = watch.fleet.client(device).post(PATH, json={"budgets": list(items)})
    assert answer.status_code == 200, answer.text


def _own(device: Any, now: datetime, *items: dict[str, Any]) -> dict[tuple[str, str], view.Word]:
    """The daemon's own words as the route builds them (`routes._word`)."""
    words: dict[tuple[str, str], view.Word] = {}
    for found in items:
        reset, seen = float(found["reset"]), float(found["seen"])
        word = view.Word(str(device.id), now.timestamp(), found["limit"], found["remaining"], reset, seen)
        words[(found["identity"], found["resource"])] = word
    return words


def _estate(watch: Watch) -> list[tuple[list[tuple[str, str]] | None, dict[tuple[str, str], view.Word] | None]]:
    """The varied budgets (module docstring) and the `(names, own)` cases to read them with."""
    first = watch.shared
    second, _ = watch.fleet.platform_device()
    watch.desk.online(second)
    # minutes before the range: a budget reported an hour and more ago
    _post(watch, first, item(watch, 6000, identity="installation:2", counted={"read": 9}, sessions=[SESSION_C]))
    watch.hub.clock.advance(max(view.RATE_S, view.HELD_S) + 60)
    now = watch.now()
    a = item(watch, 4000, identity="installation:1", counted={"write": 6, "read": 12}, sessions=[SESSION_A])
    b = item(watch, 4990, identity="installation:1", resource="graphql")  # no sessions: no window row
    c = item(watch, 1500, identity="account:7", held={"write": 1, "background": 4}, longest={"write": 171})
    c["sessions"] = [SESSION_A, SESSION_B]
    d = item(watch, 5000, identity="installation:2")  # its old minutes lie before the range
    _post(watch, first, a, b, c, d)
    watch.hub.clock.advance(30)
    _post(watch, first, {**a, "remaining": 3900, "counted": {**a["counted"], "write": 2}})
    # the second daemon: its own word of an older window of `a` (seen 40 minutes ago), and an ended window
    stale = item(watch, 120, identity="installation:1", reset_in=780, sessions=[SESSION_B])
    stale["seen"] = int(now.timestamp()) - 2400
    ended = item(watch, 10, identity="installation:3", reset_in=-1, sessions=[SESSION_C])
    _post(watch, second, stale, ended)
    # a fresh word without any minute or window row
    later = watch.now()
    watch.desk.execute(
        "INSERT INTO hub.github_budget_word (device_id, identity, resource, rate_limit, remaining, reset_at, seen_at,"
        " received_at) VALUES (%s, 'installation:99', 'core', 5000, 4321, %s, %s, %s)",
        first.id,
        later + timedelta(seconds=900),
        later,
        later,
    )
    mine = _own(first, later, a, b, c, d)
    theirs = _own(second, later, stale, ended)
    every = sorted({*mine, *theirs, ("installation:99", "core")})
    return [
        (None, None),
        (every, mine),
        (every, theirs),
        (list(theirs), theirs),
        ([("installation:1", "core"), ("app:5", "core")], {}),
        ([("installation:99", "core")], None),
        ([], None),
    ]


def _answers(found: list[view.View]) -> str:
    return json.dumps([entry.answer() for entry in found])


def test_the_views_are_those_of_the_code_as_it_was(watch: Watch) -> None:
    cases = _estate(watch)
    now = watch.now()
    with watch.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        windows, sessions = set(), set()
        for names, own in cases:
            before = views_before(connection, now, names, own)
            found = store.views(connection, now, names, own)
            assert found == before, (names, own)
            assert _answers(found) == _answers(before), (names, own)
            windows |= {entry.reset for entry in found}
            sessions |= {entry.sessions for entry in found}
    # the estate reached what it is for: several windows, views with and without sessions
    assert len(windows) >= 3, windows
    assert {0, 1, 2} <= sessions, sessions


class Rows(Counted):
    """A connection that keeps the number of rows of the minutes' statement."""

    def __init__(self, connection: Any) -> None:
        super().__init__(connection)
        self.rows = 0

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        answer = super().execute(*args, **kwargs)
        if args[0] == store.VIEW_COUNTS:
            self.rows += answer.rowcount
        return answer


@pytest.mark.parametrize("second", [0, 1, 30, 59])
def test_the_added_up_minutes_give_the_view_of_the_single_ones(watch: Watch, second: int) -> None:
    now = watch.now().replace(second=second, microsecond=0)
    minute = now.replace(second=0)
    # windows that end now, within the hour and in an hour: their first minute lies at every place of the range
    lefts = (1, 59, 900, 1799, 3540, 3600)
    resets = {f"installation:{n}": now + timedelta(seconds=left) for n, left in enumerate(lefts)}
    for n, (identity, reset) in enumerate(resets.items()):
        watch.desk.execute(
            "INSERT INTO hub.github_budget_word (device_id, identity, resource, rate_limit, remaining, reset_at,"
            " seen_at, received_at) VALUES (%s, %s, 'core', 5000, %s, %s, %s, %s)",
            watch.shared.id,
            identity,
            4000 - n,
            reset,
            now,
            now,
        )
        # every minute from before the range to one that has not begun, each with figures of its own
        for back in range(-1, 64):
            watch.desk.execute(
                "INSERT INTO hub.github_budget_count (identity, resource, minute, rate_limit, remaining_min,"
                " counted_write, counted_read, counted_background, held_write, held_read, held_background,"
                " longest_write, longest_read, longest_background)"
                " VALUES (%s, 'core', %s, 5000, 4000, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                identity,
                minute - timedelta(minutes=back),
                *((back + 2) * factor % 97 for factor in (3, 5, 7, 11, 13, 17, 19, 23, 29)),
            )
    with watch.hub.pool.connection() as connection, connection.transaction():
        rows = Rows(connection)
        found = store.views(rows, now)
        assert found == views_before(connection, now)
    assert {entry.identity for entry in found} == set(resets)
    assert len({entry.floors["background"] for entry in found}) > 1  # the windows' own counts reached the floors
    assert rows.rows <= 5 * len(resets)


@pytest.mark.parametrize("count", [1, 6, 20])
def test_views_read_three_statements_whatever_the_number_of_budgets(watch: Watch, count: int) -> None:
    items = [item(watch, 4000 - n, identity=f"installation:{n}", sessions=[SESSION_A]) for n in range(1, count + 1)]
    _post(watch, watch.shared, *items)
    now = watch.now()
    names = [(found["identity"], found["resource"]) for found in items]
    own = _own(watch.shared, now, *items)
    with watch.hub.pool.connection() as connection, connection.transaction():
        before, after = Counted(connection), Counted(connection)
        expected = views_before(before, now, names, own)
        assert store.views(after, now, names, own) == expected
        assert len(expected) == count
    assert (before.statements, after.statements) == (1 + 2 * count, 3)


@contextmanager
def as_it_was(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The route as it was: the device row read once more in its transaction (`models.dfx.platform_device`, before the
    report was stored) and the views per budget (`views_before`)."""
    record = store.record

    def record_before(connection: Any, device: Any, items: Any, now: datetime) -> None:
        assert dfx.platform_device(connection, device)
        record(connection, device, items, now)

    with monkeypatch.context() as patched:
        patched.setattr(store, "record", record_before)
        patched.setattr(store, "views", views_before)
        yield


def _statements(caplog: pytest.LogCaptureFixture, watch: Watch, body: dict[str, Any]) -> int:
    caplog.clear()
    answer = watch.fleet.client(watch.shared).post(PATH, json=body)
    assert answer.status_code == 200, answer.text
    [found] = [int(match.group(1)) for line in caplog.messages if (match := HUB_LINE.search(line))]
    return found


def test_the_route_reads_no_more_with_more_budgets(
    watch: Watch, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER)
    create(admin(watch), "DFX-Org", watch)  # one owner with an active hook
    apps = [{"slug": "dfx-agent", "events": ["push"]}, {"slug": "full", "events": sorted(EVENTS)}]
    owners = [{"owner": "dfx-org", "open": 3}]
    figures: dict[int, tuple[int, int]] = {}
    for count in (1, 6, 20, routes.MAX_BUDGETS):  # up to the contract's maximum, the figure V65 names
        budgets = [item(watch, 4000, identity=f"account:{count}{n}", sessions=[SESSION_A]) for n in range(count)]
        body = {"budgets": budgets, "apps": apps, "owners": owners}
        _statements(caplog, watch, body)  # the first report of these budgets: its kept report and write log
        now = _statements(caplog, watch, body)
        with as_it_was(monkeypatch):
            before = _statements(caplog, watch, body)
        figures[count] = (before, now)
        print(f"POST {PATH} budgets={count} apps=2 owners=1: statements before={before} now={now}")
    for count, (before, now) in figures.items():
        assert before - now == 2 * count - 1, figures
        assert now - figures[1][1] == count - 1, figures  # one word per budget, nothing more on the reading side
