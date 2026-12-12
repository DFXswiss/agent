"""Two runs of monitor checks at once under the real systemd (ADR-940 section 3, ``agent_guest.monitor``).

Each run is a real transient unit of ``Sandbox`` with a dynamic user of its own: the first run's check looks for the
second, which runs at the same time, through everything a check reaches - the shared parent of the run directories,
the second run's socket and script by their real paths, the processes and their environment in ``/proc`` - and finds
nothing; its own door answers it. The two runs never share a UID.
"""

from __future__ import annotations

import os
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
