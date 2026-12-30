"""U-HUB-outbox-timing (rule E-87, ADR-1191 sections 2, 5 and 6) for ADR-1914: a `session_wait` item with
`cause: github_quota` that names a new end, pushed with `POST /v1/device/outbox`, writes the defect of the wait - the
counter upsert `defects.COUNT` and one append of the audit row `github.quota_wait` (`defects.session_wait`), besides
the session's wait and the task's refresh it wrote before.

The audit chain is seeded with `AUDIT_ROWS` rows (the append reads its head; production holds a few hundred thousand)
and quieted. Each form runs `CALLS` pushes, each a new end, measured at the hub from the request handed to the
application to its last byte (`Timer`, ADR-1191 section 2), after a warm push and a collection of the seeding's
garbage: "after" with this change, and "before" with `defects.session_wait` left out - the only difference of the
handler to develop (`agent_hub.models.outbox.session_wait`). Every single push is held to the maximum; the suite's guard
holds every statement to it. The figures are printed (`pytest -s`)."""

from __future__ import annotations

import gc
import statistics
from datetime import UTC, datetime

import pytest

from agent_hub.github_budgets import defects
from agent_hub.http import maximum
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.github_capacity_volume import AUDIT_ROWS, SEED_AUDIT
from tests.platform.hub.outbox.support import Outbox, item
from tests.platform.hub.quiet import quiet

CALLS = 100
BOUND_SECONDS = maximum.of_seconds("POST /v1/device/outbox")


@pytest.fixture
def seeded(outbox: Outbox, migrated_db: HubDatabase) -> Outbox:
    """`AUDIT_ROWS` rows of `hub.audit` after the scene's own, written as the server's superuser, quieted."""
    with migrated_db.admin() as connection:
        found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        head, last, at = (0, "0" * 64, None) if found is None else (found[0], found[1], found[2])
        connection.execute(SEED_AUDIT, {"head": head, "hash": last, "at": at or datetime.now(UTC), "count": AUDIT_ROWS})
    quiet(migrated_db, "hub.audit", "hub.session", "hub.github_quota_wait")
    return outbox


def _figures(name: str, seconds: list[float]) -> str:
    ordered = sorted(seconds)
    p99 = ordered[max(0, round(0.99 * len(ordered)) - 1)]
    return (
        f"{name}: runs={len(ordered)} audit={AUDIT_ROWS} median_ms={statistics.median(ordered) * 1000:.2f}"
        f" p99_ms={p99 * 1000:.2f} max_ms={ordered[-1] * 1000:.2f}"
    )


@pytest.mark.timing
def test_a_github_quota_wait_with_a_new_end_holds_the_bound(seeded: Outbox, monkeypatch: pytest.MonkeyPatch) -> None:
    outbox = seeded
    _task, session = outbox.session()
    timer = Timer(outbox.hub.app.middleware_stack)
    monkeypatch.setattr(outbox.hub.app, "middleware_stack", timer)
    seq = 0

    def push(ahead: int) -> None:
        nonlocal seq
        seq += 1
        body = {
            "session_id": session,
            "wait_until": outbox.now(1200 + ahead),  # a new end every time: the defect path
            "dfx_choice": False,
            "cause": "github_quota",
            "at": outbox.now(),
        }
        assert outbox.statuses(item(seq, "session_wait", body)) == [(seq, "ok", None)]

    lines, slowest = [], {}
    recorded = defects.session_wait
    for name, write in (("after (with the defect)", recorded), ("before (develop: no defect)", None)):
        monkeypatch.setattr(defects, "session_wait", write or (lambda *_args, **_kwargs: None))
        push(0)  # warm
        gc.collect()
        timer.seen.clear()
        for index in range(CALLS):
            push(index + 1)
        lines.append(_figures(f"POST /v1/device/outbox session_wait github_quota {name}", timer.seen))
        slowest[name] = max(timer.seen)
    print("ADR-1914 at the hub: " + "; ".join(lines))
    waits = outbox.desk.rows("SELECT waits FROM hub.github_quota_wait WHERE lane = 'operation'")
    assert waits == [(CALLS + 1,)]  # every push of the measured form recorded its defect, the other none
    over = {name: f"{seconds * 1000:.1f} ms" for name, seconds in slowest.items() if seconds > BOUND_SECONDS}
    assert not over, over
