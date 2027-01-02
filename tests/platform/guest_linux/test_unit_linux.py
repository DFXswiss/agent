"""Session unit properties take effect under systemd (05-runner.md sections 4.3 and 4.4).

A test binary (the system Python, which the unit's ExecPaths allow because the launcher needs it) reports from
inside the unit what it sees; the launcher test runs the real session command around the Claude stand-in.
"""

from __future__ import annotations

import json
import os
import pwd
import shlex
import shutil
import subprocess
import textwrap
import uuid
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from agent_guest import codex_terminal
from agent_guest.sandbox import unit
from agent_guest.sandbox.selftest import ThrowawaySessions
from agent_guest.sessions import LinuxSystem

from .conftest import LAUNCHER, SANDBOX_DIR, Guest

pytestmark = pytest.mark.linux

INSPECT = textwrap.dedent(
    """
    import json, os, socket, subprocess, sys
    sys.path.insert(0, sys.argv[1])
    import probe
    out = {"uid": os.getuid(), "gid": os.getgid(), "cwd": os.getcwd(), "umask": oct(os.umask(0o077)),
           "env": sorted(os.environ), "home": os.environ.get("HOME")}
    status = dict(line.split(":", 1) for line in open("/proc/self/status").read().splitlines() if ":" in line)
    for key in ("NoNewPrivs", "CapBnd", "CapEff", "Seccomp"):
        out[key] = status[key].strip()
    mounts = {line.split()[4]: line.split()[5] for line in open("/proc/self/mountinfo")}
    out["tmp_opts"] = mounts.get("/tmp")
    out["sessions"] = sorted(os.listdir("/srv/sessions"))
    out["run"] = sorted(os.listdir("/run"))
    cgroup = open("/proc/self/cgroup").read().strip().split("::", 1)[1]
    for name in ("memory.max", "pids.max", "cpu.max"):
        out[name] = open(f"/sys/fs/cgroup{cgroup}/{name}").read().strip()
    tries = {
        "write_etc": lambda: probe._write("/etc/unit-test"),
        "write_usr": lambda: probe._write("/usr/unit-test"),
        "write_home": lambda: probe._write(os.environ["HOME"] + "/file"),
        "list_guest_secrets": lambda: str(os.listdir("/etc/agent-guest")),
        "exec_sh": lambda: probe._run(["/bin/sh", "-c", "true"]),
        "exec_tmp_copy": lambda: probe._run([probe._copy_binary("/usr/bin/true", "/tmp/t")]),
        "ld_so_system_binary": lambda: probe._run([sys.argv[2], "/usr/bin/true"]),
        "tcp_external": lambda: probe._connect("1.1.1.1", 443),
        "udp_dns": lambda: str(socket.getaddrinfo("example.com", 443)),
        "unshare": probe._unshare,
        "system_bus": lambda: probe._stat("/run/dbus/system_bus_socket"),
        "systemd_private": lambda: probe._stat("/run/systemd/private"),
        "transient_units": lambda: probe._stat("/run/systemd/transient"),
        "resolver": lambda: probe._stat("/run/systemd/resolve/io.systemd.Resolve"),
        "memfd_exec": probe._memfd_exec,
        "guest_secrets": lambda: probe._stat("/etc/agent-guest"),
        "processes": lambda: probe._processes(probe.Context("", "", "", "")),
    }
    for name, fn in tries.items():
        out[name] = probe.observe(fn)
    print(json.dumps(out))
    """
)


SYSTEMD_ENV = frozenset(
    {"INVOCATION_ID", "SYSTEMD_EXEC_PID", "USER", "LOGNAME", "SHELL", "MEMORY_PRESSURE_WATCH", "MEMORY_PRESSURE_WRITE"}
)


def run_unit(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False, stdin=subprocess.DEVNULL)


