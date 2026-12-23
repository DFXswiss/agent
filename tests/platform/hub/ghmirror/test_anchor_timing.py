"""U-HUB-ghmirror-anchor (timing, ADR-1191): every statement of the anchor's comparison (ADR-2032 S7,
`agent_hub.ghmirror.anchor`) stays within 100 ms on each single call, on a real PostgreSQL, at the volume of plan
section 9 - the mirror of `test_timing` (2 000 repositories, 50 of them with 1 000 pull requests each, six comments
and six actions each, 300 000 reasons) - and with a result of the anchor for every one of the 50 000 pull requests,
every fiftieth a difference, a year of its daily counts, and an `opened` action for every open pull request, so the
comment count of each is read.

The reconciliation hands over pages of 100 listed pull requests (`agent_hub.pulls.graphql.PAGE`); a repository of the
volume holds 50 open ones, so the measured page lists them and 50 the mirror holds closed, and its last page also reads
what GitHub no longer lists. The plan of each statement reads by its index or key and no table whole.
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.ghmirror import anchor
from agent_hub.pulls.graphql import Listed
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.ghmirror.test_timing import PULLS, REPOS, SEEDED, _seed, _uses
from tests.platform.hub.quiet import quiet

BOUND = 0.100
CALLS = 20
DAYS = 365
NOW = FIXED_NOW
PER = PULLS // REPOS
MIDDLE = REPOS // 2
REPO = UUID(f"01a2a000-0000-7000-8000-{MIDDLE:012x}")
"""The row of `hub.core_repo` of the repository in the middle (`test_timing._seed` names them so)."""
NAME = f"invented-org/repo-{MIDDLE}"


def _anchor_seed(owner: psycopg.Connection[Any]) -> None:
    """The anchor's results of every pull request of the volume, every fiftieth a counted difference, a year of its
    counts and an `opened` action for each open pull request."""
    owner.execute(
        "INSERT INTO hub.gh_anchor (repo_id, number, cause, fields, since, counted, changed_at)"
        " SELECT ('01a2a000-0000-7000-8000-' || lpad(to_hex((n - 1) / %s + 1), 12, '0'))::uuid, (n - 1) %% %s + 1,"
        " CASE WHEN n %% 50 = 0 THEN 'delivery_missing' ELSE 'equal' END,"
        " CASE WHEN n %% 50 = 0 THEN '{draft}'::text[] ELSE '{}'::text[] END, %s, n %% 50 = 0, %s"
        " FROM generate_series(1, %s) n",
        (PER, PER, NOW, NOW, PULLS),
    )
    owner.execute(
        "INSERT INTO hub.gh_anchor_count (day, cause, count) SELECT %s::date - d, c, 7"
        " FROM generate_series(0, %s) d, unnest(%s::text[]) c",
        (NOW, DAYS - 1, list(anchor.COUNTED)),
    )
    owner.execute(
        "INSERT INTO hub.gh_pull_event (id, pull_id, repository_id, number, action, at, actor_id, actor_login, seq,"
        " written_at, source) SELECT gen_random_uuid(), id, repository_id, number, 'opened', created_at, 5,"
        " 'dev-one', 1, %s, 'delivery' FROM hub.gh_pull WHERE state = 'open'",
        (NOW,),
    )
    owner.execute("ANALYZE hub.gh_anchor, hub.gh_anchor_count, hub.gh_pull_event")


def _listed() -> list[Listed]:
    """A page of 100: the 50 open pull requests of the middle repository and 50 the mirror holds closed."""
    numbers = [*range(20, PER + 1, 20), *[number for number in range(1, 60) if number % 20]][:100]
    return [
        Listed(number, NOW, f"{number:040x}", "MERGEABLE", "SUCCESS", 6, False, "develop", f"feature-{number}", ())
        for number in numbers
    ]


SLOWEST: dict[str, float] = {}


def _each_call(label: str, call: Callable[[], object]) -> None:
    call()  # the first call warms the plan cache, as the reader's first pass does
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        took = time.perf_counter() - started
        assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"
        SLOWEST[label] = max(SLOWEST.get(label, 0.0), took * 1000)


@pytest.mark.timing
def test_every_statement_of_the_anchor_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    _seed(owner, raw=False)
    _anchor_seed(owner)
    quiet(migrated_db, *SEEDED, "hub.gh_anchor", "hub.gh_anchor_count")
    pulls = _listed()
    numbers = sorted(pull.number for pull in pulls)
    unlisted = {"full_name": NAME, "seen": numbers, "repo_id": REPO, "limit": anchor.UNLISTED_MAX}
    mirror = {"numbers": numbers, "full_name": NAME, "repo_id": REPO}
    written = {
        "repo_id": REPO,
        "now": NOW,
        "numbers": numbers,
        "causes": ["delivery_missing"] * len(numbers),
        "fields": ["draft,labels"] * len(numbers),
        "since": [NOW] * len(numbers),
        "counted": [False] * len(numbers),
    }
    counted = {"day": NOW.date(), "causes": ["compared", "delivery_missing"], "counts": [100, 3]}
    _uses(writer, anchor.POSITION, (), "gh_position_pkey")
    assert len(numbers) == 100
    _uses(writer, anchor.UNLISTED, unlisted, "gh_pull_open", "gh_anchor_differs", "gh_repo_full_name")
    _uses(
        writer,
        anchor.MIRROR,
        mirror,
        "gh_repo_full_name",
        "gh_pull_repository_id_number_key",
        "gh_comment_issue",
        "gh_pull_event_once",
        "gh_anchor_pkey",
    )
    _uses(writer, anchor.WRITE, written, "gh_anchor_pkey")
    _uses(writer, anchor.COUNT, counted, "gh_anchor_count_pkey")
    rows = writer.execute(anchor.MIRROR, mirror).fetchall()
    assert len(rows) == len(numbers)
    assert all(row[1] and row[2] for row in rows)  # every listed pull request is in the mirror
    assert sum(1 for row in rows if row[12]) == PER // 20  # the open ones were seen opened: their comments counted
    assert set(anchor.STATEMENTS) == {anchor.POSITION, anchor.UNLISTED, anchor.MIRROR, anchor.WRITE, anchor.COUNT}
    with writer.transaction(force_rollback=True):
        _each_call("anchor.POSITION", lambda: writer.execute(anchor.POSITION).fetchone())
        _each_call("anchor.UNLISTED", lambda: writer.execute(anchor.UNLISTED, unlisted).fetchall())
        _each_call("anchor.MIRROR", lambda: writer.execute(anchor.MIRROR, mirror).fetchall())
        _each_call("anchor.WRITE", functools.partial(writer.execute, anchor.WRITE, written))
        _each_call("anchor.COUNT", functools.partial(writer.execute, anchor.COUNT, counted))
    # a whole page, first and last, in its own transaction as the reader runs it: once with every result written
    # (the first comparison and a settling page) and then with nothing to write
    seen = set(numbers)
    for label, at in (("first", NOW), ("settled", datetime(2026, 11, 21, 13, tzinfo=UTC)), ("unchanged", NOW)):
        started = time.perf_counter()
        with writer.transaction():
            anchor.compare_page(writer, REPO, NAME, pulls, seen, True, at)
        took = time.perf_counter() - started
        assert took <= BOUND, f"anchor.compare_page {label} took {took * 1000:.1f} ms (ADR-1191)"
        SLOWEST[f"anchor.compare_page {label}"] = took * 1000
    for label, slowest in sorted(SLOWEST.items(), key=lambda item: -item[1]):
        print(f"slowest {slowest:6.1f} ms  {label}")
