"""U-HUB-cilogs (contracts/changes/CI-LOG.md; ADR-889, amendment of 2026-12-29): the full log of a platform CI check is
read page by page through the Agent API, for a member and for the device of a session. The hub stores no log (ADR-080):
the first request asks the online devices of the workgroup and answers at once, the device that kept the log answers
with the sealed page, and the hub hands it on from its memory. No request waits for a device, and each stays below
100 ms (ADR-1191).

Red on the old state: no route; a check kept its last 8 KiB and nothing else."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest

from agent_hub.cilogs import relay, store
from agent_hub.http import limits
from tests.platform.hub.autofix.test_autofix_timing import BOUND_SECONDS, Timer
from tests.platform.hub.contexts.support import NOT_CONTRACT, Checkpoints, error
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.tasks.support import audit_rows

JOB = "j-61dda3d0bf5e"


@pytest.fixture(autouse=True)
def empty_relay() -> Iterator[None]:
    relay.RELAY.clear()
    yield
    relay.RELAY.clear()


def online(checkpoints: Checkpoints, *devices: Actor) -> None:
    """Exactly these devices are connected now: the hub's own fact of their presence."""
    now = checkpoints.outbox.hub.clock()
    checkpoints.outbox.desk.execute("UPDATE hub.device_presence SET disconnected_at = %s", now)
    for device in devices:
        checkpoints.outbox.desk.execute(
            "INSERT INTO hub.device_presence (device_id, hub_instance, connected_at, last_heartbeat_at)"
            " VALUES (%s, 'hub-1', %s, %s) ON CONFLICT (device_id)"
            " DO UPDATE SET last_heartbeat_at = EXCLUDED.last_heartbeat_at, disconnected_at = NULL",
            device.id,
            now,
            now,
        )


def page(checkpoints: Checkpoints, actor: Any = None, *, job: str = JOB, checked: bool = True, **query: str) -> Any:
    """The page as a person (`actor`, the scene's reader without one) asks for it."""
    checkpoints.outbox.hub.clock.advance(1)  # no two signed requests carry the same time
    client = (actor or checkpoints.scene.reader).browser
    path = f"/v1/workgroups/{checkpoints.scene.wg}/ci-logs/{job}"
    return error(client.get(path, params=query, extensions={"contract": checked}))


def device_page(checkpoints: Checkpoints, device: Actor | None = None, wg: str | None = None, **query: str) -> Any:
    checkpoints.outbox.hub.clock.advance(1)
    path = f"/v1/device/workgroups/{wg or checkpoints.scene.wg}/ci-logs/{JOB}"
    return error(checkpoints.client(device).get(path, params=query))


def asked(checkpoints: Checkpoints, device: Actor) -> list[dict[str, Any]]:
    """`ci_log_reads` of the device's desired state; absent without one."""
    checkpoints.outbox.hub.clock.advance(1)
    state = checkpoints.client(device).get("/v1/device/state")
    assert state.status_code == 200, state.text
    assert state.json().get("ci_log_reads") != []
    return list(state.json().get("ci_log_reads", []))


def sealed(checkpoints: Checkpoints, device: Actor, read: str, **extra: str) -> dict[str, Any]:
    """An envelope of the kind `ci.log` by `device`; the hub opens none."""
    kind = extra.pop("kind", store.KIND)
    return dict(checkpoints.scene.wg_event(device, kind, ref=read, **{"task": new_id(), **extra}))


def answer(checkpoints: Checkpoints, device: Actor, read: str, found: Any, *, checked: bool = True) -> Any:
    checkpoints.outbox.hub.clock.advance(1)
    body = {"id": read, "sealed": found}
    return error(checkpoints.client(device).post("/v1/device/ci-logs", json=body, extensions={"contract": checked}))


