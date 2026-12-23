"""U-HUB-monitoring (V57, #2273, release suites run 51277376431): `GET /v1/monitoring/overview` passes the ID lists of
its sample and usage reads as array literals (`agent_hub.db.arrays.entity_array`, `uuid_array`) instead of lists
psycopg dumps element by element, and judges every sample once against the hub clock (`read.Staleness`) - with the
same answers. Red on develop d1ad0a53: the lists went as Python lists, and neither `Staleness` nor `entity_array`
existed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db.arrays import ENTITY_TEXT_MAX, entity_array
from agent_hub.monitoring import read
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_workvm import WVM, overview


def test_the_overview_passes_its_id_lists_as_array_literals_and_judges_each_sample_once(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = watch.mine.default_wg
    _task, session = watch.session(watch.own, default)
    vm = watch.vm(watch.own, default)
    watch.sample("device", watch.own.id, watch.own, age=5)
    watch.sample("vm", vm, watch.own, age=5)
    watch.sample("session", session, watch.own, age=90)
    watch.sample("workvm", WVM, watch.own, age=5, session=session, state="running")
    lists: list[str] = []
    real_execute = psycopg.Connection.execute

    def execute(self: Any, query: Any, params: Any = None, **kwargs: Any) -> Any:
        # every parameter of a statement of the overview: no Python list or tuple (an array goes as its literal)
        values = params.values() if isinstance(params, dict) else (params or ())
        lists.extend(str(query)[:60] for value in values if isinstance(value, list | tuple))
        return real_execute(self, query, params, **kwargs)

    judged: list[int] = []
    real_call = read.Staleness.__call__

    def counted(self: Any, latest: Any) -> bool:
        judged.append(1)
        return real_call(self, latest)

    monkeypatch.setattr(read.Staleness, "__call__", counted)
    with monkeypatch.context() as patch:
        patch.setattr(psycopg.Connection, "execute", execute)
        with watch.hub.pool.connection() as connection:
            online = watch.hub.config.device_online_seconds
            found = read.overview(connection, UUID(watch.mine.id), UUID(watch.member.id), watch.now(), online)
    assert [text for text in lists if "metric_sample" in text or "usage_counter" in text] == []
    assert judged  # every staleness of the answer through `Staleness`
    device = next(item for item in found["devices"] if item["device_id"] == watch.own.id)
    assert (device["latest"] is not None, device["stale"]) == (True, False)
    assert next(item for item in found["vms"] if item["vm_id"] == vm)["stale"] is False
    listed = next(item for item in found["sessions"] if item["session_id"] == session)
    assert (listed["latest"] is not None, listed["stale"]) == (True, True)  # 90 s old
    assert [(item["workvm_id"], item["stale"]) for item in found["workvms"]] == [(WVM, False)]
    assert overview(watch, watch.member)["workvms"][0]["stale"] is False  # the route answers the same


def test_staleness_judges_as_is_stale_at_every_boundary() -> None:
    """`Staleness` gives `is_stale`'s answer for no sample and for samples around `STALE_SECONDS`, also when the
    sample's `ts` equals the text of the cutoff and the hub clock holds microseconds the text drops."""
    for now in (
        datetime(2026, 12, 23, 13, 0, 0, tzinfo=UTC),
        datetime(2026, 12, 23, 13, 0, 0, 999, tzinfo=UTC),
        datetime(2026, 12, 23, 13, 0, 0, 1500, tzinfo=UTC),
    ):
        judge = read.Staleness(now)
        assert judge(None) is read.is_stale(None, now) is True
        for offset_us in (-2000, -1001, -1000, -999, -1, 0, 1, 999, 1000, 1001, 2000, 10**6):
            at = now - timedelta(seconds=read.STALE_SECONDS) + timedelta(microseconds=offset_us)
            sample = {"ts": format_time(at)}
            assert judge(sample) is read.is_stale(sample, now), (now, offset_us)
        cutoff = {"ts": judge.cutoff}
        assert judge(cutoff) is read.is_stale(cutoff, now)


def test_entity_array_writes_entity_ids_and_refuses_anything_else() -> None:
    ids = ["vm-0a1b2c3d", "wvm-0a1b2c3d", "01930099-0000-7000-8000-0000000000ff", "workvm"]
    assert entity_array(ids) == "{" + ",".join(ids) + "}"
    assert entity_array([]) == "{}"
    for bad in ("", "NULL", "null", "a,b", "{a}", 'a"b', "a b", "a\\b", "é", "x" * (ENTITY_TEXT_MAX + 1)):
        with pytest.raises(ValueError, match="entity IDs"):
            entity_array(["vm-0a1b2c3d", bad])
