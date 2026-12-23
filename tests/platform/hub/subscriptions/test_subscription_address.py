"""U-HUB-subscriptions, ADR-1892 amendment of 2026-12-23 (owner order: every subscription is titled with its e-mail
address): the org-scope event kind `subscription.address`, which every member reads and only who may open the record
writes (`agent_hub.events.addresses`: an active admin for the organization's record, the owner or the owner's agent for
a person's; at most `ADDRESSES_PER_REF` per record and scope) - the hub stores it like every sealed name of the
organization and never sees the address -, and the batched read of an organization's sealed records
(`GET /v1/orgs/{org}/subscriptions?records=sealed`), all in one answer; no client asks it while the writes are
stopped. The timing test measures, per ADR-1191 section 6, every single call at the bound of the records (200
subscriptions of the organization): the write of 50 and of 100 address events with the writer's check, the read of the kind a member's page
makes with 400 such events among the organization's events, and the batched list."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.events.addresses import ADDRESSES_PER_REF
from agent_hub.http.timing import TIMINGS
from tests.platform.hub.credentials.login_timing import BOUND, TRIES, report, status
from tests.platform.hub.github.support import Studio
from tests.platform.hub.subscriptions.test_org_owned import _first_key
from tests.platform.hub.subscriptions.test_org_owned_timing import _seed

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


UNCHECKED = {"contract": False}
"""A request the harness does not check against its contract (`tests/platform/hub/conftest.py` `_check_request`)."""


def _measured(method: str, route: str, call: Callable[[], object]) -> tuple[float, float]:
    """One call measured at the client and at the hub: the hub's own figure of the route (`agent_hub.http.timing`, the
    measure of ADR-1191), started anew before the call."""
    TIMINGS.snapshot(interval=True)
    TIMINGS.written()
    started = time.perf_counter()
    call()
    client = time.perf_counter() - started
    hub = [found.largest for found in TIMINGS.snapshot().routes if (found.method, found.route) == (method, route)]
    assert hub, f"the hub measured no {method} {route}"
    return client, max(hub)


def _event(studio: Studio, author: Any, ref: str) -> dict[str, Any]:
    return studio.scene.org_event(author, KIND, wg="", task="", ref=ref)


def _record(studio: Studio, owner: str, owner_kind: str, kind: str = "claude_subscription") -> str:
    """A stored subscription record of `owner` (only its owner matters to the check; the content is a placeholder)."""
    record = str(uuid7())
    studio.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, owner_kind,"
        " created_at, is_primary) VALUES (%s, %s, %s, 1, 1, '{}', '\\x00', %s, now(), %s, now(), %s)",
        record,
        owner,
        kind,
        bytes(64),
        owner_kind,
        kind != "claude_subscription",
    )
    return record


def _refused(response: Any) -> None:
    assert (response.status_code, response.json()["error"]) == (403, "forbidden"), response.text


def test_only_who_may_open_the_record_writes_its_address(desk: Any) -> None:
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    readers = _record(studio, str(scene.reader.id), "user")
    program = _record(studio, str(scene.reader.id), "user", "openai_subscription")
    # an organization's record: its admin, never a member who is no admin
    assert scene.post(scene.admin, _event(studio, scene.admin, ours)).status_code == 200
    _refused(scene.post(scene.reader, _event(studio, scene.reader, ours)))
    # a person's record (also one of the operator's pool, whose owner is the operator): its owner, never an admin
    assert scene.post(scene.reader, _event(studio, scene.reader, readers)).status_code == 200
    assert scene.post(scene.reader, _event(studio, scene.reader, program)).status_code == 200
    _refused(scene.post(scene.admin, _event(studio, scene.admin, readers)))
    # another organization's record, an ID that is no subscription record, a record of another kind
    _refused(scene.post(scene.admin, _event(studio, scene.admin, _record(studio, str(uuid7()), "org"))))
    _refused(scene.post(scene.admin, _event(studio, scene.admin, str(uuid7()))))
    _refused(
        scene.post(scene.reader, _event(studio, scene.reader, _record(studio, str(scene.reader.id), "user", "mailbox")))
    )
    # without a record ID, and from a device: refused by the kind's rules before
    assert scene.post(scene.admin, studio.scene.org_event(scene.admin, KIND, wg="", task="", ref="")).status_code == 400
    device = desk.client(scene.device).post(
        "/v1/events", json={"events": [{"event": _event(studio, scene.device, ours)}]}
    )
    assert device.status_code in (400, 403), device.text
    # a member reads the kind of the org scope - only the events the hub took; a stranger is no member
    read = scene.reader.browser.get(f"/v1/scopes/{studio.org}/events?{READ}")
    assert read.status_code == 200, read.text
    assert sorted(item["event"]["header"]["ref"] for item in read.json()["events"]) == sorted([ours, readers, program])
    assert scene.stranger.browser.get(f"/v1/scopes/{studio.org}/events?{READ}").status_code in (403, 404)


def test_only_the_canonical_form_of_a_record_id_is_taken(desk: Any) -> None:
    # Review 1 of pull request 2260: `UUID` takes other spellings of an ID, which would pass the writer's check and
    # escape the count of the record's events (`c.id::text` is the canonical form) - every one of them is refused by
    # the hub itself (sent past the harness's own check of the body against its contract)
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")

    # (the event header's own check takes a `ref` that is a UUID only in its canonical form and answers every other
    # spelling `header_invalid` first; the address check refuses it once more, `forbidden`, as
    # `tests/platform/hub/events/test_address_writer.py` shows without the header's check)
    def invalid(response: Any) -> None:
        assert (response.status_code, response.json()["error"]) == (400, "header_invalid"), response.text

    for other in (ours.upper(), ours.replace("-", ""), f"uuid:{ours}", f"urn:uuid:{ours}"):
        invalid(scene.post(scene.admin, _event(studio, scene.admin, other), extensions=UNCHECKED))
    # a request with the canonical form and another spelling of the same ID is refused as a whole
    mixed = (_event(studio, scene.admin, ours), _event(studio, scene.admin, ours.upper()))
    invalid(scene.post(scene.admin, *mixed, extensions=UNCHECKED))
    assert scene.post(scene.admin, _event(studio, scene.admin, ours)).status_code == 200
    read = scene.reader.browser.get(f"/v1/scopes/{studio.org}/events?{READ}").json()["events"]
    assert [item["event"]["header"]["ref"] for item in read] == [ours]


def test_the_bound_holds_within_one_request(desk: Any) -> None:
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    # one more than the bound in one request: refused, nothing stored
    _refused(scene.post(scene.admin, *[_event(studio, scene.admin, ours) for _ in range(ADDRESSES_PER_REF + 1)]))
    # exactly the bound in one request, then no further one
    bound = [_event(studio, scene.admin, ours) for _ in range(ADDRESSES_PER_REF)]
    assert scene.post(scene.admin, *bound).status_code == 200
    _refused(scene.post(scene.admin, _event(studio, scene.admin, ours)))
    read = scene.reader.browser.get(f"/v1/scopes/{studio.org}/events?{READ}").json()["events"]
    assert len(read) == ADDRESSES_PER_REF


def test_a_flood_of_one_record_stops_at_the_bound(desk: Any) -> None:
    studio = Studio(desk)
    scene = studio.scene
    ours = _record(studio, studio.org, "org")
    # a member who is no admin cannot add one event (above); the admin fills the bound, the next one is refused - also
    # when it comes in the same request as the last free place
    first = [_event(studio, scene.admin, ours) for _ in range(ADDRESSES_PER_REF - 1)]
    assert scene.post(scene.admin, *first).status_code == 200
    _refused(scene.post(scene.admin, _event(studio, scene.admin, ours), _event(studio, scene.admin, ours)))
    assert scene.post(scene.admin, _event(studio, scene.admin, ours)).status_code == 200
    _refused(scene.post(scene.admin, _event(studio, scene.admin, ours)))
    # another record keeps its places
    other = _record(studio, studio.org, "org")
    assert scene.post(scene.admin, _event(studio, scene.admin, other)).status_code == 200
    read = scene.reader.browser.get(f"/v1/scopes/{studio.org}/events?{READ}").json()["events"]
    assert len(read) == ADDRESSES_PER_REF + 1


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
    at_hub: dict[str, float] = {}
    # half of what the route takes (50, the most one request of the web carried before its writers were removed) and
    # the most the route takes (100), with the hub's check of every writer (two statements per call); measured without
    # the harness's own check of the body against its contract (the tests above check the same events with it)
    for size in (50, 100):
        name = f"POST /v1/events ({size} subscription.address)"
        for start in range(0, len(ids), size):
            batch = [_event(studio, admin, rid) for rid in ids[start : start + size]]

            def post(sent: list[dict[str, Any]] = batch) -> None:
                status(scene.post(admin, *sent, extensions=UNCHECKED), 200)

            client, hub = _measured("POST", "/v1/events", post)
            figures[name], at_hub[name] = max(figures.get(name, 0.0), client), max(at_hub.get(name, 0.0), hub)
    # an organization scope of a long life: `FILLER` more events of other kinds after the addresses, which the read of
    # the kind passes over (stored copies of a profile event, as the hub stores them)
    # (seeded through the owner's connection, outside the hub's statements)
    with owner.transaction():
        owner.execute(_FILLER, {"org": studio.org, "count": FILLER})
    owner.execute("ANALYZE hub.event")
    url = f"/v1/scopes/{studio.org}/events?{READ}"
    assert len(scene.reader.browser.get(url).json()["events"]) == 400
    base = f"/v1/orgs/{studio.org}/subscriptions"
    reads = {
        "GET /v1/scopes/{org}/events?kinds=subscription.address (400 of 100,800)": (
            "/v1/scopes/{scope_id}/events",
            lambda: status(scene.reader.browser.get(url), 200),
        ),
        "GET /v1/orgs/{org}/subscriptions (200 records, before)": (
            "/v1/orgs/{org}/subscriptions",
            lambda: status(admin.browser.get(base), 200),
        ),
        "GET /v1/orgs/{org}/subscriptions?records=sealed (200 records)": (
            "/v1/orgs/{org}/subscriptions",
            lambda: status(admin.browser.get(f"{base}?records=sealed"), 200),
        ),
    }
    for name, (route, call) in reads.items():
        for _ in range(TRIES):
            client, hub = _measured("GET", route, call)
            figures[name], at_hub[name] = max(figures.get(name, 0.0), client), max(at_hub.get(name, 0.0), hub)
    report(figures)
    report({f"{name} at the hub": seconds for name, seconds in at_hub.items()})
    # every call, the 100 events the route takes as well, at the hub (ADR-1191's measure) and at the client (ADR-1191:
    # no call unasserted)
    assert all(seconds < BOUND for seconds in [*figures.values(), *at_hub.values()]), (figures, at_hub)
