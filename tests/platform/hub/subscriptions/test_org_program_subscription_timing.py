"""U-HUB-subscriptions (timing, rule E-87, ADR-1191 sections 2 and 6), ADR-1882 as amended on 2026-12-21 and
2026-12-23: the hub calls and statements the organization's subscription of the second program adds to or changes
answer within the maximum for each single call, at a volume like production's - also the move of a person's own login of
it to the organization and back (`POST /v1/orgs/{org}/subscription-transfers` and its item).

The volume: the organization holds 200 subscriptions of the first program (`test_org_owned_timing._seed`) and its
record of the second program; `RECORDS` records of other owners (`hub.credential`, half of them other organizations'
records of the same kind, so the probes `ORG_RECORD` and `records._PRIMARY` read the unique index among many rows of
the kind); `HOLDERS` more devices of the organization assigned to its workgroup, online and holding its key, and
`OTHER_WRAPS` key wraps of other owners (`hub.key_wrap`, the read of `ORG_KEY_HOLDER` in `eligible_owners_of` and
`eligibility.HOLDERS`); `LIMITS` limits of other accesses (`hub.access_limit`). No production row was read: the figures
of devices and wraps are those of `test_org_owned_timing.py` (V43), the rest an estimate above production's.

Each route is measured through the hub's application from the request to the last byte of its answer (`slowest`,
every single call of `TRIES`); a write that cannot be repeated with the same body is measured once per call
(`slowest_once`). The statements the access decision and check H4b add run behind the decision of a session and the
registration of a `subagent.request`: they are measured on their own on the hub's pool, every single run, beside the
whole H4b decision (`review_child.decide`). Every statement over the budget fails the test by itself
(`tests/platform/hub/statement_budget.py`).

One central executor is real (`_central_executor`): a platform device certified in the verified platform log, joined
to the organization through its log and assigned to its workgroup, holding the organization's key, with a root-signed
central certificate the operator stored (`POST /v1/platform/central`,
`tests/platform/hub/central/test_central.py::certificate`); since the amendment of 2026-12-23 it is one key holder
among the others, and nothing of the record's routes asks for it. The rotation of the organization's key (`POST
/v1/orgs/{org}/credentials/rotations/{id}/records` and `.../finish`) is measured with the organization's record of the
second program and its 200 subscriptions sealed again, over the key holders of the volume (each part and each end a
single request), and in one request (`.../credentials/rotate`) with the most records that takes. Every route is also
taken from the hub's own figures (`agent_hub.http.timing`, the measure of ADR-1191 section 2), with the longest
statement of its requests; the bound holds for both figures of every route. The release of the record by the one rule
of the organization's subscriptions (`access._served`, `access.released_owners`: `eligible_owners` at the volume)
is measured on its own, without any relay."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest

from agent_hub.agents import combinations, review_child
from agent_hub.crypto.ids import uuid7
from agent_hub.features import ORG_PROGRAM_SUBSCRIPTIONS
from agent_hub.http import timing
from agent_hub.models import access
from agent_hub.subscriptions import orgowned
from tests.platform.hub.central.test_central import certificate, post
from tests.platform.hub.credentials.login_timing import BOUND, TRIES, report, slowest, status
from tests.platform.hub.credentials.test_device import LOGIN_BODY, PROGRAM_LOGIN, program_device
from tests.platform.hub.github.support import Studio
from tests.platform.hub.models.support import stored_models
from tests.platform.hub.models.test_review_child import ASTRA, _accepted
from tests.platform.hub.orgs.support import Actor
from tests.platform.hub.scheduler.test_runner_version_timing import _DEVICES, _PRESENCE
from tests.platform.hub.seeding import storing
from tests.platform.hub.subscriptions import test_org_owned as first_program
from tests.platform.hub.subscriptions.outcome_support import all_measured
from tests.platform.hub.subscriptions.test_org_owned import _key_epoch, _online
from tests.platform.hub.subscriptions.test_org_owned_timing import (
    _HOLDER_WRAPS,
    _OTHER_WRAPS,
    HOLDERS,
    OTHER_WRAPS,
    _seed,
    slowest_once,
)
from tests.platform.hub.subscriptions.test_org_program_manage import _without
from tests.platform.hub.subscriptions.test_org_program_subscription import KIND
from tests.platform.hub.subscriptions.test_org_rotation_parts import slowest_in_parts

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
HISTORY = 100_000
"""Finished transfer items of the moved login itself (`_transfer`): the reservation's lookup reads none of them."""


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


