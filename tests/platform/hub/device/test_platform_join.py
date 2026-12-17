"""U-HUB-device-api (ADR-471, rule E-50): a certified platform device joins every organization with platform access by
itself - `platform_join` of `GET /v1/device/state` names the organizations, `POST /v1/device/platform-join` appends
the device's own `device_assign_org`, the device is assigned to every workgroup (a scheduling candidate) and the
organization's device list says it joined by itself."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.device.features import LOG_ORG_ASSIGN, LOG_PLATFORM_JOIN
from agent_hub.errors import HubError
from agent_hub.log.entries import sign_log_entry
from agent_hub.orgs import logs
from agent_hub.platformjoin import store
from agent_hub.scheduler import load
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, World

TARGET = "/v1/device/platform-join"
Json = dict[str, Any]


def announce(world: World, device: Actor, *features: str) -> None:
    """The features the device announced on its live channel."""
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.device SET features = %s WHERE id = %s", (list(features), device.id))


def ready(world: World, fleet: Fleet) -> tuple[Actor, int]:
    """A certified platform device of this release, a Mac mini M6 that reported its hardware: enrolment names no
    hardware, and a device without a class is no scheduling candidate (ADR-1085 D15, fail closed)."""
    device, seq = fleet.platform_device()
    announce(world, device, LOG_ORG_ASSIGN, LOG_PLATFORM_JOIN)
    fleet.execute("UPDATE hub.device SET name_hint = 'Mac mini M6', vm_class = 'M6' WHERE id = %s", device.id)
    return device, seq


def scheduled(world: World, wg: str) -> list[Any]:
    """The scheduler's candidates of a workgroup (`agent_hub.scheduler.load.candidates`)."""
    with world.hub.pool.connection() as connection:
        return load.candidates(connection, wg, world.hub.clock(), 60)


def offered(fleet: Fleet, device: Actor) -> list[Json]:
    state = fleet.client(device).get("/v1/device/state").json()
    found: list[Json] = state.get("platform_join", [])
    return found


def join_entry(world: World, device: Actor, item: Json, **changes: object) -> Json:
    head = item["log_head"]
    body = {
        "org": item["org_id"],
        "seq": head["seq"] + 1,
        "prev": head["hash"],
        "type": "device_assign_org",
        "by": device.id,
        "ts": format_time(world.hub.clock()),
        "v": 1,
        "device": device.id,
        "platform_seq": item["platform_seq"],
        **changes,
    }
    return sign_log_entry(body, device.identity.sig)


def post(fleet: Fleet, device: Actor, org: str, entry: Json, *, contract: bool = True) -> Any:
    """`POST /v1/device/platform-join`; `contract` False for a body the contract refuses (the hub's own check)."""
    extensions = {} if contract else {"contract": False}
    return fleet.client(device).post(TARGET, json={"org_id": org, "entry": entry}, extensions=extensions)


def test_a_platform_device_joins_by_itself(world: World, fleet: Fleet) -> None:
    draft = world.private_org()
    device, seq = ready(world, fleet)
    items = offered(fleet, device)
    assert [(item["org_id"], item["platform_seq"]) for item in items] == [(draft.id, seq)]
    assert items[0]["log_head"]["seq"] == 0
    entry = join_entry(world, device, items[0])
    response = post(fleet, device, draft.id, entry)
    assert response.status_code == 200, response.text
    assert response.json()["head"]["seq"] == 1
    # a repeat of the stored entry answers the stored head (a runner that lost the answer)
    again = post(fleet, device, draft.id, entry)
    assert (again.status_code, again.json()) == (200, response.json())
    assert offered(fleet, device) == []
    state = fleet.client(device).get("/v1/device/state").json()
    assert draft.id in [item["org_id"] for item in state["orgs"]]
    assert {"org_id": draft.id, "wg_id": draft.default_wg} in state["assigned"]
    # a scheduling candidate of every workgroup, assigned through the organization
    rows = world.rows(
        "SELECT wg_id::text FROM hub.wg_device WHERE device_id = %s AND unassigned_seq IS NULL", device.id
    )
    assert [row[0] for row in rows] == [draft.default_wg]
    audit = world.rows(
        "SELECT actor_kind, actor_id::text FROM hub.audit WHERE action = 'log.device_assign_org' AND org_id = %s",
        draft.id,
    )
    assert audit == [("device", device.id)]
    devices = draft.founder.browser.get(f"/v1/orgs/{draft.id}/devices").json()["devices"]
    assert [(item["device_id"], item["assigned_org"], item["serves"]) for item in devices] == [
        (device.id, True, {"orgs": 1, "joined_by_itself": True, "sessions": 0, "vms": 0})
    ]


