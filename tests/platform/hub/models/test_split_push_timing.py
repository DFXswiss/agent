"""U-HUB-outbox-timing (ADR-1191 section 6) for rule 2c of `agent_hub.outbox.process`: a push whose parts meet the held
audit lock and run again, each shorter, until it has run its most parts (`PARTS`).

The push holds three reports of stopped VMs, a malformed item and a `usage` item that ends the block of an access. Another
connection holds the audit lock at the first run of every part and gives it back before the second: the part is rolled
back behind the limit and runs again with its first VM report alone, so the push makes eight runs in four parts. The same
push without that connection runs once and is the comparison. The time in which the other connection takes and gives back
the lock counts as the push's.

The volume is the one of `test_program_limits_timing._estate` (300,000 sessions, 2,000,000 decisions, 500,000 limits,
2,000,000 observations), `VMS` rows of `hub.vm` on the pushing device and `AUDIT_ROWS` rows of `hub.audit`, all quieted.
`limits.worked` runs in full; only its answer is replaced by the key of the session's own access, because the block of a
released record would have to be made anew for every push. Every request is measured at the hub (`Timer`, ADR-1191
section 2) and every statement of the route read from the hub's own figures; each is held to the maximum and printed."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.http import maximum
from agent_hub.models import limits
from agent_hub.outbox import routes
from agent_hub.outbox.process import PARTS
from tests.platform.hub import statement_budget
from tests.platform.hub.autofix.test_autofix_timing import Timer
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contract_checks import contracts_after
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_program_limits_timing import _own, bound, pinned_estate  # noqa: F401 - fixtures
from tests.platform.hub.monitoring.github_capacity_volume import AUDIT_ROWS, SEED_AUDIT
from tests.platform.hub.outbox.support import NOT_CONTRACT, new_vm
from tests.platform.hub.outbox.test_metrics_push_timing import reset, route_statements
from tests.platform.hub.quiet import quiet

CALLS, VMS, REPORTED = 20, 500_000, PARTS - 1
BOUND_SECONDS = maximum.of_seconds("POST /v1/device/outbox")
SEED_VMS = """
INSERT INTO hub.vm (id, device_id, state, golden_version, cpus, memory_mib, disk_gib, created_at, state_at)
SELECT 'vm-' || lpad(to_hex(i), 8, '0'), %(device)s, 'deleted', 'golden-1', 4, 8192, 20, %(now)s, %(now)s
FROM generate_series(1, %(count)s) i
"""


class Runs:
    """`process` as the route calls it: whether each run took the audit lock first and, while `contended`, the lock held
    by `other` in every run that did not."""

    def __init__(self, other: Any) -> None:
        self.other = other
        self.process = vars(routes)["process"]
        self.audited: list[bool] = []
        self.contended = self.held = False

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.audited.append(kwargs["audited"])
        wanted = self.contended and not kwargs["audited"]
        if wanted != self.held:
            self.other.execute(f"SELECT pg_advisory_{'lock' if wanted else 'unlock'}(%s)", (AUDIT_LOCK,))
            self.held = wanted
        return self.process(*args, **kwargs)


@pytest.fixture
def seeded(keys: Keys, pinned_estate: str, migrated_db: HubDatabase) -> str:  # noqa: F811 - the fixture of the volume
    """The pinned session of the volume, with the VMs and the audit rows beside it."""
    with statement_budget.fixture_setup("seeded"), migrated_db.admin() as connection:
        connection.execute(SEED_VMS, {"device": keys.device.id, "now": keys.hub.clock(), "count": VMS})
        found = connection.execute("SELECT seq, hash, at FROM hub.audit ORDER BY seq DESC LIMIT 1").fetchone()
        head, last, at = (0, "0" * 64, None) if found is None else (found[0], found[1], found[2])
        connection.execute(SEED_AUDIT, {"head": head, "hash": last, "at": at or datetime.now(UTC), "count": AUDIT_ROWS})
    quiet(migrated_db, "hub.vm", "hub.audit")
    return pinned_estate


def _push(keys: Keys, session: str, vms: list[str]) -> list[str]:
    """One push of the module docstring; the statuses of its items."""
    meter, device = keys.bill.meter, keys.device
    outbox = meter.outbox
    items = [outbox.vm(meter.next_seq(device), vm, "stopped") for vm in vms]
    alert = {"alert": "vm_budget_exceeded", "value": 2}
    malformed = outbox.audit(meter.next_seq(device), "runner.alert", alert, target_kind="device")
    malformed["body"]["more"] = 1  # no body of its kind
    used = outbox.usage(meter.next_seq(device), session)
    used["body"]["at"] = outbox.now()
    with contracts_after():
        response = outbox.push(*items, malformed, used, device=device, extensions=NOT_CONTRACT)
    assert response.status_code == 200, response.text
    return [result["status"] for result in response.json()["results"]]


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_a_push_that_meets_the_held_audit_lock_in_every_part_holds_the_maximum(
    keys: Keys, seeded: str, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    own, _api = _own(keys.bill.scene.writer.id)
    real = limits.worked

    def worked(*args: Any, **kwargs: Any) -> str:
        real(*args, **kwargs)
        return own

    monkeypatch.setattr(limits, "worked", worked)
    timer = Timer(keys.hub.app.middleware_stack)
    monkeypatch.setattr(keys.hub.app, "middleware_stack", timer)
    vms = [new_vm() for _ in range(REPORTED)]
    requests: dict[str, list[float]] = {}
    statements: dict[str, float] = {}
    with migrated_db.connect(migrated_db.owner_role, autocommit=True) as other:
        runs = Runs(other)
        monkeypatch.setattr(routes, "process", runs)
        for name, wanted in (
            ("the lock free", [False]),
            ("the lock held at the first run of every part", [False, True] * PARTS),
        ):
            runs.contended = len(wanted) > 1
            timer.seen.clear()
            reset()
            for _ in range(CALLS):
                runs.audited.clear()
                assert _push(keys, seeded, vms) == ["ok"] * REPORTED + ["rejected", "ok"]
                assert runs.audited == wanted
            requests[name] = list(timer.seen)
            for text, (_count, _total, largest) in route_statements().items():
                statements[text] = max(statements.get(text, 0.0), largest)
    for name, seen in requests.items():
        every = [round(one * 1000, 1) for one in seen]
        print(f"\nADR-1191 split push, {name}: slowest {max(every)} ms, median {sorted(every)[CALLS // 2]} ms; {every}")
    slowest = sorted(statements.items(), key=lambda pair: -pair[1])
    print("".join(f"\nsplit push statement: {seconds * 1000:.1f} ms {text[:110]}" for text, seconds in slowest[:5]))
    assert all(len(seen) == CALLS for seen in requests.values())
    assert max(max(seen) for seen in requests.values()) < BOUND_SECONDS, requests
    assert slowest[0][1] < BOUND_SECONDS, slowest[0]
