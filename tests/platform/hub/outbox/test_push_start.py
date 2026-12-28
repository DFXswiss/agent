"""U-HUB-outbox-push-start (ADR-1191): the lock of the device's stream row and the reads of a push's `runtime` items go
out in one pipeline (`agent_hub.outbox.process._position`, `agent_hub.outbox.runtime.prepare_sent`).

- The lock is sent first and the push waits once for the lock and the reads.
- The reads run once the lock is held: they see what was committed while the push waited for it.
- Items another push of the device stored meanwhile are `replayed` and count once, though their bodies were read.

The push waits once as well for what the checks of its events read (`agent_hub.events.store._ask`) and for the
savepoint and the writes of a `metrics` item without a new work VM (`agent_hub.outbox.handlers_metrics.handle`), and
it reads the device's view in one statement.

- The checks' reads follow the lock of the organization's row: they see what was committed while the push waited for it.
- An event of another author locks no organization's row.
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
from agent_hub.events import store
from agent_hub.http import timing
from agent_hub.orgs import logs
from agent_hub.outbox import base, handlers_metrics, process, routes, runtime
from agent_hub.outbox.bodies import RawItem
from tests.platform.hub.events.support import Json
from tests.platform.hub.outbox.support import Outbox, item, new_vm, sample
from tests.platform.hub.outbox.test_early_items import RUNTIME_MS, Runtime, held

NOT_CONTRACT = {"contract": False}
WAIT = timing.PIPELINE_WAIT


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
    waits = [place for place, statement in enumerate(sent) if statement == timing.PIPELINE_WAIT]
    # what the checks of its event read, and the end of the push, which stores the event
    assert len(waits) == 2
    assert sent[waits[0] - 1] == store.EPOCHS
    assert waits[1] > sent.index(process.RECEIPTS)


def _waiting(outbox: Outbox, table: str = "device_stream") -> bool:
    """A backend of this database waits for a lock of a row of `table`."""
    [(count,)] = outbox.desk.rows(
        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
        " AND query LIKE %s",
        f"%hub.{table} %",
    )
    return int(count) > 0


def _shared(statement: str) -> bool:
    """The lock of an organization's row by the checks of a push's events."""
    return "FROM hub.org WHERE" in statement and statement.endswith("FOR SHARE")


def test_the_checks_of_the_events_and_the_writes_of_the_metrics_wait_once_each(outbox: Outbox, sent: list[str]) -> None:
    session = outbox.session()[1]
    made, vm = Runtime(outbox), new_vm()
    outbox.ok(outbox.vm(1, vm))
    samples = [sample("vm", vm, outbox.now()), sample("session", session, outbox.now())]
    metrics = item(4, "metrics", {"samples": samples})
    outbox.ok(outbox.output(2, session), outbox.output(3, session), metrics, made(5, session))
    first = sent.index(store.STORED_EVENTS)
    assert _shared(sent[first + 1])
    assert sent[first + 2 : first + 5] == [store.SESSIONS, store.EPOCHS, timing.PIPELINE_WAIT]
    writes = sent.index(handlers_metrics.LATEST)
    assert sent[writes - 1 : writes + 3] == [base.MARK, handlers_metrics.LATEST, handlers_metrics.INSERT, WAIT]
    # the head of the platform log comes with the epochs and with the organizations of the view
    assert sent.count(logs.MEMBER_ORGS_AT_HEAD) == 1
    assert logs.PLATFORM_HEAD not in sent


def test_a_sample_the_database_refuses_in_the_pipeline_rejects_its_item_alone(outbox: Outbox, sent: list[str]) -> None:
    """The bodies' check takes a `cpu_ratio` no `real` holds; the database refuses it only when the pipeline's answers
    are read. Neither write of the item stays, and the items before and behind it are stored."""
    session = outbox.session()[1]
    fine, wrong = sample("session", session, outbox.now()), sample("session", session, outbox.now(), cpu_ratio=1e300)
    refused = item(2, "metrics", {"samples": [wrong]})
    later = item(3, "metrics", {"samples": [fine]})
    pushed = outbox.push(outbox.output(1, session), refused, later, extensions=NOT_CONTRACT)
    assert pushed.status_code == 200, pushed.text
    results = [(found["origin_seq"], found["status"], found.get("error")) for found in pushed.json()["results"]]
    assert results == [(1, "ok", None), (2, "rejected", "request_invalid"), (3, "ok", None)]
    assert sent.count(handlers_metrics.LATEST) == 2  # both items wrote, each in its own pipeline
    assert outbox.desk.rows("SELECT cpu_ratio FROM hub.metric_sample WHERE entity_id = %s", session) == [(0.5,)]
    assert outbox.position() == 3


def test_a_refused_author_locks_no_organization(outbox: Outbox, sent: list[str]) -> None:
    session = outbox.session()[1]
    foreign = outbox.scene.session_event(outbox.scene.other_device, session)
    assert outbox.statuses(outbox.event(1, foreign)) == [(1, "rejected", "forbidden")]
    assert not [statement for statement in sent if _shared(statement)]


def test_the_checks_see_what_was_committed_while_they_waited_for_the_organization(outbox: Outbox) -> None:
    """The session moves to another device while the push waits for the organization's row: its event is refused."""
    session = outbox.session()[1]
    outbox.ok(outbox.output(1, session))
    late = outbox.output(2, session)
    outbox.hub.clock.advance(0.3)
    answers: list[httpx.Response] = []
    pushing = threading.Thread(target=lambda: answers.append(outbox.push(late, pace=False)))
    with outbox.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT id FROM hub.org WHERE id = %s FOR UPDATE", (outbox.desk.org,))
        pushing.start()
        until = time.monotonic() + 30
        while not _waiting(outbox, "org"):
            assert time.monotonic() < until, "the push never waited for the organization's row"
            time.sleep(0.01)
        connection.execute(
            "UPDATE hub.session SET device_id = %s WHERE id = %s", (outbox.scene.other_device.id, session)
        )
    pushing.join(30)
    [answer] = answers
    results: list[Json] = answer.json()["results"]
    assert [(found["status"], found.get("error")) for found in results] == [("rejected", "author_not_writer")]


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
