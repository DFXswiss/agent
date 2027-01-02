"""U-HUB-outbox (task 01a298c9): the entity checks of a `metrics` item (`handlers_metrics.owners`, `check_entity`).

The set-based reads decide as reads one statement per entity do: every `metrics` item of these tests runs both inside
the real push, in the item's own transaction and before any of its writes (`Differential`), and the outcome of each
sample in body order - kept or dropped, or the first refusal that ends the item (`forbidden`, `not_found`,
`request_invalid` of its time) - must be the same. The reference (`reference_check`) reads one row per entity with the
statements of develop 6d9ffc6 and applies the session rules written out on its own, so a change of the shared rules
(`on_device`, `workvm_session_allowed`) shows here too.

Every work VM sample is checked with its own session, and a work VM stays with one device and session within an item
and across items (module docstring of `handlers_metrics`): a later sample that names another session is never stored
under it, nor recorded as a test VM. The scenarios cover valid and invalid entities, a foreign device, workgroup,
organization and session, a linked session outside the device's workgroups, unknown entities, repeats, mixed ownership
within one item, the rollback of a refused item, work VMs that change hands, a random mix over a growing store, and a
push that is in flight while another device's push claims the same work VMs.
"""

from __future__ import annotations

import random
import threading
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_hub.errors import HubError
from agent_hub.outbox import handlers_metrics, process
from agent_hub.outbox.base import ItemContext, moment
from agent_hub.outbox.bodies import MetricSample, MetricsBody
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item, new_vm, sample

Outcome = tuple[Any, ...]
Claims = dict[str, tuple[Any, str]]


def reference_check(item: ItemContext, sample: MetricSample, claims: Claims) -> bool:
    """One or two statements per entity, as develop 6d9ffc6 read them, with the rules written out here: a VM or session
    of the pushing device; a work VM session on the device, or in a workgroup the device reads with a pull-request
    link; a work VM staying with the device and session of its newest stored sample, else of its first sample here."""
    connection = item.connection
    if sample.entity_kind == "device":
        if sample.entity_id != str(item.device):
            raise HubError("forbidden")
    elif sample.entity_kind == "vm":
        row = connection.execute("SELECT device_id FROM hub.vm WHERE id = %s", (sample.entity_id,)).fetchone()
        if row is None:
            raise HubError("not_found")
        if row[0] != item.device:
            raise HubError("forbidden")
    elif sample.entity_kind == "workvm":
        assert sample.session_id is not None
        found = connection.execute(
            "SELECT wg_id, device_id, EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.session_id = s.id)"
            " FROM hub.session s WHERE s.id = %s",
            (sample.session_id,),
        ).fetchone()
        if found is None:
            raise HubError("not_found")
        if found[1] != item.device and not (item.view().reads_wg(found[0]) and found[2]):
            raise HubError("forbidden")
        if sample.entity_id not in claims:
            row = connection.execute(
                "SELECT device_id, session_id FROM hub.metric_sample WHERE entity_kind = 'workvm' AND entity_id = %s"
                " ORDER BY ts DESC LIMIT 1",
                (sample.entity_id,),
            ).fetchone()
            claims[sample.entity_id] = (item.device, sample.session_id) if row is None else (row[0], str(row[1]))
        return claims[sample.entity_id] == (item.device, sample.session_id)
    else:
        row = connection.execute("SELECT device_id FROM hub.session WHERE id = %s", (sample.entity_id,)).fetchone()
        if row is None:
            raise HubError("not_found")
        if row[0] != item.device:
            raise HubError("forbidden")
    return True


def outcomes(body: MetricsBody, check: Any) -> list[Outcome]:
    """The loop of `handlers_metrics.handle` up to its writes: per sample its kind, ID, session and whether it is kept,
    until the first refusal (its code) - each entity, for a work VM each of its sessions, checked once at its first
    sample, then the time of a kept sample."""
    claims: Claims = {}
    checked: dict[tuple[str, str, str | None], bool] = {}
    found: list[Outcome] = []
    for one in body.samples:
        key = (one.entity_kind, one.entity_id, one.session_id)
        try:
            if key not in checked:
                checked[key] = check(one, claims)
            if checked[key]:
                moment(one.ts)
        except HubError as error:
            found.append(("refused", error.code))
            return found
        found.append((*key, checked[key]))
    return found


