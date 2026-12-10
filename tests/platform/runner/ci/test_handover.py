"""The CI area with the handover of ADR-631 section 8 (`agent_runner.ci.area`, `ci.handover`): a check whose VM the
admission would not start now is handed through the hub (here a recording stand-in of `agent_runner.handover.ci`,
whose own tests are `tests/platform/runner/contexts/test_handover.py`); the device with room runs a handed check like a
local one and reports it. Real PostgreSQL, fake Lima and job helper (`tests/platform/runner/workvm/kit.py`).
"""

from __future__ import annotations

import asyncio
import gzip
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from agent_runner.ci.area import DEFER_S, TIME, Area, owner_of
from agent_runner.ci.controller import Controller
from agent_runner.ci.github import Pull
from agent_runner.ci.link import LinkRefused
from agent_runner.handover import objects
from agent_runner.handover.ci import KEPT_S, UNASKED_S, CiHandover, Forbidden
from agent_runner.handover.objects import Owner as HandedOwner
from agent_runner.store.migrate import migrate
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.workvm import records
from tests.platform.contracts.harness import Contracts

from ..workvm.kit import World
from .kit import ORG, PR_SESSION, PR_TASK, REPO, SHA, WG, config
from .test_area import ARCHIVE, HEAD, LOG, OWNER, PASSING, TAIL, check, head_archive, report, request

HANDOVER = "01930060-0000-7000-8000-000000000060"


class Handover:
    """Records what the area hands over and answers from a listing the test sets."""

    def __init__(self, target: str | None = HANDOVER) -> None:
        self.target = target
        self.handed: list[tuple[HandedOwner, Mapping[str, Any], bytes, int]] = []
        self.answers: dict[str, Mapping[str, Any] | None] = {}
        self.cancelled: list[tuple[str, str]] = []
        self.never: set[str] = set()
        self.started_at: dict[str, str] = {}
        self.taking = True
        self.hint = True
        self.room_epoch = 1

    async def hand(
        self, owner: HandedOwner, spec: Mapping[str, Any], archive: Path, memory_mib: int, *, key: str
    ) -> str | None:
        """Records the spec as the target reads it from the sealed `spec.json` (`objects.pack`, `objects.unpack`)."""
        payload, copy = archive.with_name(archive.name + ".payload"), archive.with_name(archive.name + ".copy")
        objects.pack(payload, spec, "head.tar.gz", archive)
        sealed = objects.unpack(payload, "head.tar.gz", copy)
        payload.unlink()
        copy.unlink()
        self.handed.append((owner, sealed, archive.read_bytes(), memory_mib))
        return self.target

    def unanswered(self, _key: str) -> bool:
        return False

    def waiting(self, _size: str) -> bool:
        return False

    def answer(self, handover: str) -> Mapping[str, Any] | None:
        return self.answers.get(handover)

    def available(self) -> bool:
        return self.taking

    def room(self) -> bool:
        return self.taking and self.hint

    def never_ran(self, handover: str) -> bool:
        return handover in self.never

    def started(self, handover: str) -> str | None:
        return self.started_at.get(handover)

    async def cancel(self, handover: str, reason: str) -> None:
        self.cancelled.append((handover, reason))


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    return World(dsn=runner_dsn, tmp=tmp_path)


@pytest.fixture
def spool(tmp_path: Path) -> Path:
    path = tmp_path / "spool"
    path.mkdir()
    (path / ARCHIVE).write_bytes(head_archive())
    return path


def _run(world: World, body: Any, **settings: Any) -> Any:
    async def enqueue(_item: Mapping[str, Any]) -> None:
        return None

    async def main(workvms: Any) -> Any:
        area = Area(workvms, enqueue, world.logs.append, **{"poll_s": 0.0, **settings})
        try:
            return await body(area)
        finally:
            await area.close()

    return world.run(main)


async def _full(area: Area) -> None:
    """The admission would not start a VM now, and the pull request's session is one of this device's."""

    async def no(_size: str, *, kind: str = "work") -> bool:
        return False

    area.workvms.can_start = no  # type: ignore[method-assign,assignment]
    async with area.db.connection() as conn:
        await conn.execute(
            "INSERT INTO runner.session (id, task_id, org_id, wg_id, state) VALUES (%s, %s, %s, %s, 'working')",
            (PR_SESSION, PR_TASK, ORG, WG),
        )


def test_a_check_that_would_not_start_is_handed_and_answered_from_the_hub(world: World, spool: Path) -> None:
    handover = Handover()

    async def body(area: Area) -> None:
        await _full(area)
        check_id = (await area.handle("check", request()))["check_id"]
        assert area.checks[check_id].task is None  # nothing runs here
        [(owner, spec, archive, memory)] = handover.handed
        assert (owner.org_id, owner.wg_id, owner.task_id, owner.session_id) == (ORG, WG, PR_TASK, PR_SESSION)
        assert spec == check()
        # the same files: the gzip header carries the second it was written (`head_archive` builds a new one)
        assert gzip.decompress(archive) == gzip.decompress(head_archive())
        assert memory == 8192
        with pytest.raises(LinkRefused, match="not_found"):  # gone, or the hub no longer lists it
            await area.handle("result", {"check_id": check_id})
        handover.answers[HANDOVER] = {"state": "running"}
        assert (await area.handle("result", {"check_id": check_id}))["state"] == "running"
        assert await area.handle("cancel", {"check_id": check_id, "reason": "superseded"}) == {}
        assert handover.cancelled == [(HANDOVER, "superseded")]
        assert any(line.startswith("runner.ci check_handed") for line in world.logs)

    _run(world, body, spool=spool, handover=handover)


def test_a_handed_check_carries_the_head_in_its_sealed_spec(world: World, spool: Path) -> None:
    """ADR-817 with ADR-631 section 8: the head the controller named goes into `spec.json` next to the check, so the
    target gives the command the same `AGENT_CI_*`; nothing else of the request is added."""
    handover = Handover()

    async def body(area: Area) -> None:
        await _full(area)
        await area.handle("check", {**request(), "head": {**HEAD, "ignored": "x"}})

    _run(world, body, spool=spool, handover=handover)
    [(_owner, spec, _archive, _memory)] = handover.handed
    assert spec == {**check(), "head": HEAD}


