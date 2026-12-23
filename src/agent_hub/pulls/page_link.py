"""The page line of a pull request opened or edited on GitHub itself (PR-2319, the second step of PR-2279; the link at
the top of the pull request text, `docs/platform/pull-request-records.md`): the hub's job `pulls.page_link`.

Every pull request of a repository the platform coordinates carries as the first line of its text the address of its
page (`<public address of the hub>/github/<owner>/<repo>/pull/<number>`). A pull request a session opens or changes
gets it from the device that writes the text (`agent_runner.github.pull_page`, decided by the hub at the registration,
`agent_hub.operations.pullpage`). A pull request a person opened on GitHub directly, and a text changed on GitHub
itself, get it from this job, while the switch `pull_page_link` (`src/agent_hub/features.json`) is on:

- **Noted from the delivery, never read.** The relay of the stored deliveries (`agent_hub.webhooks.relay`) hands every
  `pull_request` delivery of the actions `opened` and `edited` that it hands to the pull reader to `PENDING.note`, with
  the text the payload carries (KONZEPT E-93: only the central synchronizer reads GitHub, and this job reads nothing
  there). `PENDING` keeps, per pull request, the delivery with the highest `seq` only, in memory (`Pending`, at most
  `PENDING_MAX` pull requests). While the switch is off nothing is noted, and the next pass drops what was noted.
- **Its own echo is never noted.** The `edited` delivery of the job's own write - sent by DFX Agent's App (`sender`
  `<slug>[bot]`, `own_login`) with exactly a text the job wrote for that pull request (`Pending.wrote`) - is left
  out (counted as `echo`), so it never replaces a newer delivery of a person whose edit crossed the job's write: that
  person's delivery stays noted and is judged, and the job puts the line first in the person's text. Every other
  delivery of the App - a session's creation or change through a company App - is noted as any other.
- **No crossing update lost.** GitHub's API has no conditional update of a pull request's text, so an update of a
  person or a session that reaches GitHub right before the job's write is overwritten by it, also one whose text
  already carries the line. Its delivery is no echo and is noted. When the job wrote a text for that pull request in
  this process and the noted text is none of the texts it wrote (`Pending.crossing`), it writes the noted text with
  the line first (`put_first`) once, also when the line is first already, and GitHub's answer to that one write is the
  outcome; the job decides it from the note alone, never from a fact the hub stored about the pull request. When the
  update reached GitHub after the job's write instead, the same text is written again, which changes nothing. The
  echo of the first write that arrives after that write is still left out (`WRITTEN_PER_PULL_MAX`), so it never
  writes the older text back. A note whose pull request the job did not write in this process is judged as before.
- **Settled first.** A noted delivery is taken only `SETTLE_SECONDS` after it was noted (not after GitHub sent it, so
  a relay that lags hands a burst on without judging it at once), and a later delivery of the same pull request - the
  runner's own second write of a creation, or a person's next edit - replaces it before it is judged, so the job
  judges the newest text it knows.
- **Durable without a table of its own.** The hub keeps every delivery (`hub.github_delivery_raw`, E-66): after a
  start of the hub process, and after a note was left out for the bound `PENDING_MAX` (counted in `left_out` and logged
  `pulls.page_link left_out`), the job sweeps the stored `opened` and `edited` deliveries of the pull requests again
  (`sweep`, `SWEEP`): from `SWEEP_WINDOW` before the start, or from the arrival of the earliest delivery left out, up
  to the moment the sweep began, in pages of `SWEEP_PAGE` by the index `github_delivery_raw_received`, at most
  `SWEEP_PAGES` pages a pass, and only while `PENDING` has room. It never goes past a row it could not note for the
  switch or the bound (`Pending.noting`), and goes on in the next pass from where it stopped; a note left out after
  the sweep began extends its end (`sweep_until`), so the sweep ends only when nothing was left out after it began.
  The job switches `PENDING` on itself in every pass while the switch is on, so the start sweep also runs before the
  relay's first pass. A delivery the job judged already in this process is never noted again (the newest
  judged `seq` of each pull request, at most `JUDGED_MAX`). A pull request opened while the hub was stopped longer than
  `SWEEP_WINDOW` gets its line from its next delivery. A note leaves `PENDING` only with a decision (`kept`): while
  the writer is not ready or does not know yet which repositories it reaches (`ready`; after a start the provider is
  ready only after `dfx_app.verify`, the scope only after the merge executor's first read), a pass judges nothing and
  every note stays (`waiting`), so neither the start sweep's notes nor the relay's of the first seconds are lost.
- **One write when the line is not first.** For each settled pull request (at most `LIMIT` a pass, oldest first) the job
  reads in one statement whether its repository is a listed, coordinated repository of an organization the writer acts
  for (`COORDINATED`) and the name the hub keeps of it; when the text's first line is exactly the address (`first`)
  nothing is written (`present`). Otherwise it writes the text with the line first (`put_first`: every leading copy of
  the line and the blank lines after it taken off, then the line, a blank line and the rest) with one
  `PATCH /repos/{owner}/{repo}/pulls/{number} {body}`, outside every transaction (ADR-1191 section 3).
- **Never an older text.** Right before it writes, the job looks for an `opened` or `edited` delivery of the pull
  request that the hub stored after the note (`newer`, `NEWER`, from the note's `seq` on, by the primary key); with
  one, it writes nothing (`superseded`), and that newer delivery - noted by the relay, by a sweep or by the sweep of a
  note left out - is judged on its own. So neither a sweep that reads its window oldest first, nor a relay that lags,
  nor a note left out for the bound ever lets the job write a text older than a delivery the hub already stored for
  that pull request. When `NEWER_LIMIT` newer rows of the repository do not tell, it writes nothing yet (`unchecked`):
  the note stays with the `seq` of the last row read, and the next pass goes on from there until the check is settled
  (`Pending.recheck`, `Noted.checked`).
- **One definition.** The rows the job notes are one set: a `pull_request` delivery of the actions `opened` or
  `edited`, from a hook whose deliveries the relay hands to the pull reader (`noted_kinds`; an `app` hook's copy is not
  while `webhooks.relay.APP_HOOK_HANDOFF` is off), in the form `noted_of` reads, and not the job's own echo
  (`Pending.is_echo`). The relay's note (`webhooks.relay._note`), the sweep (`SWEEP`) and the check of a newer delivery
  (`NEWER`) all take it from here (`NOTED_FROM`, `NOTED_ROWS`, `noted_kinds`, `noted_of`, `Pending.is_echo`), so no
  row counts as newer that the job will never note and judge itself.
- **The write path of the hub's coordination.** The writer is the coordination executor's (`agent_hub.coordinator.writes
  .Coordination`): DFX Agent's App over the hub's shared credential provider (`agent_hub.dfx_app.shared`, ADR-1759),
  its role `coordinator` and the operation `pull.text` of `dfx_app.json` (`metadata` read, `pull_requests` write; the
  provider sends only `PATCH .../pulls/{number}` with exactly the field `body`, `provider.WRITES`), only for a
  repository in the organization's scope of ADR-1778 the merge executor keeps (`Coordination.permits`), with the
  installation's one rate guard and request budget (`provider.RateGuard`). While the provider is not ready, acts for no
  organization, or that scope is not known, nothing is read or written and the notes wait (`waiting`); a repository
  that is no listed, coordinated one of an organization the writer acts for is `not_coordinated`; outside the scope
  `refused:not_found`.
  Outside production no provider exists (ADR-1759 section 0), so a development or staging hub writes nothing.
- **Outcomes.** Decided, the note is dropped: `present`, `written`, `superseded`, `not_coordinated`,
  `refused:not_found` (outside the scope) and `refused:http_<status>` (GitHub refused the write it was sent). Not
  decided yet, the note stays (`kept`, `Pending.keep`) and is judged again after `SETTLE_SECONDS`, then after twice as
  long each time up to `RETRY_SECONDS`, at most `RETRY_MAX` times (then `given_up`, logged): `held:<code>` (nothing
  reached GitHub, or its rate limit wrote nothing - the provider's rate guard, a token refused while a key rotates),
  `unclear:<code>` (the request was sent without a usable answer; the same text written again is harmless, and a
  person's edit since is a newer delivery), `no_writer` (the writer went away within the pass) and `failed`;
  `unchecked` stays by `Pending.recheck`; `waiting` counts the notes of a pass that judged nothing. Each pull
  request's outcome is logged (`pulls.page_link repo= pr= outcome=`). An update that crossed the job's write is
  overwritten for the moment; its own delivery, noted after the write, brings it back with the line first in the job's
  next pass after it settled (`SETTLE_SECONDS` plus at most `INTERVAL_SECONDS`, "No crossing update lost"). The texts
  the job wrote are kept in memory only: a switch turned off, or a start of the hub process, between a write and the
  judgement of an update that crossed it leaves that update as GitHub holds it.

No Agent API request waits for any of it; the job stores nothing (no table, E-66 holds trivially), and the text of a
pull request is held in memory only until the job decided it.
"""

