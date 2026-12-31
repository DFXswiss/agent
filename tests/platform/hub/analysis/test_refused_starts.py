"""U-HUB-analysis (views of the operations): why the hub gave a VM start of the workgroup no VM and which devices take
its test VMs (`agent_hub.analysis.starts`, 03-api.md section 6.1), read with `view` from
`GET /v1/device/workgroups/{wg}/operations`.

The starts are asked for and judged by the hub's own code (`POST /v1/device/work-start`) in the scene of the placed
runs: the session's device `short` and the device `room`, both platform devices of the class M6 that take test VMs.
Rows a judgement cannot give at will (another workgroup, another period, a hub from before the figures) are written
directly.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub import vm_size
from agent_hub.analysis import starts as views
from agent_hub.capacity import disk, starts
from agent_hub.crypto.encoding import b64u_decode, format_time
from agent_hub.crypto.keys import Identity
from agent_hub.device.access import OrgView, device_view
from agent_hub.device.features import LOG_ORG_ASSIGN, LOG_PLATFORM_JOIN
from agent_hub.events.paging import encode_cursor
from agent_hub.runplace import store
from agent_hub.scheduler import health
from agent_hub.vm_size import memory_mib
from tests.platform.hub.analysis.support import NOT_FOUND, Reads, invalid, pages_read
from tests.platform.hub.capacity.test_moves import Moves
from tests.platform.hub.capacity.test_run_placement import FULL, GIB, REPORT, ROOMY, operation, placed, poll, scene
from tests.platform.hub.capacity.test_work_start import PATH
from tests.platform.hub.capacity.test_work_start_disk import sized
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import Actor, PlatformLog, World, insert_platform_entries, new_id
from tests.platform.hub.quiet import quiet

__all__ = ["scene"]

M6_DISK_GIB = {size.cpus: size.disk_gib for size in vm_size.CLASSES["M6"].sizes}
RETRY = int(starts.RETRY.total_seconds())
NO_FIGURES = {"judged_at": None, "disk": None, "memory": None, "cores": None}


@pytest.fixture
def reads(world: World, fleet: Fleet) -> Reads:
    return Reads.build(world, fleet)


def _read(scene: Moves, view: str, *, reader: Actor | None = None) -> dict[str, Any]:
    """A view as `reader` (default the session's device) reads it, one second after what was written before: a period
    ends before now, and the test's clock stands still, so a start of this instant would never be listed."""
    scene.desk.hub.clock.advance(1)
    path = f"/v1/device/workgroups/{scene.desk.wg}/operations"
    answer = scene.fleet.client(reader or scene.short).get(path, params={"view": view})
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def _starts(scene: Moves) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = _read(scene, "refused_starts")["refused_starts"]
    return found


def _takes(scene: Moves) -> dict[str, bool | None]:
    return {row["device_id"]: row["takes_test_vms"] for row in _read(scene, "devices")["devices"]}


def _full(scene: Moves) -> None:
    for device in (scene.short, scene.room):
        scene.desk.online(device, {**FULL, "cpus": 12})


# --- why a start got no VM -------------------------------------------------------------------------------------------


def test_a_test_run_without_a_vm_names_its_operation_reason_and_figures(scene: Moves) -> None:
    """The defect: a `test.run` whose VM never came ended `timeout`, and no session could read why. It reads the reason
    `disk` with the need and the free disk, memory and cores of its device, while it waits and after its end."""
    task, session = scene.task(state="working")
    _full(scene)
    op = operation(scene, session)
    asked = scene.now()
    assert poll(scene, session, op, cpus=2).json() == {"state": "unplaced", "reason": "disk"}
    [name] = scene.desk.rows("SELECT name_hint FROM hub.device WHERE id = %s", scene.short.id)[0]
    expected = {
        "operation_id": op,
        "task_id": task,
        "session_id": session,
        "kind": "run",
        "state": "waiting",
        "cpus": 2,
        "device_id": scene.short.id,
        "device_name": name,
        "created_at": format_time(asked),
        "ended_at": None,
        "reason": "disk",
        "room_elsewhere": None,
        "judged_at": format_time(asked),
        "disk": {"need_mib": M6_DISK_GIB[2] * GIB, "free_mib": 0},
        "memory": {"need_mib": memory_mib(2, "M6"), "free_mib": 40000},
        "cores": {"need": 2, "device": 12},
    }
    found = _read(scene, "refused_starts")
    assert found == {"workgroup_id": scene.desk.wg, "refused_starts": [expected], "next_before": None}
    scene.desk.hub.clock.advance(int(starts.BACKSTOP.total_seconds()) + 1)
    _full(scene)
    ended = poll(scene, session, op, cpus=2).json()
    assert (ended["state"], ended["reason"]) == ("impossible", "wait")
    over = format_time(scene.now())
    assert _starts(scene) == [{**expected, "state": "closed", "ended_at": over, "judged_at": over}]


def test_a_start_on_its_own_device_says_that_another_device_had_room(scene: Moves) -> None:
    """A test VM of a hub that places none, and a work VM: no operation is known of it, but its reason, its figures and
    that the wait was no lack of room in the workgroup are."""
    _, session = scene.task(state="working")
    child = "UPDATE hub.session SET depth = 1, parent_session_id = id, agent_path = '1' WHERE id = %s"
    scene.desk.execute(child, session)
    scene.desk.online(scene.short, {**FULL, disk.ROOM: 8 * GIB, "cpus": 8})
    scene.desk.online(scene.room, ROOMY)
    answer = scene.fleet.client(scene.short).post(PATH, json=sized(session, 1, 1)).json()
    assert answer["state"] == "waiting"
    [row] = _starts(scene)
    assert (row["kind"], row["operation_id"], row["reason"]) == ("work", None, "disk")
    assert row["room_elsewhere"] is True
    assert {name: row[name] for name in ("disk", "memory", "cores")} == {
        name: answer["held_back"][name] for name in ("disk", "memory", "cores")
    }


def test_a_judgement_that_read_no_figures_names_the_need_alone(scene: Moves) -> None:
    """A run that waits its turn behind an older one of its device is judged before any device is read: what it needs
    is known, what was free is null, never guessed. The older one waits `ineligible`: one that waits for the disk holds
    no other back."""
    first, second = (scene.task(state="working")[1] for _ in range(2))
    _full(scene)
    leave = "UPDATE hub.device SET features = array_remove(features, 'run.placed') WHERE id = %s"
    scene.desk.execute(leave, scene.short.id)
    assert poll(scene, first, operation(scene, first)).json()["reason"] == "ineligible"
    placed(scene, scene.short)
    scene.desk.hub.clock.advance(RETRY)
    assert poll(scene, second, operation(scene, second), 2).json()["reason"] == "turn"
    row = _starts(scene)[0]
    assert (row["session_id"], row["reason"]) == (second, "turn")
    assert row["disk"] == {"need_mib": 15 * GIB, "free_mib": None}
    assert row["memory"] == {"need_mib": memory_mib(1, "M6"), "free_mib": None}
    assert row["cores"] == {"need": 1, "device": None}


def test_only_figures_of_the_reason_are_shown(scene: Moves) -> None:
    """A reason written without a judgement (a device that refused its grant) and a start from before the column have
    no figures; those of another reason are never shown beside it."""
    _, session = scene.task(state="working")
    _full(scene)
    poll(scene, session, operation(scene, session))
    [judged] = _starts(scene)
    scene.desk.execute("UPDATE hub.work_start SET reason = 'refused'")
    assert _starts(scene) == [{**judged, "reason": "refused", **NO_FIGURES}]
    scene.desk.execute("UPDATE hub.work_start SET reason = 'disk', held = NULL")
    assert _starts(scene) == [{**judged, **NO_FIGURES}]
    scene.desk.execute("UPDATE hub.work_start SET reason = NULL")
    assert _starts(scene) == [{**judged, "reason": None, **NO_FIGURES}]


@pytest.mark.parametrize("event", ["refused", "judged"])
def test_figures_of_an_earlier_judgement_never_come_back(scene: Moves, event: str) -> None:
    """A run waited for the disk, was placed, and its target refused it: the figures of the first wait are gone, also
    when the reason `disk` comes again without figures; a new judgement brings its own."""
    _, session = scene.task(state="working")
    _full(scene)
    op = operation(scene, session)
    assert poll(scene, session, op).json()["reason"] == "disk"
    scene.desk.hub.clock.advance(RETRY)
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    answer = poll(scene, session, op).json()
    assert answer["state"] == "placed"
    assert scene.desk.rows("SELECT reason, held FROM hub.work_start") == [(None, None)]
    target = scene.short if answer["device_id"] == scene.short.id else scene.room
    report = {"placement_id": answer["placement_id"], "event": "refused", "reason": "disk"}
    assert scene.fleet.client(target).post(REPORT, json=report).json()["state"] == "refused"
    assert scene.desk.rows("SELECT held FROM hub.work_start") == [(None,)]
    if event == "refused":
        scene.desk.execute("UPDATE hub.work_start SET reason = 'disk'")
        [row] = _starts(scene)
        assert {name: row[name] for name in ("reason", *NO_FIGURES)} == {"reason": "disk", **NO_FIGURES}
        return
    scene.desk.hub.clock.advance(int(store.REFUSAL_HOLD.total_seconds()) + 1)
    _full(scene)
    assert poll(scene, session, op).json()["reason"] == "disk"
    judged = format_time(scene.now())
    [row] = _starts(scene)
    assert (row["reason"], row["judged_at"]) == ("disk", judged)


def test_the_name_of_a_device_that_left_the_workgroup_is_not_shown(scene: Moves) -> None:
    """The device that asked serves another workgroup now and has a new name there: the start stays listed with the ID
    of the device, without its name; a start of a device that still serves the workgroup keeps the name."""
    _, session = scene.task(state="working")
    _full(scene)
    poll(scene, session, operation(scene, session))
    [before] = _read(scene, "refused_starts", reader=scene.room)["refused_starts"]
    assert before["device_name"] is not None
    # the move: unassigned here, and the new name it has in another workgroup
    gone = "UPDATE hub.wg_device SET unassigned_seq = assigned_seq + 1 WHERE device_id = %s"
    scene.desk.execute(gone, scene.short.id)
    scene.desk.execute("UPDATE hub.device SET name_hint = 'other-room' WHERE id = %s", scene.short.id)
    after = _read(scene, "refused_starts", reader=scene.room)["refused_starts"]
    assert after == [{**before, "device_name": None}]
    listed = _read(scene, "devices", reader=scene.room)["devices"]
    assert [row["device_id"] for row in listed] == [scene.room.id]


NAME = "Mac mini M6"


def _access(scene: Moves, *, granted: bool) -> None:
    """The platform log gives the scene's organization platform access, or takes it."""
    scene.fleet.platform.ensure_root()
    scene.fleet.platform.post({"type": "org_platform_access", "org": scene.desk.org, "granted": granted})


def _certified(scene: Moves) -> tuple[Actor, int]:
    """A platform device certified in the platform log, with the `seq` of its certification; every device reads the
    entry by which it may join an organization itself."""
    device, seq = scene.fleet.platform_device()
    scene.desk.execute("UPDATE hub.device SET name_hint = %s, vm_class = 'M6' WHERE id = %s", NAME, device.id)
    scene.desk.execute("UPDATE hub.device SET features = features || %s::text[]", [LOG_ORG_ASSIGN, LOG_PLATFORM_JOIN])
    return device, seq


def _assigned(scene: Moves, device: Actor, seq: int) -> None:
    """The admin assigns the platform device to the workgroup under its certification `seq`; its keys come later."""
    draft, admin = scene.desk.scene.draft, scene.desk.scene.admin
    draft.add("device_assign", admin, device=device.id, wg=scene.desk.wg, platform_seq=seq)
    draft.append(admin)


def _removed(scene: Moves, device: Actor) -> None:
    """The admin removes the device; its organization and its workgroup get new keys for who is left."""
    stay = scene.desk.scene
    draft, admin, readers = stay.draft, stay.admin, [stay.admin, stay.writer, stay.reader, scene.short, scene.room]
    draft.add("remove", admin, subject=device.id)
    draft.add("rotate", admin, scope="org", scope_id=draft.id, epoch=2)
    draft.add("rotate", admin, scope="wg", scope_id=stay.wg, epoch=2)
    draft.append(
        admin, [*draft.wraps(admin, "org", draft.id, 2, readers), *draft.wraps(admin, "wg", stay.wg, 2, readers)]
    )


def _started_by(scene: Moves, device: Actor) -> None:
    """A start without a VM that `device` asked for."""
    _, session = scene.task(state="working")
    _full(scene)
    poll(scene, session, operation(scene, session))
    scene.desk.execute("UPDATE hub.work_start SET caller = %s", device.id)


def _shown(scene: Moves, device: Actor) -> tuple[str | None, bool]:
    """The name of `device` on its start, and whether the devices view lists it; both views keep everything else."""
    [row] = _starts(scene)
    assert row["device_id"] == device.id
    listed = set(_takes(scene))
    assert listed - {device.id} == {scene.short.id, scene.room.id}
    return row["device_name"], device.id in listed


def test_a_device_that_joined_by_itself_is_not_shown_without_platform_access(scene: Moves) -> None:
    """An organization that lost the platform access keeps the assignment of a platform device that joined by itself
    until it ends, but the platform log excludes the device: its start has no name, and it is no device of the
    workgroup. With the access both are shown again."""
    _access(scene, granted=True)
    device, seq = _certified(scene)
    draft = scene.desk.scene.draft
    draft.add("device_assign_org", device, device=device.id, platform_seq=seq)
    draft.append(device)
    _started_by(scene, device)
    assert _shown(scene, device) == (NAME, True)
    _access(scene, granted=False)
    assert _shown(scene, device) == (None, False)
    _access(scene, granted=True)
    assert _shown(scene, device) == (NAME, True)


def test_a_device_certified_again_is_shown_only_once_it_is_assigned_again(scene: Moves) -> None:
    """A platform device was decertified and certified again with new keys under the same ID: its row is active again
    and its old assignment still stands, but the certification its membership rests on has ended. Neither view shows
    it until an admin assigns it under the new certification."""
    _access(scene, granted=True)
    device, seq = _certified(scene)
    _assigned(scene, device, seq)
    _started_by(scene, device)
    assert _shown(scene, device) == (NAME, True)
    scene.fleet.platform.post({"type": "device_decertify", "device": device.id})
    assert _shown(scene, device) == (None, False)
    new_keys = Actor(device.id, "device", Identity.generate())
    renewed = scene.fleet.certify(new_keys, scene.fleet.platform_invite())
    kept = "SELECT d.state, a.unassigned_seq FROM hub.device d JOIN hub.wg_device a ON a.device_id = d.id"
    assert scene.desk.rows(f"{kept} WHERE d.id = %s", device.id) == [("active", None)]
    assert _shown(scene, device) == (None, False)
    _removed(scene, device)
    assert _shown(scene, device) == (None, False)
    _assigned(scene, device, renewed)
    assert _shown(scene, device) == (NAME, True)


def test_starts_that_got_a_vm_are_not_listed(scene: Moves) -> None:
    """A placed run, a second ticket of its operation, and a CI check are no refused starts, while a waiting run beside
    them is listed; a run whose placement was refused before its VM started is one again."""
    session, neighbour = (scene.task(state="working")[1] for _ in range(2))
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    op = operation(scene, session)
    assert poll(scene, session, op).json()["state"] == "placed"
    assert poll(scene, session, op, 2).json()["duplicate"] is True
    ci = sized(session, 3, 1, kind="ci")
    _full(scene)
    assert scene.fleet.client(scene.short).post(PATH, json=ci).json()["state"] == "waiting"
    beside = operation(scene, neighbour)
    assert poll(scene, neighbour, beside, 4).json()["reason"] == "disk"
    assert [row["operation_id"] for row in _starts(scene)] == [beside]
    scene.desk.execute("UPDATE hub.run_placement SET state = 'refused', ended_at = created_at")
    assert sorted(row["operation_id"] for row in _starts(scene)) == sorted([op, op, beside])


def test_a_granted_start_is_not_listed(scene: Moves) -> None:
    """A start on its own device that holds a grant is not listed; the one that waits beside it is."""
    session, waiting = (scene.task(state="working")[1] for _ in range(2))
    scene.desk.execute("UPDATE hub.device SET features = '{}'")
    for device in (scene.short, scene.room):
        scene.desk.online(device, ROOMY)
    scene.desk.offline(scene.room)
    client = scene.fleet.client(scene.short)
    assert client.post(PATH, json=sized(session, 1, 1)).json()["state"] == "grant"
    _full(scene)
    scene.desk.offline(scene.room)
    assert client.post(PATH, json=sized(waiting, 2, 1)).json()["state"] == "waiting"
    assert [(row["session_id"], row["state"]) for row in _starts(scene)] == [(waiting, "waiting")]


def test_a_start_whose_grant_the_hub_cannot_rule_out_is_not_listed(scene: Moves) -> None:
    """A start on its own device without a grant time: ended without a reason it may have been granted (a grant clears
    the reason, and rows from before the column have no time), so it is not listed. One that waits, or ended with a
    reason, is; so is one whose placement tells that its VM never started. The start of `other` keeps its reason."""
    session, other = (scene.task(state="working")[1] for _ in range(2))
    _full(scene)
    client = scene.fleet.client(scene.short)
    for ticket, one in enumerate((session, other), 1):
        assert client.post(PATH, json=sized(one, ticket, 1)).json()["state"] == "waiting"

    def listed() -> dict[str, tuple[str, str | None]]:
        return {row["session_id"]: (row["state"], row["reason"]) for row in _starts(scene)}

    assert listed() == {session: ("waiting", "disk"), other: ("waiting", "disk")}
    scene.desk.execute("UPDATE hub.work_start SET closed_at = %s", scene.now())
    assert listed() == {session: ("closed", "disk"), other: ("closed", "disk")}
    scene.desk.execute("UPDATE hub.work_start SET reason = NULL, held = NULL WHERE session_id = %s", session)
    assert listed() == {other: ("closed", "disk")}
    scene.desk.execute(
        "INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib,"
        " disk_mib, state, created_at, expires_at, ended_at) SELECT %s, w.seq, w.session_id, s.task_id, w.caller,"
        " w.caller, 1, 2048, 15360, 'refused', w.created_at, w.created_at, w.created_at"
        " FROM hub.work_start w JOIN hub.session s ON s.id = w.session_id WHERE w.session_id = %s",
        new_id(),
        session,
    )
    assert listed() == {session: ("closed", None), other: ("closed", "disk")}
    scene.desk.execute("UPDATE hub.work_placement SET state = 'ended', started_at = created_at")
    assert listed() == {other: ("closed", "disk")}


# --- period, pages, workgroup ----------------------------------------------------------------------------------------


def _start(reads: Reads, session: str, at: datetime, closed: datetime | None = None) -> None:
    """A start without a VM that waited for the disk, judged by a hub from before the figures."""
    reads.execute(
        "INSERT INTO hub.work_start (session_id, caller, ticket, cpus, memory_mib, kind, created_at, expires_at,"
        " retry_at, closed_at, disk_mib, reason) VALUES (%s, %s, %s, 1, 2048, 'work', %s, %s, %s, %s, 15360, 'disk')",
        session,
        reads.scene.device.id,
        new_id().replace("-", "")[-16:],
        at,
        at + timedelta(seconds=30),
        at,
        closed,
    )


KEYS = "SELECT session_id, page_key FROM hub.work_start"


def _times(body: dict[str, Any]) -> list[str]:
    return [row["created_at"] for row in body["refused_starts"]]


def test_the_starts_of_the_workgroup_in_the_period_newest_first(reads: Reads) -> None:
    """Never a start of another workgroup, although the device that asked is the same."""
    session = reads.session(reads.task(reads.ago(days=20)), reads.ago(days=20))
    foreign = reads.session(reads.task(reads.ago(days=1), wg=reads.other_wg), reads.ago(days=1), wg=reads.other_wg)
    at = [reads.ago(days=10), reads.ago(hours=2), reads.ago(hours=1), reads.ago(seconds=1)]
    _start(reads, session, at[0], at[0] + timedelta(minutes=5))
    _start(reads, session, at[1])
    _start(reads, foreign, at[2])
    _start(reads, session, at[3])
    body = reads.ok("operations", view="refused_starts")
    assert body["workgroup_id"] == reads.wg
    assert _times(body) == [format_time(at[i]) for i in (3, 1, 0)]
    assert [(row["state"], row["ended_at"]) for row in body["refused_starts"]] == [
        ("waiting", None),
        ("lapsed", format_time(at[1] + timedelta(seconds=30))),
        ("closed", format_time(at[0] + timedelta(minutes=5))),
    ]
    week = {"since": format_time(reads.ago(days=7)), "until": format_time(reads.ago(minutes=1))}
    assert _times(reads.ok("operations", view="refused_starts", **week)) == [format_time(at[1])]


def test_the_starts_page_by_time_and_a_key_that_tells_nothing_of_others(
    reads: Reads, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Starts of the same instant are each listed once, also over a page's end and by what one request reads. A cursor
    holds the time and the random key of the last start, never its number: that counts the starts of every
    organization."""
    task, at = reads.task(reads.ago(days=2)), reads.ago(hours=3)
    *same, older = [reads.session(task, reads.ago(days=2)) for _ in range(4)]
    for session in same:
        _start(reads, session, at)
    _start(reads, older, reads.ago(hours=4))
    keys = {str(row[0]): str(row[1]) for row in reads.scene.world.rows(KEYS)}
    for scan in (views.SCAN, 1):  # with one start a request the page ends before its limit, and goes on
        monkeypatch.setattr(views, "SCAN", scan)
        size = "3" if scan == 1 else "1"
        seen, page = [], reads.ok("operations", view="refused_starts", limit=size)
        while True:
            [row] = page["refused_starts"]
            seen.append(row["session_id"])
            if page["next_before"] is None:
                break
            cursor = json.loads(b64u_decode(page["next_before"]))
            assert (set(cursor), cursor["id"]) == ({"at", "id"}, keys[row["session_id"]])
            page = reads.ok("operations", view="refused_starts", limit=size, before=page["next_before"])
        assert (sorted(seen[:3]), seen[3:]) == (sorted(same), [older])


@pytest.mark.parametrize(
    ("query", "pointer"),
    [
        ({"view": "starts"}, "/view"),
        ({"view": "refused_starts", "type": "test.run"}, "/type"),
        ({"view": "refused_starts", "state": "failed"}, "/state"),
        ({"view": "devices", "group_by": "type"}, "/group_by"),
        ({"view": "refused_starts", "before": "abc"}, "/before"),
        ({"view": "refused_starts", "before": encode_cursor(datetime(2026, 11, 20, tzinfo=UTC), "-1")}, "/before"),
        ({"view": "refused_starts", "limit": "201"}, "/limit"),
        ({"view": "refused_starts", "since": "x"}, "/since"),
    ],
)
def test_the_views_refuse_what_does_not_belong_to_them(reads: Reads, query: dict[str, str], pointer: str) -> None:
    assert reads.refused("operations", **query) == invalid(pointer)


@pytest.mark.parametrize("view", ["refused_starts", "devices"])
def test_the_views_of_a_workgroup_the_device_does_not_serve_are_not_found(reads: Reads, view: str) -> None:
    for wg in (reads.other_wg, new_id()):
        assert reads.refused("operations", wg=wg, view=view) == NOT_FOUND, wg


# --- the devices of the test VMs -------------------------------------------------------------------------------------


def test_the_devices_that_take_a_test_vm_now(scene: Moves) -> None:
    """With the switch on: a device that takes part is a target, also a full one; one that is away or announced no
    placed runs is none."""
    _full(scene)
    body = _read(scene, "devices")
    assert (body["workgroup_id"], body["own_device_only"], body["truncated"]) == (scene.desk.wg, False, False)
    found = {row["device_id"]: row for row in body["devices"]}
    assert set(found) == {scene.short.id, scene.room.id}
    assert {row["takes_test_vms"] for row in body["devices"]} == {True}
    short = found[scene.short.id]
    assert (short["vm_class"], short["online"], short["session_device"]) == ("M6", True, True)
    assert short["test_vm_cpus"] == sorted(vm_size.CLASSES["M6"].cpus)
    assert found[scene.room.id]["session_device"] is False
    scene.desk.offline(scene.room)
    away = {row["device_id"]: row for row in _read(scene, "devices")["devices"]}
    assert (away[scene.room.id]["online"], away[scene.room.id]["takes_test_vms"]) == (False, False)
    scene.desk.execute("UPDATE hub.device SET features = array_remove(features, 'run.placed')")
    assert [row["takes_test_vms"] for row in _read(scene, "devices")["devices"]] == [False, False]


def test_a_device_with_start_failures_is_a_target_beside_one_without(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A placement asks it after every other one and never leaves it out (ADR-4588), so it is a target beside `room`,
    which had no failures, and alone once `room` takes no placed runs."""
    _full(scene)
    monkeypatch.setattr(health, "failures", lambda *_args, **_more: {scene.short.id: health.FAILING_THRESHOLD})
    assert _takes(scene) == {scene.short.id: True, scene.room.id: True}
    scene.desk.execute(
        "UPDATE hub.device SET features = array_remove(features, 'run.placed') WHERE id = %s", scene.room.id
    )
    assert _takes(scene) == {scene.short.id: True, scene.room.id: False}


def test_a_cut_list_never_calls_a_failing_device_a_target(scene: Moves, monkeypatch: pytest.MonkeyPatch) -> None:
    """With start failures a device takes a run only while no other one can: a cut list does not know what the devices
    behind the cut can take, so it answers null; the whole list knows them."""
    _full(scene)
    first, last = sorted((scene.short.id, scene.room.id))
    monkeypatch.setattr(health, "failures", lambda *_args, **_more: {first: health.FAILING_THRESHOLD})
    assert _takes(scene) == {first: True, last: True}
    monkeypatch.setattr(views, "DEVICES_MAX", 1)
    assert _takes(scene) == {first: None}
    monkeypatch.setattr(health, "failures", lambda *_args, **_more: {})
    assert _takes(scene) == {first: True}


def test_a_device_without_a_class_offers_no_size_and_the_list_says_when_it_is_cut(
    scene: Moves, monkeypatch: pytest.MonkeyPatch
) -> None:
    scene.desk.execute("UPDATE hub.device SET vm_class = NULL")
    for row in _read(scene, "devices")["devices"]:
        assert (row["vm_class"], row["test_vm_cpus"], row["takes_test_vms"]) == (None, [], False)
    monkeypatch.setattr(views, "DEVICES_MAX", 1)
    cut = _read(scene, "devices")
    assert (len(cut["devices"]), cut["truncated"]) == (1, True)


# --- time ------------------------------------------------------------------------------------------------------------

STARTS = 200_000
SESSIONS = 40
CALLS = 20
PAGES = 1_200
"""At most this many visits of a page of a table or an index per request: a page looks at 51 starts, each with the
probes of its placements."""
DEVICE_PAGES = 5_000
"""The same for the view `devices` at its limit: 201 devices, each with its rows in the tables the view joins."""
_SEED = """
WITH made AS (
  INSERT INTO hub.work_start (session_id, caller, ticket, cpus, memory_mib, kind, created_at, expires_at, retry_at,
    closed_at, disk_mib, reason, operation_id, held)
  SELECT s.id, s.device_id, lpad(to_hex(i), 16, '0'), 1, 2048, CASE WHEN i %% 2 = 0 THEN 'run' ELSE 'work' END,
    at.at, at.at, at.at, at.at, 15360, 'disk', CASE WHEN i %% 2 = 0 THEN
    overlay(overlay(md5('op-' || i) placing '7' from 13 for 1) placing '8' from 17 for 1)::uuid END, %(held)s
  FROM generate_series(1, %(rows)s) i JOIN hub.session s ON s.id = (%(sessions)s::uuid[])[1 + i %% %(many)s]
    CROSS JOIN LATERAL (SELECT %(now)s - i * %(step)s AS at) at
  RETURNING seq, ticket, kind, operation_id, session_id, caller, created_at
), works AS (
  INSERT INTO hub.work_placement (id, work_start, session_id, task_id, source, target, cpus, memory_mib,
    disk_mib, state, created_at, expires_at, started_at, ended_at)
  SELECT overlay(overlay(md5('wp-' || seq) placing '7' from 13 for 1) placing '8' from 17 for 1)::uuid, seq,
    session_id, %(task)s, caller, caller, 1, 2048, 15360, 'ended', created_at, created_at, created_at, created_at
  FROM made WHERE kind = 'work' AND ('x' || ticket)::bit(64)::bigint %% 51 <> 0
)
INSERT INTO hub.run_placement (id, work_start, operation_id, session_id, task_id, source, target, cpus, memory_mib,
  disk_mib, state, created_at, expires_at, started_at, ended_at)
SELECT operation_id, seq, operation_id, session_id, %(task)s, caller, caller, 1, 2048, 15360, 'ended', created_at,
  created_at, created_at, created_at FROM made WHERE kind = 'run' AND ('x' || ticket)::bit(64)::bigint %% 50 <> 0
"""


JOINED = 60
"""The platform devices of the volume that joined the organization by themselves: excluded once it loses the access."""


def _org(connection: Any, reads: Reads) -> OrgView:
    """What the asking device sees of its organization (`agent_hub.device.access`)."""
    found = device_view(connection, reads.scene.device.id, reads.hub.config.platform_root_key).org(reads.scene.org)
    assert found is not None
    return found


def _many_devices(reads: Reads) -> PlatformLog:
    """The workgroup gets more devices than the view lists, with and without those that joined by themselves: `JOINED`
    certified platform devices whose joins stand in the organization's log, and `DEVICES_MAX` that a row assigns. All
    are online with a fresh load measurement and announced placed runs, so each may take a test VM; the log that gave
    the organization its access."""
    world, scene, log = reads.scene.world, reads.scene, PlatformLog()
    pool, now = reads.hub.pool, reads.now()
    joined = [(device, log.certify(device)) for device in (world.device("platform") for _ in range(JOINED))]
    log.add("org_platform_access", org=scene.org, granted=True)
    insert_platform_entries(pool, log.entries, now)
    reads.execute("UPDATE hub.device SET features = features || %s::text[]", [LOG_PLATFORM_JOIN, "run.placed"])
    for device, seq in joined:
        scene.draft.add("device_assign_org", device, device=device.id, platform_seq=seq)
        scene.draft.append(device)
    rows = [UUID(world.device("platform").id) for _ in range(views.DEVICES_MAX)]
    reads.execute("UPDATE hub.device SET features = features || %s::text[] WHERE id = ANY(%s)", ["run.placed"], rows)
    reads.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " SELECT %s, id, 'device', 'device', 0 FROM unnest(%s::uuid[]) id",
        scene.org,
        rows,
    )
    reads.execute(
        "INSERT INTO hub.wg_device (wg_id, device_id, assigned_seq) SELECT %s, id, 0 FROM unnest(%s::uuid[]) id",
        scene.wg,
        rows,
    )
    reads.execute(
        "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
        " SELECT device_id, 'test', %s, %s FROM hub.wg_device WHERE wg_id = %s",
        now,
        now,
        scene.wg,
    )
    reads.execute(
        "UPDATE hub.device SET load_score = 0, load_measured_at = %s"
        " WHERE id IN (SELECT device_id FROM hub.wg_device WHERE wg_id = %s)",
        now,
        scene.wg,
    )
    return log


def _access_lost(reads: Reads, log: PlatformLog) -> None:
    """The organization of `_many_devices` loses its platform access."""
    log.add("org_platform_access", org=reads.scene.org, granted=False)
    insert_platform_entries(reads.hub.pool, log.entries[-1:], reads.now(), first=len(log.entries) - 1)


@pytest.mark.timing
def test_every_request_of_the_views_answers_at_volume(
    world: World, fleet: Fleet, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    """200,000 test runs and work VMs of 40 sessions in 91 days, of which about one of 34 got no VM: a page reads its
    50 starts and ends there, however few of them it lists. The workgroup has more devices than the view lists, before
    and after its organization lost the platform access, and every call is the whole signed request. The slowest one of
    each kind is printed and judged by no test (ADR-3753); only a measuring run of the response times runs this one."""
    reads = Reads.build(world, fleet)
    log = _many_devices(reads)
    task = reads.task(reads.ago(days=92))
    sessions = [reads.session(task, reads.ago(days=92)) for _ in range(SESSIONS)]
    held = {
        "at": format_time(reads.now()),
        "reason": "disk",
        "disk": {"need_mib": 15360, "free_mib": 0},
        "memory": {"need_mib": 2048, "free_mib": None},
        "cores": {"need": 1, "device": None},
    }
    with migrated_db.admin() as admin:
        step = (reads.now() - reads.ago(days=91)) / STARTS
        seed = {"now": reads.now(), "step": step, "rows": STARTS, "task": task, "held": Jsonb(held)}
        seed |= {"sessions": sessions, "many": SESSIONS}
        admin.execute(_SEED, seed)
    quiet(migrated_db, "hub.work_start", "hub.run_placement", "hub.work_placement")
    first, last = reads.ago(days=92), reads.now() + timedelta(seconds=1)
    wg, now = UUID(reads.wg), reads.now()
    with reads.hub.pool.connection() as connection:
        org = _org(connection, reads)
        touched = pages_read(
            connection, lambda at: views.refused(at, wg, org, first, last, before=None, limit=200, now=now)
        )
        asked = reads.scene.device.id
        listing = pages_read(
            connection, lambda at: views.devices(at, wg, org, asked, placed=True, now=now, online_seconds=60)
        )
    print(f"\npages: {touched}, of the devices: {listing}")
    assert touched <= PAGES
    assert listing <= DEVICE_PAGES
    since = format_time(first)
    calls = {
        "starts": {"view": "refused_starts", "since": since, "limit": "200"},
        "starts far back": {"view": "refused_starts", "since": since, "until": format_time(reads.ago(days=80))},
        "devices": {"view": "devices"},
    }
    joined = {str(row[0]) for row in reads.scene.world.rows("SELECT device_id FROM hub.org_device")}
    assert len(joined) == JOINED
    slowest: dict[str, float] = {}
    ask = reads.timed(monkeypatch)
    for access in ("", ", access lost"):
        if access:
            _access_lost(reads, log)
        for label, query in calls.items():
            for _ in range(CALLS):
                took, body = ask("operations", **query)
                slowest[label + access] = max(slowest.get(label + access, 0.0), took)
            if label == "devices":
                listed = [row["device_id"] for row in body["devices"]]
                assert (len(listed), body["truncated"]) == (views.DEVICES_MAX, True)
                assert bool(joined & set(listed)) is not bool(access)
                assert {row["takes_test_vms"] for row in body["devices"]} == {True}
            else:
                assert 1 <= len(body["refused_starts"]) <= 3
                assert body["next_before"] is not None
    started = time.perf_counter()
    page, found, requests = reads.ok("operations", view="refused_starts", limit="200", since=since), 0, 0
    while page["next_before"] is not None and requests < CALLS:
        found, requests = found + len(page["refused_starts"]), requests + 1
        page = reads.ok("operations", view="refused_starts", limit="200", since=since, before=page["next_before"])
    print(f"{requests} pages with {found} starts:{(time.perf_counter() - started) * 1000:.0f} ms")
    print("slowest request in ms:", {label: round(value, 1) for label, value in slowest.items()})
