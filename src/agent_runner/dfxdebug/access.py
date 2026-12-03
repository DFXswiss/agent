"""Whose debug sign-in a `dfx.debug` operation may use (ADR-110 section 3).

The rules are the shared ones of a task owner's own released credential (`credentials.owner_access`): only the owner's
own instructions, a record that opens on this device, a sealed release naming the session's workgroup with the owner's
explicit access to it, a usable body (printable address and signature, an `https` API URL). This module names the kind,
reads the body and words the refusals (E-05).

`signin_for(context, operation, session)` returns the `SignIn` for one use or raises `CheckFailed` with the remedy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from agent_runner.credentials import owner_access

KIND = "dfx_debug"
PRINTABLE_RE = re.compile(r"[!-~]{1,4096}")
API_URL_RE = owner_access.HTTPS_URL_RE
STORE = "agent-platform credentials set-dfx-debug"
NOT_OWNER = (
    "Only the task owner's own instructions may use the task owner's DFX debug sign-in. Ask the task owner to give"
    " this instruction."
)
MISSING = (
    f"The task owner has no DFX debug sign-in on the platform. The owner stores it with {STORE} (signature on standard"
    " input) and releases it to this workgroup with --release."
)
NOT_RELEASED = (
    f"The task owner's DFX debug sign-in is not released to this workgroup. The owner releases it with {STORE}"
    " --release <workgroup id> (or agent-platform credentials release-dfx-debug)."
)
KEY_MISSING = (
    "The task owner's DFX debug sign-in is stored, but this device does not hold the task owner's credential key and"
    " cannot open it. Run the task on a device that holds the task owner's credential key."
)
UNUSABLE = (
    "The task owner's DFX debug sign-in is stored but cannot be used (it does not verify, or its address, signature or"
    f" API URL is not valid); a new release does not change that. The owner stores it again with {STORE} (signature"
    " on standard input)."
)
UNREACHABLE = "The platform could not read the DFX debug sign-in; try again."
REFUSALS = owner_access.Refusals(NOT_OWNER, MISSING, NOT_RELEASED, KEY_MISSING, UNUSABLE, UNREACHABLE)


@dataclass(frozen=True)
class SignIn:
    """One opened debug sign-in (never printed: the address and the signature are left out of `repr`)."""

    record_id: str
    owner_id: str
    api_url: str
    address: str = field(repr=False)
    signature: str = field(repr=False)


def _sign_in(record_id: str, owner: str, body: dict[str, Any]) -> SignIn | None:
    """The sign-in of a usable body, None for any other body."""
    address, signature, api_url = body.get("address"), body.get("signature"), body.get("api_url")
    if not all(isinstance(value, str) and PRINTABLE_RE.fullmatch(value) for value in (address, signature)):
        return None
    if not isinstance(api_url, str) or API_URL_RE.fullmatch(api_url) is None:
        return None
    return SignIn(record_id, owner, api_url.rstrip("/"), str(address), str(signature))


async def signin_for(context: Any, operation: Any, session: Any) -> SignIn:
    """The sign-in this operation may use (module docstring); `CheckFailed` otherwise."""
    return await owner_access.open_released(context, operation, session, KIND, parse=_sign_in, texts=REFUSALS)
