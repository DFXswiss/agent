"""U-HUB-operations-timing (ADR-1191): `POST /v1/device/outbox` with the instructions of children on another device
between events (#4906), beside the sessions of `test_remote_children_timing.py`.

Each scene is a queue the device drains as its runner does (`agent_runner.sync.push`, `_fit`): it pushes up to 500
items, and after an answer that left some over the next batch holds four times what the hub stored, at least 32. A queue
holds `QUEUE` items, every second one an event:

- `accepted`: the first answers of `ANSWERS` instructions. Behind #4906 one push stores the whole queue in
  `process.PARTS` parts of `process.REPORTS_MOST` answers each, the most a push may hold of them.
- `repeated`: the same answers again, as a device with a late outbox sends them.
- `routed`: the first step of as many instructions from the parent's device, which locks the child's task and session.
- `usual`: events, audit rows and usage without an instruction, the control.

The figure of a push is the hub's own (`hub.request`, ADR-1191 section 2). Every single one stays below `MAXIMUM`, the
maximum of the endpoint. The figures of each queue are printed (`pytest -s`)."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Iterator

import pytest

from agent_hub.http import timing
from agent_hub.outbox import parts
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.events.support import Json
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_remote_children import reconciled
from tests.platform.hub.operations.test_remote_children_timing import ENDED, LIVE_ELSEWHERE, TASKS, _seed
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.outbox.support import item
from tests.platform.hub.quiet import quiet

MAXIMUM = 500.0
"""The maximum response time of the endpoint in ms (the default of the list of the response times)."""
ANSWERS = 64
QUEUE = 2 * ANSWERS
ROUNDS = 8
MOST_ITEMS, HEADROOM, LEAST = 500, 4, 32
"""The size of a runner's batch (`agent_runner.sync.push`: `MAX_ITEMS`, `BATCH_HEADROOM`, `BATCH_LEAST`)."""
REQUEST = re.compile(r"^hub\.request method=POST route=/v1/device/outbox .*\bms=([\d.]+)")
Scene = tuple[Ops, str, list[str], list[str]]


class Requests(logging.Handler):
    """The hub's own duration of every push in ms."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.found: list[float] = []

    def emit(self, record: logging.LogRecord) -> None:
        if (line := REQUEST.match(record.getMessage())) is not None:
            self.found.append(float(line.group(1)))


@pytest.fixture
def requests() -> Iterator[Requests]:
    handler, logger = Requests(), logging.getLogger(timing.LOGGER)
    logger.addHandler(handler)
    yield handler
    logger.removeHandler(handler)


@pytest.fixture
def seeded(ops: Ops, migrated_db: HubDatabase) -> Scene:
    """The volume, the child on the other device, and for every round its open instructions: those the hub lists to the
    child's device already and those the parent's device has yet to route."""
    _ops, child = _seed(ops, ENDED, TASKS, LIVE_ELSEWHERE)
    listed, unrouted = ([new_id() for _ in range(ROUNDS * ANSWERS)] for _ in range(2))
    now = ops.hub.clock()
    with statement_budget.fixture_setup("seeded"):
        with ops.hub.pool.connection() as connection, connection.transaction():
            connection.execute(
                "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
                " created_at, decided_at) SELECT n.id, p.org_id, p.wg_id, p.task_id, p.id, p.device_id, p.owner_id,"
                " 'subagent.instruct', 'accepted', %s, %s FROM hub.session c JOIN hub.session p"
                " ON p.id = c.parent_session_id CROSS JOIN unnest(%s::uuid[]) AS n(id) WHERE c.id = %s",
                (now, now, listed + unrouted, child),
            )
            connection.execute(
                "INSERT INTO hub.child_prompt (operation_id, session_id, routed_at)"
                " SELECT n.id, %s, %s FROM unnest(%s::uuid[]) AS n(id)",
                (child, now, listed),
            )
        quiet(migrated_db, "hub.task", "hub.session", "hub.operation", "hub.child_prompt")
    return ops, child, listed, unrouted


def _between_events(ops: Ops, device: Actor, session: str, child: str, operations: list[str]) -> list[Json]:
    """An event before each instruction: the answer `accepted` of the child's device, `routed` of the parent's."""
    step = "routed" if device == ops.device else "accepted"
    first = ops.outbox.position(device) + 1
    found = []
    for at, operation in enumerate(operations):
        body = {"operation_id": operation, "session_id": child, "step": step, "at": ops.outbox.now(-0.01)}
        found.append(ops.outbox.output(first + 2 * at, session, device))
        found.append(item(first + 2 * at + 1, "child_prompt", body))
    return found


def _usual(ops: Ops, device: Actor, session: str) -> list[Json]:
    first = ops.outbox.position(device) + 1
    alert = {"alert": "vm_budget_exceeded", "value": 2}
    found = []
    for seq in range(first, first + QUEUE):
        kind = (seq - first) % 8
        if kind == 2:
            found.append(ops.outbox.audit(seq, "runner.alert", alert, target_kind="device"))
        elif kind == 5:
            found.append(ops.outbox.usage(seq, session))
        else:
            found.append(ops.outbox.output(seq, session, device))
    return found


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_push_of_instructions_between_events_stays_below_the_maximum(
    seeded: Scene, requests: Requests, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    ops, child, listed, unrouted = seeded
    parent_device, child_device = ops.device, ops.scene.other_device
    here, there = ops.outbox.session(parent_device)[1], ops.outbox.session(child_device)[1]
    slowest: dict[str, float] = {}

    def drain(scene: str, device: Actor, items: list[Json]) -> None:
        counts = parts.Pushes()
        monkeypatch.setattr(parts, "PUSHES", counts)
        published.clear()
        requests.found.clear()
        begun, size, left = time.time(), MOST_ITEMS, items
        while left:
            sent = left[:size]
            answer = ops.outbox.ok(*sent, device=device)
            assert {result["status"] for result in answer["results"]} == {"ok"}
            stored = answer["acked_through"] - sent[0]["origin_seq"] + 1
            left = left[stored:]
            size = MOST_ITEMS if stored == len(sent) else min(MOST_ITEMS, max(LEAST, HEADROOM * stored))
        figures = {
            "scene": scene,
            "items": len(items),
            "ms": list(requests.found),
            "parts": sum(number * count for number, count in counts.snapshot()[0].items()),
            "hints": len(reconciled(published)),
            "from": begun,
            "to": time.time(),
        }
        print(f"\ninstruction-push {json.dumps(figures)}")
        slowest[scene] = max(slowest.get(scene, 0.0), *requests.found)

    for at in range(0, ROUNDS * ANSWERS, ANSWERS):
        answers = listed[at : at + ANSWERS]
        for scene in ("accepted", "repeated"):
            drain(scene, child_device, _between_events(ops, child_device, there, child, answers))
        steps = unrouted[at : at + ANSWERS]
        drain("routed", parent_device, _between_events(ops, parent_device, here, child, steps))
        drain("usual", parent_device, _usual(ops, parent_device, here))
    assert {scene: ms for scene, ms in slowest.items() if ms >= MAXIMUM} == {}
