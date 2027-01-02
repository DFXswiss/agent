"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): the statements this change adds for the readings of the second
agent program's own subscription login answer within the maximum each at a volume like production's - the write of a
reading (`agent_hub.subscriptions.store.UPSERT_FAMILY_READING`, through the device's outbox `POST /v1/device/outbox`
with a `quota` item that names the family), its read (`FAMILY_READING`, `store.family_reading`) and the second
program's own step that now reads it (`access.own_step`), a whole decision of a pinned session, and the push of a
reading that shows the subscription used up - which ends the streak marks of the family's key (`limits.read` with
`full`) and decides again for every session on that key and for the sessions without an access (`_again`, `_serve`)
inside the request.
The device the one election names pushes the reading, with a central executor or without one
(`agent_hub.usage.polling`); a push of another device is refused and timed as its own case. A device becomes a central
executor by `test_program_quota.as_central`: the hub's read of the announced feature and runner version runs, only the
certificate check is replaced.

The volume is the one of `test_program_limits_timing.py` (`_estate`: many sessions of many owners, a long log of
decisions and limits, many stored records of other owners) plus a reading kept for every stored subscription login of
another owner (`hub.subscription_quota`) and `BLOCKS` blocks of the writer's own key of the family, each ended by a
write that kept the login, and as many that a reading ended, all since the login was written: a reading that ends the
one open block goes through all of them for a confirmed one (`limits._CONFIRMED`). It is an estimate of production's:
no production row was read.

Before and after (CONTRIBUTING.md, the rule of the maximum response times: "measured the same way"), per test:

- `test_the_second_programs_quota_statements_answer_within_the_maximum_at_production_volume` found none of its calls on
  its base - the write and the read were new, and that base's own step read no reading - so it has no base figure
  (`AFTER_ONLY`); the base's figure of `access.own_step` and of the decision of a pinned session is the one
  `test_program_limits_timing.py` measures there with `AGENT_HUB_E87_BEFORE=1`.
- `test_a_quota_push_with_family_of_a_user_and_of_an_organization_answers_within_the_maximum` (#1979) runs the forms of
  a user's reading on today's base as well, with `AGENT_HUB_E87_BEFORE=1` (`BEFORE`); the forms of an organization that
  holds the family's record exist only on the head and run only after.

CI never sets the variable."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import b64u_encode, format_time
from agent_hub.models import access, limits
from agent_hub.scheduler import settings
from agent_hub.subscriptions import store
from agent_hub.usage import binding
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import _decide, _settings
from tests.platform.hub.models.test_program_limits import FAMILY, _now, _pinned, _record
from tests.platform.hub.models.test_program_limits_timing import (
    AFTER_ONLY,
    BEFORE,
    BOUND,
    SEEDED,
    TRIES,
    _block,
    _blocks,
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


BLOCKS = 5_000
_BLOCKS = """
INSERT INTO hub.access_limit (id, access_key, kind, identity, at, ended_at, ended_by, org_id, session_id, device_id,
  created_at)
SELECT gen_random_uuid(), %(key)s, 'blocked', (SELECT r.id::text FROM hub.credential r
  WHERE r.owner_id = %(writer)s::uuid AND r.kind = 'openai_subscription' AND r.is_primary), t.at,
  t.at + interval '5 seconds', c.cause, s.org_id, s.id, s.device_id, t.at
FROM hub.session s, generate_series(1, %(blocks)s) i CROSS JOIN (VALUES (NULL, 1), ('reading', 2)) c(cause, day)
CROSS JOIN LATERAL (SELECT %(now)s - make_interval(days => c.day, secs => 10 * i) AS at) t
WHERE s.id = %(session)s
"""
"""The ended blocks of the writer's own key of the family (module docstring), each of the record marked now."""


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
            key = limits.own_key(keys.bill.scene.writer.id, FAMILY)
            connection.execute(_BLOCKS, {**values, "key": key, "blocks": BLOCKS, "session": codex})
            # the login is older than all of these blocks
            connection.execute(
                "UPDATE hub.credential SET updated_at = %s WHERE owner_id = %s",
                (_now(keys) - timedelta(days=3), keys.bill.scene.writer.id),
            )
        owner.execute("ANALYZE hub.access_limit")
        owner.execute("ANALYZE hub.subscription_quota")
    quiet(migrated_db, *SEEDED, "hub.subscription_quota")  # the seed's checkpoints and autovacuum before the first call
    return codex


@AFTER_ONLY
@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_second_programs_quota_statements_answer_within_the_maximum_at_production_volume(
    keys: Keys, pinned_estate: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex = pinned_estate
    writer = UUID(keys.bill.scene.writer.id)
    now = _now(keys)
    meter = keys.bill.meter
    meter.desk.online(meter.low)  # the polling device of the writer
    counter = iter(range(1, 10_000))
    figures: dict[str, list[float]] = {}

    # a device the election does not name is refused, nothing stored; without a central executor the owner's online
    # device with the newest runner reads, among equals (as here) the one with the smallest ID; then that device
    # becomes the central executor that reads (`as_central`)
    def refused() -> None:
        assert meter.status("quota", _body(keys, -120, 40), meter.high) == ("rejected", "forbidden")

    as_central(keys, monkeypatch)
    figures["POST /v1/device/outbox (quota with family, refused: not the elected device)"] = _slowest(refused)

    def push() -> None:
        # each push a newer reading below 100 %: the write and the decision after it, never a move of the session
        assert meter.status("quota", _body(keys, -60 + next(counter) / 1000, 40), meter.low) == ("ok", None)

    figures["POST /v1/device/outbox (quota with family, no central executor)"] = _slowest(push)
    as_central(keys, monkeypatch, meter.low)

    def announced() -> None:
        # the executor is online before every timed call, as one that sends heartbeats is (all the calls together take
        # longer than the hub's online window), and its runner announces the measurement; both outside the measure
        meter.desk.online(meter.low)
        announce(keys, meter.low)

    figures["POST /v1/device/outbox (quota with family)"] = _slowest_prepared(announced, push)
    own = limits.own_key(writer, FAMILY)

    def blocked() -> None:
        announced()
        _block(keys, own, codex, _now(keys) - timedelta(minutes=2))  # the push before ended the one before

    figures["POST /v1/device/outbox (quota with family, ends a block)"] = _slowest_prepared(blocked, push)
    assert _blocks(keys, own) == 0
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
        figures["access.own_step (with the reading)"] = _slowest(
            lambda: access.own_step(connection, facts, "subscription")
        )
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
    _report(figures)


def _report(figures: dict[str, list[float]]) -> None:
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
    )
    assert all(max(found) < BOUND for found in figures.values()), figures


def _org_holds_the_record(keys: Keys) -> None:
    """The organization's primary record of the family's subscription (ADR-1882 as amended on 2026-12-21) and its
    credential key held by the scene's device, which is then the organization's polling device (`polling.poll_owners`
    of an organization), with a session pinned to the family on the record (its order `shared` with the record's ID)."""
    from tests.platform.hub.models.test_org_program_records import _further  # noqa: PLC0415
    from tests.platform.hub.models.test_review_child_org import _pinned_main  # noqa: PLC0415

    _session, record = _pinned_main(keys, crossing=True)  # the writer has a login of the family as well
    # its reading is from before every timed report: the hub keeps the newest one and ignores a report older than it
    keys.execute(
        "UPDATE hub.subscription_quota SET fetched_at = %s WHERE credential_id = %s",
        _now(keys) - timedelta(minutes=5),
        record,
    )
    _further(keys)  # a second one, whose readings name it by its ID
    _settings(keys)  # no crossing any more: the record's reading would outrank the writer's own login without one
    keys.online(keys.device)


def _kept(keys: Keys, owner_id: str, record: str | None) -> tuple[list[tuple[str, float]], bool]:
    """The stored reading of the owner's login of the family, `record` or without one the primary one: the use of each
    window, and whether the login is unreadable."""
    [(windows, unreadable)] = keys.rows(
        "SELECT q.windows, q.unreadable FROM hub.credential c JOIN hub.subscription_quota q ON q.credential_id = c.id"
        " WHERE c.owner_id = %s AND c.kind = 'openai_subscription'"
        " AND (c.id = %s::uuid OR (%s::uuid IS NULL AND c.is_primary))",
        owner_id,
        record,
        record,
    )
    return [(entry["window"], entry["used_percent"]) for entry in windows or ()], unreadable


@pytest.fixture
def readers(keys: Keys, owner: psycopg.Connection[Any], migrated_db: HubDatabase) -> None:
    """The volume of `_estate` around the writer's own login and a session pinned to it, and - not on the base - the
    organization's record with a session on it, loaded as the fixture's setup (`statement_budget.fixture_setup`): its
    bulk loads are test data, never a call of the hub. The session on the organization's record is placed before the
    writer has a login of their own, which would serve it first."""
    with statement_budget.fixture_setup("readers"):
        keys.bill.meter.subscribe(keys.bill.scene.writer)
        if not BEFORE:
            _org_holds_the_record(keys)
        _record(keys, "subscription")
        _estate(keys, owner, _pinned(keys, "subscription"))
        quiet(migrated_db, *SEEDED)


@pytest.mark.timing
@pytest.mark.timeout(900)
@pytest.mark.usefixtures("readers")
def test_a_quota_push_with_family_of_a_user_and_of_an_organization_answers_within_the_maximum(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`POST /v1/device/outbox` with a `quota` item that names the family (an open call, ADR-1191 section 5, V2), every
    single request at the volume of `_estate`: the reading of a user's own login and - since #1979 - of an
    organization that holds the family's subscription record, each with windows and with `unavailable`, a reading
    that names the end of the login and the need that says it is near (`_warned`). Run on the base branch with
    `AGENT_HUB_E87_BEFORE=1` for the user's figures before and after (`BEFORE`; the base has no record of an
    organization of the family, so its forms run only after).
    Both polling devices are central executors that take the measurement (`as_central`), each push announced again
    outside the measure. After each series the stored reading is the one its pushes reported (`_kept`): a report the
    hub ignores is less work than one it keeps."""
    meter = keys.bill.meter
    counter = iter(range(1, 10_000))
    as_central(keys, monkeypatch, meter.low, *(() if BEFORE else (keys.device,)))

    def push(
        owner_id: str, device: Any, *, unavailable: bool = False, record: str | None = None, **said: object
    ) -> None:
        body = {**_body(keys, -60 + next(counter) / 1000, 40), **said}
        if record is not None:
            body["subscription_id"] = record
        body["owner_id"] = owner_id
        if unavailable:
            del body["windows"]
            body["unavailable"] = True
        assert meter.status("quota", body, device) == ("ok", None)

    writer = keys.bill.scene.writer.id

    # the polling device - the writer's, or the organization's - online before every timed call, as one that sends
    # heartbeats is: all the calls together take longer than the hub's online window
    def low() -> None:
        meter.desk.online(meter.low)
        announce(keys, meter.low)

    def org_device() -> None:
        meter.desk.online(keys.device)
        announce(keys, keys.device)

    figures: dict[str, list[float]] = {}

    def series(
        name: str, prepare: Callable[[], None], owner_id: str, device: Any, *, record: str | None = None
    ) -> None:
        figures[f"POST /v1/device/outbox ({name}, windows)"] = _slowest_prepared(
            prepare, lambda: push(owner_id, device, record=record)
        )
        assert _kept(keys, owner_id, record) == ([("five_hour", 40)], False), name
        figures[f"POST /v1/device/outbox ({name}, unavailable)"] = _slowest_prepared(
            prepare, lambda: push(owner_id, device, unavailable=True, record=record)
        )
        assert _kept(keys, owner_id, record) == ([], True), name

    series("quota with family, a user", low, writer, meter.low)
    if not BEFORE:
        org = keys.org
        series("quota with family, an organization", org_device, org, keys.device)
        [(further, sig)] = keys.rows(
            "SELECT id::text, sig FROM hub.credential WHERE owner_id = %s AND kind = 'openai_subscription'"
            " AND NOT is_primary",
            org,
        )
        series("quota with family and record", org_device, org, keys.device, record=further)
        # with the end of the login the device read (ADR-092 section 2), which is kept with the record and its history
        copy = {"id": further, "sig": b64u_encode(bytes(sig))}
        days = iter(range(30, 10_000))
        start = _now(keys)  # one time for all: every push moves the hub's clock

        def ending(day: int) -> None:
            ends = format_time(start + timedelta(days=day))
            push(org, keys.device, record=further, read_copy=copy, login_ends_at=ends)

        def kept() -> int:
            [(count,)] = keys.rows(
                "SELECT count(*) FROM hub.row_history WHERE table_name = 'credential' AND row_key->>'id' = %s"
                " AND jsonb_exists(old_values, 'login_ends_at')",
                further,
            )
            return int(count)

        name = "POST /v1/device/outbox (quota with the end of a login, "
        figures[f"{name}another one each time)"] = _slowest_prepared(org_device, lambda: ending(next(days)))
        written = kept()
        assert written == TRIES
        same = next(days)
        ending(same)
        figures[f"{name}the one kept already)"] = _slowest_prepared(org_device, lambda: ending(same))
        assert kept() == written + 1
        for case, seconds, cause in (("left out", 1, "renewal_failed"), ("taken", 600, "login_ending")):
            figures[f"POST /v1/device/outbox (need login_ending, {case})"] = _warned(
                keys, org_device, copy, seconds, cause
            )
    _report(figures)


def _warned(
    keys: Keys, prepare: Callable[[], None], copy: dict[str, Any], seconds: float, expected: str
) -> list[float]:
    """The pushes of the need of a login that ends soon, each over the refusal another device reported `seconds` ago
    (`agent_hub.subscriptions.need._WORKS`): left out while no reading worked after it, and taken once one did. The
    cause the hub keeps after them is the `expected` one. The login is older than every refusal (the scene stores it
    ahead of the hub's clock), so it proves nothing."""
    record = copy["id"]
    keys.execute("UPDATE hub.credential SET updated_at = %s WHERE id = %s", _now(keys) - timedelta(days=1), record)

    def refused() -> None:
        prepare()
        at = _now(keys) - timedelta(seconds=seconds)
        keys.execute(
            "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
            " VALUES (%s, %s, 'renewal_failed', 'manual', %s, %s, %s) ON CONFLICT (credential_id)"
            " DO UPDATE SET cause = EXCLUDED.cause, since = EXCLUDED.since, fetched_at = EXCLUDED.fetched_at",
            record, keys.org, at, at, keys.device.id,
        )  # fmt: skip

    def push() -> None:
        body = {"owner_id": keys.org, "subscription_id": record, "unavailable": True, "read_copy": copy}
        body |= {"fetched_at": format_time(_now(keys)), "need": {"cause": "login_ending", "blocker": "manual"}}
        assert keys.bill.meter.status("quota", body, keys.device) == ("ok", None)

    found = _slowest_prepared(refused, push)
    assert keys.rows("SELECT cause FROM hub.subscription_need WHERE credential_id = %s", record) == [(expected,)]
    return found
