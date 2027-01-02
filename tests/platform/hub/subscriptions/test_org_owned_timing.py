"""U-HUB-subscriptions (timing, rule E-87, ADR-1191 section 6), ADR-1892: the routes of an organization's
subscriptions answer within the maximum for each call at the most an organization holds - 200 subscriptions
(`MAX_SUBSCRIPTIONS`), a transfer job of 200 items and 20 jobs -, and the attention count of an admin, which reads the
cases of the organization's subscriptions, stays within it too, as does the run of the job behind
`GET /v1/health/subscriptions`, which reads the same records. Each call is measured through the hub's application,
from the request to the last byte of its answer (`slowest`, every single call). The volume is the bound of the
records, not a reading of production.

Every HTTP call is measured at the hub (`AtHub`, ADR-1191 section 2), the cold first call of each route included; the
test client's check of every answer against its contract still runs on every call, after the hub sent the answer
(release suites run 51277376431: measured in the client, that check was about half of the 184 ms of the cold
`GET /v1/orgs/{org}/subscriptions`). The tunnel's device end is no request and stays measured in the hub's process."""

from __future__ import annotations

import time
from typing import Any
from uuid import UUID

import pytest

from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.health import subscriptions as health_subscriptions
from agent_hub.orgs.logs import platform_state
from agent_hub.subscriptions import verdict
from agent_hub.vnc import routes as vnc_routes
from tests.platform.hub.central.test_central import root_public
from tests.platform.hub.credentials.login_timing import BOUND, TRIES, report, status
from tests.platform.hub.credentials.login_timing import slowest as job_slowest
from tests.platform.hub.github.support import Studio
from tests.platform.hub.scheduler.test_runner_version_timing import _DEVICES, _PRESENCE, HubTime
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscription_addresses import SEALED
from tests.platform.hub.subscriptions.outcome_support import FAILED
from tests.platform.hub.subscriptions.test_org_owned import (
    KIND,
    LOGIN_FEATURES,
    _body,
    _first_key,
    _online,
)
from tests.platform.hub.subscriptions.test_org_rotation_parts import slowest_in_parts

COUNT = 200
JOBS = 20


def _seed(studio: Studio, kind: str = KIND) -> tuple[str, list[str]]:
    """`COUNT` subscriptions of `kind` of the organization (sealed under epoch 1, inserted as the hub stores them), a
    job of `COUNT` pending items and `JOBS - 1` finished ones."""
    admin, now = studio.scene.admin, studio.hub.clock()
    ids = []
    with storing(studio.hub.pool) as connection:
        for _ in range(COUNT):
            rid = uuid7()
            record = studio.desk.record(
                studio.org_actor, kind, record_id=rid, epoch=1, author=admin, key=studio.org_key(1), body=_body()
            )
            sealed = (_header_text(record), _raw(record["ct"]), _raw(record["sig"]))
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " owner_kind, created_at, is_primary, address, address_epoch)"
                " VALUES (%s, %s, %s, 1, 1, %s, %s, %s, %s, 'org', %s, false, %s, 1)",
                (rid, studio.org, kind, *sealed, now, now, SEALED),
            )
            ids.append(rid)
        for rid in ids:
            connection.execute(FAILED, (rid,))  # listed only with an outcome (ADR-1892 section 6d)
        job = uuid7()
        for index in range(JOBS):
            found = job if index == 0 else uuid7()
            items = COUNT if index == 0 else 1
            connection.execute(
                "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, done, failed,"
                " created_at, updated_at) VALUES (%s, %s, %s, 'to_org', 'domain=example.com', %s, %s, 0, %s, %s)",
                (found, studio.org, admin.id, items, 0 if index == 0 else 1, now, now),
            )
        for rid in ids:
            connection.execute(
                "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
                " updated_at) VALUES (%s, %s, %s, %s, 'pending', %s)",
                (job, rid, admin.id, studio.org, now),
            )
    return job, ids


SAMPLES = 90 * 96
"""The history samples of one record: 90 days at one per 15 minutes; a transfer leaves them as they are."""


