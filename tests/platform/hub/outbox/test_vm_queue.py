"""U-HUB-outbox (VM-QUEUE): a device sample carries the device's VM start queue; the hub keeps the newest queue of
each device (`hub.device_vm_queue`, an older sample never replaces it) and serves it with its age
(`agent_hub.monitoring.vm_queue.queues`). A device that never reported a queue is absent - "not available", never an
empty queue (08-monitoring.md section 4.2)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.monitoring import vm_queue
from tests.platform.hub.outbox.support import NOT_CONTRACT, Outbox, item, sample

TASK = "01930014-0000-7000-8000-0000000000a1"


def queue(*entries: dict[str, Any], work: int | None = None, session: int = 0) -> dict[str, Any]:
    counted = sum(1 for entry in entries if entry["kind"] == "work") if work is None else work
    return {"counts": {"session": session, "work": counted, "ci": 0}, "entries": list(entries)}


def entry(since: str, **values: Any) -> dict[str, Any]:
    found = {
        "kind": "work",
        "task_id": TASK,
        "memory_mib": 8192,
        "cpus": 4,
        "since": since,
        "reason": "memory",
        "hold": False,
    }
    found.update(values)
    return found


def stored(outbox: Outbox) -> list[tuple[Any, ...]]:
    return outbox.desk.rows("SELECT device_id::text, ts, counts, entries FROM hub.device_vm_queue ORDER BY device_id")


def read(outbox: Outbox, *devices: str, ahead: float = 0) -> dict[UUID, dict[str, Any]]:
    now = outbox.hub.clock() + timedelta(seconds=ahead)
    with outbox.hub.pool.connection() as connection:
        return vm_queue.queues(connection, [UUID(device) for device in devices], now)


def test_the_newest_queue_of_the_item_is_kept_and_read_with_its_age(outbox: Outbox) -> None:
    device = outbox.device.id
    older = sample("device", device, outbox.now(-10), vm_queue=queue(entry(outbox.now(-70))))
    newer = sample(
        "device",
        device,
        outbox.now(),
        vm_queue=queue(entry(outbox.now(-80)), entry(outbox.now(-5), task_id=None, cpus=None, reason=None)),
    )
    plain = sample("device", device, outbox.now(-5))  # a sample without a queue changes nothing
    assert outbox.statuses(item(1, "metrics", {"samples": [newer, older, plain]})) == [(1, "ok", None)]
    [(device_id, _ts, counts, entries)] = stored(outbox)
    assert (device_id, counts, entries) == (device, newer["vm_queue"]["counts"], newer["vm_queue"]["entries"])

    found = read(outbox, device, outbox.scene.other_device.id)
    assert list(found) == [UUID(device)]  # the other device reported none: absent, never an empty queue
    assert found[UUID(device)] == {
        "ts": newer["ts"],
        "stale": False,
        # the hub's moment of staleness (60 s after the sample), which the web compares with its own clock
        "stale_at": format_time(parse_time(newer["ts"]) + timedelta(seconds=60)),
        "counts": newer["vm_queue"]["counts"],
        "entries": newer["vm_queue"]["entries"],
    }
    assert read(outbox, device, ahead=61)[UUID(device)]["stale"] is True
    assert read(outbox) == {}


def test_a_later_item_replaces_the_queue_and_an_older_one_does_not(outbox: Outbox) -> None:
    device = outbox.device.id
    first = sample("device", device, outbox.now(), vm_queue=queue(entry(outbox.now(-30))))
    assert outbox.statuses(item(1, "metrics", {"samples": [first]})) == [(1, "ok", None)]
    late = sample("device", device, outbox.now(-20), vm_queue=queue())  # sent late, measured earlier
    assert outbox.statuses(item(2, "metrics", {"samples": [late]})) == [(2, "ok", None)]
    assert stored(outbox)[0][3] == first["vm_queue"]["entries"]
    empty = sample("device", device, outbox.now(15), vm_queue=queue())
    assert outbox.statuses(item(3, "metrics", {"samples": [empty]})) == [(3, "ok", None)]
    assert stored(outbox)[0][2:] == ({"session": 0, "work": 0, "ci": 0}, [])
    assert read(outbox, device)[UUID(device)]["entries"] == []  # reported empty: "keine Wartenden"


def test_a_replaced_queue_is_kept(outbox: Outbox) -> None:
    """Rule E-66: a newer sample replaces the queue (`QUEUE`, ON CONFLICT DO UPDATE); the replaced queue stays in
    `hub.row_history` (scope: the device) and the reader serves the newer one."""
    device = outbox.device.id
    first = sample("device", device, outbox.now(), vm_queue=queue(entry(outbox.now(-30))))
    assert outbox.statuses(item(1, "metrics", {"samples": [first]})) == [(1, "ok", None)]
    newer = sample("device", device, outbox.now(15), vm_queue=queue())
    assert outbox.statuses(item(2, "metrics", {"samples": [newer]})) == [(2, "ok", None)]
    assert read(outbox, device)[UUID(device)]["entries"] == []
    kept = outbox.desk.rows(
        "SELECT op, row_key, old_values -> 'entries', old_values -> 'counts', sel_kind, sel_id::text"
        " FROM hub.row_history WHERE table_name = 'device_vm_queue' ORDER BY id"
    )
    assert kept == [
        ("update", {"device_id": device}, first["vm_queue"]["entries"], first["vm_queue"]["counts"], "device", device)
    ]


def kept_versions(outbox: Outbox) -> list[tuple[Any, ...]]:
    return outbox.desk.rows(
        "SELECT old_values -> 'entries', old_values -> 'counts' FROM hub.row_history"
        " WHERE table_name = 'device_vm_queue' ORDER BY changed_at"
    )


def shifted(text: str, milliseconds: int) -> str:
    return format_time(parse_time(text) + timedelta(milliseconds=milliseconds))


def test_the_same_queue_again_moves_its_time_and_keeps_no_version(outbox: Outbox) -> None:
    """Task 01a2699c: a device reports its queue every 15 s. The same queue again - also with each `since` a few
    milliseconds off, as a runner before the fix derived it anew from two clocks at every sample - keeps the stored
    entries and writes no `hub.row_history` row; the queue's time still moves, so the readers see it fresh."""
    device = outbox.device.id
    since, held = outbox.now(-90), outbox.now(-30)
    first = queue(entry(since), entry(held, task_id=None, reason=None, hold=True))
    jittered = queue(entry(shifted(since, 7)), entry(shifted(held, -999), task_id=None, reason=None, hold=True))
    samples = [
        sample("device", device, outbox.now(), vm_queue=first),
        sample("device", device, outbox.now(15), vm_queue=first),  # the same bytes
        sample("device", device, outbox.now(30), vm_queue=jittered),  # each since less than a second off
    ]
    for seq, reported in enumerate(samples, 1):
        assert outbox.statuses(item(seq, "metrics", {"samples": [reported]})) == [(seq, "ok", None)]
    [(_device, ts, counts, entries)] = stored(outbox)
    assert (format_time(ts), counts, entries) == (samples[-1]["ts"], first["counts"], first["entries"])
    assert kept_versions(outbox) == []


def test_a_queue_that_changed_keeps_the_replaced_one(outbox: Outbox) -> None:
    """A `since` a second or more away - later or earlier - is another wait (a new hold of the same task), and another
    reason, another request or another order is another queue, in any entry, not only the first: each replaces the
    stored entries and keeps them in `row_history`."""
    device = outbox.device.id
    since, held = outbox.now(-90), outbox.now(-30)
    other_task = "01930014-0000-7000-8000-0000000000a2"
    first = queue(entry(since), entry(held, task_id=None))
    later = queue(entry(shifted(since, 1000)), entry(held, task_id=None))
    other_reason = queue(entry(shifted(since, 1000), reason="cpu"), entry(held, task_id=None))
    earlier = queue(entry(since, reason="cpu"), entry(held, task_id=None))  # 1 s before the stored since
    second_later = queue(entry(since, reason="cpu"), entry(shifted(held, 1000), task_id=None))  # only the 2nd entry
    second_other = queue(entry(since, reason="cpu"), entry(shifted(held, 1000), task_id=other_task))
    queues = (first, later, other_reason, earlier, second_later, second_other)
    for seq, reported in enumerate(queues, 1):
        pushed = sample("device", device, outbox.now(15 * seq), vm_queue=reported)
        assert outbox.statuses(item(seq, "metrics", {"samples": [pushed]})) == [(seq, "ok", None)]
    assert stored(outbox)[0][3] == second_other["entries"]
    assert [found for found, _counts in kept_versions(outbox)] == [each["entries"] for each in queues[:-1]]


def test_a_since_that_is_no_real_date_never_refuses_the_items_after_it(outbox: Outbox) -> None:
    """Review 2 of #1021: a `since` of the contract's form that is no real date (02-31) is stored as it came; the
    comparison with the next sample reads it tolerantly, so the later items of the device are accepted with all their
    samples, the reported entries are stored and the replaced ones kept - also when the unreadable one is reported."""
    device = outbox.device.id
    impossible = "2026-02-31T00:00:00.000Z"
    since = outbox.now(-90)
    queues = (queue(entry(impossible)), queue(entry(since)), queue(entry(since)), queue(entry(impossible)))
    for seq, reported in enumerate(queues, 1):
        pushed = sample("device", device, outbox.now(15 * seq), vm_queue=reported)
        assert outbox.statuses(item(seq, "metrics", {"samples": [pushed]})) == [(seq, "ok", None)]
    assert stored(outbox)[0][3] == queues[-1]["entries"]
    assert [found for found, _counts in kept_versions(outbox)] == [queues[0]["entries"], queues[2]["entries"]]


def test_only_a_device_sample_carries_a_queue_and_its_shape_is_closed(outbox: Outbox) -> None:
    _task, session = outbox.session()
    ts = outbox.now()
    device = outbox.device.id
    cases = [
        sample("session", session, ts, vm_queue=queue()),  # not a device sample
        sample("device", device, ts, vm_queue={"entries": []}),  # no counts
        sample("device", device, ts, vm_queue=queue(entry(ts, reason="slot"))),  # not a reason of the admission
        sample("device", device, ts, vm_queue=queue(entry(ts, kind="pool"))),
        sample("device", device, ts, vm_queue=queue(entry(ts, cpus=0))),
        sample("device", device, ts, vm_queue=queue(entry(ts, extra=1))),
        sample("device", device, ts, vm_queue=queue(entry(ts, hold=None))),  # whether it is a hold is always said
        sample("device", device, ts, vm_queue=queue(*[entry(ts)] * 101)),  # more than 100 entries
    ]
    for seq, bad in enumerate(cases, 1):
        response = outbox.push(item(seq, "metrics", {"samples": [bad]}), extensions=NOT_CONTRACT)
        assert response.json()["results"] == [{"origin_seq": seq, "status": "rejected", "error": "request_invalid"}]
    assert stored(outbox) == []


def test_a_queue_of_another_device_is_refused(outbox: Outbox) -> None:
    other = outbox.scene.other_device.id
    foreign = sample("device", other, outbox.now(), vm_queue=queue(entry(outbox.now())))
    assert outbox.statuses(item(1, "metrics", {"samples": [foreign]})) == [(1, "rejected", "forbidden")]
    assert stored(outbox) == []
