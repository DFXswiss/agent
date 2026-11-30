"""The screen of a dedicated Mac for its owner (ADR-112 section 4, the VNC block of ADR-106).

`MacScreen` has the shape of ADR-106's `Screen` (`start(password)`, `connect()`, `stop()`): `start` switches the box's
own Screen Sharing on for the allocation's account with a one-time VNC password (`agent-mac screen-start`, the password
on stdin, never in an argument or a log), `connect` joins one viewer's stream with the box's loopback port 5900 over
the runner's SSH connection (`/usr/bin/nc 127.0.0.1 5900` on the box), `stop` switches it off again. Who may take the
screen over (only the task owner's own identity, never an agent), the tunnel and its encryption are ADR-106's; the
offer under the kind `mac` and the `mac_id` is registered there once that block is on `develop`.
"""

from __future__ import annotations

import json
import string
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from agent_runner.mac.box import HELPER, MacError
from agent_runner.workvm.jobs import ShellResult

PASSWORD_LENGTH = 8
ALPHABET = frozenset(string.ascii_letters + string.digits)
START_TIMEOUT = 60.0
STOP_TIMEOUT = 30.0
ANSWER_LIMIT = 4096
VNC_PORT = 5900


@dataclass
class Local:
    """The local end of one viewer's connection (the shape of ADR-106's `Local`)."""

    reader: Any
    writer: Any
    process: Any


Shell = Callable[..., Awaitable[ShellResult]]
Spawn = Callable[[Sequence[str]], Awaitable[Any]]


class MacScreen:
    """The screen of one box: `shell` runs one argv on it, `argv` wraps an argv into the SSH call, `spawn` starts a
    long-lived local process with stdin and stdout pipes."""

    def __init__(self, shell: Shell, argv: Callable[[Sequence[str]], list[str]], spawn: Spawn) -> None:
        self.shell = shell
        self.argv = argv
        self.spawn = spawn

    async def start(self, password: str) -> None:
        if len(password) != PASSWORD_LENGTH or not set(password) <= ALPHABET:
            raise ValueError("password form")
        result = await self.shell(
            ["sudo", "-n", HELPER, "screen-start"],
            stdin=(password + "\n").encode(),
            timeout=START_TIMEOUT,
            limit=ANSWER_LIMIT,
        )
        if result.returncode != 0 or result.truncated or _answer(result.stdout) != {"ok": True}:
            raise MacError("mac_screen_failed")

    async def connect(self) -> Local:
        process = await self.spawn(self.argv(["/usr/bin/nc", "127.0.0.1", str(VNC_PORT)]))
        return Local(process.stdout, process.stdin, process)

    async def stop(self) -> None:
        await self.shell(["sudo", "-n", HELPER, "screen-stop"], stdin=None, timeout=STOP_TIMEOUT, limit=ANSWER_LIMIT)


def _answer(stdout: bytes) -> object:
    try:
        return json.loads(stdout.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