from __future__ import annotations

import functools
import json
import logging
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from agent_hub.coordinator import machine
from agent_hub.coordinator.writes import RATE_LIMITED, SENT, Coordination, Target, app_author
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.features import PULL_PAGE_LINK
from agent_hub.operations.pullpage import prefix

LOG = logging.getLogger("agent_hub.pulls")
INTERVAL_SECONDS = 5.0
SETTLE_SECONDS = 10.0
"""How long a noted delivery waits after it was noted before it is judged (module docstring, "Settled first")."""
LIMIT = 50
"""The pull requests one pass judges at most; the rest waits for the next pass."""
PENDING_MAX = 1000
"""The pull requests `PENDING` holds at most (module docstring)."""
WRITTEN_MAX = 1000
"""The pull requests whose texts of the job's own writes `PENDING` keeps to know their echo and a crossing update
(`Pending.wrote`), the pull request written longest ago given up first."""
WRITTEN_PER_PULL_MAX = 4
"""The texts of the job's own writes `PENDING` keeps per pull request, the oldest given up first: a crossing write
(`Pending.crossing`) follows the first write within seconds, and the echo of the first may arrive after it."""
JUDGED_MAX = 10000
"""The pull requests whose judged delivery `PENDING` remembers (`Pending.due`), the oldest given up first: a sweep
never notes again a delivery the job judged already."""
SWEEP_WINDOW = timedelta(hours=1)
"""How far before the start of the hub process the first sweep reaches back (module docstring, "Durable")."""
SWEEP_PAGE = 50
"""The stored deliveries one statement of a sweep reads at most."""
SWEEP_PAGES = 4
"""The statements of a sweep one pass runs at most."""
ACTIONS = frozenset({"opened", "edited"})
OPERATION = "pull.text"
"""The operation of `dfx_app.json` the job writes with (role `coordinator`)."""
COORDINATED = (
    "SELECT org_id, full_name FROM hub.core_repo WHERE org_id = ANY(%s::uuid[]) AND full_name = lower(%s)"
    " AND unlisted_at IS NULL AND coordinated AND full_name IS NOT NULL ORDER BY org_id"
)
"""The listed, coordinated repositories of that name in the organizations the writer acts for, with the name the hub
keeps: one probe per organization of the unique index `core_repo_listed_name` (organization and name; the hub keeps
every name in lower case, and GitHub's names ignore case; F-PR2279 of the hub call inventory)."""
NOTED_FROM = "FROM hub.github_delivery_raw r LEFT JOIN hub.github_hook h ON h.id = r.hook_id"
NOTED_ROWS = (
    "r.event = 'pull_request' AND r.action IN ('opened', 'edited') AND COALESCE(h.kind, 'owner') = ANY(%(kinds)s)"
)
"""The one definition of the stored deliveries the job notes, in SQL (module docstring, "One definition"): a
`pull_request` delivery of the actions `ACTIONS` from a hook whose deliveries the relay hands to the pull reader
(`noted_kinds`); `SWEEP` and `NEWER` read exactly these rows, and `noted_of`, `Pending.is_echo` and `noted_kinds` are
the same definition in Python."""
SWEEP = (
    f"SELECT r.seq, r.body, r.received_at {NOTED_FROM}"
    " WHERE r.received_at >= %(start)s AND r.received_at <= %(until)s AND (r.received_at, r.seq) > (%(at)s, %(seq)s)"
    f" AND {NOTED_ROWS} ORDER BY r.received_at, r.seq LIMIT %(limit)s"
)
"""One page of the stored `opened` and `edited` deliveries after a position (arrival, `seq`), in a window of arrival:
a range of the index `github_delivery_raw_received` and the hook's primary key; the hooks whose deliveries the relay
hands to the pull reader (`kinds`, as `webhooks.relay._hand_on` decides it)."""
PRESENT, WRITTEN, NOT_COORDINATED, NO_WRITER = "present", "written", "not_coordinated", "no_writer"
SUPERSEDED, UNCHECKED = "superseded", "unchecked"
"""The outcomes of a note the job does not write because the hub stored a newer delivery of its pull request
(`SUPERSEDED`), or could not tell within `NEWER_LIMIT` rows (`UNCHECKED`) (module docstring, "Never an older text")."""
NEWER = (
    f"SELECT r.seq, r.body {NOTED_FROM} WHERE r.seq > %(seq)s AND r.repository = %(repo)s AND {NOTED_ROWS}"
    " ORDER BY r.seq LIMIT %(limit)s"
)
"""The stored deliveries the job notes (`NOTED_ROWS`) of the repository newer than a note, or than the last row an
earlier check read (`seq`): a range of the primary key `github_delivery_raw_pkey`, the hook's primary key, filtered by
repository; only the rows that match carry their body (`newer`)."""
NEWER_LIMIT = 500
"""The rows `NEWER` reads in one check; when they do not tell, the note is kept `UNCHECKED` with the `seq` of the last
row read, and the next pass goes on from there (`Pending.recheck`)."""
WAITING, HELD, FAILED, GIVEN_UP = "waiting", "held", "failed", "given_up"
"""`WAITING`: the notes a pass left in `PENDING` unjudged because the writer is not ready or does not know yet which
repositories it reaches (`ready`); `held:<code>`: the writer sent nothing to GitHub, or GitHub's rate limit wrote
nothing (`TextWriter.text`); `FAILED`: the judgement raised; `GIVEN_UP`: a note kept `RETRY_MAX` times
(`Pending.keep`)."""
RETRY_MAX = 16
"""How often a note the job could not decide is judged at most (`Pending.keep`): with the waits of `RETRY_SECONDS`,
about two and a half hours."""
RETRY_SECONDS = 900.0
"""The longest wait before a kept note is judged again (`Pending.keep`)."""
NOTED, OFF, NOT_WANTED, LEFT_OUT = "noted", "off", "not_wanted", "left_out"
"""Why a delivery was or was not noted (`Pending.noting`): a sweep goes past a row only when it was noted or is not
wanted, and stops before a row it could not note for the switch or the bound."""
_CODE = re.compile(r"[^a-z0-9_]")


