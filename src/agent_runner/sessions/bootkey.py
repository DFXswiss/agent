"""Whether the guest of a session has a boot key (ADR-538 sections 3 and 4, step P3; 03-api.md section 7.1).

A guest with the change `ADR-538-P3-boot-key` draws an X25519 key pair in the memory of its control process at each
of its starts and names the public key in its session start answer (`POST /v1/sessions` -> `{state, boot_key}`). An
item a central party seals to that key passes this runner as ciphertext: the runner holds only the public key and
opens nothing with it. A guest of a golden before P3 names no key, and its session keeps the former path (ADR-538
section 4): the runner sees that from the answer and from nothing else.

- `reported(answer)`: the public key of an answer, as the base64url text the guest sent (43 characters, 32 bytes),
  or None for a guest without one. A value that is no such key is `Unreadable`: the answer is not the documented
  one, so the start fails `sandbox_failed` with the details of a `guest_protocol` error (`sessions.start.boot_key`)
  instead of going on as if the guest had none.
- `runner.session.boot_key` (migration `20261211140332_session_boot_key`) keeps what the newest start or resume of
  the session reported, NULL for a guest without a key and until the answer is there: a start set up again on another
  VM and a resume drop the former key before their request goes out. It is the key of that start of the guest's
  control process; a later start of the session replaces it.

Nothing uses the key yet. The central model relay (ADR-538 section 3) runs in the central executor, which cannot read
this runner's store: the runner hands the stored public key on, through the hub to the central executor, as the
relay's part defines.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError

FIELD = "boot_key"
KEY_BYTES = 32
"""An X25519 public key."""


class Unreadable(Exception):
    """The answer names a boot key that is no base64url text of 32 bytes."""


def reported(answer: Mapping[str, Any]) -> str | None:
    """The boot key of a session start answer (module docstring)."""
    if FIELD not in answer:
        return None
    value = answer[FIELD]
    try:
        b64u_decode(value, KEY_BYTES)
    except CryptoError:
        raise Unreadable from None
    return str(value)