def _login(studio: Studio, sender: Any, runner: Actor) -> str:
    """An admin's `program.login` of the organization's subscription to a runner device."""
    envelope = studio.desk.request(sender, runner, "program.login", body={**LOGIN_BODY, "owner": studio.org})
    sent = sender.browser.post("/v1/device-requests", json={"envelope": envelope, "org_id": studio.org})
    assert sent.status_code == 200, sent.text
    return str(envelope["header"]["id"])


def _store(studio: Studio, device: Actor, record: dict[str, Any], expected: int, request_id: str) -> Any:
    body = {"record": record, "expected_version": expected, "request_id": request_id}
    return studio.desk.client(device).put(f"/v1/device/credentials/{studio.org}/{KIND}", json=body)


def _volume(studio: Studio, owner: Any, record_id: str) -> None:
    """The volume of the module docstring, loaded by the owner connection outside the hub's timing."""
    scene = studio.scene
    values = {"device": scene.device.id, "org": studio.org, "now": studio.hub.clock(), "record": record_id}
    with owner.transaction():
        owner.execute(_OTHER_RECORDS, {**values, "count": RECORDS})
        all_measured(owner.execute)  # listed only with an outcome (ADR-1892 section 6d)
        owner.execute(_OTHER_LIMITS, {**values, "count": LIMITS})
        owner.execute(_DEVICES, {**values, "count": HOLDERS})
        owner.execute(_PRESENCE, values)
        owner.execute(_HOLDER_WRAPS, values)
        owner.execute(_OTHER_WRAPS, {**values, "count": OTHER_WRAPS})
        owner.execute(
            "UPDATE hub.device SET features = array_append(features, 'login.program'),"
            " capacity = capacity || '{\"workvm_disk_base_mib\": 15360}'"
        )
    owner.execute(
        "ANALYZE hub.credential, hub.access_limit, hub.device, hub.org_member, hub.wg_device, hub.device_presence,"
        " hub.key_wrap, hub.subscription_failure, hub.subscription_use"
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
    """The statements the access decision of a session pinned to the second program adds (`access.org_record` over
    `ORG_RECORD`, the release by the one rule `access.released_owners`, module docstring) and the whole decision of
    check H4b for a reviewer of the preferred model (`review_child.decide` with the task's organization: the owner's own
    record first, then the organization's)."""
    _accepted(monkeypatch, accepted=True)
    org, device, owner = UUID(studio.org), UUID(executor.id), UUID(studio.scene.writer.id)
    features = studio.hub.config.features
    root = studio.hub.config.platform_root_key
    found: dict[str, float] = {}
    with studio.hub.pool.connection() as connection:
        assert access.org_record(connection, org, KIND) is not None
        found["GET /v1/orgs/{org}/subscriptions: orgowned.org_records"] = _slowest_run(
            lambda: orgowned.org_records(connection, org)
        )
        found["access decision: ORG_RECORD (access.org_record)"] = _slowest_run(
            lambda: access.org_record(connection, org, KIND)
        )
        holder = UUID(studio.scene.device.id)
        assert access.released_owners(connection, holder, [org]) == {org}
        found["access decision: released_owners of a key holder and the organization"] = _slowest_run(
            lambda: access.released_owners(connection, holder, [org])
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
            pinned=combinations.find(combinations.CODEX, combinations.OPENAI, combinations.SUBSCRIPTION),
        )
        assert access._served(connection, facts, org)
        found["access decision: access._served (the organization's record and its release)"] = _slowest_run(
            lambda: access._served(connection, facts, org)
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


def _sealed_again(
    studio: Studio, record_id: str, version: int, subscriptions: list[str], step: int
) -> list[dict[str, Any]]:
    """The organization's record of the second program (stored at `version`) and its `subscriptions` (stored at version
    1) as the `step`-th rotation of its key seals them."""
    admin, epoch = studio.scene.admin, 1 + step
    return [_record(studio, admin, version + step, record_id, epoch)] + [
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


def _rotations(
    studio: Studio, recipients: list[Actor], record_id: str, version: int, subscriptions: list[str]
) -> dict[str, float]:
    """The slowest requests of `ROTATIONS` rotations of the organization's key by its admin, each sealing the
    organization's record of the second program (stored at `version`) and its subscriptions (`_seed`, stored at
    version 1) again under the next epoch, with a wrap for every reader; the records are sealed outside the measure,
    and come in parts (`slowest_in_parts`): each part and each end is measured on its own."""
    worst = (0.0, 0.0)
    for step in range(1, 1 + ROTATIONS):
        sealed = _sealed_again(studio, record_id, version, subscriptions, step)
        part, end = slowest_in_parts(studio, 1 + step, sealed, recipients, slowest_once)
        worst = max(worst[0], part), max(worst[1], end)
    base = "POST /v1/orgs/{org}/credentials/rotations/{id}"
    return {
        f"{base}/{name} (the program's record and 200 subscriptions)": seconds
        for name, seconds in zip(("records", "finish"), worst, strict=True)
    }


def _rotations_at_once(
    studio: Studio, owner: Any, recipients: list[Actor], record_id: str, subscriptions: list[str]
) -> dict[str, float]:
    """The slowest of `ROTATIONS` rotations after those of `_rotations`, each one request with the most records it takes
    (`MAX_ROTATED`); the subscriptions beyond them are removed outside the measure."""
    left = subscriptions[: orgowned.MAX_ROTATED - 1]
    owner.execute("DELETE FROM hub.credential WHERE id = ANY(%s::uuid[])", (subscriptions[len(left) :],))
    worst = 0.0
    for step in range(1 + ROTATIONS, 1 + 2 * ROTATIONS):
        sealed = _sealed_again(studio, record_id, 1 + TRIES, left, step)
        assert len(sealed) == orgowned.MAX_ROTATED
        worst = max(worst, slowest_once(lambda e=1 + step, r=sealed: status(_key_epoch(studio, e, recipients, r), 200)))
    return {f"POST /v1/orgs/{{org}}/credentials/rotate ({orgowned.MAX_ROTATED} records)": worst}


HOLD = 0.02
"""How long another transaction keeps holding the person's lock once a request is seen waiting on it
(`_while_held`)."""


def _while_held(studio: Studio, person: str, call: Callable[[], Any]) -> tuple[float, float]:
    """`call` (one request) while another transaction holds the person's row (`records.lock_owner`, the first lock
    of every transfer write, `orgowned._lock_owners`): that transaction waits until a backend waits behind the row
    (`pg_locks` of the kind `tuple` on `hub.principal`, `pg_stat_activity` `Lock`), holds it `HOLD` longer and
    commits. The request's whole time from its start, the lock wait included, and the time the row was held after the
    request began to wait - both in seconds."""
    import threading  # noqa: PLC0415

    locked, seen, held = threading.Event(), threading.Event(), []

    def holder() -> None:
        with storing(studio.hub.pool) as connection:
            connection.execute("SELECT 1 FROM hub.principal WHERE id = %s FOR UPDATE", (person,))
            mine = connection.info.backend_pid
            locked.set()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not seen.is_set():
                with studio.hub.pool.connection() as watch:
                    row = watch.execute(
                        "SELECT count(*) FROM pg_locks l JOIN pg_class c ON c.oid = l.relation"
                        " JOIN pg_stat_activity a ON a.pid = l.pid WHERE l.locktype = 'tuple'"
                        " AND c.relname = 'principal' AND l.pid <> %s AND a.wait_event_type = 'Lock'",
                        (mine,),
                    ).fetchone()
                if row is not None and int(row[0]) > 0:
                    seen.set()
                else:
                    time.sleep(0.002)
            began = time.perf_counter()
            time.sleep(HOLD)
            held.append(time.perf_counter() - began)

    thread = threading.Thread(target=holder)
    thread.start()
    assert locked.wait(10)
    total = slowest_once(call)
    thread.join(10)
    assert seen.is_set(), "the request never waited on the person's lock"
    return total, held[0]


def _transfer(studio: Studio, owner: Any, record_id: str, epoch: int) -> dict[str, float]:
    """The move of the admin's own login of the second program (`agent-platform subscriptions transfer --program`) at
    the volume: first refused while the organization holds its record and the switch `org_program_subscriptions` is off
    (`409 conflict` `exists`, the probe `orgowned._PRIMARY_HELD`), then - the organization's record removed by the owner
    connection, outside the measure - the job, its item, the job back and its item, each a single request (a move is no
    repeat)."""
    admin = studio.scene.admin
    own = studio.desk.record(admin, KIND, body=PROGRAM_LOGIN)
    status(admin.browser.put(f"/v1/me/credentials/{KIND}", json={"record": own, "expected_version": 0}), 200)
    moved_id = str(own["header"]["id"])
    base = f"/v1/orgs/{studio.org}/subscription-transfers"
    found: dict[str, float] = {}

    def job(direction: str, filter_text: str, code: int, label: str = "") -> str:
        made = str(uuid7())
        body = {"id": made, "direction": direction, "filter": filter_text, "subscriptions": [moved_id]}
        found[f"POST /v1/orgs/{{org}}/subscription-transfers ({direction}, {code}{label})"] = slowest_once(
            lambda: status(admin.browser.post(base, json=body), code)
        )
        return made

    with _without(studio.desk, ORG_PROGRAM_SUBSCRIPTIONS):
        job("to_org", "program", 409, " exists")
    with owner.transaction():
        owner.execute("DELETE FROM hub.credential WHERE id = %s", (record_id,))
        # the logins of the scene ended, as each device reports it after its answer: a login moves only once its former
        # owner has no open one (`orgowned.LOGIN_OPEN`)
        owner.execute(
            "UPDATE hub.device_request SET state = 'answered' WHERE kind = 'program.login'"
            " AND state IN ('pending', 'delivered')"
        )
        # a long finished history of the same login (`HISTORY` jobs, each with its one done or failed item), which
        # the reservation's lookup never reads (`orgowned._PENDING_PROGRAM`, its partial index)
        owner.execute(
            "INSERT INTO hub.subscription_transfer (id, org_id, started_by, direction, filter, items, done, failed,"
            " created_at, updated_at) SELECT gen_random_uuid(), %s, %s, 'to_org', 'history', 1, g %% 2, 1 - g %% 2,"
            " '2026-01-01'::timestamptz, '2026-01-01'::timestamptz FROM generate_series(1, %s) g",
            (studio.org, admin.id, HISTORY),
        )
        owner.execute(
            "INSERT INTO hub.subscription_transfer_item (transfer_id, credential_id, from_owner, to_owner, state,"
            " updated_at) SELECT id, %s, %s, %s, CASE WHEN done = 1 THEN 'done' ELSE 'failed' END, updated_at"
            " FROM hub.subscription_transfer WHERE filter = 'history'",
            (moved_id, admin.id, studio.org),
        )
        owner.execute("ANALYZE hub.subscription_transfer_item")
    left = job("to_org", "program", 200)
    # a second job of the same login while the first one's item is pending: `duplicate` (`orgowned._reserve_program`)
    job("to_org", "program", 409, " duplicate")
    # the first job's item an hour old (aged by the owner connection, outside the measure): the next start releases it
    # (`released`, `orgowned.RESERVATION_S`) and reserves the login for itself
    with owner.transaction():
        owner.execute(
            "UPDATE hub.subscription_transfer_item SET updated_at = updated_at - interval '1 hour'"
            " WHERE transfer_id = %s",
            (left,),
        )
    forth = job("to_org", "program", 200, " releasing an hour-old reservation")
    # contended: a start of the login while another transaction holds the person's lock (`_while_held`), the whole
    # request from its start, the lock wait included; the hub's own figure of the route takes the same request
    again = {"id": str(uuid7()), "direction": "to_org", "filter": "program", "subscriptions": [moved_id]}
    total, held = _while_held(studio, admin.id, lambda: status(admin.browser.post(base, json=again), 409))
    found["POST /v1/orgs/{org}/subscription-transfers (to_org, 409 duplicate, contended)"] = total
    found["held: the person's lock after that start began to wait"] = held
    sealed = studio.desk.record(
        studio.org_actor, KIND, record_id=moved_id, version=2, epoch=epoch, author=admin, key=studio.org_key(epoch),
        body=PROGRAM_LOGIN,
    )  # fmt: skip
    item = {"record": sealed, "expected_version": 1}
    found["PUT .../items/{id} (the program's login to the organization)"] = slowest_once(
        lambda: status(admin.browser.put(f"{base}/{forth}/items/{moved_id}", json=item), 200)
    )
    back = job("to_user", f"back={forth}", 200)
    home = studio.desk.record(admin, KIND, record_id=moved_id, version=3, body=PROGRAM_LOGIN)
    # the item with the most to do: the record is the primary one again (`store.carry_back`)
    returned = {"record": home, "expected_version": 2, "use": {"pool": False, "orgs": []}}
    url = f"{base}/{back}/items/{moved_id}"
    # contended: the item back while another transaction holds the person's lock, the lock wait included
    total, held = _while_held(studio, admin.id, lambda: status(admin.browser.put(url, json=returned), 200))
    found["PUT .../items/{id} (the program's login back to the person, contended)"] = total
    found["held: the person's lock after that item began to wait"] = held
    return found


def _pinned_session(studio: Studio, record_id: str) -> str:
    """A main session of a task of the scene's workgroup pinned to the second program's subscription, placed on the
    scene's device (it holds the organization's key and announces the program): its order is the organization's record
    (`shared` with its ID), so its decision names the record and `GET /v1/sessions/{id}` asks `shared.usable_by`."""
    from agent_hub.device.features import MODEL_ACCESS_ORDER  # noqa: PLC0415
    from tests.platform.hub.models.test_pinned import CODEX_LOGIN  # noqa: PLC0415
    from tests.platform.hub.tasks.support import Desk as TaskDesk  # noqa: PLC0415

    scene = studio.scene
    studio.execute(
        "UPDATE hub.device SET features = %s WHERE id = %s",
        [MODEL_ACCESS_ORDER, "agent.codex-app-server", "login.program"],  # it takes the later logins as well
        scene.device.id,
    )
    tasks = TaskDesk(scene)
    tasks.online(scene.device)  # a presence with the capacity the placement reads
    pinned = scene.admin.browser.put(f"/v1/workgroups/{scene.wg}/agent-default", json=CODEX_LOGIN)
    assert pinned.status_code == 200, pinned.text
    _task, session = tasks.started(scene.admin)
    assert studio.rows("SELECT source, key FROM hub.session_access WHERE session_id = %s", session) == [
        ("shared", record_id)
    ]
    return session


def _member_routes(studio: Studio, member: Actor, session: str) -> dict[str, float]:
    """The routes of a member of the organization that ask `shared.usable_by`, which names the organization's record
    since the amendment of 2026-12-23 (one more row of the one statement `shared.RELEASED`): every single request
    measured (`slowest`)."""
    from datetime import timedelta  # noqa: PLC0415

    from agent_hub.crypto.encoding import format_time  # noqa: PLC0415

    week = {"period": "week"}
    day = {"since": format_time(studio.hub.clock() - timedelta(hours=24))}
    return {
        "GET /v1/me/subscriptions/usage?period=week (member)": slowest(
            lambda: status(member.browser.get("/v1/me/subscriptions/usage", params=week), 200)
        ),
        "GET /v1/me/subscriptions/usage/hours?since=-24h (member)": slowest(
            lambda: status(member.browser.get("/v1/me/subscriptions/usage/hours", params=day), 200)
        ),
        "GET /v1/sessions/{id} (member, the session on the organization's record)": slowest(
            lambda: status(member.browser.get(f"/v1/sessions/{session}"), 200)
        ),
    }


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
def test_the_calls_of_the_organizations_subscription_of_the_second_program_answer_within_the_maximum(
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
    runner = scene.device  # a login runs in a work VM of a runner device, never at the executor (ADR-538 section 2a)
    program_device(desk, runner)
    _online(studio, device)
    first = _record(studio, runner, 1)
    record_id = first["header"]["id"]
    status(_store(studio, runner, first, 0, _login(studio, admin, runner)), 200)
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
    # every key holder: the HOLDERS, the scene's two devices and the executor (the rule of the first program's logins)
    assert {row["device_id"] for row in listed["devices"]} >= {device.id, scene.device.id, scene.other_device.id}
    assert len(listed["devices"]) == HOLDERS + 3
    shared = member.browser.get("/v1/me/subscriptions").json()["shared"]
    assert record_id in {item["id"] for item in shared}
    session = _pinned_session(studio, record_id)
    shown = member.browser.get(f"/v1/sessions/{session}").json()["subscriptions"]["decision"]["chosen"]
    assert shown["subscription_id"] == record_id  # `usable_by` names the record to the member
    # the hub's own figures of every request and statement from here on (`agent_hub.http.timing`, ADR-1191)
    for reader in (admin, member):  # the rows the job `models.lists` keeps, which the requests read (ADR-5092)
        status(stored_models(studio.hub, reader, studio.org), 200)
    at_hub = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", at_hub)
    figures = {
        "GET /v1/orgs/{org}/subscriptions (program_records)": slowest(
            lambda: status(admin.browser.get(f"{base}/subscriptions"), 200)
        ),
        "GET /v1/orgs/{org}/models (admin)": slowest(lambda: status(admin.browser.get(f"{base}/models"), 200)),
        "GET /v1/orgs/{org}/models (member)": slowest(lambda: status(member.browser.get(f"{base}/models"), 200)),
        "GET /v1/device/credentials/{org}/openai_subscription": slowest(lambda: status(client.get(credential), 200)),
        # `shared.usable_by` names the organization's record beside its 200 subscriptions (amendment of 2026-12-23)
        "GET /v1/me/subscriptions (member, the organization's record in shared)": slowest(
            lambda: status(member.browser.get("/v1/me/subscriptions"), 200)
        ),
        "GET /v1/me/subscriptions/summary (member)": slowest(
            lambda: status(member.browser.get("/v1/me/subscriptions/summary"), 200)
        ),
        **_member_routes(studio, member, session),
        "GET /v1/me/devices?purpose=program_login&org= (admitted admin, every key holder)": slowest(
            lambda: status(admitted.browser.get("/v1/me/devices", params=query), 200)
        ),
    }
    # each write the next version of the organization's record, answering an admin's new login request
    worst = 0.0
    for version in range(2, 2 + TRIES):
        request_id = _login(studio, admin, runner)
        record = _record(studio, runner, version, record_id)
        worst = max(
            worst,
            slowest_once(lambda r=record, v=version, q=request_id: status(_store(studio, runner, r, v - 1, q), 200)),
        )
    figures["PUT /v1/device/credentials/{org}/openai_subscription (a login's answer)"] = worst
    figures.update(_statements(studio, device, monkeypatch))
    figures.update(_rotations(studio, recipients, record_id, 1 + TRIES, subscriptions))
    figures.update(_rotations_at_once(studio, owner, recipients, record_id, subscriptions))
    figures.update(_transfer(studio, owner, record_id, 1 + 2 * ROTATIONS))
    figures.update(_at_hub(at_hub))
    report(figures)
    assert "at the hub: POST /v1/orgs/{org}/credentials/rotations/{id}/finish" in figures, figures
    assert "at the hub: POST /v1/orgs/{org}/credentials/rotate" in figures, figures
    assert all(seconds < BOUND for seconds in figures.values()), figures


@pytest.mark.timing
@pytest.mark.timeout(300)
def test_a_write_that_waited_for_an_owners_lock_ends_within_the_maximum_after_it(desk: Any) -> None:
    """ADR-1191 for the contended writes of a transfer (`orgowned._lock_owners`): each write below waits on an owner's
    row while another one's transaction holds it (`test_org_program_subscription._concurrent` shows the wait in
    `pg_locks` before the first one commits), and ends within the maximum after that commit - a second start of the
    login, an item after a renewal of the login, a rotation of the organization's key after an item, and an item back
    after an item forth of another record of the same person."""
    from tests.platform.hub.subscriptions import test_org_program_subscription as moves  # noqa: PLC0415

    studio = Studio(desk)
    admin = studio.scene.admin
    first_program._first_key(studio)
    record_id = moves._own(studio, admin)
    figures: dict[str, float] = {}

    def contended(label: str, first: Any, second: Any) -> Any:
        measured: list[float] = []
        result = moves._concurrent(studio, first, second, waits_on=moves.OWNER_RELATIONS, measured=measured)
        figures[f"contended: {label}, after the first one committed"] = measured[0]
        return result

    job = UUID(uuid7())
    contended(
        "a second start of the login",
        moves._start(studio, admin, job, record_id),
        moves._start(studio, admin, UUID(uuid7()), record_id),
    )
    _online(studio, studio.scene.device)
    renewed = studio.desk.record(admin, KIND, author=studio.scene.device, version=2, record_id=record_id)
    item = moves._put_item(studio, admin, str(job), moves._record(studio, admin, version=2, record_id=record_id), 1)
    contended("an item after a renewal of the login", moves._renewal(studio, renewed, 1), item)
    sealed = moves._record(studio, admin, version=3, record_id=record_id)
    assert moves._item(studio, admin, str(job), sealed, 2).json() == {"state": "done", "version": 3}
    back = moves._job(studio, admin, "to_user", record_id, f"back={job}")
    returned = studio.desk.record(admin, KIND, record_id=record_id, version=4, body=PROGRAM_LOGIN)
    contended(
        "a rotation of the organization's key after an item",
        moves._put_item(studio, admin, back, returned, 3),
        moves._rotation(studio, 2, []),
    )
    forth, other = moves._further(studio, admin), moves._further(studio, admin)
    first = moves._job(studio, admin, "to_org", other, "domain=example.com")

    def org_sealed(rid: str, version: int) -> dict[str, Any]:
        return studio.desk.record(
            studio.org_actor,
            "claude_subscription",
            version=version,
            epoch=2,
            author=admin,
            key=studio.org_key(2),
            body={"kind": "oauth_login"},
            record_id=rid,
        )

    assert moves._item(studio, admin, first, org_sealed(other, 2), 1).json() == {"state": "done", "version": 2}
    to_org = moves._job(studio, admin, "to_org", forth, "domain=example.com")
    to_user = moves._job(studio, admin, "to_user", other, f"back={first}")
    home = studio.desk.record(admin, "claude_subscription", record_id=other, version=3, body={"kind": "oauth_login"})
    contended(
        "an item back after an item forth",
        moves._put_item(studio, admin, to_org, org_sealed(forth, 2), 1),
        moves._put_item(studio, admin, to_user, home, 2),
    )
    report(figures)
    assert len(figures) == 4
    assert all(seconds < BOUND for seconds in figures.values()), figures
