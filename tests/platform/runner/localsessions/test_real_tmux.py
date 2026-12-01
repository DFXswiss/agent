"""U-RUN-local against a real tmux (ADR-308): the command line of `agent-platform local start`, the adoption by the
runner, a text message and the guest's session option, run on a private tmux server of the test.

The fake of `test_local.py` cannot prove how tmux reads a target: `show-options -t =<name>` answered an empty value
with status 0 (tmux 3.4) or "no such session" (3.7b), so no session was ever adopted on a Mac. These tests run every
tmux they find: the one on `PATH` and the binaries named in `DFX_TEST_TMUX` (colon-separated, e.g. a build of another
version); without any tmux they are skipped.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from agent_guest import tmux
from agent_platform import local, ownmac
from agent_runner.install.layout import Layout
from agent_runner.install.state import write_state
from agent_runner.install.system import System, fetch_url, run_argv
from agent_runner.localsessions import adopt, desired, host

SESSION = "0190f000-0000-7000-8000-0000000000a1"
DEVICE = "0190f000-0000-7000-8000-0000000000d1"
ORG = "0190f000-0000-7000-8000-0000000000c1"
WG = "0190f000-0000-7000-8000-0000000000b1"
USER = "0190f000-0000-7000-8000-0000000000e1"
OTHER = "0190f000-0000-7000-8000-0000000000e2"


def _binaries() -> list[str]:
    found = [path for path in os.environ.get("DFX_TEST_TMUX", "").split(":") if path and os.access(path, os.X_OK)]
    on_path = shutil.which("tmux")
    if on_path is not None and on_path not in found:
        found.append(on_path)
    return found


BINARIES = _binaries()
pytestmark = pytest.mark.skipif(not BINARIES, reason="no tmux on this machine")


@pytest.fixture(params=BINARIES)
def binary(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def root() -> Iterator[Path]:
    """A short directory below /tmp: a tmux socket path has at most about 100 characters."""
    folder = Path(tempfile.mkdtemp(prefix="dfx-t-", dir="/tmp"))
    try:
        yield folder
    finally:
        for socket in [*folder.glob("dfx-agent-*/tmux"), *folder.glob("*.sock")]:
            for program in BINARIES:
                subprocess.run([program, "-S", str(socket), "kill-server"], capture_output=True, check=False)
        shutil.rmtree(folder, ignore_errors=True)


@dataclass
class Account:
    """The person who runs `local start`; the hub answers the new session."""

    user_id: str = USER
    posted: list[Any] = field(default_factory=list)

    def me(self) -> dict[str, Any]:
        return {"orgs": [{"org_id": ORG, "role": "admin"}]}

    def org_log(self, _org: str) -> Any:
        state = type("State", (), {"workgroups": {WG: {}}, "default_wg": WG, "assigned": lambda _s, _d, _w: True})
        return type("Log", (), {"state": state()})()

    def call(self, method: str, path: str, body: Any) -> dict[str, Any]:
        self.posted.append((method, path, body))
        return {"session": {"session_id": SESSION}}


def _claude(root: Path) -> Path:
    """A stand-in for Claude Code: it writes what is typed into it to `typed` (line by line)."""
    script = root / "claude"
    script.write_text(f'#!/bin/sh\nexec cat > "{root}/typed"\n', encoding="utf-8")
    script.chmod(stat.S_IRWXU)
    return script


def _mac(root: Path, binary: str, monkeypatch: pytest.MonkeyPatch) -> local.Local:
    layout = Layout(root / "install")
    layout.payload.mkdir(parents=True, exist_ok=True)
    write_state(layout.state_file, {"enrolled": True, "device_id": DEVICE})
    machine = ownmac.Machine(System(layout=layout, run=run_argv, fetch=fetch_url, env={}))
    monkeypatch.setattr(local, "_seal", lambda _account, place, kind, body: {"kind": kind, "place": place, **body})
    work = root / "work"
    work.mkdir()
    programs = {"tmux": binary, "claude": str(_claude(root))}
    return local.Local(
        machine,
        {"HOME": str(root), "PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        run=subprocess.run,
        execv=lambda *_args: None,
        exists=lambda _path: False,
        which=programs.get,
        cwd=lambda: str(work),
        socket_root=root,
        program="/opt/dfx/agent-platform",
    )


class Env:
    def __init__(self) -> None:
        self.items: list[tuple[str, dict[str, Any]]] = []
        self.lines: list[str] = []
        self.outbox = self

    async def enqueue(self, _conn: Any, kind: str, body: Any) -> int:
        self.items.append((kind, dict(body)))
        return len(self.items)

    def log(self, text: str) -> None:
        self.lines.append(text)

    def at(self) -> str:
        return "2027-01-15T08:00:00.000Z"

    def wall(self) -> float:
        return time.time()

    def transaction(self) -> Any:
        class _Tx:
            async def __aenter__(self) -> None:
                return None

            async def __aexit__(self, *_exc: object) -> None:
                return None

        return _Tx()


def _wait_for(path: Path, text: str, seconds: float = 5.0) -> str:
    deadline = time.monotonic() + seconds
    found = ""
    while time.monotonic() < deadline:
        found = path.read_text(encoding="utf-8") if path.exists() else ""
        if text in found:
            return found
        time.sleep(0.05)
    return found


def test_a_session_started_by_local_start_is_adopted_by_the_runner(
    root: Path, binary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = _mac(root, binary, monkeypatch)
    result = local.local_start(Account(), mac, None, attach=False)  # type: ignore[arg-type]
    assert result["session_id"] == SESSION
    socket = host.socket_path(os.getuid(), root)
    terminal = host.terminal(socket, binary)
    name = tmux.session_name(SESSION)
    # the options the agent tool set are read back exactly (the bug: '' and '' with `-t =<name>`)
    task = result["task_id"]
    assert host.options(terminal, name) == (task, USER)
    assert host.options(terminal, tmux.session_name(OTHER)) is None
    assert host.session_path(terminal, name) == str(root / "work")
    assert host.config_dir(terminal, name, str(root)) == str(root / ".claude")
    shown = terminal.command("show-options", "-v", "-t", host.target(name), host.STATE_OPTION)
    assert shown.stdout.strip() == host.STATE_STARTING

    env = Env()
    manager = adopt.LocalSessions(env, terminal, root / "home", uid=os.getuid(), user_home=str(root))
    item = desired.DesiredLocal(SESSION, task, ORG, WG, "requested", USER)

    async def run() -> None:
        await manager.reconcile([item])
        assert SESSION in manager.adopted
        assert [body["state"] for kind, body in env.items if kind == "session_transition"] == ["working"]
        assert not any("not_adopted" in line for line in env.lines)
        shown = terminal.command("show-options", "-v", "-t", host.target(name), host.STATE_OPTION)
        assert shown.stdout.strip() == host.STATE_ADOPTED
        # a text message of the starter: one paste, then Enter - the program in the pane reads exactly that line
        event = type(
            "Event",
            (),
            {
                "header": {"session": SESSION, "ts": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())},
                "body": {"text": "Run the tests again."},
                "author": USER,
                "event_id": "e1",
            },
        )()
        await manager.type_input(event)
        assert _wait_for(root / "typed", "Run the tests again.\n") == "Run the tests again.\n"
        # stopping ends the tmux session
        await manager.reconcile([desired.DesiredLocal(SESSION, task, ORG, WG, "stopping", USER)])
        assert not terminal.has_session(name)

    asyncio.run(run())


def test_a_session_of_another_person_is_not_adopted_and_its_terminal_says_so(
    root: Path, binary: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    mac = _mac(root, binary, monkeypatch)
    result = local.local_start(Account(user_id=OTHER), mac, None, attach=False)  # type: ignore[arg-type]
    socket = host.socket_path(os.getuid(), root)
    terminal = host.terminal(socket, binary)
    name = tmux.session_name(SESSION)
    now = [0.0]
    env = Env()
    manager = adopt.LocalSessions(
        env, terminal, root / "home", uid=os.getuid(), user_home=str(root), clock=lambda: now[0]
    )
    item = desired.DesiredLocal(SESSION, result["task_id"], ORG, WG, "requested", USER)

    async def run() -> None:
        await manager.reconcile([item])
        now[0] = adopt.ADOPT_S
        await manager.reconcile([item])

    asyncio.run(run())
    assert SESSION not in manager.adopted
    status = next(body for kind, body in env.items if kind == "event")["body"]
    assert status["details"] == {"local": "not_adopted", "cause": "options_mismatch"}
    shown = terminal.command("show-options", "-v", "-t", host.target(name), host.STATE_OPTION)
    assert shown.stdout.strip() == host.STATE_NOT_ADOPTED.format(cause="options_mismatch")


def test_the_guest_turns_remain_on_exit_off_on_the_exact_session(root: Path, binary: str) -> None:
    server = tmux.Tmux(str(root / "guest.sock"), scope=False, binary=binary)
    name = tmux.session_name(SESSION)
    try:
        server.new_session(name, ["sh", "-c", "sleep 30"])
        assert server.has_session(name)
        # the target form of `new_session`'s `set-option` reaches the exact session (`=<name>` alone finds no pane)
        assert server.command("set-option", "-t", f"={name}", "@probe", "x").returncode != 0
        assert server.command("set-option", "-t", f"={name}:", "@probe", "x").returncode == 0
        shown = server.command("show-options", "-v", "-t", f"={name}:", "remain-on-exit")
        assert shown.stdout.strip() == "off"
        server.send_keys(name, "echo hi", "Enter")
        assert isinstance(server.capture(name), str)
        assert server.kill_session(name)
    finally:
        server.command("kill-server")
