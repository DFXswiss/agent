"""U-HUB-ghinstall (timing, ADR-1191): every statement of the installations' walk and comparison stays within 100 ms on
each single call, on a real PostgreSQL, at a volume above production's (ADR-2032 S5a, plan section 9).

The job runs outside every request, but each statement holds rows a request may need, so each is bounded like a
request's. Seeded: `RAW` stored deliveries (more than a day at the measured peak of 6 417 an hour), every
`INSTALLATION_EVERY`th one of the installations' events, the rest of other events, so the walk's next delivery lies far
behind the newest one; `INSTALLATIONS` installations holding `HELD` repositories each and `REMOVED` removed rows each.
Measured: every statement of `walk.STATEMENTS` and `compare.STATEMENTS`, each call, never an average, each write in a
transaction rolled back, so every call writes the same rows. The plan of each reads by its key or the partial indexes
`github_delivery_raw_installations` and `gh_installation_repo_held`, and none reads a table whole.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.ghinstall import compare, walk
from agent_hub.github_access import MAX_INSTALLED
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase
from tests.platform.hub.ghinstall.support import APP_HOOK, APP_ID, hooks
from tests.platform.hub.quiet import quiet

BOUND = 0.100
CALLS = 20
RAW = 160_000
INSTALLATION_EVERY = 1_000
INSTALLATIONS = 50
HELD = 1_000
REMOVED = 1_000
NOW = FIXED_NOW
MIDDLE = INSTALLATIONS // 2
SEEDED = (
    "hub.github_delivery_raw",
    "hub.gh_installation",
    "hub.gh_installation_repo",
    "hub.gh_owner",
)
SLOWEST: dict[str, float] = {}


def _seed(owner: psycopg.Connection[Any]) -> None:
    owner.execute(
        "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, headers, body, size, digest,"
        " received_at) SELECT n, 'delivery-' || n, %s, CASE WHEN n %% %s = 0 THEN 'installation_repositories'"
        " ELSE 'pull_request' END, '{}', '{}'::bytea, 2, sha256('{}'::bytea),"
        " %s::timestamptz - (%s - n) * interval '500 milliseconds' FROM generate_series(1, %s) n",
        (APP_HOOK, INSTALLATION_EVERY, NOW, RAW, RAW),
    )
    owner.execute(
        "INSERT INTO hub.gh_owner (id, login, kind, seq, written_at, source)"
        " SELECT n, 'invented-org-' || n, 'organization', 1, %s, 'delivery' FROM generate_series(1, %s) n",
        (NOW, INSTALLATIONS),
    )
    owner.execute(
        "INSERT INTO hub.gh_installation (id, app_id, account_id, account_login, target_type, repository_selection,"
        " permissions, events, repos_known, as_of, seq, written_at, source) SELECT n, %s, n, 'invented-org-' || n,"
        " 'organization', 'selected', '{metadata:read}', '{push}', true, %s, 1, %s, 'delivery'"
        " FROM generate_series(1, %s) n",
        (APP_ID, NOW, NOW, INSTALLATIONS),
    )
    owner.execute(
        "INSERT INTO hub.gh_installation_repo (installation_id, repository_id, full_name, removed, seq, written_at,"
        " source) SELECT i, i * 100000 + r, 'invented-org-' || i || '/repo-' || r, r > %s, 1, %s, 'delivery'"
        " FROM generate_series(1, %s) i, generate_series(1, %s) r",
        (HELD, NOW, INSTALLATIONS, HELD + REMOVED),
    )
    owner.execute("UPDATE hub.gh_installation_position SET seq = %s WHERE id = 1", (RAW // 2 + 1,))
    owner.execute("ANALYZE " + ", ".join(SEEDED))


def _each_call(label: str, call: Callable[[], object]) -> None:
    call()  # the first call warms the plan cache, as the job's first pass does
    for index in range(CALLS):
        started = time.perf_counter()
        call()
        took = time.perf_counter() - started
        assert took <= BOUND, f"{label} call {index} took {took * 1000:.1f} ms (ADR-1191)"
        SLOWEST[label] = max(SLOWEST.get(label, 0.0), took * 1000)


BOUNDED = {"github_hook"}
"""The one table a plan may read whole: the webhooks an operator created, at most `webhooks.store.MAX_ACTIVE` active."""


def _uses(connection: psycopg.Connection[Any], statement: str, params: Any, *indexes: str) -> None:
    """The plan of `statement` names one of `indexes` and reads no table whole but `BOUNDED`."""
    rows = connection.execute("EXPLAIN " + statement, params).fetchall()
    plan = " ".join(str(row[0]) for row in rows)
    assert any(index in plan for index in indexes), (indexes, plan)
    assert set(re.findall(r"Seq Scan on (\w+)", plan)) <= BOUNDED, plan


def _rolled_back(writer: psycopg.Connection[Any], statement: str, params: Any) -> Callable[[], object]:
    def call() -> None:
        with writer.transaction(force_rollback=True):
            writer.execute(statement, params)

    return call


def _members(count: int) -> tuple[Any, ...]:
    ids = [MIDDLE * 100000 + n for n in range(1, count + 1)]
    names = [f"invented-org-{MIDDLE}/repo-{n}" for n in range(1, count + 1)]
    return (MIDDLE, 7, NOW, "delivery", ids, names, [False] * count)


@pytest.mark.timing
def test_every_statement_of_the_installations_stays_within_100_ms(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], migrated_db: HubDatabase
) -> None:
    hooks(writer, NOW)
    _seed(owner)
    quiet(migrated_db, *SEEDED)
    position = RAW // 2 + 1
    _uses(writer, walk.NEXT, (position,), "github_delivery_raw_installations")
    _uses(writer, compare.HELD, (MIDDLE, MAX_INSTALLED + 1), "gh_installation_repo_held", "gh_installation_repo_pkey")
    measured: dict[str, tuple[str, Any]] = {
        "walk.LOCK": (walk.LOCK, None),
        "walk.POSITION": (walk.POSITION, None),
        "walk.NEXT": (walk.NEXT, (position,)),
        "walk.ADVANCE": (walk.ADVANCE, (RAW, NOW, RAW)),
        "walk.READ": (walk.READ, (MIDDLE,)),
        "walk.WRITE": (
            walk.WRITE,
            {
                "id": MIDDLE,
                "app_id": APP_ID,
                "account_id": MIDDLE,
                "account_login": "invented-org-renamed",
                "target_type": "organization",
                "selection": "selected",
                "permissions": ["metadata:read"],
                "events": ["push"],
                "suspended": False,
                "deleted": False,
                "known": True,
                "reason": None,
                "as_of": NOW,
                "seq": 7,
                "at": NOW,
            },
        ),
        "walk.ACCOUNT": (walk.ACCOUNT, (MIDDLE, "invented-org-renamed", 7, NOW, MIDDLE)),
        "walk.OWNER": (walk.OWNER, (MIDDLE, "invented-org-renamed", "organization", 7, NOW)),
        "walk.MEMBERS": (walk.MEMBERS, _members(walk.BATCH)),
        "walk.REMOVE": (walk.REMOVE, (7, NOW, MIDDLE, MIDDLE * 100000 + 1)),
        "walk.RENAME": (walk.RENAME, ("invented-org-1/renamed", 7, NOW, MIDDLE, MIDDLE * 100000 + 1)),
        "compare.STATE": (compare.STATE, (MIDDLE,)),
        "compare.HELD": (compare.HELD, (MIDDLE, MAX_INSTALLED + 1)),
        "compare.SEED": (compare.SEED, (MIDDLE, APP_ID, NOW, NOW)),
        "compare.UNHELD": (
            compare.UNHELD,
            (NOW, MIDDLE, [MIDDLE * 100000 + n for n in range(1, walk.BATCH + 1)]),
        ),
    }
    named = [("walk", walk, walk.STATEMENTS), ("compare", compare, compare.STATEMENTS)]
    assert set(measured) == {
        f"{prefix}.{name}"
        for prefix, module, statements in named
        for name, value in vars(module).items()
        if name.isupper() and isinstance(value, str) and value in statements
    }
    for label, (statement, params) in measured.items():
        _each_call(label, _rolled_back(writer, statement, params))
    for label, slowest in sorted(SLOWEST.items(), key=lambda item: -item[1]):
        print(f"slowest {slowest:6.1f} ms  {label}")
