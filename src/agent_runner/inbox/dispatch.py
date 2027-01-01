"""Consumers of verified inbound events (05-runner.md sections 2.3 and 2.4; ADR-039).

Other areas receive the events the inbox pulled **after** they passed verification (E1-E5 with the author's right at
`lh`, decryption with a held scope key) by registering consumers in `agent_runner/<area>/consumers.py:CONSUMERS`, a
sequence of `Consumer(name, kinds, handle)`; areas are discovered in sorted order (`registry.discover`), names are
unique and every kind must be an event kind of `crypto.log.events.KIND_RULES`.

`handle(context, conn, event)` runs inside the transaction that keeps the event's position. An event reaches it on one
of two ways, and a consumer cannot tell them apart:

- the pull hands over a scope's events in their order and advances the cursor in the same transaction, so a
  consumer's own writes and the cursor commit together. A consumer that raises rolls it back: the cursor stays, the
  scope is retried at the next pull and its later events wait;
- a named fetch (`inbox.pull`, `Inbox.fetch`) hands over one event ahead of the cursor, or one below the position the
  scope was begun at, and leaves the cursor where it is. A consumer that raises fails that fetch alone.

So the order per scope holds within the pull only: a consumer may get a later event before an earlier one, and never
takes the last arrival for the latest event (it compares the signed header). One daemon hands an event over once; after
a restart it may come again, so every consumer keys its effects on the event's ID (at-least-once).

`committed(context, event)` of a consumer runs once that transaction is committed, for an opened event: it wakes a loop
that reads what `handle` wrote and would find nothing before. It may come for an event `handle` left alone, it is lost
with the process, and it must not raise.

An event that passed E1-E5 but is sealed with an epoch this device holds no key of and will never get (`key_missing`),
or whose body opens to something other than an object (else refused `header_invalid`), is skipped, unless a consumer
of its kind names `unopened`: that handle then gets it with `opened` False and an empty
`body` (the header and the sealed form are verified), so a setting the device cannot read is known as unreadable
instead of missing (the skill sources, ADR-433 section 1).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from agent_runner import registry
from agent_runner.crypto.log.events import KIND_RULES
from agent_runner.errors import RunnerError

EVENT_KINDS = frozenset(rule.kind for rule in KIND_RULES)
_NAME_RE = re.compile(r"[a-z][a-z0-9._-]{0,63}")


@dataclass(frozen=True)
class VerifiedEvent:
    """An inbound event that passed every check, with its decrypted body."""

    org_id: str
    scope: str
    scope_id: str
    scope_seq: int
    received_at: str
    header: Mapping[str, object]
    body: Mapping[str, object]
    sealed: Mapping[str, object]
    """The event as received (header, ct, sig), e.g. to forward or to store."""
    opened: bool = True
    """False for an event of an epoch this device holds no key of (`body` is empty; module docstring)."""

    @property
    def kind(self) -> str:
        return str(self.header["kind"])

    @property
    def event_id(self) -> str:
        return str(self.header["id"])

    @property
    def author(self) -> str:
        return str(self.header["author"])


Handle = Callable[[Any, AsyncConnection[Any], VerifiedEvent], Awaitable[None]]


@dataclass(frozen=True)
class Consumer:
    name: str
    kinds: frozenset[str]
    handle: Handle
    unopened: Handle | None = None
    """Also take the events of its kinds that this device cannot open (module docstring)."""
    committed: Callable[[Any, VerifiedEvent], None] | None = None
    """What follows the commit (module docstring)."""


def consumers(package: str = registry.ROOT_PACKAGE) -> list[Consumer]:
    """The registered consumers in area order (`<area>/consumers.py:CONSUMERS`)."""
    found: list[Consumer] = []
    seen: set[str] = set()
    for area, value in registry.discover("consumers", "CONSUMERS", package):
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise RunnerError("registry_invalid", f"{area}.consumers")
        for item in value:
            valid = (
                isinstance(item, Consumer)
                and _NAME_RE.fullmatch(item.name) is not None
                and bool(item.kinds)
                and item.kinds <= EVENT_KINDS
            )
            if not valid:
                raise RunnerError("registry_invalid", f"{area}.consumers")
            if item.name in seen:
                raise RunnerError("registry_duplicate", item.name)
            seen.add(item.name)
            found.append(item)
    return found
