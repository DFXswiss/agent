"""What the hub and the mirror process tell each other (ADR-4716 section 4).

The channel is PostgreSQL's `NOTIFY` on `duty.CHANNEL`, one JSON object per message with the sender (`i`) and the kind
(`k`):

- `told`: the pull requests the reconciliation changed (`p`, pairs of repository and number); the hub announces them,
  which begins `pulls.ready` at once (`agent_hub.pulls.told.announce`).
- `again`: a repository whose waiting pull requests are to be decided again (`agent_hub.automerge.heads.decide_again`).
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
from collections.abc import Callable, Iterable
from contextlib import nullcontext
from typing import Any
from uuid import UUID

from agent_hub.automerge import heads, hubdecide
from agent_hub.crypto.ids import uuid7
from agent_hub.mirror import duty, quota
from agent_hub.pulls import told
from agent_hub.stream import bus
from agent_hub.stream.publish import LIVE, Published
from agent_hub.stream.service import EVENT_FRAMES

LOG = logging.getLogger("agent_hub.mirror")
KEYS_PER_MESSAGE = 100
"""The pull requests of one message: 100 of them stay below the 8000 bytes of a notification."""


class Link:
    """The messages of one process (module docstring)."""

    def __init__(self, context: Any, role: str) -> None:
        self._context = context
        self.role = role
        self.instance = str(uuid7())
        self._said: quota.Word | None = None

    # --- sending ---

    def send(self, kind: str, *, over: Any = None, **body: Any) -> None:
        """Send one message now, on the thread of the duty `over` its own connection (`duty.Duty`), else over the lanes'
        pool; a failure is logged (module docstring: nothing depends on it alone)."""
        text = json.dumps({"i": self.instance, "k": kind, **body}, separators=(",", ":"))
        self._notify([(duty.CHANNEL, text)], over)

    def _notify(self, messages: list[tuple[str, str]], over: Any = None) -> None:
        lent = self._context.pool.connection if over is None else lambda: nullcontext(over)
        try:
            with lent() as connection:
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

    def publish(self, item: Published) -> None:
        """A frame published in the mirror process, for the hub's streams and sockets (`stream.publish.Publisher`)."""
        if item.audience.kind != "device" and item.frame in EVENT_FRAMES:
            return  # events reach every process through their own channel, as in the hub (`stream.service`)
        self._notify([(bus.STREAM_CHANNEL, bus.encode(self.instance, item))])

    def tick(self, connection: Any) -> None:
        """After each look of the duty, over its `connection`: say the quota when it changed since it was last said."""
        word = quota.word(self._context.config)
        if word != self._said:
            self.send("guard", over=connection, w=word)
            self._said = word

    def connected(self, connection: Any) -> None:
        """The duty's `connection` listens: ask for the quota of the others, and in the hub look at everything a lost
        message may have named."""
        self._said = None
        self.send("hello", over=connection)
        if self.role == duty.HUB:
            told.announce([])
            hubdecide.again(every=True)

    # --- receiving ---

    def take(self, text: str) -> None:
        """One message of the channel; the process's own ones change nothing."""
        body = json.loads(text)
        if body["i"] == self.instance:
            return
        found: Callable[[dict[str, Any]], None] | None = {
            "told": self._take_told,
            "again": self._take_again,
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

    def _take_guard(self, body: dict[str, Any]) -> None:
        quota.take(self._context.config, body["w"], self._context.clock().timestamp())

    def _take_hello(self, _body: dict[str, Any]) -> None:
        self._said = None

    # --- the mirror process's side ---

    def attach(self) -> None:
        """In the mirror process: what its jobs announce, decide again and publish goes to the hub."""
        told.relay(self.announce)
        heads.relay(self.again)
        LIVE.attach(self)

    def detach(self) -> None:
        LIVE.detach(self)
        heads.relay(None)
        told.relay(None)
