"""U-HUB-models (timing, rule E-87, ADR-1191 section 6, pull request #1942): the access decision of a session
(`access.decide`, called in the request path of the placement of a main session and of a child session) answers
within 100 ms for each call at 1,000 candidates of one organization - further subscriptions released for it, each
with a complete reading, of one owner and of ten owners -, warm and right after a restart of the hub, whose start runs
the job `subscriptions.warm_signatures` before it serves. Every statement of it stays within the budget
(`statement_budget`).

Before #1942, on the base 70325f5 with the same seed on a one-core work VM, the decision took 134-167 ms right after a
restart (1,000 signature checks, about 40 ms, and the checks of the records' structure) and 64-99 ms warm (about
8,000 time texts read with `strptime`, about 45 ms). This file needs the release statement of #1930: without it the
statement alone takes 65-130 ms here after the seed's `VACUUM (ANALYZE)` (JIT compiling). The figures after #1942
are in finding F3 of `docs/platform/hub-call-inventory.md`. The volume is an estimate (#1930 names "a few dozen"
released subscriptions in production)."""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.crypto.keys import Identity
from agent_hub.db.pool import transaction
from agent_hub.models import quotas
from agent_hub.scheduler import settings
from agent_hub.subscriptions import summary, verdict
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_access import T0, _decide, _session, _settings
from tests.platform.hub.orgs.support import REGISTERED, insert_identity
from tests.platform.hub.quiet import quiet
from tests.platform.hub.usage.support import window

pytestmark = [pytest.mark.timing, pytest.mark.timeout(900)]

BOUND = 0.1
"""ADR-1191 section 1: every call within 100 ms, each single one."""
CANDIDATES = 1_000
TRIES = 20
SEEDED = ("hub.credential", "hub.subscription_use", "hub.subscription_quota", "hub.scope_epoch", "hub.org_member")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""


@pytest.fixture(autouse=True)
def bound(keys: Keys) -> Iterator[None]:
    settings.bind(keys.hub.config)
    yield
    settings.unbind()


def _owners(keys: Keys, count: int) -> list[str]:
    """The scene's reader and `count - 1` further members of the organization, each registered, consenting and with
    access to the workgroup of the scene's device, so the device opens their records (`eligible_owners`)."""
    found = [keys.bill.scene.reader.id]
    [(wg,)] = keys.rows(
        "SELECT d.wg_id::text FROM hub.wg_device d JOIN hub.wg w ON w.id = d.wg_id WHERE d.device_id = %s"
        " AND w.org_id = %s AND d.unassigned_seq IS NULL ORDER BY d.wg_id LIMIT 1",
        keys.device.id,
        keys.org,
    )
    for _ in range(count - 1):
        user = str(uuid7())
        insert_identity(keys.hub.pool, user, Identity.generate(), keys.hub.clock())
        keys.execute(
            "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq, consented)"
            " VALUES (%s, %s, 'user', 'member', 0, true)",
            keys.org,
            user,
        )
        keys.execute(
            "INSERT INTO hub.wg_access (wg_id, user_id, access, granted_seq) VALUES (%s, %s, 'write', 0)", wg, user
        )
        found.append(user)
    return found


Rows = tuple[list[tuple[Any, ...]], list[tuple[Any, ...]], list[tuple[Any, ...]]]


def _rows(keys: Keys, owners: list[str]) -> Rows:
    """`CANDIDATES` further subscriptions of `owners` in turn, released for the organization, sealed and signed as the
    credential routes store them, each read with its own 5-hour window and week that reset later."""
    now = keys.hub.clock()
    stored, uses, readings = [], [], []
    for number in range(CANDIDATES):
        owner, record = owners[number % len(owners)], uuid7()
        fields = credential_format.new_header(
            id=record, owner=owner, kind="claude_subscription", version=1, epoch=1, author=owner, ts=format_time(T0)
        )
        sealed = credential_format.seal_credential(secrets.token_bytes(32), fields, b"{}", REGISTERED[owner].sig)
        header = canonical(sealed["header"]).decode("ascii")
        ct, sig = b64u_decode(str(sealed["ct"])), b64u_decode(str(sealed["sig"]))
        stored.append((record, owner, header, ct, sig, now, now))
        uses.append((record, owner, json.dumps([keys.org]), T0))
        windows = [
            window("five_hour", float(number % 90), format_time(now + timedelta(hours=3, seconds=number))),
            window("seven_day", 10.0, format_time(now + timedelta(days=3, seconds=number))),
        ]
        fetched = now - timedelta(seconds=number + 1, milliseconds=number % 1000)
        readings.append((record, owner, json.dumps(windows), fetched, keys.device.id))
    return stored, uses, readings


