"""A CI check on another device with room (ML-20, `agent_runner.ci.area` and `agent_runner.ci.placed`), every branch of
the runner's side: the source's `capacity`, its hand-over to the hub (`Area._remote`) with each answer of the hub - a
stored request it polls, without a deadline of its own, until the hub's job placed it or ended it - its fallback to this
device only on the hub's answer, the ticket bound to the run (a re-run gets a new one), and
`Area.close`; the target's `placed.carry` and `placed.step` with its CI VM downloading the head itself (D-2020-14), and
a listed `running` check a restarted runner ends without a VM (D-14). Real PostgreSQL, fake Lima and job helper
(`tests/platform/runner/workvm/kit.py`); the hub is a scripted double of `placed.Placer` (source) and of the hub client
(target)."""

from __future__ import annotations

import asyncio
import io
import tarfile
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest

from agent_runner.admission import CI
from agent_runner.ci import placed
from agent_runner.ci.area import FETCH_SCRIPT, FETCH_SECONDS, Area
from agent_runner.ci.github import ARCHIVE_MAX
from agent_runner.operations.extensions import OperationFailed
from agent_runner.store.migrate import migrate
from agent_runner.workvm import records
from agent_runner.workvm.manager import PLACED_REFUSED, WORKSPACE, WorkVms

from ..workvm.kit import World
from .kit import ORG, PR_SESSION, PR_TASK, REPO, SHA, WG

OWNER = {"org_id": ORG, "wg_id": WG, "task_id": PR_TASK, "session_id": PR_SESSION}
WG_KEY = bytes(range(32, 64))
ARCHIVE = "0123456789abcdef01234567.tar.gz"
PASSING = "pytest -q"
WAITING = "sleep 600"
"""A command the fake job helper keeps `running` until it is killed (no script)."""
TAIL = b"collected 3 items\n...\n============ 3 passed in 0.12s ============\n"
URL = "https://codeload.github.com/example-org/example-repo/legacy.tar.gz/" + SHA + "?token=short-lived"
KEY = f"{REPO}#7@{SHA}/unit"
NONCE = "0f" * 16
"""The run nonce of the source's record of the check the target's orders name (`Check.nonce`)."""
FILES = {"example-repo-aaaaaaa/README.md": b"hello", "example-repo-aaaaaaa/app.py": b"x = 1\n"}
RESULT = {
    "state": "passed",
    "reason": None,
    "exit_code": 0,
    "duration_ms": 1234,
    "ready_ms": 56,
    "output_bytes": 78,
    "summary": {"passed": 3, "failed": 0, "skipped": None, "errors": None},
    "log": {"bytes": 78, "kept": "nowhere"},
    "tail": None,
    "workvm_id": "wvm-0000000b",
    "job_id": "j-00000000000b",
    "started": "2026-12-22T10:00:00Z",
    "finished": "2026-12-22T10:01:00Z",
}
SEALED = "sealed-result"


def head_archive() -> bytes:
    """A GitHub tarball: one top directory with the files."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in FILES.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


@pytest.fixture
def world(runner_dsn: str, tmp_path: Path) -> World:
    assert migrate(runner_dsn).status == "applied"
    found = World(dsn=runner_dsn, tmp=tmp_path)
    found.scripts[PASSING] = (TAIL, "exited", 0)
    return found


@pytest.fixture
def spool(tmp_path: Path) -> Path:
    path = tmp_path / "spool"
    path.mkdir()
    (path / ARCHIVE).write_bytes(head_archive())
    return path


def request(*, fetch: bool = True, command: str = PASSING) -> dict[str, Any]:
    body: dict[str, Any] = {
        "owner": OWNER,
        "key": KEY,
        "archive": ARCHIVE,
        "check": {"name": "unit", "command": command, "cwd": ".", "cpus": 4, "timeout_seconds": 600},
        "head": {"repo": REPO, "number": 7, "sha": SHA, "base_ref": "develop"},
    }
    if fetch:
        body["fetch"] = {"url": URL}
    return body


Poll = dict[str, Any] | None | Callable[["Placer"], dict[str, Any] | None]


class Placer:
    """The hub's side of a placement as the source's area sees it (`placed.Placer`), scripted: `places`, `polls` and
    `withdraws` are answered in turn, the last one again and again (a poll may be a function of the double). By default
    no device had claimed a check whose ticket is settled (`WITHDRAWN`)."""

    def __init__(
        self, *, room: bool = True, places: tuple[dict[str, Any] | None, ...] = (), polls: tuple[Poll, ...] = ()
    ) -> None:
        self.has_room = room
        self.places = list(places)
        self.polls = list(polls)
        self.rooms: list[tuple[str, int]] = []
        self.placed: list[dict[str, Any]] = []
        self.polled: list[str] = []
        self.cancels: list[tuple[str, str]] = []
        self.cancel_answers = []
        self.results: dict[str, dict[str, Any]] = {}
        self.withdraws: list[dict[str, Any] | None] = [WITHDRAWN]
        self.withdrawn: list[tuple[str, str]] = []
        """The run nonce and the reason of each question that settles a ticket."""

    async def room(self, session_id: str, cpus: int) -> bool:
        await asyncio.sleep(0)
        self.rooms.append((session_id, cpus))
        return self.has_room

    async def place(
        self, wg_id: str, session_id: str, key: str, cpus: int, order: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        await asyncio.sleep(0)
        assert (wg_id, session_id, key, cpus) == (WG, PR_SESSION, KEY, 4)
        self.placed.append(dict(order))
        return self.places.pop(0) if len(self.places) > 1 else self.places[0]

    async def withdraw(self, session_id: str, key: str, nonce: str, cpus: int, reason: str) -> dict[str, Any] | None:
        await asyncio.sleep(0)
        assert (session_id, key, cpus) == (PR_SESSION, KEY, 4)
        self.withdrawn.append((nonce, reason))
        return self.withdraws.pop(0) if len(self.withdraws) > 1 else self.withdraws[0]

    async def poll(self, ident: str) -> dict[str, Any] | None:
        await asyncio.sleep(0)
        self.polled.append(ident)
        answer = self.polls.pop(0) if len(self.polls) > 1 else self.polls[0]
        return answer(self) if callable(answer) else answer

    async def cancel(self, ident: str, reason: str) -> bool:
        await asyncio.sleep(0)
        self.cancels.append((ident, reason))
        return self.cancel_answers.pop(0) if self.cancel_answers else True

    cancel_answers: list[bool]
    """Whether the hub answered each cancel in turn (False: the answer was lost), then True."""

    async def result(self, wg_id: str, ident: str, sealed: str) -> dict[str, Any] | None:
        await asyncio.sleep(0)
        assert (wg_id, ident) == (WG, "p1")
        return self.results.get(sealed)


PLACED = {"id": "p1", "state": "placed", "reason": None, "target_id": "t", "result_sealed": None}
REQUESTED = {"id": "p1", "state": "requested", "reason": None, "target_id": None, "result_sealed": None}
"""The hub's answer to `place`: the request stored, its job places it (`agent_hub.ciplace.jobs`)."""
WITHDRAWN = {"id": "p1", "state": "ended", "reason": "cancelled", "target_id": None, "result_sealed": None}
"""The hub's answer to `withdraw` for a check no device claimed (`agent_hub.ciplace.store.withdraw`)."""
RUNNING = {**PLACED, "state": "running"}


