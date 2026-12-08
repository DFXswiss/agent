"""U-HUB-device-api (pull, epochs): `GET /v1/device/pull` leaves out the events a device can never open - those sealed
with an epoch below the first one it held by the verified log (05-runner.md section 2.4: the runner's `key_missing`
skip), unless a wrap of an older epoch is stored for it; the org scope's skill sources come of every epoch - and
records which scopes a pull drained for the scheduler (03-api.md section 6.1, `agent_hub.device.pull`).

The incident: a newly added device paged through millions of events of epochs it never held before the prompt of its
first session (sealed with the current epoch) reached it."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import UUID

from agent_hub.device import pull
from agent_hub.device.access import device_view
from agent_hub.log.verify import VerifiedLog
from agent_hub.stream import presence
from tests.platform.hub.device.support import Fleet, org_device_scene
from tests.platform.hub.events.support import Scene
from tests.platform.hub.orgs.support import Actor, World, new_id

Json = dict[str, Any]


def seqs(answer: Json, scope_id: str | None = None) -> list[int]:
    return [item["scope_seq"] for item in answer["events"] if scope_id is None or item["scope_id"] == scope_id]


def epochs(answer: Json) -> list[int]:
    return [item["event"]["header"]["epoch"] for item in answer["events"]]


class Epochs:
    """The scene's org with its workgroup's readers, rotations, events and devices that join later."""

    def __init__(self, world: World, fleet: Fleet) -> None:
        self.scene: Scene = org_device_scene(world)
        self.world, self.fleet = world, fleet
        scene = self.scene
        self.wg_readers: list[Actor] = [scene.admin, scene.writer, scene.reader, scene.device, scene.other_device]
        self.org_readers: list[Actor] = list(self.wg_readers)
        self.epoch = {"wg": 1, "org": 1}

    def scope_id(self, scope: str) -> str:
        return self.scene.wg if scope == "wg" else self.scene.org

    def rotate(self, *scopes: str, entries: tuple[tuple[str, dict[str, Any]], ...] = ()) -> None:
        """`entries` (e.g. an unassign) and the rotation of the scopes in one batch, wrapped to their readers."""
        draft, admin = self.scene.draft, self.scene.admin
        for entry_type, fields in entries:
            draft.add(entry_type, admin, **fields)
        wraps: list[Json] = []
        for scope in scopes:
            self.epoch[scope] += 1
            draft.add("rotate", admin, scope=scope, scope_id=self.scope_id(scope), epoch=self.epoch[scope])
            readers = self.wg_readers if scope == "wg" else self.org_readers
            wraps += draft.wraps(admin, scope, self.scope_id(scope), self.epoch[scope], readers)
        response = draft.post(admin, wraps)
        assert response.status_code == 200, response.text

    def wg_event(self, epoch: int | None = None, kind: str = "settings.workgroup") -> int:
        """A workgroup event sealed with `epoch` (default the current one); its `scope_seq`."""
        scene = self.scene
        extra: Json = {"task": scene.new_task()} if kind == "prompt" else {}
        event = scene.wg_event(scene.writer, kind, epoch=epoch or self.epoch["wg"], **extra)
        response = scene.post(scene.writer, event)
        assert response.status_code == 200, response.text
        return int(response.json()["results"][0]["scope_seq"])

    def org_event(self, epoch: int | None = None) -> int:
        scene = self.scene
        event = scene.org_event(scene.admin, epoch=epoch or self.epoch["org"])
        response = scene.post(scene.admin, event)
        assert response.status_code == 200, response.text
        return int(response.json()["results"][0]["scope_seq"])

    def join(self) -> Actor:
        """A new org device assigned to the workgroup now (its `accept`), as an org enrollment binds it."""
        device = self.world.device()
        self.world.join(self.scene.draft, device, wgs={self.scene.wg: "device"})
        self.fleet.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", self.scene.org, device.id)
        self.wg_readers.append(device)
        self.org_readers.append(device)
        return device

    def pull(self, device: Actor, *cursors: str, **params: str) -> Json:
        query: Json = {"cursor": list(cursors), **params}
        response = self.fleet.client(device).get("/v1/device/pull", params=query)
        assert response.status_code == 200, response.text
        return dict(response.json())

    def drained(self, device: Actor) -> list[str] | None:
        found = self.world.rows("SELECT inbox_drained FROM hub.device_presence WHERE device_id = %s", device.id)
        return None if not found or found[0][0] is None else sorted(str(item) for item in found[0][0])

    def online(self, device: Actor) -> None:
        now = self.world.hub.clock()
        with self.world.hub.pool.connection() as connection, connection.transaction():
            assert presence.connect(connection, UUID(device.id), instance="test", now=now, window=30) is not None


def test_a_new_device_gets_no_event_of_an_epoch_before_its_assignment(world: World, fleet: Fleet) -> None:
    """Assigned at epoch 3: nothing of epochs 1 and 2 (also not a late event of epoch 2 sealed after the assignment),
    every event of epochs 3 and 4 - including a late event sealed with epoch 3 after the rotation to 4."""
    found = Epochs(world, fleet)
    wg = found.scene.wg
    first = [found.wg_event(kind="prompt"), found.wg_event()]
    found.rotate("wg")
    second = found.wg_event()
    found.rotate("wg")
    newcomer = found.join()
    third = found.wg_event()
    late_second = found.wg_event(epoch=2)  # the grace period of the previous epoch (E6)
    found.rotate("wg")
    fourth = found.wg_event(kind="prompt")
    late_third = found.wg_event(epoch=3)
    answer = found.pull(newcomer, f"{wg}:0")
    assert (seqs(answer), epochs(answer), answer["more"]) == ([third, fourth, late_third], [3, 4, 3], False)
    assert late_second not in seqs(answer)
    # a device assigned since epoch 1 gets every event
    assert seqs(found.pull(found.scene.device, f"{wg}:0")) == [*first, second, third, late_second, fourth, late_third]
    # the kinds filter combines with the skip
    assert seqs(found.pull(newcomer, f"{wg}:0", kinds="prompt")) == [fourth]
    assert seqs(found.pull(found.scene.device, f"{wg}:0", kinds="prompt")) == [first[0], fourth]


def test_the_cursor_moves_past_the_skipped_range_with_the_first_page(world: World, fleet: Fleet) -> None:
    found = Epochs(world, fleet)
    wg = found.scene.wg
    old = [found.wg_event() for _ in range(5)]
    found.rotate("wg")
    newcomer = found.join()
    held = [found.wg_event() for _ in range(3)]
    page = found.pull(newcomer, f"{wg}:0", limit="1")
    assert (seqs(page), page["more"]) == ([held[0]], True)
    page = found.pull(newcomer, f"{wg}:{held[0]}", limit="1")
    assert (seqs(page), page["more"]) == ([held[1]], True)
    page = found.pull(newcomer, f"{wg}:{held[1]}", limit="5")
    assert (seqs(page), page["more"]) == ([held[2]], False)
    # a cursor inside the skipped range starts at the first held event as well
    assert seqs(found.pull(newcomer, f"{wg}:{old[2]}")) == held
    assert found.pull(newcomer, f"{wg}:{held[2]}") == {"events": [], "more": False}
    # a scope that has no event of a held epoch yet answers nothing and counts as drained
    found.rotate("wg")
    late = found.join()
    assert found.pull(late, f"{wg}:0") == {"events": [], "more": False}
    assert found.drained(late) is None  # no presence row: nothing to record
    found.online(late)
    found.pull(late, f"{wg}:0")
    assert found.drained(late) == [wg]


def test_the_org_scope_starts_at_the_org_epoch_of_the_assignment(world: World, fleet: Fleet) -> None:
    found = Epochs(world, fleet)
    org = found.scene.org
    profiles = seqs(found.pull(found.scene.device, f"{org}:0"))
    assert profiles == [1, 2, 3]  # the genesis profiles, epoch 1
    found.rotate("org")
    newcomer = found.join()
    assert found.pull(newcomer, f"{org}:0") == {"events": [], "more": False}
    current = found.org_event()
    assert seqs(found.pull(newcomer, f"{org}:0")) == [current]
    assert seqs(found.pull(found.scene.device, f"{org}:0")) == [*profiles, current]


def test_the_skill_sources_of_the_org_come_of_every_epoch(world: World, fleet: Fleet) -> None:
    """ADR-433 section 1: a device assigned after a rotation of the org key still gets the `settings.skills` events
    sealed before it - the runner keeps one it cannot open as unreadable, so the organization's starts fail loudly
    instead of going without the skills -, while every other event of an older epoch stays left out."""
    found = Epochs(world, fleet)
    scene = found.scene
    org = scene.org

    def skills() -> int:
        event = scene.org_event(scene.admin, "settings.skills", ref=org, epoch=found.epoch["org"])
        response = scene.post(scene.admin, event)
        assert response.status_code == 200, response.text
        return int(response.json()["results"][0]["scope_seq"])

    old_profile = found.org_event()
    old_skills = skills()
    found.rotate("org")
    newcomer = found.join()
    assert seqs(found.pull(newcomer, f"{org}:0")) == [old_skills]
    current = found.org_event()
    newer = skills()
    assert seqs(found.pull(newcomer, f"{org}:0")) == [old_skills, current, newer]
    assert old_profile not in seqs(found.pull(newcomer, f"{org}:0"))
    assert seqs(found.pull(newcomer, f"{org}:{old_skills}")) == [current, newer]
    assert seqs(found.pull(newcomer, f"{org}:0", kinds="org.profile")) == [current]
    assert seqs(found.pull(newcomer, f"{org}:0", kinds="settings.skills")) == [old_skills, newer]
    assert seqs(found.pull(newcomer, f"{org}:{newer}")) == []


def test_an_earlier_assignment_keeps_its_epochs_after_unassign_and_reassign(world: World, fleet: Fleet) -> None:
    """`hub.wg_device` keeps only the newest assignment of a device; the verified log keeps every one, so a device
    that held epoch 1 before it was unassigned gets those events again after its reassignment (the runner opens them
    with the key it kept), and the epochs in between too (it is no holder of them: in doubt, nothing is skipped)."""
    found = Epochs(world, fleet)
    scene = found.scene
    wg, other = scene.wg, scene.other_device
    first = found.wg_event()
    found.wg_readers.remove(other)
    found.org_readers.remove(other)
    found.rotate("org", "wg", entries=(("device_unassign", {"device": other.id, "wg": wg}),))
    second = found.wg_event()
    found.rotate("wg")
    third = found.wg_event()
    found.wg_readers.append(other)
    found.org_readers.append(other)
    draft = scene.draft
    draft.add("device_assign", scene.admin, device=other.id, wg=wg)
    wraps = draft.wraps(scene.admin, "wg", wg, 3, [other]) + draft.wraps(scene.admin, "org", scene.org, 2, [other])
    assert draft.post(scene.admin, wraps).status_code == 200
    assigned = world.rows(
        "SELECT assigned_seq, unassigned_seq FROM hub.wg_device WHERE wg_id = %s AND device_id = %s", wg, other.id
    )
    assert assigned == [(len(draft.entries) - 1, None)]  # the table forgot the first assignment
    assert seqs(found.pull(other, f"{wg}:0")) == [first, second, third]
    # a device assigned now, at epoch 3, gets only the third
    assert seqs(found.pull(found.join(), f"{wg}:0")) == [third]


def test_the_keys_of_an_invitation_package_count_from_the_invitation_on(world: World, fleet: Fleet) -> None:
    """The package of a device invitation carries the keys of the org scope and of the invited workgroups current at
    the invitation (`agent_platform.devices.device_invite`); the runner keeps them after its `accept` also when the
    scopes rotated in between (`agent_runner.enroll.org.entitled_keys`), so their events come. A workgroup the
    invitation did not name counts from the device's assignment to it."""
    found = Epochs(world, fleet)
    scene, draft = found.scene, found.scene.draft
    wg, org = scene.wg, scene.org
    first = found.wg_event()
    invited, later = world.device(), world.device()
    invitations = [
        draft.invite(draft.founder, kind="device", wgs={wg: "device"}),
        draft.invite(draft.founder, kind="device", wgs={draft.default_wg: "device"}),
    ]
    draft.append(draft.founder)
    found.rotate("wg", "org")  # both scopes rotate before the devices accept
    second = found.wg_event()
    profile = found.org_event()
    for device, invitation in zip((invited, later), invitations, strict=True):
        draft.accept(device, invitation)
        draft.append(device)
        fleet.execute("UPDATE hub.device SET owner_org = %s WHERE id = %s", org, device.id)
    assert seqs(found.pull(invited, f"{wg}:0")) == [first, second]
    assert seqs(found.pull(invited, f"{org}:0")) == [1, 2, 3, profile]  # the genesis profiles are of epoch 1
    # assigned to the workgroup after its rotation, without a package of it: from epoch 2 on
    draft.add("device_assign", scene.admin, device=later.id, wg=wg)
    assert draft.post(scene.admin, draft.wraps(scene.admin, "wg", wg, 2, [later])).status_code == 200
    assert seqs(found.pull(later, f"{wg}:0")) == [second]
    assert seqs(found.pull(later, f"{org}:0")) == [1, 2, 3, profile]


