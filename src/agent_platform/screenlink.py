"""The helper of the web's button "Bildschirm übernehmen" (ADR-106 section 3a).

The person presses the button on agent.dfx.swiss, signed in as usual. The page asks the session's device for the screen
(`vnc.open`, signed by the person), asks the hub for a pass to that one request and follows the link

    dfx-agent://screen?request=<request_id>&pass=<pass>&key=<tunnel key>

which macOS gives to `DFX Agent Link.app` and so to `agent-platform window url` (`agent_platform.window`).

- `start` checks the exact form, starts this program again as a process of its own (`window url -`, the link on its
  stdin) and returns as soon as that one opened Screen Sharing or gave up: the applet waits for its command, so it must
  not run as long as the connection.
- `serve` is that process. It opens the client end of the tunnel (`GET /v1/vnc/{request}`) with the pass at the hub this
  computer is paired with - the link names no address, so a foreign page can point it nowhere else - and bridges it to
  Screen Sharing (`vnc.hand_over`).

The key of this computer's pairing signs the connection, so the hub joins it only for a screen of the same user; the
right to the screen is the pass alone. It is the person's, works once and for one minute, and the hub gives none to an
agent. The link leaves out the one-time password: the person reads it on the page and types it into Screen Sharing, so
whoever else on the computer sees the link still cannot open the screen.
"""

from __future__ import annotations

import asyncio
import re
import subprocess
from collections.abc import Callable
from typing import Any

from agent_platform import vnc
from agent_platform.account import Account
from agent_platform.errors import PlatformError
from agent_platform.state import Home
from agent_platform.wsclient import HandshakeFailed
from agent_platform.wsclient import connect as websocket_connect
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7
from agent_runner.vnc.tunnel import Connect, TunnelBroken

PREFIX = "dfx-agent://screen?"
LINK = re.compile(r"dfx-agent://screen\?request=([0-9a-f-]{36})&pass=([A-Za-z0-9_-]{43})&key=([A-Za-z0-9_-]{43})")
"""The one form of the button's link: nothing before, between or after the three values."""
LINK_CHARS = 400
"""How much of its stdin `serve` reads; a link is about 170 characters."""
PASS_HEADER = "Agent-Screen-Pass"
OPENED = "opened"
"""The line `serve` prints once Screen Sharing was started, which `start` waits for."""


def parse(link: str) -> tuple[str, str, bytes]:
    """`(request, pass, tunnel key)` of a link in the exact form `LINK`; `invalid_argument` `link_invalid` for anything
    else."""
    found = LINK.fullmatch(link) if len(link) <= LINK_CHARS else None
    if found is None or not is_uuid7(found[1]):
        raise PlatformError("invalid_argument", reason="link_invalid")
    try:
        b64u_decode(found[2], 32)
        return found[1], found[2], b64u_decode(found[3], 32)
    except CryptoError:
        raise PlatformError("invalid_argument", reason="link_invalid") from None


def start(program: str, home: Home, link: str, *, popen: Callable[..., Any] = subprocess.Popen) -> dict[str, Any]:
    """Hand the link to a process of its own (module docstring); `screen_not_opened` when that one gave up before it
    started Screen Sharing (the pass was used or too old, the hub or the device did not answer)."""
    request, _pass, _key = parse(link)
    home.load()  # `not_paired` is said here, not in the process nobody sees
    child = popen(
        [program, "window", "url", "-"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    )
    try:
        child.stdin.write(link)
        child.stdin.close()
        said = child.stdout.readline().strip()  # empty once the process ended; every wait in `serve` has a limit
    except BrokenPipeError:
        said = ""
    if said != OPENED:
        raise PlatformError("invalid_argument", reason="screen_not_opened")
    return {"request_id": request, "opened": "screen_sharing"}


def _say(line: str) -> None:
    print(line, flush=True)


def serve(
    home: Home,
    link: str,
    *,
    opener: vnc.Opener | None = None,
    connect: Connect = websocket_connect,
    say: Callable[[str], None] = _say,
    paired: Callable[[Home], Account] = Account.open,
) -> dict[str, Any]:
    """Bridge the one screen of the link until the connection ends (module docstring); `local` names why it ended
    (`vnc.hand_over`) and `handshake` the failed handshake of a viewer, the page shows the device's reason."""
    request, token, key = parse(link)
    account = paired(home)
    try:
        url, headers = account.upgrade(f"/v1/vnc/{request}")
    finally:
        account.close()
    headers[PASS_HEADER] = token
    start_viewer = opener or vnc.open_viewer

    def opened(port: int) -> str:
        viewer = start_viewer(port)
        if viewer is None:  # no Mac and no `vncviewer`: nobody would ever connect
            raise PlatformError("invalid_argument", reason="screen_not_opened")
        say(OPENED)
        return viewer

    try:
        local, failure = asyncio.run(vnc.hand_over(url, headers, key, request, opener=opened, connect=connect))
    except (HandshakeFailed, OSError):  # the pass was refused, or no connection to the hub (`TimeoutError` included)
        raise PlatformError("invalid_argument", reason="screen_not_opened") from None
    except TunnelBroken:
        local, failure = "broken", None
    return {"request_id": request, **vnc.local_end(local, failure)}