@pytest.fixture(params=[1, 10], ids=["one owner", "ten owners"])
def estate(request: pytest.FixtureRequest, keys: Keys, migrated_db: HubDatabase) -> None:
    """The volume (module docstring) with the candidates of one or of ten owners, loaded as the fixture's setup
    (`statement_budget.fixture_setup`)."""
    with statement_budget.fixture_setup("estate"):
        _settings(keys, "subscription")
        owners = _owners(keys, request.param)
        stored, uses, readings = _rows(keys, owners)
        with keys.hub.pool.connection() as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, 1, %s)"
                " ON CONFLICT DO NOTHING",
                [(owner, T0) for owner in owners],
            )
            cursor.executemany(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " owner_kind, created_at, is_primary)"
                " VALUES (%s, %s, 'claude_subscription', 1, 1, %s, %s, %s, %s, 'user', %s, false)",
                stored,
            )
            cursor.executemany(
                "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
                " VALUES (%s, %s, false, %s, %s)",
                uses,
            )
            cursor.executemany(
                "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at,"
                " device_id) VALUES (%s, %s, %s, false, %s, %s)",
                readings,
            )
            cursor.execute("ANALYZE " + ", ".join(SEEDED))
        quiet(migrated_db, *SEEDED)


def _restart() -> None:
    """What a restart of the hub empties of the process: the kept signature checks, time texts and reset times."""
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()
    summary.ms_text.cache_clear()
    quotas._reset.cache_clear()


def _timed(call: Callable[[], object], before: Callable[[], object], tries: int) -> list[float]:
    """The duration of each of `tries` calls in seconds (ADR-1191 section 2: every single call); `before` runs ahead
    of each one, outside the measure."""
    found = []
    for _ in range(tries):
        before()
        started = time.perf_counter()
        call()
        found.append(time.perf_counter() - started)
    return found


@pytest.mark.usefixtures("estate")
def test_the_access_decision_answers_within_100_ms_at_a_thousand_candidates(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = keys.hub.clock()
    context = keys.hub.app.state.hub
    sessions: list[str] = []
    made: list[int] = []
    original = credential_format.verify_credential

    def counted(record: Any, key: bytes) -> dict[str, object]:
        made.append(1)
        return original(record, key)

    monkeypatch.setattr(credential_format, "verify_credential", counted)

    def started() -> None:
        sessions.append(_session(keys))
        made.clear()

    def decided() -> None:
        order = _decide(keys, sessions[-1], now)
        assert order is not None
        assert order.kind == "subscription"
        assert made == []  # no signature check in the request: the job or the earlier decisions made them

    jobs_ms: list[float] = []

    def restarted() -> None:
        _restart()
        begun = time.perf_counter()
        assert verdict.warm(lambda: transaction(context.pool), keys.hub.config.platform_root_key) == CANDIDATES
        jobs_ms.append((time.perf_counter() - begun) * 1000)
        started()

    figures = {
        "decide, right after a restart and the start job": _timed(decided, restarted, TRIES),
        "decide, warm": _timed(decided, started, TRIES),
    }
    with keys.hub.pool.connection() as connection:
        candidates = connection.execute(
            "SELECT jsonb_array_length(candidates) FROM hub.access_decision WHERE session_id = %s", (sessions[-1],)
        ).fetchone()
    assert candidates == (CANDIDATES,)
    print(
        "".join(
            f"\nE-87 {name}: {max(found) * 1000:.1f} ms; every call ms {[round(value * 1000, 1) for value in found]}"
            for name, found in figures.items()
        )
        + f"\nE-87 job subscriptions.warm_signatures (outside any request): ms {[round(ms, 1) for ms in jobs_ms]}"
    )
    assert all(max(found) < BOUND for found in figures.values()), figures
