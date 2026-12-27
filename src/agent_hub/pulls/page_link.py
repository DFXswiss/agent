"""The page line of a pull request opened or edited on GitHub itself (PR-2319, the second step of PR-2279; the link at
the top of the pull request text, `docs/platform/pull-request-records.md`): the hub's job `pulls.page_link`.

Every pull request of a repository the platform coordinates carries as the first line of its text the address of its
page (`<public address of the hub>/github/<owner>/<repo>/pull/<number>`). A pull request a session opens or changes
gets it from the device that writes the text (`agent_runner.github.pull_page`, decided by the hub at the registration,
`agent_hub.operations.pullpage`). A pull request a person opened on GitHub directly, and a text changed on GitHub
itself, get it from this job, while the switch `pull_page_link` (`src/agent_hub/features.json`) is on:

- **Noted from the delivery.** The relay of the stored deliveries (`agent_hub.webhooks.relay`) hands every
  `pull_request` delivery of the actions `opened` and `edited` that it hands to the pull reader to `PENDING.note`.
  `PENDING` keeps, per pull request, the delivery with the highest `seq` only, in memory (`Pending`, at most
  `PENDING_MAX` pull requests, counting the ones a pass took and has not decided yet: a note the pass keeps for a retry
  goes back into the room it held, so the bound holds while the relay notes during the pass). While the switch is off
  nothing is noted, and the next pass drops what was noted.
- **Settled first.** A noted delivery is taken only `SETTLE_SECONDS` after it was noted, and a later delivery of the
  same pull request - the runner's own second write of a creation, or a person's next edit - replaces it before it is
  judged.
- **Read right before the write.** For each settled pull request (at most `LIMIT` a pass, oldest first) the job reads
  in one statement whether its repository is a listed, coordinated repository of an organization the writer acts for
  (`COORDINATED`) and the name the hub keeps of it. When the delivery's text has the line first already, nothing is
  read or written (`present`). Otherwise the job reads the pull request's current text from GitHub
  (`GET /repos/{owner}/{repo}/pulls/{number}`); an answer that names no state `open` or `closed`, or names it open
  without a field `body` that is a text or null, is no usable answer (`unclear:invalid_answer`, nothing is written,
  tried again with a fresh read); when its first line is the address, nothing is written (`present`);
  else it writes exactly that read text with the line first (`put_first`: every leading copy of the line and the
  blank lines after it taken off, then the line, a blank line and the rest) with one
  `PATCH /repos/{owner}/{repo}/pulls/{number} {body}`. Both requests run outside every transaction (ADR-1191 section
  3) and outside every request of the Agent API. A pull request the delivery or GitHub names closed is left as it is
  (`closed`); a delivery that names it closed costs no read.
- **The one gap.** GitHub's API has no conditional update of a pull request's text: an edit of a person that reaches
  GitHub between the job's read and its write is overwritten by the write. That gap is accepted; GitHub keeps the
  earlier text in the edit history of the description.
- **Durable without a table of its own.** The hub keeps every delivery (`hub.github_delivery_raw`, E-66): after a
  start of the hub process or a switch-on, and after a note was left out for the bound `PENDING_MAX` (counted in
  `left_out` and logged `pulls.page_link left_out`), the job sweeps the stored `opened` and `edited` deliveries again
  (`sweep`, `SWEEP`): after a start from the lowest `seq` of the `WINDOW_LIMIT` latest deliveries received more
  than `WINDOW_MARGIN` before the `SWEEP_WINDOW` before it (from the first `seq` when there is none) to the newest
  one stored then (`WINDOW`, at most `WINDOW_LIMIT` rows of the index `github_delivery_raw_received` and one of the
  primary key; why no delivery of the window is skipped: `WINDOW`), marked done only once that statement's
  transaction committed and its result is taken, so a failed one is read again by the next pass; after a note left
  out from the `seq` of the earliest delivery left out to the latest one, by `seq` in pages of at most
  `SWEEP_PAGE` rows of the primary key - every stored delivery counts, so a statement scans no more rows whatever the
  table holds -, at most `SWEEP_PAGES` pages a pass, and only while `PENDING` has room. It never goes past a row it
  could not note for the switch or the bound (`Pending.noting`), and goes on in the next pass from the last `seq` it
  read; a note left out after the sweep began extends its end (`sweep_until`). A delivery the job judged already in
  this process is never noted again (the newest judged `seq` of each pull request, at most `JUDGED_MAX`). A pull
  request opened while the hub was stopped longer than `SWEEP_WINDOW` gets its line from its next delivery.
- **One definition.** The rows the job notes are one set: a `pull_request` delivery of the actions `opened` or
  `edited`, from a hook whose deliveries the relay hands to the pull reader (`noted_kinds`; an `app` hook's copy is not
  while `webhooks.relay.APP_HOOK_HANDOFF` is off), in the form `noted_of` reads. The relay's note
  (`webhooks.relay._note`) and the sweep (`SWEEP`) take it from here (`NOTED_FROM`, `NOTED_ROWS`, `noted_kinds`,
  `noted_of`).
- **The path of the hub's coordination.** The writer is the coordination executor's (`agent_hub.coordinator.writes
  .Coordination`): DFX Agent's App over the hub's shared credential provider (`agent_hub.dfx_app.shared`, ADR-1759),
  its counted exit (`agent_hub.github_calls`, exit `dfx_app`), its role `coordinator` and the operation `pull.text` of
  `dfx_app.json` (`metadata` read, `pull_requests` write; the provider sends a write only as `PATCH .../pulls/{number}`
  with exactly the field `body`, `provider.WRITES`, `provider.TEXT_ONLY`), only for a repository in the organization's
  scope of ADR-1778 the merge executor keeps (`Coordination.permits`), with the installation's one rate guard and
  request budget (`provider.RateGuard`). While the provider is not ready, acts for no organization, or that scope is not
  known, nothing is read or written and the notes wait (`waiting`); a repository that is no listed, coordinated one of
  an organization the writer acts for is `not_coordinated`; outside the scope `refused:not_found`. Outside production
  no provider exists (ADR-1759 section 0), so a development or staging hub reads and writes nothing.
- **Outcomes.** Decided, the note is dropped: `present`, `written`, `closed`, `not_coordinated`, `refused:not_found`
  (outside the scope) and `refused:http_<status>` (GitHub refused the read or the write). Not decided yet, the note
  stays (`kept`, `Pending.keep`) and is judged again - with a fresh read - after `SETTLE_SECONDS`, then after twice as
  long each time up to `RETRY_SECONDS`, at most `RETRY_MAX` times (then `given_up`, logged): `held:<code>` (nothing
  reached GitHub, or its rate limit answered - the provider's rate guard, a token refused while a key rotates),
  `unclear:<code>` (a request was sent without a usable answer), `no_writer` (the writer went away within the pass)
  and `failed`; `waiting` counts the notes of a pass that judged nothing. Each pull request's outcome is logged
  (`pulls.page_link repo= pr= outcome=`).

No Agent API request waits for any of it; the job stores nothing and deletes nothing (no table, E-66 holds trivially),
and a pull request is held in memory only until the job decided it.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from agent_hub.coordinator import machine
from agent_hub.coordinator.writes import RATE_LIMITED, SENT, Coordination, Target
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
JUDGED_MAX = 10000
"""The pull requests whose judged delivery `PENDING` remembers (`Pending.due`), the oldest given up first: a sweep
never notes again a delivery the job judged already."""
SWEEP_WINDOW = timedelta(hours=1)
"""How far before the start of the hub process the first sweep reaches back (module docstring, "Durable")."""
SWEEP_PAGE = 50
"""The stored deliveries one statement of a sweep reads at most, of any kind: the rows the statement scans, not only
the ones it notes."""
SWEEP_PAGES = 4
"""The statements of a sweep one pass runs at most."""
ACTIONS = frozenset({"opened", "edited"})
OPERATION = "pull.text"
"""The operation of `dfx_app.json` the job reads and writes with (role `coordinator`)."""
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
(`noted_kinds`); `SWEEP` reads exactly these rows, and `noted_of` and `noted_kinds` are the same definition in Python.
It filters no row of the statement: it only says which rows carry their body (`CASE`), so the `LIMIT` of the statement
bounds the rows it scans."""
WINDOW_MARGIN = timedelta(minutes=5)
"""How far before the start of the sweep's window (`SWEEP_WINDOW` before the start of the process) `WINDOW` takes
its lower bound: far more than a delivery's route spends between reading its clock and taking `store.RAW_LOCK`
(`WINDOW`)."""
WINDOW_LIMIT = 50
"""The latest deliveries received before the window and its margin whose lowest `seq` is the sweep's lower bound
(`WINDOW`): the rows of the index `github_delivery_raw_received` the statement reads at most."""
WINDOW = (
    "SELECT (SELECT min(w.seq) FROM (SELECT r.seq FROM hub.github_delivery_raw r WHERE r.received_at < %(before)s"
    " ORDER BY r.received_at DESC LIMIT %(limit)s) w), (SELECT max(r.seq) FROM hub.github_delivery_raw r)"
)
"""The window of the sweep after a start of the process (module docstring, "Durable"): the lowest `seq` of the at
most `limit` (`WINDOW_LIMIT`) latest deliveries received before `before` (the start of the window less
`WINDOW_MARGIN`; the entries of the index `github_delivery_raw_received` read backwards from `before`, cut by
`LIMIT`), None when none was received before it, and the newest `seq` (the last entry of the primary key
`github_delivery_raw_pkey`): at most `limit` rows and one row, whatever the table holds.

Why no delivery of the window is skipped: the order of `received_at` and the order of `seq` need not agree - the
route reads its clock before it takes `store.RAW_LOCK` and `store.store_raw` takes `seq` under it, and equal times
have no order of their own - so the `seq` of the first delivery received in the window bounds nothing. A delivery R
received at or after the window's start has a lower `seq` than a delivery F received before `before` only when F took
its `seq` after R committed, so F's route spent more than `WINDOW_MARGIN` between its clock and the lock; R is left
below the bound only when every one of the `limit` deliveries read did so, while in between a route only reads the
active secrets, checks the signature and waits for the lock behind other short inserts
(`webhooks.routes.post_delivery`). Ties and a reversed order inside the window
change nothing, because the bound is taken from deliveries received before it. A few deliveries before the window are
read again with it and judged like every other note (a judged one is never noted again)."""
SWEEP = (
    f"SELECT r.seq, CASE WHEN {NOTED_ROWS} THEN r.body END {NOTED_FROM}"
    " WHERE r.seq > %(after)s AND r.seq <= %(until)s ORDER BY r.seq LIMIT %(limit)s"
)
"""One page of the stored deliveries after a position (`after`, the last `seq` the sweep read) up to the sweep's end
(`until`): a range of the primary key `github_delivery_raw_pkey`, read in its order and cut by `LIMIT`, so it scans at
most `limit` rows (at most `SWEEP_PAGE`), each joined to its hook by the hook's primary key; only a row the job notes
(`NOTED_ROWS`, the hooks of `kinds`, as `webhooks.relay._hand_on` decides them) carries its body, every other row only
its `seq`, which moves the position on."""
PRESENT, WRITTEN, CLOSED, NOT_COORDINATED, NO_WRITER = "present", "written", "closed", "not_coordinated", "no_writer"
WAITING, HELD, FAILED, GIVEN_UP = "waiting", "held", "failed", "given_up"
"""`WAITING`: the notes a pass left in `PENDING` unjudged because the writer is not ready or does not know yet which
repositories it reaches (`ready`); `held:<code>`: nothing reached GitHub, or GitHub's rate limit answered
(`TextWriter`); `FAILED`: the judgement raised; `GIVEN_UP`: a note kept `RETRY_MAX` times (`Pending.keep`)."""
RETRY_MAX = 16
"""How often a note the job could not decide is judged at most (`Pending.keep`): with the waits of `RETRY_SECONDS`,
about two and a half hours."""
RETRY_SECONDS = 900.0
"""The longest wait before a kept note is judged again (`Pending.keep`)."""
NOTED, OFF, NOT_WANTED, LEFT_OUT = "noted", "off", "not_wanted", "left_out"
"""Why a delivery was or was not noted (`Pending.noting`): a sweep goes past a row only when it was noted or is not
wanted, and stops before a row it could not note for the switch or the bound."""
_CODE = re.compile(r"[^a-z0-9_]")
INVALID = object()
"""A field GitHub's answer does not carry (`TextWriter.read`): neither a text nor null."""