def test_a_stored_wrap_of_an_older_epoch_lowers_the_skip(world: World, fleet: Fleet) -> None:
    """Older epochs may be wrapped on request (W2): the runner opens every event whose key it has, so they come."""
    found = Epochs(world, fleet)
    scene = found.scene
    wg = scene.wg
    first = found.wg_event()
    found.rotate("wg")
    second = found.wg_event()
    newcomer = found.join()
    held = found.wg_event()
    assert seqs(found.pull(newcomer, f"{wg}:0")) == [second, held]
    wrap = scene.draft.wrap(scene.device, "wg", wg, 1, newcomer)
    response = fleet.client(scene.device).post("/v1/device/wraps", json={"wraps": [wrap]})
    assert response.json() == {"stored": 1, "ignored": 0}
    assert seqs(found.pull(newcomer, f"{wg}:0")) == [first, second, held]


def test_the_first_held_epoch_follows_the_holders_rule_of_the_runner(world: World, fleet: Fleet) -> None:
    """`log_held_epoch` names the lowest epoch whose holders (`VerifiedLog.epoch_holders`) include the device: also an
    epoch the device created, and 1 for a principal that never held one."""
    found = Epochs(world, fleet)
    scene = found.scene
    found.rotate("wg")
    found.rotate("wg")
    newcomer = found.join()
    with world.hub.pool.connection() as connection:
        view = device_view(connection, newcomer.id, world.hub.config.platform_root_key)
    log = view.orgs[0].log
    holders = {epoch for epoch in (1, 2, 3) if newcomer.id in log.epoch_holders("wg", scene.wg, epoch)}
    assert (holders, pull.log_held_epoch(log, newcomer.id, "wg", scene.wg)) == ({3}, 3)
    assert pull.log_held_epoch(log, newcomer.id, "wg", scene.wg) == 3  # cached by the head
    assert pull.log_held_epoch(log, scene.stranger.id, "wg", scene.wg) == 1
    authors = {**log.state.epoch_authors, ("wg", scene.wg, 2): newcomer.id}
    authored = replace(log.state, head="authored", epoch_authors=authors)
    changed = VerifiedLog(log.entries, (*log.states[:-1], authored))
    assert newcomer.id in changed.epoch_holders("wg", scene.wg, 2)
    assert pull.log_held_epoch(changed, newcomer.id, "wg", scene.wg) == 2


