"""What the hub and the mirror process tell each other (ADR-4716 section 4).

The channel is PostgreSQL's `NOTIFY` on `duty.CHANNEL`, one JSON object per message with the sender (`i`) and the kind
(`k`):

- `told`: the pull requests the reconciliation changed (`p`, pairs of repository and number); the hub announces them,
  which begins `pulls.ready` at once (`agent_hub.pulls.told.announce`). With `views` and no pull request it only says
  that stored views may rest on outdated facts (`told.outdated`); a hub from before that word announces nothing in
  particular, which looks at the views as well.
- `branches`: the repositories of which a listed branch changed (`r`, their IDs); the hub announces them, which begins
  `pulls.red_branches` at once (`agent_hub.pulls.redbranch.told.announce`, ADR-4679). With `lists` a list of their
  `develop` was stored as well, which a task may wait for (ADR-5456); a hub from before that word passes over it, and
  its job finds such a task at its interval.
- `again`: a repository whose waiting pull requests are to be decided again (`agent_hub.automerge.heads.decide_again`).
- `asked`: whose stored level of the merge an event of the mirror process may have changed (`a`, the keys, and `t`, the
  organizations told in any case); the hub stores the answers anew at once (`agent_hub.automerge.asked.ask`).
- `read`: a repository the hub's reader is to read once more as a whole, since GitHub has one of its deliveries no more
  (`agent_hub.pulls.queue.read_repository`).
- `rows`: what may have changed the rows of develop that need a person (`e`, the events of `agent_hub.measuring.told`);
  the hub derives them at once (`agent_hub.measuring.waits`).
- `guard`: the GitHub quota the sender knows (`agent_hub.mirror.quota`), sent when it changed, at most once per look of
  the duty, and again at each look until it could be sent. A word longer than one notification goes in parts (`n`, the
  number of the part, and `more` while another follows), each of which stands alone (`quota.parts`).
- `hello`: a process connected; the others say their quota again.

**The quota before the first request.** A process that connected asks the others for their quota and waits for each
answer, at most `ANSWER_SECONDS`, before its lanes begin (`Link.connected` runs before the first look of the duty). How
many answers there will be it reads from the locks of the database: every connected process holds `LISTENS` shared. Two
that connect at once answer each other while they wait. The words stay in memory (`_heard`), and a provider of the one
App gets them before the process uses it (`shared.before_use`), since it is built later; the client of the reader App
gets them at the next look. The mirror process verifies the App only after the answers (`learned`).

The frames of the mirror process for browsers go over the hub's own channel (`agent_hub.stream.bus`), so the hub
delivers them as those of any other hub process.

Nothing depends on a message alone: a notification lost with a connection leaves the work in the database, where the
jobs find it at their interval, and the hub looks at everything once after it connected again (`Link.connected`).
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Collection, Iterable
from contextlib import nullcontext
from typing import Any
from uuid import UUID

from agent_hub.automerge import asked, heads, hubdecide
from agent_hub.crypto.ids import uuid7
from agent_hub.dfx_app import shared
from agent_hub.dfx_app.provider import DfxAppProvider
from agent_hub.measuring import told as measuring
from agent_hub.mirror import duty, quota
from agent_hub.pulls import queue, told
from agent_hub.pulls.redbranch import told as red_told
from agent_hub.stream import bus
from agent_hub.stream.publish import LIVE, Published
from agent_hub.stream.service import EVENT_FRAMES

LOG = logging.getLogger("agent_hub.mirror")
KEYS_PER_MESSAGE = 100
"""The pull requests of one message: 100 of them stay below the 8000 bytes of a notification."""
ROWS_PER_MESSAGE = 60
"""The events of `rows` in one message, each of less than 110 bytes."""
WORD_BYTES = bus.NOTIFY_LIMIT - 200
"""The longest word of a `guard` message: the sender, the kind and the part around it take less than 200 bytes."""
ANSWER_SECONDS = 2.0
"""How long a process that connected waits for the others' quota: they answer at their next look, within half a second,
unless they hang."""
HEARD_MAX = 8
"""The processes whose newest word is kept: the hub and the mirror processes of two releases are four."""
LISTENS = 1000
"""The key, in the class of `duty.LOCK_CLASS`, that every connected process holds shared; no key of a job is as high."""
OTHERS = (
    "SELECT count(DISTINCT l.pid) FROM pg_catalog.pg_locks l WHERE l.locktype = 'advisory' AND l.classid = %s"
    " AND l.objid = %s AND l.objsubid = 2 AND l.granted AND l.pid <> pg_catalog.pg_backend_pid()"
    " AND l.database = (SELECT d.oid FROM pg_catalog.pg_database d WHERE d.datname = pg_catalog.current_database())"
)
"""How many other sessions of this database hold the lock of a class and a key."""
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
        """The word the others were told last; None while they are to be told whatever it is."""
        self._greeted = True
        """Whether the `hello` of the current connection went out."""
        self._asked = False
        """Whether another process said `hello` since the last word."""
        self._answered: set[str] = set()
        """The processes that said their whole word since the last `hello` of this one."""
        self._heard: dict[str, tuple[quota.Word, ...]] = {}
        """The newest word of each other process, in its parts; replaced whole, so any thread may read it."""
        self._holder: object | None = None
        """What held the guards at the last look (`quota.holder`)."""
        self.learned = threading.Event()
        """Set once the others answered after the first connect, or did not in time."""

    # --- sending ---

    def send(self, kind: str, *, over: Any = None, **body: Any) -> bool:
        """Send one message now, on the thread of the duty `over` its own connection (`duty.Duty`), else over the lanes'
        pool; whether it went out. A failure is logged (module docstring: nothing depends on it alone)."""
        return self._notify([(duty.CHANNEL, self._text(kind, **body))], over)

    def _text(self, kind: str, **body: Any) -> str:
        return json.dumps({"i": self.instance, "k": kind, **body}, separators=(",", ":"))

    def _notify(self, messages: list[tuple[str, str]], over: Any = None) -> bool:
        """Send the messages in one statement, all of them or none; whether they went out."""
        lent = self._context.pool.connection if over is None else lambda: nullcontext(over)
        try:
            with lent() as connection:
                connection.execute(bus.NOTIFY_ALL, ([name for name, _ in messages], [text for _, text in messages]))
        except Exception:
            LOG.error("mirror link: %d message(s) could not be sent", len(messages), exc_info=True)
            return False
        return True

    def announce(self, keys: Iterable[told.Key]) -> None:
        """The place of `told.announce` in the mirror process: the hub announces."""
        found = [[str(repo), number] for repo, number in keys]
        for start in range(0, max(len(found), 1), KEYS_PER_MESSAGE):
            self.send("told", p=found[start : start + KEYS_PER_MESSAGE])

    def outdated(self) -> None:
        """The place of `told.outdated` in the mirror process: the hub looks at the stored views."""
        self.send("told", p=[], views=True)

    def branches(self, repos: Iterable[UUID], *, lists: bool = False) -> None:
        """The place of `redbranch.told.announce` in the mirror process: the hub announces."""
        found = [str(repo) for repo in repos]
        more = {"lists": True} if lists else {}
        for start in range(0, len(found), KEYS_PER_MESSAGE):
            self.send("branches", r=found[start : start + KEYS_PER_MESSAGE], **more)

    def again(self, repo: UUID) -> None:
        """The place of `heads.decide_again` in the mirror process: the hub decides."""
        self.send("again", repo=str(repo))

    def ask(self, keys: list[asked.Key], tell: Collection[UUID] = ()) -> None:
        """The place of `asked.ask` in the mirror process: the hub stores the answers."""
        found = [[str(part) if isinstance(part, UUID) else part for part in key] for key in keys]
        for start in range(0, len(found), KEYS_PER_MESSAGE):
            self.send("asked", a=found[start : start + KEYS_PER_MESSAGE], t=[str(org) for org in tell])

    def read(self, repo: UUID) -> bool:
        """The place of `queue.read_repository` in the mirror process: the hub reads; whether the message went out."""
        return self.send("read", repo=str(repo))

    def rows(self, events: Collection[measuring.Event]) -> None:
        """The place of `measuring.announce` in the mirror process: the hub derives the rows."""
        found = [[str(one.org_id), one.repo_id and str(one.repo_id), one.number, one.unread] for one in events]
        for start in range(0, len(found), ROWS_PER_MESSAGE):
            self.send("rows", e=found[start : start + ROWS_PER_MESSAGE])

    def publish(self, item: Published) -> None:
        """A frame published in the mirror process, for the hub's streams and sockets (`stream.publish.Publisher`)."""
        if item.audience.kind != "device" and item.frame in EVENT_FRAMES:
            return  # events reach every process through their own channel, as in the hub (`stream.service`)
        self._notify([(bus.STREAM_CHANNEL, bus.encode(self.instance, item))])

    def tick(self, connection: Any) -> None:
        """After each look of the duty, over its `connection`: say the quota when it changed since it was last said, and
        what could not be sent before."""
        if not self._greeted:
            self._greeted = self.send("hello", over=connection)
        config = self._context.config
        holder = quota.holder(config)
        if holder is not self._holder:  # new guards, which the words before them did not reach
            for word in self._words():
                quota.take(config, word, self._now())
            self._holder = holder
        word = quota.word(config)
        if word != self._said and self._say(word, connection):
            self._said, self._asked = word, False

    def _say(self, word: quota.Word, connection: Any) -> bool:
        """Say the whole word, in as many messages as it needs; whether all of them went out."""
        found = quota.parts(word, WORD_BYTES)
        texts = [self._text("guard", w=part, n=n, more=n + 1 < len(found)) for n, part in enumerate(found)]
        return self._notify([(duty.CHANNEL, text) for text in texts], connection)

    def connected(self, connection: Any) -> None:
        """The duty's `connection` listens, and its first look comes after this: learn the quota of the others, and in
        the hub look at everything a lost message may have named."""
        self._said = None
        try:
            self._learn(connection)
        finally:
            self.learned.set()
            if self.role == duty.HUB:
                told.announce([])
                red_told.again()
                hubdecide.again(every=True)
                asked.every()
                measuring.announce([measuring.Event(None)])

    def _learn(self, connection: Any) -> None:
        """Ask the others for their quota and wait for each answer, at most `ANSWER_SECONDS` (module docstring)."""
        self._greeted = False
        self._answered.clear()
        # in this order: whoever is counted listens already and gets the question, whoever comes later asks this one
        connection.execute(duty.TRY_SHARED, (duty.LOCK_CLASS, LISTENS))
        others = int(connection.execute(OTHERS, (duty.LOCK_CLASS, LISTENS)).fetchone()[0])
        self._greeted = self.send("hello", over=connection)
        until = time.monotonic() + ANSWER_SECONDS
        while len(self._answered) < others:
            left = until - time.monotonic()
            if left <= 0:
                LOG.warning("mirror link: %d of %d processes named no quota", others - len(self._answered), others)
                return
            for found in connection.notifies(timeout=left, stop_after=1):
                try:
                    self.take(found.payload)
                except Exception:
                    LOG.error("mirror link: a message was not handled", exc_info=True)
            if self._asked:  # the other one waits as well
                self.tick(connection)

    # --- the words of the others ---

    def _now(self) -> float:
        return float(self._context.clock().timestamp())

    def _words(self) -> list[quota.Word]:
        return [word for parts in self._heard.values() for word in parts]

    def listen(self) -> None:
        """From now on a new provider of the one App knows what the others said before this process uses it."""
        shared.before_use(self._inform)

    def unlisten(self) -> None:
        shared.before_use(None)

    def _inform(self, provider: DfxAppProvider) -> None:
        for word in self._words():
            quota.take_into(provider, word, self._now())

    # --- receiving ---

    def take(self, text: str) -> None:
        """One message of the channel; the process's own ones change nothing."""
        body = json.loads(text)
        if body["i"] == self.instance:
            return
        found: Callable[[dict[str, Any]], None] | None = {
            "told": self._take_told,
            "branches": self._take_branches,
            "again": self._take_again,
            "asked": self._take_asked,
            "read": self._take_read,
            "rows": self._take_rows,
            "guard": self._take_guard,
            "hello": self._take_hello,
        }.get(body["k"])
        if found is not None:
            found(body)

    def _take_told(self, body: dict[str, Any]) -> None:
        if self.role != duty.HUB:
            return
        if body.get("views", False):
            told.outdated()
        else:
            told.announce([(UUID(repo), int(number)) for repo, number in body["p"]])

    def _take_branches(self, body: dict[str, Any]) -> None:
        if self.role == duty.HUB:
            red_told.announce([UUID(repo) for repo in body["r"]], lists=body.get("lists", False))

    def _take_again(self, body: dict[str, Any]) -> None:
        if self.role == duty.HUB:
            heads.decide_again(UUID(body["repo"]))

    def _take_asked(self, body: dict[str, Any]) -> None:
        if self.role == duty.HUB:
            asked.ask([_key(sent) for sent in body["a"]], [UUID(org) for org in body["t"]])

    def _take_read(self, body: dict[str, Any]) -> None:
        if self.role == duty.HUB:
            queue.read_repository(UUID(body["repo"]))

    def _take_rows(self, body: dict[str, Any]) -> None:
        if self.role == duty.HUB:
            measuring.announce(
                [
                    measuring.Event(UUID(org), None if repo is None else UUID(repo), number, unread)
                    for org, repo, number, unread in body["e"]
                ]
            )

    def _take_guard(self, body: dict[str, Any]) -> None:
        sender = str(body["i"])
        before = self._heard.get(sender, ()) if body.get("n", 0) else ()
        others = {name: parts for name, parts in self._heard.items() if name != sender}
        kept = list(others.items())[1 - HEARD_MAX :]
        self._heard = {**dict(kept), sender: (*before, body["w"])}  # before it is taken: see `_inform`
        quota.take(self._context.config, body["w"], self._now())
        if not body.get("more", False):
            self._answered.add(sender)

    def _take_hello(self, _body: dict[str, Any]) -> None:
        self._said, self._asked = None, True

    # --- the mirror process's side ---

    def attach(self) -> None:
        """In the mirror process: what its jobs announce, decide again, ask for, want read and publish goes to the
        hub."""
        self.listen()
        told.relay(self.announce, self.outdated)
        red_told.relay(self.branches)
        heads.relay(self.again)
        asked.relay(self.ask)
        queue.relay(self.read)
        measuring.relay(self.rows)
        LIVE.attach(self)

    def detach(self) -> None:
        LIVE.detach(self)
        measuring.relay(None)
        asked.relay(None)
        queue.relay(None)
        heads.relay(None)
        red_told.relay(None)
        told.relay(None)
        self.unlisten()
