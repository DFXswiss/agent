"""The tickets of the Git mirror, signed by the hub (ADR-4717; the service verifies them, `agent_gitmirror.ticket`).

A ticket is `<payload>.<signature>`, both base64url without padding. The payload is compact UTF-8 JSON with sorted
keys; the signature is Ed25519 with the hub's signing key over `LABEL`, a zero byte and the bytes of that JSON. The
label keeps a signature of the hub for anything else from ever verifying as a ticket here, and the reverse.

| `use` | Fields | Lives |
|---|---|---|
| `git.fetch` | `v`, `use`, `repo`, `device`, `op`, `exp` | `FETCH_S` |
| `git.sync` | `v`, `use`, `repo`, `exp` | `SYNC_S` |

`repo` is `owner/name` in lower case, `device` and `op` the UUIDs of the device and the operation it was registered for,
`exp` Unix seconds. A ticket is a bearer value for reads of one repository inside the runner devices' network: nobody
logs it, and it is stored nowhere but beside the checks of its operation on the device.
"""

from __future__ import annotations

import json
from typing import Any

from agent_core.signing import HubSigner, b64url_encode

VERSION = 1
LABEL = b"agent-git-mirror-ticket-v1"
FETCH = "git.fetch"
SYNC = "git.sync"
FETCH_S = 300
"""How long a read ticket lives. A read that starts later is refused, and the runner reads from GitHub."""
SYNC_S = 60


def _signed(signer: HubSigner, claims: dict[str, Any]) -> str:
    payload = json.dumps({"v": VERSION, **claims}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"{b64url_encode(payload)}.{signer.sign(LABEL + b'\x00' + payload)}"


def fetch(signer: HubSigner, repo: str, *, device: str, operation: str, now: float) -> str:
    """The ticket for the reads of one operation of one device from `repo` (lower case)."""
    expires = int(now) + FETCH_S
    return _signed(signer, {"use": FETCH, "repo": repo, "device": device, "op": operation, "exp": expires})


def sync(signer: HubSigner, repo: str, *, now: float) -> str:
    """The ticket for the signal that `repo` (lower case) changed at GitHub."""
    return _signed(signer, {"use": SYNC, "repo": repo, "exp": int(now) + SYNC_S})