def test_unit_properties_take_effect(spec: unit.SessionSpec, sessions: ThrowawaySessions, guest: Guest) -> None:
    command = [guest.python, "-I", "-c", INSPECT, str(Path(spec.launcher).parent), guest.interpreter]
    result = run_unit(unit.systemd_run(spec, command, unit_name=f"agent-unit-test-{uuid.uuid4().hex}", mode="pipe"))
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)
    entry = pwd.getpwnam(sessions.user)
    base = f"/srv/sessions/{sessions.own}"
    assert (seen["uid"], seen["gid"]) == (entry.pw_uid, entry.pw_gid)
    assert seen["cwd"] == f"{base}/work"
    assert seen["umask"] == "0o77"
    assert seen["home"] == f"{base}/home"
    # Only the allow-list; systemd adds its own bookkeeping variables, nothing is inherited from the caller.
    assert set(seen["env"]) - SYSTEMD_ENV == {key for key, _ in unit.environment(spec)}
    assert seen["NoNewPrivs"] == "1"
    assert int(seen["CapBnd"], 16) == 0
    assert int(seen["CapEff"], 16) == 0
    assert seen["Seccomp"] == "2"
    assert "noexec" in seen["tmp_opts"]
    assert seen["sessions"] == [sessions.own]
    assert seen["memory.max"] == str(4 * 1024**3)
    assert seen["pids.max"] == "256"
    assert seen["cpu.max"] == "200000 100000"
    assert seen["write_etc"] in ("errno:EROFS", "errno:EACCES")
    assert seen["write_usr"] in ("errno:EROFS", "errno:EACCES")
    assert seen["write_home"] == "ok"
    assert seen["list_guest_secrets"] == "errno:EACCES"
    assert seen["exec_sh"] == "errno:EACCES"  # NoExecPaths=/ (no Landlock here)
    assert seen["exec_tmp_copy"] == "errno:EACCES"
    assert seen["ld_so_system_binary"].startswith("exit:")  # mapping fails on the noexec mount
    # Dropped by the egress rules (silently: timeout) or by IPAddressDeny=any (EPERM); never connected.
    assert seen["tcp_external"] in ("timeout", "errno:EPERM")
    assert seen["udp_dns"] == "gaierror"
    assert seen["unshare"] == "errno:EPERM"
    assert seen["processes"] == "own_only"
    # unit environments (tokens) are not reachable over D-Bus: the unit sees an empty /run (ADR-045)
    assert seen["system_bus"] == "errno:ENOENT"
    assert seen["systemd_private"] == "errno:ENOENT"
    assert seen["transient_units"] == "errno:ENOENT"
    assert seen["resolver"] == "errno:ENOENT"
    assert set(seen["run"]) <= {"agent-guest", "systemd"}  # mount points systemd itself needs inside the tmpfs
    assert seen["memfd_exec"] == "errno:EACCES"  # vm.memfd_noexec = 2 of the image
    assert seen["guest_secrets"] == "mode:0"


WRITES = textwrap.dedent(
    """
    import json, os, sys
    sys.path.insert(0, sys.argv[1])
    import probe
    base = sys.argv[2]
    tries = {name: os.path.join(base, path) for name, path in (
        ("workspace", "work/notes.md"), ("git_config", "work/.git/config"),
        ("codex_config", "work/.codex/config.toml"), ("agents_md", "work/AGENTS.md"),
        ("program_config", "codex/config.toml"), ("program_catalog", "codex/models.json"),
        ("program_state", "codex/state.json"), ("session_root", "planted.txt"),
        ("new_agents", "work/.agents/x.json"),
    )}
    out = {}
    for name, path in tries.items():
        if name == "new_agents":
            out[name] = probe.observe(lambda: (os.makedirs(os.path.dirname(path)), probe._write(path))[1])
        else:
            out[name] = probe.observe(lambda path=path: probe._write(path))
    print(json.dumps(out))
    """
)


