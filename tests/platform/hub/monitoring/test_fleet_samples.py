"""U-HUB-fleet (samples, rule E-87): the platform overview carries each newest sample as JSON text the database writes
(`fleet.fragment_sql`), byte for byte what `json.dumps` of `agent_hub.monitoring.read.sample_json` writes; where the
database writes none (`fleet.FLOAT_SQL`), the hub writes the sample itself; the whole answer is the same bytes either
way, and a new column of the sample fails here until the database writes it as well. Every read runs the same statements
and shows the newest samples; the response time at a large fleet is measured by `test_fleet_timing.py`."""

from __future__ import annotations

import itertools
import json
import queue
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.capacity import starts
from agent_hub.events import ordered, paging, views
from agent_hub.health import restarts
from agent_hub.monitoring import read
from agent_hub.platform import fleet, fleet_pages, fleet_state, fleet_store, routes
from agent_hub.sessions import work_cap
from tests.platform.hub.fleet_beat import builds, built, idle, laid
from tests.platform.hub.monitoring import fleet_clients
from tests.platform.hub.monitoring import test_fleet_timing as fleet_timing
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import CI_WVM, WVM, admin, scene
from tests.platform.hub.monitoring.test_stream import MEMORY
from tests.platform.hub.walking import refused, walk

PATH = "/v1/platform/fleet"
ENTITY = "vm-5a5a5a5a"
"""A workgroup VM's samples (a work VM's need its session); the database writes both kinds by the same SQL."""
FULL: dict[str, Any] = {
    "cpu_ratio": 0.37,
    "mem_used_bytes": 3 * 2**30,
    "mem_limit_bytes": 8 * 2**30,
    "disk_used_bytes": 2**30,
    "disk_limit_bytes": 20 * 2**30,
    "net_rx_bytes": 5_000_000,
    "net_tx_bytes": 7_000_001,
    "uptime_seconds": 3600,
    "reachable": True,
    "state": "running",
    "free_mem_bytes": 2**30,
    "cpu_busy_ratio": 0.25,
    "cpu_job_busy_ratio": 0.5,
    "cpu_psi_some_avg10": 1.5,
    "cpu_psi_some_total_usec": 123_456,
    "load1": 2.0,
    "cpu_probe": "ok",
}
"""A value for every column of `read.SAMPLE_COLUMNS` (an integral float among them, `load1`)."""
FULL_MEMORY = {**MEMORY, "mem_psi_full_avg10": 0.75, "mem_psi_full_avg60": 3.0}
"""A value for every column of `read.MEMORY_COLUMNS`, alarms set."""
FULL_DISK: dict[str, Any] = {
    "disk_host_probe": "ok",
    "disk_guest_probe": "ok",
    "disk_avail_bytes": 120 * 2**30,
    "host_work_total_bytes": 100 * 2**30,
    "host_work_used_bytes": 15 * 2**30,
    "host_work_avail_bytes": 85 * 2**30,
    "guest_root_total_bytes": 20 * 2**30,
    "guest_root_used_bytes": 6 * 2**30,
    "guest_root_avail_bytes": 14 * 2**30,
    "guest_root_inodes_free": 1_200_000,
    "guest_task_total_bytes": 40 * 2**30,
    "guest_task_used_bytes": 2**30,
    "guest_task_avail_bytes": 39 * 2**30,
    "guest_task_inodes_free": 2_500_000,
}
"""A value for every column of `read.DISK_COLUMNS` (DISK-SERIES, #1865)."""

VARIANTS: dict[str, dict[str, Any]] = {
    "every column": {},
    "no memory inside": {"memory": None},
    "no disk reads": {"disk": None},
    "a gap of the guest's disk": {
        "disk": {
            **FULL_DISK,
            "disk_guest_probe": "failed",
            "guest_root_used_bytes": None,
            "guest_task_total_bytes": None,
        }
    },
    "no cpus": {"cpus": None},
    "nulls": {"cpu_busy_ratio": None, "load1": None, "net_rx_bytes": None, "mem_limit_bytes": None},
    "integral and zero": {"cpu_ratio": 3.0, "cpu_psi_some_avg10": 0.0, "mem_used_bytes": 0},
    "counter reset": {"net_rx_bytes": 1},
    "used above present": {"disk_used_bytes": 21 * 2**30},
    "text with escapes": {"state": 'ru"n\\n\ning'},
}
"""Samples the database writes; each is compared with `sample_json`."""
FALLBACKS: dict[str, dict[str, Any]] = {
    "a ratio below 1e-4": {"cpu_busy_ratio": 0.00005},
    "negative zero": {"cpu_psi_some_avg10": -0.0},
    "a figure from 1e15 on": {"load1": 3e15},
}
"""Samples whose floats `FLOAT_SQL` leaves to the hub."""


def _insert(watch: Watch, variant: dict[str, Any], *, age: float) -> None:
    disk = variant.get("disk", FULL_DISK) or {}
    overrides = {
        **FULL,
        **disk,
        **{key: value for key, value in variant.items() if key not in ("memory", "cpus", "disk")},
    }
    memory = variant.get("memory", FULL_MEMORY)
    cpus = variant.get("cpus", 4)
    watch.sample("vm", ENTITY, watch.own, age=age, cpus=cpus, memory=memory, **overrides)


def _newest(watch: Watch) -> tuple[Any, ...]:
    """The columns of `fleet.sample_select` for `ENTITY`, as the fleet's reads take them (`fleet.newest_samples`)."""
    with watch.hub.pool.connection() as connection:
        found = fleet.newest_samples(connection, "vm", [ENTITY])
    assert ENTITY in found
    return found[ENTITY]


def _written(watch: Watch) -> str:
    """What the route wrote for `ENTITY`'s newest sample before the database wrote it: `json.dumps` of the sample the
    hub's own read gives (`read.latest_samples`, independent of the fleet's SQL), without the disk reads, which the
    fleet leaves out (#1865, `read.FLEET_COLUMNS`)."""
    with watch.hub.pool.connection() as connection:
        sample = read.latest_samples(connection, "vm", [ENTITY])[ENTITY]
    kept = {key: value for key, value in sample.items() if key not in read.DISK_COLUMNS}
    return json.dumps(kept, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def test_every_column_of_the_sample_has_a_value_here() -> None:
    """The guard against a new column: the samples below set every column `sample_json` can show, so a column added
    to `read.FLEET_COLUMNS` fails here until it has a value and `fleet.fragment_sql` writes it; the disk reads are the
    rest of `read.LATEST_COLUMNS`, which the fleet leaves out."""
    assert {*FULL, *FULL_MEMORY, "cpus"} == set(read.FLEET_COLUMNS)
    assert set(FULL_DISK) == set(read.DISK_COLUMNS)
    assert (*read.FLEET_COLUMNS, *read.DISK_COLUMNS) == read.LATEST_COLUMNS


def test_the_fleet_leaves_the_disk_reads_out(watch: Watch) -> None:
    """#1865: `GET /v1/platform/fleet` (a violation of ADR-1191, V43) answers no disk read of DISK-SERIES, written by
    the database or by the hub; the overview and the series serve them."""
    _insert(watch, {}, age=4.5)
    written = fleet.sample_of(_newest(watch))
    assert isinstance(written, fleet.Latest)
    assert not set(json.loads(written.text)) & set(read.DISK_COLUMNS)
    _insert(watch, FALLBACKS["a ratio below 1e-4"], age=2)
    left = fleet.sample_of(_newest(watch))
    assert isinstance(left, dict)
    assert not set(left) & set(read.DISK_COLUMNS)


@pytest.mark.parametrize("name", sorted(VARIANTS))
def test_the_database_writes_the_sample_as_the_hub_writes_it(watch: Watch, name: str) -> None:
    _insert(watch, {**VARIANTS[name], "net_rx_bytes": 1_000_000, "net_tx_bytes": 2_000_000}, age=20)
    _insert(watch, VARIANTS[name], age=4.5)
    columns = _newest(watch)
    found = fleet.sample_of(columns)
    assert isinstance(found, fleet.Latest), "the database wrote no text for this sample"
    assert found.text == _written(watch)
    assert json.loads(fleet.encode({"devices": [], "vms": [{"latest": found}]}))["vms"][0]["latest"] == json.loads(
        _written(watch)
    )


def test_a_written_sample_carries_only_what_the_rules_read(watch: Watch) -> None:
    """No extra read: where the database wrote a sample's text, it sends only the time and the columns the fleet's
    rules read (`fleet.RULE_COLUMNS`) beside it; where it wrote none, every column `sample_json` needs."""
    _insert(watch, {"net_rx_bytes": 1}, age=20)
    _insert(watch, {}, age=4.5)
    columns = _newest(watch)
    width = len(read.FLEET_COLUMNS)
    assert columns[4 + width] is not None
    sent = {name for name, value in zip(read.FLEET_COLUMNS, columns[1 : 1 + width], strict=True) if value is not None}
    assert sent == fleet.RULE_COLUMNS
    assert columns[0] is not None
    assert columns[1 + width : 4 + width] == (None, None, None)
    _insert(watch, FALLBACKS["a ratio below 1e-4"], age=2)
    left = _newest(watch)
    assert left[4 + width] is None
    assert None not in left[1 + width : 4 + width]


def test_the_database_writes_a_sample_text_once_a_row(watch: Watch) -> None:
    """The plan keeps the text's subquery (`fleet.written`): a node of its own (`Result`) the join evaluates once a row,
    never the text's expression put in place of each of its references, which wrote it about 30 times a row (measured
    on the timing estate: the device read 14 to 21 ms that way, 5 ms with the subquery kept)."""
    _insert(watch, {}, age=4.5)
    query = f"EXPLAIN (COSTS OFF) {fleet.latest_samples_sql('vm')}"
    assert " OFFSET 0) f" in query
    with watch.hub.pool.connection() as connection:
        kept = [row[0] for row in connection.execute(query, ([ENTITY],))]
        pulled = [row[0] for row in connection.execute(query.replace(" OFFSET 0) f", ") f"), ([ENTITY],))]

    def results(plan: list[str]) -> int:
        return sum(1 for line in plan if line.strip() in ("Result", "->  Result"))

    # the text's own node; without the fence it has none
    assert results(kept) == results(pulled) + 1, (kept, pulled)


def test_a_sample_without_one_before_has_no_rates(watch: Watch) -> None:
    _insert(watch, {}, age=4.5)
    columns = _newest(watch)
    found = fleet.sample_of(columns)
    assert isinstance(found, fleet.Latest)
    assert found.text == _written(watch)
    assert '"net_rx_rate":null,"net_tx_rate":null' in found.text


@pytest.mark.parametrize("name", sorted(FALLBACKS))
def test_the_hub_writes_what_the_database_cannot_write_exactly(watch: Watch, name: str) -> None:
    _insert(watch, {"net_rx_bytes": 1}, age=20)
    _insert(watch, FALLBACKS[name], age=4.5)
    columns = _newest(watch)
    found = fleet.sample_of(columns)
    assert isinstance(found, dict)
    assert json.dumps(found, ensure_ascii=False, separators=(",", ":")) == _written(watch)


def test_the_rules_read_the_values_sample_json_gives(watch: Watch) -> None:
    """`Latest.values` holds what `sample_json` gives for the values the fleet's rules read (stale, broken, shares,
    alarms, reachable); the alarms only with the memory inside."""
    _insert(watch, {}, age=4.5)
    columns = _newest(watch)
    found = fleet.sample_of(columns)
    assert isinstance(found, fleet.Latest)
    expected = json.loads(_written(watch))
    read_keys = ("ts", *fleet._READ)
    assert found.values == {key: expected[key] for key in read_keys}
    # the free disk of a device (#1909) is the same from a written sample as from the hub's own
    assert fleet.disk_free(fleet.view(found)) == fleet.disk_free(expected)
    _insert(watch, {"memory": None}, age=2)
    bare = fleet.sample_of(_newest(watch))
    assert isinstance(bare, fleet.Latest)
    assert "mem_alarms" not in bare.values
    assert bare.get("mem_alarms") is None


def test_the_answer_is_the_same_bytes_as_the_hub_writes_it(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole answer with the samples the database wrote is byte for byte the answer with every sample written by
    the hub (`fragment_sql` giving no text): devices, agent, pool, stopped, broken, work and CI VMs, memory alarms,
    rates, and one sample left to the hub. Compared on the build of the stored answer (`routes._fleet_build`, as the
    builder of `agent_hub.platform.fleet_store` runs it), whose bytes every reader gets."""
    ids = scene(watch)
    session = ids["session"]
    watch.sample("vm", ids["agent"], watch.own, age=30, memory=MEMORY, cpus=4, net_rx_bytes=10)
    watch.sample("vm", ids["agent"], watch.own, age=3, memory=MEMORY, cpus=4, net_rx_bytes=90_000)
    watch.sample("workvm", CI_WVM, watch.own, age=2, session=session, cpus=4, cpu_busy_ratio=0.00005)
    watch.desk.execute("INSERT INTO hub.ci_vm (vm_id, session_id) VALUES (%s, %s)", CI_WVM, session)
    computed: list[dict[str, Any]] = []

    def counted(*args: Any, **kwargs: Any) -> dict[str, Any]:
        found = read.sample_json(*args, **kwargs)
        computed.append(found)
        return found

    def build() -> bytes:
        with watch.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            body, _pulls = routes._fleet_build(watch.hub.app.state.hub, connection, watch.now())
        return fleet.encode(body)

    monkeypatch.setattr(fleet, "sample_json", counted)
    fast = build()
    by_database = list(computed)
    monkeypatch.setattr(fleet, "fragment_sql", lambda sample: "NULL::text")
    computed.clear()
    slow = build()
    answer = json.loads(slow)
    samples = sum(1 for item in (*answer["devices"], *answer["vms"]) if item["latest"] is not None)
    assert len(computed) == samples
    # only the samples with a figure below 1e-4 were left to the hub: the work VM's memory share, the CI VM's ratio
    assert [(found["mem_share"], found["cpu_busy_ratio"]) for found in by_database] == [
        (1000 / (8 * 2**30), None),
        (0.25, 0.00005),
    ]
    assert fast == slow
    assert {vm["vm_id"] for vm in answer["vms"]} >= {CI_WVM, WVM}


def test_the_vm_reads_select_the_listed_devices_themselves(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """The route's VM reads do not wait for the device read (`fleet.of_devices` with None): they read the VMs of the
    devices `_devices` lists, also when that list is cut, and `assemble` leaves out a VM of a device it does not
    list (one enrolled or removed between the statements)."""
    ids = scene(watch)
    session = ids["session"]
    watch.sample("workvm", CI_WVM, watch.own, age=2, session=session, cpus=4)
    now = watch.now()
    with watch.hub.pool.connection() as connection:
        devices, _ = fleet._devices(connection, now, 60)
        listed = [device["device_id"] for device in devices]
        for by_ids, by_query in (
            (fleet.agent_vms(connection, listed), fleet.agent_vms(connection, None)),
            (fleet.work_vms(connection, listed, now), fleet.work_vms(connection, None, now)),
        ):
            assert [vm["vm_id"] for vm in by_query[0]] == [vm["vm_id"] for vm in by_ids[0]]
            assert by_query[1] == by_ids[1]
        monkeypatch.setattr(fleet, "DEVICES_MAX", 1)
        first, cut = fleet._devices(connection, now, 60)
        assert cut
        named = {
            vm["device_id"] for vm in [*fleet.agent_vms(connection, None)[0], *fleet.work_vms(connection, None, now)[0]]
        }
        assert named <= {first[0]["device_id"]}
        monkeypatch.setattr(fleet, "DEVICES_MAX", 10_000)
        stray = {**fleet.agent_vms(connection, listed)[0][0], "vm_id": "vm-0f0f0f0f", "device_id": ids["removed"]}
        answer = fleet.assemble(
            lambda work: work(connection),
            now,
            60,
            listed_devices=(devices, False),
            listed_vms=([stray], False),
            waits={},
            queues={},
            orgs=fleet.org_rows(connection, fleet.device_refs(devices)),
            hidden=[],
        )
    assert answer["vms"] == []
    assert answer["summary"]["vms"] == 0


def test_the_route_answers_what_overview_reads_in_one_transaction(watch: Watch) -> None:
    """The stored answer the route serves is byte for byte the answer `fleet.overview` reads in one transaction, with
    the hub's own starts, the reader's own `ci_pulls`, the time it was built for and `outdated` as its last members
    (`routes._finished`)."""
    reader = admin(watch)
    ids = scene(watch)
    watch.sample("workvm", CI_WVM, watch.own, age=2, session=ids["session"], cpus=4)
    built(reader.browser)
    route = reader.browser.get("/v1/platform/fleet")
    assert route.status_code == 200
    with watch.hub.pool.connection() as connection:
        cap = work_cap.work_max_cpus(watch.hub.config.features)
        body = fleet.overview(connection, watch.now(), watch.hub.config.device_online_seconds, cap)
        pulls = body.pop(fleet.CI_PULLS)
    assert pulls == []  # no check is listed here: nothing for any reader
    # the hub's own starts the route adds from the memory of the process, not from the database (FLEET-HUB-STARTS)
    assert json.loads(route.content)["hub_starts"] == restarts.STATE.served(watch.now())
    assert route.content == routes._finished(fleet.encode(body), b"[]", watch.now(), watch.now(), False)


def _counted(browser: Any) -> tuple[dict[str, Any], int]:
    """One read: its answer and the statements the route ran for it."""
    before = fleet_timing._statement_count()
    answer = fleet_timing._get(browser)
    return answer, fleet_timing._statement_count() - before


def test_every_read_runs_the_same_statements_and_shows_the_newest_samples(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    # as the served hub: the builder's task stays on the test client's event loop while the clients below read
    monkeypatch.setattr(fleet_store, "KEEP_SECONDS", fleet_timing.SERVED_KEEP)
    reader = admin(watch)
    browser, ids = reader.browser, scene(watch)
    built(browser)
    fleet_timing._get(browser)  # the first read also stores itself in the read log
    warm = [_counted(browser)[1] for _ in range(3)]
    assert warm[0] > 0
    assert warm == warm[:1] * 3
    # clients at once over a socket, each checking its requests and answers (`fleet_clients.run`), here on threads
    ready = [threading.Event() for _ in range(3)]
    start, results = threading.Event(), queue.Queue[fleet_clients.Report]()
    with fleet_timing.served(watch.hub.app) as url:
        spec = replace(fleet_timing._spec(watch.hub, reader, url), rounds=2)
        clients = [threading.Thread(target=fleet_clients.run, args=(spec, event, start, results)) for event in ready]
        for client in clients:
            client.start()
        for event in ready:
            assert event.wait(60), "a client did not get ready"
        start.set()  # every client waits for it, so all of them read at once
        reports = [results.get(timeout=60) for _ in clients]
        for client in clients:
            client.join(60)
    assert [(report.failure, len(report.seconds)) for report in reports] == [(None, 2)] * 3
    written = {
        ("device", watch.own.id): watch.sample("device", watch.own.id, watch.own, age=1),
        ("vm", ids["agent"]): watch.sample("vm", ids["agent"], watch.own, age=1),
        ("workvm", WVM): watch.sample("workvm", WVM, watch.own, age=1, session=ids["session"], cpus=4),
    }
    built(browser)
    answer, statements = _counted(browser)
    # the scene writes no sample of the desk's own two devices and of these two VMs
    desk = watch.desk.scene
    unsampled = {("device", desk.device.id), ("device", desk.other_device.id)}
    fleet_timing._shown(answer, written, unsampled | {("vm", ids["pool"]), ("vm", ids["foreign"])})
    assert statements == warm[0]  # the newest samples come with no statement more


def test_the_join_opens_a_connection_only_where_the_answer_needs_one(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`assemble` reads nothing while every org of the answer was read beside its rows and no list was cut; an org
    the sides did not ask for, and the summary of a cut list, are read once each - and the answer stays the same."""
    ids = scene(watch)
    watch.sample("workvm", CI_WVM, watch.own, age=2, session=ids["session"], cpus=4)
    now = watch.now()
    reads: list[str] = []
    with watch.hub.pool.connection() as connection:

        def read(work: Any) -> Any:
            reads.append(work.__name__)
            return work(connection)

        devices, devices_cut = fleet._devices(connection, now, 60)
        listed = [device["device_id"] for device in devices]
        vms = [*fleet.agent_vms(connection, listed)[0], *fleet.work_vms(connection, None, now)[0]]
        waits = starts.waiting(connection, listed, now)
        orgs = fleet.org_rows(connection, [*fleet.device_refs(devices), *(vm["org_id"] for vm in vms)])

        def joined(found: dict[str, Any], cut: bool) -> dict[str, Any]:
            return fleet.assemble(
                read,
                now,
                60,
                listed_devices=(devices, devices_cut),
                listed_vms=(vms, cut),
                waits=waits,
                queues=fleet.vm_queues(connection, listed, now),
                orgs=found,
                hidden=[],
            )

        complete = joined(orgs, False)
        assert reads == []
        # one org the sides did not ask for (as when a side's cap left it out): read once, the same answer
        dropped = next(iter(orgs))
        partial = joined({org: row for org, row in orgs.items() if org != dropped}, False)
        assert (len(reads), partial) == (1, complete)
        reads.clear()
        cut = joined(orgs, True)
    assert len(reads) == 1
    assert cut["vms_truncated"] is True
    # the database's count of the same platform (`_summary`) equals the count of the complete lists
    assert cut["summary"] == complete["summary"]


def test_the_marks_of_the_answer_must_match_its_samples() -> None:
    """A text of the answer that held the process's mark would move the samples: the hub refuses to answer then."""
    latest = fleet.Latest('{"ts":"x"}', {})
    with pytest.raises(RuntimeError):
        fleet.encode({"devices": [{"latest": latest, "name_hint": fleet._MARK}], "vms": []})
    assert fleet.encode({"devices": [{"latest": latest}], "vms": []}) == b'{"devices":[{"latest":{"ts":"x"}}],"vms":[]}'


def test_a_sample_older_than_the_window_is_stale(watch: Watch) -> None:
    """`stale` reads the time of a `Latest` as it reads the time of a sample the hub wrote."""
    _insert(watch, {}, age=read.STALE_SECONDS + 1)
    found = fleet.sample_of(_newest(watch))
    assert isinstance(found, fleet.Latest)
    assert read.is_stale(fleet.view(found), watch.now())
    assert not read.is_stale(fleet.view(found), watch.now() - timedelta(seconds=2))


def test_the_fleet_is_read_by_pages(watch: Watch) -> None:
    """The devices, their VMs and all VMs of the stored answer, every one once, with their numbers."""
    reader = admin(watch).browser
    scene(watch)
    built(reader)
    path = "/v1/platform/fleet"
    whole = reader.get(path).json()
    vms = {(vm["vm_id"], vm.get("session_id")): vm for vm in whole["vms"]}
    count, held = len(whole["devices"]), len(vms)
    assert (count > 1, held > 2, "vms_total" in whole) == (True, True, False)
    for limit in (1, 2, 200):
        listed, totals = walk(reader, path, "vms", limit=limit, part="vms")
        assert ({(vm["vm_id"], vm.get("session_id")): vm for vm in listed}, len(listed), totals) == (vms, held, {held})
    devices, totals = walk(reader, path, "devices", limit=1, part="devices")
    assert totals == {count}
    assert [item["device_id"] for item in devices] == sorted(
        (item["device_id"] for item in whole["devices"]), reverse=True
    )
    for item in devices:
        own = [vm for vm in whole["vms"] if vm["device_id"] == item["device_id"]]
        assert item["vms_total"] == len(own)
        found, totals = walk(reader, path, "vms", limit=1, part="vms", device=item["device_id"])
        assert (sorted(vm["vm_id"] for vm in found), totals) == (sorted(vm["vm_id"] for vm in own), {len(own)})
    cut = reader.get(path, params={"limit": "1"}).json()
    assert (cut["devices_total"], cut["vms_total"], cut["summary"]) == (count, held, whole["summary"])
    assert (cut["devices"], len(cut["vms"])) == (devices[:1], min(1, devices[0]["vms_total"]))
    assert refused(reader, path, part="people") == ["/part"]
    assert refused(reader, path, part="orgs") == ["/device"]
    assert refused(reader, path, device=watch.own.id) == ["/device"]
    assert refused(reader, path, part="vms", device="x") == ["/device"]
    assert refused(reader, path, part="vms", before="x") == ["/before"]
    assert watch.member.browser.get(path, params={"limit": "1"}).status_code in (403, 404)


def _pages(reader: Any, **params: str) -> list[dict[str, Any]]:
    """Every device of the pages of `params`, two at a time, each once and as many as the total says."""
    listed, totals = walk(reader, PATH, "devices", limit=2, part="devices", **params)
    assert totals <= {len(listed)}
    assert len({item["device_id"] for item in listed}) == len(listed)
    return listed


def test_the_devices_are_filtered_and_sorted(watch: Watch) -> None:
    """Each filter and order of `part=devices` against the same devices of the whole answer; a value in both
    directions, and devices of one value the newest first."""
    reader = admin(watch).browser
    scene(watch)
    watch.desk.execute("UPDATE hub.device SET name_hint = 'Spare studio X1' WHERE id = %s", watch.own.id)
    built(reader)
    whole = reader.get(PATH).json()["devices"]
    newest = sorted(whole, key=lambda item: item["device_id"], reverse=True)

    def ids(items: list[dict[str, Any]]) -> list[str]:
        return [item["device_id"] for item in items]

    kept: dict[tuple[str, str], Callable[[dict[str, Any]], bool]] = {
        ("presence", "online"): lambda item: item["online"],
        ("presence", "offline"): lambda item: not item["online"],
        ("presence", "paused"): lambda item: item["pause"] is not None,
        ("kind", "org"): lambda item: item["kind"] == "org",
        ("kind", "platform"): lambda item: item["kind"] == "platform",
        ("attention", "1"): fleet_pages.needs_attention,
        ("device", watch.own.id): lambda item: item["device_id"] == watch.own.id,
        ("q", "STUDIO x"): lambda item: item["device_id"] == watch.own.id,
        ("q", watch.shared.id[-12:]): lambda item: item["device_id"].endswith(watch.shared.id[-12:]),
    }
    for (name, value), keep in kept.items():
        assert ids(_pages(reader, **{name: value})) == ids([item for item in newest if keep(item)]), (name, value)
    for sort, (place, _) in fleet_pages.SORTS.items():
        for direction in ("asc", "desc"):
            expected = sorted(newest, key=place, reverse=direction == "desc")
            assert ids(_pages(reader, sort=sort, dir=direction)) == ids(expected), (sort, direction)
        assert ids(_pages(reader, sort=sort)) == ids(sorted(newest, key=place))


def test_the_first_page_reads_its_devices_and_the_figures_alone(watch: Watch) -> None:
    """`part=overview`: the first devices of a state and a kind in an order with their number, the figures of the whole
    answer, the devices that starts wait for, the oldest wait first, and no VM."""
    reader = admin(watch).browser
    scene(watch)
    built(reader)
    whole = reader.get(PATH).json()
    newest = sorted(whole["devices"], key=lambda item: item["device_id"], reverse=True)

    def first(limit: int, **params: str) -> dict[str, Any]:
        found: dict[str, Any] = reader.get(PATH, params={"part": "overview", "limit": str(limit), **params}).json()
        return found

    found = first(1)
    assert (_without_total(found["devices"]), found["total"], found["vms"]) == (newest[:1], len(newest), [])
    assert (found["devices_total"], found["vms_total"]) == (len(newest), len(whole["vms"]))
    for name in ("summary", "hardware_total", "work_state", "assignment_cap", "hub_starts"):
        assert found[name] == whole[name], name
    named = {org for item in found["devices"] for org in (item["owner_org"], *item["org_ids"])} - {None}
    assert {org["org_id"] for org in found["orgs"]} == named
    for state in fleet_state.STATES:
        kept = [item for item in newest if item["status"]["state"] == state]
        found = first(200, state=state)
        assert (_without_total(found["devices"]), found["total"]) == (kept, len(kept)), state
    for kind in fleet_pages.DEVICE_KINDS:
        kept = [item for item in newest if item["kind"] == kind]
        assert _without_total(first(200, kind=kind)["devices"]) == kept, kind
    for sort in ("status", "load"):
        expected = sorted(newest, key=fleet_pages.SORTS[sort][0], reverse=True)
        assert _without_total(first(2, sort=sort, dir="desc")["devices"]) == expected[:2], sort
    waiting = [item for item in newest if item["work_starts"]]
    waiting.sort(key=lambda item: item["work_starts"]["oldest_since"])
    found = first(200)
    assert (_without_total(found["waiting"]), found["waiting_total"]) == (waiting, len(waiting))


def test_the_devices_that_starts_wait_for_come_by_their_oldest_wait() -> None:
    """The index names them once at the build; a device without waits is none of them."""
    since = (None, "2026-12-27T10:00:02.000Z", "2026-12-27T10:00:01.000Z")
    devices = [
        {
            **{"device_id": f"0190f000-0000-7000-8000-00000000000{number}", "kind": "org", "state": "active"},
            **{"online": True, "pause": None, "capacity_low": False, "latest": None, "cpu_share": None},
            **{"group_counts": {}, "active": {"sessions": 0, "vms": 0}, "status": {"state": "online", "reasons": []}},
            **{"load_use": None, "work_starts": None if at is None else {"waiting": 1, "oldest_since": at}},
            **{"owner_org": None, "org_ids": [], "stale": True},
        }
        for number, at in enumerate(since)
    ]
    body: dict[str, Any] = {"devices": devices, "vms": [], "orgs": [], "images": []}
    answer, places = fleet.encoded(body)
    index = fleet_pages.Index(answer, fleet_pages.prepared(body, places, []))
    assert index[fleet_pages.WAITING] == [2, 1]
    wanted = fleet_pages.asked(part="overview", before=None, limit="1")
    assert wanted is not None
    found = json.loads(fleet_pages.cut(fleet_pages.View(index, None), wanted, set(), {}))
    assert ([item["device_id"][-1] for item in found["waiting"]], found["waiting_total"]) == (["2"], 2)


def test_a_stale_sample_orders_as_no_value() -> None:
    """HOST-CPU-SPLIT: the orders by memory and disk read the sample itself; a stale one counts as none, as the null
    `cpu_share` of its row does in the order by CPU."""
    sample = {"mem_used_bytes": 3, "mem_limit_bytes": 4, "disk_used_bytes": 1, "disk_limit_bytes": 4}
    device: dict[str, Any] = {"latest": sample, "stale": False}
    assert [fleet_pages.SORTS[sort][0](device) for sort in ("memory", "disk_use")] == [(0.75,), (0.25,)]
    device["stale"] = True
    assert [fleet_pages.SORTS[sort][0](device) for sort in ("memory", "disk_use")] == [(-1.0,), (-1.0,)]


def _estate() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Twelve invented devices of every state, kind and need, and the VMs of five of them."""
    since = {"waiting": 1, "oldest_since": "2026-12-27T10:00:01.000Z"}
    devices: list[dict[str, Any]] = [
        {
            **{"device_id": f"0190f000-0000-7000-8000-0000000000{number:02d}", "state": "active", "vm_class": None},
            **{"kind": ("org", "platform")[number % 2], "online": number % 3 > 0, "latest": None, "cpu_share": None},
            **{"pause": {"reason": "x"} if number % 5 == 0 else None, "capacity_low": number % 4 == 0},
            **{"group_counts": {}, "active": {"sessions": 0, "vms": 0}, "load_use": None},
            **{"status": {"state": fleet_state.STATES[number % 4], "reasons": []}},
            **{"work_starts": since if number % 6 == 0 else None, "owner_org": None, "org_ids": []},
            **{"capacity": {}, "stale": False, "vm_queue": None},
        }
        for number in range(12)
    ]
    vms: list[dict[str, Any]] = [
        {
            **{"vm_id": f"wvm-{number:08d}", "device_id": devices[number % 5]["device_id"], "kind": "work"},
            **{"group": ("work", "stopped", "ci")[number % 3], "state": ("running", "stopped")[number % 2]},
            **{"latest": None, "broken": number % 7 == 0, "org_id": None, "stale": False, "assignment": None},
        }
        for number in range(17)
    ]
    return devices, vms


def test_the_numbers_of_the_pages_are_those_of_their_lists() -> None:
    """KONZEPT E-101: the build stores the number of every list a page shows, for every choice of the filters
    (`fleet_pages.prepared`), and a request reads it. Each is the number of the rows its pages list, also after an
    operator closed one device and retired another since the build (`fleet_pages.moved`); a retired one names no VM any
    more. Marks of a device the answer does not list change nothing."""
    devices, vms = _estate()
    figures = {
        "summary": fleet.summary_of(devices, vms),
        "hardware_total": fleet.hardware_total(devices),
        "work_state": fleet.work_state_of(devices, vms),
    }
    body: dict[str, Any] = {"devices": devices, "vms": vms, "orgs": [], "images": [], **figures}
    answer, places = fleet.encoded(body)
    index = fleet_pages.Index(answer, fleet_pages.prepared(body, places, []))
    closed, retired = devices[1]["device_id"], devices[0]["device_id"]
    marks: fleet.Marks = {closed: ("active", {"reason": "y"}, None), retired: ("removed", None, None)}
    assert fleet_pages.moved(index, {"0190f000-0000-7000-8000-000000000099": ("active", None, None)}) is None

    def listed(view: fleet_pages.View, page: Callable[..., Any], **wanted: Any) -> tuple[int, int]:
        """The number of the rows of all pages, and the total of the first."""
        found = page(view, fleet_pages.Asked(ordered.Wanted(None, 1000), **wanted))
        return len(found.rows), found.total

    totals = set()
    for view in (fleet_pages.View(index, None), fleet_pages.View(index, fleet_pages.moved(index, marks))):
        left = [view.device(number) for number in range(12) if number not in view.dropped]
        ids = {device["device_id"] for device in left}
        own = [vm for vm in vms if vm["device_id"] in ids]
        names = ("devices_total", "vms_total", "low_total", "waiting_total")
        low, waiting = (sum(1 for device in left if device[name]) for name in ("capacity_low", "work_starts"))
        assert tuple(view.totals[name] for name in names) == (len(left), len(own), low, waiting)
        assert view.rest["summary"] == fleet.summary_of(left, own)
        choices = itertools.product(
            (None, *fleet_pages.PRESENCES),
            (None, *fleet_pages.DEVICE_KINDS),
            (False, True),
            (None, *fleet_state.STATES),
        )
        for presence, kind, attention, state in choices:
            wanted = {"presence": presence, "kind": kind, "attention": attention, "state": state}
            for device in (None, closed, retired, "0190f000-0000-7000-8000-000000000099"):
                rows, total = listed(view, fleet_pages._devices, device=device, **wanted)
                assert rows == total, (device, wanted)
                totals.add(total)
        assert listed(view, fleet_pages._devices, device=closed, presence="paused") == (len(view._rows),) * 2
        for device in (None, closed, retired, "0190f000-0000-7000-8000-000000000099"):
            for group in (None, "work", "stopped", "pool"):
                for state in (None, "running", "stopped", "starting"):
                    kept = [
                        vm
                        for vm in own
                        if device in (None, vm["device_id"])
                        and group in (None, vm["group"])
                        and state in (None, vm["state"])
                    ]
                    wanted = {"device": device, "group": group, "state": state}
                    assert listed(view, fleet_pages._vms, **wanted) == (len(kept),) * 2, wanted
    assert len(totals) > 5


def test_the_page_of_one_device_reads_the_first_vms_of_each_group(watch: Watch) -> None:
    """`part=device`: the device, of each group the first VMs in the state with their number, and whether a VM of the
    group needs attention, whatever its state; a device that is not listed gives none."""
    reader = admin(watch).browser
    scene(watch)
    built(reader)
    whole = reader.get(PATH).json()
    order = sorted(whole["vms"], key=lambda vm: (fleet.KIND_ORDER[vm["kind"]], vm["vm_id"]))
    for device in whole["devices"]:
        own = [vm for vm in order if vm["device_id"] == device["device_id"]]
        for state in (None, *sorted({vm["state"] for vm in own})):
            asked = {"part": "device", "device": device["device_id"], "limit": "1"}
            found = reader.get(PATH, params=asked if state is None else {**asked, "state": state}).json()
            assert _without_total(found["devices"]) == [device]
            listed = []
            for group in fleet.GROUPS:
                mine = [vm for vm in own if vm["group"] == group]
                kept = [vm for vm in mine if state is None or vm["state"] == state]
                alarmed = any(vm["broken"] or (vm["latest"] or {}).get("mem_alarms") for vm in mine)
                assert found["groups"][group] == {"total": len(kept), "attention": alarmed}, (group, state)
                listed += [vm["vm_id"] for vm in kept[:1]]
            assert [vm["vm_id"] for vm in found["vms"]] == listed
    unknown = reader.get(PATH, params={"part": "device", "device": watch.member.id}).json()
    assert (unknown["devices"], unknown["vms"], unknown["summary"]) == ([], [], whole["summary"])
    assert {tuple(group.values()) for group in unknown["groups"].values()} == {(0, False)}
    for user in (watch.admin, watch.member):
        for params in ({"part": "overview"}, {"part": "device", "device": watch.own.id}):
            assert user.browser.get(PATH, params=params).status_code == 403


def test_devices_of_one_name_are_numbered_the_oldest_first() -> None:
    """`name_number` over the devices, the newest enrolment first: by the host name, else the hardware name."""
    named: list[dict[str, Any]] = [
        {"name_hint": "Mac mini M4"},
        {},
        {"host_name": "dfx02", "name_hint": "Mac mini M4"},
        {"name_hint": " mac MINI m4 "},
        {"host_name": "DFX02"},
        {"name_hint": "Mac Studio M5"},
    ]
    assert fleet.name_numbers(named) == [2, 1, 2, 1, 1, None]
    assert fleet.name_numbers([]) == []


def test_a_parameter_of_another_part_is_refused(watch: Watch) -> None:
    reader = admin(watch).browser
    built(reader)
    own = watch.own.id
    wrong: list[tuple[dict[str, str], str]] = [
        ({"sort": "name"}, "/sort"),
        ({"limit": "5", "q": "mini"}, "/q"),
        ({"part": "devices", "group": "work"}, "/group"),
        ({"part": "devices", "dir": "asc"}, "/dir"),
        ({"part": "devices", "sort": "label"}, "/sort"),
        ({"part": "devices", "kind": "ci"}, "/kind"),
        ({"part": "devices", "attention": "0"}, "/attention"),
        ({"part": "devices", "q": " "}, "/q"),
        ({"part": "devices", "q": "x" * 101}, "/q"),
        ({"part": "vms", "presence": "online"}, "/presence"),
        ({"part": "vms", "group": "none"}, "/group"),
        ({"part": "vms", "state": "Running"}, "/state"),
        ({"part": "summary", "limit": "5"}, "/limit"),
        ({"part": "queue"}, "/device"),
        ({"part": "device"}, "/device"),
        ({"part": "device", "device": own, "group": "work"}, "/group"),
        ({"part": "device", "device": own, "before": "x"}, "/before"),
        ({"part": "overview", "before": "x"}, "/before"),
        ({"part": "overview", "state": "running"}, "/state"),
        ({"part": "overview", "q": "mini"}, "/q"),
        ({"part": "devices", "state": "online"}, "/state"),
        ({"part": "queue", "device": own, "kind": "org"}, "/kind"),
        ({"part": "queue", "device": own, "sort": "newest"}, "/sort"),
        ({"part": "devices", "sort": "newest"}, "/sort"),
        ({"part": "vms", "sort": "name"}, "/sort"),
        ({"part": "vms", "dir": "desc"}, "/dir"),
        ({"part": "vms", "sort": "memory", "dir": "down"}, "/dir"),
        ({"part": "vms", "sort": "kind", "dir": "asc"}, "/dir"),
        ({"part": "orgs", "device": own, "sort": "memory"}, "/sort"),
        ({"part": "orgs", "device": own, "sort": "newest", "dir": "asc"}, "/dir"),
    ]
    for params, pointer in wrong:
        assert refused(reader, PATH, **params) == [pointer], params
    # the cursor of another order is none of this one
    walked = reader.get(PATH, params={"part": "devices", "limit": "1"}).json()["next_before"]
    assert walked is not None
    assert refused(reader, PATH, part="devices", sort="name", before=walked) == ["/before"]


def test_the_vms_are_filtered_and_come_by_kind(watch: Watch) -> None:
    reader = admin(watch).browser
    scene(watch)
    built(reader)
    vms = reader.get(PATH).json()["vms"]
    order = sorted(vms, key=lambda vm: (fleet.KIND_ORDER[vm["kind"]], vm["vm_id"]))
    listed, _ = walk(reader, PATH, "vms", limit=2, part="vms")
    assert [vm["vm_id"] for vm in listed] == [vm["vm_id"] for vm in order]
    choices = [("group", vm["group"]) for vm in vms] + [("state", vm["state"]) for vm in vms]
    for name, value in sorted(set(choices)):
        found, totals = walk(reader, PATH, "vms", limit=1, part="vms", device=watch.own.id, **{name: value})
        expected = [vm for vm in order if vm["device_id"] == watch.own.id and vm[name] == value]
        assert ([vm["vm_id"] for vm in found], totals) == ([vm["vm_id"] for vm in expected], {len(expected)})
    found, _ = walk(reader, PATH, "vms", limit=1, part="vms", q=WVM.upper())
    assert [vm["vm_id"] for vm in found] == [WVM]


def test_the_vms_come_by_the_share_of_their_memory_in_use(watch: Watch) -> None:
    """`sort=memory` over the pages of the VMs, a VM without the figure last in both directions; a cursor of one
    direction, filter or search is none of another."""
    user = admin(watch)
    reader, ids = user.browser, scene(watch)
    watch.sample("vm", ids["agent"], watch.own, age=3, memory=MEMORY, cpus=4)
    built(reader)
    order, _ = walk(reader, PATH, "vms", limit=200, part="vms")
    assert walk(reader, PATH, "vms", limit=1, part="vms", sort="kind") == (order, {len(order)})
    shares = {vm.get("memory_share") for vm in order}
    assert None in shares
    assert len(shares) > 1

    def ranked(vms: list[dict[str, Any]], *, reverse: bool = False) -> list[dict[str, Any]]:
        known = [vm for vm in vms if vm.get("memory_share") is not None]
        unknown = [vm for vm in vms if vm.get("memory_share") is None]
        return sorted(known, key=lambda vm: float(vm["memory_share"]), reverse=reverse) + unknown

    for limit in (1, 2, 200):
        for direction in ("asc", "desc"):
            found, totals = walk(reader, PATH, "vms", limit=limit, part="vms", sort="memory", dir=direction)
            assert (found, totals) == (ranked(order, reverse=direction == "desc"), {len(order)}), direction
            assert found[0].get("memory_share") is not None
            assert found[-1].get("memory_share") is None
    own = [vm for vm in order if vm["device_id"] == watch.own.id]
    found, totals = walk(reader, PATH, "vms", limit=1, part="vms", sort="memory", device=watch.own.id)
    assert (found, totals) == (ranked(own), {len(own)})
    asked = {"part": "vms", "sort": "memory", "dir": "desc", "limit": "1"}
    cursor = reader.get(PATH, params=asked).json()["next_before"]
    plain = reader.get(PATH, params={"part": "vms", "limit": "1"}).json()["next_before"]
    assert None not in (cursor, plain)
    for wrong in ({"dir": "asc"}, {"device": watch.own.id}, {"group": "work"}, {"state": "running"}, {"q": "vm"}):
        assert refused(reader, PATH, **{**asked, **wrong, "before": cursor}) == ["/before"], wrong
    assert refused(reader, PATH, **asked, before=plain) == ["/before"]
    assert refused(reader, PATH, part="vms", before=cursor) == ["/before"]


def test_an_index_of_a_release_before_orders_the_vms_as_well() -> None:
    """An index stored without the section `vm_memory` gives the same order from the rows themselves."""
    devices, vms = _estate()
    for number, vm in enumerate(vms):
        vm["memory_share"] = None if number % 4 == 0 else (number * 7 % 5) / 10
    body: dict[str, Any] = {"devices": devices, "vms": vms, "orgs": [], "images": []}
    answer, places = fleet.encoded(body)
    stored = fleet_pages.prepared(body, places, [])
    head, *texts = stored.split(b"\n")
    names = json.loads(head)
    place = names.index("vm_memory")
    del names[place], texts[place]
    before = fleet_pages.Index(answer, b"\n".join((json.dumps(names).encode(), *texts)))
    index = fleet_pages.Index(answer, stored)
    assert before.vm_memory == index.vm_memory == index["vm_memory"]
    assert [rank < 0 for rank in index.vm_memory] == [vm["memory_share"] is None for vm in vms]
    assert set(index.vm_memory) == {-1, 0, 1, 2, 3, 4}


def test_the_summary_holds_the_figures_alone(watch: Watch) -> None:
    reader = admin(watch).browser
    scene(watch)
    built(reader)
    whole = reader.get(PATH).json()
    found = reader.get(PATH, params={"part": "summary"}).json()
    assert not {"devices", "vms", "orgs", "ci_pulls", "images"} & set(found)
    for name in ("summary", "hardware_total", "work_state", "assignment_cap", "hub_starts", "free"):
        assert found[name] == whole[name], name
    low = sum(1 for item in whole["devices"] if item["capacity_low"])
    devices, vms = len(whole["devices"]), len(whole["vms"])
    assert (found["devices_total"], found["vms_total"], found["low_total"]) == (devices, vms, low)


def test_the_starts_that_wait_on_a_device_are_read_by_pages(watch: Watch) -> None:
    """`part=queue`: the longest waiting first, also several of one moment, by `kind`; no report and an unknown or
    removed device give none; only a platform admin reads them, no admin of the device's organization."""
    reader = admin(watch).browser
    own = watch.own.id
    path = {"part": "queue", "device": own}
    empty: dict[str, Any] = {"part": "queue", "queue": None, "entries": [], "next_before": None, "total": 0}
    assert reader.get(PATH, params=path).json() == empty
    times = ("2026-12-27T10:00:02.000Z", "2026-12-27T10:00:01.000Z", "2026-12-27T10:00:02.000Z")
    entries: list[dict[str, Any]] = [
        {"kind": kind, "task_id": None, "memory_mib": 2048, "cpus": 1, "since": at, "reason": "cpu", "hold": False}
        for at in times
        for kind in ("work", "ci", "work")
    ]
    counts = {"session": 0, "work": 150, "ci": 3}
    watch.desk.execute(
        "INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries) VALUES (%s, %s, %s, %s)",
        own,
        watch.now() - timedelta(seconds=read.STALE_SECONDS + 1),
        Jsonb(counts),
        Jsonb(entries),
    )
    first = reader.get(PATH, params=path).json()
    assert (first["queue"]["counts"], first["queue"]["stale"], first["total"]) == (counts, True, 9)
    listed, totals = walk(reader, PATH, "entries", limit=2, **path)
    assert ([item["since"] for item in listed], totals) == (sorted(item["since"] for item in entries), {9})
    texts = [sorted(json.dumps(item, sort_keys=True) for item in items) for items in (listed, entries)]
    assert texts[0] == texts[1]
    assert walk(reader, PATH, "entries", limit=1, kind="ci", **path)[1] == {3}
    for user in (watch.admin, watch.member):
        for params in (path, {"part": "summary"}, {"part": "devices"}, {"part": "vms", "device": own}):
            assert user.browser.get(PATH, params=params).status_code == 403
    watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", own)
    assert reader.get(PATH, params=path).json() == empty


def test_the_organizations_of_a_device_are_read_by_pages(watch: Watch) -> None:
    """A device of a part names its first ten organizations and the number the build counted; `part=orgs` gives all by
    ID, none for a device that is unknown or removed, and only to a platform admin."""
    reader = admin(watch).browser
    own = watch.own.id
    path = {"part": "orgs", "device": own}
    watch.desk.execute(
        "WITH made AS (INSERT INTO hub.org"
        " (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " SELECT ('0190f000-0000-7000-8000-' || lpad(n::text, 12, '0'))::uuid, n %% 2 = 0, gen_random_uuid(), %s,"
        " now(), 0, '' FROM generate_series(1, 120) n RETURNING id)"
        " INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " SELECT id, %s, 'device', 'device', 0 FROM made",
        watch.admin.id,
        own,
    )
    served = watch.desk.rows(
        "SELECT org_id::text FROM hub.org_member WHERE principal_id = %s AND removed_seq IS NULL ORDER BY org_id", own
    )
    every = [row[0] for row in served]
    built(reader)
    device = reader.get(PATH, params={"part": "device", "device": own}).json()["devices"][0]
    assert (device["org_ids"], device["org_ids_truncated"]) == (every[: fleet_pages.ORGS_SHOWN], True)
    assert device["orgs_total"] == len(every) > fleet.ORG_IDS_MAX
    found, totals = walk(reader, PATH, "orgs", limit=50, **path)
    assert ([org["org_id"] for org in found], totals) == (every, {len(every)})
    assert walk(reader, PATH, "orgs", limit=50, sort="oldest", **path) == (found, totals)
    assert walk(reader, PATH, "orgs", limit=50, sort="newest", **path) == (found[::-1], totals)
    asked = {**path, "limit": "1"}
    own_order = reader.get(PATH, params=asked).json()["next_before"]
    turned = reader.get(PATH, params={**asked, "sort": "newest"}).json()["next_before"]
    assert refused(reader, PATH, **asked, before=turned) == ["/before"]
    assert refused(reader, PATH, **asked, sort="newest", before=own_order) == ["/before"]
    assert refused(reader, PATH, **{**asked, "device": watch.shared.id}, sort="newest", before=turned) == ["/before"]
    whole = {org["org_id"]: org for org in reader.get(PATH).json()["orgs"]}
    assert [org for org in found if org["org_id"] in whole] == [whole[org] for org in every if org in whole]
    for before in ("x", ordered.cursor(("x",)), ordered.cursor((1,))):
        assert refused(reader, PATH, before=before, **path) == ["/before"]
    assert refused(reader, PATH, part="orgs") == ["/device"]
    assert refused(reader, PATH, kind="org", **path) == ["/kind"]
    for user in (watch.admin, watch.member):
        assert user.browser.get(PATH, params=path).status_code == 403
    absent = {**path, "device": watch.member.id}

    def nothing_of(asked: dict[str, str], others: str) -> None:
        """A device the answer does not list gives no organization, and refuses a wrong cursor as every device does."""
        fitting = ordered.cursor((views.NEWEST, asked["device"], every[0]))
        for given in ({}, {"before": own_order}, {"sort": "newest"}, {"sort": "newest", "before": fitting}):
            empty = reader.get(PATH, params={**asked, **given}).json()
            assert (empty["orgs"], empty["next_before"], empty["total"]) == ([], None, 0), given
        for wrong in ("x", ordered.cursor(("x",)), others):
            assert refused(reader, PATH, **asked, before=wrong) == ["/before"]
            assert refused(reader, PATH, **asked, sort="newest", before=wrong) == ["/before"]

    nothing_of(absent, turned)
    watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", own)
    laid(reader)
    nothing_of(path, ordered.cursor((views.NEWEST, watch.member.id, every[0])))


def _without_total(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{key: value for key, value in device.items() if key != "vms_total"} for device in devices]


def test_the_pages_show_an_operators_change_at_once(watch: Watch) -> None:
    """A pause, a class and a removal since the build are in every page and figure as in the whole answer, whose figures
    are those of the lists it holds then: the hub counted them when it laid the change over the stored answer
    (`fleet_store.lay`, KONZEPT E-101)."""
    reader = admin(watch).browser
    scene(watch)
    built(reader)
    before = reader.get(PATH).json()
    watch.desk.execute(
        "UPDATE hub.device SET placement_paused_at = %s, placement_paused_by = %s, placement_pause_reason = %s,"
        " vm_class = 'M5' WHERE id = %s",
        watch.now(),
        watch.admin.id,
        '],"vms":[{"vm_id":"x"',
        watch.own.id,
    )
    laid(reader)

    def check(devices: int) -> None:
        whole = reader.get(PATH).json()
        assert (len(whole["devices"]), whole["summary"]["devices"]) == (devices, devices)
        expected = fleet.summary_of(whole["devices"], whole["vms"])
        assert whole["summary"] == expected
        assert whole["hardware_total"] == fleet.hardware_total(whole["devices"])
        assert whole["work_state"] == fleet.work_state_of(whole["devices"], whole["vms"])
        paused = [device["device_id"] for device in whole["devices"] if device["pause"] is not None]
        assert [device["device_id"] for device in _pages(reader, presence="paused")] == paused
        shut = reader.get(PATH, params={"part": "overview", "state": "paused"}).json()
        states = [device["device_id"] for device in whole["devices"] if device["status"]["state"] == "paused"]
        assert sorted(device["device_id"] for device in shut["devices"]) == sorted(states)
        assert shut["total"] == len(states)
        assert (shut["summary"], shut["devices_total"]) == (whole["summary"], devices)
        for params in ({}, {"sort": "state"}, {"sort": "vms", "dir": "desc"}):
            listed = _without_total(_pages(reader, **params))
            assert sorted(listed, key=lambda item: item["device_id"]) == sorted(
                whole["devices"], key=lambda item: item["device_id"]
            )
            if "sort" in params:
                values = [fleet_pages.SORTS[params["sort"]][0](device) for device in listed]
                assert values == sorted(values, reverse="dir" in params)
        vms, totals = walk(reader, PATH, "vms", limit=1, part="vms")
        assert (len(vms), totals or {0}) == (len(whole["vms"]), {len(whole["vms"])})
        assert {vm["device_id"] for vm in vms} == {vm["device_id"] for vm in whole["vms"]}
        figures = reader.get(PATH, params={"part": "summary"}).json()
        first = reader.get(PATH, params={"limit": "200"}).json()
        for found in (figures, first):
            assert (found["devices_total"], found["vms_total"]) == (devices, len(whole["vms"]))
            assert {name: found[name] for name in ("summary", "hardware_total", "work_state")} == {
                name: whole[name] for name in ("summary", "hardware_total", "work_state")
            }
        for device in (watch.own.id, watch.shared.id):
            for presence in (None, "paused"):
                params = {"part": "devices", "device": device, **({} if presence is None else {"presence": presence})}
                alone = reader.get(PATH, params=params).json()
                assert alone["total"] == len(alone["devices"]), params

    check(len(before["devices"]))
    own = next(device for device in reader.get(PATH).json()["devices"] if device["device_id"] == watch.own.id)
    assert (own["pause"]["reason"], own["vm_class"]) == ('],"vms":[{"vm_id":"x"', "M5")
    watch.desk.execute("UPDATE hub.device SET state = 'removed' WHERE id = %s", watch.own.id)
    laid(reader)
    check(len(before["devices"]) - 1)


def test_an_answer_without_its_index_is_read_as_well(watch: Watch) -> None:
    """A hub of an earlier release stores an answer without an index and leaves the one of an older answer in its place
    (`fleet_store.STORE_SQL`): the reader sees by its number that it belongs to another and makes it itself."""
    user = admin(watch)
    reader = user.browser
    scene(watch)
    built(reader)
    idle(reader)
    builder = builds(reader)
    assert builder is not None
    pool, wanted = watch.hub.pool, fleet_pages.asked(part="devices", before=None, limit="200", sort="vms")
    assert wanted is not None

    def page() -> tuple[fleet_store.Copy, Any]:
        stored = fleet_store.read(pool, UUID(user.id), fleet_store.Copies())
        assert stored is not None
        return stored.copy, json.loads(fleet_pages.cut(stored.view, wanted, stored.orgs, {}))

    copy, prepared = page()
    assert (copy.pages is None, copy.checks) == (False, None)
    watch.desk.execute("UPDATE hub.fleet_answer SET seq = seq + 1")
    copy, made = page()
    assert (copy.pages, copy.checks) == (None, [])
    assert made == prepared
    watch.desk.execute("UPDATE hub.fleet_answer SET pages = NULL, pages_of = NULL")
    assert page()[1] == prepared


def test_an_index_finds_the_rows_whatever_their_texts_hold(watch: Watch) -> None:
    """Texts with the marks of JSON in them move no row, whether they are ASCII or not, and rows are left out and
    replaced in their places."""
    reader = admin(watch).browser
    scene(watch)
    built(reader)
    body = {key: value for key, value in reader.get(PATH).json().items() if key != fleet.CI_PULLS}
    text = '"],"vms":[{"vm_id":"\u00e9\U0001f600"},{"device_id":"y"}],"orgs":[],"summary":'
    body["devices"] = [{**device, "name_hint": text} for device in body["devices"]]
    vms = len(body["vms"])
    org = body["orgs"][0]["org_id"]
    pull = {"org_id": org, "vm_id": "vm-x", "session_id": None, "sha": "a" * 40, "repo": text, "number": 1}
    answer, places = fleet.encoded(body)
    index = fleet_pages.Index(answer, fleet_pages.prepared(body, places, [pull]))
    assert json.loads(answer) == body
    for kind in fleet.LISTS:
        assert [json.loads(index.text(kind, number)) for number in range(len(body[kind]))] == body[kind]
    assert json.loads(b"[" + index.rows("vms", {0, vms - 1}, {1: b"1"}) + b"]") == [1, *body["vms"][2 : vms - 1]]
    assert json.loads(b"[" + index.rows("vms", set(range(vms)), {}) + b"]") == []
    assert [json.loads(index.pulls(orgs))[0:1] for orgs in ({org}, set())] == [
        [{key: pull[key] for key in fleet.CI_PULL_KEYS}],
        [],
    ]
    assert json.loads(index.pulls({org}, set(range(vms)))) == []  # the entry of no listed VM
    bare = {**body, "devices": [], "vms": [], "orgs": []}
    answer, places = fleet.encoded(bare)
    view = fleet_pages.View(fleet_pages.Index(answer, fleet_pages.prepared(bare, places, [])), None)
    assert (view.totals["devices_total"], view.totals["vms_total"]) == (0, 0)
    assert (view.whole(), json.loads(answer)) == (answer, bare)


def test_the_names_are_ordered_by_their_numbers_and_fit_a_cursor() -> None:
    def full(name: str) -> str:
        return str(fleet_pages.SORTS["name"][0]({"host_name": name})[0])

    assert full("DFX2") < full("dfx10") < full("dfx10a")
    for name in ("é" * 100, "\U0001f600" * 100, '"' * 100, "1 " * 50, "x" * 100):
        beginning, _ = fleet_pages._name_place(full(name))
        assert len(ordered.cursor((beginning, 2 + (2**64 - 1), -(2**128)))) <= paging.CURSOR_MAX  # the longest mark
    # names that differ only behind what a cursor holds, and at the character where it ends
    names = [
        "é",
        *(f"{'é' * 17}{end}" for end in "az"),
        *(f"{'x' * length}{end}" for length in range(80, 100) for end in ("", "a", "z", "é", "\U0001f600")),
    ]
    places = [fleet_pages._name_place(name) for name in sorted(set(names))]
    assert places == sorted(places)
    whole = [place for place in places if not place[1]]
    assert len(set(whole)) == len(whole) < len(places)


@pytest.mark.parametrize("direction", fleet_pages.DIRECTIONS)
def test_a_build_between_two_pages_by_name_moves_no_device(direction: str) -> None:
    """The places of the names change with every build: a name more in front of the walked ones, or one fewer, neither
    repeats nor leaves out a device, also where the names differ only behind what a cursor holds. Where the last device
    itself left or got another name, no other one is left out."""
    long = {1: "x" * 99 + "a", 2: "x" * 99 + "b", 3: "x" * 99 + "b", 4: "x" * 99 + "c"}
    named = {**long, 5: "mini", 6: "mini", 7: "zz"}

    def page(names: dict[int, str], before: str | None = None, limit: int = 1) -> tuple[list[int], str | None]:
        devices: list[dict[str, Any]] = [
            {
                **{"device_id": f"0190f000-0000-7000-8000-00000000000{number}", "host_name": name, "kind": "org"},
                **{"state": "active", "online": True, "pause": None, "capacity_low": False, "latest": None},
                **{"cpu_share": None, "group_counts": {}, "active": {"sessions": 0, "vms": 0}, "load_use": None},
                **{"status": {"state": "online", "reasons": []}, "owner_org": None, "org_ids": [], "stale": True},
            }
            for number, name in names.items()
        ]
        body: dict[str, Any] = {"devices": devices, "vms": [], "orgs": [], "images": []}
        answer, places = fleet.encoded(body)
        view = fleet_pages.View(fleet_pages.Index(answer, fleet_pages.prepared(body, places, [])), None)
        wanted = fleet_pages.asked(part="devices", before=before, limit=str(limit), sort="name", dir=direction)
        assert wanted is not None
        found = json.loads(fleet_pages.cut(view, wanted, set(), {}))
        assert found["total"] == len(names)
        return [int(item["device_id"][-1]) for item in found["devices"]], found["next_before"]

    order = {"asc": [6, 5, 1, 3, 2, 4, 7], "desc": [7, 4, 3, 2, 1, 6, 5]}[direction]
    assert page(named, limit=200) == (order, None)
    more, fewer = {**named, 8: "a", 9: "xa"}, {number: name for number, name in named.items() if number != 6}
    walked: list[int] = []
    before = None
    for turn in range(len(named)):
        rows, before = page((more, named)[turn % 2], before)
        walked += [number for number in rows if number in named]
        if before is None:
            break
    rest, _ = page(more, before, limit=200) if before is not None else ([], None)
    assert [*walked, *(number for number in rest if number in named)] == order
    for last in (1, 2, 3, 4):
        behind = order[order.index(last) + 1 :]
        _, after = page(named, limit=order.index(last) + 1)
        assert [number for number in page(more, after, limit=200)[0] if number in named] == behind
        assert page(fewer, after, limit=200)[0] == [number for number in behind if number != 6]
        for gone in ({n: name for n, name in named.items() if n != last}, {**named, last: "a"}):
            again = page(gone, after, limit=200)[0]
            assert {number for number in behind if number in gone} <= {*again, last}
            assert set(again) <= {*behind, *long}
        # another name with the same beginning, further back or further on: every device behind it still comes
        for end in ("0", "zz"):
            again = page({**named, last: "x" * 99 + end}, after, limit=200)[0]
            assert set(behind) <= {*again, last}
            assert set(again) <= {*behind, *long}
    # the same for a name a cursor holds whole: the devices of one name go on behind the ID of the one that left
    _, after = page(named, limit=order.index(6) + 1)
    assert page(fewer, after, limit=200)[0] == order[order.index(6) + 1 :]
    # an ID that is none, and one of the other direction, are the place in front of the long names
    for wrong in (2**129, -(2**129)):
        rows = page(named, ordered.cursor(("x" * 87, 1, wrong)), limit=200)[0]
        assert rows == [number for number in order if number in long] + ([7] if direction == "asc" else [6, 5])


def test_long_names_are_walked_in_their_order(watch: Watch) -> None:
    """Two devices whose names differ only at the end, behind what a cursor holds (Review 2 of #3272)."""
    reader = admin(watch).browser
    scene(watch)
    for device, end in ((watch.own.id, "z"), (watch.shared.id, "a")):
        watch.desk.execute("UPDATE hub.device SET name_hint = %s WHERE id = %s", "é" * 99 + end, device)
    built(reader)
    for direction, expected in (("asc", ["a", "z"]), ("desc", ["z", "a"])):
        listed, _ = walk(reader, PATH, "devices", limit=1, part="devices", sort="name", dir=direction, q="é" * 99)
        assert [item["name_hint"][-1] for item in listed] == expected
