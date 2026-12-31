"""The content of a delivery GitHub's redeliveries did not bring, taken in from GitHub's own record (ADR-2032, amendment
of 2026-12-31).

After the last ask of a gap (`askstore.MAX_ASKS`) GitHub still keeps the delivery for the rest of its three days. The
ledger's job then reads it with its content (`GET /app/hook/deliveries/{id}` with the App's JWT, `redelivery`, step 7)
and gives it to this module, which closes the gap:

- **Taken in** (`stored`): the delivery passes the checks of the webhook route and is stored as the route stores it, by
  the same functions (`agent_hub.webhooks.intake`): its size, its event and delivery ID, its owner or installation, the
  replay guard. The relay and the projector then hand it on like any other stored delivery. One the hub stored
  meanwhile (`held`) closes the gap the same way.
- **Refused** (`settled`): a refusal the route would repeat (`store.SETTLED`), counted as the route counts it.
- **No content** (`expired`): GitHub does not know the attempt any more (`404`, `410`, `422`), answers without a
  payload or with more than the client reads, or names another delivery than the gap's (`mismatch`). What it said is
  then read at GitHub: the pull reader reads the repository the gap names once more as a whole (`read_again`, its
  reconciliation: pull requests, branches, checks and reviews). GitHub's list names neither the pull request nor the
  commit of a delivery, so the repository is the closest there is; a gap that names none leaves it to the regular
  reconciliation of every repository. The gap still counts as lost for good, as every one that closes without its
  delivery (`mirrored.LOST`, `ghmirror.losses`).
- **No hook** (`no_hook`): the hub cannot tell which of its hooks the delivery belongs to, so nobody may speak for it
  yet; the gap stays open and is read again.

**What proves the delivery.** The route proves a posted body by the hook's signature. Here GitHub itself is the proof:
the hub asked GitHub's API over TLS, with a request signed by the App's private key, for an attempt GitHub listed for
that App's webhook. The signature cannot be checked again, since GitHub answers the payload as parsed JSON and not as
the bytes it signed. So the stored body is that JSON written anew, its digest is of these bytes, and the stored headers
leave the signatures out: a row without one came this way. Nothing else of the route's checks is left out.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.deliveryledger import askstore, listing, store

LOG = logging.getLogger("agent_hub.deliveryledger")
TAKEN, HELD, REFUSED, GONE, MISMATCH, NO_HOOK = "taken", "held", "refused", "gone", "mismatch", "no_hook"
OUTCOMES = (TAKEN, HELD, REFUSED, GONE, MISMATCH, NO_HOOK)
"""What the content of a lost delivery came to (module docstring)."""
_CLOSES = {TAKEN: "stored", HELD: "stored", REFUSED: "settled", GONE: "expired", MISMATCH: "expired"}


def body_of(payload: dict[str, Any]) -> bytes:
    """The payload as GitHub writes a body, compact and in UTF-8; a text UTF-8 cannot hold is escaped."""
    try:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    except UnicodeEncodeError:
        return json.dumps(payload, separators=(",", ":")).encode()


def _checked(run: Any, content: listing.Content) -> Any:
    """The delivery the route's checks accept (`intake.Checked`), the reason they refuse it, or None when no hook of
    the hub is known for it."""
    from agent_hub.webhooks import intake  # noqa: PLC0415 - the hub's request pipeline, which only this needs
    from agent_hub.webhooks.store import body_digest  # noqa: PLC0415

    named = intake.named(content.headers.get)
    if named is None:
        return "headers"
    app_id = int(run.source.hook.partition(":")[2])  # `app:<App ID>`: no other kind has a source (`sources`)
    with transaction(run.pool) as connection:
        hook = askstore.hub_hook(connection, content.headers.get("x-github-hook-id"), app_id, run.now_of())
    if hook is None:
        return None
    body = body_of(content.payload)
    sent = [(name, value) for name, value in content.headers.items() if not name.startswith("x-hub-signature")]
    return intake.check(
        hook,
        named[0],
        content.delivery_id,
        sent,
        body,
        payload=content.payload,
        digest=body_digest(body),
        kinds=run.kinds,
    )


def _kept(connection: Any, checked: Any, now: Any) -> tuple[str, str | None]:
    """Store what the checks accepted and count a refusal, as the route does: the outcome and the refusal's reason."""
    from agent_hub.webhooks import intake  # noqa: PLC0415 - as `_checked`
    from agent_hub.webhooks.store import count  # noqa: PLC0415

    found = checked if isinstance(checked, str) else intake.keep(connection, checked, now)
    if found is None:
        count(connection, "refused", "replay", now)
        return HELD, None
    if not isinstance(found, str):
        return TAKEN, None
    if isinstance(checked, str):  # `intake.keep` counted its own
        count(connection, "refused", found, now)
    return REFUSED, store.SETTLED[intake.REFUSALS[found][1]]


def take_in(run: Any, gap: askstore.Due, content: listing.Content | None) -> str:
    """Close `gap` by what GitHub answered of its content (module docstring), None when it has none; the outcome. The
    delivery is stored and its gap closed in one lease-checked transaction, so neither is there without the other."""
    from agent_hub.webhooks.sizes import SIZES  # noqa: PLC0415 - as `_checked`

    outcome = GONE
    reason: str | None = None
    checked: Any = None
    if content is not None and content.delivery_id != gap.delivery_id:
        outcome = MISMATCH
    elif content is not None:
        checked = _checked(run, content)
        outcome = NO_HOOK if checked is None else outcome
    now = run.now_of()
    with run.write() as connection:
        if checked is not None:
            outcome, reason = _kept(connection, checked, now)
        askstore.note_hold(connection, run.hook, None, now)  # GitHub answered: the hook's holds in a row end
        closed = (
            []
            if outcome == NO_HOOK
            else askstore.close_content(
                connection, run.hook, gap.delivery_id, by=_CLOSES[outcome], reason=reason, now=now
            )
        )
        store.count_open(connection, run.hook, (), closed, now)
    if closed:
        run.count("closed", _CLOSES[outcome], len(closed))
    if outcome == TAKEN:
        SIZES.stored(checked.raw.event, len(checked.raw.body))
    if outcome in (GONE, MISMATCH):
        read_again(run, gap)
    LOG.warning("deliveryledger.compare hook=%s content of a lost delivery %s (%s)", run.hook, outcome, reason or "-")
    return outcome


def read_again(run: Any, gap: askstore.Due) -> None:
    """Let the pull reader read the repository of a delivery GitHub cannot give any more once more as a whole (module
    docstring). The reader's queue lives in the process: what a restart loses the regular reconciliation reads."""
    from agent_hub.pulls.queue import QUEUE, Key  # noqa: PLC0415 - the reader's module, which only this needs

    if gap.repository_id is None:
        return
    with transaction(run.pool) as connection:
        found = askstore.repositories(connection, gap.repository_id)
    for repo_id in found:
        QUEUE.enqueue(Key.repo(repo_id), "reconcile")