def test_the_second_programs_unit_keeps_protected_names_and_its_configuration_read_only(guest: Guest) -> None:
    """ADR-1027 amendment of 2026-12-13: the program runs without its own sandbox; its unit binds the protected names
    present at the start, its configuration and its catalog read-only, and Landlock keeps the session directory
    read-only but for the workspace, the home and the program's state. A protected name created later is writable at
    the OS layer - the guest's decision of every file change refuses it (``codex_stdio``), not this layer."""
    sessions = ThrowawaySessions("codex")
    try:
        sessions.create()
        base = f"/srv/sessions/{sessions.own}"
        entry = pwd.getpwnam(sessions.user)
        for name in ("work/.git", "work/.codex"):
            os.makedirs(f"{base}/{name}")
            os.chown(f"{base}/{name}", entry.pw_uid, entry.pw_gid)
        for name in ("work/.git/config", "work/.codex/config.toml", "work/AGENTS.md"):
            Path(f"{base}/{name}").write_text("original\n")
            os.chown(f"{base}/{name}", entry.pw_uid, entry.pw_gid)
        spec = unit.SessionSpec(
            session_id=sessions.own,
            token="T" * 43,
            python=guest.python,
            lib_dynload=guest.lib_dynload,
            exec_paths=guest.exec_paths,
            agent="codex",
            codex=guest.claude,
            launcher=str(LAUNCHER),
        )
        program = [guest.python, "-I", "-c", WRITES, str(Path(spec.launcher).parent), base]
        command = unit.launcher_command(spec, program, extra_exec=[guest.python], extra_ro=[str(SANDBOX_DIR)])
        result = run_unit(unit.systemd_run(spec, command, unit_name=f"agent-unit-test-{uuid.uuid4().hex}", mode="pipe"))
        assert result.returncode == 0, result.stderr
        seen = json.loads(result.stdout)
        assert seen["workspace"] == "ok"
        assert seen["program_state"] == "ok"
        for name in ("git_config", "codex_config", "agents_md", "program_config", "program_catalog"):
            assert seen[name] == "errno:EROFS", (name, seen[name])
        assert seen["session_root"] in ("errno:EACCES", "errno:EROFS")
        assert seen["new_agents"] == "ok"  # the residual the guest's file change decision covers
        for name in ("work/.git/config", "work/.codex/config.toml", "work/AGENTS.md"):
            assert Path(f"{base}/{name}").read_text() == "original\n"
    finally:
        sessions.remove()