def _code(kind: str, code: str) -> str:
    """`<kind>:<code>` with the code in lower case, at most 40 characters of `[a-z0-9_]` (as the coordination executor
    names its outcomes)."""
    return f"{kind}:" + (_CODE.sub("_", code.lower())[:40] or "unknown")


@functools.cache
def own_login() -> str:
    """The login GitHub names as the sender of the job's own writes: DFX Agent's App
    (`coordinator.writes.app_author`)."""
    return app_author()


@dataclass(frozen=True)
class Noted:
    """A delivery of a pull request's text (module docstring): the repository as the payload names it, the number, the
    text, the delivery's `seq`, the moment it was noted and its sender's login (None without one)."""

    repo: str
    number: int
    body: str
    seq: int
    at: datetime
    sender: str | None = None
    action: str = "opened"
    checked: int | None = None
    """The `seq` up to which an earlier check found no newer delivery of the pull request (`newer`, `UNCHECKED`)."""
    tries: int = 0
    """How often the job judged the note without deciding it (`KEPT`, `Pending.keep`)."""

    @property
    def key(self) -> tuple[str, int]:
        return self.repo.lower(), self.number


def noted_of(event: str, payload: Mapping[str, Any], seq: int, at: datetime) -> Noted | None:
    """The noted delivery of a `pull_request` delivery of the actions `ACTIONS` (module docstring), noted at `at`;
    None for every other delivery or one out of form."""
    action = payload.get("action")
    if event != "pull_request" or action not in ACTIONS:
        return None
    pull, repository, sender = payload.get("pull_request"), payload.get("repository"), payload.get("sender")
    number = pull.get("number") if isinstance(pull, Mapping) else None
    name = repository.get("full_name") if isinstance(repository, Mapping) else None
    body = pull.get("body") if isinstance(pull, Mapping) else None
    login = sender.get("login") if isinstance(sender, Mapping) else None
    if type(number) is not int or number < 1 or not isinstance(name, str) or "/" not in name:
        return None
    if body is not None and not isinstance(body, str):
        return None
    return Noted(name, number, body or "", seq, at, login if isinstance(login, str) else None, str(action))


