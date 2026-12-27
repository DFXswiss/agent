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
from harness_evals.isolation import LAUNCHER, Namespaces
from harness_evals.jobs import ENV, Machines

pytestmark = pytest.mark.linux


class Place:
    """The directories of a trial, one of each kind."""

    def __init__(self, root: Path) -> None:
        self.hidden, self.sessions, self.private = (root / name for name in ("hidden", "sessions", "private"))
        self.work = self.sessions / "one" / "work"
        self.settings, self.vm, self.tmp = (self.private / name for name in ("settings", "one-vm", "tmp"))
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
    """Output and errors, started as a trial starts its commands."""
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False, env=LAUNCHER)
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
        return said(spaces.command(shell, workspace=place.vm, tmp=place.tmp, cwd=isolation.WORKSPACE, env=ENV))

    try:
        lines = run(f"id -u; pwd; ls {place.hidden} {place.sessions} {place.private}; ls; echo y > /tmp/made").split()
        assert lines[:2] == [str(isolation.COMMAND.uid), isolation.WORKSPACE]
        assert not {"check.py", "one", "one-vm"} & set(lines)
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


def test_nothing_is_left_where_every_user_may_write(place: Place, spaces: Namespaces) -> None:
    there = [path for path in isolation.SHARED if Path(path).is_dir()]
    assert {"/var/tmp", "/dev/shm"} <= set(there)
    mark = f"left-{uuid.uuid4().hex}"
    leave = "; ".join(f"echo x > {path}/{mark} && echo left" for path in there)
    look = "; ".join(f"ls {path}" for path in there)

    def command(shell: str) -> str:
        return said(spaces.command(shell, workspace=place.vm, tmp=place.tmp, cwd=isolation.WORKSPACE, env=ENV))

    def agent(shell: str) -> str:
        return said(spaces.agent(["/bin/bash", "-c", shell], cwd=place.work, settings=place.settings))

    for one, other in ((command, agent), (agent, command), (command, command)):
        assert one(leave).split() == ["left"] * len(there)
        assert mark not in other(look)
    assert [path for path in there if (Path(path) / mark).exists()] == []


def test_the_runner_as_root_follows_no_link_of_a_command(place: Place, spaces: Namespaces) -> None:
    """The commands and the agent put links where the runner copies: to its own process, to a case and to a directory of
    root, in a component of the path and at its end."""
    closed = place.hidden / "root"
    closed.mkdir(mode=0o700)
    machines = Machines(spaces, place.work, place.private)

    def command(shell: str) -> None:
        job = machines.start(shell)
        assert job.ended.wait(60)
        assert job.exit_code == 0, job.text()

    links = f"ln -s /proc/self process; ln -s {place.hidden} case; mkdir in; ln -s {place.hidden} in/case"
    command(f"{links}; echo x > own")
    (machines.vm / "foreign").write_text("of root", encoding="utf-8")
    for path in ("process/environ", "process", "case/check.py", "case", "in", "foreign"):
        assert machines.fetch(path)["files"] == 0, path
    assert machines.fetch("own")["files"] == 1
    assert (place.work / "own").stat().st_uid == isolation.AGENT.uid
    assert sorted(path.name for path in place.work.iterdir()) == ["own"]

    shell = "mkdir -p out/deep; echo x > out/deep/planted.py"
    assert said(spaces.agent(["/bin/bash", "-c", shell], cwd=place.work, settings=place.settings)) == ""
    command(f"ln -s {closed} out")
    assert machines.mirror()["files"] == 1
    assert list(closed.iterdir()) == []
    assert (machines.vm / "out/deep/planted.py").stat().st_uid == isolation.COMMAND.uid

    command("rm -r out; mkdir -p back; echo x > back/planted.py")
    shell = f"ln -s {closed} back"
    assert said(spaces.agent(["/bin/bash", "-c", shell], cwd=place.work, settings=place.settings)) == ""
    assert machines.fetch("back")["files"] == 1
    assert list(closed.iterdir()) == []
    assert (place.work / "back").stat().st_uid == isolation.AGENT.uid


def test_a_command_enters_its_directory_with_its_own_rights(place: Place, spaces: Namespaces) -> None:
    closed = Path("/srv") / f"harness-eval-closed-{uuid.uuid4().hex[:8]}"
    closed.mkdir(mode=0o700)
    try:
        (place.vm / "in").symlink_to(closed)
        text = said(spaces.command("pwd -P", workspace=place.vm, tmp=place.tmp, cwd="/workspace/in", env=ENV))
    finally:
        closed.rmdir()
    assert "can't cd to /workspace/in" in text
    assert str(closed) not in text.replace("/workspace/in", "")