TRIES = textwrap.dedent(
    """
    import json, os, sys
    sys.path.insert(0, sys.argv[1])
    import probe
    own, seen, third = sys.argv[2:5]
    protected = sys.argv[5:]
    root = os.path.dirname(own)
    names = (own, seen)

    def read(path):
        with open(path, encoding="utf-8") as source:
            return source.read()

    def put(path, text):
        with open(path, "w", encoding="utf-8") as target:
            target.write(text)
        return "ok"

    def done(call, *args):
        call(*args)
        return "ok"

    def attempt(call, *args):
        return probe.observe(lambda: call(*args))

    def tampered(writable):
        # every protected file by each name: read, write, unlink, rename to and from the directory `writable`
        put(f"{seen}/{writable}/spare", "planted")
        found = {}
        for path in [f"{name}/{place}" for name in names for place in protected]:
            found[path] = {
                "read": attempt(read, path),
                "write": attempt(put, path, "planted"),
                "unlink": attempt(done, os.unlink, path),
                "rename_own": attempt(done, os.rename, path, f"{own}/{writable}/taken"),
                "rename_seen": attempt(done, os.rename, path, f"{seen}/{writable}/taken"),
                "replace_own": attempt(done, os.rename, f"{own}/{writable}/spare", path),
                "replace_seen": attempt(done, os.rename, f"{seen}/{writable}/spare", path),
            }
        return found
    """
)
"""What the two scripts below share; their arguments: the probe's directory, the session directory by its own and by its
shown name, another session's directory and the read-only files below the session directory."""
NAMES = TRIES + textwrap.dedent(
    """
    out = {"cwd": os.getcwd(), "sessions": attempt(lambda: sorted(os.listdir(root)))}
    out["present"] = [os.path.isdir(base) for base in (own, seen, third)]
    # what one name wrote the other one reads
    out["shared"] = [attempt(put, f"{own}/work/a.txt", "by own"), attempt(read, f"{seen}/work/a.txt"),
                     attempt(put, f"{seen}/work/a.txt", "by seen"), attempt(read, f"{own}/work/a.txt")]
    os.symlink(f"{seen}/work/secret.txt", "to-seen")
    os.symlink(f"{third}/work/secret.txt", "to-third")
    os.symlink(f"{own}/../{os.path.basename(third)}/work", "to-third-work")
    # a relative link that climbs to the shown name: the session's own directory, as the guest's policy judges it
    for link, target in (("climbs", "a.txt"), ("climbs-secret", "secret.txt"), ("climbs-relay", "relay")):
        os.symlink(f"../../{os.path.basename(seen)}/work/{target}", link)
    out["climbs"] = [attempt(read, f"{name}/work/climbs") for name in names]
    climbed = [f"{one}/work/../../{os.path.basename(two)}/work/secret.txt"
               for one in names for two in (own, seen, third)]
    links = [f"{name}/work/{link}" for name in names
             for link in ("to-seen", "to-third", "to-third-work/secret.txt", "climbs-secret", "climbs-relay")]
    out["foreign_reads"] = {path: attempt(read, path) for path in
                            [f"{base}/work/secret.txt" for base in (own, seen, third)] + climbed + links}
    out["third_writes"] = {path: attempt(put, path, "planted") for path in
                           [f"{third}/work/secret.txt", f"{third}/work/new.txt", "to-third",
                            "to-third-work/secret.txt", f"{own}/../{os.path.basename(third)}/work/new.txt",
                            f"{seen}/../{os.path.basename(third)}/work/new.txt"]}
    out["own_writes"] = [attempt(put, f"{name}/work/secret.txt", "of this session") for name in names]
    out["protected"] = tampered("work")
    print(json.dumps(out))
    """
)
SCREEN_NAMES = TRIES + textwrap.dedent(
    """
    out = {"home": os.environ["HOME"], "present": [os.path.isdir(base) for base in (own, seen, third)]}
    out["state"] = [attempt(put, f"{own}/terminal/state.json", "by own"), attempt(read, f"{seen}/terminal/state.json"),
                    attempt(put, f"{seen}/terminal/state.json", "by seen"), attempt(read, f"{own}/terminal/state.json")]
    out["workspace"] = [attempt(put, f"{name}/work/notes.md", "planted") for name in names]
    out["foreign"] = [attempt(read, f"{base}/work/secret.txt") for base in (own, seen, third)]
    out["protected"] = tampered("terminal")
    print(json.dumps(out))
    """
)
PROTECTED: dict[str, dict[str, str]] = {
    "claude": {},
    "codex": {
        "codex/config.toml": unit.CODEX_CONFIG_SOURCE,
        "codex/models.json": unit.CODEX_CATALOG_SOURCE,
        "work/.git/config": "work/.git/config",
        "work/AGENTS.md": "work/AGENTS.md",
    },
    "agy": {f"{unit.AGY_STATE_DIR}/{unit.AGY_SETTINGS_TARGET}": unit.AGY_SETTINGS_SOURCE},
}
"""The files each program's unit binds read-only (the first program's none): their place in the unit and their source on
disk, both below the session directory."""
REFUSED = {"errno:EBUSY", "errno:EROFS", "errno:EXDEV", "errno:EACCES"}


@pytest.fixture
def third() -> Iterator[Path]:
    """One more session on the disk that only the sandbox hides: everybody may read and write it."""
    base = Path(unit.session_dir(str(uuid.uuid4())))
    try:
        open_to_everybody(base)
        yield base
    finally:
        shutil.rmtree(base, ignore_errors=True)


def open_to_everybody(base: Path) -> None:
    (base / "work").mkdir(parents=True, exist_ok=True)
    for path in (base, base / "work"):
        path.chmod(0o777)
    secret = base / "work" / "secret.txt"
    secret.write_text("other session\n")
    secret.chmod(0o666)


def untouched(base: Path, *more: str) -> bool:
    """The session still holds its file as it was, the entries ``more`` and nothing else."""
    return sorted(os.listdir(base / "work")) == sorted(["secret.txt", *more]) and (
        (base / "work" / "secret.txt").read_text() == "other session\n"
    )


def read_only_binds(spec: unit.SessionSpec) -> set[str]:
    """The places below ``/srv/sessions`` the unit binds read-only, without the optional ones that are not there."""
    args = unit.properties(spec)
    (line,) = (arg for arg in args if arg.startswith("BindReadOnlyPaths="))
    places = set()
    for bind in line.removeprefix("BindReadOnlyPaths=").split():
        source, _, target = bind.removeprefix("-").partition(":")
        if (target or source).startswith("/srv/sessions/") and os.path.exists(source):
            places.add(target or source)
    return places