def test_a_device_of_an_older_release_cannot_be_added_to_an_org_with_a_join(world: World, fleet: Fleet) -> None:
    """An admin who adds a device to an organization whose log holds a platform device's own join needs a device that
    reads such an entry (`log.platform_join`), else `409 peer_outdated`; one of this release is added."""
    draft = world.private_org()
    device, _seq = ready(world, fleet)
    entry = join_entry(world, device, offered(fleet, device)[0])
    assert post(fleet, device, draft.id, entry).status_code == 200
    draft.entries.append(entry)
    draft.submitted = len(draft.entries)
    older, older_seq = fleet.platform_device()
    announce(world, older, LOG_ORG_ASSIGN)
    draft.add("device_assign", draft.founder, device=older.id, wg=draft.default_wg, platform_seq=older_seq)
    refused = draft.post(draft.founder, draft.wraps(draft.founder, "wg", draft.default_wg, 1, [older]))
    assert (refused.status_code, refused.json()["error"]) == (409, "peer_outdated")
    assert refused.json()["detail"]["devices"] == [older.id]
    announce(world, older, LOG_ORG_ASSIGN, LOG_PLATFORM_JOIN)
    added = draft.post(draft.founder, draft.wraps(draft.founder, "wg", draft.default_wg, 1, [older]))
    assert added.status_code == 200, added.text


def test_nothing_is_offered_before_the_device_announced_the_feature(world: World, fleet: Fleet) -> None:
    world.private_org()
    device, _seq = fleet.platform_device()
    announce(world, device, LOG_ORG_ASSIGN)
    assert offered(fleet, device) == []
    with world.hub.pool.connection() as connection:
        assert store.joinable(connection, uuid.UUID(device.id), world.hub.config.platform_root_key) == []


def test_an_org_with_a_device_of_an_older_release_waits(world: World, fleet: Fleet) -> None:
    draft = world.private_org()
    older, older_seq = fleet.platform_device()
    announce(world, older, LOG_ORG_ASSIGN)
    draft.add("device_assign", draft.founder, device=older.id, wg=draft.default_wg, platform_seq=older_seq)
    assert draft.post(draft.founder, draft.wraps(draft.founder, "wg", draft.default_wg, 1, [older])).status_code == 200
    device, seq = ready(world, fleet)
    assert offered(fleet, device) == []
    head = world.rows("SELECT log_head_seq, log_head_hash FROM hub.org WHERE id = %s", draft.id)[0]
    item = {"org_id": draft.id, "platform_seq": seq, "log_head": {"seq": int(head[0]), "hash": str(head[1])}}
    response = post(fleet, device, draft.id, join_entry(world, device, item))
    assert (response.status_code, response.json()["error"]) == (409, "peer_outdated")
    assert response.json()["detail"]["devices"] == [older.id]
    announce(world, older, LOG_ORG_ASSIGN, LOG_PLATFORM_JOIN)
    assert [entry["org_id"] for entry in offered(fleet, device)] == [draft.id]


