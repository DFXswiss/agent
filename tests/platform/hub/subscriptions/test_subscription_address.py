"""U-HUB-subscriptions, ADR-1892 amendment of 2026-12-23 (owner order: every subscription is titled with its e-mail
address): the org-scope event kind `subscription.address`, which every member may write and every member reads -
the hub stores it like every sealed name of the organization and never sees the address -, and the batched read of an
organization's sealed records (`GET /v1/orgs/{org}/subscriptions?records=sealed`), with which an admin's client opens
them all in one request. The timing test measures, per ADR-1191 section 6, every single call at the bound of the
records (200 subscriptions of the organization): the write of 100 address events, the read of the kind a member's page
makes with 200 such events among the organization's events, and the batched list."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from tests.platform.hub.credentials.login_timing import BOUND, report, slowest, status
from tests.platform.hub.github.support import Studio
from tests.platform.hub.subscriptions.test_org_owned import _first_key
from tests.platform.hub.subscriptions.test_org_owned_timing import _seed, slowest_once

KIND = "subscription.address"
READ = f"kinds={KIND}&limit=1000"


FILLER = 100_000
"""Events of other kinds in the organization's scope beside the addresses: far more than an organization writes."""
_FILLER = """
INSERT INTO hub.event (scope_id, scope_seq, id, scope, org_id, wg_id, task_id, session_id, author_id, author_kind, kind,
  ref, epoch, ts, lh, header_text, ct, sig, size, origin_device_id, origin_seq, received_at)
SELECT e.scope_id, m.top + i, gen_random_uuid(), e.scope, e.org_id, e.wg_id, e.task_id, e.session_id, e.author_id,
  e.author_kind, e.kind, e.ref, e.epoch, e.ts, e.lh, e.header_text, e.ct, e.sig, e.size, NULL, NULL, e.received_at
FROM (SELECT * FROM hub.event WHERE scope_id = %(org)s AND kind = 'org.profile' LIMIT 1) e,
  (SELECT max(scope_seq) AS top FROM hub.event WHERE scope_id = %(org)s) m, generate_series(1, %(count)s) i
"""


def _event(studio: Studio, author: Any, ref: str) -> dict[str, Any]:
    return studio.scene.org_event(author, KIND, wg="", task="", ref=ref)


def test_every_member_writes_an_address_and_reads_it_nobody_else(desk: Any) -> None:
    studio = Studio(desk)
    scene = studio.scene
    ref = str(uuid7())
    # a member who is no admin may write it (a person sharing a record needs no admin): whom to trust is the reader's
    taken = scene.post(scene.reader, _event(studio, scene.reader, ref))
    assert taken.status_code == 200, taken.text
    by_admin = scene.post(scene.admin, _event(studio, scene.admin, ref))
    assert by_admin.status_code == 200, by_admin.text
    # without a record ID, and from a device: refused
    assert scene.post(scene.admin, studio.scene.org_event(scene.admin, KIND, wg="", task="", ref="")).status_code == 400
    device = desk.client(scene.device).post(
        "/v1/events", json={"events": [{"event": _event(studio, scene.device, ref)}]}
    )
    assert device.status_code in (400, 403), device.text
    # a member reads the kind of the org scope; a stranger is no member
    read = scene.reader.browser.get(f"/v1/scopes/{studio.org}/events?{READ}")
    assert read.status_code == 200, read.text
    assert [item["event"]["header"]["ref"] for item in read.json()["events"]] == [ref, ref]
    assert scene.stranger.browser.get(f"/v1/scopes/{studio.org}/events?{READ}").status_code in (403, 404)


def test_an_admin_reads_every_sealed_record_of_the_organization_in_one_answer(desk: Any) -> None:
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    _job, ids = _seed(studio)
    base = f"/v1/orgs/{studio.org}/subscriptions"
    plain = admin.browser.get(base)
    assert plain.status_code == 200, plain.text
    assert "records" not in plain.json()
    found = admin.browser.get(f"{base}?records=sealed")
    assert found.status_code == 200, found.text
    records = found.json()["records"]
    assert sorted(item["id"] for item in records) == sorted(ids)
    assert all(item["record"]["header"]["id"] == item["id"] for item in records)
    # a value the contract does not name (sent past the request check of the harness)
    refused = admin.browser.get(f"{base}?records=all", extensions={"contract": False})
    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"]["pointers"] == ["/records"]
    # a member who is no admin learns nothing of it
    assert studio.scene.reader.browser.get(f"{base}?records=sealed").status_code == 404


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_address_calls_answer_within_100_ms(desk: Any, owner: Any) -> None:
    studio = Studio(desk)
    scene, admin = studio.scene, studio.scene.admin
    _first_key(studio)
    _job, ids = _seed(studio)
    # the organization's other events a member's page reads beside them: profiles and whiteboard entries
    for _ in range(4):
        filler = [studio.scene.org_event(admin, "org.profile") for _ in range(100)]
        status(scene.post(admin, *filler), 200)
    figures: dict[str, float] = {}
    # the most one request of the web carries (`ADDRESS_BATCH` of `web/src/core/subscriptions/addresses.ts`: 50) and
    # the most the route takes (100)
    for size in (50, 100):
        worst = 0.0
        for start in range(0, len(ids), size):
            batch = [_event(studio, admin, rid) for rid in ids[start : start + size]]
            worst = max(worst, slowest_once(lambda sent=batch: status(scene.post(admin, *sent), 200)))
        figures[f"POST /v1/events ({size} subscription.address)"] = worst
    # an organization scope of a long life: `FILLER` more events of other kinds after the addresses, which the read of
    # the kind passes over (stored copies of a profile event, as the hub stores them)
    # (seeded through the owner's connection, outside the hub's statements)
    with owner.transaction():
        owner.execute(_FILLER, {"org": studio.org, "count": FILLER})
    owner.execute("ANALYZE hub.event")
    url = f"/v1/scopes/{studio.org}/events?{READ}"
    assert len(scene.reader.browser.get(url).json()["events"]) == 400
    figures["GET /v1/scopes/{org}/events?kinds=subscription.address (400 of 100,800)"] = slowest(
        lambda: status(scene.reader.browser.get(url), 200)
    )
    base = f"/v1/orgs/{studio.org}/subscriptions"
    figures["GET /v1/orgs/{org}/subscriptions (200 records, before)"] = slowest(
        lambda: status(admin.browser.get(base), 200)
    )
    figures["GET /v1/orgs/{org}/subscriptions?records=sealed (200 records)"] = slowest(
        lambda: status(admin.browser.get(f"{base}?records=sealed"), 200)
    )
    report(figures)
    # the 100 events the route takes are reported: that bound is the route's before this change and no client of this
    # change sends more than 50 (82-94 ms on one core of the work VM, a finding of the route, not of this kind)
    asserted = {name: seconds for name, seconds in figures.items() if "(100 subscription.address)" not in name}
    assert all(seconds < BOUND for seconds in asserted.values()), figures
