"""Whose Loki login a `loki.query` operation may use (ADR-440 section 3).

Two rules, in this order:

- **Anthropic only** (the personal-data exception of the log store): production logs may carry personal data, and the
  exception that admits them to a model covers Anthropic's models only. A session reads them only while it runs on an
  access to Anthropic: the runner's record of the session's model access (`runner.session.model_access`, set when the
  session starts and on every switch) is one of the owner's own Anthropic accesses (`model.provision.CREDENTIAL_KINDS`:
  `api_key` and `subscription`, whose upstream is the Anthropic API). The platform access (OpenRouter) or an access
  not yet known is refused with `rights_denied` before the login is opened. The lines may reach every session of
  the task (an instruction to a subagent, a subagent's answer), so the read is refused the same way
  (`TASK_NOT_ANTHROPIC`) while any session of the task that has not ended runs outside Anthropic or on an access not
  yet known (`loki.reads.task_outside`). While a query executes and after it succeeded the task's sessions never
  start on, resume on or move to such an access either (`loki.reads.task_read`, `model.access.walk`).
- the shared rules of a task owner's own released credential (`credentials.owner_access`): only the owner's own
  instructions, a record that opens on this device, a sealed release naming the session's workgroup with the owner's
  explicit access to it, a usable body (an `https` URL, a user, a printable password).

This module names the kind, reads the body and words the refusals (E-05). `login_for(context, operation, session)`
returns the `Login` for one use or raises `CheckFailed` with the remedy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from agent_runner.credentials import owner_access
from agent_runner.loki import reads
from agent_runner.model.provision import CREDENTIAL_KINDS
from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.db import session as store_session

KIND = "loki"
USER_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")
PASSWORD_RE = re.compile(r"[ -~]{1,256}")
URL_RE = owner_access.HTTPS_URL_RE
ANTHROPIC_ACCESS = frozenset(CREDENTIAL_KINDS)
"""The model accesses that run on Anthropic's models (the owner's `anthropic_api_key` and `claude_subscription`)."""
STORE = "agent-platform credentials set-loki"
NOT_ANTHROPIC = (
    "Production logs may only be read by sessions that run on an Anthropic model (personal-data exception of the log"
    " store)."
)
TASK_NOT_ANTHROPIC = (
    "Production logs may only be read while every running session of this task runs on an Anthropic model"
    " (personal-data exception of the log store)."
)
NOT_OWNER = (
    "Only the task owner's own instructions may use the task owner's Loki login. Ask the task owner to give this"
    " instruction."
)
MISSING = (
    f"The task owner has no Loki login on the platform. The owner stores it with {STORE} (password on standard input)"
    " and releases it to this workgroup with --release."
)
NOT_RELEASED = (
    f"The task owner's Loki login is not released to this workgroup. The owner releases it with {STORE}"
    " --release <workgroup id> (or agent-platform credentials release-loki)."
)
KEY_MISSING = (
    "The task owner's Loki login is stored, but this device does not hold the task owner's credential key and cannot"
    " open it. Run the task on a device that holds the task owner's credential key."
)
UNUSABLE = (
    "The task owner's Loki login is stored but cannot be used (it does not verify, or its URL, user or password is not"
    f" valid); a new release does not change that. The owner stores it again with {STORE} (password on standard"
    " input)."
)
UNREACHABLE = "The platform could not read the Loki login; try again."
REFUSALS = owner_access.Refusals(NOT_OWNER, MISSING, NOT_RELEASED, KEY_MISSING, UNUSABLE, UNREACHABLE)


@dataclass(frozen=True)
class Login:
    """One opened Loki login (never printed: the user and the password are left out of `repr`)."""

    record_id: str
    owner_id: str
    url: str
    user: str = field(repr=False)
    password: str = field(repr=False)


def _login(record_id: str, owner: str, body: dict[str, Any]) -> Login | None:
    """The login of a usable body, None for any other body."""
    url, user, password = body.get("url"), body.get("user"), body.get("password")
    if not isinstance(url, str) or URL_RE.fullmatch(url) is None:
        return None
    if not isinstance(user, str) or USER_RE.fullmatch(user) is None:
        return None
    if not isinstance(password, str) or PASSWORD_RE.fullmatch(password) is None:
        return None
    return Login(record_id, owner, url.rstrip("/"), user, password)


def anthropic(session: Any) -> bool:
    """The session runs on an access to Anthropic's models (module docstring)."""
    return session.model_access in ANTHROPIC_ACCESS


async def login_for(context: Any, operation: Any, session: Any) -> Login:
    """The login this operation may use (module docstring); `CheckFailed` otherwise."""
    if not anthropic(session):
        raise CheckFailed("rights_denied", message=NOT_ANTHROPIC)
    async with store_session(context.pool) as conn:
        outside = await reads.task_outside(conn, session.task_id, ANTHROPIC_ACCESS)
    if outside:
        raise CheckFailed("rights_denied", message=TASK_NOT_ANTHROPIC)
    return await owner_access.open_released(context, operation, session, KIND, parse=_login, texts=REFUSALS)