def test_an_org_without_platform_access_is_never_offered(world: World, fleet: Fleet) -> None:
    draft = world.public_org()
    device, seq = ready(world, fleet)
    assert offered(fleet, device) == []
    head = world.rows("SELECT log_head_seq, log_head_hash FROM hub.org WHERE id = %s", draft.id)[0]
    item = {"org_id": draft.id, "platform_seq": seq, "log_head": {"seq": int(head[0]), "hash": str(head[1])}}
    response = post(fleet, device, draft.id, join_entry(world, device, item))
    # the same answer as for an unknown organization (no oracle of which organizations exist)
    assert (response.status_code, response.json()["error"]) == (403, "forbidden")
    missing = "01900000-0000-7000-8000-0000000000ff"
    unknown = post(fleet, device, missing, join_entry(world, device, {**item, "org_id": missing}))
    assert (unknown.status_code, unknown.json()["error"]) == (403, "forbidden")


def test_an_org_that_loses_platform_access_owes_the_rotation_of_the_joined_device(world: World, fleet: Fleet) -> None:
    """ADR-471: a team organization with platform access by the switch; a device joins by itself; the switch goes off:
    every verifier now excludes the device, and the hub marks the rotation of what it could read as owed."""
    draft = world.public_org()
    device, _seq = ready(world, fleet)
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.device SET features = features || %s::text[]", (["log.policy"],))
    fleet.platform.post({"type": "platform_policy", "name": "open_platform_access", "on": True})
    entry = join_entry(world, device, offered(fleet, device)[0])
    assert post(fleet, device, draft.id, entry).status_code == 200
    assert world.rows("SELECT rotation_pending FROM hub.org WHERE id = %s", draft.id)[0][0] == []
    assert [item.device_id for item in scheduled(world, draft.default_wg)] == [device.id]
    fleet.platform.post({"type": "platform_policy", "name": "open_platform_access", "on": False})
    # no scheduling candidate any more (every verifier excludes it as well)
    assert scheduled(world, draft.default_wg) == []
    owed = world.rows("SELECT rotation_pending FROM hub.org WHERE id = %s", draft.id)[0][0]
    assert sorted((item["scope"], item["scope_id"]) for item in owed) == [
        ("org", draft.id),
        ("wg", draft.default_wg),
    ]
    assert offered(fleet, device) == []


def rotated(draft: Any, epoch: int) -> list[Json]:
    """The rotation of the org and the default workgroup a batch that takes the device out owes (R), with the wraps
    of the new epochs for the founder, the only reader left."""
    draft.add("rotate", draft.founder, scope="org", scope_id=draft.id, epoch=epoch)
    draft.add("rotate", draft.founder, scope="wg", scope_id=draft.default_wg, epoch=epoch)
    return [
        *draft.wraps(draft.founder, "org", draft.id, epoch, [draft.founder]),
        *draft.wraps(draft.founder, "wg", draft.default_wg, epoch, [draft.founder]),
    ]


def test_a_device_taken_out_for_lost_access_joins_again_until_an_admin_removes_it(world: World, fleet: Fleet) -> None:
    """ADR-471: the org loses platform access, the admin client takes the device out (`device_unassign_org`); once
    the org has platform access again the device joins it again by itself; an admin's `remove` keeps it out."""
    draft = world.public_org()
    device, _seq = ready(world, fleet)
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.device SET features = features || %s::text[]", (["log.policy"],))
    fleet.platform.post({"type": "platform_policy", "name": "open_platform_access", "on": True})
    entry = join_entry(world, device, offered(fleet, device)[0])
    assert post(fleet, device, draft.id, entry).status_code == 200
    draft.entries.append(entry)
    draft.submitted = len(draft.entries)
    fleet.platform.post({"type": "platform_policy", "name": "open_platform_access", "on": False})
    draft.add("device_unassign_org", draft.founder, device=device.id)
    response = draft.post(draft.founder, rotated(draft, 2))
    assert response.status_code == 200, response.text
    assert offered(fleet, device) == []
    fleet.platform.post({"type": "platform_policy", "name": "open_platform_access", "on": True})
    items = offered(fleet, device)
    assert [item["org_id"] for item in items] == [draft.id]
    again = join_entry(world, device, items[0])
    assert post(fleet, device, draft.id, again).status_code == 200
    draft.entries.append(again)
    draft.submitted = len(draft.entries)
    assert [item.device_id for item in scheduled(world, draft.default_wg)] == [device.id]
    devices = draft.founder.browser.get(f"/v1/orgs/{draft.id}/devices").json()["devices"]
    assert [(item["device_id"], item["serves"]["joined_by_itself"]) for item in devices] == [(device.id, True)]
    # an admin's `remove` keeps it out for good
    draft.add("remove", draft.founder, subject=device.id)
    response = draft.post(draft.founder, rotated(draft, 3))
    assert response.status_code == 200, response.text
    assert offered(fleet, device) == []
    head = world.rows("SELECT log_head_seq, log_head_hash FROM hub.org WHERE id = %s", draft.id)[0]
    item = {**items[0], "log_head": {"seq": int(head[0]), "hash": str(head[1])}}
    refused = post(fleet, device, draft.id, join_entry(world, device, item))
    assert (refused.status_code, refused.json()["error"]) == (403, "forbidden")