async def _no_audit(item: Mapping[str, Any]) -> None:
    del item


Body = Callable[[Area], Awaitable[Any]]


def _source(
    world: World,
    spool: Path,
    placer: Placer,
    body: Body,
    *,
    anywhere: bool = True,
    desired: dict[str, Any] | None = None,
    **settings: Any,
) -> Any:
    """`body` with the source's area: no room on this device (`start_refusal` says `slot`), the hub's placements on
    while `anywhere` (the device state names `ci_place` true); `desired` replaces the device state."""

    async def main(workvms: WorkVms) -> Any:
        area = Area(
            workvms,
            _no_audit,
            world.logs.append,
            spool=spool,
            placer=placer,
            env=SimpleNamespace(
                desired=desired if desired is not None else {"ci_placements": [], "ci_place": True} if anywhere else {}
            ),
            **{"poll_s": 0.0, **settings},
        )

        async def start_refusal(cpus: int, *, kind: str = CI) -> str | None:
            del cpus, kind
            return "slot"

        area.workvms.start_refusal = start_refusal  # type: ignore[method-assign]
        try:
            return await body(area)
        finally:
            await area.close()

    return world.run(main)


async def _ended(area: Area, check_id: str) -> dict[str, Any]:
    found = area.checks[check_id]
    assert found.task is not None
    await asyncio.gather(found.task, return_exceptions=True)
    await asyncio.sleep(0)
    return dict(await area.handle("result", {"check_id": check_id}))


