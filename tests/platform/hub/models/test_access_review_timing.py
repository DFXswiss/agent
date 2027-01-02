"""U-HUB-models (timing, ADR-1191 sections 2, 4 and 6; hub call inventory F-PR5736): a pass of the periodic access
review (`agent_hub.models.occasions.review`) at a volume like production's on 2027-01-02 keeps every single statement
within the maximum, and sends a fixed number of statements: what a look reads by the session's ID alone comes in sets
(`access.Piece`), once per `access.PIECE` sessions, never once per session.

The volume (`tests/platform/hub/models/review_estate.py`, an estimate, no production row was read): 2,124 sessions
due in the pass - 1,822 subagents whose turn ended, in 418 groups of owner, organization, device and access, 102
working subagents and 200 main sessions - of 38 owners on 11 devices with 12 released subscriptions, in front of the
history of the model timing tests (`test_program_limits_timing.volume`). The first pass decides for the sessions the
one walk would place elsewhere than the estate did; the passes measured after it find every order as it stays, which
is what production's passes find (inventory F-PR5736).

The pass is the turn of a job, not a request: its whole duration is reported and not bounded here. Each statement is
bounded, by the hub's own measure (`agent_hub.http.timing`), and the bound is judged only by a measuring run
(ADR-3753). The pass before the change is measured by this same file on the source of the base branch, run with
`AGENT_HUB_E87_BEFORE=1` (`BEFORE`, as `test_program_limits_timing.py` describes); CI never sets the variable."""

from __future__ import annotations

import math
import time
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from agent_hub.http import maximum, timing
from agent_hub.models import access, occasions
from agent_hub.scheduler import settings
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models import review_estate
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_program_limits_timing import BEFORE
from tests.platform.hub.quiet import quiet

if not BEFORE:  # the base branch has no set reads (module docstring)
    from agent_hub.models import assigned

BOUND = maximum.DEFAULT_SECONDS
"""ADR-1191 section 1: every statement within the maximum, each single one."""
PASSES = 3
PER_LOOK = 4.5
"""The most statements of a pass per session it looks at: 4.22 measured (the transaction of each look, the limits that
refused the session itself and the admin's organizations of each look, the rights profile of each main session, and
five set statements per piece). A look that reads its own rows again sends four more."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


@pytest.fixture
def due(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> review_estate.Estate:
    """The estate (module docstring) with its first pass made, loaded as the fixture's setup
    (`statement_budget.fixture_setup`)."""
    with statement_budget.fixture_setup("due"):
        built = review_estate.estate(keys, owner, migrated_db)
        assert occasions.review(keys.hub) == review_estate.DUE
        keys.hub.clock.advance(occasions.REVIEW_SECONDS)
        quiet(migrated_db, *review_estate.SEEDED)
        return built


def _decisions(keys: Keys) -> int:
    [(found,)] = keys.rows("SELECT count(*) FROM hub.access_decision")
    return int(found)


def _sent(found: list[timing.StatementFigures], statement: str) -> int:
    digest = timing.shape_of(statement).digest
    return sum(item.count for item in found if item.shape.digest == digest)


@pytest.mark.timing
@pytest.mark.timeout(3600)
def test_a_pass_of_the_review_keeps_every_statement_within_the_maximum_and_reads_in_sets(
    keys: Keys, due: review_estate.Estate
) -> None:
    side = "the base branch" if BEFORE else "this change"
    pieces = math.ceil(review_estate.DUE / (1 if BEFORE else access.PIECE))
    for number in range(PASSES):
        label, decided = f"access-review-pass-{number}", _decisions(keys)
        with timing.attributed(label), contracts_after():
            started = time.perf_counter()
            looked = occasions.review(keys.hub)
            wall = time.perf_counter() - started
        found = [item for item in timing.TIMINGS.snapshot().statements if item.owner.endswith(label)]
        count, seconds = sum(item.count for item in found), sum(item.seconds for item in found)
        slowest = max(found, key=lambda item: item.largest)
        lines = [
            f"\nF-PR5736 pass {number} of {side}: {looked} sessions looked at, {_decisions(keys) - decided}"
            f" decided, {wall * 1000:.0f} ms, {count} statements ({count / looked:.2f} per session) in"
            f" {seconds * 1000:.0f} ms, slowest {slowest.largest * 1000:.1f} ms: {slowest.shape.text[:80]}"
        ]
        for item in sorted(found, key=lambda item: -item.seconds)[:12]:
            lines.append(
                f"\nF-PR5736 pass {number} statement x{item.count} total {item.seconds * 1000:.1f} ms largest"
                f" {item.largest * 1000:.1f} ms: {item.shape.text[:100]}"
            )
        print("".join(lines))
        keys.hub.clock.advance(occasions.REVIEW_SECONDS)
        assert looked == review_estate.DUE == len(due.sessions)
        assert _decisions(keys) == decided  # every order stays: the pass is the one production makes
        if BEFORE:
            continue
        assert all(item.largest < BOUND for item in found), [(item.shape.text, item.largest) for item in found]
        # the rows of a session come in sets, once per piece, and never by a statement of its own
        sets = (access.SESSIONS, access.CURRENTS, access.RUNS_OF, assigned.OWN)
        assert [_sent(found, statement) for statement in sets] == [pieces] * len(sets)
        singles = (access.SESSION, access.CURRENT, access.RUNS, assigned.COUNT)
        assert [_sent(found, statement) for statement in singles] == [0] * len(singles)
        assert _sent(found, assigned.TOTAL) <= 2 * pieces
        assert count <= PER_LOOK * looked, count
