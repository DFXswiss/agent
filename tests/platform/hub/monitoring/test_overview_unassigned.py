"""U-HUB-monitoring (the unassigned entries page by page): `GET /v1/monitoring/overview?part=unassigned` - the VMs of an
unlisted device and the sessions without a listed VM, in the order and with the number the whole overview gives
(03-api.md section 4.11) -, and in the same way the VMs of a device, the sessions of a VM and the work VMs of a
session."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.monitoring import capacity, read, routes
from agent_hub.workgroups import read as workgroups_read
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_overview import USAGE, add_usage, by, overview
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.walking import refused, walk

ROUTE = "/v1/monitoring/overview"
FIXTURES = Path(__file__).resolve().parents[4] / "contracts/fixtures/api"
DEEP = b64u_encode(b"[" * 12000)
"""A cursor of JSON nested deeper than the decoder reads (a `RecursionError`)."""


def get(watch: Watch, actor: Any, **params: str) -> Any:
    return actor.browser.get(ROUTE, params={"org": watch.mine.id, **params})


def page(watch: Watch, actor: Any, **params: str) -> dict[str, Any]:
    response = get(watch, actor, part="unassigned", **params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def entries(body: dict[str, Any]) -> list[str]:
    """The IDs of the page's entries in the order of the tree: its VMs, then the sessions on none of them."""
    vms = [item["vm_id"] for item in body["vms"]]
    return vms + [item["session_id"] for item in body["sessions"] if item["vm_id"] not in vms]


def pages(watch: Watch, actor: Any, limit: int) -> list[dict[str, Any]]:
    found = [page(watch, actor, limit=str(limit))]
    while found[-1]["next_before"] is not None:
        found.append(page(watch, actor, limit=str(limit), before=found[-1]["next_before"]))
    return found


@dataclass
class Estate:
    """`vms` of an unlisted device (newest first), `on_vm` the sessions on the first of them, `loose` the sessions the
    admin sees without a listed VM, both the most recently active first."""

    vms: list[str]
    on_vm: list[str]
    loose: list[str]


def active(watch: Watch, session: str, age: float, vm: str | None) -> str:
    watch.desk.execute(
        "UPDATE hub.session SET active_at = %s, vm_id = %s WHERE id = %s",
        watch.now() - timedelta(seconds=age),
        vm,
        session,
    )
    return session


def estate(watch: Watch) -> Estate:
    """Two VMs of a device that left the org, two sessions on the first; loose sessions: without a VM, on a deleted VM,
    one that ended a minute ago and one in the workgroup only the admin reads; beside them a listed VM with a session,
    a session that ended long ago and a deleted VM of the device that left."""
    wg = watch.mine.default_wg
    vms = [watch.vm(watch.shared, wg) for _ in range(2)]
    for age, vm in enumerate(vms):
        watch.desk.execute(
            "UPDATE hub.vm SET created_at = %s WHERE id = %s", watch.now() - timedelta(hours=1 + age), vm
        )
    watch.vm(watch.shared, wg, "deleted")
    watch.desk.execute(
        "UPDATE hub.org_member SET removed_seq = 99 WHERE org_id = %s AND principal_id = %s",
        watch.mine.id,
        watch.shared.id,
    )
    gone, listed = watch.vm(watch.own, wg, "deleted"), watch.vm(watch.own, wg)

    def session(age: float, vm: str | None = None, *, where: str = wg, ended: float | None = None) -> str:
        found = active(watch, watch.session(watch.own, where)[1], age, vm)
        if ended is not None:
            watch.desk.execute(
                "UPDATE hub.session SET ended_at = %s WHERE id = %s", watch.now() - timedelta(minutes=ended), found
            )
        return found

    session(1, listed)
    session(2, ended=60)
    return Estate(
        vms=vms,
        on_vm=[session(5, vms[0]), session(7, vms[0], ended=1)],
        loose=[session(3), session(10, gone), session(20, ended=1), session(30, where=watch.hidden), session(40)],
    )


@pytest.mark.parametrize("limit", [1, 2, 3, 7, 200])
def test_the_pages_hold_every_unassigned_entry_once_in_the_order_of_the_tree(watch: Watch, limit: int) -> None:
    scene = estate(watch)
    found = pages(watch, watch.admin, limit)
    expected = scene.vms + scene.loose
    assert [entry for body in found for entry in entries(body)] == expected
    assert [len(entries(body)) for body in found[:-1]] == [limit] * (len(found) - 1)
    # the number of all of them on every page, the figure of the monitoring page's link
    whole = overview(watch, watch.admin)
    assert {body["total"] for body in found} == {whole["summary"]["unassigned"]} == {len(expected)}
    assert all(body["devices"] == [] and body["truncated"] is False and "summary" not in body for body in found)


@pytest.mark.parametrize("limit", [1, 2, 3, 200])
def test_the_unassigned_entries_are_read_oldest_first(watch: Watch, limit: int) -> None:
    """`sort=oldest` turns each of the two kinds round, the VMs before the sessions in both orders, with the same number
    of all; `sort=newest` is the page without it."""
    scene = estate(watch)
    found, totals = [], set()
    asked = {"limit": str(limit), "sort": "oldest"}
    while True:
        body = page(watch, watch.admin, **asked)
        found += entries(body)
        totals.add(body["total"])
        if body["next_before"] is None:
            break
        assert len(entries(body)) == limit
        asked["before"] = body["next_before"]
    assert found == [*reversed(scene.vms), *reversed(scene.loose)]
    assert totals == {len(found)}
    assert page(watch, watch.admin, limit=str(limit), sort="newest") == page(watch, watch.admin, limit=str(limit))


def test_entries_of_one_moment_are_read_once_in_either_order(watch: Watch) -> None:
    """The ID breaks the tie in both directions, for the VMs of a device, its sessions and the unassigned entries."""
    wg = watch.mine.default_wg
    vms = [watch.vm(watch.own, wg) for _ in range(3)]
    watch.desk.execute("UPDATE hub.vm SET created_at = %s WHERE id = ANY(%s)", watch.now(), vms)
    on_vm = [active(watch, watch.session(watch.own, wg)[1], 5, vms[0]) for _ in range(3)]
    loose = [active(watch, watch.session(watch.own, wg)[1], 5, None) for _ in range(3)]
    for part, name, key, ids in (
        ({"part": "device", "device": watch.own.id}, "vms", "vm_id", vms),
        ({"part": "vm", "vm": vms[0]}, "sessions", "session_id", on_vm),
        ({"part": "unassigned"}, "sessions", "session_id", loose),
    ):
        params = {"org": watch.mine.id, **part}
        for sort, expected in (("newest", sorted(ids, reverse=True)), ("oldest", sorted(ids))):
            rows, totals = walk(watch.member.browser, ROUTE, name, limit=1, sort=sort, **params)
            assert ([row[key] for row in rows], totals) == (expected, {3}), (part, sort)


