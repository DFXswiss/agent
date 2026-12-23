"""The acceptance of ML-20 (ADR-1774 section 6): the same CI check once on one device and once on two - the controller's
device without room hands it to the hub, which places it on a device with room, and that device runs it - gives the
same result, the same head in the VM and the same command, each command exactly once.

Real path, real PostgreSQL: the hub of the hub suites (its routes as the devices call them and its job `ciplace.place`
as the hub runs it, `agent_hub.ciplace`), the
runners' CI areas with their own database (`agent_runner.ci.area`, `agent_runner.ci.placed`) and the fake Lima and job
helper of the runner suites (`tests/platform/runner/workvm/kit.py`). The two runners share the fake Lima: what each
device ran is told apart by the calls it made. The head's download from GitHub is the one double of the target: the
target's CI VM downloads it itself (`area.FETCH_SCRIPT`, D-2020-14), and the fake Lima answers it with the archive
GitHub's codeload host would send (`FakeBrowser.codeload`); the target's runner downloads nothing.
"""

from __future__ import annotations

import asyncio
import io
import tarfile
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

from agent_hub.ciplace import jobs
from agent_runner.ci import placed
from agent_runner.ci.area import FETCH_SECONDS, Area
from agent_runner.ci.github import ARCHIVE_MAX
from agent_runner.store.migrate import migrate
from agent_runner.sync.http import HubRefusal
from agent_runner.workvm.manager import WORKSPACE, WorkVms
from tests.platform.hub.capacity.test_moves import ROOM, Moves
from tests.platform.hub.ciplace.test_routes import FULL, announce, scene
from tests.platform.hub.device.support import Fleet
from tests.platform.runner.conftest import _archive_workers, _task_keys, runner_dsn, runner_pg_admin
from tests.platform.runner.workvm.kit import World as RunnerWorld

__all__ = ["_archive_workers", "_task_keys", "runner_dsn", "runner_pg_admin", "scene"]

WG_KEY = bytes(range(32, 64))
COMMAND = "pytest -q"
TAIL = b"collected 3 items\n...\n============ 3 passed in 0.12s ============\n"
ARCHIVE = "0123456789abcdef01234567.tar.gz"
URL = "https://codeload.github.com/example-org/example-repo/legacy.tar.gz/" + "a" * 40 + "?token=short-lived"
FILES = {"example-repo-aaaaaaa/README.md": b"hello", "example-repo-aaaaaaa/app.py": b"x = 1\n"}


def head_archive() -> bytes:
    """A GitHub tarball: one top directory with the files."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in FILES.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class HubOver:
    """The runner's hub client over the hub suite's client of one device: each request signed as that device."""

    def __init__(self, client: Any) -> None:
        self.client = client

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        assert method == "POST"
        response = await asyncio.to_thread(self.client.post, target, json=body)
        if response.status_code != 200:
            raise HubRefusal(response.status_code, str(response.json().get("error")))
        return dict(response.json())


class Full:
    """The controller's device without room: its admission refuses every CI VM (`WorkVms.start_refusal`)."""

    def __init__(self, inner: WorkVms) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def start_refusal(self, cpus: int, *, kind: str) -> str | None:
        del cpus, kind
        return "slot"


async def _keys(wg_id: str, epoch: int | None) -> tuple[int, bytes] | None:
    del wg_id, epoch
    return 1, WG_KEY


def _linked(moves: Moves) -> dict[str, str]:
    """A working main session whose pull request a session registered; its owner as the controller names it."""
    task, session = moves.task(state="working")
    moves.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at) VALUES (%s, 1, %s, %s, %s, %s)",
        moves.desk.wg,
        "tag-" + session,
        task,
        session,
        moves.now(),
    )
    announce(moves)
    return {"org_id": moves.desk.org, "wg_id": moves.desk.wg, "task_id": task, "session_id": session}


def _request(owner: Mapping[str, str], fetch: bool) -> dict[str, Any]:
    body: dict[str, Any] = {
        "owner": dict(owner),
        "key": "example-org/example-repo#7@" + "a" * 40 + "/unit",
        "archive": ARCHIVE,
        "check": {"name": "unit", "command": COMMAND, "cwd": ".", "cpus": 2, "timeout_seconds": 600},
        "head": {"repo": "example-org/example-repo", "number": 7, "sha": "a" * 40, "base_ref": "develop"},
    }
    if fetch:
        body["fetch"] = {"url": URL}
    return body


def _runner(runner_dsn: str, tmp_path: Path, name: str) -> tuple[RunnerWorld, Path]:
    assert migrate(runner_dsn).status in {"applied", "unchanged"}
    world = RunnerWorld(dsn=runner_dsn, tmp=tmp_path / name)
    world.scripts[COMMAND] = (TAIL, "exited", 0)
    spool = tmp_path / name / "spool"
    spool.mkdir(parents=True)
    (spool / ARCHIVE).write_bytes(head_archive())
    return world, spool


