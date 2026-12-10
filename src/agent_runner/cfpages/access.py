"""Whose Cloudflare Pages token a `cloudflare.pages_deploy` or `cloudflare.pages_rollback` may use (ADR-524 section 3).

The token is a person's access to the production of the web apps, so it is used only where its owner switched it on.
The shared check of a released credential (`credentials.released.open_released`, the check of `dfx.debug` too) holds
first: a task of the owner (`rights_denied` while the owner is not known), a record that verifies and opens on this
device (`not_found`, `hub_unreachable`), a sealed release naming the session's workgroup with the owner's explicit
access there (`rights_denied`). Who started the turn plays no part (KONZEPT E-71, ADR-636): a prompt of any writer of
the task, a typed turn and a continuation of the platform use the owner's released token alike. Then:

- the project is on the owner's sealed list `projects` - `rights_denied` otherwise, naming the list's command;
- the released body is usable (a printable token, a 32-digit account ID) - `rights_denied` otherwise.

`token_for(context, operation, session, project)` returns the `Token` for one use or raises `CheckFailed` with the
remedy (E-05). The opened body lives only in the returned object (left out of its `repr`), is never logged and never
leaves the device.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from agent_runner.credentials import acting, released
from agent_runner.operations.extensions import CheckFailed

KIND = "cloudflare_pages"
TOKEN_RE = re.compile(r"[!-~]{1,4096}")
ACCOUNT_RE = re.compile(r"[0-9a-f]{32}")
STORE = "agent-platform credentials set-cloudflare-pages"
MISSING = (
    f"The task owner has no Cloudflare Pages token on the platform. The owner stores it with {STORE} --account <id>"
    " --project <name> --release <workgroup id> (token on standard input)."
)
NOT_RELEASED = (
    f"The task owner's Cloudflare Pages token is not released to this workgroup. The owner releases it with {STORE}"
    " --account <id> --release <workgroup id> (token on standard input)."
)
NOT_LISTED = (
    "The project {project} is not on the task owner's list of Cloudflare Pages projects. The owner adds it with"
    f" {STORE} --account <id> --project <name> (every project, repeated; token on standard input)."
)
KEY_MISSING = (
    "The task owner's Cloudflare Pages token is stored, but this device does not hold the task owner's credential key"
    " and cannot open it. Run the task on a device that holds the task owner's credential key."
)
UNUSABLE = (
    "The task owner's Cloudflare Pages token is stored but cannot be used (it does not verify, or its token or account"
    f" ID is not valid); a new release does not change that. The owner stores it again with {STORE}."
)
UNREACHABLE = "The platform could not read the Cloudflare Pages token; try again."
TEXTS = released.Texts(acting.OWNER_UNKNOWN, MISSING, KEY_MISSING, UNUSABLE, NOT_RELEASED, UNREACHABLE)


@dataclass(frozen=True)
class Token:
    """One opened Cloudflare Pages token (the token and the account ID are left out of `repr`)."""

    record_id: str
    owner_id: str
    token: str = field(repr=False)
    account_id: str = field(repr=False)

    def secrets(self) -> tuple[str, str]:
        """What a message from Cloudflare must never carry on."""
        return self.token, self.account_id


def _listed(body: dict[str, Any], project: str) -> bool:
    projects = body.get("projects")
    return isinstance(projects, list) and project in projects


def _token(record_id: str, owner: str, body: dict[str, Any]) -> Token | None:
    token, account = body.get("api_token"), body.get("account_id")
    if not isinstance(token, str) or TOKEN_RE.fullmatch(token) is None:
        return None
    if not isinstance(account, str) or ACCOUNT_RE.fullmatch(account) is None:
        return None
    return Token(record_id, owner, token, account)


async def token_for(context: Any, operation: Any, session: Any, project: str) -> Token:
    """The token this operation may use for `project` (module docstring); `CheckFailed` otherwise."""
    record_id, owner, body = await released.open_released(context, operation, session, KIND, TEXTS)
    listed, found = _listed(body, project), _token(record_id, owner, body)
    body.clear()
    if not listed:
        raise CheckFailed("rights_denied", message=NOT_LISTED.format(project=project))
    if found is None:
        raise CheckFailed("rights_denied", message=UNUSABLE)
    return found