def test_a_check_asked_again_while_it_is_handed_joins_it_and_a_deferred_one_frees_its_key(
    world: World, spool: Path
) -> None:
    """The key of a check is reserved across its awaited handover: a second `check` of the key (the controller asks
    again before the first answer) waits and joins the handed check - one upload, one check ID. A refused handover
    (`handover_deferred`) releases the key, and the `check` that waited tries anew."""
    handover = Handover()
    hand = handover.hand
    gates: list[asyncio.Event] = []
    targets: list[str | None] = []

    async def slow(
        owner: HandedOwner, spec: Mapping[str, Any], archive: Path, memory_mib: int, *, key: str
    ) -> str | None:
        gate = asyncio.Event()
        gates.append(gate)
        await gate.wait()
        handover.target = targets.pop(0)
        return await hand(owner, spec, archive, memory_mib, key=key)

    handover.hand = slow  # type: ignore[method-assign]

    async def body(area: Area) -> None:
        await _full(area)

        async def ask() -> Any:
            try:
                return (await area.handle("check", request()))["check_id"]
            except LinkRefused as refused:
                return refused

        async def handing(count: int) -> None:
            while len(gates) < count:
                await asyncio.sleep(0)

        targets.append(HANDOVER)
        first, second = asyncio.ensure_future(ask()), asyncio.ensure_future(ask())
        await handing(1)
        for _ in range(5):
            await asyncio.sleep(0)
        assert len(gates) == 1  # the second waits for the key, it does not hand the check again
        assert area._keys[request()["key"]][1] == 2
        gates[0].set()
        assert await first == await second
        assert len(handover.handed) == 1
        assert len(area.checks) == 1
        assert area._keys == {}
        area.checks.clear()
        targets.extend([None, HANDOVER])  # the first is refused, the waiting one is handed
        first, second = asyncio.ensure_future(ask()), asyncio.ensure_future(ask())
        await handing(2)
        gates[1].set()
        await handing(3)
        gates[2].set()
        refused, handed = await first, await second
        assert isinstance(refused, LinkRefused)
        assert refused.code == "handover_deferred"
        assert area.checks[handed].handover_id == HANDOVER
        assert len(handover.handed) == 3
        assert area._keys == {}

    _run(world, body, spool=spool, handover=handover)


def test_a_report_of_a_handed_check_takes_the_hub_s_start_and_the_target_s_result(world: World, spool: Path) -> None:
    """The source reports a handed check from the hub's listing (`Area._facts`): `started_at` is the hub time the
    target reported it `running`, and once it ended the duration, exit code, counts and log are the target's result.
    That result names no job, so the event names no `job_id`; a final report without the target's result (the hub
    lists it open still, or no longer at all) has none of its facts, and one the target never started no duration."""
    handover = Handover()
    events: list[dict[str, Any]] = []
    started = "2026-12-06T12:00:05.000Z"
    result = {
        "state": "passed",
        "exit_code": 0,
        "duration_ms": 4200,
        "ready_ms": 900,
        "summary": {"passed": 3, "failed": 0, "skipped": None, "errors": None},
        "log": dict(LOG),
        "reason": None,
        "workvm_id": "wvm-0000abcd",
    }

    async def emit(_owner: Any, _run: str, body: Mapping[str, Any]) -> None:
        events.append(dict(body))

    async def body(area: Area) -> str:
        await _full(area)
        check_id = str((await area.handle("check", request()))["check_id"])
        handover.answers[HANDOVER] = {"state": "queued"}  # booked there, not started
        await area.handle("report", report("queued", check_id=check_id))
        handover.started_at[HANDOVER], handover.answers[HANDOVER] = started, {"state": "running"}
        await area.handle("report", report("running", check_id=check_id))
        handover.answers[HANDOVER] = result  # ended there
        assert (await area.handle("result", {"check_id": check_id}))["state"] == "passed"
        await area.handle("report", report("passed", check_id=check_id))
        handover.answers[HANDOVER] = {"state": "running"}  # the hub lists it open still
        await area.handle("report", report("cancelled", reason="closed", check_id=check_id))
        handover.answers.pop(HANDOVER)  # the hub no longer lists it
        await area.handle("report", report("cancelled", reason="closed", check_id=check_id))
        handover.started_at.clear()  # the target never started it, yet the hub has its result
        handover.answers[HANDOVER] = result
        await area.handle("report", report("passed", check_id=check_id))
        return check_id

    check_id = _run(world, body, spool=spool, handover=handover, emit=emit)
    queued, running, passed, open_still, unlisted, never_started = events
    assert all(event["check_id"] == check_id for event in events)
    assert all(event["job_id"] is None for event in events)  # the target's result names no job
    facts = ("started_at", "duration_ms", "exit_code", "summary", "log")
    assert tuple(queued[key] for key in facts) == (None,) * 5
    assert tuple(running[key] for key in facts) == (started, None, None, None, None)
    assert running["ended_at"] is None
    assert tuple(passed[key] for key in facts) == (started, 4200, 0, result["summary"], LOG)
    assert TIME.fullmatch(passed["ended_at"])
    assert tuple(open_still[key] for key in facts) == (started, None, None, None, None)
    assert tuple(unlisted[key] for key in facts) == (started, None, None, None, None)
    assert tuple(never_started[key] for key in facts) == (None, None, 0, result["summary"], LOG)
    contracts = Contracts.load()
    for event in events:
        contracts.validate("events/ci.check.json", event)


def _no_vm_asked(area: Area) -> list[str]:
    """Records every VM the area asks for (`WorkVms.obtain`): a check that waits for a VM here."""
    asked: list[str] = []
    obtain = area.workvms.obtain

    async def recording(*args: Any, **options: Any) -> Any:
        asked.append(str(options.get("size")))
        return await obtain(*args, **options)

    area.workvms.obtain = recording  # type: ignore[method-assign]
    return asked


