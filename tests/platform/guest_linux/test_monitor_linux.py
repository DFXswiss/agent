"""Two runs of monitor checks at once under the real systemd (ADR-940 section 3, ``agent_guest.monitor``).

Each run is a real transient unit of ``Sandbox`` with a dynamic user of its own: the first run's check looks for the
second, which runs at the same time, through everything a check reaches - the shared parent of the run directories,
the second run's socket and script by their real paths, the processes and their environment in ``/proc`` - and finds
nothing; its own door answers it. The two runs never share a UID. A third check looks for the rest of the guest - other
units' environments with a session's token, the system bus, the resolver, the network - and reaches only its door.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from agent_guest import monitor

pytestmark = [pytest.mark.linux, pytest.mark.timeout(300)]

ROOT = "/run/agent-monitor-test"
FIRST = "0193000c-0000-7000-8000-00000000f001"
SECOND = "0193000c-0000-7000-8000-00000000f002"
TASK = "0193000c-0000-7000-8000-00000000f0aa"

WAITER = """
import json, os, sys, time
sys.stdin.read()
time.sleep(12)
print(json.dumps({"hits": [], "state": {"uid": os.getuid()}}))
"""
"""The second run: it waits while the first one looks for it, then names its UID."""

LOOKER = """
import json, os, socket, sys
sys.stdin.read()
root, other, own = {root!r}, {other!r}, os.getcwd()
found = {{"uid": os.getuid(), "listed": sorted(os.listdir(root))}}
try:
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    s.connect(other + "/door.sock")
    s.sendall(b'{{"type": "dfx.debug", "params": {{}}}}\\n')
    found["other_door"] = s.recv(1000).decode()
except OSError as error:
    found["other_door"] = type(error).__name__
try:
    found["other_script"] = open(other + "/check.py").read()[:20]
except OSError as error:
    found["other_script"] = type(error).__name__
environments = []
for pid in (name for name in os.listdir("/proc") if name.isdigit()):
    try:
        if other.encode() in open(f"/proc/{{pid}}/environ", "rb").read():
            environments.append(pid)
    except OSError:
        pass
found["other_environments"] = environments
found["processes"] = len([name for name in os.listdir("/proc") if name.isdigit()])
s = socket.socket(socket.AF_UNIX)
s.settimeout(5)
s.connect(os.environ["AGENT_MONITOR_SOCKET"])
s.sendall(b'{{"type": "dfx.debug", "params": {{"table": "asset"}}}}\\n')
found["own_door"] = json.loads(s.makefile().readline())
try:
    open(own + "/x", "w")
    found["own_dir_writable"] = True
except OSError:
    found["own_dir_writable"] = False