@dataclass
class Differential:
    """Both checks over every `metrics` item the hub handles (module docstring); `gates` holds a device's items, inside
    their push's transaction and before their checks, until the second event is set, and sets the first one when an
    item arrived there (a push in flight)."""

    compared: list[list[Outcome]] = field(default_factory=list)
    gates: dict[str, tuple[threading.Event, threading.Event]] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(self, item: ItemContext, body: MetricsBody) -> handlers_metrics.Owners:
        gate = self.gates.get(str(item.device))
        if gate is not None:
            gate[0].set()
            assert gate[1].wait(30)
        reference = outcomes(body, lambda one, claims: reference_check(item, one, claims))
        known = ORIGINAL_OWNERS(item, body)
        mine = outcomes(body, lambda one, claims: handlers_metrics.check_entity(item, one, known, claims))
        assert mine == reference
        with self.lock:
            self.compared.append(mine)
        return known


ORIGINAL_OWNERS = handlers_metrics.owners


@pytest.fixture
def differential(monkeypatch: pytest.MonkeyPatch) -> Differential:
    found = Differential()
    monkeypatch.setattr(handlers_metrics, "owners", found)
    return found


def refusal(compared: list[Outcome]) -> str | None:
    return compared[-1][1] if compared and compared[-1][0] == "refused" else None


def kept(compared: list[Outcome]) -> list[bool]:
    return [entry[3] for entry in compared]


IMPOSSIBLE = "2026-02-31T00:00:00.000Z"
"""A time of the contract's form that is no date: `moment` refuses it (`request_invalid`) only for a kept sample."""
STORED = (
    "SELECT entity_id, session_id::text, count(*) FROM hub.metric_sample WHERE entity_kind = 'workvm'"
    " GROUP BY 1, 2 ORDER BY 1, 2"
)
LATEST = "SELECT entity_id, device_id::text, session_id::text FROM hub.metric_latest WHERE entity_kind = 'workvm'"


def link(outbox: Outbox, session: str) -> None:
    """A pull-request link of `session` (spec 16 section 18.6)."""
    outbox.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " SELECT wg_id, 1, %s, task_id, id, now() FROM hub.session WHERE id = %s",
        new_id().replace("-", "")[:22] + "A" * 21,
        session,
    )


def alien_session(outbox: Outbox, org: Any, device: str | None) -> str:
    """A task and a working session of another organization's default workgroup, on `device`."""
    task, session, now = new_id(), new_id(), outbox.hub.clock()
    outbox.desk.execute(
        "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
        " VALUES (%s, %s, %s, %s, 'working', %s, %s, %s)",
        task,
        org.id,
        org.default_wg,
        org.founder.id,
        now,
        now,
        now,
    )
    outbox.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, 0, 'working', %s)",
        session,
        task,
        org.id,
        org.default_wg,
        org.founder.id,
        device,
        now,
    )
    return session


def test_valid_mixed_items_are_kept(outbox: Outbox, differential: Differential) -> None:
    _task, session = outbox.session()
    vm = new_vm()
    assert outbox.statuses(outbox.vm(1, vm)) == [(1, "ok", None)]
    samples = [
        sample("device", outbox.device.id, outbox.now(-2)),
        sample("vm", vm, outbox.now(-2)),
        sample("session", session, outbox.now(-2)),
        *[sample("workvm", f"wvm-0000{index:04x}", outbox.now(-2), session_id=session) for index in range(50)],
        sample("workvm", "wvm-00000001", outbox.now(-1), session_id=session),  # a repeat, later
        sample("vm", vm, outbox.now(-1)),  # a repeat
        sample("device", outbox.device.id, outbox.now(-2)),  # the same key twice: stored once
    ]
    assert outbox.statuses(item(2, "metrics", {"samples": samples})) == [(2, "ok", None)]
    assert differential.compared[-1] == [
        (one["entity_kind"], one["entity_id"], one.get("session_id"), True) for one in samples
    ]
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample") == [(len(samples) - 1,)]


