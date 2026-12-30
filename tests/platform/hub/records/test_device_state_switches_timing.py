"""E-87 / ADR-1191 for `GET /v1/device/state` with the switches of the pull request records (docs/platform/
pull-request-records.md, "Order of the work"; hub call inventory V1, docs/platform/hub-call-inventory/V1.md): the
section `limits` names `pull_page_link`, `finding_classes`, `pull_records`, `task_todos` and `records_decide`
(`agent_hub.operations.device_state`), read from the hub's switches in memory, without a statement.

Measured with every switch of the concept on (the test hub's own state) and with all of them off
(`feature_switches.without`), each in a hub of its own, at the audit volume of
`tests/platform/hub/centralbuilds/test_device_state_timing.py` (`AUDIT_ROWS` audit rows): `RUNS` warm requests of a
platform device, each single request at the hub as ADR-1191 section 2 says (`HubTime`) and every one within the maximum
- no percentile. The answer's `limits` carry each switch as the hub has it; the number of SQL statements of one request
  is
printed for each state (`pytest -s`), the same in both, since the switches add none. Before the first timed request the
seeded tables are vacuumed and analyzed (`tests.platform.hub.quiet`). Marked `timing`: it runs only in a measuring run
(CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from agent_hub.features import Switches
from agent_hub.http import maximum
from agent_hub.stream.publish import MemoryPublisher, set_publisher
from tests.platform import feature_switches
from tests.platform.hub import statement_budget
from tests.platform.hub.centralbuilds.test_device_state_timing import PATH, HubTime, _audit
from tests.platform.hub.conftest import HubDatabase, HubHarness
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.orgs.support import Actor, World
from tests.platform.hub.quiet import quiet

CONCEPT = (
    "pull_records",
    "task_todos",
    "finding_classes",
    "records_decide",
    "pull_decision_read",
    "ci_start_action",
    "pull_page_link",
    "pull_records_all_repositories",
)
"""The switches of the concept (docs/platform/pull-request-records.md, "Order of the work")."""
LIMITS = ("pull_page_link", "finding_classes", "pull_records", "task_todos", "records_decide")
"""The switches the section `limits` of the device state names."""
RUNS = 50
BOUND_S = maximum.of_seconds("GET /v1/device/state")


@pytest.fixture
def published() -> Iterator[MemoryPublisher]:
    """A fresh in-process publisher that records every live frame (as the credentials suite's)."""
    recorder = MemoryPublisher()
    previous = set_publisher(recorder)
    yield recorder
    set_publisher(previous)


@pytest.fixture
def desk(hub: HubHarness, published: MemoryPublisher) -> Desk:
    """The desk; the frames of building its scene are dropped."""
    built = Desk.build(World(hub))
    published.clear()
    return built


@pytest.fixture
def device(desk: Desk, migrated_db: HubDatabase) -> Actor:
    """A platform device over the seeded audit volume; the bulk insert runs as marked fixture setup
    (`tests/platform/hub/statement_budget.py`)."""
    found: Actor = desk.fleet.platform_device()[0]
    with statement_budget.fixture_setup("device"):
        _audit(desk)
    quiet(migrated_db, "hub.audit")
    return found


@pytest.mark.timing
@pytest.mark.parametrize("switches", [None, feature_switches.without(*CONCEPT)], ids=["concept-on", "concept-off"])
def test_the_device_state_holds_the_bound_with_every_switch_of_the_concept(
    desk: Desk, device: Actor, switches: Switches | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    on = switches is None
    stack = desk.hub.app.middleware_stack
    assert stack is not None
    hub_time = HubTime(stack)
    monkeypatch.setattr(desk.hub.app, "middleware_stack", hub_time)
    client = desk.client(device)
    hub_time.current = "warm"
    client.get(PATH)
    hub_time.current = "measured"
    for _ in range(RUNS):
        answer = client.get(PATH)
        assert answer.status_code == 200, answer.text
    limits = answer.json()["limits"]
    assert {name: limits[name] for name in LIMITS} == dict.fromkeys(LIMITS, on)
    statements: list[str] = []
    execute = psycopg.Connection.execute

    def counted(self: psycopg.Connection[Any], query: Any, *args: Any, **kwargs: Any) -> Any:
        statements.append(str(query)[:60])
        return execute(self, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Connection, "execute", counted)
    hub_time.current = "counted"  # the counted request is no figure
    client.get(PATH)
    monkeypatch.setattr(psycopg.Connection, "execute", execute)
    seconds = hub_time.seconds["measured"]
    assert len(seconds) == RUNS
    ordered = sorted(seconds)
    print(
        f"GET {PATH} concept_on={on}: runs={RUNS} statements={len(statements)}"
        f" median_ms={ordered[RUNS // 2] * 1000:.2f} max_ms={ordered[-1] * 1000:.2f}"
    )
    over = [round(value * 1000, 1) for value in seconds if value >= BOUND_S]
    assert not over, {f"GET {PATH}": over}