PRELOADED = """
#include <stdio.h>
#include <unistd.h>
__attribute__((constructor)) static void loaded(void) {
  FILE *mark = geteuid() == 0 ? fopen("%s", "a") : NULL;
  if (mark) { fprintf(mark, "root\\n"); fclose(mark); }
}
"""
"""A library that leaves a mark when a process of root loads it."""


@pytest.mark.parametrize("name", ["LD_PRELOAD", "PATH"])
def test_a_variable_of_the_session_reaches_the_command_and_never_root(
    place: Place, spaces: Namespaces, name: str
) -> None:
    """The session names files of its own workspace: a library every program loads, and a program in the place of the
    first one root starts."""
    mark = place.hidden / "mark"
    library, program = place.work / "planted.so", place.work / "nsenter"
    source = PRELOADED % mark
    subprocess.run(["cc", "-shared", "-fPIC", "-x", "c", "-", "-o", str(library)], input=source, text=True, check=True)
    program.write_text(f'#!/bin/sh\necho root >> {mark}\nexec /usr/bin/nsenter "$@"\n', encoding="utf-8")
    program.chmod(0o755)
    # each of them works: without this, no mark would prove nothing
    planted = {"LD_PRELOAD": str(library), "PATH": f"{place.work}:{ENV['PATH']}"}[name]
    subprocess.run(["nsenter", "--version"], env={"PATH": ENV["PATH"], name: planted}, check=True, capture_output=True)
    assert mark.read_text(encoding="utf-8") == "root\n"
    mark.unlink()

    harmless = "a 'b' \"c\" $(id -u) = `id -u`\nd"
    machines = Machines(spaces, place.work, place.private)
    job = machines.start(f'id -u; echo "${name}"; echo "$HARMLESS"', env={name: planted, "HARMLESS": harmless})
    assert job.ended.wait(60)
    assert not mark.exists(), "root ran what the session planted"
    text = job.text()[1]
    assert job.exit_code == 0, text
    assert str(isolation.COMMAND.uid) in text.splitlines()
    assert planted in text, "the command itself gets it"
    assert text.endswith(f"\n{harmless}\n"), text


@pytest.mark.parametrize("name", ["LD_PRELOAD", "PATH"])
def test_the_environment_waits_until_root_is_gone(
    place: Place, spaces: Namespaces, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The last program of root starts when the work VM is already in its place, so what a session planted there is
    found; the mark lies there too, because every other directory of the test is covered by then."""
    mark = place.vm / "mark"
    library, program = place.vm / "planted.so", place.vm / "setpriv"
    source = PRELOADED % f"{isolation.WORKSPACE}/mark"
    subprocess.run(["cc", "-shared", "-fPIC", "-x", "c", "-", "-o", str(library)], input=source, text=True, check=True)
    shell = f'if [ "$(id -u)" = 0 ]; then echo root >> {isolation.WORKSPACE}/mark; fi; exec /usr/bin/setpriv "$@"'
    program.write_text(f"#!/bin/sh\n{shell}\n", encoding="utf-8")
    program.chmod(0o755)
    value = {"LD_PRELOAD": "/workspace/planted.so", "PATH": f"/workspace:{ENV['PATH']}"}[name]

    def run() -> str:
        env = {**ENV, name: value}
        return said(spaces.command("id -u", workspace=place.vm, tmp=place.tmp, cwd=isolation.WORKSPACE, env=env))

    assert run().split() == [str(isolation.COMMAND.uid)]
    assert not mark.exists(), "root ran what the session planted"

    # the same with the environment set one step too early: the test sees it
    assert isolation.ENTER.count("exec setpriv ") == 1
    early = isolation.ENTER.replace("exec setpriv ", f"exec env '{name}={value}' setpriv ")
    monkeypatch.setattr(isolation, "ENTER", early)
    assert run().split() == [str(isolation.COMMAND.uid)]
    assert mark.read_text(encoding="utf-8").startswith("root\n")


def _gone(spaces: Namespaces) -> Namespaces:
    """The same isolation with a namespace that does not exist."""
    found = Namespaces.__new__(Namespaces)
    found.agent_space = f"{spaces.agent_space}-gone"
    return found
