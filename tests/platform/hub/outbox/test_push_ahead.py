"""U-HUB-outbox-push-ahead (ADR-1191): the `usage` and `metrics` items of a push wait for the server only for what no
other item can answer.

- What they read about sessions and VMs goes out once per push behind the lock of the device's stream row
  (`agent_hub.outbox.ahead`), unless the push holds an item that may change it: then each item reads for itself.
- Their savepoints cost one round trip each (`agent_hub.outbox.process.light_savepoint`), and a refused item still
  undoes only what it wrote itself.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.http import timing
from agent_hub.models import limits
from agent_hub.outbox import base, handlers_metrics, process, routes
from tests.platform.hub.events.support import Json
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox, item, new_vm, sample
from tests.platform.hub.outbox.test_early_items import Runtime

AHEAD = [base.SESSION_FACTS_OF, limits.PLACED_MANY, handlers_metrics.VMS, handlers_metrics.SESSIONS]
SAVEPOINTS = {process.FIRST_SAVEPOINT, process.NEXT_SAVEPOINT, process.UNDO}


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


def _metrics(seq: int, *samples: Json) -> Json:
    return item(seq, "metrics", {"samples": list(samples)})


def _of(outbox: Outbox, session: str, **values: Any) -> Json:
    return sample("session", session, outbox.now(), **values)


def _cpu(outbox: Outbox, session: str) -> list[float]:
    rows = outbox.desk.rows("SELECT cpu_ratio FROM hub.metric_sample WHERE entity_id = %s ORDER BY ts", session)
    return [row[0] for row in rows]


def test_the_reads_of_all_items_go_out_once_behind_the_lock(outbox: Outbox, sent: list[str]) -> None:
    (_task, first), (_other, second), vm = outbox.session(), outbox.session(), new_vm()
    outbox.ok(outbox.vm(1, vm))
    metrics = _metrics(5, _of(outbox, first), sample("vm", vm, outbox.now()))
    runtime = Runtime(outbox)(6, first)
    answer = outbox.ok(outbox.usage(2, first), outbox.usage(3, second), outbox.usage(4, first), metrics, runtime)
    assert [found["status"] for found in answer["results"]] == ["ok"] * 5
    lock, waited = sent.index(process.POSITION), sent.index(timing.PIPELINE_WAIT)
    assert [text for text in sent if text in AHEAD] == AHEAD
    assert all(lock < sent.index(text) < waited for text in AHEAD)
    assert base.SESSION_FACTS not in sent
    assert limits._PLACED not in sent


@pytest.mark.parametrize("empty", [False, True])
def test_a_push_without_such_items_reads_nothing_ahead(outbox: Outbox, sent: list[str], empty: bool) -> None:
    """Only events, or a sample of the device itself, which needs no row."""
    session = outbox.session()[1]
    of_device = _metrics(1, sample("device", outbox.device.id, outbox.now()))
    outbox.ok(of_device if empty else outbox.output(1, session))
    assert not [text for text in sent if text in AHEAD]


def test_an_item_that_may_change_the_rows_leaves_every_item_its_own_reads(outbox: Outbox, sent: list[str]) -> None:
    """The VM is new in this very push: read ahead it would be missing, or belong to nobody."""
    session, vm = outbox.session()[1], new_vm()
    sampled = _metrics(2, sample("vm", vm, outbox.now()))
    assert outbox.statuses(outbox.vm(1, vm), sampled, outbox.usage(3, session)) == [
        (1, "ok", None),
        (2, "ok", None),
        (3, "ok", None),
    ]
    assert base.SESSION_FACTS_OF not in sent
    assert limits.PLACED_MANY not in sent
    assert sent.index(handlers_metrics.VMS) > sent.index(process.FIRST_SAVEPOINT)
    assert sent.count(base.SESSION_FACTS) == 1


def test_a_row_the_push_did_not_find_is_decided_by_the_item_alone(outbox: Outbox) -> None:
    session = outbox.session()[1]
    foreign = outbox.session(outbox.scene.other_device)[1]
    items = [
        outbox.usage(1, new_id()),
        outbox.usage(2, foreign),
        _metrics(3, _of(outbox, new_id())),
        _metrics(4, _of(outbox, foreign)),
        outbox.usage(5, session),
        _metrics(6, _of(outbox, session)),
    ]
    assert outbox.statuses(*items) == [
        (1, "rejected", "not_found"),
        (2, "rejected", "forbidden"),
        (3, "rejected", "not_found"),
        (4, "rejected", "forbidden"),
        (5, "ok", None),
        (6, "ok", None),
    ]


def test_a_refused_item_undoes_its_own_writes_alone(outbox: Outbox, sent: list[str]) -> None:
    """The database takes the first statement of the refused item and refuses the second. On one connection more often
    than a statement needs to be prepared by the server (five times), and with items of the other savepoint between."""
    session, seq = outbox.session()[1], iter(range(1, 100))
    for number in range(8):
        good, later = [_of(outbox, session, cpu_ratio=value) for value in (0.25, 0.75)]
        later["ts"] = outbox.now(0.05)
        wrong = _of(outbox, session, cpu_ratio=1e300)
        wrong["ts"] = outbox.now(0.02)
        items = [_metrics(next(seq), good), _metrics(next(seq), wrong), outbox.usage(next(seq), session)]
        items += [outbox.output(next(seq), session), _metrics(next(seq), later)]
        pushed = outbox.push(*items, extensions={"contract": False})
        assert pushed.status_code == 200, pushed.text
        assert [found["status"] for found in pushed.json()["results"]] == ["ok", "rejected", "ok", "ok", "ok"]
        light = [text for text in sent if text in SAVEPOINTS]
        assert light == [process.FIRST_SAVEPOINT, process.NEXT_SAVEPOINT, process.UNDO, *[process.NEXT_SAVEPOINT] * 2]
        assert _cpu(outbox, session) == [0.25, 0.75] * (number + 1)
