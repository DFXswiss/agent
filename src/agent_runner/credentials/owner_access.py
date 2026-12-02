"""Whose own credential an operation the device runs with it may use (ADR-110 section 3, ADR-440 section 3).

A task owner's sealed credential of a single kind with a release `use {wgs}` - the DFX debug sign-in (`dfx_debug`,
`dfx.debug`), the Loki login (`loki`, `loki.query`) - is a person's own access to production, so it is used only where
its owner switched it on:

- the operation belongs to a task of the owner (`session.owner_id`, the task owner) and the person whose instruction
  started the turn is that owner (`operation.actor_id`, `credentials.acting`: a shared session's other writers and a
  turn of unknown origin use nobody's credential) - `rights_denied`. A continuation the platform writes itself for an
  interrupted turn (HOT-28) acts for the person of the turn it continues, so a continuation of the owner's own turn
  counts as the owner's instruction; one of another person's turn, or of a turn without a person, does not;
- the owner holds a record of the kind that verifies and opens under the owner's `CK` on this device
  (`credentials.cache`) - `not_found` otherwise, with the remedy of the reason (E-05): no record (`missing`: store
  it), no `CK` of the record on this device (`key_missing`: the record exists, another device of the owner opens it),
  a record that does not verify or open (`unusable`: store it again);
- its **sealed** release `use.wgs` names the session's workgroup and the owner has explicit `read` or `write` access
  to that workgroup on the verified membership log now - `rights_denied` otherwise (`not_released`);
- the released body is usable (the kind's `parse` answers an object) - `rights_denied` otherwise (`unusable`: a new
  release does not help, the credential has to be stored again).

`open_released(context, operation, session, kind, parse, texts)` returns what `parse` made of the body for one use or
raises `CheckFailed` with the kind's sentence (`Refusals`). The opened body lives only in the returned object, is
never logged and never leaves the device; a hub that cannot be reached is `hub_unreachable`.

`plain(text, secrets)` is the one form in which a message of the service a credential signs in to reaches a
session: the credential's secrets replaced by `[hidden]`, printable ASCII, at most `MAX_MESSAGE` characters.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any, TypeVar

from agent_runner.credentials import cache
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.operations.extensions import CheckFailed
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.http import HubRefusal, HubTransportError

HTTPS_URL_RE = re.compile(r"https://[A-Za-z0-9.-]{1,253}(:[0-9]{1,5})?(/[A-Za-z0-9._~-]{1,64}){0,8}")
"""An `https` base URL: host, optional port, up to eight path segments (`api_url` of `dfx_debug`, `url` of `loki`)."""
MAX_MESSAGE = 600
HIDDEN = "[hidden]"

T = TypeVar("T")


@dataclass(frozen=True)
class Refusals:
    """The sentences of one kind (E-05): each names the owner's remedy."""

    not_owner: str
    missing: str
    not_released: str
    key_missing: str
    unusable: str
    unreachable: str


def _released(body: dict[str, Any], wg_id: str) -> bool:
    """The body's sealed release names `wg_id`."""
    use = body.get("use")
    wgs = use.get("wgs") if isinstance(use, dict) else None
    return isinstance(wgs, list) and wg_id in wgs


async def open_released(
    context: Any,
    operation: Any,
    session: Any,
    kind: str,
    parse: Callable[[str, str, dict[str, Any]], T | None],
    texts: Refusals,
) -> T:
    """What `parse(record_id, owner, body)` makes of the owner's released record of `kind` (module docstring);
    `CheckFailed` otherwise."""
    owner = session.owner_id
    if owner is None or operation.actor_id != owner:
        raise CheckFailed("rights_denied", message=texts.not_owner)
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
    released = _released(body, session.wg_id)
    found = parse(str(record["header"]["id"]), owner, body)
    body.clear()
    log = book_for(context).log(session.org_id)
    if not released or log is None or log.state.explicit_access(owner, session.wg_id) is None:
        raise CheckFailed("rights_denied", message=texts.not_released)
    if found is None:
        raise CheckFailed("rights_denied", message=texts.unusable)
    return found


def plain(text: str | None, secrets: Iterable[str]) -> str:
    """A service's message for the session (module docstring)."""
    found = text or ""
    for secret in secrets:
        found = found.replace(secret, HIDDEN)
    found = "".join(char if " " <= char <= "~" else " " for char in found).strip()
    return found[:MAX_MESSAGE]