def test_a_pull_records_the_drained_scopes(world: World, fleet: Fleet) -> None:
    """Only a pull in the runner's form (cursors, no `kinds`) is recorded; a scope that left events behind is not
    drained; a scope after the one that ended the page is drained only when its probe finds no event left, and the
    first probe that finds one ends the probing, so no scope after it is drained; a connect clears the record."""
    found = Epochs(world, fleet)
    scene = found.scene
    device, wg, org = scene.device, scene.wg, scene.org
    found.online(device)
    found.wg_event()
    found.wg_event()
    first, second = sorted([wg, org])
    found.pull(device, f"{first}:0", f"{second}:0")
    assert found.drained(device) == sorted([wg, org])
    found.pull(device, f"{first}:0", f"{second}:0", limit="1")
    assert found.drained(device) == []
    found.pull(device, f"{first}:0", f"{second}:0", kinds="prompt")  # another form: unchanged
    assert found.drained(device) == []
    fleet.client(device).get("/v1/device/pull")  # without cursors: unchanged
    assert found.drained(device) == []
    head = max(seqs(found.pull(device, f"{first}:0"), first))
    found.pull(device, f"{first}:{head}", f"{second}:0", limit="1")  # the first is drained, the second is not
    assert found.drained(device) == [first]
    # the first scope ends the page; the probe of the second finds nothing after its cursor: it is drained
    tail = max(seqs(found.pull(device, f"{second}:0"), second))
    answer = found.pull(device, f"{first}:0", f"{second}:{tail}", limit="1")
    assert (len(seqs(answer, first)), seqs(answer, second), answer["more"]) == (1, [], True)
    assert found.drained(device) == [second]
    # a third scope, a second workgroup of the device: in the cursor order wg, org, third, the workgroup ends the page
    # and the probe of the org finds an event, which ends the probing - the third is not drained though nothing is left
    third, draft, admin = new_id(), scene.draft, scene.admin
    draft.add("wg_create", admin, wg=third, epoch=1)
    draft.add("device_assign", admin, device=device.id, wg=third)
    assert draft.post(admin, draft.wraps(admin, "wg", third, 1, [admin, device])).status_code == 200
    end = max(seqs(found.pull(device, f"{third}:0"), third), default=0)
    answer = found.pull(device, f"{wg}:0", f"{org}:0", f"{third}:{end}", limit="1")
    assert (seqs(answer, org), seqs(answer, third), answer["more"]) == ([], [], True)
    assert found.drained(device) == []
    found.pull(device, f"{third}:{end}")
    assert found.drained(device) == [third]  # alone, the same cursor drains it
    found.online(device)
    assert found.drained(device) is None