class Pending:
    """The noted deliveries of one hub process, by pull request, the texts of the job's own writes and the sweep that
    notes the stored deliveries again (module docstring); thread-safe."""

    def __init__(self, limit: int = PENDING_MAX) -> None:
        self._lock = threading.Lock()
        self._noted: dict[tuple[str, int], Noted] = {}
        self._written: dict[tuple[str, int], list[str]] = {}
        self._judged: dict[tuple[str, int], int] = {}
        self._limit = limit
        self.on = False
        self.left_out = 0
        self.echoes = 0
        self.started = False
        """The first sweep after the start of the process was set (`sweep_from`)."""
        self.sweep_from: datetime | None = None
        """The arrival the sweep reads from; None while no sweep is due."""
        self.sweep_until: datetime | None = None
        self.position: tuple[datetime, int] | None = None
        """Where the sweep under way goes on: the arrival and `seq` of the last stored delivery it noted."""

    def switch(self, on: bool) -> None:
        """The switch of this pass: off drops every noted delivery, every kept own text and every due sweep."""
        with self._lock:
            self.on = on
            if not on:
                self._noted.clear()
                self._written.clear()
                self._judged.clear()
                self.started, self.sweep_from, self.sweep_until, self.position = False, None, None, None

    def note(
        self, event: str, payload: Mapping[str, Any], seq: int, now: datetime, *, received: datetime | None = None
    ) -> bool:
        """Note a delivery at `now` (module docstring) while the switch is on; whether it was noted (`noting`)."""
        return self.noting(event, payload, seq, now, received=received) == NOTED

    def noting(
        self, event: str, payload: Mapping[str, Any], seq: int, now: datetime, *, received: datetime | None = None
    ) -> str:
        """Note a delivery at `now` while the switch is on, and why it was or was not (`NOTED`; `OFF` while the switch
        is off; `NOT_WANTED` for another delivery or one out of form, the echo of the job's own write, or a pull request
        noted or judged with a higher `seq` already; `LEFT_OUT` for the bound). One left out for the bound is counted
        and due for a sweep from its arrival `received`: a sweep under way goes back to it when it arrived before the
        sweep's position, and reads up to it when it arrived after the sweep's end (`sweep_until`)."""
        if not self.on:
            return OFF
        found = noted_of(event, payload, seq, now)
        if found is None:
            return NOT_WANTED
        with self._lock:
            if self._echo(found):
                self.echoes += 1
                return NOT_WANTED
            kept = self._noted.get(found.key)
            if (kept is not None and kept.seq >= found.seq) or self._judged.get(found.key, 0) >= found.seq:
                return NOT_WANTED
            if kept is None and len(self._noted) >= self._limit:
                self.left_out += 1
                arrived = received or now
                self.sweep_from = arrived if self.sweep_from is None else min(self.sweep_from, arrived)
                if self.position is not None and arrived < self.position[0]:
                    self.position = None  # the sweep under way goes back to the earlier arrival
                elif self.position is not None and self.sweep_until is not None and arrived > self.sweep_until:
                    self.sweep_until = arrived  # the sweep under way reads up to it before it ends
                LOG.warning("pulls.page_link left_out repo=%s pr=%d (%d noted)", found.repo, found.number, self._limit)
                return LEFT_OUT
            self._noted[found.key] = found
        return NOTED

    def _echo(self, found: Noted) -> bool:
        """The delivery is the echo of the job's own write (module docstring): an `edited` delivery of DFX Agent's App
        with exactly a text the job wrote for that pull request. The kept texts stay (at most `WRITTEN_PER_PULL_MAX` of
        at most `WRITTEN_MAX` pull requests), so the check of a newer delivery leaves the same echo out (`newer`), and
        the late echo of a first write is no crossing update of the crossing write after it. The caller holds the
        lock."""
        if found.action != "edited" or found.sender is None or found.sender.lower() != own_login().lower():
            return False
        return found.body in self._written.get(found.key, ())

    def is_echo(self, found: Noted) -> bool:
        """`_echo` for a caller without the lock (`newer`)."""
        with self._lock:
            return self._echo(found)

    def crossing(self, noted: Noted) -> bool:
        """The note may be a crossing update (module docstring, "No crossing update lost"): the job wrote a text for its
        pull request in this process, and the note is no echo of it (`noting` never notes one) and carries another text.
        Such a text may have reached GitHub before the job's write, which then overwrote it, so the job writes it once
        with the line first, also when it carries the line; GitHub's answer to that write is the note's outcome."""
        with self._lock:
            kept = self._written.get(noted.key)
            return kept is not None and noted.body not in kept

    def recheck(self, noted: Noted, checked: int) -> None:
        """Keep a note `UNCHECKED` up to the row `checked` for the next pass (`newer`), unless a newer delivery of its
        pull request was noted meanwhile, which is judged instead."""
        with self._lock:
            if noted.key not in self._noted:
                self._noted[noted.key] = replace(noted, checked=checked)

    def keep(self, noted: Noted, now: datetime) -> bool:
        """Keep a note the job could not decide yet (`KEPT`) for a later pass, unless a newer delivery of its pull
        request was noted meanwhile: judged again `SETTLE_SECONDS` after `now`, then after twice as long each time, at
        most `RETRY_SECONDS` apart; False once it was judged `RETRY_MAX` times without a decision (given up, logged:
        a later delivery of the pull request, or the sweep after a start, notes it again)."""
        if noted.tries + 1 >= RETRY_MAX:
            return False
        wait = min(SETTLE_SECONDS * 2**noted.tries, RETRY_SECONDS)
        with self._lock:
            if noted.key not in self._noted:
                at = now + timedelta(seconds=wait - SETTLE_SECONDS)  # `due` takes it `SETTLE_SECONDS` after `at`
                self._noted[noted.key] = replace(noted, tries=noted.tries + 1, at=at)
        return True

    def wrote(self, noted: Noted, text: str) -> None:
        """Keep the text the job writes for the pull request of `noted`, right before the write (`Pending._echo`,
        `Pending.crossing`), after the texts it wrote for it before, at most `WRITTEN_PER_PULL_MAX`."""
        with self._lock:
            texts = [*self._written.pop(noted.key, []), text][-WRITTEN_PER_PULL_MAX:]
            if len(self._written) >= WRITTEN_MAX:
                del self._written[next(iter(self._written))]
            self._written[noted.key] = texts

    def forget(self, noted: Noted, text: str) -> None:
        """Give up the kept text of a write that did not happen; the texts of the writes before it stay."""
        with self._lock:
            texts = self._written.get(noted.key)
            if texts is None or text not in texts:
                return
            del texts[len(texts) - 1 - texts[::-1].index(text)]
            if not texts:
                del self._written[noted.key]

    def due(self, now: datetime, limit: int = LIMIT) -> list[Noted]:
        """Take the noted deliveries noted at least `SETTLE_SECONDS` before `now`, oldest first, at most `limit`."""
        with self._lock:
            ready = sorted(
                (found for found in self._noted.values() if found.at <= now - timedelta(seconds=SETTLE_SECONDS)),
                key=lambda found: found.seq,
            )[:limit]
            for found in ready:
                del self._noted[found.key]
                self._judged.pop(found.key, None)
                if len(self._judged) >= JUDGED_MAX:
                    del self._judged[next(iter(self._judged))]
                self._judged[found.key] = found.seq
        return ready

    def room(self) -> int:
        with self._lock:
            return self._limit - len(self._noted)

    def __len__(self) -> int:
        with self._lock:
            return len(self._noted)


