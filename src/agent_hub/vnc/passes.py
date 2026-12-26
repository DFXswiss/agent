"""The passes that hand one screen from the person's web page to the helper on the same computer (ADR-106 section 3a).

A web page cannot open a local VNC connection, and the agent tool on the computer acts with an identity of its own, so
it may never open one for the person. The person's signed-in browser therefore asks the hub for a pass to exactly one
`vnc.open` request of the person, and the page hands it to the local helper, which opens the client end of that one
tunnel with it. A pass is 32 random bytes, valid for `PASS_SECONDS` and for one use; a new pass of a request replaces
the one before. The hub keeps only its SHA-256, in the memory of its process like the pairing of the tunnels
(`agent_hub.vnc.relay`): a restart of the hub ends the passes together with the tunnels.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
from datetime import datetime, timedelta
from uuid import UUID

PASS_BYTES = 32
PASS_SECONDS = 60


class Passes:
    """The unused passes of this hub process."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: dict[UUID, tuple[bytes, datetime]] = {}

    def issue(self, request_id: UUID, now: datetime) -> bytes:
        """A fresh pass for `request_id`; expired passes are dropped on the way."""
        token = secrets.token_bytes(PASS_BYTES)
        with self._lock:
            self._open = {key: entry for key, entry in self._open.items() if entry[1] > now}
            self._open[request_id] = (hashlib.sha256(token).digest(), now + timedelta(seconds=PASS_SECONDS))
        return token

    def spend(self, request_id: UUID, token: bytes, now: datetime) -> bool:
        """Whether `token` is the unexpired pass of `request_id`; it is used up then. A wrong token uses up nothing."""
        with self._lock:
            entry = self._open.get(request_id)
            if entry is None or entry[1] <= now or not hmac.compare_digest(entry[0], hashlib.sha256(token).digest()):
                return False
            del self._open[request_id]
            return True


PASSES = Passes()
