"""The content of a delivery GitHub's redeliveries did not bring, taken in from GitHub's own record (ADR-2032, amendment
of 2026-12-31).

After the last ask of a gap (`askstore.MAX_ASKS`) GitHub still keeps the delivery for the rest of its three days. The
ledger's job then reads it with its content (`GET /app/hook/deliveries/{id}` with the App's JWT, `redelivery`, step 7)
and gives it to this module, which closes the gap:

- **Taken in** (`stored`): the delivery passes the checks of the webhook route and is stored as the route stores it, by
  the same functions (`agent_hub.webhooks.intake`): its size, its event and delivery ID, its owner or installation, the
  replay guard. The relay and the projector then hand it on like any other stored delivery. One the hub stored
  meanwhile (`held`) closes the gap the same way.
- **Refused** (`settled`): a refusal the route would repeat (`store.SETTLED`), counted as the route counts it. One for
  the owner of a delivery whose repository the mirror holds, or that names none (`askstore.ours`), settles nothing,
  since the hub reads that repository or may read it: the gap closes `expired` with the reason it had, is a loss for
  every reader (`ghmirror.losses` leaves the reason `owner` out), and its repository is read once more as below.
- **No content** (`expired`): GitHub does not know the attempt any more (`404`, `410`) or answers without a payload
  (`gone`), or the answer or its headers name another delivery or event than the gap's (`mismatch`). An answer that
  cannot be read never comes here: it is asked again (`redelivery`, step 7). What the delivery said is then read at
  GitHub: the pull reader reads the repository the gap names once more as a whole (`read_again`, its
  reconciliation: pull requests, branches, checks and reviews). GitHub's list names neither the pull request nor the
  commit of a delivery, so the repository is the closest there is; a gap that names none leaves it to the regular
  reconciliation of every repository. The gap still counts as lost for good, as every one that closes without its
  delivery (`mirrored.LOST`, `ghmirror.losses`).
- **No hook** (`no_hook`): nothing proves which hook of the hub signed the App's webhook when GitHub sent the delivery,
  or that hook is no longer active, so nobody may speak for the delivery. Nothing is then read, taken in or settled, and
  no bound counts it: the gap stays open and is looked at again an hour later (`redelivery`, step 7), until it expires
  and counts as lost. The repository it names is read once more meanwhile, as above.
  Only a hook retired while the read was out ends an answered read so; that gap is due again like the others.

**Which hook speaks for it.** The hook GitHub signed the App's webhook with when it sent the delivery, of either kind;
the delivery is then judged as the route judges one posted with that hook's secret: an `owner` hook speaks for its own
owner alone, an `app` hook for a bound installation. Judged by another hook, a delivery of the right owner would be
refused for good and its loss hidden. The evidence is GitHub's own list of that webhook (`ledger._accepted`, `signing`):
the same hook verified a delivery the list names accepted (`2XX`) and the hub holds both before and after the lost one,
and no other hook one between them. One side alone proves nothing: the secret may have moved to another hook since.

The delivery ID comes from GitHub's answer to the App's JWT and from nothing posted to the hub, and the stored
row names the hook whose secret verified its signature. Whoever holds only another hook's secret can store rows as they
like, but none under an ID of that list: GitHub's IDs are random, so one would have to be known before GitHub delivers
it, and GitHub's own try would then be answered `409` and not `2XX`. No header of a request is trusted: one such as
`X-GitHub-Hook-ID` lies outside the signature. A later try of a delivery held already, answered `409`, proves nothing,
and neither does a row this module stored, which no signature verified (`store.stored_of`).

**The order of the writes.** The insert of a stored delivery holds the lock of the order of arrival, for which every
post to the webhook route waits. So the gap's own writes come first and the store last (`_keep`), and the commit ends
the lock. Where the store refuses the delivery (`installation`), that transaction is rolled back and another one closes
the gap with the refusal.

**What proves the delivery.** The route proves a posted body by the hook's signature. Here GitHub itself is the proof:
the hub asked GitHub's API over TLS, with a request signed by the App's private key, for an attempt GitHub listed for
that App's webhook. The signature cannot be checked again, since GitHub answers the payload as parsed JSON and not as
the bytes it signed. So the stored body is that JSON written anew, its digest is of these bytes, and the stored headers
leave the signatures out: a row without one came this way. Nothing else of the route's checks is left out.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.db.pool import transaction
from agent_hub.deliveryledger import askstore, listing, store

LOG = logging.getLogger("agent_hub.deliveryledger")
TAKEN, HELD, REFUSED, GONE, MISMATCH, NO_HOOK = "taken", "held", "refused", "gone", "mismatch", "no_hook"
OUTCOMES = (TAKEN, HELD, REFUSED, GONE, MISMATCH, NO_HOOK)
"""What the content of a lost delivery came to (module docstring)."""
_CLOSES = {TAKEN: "stored", HELD: "stored", REFUSED: "settled", GONE: "expired", MISMATCH: "expired"}
READ: dict[tuple[str, str], datetime] = {}
"""The gaps, by hook and delivery, whose repository this process asked to be read once more, and when (`read_again`)."""
READ_KEPT = timedelta(days=3)
"""How long `READ` keeps a gap: no gap stays open longer than GitHub's three days."""


