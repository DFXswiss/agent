"""U-HUB-outbox (task 01a298c9): the set-based entity checks of a `metrics` item (`handlers_metrics.owners` and
`check_entity`) decide exactly as the checks one statement per entity did (develop 6d9ffc6, `reference_check` below).

Every `metrics` item of these tests runs both inside the real push, in the item's own transaction and before any of
its writes (`Differential`): the outcome of each sample in body order - kept or dropped, or the first refusal that
ends the item (`forbidden`, `not_found`, `request_invalid` of its time) - must be the same. The scenarios cover valid
and invalid entities, a foreign device, workgroup, organization and session, unknown entities, repeats, the work VM
that changes hands, a random mix over a growing store, and pushes of two devices racing for one work VM.
"""

from __future__ import annotations

import random
import threading
from dataclasses import dataclass, field
from typing import Any

import pytest

from agent_hub.errors import HubError
from agent_hub.outbox import handlers_metrics
from agent_hub.outbox.base import ItemContext, moment, session_on_device
from agent_hub.outbox.bodies import MetricSample, MetricsBody
from agent_hub.outbox.handlers_metrics import session_of_workvm
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item, new_vm, sample

Outcome = tuple[Any, ...]


def reference_check(item: ItemContext, sample: MetricSample) -> bool:
    """`check_entity` of develop 6d9ffc6, unchanged: one or two statements per entity."""
    if sample.entity_kind == "device":
        if sample.entity_id != str(item.device):
            raise HubError("forbidden")
    elif sample.entity_kind == "vm":
        row = item.connection.execute("SELECT device_id FROM hub.vm WHERE id = %s", (sample.entity_id,)).fetchone()
        if row is None:
            raise HubError("not_found")
        if row[0] != item.device:
            raise HubError("forbidden")
    elif sample.entity_kind == "workvm":
        assert sample.session_id is not None
        session_of_workvm(item, sample.session_id)
        row = item.connection.execute(
            "SELECT device_id, session_id FROM hub.metric_sample WHERE entity_kind = 'workvm' AND entity_id = %s"
            " ORDER BY ts DESC LIMIT 1",
            (sample.entity_id,),
        ).fetchone()
        return row is None or (row[0] == item.device and str(row[1]) == sample.session_id)
    else:
        session_on_device(item, sample.entity_id)
    return True


def outcomes(body: MetricsBody, check: Any) -> list[Outcome]:
    """The loop of `handlers_metrics.handle` up to its writes: per sample its key and whether it is kept, until the
    first refusal (its code) - the entity checked once, at its first sample, then the time of a kept sample."""
    checked: dict[tuple[str, str], bool] = {}
    found: list[Outcome] = []
    for one in body.samples:
        key = (one.entity_kind, one.entity_id)
        try:
            if key not in checked:
                checked[key] = check(one)
            if checked[key]:
                moment(one.ts)
        except HubError as error:
            found.append(("refused", error.code))
            return found
        found.append((*key, checked[key]))
    return found


@dataclass
class Differential:
    """Both checks over every `metrics` item the hub handles (module docstring)."""

    compared: list[list[Outcome]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(self, item: ItemContext, body: MetricsBody) -> handlers_metrics.Owners:
        reference = outcomes(body, lambda one: reference_check(item, one))
        known = ORIGINAL_OWNERS(item, body)
        mine = outcomes(body, lambda one: handlers_metrics.check_entity(item, one, known))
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


IMPOSSIBLE = "2026-02-31T00:00:00.000Z"
"""A time of the contract's form that is no date: `moment` refuses it (`request_invalid`) only for a kept sample."""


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


def test_valid_mixed_items_are_kept_as_before(outbox: Outbox, differential: Differential) -> None:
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
        (one["entity_kind"], one["entity_id"], True) for one in samples
    ]  # every sample kept
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample") == [(len(samples) - 1,)]


