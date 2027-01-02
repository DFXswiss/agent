"""Fixtures of the Linux-only guest tests (marker `linux`, docs/platform/spec/07-testing.md section 1).

They run as root on a Linux kernel with Landlock ABI >= 4 and systemd: in the `guest-ci` Lima VM
(`make platform-ci-linux`) or in the GitHub `ubuntu-24.04` job. A missing prerequisite fails, it never skips.

The fixtures provide what the golden image provides in production: a stand-in for the Claude binary, the exec
paths of `build.json` (computed with `ldd` like the golden build), `/srv/sessions` as a `noexec` mount, the guest
directories hidden from sessions, a listener on the platform port 7700, the egress rules of 05-runner.md
section 4.3 (a test copy of the nftables table under its own name) and the image's `vm.memfd_noexec`, masked
socket services and systemd manager environment.
"""

from __future__ import annotations

import contextlib
import os
import platform
import re
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

import agent_guest
from agent_guest.sandbox import unit
from agent_guest.sandbox.selftest import ThrowawaySessions
from tests.platform.guest_linux import realguest
from tests.platform.guest_linux.listener import LISTENER

SRC = Path(agent_guest.__file__).resolve().parents[1]
# Never /opt/claude or /opt/agent-guest: a guest-ci VM cloned from a golden image has the real files there.
TEST_ROOT = Path("/opt/agent-test")
CLAUDE_STUB = TEST_ROOT / "claude"
# Session units cannot read a checkout below /home (ProtectHome=yes, the GitHub runner's case): they run copies of
# the two standalone scripts. The in-process tests import the checkout itself (that is what coverage measures).
SANDBOX_DIR = TEST_ROOT / "sandbox"
LAUNCHER = SANDBOX_DIR / "landlock.py"
PROBE = SANDBOX_DIR / "probe.py"
MEMFD_NOEXEC = "/proc/sys/vm/memfd_noexec"
# The services the golden image masks or purges (images/provision/10-slim.sh) that listen on an abstract unix socket
# (iscsid, multipathd) or start a root service through a socket a session can connect to (lxd-installer, snapd and
# the units of its snaps: the LXD snap listens on an abstract socket once a connection activated it).
IMAGE_MASKED_UNITS = (
    "iscsid.socket",
    "iscsid.service",
    "multipathd.socket",
    "multipathd.service",
    "lxd-installer.socket",
    "lxd-installer.service",
    "snapd.socket",
    "snapd.service",
    "snapd.seeded.service",
)
SNAP_UNITS = "snap.*"
# systemd's manager environment on the golden image (`systemctl show-environment`): every service, a session unit
# too, gets it. A host may set more for all services (GitHub's runners: `SGX_AESM_ADDR`, by `DefaultEnvironment=`,
# `systemctl set-environment` or a system environment generator), which the session units would then carry.
MANAGER_ENV = ("LANG", "PATH")
MANAGER_RESET = Path("/etc/systemd/system.conf.d/zzzz-agent-guest-tests.conf")
# The directories of the system environment generators, the first one with an executable file or a mask of a name
# winning for it (systemd.environment-generator(7)): a generator is masked by a link to /dev/null of its name in the
# first.
ENV_GENERATOR_DIRS = (
    Path("/run/systemd/system-environment-generators"),
    Path("/etc/systemd/system-environment-generators"),
    Path("/usr/local/lib/systemd/system-environment-generators"),
    Path("/usr/lib/systemd/system-environment-generators"),
)
GENERATOR_TIMEOUT_S = 10
NFT_TABLE = "agent_sessions_test"
NFT_RULES = f"""
table inet {NFT_TABLE} {{
  chain out {{
    type filter hook output priority 0; policy accept;
    meta skuid 20000-29999 oif lo tcp dport 7700 accept
    meta skuid 20000-29999 ct state established,related accept
    meta skuid 20000-29999 counter drop
  }}
}}
"""


@dataclass(frozen=True)
class Guest:
    python: str
    lib_dynload: str
    exec_paths: tuple[str, ...]
    claude: str
    interpreter: str


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    """A run of the bridge's probe ends with the line that says whether it ran on a real guest (`realguest`)."""
    reports = [report for found in terminalreporter.stats.values() for report in found]
    if any("test_bridge_linux" in str(getattr(report, "nodeid", "")) for report in reports):
        terminalreporter.write_line(realguest.verdict())


@pytest.fixture(scope="session", autouse=True)
def linux_root() -> None:
    if platform.system() != "Linux" or os.geteuid() != 0:
        pytest.fail("the Linux-only guest tests need Linux and root (make platform-ci-linux)")
    if shutil.which("systemd-run") is None or shutil.which("nft") is None:
        pytest.fail("systemd-run and nft are required")