async def _checked(area: Area, body: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    check_id = str((await area.handle("check", body or request()))["check_id"])
    return check_id, await _ended(area, check_id)


# -- the source: capacity --------------------------------------------------------------------------------------------


def test_capacity_answers_elsewhere_only_with_the_owner_the_switch_and_room_at_another_device(
    world: World, spool: Path
) -> None:
    placer = Placer(room=True)

    async def body(area: Area) -> list[Mapping[str, Any]]:
        return [
            await area.handle("capacity", {"cpus": 4, "owner": OWNER}),
            await area.handle("capacity", {"cpus": 4}),  # a controller that names no owner
        ]

    elsewhere, without_owner = _source(world, spool, placer, body)
    assert elsewhere == {"fits": True, "reason": None, "elsewhere": True}
    assert without_owner == {"fits": False, "reason": "slot"}
    assert placer.rooms == [(PR_SESSION, 4)]  # only the request with the owner asked the hub

    def nowhere(area: Area) -> Awaitable[Mapping[str, Any]]:
        return area.handle("capacity", {"cpus": 4, "owner": OWNER})

    no_room = Placer(room=False)
    assert _source(world, spool, no_room, nowhere) == {"fits": False, "reason": "slot"}
    assert no_room.rooms == [(PR_SESSION, 4)]
    switched_off = Placer(room=True)
    assert _source(world, spool, switched_off, nowhere, anywhere=False) == {"fits": False, "reason": "slot"}
    assert switched_off.rooms == []  # the switch is off: the hub is not asked


@pytest.mark.parametrize(
    "desired",
    [
        {"ci_placements": [{"id": "p9", "state": "running"}], "ci_place": False},
        {"ci_placements": []},
        {"ci_place": "true"},
    ],
)
def test_the_hub_is_asked_for_room_only_while_it_names_ci_place_true(
    world: World, spool: Path, desired: dict[str, Any]
) -> None:
    """Review 1 pass 10, defect 2: with the switch off the hub still sends `ci_placements` while checks placed on this
    device are open, but `ci_place` false. The source reads only `ci_place`: no `room` call (which the hub would answer
    404), no hand-over, the check waits here as before; neither the list alone nor a value other than `true` counts."""
    placer = Placer(room=True, places=(PLACED,))

    async def body(area: Area) -> tuple[Mapping[str, Any], tuple[str, dict[str, Any]]]:
        return await area.handle("capacity", {"cpus": 4, "owner": OWNER}), await _checked(area)

    capacity, (_check_id, answer) = _source(world, spool, placer, body, desired=desired)
    assert capacity == {"fits": False, "reason": "slot"}
    assert placer.rooms == []
    assert placer.placed == []
    assert answer["state"] == "passed"  # here, as before


# -- the source: the hand-over and its answers -----------------------------------------------------------------------


def test_a_check_the_hub_could_not_place_runs_on_this_device(world: World, spool: Path) -> None:
    placer = Placer(places=({"state": placed.NO_ROOM},))
    _check_id, answer = _source(world, spool, placer, _checked)
    assert answer["state"] == "passed"
    assert len(placer.placed) == 1
    assert placer.placed[0]["url"] == URL
    assert placer.placed[0]["key"] == KEY
    assert placer.polled == []
    assert world.browser.uploads == [("/workspace", FILES)]  # from the controller's archive
    assert world.browser.fetched == []
    assert any(line.startswith("runner.ci placement_none") for line in world.logs)


@pytest.mark.parametrize("reason", sorted(placed.BACK))
def test_a_placement_that_went_back_before_it_ran_runs_on_this_device(world: World, spool: Path, reason: str) -> None:
    placer = Placer(places=(PLACED,), polls=({"state": "placed"}, {"state": "gone", "reason": reason}))
    _check_id, answer = _source(world, spool, placer, _checked)
    assert answer["state"] == "passed"
    assert len(world.started) == 1  # here, once
    assert any(line.startswith("runner.ci placement_back") and f"reason={reason}" in line for line in world.logs)


@pytest.mark.parametrize("seen", [("running", "requested"), ("running",)])
def test_a_claimed_placement_whose_vm_was_refused_runs_here_once_it_went_back(
    world: World, spool: Path, seen: tuple[str, ...]
) -> None:
    """The target claimed the check (`running`), then its VM was refused before it existed (`requested` again, which
    the area may miss between two polls) and no device was left (`gone` `refused`): nothing ran, so it runs here."""
    polls = (*({"state": state} for state in seen), {"state": "gone", "reason": "refused"})
    placer = Placer(places=(PLACED,), polls=polls)
    _check_id, answer = _source(world, spool, placer, _checked)
    assert answer["state"] == "passed"
    assert len(world.started) == 1


def test_a_placement_lost_after_it_ran_ends_vm_lost_and_never_runs_here(world: World, spool: Path) -> None:
    placer = Placer(places=(PLACED,), polls=({"state": "running"}, {"state": "gone", "reason": "vm_lost"}))
    _check_id, answer = _source(world, spool, placer, _checked)
    assert (answer["state"], answer["reason"]) == ("error", "vm_lost")
    assert world.started == []


def test_a_placed_check_takes_the_opened_result(world: World, spool: Path) -> None:
    placer = Placer(
        places=(PLACED,),
        polls=({"state": "placed"}, {"state": "running"}, {"state": "ended", "result_sealed": SEALED}),
    )
    placer.results[SEALED] = RESULT
    _check_id, answer = _source(world, spool, placer, _checked)
    assert {key: answer[key] for key in ("state", "exit_code", "summary", "log", "reason", "workvm_id", "job_id")} == {
        key: RESULT[key] for key in ("state", "exit_code", "summary", "log", "reason", "workvm_id", "job_id")
    }
    assert (answer["duration_ms"], answer["ready_ms"]) == (1234, 56)
    assert world.started == []


def test_a_stored_request_is_polled_until_the_hub_s_job_placed_it(world: World, spool: Path) -> None:
    """The hub stores the request (`requested`) and its job places it outside the request: the area polls until then
    and follows the placement; nothing is cancelled, nothing runs here."""
    placer = Placer(
        places=(REQUESTED,),
        polls=(
            {"state": "requested"},
            {"state": "requested"},
            {"state": "placed"},
            {"state": "running"},
            {"state": "ended", "result_sealed": SEALED},
        ),
    )
    placer.results[SEALED] = RESULT
    _check_id, answer = _source(world, spool, placer, _checked)
    assert answer["state"] == "passed"
    assert placer.cancels == []
    assert world.started == []


def test_a_request_waits_for_the_hub_s_answer_without_a_deadline_of_its_own_and_runs_here_on_unplaced(
    world: World, spool: Path
) -> None:
    """Review 2 defect 1 (E-76): the device keeps no deadline for a stored request. However long it stays `requested`
    (the clock runs far past the former 30 s), the area neither cancels nor runs it; only the hub's answer `gone`
    `unplaced` (its job could not place it within its own bound, or the switch is off) sends it back here, once."""
    ticks = iter(range(0, 1_000_000, 7))

    def hub(double: Placer) -> dict[str, Any]:
        assert world.started == []  # nothing runs here while the hub holds the request
        if len(double.polled) >= 40:
            return {"state": "gone", "reason": placed.UNPLACED}
        return {"state": "requested"}

    placer = Placer(places=(REQUESTED,), polls=(hub,))
    _check_id, answer = _source(world, spool, placer, _checked, clock=lambda: float(next(ticks)))
    assert answer["state"] == "passed"
    assert placer.cancels == []
    assert len(placer.polled) == 40
    assert len(world.started) == 1  # here, once, after the hub's answer
    assert any(line.startswith("runner.ci placement_back") and "reason=unplaced" in line for line in world.logs)


class ByTicket(Placer):
    """The hub as it answers `place`: one row per ticket (`agent_hub.ciplace.store.place`), a known ticket answered
    with its row as it stands. The first run's row is placed and ended by the controller's cancel; any later ticket
    finds no room."""

    def __init__(self) -> None:
        super().__init__(polls=(self._row,))
        self.tickets: list[str] = []
        self.rows: dict[str, dict[str, Any]] = {}

    async def place(
        self, wg_id: str, session_id: str, key: str, cpus: int, order: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        await asyncio.sleep(0)
        assert (wg_id, session_id, key, cpus) == (WG, PR_SESSION, KEY, 4)
        self.placed.append(dict(order))
        ticket = placed.ticket_of(key, str(order["nonce"]))
        self.tickets.append(ticket)
        if ticket in self.rows:
            return dict(self.rows[ticket])  # the hub adopts: the row of the earlier run as it stands
        if not self.rows:
            self.rows[ticket] = dict(PLACED)
            return dict(PLACED)
        return {"state": placed.NO_ROOM}

    def _row(self, double: Placer) -> dict[str, Any]:
        del double
        [row] = [row for row in self.rows.values() if row["id"] == "p1"]
        if self.cancels:
            row.update(state="ended", reason="cancelled", result_sealed=None)
        return dict(row)


def test_a_superseded_check_wanted_again_without_room_gets_a_new_ticket_and_runs(world: World, spool: Path) -> None:
    """Review 2 defect 2: the ticket is bound to the run (`Check.nonce`). A check placed elsewhere is superseded (its
    placement ends `cancelled`); the same key is wanted again while this device still has no room. The new run hands
    the hub a new ticket, so it never adopts the ended placement of the first run: the hub has no room for it, and it
    runs here."""
    placer = ByTicket()

    async def body(area: Area) -> tuple[dict[str, Any], dict[str, Any]]:
        first = str((await area.handle("check", request()))["check_id"])
        while area.checks[first].placement is None:
            await asyncio.sleep(0)
        await area.handle("cancel", {"check_id": first, "reason": "superseded"})
        ended = await _ended(area, first)
        return ended, (await _checked(area))[1]

    first, second = _source(world, spool, placer, body)
    assert (first["state"], first["reason"]) == ("cancelled", "superseded")
    assert second["state"] == "passed"
    assert len(placer.tickets) == 2
    assert placer.tickets[0] != placer.tickets[1]
    assert placer.placed[0]["key"] == placer.placed[1]["key"] == KEY
    assert placer.placed[0]["nonce"] != placer.placed[1]["nonce"]
    assert len(world.started) == 1  # the second run, here


def test_a_result_that_does_not_open_ends_the_check_result_invalid(world: World, spool: Path) -> None:
    placer = Placer(places=(PLACED,), polls=({"state": "ended", "result_sealed": SEALED},))
    placer.results[SEALED] = {"state": "not-a-state"}
    _check_id, answer = _source(world, spool, placer, _checked)
    assert (answer["state"], answer["reason"]) == ("error", "result_invalid")
    unopened = Placer(places=(PLACED,), polls=({"state": "ended", "result_sealed": "other"},))
    _check_id, answer = _source(world, spool, unopened, _checked)
    assert (answer["state"], answer["reason"]) == ("error", "result_invalid")


def test_a_hub_silent_for_lost_s_ends_the_placed_check_vm_lost(world: World, spool: Path) -> None:
    ticks = iter(range(10_000))
    placer = Placer(places=(PLACED,), polls=(None,))
    _check_id, answer = _source(world, spool, placer, _checked, lost_s=5.0, clock=lambda: float(next(ticks)))
    assert (answer["state"], answer["reason"]) == ("error", "vm_lost")
    assert 1 <= len(placer.polled) <= 6
    assert world.started == []
    assert any(line.startswith("runner.ci placement_unheard") for line in world.logs)


def test_a_lost_answer_to_place_is_asked_again_with_the_same_ticket_and_never_runs_here(
    world: World, spool: Path
) -> None:
    """Defect 7 of Review 1: the first two answers are lost (the hub may have placed it); the check is asked again
    until the hub answers, and it never runs on this device meanwhile."""
    placer = Placer(places=(None, None, PLACED), polls=({"state": "ended", "result_sealed": SEALED},))
    placer.results[SEALED] = RESULT
    _check_id, answer = _source(world, spool, placer, _checked)
    assert answer["state"] == "passed"
    assert len(placer.placed) == 3
    assert all(order == placer.placed[0] for order in placer.placed)  # the same check, so the same ticket
    assert world.started == []
    assert world.browser.uploads == []
    assert sum(line.startswith("runner.ci placement_unsure") for line in world.logs) == 2


@pytest.mark.parametrize("claimed", [False, True])
def test_a_refusal_after_a_lost_answer_proves_nothing_and_the_ticket_is_settled(
    world: World, spool: Path, claimed: bool
) -> None:
    """The hub took the request, its answer was lost, and the switch went off: only the hub's answer that no device
    claimed the check runs it here; one a device claimed is followed."""
    placer = Placer(places=(None, {"state": placed.NO_ROOM}), polls=({"state": "ended", "result_sealed": SEALED},))
    placer.results[SEALED] = RESULT
    if claimed:
        placer.withdraws = [RUNNING]
    _check_id, answer = _source(world, spool, placer, _checked)
    assert answer["state"] == "passed"
    assert len(placer.placed) == 2
    assert placer.withdrawn == [(placer.placed[0]["nonce"], "stopped")]
    assert placer.cancels == []
    assert len(world.started) == (0 if claimed else 1)


def _away(*_args: Any) -> Any:
    raise psycopg.OperationalError("away")


@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize("fault", ["transport", "store", "refusals"])
def test_a_hub_that_never_answers_clearly_ends_the_check_and_never_runs_it_here(
    world: World, spool: Path, monkeypatch: pytest.MonkeyPatch, *, fault: str, cancelled: bool
) -> None:
    """Every attempt goes back to the caller, whose looks at the cancel and at the time end the wait: past the time a
    run elsewhere could take, or past the silence a VM is allowed once the controller cancelled the check."""
    now = [0.0]

    def clock() -> float:
        now[0] += 1.0
        return now[0]

    placer = Placer(places=(None, {"state": placed.NO_ROOM}) if fault == "refusals" else (None,))
    placer.withdraws = [{} if fault == "refusals" else None]
    if fault == "store":
        monkeypatch.setattr(placer, "place", _away)

    async def body(area: Area) -> dict[str, Any]:
        check_id = str((await area.handle("check", request()))["check_id"])
        if cancelled:
            await area.handle("cancel", {"check_id": check_id, "reason": "closed"})
        async with asyncio.timeout(20):
            return await _ended(area, check_id)

    answer = _source(world, spool, placer, body, lost_s=20.0, clock=clock)
    assert (answer["state"], answer["reason"]) == (("cancelled", "closed") if cancelled else ("error", "vm_lost"))
    assert (now[0] < 600) is cancelled  # the check's own time limit is 600 s
    assert world.started == []


@pytest.mark.parametrize(
    "after",
    [
        None,
        {"state": "gone", "reason": "vm_lost"},
        {"state": "gone", "reason": "unsealed"},
        {"state": "ended", "result_sealed": "restarted"},
        {"state": "ended", "result_sealed": "unreadable"},
    ],
)
def test_a_cancelled_check_stays_cancelled_whatever_became_of_its_placement(
    world: World, spool: Path, after: dict[str, Any] | None
) -> None:
    """An `error` here is one the hub's schedule would repeat although the controller cancelled the check."""
    ticks = iter(range(1_000_000))

    def hub(double: Placer) -> dict[str, Any] | None:
        return after if double.cancels else {"state": "running"}

    placer = Placer(places=(PLACED,), polls=(hub,))
    placer.results["restarted"] = placed.RESTARTED_RESULT

    async def body(area: Area) -> dict[str, Any]:
        check_id = str((await area.handle("check", request()))["check_id"])
        while area.checks[check_id].state != "running":
            await asyncio.sleep(0)
        await area.handle("cancel", {"check_id": check_id, "reason": "closed"})
        return await _ended(area, check_id)

    answer = _source(world, spool, placer, body, lost_s=5.0, clock=lambda: float(next(ticks)))
    assert (answer["state"], answer["reason"]) == ("cancelled", "closed")
    assert placer.cancels == [("p1", "closed")]
    assert world.started == []


@pytest.mark.parametrize("claimed", [False, True])
def test_a_cancel_before_the_placement_is_known_settles_the_ticket(world: World, spool: Path, claimed: bool) -> None:
    """The controller cancels while the answer to `place` is still lost: a check no device claimed ends at the hub at
    once, a claimed one gets the cancel; the check ends `cancelled` with the controller's reason."""

    def after_cancel(double: Placer) -> dict[str, Any]:
        return {"state": "ended", "result_sealed": None} if double.cancels else {"state": "running"}

    placer = Placer(places=(None,), polls=(after_cancel,))
    if claimed:
        placer.withdraws = [RUNNING]

    async def body(area: Area) -> dict[str, Any]:
        check_id = str((await area.handle("check", request()))["check_id"])
        while not placer.placed:
            await asyncio.sleep(0)
        assert await area.handle("cancel", {"check_id": check_id, "reason": "closed"}) == {}
        return await _ended(area, check_id)

    answer = _source(world, spool, placer, body)
    assert (answer["state"], answer["reason"]) == ("cancelled", "closed")
    assert [reason for _nonce, reason in placer.withdrawn] == ["closed"]
    assert placer.cancels == ([("p1", "closed")] if claimed else [])
    assert world.started == []


def test_a_cancel_before_a_definite_no_room_ends_the_check_without_running_it(world: World, spool: Path) -> None:
    placer = Placer(places=(None, {"state": placed.NO_ROOM}))

    async def body(area: Area) -> dict[str, Any]:
        check_id = str((await area.handle("check", request()))["check_id"])
        while not placer.placed:
            await asyncio.sleep(0)
        await area.handle("cancel", {"check_id": check_id, "reason": "superseded"})
        return await _ended(area, check_id)

    answer = _source(world, spool, placer, body)
    assert (answer["state"], answer["reason"]) == ("cancelled", "superseded")
    assert placer.cancels == []
    assert world.started == []


def test_a_cancel_after_the_placement_reaches_the_hub_once(world: World, spool: Path) -> None:
    def after_cancel(double: Placer) -> dict[str, Any]:
        return {"state": "ended", "result_sealed": None} if double.cancels else {"state": "running"}

    placer = Placer(places=(PLACED,), polls=(after_cancel,))

    async def body(area: Area) -> dict[str, Any]:
        check_id = str((await area.handle("check", request()))["check_id"])
        while area.checks[check_id].state != "running":
            await asyncio.sleep(0)
        await area.handle("cancel", {"check_id": check_id, "reason": "superseded"})
        await area.handle("cancel", {"check_id": check_id, "reason": "closed"})  # a second cancel keeps the first
        return await _ended(area, check_id)

    answer = _source(world, spool, placer, body)
    assert (answer["state"], answer["reason"]) == ("cancelled", "superseded")
    assert placer.cancels == [("p1", "superseded")]


def test_closing_the_area_cancels_its_placements_at_the_hub(world: World, spool: Path) -> None:
    placer = Placer(places=(PLACED,), polls=({"state": "placed"},))

    async def body(area: Area) -> tuple[str, list[tuple[str, str]]]:
        check_id = str((await area.handle("check", request()))["check_id"])
        while area.checks[check_id].placement is None:
            await asyncio.sleep(0)
        await area.close()
        return area.checks[check_id].state, list(placer.cancels)

    state, cancels = _source(world, spool, placer, body)
    assert state == "cancelled"
    assert cancels == [("p1", "stopped")]


def test_a_check_with_room_here_or_without_a_link_runs_here_without_the_hub(world: World, spool: Path) -> None:
    placer = Placer(places=(PLACED,))
    _check_id, answer = _source(world, spool, placer, lambda area: _checked(area, request(fetch=False)))
    assert answer["state"] == "passed"
    assert placer.placed == []
    assert placer.rooms == []


# -- the target: carry and step --------------------------------------------------------------------------------------


class Hub:
    """The target's hub client (`placed.Hub`): every report recorded, answered as the hub would (`agent_hub.ciplace
    .store.report`). `rows` is the hub's state of each placement on this device: a claim (`running`) of a `placed` row
    makes it `running` and is acknowledged (`claimed`); a claim of a row that is no longer placed here is refused. A
    placement without a row is placed here. `claims` answers the next claims in turn instead (an exception is
    raised)."""

    def __init__(self, *claims: object) -> None:
        self.reports: list[dict[str, Any]] = []
        self.rows: dict[str, str] = {}
        self.claims = list(claims)
        self.events: list[str] = []

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        await asyncio.sleep(0)
        assert (method, target) == ("POST", placed.REPORT)
        assert isinstance(body, dict)
        self.reports.append(dict(body))
        ident, state = str(body["id"]), str(body["state"])
        if state == "running":
            self.events.append("claim")
            if self.claims:
                answer = self.claims.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                assert isinstance(answer, dict)
                return answer
            row = self.rows.setdefault(ident, "placed")
            if row == "placed":
                self.rows[ident] = row = "running"
            return {"state": row, "cancel": None, "claimed": row == "running"}
        self.rows[ident] = {"ended": "ended", "refused": "requested", "gone": "gone"}[state]
        return {"state": self.rows[ident], "cancel": None, "claimed": False}

    def listed(self, ident: str, base: dict[str, Any]) -> list[dict[str, Any]]:
        """The device's orders as the hub lists them: the placement with its row's state while it is open here."""
        state = self.rows.get(ident, "placed")
        return [{**base, "state": state}] if state in ("placed", "running") else []


async def _keys(wg_id: str, epoch: int | None) -> tuple[int, bytes] | None:
    assert wg_id == WG
    return (epoch or 1), WG_KEY


async def _no_keys(wg_id: str, epoch: int | None) -> tuple[int, bytes] | None:
    del wg_id, epoch
    return None


def order(ident: str = "p1", *, url: str = URL, command: str = PASSING, cancel: str | None = None) -> dict[str, Any]:
    ticket = placed.ticket_of(KEY, NONCE)
    body = {
        "key": KEY,
        "nonce": NONCE,
        "owner": OWNER,
        "check": {"name": "unit", "command": command, "cwd": ".", "cpus": 4, "timeout_seconds": 600},
        "head": {"repo": REPO, "number": 7, "sha": SHA, "base_ref": "develop"},
        "url": url,
    }
    return {
        "id": ident,
        "wg_id": WG,
        "epoch": 1,
        "ticket": ticket,
        "cpus": 4,
        "state": "placed",
        "cancel": cancel,
        "order_sealed": placed.seal(WG_KEY, 1, body, kind=placed.ORDER, wg_id=WG, ref=ticket),
    }


Target = Callable[[Area, placed.TargetState, Hub], Awaitable[Any]]


def _target(world: World, body: Target, keys: placed.Keys = _keys, hub: Hub | None = None) -> Any:
    async def main(workvms: WorkVms) -> Any:
        area = Area(workvms, _no_audit, world.logs.append, poll_s=0.0)
        kept = placed.TargetState(area=area, keys=keys)
        try:
            return await body(area, kept, Hub() if hub is None else hub)
        finally:
            await asyncio.gather(*kept.tasks.values(), return_exceptions=True)
            await area.close()

    return world.run(main)


async def _until_settled(hub: Hub, kept: placed.TargetState, orders: list[dict[str, Any]], ident: str = "p1") -> None:
    """Passes of the reconcile step until the check's carrier ended (a report of its end, or none to make). Checked
    before each pass after the first: a pass after the carrier ended sends its kept end again (`placed.step`: "again,
    until the hub no longer lists it"), which a test asks for with a pass of its own."""
    for count in range(2000):
        task = kept.tasks.get(ident)
        if count > 0 and (task is None or task.done()):
            await asyncio.sleep(0)
            return
        await placed.step(hub, _keys if kept.keys is None else kept.keys, orders, kept)
        await asyncio.sleep(0.005)
    raise AssertionError("the placed check did not end")


def _states(reports: list[dict[str, Any]]) -> list[str]:
    """The states of the reports, a repeated `running` counted once (a claim asked again after a lost answer)."""
    found: list[str] = []
    for report in reports:
        if not found or found[-1] != report["state"] or report["state"] != "running":
            found.append(str(report["state"]))
    return found


def _opened(report: Mapping[str, Any], ident: str = "p1") -> dict[str, Any]:
    value = placed.open_(WG_KEY, str(report["result_sealed"]), kind=placed.RESULT, wg_id=WG, ref=ident)
    assert isinstance(value, dict)
    return value


def test_a_placed_check_s_vm_downloads_the_head_itself_and_the_end_is_reported(world: World, tmp_path: Path) -> None:
    world.browser.codeload[URL] = head_archive()

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> list[dict[str, Any]]:
        await _until_settled(hub, kept, [order()])
        return hub.reports

    reports = _target(world, body)
    assert _states(reports) == ["running", "ended"]
    result = _opened(reports[-1])
    assert (result["state"], result["exit_code"]) == ("passed", 0)
    # D-2020-14: the CI VM fetched the link itself (on stdin), the host downloaded nothing and kept no file
    [(_vm, url, args)] = world.browser.fetched
    assert (url, args) == (URL, ["sh", WORKSPACE, str(ARCHIVE_MAX), str(FETCH_SECONDS)])
    assert world.browser.uploads == [(WORKSPACE, FILES)]
    assert not list(tmp_path.rglob("*.tar.gz"))
    assert not any(URL in line for line in world.logs)
    assert "curl" in FETCH_SCRIPT
    assert "--max-redirs 0" in FETCH_SCRIPT
    assert "--proto =https" in FETCH_SCRIPT


def test_a_download_that_fails_in_the_vm_ends_the_check_transfer_failed(world: World) -> None:
    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> list[dict[str, Any]]:
        await _until_settled(hub, kept, [order()])
        return hub.reports

    reports = _target(world, body)  # GitHub's archive host does not answer the link
    assert _states(reports) == ["running", "ended"]
    assert (_opened(reports[-1])["state"], _opened(reports[-1])["reason"]) == ("error", "transfer_failed")
    assert len(world.browser.fetched) == 1
    assert world.started == []


def test_an_order_whose_key_is_missing_is_refused_before_its_claim_and_starts_no_vm(world: World) -> None:
    """Review 2 pass 2, defect 1: without the workgroup key of the order's epoch nothing can be opened or sealed. The
    target reports `refused` without a claim (nothing ran: the hub places the check on the next device or sends it
    back), keeps that end and sends it again while the order is listed - never a silence that leaves the row
    `placed`."""

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        await _until_settled(hub, kept, [order()])
        await placed.step(hub, _no_keys, [order()], kept)  # still listed: the kept end again
        return hub.reports, dict(kept.outcomes)

    reports, outcomes = _target(world, body, keys=_no_keys)
    assert len(reports) >= 2  # the end, then again on each pass while listed; never a claim
    assert all(report == {"id": "p1", "state": "refused"} for report in reports)
    assert outcomes == {"p1": {"id": "p1", "state": "refused"}}
    assert world.browser.fetched == []
    assert world.started == []
    assert any(line == "runner.ci placed_key_missing placement=p1 epoch=1" for line in world.logs)


def test_a_claimed_check_whose_result_cannot_be_sealed_is_reported_gone(world: World) -> None:
    """Review 2 pass 2, defect 1: the key opened the order, the check was claimed and ran, and the key of its epoch is
    gone before its end is sealed. The target reports `gone` without a result, which the hub ends `gone` `unsealed`
    (`agent_hub.ciplace.store.report`) - the check may have run, so it is never refused or placed anew."""
    world.browser.codeload[URL] = head_archive()
    calls: list[int | None] = []

    async def first_only(wg_id: str, epoch: int | None) -> tuple[int, bytes] | None:
        calls.append(epoch)
        return await _keys(wg_id, epoch) if len(calls) == 1 else None

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        await _until_settled(hub, kept, [order()])
        return hub.reports, dict(kept.outcomes)

    reports, outcomes = _target(world, body, keys=first_only)
    assert reports[0] == {"id": "p1", "state": "running"}
    assert len(reports) >= 2
    assert all(report == {"id": "p1", "state": "gone"} for report in reports[1:])
    assert outcomes == {"p1": {"id": "p1", "state": "gone"}}
    assert calls == [1, 1]  # once to open the order, once to seal its end
    assert len(world.browser.fetched) == 1  # it ran
    assert any(line == "runner.ci placed_unsealed placement=p1 epoch=1" for line in world.logs)


def test_a_listed_running_check_a_restarted_runner_cannot_seal_is_reported_gone(world: World) -> None:
    """The restart path of D-14 without the key: `gone` instead of the sealed `runner_restarted`, no VM."""

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> list[dict[str, Any]]:
        running = {**order("p0"), "state": "running"}
        await placed.step(hub, _no_keys, [running], kept)
        return list(hub.reports)

    assert _target(world, body, keys=_no_keys) == [{"id": "p0", "state": "gone"}]
    assert world.started == []


def test_an_order_with_a_link_off_github_s_archive_host_ends_error_without_a_vm(world: World) -> None:
    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> list[dict[str, Any]]:
        await _until_settled(hub, kept, [order(url="https://example.com/archive.tar.gz")])
        return hub.reports

    reports = _target(world, body)
    assert [report["state"] for report in reports] == ["ended"]
    assert _opened(reports[0]) == placed.ERROR_RESULT
    assert world.browser.fetched == []
    assert world.started == []


def test_a_vm_refused_before_it_existed_is_reported_refused(world: World) -> None:
    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        async def obtain(*_args: Any, **_kwargs: Any) -> Any:
            raise OperationFailed("workvm_unavailable", message="No capacity.", cause=PLACED_REFUSED)

        area.workvms.obtain = obtain  # type: ignore[method-assign]
        await _until_settled(hub, kept, [order()])
        return hub.reports, dict(kept.outcomes)

    reports, outcomes = _target(world, body)
    # claimed first (no VM without the claim), then refused: the hub places it on the next device
    assert reports == [{"id": "p1", "state": "running"}, {"id": "p1", "state": "refused"}]
    assert outcomes == {"p1": {"id": "p1", "state": "refused"}}


def _counted(area: Area, hub: Hub, *, hold: asyncio.Event | None = None) -> list[int]:
    """Count the VMs the area asks for (`obtain`), each recorded in the hub's events after the claims; with `hold` the
    VM is not given before the event is set (the gap between the claim and the VM)."""
    calls: list[int] = []
    real = area.workvms.obtain

    async def obtain(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        hub.events.append("vm")
        if hold is not None:
            await hold.wait()
        return await real(*args, **kwargs)

    area.workvms.obtain = obtain  # type: ignore[method-assign]
    return calls


def test_the_target_claims_the_check_before_it_obtains_the_vm(world: World) -> None:
    """Review 1 pass 3, defect 1 (D-14): the claim (`running`) is acknowledged by the hub before the VM is asked for,
    and nothing is reported `running` again afterwards."""
    world.browser.codeload[URL] = head_archive()

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> tuple[list[str], list[dict[str, Any]]]:
        _counted(area, hub)
        await _until_settled(hub, kept, [order()])
        return hub.events, hub.reports

    events, reports = _target(world, body)
    assert events == ["claim", "vm"]
    assert [report["state"] for report in reports] == ["running", "ended"]
    assert _opened(reports[-1])["state"] == "passed"


def test_a_refused_claim_starts_nothing(world: World) -> None:
    """Review 1 pass 3, defect 1: the row is no longer placed on this device (placed anew after it was offline, or
    `lost` and run on its controller's device), or the hub does not know it here: the claim is refused, no VM is
    asked for, no command starts and no end is reported."""
    from agent_runner.sync.http import HubRefusal  # noqa: PLC0415 - as the module under test imports it

    moved = {"state": "placed", "cancel": None, "claimed": False}
    for refusal in (moved, HubRefusal(404, "not_found")):

        async def body(area: Area, kept: placed.TargetState, hub: Hub) -> tuple[list[int], list[dict[str, Any]]]:
            calls = _counted(area, hub)
            await placed.step(hub, _keys, [order()], kept)
            await asyncio.gather(*kept.tasks.values(), return_exceptions=True)
            return calls, hub.reports

        calls, reports = _target(world, body, hub=Hub(refusal))
        assert calls == []
        assert reports == [{"id": "p1", "state": "running"}]
        assert world.started == []
        assert world.browser.fetched == []
        assert any(line.startswith("runner.ci placed_claim_refused placement=p1") for line in world.logs)


def test_a_lost_claim_answer_is_asked_again_before_any_vm(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """The first answer to the claim is lost (the hub may have taken it): the target asks again and obtains the VM only
    after the acknowledgement; the hub acknowledges its own row again."""
    from agent_runner.sync.http import HubTransportError  # noqa: PLC0415 - as the module under test imports it

    monkeypatch.setattr(placed, "CLAIM_RETRY_S", 0.0)
    world.browser.codeload[URL] = head_archive()

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> list[str]:
        _counted(area, hub)
        await _until_settled(hub, kept, [order()])
        return hub.events

    assert _target(world, body, hub=Hub(HubTransportError("hub_unreachable"))) == ["claim", "claim", "vm"]


def test_a_restart_after_the_claim_before_the_vm_never_starts_a_second_vm(world: World) -> None:
    """Review 1 pass 3, defect 1: the runner claimed the check and was asking for its VM when it restarted (its carrier
    gone with the process, the VM never given). The restarted runner (a fresh `TargetState`) reads the order `running`
    at the hub and ends it `runner_restarted` without asking for a VM: no second VM, no command."""

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> tuple[list[int], list[dict[str, Any]]]:
        hold = asyncio.Event()
        calls = _counted(area, hub, hold=hold)
        await placed.step(hub, _keys, hub.listed("p1", order()), kept)
        while not calls:  # claimed, the VM asked for and not given yet: the gap
            await asyncio.sleep(0.005)
        assert hub.rows == {"p1": "running"}
        for task in kept.tasks.values():  # the process ends: its carrier and the VM request with it
            task.cancel()
        await asyncio.gather(*kept.tasks.values(), return_exceptions=True)
        restarted = placed.TargetState(area=area, keys=_keys)
        listed = hub.listed("p1", order())  # what the restarted runner reads first: the order `running`
        assert [item["state"] for item in listed] == ["running"]
        for _ in range(2):
            await placed.step(hub, _keys, listed, restarted)
        assert restarted.tasks == {}
        return calls, hub.reports

    calls, reports = _target(world, body)
    assert calls == [1]  # the first runner's request only, never answered with a VM
    assert [report["state"] for report in reports] == ["running", "ended", "ended"]
    assert _opened(reports[-1]) == {**placed.ERROR_RESULT, "reason": placed.RUNNER_RESTARTED}
    assert world.started == []
    assert world.browser.fetched == []


def test_a_restarted_runner_claims_a_listed_placed_order_it_does_not_know(world: World) -> None:
    """A `placed` order was never claimed, so it never ran: a restarted runner claims it and runs it once."""
    world.browser.codeload[URL] = head_archive()

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> list[str]:
        _counted(area, hub)
        await _until_settled(hub, kept, hub.listed("p1", order()))
        return hub.events

    assert _target(world, body) == ["claim", "vm"]
    assert len(world.browser.fetched) == 1


def test_step_passes_the_controller_s_cancel_on_and_sends_a_kept_end_again(world: World) -> None:
    world.browser.codeload[URL] = head_archive()

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> list[dict[str, Any]]:
        await placed.step(hub, _keys, [order(command=WAITING)], kept)
        while not kept.checks or kept.checks["p1"].job_id is None:
            await asyncio.sleep(0.005)
        await _until_settled(hub, kept, [order(command=WAITING, cancel="superseded")])
        ended = list(hub.reports)
        await placed.step(hub, _keys, [order(command=WAITING, cancel="superseded")], kept)  # listed still: again
        return [*ended, *hub.reports[len(ended) :]]

    reports = _target(world, body)
    assert _states(reports) == ["running", "ended", "ended"]
    assert reports[-1] == reports[-2]  # the kept end, sent again
    assert (_opened(reports[1])["state"], _opened(reports[1])["reason"]) == ("cancelled", "superseded")


def test_step_cancels_a_check_the_hub_no_longer_lists_before_it_forgets_it(world: World) -> None:
    """Defect 6 of Review 1: the hub stops listing a running check (its source cancelled or it ended elsewhere); the
    target cancels the area's check first, so its VM is deleted, reports nothing more and then drops its data."""
    world.browser.codeload[URL] = head_archive()

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> tuple[Any, ...]:
        await placed.step(hub, _keys, [order(command=WAITING)], kept)
        while not kept.checks or kept.checks["p1"].job_id is None:
            await asyncio.sleep(0.005)
        found = kept.checks["p1"]
        await placed.step(hub, _keys, [], kept)  # no longer listed
        assert found.cancel == placed.STOPPED
        assert kept.dropped == {"p1"}
        task = kept.tasks["p1"]
        await asyncio.gather(task, return_exceptions=True)
        await placed.step(hub, _keys, [], kept)  # the next pass forgets it
        assert found.workvm_id is not None
        deleted = await records.delete_reason(area.db, found.workvm_id)
        return found.state, deleted, kept.tasks, kept.checks, kept.outcomes, kept.dropped, list(hub.reports)

    state, deleted, tasks, checks, outcomes, dropped, reports = _target(world, body)
    assert state == "cancelled"
    assert deleted == "ci_ended"
    assert (tasks, checks, outcomes, dropped) == ({}, {}, {}, set())
    assert {report["state"] for report in reports} <= {"running"}  # no end of a check the hub forgot
    assert any(line.startswith("runner.ci placed_dropped") for line in world.logs)


def test_a_restarted_runner_ends_a_listed_running_check_without_starting_a_vm(world: World) -> None:
    """Defect 2 of Review 1 pass 2 (D-14, spec 16 section 18.1a): the hub lists a check `running` on this device, but
    this runner restarted (a fresh `TargetState`, its VM gone with it). The check is reported ended with the sealed
    result `error` `runner_restarted`, again every pass until the hub no longer lists it, and no VM starts: a check that
    ran never runs again by itself."""

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> tuple[list[dict[str, Any]], list[str]]:
        running = {**order("p0"), "state": "running"}
        await placed.step(hub, _keys, [running], kept)
        await placed.step(hub, _keys, [running], kept)  # listed still: the kept end again
        assert kept.tasks == {}
        assert kept.checks == {}
        return list(hub.reports), list(kept.outcomes)

    reports, outcomes = _target(world, body)
    assert [report["state"] for report in reports] == ["ended", "ended"]
    assert reports[0] == reports[1]
    assert _opened(reports[0], "p0") == {**placed.ERROR_RESULT, "reason": "runner_restarted"}
    assert outcomes == ["p0"]
    assert world.started == []
    assert world.browser.fetched == []
    assert any(line.startswith("runner.ci placed_restarted placement=p0") for line in world.logs)


def test_step_forgets_a_kept_end_the_hub_no_longer_lists(world: World) -> None:
    world.browser.codeload[URL] = head_archive()

    async def body(area: Area, kept: placed.TargetState, hub: Hub) -> tuple[Any, ...]:
        await _until_settled(hub, kept, [order()])
        assert "p1" in kept.outcomes
        sent = len(hub.reports)
        await placed.step(hub, _keys, [], kept)
        return kept.outcomes, kept.tasks, len(hub.reports) - sent

    outcomes, tasks, more = _target(world, body)
    assert (outcomes, tasks, more) == ({}, {}, 0)
