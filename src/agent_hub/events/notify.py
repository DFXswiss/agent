"""Fan-out signals of new events: the PostgreSQL channel and the after-commit announcement.

**Channel.** Every newly stored event is notified once on `CHANNEL` when its transaction is committed (never on a
rollback), so every hub process (HUB-07's bus) learns of every committed event. Who sends it depends on the connection
that stores the event (`carried`):

- In a hub process the live bus sends it right after the commit, in a transaction of its own (`hold`,
  `agent_hub.stream.bus`). A transaction that ran `pg_notify` holds one lock of the whole database server until its
  commit is on the disk, so with the notification inside, all commits that store events went to the disk one after the
  other and waited for each other (ADR-1191, #3300). The bus's transaction writes nothing and waits for no disk.
- Without a bus (a command, a plain connection) the storing statement runs `pg_notify` itself, and PostgreSQL delivers
  it at the commit.

After the commit two notifications of one scope may overtake each other, and a process that dies between the commit
and the notification sends none; the listener closes both gaps by the `scope_seq`, which has none
(`agent_hub.stream.service`). One the bus fails to send it sends again, and an orderly stop of the hub sends what
is left, the jobs' last ones included (`agent_hub.stream.bus`, `agent_hub.app`); what cannot be sent then either is
lost and logged, a gap like that of a process that dies. When more messages wait than the bus keeps (`QUEUE_MAX`
there), one message that reports a gap takes their place, and every process resyncs its receivers. The payload is
canonical JSON with identifiers and the order, and the kind and session that tell a listener whether it needs the event
at all:
`{"org_id", "scope", "scope_id", "scope_seq", "kind", "session"}` (`session` null without one; well below the
8000-byte limit of PostgreSQL). A hub process reads a watched kind only when one of its streams watches the session
(13-work-vm.md section 13.6). It never carries content (other header fields, ciphertext, signatures); a listener reads
the event with `agent_hub.events.read`. `parse` checks a payload and returns it as `Appended`.

**Announcement.** After the caller's commit, `announce(stored)` handles every newly stored (not replayed) event:

- the browser frame `event {scope_id, scope_seq, event}` (for a watched kind its own frame, `browser_action`,
  `agent_hub.events.watched`) to the org's browsers through `agent_hub.stream.publish` (the stream
  filters by the scopes and watched sessions of each browser, HUB-07);
- the device hint `events {scope_id, scope_seq}` to every active device that reads the scope, except the author, only
  for a kind of `HINTED_KINDS`, the kinds a device acts on when it pulls them (ADR-1191, ADR-820: the hub decides what
  it hints). An event of another kind wakes no pull of a current runner: no device consumes it, or the device that
  needs it fetches it by its name (`FETCHED_KINDS`; its next pull returns it as well). A runner that names its kinds
  passes one it does not consume with its next pull (a hinted one or its period) by the scope's head, without
  receiving it; the next pull of an older one still returns it.
  Its `events` hint carries the internal field `UNCONSUMED` (`agent_hub.stream.publish`): the process holding the
  device's socket removes it and sends the hint only to a runner that did not announce
  `agent_hub.device.features.SELF_PULL`: such a runner waits for any pull to settle a remote subagent, so it keeps
  every hint until it updates. A hub process of an earlier release delivers it to every device. Never a watched kind,
  which device pulls never return;
- the internal signal `event.appended` (`agent_hub.signals`, ADR-027 section 4) with `event_id`, `org_id`, `scope`,
  `scope_id`, `scope_seq`, `kind`, `author_id`, `notify` (1 for a `whiteboard.entry` sent with `notify:true`, else
  0) and, when set, `wg_id`, `task_id`, `session_id` and `ref` (only when `ref` is identifier text in the sense of
  the signals module; read targets with `/` are left out). Subscribers (whiteboard projection and notifications,
  tasks) register in `<area>/signals.py:SUBSCRIBERS`; their failures never affect the request.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import psycopg

from agent_hub import signals
from agent_hub.crypto.encoding import canonical
from agent_hub.events import watched
from agent_hub.http.timing import TimedConnection
from agent_hub.stream.publish import UNCONSUMED, Audience, publish

if TYPE_CHECKING:  # the store imports this module
    from agent_hub.events.store import StoredEvent

LOG = logging.getLogger("agent_hub.events")
CHANNEL = "hub_events"
SIGNAL = "event.appended"
PAYLOAD_KEYS = frozenset({"org_id", "scope", "scope_id", "scope_seq", "kind", "session"})
_SCOPES = frozenset({"org", "wg"})
_KIND_RE = re.compile(r"[a-z][a-z0-9_]{0,63}(\.[a-z][a-z0-9_]{0,63}){0,3}")
_SIGNAL_TEXT_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
HINTED_KINDS = frozenset(
    {
        "prompt",
        "session.output",
        "session.status",
        "whiteboard.entry",
        "whiteboard.edit",
        "whiteboard.delete",
        "device.profile",
        "org.profile",
        "wg.profile",
        "member.profile",
        "task.meta",
        "task.agent_name",
        "settings.workgroup",
        "settings.skills",
    }
)
"""The kinds the device hint `events` announces: the kinds of the runner's consumers
(`agent_runner/<area>/consumers.py`, discovered by `agent_runner.inbox.dispatch.consumers`) but those of
`FETCHED_KINDS`. Every other kind only moves a device's cursor, so its hint would wake a pull nobody needs (ADR-1191).
A new consumer kind of the runner is added here or there in the same change
(`tests/platform/hub/events/test_hinted_kinds.py` fails without it); a kind leaves only once no supported runner
consumes it, or once every reader of a runner fetches it by its name."""
FETCHED_KINDS = frozenset({"operation.params", "operation.result"})
"""The kinds a runner consumes and the hub does not hint (ADR-1191): whoever on a device needs such an event knows its
operation and fetches exactly that event, also above the device's cursor (`agent_runner.inbox.pull.Inbox.fetch` with
`ahead`). These are the request of a subagent placed on the device and a further instruction to it
(`agent_runner.subagents.remote`; the device's state lists them and has its own hint), and the result of an operation
of another device (`agent_runner.operations.results.fetch_named`). Nearly every operation writes both, each of use to
a device or two at most, and a hint for each woke a pull of every device of the workgroup. The next pull of a device,
hinted or its period, still hands them to its consumers."""


@dataclass(frozen=True)
class Appended:
    """The content of one notification on `CHANNEL`."""

    org_id: UUID
    scope: str
    scope_id: UUID
    scope_seq: int
    kind: str = ""
    session_id: UUID | None = None


def payload(stored: StoredEvent) -> str:
    """The notification text of a stored event."""
    body = {
        "org_id": stored.org_id,
        "scope": stored.scope,
        "scope_id": stored.scope_id,
        "scope_seq": stored.scope_seq,
        "kind": stored.kind,
        "session": stored.session_id,
    }
    return canonical(body).decode("ascii")


def payload_around(stored: StoredEvent) -> tuple[str, str]:
    """`payload` of an event whose `scope_seq` only the database knows yet (`agent_hub.events.store.send_events`): the
    text before that number and the text after it. No value holds a quotation mark, so the key stands once."""
    key = '"scope_seq":'
    before, after = payload(stored).split(key)
    return before + key, after.removeprefix(str(stored.scope_seq))


def carried(connection: psycopg.Connection[Any]) -> bool:
    """Whether the live bus of this process sends the notifications of the connection's transactions after their commit
    (`hold`); otherwise the storing statement notifies (module docstring)."""
    return isinstance(connection, TimedConnection) and connection.carrier is not None


def hold(connection: psycopg.Connection[Any], stored: Iterable[StoredEvent]) -> None:
    """Leave the notifications of the stored events, in their order, to the live bus, which sends them once the running
    transaction is committed; only for a connection that is `carried`."""
    cast(TimedConnection, connection).hold([payload(event) for event in stored])


def _uuid(value: object) -> UUID:
    parsed = UUID(cast(str, value))
    if str(parsed) != value:
        raise ValueError("not a canonical UUID")
    return parsed


def parse(text: str) -> Appended:
    """A notification payload of `CHANNEL` (`ValueError` for anything else)."""
    data = json.loads(text)
    if not isinstance(data, dict) or set(data) != PAYLOAD_KEYS:
        raise ValueError("not an event notification")
    seq = data["scope_seq"]
    if data["scope"] not in _SCOPES or isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
        raise ValueError("not an event notification")
    kind, session = data["kind"], data["session"]
    if not isinstance(kind, str) or _KIND_RE.fullmatch(kind) is None:
        raise ValueError("not an event notification")
    return Appended(
        _uuid(data["org_id"]),
        cast(str, data["scope"]),
        _uuid(data["scope_id"]),
        seq,
        kind,
        None if session is None else _uuid(session),
    )


def signal_ids(stored: StoredEvent) -> dict[str, UUID | int | str]:
    """The identifiers of the `event.appended` signal of a stored event."""
    ids: dict[str, UUID | int | str] = {
        "event_id": UUID(stored.id),
        "org_id": UUID(stored.org_id),
        "scope": stored.scope,
        "scope_id": UUID(stored.scope_id),
        "scope_seq": stored.scope_seq,
        "kind": stored.kind,
        "author_id": UUID(stored.author_id),
        "notify": int(stored.notify),
    }
    for name, value in (("wg_id", stored.wg_id), ("task_id", stored.task_id), ("session_id", stored.session_id)):
        if value is not None:
            ids[name] = UUID(value)
    if _SIGNAL_TEXT_RE.fullmatch(stored.ref):
        ids["ref"] = stored.ref
    return ids


def announce(stored: list[StoredEvent]) -> None:
    """Frames, hints and the signal of every newly stored event, after the commit (module docstring)."""
    for item in stored:
        if item.replayed:
            continue
        try:
            _announce(item)
        except Exception:  # the event is committed: a failing fan-out never turns it into an error
            LOG.error("announcing event %s failed", item.id, exc_info=True)


def _announce(item: StoredEvent) -> None:
    data = {"scope_id": item.scope_id, "scope_seq": item.scope_seq, "event": item.event}
    publish(Audience("org", UUID(item.org_id)), watched.frame_of(item.kind), data)
    if item.kind not in watched.KINDS:  # device pulls never return watched kinds
        hinted: dict[str, object] = {"scope_id": item.scope_id, "scope_seq": item.scope_seq}
        if item.kind not in HINTED_KINDS:
            # no device waits for a hint of it: marked, so it reaches only runners without `wait.self_pull` (docstring)
            hinted[UNCONSUMED] = True
        for device in sorted(item.devices):
            publish(Audience("device", UUID(device)), "events", hinted)
    signals.emit(SIGNAL, **signal_ids(item))