@pytest.mark.parametrize("started_by", ["result", "check"])
def test_a_check_no_device_ran_waits_queued_here_until_a_vm_would_start(
    world: World, spool: Path, started_by: str
) -> None:
    """A handed check that went from `booked` to `gone` without a start never ran there (a target whose CI area did
    not start, or a booking the hub expired after an hour): it is taken back, but this device is short, so it stays
    queued at the controller while `can_start` is false - no VM is asked for here, nothing waits in this device's VM
    queue (which would end it `error`) and it is never handed again - and starts from a later `result` or `check` (a
    restarted controller asking again) once `can_start` holds."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    handover = Handover()

    async def body(area: Area) -> str:
        await _full(area)
        asked = _no_vm_asked(area)
        check_id = (await area.handle("check", request()))["check_id"]
        handover.answers[HANDOVER] = {"state": "passed"}  # ended there: the hub's answer counts
        assert (await area.handle("result", {"check_id": check_id}))["state"] == "passed"
        assert area.checks[check_id].ended_at is not None  # pruned like a local check
        second = (await area.handle("check", request("lint")))["check_id"]
        handover.never.add(HANDOVER)
        found = area.checks[second]
        for _ in range(3):  # the controller polls on while this device is short
            assert (await area.handle("result", {"check_id": second}))["state"] == "queued"
            assert (await area.handle("check", request("lint")))["check_id"] == second  # joined, still queued
            await asyncio.sleep(0)
        assert (found.handover_id, found.task, found.ended_at) == (None, None, None)
        assert asked == []  # nothing waits for a VM here
        assert len(handover.handed) == 2  # and it is not handed again
        await _room_here(area)
        if started_by == "result":
            assert (await area.handle("result", {"check_id": second}))["state"] in ("queued", "running")
        else:
            assert (await area.handle("check", request("lint")))["check_id"] == second
        task = found.task
        assert task is not None
        await task
        assert asked == ["standard"]
        return str((await area.handle("result", {"check_id": second}))["state"])

    assert _run(world, body, spool=spool, handover=handover) == "passed"
    assert sum(line.startswith("runner.ci check_taken_back") for line in world.logs) == 1
    assert any(line.startswith("runner.ci check_started") for line in world.logs)


def test_a_check_taken_back_or_cancelled_while_handed_ends_cancelled_without_a_vm(world: World, spool: Path) -> None:
    """A cancel ends a taken-back check that waits here at once (nothing ran); a check cancelled while it was handed
    and then taken back ends `cancelled` too, never started here. The cancel of a handed check is forwarded and the
    check pruned `keep_s` after it."""
    handover = Handover()
    now = [1000.0]

    async def body(area: Area) -> None:
        await _full(area)
        asked = _no_vm_asked(area)
        waiting = (await area.handle("check", request()))["check_id"]
        handover.never.add(HANDOVER)
        assert (await area.handle("result", {"check_id": waiting}))["state"] == "queued"
        assert await area.handle("cancel", {"check_id": waiting, "reason": "superseded"}) == {}
        answer = await area.handle("result", {"check_id": waiting})
        assert (answer["state"], answer["reason"]) == ("cancelled", "superseded")
        handover.never.clear()
        handed = (await area.handle("check", request("lint")))["check_id"]
        assert await area.handle("cancel", {"check_id": handed, "reason": "closed"}) == {}
        assert handover.cancelled == [(HANDOVER, "closed")]
        assert area.checks[handed].ended_at == now[0]  # pruned like an ended check
        handover.never.add(HANDOVER)  # the target never took it: taken back, but cancelled already
        await _room_here(area)
        answer = await area.handle("result", {"check_id": handed})
        assert (answer["state"], answer["reason"]) == ("cancelled", "closed")
        assert area.checks[handed].task is None
        assert asked == []
        now[0] += area.keep_s
        area._prune()
        assert area.checks == {}

    _run(world, body, spool=spool, handover=handover, clock=lambda: now[0])


class CommittingHub:
    """The hub's CI handover routes behind a transport that loses answers: `POST /v1/device/ci-handovers` books the
    check (as `agent_hub.handover.checks.hand` commits it) and then times out while `lose` holds; a repeated
    `handover_id` answers the booking again (`replayed`), as the hub does."""

    def __init__(self) -> None:
        self.bookings: dict[str, Mapping[str, Any]] = {}
        self.sent: list[tuple[str, Mapping[str, Any]]] = []
        self.lose = True
        self.refuse: HubRefusal | HubTransportError | None = None
        """Fails a handover without booking it."""
        self.target: str | None = HANDOVER

    async def request(self, _method: str, target: str, body: Mapping[str, Any]) -> dict[str, object]:
        self.sent.append((target, dict(body)))
        if target.endswith("/room"):
            return {"room": True}
        if target.endswith("/cancel"):
            return {}
        if self.refuse is not None:
            raise self.refuse
        handover = str(body["handover_id"])
        replayed = handover in self.bookings
        self.bookings.setdefault(handover, dict(body))
        if self.lose:
            raise HubTransportError("hub_unreachable", cause="ReadTimeout")
        return {"target": self.target, "replayed": replayed}

    def targets(self, suffix: str) -> list[Mapping[str, Any]]:
        return [body for target, body in self.sent if target.endswith(suffix)]


def _real_handover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hub: CommittingHub, desired: dict[str, Any] | None = None
) -> tuple[CiHandover, list[str]]:
    """The real `CiHandover` over `hub` and the device state `desired` (default: the hub hands and hints room); the
    sealed upload stands in (`objects.upload`, its own tests in `tests/platform/runner/contexts/test_handover.py`) and
    names each object it made."""
    state = {"capacity_move": {"api": 1}, "handover_room": True} if desired is None else desired
    uploads: list[str] = []

    async def upload(_env: Any, _owner: Any, _payload: Path) -> str:
        uploads.append(f"01930080-0000-7000-8000-{len(uploads):012d}")
        return uploads[-1]

    monkeypatch.setattr(objects, "upload", upload)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    env = SimpleNamespace(hub=hub, scratch=scratch, line=lambda _text: None)
    return CiHandover(cast(Any, env), lambda: state), uploads


def test_a_handover_whose_answer_was_lost_is_sent_again_and_the_check_runs_once(
    world: World, spool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L-1: the hub booked the check, but its answer timed out (the HTTP client does not repeat a timeout). The check
    is refused `handover_deferred` without a back-off, and the controller's next `check` of the key sends the same body
    again - the same handover ID and object ID, no second room request or upload - which the hub answers as the first
    one: one booking, one run on the target, nothing here."""
    hub = CommittingHub()
    handover, uploads = _real_handover(tmp_path, monkeypatch, hub)

    async def body(area: Area) -> None:
        await _full(area)
        asked = _no_vm_asked(area)
        with pytest.raises(LinkRefused, match="handover_deferred"):
            await area.handle("check", request())
        assert area.checks == {}
        assert area._deferred == {}  # a lost answer backs off no size: the replay comes with the next check
        assert (await area.handle("capacity", {"size": "standard"}))["fits"] is True
        hub.lose = False
        check_id = (await area.handle("check", request()))["check_id"]
        [first, second] = hub.targets("/v1/device/ci-handovers")
        assert first == second  # the same handover ID and object ID
        assert area.checks[check_id].handover_id == first["handover_id"]
        assert list(hub.bookings) == [first["handover_id"]]  # booked once
        assert len(uploads) == 1
        assert len(hub.targets("/room")) == 1
        assert area.checks[check_id].task is None
        assert asked == []  # it runs on the target only
        assert handover.pending == {}
        assert hub.targets("/cancel") == []

    _run(world, body, spool=spool, handover=handover)