def body_of(payload: dict[str, Any]) -> bytes:
    """The payload as GitHub writes a body, compact and in UTF-8; a text UTF-8 cannot hold is escaped."""
    try:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    except UnicodeEncodeError:
        return json.dumps(payload, separators=(",", ":")).encode()


class _Refused(Exception):
    """The store refused the delivery for `reason`: the transaction that closed its gap `stored` is rolled back."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _another(gap: askstore.Due, content: listing.Content) -> bool:
    """Whether the answer or its headers name another delivery than the gap's, or another event than GitHub's list
    named for it (None: only the delivery is compared). Headers the route could not read are its refusal `headers`."""
    from agent_hub.webhooks import intake  # noqa: PLC0415 - the hub's request pipeline, which only this needs

    if content.delivery_id != gap.delivery_id:
        return True
    named = intake.named(content.headers.get)
    if named is None:
        return False
    event, delivery_id = named
    return delivery_id != gap.delivery_id or (gap.event is not None and event != gap.event)


def speaks(run: Any, hook_id: UUID) -> Any:
    """The hub's hook `hook_id` (`webhooks.store.Hook`) while it is active now, None otherwise."""
    from agent_hub.webhooks.store import active_hook  # noqa: PLC0415 - as `_another`

    with transaction(run.pool) as connection:
        return active_hook(connection, hook_id, run.now_of())


def _checked(run: Any, content: listing.Content, hook_id: UUID) -> Any:
    """The delivery the route's checks accept for the proven hook `hook_id` (`intake.Checked`), the reason they refuse
    it, or None when that hook is no longer active."""
    from agent_hub.webhooks import intake  # noqa: PLC0415 - as `_another`
    from agent_hub.webhooks.store import body_digest  # noqa: PLC0415

    named = intake.named(content.headers.get)
    if named is None:
        return "headers"
    hook = speaks(run, hook_id)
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


def _close(
    run: Any, connection: Any, gap: askstore.Due, outcome: str, *, reason: str | None, now: datetime
) -> list[str]:
    """The gap's own writes: GitHub answered, so the hook's holds in a row end, and the gap closes by `outcome` with
    the refusal's `reason` and is no longer counted open (`NO_HOOK` leaves it open); the reasons of the closed gaps."""
    askstore.note_hold(connection, run.hook, None, now)
    if outcome == NO_HOOK:
        return []
    closed = askstore.close_content(connection, run.hook, gap.delivery_id, by=_CLOSES[outcome], reason=reason, now=now)
    store.count_open(connection, run.hook, (), closed, now)
    return closed


def _keep(run: Any, gap: askstore.Due, checked: Any, now: datetime) -> tuple[str, list[str]]:
    """Close the gap `stored` and store its delivery last, in one lease-checked transaction (module docstring, the order
    of the writes): `TAKEN`, or `HELD` for one the hub holds already, and the reasons of the closed gaps. `_Refused`
    when the store refuses it: nothing is written. A replay is counted after the commit, as the route counts it."""
    from agent_hub.webhooks import intake  # noqa: PLC0415 - as `_another`
    from agent_hub.webhooks.store import count  # noqa: PLC0415

    with run.write() as connection:
        closed = _close(run, connection, gap, TAKEN, reason=None, now=now)
        found = intake.keep(connection, checked, now)
        if isinstance(found, str):
            raise _Refused(found)
    if found is not None:
        return TAKEN, closed
    with transaction(run.pool) as connection:
        count(connection, "refused", "replay", now)
    return HELD, closed