def _code(kind: str, code: str) -> str:
    """`<kind>:<code>` with the code in lower case, at most 40 characters of `[a-z0-9_]` (as the coordination executor
    names its outcomes)."""
    return f"{kind}:" + (_CODE.sub("_", code.lower())[:40] or "unknown")


@dataclass(frozen=True)
class Noted:
    """A delivery of a pull request (module docstring): the repository as the payload names it, the number, the text
    the delivery carries, the delivery's `seq`, the moment it was noted, how often the job judged it without deciding it
    (`Pending.keep`), and whether the delivery names the pull request closed (`judge` reads nothing then)."""

    repo: str
    number: int
    body: str
    seq: int
    at: datetime
    tries: int = 0
    closed: bool = False

    @property
    def key(self) -> tuple[str, int]:
        return self.repo.lower(), self.number


def noted_of(event: str, payload: Mapping[str, Any], seq: int, at: datetime) -> Noted | None:
    """The noted delivery of a `pull_request` delivery of the actions `ACTIONS` (module docstring), noted at `at`;
    None for every other delivery or one out of form."""
    if event != "pull_request" or payload.get("action") not in ACTIONS:
        return None
    pull, repository = payload.get("pull_request"), payload.get("repository")
    number = pull.get("number") if isinstance(pull, Mapping) else None
    name = repository.get("full_name") if isinstance(repository, Mapping) else None
    body = pull.get("body") if isinstance(pull, Mapping) else None
    if type(number) is not int or number < 1 or not isinstance(name, str) or "/" not in name:
        return None
    if body is not None and not isinstance(body, str):
        return None
    closed = isinstance(pull, Mapping) and pull.get("state") == "closed"
    return Noted(name, number, body or "", seq, at, closed=closed)


class Pending:
    """The noted deliveries of one hub process, by pull request, and the sweep that notes the stored deliveries again
    (module docstring); thread-safe."""

    def __init__(self, limit: int = PENDING_MAX) -> None:
        self._lock = threading.Lock()
        self._noted: dict[tuple[str, int], Noted] = {}
        self._judged: dict[tuple[str, int], int] = {}
        self._taken: set[tuple[str, int]] = set()
        """The pull requests `due` took and the pass has not decided yet (`keep`, `release`): they count against the
        bound, so a note kept for a retry finds the room it held."""
        self._limit = limit
        self.on = False
        self.left_out = 0
        self.started = False
        """The first sweep after the start of the process was set (`sweep_from`, `WINDOW`)."""
        self.sweep_from: int | None = None
        """The lowest `seq` the sweep reads; None while no sweep is due."""
        self.sweep_until: int | None = None
        """The highest `seq` the sweep reads."""
        self.position: int | None = None
        """Where the sweep under way goes on: the `seq` of the last stored delivery it read; None: from `sweep_from`."""

    def switch(self, on: bool) -> None:
        """The switch of this pass: off drops every noted delivery and every due sweep."""
        with self._lock:
            self.on = on
            if not on:
                self._noted.clear()
                self._judged.clear()
                self._taken.clear()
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
        is off; `NOT_WANTED` for another delivery or one out of form, or a pull request noted or judged with a higher
        `seq` already; `LEFT_OUT` for the bound, which counts the pull requests noted and the ones a pass took and has
        not decided yet, `_held`; a newer delivery of a pull request the pass judges takes no more room). One left out
        for the bound is counted (logged with its arrival `received`) and due for a sweep from its `seq`: a sweep under
        way goes back to it when its `seq` is not past the sweep's position, and reads up to it when it is past the
        sweep's end (`sweep_until`)."""
        if not self.on:
            return OFF
        found = noted_of(event, payload, seq, now)
        if found is None:
            return NOT_WANTED
        with self._lock:
            kept = self._noted.get(found.key)
            if (kept is not None and kept.seq >= found.seq) or self._judged.get(found.key, 0) >= found.seq:
                return NOT_WANTED
            if kept is None and found.key not in self._taken and self._held() >= self._limit:
                self.left_out += 1
                self.sweep_from = seq if self.sweep_from is None else min(self.sweep_from, seq)
                self.sweep_until = seq if self.sweep_until is None else max(self.sweep_until, seq)
                if self.position is not None and seq <= self.position:
                    self.position = None  # the sweep under way goes back to the earlier delivery
                LOG.warning(
                    "pulls.page_link left_out repo=%s pr=%d seq=%d received=%s (%d noted)",
                    found.repo,
                    found.number,
                    seq,
                    (received or now).isoformat(),
                    self._limit,
                )
                return LEFT_OUT
            self._noted[found.key] = found
        return NOTED

    def keep(self, noted: Noted, now: datetime) -> bool:
        """Keep a note the job could not decide yet (`kept`) for a later pass, unless a newer delivery of its pull
        request was noted meanwhile: judged again - with a fresh read - `SETTLE_SECONDS` after `now`, then after twice
        as long each time, at most `RETRY_SECONDS` apart; False once it was judged `RETRY_MAX` times without a decision
        (given up, logged: a later delivery of the pull request, or the sweep after a start, notes it again). It goes
        back into the room `due` took for it; a note whose room the switch dropped meanwhile (`switch`) is not kept."""
        with self._lock:
            reserved = noted.key in self._taken
            self._taken.discard(noted.key)
            if noted.tries + 1 >= RETRY_MAX:
                return False
            if reserved and noted.key not in self._noted:
                wait = min(SETTLE_SECONDS * 2**noted.tries, RETRY_SECONDS)
                at = now + timedelta(seconds=wait - SETTLE_SECONDS)  # `due` takes it `SETTLE_SECONDS` after `at`
                self._noted[noted.key] = replace(noted, tries=noted.tries + 1, at=at)
        return True

    def release(self, noted: Noted) -> None:
        """The pass decided `noted`: the room `due` took for it is free."""
        with self._lock:
            self._taken.discard(noted.key)

    def due(self, now: datetime, limit: int = LIMIT) -> list[Noted]:
        """Take the noted deliveries noted at least `SETTLE_SECONDS` before `now`, oldest first, at most `limit`; each
        holds its room until the pass decided it (`release`) or kept it (`keep`)."""
        with self._lock:
            ready = sorted(
                (found for found in self._noted.values() if found.at <= now - timedelta(seconds=SETTLE_SECONDS)),
                key=lambda found: found.seq,
            )[:limit]
            for found in ready:
                del self._noted[found.key]
                self._taken.add(found.key)
                self._judged.pop(found.key, None)
                if len(self._judged) >= JUDGED_MAX:
                    del self._judged[next(iter(self._judged))]
                self._judged[found.key] = found.seq
        return ready

    def _held(self) -> int:
        """The pull requests that count against the bound: the noted ones and the ones a pass took and has not decided
        yet, each once (the caller holds the lock)."""
        return len(self._noted) + sum(1 for key in self._taken if key not in self._noted)

    def room(self) -> int:
        """The pull requests that may still be noted: never below zero, because a kept note goes back into its own
        room (`keep`)."""
        with self._lock:
            return self._limit - self._held()

    def __len__(self) -> int:
        with self._lock:
            return len(self._noted)


