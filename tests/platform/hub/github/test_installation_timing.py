"""U-HUB-github (timing, ADR-1759 section 1, ADR-1191): `PUT /v1/github-identities/{id}/installation` answers every
single call within the maximum in the hub's process, and every database statement of it stays within the maximum, on a
real PostgreSQL with 50,000 company records of other organizations that hold an App with a chosen installation.

Each call is measured as ADR-1191 section 2 says, by the auto-fix timing test's timer around the hub app's whole ASGI
stack (`Timer`): `CALLS` calls that each change the choice (two choices in turn, so every call writes its row and its
audit entry) and `CALLS` identical repeats (unchanged). Every statement of the route is taken from the hub's own figures
(`agent_hub.http.timing.TIMINGS`, a fresh instance for the test): its largest single duration under the route's
owner. The 99th percentile and the median are printed only as an aid for reports.

The same test measures `PUT /v1/github-identities/{id}`, an open call of ADR-1191 section 5 whose App upsert this pull
request changed (`records._store_app`): `RECORD_CALLS` new versions with the same App; the upsert is held to the bound,
the call's figures are printed for `docs/platform/hub-call-inventory.md` ([M59](#m59))."""

from __future__ import annotations

import gc
from typing import Any

import psycopg
import pytest

from agent_hub.device.features import GITHUB_APP, GITHUB_ENABLEMENT, GITHUB_IDENTITIES
from agent_hub.dfx_app.identity import load
from agent_hub.github.identities import MAX_FURTHER
from agent_hub.http import limits, timing
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.github.support import Studio
from tests.platform.hub.pulls.routes.test_pulls_read_timing import V7
from tests.platform.hub.quiet import quiet

CALLS = 200
WARM = 20
OTHERS = 50_000
APP: dict[str, Any] = {"app_id": load().app_id, "slug": load().slug}
VOLUME = f"""
INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,
  created_at, is_primary)
SELECT {V7}, {V7}, 'github', 1, 1, '{{}}', decode(repeat('00', 28), 'hex'), decode(repeat('00', 64), 'hex'), %(now)s,
  'org', %(now)s, false
  FROM generate_series(1, {OTHERS});
INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at, installation_id, account_id)
SELECT id, %(app)s, %(slug)s, %(admin)s, %(now)s, 1000 + (random() * 100000)::int, 2000 + (random() * 100000)::int
  FROM hub.credential WHERE kind = 'github' AND owner_kind = 'org'
  AND id NOT IN (SELECT identity_id FROM hub.github_app);
ANALYZE hub.credential, hub.github_app
"""


def _record(studio: Studio) -> str:
    studio.announce(features=(GITHUB_IDENTITIES, GITHUB_ENABLEMENT, GITHUB_APP))
    record = studio.company()
    body = {
        "owner_id": record["header"]["owner"],
        "record": record,
        "expected_version": 0,
        "key": studio.key(record["header"]["epoch"]),
        "app": APP,
    }
    response = studio.scene.admin.browser.put(f"/v1/github-identities/{record['header']['id']}", json=body)
    assert response.status_code == 200, response.text
    return str(record["header"]["id"])


@pytest.mark.timing
def test_the_installation_route_and_each_of_its_statements_stay_below_the_maximum(
    studio: Studio, owner: psycopg.Connection[Any], migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    for kind in limits.PER_MINUTE:  # the test measures the route, not the rate limits of one client
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    hub = studio.hub
    record = _record(studio)
    now = hub.clock()
    values = {"now": now, "app": APP["app_id"], "slug": APP["slug"], "admin": studio.scene.admin.id}
    for statement in VOLUME.split(";"):  # the seed through the owner's own connection, outside the hub's figures
        if statement.strip():
            owner.execute(statement, values)
    quiet(migrated_db, "hub.credential", "hub.github_app")
    figures_now = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures_now)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    admin = studio.scene.admin.browser
    path = f"/v1/github-identities/{record}/installation"
    further = [{"installation_id": 7000 + n, "account_id": 9000 + n} for n in range(MAX_FURTHER)]
    choices: tuple[dict[str, Any], dict[str, Any]] = (
        {"installation_id": 4242, "account_id": 1001, "further": further},
        {"installation_id": 5353, "account_id": 2002, "further": []},
    )

    def call(choice: dict[str, Any]) -> None:
        hub.clock.advance(1)
        response = admin.put(path, json=choice)
        assert response.status_code == 200, response.text

    for index in range(WARM):
        call(choices[index % 2])
    gc.collect()
    measured: dict[str, list[float]] = {"changed": [], "unchanged": []}
    for index in range(CALLS):
        before = len(timer.seen)
        call(choices[index % 2])
        assert len(timer.seen) == before + 1
        measured["changed"].append(timer.seen[-1])
    for _ in range(CALLS):
        before = len(timer.seen)
        call(choices[1])
        measured["unchanged"].append(timer.seen[-1])
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    statements = [item for item in figures_now.snapshot().statements if "installation" in item.owner]
    assert statements, [item.owner for item in figures_now.snapshot().statements]
    for item in statements:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    over = {
        name: [round(value * 1000, 1) for value in found if value >= BOUND_SECONDS] for name, found in measured.items()
    }
    assert not any(over.values()), over
    slow = [
        (item.shape.text[:80], round(item.largest * 1000, 1)) for item in statements if item.largest >= BOUND_SECONDS
    ]
    assert slow == []
    _the_record_write_with_the_same_app(studio, record, timer, figures_now)


RECORD_CALLS = 50
"""New versions of the record written with the same App (each with a fresh epoch of the org key, sealed before the
call and outside the timer)."""


def _the_record_write_with_the_same_app(studio: Studio, record: str, timer: Timer, found: timing.Timings) -> None:
    """`PUT /v1/github-identities/{id}` (an open call of ADR-1191 section 5) writes the record's App row with the upsert
    this pull request changed (`records._store_app`, which keeps the choice of the same App): every call and the upsert
    measured; the upsert held to the bound, the call's figures printed for the inventory (its own state is open)."""
    admin, hub = studio.scene.admin.browser, studio.hub
    expected = 1
    durations: list[float] = []
    for version in range(2, 2 + RECORD_CALLS):
        sealed = studio.company(record_id=record, version=version)
        body = {
            "owner_id": sealed["header"]["owner"],
            "record": sealed,
            "expected_version": expected,
            "key": studio.key(sealed["header"]["epoch"]),
            "app": APP,
        }
        hub.clock.advance(1)
        before = len(timer.seen)
        response = admin.put(f"/v1/github-identities/{record}", json=body)
        assert response.status_code == 200, response.text
        assert len(timer.seen) == before + 1
        durations.append(timer.seen[-1])
        expected = version
    print("ms max/p99/median record write (same App)", [round(value, 1) for value in figures(durations)])
    upserts = [item for item in found.snapshot().statements if item.shape.text.startswith("INSERT INTO hub.github_app")]
    assert upserts, "the record write ran no upsert of its App"
    for item in upserts:
        print("statement ms largest", round(item.largest * 1000, 1), item.count, item.shape.text[:80])
    assert all(item.largest < BOUND_SECONDS for item in upserts), [round(i.largest * 1000, 1) for i in upserts]