def test_an_admins_assignment_ends_the_devices_own_join(world: World, fleet: Fleet) -> None:
    """ADR-471: once an admin assigned the device itself, the device never joins by itself again, and an org without
    platform access keeps it as a scheduling candidate (no verifier excludes it)."""
    draft = world.private_org()
    device, seq = ready(world, fleet)
    entry = join_entry(world, device, offered(fleet, device)[0])
    assert post(fleet, device, draft.id, entry).status_code == 200
    draft.entries.append(entry)
    draft.submitted = len(draft.entries)
    draft.add("device_unassign_org", draft.founder, device=device.id)
    assert draft.post(draft.founder, rotated(draft, 2)).status_code == 200
    assert [item["org_id"] for item in offered(fleet, device)] == [draft.id]
    draft.add("device_assign", draft.founder, device=device.id, wg=draft.default_wg, platform_seq=seq)
    wraps = [
        *draft.wraps(draft.founder, "wg", draft.default_wg, 2, [device]),
        *draft.wraps(draft.founder, "org", draft.id, 2, [device]),
    ]
    response = draft.post(draft.founder, wraps)
    assert response.status_code == 200, response.text
    devices = draft.founder.browser.get(f"/v1/orgs/{draft.id}/devices").json()["devices"]
    assert [(item["device_id"], item["serves"]["joined_by_itself"]) for item in devices] == [(device.id, False)]
    draft.add("device_unassign", draft.founder, device=device.id, wg=draft.default_wg)
    assert draft.post(draft.founder, rotated(draft, 3)).status_code == 200
    assert offered(fleet, device) == []


@pytest.mark.parametrize(
    ("changes", "pointer"),
    [
        ({"type": "device_assign"}, "/entry/body/type"),
        ({"by": "01900000-0000-7000-8000-00000000000a"}, "/entry/body/by"),
        ({"platform_seq": 0}, "/entry/body/platform_seq"),
        ({"seq": True}, "/entry/body/seq"),
    ],
)
def test_only_the_devices_own_join_is_taken(world: World, fleet: Fleet, changes: Json, pointer: str) -> None:
    draft = world.private_org()
    device, _seq = ready(world, fleet)
    item = offered(fleet, device)[0]
    response = post(fleet, device, draft.id, join_entry(world, device, item, **changes), contract=False)
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert pointer in response.json()["detail"]["pointers"]


def test_another_org_in_the_entry_is_refused(world: World, fleet: Fleet) -> None:
    draft = world.private_org()
    other = world.private_org()
    device, _seq = ready(world, fleet)
    item = next(found for found in offered(fleet, device) if found["org_id"] == draft.id)
    response = post(fleet, device, other.id, join_entry(world, device, item))
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    assert response.json()["detail"]["pointers"] == ["/entry/body/org"]


def test_a_body_that_is_no_object_is_refused(world: World, fleet: Fleet) -> None:
    draft = world.private_org()
    device, _seq = ready(world, fleet)
    response = post(fleet, device, draft.id, {"body": [], "sig": "x"}, contract=False)
    assert (response.status_code, response.json()["detail"]["pointers"]) == (400, ["/entry/body"])