def _settle(
    run: Any, gap: askstore.Due, outcome: str, refusal: str | None, now: datetime
) -> tuple[list[str], str | None]:
    """Close the gap of a delivery that is not stored, in one lease-checked transaction, with its `refusal` counted as
    the route counts it; the reasons of the closed gaps and how they closed. A refusal for the owner of a delivery whose
    repository the mirror holds closes the gap `expired` with the reason it had (module docstring, "Refused")."""
    from agent_hub.webhooks import intake  # noqa: PLC0415 - as `_another`
    from agent_hub.webhooks.store import count  # noqa: PLC0415

    reason = None if refusal is None else store.SETTLED[intake.REFUSALS[refusal][1]]
    with run.write() as connection:
        if reason == "owner" and askstore.ours(connection, gap.repository_id):
            outcome, reason = GONE, None
        closed = _close(run, connection, gap, outcome, reason=reason, now=now)
        if refusal is not None:
            count(connection, "refused", refusal, now)
    return closed, _CLOSES.get(outcome)


def _judged(run: Any, gap: askstore.Due, content: listing.Content | None, hook_id: UUID) -> tuple[str, Any]:
    """What GitHub's answer comes to before anything is written: the outcome, with the refusal's reason for `REFUSED`
    and the delivery to store (`intake.Checked`) for `TAKEN`."""
    if content is None:
        return GONE, None
    if _another(gap, content):
        return MISMATCH, None
    checked = _checked(run, content, hook_id)
    if checked is None:
        return NO_HOOK, None
    return (REFUSED if isinstance(checked, str) else TAKEN), checked


def take_in(run: Any, gap: askstore.Due, content: listing.Content | None, hook_id: UUID) -> str:
    """Close `gap` by what GitHub answered of its content (module docstring), None when it has none, judged for the
    proven hook `hook_id`; the outcome. The delivery is stored and its gap closed in one lease-checked transaction, so
    neither is there without the other."""
    from agent_hub.webhooks.sizes import SIZES  # noqa: PLC0415 - as `_another`

    outcome, found = _judged(run, gap, content, hook_id)
    refusal: str | None = found if outcome == REFUSED else None
    now = run.now_of()
    closed: list[str] = []
    how: str | None = "stored"
    if outcome == TAKEN:
        try:
            outcome, closed = _keep(run, gap, found, now)
        except _Refused as refused:
            outcome, refusal = REFUSED, refused.reason
    if outcome not in (TAKEN, HELD):
        closed, how = _settle(run, gap, outcome, refusal, now)
    if closed and how is not None:
        run.count("closed", how, len(closed))
    if outcome == TAKEN:
        SIZES.stored(found.raw.event, len(found.raw.body))
    if how == "expired":  # no content, or a refusal that settles nothing: the delivery is lost
        read_again(run, gap)
    LOG.warning("deliveryledger.compare hook=%s content of a lost delivery %s (%s)", run.hook, outcome, refusal or "-")
    return outcome


def read_again(run: Any, gap: askstore.Due) -> None:
    """Let the pull reader read the repository of a delivery GitHub cannot give any more, or that nobody may judge, once
    more as a whole (module docstring): once a gap and process (`READ`), however often the gap comes due. The reader
    runs in the hub, so the mirror process tells it (`queue.read_repository`, ADR-4716 section 4); a gap whose read
    could not be asked for is not noted as read. What a restart or a lost message loses the regular reconciliation
    reads."""
    from agent_hub.pulls import queue  # noqa: PLC0415 - the reader's module, which only this needs

    key, now = (run.hook, gap.delivery_id), run.now_of()
    if gap.repository_id is None or key in READ:
        return
    with transaction(run.pool) as connection:
        found = askstore.repositories(connection, gap.repository_id)
    asked = [queue.read_repository(repo_id) for repo_id in found]
    if not all(asked):
        return
    for old in [item for item, at in READ.items() if now - at > READ_KEPT]:
        del READ[old]
    READ[key] = now