PENDING = Pending()
"""The noted deliveries of this hub process (module docstring)."""


def noted_kinds() -> list[str]:
    """The kinds of the hooks whose deliveries the relay hands to the pull reader (`webhooks.relay._hand_on`) and the
    job notes: the relay's `_note`, `SWEEP` and `NEWER` take them from here (`NOTED_ROWS`)."""
    from agent_hub.webhooks import relay, store  # noqa: PLC0415 - the relay imports this module

    return [store.OWNER, store.APP] if relay.APP_HOOK_HANDOFF else [store.OWNER]


def _payload(body: bytes) -> dict[str, Any] | None:
    try:
        found = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def sweep(pool: Any, now: datetime, pending: Pending) -> int:
    """Note the stored `opened` and `edited` deliveries again (module docstring, "Durable"), at most `SWEEP_PAGES`
    statements of `SWEEP_PAGE` rows, only while `pending` has room; the deliveries noted. The first call after the start
    of the process sets the sweep of `SWEEP_WINDOW`; a sweep ends when a page comes back short."""
    with pending._lock:
        if not pending.started:
            pending.started = True
            start = now - SWEEP_WINDOW
            pending.sweep_from = start if pending.sweep_from is None else min(pending.sweep_from, start)
        if pending.sweep_from is None:
            return 0
        if pending.position is None:
            pending.sweep_until = now
            pending.position = (pending.sweep_from, 0)
        start, until, position = pending.sweep_from, pending.sweep_until, pending.position
    noted = 0
    for _ in range(SWEEP_PAGES):
        with pending._lock:
            until = pending.sweep_until or until  # a left-out note after the sweep began extends it
        room = pending.room()
        if room <= 0:
            return noted
        limit = min(SWEEP_PAGE, room)
        params: dict[str, Any] = {
            "start": start,
            "until": until,
            "at": position[0],
            "seq": position[1],
            "kinds": noted_kinds(),
            "limit": limit,
        }
        with transaction(pool) as connection:
            rows = connection.execute(SWEEP, params).fetchall()
        stopped = False
        for seq, body, received in rows:
            found = _payload(bytes(body))
            reason = (
                NOT_WANTED if found is None else pending.noting("pull_request", found, int(seq), now, received=received)
            )
            if reason in (OFF, LEFT_OUT):
                stopped = True  # never past a row it could not note: the next pass reads it again
                break
            noted += reason == NOTED
            position = (received, int(seq))
        with pending._lock:
            if pending.position is not None:  # None: a left-out note sent the sweep back to an earlier arrival
                pending.position = position
            done = not stopped and len(rows) < limit  # a short page: the window is read to its end
            if done and pending.position == position and (pending.sweep_from, pending.sweep_until) == (start, until):
                pending.sweep_from, pending.sweep_until, pending.position = None, None, None
        if stopped or len(rows) < limit:
            return noted
    return noted


