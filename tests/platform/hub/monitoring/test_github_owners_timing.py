"""U-HUB-ghmirror (timing, ADR-1191 sections 1, 2 and 6): every route of the owner mapping (ADR-2032 S3b,
`agent_hub.ghmirror.routes`) answers each single call within the maximum in the hub's process, on a real PostgreSQL, and
so does every statement under it.

The volume: `MAPPINGS` rows of `hub.gh_owner_map` of which every `OPEN_EVERY`th is open (far more GitHub owners than the
platform's organizations will ever map), and `hub.audit` with the audit rows of the central builds' route timing test
(`AUDIT_ROWS`, `SEED_AUDIT`), so each step's audit row is appended to a long chain whose head it reads.

Measured, `CALLS` calls of each path after `WARM` calls not counted and a full collection of the garbage of the seeding,
by the auto-fix timing test's timer around the hub app's whole stack (`Timer`, ADR-1191 section 2: from the hand-over of
the request to the app to the hand-over of the last byte of its answer); each call starts from its own state, written
through the owner's connection before the call and outside the timer (`ROUTES`):

- `PUT /v1/orgs/{org}/github-owners/{owner}`: a new request of an owner no row names, and the same organization's
  request again (it answers the open one and writes nothing);
- `POST /v1/platform/github-owners/{owner}/confirm`: a platform operator confirms an open request of its own owner;
- `DELETE /v1/orgs/{org}/github-owners/{owner}`: the organization's admin ends an open request (the admin's end reads
  the operator's role and the member's role), and a platform operator ends one.

The figures are printed (`pytest -s`); every request and every statement of the routes (`agent_hub.http.timing`) is
asserted below the maximum."""

from __future__ import annotations

import gc
from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures, ok
from tests.platform.hub.centralbuilds.test_routes_timing import AUDIT_ROWS, SEED_AUDIT
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import admin
from tests.platform.hub.monitoring.test_github_owners import confirm_path, confirming, path
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

MAPPINGS = 100_000
OPEN_EVERY = 10
OWNERS = MAPPINGS // OPEN_EVERY
"""Seeded owners with an open row each; every owner has `OPEN_EVERY` rows, the others ended."""
CALLS = 50
WARM = 10
SEED = f"""
INSERT INTO hub.gh_owner_map (id, owner, org_id, requested_by, requested_at, ended_by, ended_at)
SELECT {V7}, 'seed-' || ((n - 1) %% {OWNERS}), %(org)s, %(user)s, %(now)s - interval '30 days',
  CASE WHEN n <= {OWNERS} THEN NULL ELSE %(user)s::uuid END,
  CASE WHEN n <= {OWNERS} THEN NULL ELSE %(now)s - interval '29 days' END
  FROM generate_series(1, {MAPPINGS}) n;
ANALYZE hub.gh_owner_map
"""
OPEN_ROW = "INSERT INTO hub.gh_owner_map (id, owner, org_id, requested_by, requested_at) VALUES (%s, %s, %s, %s, %s)"
"""An open request of one owner, the state a confirmation or an end starts from."""
ROUTES = {
    "PUT /v1/orgs/{org}/github-owners/{owner} (asked)": "asked",
    "PUT /v1/orgs/{org}/github-owners/{owner} (again)": "again",
    "POST /v1/platform/github-owners/{owner}/confirm": "confirm",
    "DELETE /v1/orgs/{org}/github-owners/{owner} (admin)": "end",
    "DELETE /v1/orgs/{org}/github-owners/{owner} (operator)": "close",
}
"""Each measured path and the prefix of the logins its calls use, one login per call."""
Path = tuple[Callable[[str], Any], Callable[[str], Any]]
"""A measured call of a login and what brings that login to the state the call starts from (`calls`)."""