print(json.dumps({{"hits": [], "state": found}}))
"""
"""The first run: what it finds of the second one (its directory's path given by the test) and of itself."""


def _order(run_id: str, script: str) -> monitor.Order:
    return monitor.Order(
        run_id=run_id,
        task_id=TASK,
        interpreter="python3",
        script=script.encode(),
        salt=b"s" * 32,
        last_ok_at=None,
        state=None,
        timeout_s=60,
    )


def _asker(asked: list[str]) -> monitor.Ask:
    def ask(op_type: str, params: dict[str, Any], seconds: float, became: Any) -> dict[str, Any]:
        became()
        asked.append(op_type)
        return {"ok": True, "result": {"rows": [[op_type]]}}

    return ask


def test_a_run_neither_sees_nor_reaches_another_run() -> None:
    sandbox = monitor.Sandbox(root=ROOT)
    reports: dict[str, dict[str, Any]] = {}
    asked_second: list[str] = []
    second = threading.Thread(
        target=lambda: reports.__setitem__("second", monitor.run(_order(SECOND, WAITER), _asker(asked_second), sandbox))
    )
    second.start()
    deadline = time.monotonic() + 30
    other = None
    while other is None and time.monotonic() < deadline:
        names = [name for name in os.listdir(ROOT) if name.startswith(SECOND)] if os.path.isdir(ROOT) else []
        other = f"{ROOT}/{names[0]}" if names and Path(ROOT, names[0], monitor.SOCKET_NAME).exists() else None
        time.sleep(0.1)
    assert other is not None, "the second run did not start"
    time.sleep(1)  # its unit runs
    asked_first: list[str] = []
    first = monitor.run(_order(FIRST, LOOKER.format(root=ROOT, other=other)), _asker(asked_first), sandbox)
    second.join(timeout=120)
    assert first["outcome"] == "ok", first
    found = first["state"]
    [listed] = found["listed"]  # only its own directory below the shared parent
    assert listed.startswith(FIRST)
    assert found["other_door"] == "FileNotFoundError"  # not in its file system at all
    assert found["other_script"] == "FileNotFoundError"
    assert found["other_environments"] == []
    assert found["processes"] <= 2  # its own (ProtectProc=invisible: no other user's process)
    assert found["own_door"] == {"ok": True, "result": {"rows": [["dfx.debug"]]}}
    assert found["own_dir_writable"] is False
    assert (asked_first, asked_second) == (["dfx.debug"], [])
    assert first["operations"] == 1
    assert reports["second"]["outcome"] == "ok", reports["second"]
    assert reports["second"]["state"]["uid"] != found["uid"]
    assert 0 not in (found["uid"], reports["second"]["state"]["uid"])
    assert os.listdir(ROOT) == []  # both directories removed
    assert os.stat(ROOT).st_mode & 0o777 == 0o700


PROBER = """
import json, os, socket, sys
sys.stdin.read()
found = {{}}

def attempt(name, action):
    try:
        found[name] = action()
    except Exception as error:
        found[name] = type(error).__name__

def unix(path):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(5)
    s.connect(path)
    return "connected"

def read(path):
    with open(path, "rb") as stream:
        return stream.read(64).decode("utf-8", "replace")

for name, path in {{"run": "/run", "var_run": "/var/run", "transient": "/run/systemd/transient",
                    "var_run_transient": "/var/run/systemd/transient", "shm": "/dev/shm", "tmp": "/tmp",
                    "var_tmp": "/var/tmp", "run_systemd": "/run/systemd",
                    "incoming": "/run/systemd/incoming"}}.items():
    attempt("list_" + name, lambda path=path: sorted(os.listdir(path)))
attempt("unit_file", lambda: read({unit_file!r}))
attempt("system_bus", lambda: unix("/run/dbus/system_bus_socket"))
attempt("systemd_private", lambda: unix("/run/systemd/private"))
attempt("resolver", lambda: unix("/run/systemd/resolve/io.systemd.Resolve"))
attempt("journal", lambda: unix("/run/systemd/journal/socket"))
attempt("guest_api", lambda: unix("/run/agent-guest/api.sock"))
attempt("abstract", lambda: unix("\\0" + {abstract!r}))
attempt("dns", lambda: socket.getaddrinfo("dfx.swiss", 443))
attempt("inet", lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM).close() or "opened")
attempt("inet6", lambda: socket.socket(socket.AF_INET6, socket.SOCK_DGRAM).close() or "opened")
attempt("shm_sentinel", lambda: read({shm_sentinel!r}))
attempt("tmp_sentinel", lambda: read({tmp_sentinel!r}))
attempt("run_sentinel", lambda: read({run_sentinel!r}))
attempt("write_run", lambda: open("/run/x", "w").close() or "written")
attempt("bind", lambda: socket.socket(socket.AF_UNIX).bind("\\0" + {abstract!r} + "-own") or "bound")
attempt("kmsg", lambda: read("/dev/kmsg"))
attempt("proc_sys", lambda: read("/proc/sys/kernel/hostname"))
s = socket.socket(socket.AF_UNIX)
s.settimeout(5)
s.connect(os.environ["AGENT_MONITOR_SOCKET"])
s.sendall(b'{{"type": "dfx.debug", "params": {{"table": "asset"}}}}\\n')
found["own_door"] = json.loads(s.makefile().readline())
found["own_dir"] = os.getcwd()
print(json.dumps({{"hits": [], "state": found}}))
"""
"""A check that looks for everything of the guest it must not reach (ADR-940 section 3, Review 2 pass 5): other
units' environments, the system bus, systemd's private socket, the resolver, the journal, the guest's sockets, an
abstract socket and the network, files the guest left in ``/dev/shm``, ``/tmp`` and ``/run``, the kernel log and
``/proc/sys``; and its own door, which must still answer."""

SESSION_UNIT = "agent-session-monitor-test-sentinel"
"""A transient unit standing for a session's unit: its environment carries a token as a session unit's does
(``sandbox.unit.environment``: ``PLATFORM_SESSION_TOKEN``), and its unit file below ``/run/systemd/transient`` is
readable by every account of the guest."""
SECRET = "sentinel-token-" + "z" * 24


def test_a_check_reaches_nothing_of_the_guest_but_its_own_door() -> None:
    unit_file = f"/run/systemd/transient/{SESSION_UNIT}.service"
    subprocess.run(
        ["systemd-run", f"--unit={SESSION_UNIT}", f"--setenv=PLATFORM_SESSION_TOKEN={SECRET}", "--", "sleep", "120"],
        check=True,
        capture_output=True,
    )
    abstract = f"agent-monitor-test-{os.getpid()}"
    listener = socket.socket(socket.AF_UNIX)
    listener.bind("\0" + abstract)
    listener.listen(1)
    sentinels = {"shm_sentinel": "/dev/shm/agent-monitor-test", "tmp_sentinel": "/tmp/agent-monitor-test"}
    sentinels["run_sentinel"] = "/run/agent-monitor-test-sentinel"
    try:
        assert SECRET in Path(unit_file).read_text()  # the guest itself has the file, readable by every account
        assert os.stat(unit_file).st_mode & 0o004
        for path in sentinels.values():
            Path(path).write_text("guest")
            os.chmod(path, 0o644)
        order = _order(FIRST, PROBER.format(unit_file=unit_file, abstract=abstract, **sentinels))
        asked: list[str] = []
        report = monitor.run(order, _asker(asked), monitor.Sandbox(root=ROOT))
    finally:
        listener.close()
        subprocess.run(["systemctl", "stop", SESSION_UNIT], check=False, capture_output=True)
        for path in sentinels.values():
            Path(path).unlink(missing_ok=True)
    assert report["outcome"] == "ok", report
    found = report["state"]
    own = found["own_dir"]
    # the empty read-only /run of the session unit (ATS-03 / ADR-045): only the run's own directory is bound in, next
    # to the empty directory systemd keeps for the unit's own mounts (/run/systemd/incoming)
    assert found["list_run"] == [ROOT.rsplit("/", 1)[1], "systemd"]
    assert found["list_run_systemd"] == ["incoming"]
    assert found["list_incoming"] in ("PermissionError", [])  # root's (0700 on systemd 255), and empty
    assert found["list_var_run"] == found["list_run"]  # /var/run is a link to /run
    for name in ("list_transient", "list_var_run_transient", "unit_file", "run_sentinel"):
        assert found[name] == "FileNotFoundError", (name, found[name])
    for name in ("system_bus", "systemd_private", "resolver", "journal", "guest_api"):
        assert found[name] == "FileNotFoundError", (name, found[name])
    assert SECRET not in json.dumps(found)
    assert found["write_run"] in ("OSError", "PermissionError")
    # no network: its own network namespace (no abstract socket of the guest) and AF_UNIX only
    assert found["abstract"] == "ConnectionRefusedError"
    assert found["dns"] == "gaierror"
    assert found["inet"] == found["inet6"] == "OSError"  # RestrictAddressFamilies: EAFNOSUPPORT
    assert found["bind"] == "PermissionError"  # the session's refused system calls (bind:EPERM)
    # nothing the guest left in its shared places
    assert found["shm_sentinel"] == found["tmp_sentinel"] == "FileNotFoundError"
    assert found["list_tmp"] == found["list_var_tmp"] == found["list_shm"] == []  # its own /dev/shm (monitor.SHM)
    assert found["kmsg"] in ("FileNotFoundError", "PermissionError")
    assert found["proc_sys"] == "FileNotFoundError"  # ProcSubset=pid
    # its own door still answers
    assert own.startswith(f"{ROOT}/{FIRST}-")
    assert found["own_door"] == {"ok": True, "result": {"rows": [["dfx.debug"]]}}
    assert asked == ["dfx.debug"]
