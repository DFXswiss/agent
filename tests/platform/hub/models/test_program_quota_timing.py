"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the statements this change adds for the readings of the second
agent program's own subscription login answer within 100 ms each at a volume like production's - the write of a
reading (`agent_hub.subscriptions.store.UPSERT_FAMILY_READING`, through the device's outbox `POST /v1/device/outbox`
with a `quota` item that names the family), its read (`FAMILY_READING`, `store.family_reading`) and the second
program's own step that now reads it (`access.program_step`), a whole decision of a pinned session, and the push of a
reading that shows the subscription used up - which ends the streak marks of the family's key (`limits.read` with
`full`) and decides again for every session on that key and for the sessions without an access (`_again`, `_serve`)
inside the request.
Since the decision of 2026-12-22 (variant B) only a central executor that takes the measurement reads that quota: the
push of a reading from the polling device while it is none is refused (`binding.family_refused`, nothing stored), timed
as its own case, and the other cases push from that device named a central executor (`test_program_quota.as_central`:
the hub's read of the announced feature and runner version runs, only the certificate check is replaced).

The volume is the one of `test_program_limits_timing.py` (`_estate`: many sessions of many owners, a long log of
decisions and limits, many stored records of other owners) plus a reading kept for every stored subscription login of
another owner (`hub.subscription_quota`). It is an estimate of production's: no production row was read.

Before and after (CONTRIBUTING.md, "Every page within 100 ms": "measured the same way"): the base branch has none of
these calls - the write and the read are new, and its `program_step` read no reading - so this file has no figure on
the base (`AFTER_ONLY`); the base's figure of `access.program_step` and of the decision of a pinned session is the one
`test_program_limits_timing.py` measures there with `AGENT_HUB_E87_BEFORE=1`. CI never sets the variable."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.models import access, limits
from agent_hub.scheduler import settings
from agent_hub.subscriptions import store
from agent_hub.usage import binding
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _decide
from tests.platform.hub.models.test_program_limits import FAMILY, _now, _pinned, _record
from tests.platform.hub.models.test_program_limits_timing import (
    AFTER_ONLY,
    BOUND,
    SEEDED,
    _estate,
    _slowest,
    _slowest_prepared,
)
from tests.platform.hub.models.test_program_quota import announce, as_central
from tests.platform.hub.quiet import quiet

_READINGS = """
INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)
SELECT c.id, c.owner_id, '[{"window": "five_hour", "used_percent": 12, "resets_at": null, "severity": null}]'::jsonb,
  false, %(now)s - interval '1 minute', %(device)s
FROM hub.credential c WHERE c.kind IN ('claude_subscription', 'openai_subscription') AND c.owner_id <> %(writer)s
ON CONFLICT (credential_id) DO NOTHING
"""
"""A reading of every stored subscription login of another owner (`_estate` stored 100 000 records of other owners)."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    """The test hub's configuration bound, as in `test_program_limits_timing.py`: the decision reads its feature
    switches (`multi_agent` on in the test hub) and its keys from there; unbound every feature reads off and a task
    pinned to the second program gets no access (`feature_off`), and the `quota` handler drops a reading of the
    family (`agent_hub.usage.binding`)."""
    settings.bind(keys.hub.config)
    binding.bind(keys.hub.config)
    yield
    binding.unbind()
    settings.unbind()


def _body(keys: Keys, seconds: float, used: float) -> dict[str, Any]:
    reset = format_time(_now(keys) + timedelta(hours=2))
    return {
        "owner_id": keys.bill.scene.writer.id,
        "family": FAMILY,
        "windows": [{"window": "five_hour", "used_percent": used, "resets_at": reset, "severity": None}],
        "fetched_at": format_time(_now(keys) + timedelta(seconds=seconds)),
    }


@pytest.fixture
def pinned_estate(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> str:
    """The writer's pinned session over the volume of `_estate` and the readings of `_READINGS`, before the test's
    call; the load runs as marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk inserts are the
    test's own SQL, reported with the test, not hub work."""
    keys.bill.meter.subscribe(keys.bill.scene.writer)
    _record(keys, "subscription")
    codex = _pinned(keys, "subscription")
    with statement_budget.fixture_setup("pinned_estate"):
        _estate(keys, owner, codex)
        values = {"now": _now(keys), "device": keys.device.id, "writer": UUID(keys.bill.scene.writer.id)}
        with keys.hub.pool.connection() as connection, connection.transaction():
            connection.execute(_READINGS, values)
        owner.execute("ANALYZE hub.subscription_quota")
    quiet(migrated_db, *SEEDED, "hub.subscription_quota")  # the seed's checkpoints and autovacuum before the first call
    return codex


@AFTER_ONLY
@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_second_programs_quota_statements_answer_within_100_ms_at_production_volume(
    keys: Keys, pinned_estate: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = pinned_estate
    writer = UUID(keys.bill.scene.writer.id)
    now = _now(keys)
    meter = keys.bill.meter
    meter.desk.online(meter.low)  # the polling device of the writer
    counter = iter(range(1, 10_000))
    figures: dict[str, list[float]] = {}

    # decision of 2026-12-22 (variant B): a device that is no central executor is refused (`binding.family_refused` in
    # both handlers), nothing stored; then the polling device becomes the central executor that reads (`as_central`)
    def refused() -> None:
        assert meter.status("quota", _body(keys, -120, 40), meter.low) == ("rejected", "forbidden")

    figures["POST /v1/device/outbox (quota with family, refused: no central executor)"] = _slowest(refused)
    as_central(keys, monkeypatch, meter.low)

    def push() -> None:
        # each push a newer reading below 100 %: the write and the decision after it, never a move of the session
        assert meter.status("quota", _body(keys, -60 + next(counter) / 1000, 40), meter.low) == ("ok", None)

    def announced() -> None:
        announce(keys, meter.low)  # the executor's runner announces the measurement (outside the measure)

    figures["POST /v1/device/outbox (quota with family)"] = _slowest_prepared(announced, push)
    with keys.hub.pool.connection() as connection:
        # timed from the first call on, its result checked after
        readings: list[Any] = []
        figures["FAMILY_READING (store.family_reading)"] = _slowest(
            lambda: readings.append(store.family_reading(connection, writer, FAMILY))
        )
        found = readings[0]
        assert found is not None
        assert not found["unreadable"]
        facts = access.facts_of(connection, codex, now, keys.hub.config.platform_root_key)
        assert facts is not None
        figures["access.program_step (with the reading)"] = _slowest(lambda: access.program_step(connection, facts))
    figures["access.decide (pinned session, with the reading)"] = _slowest(
        lambda: _decide(keys, codex, now, again=True)
    )

    def used_up() -> None:
        # each push a newer reading at 100 % with a reset in the future: `limits.read` with `full=True`, the decision
        # again for every session on the family's key (`_again`) and `_serve` - their open rows inside the request
        # (`agent_hub.outbox.routes`), the decisions right after it (`agent_hub.models.pending`), with the writer's
        # pinned session of the volume on that key
        assert meter.status("quota", _body(keys, -60 + next(counter) / 1000, 100), meter.low) == ("ok", None)

    with keys.hub.pool.connection() as connection:
        on_key = limits.sessions_on(connection, [limits.own_key(writer, FAMILY)])
    assert UUID(codex) in on_key, on_key
    figures["POST /v1/device/outbox (quota with family, used up)"] = _slowest_prepared(announced, used_up)
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
    )
    assert all(max(found) < BOUND for found in figures.values()), figures