def test_refusals_and_their_order(outbox: Outbox, differential: Differential) -> None:
    other, scene = outbox.scene.other_device, outbox.scene
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    _task, outside = scene.start_session(other, wg=scene.draft.default_wg)
    _task, unplaced = scene.start_session(wg=scene.draft.default_wg, placed=False)
    own_vm, foreign_vm = new_vm(), new_vm()
    assert outbox.statuses(outbox.vm(1, own_vm)) == [(1, "ok", None)]
    assert outbox.statuses(outbox.vm(1, foreign_vm), device=other) == [(1, "ok", None)]
    # sessions of another organization (cross-org): one on the other device, one on the pushing device
    alien_org = scene.world.public_org()
    alien_on_other, alien_here = alien_session(outbox, alien_org, other.id), alien_session(outbox, alien_org, None)
    outbox.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", outbox.device.id, alien_here)
    # linked sessions in workgroups the pushing device is not assigned to: the link alone admits nothing
    _task, outside_linked = scene.start_session(other, wg=scene.draft.default_wg)
    alien_linked = alien_session(outbox, alien_org, other.id)
    link(outbox, outside_linked)
    link(outbox, alien_linked)
    ts = outbox.now()
    good = sample("device", outbox.device.id, ts)
    cases: list[tuple[list[dict[str, Any]], str | None]] = [
        ([good, sample("device", other.id, ts)], "forbidden"),
        ([good, sample("vm", new_vm(), ts)], "not_found"),
        ([good, sample("vm", foreign_vm, ts)], "forbidden"),
        ([good, sample("session", new_id(), ts)], "not_found"),
        ([good, sample("session", foreign, ts)], "forbidden"),
        ([good, sample("session", unplaced, ts)], "forbidden"),
        ([good, sample("workvm", "wvm-0000aa01", ts, session_id=new_id())], "not_found"),
        ([good, sample("workvm", "wvm-0000aa02", ts, session_id=outside)], "forbidden"),
        ([good, sample("workvm", "wvm-0000aa03", ts, session_id=unplaced)], "forbidden"),
        ([good, sample("workvm", "wvm-0000aa04", ts, session_id=foreign)], "forbidden"),  # no pull request
        ([good, sample("workvm", "wvm-0000aa05", ts, session_id=alien_on_other)], "forbidden"),  # another org
        ([good, sample("workvm", "wvm-0000aa0a", ts, session_id=outside_linked)], "forbidden"),  # linked, other wg
        ([good, sample("workvm", "wvm-0000aa0b", ts, session_id=alien_linked)], "forbidden"),  # linked, other org
        ([good, sample("session", alien_on_other, ts)], "forbidden"),  # another org
        # the first failing sample decides, whatever comes after it
        ([sample("vm", foreign_vm, ts), sample("vm", new_vm(), ts)], "forbidden"),
        ([sample("vm", new_vm(), ts), sample("vm", foreign_vm, ts)], "not_found"),
        ([sample("session", foreign, ts), sample("workvm", "wvm-0000aa06", ts, session_id=new_id())], "forbidden"),
        ([sample("workvm", "wvm-0000aa07", ts, session_id=new_id()), sample("session", foreign, ts)], "not_found"),
        ([sample("session", mine, IMPOSSIBLE), sample("vm", foreign_vm, ts)], "request_invalid"),
        ([sample("vm", foreign_vm, ts), sample("session", mine, IMPOSSIBLE)], "forbidden"),
        ([good, sample("device", outbox.device.id, IMPOSSIBLE)], "request_invalid"),
        # an entity whose first sample is refused never reaches its later, valid repeat
        ([sample("workvm", "wvm-0000aa08", ts, session_id=outside), sample("vm", own_vm, ts)], "forbidden"),
    ]
    for seq, (samples, error) in enumerate(cases, 2):
        before = len(differential.compared)
        response = outbox.push(item(seq, "metrics", {"samples": samples}), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": error}], seq
        # the handler decided, not the body's parser. Its checks wrote nothing, so the item is refused in the one run of
        # its part (rule 3)
        assert [refusal(found) for found in differential.compared[before:]] == [error], seq
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample") == [(0,)]
    # a session of another organization that runs on the pushing device is the device's own
    here = [sample("session", alien_here, ts), sample("workvm", "wvm-0000aa09", ts, session_id=alien_here)]
    assert outbox.statuses(item(len(cases) + 2, "metrics", {"samples": here})) == [(len(cases) + 2, "ok", None)]
    assert kept(differential.compared[-1]) == [True, True]


def test_every_sample_of_a_work_vm_is_checked_with_its_own_session(outbox: Outbox, differential: Differential) -> None:
    """The regression of the ownership mismatch: a later sample of a work VM in the same item that names another
    session is checked with that session - an unknown or foreign one refuses the item and rolls all of it back, one of
    the device's own is dropped - and is never stored, kept as newest or recorded as a test VM under it."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, second = outbox.session()
    _task, foreign = outbox.session(other)
    alien = alien_session(outbox, outbox.scene.world.public_org(), other.id)
    wvm = "wvm-0000ee01"

    def first(ts: float = 0) -> dict[str, Any]:
        return sample("workvm", wvm, outbox.now(ts), session_id=mine, cpus=2, purpose="ci")

    refused = [
        ([first(), sample("workvm", wvm, outbox.now(1), session_id=new_id(), purpose="ci")], "not_found"),
        ([first(), sample("workvm", wvm, outbox.now(1), session_id=foreign, purpose="ci")], "forbidden"),
        ([first(), sample("workvm", wvm, outbox.now(1), session_id=alien, purpose="ci")], "forbidden"),
    ]
    for seq, (samples, error) in enumerate(refused, 1):
        response = outbox.push(item(seq, "metrics", {"samples": samples}), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": error}], seq
        assert kept(differential.compared[-1][:1]) == [True]
        assert refusal(differential.compared[-1]) == error
    # rollback: the refused items wrote nothing, also not their first, valid sample
    for table in ("metric_sample", "metric_latest", "test_vm"):
        assert outbox.desk.rows(f"SELECT count(*) FROM hub.{table}") == [(0,)], table
    # mixed ownership within one item: the work VM stays with its first sample's session; repeats of each pair keep
    # their first decision
    mixed = [
        first(0),
        sample("workvm", wvm, outbox.now(1), session_id=second, purpose="test_run"),
        first(2),
        sample("workvm", wvm, outbox.now(3), session_id=second, purpose="test_run"),
        sample("workvm", "wvm-0000ee02", outbox.now(0), session_id=second),  # another work VM of `second`
    ]
    seq = len(refused) + 1
    assert outbox.statuses(item(seq, "metrics", {"samples": mixed})) == [(seq, "ok", None)]
    assert kept(differential.compared[-1]) == [True, False, True, False, True]
    assert outbox.desk.rows(STORED) == [(wvm, mine, 2), ("wvm-0000ee02", second, 1)]
    assert sorted(outbox.desk.rows(LATEST)) == [
        (wvm, outbox.device.id, mine),
        ("wvm-0000ee02", outbox.device.id, second),
    ]
    assert outbox.desk.rows("SELECT vm_id, session_id::text, purpose FROM hub.test_vm") == [(wvm, mine, "ci")]
    # the next item: the stored owner decides, whichever session comes first in it
    seq += 1
    later = [
        sample("workvm", wvm, outbox.now(5), session_id=second, purpose="test_run"),
        sample("workvm", wvm, outbox.now(6), session_id=mine, purpose="ci"),
    ]
    assert outbox.statuses(item(seq, "metrics", {"samples": later})) == [(seq, "ok", None)]
    assert kept(differential.compared[-1]) == [False, True]
    assert outbox.desk.rows(STORED)[0] == (wvm, mine, 3)
    assert outbox.desk.rows("SELECT count(*) FROM hub.test_vm") == [(1,)]


def test_work_vms_of_another_device_or_session_are_dropped(outbox: Outbox, differential: Differential) -> None:
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, second = outbox.session()
    _task, linked = outbox.session(other)
    link(outbox, linked)
    ts = outbox.now(-5)
    first = [
        sample("workvm", "wvm-0000bb01", ts, session_id=mine),
        sample("workvm", "wvm-0000bb02", ts, session_id=second),
        sample("workvm", "wvm-0000bb03", ts, session_id=linked),  # a CI VM of the linked session
    ]
    assert outbox.statuses(item(1, "metrics", {"samples": first})) == [(1, "ok", None)]
    later = outbox.now()
    swapped = [
        sample("workvm", "wvm-0000bb01", later, session_id=second),  # another session: dropped
        sample("workvm", "wvm-0000bb02", later, session_id=second),  # kept
        sample("workvm", "wvm-0000bb03", later, session_id=mine),  # another session: dropped
        sample("workvm", "wvm-0000bb04", later, session_id=mine),  # new: kept
        sample("workvm", "wvm-0000bb04", outbox.now(1), session_id=second),  # same new VM, other session: dropped
    ]
    assert outbox.statuses(item(2, "metrics", {"samples": swapped})) == [(2, "ok", None)]
    assert kept(differential.compared[-1]) == [False, True, False, True, False]
    # the other device cannot write into this device's work VM even with its own session
    stolen = [sample("workvm", "wvm-0000bb02", outbox.now(2), session_id=linked), sample("device", other.id, later)]
    assert outbox.statuses(item(1, "metrics", {"samples": stolen}), device=other) == [(1, "ok", None)]
    assert kept(differential.compared[-1]) == [False, True]
    assert outbox.desk.rows(STORED) == [
        ("wvm-0000bb01", mine, 1),
        ("wvm-0000bb02", second, 2),
        ("wvm-0000bb03", linked, 1),
        ("wvm-0000bb04", mine, 1),
    ]


def test_random_items_decide_as_the_reference(outbox: Outbox, differential: Differential) -> None:
    """200 items drawn from a pool of valid and invalid entities over a store that grows with every kept item, mixed
    sessions of one work VM within an item included."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, second = outbox.session()
    _task, foreign = outbox.session(other)
    own_vm, foreign_vm = new_vm(), new_vm()
    assert outbox.statuses(outbox.vm(1, own_vm)) == [(1, "ok", None)]
    assert outbox.statuses(outbox.vm(1, foreign_vm), device=other) == [(1, "ok", None)]
    pick = random.Random(1912)
    sessions = [mine, second, foreign, new_id()]
    workvms = [f"wvm-0000cc{index:02x}" for index in range(12)]
    results: dict[str, int] = {}
    drops = 0
    seqs = {outbox.device.id: 1, other.id: 1}
    for _ in range(200):
        pusher = outbox.device if pick.random() < 0.8 else other
        samples = []
        for _ in range(pick.randint(1, 12)):
            ts = outbox.now(pick.randint(-60, 0))
            kind = pick.choice(["device", "vm", "session", "workvm", "workvm", "workvm"])
            if kind == "device":
                samples.append(sample("device", pick.choice([outbox.device.id, outbox.device.id, other.id]), ts))
            elif kind == "vm":
                samples.append(sample("vm", pick.choice([own_vm, own_vm, foreign_vm, new_vm()]), ts))
            elif kind == "session":
                samples.append(sample("session", pick.choice([mine, mine, foreign]), ts))
            else:
                session = pick.choice(sessions[:3] * 3 + sessions[3:])
                samples.append(sample("workvm", pick.choice(workvms), ts, session_id=session))
        seqs[pusher.id] += 1
        (status,) = outbox.statuses(item(seqs[pusher.id], "metrics", {"samples": samples}), device=pusher)
        results[status[2] or status[1]] = results.get(status[2] or status[1], 0) + 1
        drops += status[1] == "ok" and not all(kept(differential.compared[-1]))
    assert len(differential.compared) >= 200
    assert set(results) == {"ok", "forbidden", "not_found"}, results  # every branch was taken
    assert drops > 0  # some kept items dropped a work VM's samples


def test_a_push_in_flight_while_another_device_claims_its_work_vms(
    outbox: Outbox, differential: Differential, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other device's push is in flight (its request is taken, its checks wait) while this device's push of the
    first samples of the same 40 new work VMs commits; the held push then checks against that commit: both versions
    drop all its samples, and every work VM keeps this device's series. The push's lock of its work VMs
    (`process.CLAIM`) is taken away here, else the held push would hold it (`test_metrics_claims.py` covers it)."""
    monkeypatch.setattr(process, "CLAIM", "SELECT id FROM unnest(%s::text[]) AS id WHERE false")
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    arrived, release = differential.gates[other.id] = (threading.Event(), threading.Event())
    held: dict[str, Any] = {}

    def late() -> None:
        samples = [sample("workvm", f"wvm-0000dd{i:02x}", outbox.now(1), session_id=foreign) for i in range(40)]
        held["statuses"] = outbox.statuses(item(1, "metrics", {"samples": samples}), device=other)

    thread = threading.Thread(target=late)
    thread.start()
    assert arrived.wait(30)  # the other device's item is in its push's transaction, before its checks
    samples = [sample("workvm", f"wvm-0000dd{i:02x}", outbox.now(), session_id=mine) for i in range(40)]
    assert outbox.statuses(item(1, "metrics", {"samples": samples})) == [(1, "ok", None)]
    assert len(differential.compared) == 1
    assert kept(differential.compared[0]) == [True] * 40  # committed first
    release.set()
    thread.join(60)
    assert held["statuses"] == [(1, "ok", None)]
    assert len(differential.compared) == 2
    assert kept(differential.compared[1]) == [False] * 40  # the held push checked after that commit
    assert outbox.desk.rows("SELECT DISTINCT device_id::text, session_id::text FROM hub.metric_sample") == [
        (outbox.device.id, mine)
    ]
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_latest WHERE device_id = %s", other.id) == [(0,)]