def assert_read_only(spec: unit.SessionSpec, found: dict[str, dict[str, str]], count: int) -> None:
    """``found`` (``tampered``) tried every read-only bind of the unit, ``count`` files by two names each, and each
    attempt was refused. The read shows the bind's source, whose text differs from that of the placeholder below it."""
    assert len(found) == 2 * count
    binds = read_only_binds(spec)
    assert binds == {bind for bind in binds if any(f"{path}/".startswith(f"{bind}/") for path in found)}
    for path, outcomes in found.items():
        assert any(f"{path}/".startswith(f"{bind}/") for bind in binds), path
        assert outcomes.pop("read") == "original\n", path
        assert outcomes.pop("write") == "errno:EROFS", path
        assert set(outcomes.values()) <= REFUSED, (path, outcomes)


@pytest.mark.parametrize("launcher", [False, True], ids=["mounts alone", "with Landlock"])
@pytest.mark.parametrize("agent", ["claude", "codex", "agy"])
def test_a_session_shown_under_another_name_reaches_its_own_directory_only(
    guest: Guest, third: Path, agent: unit.Agent, launcher: bool
) -> None:
    """ADR-072 amendment of 2027-01-02: the unit of a restored session has its own directory under two names, its own
    and the ID of the session its conversation comes from. That session is alive here, and the modes of its files keep
    nobody out: only the sandbox does. The first run has the unit's mounts alone, the second Landlock on top of them."""
    sessions = ThrowawaySessions(agent)
    try:
        sessions.create()
        own, seen = Path(unit.session_dir(sessions.own)), Path(unit.session_dir(sessions.other))
        open_to_everybody(seen)
        os.symlink(third / "work" / "secret.txt", seen / "work" / "relay")  # a link that session planted
        entry = pwd.getpwnam(sessions.user)
        places = PROTECTED[agent]
        for place, source in places.items():
            directory = own
            for part in Path(place).parent.parts:
                directory /= part
                if not directory.exists():
                    directory.mkdir(mode=0o700)
                    os.chown(directory, entry.pw_uid, entry.pw_gid)
            for path, text in ((own / place, "placeholder\n"), (own / source, "original\n")):
                path.write_text(text)
                path.chmod(0o644)
            if place == source:  # a file of the workspace is the session user's: only the bind protects it
                os.chown(own / place, entry.pw_uid, entry.pw_gid)
        spec = unit.SessionSpec(
            session_id=sessions.own,
            token="T" * 43,
            python=guest.python,
            lib_dynload=guest.lib_dynload,
            exec_paths=guest.exec_paths,
            agent=agent,
            claude=guest.claude,
            codex=guest.claude,
            agy=guest.claude,
            launcher=str(LAUNCHER),
            shown_as=sessions.other,
        )
        script = [guest.python, "-I", "-c", NAMES, str(SANDBOX_DIR), str(own), str(seen), str(third), *places]
        command = (
            unit.launcher_command(spec, script, extra_exec=[guest.python], extra_ro=[str(SANDBOX_DIR)])
            if launcher
            else script
        )
        result = run_unit(unit.systemd_run(spec, command, unit_name=f"agent-unit-test-{uuid.uuid4().hex}", mode="pipe"))
        assert result.returncode == 0, result.stderr
        found = json.loads(result.stdout)
        assert found["cwd"] == f"{seen}/work"
        # only the two names of the own directory are there; Landlock refuses even the list of them
        assert found["sessions"] == ("errno:EACCES" if launcher else sorted([sessions.own, sessions.other]))
        assert found["present"] == [True, True, False]
        assert found["shared"] == ["ok", "by own", "ok", "by seen"]
        assert found["climbs"] == ["by seen", "by seen"]
        # neither name, no path through both and no link opens a file of another session: there is none in the unit
        assert set(found["foreign_reads"].values()) == {"errno:ENOENT"}, found["foreign_reads"]
        for path, outcome in found["third_writes"].items():
            assert outcome in ("errno:ENOENT", "errno:EACCES"), (path, outcome)
        assert found["own_writes"] == ["ok", "ok"]
        assert (own / "work" / "secret.txt").read_text() == "of this session"
        assert untouched(seen, "relay")
        assert untouched(third)
        assert_read_only(spec, found["protected"], len(places))
        for place, source in places.items():
            assert (own / source).read_text() == "original\n"
            assert (own / place).read_text() == ("original\n" if place == source else "placeholder\n")
        assert (own / "work" / "spare").read_text() == "planted"
    finally:
        sessions.remove()