def test_a_malformed_entry_is_refused_with_the_format_code(world: World, fleet: Fleet) -> None:
    draft = world.private_org()
    device, _seq = ready(world, fleet)
    entry = join_entry(world, device, offered(fleet, device)[0])
    entry["body"]["ts"] = "yesterday"
    response = post(fleet, device, draft.id, entry, contract=False)
    assert (response.status_code, response.json()["error"]) == (400, "header_invalid")


def test_an_org_device_or_a_decertified_device_cannot_join(world: World, fleet: Fleet) -> None:
    draft = world.private_org()
    device, seq = ready(world, fleet)
    item = offered(fleet, device)[0]
    fleet.platform.post({"type": "device_decertify", "device": device.id})
    with world.hub.pool.connection() as connection:
        assert store.joinable(connection, uuid.UUID(device.id), world.hub.config.platform_root_key) == []
        assert store.certified_seq(connection, uuid.UUID(device.id), world.hub.config.platform_root_key) is None
    response = post(fleet, device, draft.id, join_entry(world, device, item))
    assert response.status_code in (401, 403)
    org_device = world.device("org")
    with world.hub.pool.connection() as connection, connection.transaction():
        assert store.certified_seq(connection, uuid.UUID(org_device.id), world.hub.config.platform_root_key) is None
        with pytest.raises(HubError) as refused:
            store.join(
                connection,
                uuid.UUID(org_device.id),
                uuid.UUID(draft.id),
                join_entry(world, org_device, {**item, "platform_seq": seq}),
                now=world.hub.clock(),
                root_key=world.hub.config.platform_root_key,
            )
    assert refused.value.code == "forbidden"


def test_a_device_whose_certification_names_another_device_is_not_certified(world: World, fleet: Fleet) -> None:
    device, seq = ready(world, fleet)
    other, _other_seq = ready(world, fleet)
    with world.hub.pool.connection() as connection, connection.transaction():
        connection.execute("UPDATE hub.device SET certified_seq = %s WHERE id = %s", (seq, other.id))
        assert store.certified_seq(connection, uuid.UUID(other.id), world.hub.config.platform_root_key) is None
        # a stored seq that names no certification of the verified platform log
        connection.execute("UPDATE hub.device SET certified_seq = 0 WHERE id = %s", (other.id,))
        assert store.certified_seq(connection, uuid.UUID(other.id), world.hub.config.platform_root_key) is None
        assert store.certified_seq(connection, uuid.UUID(device.id), world.hub.config.platform_root_key) == seq


def test_the_certifications_of_many_devices_take_one_read_of_the_log(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`certified_seqs` (ADR-1191): the rule of `certified_seq` for many devices, the verified platform log read once
    for all of them and not at all without a `certified_seq`; a device whose seq names another device's certification,
    no certification or none at all is left out."""
    device, seq = ready(world, fleet)
    other, other_seq = ready(world, fleet)
    root = world.hub.config.platform_root_key
    reads: list[int] = []
    platform_state = logs.platform_state

    def counted(connection: Any, root_key: bytes) -> Any:
        reads.append(1)
        return platform_state(connection, root_key)

    monkeypatch.setattr(logs, "platform_state", counted)
    first, second, third = uuid.UUID(device.id), uuid.UUID(other.id), uuid.uuid4()
    with world.hub.pool.connection() as connection:
        assert store.certified_seqs(connection, [], root) == {}
        assert store.certified_seqs(connection, [(first, None), (second, None)], root) == {}
        assert reads == []
        rows = [(first, seq), (second, other_seq), (third, seq), (second, 0)]
        assert store.certified_seqs(connection, rows, root) == {first: seq, second: other_seq}
        assert reads == [1]
        # each device as `certified_seq` judges it alone
        assert [store.certified_seq(connection, found, root) for found in (first, second)] == [seq, other_seq]
    monkeypatch.setattr(logs, "platform_state", lambda _connection, _root_key: None)
    with world.hub.pool.connection() as connection:
        assert store.certified_seqs(connection, [(first, seq)], root) == {}
