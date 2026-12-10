"""Inbox consumer of this area (ADR-039): keeps every verified `prompt` event for its delivery (`queue.keep`).

The inbox already checked E1-E5 with the author's right `wg:write` at `lh` and decrypted the event with a held scope
key; the consumer additionally requires that the prompt addresses a task (header `session` and `ref` empty, 03-api.md
section 10; `prompt_misrouted`) and that its author still has that right in the verified head (`check_right_at_head`,
E5 at receipt like the hub; `author_not_writer`: the author chose `lh`, and the author's prompt starts a turn of the
task) - otherwise it is refused and audited like every other failed inbound check, while the read projection
(`queries`) keeps it as history and a delivery row adopted for it from the hub's delivered list still gets its task and
place (`queue.place`: it was delivered while its author had the right, and an older prompt of its task stays stale) -
and keeps the event as received with the author's signing key from the verified log at `lh`, so it is opened again only
into memory when it is delivered. Its acting author (`author_id`, HOT-14) is the author's user when a user's agent wrote
it (ADR-082: `OrgState.acting`), so the audit names that user for the agent's prompt; a support person's prompt
(ADR-096) is kept with the key of its root certification and names that person. Either way the turn's connections
follow the task, not the author (KONZEPT E-71, ADR-636). A new prompt wakes the delivery.
"""

from __future__ import annotations

from typing import Any, cast

from psycopg import AsyncConnection

from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.events import check_right_at_head, kind_rule
from agent_runner.crypto.log.state import USER
from agent_runner.inbox.dispatch import Consumer, VerifiedEvent
from agent_runner.orgs import audit
from agent_runner.orgs.book import book_for
from agent_runner.prompts import deliver, queue
from agent_runner.prompts.verify import MISROUTED, addresses_task
from agent_runner.sync.runtime import runtime

RULE = kind_rule("prompt", "wg", USER)
"""The kind rule of a prompt (an agent or a support person writes it as a user, `crypto.log.events`)."""


async def keep_prompt(context: Any, conn: AsyncConnection[Any], event: VerifiedEvent) -> None:
    book = book_for(context)
    log = book.log(event.org_id)
    lh = event.header["lh"]
    assert log is not None
    assert isinstance(lh, int)
    code = None if addresses_task(event.header) else MISROUTED
    if code is None:
        try:
            check_right_at_head(RULE, log, event.header, book.support_roster())
        except CryptoError as refused:
            code = refused.code
            # it may have been delivered while its author had the right: its place still counts for the stale check
            await queue.place(conn, event.header, event.scope_seq)
    if code is not None:
        await audit.reject(
            context,
            cast(Any, runtime(context)),
            conn,
            source="event",
            code=code,
            target_kind="event",
            target_id=event.event_id,
        )
        return
    at = log.states[lh]
    stored = await queue.keep(
        conn,
        header=event.header,
        scope_seq=event.scope_seq,
        author_sig=book.author_sig(event.org_id, lh, event.author),
        sealed=event.sealed,
        author_id=at.acting(event.author),
    )
    found = deliver.existing(context)
    if stored and found is not None:
        found.wake()


CONSUMERS = [Consumer("prompts.events", frozenset({"prompt"}), keep_prompt)]
