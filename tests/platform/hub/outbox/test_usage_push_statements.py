"""ADR-1191: the statements of a push of `usage` items. The handlers of one item - the usage area's base handler and
the extensions of billing, models and subscriptions - share the session row and its access, both read once per push for
all of its sessions (`agent_hub.outbox.usagereads`), the pushing device's row is read once per push
(`PushContext.device_row`), and the `session` frames are built once per
push after its answer, for every session of it at once, on the notification worker
(`agent_hub.usage.outbox.frame_later`)."""

from __future__ import annotations

import collections
import threading
from typing import Any

import pytest

from agent_hub.device import row as device_row
from agent_hub.http import timing
from agent_hub.models import limits
from agent_hub.notifications import signals as worker
from agent_hub.outbox import base
from agent_hub.sessions import rows
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.usage import frames as usage_frames
from tests.platform.hub.conftest import real_decisions
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.tasks.support import frames

ROUTE = "/v1/device/outbox"
PER_ITEM = 1
"""The statements one more `usage` item adds to a push: the move of the savepoint. Its session row and access are read
once per push, its rows written once per push and key (`test_push_end.py`); 4 while each item read both and had a
savepoint of its own, 8 while each wrote its own rows too, 17 before #2517."""


class Statements:
    """The statement shapes of the pushes (`POST /v1/device/outbox`) while `on`."""

    def __init__(self) -> None:
        self.shapes: list[timing.Shape] = []
        self.on = False

    def count(self, query: str) -> int:
        digest = timing.shape_of(query).digest
        return sum(shape.digest == digest for shape in self.shapes)


@pytest.fixture
def statements(monkeypatch: pytest.MonkeyPatch) -> Statements:
    found = Statements()
    done = timing.statement_done

    def measured(query: Any, seconds: float, **options: Any) -> None:
        done(query, seconds, **options)
        owner = timing.CURRENT.get()
        if found.on and owner is not None and owner.route == ROUTE:
            if options.get("fixed") is not None:
                shape = options["fixed"]
            elif options.get("command"):
                shape = timing.command_shape(query)
            else:
                shape = timing.shape_of(query)
            found.shapes.append(shape)

    monkeypatch.setattr(timing, "statement_done", measured)
    return found


def counted(outbox: Outbox, statements: Statements, *items: Any) -> collections.Counter[str]:
    statements.shapes.clear()
    statements.on = True
    answer = outbox.ok(*items)
    statements.on = False
    return collections.Counter(result["status"] for result in answer["results"])


def test_a_usage_item_adds_a_fixed_few_statements_and_the_frames_are_read_once(
    outbox: Outbox, statements: Statements
) -> None:
    sessions = [outbox.session()[1] for _ in range(3)]
    seq = iter(range(1, 100))
    outbox.ok(outbox.usage(next(seq), sessions[0]))  # the first push creates the device's stream row
    totals = {}
    for size in (3, 12):  # the same three sessions in both: a further one adds the rows of its own keys
        assert counted(outbox, statements, *[outbox.usage(next(seq), sessions[i % 3]) for i in range(size)]) == {
            "ok": size
        }
        # the rows of the sessions and their accesses once per push, the device's row at most once
        assert statements.count(base.SESSION_FACTS) == 1
        assert statements.count(limits.PLACED) == 1
        assert statements.count(device_row.READ) <= 1
        # the frames once per push, for every session of it
        assert statements.count(rows.USAGE_OF) == 1
        totals[size] = len(statements.shapes)
    assert totals[12] - totals[3] <= 9 * PER_ITEM, [shape.text for shape in statements.shapes]


def test_the_frames_of_a_usage_push_carry_its_final_counters(
    outbox: Outbox, statements: Statements, published: MemoryPublisher
) -> None:
    (_task, first), (_other, second) = outbox.session(), outbox.session()
    published.clear()
    items = [outbox.usage(1, first), outbox.usage(2, second), outbox.usage(3, first), outbox.usage(4, first)]
    assert counted(outbox, statements, *items) == {"ok": 4}
    sent = {frame["session"]["session_id"]: frame for frame in frames(published, "session")}
    assert len(frames(published, "session")) == 2  # one frame per session, not one per item
    assert (sent[first]["usage"]["requests"], sent[first]["task_usage"]["value_micro_usd"]) == (3, 4500)
    assert (sent[second]["usage"]["requests"], sent[second]["task_usage"]["value_micro_usd"]) == (1, 1500)


def test_a_refused_usage_item_keeps_the_frames_of_the_others(outbox: Outbox, published: MemoryPublisher) -> None:
    _task, session = outbox.session()
    published.clear()
    answer = outbox.ok(outbox.usage(1, session), outbox.usage(2, new_id()))
    assert [(result["status"], result.get("error")) for result in answer["results"]] == [
        ("ok", None),
        ("rejected", "not_found"),
    ]
    [frame] = frames(published, "session")
    assert (frame["session"]["session_id"], frame["usage"]["requests"]) == (session, 1)
    published.clear()
    answer = outbox.ok(outbox.usage(3, new_id()))
    assert [result["status"] for result in answer["results"]] == ["rejected"]
    assert frames(published, "session") == []


def test_the_answer_never_waits_for_the_frames_of_its_usage_items(
    outbox: Outbox, statements: Statements, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On the real notification worker: the push is answered while the frame is held back, the API shows the committed
    counters by then, no statement of the frame runs in the request, and the frame follows with the final counters."""
    task, session = outbox.session()
    entered, release = threading.Event(), threading.Event()
    publish = usage_frames.publish

    def held_back(pool: Any, wanted: Any) -> None:
        entered.set()
        assert release.wait(30)
        publish(pool, wanted)

    monkeypatch.setattr(usage_frames, "publish", held_back)
    published.clear()
    with real_decisions(outbox.hub.app.state.hub):
        try:
            answered = counted(outbox, statements, outbox.usage(1, session), outbox.usage(2, session))
            assert answered == {"ok": 2}  # the answer is here, and the frame is not
            assert entered.wait(30)
            assert frames(published, "session") == []
            assert outbox.position() == 2
            read = outbox.scene.reader.browser.get(f"/v1/tasks/{task}").json()
            assert read["usage"]["value_micro_usd"] == 3000
        finally:
            release.set()
        worker.wait()
        [frame] = frames(published, "session")
    assert (frame["usage"]["requests"], frame["task_usage"]["value_micro_usd"]) == (2, 3000)
    assert statements.count(rows.USAGE_OF) == 0


def test_a_failing_frame_leaves_the_push_and_the_next_frame_alone(
    outbox: Outbox, published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A frame that cannot be built is logged by the worker; the next item's frame carries the totals of both."""
    _task, session = outbox.session()

    def failing(_connection: Any, _sessions: Any) -> Any:
        raise RuntimeError("no frame")

    with real_decisions(outbox.hub.app.state.hub):
        with monkeypatch.context() as patch:
            patch.setattr(rows, "usage_jsons", failing)
            published.clear()
            assert outbox.statuses(outbox.usage(1, session)) == [(1, "ok", None)]
            worker.wait()
            assert frames(published, "session") == []
        assert outbox.statuses(outbox.usage(2, session)) == [(2, "ok", None)]
        worker.wait()
        [frame] = frames(published, "session")
    assert frame["usage"]["requests"] == 2
