"""U-HUB-deploy (timing, ADR-1191, ADR-849 sections 3 and 4): every route of the deploy targets and their sealed
mailbox answers within the maximum in the hub's process, on a real PostgreSQL, at a volume above production's: 100,000
targets of other workgroups with 200,000 entries, `LISTED` targets of the measured workgroup, more than `total` counts
exactly, and for the measured target 5,000 entries before the measured ones.

Each call is timed around the hub app's whole ASGI stack (`Timer` of
`tests/platform/hub/auth/test_approval_passkeys_timing.py`, ADR-1191 section 2); the bound is the rule's own: every
one of the `CALLS` measured calls of each route stays below the maximum. What a call needs beforehand (a sealed record,
a fresh target to retire, a sealed entry and the device's signed headers) is made before each call and outside the
timer. The rate limits are lifted: the routes are measured, not the limits of one client.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import psycopg
import pytest

from agent_hub.crypto.encoding import b64u_encode, canonical
from agent_hub.crypto.ids import uuid7
from agent_hub.deploy import entries
from agent_hub.deploy.targets import TOTAL_MAX
from agent_hub.http import limits
from tests.platform.hub.auth.test_approval_passkeys_timing import BOUND_SECONDS, Bench, Timer, figures
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.deploy.support import Bench as Desk
from tests.platform.hub.deploy.support import Device
from tests.platform.hub.quiet import quiet

CALLS = 200
OTHERS = 100_000
OWN = 5_000
LISTED = 12_000
VOLUME = """
INSERT INTO hub.deploy_target (id, org_id, wg_id, device_sig, device_kem, reader_kem, ask, version, epoch, header_text,
  ct, sig, created_by, created_at, updated_by, updated_at)
SELECT gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), 'ssh-ed25519 ' || repeat('A', 68),
  decode(repeat('01', 32), 'hex'), decode(repeat('02', 32), 'hex'), '{}', 1, 1, '{}', decode(repeat('03', 200), 'hex'),
  decode(repeat('04', 64), 'hex'), gen_random_uuid(), %(now)s, gen_random_uuid(), %(now)s
FROM generate_series(1, %(others)s);
INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, not_after, entry, received_at)
SELECT t.id, s, gen_random_uuid(), t.org_id, t.wg_id, 'proposal', repeat('a', 64), %(now)s, %(entry)s, %(now)s
FROM (SELECT id, org_id, wg_id FROM hub.deploy_target WHERE id <> %(target)s) t, generate_series(1, 2) s;
INSERT INTO hub.deploy_entry (target_id, seq, id, org_id, wg_id, kind, request, not_after, entry, received_at)
SELECT t.id, s, gen_random_uuid(), t.org_id, t.wg_id, 'proposal', repeat('a', 64), %(now)s - interval '2 hours',
  %(entry)s, %(now)s - interval '2 hours'
FROM hub.deploy_target t, generate_series(1, %(own)s) s WHERE t.id = %(target)s;
INSERT INTO hub.deploy_target (id, org_id, wg_id, device_sig, device_kem, reader_kem, ask, version, epoch, header_text,
  ct, sig, created_by, created_at, updated_by, updated_at, retired_by, retired_at)
SELECT overlay(gen_random_uuid()::text placing '7' from 15 for 1)::uuid, t.org_id, t.wg_id, t.device_sig, t.device_kem,
  t.reader_kem, '{}', 1, t.epoch, t.header_text, t.ct, t.sig, t.created_by, %(now)s, t.updated_by, %(now)s,
  t.created_by, %(now)s