def _same(line: str, wanted: str) -> bool:
    return line.rstrip(" \t\r") == wanted


def first(body: str | None, line: str) -> bool:
    """Whether the first line of `body` is exactly `line` (up to a trailing carriage return, space or tab); the twin of
    `agent_runner.github.pull_page.first`, which the hub may not import (a test compares them)."""
    return body is not None and _same(body.split("\n")[0], line)


def put_first(body: str | None, line: str) -> str:
    """`body` with `line` first (module docstring); the twin of `agent_runner.github.pull_page.put_first`."""
    lines = (body or "").split("\n")
    at = 0
    while at < len(lines) and (_same(lines[at], line) or not lines[at].strip()):
        at += 1  # every leading copy of the line and every leading blank line: the result is the same each time
    rest = "\n".join(lines[at:])
    return line if not rest.strip() else f"{line}\n\n{rest}"


class TextWriter(Coordination):
    """The coordination executor's writer (`Coordination`) with the one write of this job (module docstring)."""

    def text(self, target: Target, body: str) -> str:
        """`PATCH /repos/{repo}/pulls/{number} {body}` through the provider's role `coordinator` and operation
        `pull.text`: `machine.DONE_WRITE` for GitHub's `200`; `refused:http_<status>` for GitHub's refusal of the write;
        `unclear:<code>` when the request was sent without a usable answer (`SENT`, a `5xx`); `held:<code>` when
        nothing reached GitHub - no provider, the token or the provider's own checks and rate guard refused - or
        GitHub's rate limit wrote nothing (`RATE_LIMITED`, `held:http_429`, `held:http_403`)."""
        provider = self._source()
        if provider is None:
            return _code(HELD, "no_provider")
        try:
            client = provider.role("coordinator").client(OPERATION, target.repo, tenant=target.org)
        except DfxAppError as error:
            return _code(HELD, error.code)
        try:
            answer = client.request("PATCH", f"/repos/{target.repo}/pulls/{target.number}", json={"body": body})
        except DfxAppError as error:
            if error.code == RATE_LIMITED:
                return _code(HELD, f"http_{error.status}")
            return _code("unclear" if error.code in SENT else HELD, error.code)
        if answer.status == 200:
            return machine.DONE_WRITE
        return _code("unclear" if answer.status >= 500 else "refused", f"http_{answer.status}")