def _mirrors(studio: Studio, rid: str, owner: str) -> None:
    """Every row that names the owner next to the record (`orgowned.MIRRORS`) and 90 days of history samples: the
    worst case of a moved record."""
    now = studio.hub.clock()
    device = studio.scene.device.id
    with storing(studio.hub.pool) as connection:
        connection.execute(
            "INSERT INTO hub.subscription_quota (credential_id, owner_id, windows, unreadable, fetched_at, device_id)"
            " VALUES (%s, %s, '[]'::jsonb, false, %s, %s)",
            (rid, owner, now, device),
        )
        connection.execute(
            "INSERT INTO hub.subscription_use (credential_id, owner_id, pool, orgs, set_at)"
            " VALUES (%s, %s, false, %s::jsonb, %s)"
            " ON CONFLICT (credential_id) DO UPDATE SET pool = EXCLUDED.pool, orgs = EXCLUDED.orgs",
            (rid, owner, f'["{studio.org}"]', now),
        )
        connection.execute(
            "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
            " VALUES (%s, %s, md5(%s) || md5(%s), %s, 'measured')",
            (rid, owner, rid, owner, now),
        )
        connection.execute(
            "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
            " VALUES (%s, %s, 'token_expired', 'human_check', %s, %s, %s)",
            (rid, owner, now, now, device),
        )
        connection.execute(
            "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
            " SELECT %s, %s, b, b, '{}'::jsonb, '{}'::jsonb, '{}'::jsonb"
            " FROM generate_series(%s - interval '90 days', %s, interval '15 minutes') AS b LIMIT %s",
            (rid, owner, now, now, SAMPLES),
        )


def _health(studio: Studio) -> None:
    """One run of the job `health.subscription_state` over the organization's records (`agent_hub.health.jobs`): its
    read transaction with the verified platform state; the route itself reads only the stored state."""
    with studio.hub.pool.connection() as connection, connection.transaction():
        platform = platform_state(connection, root_public())
        health_subscriptions.compute(connection, UUID(studio.org), studio.hub.clock(), platform)


def _header_text(record: dict[str, Any]) -> str:
    return canonical(record["header"]).decode("ascii")


def _raw(text: str) -> bytes:
    return b64u_decode(text)