FROM hub.deploy_target t, generate_series(1, %(listed)s) WHERE t.id = %(target)s;
ANALYZE hub.deploy_target, hub.deploy_entry
"""
SEEDED = ("hub.deploy_target", "hub.deploy_entry")


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


@pytest.mark.timing
def test_every_route_of_the_deploy_targets_and_the_mailbox_stays_below_the_maximum(
    bench: Desk, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch, migrated_db: HubDatabase
) -> None:
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    for kind in entries.PER_HOUR:
        monkeypatch.setitem(entries.PER_HOUR, kind, 10_000_000)
    hub, scene = bench.hub, bench.desk.scene
    target, device = bench.created(scene.writer)
    proposal, text = bench.proposal(target, device)
    sample = canonical(proposal).decode("ascii")
    values = {"now": hub.clock(), "others": OTHERS, "own": OWN, "listed": LISTED}
    values |= {"target": target, "entry": sample}
    for statement in VOLUME.split(";"):
        if statement.strip():
            owner.execute(statement, values if "%(" in statement else None)
    quiet(migrated_db, *SEEDED)
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    timed = Bench(timer)
    state: dict[str, Any] = {"version": 1}

    def create_reset() -> None:
        state["create"] = bench.sealed(scene.writer, uuid7())

    def create() -> Any:
        record = state["create"]
        found = Device()
        body = {
            "record": record,
            "device_sig": found.key_line,
            "device_kem": b64u_encode(found.kem_pk),
            "reader_kem": b64u_encode(found.reader_pk),
            "ask": [scene.reader.id],
        }
        return ok(scene.writer.browser.post(f"/v1/workgroups/{bench.wg}/deploy-targets", json=body))

    def retire_reset() -> None:
        state["retire"] = bench.created(scene.writer)[0]

    def ask() -> Any:
        answer = ok(
            scene.writer.browser.put(
                f"/v1/deploy-targets/{target}/ask",
                json={"ask": [scene.reader.id], "expected_version": state["version"]},
            )
        )
        state["version"] = answer["version"]
        return answer

    def entry_reset(kind: str) -> Callable[[], None]:
        def reset() -> None:
            state[kind] = bench.proposal(target, device)[0] if kind == "proposal" else bench.status(target, device)

        return reset

    def signature_reset() -> None:
        state["signature"] = bench.signature(target, device, text)

    timed.routes = {
        "POST /v1/workgroups/{wg}/deploy-targets": create,
        "GET /v1/workgroups/{wg}/deploy-targets": lambda: ok(
            scene.reader.browser.get(f"/v1/workgroups/{bench.wg}/deploy-targets", params={"limit": "50"})
        ),
        "GET /v1/workgroups/{wg}/deploy-targets (total)": lambda: ok(
            scene.reader.browser.get(
                f"/v1/workgroups/{bench.wg}/deploy-targets", params={"limit": "10", "total": "true"}
            )
        ),
        "GET /v1/deploy-targets/{id}": lambda: ok(scene.reader.browser.get(f"/v1/deploy-targets/{target}")),
        "PUT /v1/deploy-targets/{id}/ask": ask,
        "POST /v1/deploy-targets/{id}/retire": lambda: ok(
            scene.writer.browser.post(f"/v1/deploy-targets/{state['retire']}/retire", json={})
        ),
        "POST /v1/deploy-targets/{id}/proposals": lambda: ok(
            bench.post_entry("proposal", device, target, state["proposal"]), 201
        ),
        "PUT /v1/deploy-targets/{id}/status": lambda: ok(
            bench.post_entry("status", device, target, state["status"]), 201
        ),
        "POST /v1/deploy-targets/{id}/signatures": lambda: ok(
            scene.reader.browser.post(f"/v1/deploy-targets/{target}/signatures", json=state["signature"]), 201
        ),
        "GET /v1/deploy-targets/{id}/entries (device)": lambda: ok(bench.entries(device, target, after=OWN - 60)),
        "GET /v1/deploy-targets/{id}/entries (member)": lambda: ok(
            scene.reader.browser.get(
                f"/v1/deploy-targets/{target}/entries", params={"after": str(OWN - 60), "limit": "50"}
            )
        ),
        "GET /v1/deploy-targets/{id}/entries (newest first)": lambda: ok(
            scene.reader.browser.get(
                f"/v1/deploy-targets/{target}/entries", params={"before": str(2**53 - 1), "limit": "50"}
            )
        ),
    }
    timed.resets = {
        "POST /v1/workgroups/{wg}/deploy-targets": create_reset,
        "POST /v1/deploy-targets/{id}/retire": retire_reset,
        "POST /v1/deploy-targets/{id}/proposals": entry_reset("proposal"),
        "PUT /v1/deploy-targets/{id}/status": entry_reset("status"),
        "POST /v1/deploy-targets/{id}/signatures": signature_reset,
    }
    # the count reads to its bound, past which `total` says only that there are more
    assert timed.routes["GET /v1/workgroups/{wg}/deploy-targets (total)"]()["total"] == TOTAL_MAX + 1
    measured = {name: timed.measure(name, calls=CALLS) for name in timed.routes}
    for name, durations in measured.items():
        print("ms max/p99/median", name, [round(value, 1) for value in figures(durations)])
    over = {
        name: [round(value * 1000, 1) for value in durations if value >= BOUND_SECONDS]
        for name, durations in measured.items()
    }
    assert not any(over.values()), {name: found for name, found in over.items() if found}
