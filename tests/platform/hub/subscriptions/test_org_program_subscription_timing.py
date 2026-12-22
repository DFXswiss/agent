"""U-HUB-subscriptions (timing, rule E-87, ADR-1191 sections 2 and 6), ADR-1882 as amended on 2026-12-21: the hub
calls and statements the organization's subscription of the second program adds to or changes answer within 100 ms for
each single call, at a volume like production's.

The volume: the organization holds 200 subscriptions of the first program (`test_org_owned_timing._seed`) and its
record of the second program; `RECORDS` records of other owners (`hub.credential`, half of them other organizations'
records of the same kind, so the probes `ORG_RECORD` and `records._PRIMARY` read the unique index among many rows of
the kind); `HOLDERS` more devices of the organization assigned to its workgroup, online and holding its key, and
`OTHER_WRAPS` key wraps of other owners (`hub.key_wrap`, the read of `ORG_KEY_HOLDER` in `eligible_owners_of` and
`org_key_holders`); `LIMITS` limits of other accesses (`hub.access_limit`). No production row was read: the figures of
devices and wraps are those of `test_org_owned_timing.py` (V43), the rest an estimate above production's.

Each route is measured through the hub's application from the request to the last byte of its answer (`slowest`,
every single call of `TRIES`); a write that cannot be repeated with the same body is measured once per call
(`slowest_once`). The statements the access decision and check H4b add run behind the decision of a session and the
registration of a `subagent.request`: they are measured on their own on the hub's pool, every single run, beside the
whole H4b decision (`review_child.decide`). Every statement over the budget fails the test by itself
(`tests/platform/hub/statement_budget.py`).

The one central executor is real (`_central_executor`, KONZEPT E-95): a platform device certified in the verified
platform log, joined to the organization through its log and assigned to its workgroup, holding the organization's key,
with a root-signed central certificate the operator stored (`POST /v1/platform/central`,
`tests/platform/hub/central/test_central.py::certificate`). Nothing replaces `central.executors` or
`central.is_executor`: every route reads them as on the executor (the login, the device routes and the device choice),
and both are measured on their own as well. The rotation of the organization's key (`POST /v1/orgs/{org}/credentials/
rotate`) is measured with the organization's record of the second program and its 200 subscriptions sealed again, over
the key holders of the volume (each rotation a single request). Every route is also taken from the hub's own figures
(`agent_hub.http.timing`, the measure of ADR-1191 section 2), with the longest statement of its requests; the bound
holds for both figures of every route. The release of the
record (`access.org_relayed`) is measured with the relay simulated as `test_review_child_org._relay` does and with its
parts on their own: the device's relay form (`relay.runs_relay`), the serving executors
(`central_relay.executors_to_tell`, on the executor's stored certificate) and whether they hold the organization's key
(`eligible_owners_of` at the volume)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import relay, review_child
from agent_hub.central import relay as central_relay
from agent_hub.central import store as central
from agent_hub.credentials import eligibility, records
from agent_hub.http import timing
from agent_hub.models import access
from tests.platform.hub.central.test_central import certificate, post
from tests.platform.hub.credentials.login_timing import BOUND, TRIES, report, slowest, status
from tests.platform.hub.credentials.test_device import LOGIN_BODY, PROGRAM_LOGIN, program_device
from tests.platform.hub.github.support import Studio
from tests.platform.hub.models.test_review_child import ASTRA, _accepted
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.scheduler.test_runner_version_timing import _DEVICES, _PRESENCE
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions.test_org_owned import _key_epoch, _online
from tests.platform.hub.subscriptions.test_org_owned_timing import (
    _HOLDER_WRAPS,
    _OTHER_WRAPS,
    HOLDERS,
    OTHER_WRAPS,
    _seed,
    slowest_once,
)
from tests.platform.hub.subscriptions.test_org_program_subscription import KIND

RECORDS = 100_000
"""Records of other owners (`hub.credential`): half other organizations' records of `KIND`, half users' records."""
LIMITS = 100_000
"""Limits of other accesses (`hub.access_limit`), most of them ended."""
_OTHER_RECORDS = """
INSERT INTO hub.credential
SELECT (jsonb_populate_record(c, jsonb_build_object('id', gen_random_uuid(), 'owner_id', gen_random_uuid(),
  'owner_kind', CASE WHEN i %% 2 = 0 THEN 'org' ELSE 'user' END,
  'kind', CASE WHEN i %% 2 = 0 THEN c.kind ELSE 'claude_subscription' END))).*
FROM hub.credential c, generate_series(1, %(count)s) i WHERE c.id = %(record)s
"""
_OTHER_LIMITS = """
INSERT INTO hub.access_limit (id, access_key, kind, at, until, ended_at, org_id, session_id, device_id, created_at)
SELECT gen_random_uuid(), gen_random_uuid()::text, 'blocked', %(now)s - i * interval '1 second', NULL,
  CASE WHEN i %% 10 = 0 THEN NULL ELSE %(now)s END, gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), %(now)s
FROM generate_series(1, %(count)s) i
"""
ROTATIONS = 3
"""Rotations of the organization's key, each a single request measured on its own (a rotation is no repeat)."""


def _central_executor(studio: Studio) -> Actor:
    """The real central executor of the module docstring: a certified platform device (`Fleet.platform_device`) that
    joined the organization through its log, assigned to the scene's workgroup (`World.join`), and whose root-signed
    central certificate the operator stored."""
    desk = studio.desk
    executor, _seq = desk.fleet.platform_device()
    desk.world.join(studio.scene.draft, executor, wgs={studio.scene.wg: "device"})
    stored = post(desk, certificate(desk, executor))
    assert stored.json() == {"stored": True}, stored.text
    return executor


def _record(studio: Studio, author: Any, version: int, record_id: str | None = None, epoch: int = 1) -> dict[str, Any]:
    return studio.desk.record(
        studio.org_actor,
        KIND,
        version=version,
        epoch=epoch,
        author=author,
        key=studio.org_key(epoch),
        body=PROGRAM_LOGIN,
        record_id=record_id,
    )


def _login(studio: Studio, sender: Any, executor: Actor) -> str:
    """An admin's `program.login` of the organization's subscription to the executor."""
    envelope = studio.desk.request(sender, executor, "program.login", body={**LOGIN_BODY, "owner": studio.org})
    sent = sender.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    return str(envelope["header"]["id"])


def _store(studio: Studio, executor: Actor, record: dict[str, Any], expected: int, request_id: str) -> Any:
    body = {"record": record, "expected_version": expected, "request_id": request_id}
    return studio.desk.client(executor).put(f"/v1/device/credentials/{studio.org}/{KIND}", json=body)


def _volume(studio: Studio, owner: Any, record_id: str) -> None:
    """The volume of the module docstring, loaded by the owner connection outside the hub's timing."""
    scene = studio.scene
    values = {"device": scene.device.id, "org": studio.org, "now": studio.hub.clock(), "record": record_id}
    with owner.transaction():
        owner.execute(_OTHER_RECORDS, {**values, "count": RECORDS})
        owner.execute(_OTHER_LIMITS, {**values, "count": LIMITS})
        owner.execute(_DEVICES, {**values, "count": HOLDERS})
        owner.execute(_PRESENCE, values)
        owner.execute(_HOLDER_WRAPS, values)
        owner.execute(_OTHER_WRAPS, {**values, "count": OTHER_WRAPS})
        owner.execute("UPDATE hub.device SET features = array_append(features, 'login.program')")
    owner.execute(
        "ANALYZE hub.credential, hub.access_limit, hub.device, hub.org_member, hub.wg_device, hub.device_presence,"
        " hub.key_wrap"
    )


def _slowest_run(call: Callable[[], object]) -> float:
    """The slowest of `TRIES` runs of a hub function on its own (each run measured, no percentile)."""
    found = 0.0
    for _ in range(TRIES):
        started = time.perf_counter()
        call()
        found = max(found, time.perf_counter() - started)
    return found


def _statements(studio: Studio, executor: Actor, monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """The reads of the central executors behind the routes of the organization's record (`central.executors`:
    `central.store.EXECUTORS` and the verified platform log; `central.is_executor`), the statements the access decision
    of a session pinned to the second program adds (`access.org_record` over `ORG_RECORD`, the release
    `access.org_relayed` and its parts, module docstring) and the whole decision of check H4b for a reviewer of the
    preferred model (`review_child.decide` with the task's organization: the organization's record first, then the
    owner's own)."""
    _accepted(monkeypatch, accepted=True)
    org, device, owner = UUID(studio.org), UUID(executor.id), UUID(studio.scene.writer.id)
    features = studio.hub.config.features
    root = studio.hub.config.platform_root_key
    found: dict[str, float] = {}
    with studio.hub.pool.connection() as connection:
        assert central.executors(connection, root) == [device]
        assert central.is_executor(connection, device, root)
        assert not central.is_executor(connection, UUID(studio.scene.device.id), root)
        found["central.executors (EXECUTORS and the verified platform log)"] = _slowest_run(
            lambda: central.executors(connection, root)
        )
        found["central.is_executor of the executor"] = _slowest_run(
            lambda: central.is_executor(connection, device, root)
        )
        assert access.org_record(connection, org, KIND) is not None
        assert org in eligibility.eligible_owners_of(connection, [device], [org])
        found["GET /v1/orgs/{org}/subscriptions: records.org_program_records"] = _slowest_run(
            lambda: records.org_program_records(connection, org)
        )
        found["access decision: ORG_RECORD (access.org_record)"] = _slowest_run(
            lambda: access.org_record(connection, org, KIND)
        )
        found["access decision: relay.runs_relay of the session's device"] = _slowest_run(
            lambda: relay.runs_relay(connection, device)
        )
        online = access.relay_online(studio.hub.clock())
        found["access decision: central_relay.executors_to_tell"] = _slowest_run(
            lambda: central_relay.executors_to_tell(connection, root, online)
        )
        found["access decision: eligible_owners_of the executor and the organization"] = _slowest_run(
            lambda: eligibility.eligible_owners_of(connection, [device], [org])
        )
        facts = access.Facts(
            session=UUID(int=2),
            org=org,
            owner=owner,
            device=device,
            depth=0,
            preference="subscription",
            model=None,
            required=False,
            settings=access.Settings(own_to_dfx=False, operator_to_platform=True, consent=False),
            platform_device=True,
            platform=None,
            now=studio.hub.clock(),
            root_key=root,
        )
        monkeypatch.setattr(relay, "runs_relay", lambda _connection, _device: True)
        monkeypatch.setattr(central_relay, "executors_to_tell", lambda _connection, _root, _online: [device])
        assert access.org_relayed(connection, facts)
        found["access decision: access.org_relayed (the release, E-95)"] = _slowest_run(
            lambda: access.org_relayed(connection, facts)
        )

        def decide() -> object:
            return review_child.decide(
                connection,
                task_id=UUID(int=1),
                owner=owner,
                held=None,
                profile=review_child.PROFILE,
                model=ASTRA,
                features=features,
                org=org,
            )

        assert decide() is not None
        found["check H4b: review_child.decide (the organization's record)"] = _slowest_run(decide)
    return found


def _rotations(
    studio: Studio, recipients: list[Actor], record_id: str, version: int, subscriptions: list[str]
) -> float:
    """The slowest of `ROTATIONS` rotations of the organization's key by its admin (`POST /v1/orgs/{org}/credentials/
    rotate`), each sealing the organization's record of the second program (stored at `version`) and its subscriptions
    (`_seed`, stored at version 1) again under the next epoch, with a wrap for every reader; the records are sealed
    outside the measure, each rotation is one request measured on its own."""
    admin = studio.scene.admin
    worst = 0.0
    for step in range(1, 1 + ROTATIONS):
        epoch = 1 + step
        sealed = [_record(studio, admin, version + step, record_id, epoch)]
        sealed += [
            studio.desk.record(
                studio.org_actor,
                first_program.KIND,
                record_id=rid,
                version=1 + step,
                epoch=epoch,
                author=admin,
                key=studio.org_key(epoch),
                body=first_program._body(),
            )
            for rid in subscriptions
        ]

        def rotate(e: int = epoch, r: list[dict[str, Any]] = sealed) -> None:
            answer = _key_epoch(studio, e, recipients, r)
            status(answer, 200)
            assert answer.json() == {"epoch": e, "records": len(r)}, answer.text

        worst = max(worst, slowest_once(rotate))
    return worst


def _at_hub(at_hub: timing.Timings) -> dict[str, float]:
    """The slowest single request of every route the test called, as the hub measured it (`agent_hub.http.timing`,
    ADR-1191: the measure of the rule), and the longest single statement of those requests."""
    snapshot = at_hub.snapshot()
    found = {f"at the hub: {route.method} {route.route}": route.largest for route in snapshot.routes}
    longest = max(snapshot.statements, key=lambda kept: kept.largest)
    found[f"at the hub: the longest statement ({longest.owner})"] = longest.largest
    return found


@pytest.mark.timing
@pytest.mark.timeout(900)
def test_the_calls_of_the_organizations_subscription_of_the_second_program_answer_within_100_ms(
    desk: Any, owner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    studio = Studio(desk)
    scene = studio.scene
    admin, member = scene.admin, scene.reader
    device = _central_executor(studio)
    admitted = studio.promote(scene.writer)
    recipients = [scene.device, scene.other_device, device, admin, admitted]
    keyed = _key_epoch(studio, 1, recipients)
    assert keyed.status_code == 200, keyed.text
    _job, subscriptions = _seed(studio)
    program_device(desk, device)
    _online(studio, device)
    first = _record(studio, device, 1)
    record_id = first["header"]["id"]
    status(_store(studio, device, first, 0, _login(studio, admin, device)), 200)
    _volume(studio, owner, record_id)
    studio.execute(
        "UPDATE hub.org_member SET consented = false WHERE org_id = %s AND principal_id = %s", studio.org, admitted.id
    )
    studio.execute("UPDATE hub.wg_access SET revoked_seq = 1 WHERE user_id = %s AND revoked_seq IS NULL", admitted.id)
    base = f"/v1/orgs/{studio.org}"
    client = desk.client(device)
    credential = f"/v1/device/credentials/{studio.org}/{KIND}"
    query = {"purpose": "program_login", "org": studio.org}
    listed = admitted.browser.get("/v1/me/devices", params=query).json()
    # the central executor alone among the HOLDERS + 2 key holders (KONZEPT E-95)
    assert [row["device_id"] for row in listed["devices"]] == [device.id]
    # the hub's own figures of every request and statement from here on (`agent_hub.http.timing`, ADR-1191)
    at_hub = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", at_hub)
    figures = {
        "GET /v1/orgs/{org}/subscriptions (program_records)": slowest(
            lambda: status(admin.browser.get(f"{base}/subscriptions"), 200)
        ),
        "GET /v1/orgs/{org}/models (admin)": slowest(lambda: status(admin.browser.get(f"{base}/models"), 200)),
        "GET /v1/orgs/{org}/models (member)": slowest(lambda: status(member.browser.get(f"{base}/models"), 200)),
        "GET /v1/device/credentials/{org}/openai_subscription": slowest(lambda: status(client.get(credential), 200)),
        "GET /v1/me/devices?purpose=program_login&org= (admitted admin, the executor among the key holders)": slowest(
            lambda: status(admitted.browser.get("/v1/me/devices", params=query), 200)
        ),
    }
    # each write the next version of the organization's record, answering an admin's new login request
    worst = 0.0
    for version in range(2, 2 + TRIES):
        request_id = _login(studio, admin, device)
        record = _record(studio, device, version, record_id)
        worst = max(
            worst,
            slowest_once(lambda r=record, v=version, q=request_id: status(_store(studio, device, r, v - 1, q), 200)),
        )
    figures["PUT /v1/device/credentials/{org}/openai_subscription (a login's answer)"] = worst
    figures.update(_statements(studio, device, monkeypatch))
    figures["POST /v1/orgs/{org}/credentials/rotate (the program's record and 200 subscriptions)"] = _rotations(
        studio, recipients, record_id, 1 + TRIES, subscriptions
    )
    figures.update(_at_hub(at_hub))
    report(figures)
    assert "at the hub: POST /v1/orgs/{org}/credentials/rotate" in figures, figures
    assert all(seconds < BOUND for seconds in figures.values()), figures