WRITER: list[Any] = [TextWriter()]
"""The job's writer (tests set a double)."""


def ready(writer: Any) -> frozenset[str]:
    """The organizations the writer acts for while it is ready and knows which repositories it reaches (the provider
    after `dfx_app.verify`, the merge executor's scope after GitHub's answer); empty before that, or while a refusal of
    the provider stands."""
    return frozenset(writer.organizations()) if writer.available() and writer.known() else frozenset()


def kept(outcome: str) -> bool:
    """Whether the job could not decide the note yet, so it stays (`Pending.keep`): nothing reached GitHub
    (`held:<code>`, `NO_WRITER`), GitHub's answer is unknown (`unclear:<code>`) or the judgement failed (`FAILED`).
    Every other outcome is a decision and drops the note: `WRITTEN`, `PRESENT`, `SUPERSEDED` (the newer delivery is
    noted and judged on its own), `NOT_COORDINATED`, `refused:not_found` (outside the known scope) and
    `refused:http_<status>` (GitHub refused the write it was sent); `UNCHECKED` stays by `Pending.recheck`."""
    return outcome in (NO_WRITER, FAILED) or outcome.startswith((f"{HELD}:", "unclear:"))


def _target(pool: Any, noted: Noted, writer: Any) -> Target | str:
    """The pull request to write as the hub keeps its repository, for an organization the writer acts for and whose
    scope it may write; else the outcome (`NO_WRITER` without a statement, `NOT_COORDINATED`, `refused:not_found`)."""
    acting = ready(writer)
    if not acting:
        return NO_WRITER
    with transaction(pool) as connection:
        rows = connection.execute(COORDINATED, (sorted(acting), noted.repo)).fetchall()
    mine = [(str(row[0]), str(row[1])) for row in rows if str(row[0]).lower() in acting]
    if not mine:
        return NOT_COORDINATED
    org, name = mine[0]
    if not writer.permits(org, name):
        return "refused:not_found"
    return Target(repo=name, number=noted.number, org=org)


