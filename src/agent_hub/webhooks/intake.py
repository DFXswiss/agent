"""What the hub checks of a GitHub delivery before it stores it, and the store itself, once for both ways a delivery
comes in (ADR-798 A1, ADR-1937 W1, ADR-2032 amendment of 2026-12-31):

- GitHub posts it to the webhook route (`agent_hub.webhooks.routes`), which proves GitHub with the hook's signature;
- the delivery ledger reads it from GitHub's record after GitHub's redeliveries of it all failed
  (`agent_hub.deliveryledger.contents`), where GitHub's authenticated answer proves it.

The proof is the caller's; everything else is here, in the order of the route's module docstring:

1. `named`: the event and the delivery ID, well-formed, of a delivery whose content is JSON (`headers`);
2. `check`: at most `MAX_BODY` bytes (the route's pipeline refuses a larger body before it reads it), a JSON object
   (`body`), and a hook that may speak for it (`_speaks`: `owner_unread`, `owner`, `installation`);
3. `keep`, in the caller's transaction: the binding of an `app` hook's installation (`store.bound`, a refusal counted
   there), then the delivery stored and counted once (`store.store_received`; None for a delivery ID stored before, the
   replay guard) and announced to the relay with the commit (`store.announce`).

A refusal is a reason of `REFUSALS`, which names the answer the route gives for it; the ledger reads from that answer
which refusals are final (`agent_hub.deliveryledger.store.SETTLED`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.http.routing import REQUEST_BODY_BYTES
from agent_hub.webhooks import deliveries, store

CONTENT_TYPE = "application/json"
MAX_BODY = REQUEST_BODY_BYTES
"""The largest delivery the hub reads (1 MiB): a CI event's payload is a few KiB; GitHub caps payloads at 25 MB and
sends the large ones for pushes of many commits - a larger one is refused `413`. ADR-1937 section 4.6 raises the bound
only on the measured times of receiving, verifying and storing a body (W1, `docs/platform/measurements/
github-webhooks.md`), never by a guess."""
SIZE = "size"
"""The refusal of a body above `MAX_BODY`; for a posted delivery the pipeline gives this answer before the route runs
and counts none, so only a delivery the ledger reads is counted by it."""
REFUSALS = {
    SIZE: ("size_exceeded", 413),
    "headers": ("request_invalid", 400),
    "signature": ("signature_invalid", 401),
    "body": ("request_invalid", 400),
    "owner_unread": ("request_invalid", 400),
    "owner": ("forbidden", 403),
    "installation": ("forbidden", 403),
    "replay": ("id_conflict", 409),
}
"""The reasons a delivery is refused and counted by (`store.count`, outcome `refused`) with the error it answers;
`installation` since 2026-12-22 (ADR-2032 S2): an `app` hook's delivery without a bound installation; `owner_unread`
since 2026-12-27: no owner can be read, before that counted `owner` and answered `403`."""


@dataclass(frozen=True)
class Checked:
    """A delivery its hook may speak for (`check`): the row to store, and for an `app` hook the installation whose
    binding to the App `app_id` the store transaction checks (`keep`), None where there is none to check."""

    raw: store.Raw
    app_id: int
    installation: int | None


def named(header: Callable[[str], str | None]) -> tuple[str, str] | None:
    """The event and the delivery ID that the headers of a delivery name (`header` answers a lower-case name), None
    when one is missing or malformed or the content is no JSON (`headers`)."""
    event, delivery_id = header("x-github-event"), header("x-github-delivery")
    content_type = (header("content-type") or "").split(";")[0].strip().lower()
    if (
        event is None
        or deliveries.EVENT_RE.fullmatch(event) is None
        or delivery_id is None
        or deliveries.DELIVERY_RE.fullmatch(delivery_id) is None
        or content_type != CONTENT_TYPE
    ):
        return None
    return event, delivery_id


def _app_path(hook: store.Hook, kinds: bool) -> bool:
    """Whether the delivery is checked as an `app` hook's (step 4 of the route's module docstring): only while the
    switch `github_hook_kinds` is on (`kinds`); while it is off every hook is checked as an `owner` hook."""
    return kinds and hook.kind == store.APP


def _speaks(hook: store.Hook, payload: dict[str, Any], event: str, owner: str | None, kinds: bool) -> str | int | None:
    """What is checked of the hook a delivery came through before it is stored (step 4 of the route's module
    docstring): a refusal reason (`str`), the installation whose binding the store transaction checks (`int`), or None
    when the hook speaks for it. The App webhook's own `ping` that names its App (`hook.app_id`) is the `app` hook's;
    any other delivery whose owner cannot be read (`owner` None) is `owner_unread`. An `owner` hook - and every
    hook while the switch is off - speaks for its own owner (`owner`), an `app` hook only for an installation it names
    (`installation` when it names none) whose binding the store transaction checks."""
    app_path = _app_path(hook, kinds)
    if app_path and event == "ping" and deliveries.ping_app_of(payload) == hook.app_id:
        return None
    if owner is None:
        return "owner_unread"
    if not app_path:
        return None if owner == hook.owner else "owner"
    installation = deliveries.installation_of(payload)
    return "installation" if installation is None else installation


def check(
    hook: store.Hook,
    event: str,
    delivery_id: str,
    headers: Iterable[tuple[str, str]],
    body: bytes,
    *,
    payload: object,
    digest: bytes,
    kinds: bool,
) -> Checked | str:
    """Step 2 of the module docstring for a delivery of `hook`: `payload` is the JSON of `body` (None when it is none)
    and `digest` its SHA-256 (`store.body_digest`), `kinds` the switch `github_hook_kinds`. The refusal's reason, or
    the delivery to `keep`."""
    if len(body) > MAX_BODY:
        return SIZE
    if not isinstance(payload, dict):
        return "body"
    app_path = _app_path(hook, kinds)
    owner = deliveries.owner_of(payload, event if app_path else None)
    found = _speaks(hook, payload, event, owner, kinds)
    if isinstance(found, str):
        return found
    if app_path and found is None:  # the App webhook's own ping: its row is the App's account's, whatever it names
        owner = hook.owner
    raw = store.Raw(
        delivery_id,
        hook.id,
        event,
        deliveries.action_of(payload),
        owner,
        deliveries.repo_of(payload),
        deliveries.headers_of(headers),
        body,
        digest,
    )
    return Checked(raw, int(hook.app_id or 0), found)


def keep(connection: Any, checked: Checked, now: datetime) -> int | str | None:
    """Step 3 of the module docstring, in the caller's transaction: the `seq` of the stored delivery, None for one
    stored before, or the reason `installation`, counted here, for an `app` hook's installation nobody bound."""
    bound = checked.installation is not None
    if checked.installation is not None and not store.bound(connection, checked.app_id, checked.installation):
        store.count(connection, "refused", "installation", now)
        return "installation"
    stored = store.store_received(connection, checked.raw, now, locked=bound)
    if stored is not None:  # the relay hands it on at this commit, not at its next timed pass (`webhooks.jobs`)
        store.announce(connection)
    return stored
