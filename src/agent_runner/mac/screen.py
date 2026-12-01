"""The screen of a dedicated Mac for its owner (ADR-325 section 4, the VNC block of ADR-106).

`MacScreen` is a `Screen` of ADR-106 (`start(password)`, `connect()`, `stop()`): `start` switches the box's own Screen
Sharing on for the allocation's account with the one-time VNC password (`agent-mac screen-start`, the password on stdin,
never in an argument or a log), `connect` joins one viewer's stream with the box's loopback port 5900 over the runner's
SSH connection (`/usr/bin/nc 127.0.0.1 5900` on the box), `stop` switches it off again.

`mac_offer` is the target `mac` of `vnc.open` (`{kind: "mac", id}`, `id` = a session of the task): the dedicated Mac
that session works on (its own session Mac, else the task's), only while it is assigned and only when the requester is
the owner of the task; the offer ends when the Mac is released. Who may take a screen over at all (the owner's own
identity, never an agent), the tunnel and its encryption are ADR-106's.
"""

from __future__ import annotations

import asyncio
import json
import string
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from agent_runner.mac import records
from agent_runner.mac.box import HELPER
from agent_runner.vnc.screen import Local, ScreenError
from agent_runner.workvm.jobs import ShellResult

PASSWORD_LENGTH = 8
ALPHABET = frozenset(string.ascii_letters + string.digits)
START_TIMEOUT = 60.0
STOP_TIMEOUT = 30.0
ANSWER_LIMIT = 4096
VNC_PORT = 5900

Shell = Callable[..., Awaitable[ShellResult]]
Spawn = Callable[[Sequence[str]], Awaitable[Any]]
Watch = Callable[[], Awaitable[None]]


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
            raise ScreenError("mac_screen_failed")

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


async def mac_offer(flow: Any, session_id: str, check: float) -> tuple[Any, Watch] | None:
    """The screen of the dedicated Mac of `session_id` for the task's owner (module docstring); the offer and a watch
    that ends it when the Mac is released. None: no such Mac, not assigned, or the requester is not the owner."""
    from agent_runner.mac.service import existing  # noqa: PLC0415 - the service imports this module
    from agent_runner.sessions import records as session_records  # noqa: PLC0415
    from agent_runner.vnc.screens import Offer  # noqa: PLC0415 - the VNC area imports this module

    macs = existing(flow.context)
    if macs is None:
        return None
    async with macs.deps.db.connection() as conn:
        local = await session_records.get(conn, session_id)
    if local is None:
        return None
    mac = await macs.mac_of(local)
    if mac is None or mac.state != "assigned" or mac.owner_id is None or mac.owner_id != flow.user:
        return None
    box = await records.box(macs.deps.db, mac.box_id)
    if box is None or macs.deps.screen_for is None:
        return None
    offer = Offer("mac", session_id, flow.user, macs.deps.screen_for(box))

    async def watch() -> None:
        while True:
            await asyncio.sleep(check)
            again = await records.mac(macs.deps.db, mac.id)
            if again is None or again.state != "assigned":
                offer.ended.set()
                return

    return offer, watch
