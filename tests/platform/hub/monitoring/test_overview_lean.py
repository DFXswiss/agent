"""U-HUB-monitoring (V57, #2273, release suites run 51277376431): `GET /v1/monitoring/overview` reads the newest sample
of every listed entity of the four kinds in one statement (`read.latest_samples_of`), passes its ID lists as array
literals (`agent_hub.db.arrays.entity_array`, `uuid_array`) and judges every sample once against the hub clock
(`read.Staleness`) - with the same answers. Red on develop d1ad0a53: one `latest_samples` statement per kind, and
neither `Staleness` nor `entity_array` existed."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import format_time
from agent_hub.db.arrays import ENTITY_TEXT_MAX, entity_array
from agent_hub.monitoring import read
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_workvm import WVM, overview


def test_the_overview_reads_the_samples_of_every_kind_in_one_statement(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = watch.mine.default_wg
    _task, session = watch.session(watch.own, default)
    vm = watch.vm(watch.own, default)
    watch.sample("device", watch.own.id, watch.own, age=5)
    watch.sample("vm", vm, watch.own, age=5)
    watch.sample("session", session, watch.own, age=90)
    watch.sample("workvm", WVM, watch.own, age=5, session=session, state="running")
    calls: list[dict[str, Any]] = []
    real = read.latest_samples_of

    def counted(connection: Any, wanted: Any) -> Any:
        calls.append({kind: sorted(ids) for kind, ids in wanted.items()})
        return real(connection, wanted)

    def refused(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("one statement per kind")

    monkeypatch.setattr(read, "latest_samples_of", counted)
    monkeypatch.setattr(read, "latest_samples", refused)
    found = overview(watch, watch.member)
    assert len(calls) == 1
    assert set(calls[0]) == {"device", "vm", "session", "workvm"}
    device = next(item for item in found["devices"] if item["device_id"] == watch.own.id)
    assert (device["latest"] is not None, device["stale"]) == (True, False)
    assert next(item for item in found["vms"] if item["vm_id"] == vm)["stale"] is False
    listed = next(item for item in found["sessions"] if item["session_id"] == session)
    assert (listed["latest"] is not None, listed["stale"]) == (True, True)  # 90 s old
    assert [(item["workvm_id"], item["stale"]) for item in found["workvms"]] == [(WVM, False)]


def test_latest_samples_of_answers_every_kind_also_without_ids(watch: Watch) -> None:
    with watch.hub.pool.connection() as connection:
        assert read.latest_samples_of(connection, {"vm": [], "workvm": []}) == {"vm": {}, "workvm": {}}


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
