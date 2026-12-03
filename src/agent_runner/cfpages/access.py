"""Whose Cloudflare Pages token a `cloudflare.pages_deploy` or `cloudflare.pages_rollback` may use (ADR-524 section 3).

The token is a person's access to the production of the web apps, so it is used only where its owner switched it on:

- the operation belongs to a task of the owner (`session.owner_id`, the task owner) and the person whose instruction
  started the turn is that owner (`operation.actor_id`; a continuation the platform writes for an interrupted turn of
  the owner counts as the owner's, as in ADR-110 section 3) - `rights_denied`;
- the owner holds a `cloudflare_pages` record that verifies and opens under the owner's `CK` on this device
  (`credentials.cache`) - `not_found` otherwise, with the remedy of the reason (no record, no `CK` on this device, a
  record that does not open);
- its **sealed** release `use.wgs` names the session's workgroup and the owner has explicit `read` or `write` access to
  that workgroup on the verified membership log now - `rights_denied` otherwise;
- the project is on the owner's sealed list `projects` - `rights_denied` otherwise, naming the list's command;
- the released body is usable (a printable token, a 32-digit account ID) - `rights_denied` otherwise.

`token_for(context, operation, session, project)` returns the `Token` for one use or raises `CheckFailed` with the
remedy (E-05). The opened body lives only in the returned object (left out of its `repr`), is never logged and never
leaves the device; a hub that cannot be reached is `hub_unreachable`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.http import HubRefusal, HubTransportError

KIND = "cloudflare_pages"
TOKEN_RE = re.compile(r"[!-~]{1,4096}")
ACCOUNT_RE = re.compile(r"[0-9a-f]{32}")
PROJECT_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,57}")
STORE = "agent-platform credentials set-cloudflare-pages"
NOT_OWNER = (
    "Only the task owner's own instructions may deploy with the task owner's Cloudflare Pages token. Ask the task"
    " owner to give this instruction."
)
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
UNAVAILABLE = {"missing": MISSING, "key_missing": KEY_MISSING}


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


def _released(body: dict[str, Any], wg_id: str) -> bool:
    use = body.get("use")
    wgs = use.get("wgs") if isinstance(use, dict) else None
    return isinstance(wgs, list) and wg_id in wgs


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
    owner = session.owner_id
    if owner is None or operation.actor_id != owner:
        raise CheckFailed("rights_denied", message=NOT_OWNER)
    try:
        async with store_session(context.pool) as conn:
            cached = await cache.cached(conn, owner, KIND)
        record = cached[1] if cached is not None else await cache.fetch(context, owner, KIND)
        if record is None:
            raise CredentialUnavailable("missing")
        body = await cache._open(context, owner, KIND, record)
    except CredentialUnavailable as unavailable:
        raise CheckFailed("not_found", message=UNAVAILABLE.get(unavailable.reason, UNUSABLE)) from None
    except cache.RecordRefused:
        raise CheckFailed("not_found", message=UNUSABLE) from None
    except (HubRefusal, HubTransportError):
        raise CheckFailed("hub_unreachable", message=UNREACHABLE) from None
    released, listed = _released(body, session.wg_id), _listed(body, project)
    found = _token(str(record["header"]["id"]), owner, body)
    body.clear()
    log = book_for(context).log(session.org_id)
    if not released or log is None or log.state.explicit_access(owner, session.wg_id) is None:
        raise CheckFailed("rights_denied", message=NOT_RELEASED)
    if not listed:
        raise CheckFailed("rights_denied", message=NOT_LISTED.format(project=project))
    if found is None:
        raise CheckFailed("rights_denied", message=UNUSABLE)
    return found
