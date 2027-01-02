"""Daemon task `ci` (`agent_runner.ci.tasks`): switched on by `<HOME>/ci/area.json`, serves the CI area's socket."""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.ci import tasks
from agent_runner.ci.area import Area, Owner
from agent_runner.ci.link import LinkRefused, RunnerLink


@pytest.fixture
def home() -> Iterator[Path]:
    path = Path(tempfile.mkdtemp(prefix="cih-", dir="/tmp"))
    (path / "ci").mkdir()
    yield path
    shutil.rmtree(path, ignore_errors=True)


def _write(home: Path, data: Any) -> None:
    (home / "ci" / "area.json").write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")


def test_settings(home: Path) -> None:
    assert tasks.settings(home) is None
    bad: Any
    for bad in (
        "{",
        [],
        {"socket": "relative", "gid": 1},
        {"socket": "/x\u0000", "gid": 1},
        {"socket": "/x", "gid": True},
        {"socket": "/x", "gid": -1},
        {"socket": 5, "gid": 1},
        {"socket": "/x", "gid": 1, "spool": "relative"},
        {"socket": "/x", "gid": 1, "spool": 5},
        {"socket": "/x", "gid": 1, "spool": "/x\u0000"},
        {"socket": "/x", "gid": 1, "images": "relative"},
        {"socket": "/x", "gid": 1, "images": 5},
        {"socket": "/x", "gid": 1, "merge_gate": "example-org/example-repo"},
        {"socket": "/x", "gid": 1, "merge_gate": ["no-slash"]},
    ):
        _write(home, bad)
        assert tasks.settings(home) is None
        assert not tasks.gated(home, "example-org/example-repo")
    _write(home, {"socket": "/run/ci.sock", "gid": 20})
    assert tasks.settings(home) == tasks.AreaSettings(Path("/run/ci.sock"), 20)
    assert not tasks.gated(home, "example-org/example-repo")  # the gate is off by default
    gate = ["Example-Org/Example-Repo"]
    _write(home, {"socket": "/run/ci.sock", "gid": 20, "spool": "/var/spool", "merge_gate": gate})
    assert tasks.settings(home) == tasks.AreaSettings(
        Path("/run/ci.sock"), 20, Path("/var/spool"), ("example-org/example-repo",)
    )
    assert tasks.gated(home, "example-org/EXAMPLE-repo")
    assert not tasks.gated(home, "example-org/other")
    _write(home, {"socket": "/run/ci.sock", "gid": 20, "spool": "/var/spool", "images": "/var/images"})
    assert tasks.settings(home) == tasks.AreaSettings(
        Path("/run/ci.sock"), 20, Path("/var/spool"), (), Path("/var/images")
    )


def test_the_login_the_gate_counts_is_the_one_the_controller_named() -> None:
    """No device setting names the app: the gate counts `<slug>[bot]` of the running area (`Area.app_login`), none
    while no area runs or the controller has named none."""
    assert tasks.checks_login(SimpleNamespace()) is None
    assert tasks.checks_login(SimpleNamespace(ci_area=None)) is None
    assert tasks.checks_login(SimpleNamespace(ci_area=SimpleNamespace(app_login=None))) is None
    assert tasks.checks_login(SimpleNamespace(ci_area=SimpleNamespace(app_login="ex-ci[bot]"))) == "ex-ci[bot]"


def _context(home: Path) -> Any:
    """The daemon's context on a device that is not enrolled."""
    return SimpleNamespace(
        config=SimpleNamespace(home=home), log=io.StringIO(), stopping=asyncio.Event(), identity=None
    )


