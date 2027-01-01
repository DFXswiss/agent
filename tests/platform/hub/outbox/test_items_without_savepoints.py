"""ADR-1191: a part of a push runs its items without a savepoint each (`agent_hub.outbox.process`, rule 3).

A savepoint costs two statements per item while the part holds the lock of the audit chain, which the pushes of all
devices wait for (`agent_hub.audit.turns.PUSHES`). It is needed only for an item that is refused for its content: such
an item ends the part (`SavepointsFirst`), which is rolled back and runs again with a savepoint per item, so the answer,
the receipts, the audit rows and the counters are those of before."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.http import timing
from agent_hub.outbox import routes
from agent_hub.stream.publish import MemoryPublisher
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.tasks.support import frames

ROUTE = "/v1/device/outbox"
ALERT = {"alert": "vm_budget_exceeded", "value": 2}


@pytest.fixture
def savepoints(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The `SAVEPOINT` and `RELEASE` commands of the pushes, in their order."""
    found: list[str] = []
    done = timing.statement_done

    def measured(query: Any, seconds: float, **options: Any) -> None:
        done(query, seconds, **options)
        owner = timing.CURRENT.get()
        if owner is not None and owner.route == ROUTE and options.get("command"):
            text = timing.command_shape(query).text
            if text in ("SAVEPOINT", "RELEASE"):
                found.append(text)

    monkeypatch.setattr(timing, "statement_done", measured)
    return found


def alert(outbox: Outbox, origin_seq: int) -> Any:
    return outbox.audit(origin_seq, "runner.alert", ALERT, target_kind="device")


def runs(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether each run of a part by the route was one without savepoints (`bare`)."""
    found: list[bool] = []
    process = routes.process

    def noted(*args: Any, **named: Any) -> Any:
        found.append(named["bare"])
        return process(*args, **named)

    monkeypatch.setattr(routes, "process", noted)
    return found


def test_a_part_runs_its_items_without_a_savepoint_each(outbox: Outbox, savepoints: list[str]) -> None:
    _task, session = outbox.session()
    items = [outbox.usage(1, session), alert(outbox, 2), outbox.usage(3, session), alert(outbox, 4)]
    assert [status for _seq, status, _error in outbox.statuses(*items)] == ["ok"] * 4
    assert savepoints == []
    assert outbox.position() == 4


def test_a_refused_item_runs_its_part_again_with_savepoints(
    outbox: Outbox, savepoints: list[str], published: MemoryPublisher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The item before the refused one wrote its rows in the run that was rolled back: they are stored once, by the
    second run, and the refused item is answered, receipted and audited as it always was."""
    _task, session = outbox.session()
    outbox.ok(outbox.usage(1, session))
    found = runs(monkeypatch)
    published.clear()
    items = [outbox.usage(2, session), outbox.usage(3, new_id()), alert(outbox, 4), outbox.usage(5, session)]
    savepoints.clear()
    answer = outbox.ok(*items)
    assert [(result["status"], result.get("error")) for result in answer["results"]] == [
        ("ok", None),
        ("rejected", "not_found"),
        ("ok", None),
        ("ok", None),
    ]
    assert found == [True, False]
    assert "SAVEPOINT" in savepoints  # of the second run alone
    assert outbox.position() == 5
    assert [(seq, status, code) for seq, _kind, status, code in outbox.receipts()][1:] == [
        (2, "ok", None),
        (3, "rejected", "not_found"),
        (4, "ok", None),
        (5, "ok", None),
    ]
    assert [row["detail"]["origin_seq"] for row in outbox.rejected_audit()] == [3]
    [frame] = frames(published, "session")
    assert frame["usage"]["requests"] == 3  # items 1, 2 and 5, each once


def test_a_part_of_stored_items_runs_once(outbox: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    _task, session = outbox.session()
    found = runs(monkeypatch)
    assert outbox.statuses(outbox.usage(1, session), alert(outbox, 2)) == [(1, "ok", None), (2, "ok", None)]
    assert found == [True]