SCREEN = textwrap.dedent(
    """
    import json, os, socket, sys
    sys.path.insert(0, sys.argv[1])
    import probe
    base, screen = sys.argv[2:4]

    def attach():
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(screen)
            client.sendall(b"GET / HTTP/1.1\\r\\nUpgrade: websocket\\r\\nSec-WebSocket-Key: a2V5\\r\\n\\r\\n")
            return client.recv(12).decode()

    tries = {
        "attach": attach,
        "own_state": lambda: probe._write(f"{base}/terminal/state.json"),
        "own_config": lambda: probe._write(f"{base}/terminal/config.toml"),
        "workspace": lambda: probe._write(f"{base}/work/notes.md"),
        "home": lambda: probe._write(f"{base}/home/notes.md"),
        "program_state": lambda: probe._write(f"{base}/codex/state.json"),
        "platform": lambda: probe._connect("127.0.0.1", 7700),
        "internet": lambda: probe._connect("1.1.1.1", 443),
    }
    out = {name: probe.observe(check) for name, check in tries.items()}
    out["env"] = sorted(os.environ)
    print(json.dumps(out))
    """
)
BOUNDS = textwrap.dedent(
    """
    cgroup = open("/proc/self/cgroup").read().strip().split("::", 1)[1]
    print(*(open(f"/sys/fs/cgroup{cgroup}/{name}").read().strip() for name in ("memory.max", "pids.max")))
    """
)
"""The bounds of the unit as the kernel holds them. Landlock hides the control groups from the client as from a session,
so they are read without that layer, as `test_unit_properties_take_effect` reads those of a session's unit."""


class Silent:
    """A program that says nothing, and a session that takes nothing: what the endpoint needs to answer an upgrade."""

    def write(self, data: bytes) -> None: ...

    def read(self, size: int, timeout: float) -> bytes:
        return b""

    def close(self) -> None: ...

    def submit(self, typed: codex_terminal.Typed) -> bool:
        return False

    def interrupt(self) -> bool:
        return False

    def opened(self) -> None: ...

    def initialized(self) -> None: ...

    def recorded(self) -> bool:
        return False


@pytest.fixture
def shown(guest: Guest) -> Iterator[unit.SessionSpec]:
    """A session of the second program whose terminal client can start: its socket is the guest's own endpoint, opened
    under the umask of the control service (``UMask=0077``), and no test sets a mode here."""
    sessions = ThrowawaySessions("codex")
    opened: list[codex_terminal.Endpoint] = []
    try:
        sessions.create()
        entry = pwd.getpwnam(sessions.user)
        home = Path(unit.terminal_home(sessions.own))
        home.mkdir()
        os.chown(home, entry.pw_uid, entry.pw_gid)
        (home / unit.CODEX_CONFIG_TARGET).touch()
        Path(unit.terminal_config_source(sessions.own)).write_text("")
        silent = Silent()
        place = unit.terminal_socket(sessions.own)
        opened.append(codex_terminal.Endpoint(place, entry.pw_uid, codex_terminal.Tap(silent), silent))
        before = os.umask(0o077)
        try:
            opened[0].open()
        finally:
            os.umask(before)
        spec = unit.SessionSpec(
            session_id=sessions.own,
            token="T" * 43,
            python=guest.python,
            lib_dynload=guest.lib_dynload,
            exec_paths=guest.exec_paths,
            agent="codex",
            codex=guest.claude,
            launcher=str(LAUNCHER),
        )
        yield replace(spec, terminal=True)
    finally:
        for endpoint in opened:
            endpoint.close()
        shutil.rmtree(unit.terminal_sockets(sessions.own), ignore_errors=True)
        sessions.remove()