def newer(pool: Any, noted: Noted, pending: Pending | None = None) -> tuple[str | None, int]:
    """`SUPERSEDED` when the hub stored a delivery the job notes (`NOTED_ROWS`, `noted_of`) of the noted pull request
    newer than the note, which is not the echo of the job's own write (`Pending.is_echo`); `UNCHECKED` when
    `NEWER_LIMIT` newer rows of the repository do not tell; None when there is none - only then is the note's text the
    newest the job will ever judge. With the `seq` of the last row read, from which the next check goes on
    (`Noted.checked`)."""
    keeper = PENDING if pending is None else pending
    after = noted.seq if noted.checked is None else noted.checked
    params = {"seq": after, "repo": noted.repo.lower(), "kinds": noted_kinds(), "limit": NEWER_LIMIT}
    with transaction(pool) as connection:
        rows = connection.execute(NEWER, params).fetchall()
    for seq, body in rows:
        found = _payload(bytes(body))
        later = None if found is None else noted_of("pull_request", found, int(seq), noted.at)
        if later is not None and later.key == noted.key and not keeper.is_echo(later):
            return SUPERSEDED, int(seq)
        after = int(seq)
    return (UNCHECKED if len(rows) >= NEWER_LIMIT else None), after


def judge(pool: Any, noted: Noted, writer: Any, origin: str, pending: Pending | None = None) -> str:
    """The outcome of one noted pull request (module docstring); the text it writes is kept in `pending` right before
    the write, so its echo is known (`Pending.wrote`). A text with the line first is written only when it may be a
    crossing update of the job's own write (`Pending.crossing`), from the note itself and never from a fact the hub
    stored. Right before a write, a newer stored delivery of the pull request makes it `SUPERSEDED` (`newer`): the job
    never writes a text older than one the hub stored."""
    target = _target(pool, noted, writer)
    if isinstance(target, str):
        return target
    line = prefix(origin, target.repo) + str(noted.number)
    keeper = PENDING if pending is None else pending
    if first(noted.body, line) and not keeper.crossing(noted):
        return PRESENT
    later, checked = newer(pool, noted, keeper)
    if later == UNCHECKED:
        keeper.recheck(noted, checked)  # the next pass goes on from the last row read
    if later is not None:
        return later  # a newer delivery is noted by the relay or a sweep and judged on its own
    text = put_first(noted.body, line)
    keeper.wrote(noted, text)
    outcome = str(writer.text(target, text))
    if outcome != machine.DONE_WRITE and not outcome.startswith("unclear:"):
        keeper.forget(noted, text)  # nothing was written: no echo comes
    return WRITTEN if outcome == machine.DONE_WRITE else outcome


def run_pass(
    pool: Any, now: datetime, writer: Any, *, on: bool, origin: str, pending: Pending | None = None
) -> dict[str, int]:
    """One pass (module docstring): the sweep where one is due, then the settled pull requests; the count of each
    outcome (and `swept`, the deliveries the sweep noted). Off, it drops every noted delivery and writes nothing."""
    found = PENDING if pending is None else pending
    if not on:
        found.switch(False)
        return {}
    found.switch(True)  # the job knows the switch: its first pass may run before the relay's (`sweep`)
    counted: dict[str, int] = {}
    swept = sweep(pool, now, found)
    if swept:
        counted["swept"] = swept
    if not ready(writer):  # judge nothing: every note stays until the writer is ready (`WAITING`)
        if len(found):
            counted[WAITING] = len(found)
            LOG.info("pulls.page_link waiting no_writer noted=%d", len(found))
        return counted
    for noted in found.due(now):
        try:
            outcome = judge(pool, noted, writer, origin, found)
        except Exception:  # one pull request's failure is logged and never stops the others
            LOG.exception("pulls.page_link repo=%s pr=%d failed", noted.repo, noted.number)
            outcome = FAILED
        if kept(outcome) and not found.keep(noted, now):
            LOG.warning(
                "pulls.page_link repo=%s pr=%d seq=%d given_up=%s", noted.repo, noted.number, noted.seq, outcome
            )
            outcome = GIVEN_UP
        LOG.info("pulls.page_link repo=%s pr=%d seq=%d outcome=%s", noted.repo, noted.number, noted.seq, outcome)
        counted[outcome] = counted.get(outcome, 0) + 1
    return counted


def run_job(context: Any, clock: Callable[[], datetime] | None = None) -> dict[str, int]:
    """The job `pulls.page_link`: one pass with the job's writer and the hub's public address."""
    now = (clock or context.clock)()
    on = context.config.features.enabled(PULL_PAGE_LINK)
    return run_pass(context.pool, now, WRITER[0], on=on, origin=context.config.public.origin)
