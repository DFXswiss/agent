"""U-HUB-monitoring (live): `metrics` frames every 15 s through the stream of HUB-07 - audiences, workgroup restriction,
freshness, frame size and the stream's filter for `monitoring=1` (03-api.md section 5; R-7.6)."""

from __future__ import annotations

import itertools
import json
import time
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from agent_hub.monitoring import read, stream
from agent_hub.monitoring.stream import FRAME_BYTES, frames_of, publish_metrics
from agent_hub.stream.bus import NOTIFY_LIMIT, encode
from agent_hub.stream.publish import MemoryPublisher, Published
from agent_hub.stream.sse import BrowserStream, StreamQuery, readable_scopes
from tests.platform.hub.conftest import contracts_registry
from tests.platform.hub.monitoring.support import Watch


def metrics(published: MemoryPublisher) -> list[Published]:
    found = [item for item in published.items() if item.frame == "metrics"]
    for item in found:
        contracts_registry().validate("ws/sse/metrics.json", dict(item.data))
    return found


def entities(items: list[Published], org: str, wg: str | None) -> set[str]:
    return {
        sample["entity_id"]
        for item in items
        if str(item.audience.id) == org and (None if item.wg_id is None else str(item.wg_id)) == wg
        for sample in item.data["samples"]
    }


def test_frames_carry_fresh_samples_to_the_orgs_that_see_them(watch: Watch, published: MemoryPublisher) -> None:
    mine, other = watch.mine, watch.other
    vm = watch.vm(watch.own, mine.default_wg)
    hidden_vm = watch.vm(watch.own, watch.hidden)
    other_vm = watch.vm(watch.shared, other.default_wg)
    pool_vm = watch.vm(watch.shared, None, "pool")
    _, session = watch.session(watch.own, mine.default_wg)
    _, other_session = watch.session(watch.shared, other.default_wg, other)
    watch.sample("device", watch.own.id, watch.own, age=40)
    watch.sample("device", watch.own.id, watch.own, age=29, cpu_ratio=2.5)
    watch.sample("device", watch.shared.id, watch.shared)
    for entity_kind, entity_id in (("vm", vm), ("vm", hidden_vm), ("vm", other_vm), ("vm", pool_vm)):
        watch.sample(entity_kind, entity_id, watch.shared if entity_id in (other_vm, pool_vm) else watch.own)
    watch.sample("session", session, watch.own)
    watch.sample("session", other_session, watch.shared)
    watch.sample("vm", "vm-ffffffff", watch.own)  # a VM without a row (reported before its vm_state)
    stale = watch.vm(watch.own, mine.default_wg)
    watch.sample("vm", stale, watch.own, age=31)

    assert publish_metrics(watch.hub.app.state.hub) == 5
    items = metrics(published)
    assert all(item.audience.kind == "org" for item in items)
    assert entities(items, mine.id, None) == {watch.own.id, watch.shared.id}
    assert entities(items, other.id, None) == {watch.shared.id}
    assert entities(items, mine.id, mine.default_wg) == {vm, session}
    assert entities(items, mine.id, watch.hidden) == {hidden_vm}
    assert entities(items, other.id, other.default_wg) == {other_vm, other_session}
    own = next(
        sample
        for item in items
        for sample in item.data["samples"]
        if sample["entity_id"] == watch.own.id and str(item.audience.id) == mine.id
    )
    assert own["sample"]["cpu_ratio"] == 2.5


def test_a_work_vm_goes_to_the_session_its_newest_sample_names(watch: Watch, published: MemoryPublisher) -> None:
    """The frames take the key of each entity's newest sample from `hub.metric_latest` (`stream.FRESH_KEYS`), read that
    sample by its key (`stream.FRESH`) and a work VM's audience from the session that sample names
    (`stream.WORKVM_AUDIENCE`), never from its older raw samples."""
    _, before = watch.session(watch.own, watch.mine.default_wg)
    _, now = watch.session(watch.own, watch.hidden)
    watch.sample("workvm", "wvm-0a1b2c3d", watch.own, age=20, session=before, net_rx_bytes=100)
    watch.sample("workvm", "wvm-0a1b2c3d", watch.own, age=5, session=now, net_rx_bytes=400)
    publish_metrics(watch.hub.app.state.hub)
    items = metrics(published)
    assert entities(items, watch.mine.id, watch.hidden) == {"wvm-0a1b2c3d"}
    assert entities(items, watch.mine.id, watch.mine.default_wg) == set()
    [sample] = [sample["sample"] for item in items for sample in item.data["samples"]]
    assert sample["net_rx_rate"] == 20.0  # the newest sample, its rate since the one before it: 300 bytes in 15 s


def test_a_run_publishes_in_slices_with_a_pause_after_each(
    watch: Watch, published: MemoryPublisher, monkeypatch: Any
) -> None:
    """The job reads and publishes `SLICE` entities at a time and pauses `YIELD` times a slice's own time after each
    slice but the last, so the requests of the process keep the core (#2155); the frames carry the same samples as one
    read of every fresh entity."""
    _, session = watch.session(watch.own, watch.mine.default_wg)
    vms = [watch.vm(watch.own, watch.mine.default_wg) for _ in range(4)]
    for vm in vms:
        watch.sample("vm", vm, watch.own)
    watch.sample("session", session, watch.own)
    context = watch.hub.app.state.hub
    with context.pool.connection() as connection:
        whole = {entity_id for _, entity_id, _ in stream.fresh_samples(connection, watch.now())}
    monkeypatch.setattr(stream, "SLICE", 2)
    # the job's clock alone (the hub's timing imports its own `time`): every slice measures exactly one second
    ticks = itertools.count()
    monkeypatch.setattr(stream, "time", SimpleNamespace(perf_counter=lambda: float(next(ticks)), sleep=time.sleep))
    pauses: list[float] = []
    count = publish_metrics(context, pauses.append)
    # five entities: slices of 2, 2 and 1, after the first two a pause of `YIELD` times the slice's own time
    assert pauses == [stream.YIELD, stream.YIELD]
    items = metrics(published)
    assert count == len(items) == 3  # one frame per slice and audience
    assert entities(items, watch.mine.id, watch.mine.default_wg) == whole == {*vms, session}


def test_a_vm_s_frame_carries_the_cpu_state_of_its_sample(watch: Watch, published: MemoryPublisher) -> None:
    """CPU-HEALTH: a live VM or work VM sample comes with the CPU state of that very sample, as the overview computes
    it, so the page never shows a new value beside an older badge; a device has none."""
    cpu: dict[str, Any] = {"cpu_busy_ratio": 0.6, "cpu_psi_some_avg10": 0.0, "cpu_probe": "ok"}
    vm = watch.vm(watch.own, watch.mine.default_wg)
    _, session = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("vm", vm, watch.own, **cpu)
    watch.sample("workvm", "wvm-0a1b2c3d", watch.own, session=session, **cpu, cpu_job_busy_ratio=0.8)
    watch.sample("device", watch.own.id, watch.own)
    publish_metrics(watch.hub.app.state.hub)
    found = {sample["entity_id"]: sample for item in metrics(published) for sample in item.data["samples"]}
    assert found[vm]["cpu_state"] == "ok"
    assert found["wvm-0a1b2c3d"]["cpu_state"] == "tight"
    assert "cpu_state" not in found[watch.own.id]


def test_frames_carry_the_rates_since_the_sample_before(watch: Watch, published: MemoryPublisher) -> None:
    """M6: a live sample carries the network rates the hub computes on read (`read.net_rates`), checked against the
    frame contract: bytes per second since the entity's sample before."""
    watch.sample("device", watch.own.id, watch.own, age=40, net_rx_bytes=1000, net_tx_bytes=1000)
    watch.sample("device", watch.own.id, watch.own, age=20, net_rx_bytes=1200, net_tx_bytes=3000)
    publish_metrics(watch.hub.app.state.hub)
    [own] = {
        str(item.audience.id): sample["sample"]
        for item in metrics(published)
        for sample in item.data["samples"]
        if sample["entity_id"] == watch.own.id and str(item.audience.id) == watch.mine.id
    }.values()
    assert (own["net_rx_rate"], own["net_tx_rate"]) == (10.0, 100.0)


MEMORY = {
    "guest_mem_total_bytes": 8 * 2**30,
    "guest_mem_available_bytes": 2**30,
    "mem_reserve_bytes": 820 * 2**20,
    "swap_total_bytes": 0,
    "mem_psi_some_avg10": 0.5,
    "mem_psi_some_avg60": 0.25,
    "mem_psi_full_avg10": None,
    "mem_psi_full_avg60": None,
    "oom_kills": 1,
    "mem_state": "full",
    "mem_alarms": ["reserve", "pressure"],
}


def test_frames_and_the_overview_carry_the_memory_inside_a_vm(watch: Watch, published: MemoryPublisher) -> None:
    """08-monitoring.md section 1.1: a VM sample with the memory inside carries it in the live frame (checked against
    the frame contract) and in the overview's `latest`; a sample without it carries none of its fields."""
    inside = watch.vm(watch.own, watch.mine.default_wg)
    plain = watch.vm(watch.own, watch.mine.default_wg)
    watch.sample("vm", inside, watch.own, memory=MEMORY)
    watch.sample("vm", plain, watch.own)
    publish_metrics(watch.hub.app.state.hub)
    found = {
        sample["entity_id"]: sample["sample"]
        for item in metrics(published)
        for sample in item.data["samples"]
        if sample["entity_kind"] == "vm"
    }
    assert {key: found[inside][key] for key in MEMORY} == MEMORY
    assert not set(MEMORY) & set(found[plain])
    with watch.hub.pool.connection() as connection:
        latest = read.latest_samples(connection, "vm", [inside, plain])
    assert {key: latest[inside][key] for key in MEMORY} == MEMORY
    assert not set(MEMORY) & set(latest[plain])


def test_the_stream_filter_lets_a_member_see_only_readable_frames(watch: Watch, published: MemoryPublisher) -> None:
    watch.sample("device", watch.own.id, watch.own)
    for wg in (watch.mine.default_wg, watch.hidden):
        watch.sample("vm", watch.vm(watch.own, wg), watch.own)
    publish_metrics(watch.hub.app.state.hub)
    items = [item for item in metrics(published) if str(item.audience.id) == watch.mine.id]
    with watch.hub.pool.connection() as connection:
        scopes = readable_scopes(connection, UUID(watch.mine.id), UUID(watch.member.id))
    assert scopes is not None

    def admitted(monitoring: bool) -> set[str | None]:
        query = StreamQuery(org=UUID(watch.mine.id), cursors={}, monitoring=monitoring)
        browser = BrowserStream(user_id=UUID(watch.member.id), query=query, scopes=scopes)
        return {None if item.wg_id is None else str(item.wg_id) for item in items if browser.admits(item)}

    assert admitted(True) == {None, watch.mine.default_wg}
    assert admitted(False) == set()


def test_frames_stay_within_one_bus_notification(watch: Watch, published: MemoryPublisher) -> None:
    sessions = [watch.session(watch.own, watch.mine.default_wg)[1] for _ in range(40)]
    for session in sessions:
        watch.sample("session", session, watch.own, state="working")
    publish_metrics(watch.hub.app.state.hub)
    items = metrics(published)
    assert len(items) > 1
    assert sorted(sample["entity_id"] for item in items for sample in item.data["samples"]) == sorted(sessions)
    for item in items:
        assert len(json.dumps(dict(item.data), separators=(",", ":"))) <= FRAME_BYTES
        assert len(encode("01930000-0000-7000-8000-000000000000", item)) <= NOTIFY_LIMIT


def test_frames_of_splits_in_order() -> None:
    items: list[dict[str, Any]] = [{"entity_id": f"{index:04d}", "pad": "x" * 30} for index in range(10)]
    single = len(json.dumps({"samples": [items[0]]}, separators=(",", ":")))
    frames = frames_of(items, limit=single + 2 * (len(json.dumps(items[0], separators=(",", ":"))) + 1))
    assert [len(frame["samples"]) for frame in frames] == [3, 3, 3, 1]
    assert [item for frame in frames for item in frame["samples"]] == items
    assert frames_of([]) == []
    assert frames_of(items[:1], limit=10) == [{"samples": items[:1]}]  # one sample is never dropped


def test_nothing_fresh_publishes_nothing(watch: Watch, published: MemoryPublisher) -> None:
    watch.sample("device", watch.own.id, watch.own, age=stream.FRESH_SECONDS)
    assert publish_metrics(watch.hub.app.state.hub) == 0
    assert metrics(published) == []