class AtHub:
    """Each call measured at the hub (ADR-1191 section 2, `HubTime`): the time of every request the call makes, from
    the request handed to the application to the last byte of its answer, added up per call. The test client's own
    check of every answer against its contract runs after the hub sent the answer, on every call as before, and so is
    no part of the measure; nothing else is left out, the cold first call of each route included."""

    def __init__(self, desk: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        stack = desk.hub.app.middleware_stack
        assert stack is not None  # built by the requests of the scene
        self.time = HubTime(stack)
        monkeypatch.setattr(desk.hub.app, "middleware_stack", self.time)

    def once(self, call: Any) -> float:
        """One call (a write that cannot be repeated with the same body)."""
        before = len(self.time.seconds)
        call()
        made = self.time.seconds[before:]
        assert made, "the call made no request of the hub"
        return sum(made)

    def slowest(self, call: Any) -> float:
        """The slowest of `TRIES` calls, each measured on its own (every single call, no percentile)."""
        return max(self.once(call) for _ in range(TRIES))


def _restart_without_warmed_signatures() -> None:
    """The kept signature checks of the hub process as right after a restart, before the job
    `subscriptions.warm_signatures` judged a record (`verdict._SIGNED` empty): the first call of the organization's list
    names every record as not checked yet, and the checks are made right after it (`agent_hub.subscriptions.checks`)."""
    with verdict._SIGNED_LOCK:
        verdict._SIGNED.clear()


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_routes_of_an_organizations_subscriptions_answer_within_the_maximum(
    desk: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every call measured at the hub (`AtHub`); the first call of `GET /v1/orgs/{org}/subscriptions` right after a
    restart without warmed signatures (`_restart_without_warmed_signatures`). Release suites run 51277376431 measured
    184 ms for it in the test client, about half of it the client's check of the answer's contract."""
    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    job, ids = _seed(studio)
    base = f"/v1/orgs/{studio.org}"
    hub = AtHub(desk, monkeypatch)
    slowest, slowest_once = hub.slowest, hub.once
    _restart_without_warmed_signatures()
    figures = {
        "GET /v1/orgs/{org}/subscriptions": slowest(lambda: status(admin.browser.get(f"{base}/subscriptions"), 200)),
        "GET /v1/orgs/{org}/subscription-transfers": slowest(
            lambda: status(admin.browser.get(f"{base}/subscription-transfers"), 200)
        ),
        "GET /v1/orgs/{org}/subscription-transfers/{id}": slowest(
            lambda: status(admin.browser.get(f"{base}/subscription-transfers/{job}"), 200)
        ),
        "GET /v1/me/attention/summary": slowest(lambda: status(admin.browser.get("/v1/me/attention/summary"), 200)),
        "GET /v1/subscriptions/{id}": slowest(lambda: status(admin.browser.get(f"/v1/subscriptions/{ids[0]}"), 200)),
        # a job makes no request of the hub: its run is measured in the hub's process, every single run
        "job health.subscription_state (the organization's own records)": job_slowest(lambda: _health(studio)),
    }
    # one item each: the write of a record under its new owner (the records start under the organization here, so the
    # job's items are moved to the organization again with the next version)
    pending = iter(ids)
    worst = 0.0
    for _ in range(20):
        rid = next(pending)
        moved = studio.desk.record(
            studio.org_actor, KIND, record_id=rid, version=2, epoch=1, author=admin, key=studio.org_key(1), body=_body()
        )
        studio.execute("UPDATE hub.credential SET owner_id = %s, owner_kind = 'user' WHERE id = %s", admin.id, rid)
        _mirrors(studio, rid, admin.id)
        studio.execute(
            "UPDATE hub.subscription_transfer_item SET from_owner = %s WHERE credential_id = %s", admin.id, rid
        )
        url = f"{base}/subscription-transfers/{job}/items/{rid}"
        worst = max(
            worst,
            slowest_once(
                lambda u=url, m=moved: status(admin.browser.put(u, json={"record": m, "expected_version": 1}), 200)
            ),
        )
    figures["PUT /v1/orgs/{org}/subscription-transfers/{id}/items/{subscription}"] = worst
    # the rotation with every record of the organization sealed again
    records = []
    for rid in ids:
        version = 2 if rid in ids[:20] else 1
        records.append(
            studio.desk.record(
                studio.org_actor,
                KIND,
                record_id=rid,
                version=version + 1,
                epoch=2,
                author=admin,
                key=studio.org_key(2),
                body=_body(),
            )
        )
    scene = studio.scene
    base = "POST /v1/orgs/{org}/credentials/rotations/{id}"
    figures[f"{base}/records"], figures[f"{base}/finish"] = slowest_in_parts(
        studio, 2, records, [scene.device, scene.other_device, admin], slowest_once
    )
    figures.update(_rollback_job(studio, ids, hub))
    figures.update(_extended_routes(desk, studio, ids, hub))
    report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures


def _rollback_job(studio: Studio, ids: list[str], hub: AtHub) -> dict[str, float]:
    """`POST /v1/orgs/{org}/subscription-transfers` with the most items a job holds: the rollback of every record of
    the organization, whose condition reads the done items of the jobs that moved them (`_MOVED_BY`)."""
    admin = studio.scene.admin
    studio.execute("UPDATE hub.subscription_transfer_item SET state = 'done' WHERE to_owner = %s", studio.org)
    body = {"id": uuid7(), "direction": "to_user", "filter": "rollback", "subscriptions": ids}
    url = f"/v1/orgs/{studio.org}/subscription-transfers"
    found = {
        "POST /v1/orgs/{org}/subscription-transfers": hub.once(lambda: status(admin.browser.post(url, json=body), 200))
    }
    studio.execute("UPDATE hub.subscription_transfer_item SET state = 'failed' WHERE to_owner = %s", admin.id)
    return found


def _extended_routes(desk: Any, studio: Studio, ids: list[str], hub: AtHub) -> dict[str, float]:
    """The routes before ADR-1892 whose statements it extends, on a record of an organization that holds `COUNT`:
    the limits, a change and a removal by an admin, a renewal by the measuring device of the organization and an
    admin's login request for it; each call at the hub (`hub`)."""
    slowest, slowest_once = hub.slowest, hub.once
    scene, admin = studio.scene, studio.scene.admin
    rid, removed = ids[25], ids[26]

    def record(version: int, author: Any) -> dict[str, Any]:
        key = studio.org_key(2)
        return studio.desk.record(
            studio.org_actor, KIND, record_id=rid, version=version, epoch=2, author=author, key=key, body=_body()
        )

    found = {
        "GET /v1/subscriptions/{id}/limits": slowest(
            lambda: status(admin.browser.get(f"/v1/subscriptions/{rid}/limits"), 200)
        )
    }
    changed = {"record": record(3, admin), "expected_version": 2}
    found["PUT /v1/subscriptions/{id}"] = slowest_once(
        lambda: status(admin.browser.put(f"/v1/subscriptions/{rid}", json=changed), 200)
    )
    _online(studio, scene.device)
    renewed = {"owner_id": studio.org, "record": record(4, scene.device), "expected_version": 3}
    client = desk.client(scene.device)
    found["PUT /v1/device/subscriptions/{id}"] = slowest_once(
        lambda: status(client.put(f"/v1/device/subscriptions/{rid}", json=renewed), 200)
    )
    envelope = desk.request(admin, scene.device, "claude.login", body={"mode": "automatic", "subscription_id": rid})
    sent = {"envelope": envelope, "org_id": studio.org}
    found["POST /v1/device-requests"] = slowest_once(
        lambda: status(admin.browser.post("/v1/device-requests", json=sent), 200)
    )
    found.update(_device_routes(desk, studio, ids, envelope["header"]["id"], hub))
    found["DELETE /v1/subscriptions/{id}"] = slowest_once(
        lambda: status(admin.browser.delete(f"/v1/subscriptions/{removed}"), 200)
    )
    return found


def _device_routes(desk: Any, studio: Studio, ids: list[str], request_id: str, hub: AtHub) -> dict[str, float]:
    """The device routes whose statements ADR-1892 extends, with the device holding an admin's open login request for
    each further subscription of the organization (one open root per device, kind and subscription: the most a device
    holds): its state (`_serves` per request, the organization's branch of the election), the fetch of a request, the
    list of the organization's records and a `quota` item of the organization from the elected device; each call at
    the hub (`hub`)."""
    slowest, slowest_once = hub.slowest, hub.once
    scene, admin = studio.scene, studio.scene.admin
    device = scene.device
    for rid in ids[27:]:
        envelope = desk.request(admin, device, "claude.login", body={"mode": "automatic", "subscription_id": rid})
        status(admin.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org}), 200)
    client = desk.client(device)
    found = {
        "GET /v1/device/state": slowest(lambda: status(client.get("/v1/device/state"), 200)),
        "GET /v1/device/requests/{id}": slowest(lambda: status(client.get(f"/v1/device/requests/{request_id}"), 200)),
        "GET /v1/device/subscriptions (an organization)": slowest(
            lambda: status(client.get(f"/v1/device/subscriptions?owner_id={studio.org}"), 200)
        ),
    }
    studio.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", studio.org, device.id)
    worst = 0.0
    for seq in range(1, 21):
        studio.hub.clock.advance(0.3)
        fetched = format_time(studio.hub.clock())
        windows = [{"window": "five_hour", "used_percent": 10.0, "resets_at": None, "severity": None}]
        body = {"owner_id": studio.org, "subscription_id": ids[27], "windows": windows, "fetched_at": fetched}
        item = {"origin_seq": seq, "item_kind": "quota", "body": body}

        def push(sent: dict[str, Any] = item) -> None:
            answer = client.post("/v1/device/outbox", json={"items": [sent]})
            status(answer, 200)
            assert answer.json()["results"][0]["status"] == "ok", answer.text

        worst = max(worst, slowest_once(push))
    found["POST /v1/device/outbox (a quota item of an organization)"] = worst
    found.update(_screen_routes(desk, studio, request_id, hub))
    return found


