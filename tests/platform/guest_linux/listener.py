"""The stand-in for agent-guest-api on the platform port 7700 of the Linux-only guest tests.

`LISTENER` belongs to the session fixture `platform_listener` (conftest.py), which stops it at the end of the run. A
test that needs the port for a server of its own stops it and starts it again afterwards.
"""

from __future__ import annotations

import socket
import threading

from agent_guest.sandbox import unit
from tests.platform import threadcheck

JOIN_S = 5.0


class PlatformListener:
    """Accepts and closes every connection on 127.0.0.1:7700 in a thread of its own, between `start` and `stop`."""

    def __init__(self) -> None:
        self._running: tuple[socket.socket, threading.Thread] | None = None

    def start(self) -> None:
        """Listen on the port; `OSError` when something else has it."""
        assert self._running is None, "the platform listener already runs"
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(("127.0.0.1", unit.PLATFORM_PORT))
            server.listen(16)
        except OSError:
            server.close()
            raise

        def serve() -> None:
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                conn.close()

        thread = threading.Thread(target=serve, name="platform-listener", daemon=True)
        threadcheck.share(thread)  # the session fixture's, also when a test starts it again
        thread.start()
        self._running = (server, thread)

    def stop(self) -> None:
        """Free the port and end the thread; nothing to do when it does not run."""
        if self._running is None:
            return
        server, thread = self._running
        self._running = None
        server.shutdown(socket.SHUT_RDWR)  # wakes the blocked `accept`, which `close` alone does not on Linux
        thread.join(JOIN_S)
        server.close()
        assert not thread.is_alive(), "the platform listener's thread did not end"


LISTENER = PlatformListener()
