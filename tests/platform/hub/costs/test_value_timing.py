"""U-HUB-costs-value (timing, rule E-87, ADR-1191; ADR-1164 section 3a): the AI value overview and its settings within
the maximum with the subscriptions of both programs, at the volume of `lists_volume.py` and the largest settings write.
One test per file, as the files `test_lists_*timing.py`. Marked `timing`: it runs only in a measuring run."""

from __future__ import annotations

from functools import partial
from typing import Any

import psycopg
import pytest

from agent_hub.costs import pages, routes, value
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.costs.lists_volume import BOUND_MS, WHOLE, H, _named, ai, many
from tests.platform.hub.costs.value_support import Value
from tests.platform.hub.credentials.login_timing import TRIES
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions.outcome_support import all_measured
from tests.platform.hub.subscriptions.test_org_owned_timing import AtHub

__all__ = ["ai", "many"]


@pytest.mark.timing
def test_the_value_and_its_settings_answer_within_the_maximum_with_both_programs_at_the_cap(
    many: Value, migrated_db: HubDatabase, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Beside `many` as many records of the organization as one settings write assigns (`ASSIGNMENTS_MAX`), half of each
    program: the write of every tier and every one of them, each time all changed, the read of the settings and the
    overview with all of them, every single request measured at the hub (ADR-1191 section 2, `AtHub`) and every
    statement by the budget."""
    created = many.hour() - 40 * 24 * H
    with statement_budget.fixture_setup("the records of a write at the cap"):
        owner.execute(
            "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig,"
            f" updated_at, created_at, is_primary) SELECT {_named(7, 'n')}, %s, 'org', (%s::text[])[1 + n %% 2], 1, 1,"
            " 'h', '\\x00'::bytea, decode(repeat('00', 64), 'hex'), %s, %s, false"
            " FROM generate_series(1, %s::int) AS n",
            (many.org, list(value.PLANS), created, created, routes.ASSIGNMENTS_MAX),
        )
        all_measured(owner.execute)
    quiet(migrated_db, "hub.credential")
    named = [
        (str(record), value.PLANS[kind])
        for record, kind in owner.execute(
            "SELECT id, kind FROM hub.credential WHERE owner_id = %s AND created_at = %s AND id >= %s ORDER BY id",
            (many.org, created, "01930000-0000-7000-9007-000000000000"),
        ).fetchall()
    ]
    assert len(named) == routes.ASSIGNMENTS_MAX
    bodies = [
        {
            "prices": [{"tier": tier, "monthly_price_micro_usd": 30_000_000 + turn} for tier in value.TIERS],
            "assignments": [
                {"subscription_id": record, "tier": plans[(index // 2 + turn) % len(plans)]}
                for index, (record, plans) in enumerate(named)
            ],
        }
        for turn in range(2)
    ]
    everything = {"prices": len(value.TIERS), "assignments": routes.ASSIGNMENTS_MAX}

    def write(turn: int) -> None:
        assert many.settings(bodies[turn % 2])["written"] == everything

    def stored() -> None:
        response = many.stored()
        assert (response.status_code, len(response.json()["prices"])) == (200, len(value.TIERS)), response.text

    def overview(**choice: str) -> None:
        body = many.read(period="30d", **choice)
        assert "part" in choice or body["subscription"]["subscriptions"] > routes.ASSIGNMENTS_MAX

    hub = AtHub(many.costs, monkeypatch)
    took = {
        "PUT settings": max(hub.once(partial(write, turn)) for turn in range(2 * TRIES)),
        "GET settings": hub.slowest(stored),
        "GET value": hub.slowest(overview),
        "GET value, all": hub.slowest(partial(overview, **WHOLE)),
        "GET value, subscriptions": hub.slowest(partial(overview, part=pages.SUBSCRIPTIONS, limit="200")),
    }
    print({name: f"{seconds * 1000:.1f} ms" for name, seconds in took.items()})
    assert max(took.values()) * 1000 <= BOUND_MS, took
