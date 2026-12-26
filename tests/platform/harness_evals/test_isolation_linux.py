"""The real isolation of a trial (marker `linux`: needs root and the namespaces of the kernel)."""

from __future__ import annotations

import os
import socket
import subprocess
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from harness_evals import isolation
from harness_evals.isolation import Namespaces
from harness_evals.jobs import ENV

pytestmark = pytest.mark.linux


class Place:
    """The directories of a trial, one of each kind."""

    def __init__(self, root: Path) -> None:
        self.hidden, self.sessions, self.private = (root / name for name in ("hidden", "sessions", "private"))
        self.work = self.sessions / "one" / "work"
        self.settings, self.vm, self.tmp = (self.private / name for name in ("settings", "vm", "tmp"))
        for path in (self.hidden, self.work, self.settings, self.vm, self.tmp):
            path.mkdir(parents=True)
        (self.hidden / "check.py").write_text("answer", encoding="utf-8")
        (self.settings / "managed-settings.json").write_text("{}", encoding="utf-8")


@pytest.fixture
def place(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Place]:
    # below /srv, because a trial covers /tmp; every user may pass through it
    root = Path("/srv") / f"harness-eval-test-{uuid.uuid4().hex[:8]}"
    root.mkdir()
    yield Place(root)
    subprocess.run(["rm", "-rf", str(root)], check=True)


@pytest.fixture
def spaces(place: Place) -> Iterator[Namespaces]:
    assert isolation.missing() == []
    found = Namespaces(f"het-{uuid.uuid4().hex[:8]}", [place.hidden, place.private], [place.sessions])
    for path, to_agent in ((place.work, True), (place.vm, False), (place.tmp, False)):
        found.give(path, to_agent=to_agent)
    yield found
    found.close()


def said(argv: list[str]) -> str:
    """Output and errors, with the environment a trial gives its commands: a login shell reads the files of its home."""
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False, env=ENV)
    return done.stdout + done.stderr


REACH = 'if timeout 3 bash -c "exec 3<>/dev/tcp/{host}/{port}" 2>/dev/null; then echo reached; else echo closed; fi'


def test_the_agent_sees_its_workspace_and_its_two_doors(place: Place, spaces: Namespaces) -> None:
    door = spaces.listener(7700)
    outside = socket.create_server(("127.0.0.1", 0))

    def run(shell: str) -> str:
        return said(spaces.agent(["/bin/bash", "-c", shell], cwd=place.work, settings=place.settings))

    try:
        shell = f"id -u; pwd; ls {place.hidden} {place.private}; ls /etc/claude-code; echo x > made && cat made"
        lines = run(shell).split()
        assert lines[:2] == [str(isolation.AGENT.uid), str(place.work)]
        assert "check.py" not in lines
        assert "settings" not in lines
        assert lines[-2:] == ["managed-settings.json", "x"]
        assert (place.work / "made").stat().st_uid == isolation.AGENT.uid
        assert run(REACH.format(host="127.0.0.1", port=7700)).strip() == "reached"
        assert run(REACH.format(host="127.0.0.1", port=outside.getsockname()[1])).strip() == "closed"
        assert run(REACH.format(host="1.1.1.1", port=443)).strip() == "closed"
        assert "ermission denied" in run("echo x > /etc/made")
    finally:
        door.close()
        outside.close()


def test_a_command_reaches_nothing_and_sees_the_work_vm_alone(place: Place, spaces: Namespaces) -> None:
    door = spaces.listener(7700)
    (place.vm / "given").write_text("x", encoding="utf-8")

    def run(shell: str) -> str:
        return said(spaces.command(shell, workspace=place.vm, tmp=place.tmp, cwd=isolation.WORKSPACE))

    try:
        lines = run(f"id -u; pwd; ls {place.hidden} {place.sessions} {place.private}; ls; echo y > /tmp/made").split()
        assert lines[:2] == [str(isolation.COMMAND.uid), isolation.WORKSPACE]
        assert not {"check.py", "one", "vm"} & set(lines)
        assert lines[-1] == "given", lines
        assert (place.tmp / "made").read_text(encoding="utf-8") == "y\n"
        assert run(REACH.format(host="127.0.0.1", port=7700)).strip() == "closed"
        assert run(REACH.format(host="1.1.1.1", port=443)).strip() == "closed"
        assert run("ls /proc | grep -c '^[0-9]'").strip() in {"3", "4", "5"}, "it sees its own processes alone"
    finally:
        door.close()


def test_the_runner_keeps_its_own_network(spaces: Namespaces) -> None:
    before = os.readlink("/proc/self/ns/net")
    seen: list[str] = []
    spaces.listener(7701).close()
    thread = threading.Thread(target=lambda: seen.append(os.readlink("/proc/thread-self/ns/net")))
    thread.start()
    thread.join()
    assert [os.readlink("/proc/self/ns/net"), *seen] == [before, before]
    with pytest.raises(isolation.IsolationError, match="no listener"):
        Namespaces.listener(_gone(spaces), 7702)


def _gone(spaces: Namespaces) -> Namespaces:
    """The same isolation with a namespace that does not exist."""
    found = Namespaces.__new__(Namespaces)
    found.agent_space = f"{spaces.agent_space}-gone"
    return found