def ldd_paths(*files: str) -> list[str]:
    """Resolved shared objects of the files (the golden build's `exec_libs` computation, 05 section 3.1)."""
    found: set[str] = set()
    for path in files:
        out = subprocess.run(["ldd", path], capture_output=True, text=True, check=True).stdout
        for match in re.findall(r"(/\S+\.so[^\s]*)", out):
            found.add(os.path.realpath(match))
    return sorted(found)


@pytest.fixture(scope="session")
def guest() -> Guest:
    python, lib_dynload = unit.interpreter_paths("/usr/bin/python3")
    SANDBOX_DIR.mkdir(mode=0o755, parents=True, exist_ok=True)
    for script in (LAUNCHER, PROBE):
        shutil.copyfile(SRC / "agent_guest" / "sandbox" / script.name, script)
        script.chmod(0o644)
    shutil.copyfile("/usr/bin/echo", CLAUDE_STUB)
    CLAUDE_STUB.chmod(0o755)
    ctypes_so = next(Path(lib_dynload).glob("_ctypes.cpython-*.so"))
    exec_paths = ldd_paths(str(CLAUDE_STUB), python, str(ctypes_so))
    interpreter = next(path for path in exec_paths if "/ld-linux" in path)
    return Guest(python, lib_dynload, tuple(exec_paths), str(CLAUDE_STUB), interpreter)


def _services_last(name: str) -> tuple[bool, str]:
    return (not name.endswith(".socket"), name)


def _foreign_manager_env() -> list[str]:
    """The names in systemd's manager environment that the golden image does not have (`MANAGER_ENV`)."""
    shown = subprocess.run(["systemctl", "show-environment"], capture_output=True, text=True, check=True)
    names = (line.split("=", 1)[0] for line in shown.stdout.splitlines() if "=" in line)
    return sorted(name for name in names if name not in MANAGER_ENV)


def _generators_setting(names: list[str]) -> list[str]:
    """The names of the system environment generators in effect (`ENV_GENERATOR_DIRS`) whose output sets one of
    `names`. As systemd does, a name is taken by the first directory that holds an executable file or a mask of it (a
    link to /dev/null or an empty file, which runs nothing); a file that is not executable is skipped and hides
    nothing, and one that cannot be started runs nothing. Each runs as systemd runs it, with stdin from /dev/null and
    a time limit (`GENERATOR_TIMEOUT_S`): one that hangs fails the run naming it."""
    effective: dict[str, Path | None] = {}
    for directory in ENV_GENERATOR_DIRS:
        if directory.is_dir():
            for path in sorted(directory.iterdir()):
                if path.name in effective:
                    continue
                if os.path.realpath(path) == os.devnull or (path.is_file() and path.stat().st_size == 0):
                    effective[path.name] = None
                elif path.is_file() and os.access(path, os.X_OK):
                    effective[path.name] = path
    setting = []
    for name, generator in sorted(effective.items()):
        if generator is None:
            continue
        try:
            out = subprocess.run(
                [str(generator)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                check=False,
                timeout=GENERATOR_TIMEOUT_S,
            ).stdout
        except OSError:  # no interpreter or not an executable format: systemd cannot run it either
            continue
        if any(line.split("=", 1)[0].strip() in names for line in out.splitlines() if "=" in line):
            setting.append(name)
    return setting


def _mask_generators(names: list[str]) -> None:
    """Masks the system environment generators `names` for this boot (a link to /dev/null in the first directory)."""
    masks = ENV_GENERATOR_DIRS[0]
    masks.mkdir(parents=True, exist_ok=True)
    for name in names:
        mask = masks / name
        if mask.is_symlink() or mask.exists():
            mask.unlink()
        mask.symlink_to(os.devnull)


def _clear_manager_env() -> None:
    """Gives systemd the golden image's manager environment: a name set with `systemctl set-environment` goes with
    `unset-environment`; one of `DefaultEnvironment=`, which `unset-environment` keeps, goes with a drop-in that
    empties that list (`MANAGER_RESET`, read after the other drop-ins) and a re-execution of the manager; one a system
    environment generator emits, which both keep and every re-execution sets again, goes with a mask of that generator
    (`_generators_setting`, `_mask_generators`) and one more re-execution."""
    foreign = _foreign_manager_env()
    if foreign:
        subprocess.run(["systemctl", "unset-environment", *foreign], check=True)
    if _foreign_manager_env():
        MANAGER_RESET.parent.mkdir(parents=True, exist_ok=True)
        MANAGER_RESET.write_text("[Manager]\nDefaultEnvironment=\n")
        subprocess.run(["systemctl", "daemon-reexec"], check=True)
    left = _foreign_manager_env()
    generators = _generators_setting(left) if left else []
    if generators:
        _mask_generators(generators)
        subprocess.run(["systemctl", "daemon-reexec"], check=True)
        left = _foreign_manager_env()
    if left:
        pytest.fail(f"systemd's manager environment still holds {', '.join(left)}")


@pytest.fixture(scope="session", autouse=True)
def image_settings() -> None:
    """The golden image's settings the session units rely on (ADR-045, ATS-03), on every host the tests run on (the
    GitHub job and a guest-ci VM from template:ubuntu-24.04 have neither; on a guest-ci VM cloned from a golden image
    they are already set): no executable memfd (`vm.memfd_noexec = 2`,
    images/files/etc/sysctl.d/60-agent-guest.conf) and no root service a session unit could reach or start through a
    unix socket (`IMAGE_MASKED_UNITS`; images/provision/10-slim.sh masks or purges them), and systemd's manager
    environment of the image (`MANAGER_ENV`, `_clear_manager_env`). Kept after the run, as in the image: the tests run
    only on hosts used for nothing else (the guest-ci VM, kept for the next run, and the throw-away GitHub runner)."""
    Path(MEMFD_NOEXEC).write_text("2\n")
    _clear_manager_env()
    listed = subprocess.run(
        ["systemctl", "list-units", "--all", "--plain", "--no-legend", "--type=socket,service", SNAP_UNITS],
        capture_output=True,
        text=True,
        check=True,
    )
    snaps = sorted((line.split()[0] for line in listed.stdout.splitlines() if line.strip()), key=_services_last)
    units = (*IMAGE_MASKED_UNITS, *snaps)
    # Stopped first, then masked: a unit file in /etc/systemd/system (the snaps') cannot be masked, absent units can.
    # One unit per call (sockets before their services): an unknown name never keeps the others running.
    for name in units:
        subprocess.run(["systemctl", "stop", name], capture_output=True, check=False)
        subprocess.run(["systemctl", "mask", name], capture_output=True, check=False)
    for name in units:
        state = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True, check=False)
        if state.stdout.strip() in ("active", "activating", "reloading"):
            pytest.fail(f"{name} still runs after systemctl stop and mask")