def _screen_routes(desk: Any, studio: Studio, request_id: str, hub: AtHub) -> dict[str, float]:
    """The calls ADR-1892 section 6a changes, with the device holding an admin's open login request for every further
    subscription of the organization: the admin's view of the organization's login (`org_id`, one more read of the
    request), the admission of the admin's `vnc.open` of it (`ORG_SCREEN_KINDS`) - both at the hub (`hub`) - and the
    device end of its tunnel (`store.serves`: the admin right and the organization's key holders), measured in the
    hub's process (no request of the hub)."""
    admin, device = studio.scene.admin, studio.scene.device
    found = {
        "GET /v1/device-requests/{id} (an organization's login)": hub.slowest(
            lambda: status(admin.browser.get(f"/v1/device-requests/{request_id}"), 200)
        )
    }
    screen = desk.request(admin, device, "vnc.open", body={"kind": "login", "id": request_id, "owner": studio.org})
    sent = {"envelope": screen, "org_id": studio.org, "slot": request_id}
    found["POST /v1/device-requests (vnc.open of an organization's login)"] = hub.once(
        lambda: status(admin.browser.post("/v1/device-requests", json=sent), 200)
    )

    def tunnel() -> None:
        with studio.hub.pool.connection() as connection, connection.transaction():
            row = vnc_routes.device_row(
                connection, UUID(device.id), UUID(screen["header"]["id"]), studio.hub.clock(), root_public()
            )
            assert row.user_id == UUID(admin.id)

    found["GET /v1/device/vnc/{request} (device end of an organization's screen)"] = job_slowest(tunnel)
    return found


