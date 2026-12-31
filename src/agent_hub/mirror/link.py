"""What the hub and the mirror process tell each other (ADR-4716 section 4).

The channel is PostgreSQL's `NOTIFY` on `duty.CHANNEL`, one JSON object per message with the sender (`i`) and the kind
(`k`):

- `told`: the pull requests the reconciliation changed (`p`, pairs of repository and number); the hub announces them,
  which begins `pulls.ready` at once (`agent_hub.pulls.told.announce`).
- `again`: a repository whose waiting pull requests are to be decided again (`agent_hub.automerge.heads.decide_again`).
- `asked`: whose stored level of the merge an event of the mirror process may have changed (`a`, the keys, and `t`, the
  organizations told in any case); the hub stores the answers anew at once (`agent_hub.automerge.asked.ask`).
- `guard`: the GitHub quota the sender knows (`agent_hub.mirror.quota`), sent when it changed, at most once per look of
  the duty.
- `hello`: a process connected; the others say their quota again.

The frames of the mirror process for browsers go over the hub's own channel (`agent_hub.stream.bus`), so the hub
delivers them as those of any other hub process.

Nothing depends on a message alone: a notification lost with a connection leaves the work in the database, where the
jobs find it at their interval, and the hub looks at everything once after it connected again (`Link.connected`).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Collection, Iterable
from typing import Any
from uuid import UUID

from agent_hub.automerge import asked, heads, hubdecide
from agent_hub.crypto.ids import uuid7
from agent_hub.mirror import duty, quota
from agent_hub.pulls import told
from agent_hub.stream import bus
from agent_hub.stream.publish import LIVE, Published
from agent_hub.stream.service import EVENT_FRAMES

LOG = logging.getLogger("agent_hub.mirror")
KEYS_PER_MESSAGE = 100
"""The pull requests of one message: 100 of them stay below the 8000 bytes of a notification."""
_BY_ID = (asked.ORG, asked.REPO, asked.TASK, asked.PULL)
"""The kinds of `asked.Key` whose first value is an ID of the hub."""


def _key(sent: list[Any]) -> asked.Key:
    """A key of the message `asked` as `agent_hub.automerge.asked` keeps it."""
    kind, *of = sent
    return (kind, UUID(of[0]), *of[1:]) if kind in _BY_ID else (kind, *of)


class Link:
    """The messages of one process (module docstring)."""

    def __init__(self, context: Any, role: str) -> None:
        self._context = context
        self.role = role
        self.instance = str(uuid7())
        self._said: quota.Word | None = None

    # --- sending ---

    def send(self, kind: str, **body: Any) -> None:
        """Send one message now; a failure is logged (module docstring: nothing depends on it alone)."""
        text = json.dumps({"i": self.instance, "k": kind, **body}, separators=(",", ":"))
        self._notify([(duty.CHANNEL, text)])

    def _notify(self, messages: list[tuple[str, str]]) -> None:
        try:
            with self._context.pool.connection() as connection:
                connection.execute(bus.NOTIFY_ALL, ([name for name, _ in messages], [text for _, text in messages]))
        except Exception:
            LOG.error("mirror link: %d message(s) could not be sent", len(messages), exc_info=True)

    def announce(self, keys: Iterable[told.Key]) -> None:
        """The place of `told.announce` in the mirror process: the hub announces."""
        found = [[str(repo), number] for repo, number in keys]
        for start in range(0, max(len(found), 1), KEYS_PER_MESSAGE):
            self.send("told", p=found[start : start + KEYS_PER_MESSAGE])

    def again(self, repo: UUID) -> None:
        """The place of `heads.decide_again` in the mirror process: the hub decides."""
        self.send("again", repo=str(repo))

    def ask(self, keys: list[asked.Key], tell: Collection[UUID] = ()) -> None:
        """The place of `asked.ask` in the mirror process: the hub stores the answers."""
        found = [[str(part) if isinstance(part, UUID) else part for part in key] for key in keys]
        for start in range(0, len(found), KEYS_PER_MESSAGE):
            self.send("asked", a=found[start : start + KEYS_PER_MESSAGE], t=[str(org) for org in tell])

    def publish(self, item: Published) -> None:
        """A frame published in the mirror process, for the hub's streams and sockets (`stream.publish.Publisher`)."""
        if item.audience.kind != "device" and item.frame in EVENT_FRAMES:
            return  # events reach every process through their own channel, as in the hub (`stream.service`)
        self._notify([(bus.STREAM_CHANNEL, bus.encode(self.instance, item))])

    def tick(self) -> None:
        """After each look of the duty: say the quota when it changed since it was last said."""
        word = quota.word(self._context.config)
        if word != self._said:
            self.send("guard", w=word)
            self._said = word

    def connected(self) -> None:
        """The duty's connection listens: ask for the quota of the others, and in the hub look at everything a lost
        message may have named."""
        self._said = None
        self.send("hello")
        if self.role == duty.HUB:
            told.announce([])
            hubdecide.again(every=True)
            asked.every()

    # --- receiving ---

    def take(self, text: str) -> None:
        """One message of the channel; the process's own ones change nothing."""
        body = json.loads(text)
        if body["i"] == self.instance:
            return
        found: Callable[[dict[str, Any]], None] | None = {
            "told": self._take_told,
            "again": self._take_again,
            "asked": self._take_asked,
            "guard": self._take_guard,
            "hello": self._take_hello,
        }.get(body["k"])
        if found is not None:
            found(body)

    def _take_told(self, body: dict[str, Any]) -> None:
        if self.role == duty.HUB:
            told.announce([(UUID(repo), int(number)) for repo, number in body["p"]])

    def _take_again(self, body: dict[str, Any]) -> None:
        if self.role == duty.HUB:
            heads.decide_again(UUID(body["repo"]))

    def _take_asked(self, body: dict[str, Any]) -> None:
        if self.role == duty.HUB:
            asked.ask([_key(sent) for sent in body["a"]], [UUID(org) for org in body["t"]])

    def _take_guard(self, body: dict[str, Any]) -> None:
        quota.take(self._context.config, body["w"], self._context.clock().timestamp())

    def _take_hello(self, _body: dict[str, Any]) -> None:
        self._said = None

    # --- the mirror process's side ---

    def attach(self) -> None:
        """In the mirror process: what its jobs announce, decide again, ask for and publish goes to the hub."""
        told.relay(self.announce)
        heads.relay(self.again)
        asked.relay(self.ask)
        LIVE.attach(self)

    def detach(self) -> None:
        LIVE.detach(self)
        asked.relay(None)
        heads.relay(None)
        told.relay(None)
