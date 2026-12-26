"""U-HUB-monitoring (the unassigned entries page by page): `GET /v1/monitoring/overview?part=unassigned` - the VMs of an
unlisted device and the sessions without a listed VM, in the order and with the number the whole overview gives
(03-api.md section 4.11)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest

from agent_hub.crypto.encoding import b64u_encode
from agent_hub.errors import HubError
from agent_hub.events import paging
from agent_hub.monitoring import capacity, read, routes
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_overview import USAGE, add_usage, overview
from tests.platform.hub.orgs.support import new_id

ROUTE = "/v1/monitoring/overview"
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
        ({"limit": "10"}, "/limit"),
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