def test_refusals_and_their_order_are_as_before(outbox: Outbox, differential: Differential) -> None:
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
        assert len(differential.compared) == before + 1, seq  # the handler decided, not the body's parser
        assert refusal(differential.compared[-1]) == error, seq
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample") == [(0,)]
    # a session of another organization that runs on the pushing device is the device's own, as before
    here = [sample("session", alien_here, ts), sample("workvm", "wvm-0000aa09", ts, session_id=alien_here)]
    assert outbox.statuses(item(len(cases) + 2, "metrics", {"samples": here})) == [(len(cases) + 2, "ok", None)]
    assert differential.compared[-1] == [("session", alien_here, True), ("workvm", "wvm-0000aa09", True)]


def test_work_vms_of_another_device_or_session_are_dropped_as_before(
    outbox: Outbox, differential: Differential
) -> None:
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, second = outbox.session()
    _task, linked = outbox.session(other)
    outbox.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " SELECT wg_id, 1, %s, task_id, id, now() FROM hub.session WHERE id = %s",
        "B" * 43,
        linked,
    )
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
        sample("workvm", "wvm-0000bb04", outbox.now(1), session_id=second),  # same VM, other session: first decides
    ]
    assert outbox.statuses(item(2, "metrics", {"samples": swapped})) == [(2, "ok", None)]
    assert [entry[2] for entry in differential.compared[-1]] == [False, True, False, True, True]
    # the other device cannot write into this device's work VM even with its own session
    stolen = [sample("workvm", "wvm-0000bb02", outbox.now(2), session_id=linked), sample("device", other.id, later)]
    assert outbox.statuses(item(1, "metrics", {"samples": stolen}), device=other) == [(1, "ok", None)]
    assert [entry[2] for entry in differential.compared[-1]] == [False, True]
    assert outbox.desk.rows(
        "SELECT entity_id, count(*) FROM hub.metric_sample WHERE entity_kind = 'workvm' GROUP BY 1 ORDER BY 1"
    ) == [("wvm-0000bb01", 1), ("wvm-0000bb02", 2), ("wvm-0000bb03", 1), ("wvm-0000bb04", 2)]


def test_random_items_decide_as_before(outbox: Outbox, differential: Differential) -> None:
    """200 items drawn from a pool of valid and invalid entities over a store that grows with every kept item."""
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
    assert len(differential.compared) >= 200
    assert set(results) == {"ok", "forbidden", "not_found"}, results  # every branch was taken


KEYS = "SELECT count(DISTINCT (entity_id, ts)) FROM hub.metric_sample WHERE entity_kind = 'workvm'"


def test_two_devices_racing_for_one_work_vm(outbox: Outbox, differential: Differential) -> None:
    """Both devices push the first samples of the same new work VM ID at once, each with its own session; each item
    decides as the reference does in its own transaction, and every stored sample is its pusher's own."""
    other = outbox.scene.other_device
    _task, mine = outbox.session()
    _task, foreign = outbox.session(other)
    statuses: dict[str, Any] = {}
    start = threading.Barrier(2)

    def push(device: Any, session: str) -> None:
        start.wait()
        samples = [sample("workvm", f"wvm-0000dd{index:02x}", outbox.now(), session_id=session) for index in range(40)]
        statuses[device.id] = outbox.statuses(item(1, "metrics", {"samples": samples}), device=device)

    threads = [threading.Thread(target=push, args=pair) for pair in ((outbox.device, mine), (other, foreign))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert statuses == {outbox.device.id: [(1, "ok", None)], other.id: [(1, "ok", None)]}
    assert len(differential.compared) == 2
    # every stored sample is its pusher's own pair (no device wrote with another's session), one row per key
    rows = outbox.desk.rows(
        "SELECT device_id::text, session_id::text, count(*) FROM hub.metric_sample WHERE entity_kind = 'workvm'"
        " GROUP BY 1, 2"
    )
    assert {row[:2] for row in rows} <= {(outbox.device.id, mine), (other.id, foreign)}
    keys = outbox.desk.rows(KEYS)
    assert sum(row[2] for row in rows) == keys[0][0]
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_latest WHERE entity_kind = 'workvm'") == [(40,)]
    # once stored, the loser of the next round is dropped as before
    later = [sample("workvm", "wvm-0000dd00", outbox.now(5), session_id=foreign)]
    assert outbox.statuses(item(2, "metrics", {"samples": later}), device=other) == [(2, "ok", None)]
