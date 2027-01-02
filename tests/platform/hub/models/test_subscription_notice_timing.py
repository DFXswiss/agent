"""U-HUB-models (timing, rule E-87, ADR-1191 section 6): a device's report that a subscription needs a person
(`POST /v1/device/outbox`) reads which notifications about subscriptions that person has not read
(`agent_hub.subscriptions.need`) by the partial index of migration `20270102114100_notification_subscription_unread`,
however many notifications the person ever got.

The volume: the one of `test_org_program_need_timing.py` - an organization with 201 records, here of each kind in turn,
100,000 records of other owners - and every admin with `NOTIFICATIONS` other notifications, `READ` read ones about
subscriptions and `UNREAD` unread ones about subscriptions that no longer exist, beside an unread one of each record of
the organization. It is an estimate of production's: no production row was read.

The plans are judged in every test run over a small scene; the bound only by a measuring run (ADR-3753)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.notifications.view import LOGINS, SEVERAL
from agent_hub.subscriptions import need
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_org_program_need_timing import Measured, free  # noqa: F401 - a fixture
from tests.platform.hub.models.test_org_program_records_timing import _load
from tests.platform.hub.models.test_pinned import _desk
from tests.platform.hub.models.test_review_child_timing import TRIES, bound  # noqa: F401 - `bound` is a fixture
from tests.platform.hub.quiet import quiet
from tests.platform.kind_cases import each_kind

INDEX = "notification_subscription_unread"
NOTIFICATIONS, READ, UNREAD = 100_000, 20_000, 2_000
"""The notifications of each admin (module docstring)."""
_OTHER = """
INSERT INTO hub.notification (id, recipient_id, kind, org_id, created_at)
SELECT gen_random_uuid(), who, 'task.idle', %(org)s::uuid, %(now)s - i * interval '1 second'
FROM unnest(%(people)s::uuid[]) who, generate_series(1, %(count)s) i
"""
_ABOUT = """
INSERT INTO hub.notification (id, recipient_id, kind, ref, created_at, read_at)
SELECT gen_random_uuid(), who, 'subscription.attention', 'manual:' || gen_random_uuid() || ':token_refused',
  %(now)s - i * interval '1 second', CASE WHEN i <= %(read)s THEN %(now)s END
FROM unnest(%(people)s::uuid[]) who, generate_series(1, %(read)s + %(unread)s) i
"""
_OF_RECORDS = """
INSERT INTO hub.notification (id, recipient_id, kind, ref, created_at)
SELECT gen_random_uuid(), who, 'subscription.attention', 'manual:' || c.id || ':renewal_failed', %(now)s
FROM unnest(%(people)s::uuid[]) who, hub.credential c WHERE c.owner_id = %(org)s AND c.kind = %(kind)s
"""
_OF_KIND = """
UPDATE hub.credential SET kind = %(kind)s, is_primary = false
WHERE owner_id = %(org)s AND kind = 'openai_subscription' AND kind <> %(kind)s
"""
"""The volume's records of the organization as ones of the measured kind."""


def _seed(keys: Keys, kind: str, people: list[str], count: int, *, read: int, unread: int) -> None:
    values: dict[str, Any] = {"people": people, "count": count, "read": read, "unread": unread, "kind": kind}
    values |= {"now": keys.hub.clock(), "org": _desk(keys).org}
    with keys.hub.pool.connection() as connection, connection.transaction():
        for statement in (_OTHER, _ABOUT, _OF_RECORDS):
            connection.execute(statement, values)


def _plan(keys: Keys, statement: str, params: Any) -> str:
    with keys.hub.pool.connection() as connection:
        return "\n".join(str(row[0]) for row in connection.execute(f"EXPLAIN {statement}", params))


@each_kind()
def test_the_unread_notifications_about_subscriptions_are_read_by_their_index(
    keys: Keys, migrated_db: HubDatabase, subscription_kind: str
) -> None:
    person = keys.bill.scene.writer.id
    _seed(keys, subscription_kind, [person], 2_000, read=2_000, unread=10)
    quiet(migrated_db, "hub.notification")
    apart, record = list(need.APART), "01930060-0000-7000-8000-000000000060"
    about = _plan(keys, need._ABOUT, (person, apart, record, "manual:x:y"))
    assert INDEX in about, about
    several = _plan(keys, need._OPEN, (person, apart, keys.org))
    assert INDEX in several, several


@pytest.mark.timing
@pytest.mark.timeout(900)
@each_kind()
def test_a_report_that_tells_the_admins_answers_within_the_maximum_at_production_volume(
    keys: Keys,
    free: str,  # noqa: F811 - the fixture imported above
    migrated_db: HubDatabase,
    monkeypatch: pytest.MonkeyPatch,
    subscription_kind: str,
) -> None:
    org, meter = _desk(keys).org, keys.bill.meter
    people = [str(row[0]) for row in keys.rows(need._ORG_ADMINS, org)]
    with statement_budget.fixture_setup("notifications"):
        _load(keys, _OF_KIND, kind=subscription_kind, org=org)
        _seed(keys, subscription_kind, people, NOTIFICATIONS, read=READ, unread=UNREAD)
        quiet(migrated_db, "hub.credential", "hub.notification")
    records = [
        record
        for (record,) in keys.rows(
            "SELECT id::text FROM hub.credential WHERE owner_id = %s AND kind = %s"
            " AND id::text <> %s ORDER BY id LIMIT %s",
            org,
            subscription_kind,
            free,
            TRIES,
        )
    ]
    [elected] = [device for device in (meter.low, meter.high) if org in meter.poll_owners(device)]
    several = f"{SEVERAL}:{org}:{LOGINS}"

    def report(number: int, ago: int, cause: str) -> None:
        wanted = {"cause": cause, "blocker": "manual"}
        body = {"owner_id": org, "unavailable": True, "fetched_at": meter.time(-ago), "need": wanted}
        assert meter.status("quota", {**body, "subscription_id": records[number]}, elected) == ("ok", None)

    def grouped(number: int) -> None:
        # as before the one notification about several: every record of the organization has an unread one of its own
        keys.execute("DELETE FROM hub.notification WHERE ref = %s", several)
        again = "UPDATE hub.notification SET read_at = NULL WHERE kind = %s AND ref LIKE %s"
        keys.execute(again, need.KIND, "%:renewal_failed")
        report(number, 60, "token_expired")
        assert keys.rows("SELECT count(*) FROM hub.notification WHERE ref = %s", several) == [(len(people),)]

    def alone(number: int) -> None:
        report(number, 30, "address_unknown")

    measured = Measured(monkeypatch)
    measured.requests("the one about several", "POST", "/v1/device/outbox", grouped)
    measured.requests("the next cause of one", "POST", "/v1/device/outbox", alone)
    measured.hold()