def test_a_lost_handover_is_sent_again_while_the_hint_is_off_and_joined_when_a_vm_would_start_here(
    world: World, spool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L-1: the hub booked the check but its answer was lost, and its booking filled the target, so the hint
    `handover_room` goes off. `capacity` answers fits for that size all the same, so the controller sends `check` of
    the key again, which repeats the handover (lost again: still kept). By the next `check` the admission would start
    a VM here, but the kept handover goes first: the hub answers its booking, and the check joins it - no VM here, no
    cancel, one booking. Another size is not let through."""
    hub = CommittingHub()
    desired: dict[str, Any] = {"capacity_move": {"api": 1}, "handover_room": True}
    handover, uploads = _real_handover(tmp_path, monkeypatch, hub, desired)

    async def body(area: Area) -> None:
        await _full(area)
        asked = _no_vm_asked(area)
        with pytest.raises(LinkRefused, match="handover_deferred"):
            await area.handle("check", request())
        [booked] = hub.bookings
        desired["handover_room"] = False  # the booking filled the target: no device has room now
        assert (await area.handle("capacity", {"size": "standard"}))["fits"] is True  # the kept handover's size
        assert (await area.handle("capacity", {"size": "large"}))["fits"] is False
        with pytest.raises(LinkRefused, match="handover_deferred"):  # sent again, lost again: still kept
            await area.handle("check", request())
        assert handover.unanswered(request()["key"])
        await _room_here(area)
        hub.lose = False
        check_id = (await area.handle("check", request()))["check_id"]
        assert area.checks[check_id].handover_id == booked  # joined the booking
        assert area.checks[check_id].task is None
        assert asked == []  # no VM here
        assert hub.targets("/cancel") == []  # nothing cancelled
        assert [body["handover_id"] for body in hub.targets("/v1/device/ci-handovers")] == [booked] * 3
        assert (list(hub.bookings), len(uploads), len(hub.targets("/room"))) == ([booked], 1, 1)
        assert handover.pending == {}
        assert (await area.handle("result", {"check_id": check_id}))["state"] == "queued"  # from the hub's listing

    _run(world, body, spool=spool, handover=handover)


def test_a_lost_handover_the_hub_lists_is_joined_without_a_request(
    world: World, spool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L-1: once the hub lists a kept handover in `ci_handovers_out` (`reconcile`), the next `check` of its key joins
    it without a request, also when the admission would start a VM here, and answers from the listing."""
    hub = CommittingHub()
    desired: dict[str, Any] = {"capacity_move": {"api": 1}, "handover_room": True}
    handover, _uploads = _real_handover(tmp_path, monkeypatch, hub, desired)

    async def body(area: Area) -> None:
        await _full(area)
        asked = _no_vm_asked(area)
        with pytest.raises(LinkRefused, match="handover_deferred"):
            await area.handle("check", request())
        [booked] = hub.bookings
        listed = {"handover_id": booked, "target_id": HANDOVER, "state": "running", "result": None}
        await handover.reconcile({**desired, "handover_room": False, "ci_handovers_out": [listed]}, area)
        await _room_here(area)
        check_id = (await area.handle("check", request()))["check_id"]
        assert area.checks[check_id].handover_id == booked
        assert len(hub.targets("/v1/device/ci-handovers")) == 1  # joined: not sent again
        assert (asked, hub.targets("/cancel")) == ([], [])
        assert (await area.handle("result", {"check_id": check_id}))["state"] == "running"

    _run(world, body, spool=spool, handover=handover)


def test_a_lost_handover_listed_ended_before_the_next_check_is_joined_and_answers_the_targets_result(
    world: World, spool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L-1: the hub lists the booking of a lost answer already ended before the controller's next `check` of the key
    (the target ran it in between). The kept handover stays joinable: that `check` joins it, with `can_start` true, and
    finishes with the target's result - no second run, no VM here, no request, no cancel."""
    hub = CommittingHub()
    desired: dict[str, Any] = {"capacity_move": {"api": 1}, "handover_room": True}
    handover, _uploads = _real_handover(tmp_path, monkeypatch, hub, desired)

    async def body(area: Area) -> None:
        await _full(area)
        asked = _no_vm_asked(area)
        with pytest.raises(LinkRefused, match="handover_deferred"):
            await area.handle("check", request())
        [booked] = hub.bookings
        result = {"state": "passed", "exit_code": 0, "duration_ms": 900, "reason": None, "workvm_id": "vm-target"}
        ended = {"handover_id": booked, "target_id": HANDOVER, "state": "ended", "result": result}
        await handover.reconcile({**desired, "ci_handovers_out": [ended]}, area)
        assert (await area.handle("capacity", {"size": "standard"}))["fits"] is True  # kept until the key's check
        await _room_here(area)
        check_id = (await area.handle("check", request()))["check_id"]
        assert area.checks[check_id].handover_id == booked
        assert await area.handle("result", {"check_id": check_id}) == result
        assert area.checks[check_id].ended_at is not None  # pruned like an ended check
        assert len(hub.targets("/v1/device/ci-handovers")) == 1  # joined: not sent again
        assert (asked, hub.targets("/cancel"), handover.pending) == ([], [], {})

    _run(world, body, spool=spool, handover=handover)


def test_a_lost_handover_the_hub_never_lists_is_dropped_after_the_hubs_hour(
    world: World, spool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A handover whose answer was lost, which the hub never lists and whose key the controller never asks again (the
    check superseded), goes with the first device state received `KEPT_S` (the hub's hour) after the lost send that
    does not list it - not with the clock alone: `capacity` then answers from the hint again, and no request is sent
    for it."""
    hub = CommittingHub()
    desired: dict[str, Any] = {"capacity_move": {"api": 1}, "handover_room": True}
    handover, _uploads = _real_handover(tmp_path, monkeypatch, hub, desired)
    now = [5000.0]
    handover.clock = lambda: now[0]

    async def body(area: Area) -> None:
        await _full(area)
        hub.refuse = HubTransportError("hub_unreachable", cause="ReadTimeout")  # lost before the hub booked it
        with pytest.raises(LinkRefused, match="handover_deferred"):
            await area.handle("check", request())
        assert hub.bookings == {}
        desired["handover_room"] = False
        await handover.reconcile({**desired, "ci_handovers_out": []}, area)
        assert (await area.handle("capacity", {"size": "standard"}))["fits"] is True
        now[0] += KEPT_S
        assert (await area.handle("capacity", {"size": "standard"}))["fits"] is True  # no device state since: kept
        await handover.reconcile({**desired, "ci_handovers_out": []}, area)
        assert (await area.handle("capacity", {"size": "standard"}))["fits"] is False  # dropped: the hint again
        assert handover.pending == {}
        assert len(hub.targets("/v1/device/ci-handovers")) == 1

    _run(world, body, spool=spool, handover=handover)


def test_a_listed_lost_handover_whose_key_the_controller_drops_is_cancelled_at_the_hub(
    world: World, spool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N-1: the check refused `handover_deferred` after a lost answer is not in `Area.checks`, so a controller `cancel`
    cannot reach its booking. Once the hub lists it running and no `check` of the key came for `UNASKED_S`, the
    source forwards a cancel `superseded`; a later `check` of the key is decided anew (here it starts on this
    device)."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    hub = CommittingHub()
    desired: dict[str, Any] = {"capacity_move": {"api": 1}, "handover_room": True}
    handover, _uploads = _real_handover(tmp_path, monkeypatch, hub, desired)
    now = [5000.0]
    handover.clock = lambda: now[0]

    async def body(area: Area) -> str:
        await _full(area)
        with pytest.raises(LinkRefused, match="handover_deferred"):
            await area.handle("check", request())
        [booked] = hub.bookings
        listed = {"handover_id": booked, "target_id": HANDOVER, "state": "running", "result": None}
        state = {**desired, "ci_handovers_out": [listed]}
        await handover.reconcile(state, area)
        now[0] += UNASKED_S
        await handover.reconcile(state, area)
        assert hub.targets(f"/{booked}/cancel") == [{"reason": "superseded"}]
        assert handover.pending == {}
        await _room_here(area)
        check_id = (await area.handle("check", request()))["check_id"]
        assert area.checks[check_id].handover_id is None  # decided anew: it runs here
        task = area.checks[check_id].task
        assert task is not None
        await task
        return str((await area.handle("result", {"check_id": check_id}))["state"])

    assert _run(world, body, spool=spool, handover=handover) == "passed"


def test_a_refused_repeat_cancels_the_lost_handover_and_the_check_is_decided_anew(
    world: World, spool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """L-1: the source gives a kept handover up only when the hub refuses its repeat (`4xx`: the first send may have
    booked it, so it is cancelled, `superseded`) or answers it without a target (nothing booked, nothing cancelled);
    the check is then decided as a new one - here it starts on this device, whose admission would start its VM."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    hub = CommittingHub()
    handover, _uploads = _real_handover(tmp_path, monkeypatch, hub)

    async def body(area: Area) -> str:
        await _full(area)
        with pytest.raises(LinkRefused, match="handover_deferred"):
            await area.handle("check", request())
        [booked] = hub.bookings
        await _room_here(area)
        hub.refuse = HubRefusal(409, "conflict")
        check_id = (await area.handle("check", request()))["check_id"]
        assert area.checks[check_id].handover_id is None  # it runs here
        assert hub.targets(f"/{booked}/cancel") == [{"reason": "superseded"}]
        assert (booked in handover.fresh, handover.cancels, handover.pending) == (True, {}, {})
        task = area.checks[check_id].task
        assert task is not None
        await task
        return str((await area.handle("result", {"check_id": check_id}))["state"])

    assert _run(world, body, spool=spool, handover=handover) == "passed"


def test_a_check_let_through_only_for_a_lost_handover_is_not_handed_without_the_hint_or_while_held(
    world: World, spool: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`capacity` answers fits for the size of a kept handover whatever the hint, so the controller also sends `check`
    of another key of that size: without the hint, or while the hub's refusal holds that size, it is refused
    `handover_deferred` without a request. A repeat the hub answers without a target ends the kept handover (nothing
    booked, nothing cancelled) and decides the check anew."""
    hub = CommittingHub()
    desired: dict[str, Any] = {"capacity_move": {"api": 1}, "handover_room": True}
    handover, uploads = _real_handover(tmp_path, monkeypatch, hub, desired)

    def counts() -> tuple[int, int]:
        return len(hub.targets("/room")), len(hub.targets("/v1/device/ci-handovers"))

    async def body(area: Area) -> None:
        await _full(area)
        with pytest.raises(LinkRefused, match="handover_deferred"):
            await area.handle("check", request())
        desired["handover_room"] = False
        assert (await area.handle("capacity", {"size": "standard"}))["fits"] is True
        with pytest.raises(LinkRefused, match="handover_deferred"):  # another key of the size: no hint, no request
            await area.handle("check", request("lint"))
        assert counts() == (1, 1)
        desired["handover_room"] = True
        hub.lose, hub.target = False, None
        with pytest.raises(LinkRefused, match="handover_deferred"):  # handed, no device: its size backs off
            await area.handle("check", request("lint"))
        assert (counts(), "standard" in area._deferred) == ((2, 2), True)
        assert (await area.handle("capacity", {"size": "standard"}))["fits"] is True  # still the kept handover's
        with pytest.raises(LinkRefused, match="handover_deferred"):  # comes while held: no request
            await area.handle("check", request("lint"))
        assert counts() == (2, 2)
        with pytest.raises(LinkRefused, match="handover_deferred"):  # no target for the repeat, nor for a new one
            await area.handle("check", request())
        assert (handover.pending, hub.targets("/cancel")) == ({}, [])
        assert (counts(), len(uploads)) == ((3, 4), 3)
        assert (await area.handle("capacity", {"size": "standard"}))["fits"] is False  # held, nothing kept
        assert sum("reason=no_room" in line for line in world.logs) == 2

    _run(world, body, spool=spool, handover=handover)


def test_a_refused_handover_defers_the_check_and_a_hub_without_handovers_keeps_it_here(
    world: World, spool: Path
) -> None:
    world.scripts[PASSING] = (TAIL, "exited", 0)
    handover = Handover(target=None)

    async def body(area: Area) -> str:
        await _full(area)
        assert (await area.handle("capacity", {"size": "standard"}))["fits"] is True  # the hub's hint
        with pytest.raises(LinkRefused, match="handover_deferred"):  # the hub took none after all
            await area.handle("check", request())
        assert len(handover.handed) == 1
        handover.hint = False
        assert (await area.handle("capacity", {"size": "standard"}))["fits"] is False  # a probe again
        handover.taking = False  # a hub without handovers: the check waits for this device's VM as before
        check_id = (await area.handle("check", request()))["check_id"]
        assert len(handover.handed) == 1
        task = area.checks[check_id].task
        assert task is not None
        await task
        return str((await area.handle("result", {"check_id": check_id}))["state"])

    assert _run(world, body, spool=spool, handover=handover) == "passed"


def test_when_hint_and_decision_disagree_capacity_backs_off_until_the_hint_changes_or_time_passes(
    world: World, spool: Path
) -> None:
    """The hub hints `handover_room` but refuses the check of this task (its own pin, its owner's key): `capacity`
    answers `fits: False` for that size, so the controller uploads nothing per tick, until the hint comes on again or
    `DEFER_S` passed."""
    handover = Handover(target=None)
    now = [1000.0]

    async def body(area: Area) -> None:
        await _full(area)

        async def fits(size: str = "standard") -> bool:
            return bool((await area.handle("capacity", {"size": size}))["fits"])

        assert await fits()  # the hint
        with pytest.raises(LinkRefused, match="handover_deferred"):  # the decision for this task disagrees
            await area.handle("check", request())
        assert not await fits()  # the same hint: backed off
        assert await fits("large")  # another size is not held
        now[0] += DEFER_S - 1
        assert not await fits()
        handover.room_epoch += 1  # the hint went off and came on again
        assert await fits()
        with pytest.raises(LinkRefused, match="handover_deferred"):
            await area.handle("check", request())
        assert not await fits()
        now[0] += DEFER_S  # bounded: the probe answers from the hint again
        assert await fits()
        handover.target = HANDOVER
        check_id = (await area.handle("check", request()))["check_id"]
        assert area.checks[check_id].handover_id == HANDOVER
        assert await fits()  # a taken handover ends the back-off of its size
        assert len(handover.handed) == 3

    _run(world, body, spool=spool, handover=handover, clock=lambda: now[0])


def test_a_burst_of_checks_the_hub_refuses_stays_queued_at_the_controller(world: World, tmp_path: Path) -> None:
    from .test_area import _pull_operation  # noqa: PLC0415
    from .test_controller import TASK_URL, FakeGitHub, _statuses  # noqa: PLC0415

    spool = tmp_path / "controller-spool"
    spool.mkdir()
    handover = Handover(target=None)
    github = FakeGitHub(spool)
    later = "8" * 40
    github.open.append(Pull(8, later, "develop"))  # a later head of the same rank
    github.reviewed |= {SHA, later}  # the heads' Review 1 comments exist (ADR-655): no check is held

    async def body(area: Area) -> int:
        await _full(area)
        await _pull_operation(area, REPO, 7)
        await _pull_operation(area, REPO, 8, n=2)
        settings = config(spool=str(spool), task_url=TASK_URL)
        control = Controller(settings, AreaLink(area), github, world.logs.append, clock=lambda: 103.0, wall=lambda: 1e6)
        await control.poll()
        for _ in range(3):
            await control.advance()
        assert all(run.state == "queued" for head in control.heads.values() for run in head.runs)
        assert [run.state for run in control.heads[(REPO, 8)].runs] == ["queued", "queued"]
        return control.metrics.deferred

    deferred = _run(world, body, spool=spool, handover=handover)
    assert deferred == 12  # two checks of two heads over three ticks, each still queued
    # one upload per size, then the back-off holds that size: no upload, audit and delete per tick; the later head
    # stays queued behind the deferred one (strict order, ADR-817) and is never handed
    handed = [(spec["size"], spec["head"]["number"]) for _owner, spec, _archive, _memory in handover.handed]
    assert handed == [("standard", 7), ("large", 7)]
    assert all(state == "pending" for state, _description in _statuses(github, "agent/unit"))
    assert all(state == "pending" for state, _description in _statuses(github, "agent/lint"))


def test_a_handed_check_runs_on_the_device_with_room_and_is_reported(world: World, tmp_path: Path) -> None:
    world.scripts[PASSING] = (TAIL, "exited", 0)
    archive = tmp_path / "head.tar.gz"
    archive.write_bytes(head_archive())
    reports: list[tuple[str, Mapping[str, Any]]] = []

    async def report(state: str, answer: Mapping[str, Any]) -> None:
        reports.append((state, dict(answer)))

    async def body(area: Area) -> None:
        owner = HandedOwner(**OWNER)
        assert not await area.take(HANDOVER, owner, {"name": "bad name!"}, archive, report)
        assert await area.take(HANDOVER, owner, check(), archive, report)
        assert area.handed(HANDOVER)
        assert not area.handed("other")
        [found] = area.checks.values()
        assert found.task is not None
        await found.task
        assert area.taken_answer(HANDOVER)["state"] == "passed"
        area.cancel_handed(HANDOVER, "superseded")  # it ended: nothing changes
        assert found.cancel is None
        area.cancel_handed("other", "closed")

    _run(world, body)
    assert [state for state, _answer in reports] == ["running", "ended"]
    assert reports[-1][1]["state"] == "passed"
    assert world.started[-1]["env"] == {}  # the payload of an older source names no head


def test_a_handed_check_s_command_gets_the_head_the_source_packed(world: World, tmp_path: Path) -> None:
    """ADR-817 on the device with room: the head in the sealed `spec.json` becomes `AGENT_CI_*` as for a local check;
    a head this runner refuses refuses the whole check (`request_invalid` at the source), nothing runs."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    archive = tmp_path / "head.tar.gz"
    archive.write_bytes(head_archive())

    async def report(_state: str, _answer: Mapping[str, Any]) -> None:
        return None

    async def body(area: Area) -> None:
        owner = HandedOwner(**OWNER)
        for bad in ("o/r#7", {**HEAD, "sha": "abc"}, {**HEAD, "number": True}):
            assert not await area.take(HANDOVER, owner, {**check(), "head": bad}, archive, report)
        assert area.checks == {}
        assert await area.take(HANDOVER, owner, {**check(), "head": HEAD}, archive, report)
        [found] = area.checks.values()
        assert found.task is not None
        await found.task
        assert area.taken_answer(HANDOVER)["state"] == "passed"

    _run(world, body)
    assert len(world.started) == 1
    assert world.started[-1]["env"] == {
        "AGENT_CI_REPOSITORY": REPO,
        "AGENT_CI_PULL_REQUEST": "7",
        "AGENT_CI_HEAD_SHA": SHA,
        "AGENT_CI_BASE_REF": "develop",
    }


def test_a_handed_check_cancelled_before_its_vm_ends_cancelled(world: World, tmp_path: Path) -> None:
    archive = tmp_path / "head.tar.gz"
    archive.write_bytes(head_archive())
    reports: list[tuple[str, Mapping[str, Any]]] = []

    async def report(state: str, answer: Mapping[str, Any]) -> None:
        reports.append((state, dict(answer)))

    async def body(area: Area) -> None:
        assert await area.take(HANDOVER, HandedOwner(**OWNER), check(), archive, report)
        [found] = area.checks.values()
        area.cancel_handed(HANDOVER, "closed")
        area.cancel_handed(HANDOVER, "stopped")  # the first reason wins
        assert found.task is not None
        await asyncio.gather(found.task, return_exceptions=True)
        for _ in range(3):
            await asyncio.sleep(0)

    _run(world, body)
    assert reports[-1][0] == "ended"
    assert reports[-1][1]["state"] == "cancelled"
    assert reports[-1][1]["reason"] == "closed"


def test_a_cancelled_unstarted_check_s_report_is_held_only_until_it_ran(world: World, tmp_path: Path) -> None:
    """`_settled` keeps the report of a taken check cancelled before it began while it runs, and its done callback
    removes it again: the set of pending reports never grows."""
    archive = tmp_path / "head.tar.gz"
    archive.write_bytes(head_archive())
    reports: list[tuple[str, int]] = []

    async def body(area: Area) -> int:
        async def report(state: str, _answer: Mapping[str, Any]) -> None:
            reports.append((state, len(area._reports)))

        assert await area.take(HANDOVER, HandedOwner(**OWNER), check(), archive, report)
        [found] = area.checks.values()
        area.cancel_handed(HANDOVER, "closed")
        assert found.task is not None
        await asyncio.gather(found.task, return_exceptions=True)
        for _ in range(3):
            await asyncio.sleep(0)
        return len(area._reports)

    assert _run(world, body) == 0
    assert reports == [("ended", 1)]  # held while it ran, removed once it had run


def test_a_handed_check_cancelled_while_it_runs_ends_cancelled(world: World, tmp_path: Path) -> None:
    """A cancel the source forwards after the check reported `running`: its job is killed and it ends `cancelled`."""
    archive = tmp_path / "head.tar.gz"
    archive.write_bytes(head_archive())
    reports: list[tuple[str, Mapping[str, Any]]] = []

    async def report(state: str, answer: Mapping[str, Any]) -> None:
        reports.append((state, dict(answer)))

    async def body(area: Area) -> None:
        # no script for the command: its job runs until it is killed
        assert await area.take(HANDOVER, HandedOwner(**OWNER), check(command="sleep 600"), archive, report)
        [found] = area.checks.values()
        while not reports:
            await asyncio.sleep(0)
        assert reports[0][0] == "running"
        assert found.workvm_id is not None
        area.cancel_handed(HANDOVER, "superseded")
        assert found.task is not None
        assert not found.task.cancelled()  # the VM is there: the loop kills the job and ends the check
        await found.task
        assert found.state == "cancelled"
        assert world.helper.jobs[str(found.job_id)].state == "killed"

    _run(world, body)
    assert [state for state, _answer in reports] == ["running", "ended"]
    assert reports[-1][1]["state"] == "cancelled"
    assert reports[-1][1]["reason"] == "superseded"


def test_a_handed_check_stopped_while_it_reports_its_start_deletes_its_vm(world: World, tmp_path: Path) -> None:
    """The daemon's shutdown (`Area.close`) cancels the check during its slow `running` report to the hub: the VM it
    obtained is deleted and the check reports its end."""
    archive = tmp_path / "head.tar.gz"
    archive.write_bytes(head_archive())
    reports: list[tuple[str, Mapping[str, Any]]] = []
    reporting = asyncio.Event()

    async def report(state: str, answer: Mapping[str, Any]) -> None:
        reports.append((state, dict(answer)))
        if state == "running":
            reporting.set()
            await asyncio.Event().wait()  # the hub does not answer before the shutdown

    async def body(area: Area) -> tuple[str, str, str | None]:
        assert await area.take(HANDOVER, HandedOwner(**OWNER), check(), archive, report)
        [found] = area.checks.values()
        await reporting.wait()
        await area.close()
        assert found.workvm_id is not None
        assert found.job_id is None  # the job never started
        return found.state, str(found.reason), await records.delete_reason(area.db, found.workvm_id)

    assert _run(world, body) == ("error", "vm_lost", "ci_ended")
    assert [state for state, _answer in reports] == ["running", "ended"]


async def _room_here(area: Area) -> None:
    """The admission would start a CI VM now (the counterpart of `_full`)."""

    async def yes(_size: str, *, kind: str = "work") -> bool:
        return True

    area.workvms.can_start = yes  # type: ignore[method-assign,assignment]


async def _kept_then_started(area: Area, kept: Mapping[str, Any]) -> str:
    """`kept` is refused `handover_deferred` while `can_start` is false - so it stays queued at the controller, never
    in this device's VM queue - with no back-off of its size; once `can_start` holds it starts here."""
    with pytest.raises(LinkRefused, match="handover_deferred"):
        await area.handle("check", kept)
    assert all(found.key != kept["key"] for found in area.checks.values())  # nothing queued for a VM here
    assert area._deferred == {}  # no back-off
    assert (await area.handle("capacity", {"size": "standard"}))["fits"] is True  # the hint still counts for the size
    await _room_here(area)
    check_id = (await area.handle("check", kept))["check_id"]
    assert area.checks[check_id].handover_id is None
    task = area.checks[check_id].task
    assert task is not None
    await task
    return str((await area.handle("result", {"check_id": check_id}))["state"])


@pytest.mark.parametrize("pulled", [True, False], ids=["after_pull", "after_restart"])
def test_a_check_of_a_session_on_another_device_stays_queued_at_the_controller_and_backs_off_no_size(
    world: World, spool: Path, pulled: bool
) -> None:
    """Spec 16 section 18.6: the hub hands only checks of the calling device's own sessions (403 for another device's
    session), so a check whose owner's session is not in the runner's records is refused `handover_deferred` without
    a room request, an upload or a back-off: it stays queued at the controller, a check of a local session of the same
    size that the controller still sends - one of the same or an earlier head; the checks of later heads stay queued at
    the controller behind it (strict order, ADR-817, `test_controller.py`) - is still handed, and it starts here once
    the admission would start its VM. The records decide, not what
    `pull` saw: after a restart of the runner the controller asks a fresh area for the check of a head it kept, with
    no `pull` before."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    remote = {**OWNER, "session_id": "0193000c-0000-7000-8000-0000000000e4"}
    handover = Handover()

    class Pulls:
        async def find(self, _repo: str, _number: int, _org_id: str | None = None) -> Any:
            return owner_of(remote)

    async def body(area: Area) -> str:
        await _full(area)
        if pulled:
            assert (await area.handle("pull", {"repo": REPO, "number": 8}))["owner"] == remote
        kept = {**request(key=f"{REPO}#8@{SHA}/unit"), "owner": remote}
        with pytest.raises(LinkRefused, match="handover_deferred"):
            await area.handle("check", kept)
        assert handover.handed == []  # no room request, no upload
        handed = (await area.handle("check", request()))["check_id"]  # a local session's check of the same size
        assert area.checks[handed].handover_id == HANDOVER
        assert len(handover.handed) == 1
        state = await _kept_then_started(area, kept)
        assert len(handover.handed) == 1  # started here: never handed
        return state

    assert _run(world, body, spool=spool, handover=handover, pulls=Pulls()) == "passed"
    assert any(line.startswith("runner.ci check_kept") and "reason=remote_owner" in line for line in world.logs)
    assert not any(line.startswith("runner.ci check_deferred") for line in world.logs)
    assert any(line.startswith("runner.ci check_started") for line in world.logs)


def test_a_403_of_the_room_request_keeps_the_check_queued_at_the_controller_without_a_back_off(
    world: World, spool: Path
) -> None:
    """Defence in depth: the records name the owner's session as this device's, but the hub refuses it (`403` of `POST
    /v1/device/ci-handovers/room`, `Forbidden`): the check is refused `handover_deferred` and stays queued at the
    controller, no size is backed off, another check of the size is still handed, and it starts here once the
    admission would start its VM."""
    world.scripts[PASSING] = (TAIL, "exited", 0)
    handover = Handover()
    forbidden = [True]
    hand = handover.hand

    async def refusing(
        owner: HandedOwner, spec: Mapping[str, Any], archive: Path, memory_mib: int, *, key: str
    ) -> str | None:
        if forbidden.pop():
            raise Forbidden
        return await hand(owner, spec, archive, memory_mib, key=key)

    handover.hand = refusing  # type: ignore[method-assign]

    async def body(area: Area) -> str:
        await _full(area)
        with pytest.raises(LinkRefused, match="handover_deferred"):
            await area.handle("check", request())
        assert area.checks == {}  # nothing queued for a VM here
        assert area._deferred == {}  # no back-off
        forbidden.append(False)
        handed = (await area.handle("check", request("lint")))["check_id"]  # the same size, still handed
        assert area.checks[handed].handover_id == HANDOVER
        forbidden.append(True)
        return await _kept_then_started(area, request())

    assert _run(world, body, spool=spool, handover=handover) == "passed"
    assert any(line.startswith("runner.ci check_kept") and "reason=forbidden" in line for line in world.logs)
    assert not any(line.startswith("runner.ci check_deferred") for line in world.logs)
    assert any(line.startswith("runner.ci check_started") for line in world.logs)


def test_only_a_device_with_a_ci_area_announces_ci_checks(tmp_path: Path) -> None:
    """The hub hands CI checks only to devices that announce `ci.checks` on the live channel: a device whose
    `ci/area.json` fits and names a spool (the area runs no checks without one)."""
    from agent_runner.sync.ws import CI_CHECKS, features  # noqa: PLC0415

    def announced() -> bool:
        return CI_CHECKS in features(SimpleNamespace(config=SimpleNamespace(home=tmp_path)))

    assert not announced()  # no area file
    area = tmp_path / "ci" / "area.json"
    area.parent.mkdir()
    area.write_text('{"socket": "/run/agent-ci/ci.sock", "gid": 601}', encoding="utf-8")
    assert not announced()  # no spool: no checks
    area.write_text('{"socket": "/run/agent-ci/ci.sock", "gid": 601, "spool": "/var/spool/ci"}', encoding="utf-8")
    assert announced()
    assert CI_CHECKS not in features(SimpleNamespace(config=SimpleNamespace()))  # no home


class AreaLink:
    """The controller's socket to the runner, straight to the area; `ops` records every operation asked."""

    def __init__(self, area: Area) -> None:
        self.area = area
        self.ops: list[str] = []

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        self.ops.append(op)
        return dict(await self.area.handle(op, body))


def test_a_held_check_never_reaches_the_handover(world: World, tmp_path: Path) -> None:
    """ADR-655: a heavy check whose head has no defect-free Review 1 comment yet stays queued - no `capacity`, no
    `check`, no room request and no upload on the handover path - and is handed only once the comment exists."""
    from .test_area import _pull_operation  # noqa: PLC0415
    from .test_controller import TASK_URL, FakeGitHub, _by_hand, _statuses  # noqa: PLC0415

    spool = tmp_path / "controller-spool"
    spool.mkdir()
    handover = Handover()
    rooms: list[bool] = []
    hint = handover.room

    def room() -> bool:
        rooms.append(True)
        return hint()

    handover.room = room  # type: ignore[method-assign]
    github = FakeGitHub(spool)  # no Review 1 comment of the head
    clock = [100.0]

    async def body(area: Area) -> list[str]:
        await _full(area)
        await _pull_operation(area, REPO, 7)
        link = AreaLink(area)
        settings = config(spool=str(spool), task_url=TASK_URL)
        control = Controller(settings, link, github, world.logs.append, clock=lambda: clock[0], wall=lambda: 1e6)
        _by_hand(control, github)  # since ADR-889 only heavy checks are held for Review 1
        await control.poll()
        for tick in range(3):
            clock[0] = 103.0 + tick * 1000
            await control.advance()
        assert "capacity" not in link.ops
        assert "check" not in link.ops
        assert (handover.handed, rooms, area.checks) == ([], [], {})
        assert control.metrics.held > 0
        github.reviewed.add(SHA)  # the comment is there: the same checks go the handover path
        clock[0] = 10_000.0
        await control.advance()
        return link.ops

    ops = _run(world, body, spool=spool, handover=handover)
    assert "capacity" in ops
    assert "check" in ops
    assert len(handover.handed) == 2
    assert rooms
    assert any(state == "pending" for state, _description in _statuses(github, "agent/unit"))


def test_the_short_devices_controller_sets_the_status_of_a_handed_check(world: World, tmp_path: Path) -> None:
    from .test_area import _pull_operation  # noqa: PLC0415
    from .test_controller import TASK_URL, FakeGitHub, _statuses  # noqa: PLC0415

    spool = tmp_path / "controller-spool"
    spool.mkdir()
    handover = Handover()
    github = FakeGitHub(spool)
    github.reviewed.add(SHA)  # the head's Review 1 comment exists (ADR-655): the check is not held
    clock = [100.0]

    async def body(area: Area) -> None:
        await _full(area)
        await _pull_operation(area, REPO, 7)
        settings = config(spool=str(spool), task_url=TASK_URL)
        control = Controller(
            settings, AreaLink(area), github, world.logs.append, clock=lambda: clock[0], wall=lambda: 1e6
        )
        await control.poll()
        clock[0] = 103.0
        await control.advance()  # a VM would not start here, the hub takes handed checks: the check is handed
        assert len(handover.handed) == 2
        assert all(found.task is None for found in area.checks.values())
        handover.answers[HANDOVER] = {
            "state": "passed",
            "exit_code": 0,
            "duration_ms": 125_000,
            "ready_ms": 1000,
            "summary": {"passed": 3, "failed": 0, "skipped": None, "errors": None},
            "log": None,
            "reason": None,
            "workvm_id": "wvm-0000000a",
        }
        clock[0] = 200.0
        await control.advance()

    _run(world, body, spool=spool, handover=handover)
    assert _statuses(github, "agent/unit")[-1] == ("success", "passed in 2m05s: 3 passed, 0 failed")
