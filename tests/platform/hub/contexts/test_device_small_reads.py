"""ADR-1191: the read of the webhook feed runs its one statement on its own (`webhooks.routes._on_its_own`): no `BEGIN`
and `COMMIT` around it, each a round trip that waits for the server and then for the hub's interpreter again (V-PR3023).

Counted from the hub's own figures (`agent_hub.http.timing.TIMINGS`) for a repeated read: the first one of a window also
writes the read log's row, in a transaction of its own."""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest

from agent_hub.http import timing
from agent_hub.webhooks.routes import _on_its_own
from tests.platform.hub.contexts.test_core_pull_task import (  # the fixtures by name, as pytest finds them here
    fresh_budget,  # noqa: F401
    ops,  # noqa: F401
)
from tests.platform.hub.operations.support import Ops

GATE = 1
"""The statement of the signature gate for a device whose key it knows: the device's key and the nonce together
(`agent_hub.device.keys.RESOLVE_AND_RECORD`)."""
COMMANDS = ("BEGIN", "SET TRANSACTION", "COMMIT", "ROLLBACK")


def repeated(client: Any, path: str, route: str, monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """The statements of a second read of `path`, by the start of their text."""
    first = client.get(path)
    assert first.status_code == 200, first.text
    found = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", found)
    again = client.get(path)
    monkeypatch.undo()
    assert (again.status_code, again.json()) == (200, first.json())
    counted: Counter[str] = Counter()
    for entry in found.snapshot().statements:
        if route in entry.owner:
            counted[entry.shape.text[:70]] += entry.count
    return counted


def alone(counted: Counter[str], work: int) -> None:
    """The gate and `work` statements of the route, no command of a transaction among them."""
    assert not [text for text in counted if text.upper().startswith(COMMANDS)], counted
    assert sum(counted.values()) == GATE + work, counted


def test_the_read_of_the_webhook_feed(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    platform = ops.fleet.client(ops.fleet.platform_device()[0])
    alone(repeated(platform, "/v1/device/github-events?after=0", "/v1/device/github-events", monkeypatch), 1)


def test_a_connection_lost_in_the_statement_shows_its_own_error(ops: Ops) -> None:  # noqa: F811
    """`_on_its_own` sets nothing back on a closed connection, which would hide the statement's error, and the pool
    gives the next read a working one."""
    context = cast(Any, SimpleNamespace(pool=ops.hub.pool))

    def lost(connection: Any) -> None:
        connection.close()
        raise psycopg.OperationalError("the server closed the connection")

    with pytest.raises(psycopg.OperationalError, match="the server closed the connection"):
        _on_its_own(context, lost)
    assert _on_its_own(context, lambda connection: connection.execute("SELECT 1").fetchone()) == (1,)