def test_a_page_comes_from_the_device_that_kept_the_log(
    checkpoints: Checkpoints, published: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked once, however often and whoever polls: every online device of the workgroup sees the read in its state, one
    has no log, the other sends the page, and the member and a session's device take the same sealed page."""
    told: list[tuple[str, str]] = []
    monkeypatch.setattr("agent_hub.cilogs.routes.hint", lambda device, kind: told.append((str(device), kind)))
    scene_ = checkpoints.scene
    first, second = scene_.device, scene_.other_device
    online(checkpoints, first, second)
    assert asked(checkpoints, first) == []
    status, opened = page(checkpoints, offset="40960")
    assert (status, opened["state"], opened["sealed"], opened["org_id"]) == (200, "asked", None, scene_.org)
    assert sorted(told) == sorted([(first.id, "reconcile"), (second.id, "reconcile")])
    assert page(checkpoints, scene_.writer, offset="40960") == (200, opened)
    assert device_page(checkpoints, second, offset="40960") == (200, opened)
    assert len(told) == 2  # a reader that polls asks no device again
    read = {"id": opened["id"], "org_id": scene_.org, "wg_id": scene_.wg, "job_id": JOB, "offset": 40960}
    assert (asked(checkpoints, first), asked(checkpoints, second)) == ([read], [read])
    assert answer(checkpoints, first, opened["id"], None) == (200, {"state": "asked"})
    assert (asked(checkpoints, first), asked(checkpoints, second)) == ([], [read])
    found = sealed(checkpoints, second, opened["id"])
    assert answer(checkpoints, second, opened["id"], found) == (200, {"state": "ready"})
    ready = {**opened, "state": "ready", "sealed": found}
    assert page(checkpoints, offset="40960") == (200, ready)
    assert device_page(checkpoints, first, offset="40960") == (200, ready)
    assert asked(checkpoints, second) == []
    rows = audit_rows(checkpoints.outbox.desk, "read.workgroup.ci_log")
    assert rows
    assert {row[3].get("sealed") for row in rows} == {None}  # who read is recorded, nothing of the page
    # another page of the same log is a read of its own
    assert page(checkpoints)[1]["id"] != opened["id"]


def test_no_device_with_the_log_says_so_at_once_and_an_offline_one_may_have_it(checkpoints: Checkpoints) -> None:
    scene_, clock = checkpoints.scene, checkpoints.outbox.hub.clock
    online(checkpoints)
    assert page(checkpoints)[1]["state"] == "no_answer"  # no device is online
    online(checkpoints, scene_.device)
    assert page(checkpoints)[1]["state"] == "no_answer"  # the ended read stays ten seconds
    clock.advance(relay.AGAIN.total_seconds())
    status, opened = page(checkpoints)
    assert (status, opened["state"]) == (200, "asked")
    answer(checkpoints, scene_.device, opened["id"], None)
    assert page(checkpoints)[1]["state"] == "no_answer"  # the other device is offline and may keep it
    clock.advance(relay.AGAIN.total_seconds())
    online(checkpoints, scene_.device, scene_.other_device)
    opened = page(checkpoints)[1]
    for device in (scene_.device, scene_.other_device):
        answer(checkpoints, device, opened["id"], None)
    assert page(checkpoints)[1]["state"] == "not_kept"


def test_a_device_that_never_answers_ends_the_read_and_a_page_is_forgotten(checkpoints: Checkpoints) -> None:
    scene_, clock = checkpoints.scene, checkpoints.outbox.hub.clock
    online(checkpoints, scene_.device, scene_.other_device)
    opened = page(checkpoints)[1]
    clock.advance(relay.TAKE.total_seconds())
    assert page(checkpoints)[1] == {**opened, "state": "no_answer"}
    assert asked(checkpoints, scene_.device) == []
    clock.advance(relay.AGAIN.total_seconds())
    online(checkpoints, scene_.device, scene_.other_device)
    again = page(checkpoints)[1]
    assert (again["state"], again["id"] != opened["id"]) == ("asked", True)
    answer(checkpoints, scene_.device, again["id"], sealed(checkpoints, scene_.device, again["id"]))
    assert page(checkpoints)[1]["state"] == "ready"
    clock.advance(relay.KEEP.total_seconds())
    assert page(checkpoints)[1]["id"] != again["id"]
    assert relay.RELAY.by_id(UUID(again["id"]), UUID(scene_.device.id)) is None


def test_who_may_not_read_the_workgroup_gets_no_page(checkpoints: Checkpoints) -> None:
    """The hub decides who reads (KONZEPT E-76): a person without the workgroup, a device it is not assigned to."""
    scene_ = checkpoints.scene
    online(checkpoints, scene_.device)
    assert page(checkpoints, scene_.stranger)[0] in (403, 404)
    status, body = device_page(checkpoints, wg=scene_.draft.default_wg)
    assert (status, body["error"]) == (404, "not_found")
    assert relay.RELAY.asked_of(UUID(scene_.device.id), checkpoints.outbox.hub.clock()) == []


def test_only_an_envelope_for_the_read_by_an_asked_device_is_taken(checkpoints: Checkpoints) -> None:
    scene_ = checkpoints.scene
    online(checkpoints, scene_.device)
    opened = page(checkpoints)[1]
    read, device = opened["id"], scene_.device
    good = sealed(checkpoints, device, read)
    assert answer(checkpoints, scene_.other_device, read, good) == (404, {"error": "not_found"})  # was not asked
    assert answer(checkpoints, device, new_id(), good) == (404, {"error": "not_found"})
    for wrong in (
        sealed(checkpoints, device, read, kind="ci.check"),
        sealed(checkpoints, device, new_id()),
        sealed(checkpoints, scene_.other_device, read),
        {**good, "more": 1},
        {"header": good["header"], "ct": "", "sig": good["sig"]},
        {**good, "ct": "%"},
    ):
        status, body = answer(checkpoints, device, read, wrong, checked=False)
        assert (status, body["error"]) == (400, "request_invalid"), wrong
    assert page(checkpoints)[1]["state"] == "asked"
    assert answer(checkpoints, device, read, good) == (200, {"state": "ready"})
    # a second answer changes nothing
    assert answer(checkpoints, device, read, None) == (200, {"state": "ready"})
    assert page(checkpoints)[1]["sealed"] == good


def test_a_wrong_job_or_offset_is_refused(checkpoints: Checkpoints) -> None:
    for job in ("ck-61dda3d0bf5e", "j-1", "j-61DDA3D0BF5E"):
        assert page(checkpoints, job=job, checked=False) == (404, {"error": "not_found"}), job
    for offset in ("-1", "01", "x", "", str(store.OFFSET_MAX + 1), "1" * 14):
        status, body = page(checkpoints, checked=False, offset=offset)
        assert (status, body["error"]) == (400, "request_invalid"), offset


def test_the_memory_of_the_open_pages_is_bounded(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    online(checkpoints, checkpoints.scene.device)
    for number in range(relay.OPEN_WG):
        assert page(checkpoints, offset=str(number))[0] == 200
    status, body = page(checkpoints, offset="9999")
    assert (status, body["error"]) == (429, "rate_limited")
    assert page(checkpoints, offset="0")[0] == 200  # an open page is still handed out
    monkeypatch.setattr(relay, "OPEN_WG", relay.OPEN_WG + 1)
    monkeypatch.setattr(relay, "OPEN_ALL", relay.OPEN_WG - 1)
    assert page(checkpoints, offset="9999")[0] == 429


@pytest.mark.timing
def test_every_route_of_the_pages_stays_below_100_ms(checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each of 100 calls, around the whole ASGI stack: a page that asks the devices, one that is handed on at the
    largest size, a device's answer of that size and its desired state."""
    for kind in limits.PER_MINUTE:
        monkeypatch.setitem(limits.PER_MINUTE, kind, 10_000_000)
    monkeypatch.setattr(relay, "OPEN_WG", 10_000)
    monkeypatch.setattr(relay, "OPEN_ALL", 10_000)
    hub, scene_ = checkpoints.outbox.hub, checkpoints.scene
    device, reader = checkpoints.client(), scene_.reader.browser
    timer = Timer(hub.app.middleware_stack)
    monkeypatch.setattr(hub.app, "middleware_stack", timer)
    path = f"/v1/workgroups/{scene_.wg}/ci-logs/{JOB}"
    seen: dict[str, list[float]] = {}

    def timed(name: str, response: Any) -> Any:
        assert response.status_code == 200, response.text
        seen.setdefault(name, []).append(timer.seen[-1])
        return response.json()

    for number in range(105):
        online(checkpoints, scene_.device)
        hub.clock.advance(0.2)
        query = {"offset": str(number)}
        opened = timed("ask", reader.get(path, params=query, extensions=NOT_CONTRACT))
        timed("state", device.get("/v1/device/state", extensions=NOT_CONTRACT))
        found = sealed(checkpoints, scene_.device, opened["id"])
        found["ct"] = "A" * (4 * ((256 * 1024) // 3))
        timed(
            "answer",
            device.post("/v1/device/ci-logs", json={"id": opened["id"], "sealed": found}, extensions=NOT_CONTRACT),
        )
        ready = timed("ready", reader.get(path, params=query, extensions=NOT_CONTRACT))
        assert ready["state"] == "ready"
    for name, durations in seen.items():
        print("ms max", name, round(max(durations[5:]) * 1000, 1))
    over = {name: max(found[5:]) for name, found in seen.items() if max(found[5:]) >= BOUND_SECONDS}
    assert not over
