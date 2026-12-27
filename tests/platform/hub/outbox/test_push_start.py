"""U-HUB-outbox-push-start (ADR-1191): the lock of the device's stream row and the reads of a push's `runtime` items go
out in one pipeline (`agent_hub.outbox.process._position`, `agent_hub.outbox.runtime.prepare_sent`).

- The lock is sent first and the push waits once for the lock and the reads.
- The reads run once the lock is held: they see what was committed while the push waited for it.
- Items another push of the device stored meanwhile are `replayed` and count once, though their bodies were read.
"""

from __future__ import annotations

import threading
import time
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub.consumption import prices
from agent_hub.device import row as device_row
from agent_hub.http import timing
from agent_hub.outbox import process, routes, runtime
from agent_hub.outbox.bodies import RawItem
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.outbox.test_early_items import RUNTIME_MS, Runtime, held

NOT_CONTRACT = {"contract": False}


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The statements of the newest push, by their text, in the order they were sent."""
    found: list[str] = []
    done, original = timing.statement_done, process.process

    def counted(query: Any, seconds: float, **options: Any) -> None:
        done(query, seconds, **options)
        owner = timing.CURRENT.get()
        if owner is not None and owner.route == "/v1/device/outbox":
            found.append(options["fixed"].text if options.get("fixed") is not None else str(query))

    def run(*args: Any, **kwargs: Any) -> Any:
        found.clear()
        return original(*args, **kwargs)

    monkeypatch.setattr(timing, "statement_done", counted)
    monkeypatch.setattr(routes, "process", run)
    return found


def test_the_stream_lock_and_the_reads_of_the_runtime_items_wait_once(outbox: Outbox, sent: list[str]) -> None:
    session = outbox.session()[1]
    made = Runtime(outbox)
    first = [process.POSITION, device_row.READ, runtime.SESSIONS, prices.MARKET, timing.PIPELINE_WAIT]
    outbox.ok(made(1, session), made(2, session))  # the first push of the device creates its stream row, also in there
    assert sent[0] == process.SEEN
    assert "INSERT INTO hub.device_stream" in sent[1]
    assert sent[2:7] == first
    outbox.ok(made(3, session), made(4, session))
    assert sent[0] == process.SEEN
    assert sent[1:6] == first
    # a push without a `runtime` item sends the lock alone, without a pipeline
    outbox.ok(outbox.output(5, session))
    assert sent[1] == process.POSITION
    assert sent.count(timing.PIPELINE_WAIT) == 1  # the end of the push, which stores its event
    assert sent.index(timing.PIPELINE_WAIT) > sent.index(process.RECEIPTS)


def _waiting(outbox: Outbox) -> bool:
    """A backend of this database waits for a lock."""
    [(count,)] = outbox.desk.rows(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        " AND query LIKE '%%device_stream%%'"
    )
    return int(count) > 0


def test_the_reads_run_once_the_lock_is_held_and_an_overtaken_item_counts_once(
    outbox: Outbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = outbox.session()[1]
    made = Runtime(outbox)
    outbox.ok(made(1, session))
    outbox.desk.execute("UPDATE hub.device SET vm_class = 'M5' WHERE id = %s", outbox.device.id)
    seen: list[str | None] = []
    run_items = process._run_items

    def noted(push: Any, *args: Any, **kwargs: Any) -> Any:
        row = push.device_row()
        seen.append(None if row is None else row.vm_class)
        return run_items(push, *args, **kwargs)

    items = [made(2, session), made(3, session), made(4, session)]
    outbox.hub.clock.advance(0.3)
    answers: list[httpx.Response] = []
    pushing = threading.Thread(target=lambda: answers.append(outbox.push(*items, pace=False)))
    pool, root = outbox.hub.pool, outbox.hub.config.platform_root_key
    with pool.connection() as connection, connection.transaction():
        # another push of the device holds the stream row and stores the first two of the items
        raw = [RawItem.model_validate(found) for found in items[:2]]
        process.process(connection, UUID(outbox.device.id), raw, now=outbox.hub.clock(), root_key=root)
        monkeypatch.setattr(process, "_run_items", noted)
        pushing.start()
        until = time.monotonic() + 30
        while not _waiting(outbox):
            assert time.monotonic() < until, "the push never waited for the stream row"
            time.sleep(0.01)
        connection.execute("UPDATE hub.device SET vm_class = 'M6' WHERE id = %s", (outbox.device.id,))
    pushing.join(30)
    [answer] = answers
    results: list[Json] = answer.json()["results"]
    statuses = [(found["origin_seq"], found["status"]) for found in results]
    assert statuses == [(2, "replayed"), (3, "replayed"), (4, "ok")]
    assert seen == ["M6"]  # committed while the push waited for its lock
    assert held(outbox, session) == 4 * RUNTIME_MS
    assert outbox.position() == 4


def test_a_push_the_order_check_refuses_keeps_its_answer(outbox: Outbox) -> None:
    """The bodies and reads come before the order check now: a gap or another text is refused as before, with an item
    whose body does not parse among them, and nothing is stored."""
    session = outbox.session()[1]
    made = Runtime(outbox)
    outbox.ok(made(1, session))
    broken = made(3, session)
    broken["body"]["runtime_ms"] = "none"
    response = outbox.push(broken, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()) == (
        409,
        {"error": "origin_seq_gap", "detail": {"expected": 2}},
    )
    other = made(2, session, 1_000)
    response = outbox.push(made(2, session), other)
    assert (response.status_code, response.json()) == (409, {"error": "origin_seq_conflict"})
    assert outbox.position() == 1
    assert held(outbox, session) == RUNTIME_MS
