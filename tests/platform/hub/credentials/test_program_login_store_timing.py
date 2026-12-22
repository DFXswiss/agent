"""U-HUB-credentials (timing, rule E-87, ADR-1191 section 6): the two routes that store the second program's
subscription, each ending a block of the family's key, answer within 100 ms each with a live session of the owner
pinned to the second program's family and one of the first program, over the session volume of the limit statements'
timing test and the requests, records and notices of other users (`login_timing.placed`). Each route is measured
through the hub's application, from the request to the last byte of its answer. A file of its own: the volume fills
one part of the job `timing` (`login_timing.py`). The volume is an estimate of production's: no production row was
read."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.models import limits
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import (
    BOUND,
    KIND,
    PLACED_SEEDED,
    TRIES,
    block,
    blocks,
    placed,
    report,
    slowest_sent,
    status,
)
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.credentials.test_device import LOGIN_BODY, PROGRAM_LOGIN, _device_put, _request, program_device
from tests.platform.hub.models.test_program_limits import FAMILY
from tests.platform.hub.models.test_program_limits_timing import AFTER_ONLY
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.quiet import quiet


@pytest.fixture
def first(desk: Desk, owner: psycopg.Connection[Any], bound: None, migrated_db: HubDatabase) -> Json:
    """The stored record of the second program of `placed` over its volume, before the test's call; the load runs as
    marked fixture setup (`tests/platform/hub/statement_budget.py`): its bulk inserts are the test's own SQL, reported
    with the test, not hub work."""
    with statement_budget.fixture_setup("first"):
        record, _pinned = placed(desk, owner)
    quiet(migrated_db, *PLACED_SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return record


@AFTER_ONLY
@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_routes_that_store_the_second_programs_subscription_answer_within_100_ms_at_production_volume(
    desk: Desk, first: Json
) -> None:
    """The owner's `PUT /v1/me/credentials/openai_subscription` and the device's
    `PUT /v1/device/credentials/{owner}/openai_subscription` while it answers the owner's `program.login`, each through
    the hub's application from the request to the last byte: every call stores the next version of the record, and the
    decision right after its answer (`agent_hub.models.pending`, decided in the test at once after the call) ends the
    open block of the family's own key that was made
    before the call, outside the measure, and decides again for the owner's two live sessions (`placed`) - over the
    session volume and the requests, records and notices of the other cases."""
    writer, device = desk.scene.writer, desk.scene.device
    program_device(desk, device)
    request_id = _request(desk, writer, device, "program.login", body=LOGIN_BODY)
    key, client = limits.own_key(writer.id, FAMILY), desk.client(device)
    stored = [1]  # the version of the record the hub holds

    def next_version(author: Actor) -> Json:
        block(desk, key)
        return desk.record(
            writer, KIND, author=author, version=stored[0] + 1, record_id=first["header"]["id"], body=PROGRAM_LOGIN
        )

    def by_owner(record: Json) -> None:
        status(desk.put(writer, record, stored[0]), 200)
        stored[0] += 1

    def by_device(record: Json) -> None:
        status(_device_put(client, writer, record, stored[0], request_id), 200)
        stored[0] += 1

    figures = {
        "PUT /v1/me/credentials/openai_subscription (a block ended)": slowest_sent(
            lambda: next_version(writer), by_owner
        ),
        "PUT /v1/device/credentials/{owner}/openai_subscription (a block ended)": slowest_sent(
            lambda: next_version(device), by_device
        ),
    }
    assert blocks(desk, key) == 0
    assert stored == [1 + 2 * TRIES]
    report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures
