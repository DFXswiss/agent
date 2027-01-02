"""U-HUB-outbox (task 01a298c9): the set-based writes of a `metrics` item (`handlers_metrics.store`: one statement for
the newest of each entity, one for the samples) store exactly what one statement per sample and per entity stored
(develop 6d9ffc6, `SAMPLE_ROW` and `LATEST_ROW` below) while no other push claims the same work VM.

Every `metrics` item of these tests runs both inside the real push, in the item's own transaction (`Writes`): the
reference statements on copies of `hub.metric_sample` and `hub.metric_latest` taken just before the item's writes
(temporary tables with the same columns, defaults, keys and checks), the hub's statements on the tables themselves;
afterwards both hold the same rows, every column compared, `received_at` included. The items cover every column with
its edge values (NULL, 0, the largest count, six decimals, rounded tiny floats, no alarm, every alarm), a key twice in
one item with other values, a key already stored, an older newest sample, and random items over a growing store.
"""

from __future__ import annotations

import random
import threading
from dataclasses import dataclass, field
from typing import Any

import psycopg
import pytest
from psycopg import Cursor, sql

from agent_hub.outbox import handlers_metrics
from agent_hub.outbox.handlers_metrics import COLUMNS, LATEST_VALUES
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.outbox.support import Outbox, item, new_vm, sample

KEYS = ("entity_kind", "entity_id", "ts", "device_id", "session_id")
SAMPLE_ROW = (
    f"INSERT INTO ref_sample ({', '.join([*KEYS, *COLUMNS])}) VALUES ({', '.join(['%s'] * (5 + len(COLUMNS)))})"
    " ON CONFLICT DO NOTHING"
)
_LATEST = ("entity_kind", "entity_id", "ts", "device_id", "session_id", "state", *LATEST_VALUES)
LATEST_ROW = (
    f"INSERT INTO ref_latest AS l ({', '.join(_LATEST)}) VALUES ({', '.join(['%s'] * len(_LATEST))})"
    " ON CONFLICT (entity_kind, entity_id) DO UPDATE SET "
    + ", ".join(f"{name} = EXCLUDED.{name}" for name in _LATEST[2:])
    + " WHERE l.ts < EXCLUDED.ts"
)
"""The reference of the newest row: develop 6d9ffc6's statement per entity, with the figures of the newest sample that
`hub.metric_latest` keeps since migration `20261223013000_metric_latest_values` (`LATEST_VALUES`)."""
COPIES = (
    "DROP TABLE IF EXISTS ref_sample, ref_latest",
    "CREATE TEMP TABLE ref_sample (LIKE hub.metric_sample INCLUDING ALL) ON COMMIT DROP",
    "CREATE TEMP TABLE ref_latest (LIKE hub.metric_latest INCLUDING ALL) ON COMMIT DROP",
    "INSERT INTO ref_sample SELECT * FROM hub.metric_sample",
    "INSERT INTO ref_latest SELECT * FROM hub.metric_latest",
)
DIFFERENCE = (
    "SELECT (SELECT count(*) FROM (TABLE hub.{0} EXCEPT ALL TABLE ref_{1}) a),"
    " (SELECT count(*) FROM (TABLE ref_{1} EXCEPT ALL TABLE hub.{0}) b),"
    " (SELECT count(*) FROM hub.{0}), (SELECT count(*) FROM ref_{1})"
)
ORIGINAL = handlers_metrics.store
MAX_COUNT = 2**53 - 1


@dataclass
class Writes:
    """The reference and the hub's writes over every `metrics` item (module docstring). No other push writes in these
    tests, so no claim is lost."""

    compared: list[tuple[int, int]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(
        self,
        cursor: Cursor[Any],
        rows: list[tuple[Any, ...]],
        latest: list[tuple[Any, ...]],
        fresh: dict[str, handlers_metrics.Seen],
    ) -> set[str]:
        for statement in COPIES:
            cursor.execute(statement)
        lost = ORIGINAL(cursor, rows, latest, fresh)
        assert lost == set()
        cursor.executemany(SAMPLE_ROW, rows)
        cursor.executemany(LATEST_ROW, latest)
        for table, copy in (("metric_sample", "sample"), ("metric_latest", "latest")):
            found = cursor.execute(DIFFERENCE.format(table, copy)).fetchone()
            assert found is not None
            only_hub, only_reference, stored, copied = found
            assert (only_hub, only_reference) == (0, 0), (table, only_hub, only_reference)
            assert stored == copied, table
        with self.lock:
            self.compared.append((len(rows), len(latest)))
        return lost


@pytest.fixture
def writes(outbox: Outbox, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> Writes:
    """The reference copies are temporary tables of the hub's own connection: this test's throwaway database lets its
    writer role create them (the hub's databases do not); test setup, reported as such."""
    admin_params = {**migrated_db.admin_params, "dbname": migrated_db.name}
    with statement_budget.fixture_setup("writes"), psycopg.connect(**admin_params, autocommit=True) as admin:
        admin.execute(
            sql.SQL("GRANT TEMPORARY ON DATABASE {} TO {}").format(
                sql.Identifier(migrated_db.name), sql.Identifier(migrated_db.writer_role)
            )
        )
    found = Writes()
    monkeypatch.setattr(handlers_metrics, "store", found)
    return found


def test_every_column_and_its_edge_values_are_stored_alike(outbox: Outbox, writes: Writes) -> None:
    _task, session = outbox.session()
    vm = new_vm()
    assert outbox.statuses(outbox.vm(1, vm)) == [(1, "ok", None)]
    full = {
        "cpu_ratio": 1.234567,
        "mem_used_bytes": MAX_COUNT,
        "mem_limit_bytes": 0,
        "cpus": 1024,
        "guest_mem_total_bytes": 8 * 2**30,
        "guest_mem_available_bytes": 2**30,
        "mem_reserve_bytes": 820 * 2**20,
        "swap_total_bytes": 0,
        "mem_psi_some_avg10": 99.999999,
        "mem_psi_some_avg60": 0.0000004,  # rounded to 0.0 by the body
        "mem_psi_full_avg10": 0.1,
        "mem_psi_full_avg60": 100,
        "oom_kills": MAX_COUNT,
        "mem_state": "full",
        "mem_alarms": ["reserve", "pressure", "oom"],
        "cpu_busy_ratio": 0.333333,
        "cpu_job_busy_ratio": 1,
        "cpu_psi_some_avg10": 12.5,
        "cpu_psi_some_total_usec": MAX_COUNT,
        "load1": 1_000_000,
        "cpu_probe": "unavailable",
        "reachable": False,
        "state": "deleted",
    }
    bare = {**{key: full[key] for key in ("guest_mem_total_bytes", "guest_mem_available_bytes", "mem_reserve_bytes")}}
    ts = outbox.now(-10)
    samples = [
        sample("workvm", "wvm-0000f001", ts, session_id=session, **full),
        sample("workvm", "wvm-0000f002", ts, session_id=session, **bare, mem_state="ok", mem_alarms=[]),
        sample("workvm", "wvm-0000f003", ts, session_id=session, cpu_ratio=None, mem_used_bytes=None),
        sample("vm", vm, ts, cpus=1, **bare, mem_state="tight", mem_alarms=["pressure"]),
        sample("device", outbox.device.id, ts, free_mem_bytes=MAX_COUNT, cpu_vm_ratio=2.25, cpu_platform_ratio=0),
        sample("session", session, ts, state="idle"),
        # the same key again with other values: the first one is kept
        sample("workvm", "wvm-0000f001", ts, session_id=session, cpu_ratio=0.5, state="running"),
        # an older sample of the same work VM after the newer one
        sample("workvm", "wvm-0000f003", outbox.now(-20), session_id=session, state="starting"),
    ]
    assert outbox.statuses(item(2, "metrics", {"samples": samples})) == [(2, "ok", None)]
    assert writes.compared[-1] == (len(samples), 6)
    # the next item: one key already stored, a newer and an older newest sample
    again = [
        samples[0],
        sample("workvm", "wvm-0000f002", outbox.now(), session_id=session, state="stopped"),
        sample("workvm", "wvm-0000f003", outbox.now(-30), session_id=session),
    ]
    assert outbox.statuses(item(3, "metrics", {"samples": again})) == [(3, "ok", None)]
    assert writes.compared[-1] == (3, 3)
    # beside the comparison with the reference, what the first sample of a key stored, by value
    stored = outbox.desk.rows(
        "SELECT mem_psi_some_avg60, mem_alarms, cpus, state, reachable FROM hub.metric_sample"
        " WHERE entity_id = 'wvm-0000f001'"
    )
    assert stored == [(0.0, ["reserve", "pressure", "oom"], 1024, "deleted", False)]
    split = outbox.desk.rows(
        "SELECT entity_kind, cpu_vm_ratio, cpu_platform_ratio FROM hub.metric_sample WHERE cpu_vm_ratio IS NOT NULL"
    )
    assert split == [("device", 2.25, 0.0)]
    alarms = outbox.desk.rows("SELECT entity_id, mem_alarms FROM hub.metric_sample WHERE entity_kind <> 'device'")
    assert sorted(map(str, alarms)) == sorted(
        map(
            str,
            [
                ("wvm-0000f001", ["reserve", "pressure", "oom"]),
                ("wvm-0000f002", []),
                ("wvm-0000f002", None),
                ("wvm-0000f003", None),
                ("wvm-0000f003", None),
                ("wvm-0000f003", None),
                (vm, ["pressure"]),
                (session, None),
            ],
        )
    )


def test_an_item_without_a_kept_sample_writes_nothing(outbox: Outbox, writes: Writes) -> None:
    _task, mine = outbox.session()
    _task, second = outbox.session()
    first = [sample("workvm", "wvm-0000f101", outbox.now(), session_id=mine)]
    assert outbox.statuses(item(1, "metrics", {"samples": first})) == [(1, "ok", None)]
    dropped = [sample("workvm", "wvm-0000f101", outbox.now(1), session_id=second)]
    assert outbox.statuses(item(2, "metrics", {"samples": dropped})) == [(2, "ok", None)]
    assert writes.compared == [(1, 1), (0, 0)]  # the second item kept no sample, and both versions stored nothing
    assert outbox.desk.rows("SELECT count(*) FROM hub.metric_sample") == [(1,)]


def test_random_items_are_stored_alike(outbox: Outbox, writes: Writes) -> None:
    """60 items of up to 40 samples with repeated keys and times over a growing store."""
    _task, session = outbox.session()
    vms = [new_vm() for _ in range(3)]
    for seq, vm in enumerate(vms, 1):
        assert outbox.statuses(outbox.vm(seq, vm)) == [(seq, "ok", None)]
    pick = random.Random(1912)
    seq = len(vms)
    for _ in range(60):
        samples = []
        for _ in range(pick.randint(1, 40)):
            ts = outbox.now(-pick.randint(0, 20))
            values: dict[str, Any] = {
                "cpu_ratio": pick.choice([None, 0.0, round(pick.random() * 4, 6)]),
                "state": pick.choice(["running", "starting", "stopped"]),
                "uptime_seconds": pick.choice([None, 0, pick.randint(0, MAX_COUNT)]),
            }
            kind = pick.choice(["workvm", "workvm", "vm", "device", "session"])
            if kind == "workvm":
                alarms = pick.choice([None, [], ["oom"], ["reserve", "oom"]])
                memory: dict[str, Any] = {}
                if alarms is not None:
                    memory = {"guest_mem_total_bytes": 4, "guest_mem_available_bytes": 1, "mem_reserve_bytes": 1}
                    memory |= {"mem_state": "ok", "mem_alarms": alarms}
                wvm = f"wvm-0000f2{pick.randint(0, 15):02x}"
                one = sample("workvm", wvm, ts, session_id=session, **values, **memory)
            elif kind == "vm":
                one = sample("vm", pick.choice(vms), ts, **values, **pick.choice([{}, {"cpus": 2}]))
            elif kind == "device":
                split = {"cpu_vm_ratio": pick.choice([None, 0.0, 3.5]), "cpu_platform_ratio": pick.choice([None, 0.25])}
                one = sample("device", outbox.device.id, ts, **values, **pick.choice([{}, split]))
            else:
                one = sample("session", session, ts, **values)
            samples.append(one)
        seq += 1
        assert outbox.statuses(item(seq, "metrics", {"samples": samples})) == [(seq, "ok", None)]
    assert len(writes.compared) == 60
    assert sum(count for count, _ in writes.compared) > 600