@pytest.fixture(scope="session", autouse=True)
def sessions_mount() -> Iterator[None]:
    """`/srv/sessions` as its own `noexec,nosuid,nodev` mount (fstab bind mount of the golden image)."""
    root = Path(unit.SESSIONS_ROOT)
    root.mkdir(mode=0o755, parents=True, exist_ok=True)
    mounted = subprocess.run(["mountpoint", "-q", str(root)], check=False).returncode != 0
    if mounted:
        subprocess.run(["mount", "--bind", str(root), str(root)], check=True)
        subprocess.run(["mount", "-o", "remount,bind,noexec,nosuid,nodev", str(root)], check=True)
    yield
    if mounted:
        subprocess.run(["umount", str(root)], check=True)


@pytest.fixture(scope="session", autouse=True)
def guest_dirs() -> None:
    """Directories the session units hide or need (created by the golden image in production)."""
    secrets_dir = Path("/etc/agent-guest")
    secrets_dir.mkdir(mode=0o700, exist_ok=True)
    (secrets_dir / "control-token").write_text("test\n")
    Path(unit.HARNESS_DIR).mkdir(mode=0o711, parents=True, exist_ok=True)


@pytest.fixture(scope="session", autouse=True)
def platform_listener() -> Iterator[None]:
    """A TCP listener on 127.0.0.1:7700 standing in for agent-guest-api (left alone when one runs already). Stopped
    after the last test, also when a test started it again."""
    with contextlib.suppress(OSError):
        LISTENER.start()
    yield
    LISTENER.stop()


@pytest.fixture(scope="session", autouse=True)
def egress_rules() -> Iterator[None]:
    """The session part of the nftables table of 05 section 4.3 (SBX-01 ships the production file)."""
    subprocess.run(["nft", "-f", "-"], input=NFT_RULES, text=True, check=True)
    yield
    subprocess.run(["nft", "delete", "table", "inet", NFT_TABLE], check=True)


@pytest.fixture
def sessions() -> Iterator[ThrowawaySessions]:
    """A session (user, directories, harness) and a second "other" session; removed afterwards."""
    created = ThrowawaySessions()
    try:
        created.create()
        yield created
    finally:
        created.remove()


@pytest.fixture
def spec(guest: Guest, sessions: ThrowawaySessions) -> unit.SessionSpec:
    return unit.SessionSpec(
        session_id=sessions.own,
        token="T" * 43,
        python=guest.python,
        lib_dynload=guest.lib_dynload,
        exec_paths=guest.exec_paths,
        claude=guest.claude,
        launcher=str(LAUNCHER),
    )