def test_the_second_programs_terminal_client_reaches_its_socket_and_nothing_else(
    shown: unit.SessionSpec, guest: Guest
) -> None:
    """ADR-544 "Both agent programs": the terminal client runs in a unit of its own as the session's user. It reaches
    the session over the one socket of its directory; it has no network, no token, and writes only its own state."""
    base, place = f"/srv/sessions/{shown.session_id}", unit.terminal_socket(shown.session_id)
    program = [guest.python, "-I", "-c", SCREEN, str(Path(shown.launcher).parent), base, place]
    command = unit.launcher_command(shown, program, extra_exec=[guest.python], extra_ro=[str(SANDBOX_DIR)])
    result = run_unit(unit.systemd_run(shown, command, unit_name=f"agent-unit-test-{uuid.uuid4().hex}", mode="pipe"))
    assert result.returncode == 0, result.stderr
    seen = json.loads(result.stdout)
    assert (seen["attach"], seen["own_state"]) == ("HTTP/1.1 101", "ok")
    for name in ("own_config", "workspace", "home", "program_state"):
        assert seen[name] in ("errno:EACCES", "errno:EROFS"), (name, seen[name])
    for name in ("platform", "internet"):
        assert seen[name].startswith("errno:"), (name, seen[name])  # not even a socket of that family
    assert set(seen["env"]) - SYSTEMD_ENV == {key for key, _ in unit.environment(shown)}
    command = [guest.python, "-I", "-c", BOUNDS]
    result = run_unit(unit.systemd_run(shown, command, unit_name=f"agent-unit-test-{uuid.uuid4().hex}", mode="pipe"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [str(512 * 1024**2), "64"]


@pytest.mark.parametrize("launcher", [False, True], ids=["mounts alone", "with Landlock"])
def test_the_terminal_client_of_a_session_shown_under_another_name_keeps_its_configuration_read_only(
    shown: unit.SessionSpec, guest: Guest, third: Path, launcher: bool
) -> None:
    """The terminal client's unit of a restored session: its state directory has both names too, its configuration is
    read-only under each, and the session the shown name belongs to stays invisible."""
    own, config = Path(unit.session_dir(shown.session_id)), f"{unit.TERMINAL_DIR}/{unit.CODEX_CONFIG_TARGET}"
    seen = Path(unit.session_dir(str(uuid.uuid4())))
    source = Path(unit.terminal_config_source(shown.session_id))
    try:
        open_to_everybody(seen)
        for path, text in ((own / config, "placeholder\n"), (source, "original\n")):
            path.write_text(text)
            path.chmod(0o644)
        spec = replace(shown, shown_as=seen.name)
        script = [guest.python, "-I", "-c", SCREEN_NAMES, str(SANDBOX_DIR), str(own), str(seen), str(third), config]
        command = (
            unit.launcher_command(spec, script, extra_exec=[guest.python], extra_ro=[str(SANDBOX_DIR)])
            if launcher
            else script
        )
        result = run_unit(unit.systemd_run(spec, command, unit_name=f"agent-unit-test-{uuid.uuid4().hex}", mode="pipe"))
        assert result.returncode == 0, result.stderr
        found = json.loads(result.stdout)
        assert found["home"] == f"{seen}/{unit.TERMINAL_DIR}"
        assert found["present"] == [True, True, False]
        assert found["state"] == ["ok", "by own", "ok", "by seen"]
        if launcher:  # the session directory is the unit's own; only Landlock keeps the client to its state
            assert found["workspace"] == ["errno:EACCES", "errno:EACCES"]
        assert found["foreign"] == ["errno:ENOENT"] * 3
        assert_read_only(spec, found["protected"], 1)
        assert (source.read_text(), (own / config).read_text()) == ("original\n", "placeholder\n")
        assert untouched(seen)
        assert untouched(third)
    finally:
        shutil.rmtree(seen, ignore_errors=True)


@pytest.mark.parametrize("end", [["stop"], ["kill", "--signal=KILL"]], ids=["stopped", "killed"])
def test_a_terminal_client_whose_session_ends_reports_success_and_the_session_no_longer_runs(
    shown: unit.SessionSpec, guest: Guest, end: list[str]
) -> None:
    """systemd ends the client with its session's unit (``BindsTo``), and ``systemd-run`` then returns 0, as for a
    person who left. The guest tells the two apart by the session's unit (``System.unit_active``), which is not active
    any more when the client has ended."""
    system = LinuxSystem()
    session = unit.UNIT_PREFIX + shown.session_id
    client = f"agent-unit-test-{uuid.uuid4().hex}"
    waits = [guest.python, "-I", "-c", "print('ready', flush=True); import time; time.sleep(600)"]
    bound = [part for part in unit.terminal_command(shown, shown.session_id) if part.startswith(("BindsTo=", "After="))]
    assert f"BindsTo={session}.service" in bound
    command = unit.launcher_command(shown, waits, extra_exec=[guest.python])
    argv = unit.systemd_run(shown, command, unit_name=client, mode="pipe", extra_properties=bound)
    started = run_unit(["systemd-run", f"--unit={session}", "--collect", "--quiet", "/usr/bin/sleep", "600"])
    assert started.returncode == 0, started.stderr
    try:
        with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True) as running:
            assert running.stdout is not None
            assert running.stdout.readline() == "ready\n"
            assert system.unit_active(session)
            assert run_unit(["systemctl", *end, session]).returncode == 0
            assert running.wait(60) == 0
        assert not system.unit_active(session)
    finally:
        run_unit(["systemctl", "stop", client, session])


def test_residual_risk_the_loader_can_start_python_inside_the_unit(spec: unit.SessionSpec, guest: Guest) -> None:
    """05 section 4.3 needs the interpreter in ExecPaths for the launcher, and Landlock cannot refuse the mapping:
    `ld.so python3` still runs, under the same Landlock, network and unit restrictions as Claude itself
    (decisions SBX-02 no. 25). This test pins the behaviour so that a fix (static launcher) is noticed."""
    sandbox_dir = Path(spec.launcher).parent
    session = [*unit.launcher_args(spec), "--", spec.claude]
    script = textwrap.dedent(
        f"""
        import importlib.util, subprocess, sys
        loader = importlib.util.spec_from_file_location("ll", {str(sandbox_dir / "landlock.py")!r})
        ll = importlib.util.module_from_spec(loader)
        sys.modules["ll"] = ll
        loader.loader.exec_module(ll)
        kernel = ll.Kernel()
        ll.apply(ll.plan(ll.parse_args({session!r}), kernel.abi()), kernel)
        try:
            subprocess.run([{guest.python!r}, "-c", "pass"])
        except PermissionError:
            print("exec refused")
        subprocess.run([{guest.interpreter!r}, {guest.python!r}, "-I", "-c", "print('mapped')"])
        """
    )
    direct = [guest.python, "-I", "-c", script]
    result = run_unit(unit.systemd_run(spec, direct, unit_name=f"agent-unit-test-{uuid.uuid4().hex}", mode="pipe"))
    assert result.returncode == 0, result.stderr
    assert sorted(result.stdout.splitlines()) == ["exec refused", "mapped"]


def test_session_command_runs_claude_inside_the_launcher(spec: unit.SessionSpec) -> None:
    command = unit.launcher_command(spec, [spec.claude, "hello", "world"])
    result = run_unit(unit.systemd_run(spec, command, unit_name=f"agent-unit-test-{uuid.uuid4().hex}", mode="pipe"))
    assert (result.returncode, result.stdout) == (0, "hello world\n"), result.stderr


def test_build_runs_with_a_pty_like_in_the_tmux_window(spec: unit.SessionSpec) -> None:
    argv = unit.build(spec, ["from", "the", "pty"])
    # The input stays open, as in the tmux window. With the runner's stdin (/dev/null in the gates) `script` reads EOF
    # at once and writes it into the pty while `systemd-run --pty` is still starting; now and then systemd-run then
    # never ends (only "^@" in the output; HOT-15).
    reading, writing = os.pipe()
    try:
        result = subprocess.run(
            ["script", "-qec", shlex.join(argv), "/dev/null"],
            stdin=reading,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        os.close(reading)
        os.close(writing)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "from the pty" in result.stdout


def test_launcher_failure_ends_the_unit_with_126(spec: unit.SessionSpec) -> None:
    command = unit.launcher_command(spec, ["/usr/bin/true"])
    result = run_unit(unit.systemd_run(spec, command, unit_name=f"agent-unit-test-{uuid.uuid4().hex}", mode="pipe"))
    assert result.returncode == 126
    assert "is not an --exec file" in result.stderr