def test_a_cursor_belongs_to_its_order_and_to_its_list(watch: Watch) -> None:
    """The cursor of one order, of another device or of another part is refused with `sort=oldest`, never read as a
    place of this list; the cursor of the own order is the one of before."""
    wg = watch.mine.default_wg
    vms = [watch.vm(watch.own, wg) for _ in range(2)]
    other = [watch.vm(watch.shared, wg) for _ in range(2)]
    for vm in (vms[0], other[0]):
        for age in range(2):
            active(watch, watch.session(watch.own, wg)[1], age, vm)
    device = {"part": "device", "device": watch.own.id, "limit": "1"}
    first = get(watch, watch.member, **device).json()["next_before"]
    turned = get(watch, watch.member, **device, sort="oldest").json()["next_before"]
    of_vm = {"part": "vm", "vm": vms[0], "limit": "1"}
    sessions = get(watch, watch.member, **of_vm, sort="oldest").json()["next_before"]
    assert None not in (first, turned, sessions)
    assert get(watch, watch.member, **device, sort="newest", before=first).status_code == 200
    assert get(watch, watch.member, **device, sort="oldest", before=turned).status_code == 200
    wrong: list[dict[str, str]] = [
        {**device, "before": turned},
        {**device, "sort": "newest", "before": turned},
        {**device, "sort": "oldest", "before": first},
        {**device, "device": watch.shared.id, "sort": "oldest", "before": turned},
        {**of_vm, "vm": other[0], "sort": "oldest", "before": sessions},
        {"part": "unassigned", "sort": "oldest", "before": turned},
        {"part": "unassigned", "sort": "oldest", "before": sessions},
    ]
    for params in wrong:
        assert refused(watch.member.browser, ROUTE, org=watch.mine.id, **params) == ["/before"], params


def test_a_page_carries_what_hangs_below_its_entries_as_the_overview_shows_it(watch: Watch) -> None:
    scene = estate(watch)
    watch.sample("vm", scene.vms[0], watch.shared, age=5)
    watch.sample("session", scene.loose[0], watch.own, age=5)
    add_usage(watch, scene.on_vm[0])
    watch.sample("workvm", "wvm-0d000001", watch.own, age=5, session=scene.on_vm[0])
    watch.sample("workvm", "wvm-0d000002", watch.own, age=120, session=scene.loose[0])
    watch.sample("workvm", "wvm-0d000003", watch.own, age=5, session=scene.loose[1])
    watch.sample("workvm", "wvm-0d000004", watch.own, age=5, session=scene.loose[0], state="deleted")
    first = page(watch, watch.admin, limit="3")
    whole = overview(watch, watch.admin)
    assert entries(first) == [*scene.vms, scene.loose[0]]
    assert [item["session_id"] for item in first["sessions"]] == [*scene.on_vm, scene.loose[0]]
    assert first["sessions"][0]["usage"]["requests"] == USAGE["requests"]
    assert {item["workvm_id"] for item in first["workvms"]} == {"wvm-0d000001", "wvm-0d000002"}
    for kind in ("vms", "sessions", "workvms"):
        assert all(item in whole[kind] for item in first[kind]), kind
    # the VMs of the first page are not carried again: the sessions on them neither
    second = page(watch, watch.admin, limit="3", before=first["next_before"])
    assert (second["vms"], entries(second)) == ([], scene.loose[1:4])
    assert [item["workvm_id"] for item in second["workvms"]] == ["wvm-0d000003"]


