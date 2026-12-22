"""U-HUB-credentials (timing, rule E-87, ADR-1191 section 6): the routes that decide the access of the owner's live
sessions again - the owner's settings, a task's consent and model and the further subscriptions
(`PUT /v1/subscriptions/{id}` is an open call of ADR-1191 section 5) - answer within 100 ms each with a live session of
the owner pinned to the second program's family and one of the first program, over the session volume of the limit
statements' timing test and the requests, records and notices of other users (`login_timing.placed`). Each route is
measured through the hub's application, from the request to the last byte of its answer. A file of its own: the
volume fills one part of the job `timing` (`login_timing.py`). The volume is an estimate of production's: no
production row was read."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest

from agent_hub.agents import programs
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.credentials.login_timing import (
    BOUND,
    LIVE_PLACED,
    PLACED_SEEDED,
    TRIES,
    placed,
    report,
    slowest_sent,
    status,
)
from tests.platform.hub.credentials.support import Desk, Json
from tests.platform.hub.models.test_program_limits import FAMILY
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.quiet import quiet
from tests.platform.hub.subscriptions import test_records as further


@pytest.fixture
def pinned(desk: Desk, owner: psycopg.Connection[Any], bound: None, migrated_db: HubDatabase) -> str:
    """The pinned session of `placed` over its volume, before the test's call; the load runs as marked fixture setup
    (`tests/platform/hub/statement_budget.py`): its bulk inserts are the test's own SQL, reported with the test, not
    hub work."""
    with statement_budget.fixture_setup("pinned"):
        _first, session = placed(desk, owner)
    quiet(migrated_db, *PLACED_SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    return session


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_routes_that_decide_again_for_a_pinned_session_answer_within_100_ms_at_production_volume(
    desk: Desk, pinned: str
) -> None:
    """The routes after whose write the hub decides the access of the owner's live sessions again - among them the
    session pinned to the second program's family (`placed`) - each through the hub's application from the request to
    the last byte, each call an occasion: the owner's settings with the fallback changed (`PUT /v1/me/settings`), the
    task's consent given again after it was taken back outside the measure (`POST /v1/tasks/{task}/model-consent`),
    the task's model changed (`PUT /v1/tasks/{task}/model`), and a further subscription stored by the owner and by the
    device in a new version or removed (`PUT`/`DELETE /v1/subscriptions/{id}`, `PUT /v1/device/subscriptions/{id}`)."""
    writer, device = desk.scene.writer, desk.scene.device
    [(task,)] = desk.world.rows("SELECT task_id::text FROM hub.session WHERE id = %s", pinned)
    client, model = desk.client(device), programs.FAMILY_DEFAULTS[FAMILY]
    fallback = [False]  # the owner's fallback the hub holds
    chosen: list[str | None] = [None]  # the task's model the hub holds

    def setting() -> Json:
        fallback[0] = not fallback[0]
        return {
            "model_access": "auto",
            "model_id": None,
            "locale": "en",
            "fallback": {"own_to_dfx": fallback[0], "operator_to_platform": False},
        }

    def taken_back() -> None:
        with desk.hub.pool.connection() as connection, connection.transaction():
            connection.execute("UPDATE hub.task SET model_consent = false WHERE id = %s", (task,))

    def other_model() -> str | None:
        chosen[0] = model if chosen[0] is None else None
        return chosen[0]

    record = further._created(desk, writer)
    versions = [1]  # the version of the further subscription the hub holds

    def next_version(author: Actor) -> Json:
        return further._record(desk, writer, record_id=record["header"]["id"], version=versions[0] + 1, author=author)

    def stored(response: Any) -> None:
        status(response, 200)
        versions[0] += 1

    request_id = further._request(desk, writer, device)
    figures = {
        "PUT /v1/me/settings (the fallback changed)": slowest_sent(
            setting, lambda body: status(writer.browser.put("/v1/me/settings", json=body), 200)
        ),
        "POST /v1/tasks/{task}/model-consent": slowest_sent(
            taken_back, lambda _none: status(writer.browser.post(f"/v1/tasks/{task}/model-consent", json={}), 200)
        ),
        "PUT /v1/tasks/{task}/model (the model changed)": slowest_sent(
            other_model,
            lambda found: status(writer.browser.put(f"/v1/tasks/{task}/model", json={"model_id": found}), 200),
        ),
        "PUT /v1/subscriptions/{id}": slowest_sent(
            lambda: next_version(writer), lambda found: stored(further._put(writer, found, versions[0]))
        ),
        "PUT /v1/device/subscriptions/{id}": slowest_sent(
            lambda: next_version(device),
            lambda found: stored(further._device_put(client, writer, found, versions[0], request_id)),
        ),
        "DELETE /v1/subscriptions/{id}": slowest_sent(
            lambda: further._created(desk, writer)["header"]["id"],
            lambda found: status(writer.browser.delete(f"/v1/subscriptions/{found}"), 200),
        ),
    }
    assert versions == [1 + 2 * TRIES]
    # the pinned session stayed live on its order through every occasion
    assert pinned in {str(row[0]) for row in desk.world.rows(LIVE_PLACED, writer.id)}
    report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures
