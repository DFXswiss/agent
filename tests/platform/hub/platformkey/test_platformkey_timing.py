"""U-HUB-platformkey (timing, rule E-87, ADR-1191 section 6), ADR-1892: `GET /v1/device/platform-key` with the
condition that hands a platform device users' keys only answers within the maximum for each call, also when most stored
rows belong to no user (organizations' seals of the time of #1892 and #1913) and stand before the users' rows of the
page. Each call is measured through the hub's application, from the request to the last byte of its answer."""

from __future__ import annotations

import secrets

import pytest

from agent_hub.crypto.ids import uuid7
from tests.platform.hub import statement_budget
from tests.platform.hub.credentials.login_timing import BOUND, report, slowest, status
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.platformkey.test_platformkey import certificate, key_wrap, post_root

FILTERED = 5000
"""Stored rows of owners that are no user, all ordered before the users' rows."""


@pytest.fixture
def device(desk: Desk) -> Actor:
    """The platform device with the stored rows (module docstring), seeded before the test's call; the inserts run as
    marked fixture setup (`tests/platform/hub/statement_budget.py`): the test's own SQL, reported with the test, not hub
    work."""
    found, _ = desk.fleet.platform_device()
    post_root(desk, {"certificate": certificate(desk, 1), "wraps": [key_wrap(found, 1)]})
    users = [desk.scene.writer.id, desk.scene.reader.id, desk.scene.admin.id]
    with (
        statement_budget.fixture_setup("device"),
        desk.hub.pool.connection() as connection,
        connection.transaction(),
    ):
        rows = [("00000000" + uuid7()[8:], secrets.token_bytes(80)) for _ in range(FILTERED)]
        rows += [(user, secrets.token_bytes(80)) for user in users]
        with connection.cursor() as cursor:
            cursor.executemany(
                "INSERT INTO hub.platform_cred_wrap (user_id, cred_epoch, platform_epoch, wrap, wrapped_by, sig,"
                " created_at) VALUES (%s, 1, 1, %s, %s, %s, now())",
                [(owner, wrap, found.id, secrets.token_bytes(64)) for owner, wrap in rows],
            )
        connection.execute("ANALYZE hub.platform_cred_wrap")
    return found


@pytest.mark.timing
@pytest.mark.timeout(600)
def test_the_platform_key_page_answers_within_the_maximum_with_organizations_rows(desk: Desk, device: Actor) -> None:
    users = [desk.scene.writer.id, desk.scene.reader.id, desk.scene.admin.id]
    client = desk.client(device)
    page = client.get("/v1/device/platform-key").json()
    assert sorted(item["user_id"] for item in page["cred_wraps"]) == sorted(users)
    figures = {"GET /v1/device/platform-key": slowest(lambda: status(client.get("/v1/device/platform-key"), 200))}
    report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures
