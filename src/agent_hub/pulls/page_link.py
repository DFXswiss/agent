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
- **A crossing update within the window.** GitHub's API has no conditional update of a pull request's text, so an
  update of a person or a session that reaches GitHub right before the job's write is overwritten by it, also one whose
  text already carries the line. Its delivery is no echo and is noted. The window is measured with GitHub's own times,
  never with the moment the relay noted the delivery: the job keeps with each text it wrote the `updated_at` of the
  pull request GitHub answered its `PATCH` with (`Written`, `Pending.answered`), and a noted delivery whose
  `pull_request.updated_at` lies within `CROSSING_MAX_SECONDS` of it - after it, or before it for the other order of
  arrival - and whose text is none of the texts whose write GitHub confirmed (by its answer or by the write's echo) is
  a crossing update (`Pending.crossing`), however late a relay hands it on. The job then writes the noted text with
  the line first (`put_first`) once, also when the line is first already, and GitHub's answer to that one write is
  the outcome; a write GitHub did not confirm (`unclear:<code>`) is sent again on the retry, and a write whose echo
  arrived costs no further one. When the update reached GitHub after the job's write instead, the same text is
  written again, which changes nothing. The echo of the first write that arrives
  after that write is still left out (`WRITTEN_PER_PULL_MAX`), so it never writes the older text back. A delivery
  whose `updated_at` lies further from the write - a person's later edit with the line first - is judged as before
  and costs no write.
- **Across a start.** The texts the job wrote live in memory. When it knows none for a pull request - after a start
  of the hub process or a switch turned on -, the App's own `edited` delivery of that pull request (`sender` the App,
  as the echo check knows it, `Noted.from_app`) that the hub stored before that start stands for the job's write,
  with its text and its `updated_at` (`Pending.noting`, counted as `adopted`): only a delivery whose `seq` is at most
  the newest `seq` the start's `WINDOW` read (`Pending.adopt_until`); every App delivery stored after it is a
  session's write like any other, replaces an older note and makes it `superseded` (`newer`). The sweep reads such a
  delivery from the rows its bounded statement reads anyway, and the check of a newer delivery reads it from the
  rows of `NEWER` (`Pending.is_echo` with the note it checks), which also runs, for a pull request whose write this
  process does not know, before a text with the line first is taken as present; such a text waits while the sweep
  after the start has not read the deliveries stored before it (`Pending.swept_to`, `held:sweep`), as a kept note
  that spends a try only in a pass in which the sweep did not move on (`run_pass`, `Pending.moves`), so it is given
  up only after `RETRY_MAX` passes of a stalled sweep. "The start" is the job's first `WINDOW` read after a start of
  the hub process or a switch-on. The gaps that remain are listed under "Outcomes".
- **Settled first.** A noted delivery is taken only `SETTLE_SECONDS` after it was noted (not after GitHub sent it, so
  a relay that lags hands a burst on without judging it at once), and a later delivery of the same pull request - the
  runner's own second write of a creation, or a person's next edit - replaces it before it is judged, so the job
  judges the newest text it knows.
- **Durable without a table of its own.** The hub keeps every delivery (`hub.github_delivery_raw`, E-66): after a
  start of the hub process, and after a note was left out for the bound `PENDING_MAX` (counted in `left_out` and logged
  `pulls.page_link left_out`), the job sweeps the stored `opened` and `edited` deliveries of the pull requests again
  (`sweep`, `SWEEP`): after a start from the first delivery that arrived in the `SWEEP_WINDOW` before it to the newest
  one stored then (`WINDOW`, one row of the index `github_delivery_raw_received` and one of the primary key), after a
  note left out from the `seq` of the earliest delivery left out to the latest one, by `seq` in pages of at most
  `SWEEP_PAGE` rows of the primary key - every stored delivery counts, so a statement scans no more rows whatever the
  table holds -, at most `SWEEP_PAGES` pages a pass, and only while `PENDING` has room. It never goes past a row it
  could not note for the switch or the bound (`Pending.noting`), and goes on in the next pass from the last `seq` it
  read; a note left out after the sweep began extends its end (`sweep_until`), so the sweep ends only when nothing was
  left out after it began.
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
  that pull request. The check scans at most `NEWER_LIMIT` stored rows of any repository, in the order of the primary
  key, and returns a text only for a row of the same repository and pull request number (the payload's `"number"`);
  when they do not tell, it writes nothing yet (`unchecked`):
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
  reached GitHub, or its rate limit wrote nothing - the provider's rate guard, a token refused while a key rotates;
  `held:sweep` while the sweep after a start has not read the deliveries stored before the note, "Across a start"),
  `unclear:<code>` (the request was sent without a usable answer; the same text written again is harmless, and a
  person's edit since is a newer delivery), `no_writer` (the writer went away within the pass) and `failed`;
  `unchecked` stays by `Pending.recheck`; `waiting` counts the notes of a pass that judged nothing. Each pull
  request's outcome is logged (`pulls.page_link repo= pr= outcome=`). An update that crossed the job's write within
  the window is overwritten for the moment; its own delivery, noted after the write, brings it back with the line
  first in the job's next pass after it settled ("A crossing update within the window"). The gaps that remain, where
  a crossing update stays as GitHub holds it or another text is written over it:
  - an update whose `updated_at` lies further from GitHub's `updated_at` of the job's write than
    `CROSSING_MAX_SECONDS`;
  - after a start (the job's first `WINDOW` read after a start of the hub process or a switch-on), an update whose
    crossed write's delivery the hub did not store before the start, or stored before the sweep's window
    (`SWEEP_WINDOW`);
  - after a start, a text with the line first that waits for a start sweep that stalls (no room) for `RETRY_MAX`
    passes (`given_up`);
  - a crossing write that stays undecided (`held:<code>`, `unclear:<code>`) for `RETRY_MAX` tries (`given_up`);
  - after a start, a session's write through the App stored before the start may be taken for the job's write, and a
    person's older note within the window of it is then written over it with the line first ("Across a start").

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
from dataclasses import dataclass, field, replace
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
CROSSING_MAX_SECONDS = 120.0
"""How far GitHub's `updated_at` of a delivery may lie from GitHub's `updated_at` of the job's own write to count as
an update that crossed it (`Pending.crossing`), measured with GitHub's times and never with the moment the relay noted
the delivery: a crossing update reaches GitHub within moments of the write, however late the relay hands it on; a
person's later edit whose line is first already is no crossing update and costs no write."""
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
the same definition in Python. It filters no row of a statement: it only says which rows carry their body (`CASE`), so
the `LIMIT` of each statement bounds the rows it scans."""
WINDOW = (
    "SELECT (SELECT r.seq FROM hub.github_delivery_raw r WHERE r.received_at >= %(start)s ORDER BY r.received_at"
    " LIMIT 1), (SELECT max(r.seq) FROM hub.github_delivery_raw r)"
)
"""The window of the sweep after a start of the process (module docstring, "Durable"): the `seq` of the first delivery
that arrived at or after `start` (the first entry of the index `github_delivery_raw_received` from `start`) and the
newest `seq` (the last entry of the primary key `github_delivery_raw_pkey`); one row each, whatever the table holds."""
SWEEP = (
    f"SELECT r.seq, CASE WHEN {NOTED_ROWS} THEN r.body END {NOTED_FROM}"
    " WHERE r.seq > %(after)s AND r.seq <= %(until)s ORDER BY r.seq LIMIT %(limit)s"
)
"""One page of the stored deliveries after a position (`after`, the last `seq` the sweep read) up to the sweep's end
(`until`): a range of the primary key `github_delivery_raw_pkey`, read in its order and cut by `LIMIT`, so it scans at
most `limit` rows (at most `SWEEP_PAGE`), each joined to its hook by the hook's primary key; only a row the job notes
(`NOTED_ROWS`, the hooks of `kinds`, as `webhooks.relay._hand_on` decides them) carries its body, every other row only
its `seq`, which moves the position on."""
PRESENT, WRITTEN, NOT_COORDINATED, NO_WRITER = "present", "written", "not_coordinated", "no_writer"
SUPERSEDED, UNCHECKED = "superseded", "unchecked"
"""The outcomes of a note the job does not write because the hub stored a newer delivery of its pull request
(`SUPERSEDED`), or could not tell within `NEWER_LIMIT` rows (`UNCHECKED`) (module docstring, "Never an older text")."""
NEWER = (
    f"SELECT r.seq, CASE WHEN r.repository = %(repo)s AND {NOTED_ROWS} THEN CASE WHEN encode(r.body, 'escape')"
    " ~ ('\"number\":[[:space:]]*' || %(number)s::text || '[^0-9]') THEN r.body END END"
    f" {NOTED_FROM} WHERE r.seq > %(seq)s ORDER BY r.seq LIMIT %(limit)s"
)
"""The stored deliveries newer than a note, or than the last row an earlier check read (`seq`): a range of the primary
key `github_delivery_raw_pkey`, read in its order and cut by `LIMIT`, so it scans at most `NEWER_LIMIT` rows of any
repository, each joined to its hook by the hook's primary key; only a row the job notes (`NOTED_ROWS`) of the
repository whose payload names the pull request's number (`"number"`, the payload's own and the pull request's;
`number` the number as text) carries its body (`newer`), every other row only its `seq`. The number is matched in the
stored bytes only for the rows of the repository the job notes, never parsed; a row of another pull request that
names the number elsewhere returns its body, and `newer` leaves it out by the pull request it names."""
NEWER_LIMIT = 500
"""The rows `NEWER` scans in one check, of any repository; when they do not tell, the note is kept `UNCHECKED` with the
`seq` of the last row read, and the next pass goes on from there (`Pending.recheck`)."""
WAITING, HELD, FAILED, GIVEN_UP = "waiting", "held", "failed", "given_up"
"""`WAITING`: the notes a pass left in `PENDING` unjudged because the writer is not ready or does not know yet which
repositories it reaches (`ready`); `held:<code>`: the writer sent nothing to GitHub, or GitHub's rate limit wrote
nothing (`TextWriter.text`); `FAILED`: the judgement raised; `GIVEN_UP`: a note kept `RETRY_MAX` times
(`Pending.keep`)."""
HELD_SWEEP = "held:sweep"
"""A text with the line first of a pull request whose write this process does not know, while the sweep after a start
has not read the deliveries stored before it (`Pending.swept_to`, module docstring "Across a start"): kept like every
`held:<code>`, so it waits at most `RETRY_MAX` judgements, also while the sweep waits for room."""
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
    updated: datetime | None = field(default=None, compare=False)
    """GitHub's `pull_request.updated_at` of the delivery: the moment GitHub says the pull request changed, however late
    the relay hands the delivery on (`Pending.crossing`); None without a readable one."""

    @property
    def key(self) -> tuple[str, int]:
        return self.repo.lower(), self.number

    @property
    def from_app(self) -> bool:
        """An `edited` delivery DFX Agent's App sent (`own_login`): the job's own write or a session's change through
        the App."""
        return self.action == "edited" and self.sender is not None and self.sender.lower() == own_login().lower()


def github_time(value: object) -> datetime | None:
    """A time as GitHub writes it (`2026-12-23T17:00:00Z`), with its zone; None for anything else."""
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


@dataclass
class Written:
    """A text the job wrote for a pull request (`Pending.wrote`) and GitHub's `updated_at` of that write: from GitHub's
    answer to the write, else from its echo (`Pending._echo`), or - for an `edited` delivery of the App the job takes
    for its own write after a start (`Pending.noting`) - from that delivery; None while GitHub named none."""

    text: str
    updated: datetime | None = None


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
    sender_login = login if isinstance(login, str) else None
    updated = github_time(pull.get("updated_at")) if isinstance(pull, Mapping) else None
    return Noted(name, number, body or "", seq, at, sender_login, str(action), updated=updated)


class Pending:
    """The noted deliveries of one hub process, by pull request, the texts of the job's own writes and the sweep that
    notes the stored deliveries again (module docstring); thread-safe."""

    def __init__(self, limit: int = PENDING_MAX) -> None:
        self._lock = threading.Lock()
        self._noted: dict[tuple[str, int], Noted] = {}
        self._written: dict[tuple[str, int], list[Written]] = {}
        self._judged: dict[tuple[str, int], int] = {}
        self._limit = limit
        self.on = False
        self.left_out = 0
        self.echoes = 0
        self.adopted = 0
        """The `edited` deliveries of the App taken for the job's own write (`noting`)."""
        self.adopt_until: int | None = None
        """The newest `seq` the `WINDOW` of the start or switch-on read: only an App delivery stored up to it may be
        taken for the job's own write (`adoptable`); None before that read, so no delivery is."""
        self.started = False
        """The first sweep after the start of the process was set (`sweep_from`, `WINDOW`)."""
        self.sweep_from: int | None = None
        """The lowest `seq` the sweep reads; None while no sweep is due."""
        self.sweep_until: int | None = None
        """The highest `seq` the sweep reads."""
        self.position: int | None = None
        """Where the sweep under way goes on: the `seq` of the last stored delivery it read; None: from `sweep_from`."""
        self.moves = 0
        """How often a sweep moved its position on or ended (`sweep`): a pass in which it did not, while a sweep is
        due, is a pass of a stalled sweep (`run_pass`, `HELD_SWEEP`)."""

    def switch(self, on: bool) -> None:
        """The switch of this pass: off drops every noted delivery, every kept own text and every due sweep."""
        with self._lock:
            self.on = on
            if not on:
                self._noted.clear()
                self._written.clear()
                self._judged.clear()
                self.started, self.sweep_from, self.sweep_until, self.position = False, None, None, None
                self.adopt_until = None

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
        (logged with its arrival `received`) and due for a sweep from its `seq`: a sweep under way goes back to it when
        its `seq` is not past the sweep's position, and reads up to it when it is past the sweep's end
        (`sweep_until`). An `edited` delivery of the App stored before the start or switch-on, for a pull request the
        job wrote nothing for in this process, is taken for the job's own write (`_adoptable`, module docstring "Across
        a start"): its text and GitHub's `updated_at` are kept as written (`adopted`); while a note of the pull request
        waits, the delivery is not noted, so it never replaces that note, else it is noted as any other. Every other
        delivery of the App is noted as any other."""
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
            if self._adoptable(found):
                self._keep_written(found.key, Written(found.body, found.updated))
                self.adopted += 1
                if kept is not None:
                    return NOT_WANTED
            if (kept is not None and kept.seq >= found.seq) or self._judged.get(found.key, 0) >= found.seq:
                return NOT_WANTED
            if kept is None and len(self._noted) >= self._limit:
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

    def _echo(self, found: Noted) -> bool:
        """The delivery is the echo of the job's own write (module docstring): an `edited` delivery of DFX Agent's App
        with exactly a text the job wrote for that pull request. The kept texts stay (at most `WRITTEN_PER_PULL_MAX` of
        at most `WRITTEN_MAX` pull requests), so the check of a newer delivery leaves the same echo out (`newer`), and
        the late echo of a first write is no crossing update of the crossing write after it. An echo names GitHub's
        `updated_at` of the write, which a write without a readable answer takes from it. The caller holds the lock."""
        if not found.from_app:
            return False
        for written in self._written.get(found.key, ()):
            if written.text == found.body:
                if written.updated is None:
                    written.updated = found.updated
                return True
        return False

    def _adoptable(self, found: Noted) -> bool:
        """`found` may be taken for the job's own write (module docstring, "Across a start"): an `edited` delivery of
        the App for a pull request the job knows no write of in this process, stored at or before the newest `seq` the
        `WINDOW` of the start or switch-on read (`adopt_until`). An App delivery stored after it is a session's write,
        never the job's. The caller holds the lock."""
        return (
            found.from_app
            and found.key not in self._written
            and self.adopt_until is not None
            and found.seq <= self.adopt_until
        )

    def is_echo(self, found: Noted, against: Noted | None = None) -> bool:
        """`_echo` for a caller without the lock (`newer`). With `against`, the note `newer` checks: an `edited`
        delivery of the App the job may take for its own write (`_adoptable`), whose `updated_at` lies within
        `CROSSING_MAX_SECONDS` of the note's, is taken for the job's own write as `noting` takes it (`adopted`), so the
        note is judged as an update that may have crossed it; every other App delivery supersedes the note."""
        with self._lock:
            if self._echo(found):
                return True
            if (
                against is None
                or not self._adoptable(found)
                or found.updated is None
                or against.updated is None
                or abs(found.updated - against.updated) > timedelta(seconds=CROSSING_MAX_SECONDS)
            ):
                return False
            self._keep_written(found.key, Written(found.body, found.updated))
            self.adopted += 1
            return True

    def wrote_before(self, noted: Noted) -> bool:
        """The job knows a text written for the pull request of `noted` in this process (`Written`)."""
        with self._lock:
            return noted.key in self._written

    def swept_to(self, noted: Noted) -> bool:
        """No sweep under way still has to read a stored delivery older than `noted` (`sweep`): the App's own write of
        its pull request stored before it - after a start or a switch-on - is then known (`noting`, `adopted`)."""
        with self._lock:
            if self.sweep_from is None or self.sweep_from >= noted.seq:
                return True
            return self.position is not None and self.position >= noted.seq - 1

    def crossing(self, noted: Noted) -> bool:
        """The note may be a crossing update (module docstring, "A crossing update within the window"): the job wrote a
        text for its pull request (`Written`), GitHub's `updated_at` of the note lies within `CROSSING_MAX_SECONDS`
        before or after GitHub's `updated_at` of such a write - times GitHub gives, so a relay that hands the delivery on late changes
        nothing -, and the note is no echo (`noting` never notes one) and carries another text than every write GitHub
        confirmed (`Written.updated`, from the answer to the write or from its echo). Such a text may have reached
        GitHub before the job's write, which then overwrote it, so the job writes it once with the line first, also when
        it carries the line; GitHub's answer to that write is the note's outcome. A write of the same text GitHub did
        not confirm (`unclear:<code>`) leaves the note a crossing update, so its retry sends it again; once the write
        is confirmed, the note is none. Without a time of GitHub on either side the note is no crossing update."""
        if noted.updated is None:
            return False
        window = timedelta(seconds=CROSSING_MAX_SECONDS)
        with self._lock:
            kept = self._written.get(noted.key, [])
            if any(written.text == noted.body and written.updated is not None for written in kept):
                return False  # GitHub confirmed a write of this text: it holds it
            return any(
                written.updated is not None and abs(noted.updated - written.updated) <= window for written in kept
            )

    def recheck(self, noted: Noted, checked: int) -> None:
        """Keep a note `UNCHECKED` up to the row `checked` for the next pass (`newer`), unless a newer delivery of its
        pull request was noted meanwhile, which is judged instead."""
        with self._lock:
            if noted.key not in self._noted:
                self._noted[noted.key] = replace(noted, checked=checked)

    def keep(self, noted: Noted, now: datetime, *, spend: bool = True) -> bool:
        """Keep a note the job could not decide yet (`KEPT`) for a later pass, unless a newer delivery of its pull
        request was noted meanwhile: judged again `SETTLE_SECONDS` after `now`, then after twice as long each time, at
        most `RETRY_SECONDS` apart; False once it was judged `RETRY_MAX` times without a decision (given up, logged:
        a later delivery of the pull request, or the sweep after a start, notes it again). Without `spend` - a note
        that waits for a sweep that moved on in this pass (`HELD_SWEEP`, `run_pass`) - it is judged again
        `SETTLE_SECONDS` after `now` and spends no try."""
        if spend and noted.tries + 1 >= RETRY_MAX:
            return False
        wait = min(SETTLE_SECONDS * 2**noted.tries, RETRY_SECONDS) if spend else SETTLE_SECONDS
        with self._lock:
            if noted.key not in self._noted:
                at = now + timedelta(seconds=wait - SETTLE_SECONDS)  # `due` takes it `SETTLE_SECONDS` after `at`
                self._noted[noted.key] = replace(noted, tries=noted.tries + int(spend), at=at)
        return True

    def _keep_written(self, key: tuple[str, int], written: Written) -> None:
        """Keep `written` after the texts written before for the pull request `key`, at most `WRITTEN_PER_PULL_MAX` of
        at most `WRITTEN_MAX` pull requests. The caller holds the lock."""
        texts = [*self._written.pop(key, []), written][-WRITTEN_PER_PULL_MAX:]
        if len(self._written) >= WRITTEN_MAX:
            del self._written[next(iter(self._written))]
        self._written[key] = texts

    def wrote(self, noted: Noted, text: str) -> None:
        """Keep the text the job writes for the pull request of `noted`, right before the write (`Pending._echo`,
        `Pending.crossing`); GitHub's `updated_at` follows with its answer (`answered`) or its echo."""
        with self._lock:
            self._keep_written(noted.key, Written(text))

    def answered(self, noted: Noted, text: str, updated: datetime | None) -> None:
        """GitHub's `updated_at` of the job's write of `text`, as GitHub answered the write."""
        if updated is None:
            return
        with self._lock:
            for written in reversed(self._written.get(noted.key, [])):
                if written.text == text:
                    written.updated = updated
                    return

    def forget(self, noted: Noted, text: str) -> None:
        """Give up the kept text of a write that did not happen (the newest one with that text); the texts of the
        writes before it stay."""
        with self._lock:
            texts = self._written.get(noted.key, [])
            for index in range(len(texts) - 1, -1, -1):
                if texts[index].text == text:
                    del texts[index]
                    break
            if not texts:
                self._written.pop(noted.key, None)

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
    statements of at most `SWEEP_PAGE` rows each, only while `pending` has room; the deliveries noted. The first call
    after the start of the process reads the window of `SWEEP_WINDOW` (`WINDOW`: from the first delivery that arrived in
    it to the newest one); a sweep ends when it read its last `seq` (`sweep_until`) or a page comes back short."""
    with pending._lock:
        starting = not pending.started
        pending.started = True
    if starting:
        with transaction(pool) as connection:
            first_seq, top = connection.execute(WINDOW, {"start": now - SWEEP_WINDOW}).fetchone()
        with pending._lock:
            pending.adopt_until = 0 if top is None else int(top)  # stored before the start (`Pending._adoptable`)
        if first_seq is not None and top is not None:
            with pending._lock:
                low, high = int(first_seq), int(top)
                pending.sweep_from = low if pending.sweep_from is None else min(pending.sweep_from, low)
                pending.sweep_until = high if pending.sweep_until is None else max(pending.sweep_until, high)
                if pending.position is not None and low <= pending.position:
                    pending.position = None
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
            if last > after or done:
                pending.moves += 1  # the sweep moved on: a note waiting for it spends no try (`run_pass`)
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
    """The coordination executor's writer (`Coordination`) with the one write of this job (module docstring)."""

    def text(self, target: Target, body: str) -> tuple[str, datetime | None]:
        """`PATCH /repos/{repo}/pulls/{number} {body}` through the provider's role `coordinator` and operation
        `pull.text`, and GitHub's `updated_at` of the pull request its answer names (None without one):
        `machine.DONE_WRITE` for GitHub's `200`; `refused:http_<status>` for GitHub's refusal of the write;
        `unclear:<code>` when the request was sent without a usable answer (`SENT`, a `5xx`); `held:<code>` when
        nothing reached GitHub - no provider, the token or the provider's own checks and rate guard refused - or
        GitHub's rate limit wrote nothing (`RATE_LIMITED`, `held:http_429`, `held:http_403`)."""
        provider = self._source()
        if provider is None:
            return _code(HELD, "no_provider"), None
        try:
            client = provider.role("coordinator").client(OPERATION, target.repo, tenant=target.org)
        except DfxAppError as error:
            return _code(HELD, error.code), None
        try:
            answer = client.request("PATCH", f"/repos/{target.repo}/pulls/{target.number}", json={"body": body})
        except DfxAppError as error:
            if error.code == RATE_LIMITED:
                return _code(HELD, f"http_{error.status}"), None
            return _code("unclear" if error.code in SENT else HELD, error.code), None
        if answer.status == 200:
            data = getattr(answer, "data", None)
            return machine.DONE_WRITE, github_time(data.get("updated_at")) if isinstance(data, Mapping) else None
        return _code("unclear" if answer.status >= 500 else "refused", f"http_{answer.status}"), None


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
    params = {
        "seq": after,
        "repo": noted.repo.lower(),
        "number": str(noted.number),
        "kinds": noted_kinds(),
        "limit": NEWER_LIMIT,
    }
    with transaction(pool) as connection:
        rows = connection.execute(NEWER, params).fetchall()
    for seq, body in rows:
        found = None if body is None else _payload(bytes(body))  # no body: a row the job does not note
        later = None if found is None else noted_of("pull_request", found, int(seq), noted.at)
        if later is not None and later.key == noted.key and not keeper.is_echo(later, noted):
            return SUPERSEDED, int(seq)
        after = int(seq)
    return (UNCHECKED if len(rows) >= NEWER_LIMIT else None), after


def judge(
    pool: Any, noted: Noted, writer: Any, origin: str, pending: Pending | None = None, now: datetime | None = None
) -> str:
    """The outcome of one noted pull request (module docstring); the text it writes is kept in `pending` right before
    the write, and GitHub's `updated_at` of its answer with it, so its echo and a crossing update are known
    (`Pending.wrote`, `Pending.answered`). A text with the line first is written only when it may be a crossing update
    of the job's own write (`Pending.crossing`, by GitHub's times). Right before a write, and before a text with the
    line first is taken as present while this process knows no write of the pull request, a newer stored delivery of
    the pull request makes it `SUPERSEDED` (`newer`), and the App's own stored write among those rows is taken as the
    job's write (`Pending.is_echo`): the job never writes a text older than one the hub stored. `now` is the moment
    of the pass; the outcome does not depend on it."""
    del now  # the window is measured with GitHub's times, never with the relay's or the pass's
    target = _target(pool, noted, writer)
    if isinstance(target, str):
        return target
    line = prefix(origin, target.repo) + str(noted.number)
    keeper = PENDING if pending is None else pending
    if first(noted.body, line) and not keeper.crossing(noted):
        if keeper.wrote_before(noted):
            return PRESENT
        if not keeper.swept_to(noted):  # the App's write stored before the note is not read yet: the sweep reads it
            return HELD_SWEEP  # a kept note, judged again at most `RETRY_MAX` times (`Pending.keep`)
    later, checked = newer(pool, noted, keeper)
    if later == UNCHECKED:
        keeper.recheck(noted, checked)  # the next pass goes on from the last row read
    if later is not None:
        return later  # a newer delivery is noted by the relay or a sweep and judged on its own
    if first(noted.body, line) and not keeper.crossing(noted):
        return PRESENT
    text = put_first(noted.body, line)
    keeper.wrote(noted, text)
    answer = writer.text(target, text)
    outcome, updated = (str(answer[0]), answer[1]) if isinstance(answer, tuple) else (str(answer), None)
    if outcome == machine.DONE_WRITE:
        keeper.answered(noted, text, updated)
    elif not outcome.startswith("unclear:"):
        keeper.forget(noted, text)  # nothing was written: no echo comes
    return WRITTEN if outcome == machine.DONE_WRITE else outcome


def run_pass(
    pool: Any, now: datetime, writer: Any, *, on: bool, origin: str, pending: Pending | None = None
) -> dict[str, int]:
    """One pass (module docstring): the sweep where one is due, then the settled pull requests; the count of each
    outcome (and `swept`, the deliveries the sweep noted). Off, it drops every noted delivery and writes nothing. A
    note that waits for the sweep (`HELD_SWEEP`) spends a try only in a pass in which the sweep did not move on (it
    stalled, `Pending.moves`): while the sweep moves on it waits without spending one, and a stalled sweep still ends
    its wait after `RETRY_MAX` tries."""
    found = PENDING if pending is None else pending
    if not on:
        found.switch(False)
        return {}
    found.switch(True)  # the job knows the switch: its first pass may run before the relay's (`sweep`)
    counted: dict[str, int] = {}
    moves = found.moves
    swept = sweep(pool, now, found)
    moved = found.moves != moves
    if swept:
        counted["swept"] = swept
    if not ready(writer):  # judge nothing: every note stays until the writer is ready (`WAITING`)
        if len(found):
            counted[WAITING] = len(found)
            LOG.info("pulls.page_link waiting no_writer noted=%d", len(found))
        return counted
    for noted in found.due(now):
        try:
            outcome = judge(pool, noted, writer, origin, found, now)
        except Exception:  # one pull request's failure is logged and never stops the others
            LOG.exception("pulls.page_link repo=%s pr=%d failed", noted.repo, noted.number)
            outcome = FAILED
        if kept(outcome) and not found.keep(noted, now, spend=not (outcome == HELD_SWEEP and moved)):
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