def seed(watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    """The mapping's rows and the audit chain at volume (module docstring), quieted before the first timed call."""
    values = {"org": UUID(watch.mine.id), "user": UUID(watch.admin.id), "now": watch.hub.clock()}
    for statement in SEED.split(";"):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    found = owner.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
    head, last, at = (0, "0" * 64, watch.hub.clock()) if found is None else (found[0], found[1], found[2])
    owner.execute(SEED_AUDIT, {"head": head, "hash": last, "at": at, "count": AUDIT_ROWS})
    owner.execute("ANALYZE hub.audit")
    quiet(migrated_db, "hub.gh_owner_map", "hub.audit")


def opened(watch: Watch, owner: psycopg.Connection[Any], login: str) -> str:
    """An open request of `login` by the measured organization, written outside the app; answers its ID."""
    now = watch.hub.clock()
    made = uuid7(int(now.timestamp() * 1000))
    owner.execute(OPEN_ROW, (UUID(made), login, UUID(watch.mine.id), UUID(watch.admin.id), now))
    return made


def calls(watch: Watch, owner: psycopg.Connection[Any]) -> dict[str, Path]:
    """Per prefix of `ROUTES`: the measured call of a login and what brings that login to the state the call starts
    from, run before the call and outside the timer."""
    org, operator = watch.mine.id, admin(watch)
    ids: dict[str, str] = {}

    def nothing(_login: str) -> None:
        """The path starts from no state of its own."""

    def asked(login: str) -> None:
        answer = ok(watch.admin.browser.put(path(org, login), json={}))
        assert (answer["owner"], answer["confirmed"]) == (login, False)

    def again(_login: str) -> None:
        assert ok(watch.admin.browser.put(path(org, "again"), json={}))["id"] == ids["again"]

    def open_one(login: str) -> None:
        ids[login] = opened(watch, owner, login)

    def confirm(login: str) -> None:
        answer = ok(operator.browser.post(confirm_path(login), json=confirming(ids[login])))
        assert (answer["id"], answer["confirmed"]) == (ids[login], True)

    def end(login: str) -> None:
        assert ok(watch.admin.browser.delete(path(org, login)))["id"] == ids[login]

    def close(login: str) -> None:
        assert ok(operator.browser.delete(path(org, login)))["id"] == ids[login]

    ids["again"] = opened(watch, owner, "again")
    return {
        "asked": (asked, nothing),
        "again": (again, nothing),
        "confirm": (confirm, open_one),
        "end": (end, open_one),
        "close": (close, open_one),
    }


def measure(timer: Timer, prefix: str, call: Callable[[str], Any], reset: Callable[[str], Any]) -> list[float]:
    """The durations of `CALLS` calls of a path in seconds, after `WARM` calls not counted and a full collection of the
    garbage left before the loop; each call takes a login of its own (`<prefix>-<n>`)."""
    for number in range(WARM):
        reset(f"{prefix}-{number}")
        call(f"{prefix}-{number}")
    gc.collect()
    found = []
    for number in range(WARM, WARM + CALLS):
        reset(f"{prefix}-{number}")
        before = len(timer.seen)
        call(f"{prefix}-{number}")
        assert len(timer.seen) == before + 1, prefix
        found.append(timer.seen[-1])
    return found


@pytest.mark.timing
def test_every_route_of_the_owner_mapping_stays_below_the_maximum(
    watch: Watch, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the routes, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    seed(watch, owner, migrated_db)
    made = calls(watch, owner)
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    timer = Timer(watch.hub.app.middleware_stack)
    monkeypatch.setattr(watch.hub.app, "middleware_stack", timer)
    measured = {name: measure(timer, prefix, *made[prefix]) for name, prefix in ROUTES.items()}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    statements = [entry for entry in found.snapshot().statements if "github-owners" in entry.owner]
    for entry in statements:
        print("statement ms largest", round(entry.largest * 1000, 1), entry.shape.text[:80])
    assert statements
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: values for name, values in over.items() if values}
    slow = [(round(entry.largest * 1000, 1), entry.shape.text[:80]) for entry in statements]
    assert all(entry.largest < BOUND_SECONDS for entry in statements), slow
