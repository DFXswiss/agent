"""The helper of a monitor's check (ADR-940 section 2); standard library only, on the ``PYTHONPATH`` of every run.

A check in Python reads its input, asks the platform through the door and prints its output::

    import agent_monitor

    run = agent_monitor.read_input()
    rows = agent_monitor.dfx_debug(table="buy_crypto", select=[...], limit=10)
    lines = agent_monitor.loki_query(query='{app="api"} |= "error"', since_minutes=5)
    agent_monitor.emit([{"key": "buy-1", "severity": "warn", "text": "hangs"}], state={"seen": 3})

``request(type, params)`` sends one request on the socket of ``AGENT_MONITOR_SOCKET`` and returns the operation's
result; a refusal raises ``Refused`` with the code and message the session would get (``rights_denied`` for any type
but ``dfx.debug`` and ``loki.query``).
"""

from __future__ import annotations

import json
import os
import socket
import sys
from typing import Any, TextIO

SOCKET_ENV = "AGENT_MONITOR_SOCKET"


class Refused(Exception):
    """The platform refused a request of the check."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def read_input(stream: TextIO | None = None) -> dict[str, Any]:
    """The run's input: ``{run_id, task_id, started_at, last_ok_at, state}``."""
    value: dict[str, Any] = json.load(stream or sys.stdin)
    return value


def request(op_type: str, params: dict[str, Any], path: str | None = None) -> Any:
    """The result of one operation (module docstring)."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.connect(path or os.environ[SOCKET_ENV])
        with connection.makefile("rwb") as stream:
            stream.write(json.dumps({"type": op_type, "params": params}).encode("utf-8") + b"\n")
            stream.flush()
            answer = json.loads(stream.readline())
    if answer.get("ok") is True:
        return answer.get("result")
    raise Refused(str(answer.get("code")), str(answer.get("message")))


def dfx_debug(**query: Any) -> Any:
    """``dfx.debug`` with the query DTO of the dfx-debug CLI."""
    return request("dfx.debug", query)


def loki_query(**params: Any) -> Any:
    """``loki.query`` with its parameters."""
    return request("loki.query", params)


def emit(hits: list[dict[str, Any]], state: Any = None, note: str | None = None, stream: TextIO | None = None) -> None:
    """Print the run's output: the hits, the state for the next run and a note."""
    output: dict[str, Any] = {"hits": hits}
    if state is not None:
        output["state"] = state
    if note is not None:
        output["note"] = note
    (stream or sys.stdout).write(json.dumps(output) + "\n")