HOLDERS = 300
"""Devices of the organization beside the scene's two, all assigned to its workgroup, online and holding its key: the
device volume of V43 (`docs/platform/hub-call-inventory.md`, `test_runner_version_timing.DEVICES`)."""
OTHER_WRAPS = 200_000
"""Credential-key wraps of other organizations and recipients (`hub.key_wrap`), which `ORG_KEY_HOLDER` must not read."""
_HOLDER_WRAPS = """
INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)
SELECT k.scope, k.scope_id, k.epoch, d.device_id, k.wrap, k.wrapped_by, k.sig, k.created_at
FROM hub.key_wrap k, hub.wg_device d
WHERE k.scope = 'cred' AND k.scope_id = %(org)s AND k.recipient_id = %(device)s AND d.unassigned_seq IS NULL
ON CONFLICT DO NOTHING
"""
_OTHER_WRAPS = """
INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)
SELECT 'cred', gen_random_uuid(), 1 + i %% 10, gen_random_uuid(), k.wrap, k.wrapped_by, k.sig, k.created_at
FROM hub.key_wrap k, generate_series(1, %(count)s) i
WHERE k.scope = 'cred' AND k.scope_id = %(org)s AND k.recipient_id = %(device)s AND k.epoch = 1
"""


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_device_choice_of_an_admins_login_answers_within_the_maximum(
    desk: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`GET /v1/me/devices?purpose=subscription_login&org=` of an admin admitted without consent and without own
    workgroup access (its rows are the organization's key holders, `eligibility.HOLDERS`) with `HOLDERS` more
    devices holding the key and `OTHER_WRAPS` wraps of other owners; beside it the same call of a member, whose rows
    stay its own `CK` (the path before the change), and the admitted admin's plain list."""
    studio = Studio(desk)
    scene = studio.scene
    admitted = studio.promote(scene.writer)
    _first_key(studio, admitted)
    values = {"device": scene.device.id, "org": studio.org, "now": studio.hub.clock()}
    with owner.transaction():
        owner.execute(_DEVICES, {**values, "count": HOLDERS})
        owner.execute(_PRESENCE, values)
        owner.execute(_HOLDER_WRAPS, values)
        owner.execute(_OTHER_WRAPS, {**values, "count": OTHER_WRAPS})
        hosts = "UPDATE hub.device SET features = %s, capacity = capacity || '{\"workvm_disk_base_mib\": 15360}'"
        owner.execute(hosts, (LOGIN_FEATURES,))
    owner.execute("ANALYZE hub.device, hub.org_member, hub.wg_device, hub.device_presence, hub.key_wrap")
    member = scene.reader
    studio.execute(
        "UPDATE hub.org_member SET consented = false WHERE org_id = %s AND principal_id = %s", studio.org, admitted.id
    )
    studio.execute("UPDATE hub.wg_access SET revoked_seq = 1 WHERE user_id = %s AND revoked_seq IS NULL", admitted.id)
    query = {"purpose": "subscription_login", "org": studio.org}
    listed = admitted.browser.get("/v1/me/devices", params=query).json()
    assert len(listed["devices"]) == HOLDERS + 2
    assert listed["preferred"] is not None
    slowest = AtHub(desk, monkeypatch).slowest  # each call at the hub
    figures = {
        "GET /v1/me/devices?purpose=subscription_login&org= (admitted admin, key holders)": slowest(
            lambda: status(admitted.browser.get("/v1/me/devices", params=query), 200)
        ),
        "GET /v1/me/devices?purpose=subscription_login&org= (member, own CK)": slowest(
            lambda: status(member.browser.get("/v1/me/devices", params=query), 200)
        ),
        "GET /v1/me/devices (admitted admin)": slowest(lambda: status(admitted.browser.get("/v1/me/devices"), 200)),
    }
    report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures


NOT_COUNTING = 100_000
"""Pending items towards the organization that count nothing in the bound of further subscriptions (records that are
no further subscriptions - program logins of other people, records deleted before the trigger existed)."""


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_start_of_a_further_subscription_reads_only_the_outstanding_ones(
    desk: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Second review of #2302, finding 7: with `NOT_COUNTING` pending items towards the organization that count
    nothing, the start of a job of one further subscription stays within the maximum, and its count
    (`orgowned._PENDING_FURTHER`) reads the partial index of the pending items of further subscriptions - one entry,
    the new item, not the history."""
    from agent_hub.subscriptions import orgowned  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    _first_key(studio)
    rid = uuid7()
    made = studio.desk.record(admin, KIND, record_id=rid, body=_body())
    status(admin.browser.put(f"/v1/subscriptions/{rid}", json={"record": made, "expected_version": 0}), 200)
    job, now = uuid7(), studio.hub.clock()
    with owner.transaction():
        owner.execute(
            "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, done, failed,"
            " created_at, updated_at) VALUES (%s, %s, %s, 'to_org', 'history', 200, 0, 0, %s, %s)",
            (job, studio.org, admin.id, now, now),
        )
        owner.execute(
            "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
            " updated_at) SELECT %s, gen_random_uuid(), %s, %s, 'pending', %s FROM generate_series(1, %s)",
            (job, admin.id, studio.org, now, NOT_COUNTING),
        )
    owner.execute("ANALYZE hub.subscription_transfer_item")
    body = {"id": uuid7(), "direction": "to_org", "filter": "domain=example.com", "subscriptions": [rid]}
    url = f"/v1/orgs/{studio.org}/subscription-transfers"
    figures = {
        "POST /v1/orgs/{org}/subscription-transfers (one further subscription, 100,000 pending items not counting)": (
            # at the hub (`AtHub`, ADR-1191 section 2), like every HTTP call of this file
            AtHub(desk, monkeypatch).once(lambda: status(admin.browser.post(url, json=body), 200))
        )
    }
    bound = (UUID(studio.org), KIND)
    with studio.hub.pool.connection() as connection:
        started = time.perf_counter()
        [(pending,)] = connection.execute(orgowned._PENDING_FURTHER, bound).fetchall()
        figures["statement orgowned._PENDING_FURTHER"] = time.perf_counter() - started
        plan = connection.execute("EXPLAIN (FORMAT JSON) " + orgowned._PENDING_FURTHER, bound).fetchone()
    assert pending == 1
    assert plan is not None
    assert "subscription_transfer_item_further_kind_pending" in str(plan[0])
    report(figures)
    assert all(seconds < BOUND for seconds in figures.values()), figures


def slowest_once(call: Any) -> float:
    """One call, measured on its own (a write that cannot be repeated with the same body), in the process: no test of
    this file uses it (each HTTP call here is measured at the hub, `AtHub`); `test_org_program_subscription_timing.py`
    imports it."""
    started = time.perf_counter()
    call()
    return time.perf_counter() - started