def test_the_sessions_on_the_vms_of_a_page_are_cut_and_said(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    scene = estate(watch)
    monkeypatch.setattr(read, "CHILDREN_MAX", 1)
    body = page(watch, watch.admin, limit="1")
    assert [item["session_id"] for item in body["sessions"]] == scene.on_vm[:1]
    assert body["truncated"] is True
    # the number of the VM's sessions counts those the cap cut as well
    vm = by(overview(watch, watch.admin)["vms"], "vm_id")[scene.vms[0]]
    assert body["vms"][0]["sessions_total"] == vm["sessions_total"] > 1


def test_a_member_sees_only_the_entries_of_readable_workgroups(watch: Watch) -> None:
    scene = estate(watch)
    hidden = scene.loose[3]
    body = page(watch, watch.member)
    assert entries(body) == [*scene.vms, *(session for session in scene.loose if session != hidden)]
    assert (body["total"], body["next_before"]) == (len(scene.vms) + len(scene.loose) - 1, None)
    # a VM of a workgroup the member does not read is no listed one: its session in a readable workgroup is unassigned
    active(watch, scene.loose[0], 3, watch.vm(watch.own, watch.hidden))
    assert scene.loose[0] in entries(page(watch, watch.member))
    assert scene.loose[0] not in entries(page(watch, watch.admin))
    stranger = get(watch, watch.other.founder, part="unassigned")
    assert (stranger.status_code, stranger.json()["error"]) == (404, "not_found")


def test_the_vms_of_a_retired_device_are_unassigned(watch: Watch) -> None:
    vm = watch.vm(watch.own, watch.mine.default_wg)
    assert page(watch, watch.admin)["total"] == 0
    watch.desk.execute(
        "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'gone'"
        " WHERE id = %s",
        watch.now(),
        watch.admin.id,
        watch.own.id,
    )
    body = page(watch, watch.admin)
    assert (entries(body), body["total"]) == ([vm], 1)
    assert overview(watch, watch.admin)["summary"]["unassigned"] == 1


def test_a_vm_of_a_device_the_cap_of_the_list_cut_is_not_unassigned(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The figure of the overview and the pages take the devices of the org, whatever the cap of the device list shows
    of them."""
    unknown = estate(watch).vms
    total = page(watch, watch.admin)["total"]
    second = watch.world.device()
    watch.world.join(watch.mine, second, wgs={watch.mine.default_wg: "device"})
    vms = {watch.vm(device, watch.mine.default_wg) for device in (watch.own, second)}
    monkeypatch.setattr(workgroups_read, "DEVICES_MAX", 1)
    whole = overview(watch, watch.admin)
    assert (len(whole["devices"]), whole["devices_truncated"]) == (1, True)
    shown = {device["device_id"] for device in whole["devices"]}
    assert any(vm["device_id"] not in shown for vm in whole["vms"] if vm["vm_id"] in vms)
    body = page(watch, watch.admin)
    assert [vm["vm_id"] for vm in body["vms"]] == unknown
    assert whole["summary"]["unassigned"] == body["total"] == total


def test_every_statement_of_a_page_reads_one_snapshot(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """What commits between two statements of a page is in none of them: a VM that is deleted after the read of the VMs
    would leave its session neither below the VM nor among the sessions without one."""
    scene = estate(watch)
    before = page(watch, watch.admin)
    changed: list[str] = []
    after = read._after

    def between(alias: str, *args: Any, way: str) -> str:
        # `_after` builds the condition of the read of the VMs first, then the one of the read of the sessions
        if alias == "s":
            watch.desk.execute("UPDATE hub.vm SET state = 'deleted' WHERE id = %s", scene.vms[0])
            changed.append(active(watch, watch.session(watch.own, watch.mine.default_wg)[1], 0, None))
        return after(alias, *args, way=way)

    monkeypatch.setattr(read, "_after", between)
    assert page(watch, watch.admin) == before
    assert changed == []  # the first page builds no condition of the sessions
    first = page(watch, watch.admin, limit=str(len(scene.vms) + 1))
    expected = page(watch, watch.admin, before=first["next_before"])
    assert len(changed) == 1
    monkeypatch.setattr(read, "_after", after)
    assert expected["total"] == before["total"]
    assert entries(expected) == scene.loose[1:]
    assert page(watch, watch.admin)["total"] != before["total"]


def test_an_open_session_is_read_by_its_vm(watch: Watch) -> None:
    """The sessions without a listed VM by the counts of the open sessions per VM, folded or not, each entry once: a
    session that moved to a listed VM is none any more, one whose VM was deleted is one."""
    wg = watch.mine.default_wg
    listed, gone = watch.vm(watch.own, wg), watch.vm(watch.own, wg, "deleted")
    found = [active(watch, watch.session(watch.own, wg)[1], age, vm) for age, vm in enumerate((None, gone, listed))]
    assert entries(page(watch, watch.admin)) == found[:2]
    with watch.hub.pool.connection() as connection:
        assert read.fold_session_counts(connection) > 0
    assert entries(page(watch, watch.admin)) == found[:2]
    active(watch, found[0], 0, listed)
    watch.desk.execute("UPDATE hub.vm SET state = 'running' WHERE id = %s", gone)
    assert (entries(page(watch, watch.admin)), page(watch, watch.admin)["total"]) == ([], 0)


def test_the_cursors_of_the_contract_fixtures_are_cursors_of_the_hub() -> None:
    def fixture(name: str) -> dict[str, Any]:
        return dict(json.loads((FIXTURES / name).read_text(encoding="utf-8")))

    usage = fixture("monitoring-runner-usage.response/valid/page.json")
    last = usage["people"][-1]
    assert usage["next_before"] == capacity.person_cursor(last["core_seconds"], last["user_id"])
    asked = fixture("monitoring-runner-usage.request/valid/page.json")
    assert capacity.parse_page(asked["before"], asked["limit"]) is not None
    entry = fixture("monitoring-overview.response/valid/unassigned.json")
    part = read.parse_part("unassigned", entry["next_before"], None)
    assert part is not None
    assert part.page.before is not None
    assert str(part.page.before[1]) == entry["sessions"][-1]["session_id"]
    asked = fixture("monitoring-overview.request/valid/unassigned-page.json")
    assert read.parse_part(asked["part"], asked["before"], asked["limit"]) is not None


def test_nothing_unassigned_is_one_empty_page(watch: Watch) -> None:
    assert page(watch, watch.admin) == {
        "devices": [],
        "vms": [],
        "sessions": [],
        "workvms": [],
        "truncated": False,
        "total": 0,
        "next_before": None,
    }


@pytest.mark.parametrize(
    ("params", "pointer"),
    [
        ({"part": "devices"}, "/part"),
        ({"part": "device"}, "/device"),
        ({"part": "device", "device": "x"}, "/device"),
        ({"part": "vm", "vm": "x"}, "/vm"),
        ({"part": "unassigned", "vm": "vm-0a1b2c3d"}, "/vm"),
        ({"part": "session"}, "/session"),
        ({"part": "session", "session": "x"}, "/session"),
        ({"part": "vm", "vm": "vm-0a1b2c3d", "session": "01930001-0000-7000-8000-000000000002"}, "/session"),
        (
            {
                "part": "session",
                "session": "01930001-0000-7000-8000-000000000002",
                "before": paging.encode_cursor(paging.EPOCH, "vm-0a1b2c3d"),
            },
            "/before",
        ),
        ({"device": "01930001-0000-7000-8000-000000000002"}, "/device"),
        ({"part": "vm", "vm": "vm-0a1b2c3d", "before": paging.encode_cursor(paging.EPOCH, "vm-0a1b2c3d")}, "/before"),
        ({"limit": "10"}, "/limit"),
        ({"sort": "oldest"}, "/sort"),
        ({"part": "unassigned", "sort": "name"}, "/sort"),
        # the work VMs of a session have the order of their IDs alone
        ({"part": "session", "session": "01930001-0000-7000-8000-000000000002", "sort": "newest"}, "/sort"),
        ({"before": paging.encode_cursor(paging.EPOCH, "vm-0a1b2c3d")}, "/before"),
        ({"before": ""}, "/before"),
        ({"limit": ""}, "/limit"),
        ({"part": ""}, "/part"),
        ({"part": "unassigned", "before": ""}, "/before"),
        ({"part": "unassigned", "limit": ""}, None),
        ({"part": "unassigned", "before": "x"}, "/before"),
        ({"part": "unassigned", "before": paging.encode_cursor(paging.EPOCH, "wvm-0a1b2c3d")}, "/before"),
        ({"part": "unassigned", "limit": "201"}, None),
        # more digits than Python converts
        pytest.param({"part": "unassigned", "limit": "1" * 4301}, "/limit", id="limit-of-4301-digits"),
        pytest.param({"part": "unassigned", "before": DEEP}, "/before", id="cursor-nested-too-deep"),
        pytest.param({"part": "unassigned", "before": "A" * 257}, "/before", id="cursor-of-257-characters"),
    ],
)
def test_a_malformed_page_is_refused(watch: Watch, params: dict[str, str], pointer: str | None) -> None:
    query = {"org": watch.mine.id, **params}
    response = watch.admin.browser.get(ROUTE, params=query, extensions={"contract": False})
    assert (response.status_code, response.json()["error"]) == (400, "request_invalid")
    if pointer is not None:
        assert response.json()["detail"]["pointers"] == [pointer]


def test_a_cursor_too_long_or_nested_too_deep_is_refused() -> None:
    """The routes refuse a cursor over the contract's bound before anything decodes it, one of exactly the bound goes
    on to the decoder; and both decoders refuse the nested one by themselves, never with a failure of the hub."""
    longest = "A" * routes.CURSOR_MAX
    assert (routes._before(longest), routes._before(None)) == (longest, None)
    calls = (
        lambda: routes._before(longest + "A"),
        lambda: read.parse_part("unassigned", DEEP, None),
        lambda: capacity.parse_page(DEEP, None),
        # an integer beyond the floats (`OverflowError`) is longer than the bound as well: the decoder alone reads it
        lambda: capacity.parse_page(b64u_encode(b'{"core_seconds":' + b"9" * 400 + b',"id":""}'), None),
    )
    for call in calls:
        with pytest.raises(HubError) as refused:
            call()
        assert (refused.value.code, refused.value.detail) == ("request_invalid", {"pointers": ["/before"]})


def test_a_cursor_names_a_vm_or_a_session() -> None:
    session = new_id()
    assert read.entry_key("vm-0a1b2c3d") == "vm-0a1b2c3d"
    assert str(read.entry_key(session)) == session


def test_the_vms_of_a_device_come_in_pages_with_their_sessions_counted(watch: Watch) -> None:
    """The VMs of the device the reader sees, in the order of the whole overview; a deleted one, one of another
    workgroup and one of another organization on a shared device are neither listed nor counted."""
    wg, found = watch.mine.default_wg, []
    for age in range(3):
        vm = watch.vm(watch.shared, wg)
        watch.desk.execute("UPDATE hub.vm SET created_at = %s WHERE id = %s", watch.now() - timedelta(hours=age), vm)
        found.append(vm)
    watch.vm(watch.shared, wg, "deleted")
    watch.vm(watch.own, wg)
    hidden = watch.vm(watch.shared, watch.hidden)
    watch.vm(watch.shared, watch.other.default_wg)
    active(watch, watch.session(watch.shared, wg)[1], 5, found[1])
    params = {"org": watch.mine.id, "part": "device", "device": watch.shared.id}
    rows, totals = walk(watch.member.browser, ROUTE, "vms", limit=2, **params)
    assert ([item["vm_id"] for item in rows], totals) == (found, {3})
    assert [item["sessions_total"] for item in rows] == [0, 1, 0]
    turned, totals = walk(watch.member.browser, ROUTE, "vms", limit=2, sort="oldest", **params)
    assert (turned, totals) == (rows[::-1], {3})
    whole = {item["vm_id"]: item for item in overview(watch, watch.member)["vms"]}
    assert rows == [whole[vm] for vm in found]
    seen, totals = walk(watch.admin.browser, ROUTE, "vms", limit=9, **params)
    assert ({item["vm_id"] for item in seen}, totals) == ({*found, hidden}, {4})
    first = get(watch, watch.member, part="device", device=watch.shared.id).json()
    assert (first["sessions"], first["workvms"], first["truncated"]) == ([], [], False)


def test_the_page_of_a_device_names_the_device_as_the_overview_does(watch: Watch) -> None:
    """The device itself with its newest sample, its capacity and the number of all its VMs the reader sees, on every
    page; the number of its sessions is left out, since the page counts those of its own VMs alone."""
    for _ in range(2):
        watch.vm(watch.own, watch.mine.default_wg)
    watch.sample("device", watch.own.id, watch.own, age=5)
    whole = by(overview(watch, watch.member)["devices"], "device_id")[watch.own.id]
    assert whole["latest"] is not None
    expected = {key: value for key, value in whole.items() if key != "sessions_total"}
    asked = {"part": "device", "device": watch.own.id, "limit": "1"}
    first = get(watch, watch.member, **asked).json()
    second = get(watch, watch.member, **asked, before=first["next_before"]).json()
    assert (first["devices"], second["devices"]) == ([expected], [expected])
    assert (expected["vms_total"], first["total"], len(first["vms"])) == (2, 2, 1)


def test_a_page_of_sessions_holds_at_most_its_limit_of_work_vms_of_each(watch: Watch) -> None:
    """The newest work VMs of each session up to the limit of the page, `workvms_total` the number of all of them; one
    whose deletion the runner confirmed is in neither."""
    wg = watch.mine.default_wg
    vm = watch.vm(watch.own, wg)
    many, one = (active(watch, watch.session(watch.own, wg)[1], age, vm) for age in range(2))
    for number in range(4):
        watch.sample("workvm", f"wvm-0a00000{number}", watch.own, age=5 + number, session=many)
    watch.sample("workvm", "wvm-0b000001", watch.own, age=30, session=one)
    watch.sample("workvm", "wvm-0b000002", watch.own, age=5, session=one, state="deleted")

    def read_page(limit: int) -> tuple[list[int], list[str]]:
        body = get(watch, watch.member, part="vm", vm=vm, limit=str(limit)).json()
        return [item["workvms_total"] for item in body["sessions"]], [item["workvm_id"] for item in body["workvms"]]

    assert read_page(2) == ([4, 1], ["wvm-0a000000", "wvm-0a000001", "wvm-0b000001"])
    assert read_page(9) == ([4, 1], [f"wvm-0a00000{number}" for number in range(4)] + ["wvm-0b000001"])


def test_the_work_vms_of_a_session_come_in_pages_that_reach_every_one(watch: Watch) -> None:
    """All work VMs of one session by ID, whatever the time of their samples, the session beside them on every page; one
    whose deletion the runner confirmed, one without a sample for long and one of another session are on none."""
    wg = watch.mine.default_wg
    vm = watch.vm(watch.own, wg)
    many, other = (active(watch, watch.session(watch.own, wg)[1], age, vm) for age in range(2))
    names = [f"wvm-0c00000{number}" for number in range(5)]
    for name, age in zip(names, (40, 5, 90, 5, 20), strict=True):
        watch.sample("workvm", name, watch.own, age=age, session=many)
    watch.sample("workvm", "wvm-0c000005", watch.own, age=5, session=many, state="deleted")
    watch.sample("workvm", "wvm-0c000006", watch.own, age=3600, session=many)
    watch.sample("workvm", "wvm-0c000007", watch.own, age=5, session=other)
    params = {"org": watch.mine.id, "part": "session", "session": many}
    rows, totals = walk(watch.member.browser, ROUTE, "workvms", limit=2, **params)
    assert ([item["workvm_id"] for item in rows], totals) == (names, {5})
    whole = overview(watch, watch.member)
    assert rows == [by(whole["workvms"], "workvm_id")[name] for name in names]
    first = get(watch, watch.member, part="session", session=many, limit="2").json()
    last = get(watch, watch.member, part="session", session=many, limit="2", before=first["next_before"]).json()
    assert first["sessions"] == last["sessions"] == [by(whole["sessions"], "session_id")[many]]
    empty = active(watch, watch.session(watch.own, wg)[1], 3, vm)
    none = get(watch, watch.member, part="session", session=empty).json()
    assert (none["workvms"], none["total"], none["next_before"]) == ([], 0, None)
    assert [item["session_id"] for item in none["sessions"]] == [empty]


def test_a_session_the_reader_does_not_see_is_not_found(watch: Watch) -> None:
    """One nobody has, one of a workgroup the member does not read, one that ended long ago; and nobody outside the
    organization reads any of its sessions."""
    own = watch.session(watch.own, watch.mine.default_wg)[1]
    hidden = watch.session(watch.own, watch.hidden)[1]
    old = watch.session(watch.own, watch.mine.default_wg)[1]
    watch.desk.execute("UPDATE hub.session SET ended_at = %s WHERE id = %s", watch.now() - timedelta(hours=1), old)
    assert get(watch, watch.member, part="session", session=own).status_code == 200
    for session in (new_id(), hidden, old):
        assert get(watch, watch.member, part="session", session=session).status_code == 404, session
    assert get(watch, watch.other.founder, part="session", session=own).status_code == 404


def test_the_sessions_of_a_vm_come_in_pages_with_their_work_vms(watch: Watch) -> None:
    """The visible sessions on the VM, the most recently active first, also one that ended a minute ago; every session
    has its work VMs on its own page."""
    wg = watch.mine.default_wg
    vm, other = watch.vm(watch.own, wg), watch.vm(watch.own, wg)
    found = [active(watch, watch.session(watch.own, wg)[1], age, vm) for age in range(4)]
    watch.desk.execute(
        "UPDATE hub.session SET ended_at = %s WHERE id = %s", watch.now() - timedelta(minutes=1), found[2]
    )
    old = active(watch, watch.session(watch.own, wg)[1], 9, vm)
    watch.desk.execute("UPDATE hub.session SET ended_at = %s WHERE id = %s", watch.now() - timedelta(hours=1), old)
    active(watch, watch.session(watch.own, wg)[1], 1, other)
    watch.sample("workvm", "wvm-0a000001", watch.own, session=found[3], state="running")
    params = {"org": watch.mine.id, "part": "vm", "vm": vm}
    rows, totals = walk(watch.member.browser, ROUTE, "sessions", limit=3, **params)
    assert ([item["session_id"] for item in rows], totals) == (found, {4})
    assert [item["workvms_total"] for item in rows] == [0, 0, 0, 1]
    turned, totals = walk(watch.member.browser, ROUTE, "sessions", limit=3, sort="oldest", **params)
    assert (turned, totals) == (rows[::-1], {4})
    first = get(watch, watch.member, part="vm", vm=vm, limit="3").json()
    last = get(watch, watch.member, part="vm", vm=vm, limit="3", before=first["next_before"]).json()
    assert (first["workvms"], [item["session_id"] for item in last["workvms"]]) == ([], [found[3]])


def test_a_device_or_vm_the_reader_does_not_see_is_not_found(watch: Watch) -> None:
    """A device of no or another organization, a deleted VM and one of a workgroup the member does not read; and nobody
    outside the organization reads any of its devices and VMs."""
    wg = watch.mine.default_wg
    vm, gone, hidden = watch.vm(watch.own, wg), watch.vm(watch.own, wg, "deleted"), watch.vm(watch.own, watch.hidden)
    foreign = watch.vm(watch.shared, watch.other.default_wg)
    assert get(watch, watch.member, part="vm", vm=vm).status_code == 200
    for params in (
        {"part": "device", "device": new_id()},
        {"part": "device", "device": watch.member.id},
        {"part": "vm", "vm": "vm-ffffffff"},
        {"part": "vm", "vm": gone},
        {"part": "vm", "vm": hidden},
        {"part": "vm", "vm": foreign},
    ):
        assert get(watch, watch.member, **params).status_code == 404, params
    for params in ({"part": "device", "device": watch.own.id}, {"part": "vm", "vm": vm}):
        assert get(watch, watch.other.founder, **params).status_code == 404
    elsewhere = {"org": watch.other.id, "part": "device", "device": watch.own.id}
    assert watch.other.founder.browser.get(ROUTE, params=elsewhere).status_code == 404
