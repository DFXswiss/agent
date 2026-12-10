"""A person's sealed credential that its owner released to workgroups, opened on the device for one operation of a
task of the owner - the one check of `dfx.debug` (ADR-110 section 3) and of the Cloudflare Pages operations
(ADR-524 section 3), and the one way their executors pass a message of the outside service on.

`open_released(context, operation, session, kind, texts)` returns `(record_id, owner_id, body)` of the task owner's
record of `kind`, or raises `CheckFailed` with the remedy of `texts` (E-05):

- the operation belongs to a task of the owner (`session.owner_id`) - `rights_denied` `owner_unknown` for a session
  whose owner is not known. Who started the turn plays no part (KONZEPT E-71, point 3A for the debug sign-in, ADR-636):
  the agent acts as the agent of its task, so a prompt of any writer of the task, a typed turn and a continuation of
  the platform use the owner's released record alike; the owner's release to the workgroup (below) is the consent;
- the record verifies and opens under the owner's `CK` on this device (`credentials.cache`) - `not_found` with
  `missing` (no record), `key_missing` (the record exists, another device holds its `CK`) or `unusable` (it does not
  verify or open); a hub that cannot be reached is `hub_unreachable` `unreachable`;
- its **sealed** release `use.wgs` names the session's workgroup and the owner has explicit `read` or `write` access
  to that workgroup on the verified membership log now - `rights_denied` `not_released`.

The caller reads what it needs from the body, checks its own rules (the form of its secrets, a project list) and
clears the body; the opened body is never logged and never leaves the device.

`scrubbed(text, secrets, limit)` is a message of the outside service for the session: every secret replaced by
`[hidden]`, printable ASCII only, stripped, at most `limit` characters.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent_runner.credentials import acting, cache
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.http import HubRefusal, HubTransportError


@dataclass(frozen=True)
class Texts:
    """The refusals of one credential kind, each naming its remedy."""

    owner_unknown: str
    missing: str
    key_missing: str
    unusable: str
    not_released: str
    unreachable: str


async def open_released(
    context: Any, operation: Any, session: Any, kind: str, texts: Texts
) -> tuple[str, str, dict[str, Any]]:
    """The owner's released record of `kind` for this operation (module docstring); `CheckFailed` otherwise."""
    owner = session.owner_id
    if owner is None:
        raise CheckFailed("rights_denied", message=texts.owner_unknown)
    try:
        async with store_session(context.pool) as conn:
            cached = await cache.cached(conn, owner, kind)
        record = cached[1] if cached is not None else await cache.fetch(context, owner, kind)
        if record is None:
            raise CredentialUnavailable("missing")
        body = await cache._open(context, owner, kind, record)
    except CredentialUnavailable as unavailable:
        reasons = {"missing": texts.missing, "key_missing": texts.key_missing}
        raise CheckFailed("not_found", message=reasons.get(unavailable.reason, texts.unusable)) from None
    except cache.RecordRefused:
        raise CheckFailed("not_found", message=texts.unusable) from None
    except (HubRefusal, HubTransportError):
        raise CheckFailed("hub_unreachable", message=texts.unreachable) from None
    log = book_for(context).log(session.org_id)
    access = None if log is None else log.state.explicit_access(owner, session.wg_id)
    if not acting.released(body, session.wg_id) or access is None:
        body.clear()
        raise CheckFailed("rights_denied", message=texts.not_released)
    return str(record["header"]["id"]), owner, body


def scrubbed(text: str | None, secrets: tuple[str, ...], limit: int) -> str:
    """A message of an outside service for the session (module docstring)."""
    found = text or ""
    for secret in secrets:
        found = found.replace(secret, "[hidden]")
    found = "".join(char if " " <= char <= "~" else " " for char in found).strip()
    return found[:limit]
