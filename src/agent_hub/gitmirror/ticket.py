"""The tickets of the Git mirror, signed by the hub (ADR-4717; the service verifies them, `agent_gitmirror.ticket`).

A ticket is `<payload>.<signature>`, both base64url without padding. The payload is compact UTF-8 JSON with sorted
keys; the signature is Ed25519 with the hub's signing key over `LABEL`, a zero byte and the bytes of that JSON. The
label keeps a signature of the hub for anything else from ever verifying as a ticket here, and the reverse.

| `use` | Fields | Lives |
|---|---|---|
| `git.fetch` | `v`, `use`, `repo`, `device`, `op`, `exp` | `FETCH_S` |
| `git.sync` | `v`, `use`, `repo`, `exp` | `SYNC_S` |
| `session.write`, `session.read` | as `git.fetch`, and `org`, `wg`, `task`, `session` | `FETCH_S` |

`repo` is `owner/name` in lower case, `device` and `op` the UUIDs of the device and the operation it was registered for,
`exp` Unix seconds. `org`, `wg`, `task` and `session` are the UUIDs of the session whose git data the ticket opens
(ADR-5951). A ticket is a bearer value inside the runner devices' network, for reads of one repository or for the git
data of one session in one repository: nobody logs it, and it is stored nowhere but beside the checks of its operation
on the device.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from agent_core.signing import HubSigner, b64url_encode

VERSION = 1
LABEL = b"agent-git-mirror-ticket-v1"
FETCH = "git.fetch"
SYNC = "git.sync"
SESSION_WRITE = "session.write"
SESSION_READ = "session.read"
FETCH_S = 300
"""How long a ticket of an operation lives. What starts later is refused: the runner reads from GitHub, and a session's
commit goes with the next ticket."""
SYNC_S = 60


def _signed(signer: HubSigner, claims: dict[str, Any]) -> str:
    payload = json.dumps({"v": VERSION, **claims}, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"{b64url_encode(payload)}.{signer.sign(LABEL + b'\x00' + payload)}"


def fetch(signer: HubSigner, repo: str, *, device: str, operation: str, now: float) -> str:
    """The ticket for the reads of one operation of one device from `repo` (lower case)."""
    expires = int(now) + FETCH_S
    return _signed(signer, {"use": FETCH, "repo": repo, "device": device, "op": operation, "exp": expires})


def session(
    signer: HubSigner, use: str, repo: str, *, holder: Mapping[str, str], device: str, operation: str, now: float
) -> str:
    """The ticket `use` (`SESSION_WRITE`, `SESSION_READ`) of one operation of one device for the git data in `repo`
    (lower case) of the session `holder` names (`org`, `wg`, `task`, `session`)."""
    claims = {**holder, "use": use, "repo": repo, "device": device, "op": operation, "exp": int(now) + FETCH_S}
    return _signed(signer, claims)


def sync(signer: HubSigner, repo: str, *, now: float) -> str:
    """The ticket for the signal that `repo` (lower case) changed at GitHub."""
    return _signed(signer, {"use": SYNC, "repo": repo, "exp": int(now) + SYNC_S})
