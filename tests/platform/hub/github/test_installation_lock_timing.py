"""U-HUB-github-installation-locks (timing, ADR-1191 sections 2, 3 and 6, rule E-87, V52): every single request of
`PUT /v1/github-identities/{id}/installation` and every single statement under it answers within 100 ms while another
transaction holds the global audit lock (`AUDIT_LOCK`) 500 ms at a time, again and again, as the production figures of
[V52] showed. The hold, its holder and the probe are those of the sibling route's test
(`test_head_read_installation_lock_timing.py`), so both routes are measured alike.

Each kind is measured with its own figures, `CALLS` requests each, at the hub (`agent_hub.http.timing`):

1. changed: the choice alternates between two installations, so every request writes its row and its audit row;
2. further: the same choice, its further installations alternate between one and none;
3. same: the same choice again (unchanged, only the write log's row);
4. rejected: the chosen installation named as a further one,
   refused `400 request_invalid` (the write log's refused row).

Afterwards, without a holder, the read log's passes (`readwait.chain_all`) append every waiting row: the audit rows of
the route reach the chain in the order of the writes with their details, the chain verifies, and no row waits any more.
Synthetic data only.

The route's rows take the way of `agent_hub.audit.readwait` (`ORDERED` and `ROUTES`, migration
`20261227044500_audit_wait_installation`); without it the route waits for the hold and this test fails."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.audit import readwait
from agent_hub.audit.chain import AUDIT_LOCK, verify_chain
from agent_hub.http import limits, timing
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.github.support import Studio
from tests.platform.hub.github.test_head_read_installation_lock_timing import BOUND, CALLS, Holder, _while_held
from tests.platform.hub.github.test_installation_timing import APP, _record

ROUTE = "/v1/github-identities/{id}/installation"
ACTION = "github.installation"
FIRST = {"installation_id": 4242, "account_id": 1001}
SECOND = {"installation_id": 5353, "account_id": 2002}
FURTHER = {"installation_id": 7373, "account_id": 3003}

Body = Callable[[int], dict[str, Any]]
KINDS: tuple[tuple[str, Body, int], ...] = (
    ("changed", lambda index: FIRST if index % 2 == 0 else SECOND, 200),
    ("further", lambda index: {**SECOND, "further": [FURTHER] if index % 2 == 0 else []}, 200),
    ("same", lambda _index: SECOND, 200),
    ("rejected", lambda _index: {**SECOND, "further": [SECOND]}, 400),
)
"""The kinds of request (module docstring): the body of the request number `index` and the status it answers."""


def _over(found: timing.Timings, kind: str, lines: list[str]) -> float:
    """The slowest request of one kind (exactly `CALLS` of them) or statement under it, in seconds."""
    snapshot = found.snapshot()
    [route] = [item for item in snapshot.routes if item.method == "PUT" and item.route == ROUTE]
    assert route.count == CALLS, (route.count, CALLS)
    lines.append(f"{kind}: {route.count} requests, slowest {route.largest * 1000:.1f} ms, {route.over} over 100 ms")
    own = [item for item in snapshot.statements if item.owner == f"PUT {ROUTE}"]
    assert own, [item.owner for item in snapshot.statements]
    for item in own:
        lines.append(f"{kind}: {item.shape.text[:70]!r} x{item.count}, slowest {item.largest * 1000:.1f} ms")
    return max(route.largest, *(item.largest for item in own))


@pytest.mark.timing
def test_the_installation_route_waits_for_no_audit_lock_of_another_transaction(
    studio: Studio, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", CALLS * 50)
    path = ROUTE.replace("{id}", _record(studio))
    with studio.hub.pool.connection() as connection:
        [(start,)] = connection.execute("SELECT coalesce(max(seq), 0) FROM hub.audit").fetchall()
    lines: list[str] = []
    written: list[dict[str, Any]] = []
    slowest = 0.0
    with psycopg.connect(migrated_db.writer_url, autocommit=True) as probe, Holder(migrated_db, AUDIT_LOCK):
        for kind, body, status in KINDS:
            found = timing.Timings()
            monkeypatch.setattr(timing, "TIMINGS", found)
            for index in range(CALLS):
                studio.hub.clock.advance(1)
                _while_held(probe)
                response = studio.scene.admin.browser.put(path, json=body(index))
                assert response.status_code == status, response.text
                if kind in ("changed", "further"):
                    written.append(_detail(body(index), was_listed=kind == "further"))
            slowest = max(slowest, _over(found, kind, lines))
        [(waited,)] = probe.execute("SELECT count(*) FROM hub.audit_read_wait WHERE action = %s", (ACTION,)).fetchall()
    lines.append(f"rows of the route that waited for their place: {waited}")
    print("\n".join(lines))
    assert slowest <= BOUND, lines
    assert waited >= 1, lines  # the rows waited for their place instead of the requests
    _caught_up(studio, int(start), written)


def _detail(body: dict[str, Any], *, was_listed: bool) -> dict[str, Any]:
    """The audit detail of a change: the list of further installations is named when there is or was one."""
    chosen = {"app_id": APP["app_id"], "installation_id": body["installation_id"], "account_id": body["account_id"]}
    names = ",".join(f"{item['installation_id']}:{item['account_id']}" for item in body.get("further", []))
    return {**chosen, "further": names} if was_listed else chosen


def _caught_up(studio: Studio, start: int, written: list[dict[str, Any]]) -> None:
    """Without a holder the passes append every waiting row, in the order of the writes, and the chain verifies."""
    readwait.chain_all(studio.hub.pool)
    with studio.hub.pool.connection() as connection:
        assert readwait.status(connection)["waiting"] == 0
        assert verify_chain(connection, from_seq=start + 1).ok
        rows = connection.execute(
            "SELECT detail FROM hub.audit WHERE seq > %s AND action = %s ORDER BY seq", (start, ACTION)
        ).fetchall()
    assert [row[0] for row in rows] == written