async def _ended(area: Area, check_id: str) -> dict[str, Any]:
    found = area.checks[check_id]
    assert found.task is not None
    await asyncio.gather(found.task, return_exceptions=True)
    await asyncio.sleep(0)
    return dict(await area.handle("result", {"check_id": check_id}))


SAME = ("state", "exit_code", "summary", "log", "reason")
"""The parts of a result that must be the same on one device and on two (the VM and job IDs are each run's own)."""


def test_the_same_check_on_one_device_and_on_two_gives_the_same_result(  # noqa: PLR0915 - one scenario, two runs
    scene: Moves, fleet: Fleet, runner_dsn: str, tmp_path: Path
) -> None:
    owner = _linked(scene)

    # one device: the controller's device has room and runs the check itself, as before ML-20
    alone, spool = _runner(runner_dsn, tmp_path, "one")

    async def one(workvms: WorkVms) -> dict[str, Any]:
        area = Area(workvms, _no_audit, alone.logs.append, spool=spool, poll_s=0.0)
        try:
            check_id = (await area.handle("check", _request(owner, fetch=False)))["check_id"]
            return await _ended(area, check_id)
        finally:
            await area.close()

    expected = alone.run(one)
    ran_alone = [_ran(item) for item in alone.started]
    unpacked_alone = list(alone.browser.uploads)

    # two devices: `S` has no room, `R` has; the hub places the check on `R`, whose runner runs it
    scene.desk.online(scene.short, FULL)
    scene.desk.online(scene.room, ROOM)
    both, spool_s = _runner(runner_dsn, tmp_path, "two")
    both.browser.codeload[URL] = head_archive()  # GitHub's archive host, as the target's CI VM reaches it
    source_hub, target_hub = HubOver(fleet.client(scene.short)), HubOver(fleet.client(scene.room))

    async def two(workvms: WorkVms) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        source = Area(
            cast(WorkVms, Full(workvms)),  # the controller's device without room
            _no_audit,
            both.logs.append,
            spool=spool_s,
            poll_s=0.0,
            env=SimpleNamespace(desired={"ci_placements": [], "ci_place": True}),
            placer=placed.Placer(source_hub, _keys, both.logs.append),
        )
        kept = placed.TargetState(area=Area(workvms, _no_audit, both.logs.append, poll_s=0.0), keys=_keys)
        try:
            room = await source.handle("capacity", {"cpus": 2, "owner": dict(owner)})
            assert room == {"fits": True, "reason": None, "elsewhere": True}
            check_id = (await source.handle("check", _request(owner, fetch=True)))["check_id"]
            seen: list[dict[str, Any]] = []
            for _ in range(400):
                await asyncio.to_thread(jobs.run, scene.context)  # the hub's job places the stored request
                state = await asyncio.to_thread(scene.state, scene.room)
                orders = list(state.get("ci_placements") or [])
                seen.extend(orders)
                await placed.step(target_hub, _keys, orders, kept)
                answer = dict(await source.handle("result", {"check_id": check_id}))
                if answer["state"] in {"passed", "failed", "timed_out", "cancelled", "error"}:
                    await asyncio.gather(*kept.tasks.values(), return_exceptions=True)
                    return answer, seen
                await asyncio.sleep(0.01)
            raise AssertionError("the placed check did not end")
        finally:
            await source.close()
            await kept.area.close()

    answer, seen = both.run(two)
    assert seen, "the hub listed the check to the device with room"
    assert {order["state"] for order in seen} <= {"placed", "running"}
    assert all(order["order_sealed"] != URL and URL not in order["order_sealed"] for order in seen)
    assert {key: answer[key] for key in SAME} == {key: expected[key] for key in SAME}
    assert answer["state"] == "passed"
    # the same command with the same head as its environment, once; the same files in the VM
    assert [_ran(item) for item in both.started] == ran_alone
    assert len(both.started) == 1
    assert list(both.browser.uploads) == unpacked_alone
    # the target's CI VM downloaded the head itself, once, the link on stdin; no file of it on the target's host
    assert [(url, args[1:]) for _vm, url, args in both.browser.fetched] == [
        (URL, [WORKSPACE, str(ARCHIVE_MAX), str(FETCH_SECONDS)])
    ]
    assert all(path.parent == spool_s for path in (tmp_path / "two").rglob("*.tar.gz*"))
    # the hub ended the placement with the sealed result, and no copy of code or link stayed in its row
    [(state, sealed)] = scene.desk.rows("SELECT state, result_sealed FROM hub.ci_placement")
    assert state == "ended"
    assert URL not in sealed
    assert not any("example-org" in line or COMMAND in line for line in both.logs)


def _ran(item: Mapping[str, Any]) -> dict[str, Any]:
    """What a started job ran: its command, directory, time limit and environment (its job ID is its own)."""
    return {key: item.get(key) for key in ("command", "cwd", "timeout", "env")}


async def _no_audit(item: Mapping[str, Any]) -> None:
    del item