def test_the_hub_links_need_an_enrolled_device(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_runner.contexts import env as contexts_env  # noqa: PLC0415

    context = _context(home)
    session_env = SimpleNamespace(db="db", storage_key=b"k" * 32, book="book")
    monkeypatch.setattr(contexts_env, "contexts_for", lambda _context: None)
    assert tasks.pulls_for(context, session_env) is None
    monkeypatch.setattr(contexts_env, "contexts_for", lambda _context: SimpleNamespace(hub="hub"))
    pulls: Any = tasks.pulls_for(context, session_env)
    assert pulls is not None
    assert (pulls.hub, pulls.db, pulls.storage_key, pulls.book) == ("hub", "db", b"k" * 32, "book")
    pulls.log("runner.ci pull_found source=hub")
    assert context.log.getvalue() == "runner.ci pull_found source=hub\n"


def test_a_release_is_registered_with_the_context_area_of_an_enrolled_device(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_runner.contexts import env as contexts_env  # noqa: PLC0415
    from agent_runner.contexts import involvement  # noqa: PLC0415

    monkeypatch.setattr(contexts_env, "contexts_for", lambda _context: None)
    assert tasks.releases_for(_context(home)) is None
    asked: list[Any] = []

    async def release(*given: Any) -> str | None:
        asked.append(given)
        return "key_missing"

    monkeypatch.setattr(contexts_env, "contexts_for", lambda _context: "contexts")
    monkeypatch.setattr(involvement, "release", release)
    register: Any = tasks.releases_for(_context(home))
    assert asyncio.run(register(Owner(**OWNER), ("a/b", 7), "a" * 40)) == "key_missing"
    assert asked == [("contexts", OWNER, ("a/b", 7), "a" * 40)]


def test_the_task_ends_without_settings_or_work_vms(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    context = _context(home)
    asyncio.run(tasks.run_ci(context))
    _write(home, {"socket": str(home / "ci.sock"), "gid": os.getgid()})
    monkeypatch.setattr(tasks, "workvms_for", lambda _context: None)
    asyncio.run(tasks.run_ci(context))
    assert "runner.ci off reason=no_workvms" in context.log.getvalue()
    monkeypatch.setattr(tasks, "workvms_for", lambda _context: object())
    from agent_runner.sessions import service  # noqa: PLC0415

    monkeypatch.setattr(service, "service_for", lambda _context: None)
    asyncio.run(tasks.run_ci(context))


OWNER = {
    "org_id": "0193000c-0000-7000-8000-0000000000c1",
    "wg_id": "0193000c-0000-7000-8000-0000000000c2",
    "task_id": "0193000c-0000-7000-8000-0000000000d3",
    "session_id": "0193000c-0000-7000-8000-0000000000d4",
}
RUN = "0193000c-0000-7000-8000-0000000000aa"


def test_checks_taken_up_are_left_again_when_the_socket_cannot_be_opened(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The task starts again after a failure: nothing may follow the checks twice."""
    _write(home, {"socket": str(home / "ci.sock"), "gid": os.getgid()})
    workvms = SimpleNamespace(deps=SimpleNamespace(db=None, shell_for=None))
    monkeypatch.setattr(tasks, "workvms_for", lambda _context: workvms)
    monkeypatch.setattr(tasks, "browsers_of", lambda _context, _workvms: None)
    for name in ("pulls_for", "placer_for"):
        monkeypatch.setattr(tasks, name, lambda _context, _env: None)
    monkeypatch.setattr(tasks, "starts_for", lambda _context: None)
    monkeypatch.setattr(tasks, "reports_for", lambda _context: None)
    monkeypatch.setattr(tasks, "releases_for", lambda _context: None)
    monkeypatch.setattr(tasks, "kept_files", lambda _context, _workvms: None)
    from agent_runner.sessions import service  # noqa: PLC0415

    monkeypatch.setattr(service, "service_for", lambda _context: SimpleNamespace(env=SimpleNamespace()))
    steps: list[str] = []

    async def take_up(_area: Area) -> list[Any]:
        steps.append("take_up")
        return []

    async def close(_area: Area) -> None:
        steps.append("close")

    async def no_socket(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("the socket cannot be opened")

    monkeypatch.setattr(Area, "take_up", take_up)
    monkeypatch.setattr(Area, "close", close)
    monkeypatch.setattr(tasks, "serve", no_socket)
    with pytest.raises(OSError, match="the socket cannot be opened"):
        asyncio.run(tasks.run_ci(_context(home)))
    assert steps == ["take_up", "close"]


def test_the_task_serves_the_area_until_the_daemon_stops(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    socket = home / "ci.sock"
    _write(home, {"socket": str(socket), "gid": os.getgid()})
    context = _context(home)
    enqueued: list[tuple[str, dict[str, Any]]] = []

    class Outbox:
        async def enqueue(self, _conn: Any, kind: str, body: dict[str, Any]) -> None:
            enqueued.append((kind, body))

    class Env:
        outbox = Outbox()

        @asynccontextmanager
        async def transaction(self) -> Any:
            yield None

        def wall(self) -> float:
            return 1_000_000.0

        def at(self) -> str:
            return "2026-12-06T12:00:01.000Z"

    monkeypatch.setattr(
        tasks, "workvms_for", lambda _context: SimpleNamespace(deps=SimpleNamespace(db=None, shell_for=None))
    )
    monkeypatch.setattr(tasks, "browsers_of", lambda _context, _workvms: None)
    for name in ("pulls_for", "placer_for"):
        monkeypatch.setattr(tasks, name, lambda _context, _env: None)
    for name in ("starts_for", "reports_for", "releases_for"):
        monkeypatch.setattr(tasks, name, lambda _context: None)
    folder, steps = object(), list[str]()
    monkeypatch.setattr(tasks, "kept_files", lambda _context, _workvms: folder)

    async def take_up(area: Area) -> list[Any]:
        assert area.keep is folder
        steps.append("take_up")
        assert not socket.exists()  # a check asked for before it is taken up would count as lost
        return []

    async def close(_area: Area) -> None:
        steps.append("close")

    monkeypatch.setattr(Area, "take_up", take_up)
    monkeypatch.setattr(Area, "close", close)
    from agent_runner.sessions import service  # noqa: PLC0415

    monkeypatch.setattr(service, "service_for", lambda _context: SimpleNamespace(env=Env()))
    detail = {
        "stage": "refused",
        "event": "pull_request",
        "basis": None,
        "reason": "pull_request_not_from_agent",
        "result": None,
        "cpus": None,
        "duration_ms": None,
        "workvm_id": None,
    }

    async def main() -> None:
        running = asyncio.ensure_future(tasks.run_ci(context))
        # not the file: the socket is served in a thread of its own, and its file is there before it takes a connection
        while "runner.ci listening" not in context.log.getvalue():
            assert not running.done(), "the task ended before it served its socket"
            await asyncio.sleep(0.01)
        link = RunnerLink(socket)
        await link.call(
            "audit",
            task_id="0193000c-0000-7000-8000-0000000000c3",
            target_id="ci:" + "0" * 24,
            result="denied",
            detail=detail,
        )
        await link.call(  # a report of the page of a head (ADR-691) becomes an event of the owner's session
            "report",
            owner=OWNER,
            run=RUN,
            head={"repo": "example-org/example-repo", "number": 7, "sha": "a" * 40},
            check="unit",
            state="held",
            reason=None,
            check_id=None,
            queued_at="2026-12-06T12:00:00.000Z",
        )
        with pytest.raises(LinkRefused, match="internal"):  # the stand-in work VMs cannot answer
            await link.call("capacity", cpus=4)
        await link.call("app", slug="ex-ci")
        assert tasks.checks_login(context) == "ex-ci[bot]"  # the merge gate reads the running area
        context.stopping.set()
        await running
        assert tasks.checks_login(context) is None

    asyncio.run(main())
    assert steps == ["take_up", "close"]
    assert [kind for kind, _body in enqueued] == ["audit", "event"]
    header = enqueued[1][1]["header"]
    assert (header["kind"], header["ref"], header["task"], header["session"]) == (
        "ci.check",
        RUN,
        OWNER["task_id"],
        OWNER["session_id"],
    )
    assert (header["scope"], header["scope_id"], header["wg"], header["ts"]) == (
        "wg",
        OWNER["wg_id"],
        OWNER["wg_id"],
        "2026-12-06T12:00:01.000Z",
    )
    assert enqueued[1][1]["body"]["state"] == "held"
    log = context.log.getvalue()
    assert "runner.ci listening" in log
    assert "runner.ci request_failed op=capacity error=AttributeError" in log
    assert tasks.TASKS[0].name == "ci"