PENDING = Pending()
"""The noted deliveries of this hub process (module docstring)."""


def noted_kinds() -> list[str]:
    """The kinds of the hooks whose deliveries the relay hands to the pull reader (`webhooks.relay._hand_on`) and the
    job notes: the relay's `_note` and `SWEEP` take them from here (`NOTED_ROWS`)."""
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
    statements of at most `SWEEP_PAGE` rows each, only while `pending` has room; the deliveries noted. The first call
    after the start of the process reads the window of `SWEEP_WINDOW` (`WINDOW`: from a bound below every delivery
    received in it to the newest one); a sweep ends when it read its last `seq` (`sweep_until`) or a page comes back
    short.
    The start counts as swept only once the transaction of `WINDOW` committed and its result is taken: a failure of it
    (the connection, the statement, the commit) raises, and an answer without its row notes nothing; both leave the
    start due, so the next pass reads `WINDOW` again."""
    with pending._lock:
        starting = not pending.started
    if starting:
        window = {"before": now - SWEEP_WINDOW - WINDOW_MARGIN, "limit": WINDOW_LIMIT}
        with transaction(pool) as connection:
            row = connection.execute(WINDOW, window).fetchone()
        if row is None:  # two aggregates answer one row: none is a failure, the start stays due for the next pass
            LOG.warning("pulls.page_link window answered no row")
            return 0
        bound, top = row
        with pending._lock:
            pending.started = True
            if top is not None:  # an empty table has nothing to sweep
                low, high = 1 if bound is None else int(bound), int(top)  # none before the window: from the first
                pending.sweep_from = low if pending.sweep_from is None else min(pending.sweep_from, low)
                pending.sweep_until = high if pending.sweep_until is None else max(pending.sweep_until, high)
    noted = 0
    for _ in range(SWEEP_PAGES):
        with pending._lock:
            if pending.sweep_from is None or pending.sweep_until is None:
                return noted
            begun = (pending.sweep_from, pending.position)
            after = pending.sweep_from - 1 if pending.position is None else pending.position
            until = pending.sweep_until
        room = pending.room()
        if room <= 0:
            return noted
        limit = min(SWEEP_PAGE, room)
        params: dict[str, Any] = {"after": after, "until": until, "kinds": noted_kinds(), "limit": limit}
        with transaction(pool) as connection:
            rows = connection.execute(SWEEP, params).fetchall()
        stopped, last = False, after
        for seq, body in rows:
            found = None if body is None else _payload(bytes(body))  # no body: a row the job does not note
            reason = NOT_WANTED if found is None else pending.noting("pull_request", found, int(seq), now)
            if reason in (OFF, LEFT_OUT):
                stopped = True  # never past a row it could not note: the next pass reads it again
                break
            noted += reason == NOTED
            last = int(seq)
        with pending._lock:
            if (pending.sweep_from, pending.position) != begun:
                continue  # a left-out note sent the sweep back to an earlier delivery: it reads from there
            pending.position = last
            done = not stopped and (len(rows) < limit or last >= until)
            if done and pending.sweep_until == until:  # a later left-out note extends the end: read on to it
                pending.sweep_from, pending.sweep_until, pending.position = None, None, None
        if stopped or done:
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
    """The coordination executor's writer (`Coordination`) with the one read and the one write of this job (module
    docstring)."""

    def _send(self, target: Target, method: str, body: str | None = None) -> Any:
        """One request of the operation `pull.text` to the pull request of `target`: GitHub's answer, or the outcome
        (a str) when there is none: `held:<code>` when nothing reached GitHub - no provider, the token or the provider's
        own checks and rate guard refused - or GitHub's rate limit answered (`RATE_LIMITED`, `held:http_429`,
        `held:http_403`); `unclear:<code>` when the request was sent without a usable answer (`SENT`)."""
        provider = self._source()
        if provider is None:
            return _code(HELD, "no_provider")
        try:
            client = provider.role("coordinator").client(OPERATION, target.repo, tenant=target.org)
            path = f"/repos/{target.repo}/pulls/{target.number}"
            return client.request(method, path) if body is None else client.request(method, path, json={"body": body})
        except DfxAppError as error:
            if error.code == RATE_LIMITED:
                return _code(HELD, f"http_{error.status}")
            return _code("unclear" if error.code in SENT else HELD, error.code)

    @staticmethod
    def _refused(status: int) -> str:
        return _code("unclear" if status >= 500 else "refused", f"http_{status}")

    def read(self, target: Target) -> tuple[str | None, str]:
        """`GET /repos/{repo}/pulls/{number}`: (None, the current text) for an open pull request; else the outcome
        (`closed`, `refused:http_<status>`, `unclear:<code>`, `held:<code>`) and an empty text. Only an explicit state
        decides: `closed`, or `open` with a field `body` that is a text or null (GitHub's empty description); any other
        answer - no state, another state, no `body`, a `body` of another type - is `unclear:invalid_answer`, so nothing
        is written and the note is judged again with a fresh read."""
        answer = self._send(target, "GET")
        if isinstance(answer, str):
            return answer, ""
        if answer.status != 200 or not isinstance(answer.data, Mapping):
            return self._refused(answer.status if answer.status != 200 else 502), ""
        state = answer.data.get("state")
        if state == "closed":
            return CLOSED, ""
        text = answer.data.get("body", INVALID)
        if state != "open" or not (text is None or isinstance(text, str)):
            return _code("unclear", "invalid_answer"), ""
        return None, text or ""

    def text(self, target: Target, body: str) -> str:
        """`PATCH /repos/{repo}/pulls/{number} {body}`: `machine.DONE_WRITE` for GitHub's `200`; else the outcome
        (`refused:http_<status>`, `unclear:<code>`, `held:<code>`)."""
        answer = self._send(target, "PATCH", body)
        if isinstance(answer, str):
            return answer
        return machine.DONE_WRITE if answer.status == 200 else self._refused(answer.status)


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
    Every other outcome is a decision and drops the note: `WRITTEN`, `PRESENT`, `CLOSED`, `NOT_COORDINATED`,
    `refused:not_found` (outside the known scope) and `refused:http_<status>` (GitHub refused the request)."""
    return outcome in (NO_WRITER, FAILED) or outcome.startswith((f"{HELD}:", "unclear:"))


def _target(pool: Any, noted: Noted, writer: Any) -> Target | str:
    """The pull request to write as the hub keeps its repository, for an organization the writer acts for and whose
    scope it may write; else the outcome (`NO_WRITER` without a statement, `NOT_COORDINATED`, `held:scope_unknown`,
    `refused:not_found`)."""
    acting = ready(writer)
    if not acting:
        return NO_WRITER
    with transaction(pool) as connection:
        rows = connection.execute(COORDINATED, (sorted(acting), noted.repo)).fetchall()
    mine = [(str(row[0]), str(row[1])) for row in rows]  # `COORDINATED` reads only the organizations of `acting`
    if not mine:
        return NOT_COORDINATED
    org, name = mine[0]
    permitted = writer.permission(org, name)
    if permitted is None:
        return _code(HELD, "scope_unknown")  # GitHub did not answer for its account yet (ADR-2842): the note stays
    if not permitted:
        return "refused:not_found"
    return Target(repo=name, number=noted.number, org=org)


def judge(pool: Any, noted: Noted, writer: Any, origin: str) -> str:
    """The outcome of one noted pull request (module docstring, "Read right before the write"): nothing when the
    delivery names it closed, or when the delivery's text or the text read from GitHub has the line first; else one
    write of exactly the read text with the line first."""
    if noted.closed:
        return CLOSED
    target = _target(pool, noted, writer)
    if isinstance(target, str):
        return target
    line = prefix(origin, target.repo) + str(noted.number)
    if first(noted.body, line):
        return PRESENT
    failure, current = writer.read(target)
    if failure is not None:
        return str(failure)
    if first(current, line):
        return PRESENT
    outcome = str(writer.text(target, put_first(current, line)))
    return WRITTEN if outcome == machine.DONE_WRITE else outcome


def run_pass(
    pool: Any, now: datetime, writer: Any, *, on: bool, origin: str, pending: Pending | None = None
) -> dict[str, int]:
    """One pass (module docstring): the sweep where one is due, then the settled pull requests; the count of each
    outcome (and `swept`, the deliveries the sweep noted). Off, it drops every noted delivery, reads and writes
    nothing."""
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
            outcome = judge(pool, noted, writer, origin)
        except Exception:  # one pull request's failure is logged and never stops the others
            LOG.exception("pulls.page_link repo=%s pr=%d failed", noted.repo, noted.number)
            outcome = FAILED
        if not kept(outcome):
            found.release(noted)
        elif not found.keep(noted, now):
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
