"""The stored state of each linked pull request and the figures of a workgroup's links (contracts/changes/
PULLS-LINK-STATES.md, KONZEPT E-101; migration `20261229143000_pr_link_state`).

The jobs `contexts.link_states` (`LinkStates`) and `contexts.link_states_fill` (`fill`) work out `hub.pr_link_state`,
`hub.pr_link_figure` and `hub.pr_link_task_total`; the lists of `agent_hub.contexts.store` select and sort these rows
and work nothing out. A row also holds what the list shows of its link (`shown`: the watch, `untold`, the auto-merge and
the obligation, and `fork` for an open pull request whose checks the hub does not start), read in the same snapshot as
the values it is filtered and counted by, so a row never contradicts the figure it is counted in.

**The state of a pull request** (`_state_of`), of all its links together (`agent_hub.contexts.same`, one root), the
first that applies:

1. `ended`/`merged`: the hub holds the pull request as merged in any of its rows, a device reported the merge, or the
   conflict watch kept it. A merge is final, so no newer or better row that still says open hides it.
2. `ended`/`closed`: the hub holds it as closed ("What the hub holds" below).
3. `ended`/`closed`: a device reported every link of it closed (`Fact.reported`), and the hub did not read it as open
   strictly after the newest of these closes (`Fact.closed_at`). So a pull request opened again is open again, and a
   read of the same moment as the close opens nothing.
4. `open`: the hub holds it as open.
5. `unknown`: neither.

**What the hub holds** (`Fact.held`, `_newest`) is the newest successful evidence of its two sources, whichever it is
from: the row of its reader (`hub.core_pull`) and its own read of the named pull request (`hub.pr_link_pull`), which it
makes while the reader does not hold the pull request current (`pulls.held.READER_HOLDS`). While the reader does, its
row alone decides, as in `pulls.linked.settle`: a late delivery to the own row, which has a time of its own, is no news
against it. An own read of a state GitHub changed since, by the reader's row (`Fact.outdated`), is no evidence at any
time. A merge any row holds is final all the same. An end is final against older and equally old evidence, so only a
later read as open opens it again. A failed read is no evidence and takes nothing from an end read before it, which
keeps the time of its own read; an open state read before it says nothing any more. Nor does an open row of a
repository the reader does not keep (no longer listed, not configured, or one GitHub does not let the hub read,
`read_error`); an end in such a row stays true. A short failure of the reader (`read_failure`, a throttle) takes nothing
from its row: an open one stays open until the own read says a later end.

**The state of a link** (`_own`) is that of its pull request, except that a link reported closed stays `ended`/`closed`
beside one that goes on, whatever the hub read since: it has ended for its own task, whose list holds each of its links,
while the pull request stays open by the other link. The counted link therefore always has the state of the pull
request.

Outside the core repositories the row the hub keeps of the pull request (`hub.covered_pull`, ADR-4518 and ADR-4675) is a
further source: the own read is made only for the links of closed tasks, so without it an open task's link of such a
repository would be `unknown` and in no list of open ones.

A state only a device reports, `clean` or `conflict`, never makes a link open: the hub does not know its pull request.

A link is tied to its pull request (`pulls.held.TIE`) by the one its setting row keeps, as its `off` is
(`merging.requests.off_at`), else by its newest involvement row with a task link (`merging.requests.NEWEST_ROW`), else
by the pull request its conflict watch kept, where the hub's own record ties that to the link's task (as
`watch.reader_ended`). Without a tie its name in the clear says which one it is (`hub.pr_link_pull`). A name of another
pull request than the one the link is tied to says nothing of it. Why a state is unknown (`_reason_of`): `not_core` (the
repository is no longer listed, or the installation does not reach it), `read_failed`, `not_read_yet`, `not_tied`.

**Which pull request a group is** (`_pulls`) is decided over all its links before anything is read of any of them: the
one its links are tied to, and only where none is tied the one their names say. What the hub holds of another pull
request, found by the name of a link beside a tied one, says nothing of the group (`_as_of`): neither its reader's row
nor its own read, nor its opening, nor an end on that link's watch row, which `pulls.linked.settle` may have stored by
that name; such an end ends that link alone (`_alone`), and the time of such a close is none of the group's. Where two
ties, or without a tie two names, contradict each other, the group has ended only once each of these pull requests has,
and it is open while one of them is: the hub does not know which one it is, and a link too many in the list is seen, a
missing one is not. No link of these is a stranger then: a close kept on its watch counts among those of its own pull
request, and ends the link for itself only as a reported one does. What a device reported of a link holds for the whole
group in every case: the device read the pull request of the link's own body.

**The counted link** (`_counted`) of a pull request keeps the rule of PR-LINK-SAME: a link that has not ended before one
that has, a watched one before another, then the newest. It alone is in a list and in a figure; an open obligation
(ADR-1153) belongs to its own link and is counted there.

**The age** counts from GitHub's opening (`hub.core_pull.created_at`), else from the oldest link that has not ended. The
class is the largest bound of `agent_hub.pulls.age.AGES` the pull request is open for longer than. `opened_known` says
which of the two times `opened_at` is: GitHub's opening, or the time of a link.

**A pass** works out, workgroup by workgroup, every link that has not ended, every ended one whose obligation opened,
moved on or was met since this process worked it out (`_OWED`), every one that owes an obligation once in `WALK_SECONDS`
and after a change whose caller names no link (`wake`, `UNNAMED`), every link stored as closed whose pull request the
hub holds as open again while none of its links goes on (`_REOPENED`) and every link it was asked for (`ASKED`, "What is
left to the pass"). At most every `WALK_SECONDS` a pass also takes the next `WALK` links of a walk over all links, which
brings what an ended link shows up to date. It reads in batches of whole pull requests, at most about `PASS_BATCH` links
a statement, each batch from one snapshot. One process passes at a time (`LOCK_KEY`); a second one does not wait, and
while a change of its own waits for its pass it asks again soon (`MISSED`), since the process that passes knows nothing
of it. A failure of one workgroup is logged and leaves the others.

**Whole pull requests.** The batches are planned before the snapshots of their facts are taken, and links can be marked
the same in between. So each snapshot reads the links of its pull requests again and works out only those that have
exactly the planned links (`_complete`): two links of one pull request in two batches are never both the counted one.
A pull request with other links than planned keeps its rows and is asked of the next pass.

**A list and its figures agree** in every snapshot: whoever changes a counted row writes the workgroup's figures in the
same transaction, under one lock per workgroup (`hold`). The job does it for `CHUNK` links at a time, so its
transactions are short. A link a device made is counted by nothing until a pass worked it out, and an input that
changes without a member's request moves row and figures together in a pass.

**The figures of a workgroup that is gone** are deleted by the next pass (`_GONE`), which writes none for it. No foreign
key does it: `rebuild-projections` deletes and writes the rows of `hub.wg` again in one transaction, so a cascade would
take the figures of workgroups that stay, and a pass that stores a figure would wait for the rebuild's lock of `hub.wg`
while the rebuild waits for the pass. A pass never sees the moment between the two.

**A change of a request** is stored before the request is answered, so the read after it is right without a pass:

- in its own transaction, right before its audit row: a link made or removed, its assigned person, links marked same
  (`renew`), the workgroup's auto-merge switch and merge account (`renew_auto`, the newest `SWITCHED` links);
- in a transaction of its own after the commit (`store_later`, `store_report`): a named pull request, a link's
  auto-merge setting and the outcomes a device reports, whose own transactions write under the global audit lock. When
  another writer keeps the lock for longer than `HOLD_WAIT_MS` or the storing fails, the request's change stands and
  the pass it wakes stores it.

The share of a request is one batch (`BATCH` links, or one pull request with more). Of a report it is every end of a
whole pull request and one batch of the others: the pull requests whose links say different ones while a kept watch
state would end them, the links reported as closed beside one that goes on, which stands for the pull request from then
on, and those reported as open again. What a request names beyond it follows in the pass it
wakes. Of an end of a whole pull request a report stores the state and what is counted by it; what else the row holds
and shows follows in that pass as well.

**What a reader learns** (`tell`; contracts/changes/PULLS-LINKS-FRAME.md, KONZEPT E-105): after the commit that stored
another state, membership of a list or figure of a workgroup, the readers of that workgroup get the content-free live
frame `pr_links` and read their lists and figures again, so a client needs no timer of its own. The job sends it for
every transaction that changed one of these (`_keep`), a request and a report after their own commit. What a row shows
of its watch and of `untold` counts too (`_meant`), although the frame `pr_watch` brought it before: a list read
between that frame and the pass answered the row of before, and only the frame after the commit corrects it. A row that
only shows a newer time of the same facts sends none, so no check of a watch sends one. These events wake the pass
(`wake`) after their commit: a member's change of a link, a device's report, a task closed or opened again, another
person of it and an obligation that opened or moved on (`agent_hub.contexts.signals`, `tasks.obligations.sweep_job`), a
person who asks a task to work on a pull request, the workgroups a company account of GitHub is enabled for, an
outcome the hub books, a merge order, the webhook hand-off and the readers when a pull request opened or ended, a
decision of the auto-merge, a delivery whose title ties a pull request to a task, and the jobs that write a watch row.
Every other input of a stored row follows at the next pass of the interval, such as what is due by time alone (an age
class, the bound of `untold`), a repository that is listed or not any more or whose reader fails or works again, what a
failed pass left, and the main session and the device presence behind the reason of `untold`, which change too often to
wake a pass. A change of a link stored as ended follows in the walk, unless the pass is asked for the link.

**What is left to the pass** is asked of it by its keys (`ASKED`): a pass looks by itself at the links whose stored
state goes on, not at one just stored as ended, nor at one reported as open again, whose stored state is still the end.
The keys are kept in the process
until a pass of it took them; those of a failed pass of a workgroup are asked again. What a process that ends takes
with it, the walk of the next one works out.

**What a setting changes beside its link** (`SETTINGS`, KONZEPT E-105): an auto-merge `off` holds the whole pull
request, so every link of it shows the setting (`automerge.store.PULL_OFF`), also one of another group or workgroup and
one that has ended. A request stores the links whose own setting it wrote and asks the pass it wakes for the others:
that pass finds them by their ties, names and watch rows (`_PEERS`), in every workgroup, works them out like the asked
ones and tells the readers of each workgroup. The same change of what an `off` holds comes without a setting: a link
gets a name or a tie, is marked same, merges or opens again (`HOLDING`), is named as another pull request or removed
(`LEFT_PULLS`, the pull requests it was). The pass looks at the links that go on by itself, so only the ended ones of
such a pull request need to be found. An `off` whose watch row alone names another pull request now is worked out for
the new one at once, for the ended links of the old one with the walk.

**What the pages are told** (`TELL`, ADR-695, addendum of 2026-12-31): the lists show the auto-merge reason of these
rows, so a page told at the commit of a new reason would read the old row again. Whoever stored one with a decision
(`agent_hub.automerge.hubdecide`, a device's report `POST /v1/device/pr-watch`) wakes the pass with each
organization and the workgroup of the link (`wake_to_tell`), and the pass that begins after it sends the frame `pulls`
of the organization once, after the rows of the workgroup are stored. A pass that fails or gets no lock leaves all of
them to the next, and a workgroup that fails, or of which a link is left to the next pass, leaves its own: they wait
for the next pass without waking one, so a lasting error sends no frame, and the first pass that stores the rows sends
one. After a run without the lock that pass comes soon (`MISSED`).
That list is memory of the process, so the stored row is the lasting mark beside it: a pass that writes a row with
another auto-merge state or reason than the row had (`_reason_shown`) tells the pages of its organization in the same
frame, whoever changed it. So a restart loses no reason, and of two processes the one that stores the rows tells its
own pages. A pass that changes no reason and was asked by nobody sends none.

**What the event path lost** (`UNANNOUNCED`, KONZEPT E-105): for a decision that comparison is only a safety net, so
what it finds without a wake is logged as a defect, `metric pr_link_states_reason_lost` with the workgroup and the
number of its links, and no statement more. A finding is what one pass of this process stored of one workgroup from
decisions written since the rows were (`_decided_since`), when nobody announced the workgroup before that pass or while
it ran. Each finding has its own `ANNOUNCED_WITHIN` from the end of its pass: a wake in that time lifts it, since a pass
of the decisions commits link by link and wakes at its end. A finding whose time is over is logged once, by the next
run of the job that reaches the database, whatever wakes or fails before that, also when that run does not get the lock
or fails itself. A process that ended between a decision and its wake left the row, so its successor finds and logs it.
Beyond `UNANNOUNCED_MAX` waiting findings the oldest are logged before their time is over, also one whose wake would
still have come.

A wake (`wake_to_tell`, `Asked.add`) names a workgroup and no decision. It announces all of it: the findings whose time
is not over, those of the pass that runs, and those of the first pass after it that stores the workgroup; a pass that
fails, or leaves a link of it, keeps it announced. What a pass itself leaves to the next one announces nothing.
A bare `wake` announces nothing either. Not logged is therefore:

- a loss in a workgroup that another change announced in that time: the pages are told, only the line is missing;
- a finding whose time was not over, or that was not logged yet, when its process ended: told as well;
- more than one decision of a link before one pass: the pass sees the last one, and nothing when the reason is the
  stored one again;
- a reason that changes without a decision, by a new head, an end, the task, the switch or the account.

A wake of another live process is not known here. While two run, a decision of the one whose row the other stores is
logged as well.

**What a rename left** (`pulls.linked.LEFT`): an end the old name put on another link's watch row that another
transaction held at that moment. A pass takes it back first (`_retake`), without waiting for a row either, works those
links out like the asked ones and keeps the ends whose rows are still held for the next pass. A row its holder wrote is
the holder's word and stays. A process that ends loses what is left; such an end then stands as one stored by a name
nobody corrected.

**Locks.** `hold` is taken after locks of links and right before the audit lock, or as the first lock of a transaction,
and never by a transaction that holds the audit lock: every writer of the hub queues for that one, and the holder of
`hold` may wait for it itself.

**The last writer is right.** Whoever stores reads the facts in statements after `hold` was granted, so it sees every
change whose storing held the lock before it, and a change committed later is stored later. A pass reads its facts
without the lock; it never writes them over a newer row: it keeps the version of each row it read (`Fact.version`) and
leaves a pull request with a row written since to the next pass (`_keep`). `renew` writes its rows also where no value
changed, so their version always moves.

**The total of a task's list** (`_TOTALS`) is counted for the tasks of the rows a transaction changed: the links of the
task and the links of closed tasks it is the watching task of. The list selects the latter by the same stored
`watcher_id` (`store._linked`), so a changed watching task moves a link between two lists together with their totals. A
link a device made since counts after the next pass, which its registration wakes.

**A pull request from a fork** is known once the hub's reader built its facts, which wakes a pass
(`automerge.hubfacts._build_one`). The pass that stores `fork` first sends the `pr_watch` frame of the link with it
(`LinkStates._frames`), so an open page shows the hint at once. Where a request stores it first, it leaves the link to
the pass it wakes (`MARKED`), which sends the frame. contracts/changes/PR-LINK-FORK.md.

**The first fill** (`fill`): a link without a row (one of before the migration) or with a row nobody worked out
(`person_id` null) is unfilled; the rows are the lasting mark. Before the hub serves its first request, the job
`contexts.link_states_fill` waits for the lock of the passes, makes and works out the rows of all unfilled links of that
moment in short transactions and tries what failed again; when some stay unfilled it fails, and the hub does not start.

**Settling** (`settle`): a closed task's link that no open task watches, whose pull request the hub holds as ended
while its watch row does not say so, takes that end on its watch row, as `watch.reader_ended` and `pulls.linked.settle`
do for the links they can tie. A kept conflict goes with it. No outcome is booked (ADR-1153: a merge's obligations
stay), and an open task's link stays its device's: `tasks.hub_booking` and the device's report book it. An end on a
watch row stays when its cause is gone, so it is never taken from contradicting records (`_ends`): where the links of a
group say more than one pull request, only a link of the one the group is takes an end, and only one the hub holds of
that pull request itself; where it is not known which one it is, none does. Nor is a close stored that only an own read
says which failed since: the lists show it, but the pull request may have been opened again (as `pulls.linked.settle`).
The end is worked out anew under the locks of the links, of their names and of their watch rows, taken in the order of
`pulls.linked.settle` without waiting: a link renamed, marked or reported since is left as it is."""

from __future__ import annotations

import functools
import json
import logging
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
from psycopg_pool import PoolTimeout

from agent_hub.automerge import store as automerge
from agent_hub.contexts import same, store, watch
from agent_hub.contexts.store import NOBODY, PEOPLE, UNREAD
from agent_hub.db import advisory
from agent_hub.db.pool import transaction
from agent_hub.jobs import next_pass
from agent_hub.jobs import wake as wake_job
from agent_hub.merging import requests as merge_requests
from agent_hub.pulls import age
from agent_hub.pulls import frames as pull_frames
from agent_hub.pulls.held import MEMBERS, READER_HOLDS, TIE
from agent_hub.sessions.effects import Effects
from agent_hub.tasks import obligations

LOG = logging.getLogger("agent_hub.contexts")
Connection = psycopg.Connection[Any]
Key = tuple[int, str]
"""A link of the workgroup of the pass: `(epoch, tag)`."""
JOB = "contexts.link_states"
SECONDS = 10.0
"""The interval of the job, for every input whose change does not wake it (`wake`; module docstring, "What a reader
learns")."""
FRAME = "pr_links"
"""The live frame of a workgroup whose stored lists or figures changed (`tell`): `{org_id, wg_id}`, content-free."""
FILL_JOB = "contexts.link_states_fill"
FILL_SECONDS = 3600.0
"""The interval of the fill after its run at the start: it finds nothing unless a row was lost."""
FILL_ROUNDS, FILL_PAUSE = 5, 1.0
"""How often the fill tries the links that stayed unfilled, and the seconds between two rounds."""
LOCK_WAIT, LOCK_POLL = 120.0, 0.25
"""How long the fill waits for a pass or a fill of another process, and how often it asks, in seconds."""
PAGE = 1000
"""The links of one statement that looks for unfilled ones."""
CHUNK = 100
"""The links whose rows one transaction writes, rounded up to whole batches."""
BATCH = 10
"""The links of one statement: whole pull requests, so a batch ends with the last link of one. Few, because the rows of
a link, about 20 of its involvement among them, lie anywhere in their tables and may have to come from the disk
(docs/platform/hub-call-inventory/V36.PR4393.md). It is also the share of a request (module docstring, "A change of a
request")."""
PASS_BATCH = 40
"""`BATCH` for the job and the first fill, which nobody waits for: a pass costs the hub about as much as it sends
statements, and it sends the same ones for each batch."""
SWITCHED = 500
"""The links whose auto-merge a change of the workgroup's switch stores in its own transaction (`renew_auto`)."""
HOLD_WAIT_MS = 30
"""The longest a request waits for `hold` after its commit, a report for all its workgroups together (`store_report`):
with the slowest report measured at the volume of the tests, 52 ms, it stays within its maximum (ADR-1191)."""
LOST_METRIC = "pr_link_states_reason_lost"
ANNOUNCED_WITHIN = timedelta(seconds=60)
"""How long after a pass stored the reason of a decision its wake may still come (module docstring, "What the event path
lost"): a pass of the hub's decisions commits link by link and wakes this job once at its end."""
UNANNOUNCED_MAX = 1000
"""The memory bound of the findings that wait for their wake (`Unannounced`, `tests/platform/fixed_limits.json`), one
per workgroup and pass: beyond it the oldest are logged at once instead of forgotten."""
WALK = 1000
"""The links of the walk a pass looks at again, and the most opened again it takes."""
WALK_SECONDS = 60.0
"""The least time between two passes that go on with the walk: a wake begins a pass for what changed, and each event
would otherwise bring `WALK` links nothing happened to."""
Held = tuple[str, datetime | None]
"""A state of a pull request the hub read, and since when it knows it."""
LOCK_KEY = 1516_0101
MISSED = (0.1, 0.2, 0.4, 0.8)
"""The seconds to the next run after one that got no lock while a change of this process waits for a pass
(`LinkStates._again`), the last one for every further run: within the second of KONZEPT E-105 once the lock is free, and
each such run is one statement."""
OPEN, ENDED, UNKNOWN = "open", "ended", "unknown"
CLOSED = "closed"
"""The reason of an end that is not final."""
OBLIGATION = "obligation"
_REASONS = ("read_failed", "not_read_yet", "not_core", "not_tied")
"""Why a state is unknown, the most telling one first."""
_GOES_ON_FIRST: list[tuple[str, str | None]] = [
    (OPEN, None),
    *[(UNKNOWN, reason) for reason in _REASONS],
    (ENDED, CLOSED),
    (ENDED, "merged"),
]
"""Every state with its reason, in the order that decides between pull requests a group can be (`_state_of`)."""
HELD_REASONS = (None, "not_tied", "not_core", "not_read_yet", "workgroup_off", "no_merge_account")
"""Why an auto-merge waits for something the hub cannot act on (`_auto`)."""


@dataclass(frozen=True)
class Fact:
    """What the hub holds of one link (`_facts_sql`, in its columns' order)."""

    epoch: int
    tag: str
    root: Key
    created_at: datetime
    outcome: str | None
    outcome_seen_at: datetime | None
    sealed: bool
    worked: bool
    person: UUID
    watch: str | None
    watch_at: datetime | None
    tied: bool
    named: bool
    listed: bool
    readable: bool
    core: str | None
    core_at: datetime | None
    opened_at: datetime | None
    read: str | None
    read_at: datetime | None
    read_error: str | None
    acts: bool
    """Whether the hub merges here: the involvement rows name a held pull request of a listed coordinated repository
    (the tie `agent_hub.automerge.reads` decides by)."""
    obligated: bool
    repo_id: UUID | None
    number: int | None
    task_id: UUID | None = None
    watcher_id: UUID | None = None
    """The open task the link of a closed task is watched for (`watch.watching_sql`)."""
    version: str | None = None
    """The version of the link's stored row in the snapshot of the facts; None without a row."""
    pull: str | None = None
    """The pull request the link is tied to, else the one its name in the clear says; None for neither. All of `core`,
    `opened_at` and `read` are of this one."""
    current: bool = False
    """Whether the hub's reader holds the pull request current (`pulls.held.READER_HOLDS`)."""
    outdated: bool = False
    """Whether GitHub changed the pull request after the state of the own read: the reader's row has a newer one."""
    fork: bool = False
    """Whether the branch of the pull request lies in a fork of a repository the platform coordinates, by the facts of
    the hub's reader: the hub starts none of its checks there."""
    covered: str | None = None
    """The state of the row the hub keeps of a pull request outside the core repositories (`hub.covered_pull`)."""
    covered_at: datetime | None = None
    """The hub's time of that state, null for one it never read."""
    foreign: bool = False
    """Whether the link's own name says another pull request than its group is (`_as_of`)."""

    @property
    def key(self) -> Key:
        return self.epoch, self.tag

    @property
    def merged(self) -> bool:
        """Whether anything the hub holds or a device reported says merged: each for itself, because `reported` shows
        the outcome alone and an outcome `closed` leaves a kept `merged` of the watch as it is. The watch of a link
        whose name says another pull request may have its end from that name (`pulls.linked.settle`)."""
        kept = self.watch == "merged" and not self.foreign
        return "merged" in (self.core, self.read, self.covered, self.outcome) or kept

    @property
    def reported(self) -> str | None:
        """The end a device reported: the outcome, else a kept `merged` or `closed` of the conflict watch."""
        return self.outcome or (self.watch if self.watch in ("merged", "closed") else None)

    @property
    def closed_at(self) -> datetime | None:
        """The hub's time of the newest evidence that the link is closed: its outcome and the kept state of its watch
        each for itself, because the watch goes on checking some closed links (`watch._SETTLED`). None without any: each
        of the two always has its time (the check `pr_link_outcome`, `pr_link_watch.checked_at`). The watch of a link
        whose name says another pull request may have its close from that name, so it is none of this one."""
        told = ((self.outcome, self.outcome_seen_at), (None if self.foreign else self.watch, self.watch_at))
        return max((at for state, at in told if state == CLOSED and at is not None), default=None)

    @property
    def held(self) -> list[Held]:
        """What each source of the hub says of the pull request itself and since when it knows it (module docstring,
        "What the hub holds")."""
        found: list[Held] = []
        if self.core is not None and (self.core != OPEN or (self.listed and self.readable)):
            found.append((self.core, self.core_at))
        # a failed read takes nothing from an end read before, while an open pull request may have ended since
        if self.read is not None and not self.outdated and (self.read != OPEN or self.read_error is None):
            found.append((self.read, self.read_at))
        if self.covered is not None:
            found.append((self.covered, self.covered_at))
        return found


@dataclass(frozen=True)
class Row:
    """A row of `hub.pr_link_state` without its workgroup, in the order of `COLUMNS`."""

    epoch: int
    tag: str
    state: str
    reason: str | None
    counted: bool
    person_id: UUID
    opened_at: datetime
    age_hours: int
    kept: str | None = None
    untold: bool = False
    auto: str | None = None
    rank: int = 5
    obligated: bool = False
    stale: bool = False
    repo_id: UUID | None = None
    number: int | None = None
    shown: str | None = None
    opened_known: bool = False
    task_id: UUID | None = None
    watcher_id: UUID | None = None

    @property
    def key(self) -> Key:
        return self.epoch, self.tag


COLUMNS = {
    "epoch": "int",
    "tag": "text",
    "state": "text",
    "reason": "text",
    "counted": "boolean",
    "person_id": "uuid",
    "opened_at": "timestamptz",
    "age_hours": "smallint",
    "kept": "text",
    "untold": "boolean",
    "auto": "text",
    "rank": "smallint",
    "obligated": "boolean",
    "stale": "boolean",
    "repo_id": "uuid",
    "number": "int",
    "shown": "jsonb",
    "opened_known": "boolean",
    "task_id": "uuid",
    "watcher_id": "uuid",
}
_VALUES = tuple(name for name in COLUMNS if name not in ("epoch", "tag"))
_SEEN = tuple(name for name in _VALUES if name != "shown")
_WATCH = ("state", "conflict_since", "current")
_UNTOLD = ("basis", "reason")
_READ = ("source", "code", "status")
"""What a row says with its watch, with `untold` and with the failed read `untold` names (`_meant`). The other fields
are times, points and GitHub's words, which can name the single request, or nothing a list shows."""
Stored = tuple[set[Key], bool]
"""What a request stored: the links worked out in full, and whether a list or a figure is another one now."""
Group = list[tuple[Row, str | None]]
"""The rows worked out for all links of one pull request, each with the version of the stored row it replaces."""


_TIE_OF_NR = TIE.format().replace("{newest}", "SELECT nr.repo_id, nr.number WHERE nr.repo_id IS NOT NULL")
"""The tie of the link `g` (`pulls.held.TIE`) beside its newest involvement row `nr`, which is read once."""


@functools.cache
def _facts_sql() -> str:
    """The facts of the links of the given keys, each by lookups of keys; `x` is the pull request a link is tied to, `d`
    the name of a link without a tie, or of the pull request it is tied to. Built at the first call: the parts of the
    watch reach this area through their own imports."""
    return (
        "SELECT l.epoch, l.tag, coalesce(l.same_epoch, l.epoch), coalesce(l.same_tag, l.tag), l.created_at, l.outcome,"
        f" coalesce(l.outcome_seen_at, l.outcome_at), l.sealed IS NOT NULL, {same.worked('l')},"
        f" {store.responsible_sql('l')}, k.state, k.checked_at, x.repo_id IS NOT NULL, d.repo IS NOT NULL,"
        " r.id IS NOT NULL AND r.unlisted_at IS NULL,"
        " r.id IS NOT NULL AND r.read_error IS NULL AND r.reader <> 'not_configured',"
        " c.state, greatest(c.read_at, r.reconciled_at), c.created_at, d.state, d.read_at, d.read_error,"
        " nr.repo_id IS NOT NULL AND r.unlisted_at IS NULL AND r.coordinated IS TRUE AND c.id IS NOT NULL,"
        " EXISTS (SELECT 1 FROM hub.merge_obligation_open o WHERE o.wg_id = l.wg_id AND o.epoch = l.epoch"
        " AND o.tag = l.tag), r.id, coalesce(x.number, p.number), l.task_id,"
        f" {watch.watching_sql('l')}, (SELECT v.xmin::text FROM hub.pr_link_state v WHERE v.wg_id = l.wg_id"
        " AND v.epoch = l.epoch AND v.tag = l.tag),"
        # the pull request by its name, so a tie and a name that say the same one are the same text; an unlisted row of
        # a repository and the listed one after it have the same name
        " CASE WHEN x.repo_id IS NOT NULL THEN coalesce(r.org_id || '/' || r.full_name, x.repo_id::text)"
        " || '#' || x.number ELSE p.org_id || '/' || p.repo || '#' || p.number END,"
        # `pulls.held.READER_HOLDS` of the joined rows, for a tied link without a name as well
        " c.id IS NOT NULL AND r.unlisted_at IS NULL AND r.read_error IS NULL AND r.read_failure IS NULL"
        " AND r.reader = 'ok', coalesce(d.github_at < c.updated_at, false),"
        " r.coordinated IS TRUE AND EXISTS (SELECT 1 FROM hub.core_pull_facts h WHERE h.repo_id = r.id"
        " AND h.number = coalesce(x.number, p.number) AND h.facts ->> 'fork' = 'true'), o.state, o.at"
        f" FROM {_LINKS} l"
        " LEFT JOIN LATERAL (SELECT w.state, w.checked_at FROM hub.pr_link_watch w"
        " WHERE w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag LIMIT 1) k ON true"
        " LEFT JOIN LATERAL (SELECT q.org_id, q.repo, q.number, q.state, q.read_at, q.read_error, q.github_at"
        " FROM hub.pr_link_pull q WHERE q.wg_id = l.wg_id AND q.epoch = l.epoch AND q.tag = l.tag LIMIT 1) p ON true"
        f" LEFT JOIN LATERAL ({merge_requests.NEWEST_ROW}) nr ON true"
        " LEFT JOIN LATERAL (SELECT tie.repo_id, tie.number FROM (SELECT l.wg_id, l.epoch, l.tag, l.task_id) g"
        f" CROSS JOIN LATERAL ({_TIE_OF_NR}) tie(repo_id, number)) x ON true"
        " LEFT JOIN LATERAL (SELECT y.* FROM hub.core_repo y WHERE CASE WHEN x.repo_id IS NOT NULL "
        "THEN y.id = x.repo_id ELSE y.org_id = p.org_id AND y.full_name = p.repo END"
        " ORDER BY y.unlisted_at IS NULL DESC LIMIT 1) r ON true"
        " LEFT JOIN LATERAL (SELECT p.repo, p.state, p.read_at, p.read_error, p.github_at WHERE x.repo_id IS NULL"
        " OR (p.org_id = r.org_id AND p.repo = r.full_name AND p.number = x.number)) d ON true"
        " LEFT JOIN LATERAL (SELECT z.id, z.state, z.read_at, z.created_at, z.updated_at FROM hub.core_pull z"
        " WHERE z.repo_id = r.id AND z.number = coalesce(x.number, p.number) LIMIT 1) c ON true"
        # outside the core repositories: an end counts from its write, an open state only from a read of GitHub; without
        # a webhook nobody reads a pull request the platform did not create, so its row says nothing
        " LEFT JOIN LATERAL (SELECT z.state, CASE WHEN z.state = 'open' THEN z.read_at"
        " ELSE greatest(z.read_at, z.changed_at) END AS at FROM hub.covered_repo y JOIN hub.covered_pull z"
        " ON z.repo_id = y.id AND z.number = p.number WHERE d.repo IS NOT NULL"
        " AND (r.id IS NULL OR r.unlisted_at IS NOT NULL) AND y.org_id = p.org_id AND y.full_name = p.repo"
        " AND (y.state <> 'retired' OR z.state <> 'open') AND (z.platform OR NOT y.only_created) LIMIT 1) o ON true"
    ).format(link="l", alias="n", wg="l.wg_id", epoch="l.epoch", tag="l.tag")


def _fact(row: tuple[Any, ...]) -> Fact:
    return Fact(row[0], row[1], (row[2], row[3]), *row[4:])


# --- the rules -------------------------------------------------------------------------------------------------------


def _newest(found: Iterable[Held]) -> Held | None:
    """The newest of what the hub read, of the same moment the end."""
    return max(found, key=lambda item: (item[1] is not None, item[1], item[0] != OPEN), default=None)


def _held(links: Sequence[Fact]) -> Held | None:
    """What the hub holds of the pull request of `links`: the reader's row alone while it is current."""
    current = [(link.core, link.core_at) for link in links if link.current and link.core is not None]
    return _newest(current or [held for link in links for held in link.held])


def _pulls(links: Sequence[Fact]) -> list[str | None]:
    """The pull request the links of one group are, by what the hub knows for certain of any of them (module docstring,
    "Which pull request a group is"): the ones its links are tied to, and only without a tie the ones their names say.
    More than one where the hub's own records contradict each other, `[None]` where it knows none."""
    said = {link.pull for link in links if link.tied and link.pull is not None}
    said = said or {link.pull for link in links if link.pull is not None}
    return [*sorted(said)] if said else [None]


def _as_of(link: Fact, pull: str | None) -> Fact:
    """What `link` says of the pull request `pull`: nothing of what the hub holds of another one."""
    if link.pull in (None, pull):
        return link
    return replace(
        link,
        foreign=True,
        tied=False,
        named=False,
        listed=False,
        readable=False,
        core=None,
        core_at=None,
        opened_at=None,
        read=None,
        read_at=None,
        read_error=None,
        covered=None,
        covered_at=None,
    )


def _state_of(links: Sequence[Fact]) -> tuple[str, str | None]:
    """The state of the pull request of `links` and its reason (module docstring). Where the hub's records say several
    ones, it has ended only once each of them has."""
    return min((_state_as([_as_of(link, pull) for link in links]) for pull in _pulls(links)), key=_GOES_ON_FIRST.index)


def _state_as(links: Sequence[Fact]) -> tuple[str, str | None]:
    """The state by facts that are all of one pull request (`_as_of`)."""
    if any(link.merged for link in links):  # before the choice by source or time: a merge is final
        return ENDED, "merged"
    held = _held(links)
    if held is not None and held[0] != OPEN:
        return ENDED, CLOSED
    ended = all(link.reported is not None for link in links)
    closes = [link.closed_at for link in links if not link.foreign or link.outcome == CLOSED]
    # closed for each of its links: open again only by a read of the hub after every close
    if ended and (held is None or not all(_after(held[1], at) for at in closes)):
        return ENDED, CLOSED
    return (UNKNOWN, _reason_of(links)) if held is None else (OPEN, None)


def _alone(link: Fact, pulls: Sequence[str | None]) -> bool:
    """Whether the kept state of its watch ends `link` for itself beside links that are one of `pulls` (`_pulls`): an
    end its own name of another pull request than all of these may have stored there."""
    return link.watch == "merged" or (link.watch == CLOSED and link.pull not in (None, *pulls))


def _own(
    link: Fact, links: Sequence[Fact], pulls: Sequence[str | None], state: str, reason: str | None
) -> tuple[str, str | None]:
    """The state of `link` and its reason beside those of the pull request of `links`, which is one of `pulls` (module
    docstring): a link reported closed has ended for itself while another one goes on, and one whose watch kept the end
    of another pull request, by its own name, always has (`_alone`)."""
    if link.watch == "merged":
        return ENDED, "merged"
    beside = link.reported is not None and any(other.reported is None for other in links)
    if state != ENDED and (beside or _alone(link, pulls)):
        return ENDED, CLOSED
    return state, reason


def _ends(links: Sequence[Fact]) -> dict[Key, str]:
    """The links of one group whose end may be stored on their watch rows, each with the end: those no device reported
    as ended. Where the links say more than one pull request, only a link of the one the group is, and only an end the
    hub holds of exactly that one; none that only an own read says which failed since (module docstring, "Settling")."""
    state, reason = _state_of(links)
    if state != ENDED or reason is None:
        return {}
    links = [replace(link, read=None) if link.read == CLOSED and link.read_error else link for link in links]
    if _state_of(links) != (state, reason):
        return {}
    ending = [link for link in links if link.reported is None]
    if len({link.pull for link in links if link.pull is not None}) > 1:
        pull, *others = _pulls(links)
        mine = [link for link in links if link.pull == pull]
        held = _state_as([replace(link, outcome=None, watch=None) for link in mine])
        ending = [link for link in ending if link in mine and not others and held == (state, reason)]
    return {link.key: reason for link in ending}


def _after(at: datetime | None, other: datetime | None) -> bool:
    return at is not None and other is not None and at > other


def _reason_of(links: Sequence[Fact]) -> str:
    """Why the hub knows no state of the pull request of `links`: what its best tied link says."""
    found = {_missing(link) for link in links}
    return next(reason for reason in _REASONS if reason in found)


def _missing(link: Fact) -> str:
    if link.listed and link.read_error is None:
        return "not_read_yet" if link.readable else "read_failed"
    if link.named and (link.listed or not link.tied):
        if link.read_error is None:
            return "not_read_yet"
        return "not_core" if link.read_error == "not_installed" else "read_failed"
    return "not_core" if link.tied else "not_tied"


def _counted(links: Sequence[Fact], pulls: Sequence[str | None]) -> Fact:
    """The link that stands for its pull request, one of `pulls` (PR-LINK-SAME; module docstring), never one that has
    ended for itself by its watch while another one goes on (`_own`)."""

    def place(link: Fact) -> tuple[Any, ...]:
        goes_on = (link.reported is None, not _alone(link, pulls))
        return (*goes_on, link.worked, link.created_at, link.epoch, link.tag.encode())

    return max(links, key=place)


def _opened(links: Sequence[Fact]) -> tuple[datetime, bool]:
    """The start of the age, and whether it is GitHub's opening (module docstring)."""
    pulls = _pulls(links)
    known = [link.opened_at for link in links if link.opened_at is not None and link.pull in (None, *pulls)]
    going = [link.created_at for link in links if link.reported is None]
    return min(known or going or [link.created_at for link in links]), bool(known)


def age_class(opened: datetime, now: datetime) -> int:
    """The hours of the largest bound a pull request opened at `opened` is open for longer than, 0 for none."""
    return max((hours for hours in age.AGES.values() if opened < now - timedelta(hours=hours)), default=0)


def _rank(kept: str | None, untold: bool, auto: str | None, sealed: bool) -> int:
    """The place in the order `need`: a conflict, a link past the bound, a stopped auto-merge, a state not known yet or
    a link no client can open, then the clean ones."""
    ranks = (
        (0, kept == "conflict"),
        (1, untold),
        (2, auto == automerge.STOPPED),
        (3, kept in ("checking", "unknown") or not sealed),
    )
    return next((rank for rank, holds in ranks if holds), 4)


def _auto(acts: bool, view: Mapping[str, Any] | None) -> str | None:
    """The filter `auto` of an open link by the auto-merge its row shows (`automerge.view`, nothing for a link with an
    outcome): `waiting` only for what the hub can act on (`Fact.acts`)."""
    state = None if view is None else view["state"]
    if state == automerge.WAITING:
        return automerge.WAITING if view is not None and acts and view["reason"] not in HELD_REASONS else None
    return state if state in (automerge.MERGING, automerge.STOPPED) else None


def _from_fork(link: Fact, pulls: Sequence[str | None], forks: set[str | None]) -> bool:
    """Whether the pull request the row of `link` shows, one of `pulls` (`_pulls`), is one of `forks`, those a link of
    the group says to be from a fork. What is known of one pull request never marks another one: a link without a name
    of its own stands for the pull request of the group only while that is a single one."""
    if link.pull is None and len(pulls) > 1:
        return link.fork
    pull = link.pull if link.pull in pulls else pulls[0]
    return pull in forks or (len(pulls) == 1 and None in forks)


def rows_of(links: Sequence[Fact], shown: Mapping[Key, dict[str, Any]], now: datetime) -> list[Row]:
    """The rows of all links of one pull request; `shown`: what the list shows of each (`shown_of`)."""
    state, reason = _state_of(links)
    pulls = _pulls(links)
    counted = _counted(links, pulls)
    opened, known = _opened(links)
    found = []
    hours = age_class(opened, now)
    read_from = {link.pull: (link.repo_id, link.number) for link in links}
    forks = {link.pull for link in links if link.fork}
    for link in links:
        # a link whose name says another pull request than the group is: its state is of the group's (`_REOPENED`)
        repo_id, number = read_from[link.pull if link.pull in (None, *pulls) else pulls[0]]
        seen = shown.get(link.key, {})
        own, why = _own(link, links, pulls, state, reason)
        if own == OPEN and _from_fork(link, pulls, forks):  # only then a key of the row: every other row stays
            seen = {**seen, "fork": True}
        row = Row(
            link.epoch,
            link.tag,
            own,
            why,
            link is counted,
            link.person,
            opened,
            hours,
            obligated=link.obligated,
            stale=own == OPEN and hours > 0,
            repo_id=repo_id,
            number=number,
            shown=json.dumps(seen),
            opened_known=known,
            task_id=link.task_id,
            watcher_id=link.watcher_id,
        )
        if own == OPEN and row.counted:
            kept = (seen.get("watch") or {}).get("state")
            kept = kept if kept in ("conflict", "checking", "clean") else "unknown"
            untold = seen.get("untold") is not None
            auto = _auto(link.acts, seen.get("auto_merge"))
            row = replace(row, kept=kept, untold=untold, auto=auto, rank=_rank(kept, untold, auto, link.sealed))
        found.append(row)
    return found


# --- the pass --------------------------------------------------------------------------------------------------------

_WGS = (
    "SELECT DISTINCT wg_id FROM hub.pr_link_state WHERE state <> 'ended' OR obligated"
    " UNION SELECT DISTINCT wg_id FROM hub.merge_obligation_open"
    " UNION SELECT wg_id FROM hub.pr_link_figure WHERE person_id = %s AND links > 0"
)
"""The workgroups with a link to look at, or with a figure that may have to fall to 0."""
_GONE = "DELETE FROM hub.pr_link_figure f WHERE NOT EXISTS (SELECT 1 FROM hub.wg w WHERE w.id = f.wg_id)"
"""The figures of workgroups that are gone (module docstring)."""
_LIVE = (
    "SELECT epoch, tag, state <> 'ended' FROM hub.pr_link_state"
    " WHERE wg_id = %(wg)s AND (state <> 'ended' OR obligated)"
)
"""The links that go on, and the ended ones stored with an open obligation."""
_OWED = (
    "SELECT q.epoch, q.tag, string_agg(q.obligation_id || ':' || coalesce((SELECT max(p.seq)"
    " FROM hub.merge_obligation_step p WHERE p.obligation_id = q.obligation_id), 0), ',' ORDER BY q.obligation_id)"
    " FROM hub.merge_obligation_open q WHERE q.wg_id = %(wg)s GROUP BY q.epoch, q.tag"
)
"""The links with an open obligation, each with its obligations and the last step of each. Steps are only added, so the
same text says that nothing of them changed."""
_WG = "(SELECT %(wg)s::uuid)"
"""The workgroup where its links are looked up by key. As a subquery the planner cannot compare the ID with its
statistics: it took a workgroup newer than them for empty, read every link of it to find those of a batch and passed
100 ms on a cold cache (docs/platform/hub-call-inventory/V36.PR4393.md)."""
_GROUPS = (
    "SELECT DISTINCT coalesce(m.same_epoch, m.epoch), coalesce(m.same_tag, m.tag), m.epoch, m.tag"
    " FROM unnest(%(epochs)s::int[], %(tags)s::text[]) k(epoch, tag)"
    f" JOIN hub.pr_link s ON s.wg_id = {_WG} AND s.epoch = k.epoch AND s.tag = k.tag"
    " CROSS JOIN LATERAL (SELECT m.epoch, m.tag, m.same_epoch, m.same_tag FROM hub.pr_link m"
    " WHERE " + same.members("m", "s") + " OFFSET 0) m ORDER BY 1, 2"
)
"""Every link of the pull requests of the given links, by the root of each."""
_NEXT = (
    "SELECT wg_id, epoch, tag FROM hub.pr_link_state WHERE %(after)s::uuid IS NULL"
    " OR (wg_id, epoch, tag) > (%(after)s::uuid, %(epoch)s::int, %(tag)s::text)"
    " ORDER BY wg_id, epoch, tag LIMIT %(most)s"
)
_GOES_ON = (
    "SELECT 1 FROM hub.pr_link l CROSS JOIN LATERAL (SELECT m.epoch, m.tag FROM hub.pr_link m"
    " WHERE " + same.members("m", "l") + " OFFSET 0) m"
    " WHERE l.wg_id = {link}.wg_id AND l.epoch = {link}.epoch AND l.tag = {link}.tag"
    " AND (SELECT o.state FROM hub.pr_link_state o"
    " WHERE o.wg_id = l.wg_id AND o.epoch = m.epoch AND o.tag = m.tag) <> 'ended' OFFSET 0"
)
"""A link of the pull request of `{link}` that is stored as going on, by lookups of keys."""
_NAMED_AS_READ = (
    "EXISTS (SELECT 1 FROM hub.pr_link_pull p WHERE p.wg_id = s.wg_id AND p.epoch = s.epoch AND p.tag = s.tag"
    " AND (s.repo_id IS NULL OR EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.id = s.repo_id"
    " AND r.org_id = p.org_id AND r.full_name = p.repo AND p.number = s.number))"
)
"""The name of the stored link `s` says the pull request its state was read from (the condition of `_facts_sql`), also
where that was no core one yet or its repository is listed under another ID now. The user closes the bracket."""
_REOPENED = (
    "SELECT s.wg_id, s.epoch, s.tag FROM"
    " (SELECT s.wg_id, s.epoch, s.tag FROM hub.pr_link_state s WHERE s.state = 'ended' AND s.reason = 'closed'"
    " AND ((s.repo_id, s.number) IN (SELECT c.repo_id, c.number FROM hub.core_pull c JOIN hub.core_repo r"
    " ON r.id = c.repo_id WHERE c.state = 'open' AND r.unlisted_at IS NULL AND r.read_error IS NULL"
    " AND r.reader <> 'not_configured')"
    " OR ((s.wg_id, s.epoch, s.tag) IN (SELECT p.wg_id, p.epoch, p.tag FROM hub.pr_link_pull p"
    " WHERE p.state = 'open' AND p.read_error IS NULL)"
    f" AND {_NAMED_AS_READ} AND NOT {READER_HOLDS}))"
    # what the reader holds current as open (`READER_HOLDS`), found by the name: the stored ID is missing or an old one
    " OR ((s.wg_id, s.epoch, s.tag) IN (SELECT p.wg_id, p.epoch, p.tag FROM hub.core_pull c JOIN hub.core_repo r"
    " ON r.id = c.repo_id JOIN hub.pr_link_pull p ON p.org_id = r.org_id AND p.repo = r.full_name"
    " AND p.number = c.number WHERE c.state = 'open' AND r.unlisted_at IS NULL AND r.read_error IS NULL"
    f" AND r.read_failure IS NULL AND r.reader = 'ok') AND {_NAMED_AS_READ}))) OFFSET 0) s"
    f" WHERE NOT EXISTS ({_GOES_ON.format(link='s')}) LIMIT %(most)s"
)
"""The links stored as closed whose pull request a row of the hub holds as open: the reader's row by the stored ID, the
own read, or the row the reader holds current by the link's name, for a state read before the repository became a core
one or was listed under a new ID. One whose end a device reported, or the other source of the hub read, after that row
was read stays closed until the row is read again, so it is looked at in the passes until then. The open row of a
repository the reader does not keep now says nothing (`Fact.held`), nor does an own read of another pull request than
the one the state was read from (`_NAMED_AS_READ`) or of one the reader holds current, whose own row decides, and a
closed link beside one that goes on stays closed and is worked out with that one in every pass, so none of them takes a
place of the `most`."""


def _pulls_of(only: str = "") -> str:
    """The start of a statement: `own`, the given links with every link marked same as one of them (`only`: a condition
    on a given link `s`), and `pulls`, every pull request one of them is tied to or named as."""
    return (
        "WITH own AS MATERIALIZED (SELECT DISTINCT m.wg_id, m.epoch, m.tag, m.task_id"
        " FROM unnest(%(epochs)s::int[], %(tags)s::text[]) k(epoch, tag)"
        f" JOIN hub.pr_link s ON s.wg_id = {_WG} AND s.epoch = k.epoch AND s.tag = k.tag"
        " CROSS JOIN LATERAL (SELECT m.wg_id, m.epoch, m.tag, m.task_id FROM hub.pr_link m"
        " WHERE " + same.members("m", "s") + f" OFFSET 0) m{only}),"
        " pulls AS MATERIALIZED (SELECT r.org_id, r.full_name AS repo, x.number FROM own g CROSS JOIN LATERAL ("
        + merge_requests.TIE
        + ") x(repo_id, number) JOIN hub.core_repo r ON r.id = x.repo_id"
        " UNION SELECT n.org_id, n.repo, n.number FROM own g JOIN hub.pr_link_pull n"
        " ON n.wg_id = g.wg_id AND n.epoch = g.epoch AND n.tag = g.tag)"
    )


_GROUP_OFF = (
    " WHERE EXISTS (SELECT 1 FROM hub.pr_link f JOIN hub.pr_link_auto_merge a"
    " ON a.wg_id = f.wg_id AND a.epoch = f.epoch AND a.tag = f.tag AND a.setting = 'off'"
    " WHERE " + same.members("f", "s") + ")"
)
"""The given link `s` or one marked same with it is set `off`, by lookups of keys."""
_LINKS_OF = (
    # the same under every ID the organization listed the repository with
    ", core AS MATERIALIZED (SELECT r.id, p.number FROM pulls p JOIN hub.core_repo r"
    " ON r.org_id = p.org_id AND r.full_name = p.repo)"
    " SELECT n.wg_id, n.epoch, n.tag FROM pulls p JOIN hub.pr_link_pull n"
    " ON n.repo = p.repo AND n.number = p.number AND n.org_id = p.org_id"
    " UNION SELECT i.wg_id, i.epoch, i.tag FROM core c JOIN hub.core_pull_task t"
    " ON t.repo_id = c.id AND t.number = c.number JOIN hub.pr_involvement i ON i.id = t.id"
    " UNION SELECT w.wg_id, w.epoch, w.tag FROM core c JOIN hub.pr_link_watch w"
    " ON w.repo_id = c.id AND w.number = c.number"
    " JOIN hub.pr_link l ON l.wg_id = w.wg_id AND l.epoch = w.epoch AND l.tag = w.tag"
    " WHERE EXISTS (SELECT 1 FROM hub.core_pull_task t WHERE t.repo_id = w.repo_id AND t.number = w.number"
    " AND t.task_id = l.task_id)"
)
"""The end of a statement: every link, of every workgroup, that may be one of `pulls`: named as it, with an
involvement row of it, or watched as it and of one of its tasks (found by the watch, one range of `pr_link_watch_pull`,
not among the links of the task, which may be many) - how `automerge.store.PULL_OFF` finds the links an
`off` holds. The links marked same as one of these come with it, as a pass works out whole pull requests. A link too
many is only worked out once more, so where names and ties say different pull requests, each of them counts."""
_PEERS = _pulls_of() + _LINKS_OF
"""The links of the pull requests of the links whose setting changed (`SETTINGS`)."""
_PEERS_OFF = _pulls_of(_GROUP_OFF) + _LINKS_OF
"""`_PEERS` of those given links that are, or are marked same with, a link set `off` (`HOLDING`): the others change what
no other link shows."""
_LEFT_PEERS = (
    "WITH pulls AS MATERIALIZED (SELECT DISTINCT p.org_id, p.repo, p.number"
    " FROM unnest(%(orgs)s::uuid[], %(repos)s::text[], %(numbers)s::int[]) p(org_id, repo, number))" + _LINKS_OF
)
"""The links of pull requests themselves, which a link was before it got another name or was removed (`LEFT_PULLS`)."""
_HELD_PULLS = _pulls_of(_GROUP_OFF) + " SELECT org_id, repo, number FROM pulls"
_UNFILLED = (
    "SELECT l.wg_id, l.epoch, l.tag, s.person_id IS NULL FROM hub.pr_link l LEFT JOIN hub.pr_link_state s"
    " ON s.wg_id = l.wg_id AND s.epoch = l.epoch AND s.tag = l.tag WHERE %(after)s::uuid IS NULL"
    " OR (l.wg_id, l.epoch, l.tag) > (%(after)s::uuid, %(epoch)s::int, %(tag)s::text)"
    " ORDER BY l.wg_id, l.epoch, l.tag LIMIT %(most)s"
)
"""A page of all links, each with whether its row is unfilled (module docstring, "The first fill")."""
_MAKE = (
    "INSERT INTO hub.pr_link_state (wg_id, epoch, tag, opened_at) SELECT l.wg_id, l.epoch, l.tag, l.created_at"
    " FROM unnest(%(epochs)s::int[], %(tags)s::text[]) g(epoch, tag) JOIN hub.pr_link l"
    f" ON l.epoch = g.epoch AND l.tag = g.tag WHERE l.wg_id = {_WG}"
    ' ORDER BY l.wg_id, l.epoch, l.tag COLLATE "C" FOR KEY SHARE OF l SKIP LOCKED ON CONFLICT DO NOTHING'
)
"""The rows of links of before the migration, as the trigger makes them. A link a writer holds is left to the next
round, so the fill never waits for one; it holds the others only for this short transaction."""
_LOCK = (
    "SELECT x.epoch, x.tag FROM unnest(%(epochs)s::int[], %(tags)s::text[]) g(epoch, tag) JOIN hub.{table} x"
    f" ON x.epoch = g.epoch AND x.tag = g.tag WHERE x.wg_id = {_WG}"
    ' ORDER BY x.wg_id, x.epoch, x.tag COLLATE "C" FOR UPDATE OF x SKIP LOCKED'
)
"""The rows of the links in `{table}` that are free, locked in key order without waiting."""
_LINKS = (
    "(SELECT p.* FROM unnest(%(epochs)s::int[], %(tags)s::text[]) g(epoch, tag)"
    f" JOIN hub.pr_link p ON p.epoch = g.epoch AND p.tag = g.tag WHERE p.wg_id = {_WG} OFFSET 0)"
)
"""The links of the keys (each key once), read by their primary key (`_WG`) before anything is joined to them.
`OFFSET 0` keeps the planner from moving the keys behind the joins: without statistics of a new workgroup it looked for
the involvement rows of every open link of the workgroup first and passed 100 ms."""
_KEEP = (
    f"UPDATE hub.pr_link_state s SET {', '.join(f'{name} = n.{name}' for name in _VALUES)}"
    f" FROM unnest({', '.join(f'%({name})s::{kind}[]' for name, kind in COLUMNS.items())}) AS n({', '.join(COLUMNS)})"
    f" WHERE s.wg_id = {_WG} AND s.epoch = n.epoch AND s.tag = n.tag"
    f" AND (%(whole)s OR ({', '.join(f's.{name}' for name in _VALUES)})"
    f" IS DISTINCT FROM ({', '.join(f'n.{name}' for name in _VALUES)})) RETURNING s.epoch, s.tag"
)
"""Write the rows that changed, with `whole` every one of them; the links written."""
_KEPT = (
    "SELECT s.epoch, s.tag, s.xmin::text, s.shown,"
    f" {', '.join(f's.{name}' for name in _SEEN)} FROM unnest(%(epochs)s::int[], %(tags)s::text[])"
    f" g(epoch, tag) JOIN hub.pr_link_state s ON s.epoch = g.epoch AND s.tag = g.tag WHERE s.wg_id = {_WG}"
)
"""The stored rows of the keys: their versions and what a list or a figure takes from them (`_seen`), of it first what
they show, which says `fork`."""
_TOTALS = (
    "INSERT INTO hub.pr_link_task_total AS f (task_id, links) SELECT t.id,"
    " (SELECT count(*) FILTER (WHERE l.wg_id = t.wg_id) FROM hub.pr_link l WHERE l.task_id = t.id)"
    " + (SELECT count(*) FILTER (WHERE s.wg_id = t.wg_id AND (SELECT l.task_id FROM hub.pr_link l"
    " WHERE l.wg_id = s.wg_id AND l.epoch = s.epoch AND l.tag = s.tag) <> t.id)"
    " FROM hub.pr_link_state s WHERE s.watcher_id = t.id)"
    " FROM unnest(%s::uuid[]) k(id) JOIN hub.task t ON t.id = k.id"
    " ON CONFLICT (task_id) DO UPDATE SET links = EXCLUDED.links WHERE f.links <> EXCLUDED.links"
)
"""The number of links the list of each given task holds (`store._linked`): its own and those it is watching, of its
workgroup alone as the list, and a link it was watching and owns now once. The workgroup filters what the index of the
task found, so no plan reads a workgroup."""
_FIGURES = (
    "WITH live AS MATERIALIZED (SELECT * FROM hub.pr_link_state WHERE wg_id = %(wg)s"
    " AND (state <> 'ended' OR obligated)),"
    " told AS (SELECT s.person_id, s.age_hours, f.figure FROM live s CROSS JOIN LATERAL (VALUES"
    " (CASE WHEN s.counted AND s.state <> 'ended' THEN s.state END),"
    " (CASE WHEN s.counted AND s.state = 'unknown' THEN s.reason END),"
    f" (CASE WHEN s.counted AND s.state = 'open' THEN CASE s.kept WHEN 'unknown' THEN '{UNREAD}' ELSE s.kept END END),"
    " (CASE WHEN s.counted AND s.state = 'open' AND s.untold THEN 'untold' END),"
    " (CASE WHEN s.counted AND s.state = 'open' THEN s.auto END),"
    f" (CASE WHEN s.obligated THEN '{OBLIGATION}' END)) f(figure) WHERE f.figure IS NOT NULL),"
    " bounded AS (SELECT t.person_id, a.age_hours, t.figure FROM told t JOIN (VALUES (0), (24), (72), (168))"
    " a(age_hours) ON t.age_hours >= a.age_hours),"
    f" sums AS (SELECT coalesce(person_id, '{NOBODY}') AS person_id, age_hours, figure, count(*)::int AS links"
    " FROM bounded GROUP BY GROUPING SETS ((person_id, age_hours, figure), (age_hours, figure))"
    " HAVING grouping(person_id) = 1 OR person_id IS NOT NULL"
    f" UNION ALL SELECT '{NOBODY}', age_hours, '{PEOPLE}', count(DISTINCT person_id)::int FROM bounded"
    " WHERE figure = 'open' GROUP BY age_hours"
    f" UNION ALL SELECT person_id, age_hours, '{PEOPLE}', 1 FROM bounded WHERE figure = 'open'"
    " AND person_id IS NOT NULL GROUP BY person_id, age_hours),"
    " gone AS (UPDATE hub.pr_link_figure f SET links = 0 WHERE f.wg_id = %(wg)s AND f.links > 0 AND NOT EXISTS"
    " (SELECT 1 FROM sums n WHERE (n.person_id, n.age_hours, n.figure) = (f.person_id, f.age_hours, f.figure))"
    " RETURNING 1),"
    " written AS (INSERT INTO hub.pr_link_figure AS f (wg_id, person_id, age_hours, figure, links)"
    " SELECT %(wg)s, n.person_id, n.age_hours, n.figure, n.links FROM sums n"
    " ON CONFLICT (wg_id, person_id, age_hours, figure) DO UPDATE SET links = EXCLUDED.links"
    " WHERE f.links <> EXCLUDED.links RETURNING 1)"
    " SELECT EXISTS (SELECT 1 FROM gone) OR EXISTS (SELECT 1 FROM written)"
)
"""The figures of a workgroup from its stored rows, written where they changed, and whether one did (PostgreSQL carries
out both writes to their end whatever the answer reads of them); a figure without links falls to 0. The
figure `people` is the number of persons with an open pull request, of one person 1. A row nobody worked out yet
(`person_id` null) can owe an obligation already: it counts for everybody, and for no person."""


_DERIVED = "SELECT pg_catalog.set_config('jit', 'off', true), pg_catalog.set_config('synchronous_commit', 'off', true)"
"""The first statement of the jobs' transactions that write derived rows, for that transaction alone: no compiling (as
`store.NO_JIT`), and a commit that does not wait for the disk. What a crash loses, the passes after it work out again,
and the fill finds an unfilled row again."""


def hold(connection: Connection, wg: UUID) -> None:
    """Wait for the workgroup's other writers of counted rows and keep them out until the caller's transaction ends;
    in a statement of its own, so the next one sees what the one before wrote. Taken after the locks of links and never
    under the audit lock (module docstring, "Locks"); whoever holds it takes no lock of a link."""
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"pr_link_state:{wg}",))


def tell(connection: Connection, wg: UUID, effects: Effects) -> None:
    """Queue the frame `FRAME` for the readers of the workgroup, whose stored lists or figures the caller's transaction
    changed (module docstring, "What a reader learns"); `effects` is flushed after that commit. None for a workgroup
    that is gone."""
    found = connection.execute("SELECT org_id FROM hub.wg WHERE id = %s", (wg,)).fetchone()
    if found is not None:
        effects.org_frame(found[0], FRAME, {"org_id": str(found[0]), "wg_id": str(wg)}, wg_id=wg)


def figures(connection: Connection, wg: UUID, tasks: Iterable[UUID | None] = ()) -> bool:
    """Store the figures of the workgroup by its rows as they stand in the caller's transaction, which has `hold`, and
    the totals of the lists of `tasks`; whether one of these numbers changed."""
    found = connection.execute(_FIGURES, {"wg": wg}, prepare=False).fetchone()
    changed = found is not None and bool(found[0])
    counted = sorted({task for task in tasks if task is not None})
    if counted:
        changed = connection.execute(_TOTALS, (counted,), prepare=False).rowcount > 0 or changed
    return changed


@functools.cache
def _settle_sql() -> str:
    return (
        f"WITH free AS MATERIALIZED (SELECT l.wg_id, l.epoch, l.tag, n.state FROM {_LINKS} k"
        " JOIN unnest(%(epochs)s::int[], %(tags)s::text[], %(states)s::text[]) n(epoch, tag, state)"
        " ON n.epoch = k.epoch AND n.tag = k.tag"
        " JOIN hub.pr_link l ON l.wg_id = k.wg_id AND l.epoch = k.epoch AND l.tag = k.tag WHERE l.outcome IS NULL"
        f" AND NOT {same.worked('l')} AND NOT {automerge.OUTCOME_PENDING.format(link='l')}"
        ' ORDER BY l.wg_id, l.epoch, l.tag COLLATE "C" FOR KEY SHARE OF l SKIP LOCKED)'
        " INSERT INTO hub.pr_link_watch AS w (wg_id, epoch, tag, state, checked_at, polled_at)"
        ' SELECT wg_id, epoch, tag, state, %(now)s, %(now)s FROM free ORDER BY wg_id, epoch, tag COLLATE "C"'
        " ON CONFLICT (wg_id, epoch, tag) DO UPDATE SET state = EXCLUDED.state, conflict_key = NULL,"
        " conflict_since = NULL, conflict_at = NULL, reason = NULL,"
        # never back: a report that locked the row first may have stored a later time (`watch`, module docstring)
        " checked_at = GREATEST(EXCLUDED.checked_at, w.checked_at),"
        " polled_at = EXCLUDED.polled_at WHERE w.state NOT IN ('merged', EXCLUDED.state) RETURNING w.epoch, w.tag"
    )


def _params(wg: UUID, keys: Sequence[Key]) -> dict[str, Any]:
    return {"wg": wg, "epochs": [key[0] for key in keys], "tags": [key[1] for key in keys]}


def _groups(connection: Connection, wg: UUID, keys: Sequence[Key], most: int) -> dict[Key, list[Key]]:
    """Every link of the pull requests of `keys`, by the root of each, `most` of `keys` a statement."""
    groups: dict[Key, list[Key]] = {}
    for start in range(0, len(keys), most):
        for row in connection.execute(_GROUPS, _params(wg, keys[start : start + most]), prepare=False).fetchall():
            groups.setdefault((row[0], row[1]), []).append((row[2], row[3]))
    return groups


def _batches(connection: Connection, wg: UUID, keys: Sequence[Key], most: int) -> Iterator[list[list[Key]]]:
    """The links of the pull requests of `keys`, of each pull request together, in batches of at most `most` links or
    of one pull request with more."""
    batch: list[list[Key]] = []
    size = 0
    for found in _groups(connection, wg, keys, most).values():
        links = list(dict.fromkeys(found))
        if batch and size + len(links) > most:
            yield batch
            batch, size = [], 0
        batch.append(links)
        size += len(links)
    if batch:
        yield batch


def _complete(connection: Connection, wg: UUID, batch: Sequence[list[Key]]) -> list[list[Key]]:
    """Those of the planned pull requests of `batch` that have exactly the planned links in the caller's snapshot
    (module docstring, "Whole pull requests")."""
    found = _groups(connection, wg, [links[0] for links in batch], PASS_BATCH).values()
    whole = {frozenset(links) for links in found}
    return [links for links in batch if frozenset(links) in whole]


def _facts(connection: Connection, wg: UUID, keys: Sequence[Key]) -> list[list[Fact]]:
    """The facts of the links `keys`, of each pull request together."""
    groups: dict[Key, list[Fact]] = {}
    for found in connection.execute(_facts_sql(), _params(wg, keys), prepare=False).fetchall():
        fact = _fact(found)
        groups.setdefault(fact.root, []).append(fact)
    return list(groups.values())


def shown_of(
    connection: Connection, wg: UUID, keys: Sequence[Key], now: datetime, online: int
) -> dict[Key, dict[str, Any]]:
    """What a row of a list shows of each link `keys` besides its state: `watch` (ADR-608), `untold`, `auto_merge`
    (ADR-695) and `obligation` (ADR-1153); `online`: the seconds a device counts as online after its last sign."""
    links = list(keys)
    kept = watch.watches(connection, wg, links, now=now)
    untold = watch.untold(connection, wg, links, now=now, online_seconds=online)
    merges = automerge.views(connection, wg, links)
    owed = obligations.views(connection, wg, links)
    return {
        key: {
            "watch": kept.get(key),
            "untold": untold.get(key),
            "auto_merge": merges[key],
            "obligation": owed[key],
        }
        for key in links
        if key in merges  # a link removed since the batch was read has none
    }


def _work_out(
    connection: Connection, wg: UUID, keys: Sequence[Key], now: datetime, online: int
) -> tuple[list[Group], dict[Key, str]]:
    """The rows of a batch of whole pull requests, and the links whose end only the hub's own rows say."""
    shown = shown_of(connection, wg, keys, now, online)
    groups: list[Group] = []
    ends: dict[Key, str] = {}
    for links in _facts(connection, wg, keys):
        mine = rows_of(links, shown, now)
        groups.append([(row, link.version) for link, row in zip(links, mine, strict=True)])
        ends |= _ends(links)
    return groups, ends


def _meant(shown: Any) -> Any:
    """What a row shows (`Row.shown`), of its watch and of `untold` only what they say and not when it was read
    (`_WATCH`, `_UNTOLD`, `_READ`); None for a row nobody worked out."""

    def only(found: Any, names: tuple[str, ...]) -> dict[str, Any] | None:
        return None if found is None else {name: found.get(name) for name in names}

    if shown is None:
        return None
    told = shown.get("untold")
    untold = None if told is None else {**(only(told, _UNTOLD) or {}), "read": only(told.get("read"), _READ)}
    return {**shown, "watch": only(shown.get("watch"), _WATCH), "untold": untold}


def _seen(row: Row) -> dict[str, Any]:
    """What a list or a figure takes from `row`, in the form `_keep` gives the stored one (`_KEPT`, `_meant`)."""
    return {"shown": _meant(json.loads(row.shown or "{}")), **{name: getattr(row, name) for name in _SEEN}}


def _reason_shown(merge: Mapping[str, Any]) -> tuple[Any, ...]:
    """What a list says of the wait of a link by its stored `auto_merge`; a change of it is told to the pages (module
    docstring, "What the pages are told"), one of the other fields is not."""
    return tuple(merge.get(name) for name in ("state", "reason", "class_reason"))


def _decided_since(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """Whether the hub stored a decision of the link between two views of its auto-merge (`updated_at` of the decision's
    row). Without one the view changed with something else: a new head, an end, the task, the switch or the account."""
    return after.get("updated_at") not in (None, before.get("updated_at"))


News = dict[UUID, int]
"""The workgroups of which a pass stored another reason than the row showed, each with the number of links of which a
decision stored since says it (`_decided_since`), 0 for none."""


def _keep(
    connection: Connection,
    wg: UUID,
    groups: Sequence[Group],
    *,
    whole: bool,
    tasks: Iterable[UUID | None] = (),
    news: News | None = None,
    marked: list[Key] | None = None,
) -> tuple[int, bool]:
    """Write the rows of `groups` that changed and, when some did, the workgroup's figures and the totals of the tasks
    whose links they are or were, all under the caller's `hold`; the number of rows written, and whether a list or a
    figure is another one now (`_seen`, `figures`). A pull request with a row another transaction wrote, or removed,
    since the facts were read is left out as a whole: what that one stored is newer. With `whole` (`renew`, whose facts
    are read under the lock) every row is written, and the figures and the totals of `tasks` always. `news` gets the
    workgroup when a row that showed an auto-merge shows another reason now. The links whose written row says `fork` and
    whose row before did not are added to `marked`."""
    keys = [row.key for group in groups for row, _version in group]
    found = connection.execute(_KEPT, _params(wg, keys), prepare=False).fetchall() if keys else []
    versions = {(row[0], row[1]): row[2] for row in found}
    before = {(row[0], row[1]): {"shown": _meant(row[3]), **dict(zip(_SEEN, row[4:], strict=True))} for row in found}
    current = [group for group in groups if all(versions.get(row.key) == version for row, version in group)]
    rows = {row.key: row for group in current for row, _version in group}
    written: list[Key] = []
    if rows:
        values = {name: [getattr(row, name) for row in rows.values()] for name in COLUMNS}
        params = {"wg": wg, "whole": whole, **values}
        written = [(row[0], row[1]) for row in connection.execute(_KEEP, params, prepare=False).fetchall()]
    after = {key: _seen(rows[key]) for key in written}
    changed = any(before[key] != after[key] for key in written)
    if written or whole:
        both = [row for key in written for row in (before[key], after[key])]
        counted = {row[name] for row in both for name in ("task_id", "watcher_id")}
        changed = figures(connection, wg, counted.union(tasks)) or changed
    if news is not None:
        merges = {(row[0], row[1]): row[3]["auto_merge"] for row in found if (row[3] or {}).get("auto_merge")}
        views = [(merges[key], after[key]["shown"].get("auto_merge") or {}) for key in written if key in merges]
        other = [(old, new) for old, new in views if _reason_shown(old) != _reason_shown(new)]
        if other:
            news[wg] = sum(_decided_since(old, new) for old, new in other)
    if marked is not None:
        said = {(row[0], row[1]) for row in found if "fork" in (row[3] or {})}
        marked += [key for key in written if key not in said and "fork" in after[key]["shown"]]
    return len(written), changed


def _write(
    connection: Connection,
    wg: UUID,
    groups: Sequence[Group],
    news: News | None = None,
    marked: list[Key] | None = None,
) -> int:
    """`_keep` in a transaction of its own, for the job, and the frame of what it changed after its commit (`tell`);
    `news` gets the workgroup after the commit."""
    found: News = {}
    frames = Effects()
    with connection.transaction():
        connection.execute(_DERIVED)
        hold(connection, wg)
        written, changed = _keep(connection, wg, groups, whole=False, news=found, marked=marked)
        if changed:
            tell(connection, wg, frames)
    if news is not None and found:
        news[wg] = news.get(wg, 0) + found[wg]
    frames.flush()
    return written


def renew(
    connection: Connection,
    wg: UUID,
    keys: Sequence[Key],
    *,
    now: datetime,
    online: int,
    tasks: Iterable[UUID | None] = (),
) -> set[Key]:
    """Work out the links `keys` with every link of their pull requests as the caller's transaction sees them, and store
    their rows, the workgroup's figures and the totals of `tasks` besides those of the rows (module docstring, "A
    change of a request"). It does so for the first batch; the links of that one. The caller has `hold`, and not the
    audit lock."""
    return _renewed(connection, wg, keys, now=now, online=online, tasks=tasks)[0]


def _renewed(
    connection: Connection,
    wg: UUID,
    keys: Sequence[Key],
    *,
    now: datetime,
    online: int,
    tasks: Iterable[UUID | None] = (),
) -> Stored:
    """`renew`, with whether a list or a figure is another one now (`_keep`)."""
    connection.execute(store.NO_JIT)
    batch = [key for links in next(_batches(connection, wg, keys[:BATCH], BATCH), []) for key in links]
    groups = _work_out(connection, wg, batch, now, online)[0] if batch else []
    marked: list[Key] = []
    _written, changed = _keep(connection, wg, groups, whole=True, tasks=tasks, marked=marked)
    if marked:
        MARKED.leave(wg, marked)  # a mark is no news of a decision, so it announces none
        wake()  # the pass waits for the caller's `hold`, so for its commit (`_still_marked`)
    return set(batch), changed


@functools.cache
def _going_sql() -> str:
    """The newest links of a workgroup that go on, with what the filter `auto` and the rank of each depend on besides
    its auto-merge; the last column is `Fact.acts`."""
    return (
        "SELECT s.epoch, s.tag, s.state = 'open' AND s.counted, s.kept, s.untold, l.sealed IS NOT NULL,"
        f" EXISTS (SELECT 1 FROM ({merge_requests.NEWEST_ROW}) nr JOIN hub.core_repo r ON r.id = nr.repo_id"
        " AND r.unlisted_at IS NULL AND r.coordinated JOIN hub.core_pull c ON c.repo_id = r.id"
        " AND c.number = nr.number) FROM (SELECT * FROM hub.pr_link_state WHERE wg_id = %(wg)s AND state <> 'ended'"
        " AND person_id IS NOT NULL ORDER BY opened_at DESC LIMIT %(most)s) s"
        " JOIN hub.pr_link l ON l.wg_id = s.wg_id AND l.epoch = s.epoch AND l.tag = s.tag"
    ).format(alias="n", wg="l.wg_id", epoch="l.epoch", tag="l.tag")


_SWITCH = (
    "UPDATE hub.pr_link_state s SET shown = jsonb_set(s.shown, '{auto_merge}', n.view), auto = n.auto, rank = n.rank"
    " FROM unnest(%(epochs)s::int[], %(tags)s::text[], %(views)s::jsonb[], %(autos)s::text[], %(ranks)s::smallint[])"
    f" n(epoch, tag, view, auto, rank) WHERE s.wg_id = {_WG} AND s.epoch = n.epoch AND s.tag = n.tag"
    " AND (s.shown->'auto_merge', s.auto, s.rank) IS DISTINCT FROM (n.view, n.auto, n.rank)"
)


def renew_auto(connection: Connection, wg: UUID) -> None:
    """Store the auto-merge of the workgroup's links that go on after its switch or its merge account changed: what
    each row shows, its filter and its rank, by the job's rules, and the figures. The newest `SWITCHED` links in the
    caller's transaction, more in the pass it wakes. The caller has `hold`, and not the audit lock."""
    connection.execute(store.NO_JIT)
    going = connection.execute(_going_sql(), {"wg": wg, "most": SWITCHED}, prepare=False).fetchall()
    merges = automerge.views(connection, wg, [(row[0], row[1]) for row in going])
    rows: list[tuple[Any, ...]] = []
    for epoch, tag, listed, kept, untold, sealed, acts in going:
        view = merges[epoch, tag]
        auto = _auto(acts, view) if listed else None
        rows.append((epoch, tag, json.dumps(view), auto, _rank(kept, untold, auto, sealed) if listed else 5))
    if rows:
        names = ("epochs", "tags", "views", "autos", "ranks")
        values = {name: [row[place] for row in rows] for place, name in enumerate(names)}
        connection.execute(_SWITCH, {"wg": wg, **values}, prepare=False)
        figures(connection, wg)


_ONE_PULL = (
    "(SELECT count(DISTINCT coalesce(t.pull, q.org_id || '/' || q.repo || '#' || q.number)) < 2 FROM "
    + MEMBERS.format(wg=_WG, root="(d.root_epoch, d.root_tag)")
    + " LEFT JOIN LATERAL (SELECT coalesce(y.org_id || '/' || y.full_name, x.repo_id::text) || '#' || x.number AS pull"
    " FROM ("
    + TIE.format().replace(
        "{newest}", merge_requests.NEWEST_ROW.format(alias="n", wg="g.wg_id", epoch="g.epoch", tag="g.tag")
    )
    + ") x(repo_id, number) LEFT JOIN hub.core_repo y ON y.id = x.repo_id LIMIT 1) t ON true"
    " LEFT JOIN hub.pr_link_pull q ON q.wg_id = g.wg_id AND q.epoch = g.epoch AND q.tag = g.tag)"
)
"""Whether the links of the group `d` say one pull request at most, each by its tie, else by its name (`Fact.pull`)."""
_NEWLY_ENDED = "((m.merged AND {row}.reason IS DISTINCT FROM 'merged') OR (m.reported AND {row}.state <> 'ended'))"
"""Whether the stored row `{row}` of the link `m` does not say the end yet that the links of its group have."""


@functools.cache
def _ended_sql() -> str:
    """The stored end of the pull requests a device reported as ended, by the rules of `_state_of`: a merge, reported or
    kept by the watch of any of its links (`Fact.merged`), ends each of them, a close only where no link of it goes on
    (`_BESIDE` finds the other closed ones, whose place in the list another link takes).
    Where the end rests on a kept watch state and the links say more than one pull request (`_ONE_PULL`, decided once
    for each group), a name may have stored that state: nothing is stored here, and one link of each such group is
    returned, to be worked out by all rules like one closed beside a link that goes on - also where the reported link
    itself was stored as ended before. An end the outcomes alone say holds for all links in every case.
    The outcome is the link's as it stands now, so an end another report took back since is not stored. A row nobody
    worked out yet takes the link's person with it, for the figures per person. What else the rows show and hold follows
    in the pass the report wakes (`store_report`)."""
    return (
        f"WITH told AS MATERIALIZED (SELECT l.epoch, l.tag FROM {_LINKS} l WHERE l.outcome IS NOT NULL),"
        " members AS MATERIALIZED (SELECT DISTINCT ON (m.epoch, m.tag) m.epoch, m.tag, m.merged, m.reported, m.told,"
        " coalesce(s.same_epoch, s.epoch) AS root_epoch, coalesce(s.same_tag, s.tag) AS root_tag,"
        f" m.person_id FROM told k JOIN hub.pr_link s ON s.wg_id = {_WG} AND s.epoch = k.epoch AND s.tag = k.tag"
        " CROSS JOIN LATERAL (SELECT m.epoch, m.tag,"
        " bool_or(coalesce(m.outcome = 'merged', false) OR coalesce(w.state = 'merged', false)) OVER () AS merged,"
        " bool_and(m.outcome IS NOT NULL OR coalesce(w.state IN ('merged', 'closed'), false)) OVER () AS reported,"
        " count(*) OVER () = 1 OR bool_or(coalesce(m.outcome = 'merged', false)) OVER ()"
        " OR bool_and(m.outcome IS NOT NULL AND w.state IS DISTINCT FROM 'merged') OVER () AS told,"
        f" {store.responsible_sql('m')} AS person_id FROM hub.pr_link m LEFT JOIN LATERAL (SELECT w.state"
        " FROM hub.pr_link_watch w WHERE w.wg_id = m.wg_id AND w.epoch = m.epoch AND w.tag = m.tag LIMIT 1) w ON true"
        " WHERE " + same.members("m", "s") + " OFFSET 0) m ORDER BY m.epoch, m.tag),"
        " split AS MATERIALIZED (SELECT d.* FROM (SELECT DISTINCT ON (m.root_epoch, m.root_tag) m.root_epoch,"
        f" m.root_tag, m.epoch, m.tag FROM members m JOIN hub.pr_link_state s ON s.wg_id = {_WG} AND s.epoch = m.epoch"
        f" AND s.tag = m.tag WHERE NOT m.told AND {_NEWLY_ENDED.format(row='s')}"
        f" ORDER BY m.root_epoch, m.root_tag, m.epoch, m.tag OFFSET 0) d WHERE NOT {_ONE_PULL}),"
        " ended AS (UPDATE hub.pr_link_state r SET state = 'ended',"
        " reason = CASE WHEN m.merged THEN 'merged' ELSE 'closed' END, kept = NULL, untold = false,"
        " auto = NULL, rank = 5, stale = false, person_id = coalesce(r.person_id, m.person_id),"
        " obligated = EXISTS (SELECT 1 FROM hub.merge_obligation_open o WHERE o.wg_id = r.wg_id"
        " AND o.epoch = r.epoch AND o.tag = r.tag)"
        f" FROM members m WHERE r.wg_id = {_WG} AND r.epoch = m.epoch AND r.tag = m.tag"
        f" AND {_NEWLY_ENDED.format(row='r')} AND NOT EXISTS (SELECT 1 FROM split u"
        " WHERE u.root_epoch = m.root_epoch AND u.root_tag = m.root_tag)) SELECT epoch, tag FROM split"
    )


_REPORTED = (
    f"(SELECT l.outcome FROM hub.pr_link l WHERE l.wg_id = {_WG} AND l.epoch = k.epoch AND l.tag = k.tag) IS NOT NULL"
)
_BESIDE = (
    "SELECT s.epoch, s.tag FROM unnest(%(epochs)s::int[], %(tags)s::text[]) k(epoch, tag)"
    f" JOIN hub.pr_link_state s ON s.wg_id = {_WG} AND s.epoch = k.epoch AND s.tag = k.tag"
    f" WHERE num_nonnulls(nullif(s.state, 'ended')) = 1 AND {_REPORTED}"
)
"""Those of the reported ends that `_ended_sql` did not store: a link closed beside one that goes on. `num_nonnulls` as
in `_LEFT`: the links are looked up by their keys, not among all of the workgroup that go on."""
_LEFT = (
    "WITH gone AS MATERIALIZED (SELECT s.watcher_id"
    " FROM unnest(%(epochs)s::int[], %(tags)s::text[]) k(epoch, tag)"
    f" JOIN hub.pr_link_state s ON s.wg_id = {_WG} AND s.epoch = k.epoch AND s.tag = k.tag"
    " WHERE num_nonnulls(s.watcher_id) = 1 AND (SELECT l.outcome IS NOT NULL AND l.task_id <> s.watcher_id"
    f" FROM hub.pr_link l WHERE l.wg_id = {_WG} AND l.epoch = k.epoch AND l.tag = k.tag)),"
    " cleared AS (UPDATE hub.pr_link_state s SET watcher_id = NULL"
    " FROM unnest(%(epochs)s::int[], %(tags)s::text[]) k(epoch, tag)"
    f" WHERE s.wg_id = {_WG} AND s.epoch = k.epoch AND s.tag = k.tag"
    f" AND num_nonnulls(s.watcher_id) = 1 AND {_REPORTED})"
    " UPDATE hub.pr_link_task_total f SET links = f.links - h.links"
    " FROM (SELECT watcher_id, count(*)::int AS links FROM gone GROUP BY watcher_id) h WHERE f.task_id = h.watcher_id"
)
"""A link of a closed task with a reported outcome is watched for no other task any more (`watch.watching_sql`): it
leaves the list and the total of the task that was watching it. When that task owns the link by now, the link stays in
its list as its own and the total, which counts it once (`_TOTALS`), stays as well. `num_nonnulls` keeps the planner
from the partial index of all watched links: the asked links are looked up by their keys."""


_ALONE = (
    "SELECT pg_catalog.set_config('lock_timeout', %s, true), pg_catalog.set_config('synchronous_commit', 'off', true)"
)


class Asked:
    """The links the next pass of this process works out besides those it looks for itself (module docstring, "What is
    left to the pass"), by workgroup."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._links: dict[UUID, dict[Key, None]] = {}

    def add(self, wg: UUID, keys: Iterable[Key]) -> None:
        """Ask for the links after a change of them, which announces their workgroup (`Unannounced.hear`)."""
        self.leave(wg, keys)
        UNANNOUNCED.hear([wg])

    def leave(self, wg: UUID, keys: Iterable[Key]) -> None:
        """Ask for the links a pass leaves to the next one, or whose mark `fork` waits for its frame (`MARKED`), which
        announces nothing."""
        with self._lock:
            for key in keys:
                self._links.setdefault(wg, {})[key] = None

    def take(self) -> dict[UUID, list[Key]]:
        """The links asked for since the last call, which are the caller's from now on."""
        with self._lock:
            found, self._links = self._links, {}
        return {wg: list(keys) for wg, keys in found.items()}

    def waiting(self) -> set[UUID]:
        """The workgroups with a link the next pass works out."""
        with self._lock:
            return {wg for wg, keys in self._links.items() if keys}


ASKED = Asked()
SETTINGS = Asked()
"""The links whose auto-merge setting a request changed: the next pass also works out every other link of their pull
requests, in every workgroup and ended ones too (`_PEERS`; module docstring, "What a setting changes beside its
link")."""
HOLDING = Asked()
"""The links whose name, mark, tie or outcome changed, which begins or ends the hold of an `off` of theirs: the next
pass works out the other links of their pull requests as it does for `SETTINGS`, where such a link or one marked same
with it is set `off` (`_PEERS_OFF`)."""


class Pulls:
    """Pull requests `(organization, owner/name, number)` whose links the next pass of this process works out."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pulls: dict[tuple[UUID, str, int], None] = {}

    def leave(self, pulls: Iterable[tuple[UUID, str, int]]) -> None:
        with self._lock:
            self._pulls.update(dict.fromkeys(pulls))

    def take(self) -> list[tuple[UUID, str, int]]:
        """The pull requests left since the last call, which are the caller's from now on."""
        with self._lock:
            found, self._pulls = self._pulls, {}
        return list(found)

    def waiting(self) -> bool:
        with self._lock:
            return bool(self._pulls)


LEFT_PULLS = Pulls()
"""The pull requests links were before a member named them as another one (`pulls.linked.named_by_member`) or removed
them (`held_pulls`): nothing stored leads from the link to them any more, and an `off` of it holds them no longer."""
MARKED = Asked()
"""The links whose row a request (`renew`), or a pass that failed before their frames, stored with `fork` first: the
next pass sends their frames, as for those it stores itself (module docstring, "A pull request from a fork")."""


class Tell:
    """The organizations whose pages the next pass of this process tells to read again (module docstring, "What the
    pages are told"), each with a workgroup whose rows it stores first, once each."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._told: set[tuple[UUID, UUID]] = set()

    def add(self, told: Iterable[tuple[UUID, UUID]]) -> None:
        with self._lock:
            self._told.update(told)

    def take(self) -> set[tuple[UUID, UUID]]:
        """The pairs added since the last call, which are the caller's from now on."""
        with self._lock:
            found, self._told = self._told, set()
        return found

    def waiting(self) -> bool:
        """Whether the next pass tells anybody."""
        with self._lock:
            return bool(self._told)


TELL = Tell()


MOVED = threading.Event()
"""A pull request opened, ended or got its task by a title since the last pass of this process began to read
(`wake_moved`): the next pass finds its links itself, so nothing else here names them."""
UNNAMED = threading.Event()
"""Something changed that names no link (`wake`): the next pass works out every link that owes an obligation."""


@dataclass(frozen=True)
class Finding:
    """What one pass stored of one workgroup without a wake: the links whose new reason a decision says, and when."""

    wg: UUID
    links: int
    since: datetime

    def over(self, now: datetime) -> bool:
        """Whether the time of its wake is over, so it is lost."""
        return now - self.since >= ANNOUNCED_WITHIN


class Unannounced:
    """What the passes of this process stored of decisions nobody had announced (module docstring, "What the event path
    lost"), each finding by itself until a wake lifts it in its time or a pass logs it, and the workgroups that are
    announced. The clock is the hub's, which each pass brings."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._clock: Callable[[], datetime] | None = None
        self._heard: set[UUID] = set()
        """Announced since the last pass began."""
        self._open: set[UUID] = set()
        """Announced before it, and not stored by a pass yet."""
        self._found: dict[UUID, list[Finding]] = {}

    def begin(self, clock: Callable[[], datetime]) -> None:
        """A pass begins, which finds what was announced so far; what is announced from now on it may have read."""
        with self._lock:
            self._clock = clock
            self._open |= self._heard
            self._heard = set()

    def hear(self, wgs: Iterable[UUID]) -> None:
        """Changes of the workgroups `wgs` are announced now, also those found before whose time is not over. One whose
        time is over stays for the next pass to log, so a request logs nothing."""
        with self._lock:
            for wg in wgs:
                self._heard.add(wg)
                before = self._found.pop(wg, None)
                if before and self._clock is not None:
                    now = self._clock()
                    over = [finding for finding in before if finding.over(now)]
                    if over:
                        self._found[wg] = over

    def judge(self, found: Mapping[UUID, int], left: set[UUID] | None) -> tuple[list[Finding], list[Finding]]:
        """A pass ends: it stored `found`, by workgroup the links whose new reason a decision says, and left the
        workgroups `left` to the next one, every one with None. The findings to log now, which are forgotten here: those
        whose time is over, and the oldest of the others beyond `UNANNOUNCED_MAX`."""
        with self._lock:
            announced = self._open | self._heard
            if left is not None:
                self._open &= left
            if self._clock is None:  # no pass of this process began yet
                return [], []
            now = self._clock()
            for wg, links in found.items():
                if wg not in announced:
                    self._found.setdefault(wg, []).append(Finding(wg, links, now))
            known = sorted((each for some in self._found.values() for each in some), key=lambda each: each.since)
            over = [finding for finding in known if finding.over(now)]
            waiting = [finding for finding in known if not finding.over(now)]
            beyond = max(len(waiting) - UNANNOUNCED_MAX, 0)
            self._found = {}
            for finding in waiting[beyond:]:
                self._found.setdefault(finding.wg, []).append(finding)
        return over, waiting[:beyond]


UNANNOUNCED = Unannounced()


def _log_lost(found: Mapping[UUID, int], left: set[UUID] | None) -> None:
    """Log what the event path lost, one line per finding (`Unannounced.judge`), without a lock."""
    over, beyond = UNANNOUNCED.judge(found, left)
    for findings, why in ((over, "in time"), (beyond, "yet, and no more of them can wait for one")):
        for finding in findings:
            LOG.warning(
                "metric %s wg=%s links=%d: a pass stored the reason of a decision no wake announced %s,"
                " the event path lost it",
                LOST_METRIC,
                finding.wg,
                finding.links,
                why,
            )


def _afterwards(pool: Any, wg: UUID, keys: Iterable[Key], work: Callable[[Connection], Stored], wait_ms: int) -> None:
    """`work` under `hold` in a transaction of its own, after the commit of the change of the links `keys` it stores; it
    holds no other lock while it waits, and waits for at most `wait_ms`. That change stands whatever happens here: the
    pass woken here works out those of `keys` that `work` does not name as worked out in full, and all of them when the
    lock stays taken or the database fails. When it says that a list or a figure changed, the readers are told after
    its commit (`tell`); what is left is told by that pass. The rows are derived, so the commit does not wait for the
    disk: what a crash loses, the passes after it work out again."""
    left = dict.fromkeys(keys)
    frames = Effects()
    try:
        with transaction(pool) as connection:
            connection.execute(_ALONE, (f"{wait_ms}ms",))
            connection.execute(store.NO_JIT)
            hold(connection, wg)
            stored, changed = work(connection)
            if changed:
                tell(connection, wg, frames)
        frames.flush()
        left = {key: None for key in left if key not in stored}
    except psycopg.errors.LockNotAvailable:
        LOG.info("%s stores a change of workgroup %s: another writer held the lock", JOB, wg)
    except (psycopg.Error, PoolTimeout):
        LOG.exception("%s stores a change of workgroup %s: it could not be stored with it", JOB, wg)
    ASKED.add(wg, left)
    wake()


def held_pulls(connection: Connection, wg: UUID, key: Key) -> list[tuple[UUID, str, int]]:
    """Before a person's link is removed: the pull requests it or a link marked same with it may be while one of them
    is set `off`, for `LEFT_PULLS` after the commit; nothing for a link without one."""
    connection.execute(store.NO_JIT)
    rows = connection.execute(_HELD_PULLS, _params(wg, [key]), prepare=False).fetchall()
    return [(row[0], row[1], row[2]) for row in rows]


def store_later(pool: Any, wg: UUID, keys: Sequence[Key], *, now: datetime, online: int, setting: bool = False) -> None:
    """`renew` for the links `keys` a member's committed request changed (module docstring, "A change of a request"),
    and the pass for those beyond its share; nothing without a link. `setting`: their auto-merge setting changed, so
    that pass works out the other links of their pull requests as well (`SETTINGS`)."""
    if keys:
        if setting:
            SETTINGS.leave(wg, keys)
        _afterwards(pool, wg, keys, functools.partial(_renewed, wg=wg, keys=keys, now=now, online=online), HOLD_WAIT_MS)


def store_report(pool: Any, reported: Mapping[UUID, Mapping[Key, bool]], *, now: datetime, online: int) -> None:
    """Store the outcomes a device's committed report changed (`agent_hub.tasks.completion.report`), by workgroup one
    transaction: each link with whether it has an outcome now. The ends of whole pull requests in one statement each
    with the figures and the totals of the tasks that watched such a link; the pull requests whose links say different
    ones (`_ended_sql` returns a link of each), the links closed beside one that goes on (`_BESIDE`), whose pull request
    has another counted link now, and those reported as open again like a member's change (`renew`), so of more than one
    batch of them the pass it wakes stores the rest. An end stores the state and
    the figures alone, so that pass also works out every ended link `renew` did not: what its row shows, its task and
    its totals. All workgroups share `HOLD_WAIT_MS`: those the time does not reach are left to the pass. An `off` of a
    merged link holds nothing any more, one of a link open again does, so that pass also works out the other links of
    its pull request (`HOLDING`)."""

    def work(connection: Connection, wg: UUID, ended: list[Key], again: list[Key]) -> Stored:
        """Store both kinds; the links worked out in full. A list changed in every case: each of these links has another
        outcome than before, which its row names (`store._link_row`)."""
        whole = list(again)
        if ended:
            params = _params(wg, ended)
            split = connection.execute(_ended_sql(), params, prepare=False).fetchall()
            connection.execute(_LEFT, params, prepare=False)
            beside = connection.execute(_BESIDE, params, prepare=False).fetchall()
            whole = list(dict.fromkeys([*((row[0], row[1]) for row in split + beside), *whole]))
        if whole:
            return renew(connection, wg, whole, now=now, online=online), True
        figures(connection, wg)
        return set(), True

    until = time.monotonic() + HOLD_WAIT_MS / 1000
    late = False
    for wg, links in reported.items():
        HOLDING.leave(wg, links)
        left = round((until - time.monotonic()) * 1000)
        if left <= 0:  # and no wait of 0 ms, which PostgreSQL takes for one without an end
            LOG.info("%s stores what a report changed in workgroup %s: the report's time is over", JOB, wg)
            ASKED.add(wg, links)
            late = True
            continue
        ended, again = ([key for key, end in links.items() if end is kind] for kind in (True, False))
        _afterwards(pool, wg, links, functools.partial(work, wg=wg, ended=ended, again=again), left)
    if late:
        wake()


def refresh(
    connection: Connection,
    wg: UUID,
    keys: Sequence[Key],
    now: datetime,
    online: int,
    *,
    news: News | None = None,
    marked: list[Key] | None = None,
) -> tuple[int, dict[Key, str]]:
    """Work out the links `keys` of a workgroup with every link of their pull requests and write what changed with the
    workgroup's figures, `CHUNK` links at a time: the number of changed rows, and the links to settle. A pull request
    whose links changed since the batches were planned is asked of the next pass. The caller has no transaction open.
    `news` gets the workgroup once a stored row shows another reason of its auto-merge (`_keep`). The links whose stored
    row says `fork` from now on are added to `marked`."""
    groups: list[Group] = []
    ends: dict[Key, str] = {}
    changed = 0
    with connection.transaction():
        connection.execute(store.NO_JIT)
        batches = list(_batches(connection, wg, keys, PASS_BATCH))
    for batch in batches:
        with connection.transaction():
            # one snapshot: what a row shows, what it is filtered by and its state are of one moment
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            connection.execute(store.NO_JIT)
            whole = _complete(connection, wg, batch)
            members = [key for links in whole for key in links]
            some, ended = _work_out(connection, wg, members, now, online) if whole else ([], {})
        ASKED.leave(wg, (key for links in batch if links not in whole for key in links))
        groups += some
        ends.update(ended)
        if sum(len(group) for group in groups) >= CHUNK:
            changed += _write(connection, wg, groups, news, marked)
            groups = []
    if groups:
        changed += _write(connection, wg, groups, news, marked)
    if not changed:
        frames = Effects()
        with connection.transaction():
            connection.execute(_DERIVED)
            hold(connection, wg)
            if figures(connection, wg):
                tell(connection, wg, frames)
        frames.flush()
    return changed, ends


def _still_ended(connection: Connection, wg: UUID, ends: Mapping[Key, str]) -> dict[Key, str]:
    """Those of `ends` whose pull request ends the same way under the locks this takes for the caller's transaction:
    every link of the pull request, its names and its watch rows, in that order and each in key order without waiting
    (`pulls.linked`, "Locks"). A pull request of which a row is held by someone else, or that has a link more since, is
    left to the next pass."""
    members = [key for links in _groups(connection, wg, list(ends), BATCH).values() for key in links]
    params = _params(wg, members)
    free, named, watched = (
        {(row[0], row[1]) for row in connection.execute(_LOCK.format(table=table), params, prepare=False).fetchall()}
        for table in ("pr_link", "pr_link_pull", "pr_link_watch")
    )
    now_members = [key for links in _groups(connection, wg, list(ends), BATCH).values() for key in links]
    found: dict[Key, str] = {}
    for links in _facts(connection, wg, now_members):
        if any(
            link.key not in free
            or (link.named and link.key not in named)
            or (link.watch is not None and link.key not in watched)
            for link in links
        ):
            continue
        found |= {key: reason for key, reason in _ends(links).items() if ends.get(key) == reason}
    return found


def settle(connection: Connection, wg: UUID, ends: dict[Key, str], now: datetime) -> list[Key]:
    """Store the end of closed tasks' links on their watch rows (module docstring, "Settling"); the links written. These
    rows are not derived, so its commits wait for the disk, unlike those of `_DERIVED`."""
    keys = sorted(ends)
    done: list[Key] = []
    for start in range(0, len(keys), BATCH):
        with connection.transaction():
            connection.execute(store.NO_JIT)
            still = _still_ended(connection, wg, {key: ends[key] for key in keys[start : start + BATCH]})
            if still:
                params = {**_params(wg, list(still)), "states": list(still.values()), "now": now}
                written = connection.execute(_settle_sql(), params, prepare=False).fetchall()
                done += [(row[0], row[1]) for row in written]
    return done


def _still_marked(connection: Connection, wg: UUID, keys: Sequence[Key]) -> list[Key]:
    """Those of `keys` (`MARKED`) whose stored row says `fork`. The request that stored it may not have ended yet: it
    has `hold` until then, so this waits for it, and a mark it took back with its transaction is none."""
    with connection.transaction():
        hold(connection, wg)
        found = connection.execute(_KEPT, _params(wg, keys), prepare=False).fetchall()
    return [(row[0], row[1]) for row in found if "fork" in (row[3] or {})]


def _by_workgroup(rows: Sequence[tuple[Any, ...]]) -> dict[UUID, list[Key]]:
    found: dict[UUID, list[Key]] = {}
    for row in rows:
        found.setdefault(row[0], []).append((row[1], row[2]))
    return found


def _moved() -> bool:
    """Whether a pull request moved since the last call (`MOVED`)."""
    found = MOVED.is_set()
    MOVED.clear()
    return found


def _leave(tell: set[tuple[UUID, UUID]], *, moved: bool) -> None:
    """Leave to the next pass what this one could not do: the workgroups of `TELL`, with `moved` the mark `MOVED`."""
    TELL.add(tell)
    if moved:
        MOVED.set()


class LinkStates:
    """The job `contexts.link_states` (module docstring); it remembers where its walk stopped, and the obligations it
    worked out."""

    def __init__(self) -> None:
        self._after: tuple[UUID, int, str] | None = None
        self._walked: datetime | None = None
        """When a pass last went on with the walk (`WALK_SECONDS`)."""
        self._owed: dict[UUID, dict[Key, str]] = {}
        """The open obligations (`_OWED`) each workgroup's last pass that ended well worked out; forgotten by the
        pass a change begins that names no link (`UNNAMED`) and at each walk, so a change that begins no pass shows
        after about `WALK_SECONDS`."""
        self._missed = 0
        """The runs in a row another process kept the lock from, with work of this process waiting."""

    def _again(self) -> None:
        """The run got no lock: no other process knows what a change of this one left to it (`SETTINGS`, `HOLDING`,
        `LEFT_PULLS`, `ASKED`, `MARKED`, `TELL`, `MOVED`, `UNNAMED`), and no event comes when the lock is free, so the
        next run comes soon (`MISSED`). The other process may have read the links before that change."""
        waits = (SETTINGS, HOLDING, LEFT_PULLS, ASKED, MARKED, TELL)
        if MOVED.is_set() or UNNAMED.is_set() or any(each.waiting() for each in waits):
            next_pass(JOB, MISSED[min(self._missed, len(MISSED) - 1)])
            self._missed += 1

    def _begin(self) -> None:
        """The run got the lock. When something changed that names no link (`UNNAMED`), the obligations are forgotten
        before the reads of the pass: a pass that fails has forgotten them too, and a change after this is the next
        pass's."""
        self._missed = 0
        if UNNAMED.is_set():
            UNNAMED.clear()
            self._owed.clear()

    def __call__(self, context: Any) -> int:
        """One pass; the number of changed rows."""
        now, changed = context.clock(), 0
        with context.pool.connection() as connection:
            locked = connection.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
            connection.commit()
            if not locked[0]:
                _log_lost({}, None)  # what an earlier pass found does not wait for the lock
                self._again()
                return 0
            self._begin()
            UNANNOUNCED.begin(context.clock)
            # before the reads: a reason stored after them is the next pass's to tell, a move after them its to look at
            tell, moved = TELL.take(), _moved()
            decided: dict[UUID, int] = {}
            left: set[UUID] | None = None  # a pass that fails as a whole leaves every workgroup to the next one
            try:
                back = self._retake(connection)
                walked = self._ended(connection, walk=self._walks(now))
                connection.execute(_GONE)
                connection.commit()
                found = connection.execute(_WGS, (NOBODY,)).fetchall()
                connection.commit()
                peers = self._peers(connection)
                asked = ASKED.take()  # after the statements above: what they fail with leaves the links asked for
                for wg, keys in peers.items():
                    asked[wg] = list(dict.fromkeys(asked.get(wg, []) + keys))
                told = MARKED.take()
                failed: set[UUID] = set()
                for wg in dict.fromkeys([*asked, *told, *(row[0] for row in found), *walked]):
                    besides, marks = asked.get(wg, []) + walked.get(wg, []), told.get(wg, [])
                    try:
                        changed += self._workgroup(
                            context, connection, wg, besides, now, tell=tell, decided=decided, marks=marks
                        )
                    except Exception:
                        connection.rollback()
                        failed.add(wg)
                        ASKED.leave(wg, asked.get(wg, []))
                        MARKED.leave(wg, marks)  # with those this pass stored itself
                        LOG.exception("%s workgroup %s failed", JOB, wg)
                if back:
                    self._frames(context, back, now)
                failed |= ASKED.waiting()  # also those with a link this pass left to the next one
                left = failed
                pull_frames.send({org for org, wg in tell if wg not in failed})
                tell = {(org, wg) for org, wg in tell if wg in failed}
            finally:
                # those of a pass or of a workgroup that failed; no wake: the next pass is soon enough
                _leave(tell, moved=moved and left is None)
                try:
                    connection.rollback()
                    advisory.unlock(connection, "SELECT pg_advisory_unlock(%s)", (LOCK_KEY,), key=LOCK_KEY, owner=JOB)
                finally:
                    _log_lost(decided, left)
        return changed

    def _retake(self, connection: Connection) -> dict[UUID, list[Key]]:
        """Take back what renames left (module docstring, "What a rename left") and ask this pass for the links; those
        taken back, by workgroup."""
        from agent_hub.pulls import linked  # noqa: PLC0415 - the pulls area imports this one

        ends = linked.LEFT.take()
        if not ends:
            return {}
        try:
            with connection.transaction():
                connection.execute(store.NO_JIT)
                taken, left = linked.take_back(connection, ends)
        except psycopg.Error:
            LOG.exception("%s takes back the ends a rename left: failed", JOB)
            taken, left = [], ends
        linked.LEFT.add(left)
        back = _by_workgroup([end.link for end in taken])
        for wg, keys in back.items():
            ASKED.leave(wg, keys)
        return back

    def _peers(self, connection: Connection) -> dict[UUID, list[Key]]:
        """Every link of the pull requests of the links whose setting changed (`SETTINGS`), of those whose change may
        begin or end the hold of an `off` (`HOLDING`) and of the pull requests links are no more (`LEFT_PULLS`), by
        workgroup; what a statement that fails was asked for is left to the next pass."""
        found: dict[UUID, dict[Key, None]] = {}

        def look(statement: str, params: Mapping[str, Any], what: str) -> bool:
            try:
                with connection.transaction():
                    connection.execute(store.NO_JIT)
                    rows = connection.execute(statement, params, prepare=False).fetchall()
            except psycopg.Error:
                LOG.exception("%s looks for the links %s: failed", JOB, what)
                return False
            for each, links in _by_workgroup(rows).items():
                found.setdefault(each, {}).update(dict.fromkeys(links))
            return True

        for asked, statement in ((SETTINGS, _PEERS), (HOLDING, _PEERS_OFF)):
            for wg, keys in asked.take().items():
                for start in range(0, len(keys), BATCH):
                    some = keys[start : start + BATCH]
                    if not look(statement, _params(wg, some), f"a setting of workgroup {wg} holds"):
                        asked.leave(wg, some)
        pulls = LEFT_PULLS.take()
        for start in range(0, len(pulls), BATCH):
            left = pulls[start : start + BATCH]
            orgs, repos, numbers = (list(column) for column in zip(*left, strict=True))
            params = {"orgs": orgs, "repos": repos, "numbers": numbers}
            if not look(_LEFT_PEERS, params, f"of {len(left)} pull requests a link was"):
                LEFT_PULLS.leave(left)
        return {wg: list(links) for wg, links in found.items()}

    def _frames(self, context: Any, links: Mapping[UUID, Sequence[Key]], now: datetime, *, fork: bool = False) -> None:
        """The frames of `links`, once the lists hold what they say (as those of `pulls.linked.named_by_member`): of
        those whose end `_retake` took back, and with `fork` of those whose row says that the pull request is from a
        fork, so an open page shows it without reading the list again. The marks are read under `hold`, which lasts
        until the frames are sent: a request that takes a mark off its row comes before the read or after the frame."""
        frames = Effects()
        with transaction(context.pool) as reading:
            orgs = dict(reading.execute("SELECT id, org_id FROM hub.wg WHERE id = ANY(%s)", (list(links),)).fetchall())
            for wg, org in orgs.items():
                keys = _still_marked(reading, wg, links[wg]) if fork else list(links[wg])
                shown = watch.untold(reading, wg, keys, now=now, online_seconds=context.config.device_online_seconds)
                watch.link_frames(reading, frames, org, wg, keys, now=now, shown=shown, fork=fork)
            if fork:
                frames.flush()  # nothing was written here, so the frames need no commit before them
        frames.flush()

    def _workgroup(
        self,
        context: Any,
        connection: Connection,
        wg: UUID,
        besides: list[Key],
        now: datetime,
        *,
        tell: set[tuple[UUID, UUID]],
        decided: dict[UUID, int],
        marks: list[Key],
    ) -> int:
        """A pass over the workgroup's links that go on and the links `besides`; the number of changed rows. None for a
        workgroup that is gone: nobody reads its links, and its figures stay deleted (`_GONE`). `tell` gets it with its
        organization once a row it stored shows another reason, also when it fails after that, and `decided` gets it
        with the links whose reason a decision says (`News`). `marks`: the links whose mark `fork` a request stored
        (`MARKED`); this adds those it stores itself and empties the list once their frames are sent, so after a failure
        it holds the ones whose frame is still due."""
        found = connection.execute("SELECT org_id FROM hub.wg WHERE id = %s", (wg,)).fetchone()
        if found is None:
            connection.commit()
            return 0
        news: News = {}
        try:
            return self._pass(context, connection, wg, besides, now, news=news, marks=marks)
        finally:
            tell |= {(found[0], each) for each in news}
            decided |= {each: links for each, links in news.items() if links}

    def _pass(
        self,
        context: Any,
        connection: Connection,
        wg: UUID,
        besides: list[Key],
        now: datetime,
        *,
        news: News,
        marks: list[Key],
    ) -> int:
        """`_workgroup` for one that stands, with its `marks`; `news` as `refresh`."""
        stored = connection.execute(_LIVE, {"wg": wg}).fetchall()
        owed = {(row[0], row[1]): str(row[2]) for row in connection.execute(_OWED, {"wg": wg}).fetchall()}
        connection.commit()
        known = self._owed.pop(wg, {})  # kept again below: a pass that fails leaves all of them to the next one
        # an ended link whose obligation is not open any more was stored with it, so it is worked out without it
        live = [(epoch, tag) for epoch, tag, goes_on in stored if goes_on or (epoch, tag) not in owed]
        live += [key for key, steps in owed.items() if known.get(key) != steps]
        online = context.config.device_online_seconds
        looked = list(dict.fromkeys(live + besides))
        changed, ends = refresh(connection, wg, looked, now, online, news=news, marked=marks)
        if marks:  # after the refresh, which may have taken a mark off its row
            self._frames(context, {wg: list(dict.fromkeys(marks))}, now, fork=True)
            marks.clear()
        settled = settle(connection, wg, ends, now) if ends else []
        if settled:
            # an ended row shows the end its watch row says now
            refresh(connection, wg, settled, now, online, news=news)
            LOG.info("%s settled=%d", JOB, len(settled))
            frames = Effects()
            with transaction(context.pool) as reading:
                org = store.org_of(reading, wg)
                watch.reader_frames(reading, [(org, str(wg), *key) for key in settled], now=now, effects=frames)
            frames.flush()
        self._owed[wg] = owed
        return changed

    def _walks(self, now: datetime) -> bool:
        """Whether the pass that begins at `now` goes on with the walk; it then counts as the last one that did, and it
        works out every link that owes an obligation, whatever changed it without naming it (`_owed`)."""
        if self._walked is not None and timedelta(0) <= now - self._walked < timedelta(seconds=WALK_SECONDS):
            return False
        self._walked = now
        self._owed.clear()
        return True

    def _ended(self, connection: Connection, *, walk: bool = True) -> dict[UUID, list[Key]]:
        """The links opened again and, with `walk`, the next ones of the walk, by workgroup."""
        opened = connection.execute(_REOPENED, {"most": WALK}, prepare=False).fetchall()
        if not walk:
            connection.commit()
            return _by_workgroup(opened)
        after = self._after or (None, None, None)
        params = {"after": after[0], "epoch": after[1], "tag": after[2], "most": WALK}
        found = connection.execute(_NEXT, params, prepare=False).fetchall()
        connection.commit()
        self._after = tuple(found[-1]) if len(found) == WALK else None
        return _by_workgroup(opened + found)


# --- the first fill --------------------------------------------------------------------------------------------------


def _unfilled(connection: Connection) -> set[tuple[UUID, int, str]]:
    """Every link without a worked out row (module docstring, "The first fill"), read in pages."""
    found: set[tuple[UUID, int, str]] = set()
    after: tuple[Any, ...] = (None, None, None)
    while True:
        params = {"after": after[0], "epoch": after[1], "tag": after[2], "most": PAGE}
        rows = connection.execute(_UNFILLED, params, prepare=False).fetchall()
        connection.commit()
        found |= {(row[0], row[1], row[2]) for row in rows if row[3]}
        if len(rows) < PAGE:
            return found
        after = rows[-1]


def _wait_for_lock(connection: Connection) -> None:
    ends = time.monotonic() + LOCK_WAIT
    while True:
        locked = connection.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()
        connection.commit()
        if locked is not None and locked[0]:
            return
        if time.monotonic() >= ends:
            raise RuntimeError(f"{FILL_JOB}: another process held the lock for {LOCK_WAIT:.0f} s")
        time.sleep(LOCK_POLL)


def _fill(connection: Connection, wg: UUID, keys: Sequence[Key], now: datetime, online: int) -> None:
    for start in range(0, len(keys), CHUNK):
        with connection.transaction():
            connection.execute(_DERIVED)
            connection.execute(_MAKE, _params(wg, keys[start : start + CHUNK]), prepare=False)
    refresh(connection, wg, keys, now, online)


def fill(context: Any) -> int:
    """The job `contexts.link_states_fill` (module docstring, "The first fill"): the number of links filled. It raises
    when a link of its first look stays unfilled, or when it does not get the lock."""
    now, online = context.clock(), context.config.device_online_seconds
    with context.pool.connection() as connection:
        if not _unfilled(connection):
            return 0
        _wait_for_lock(connection)
        try:
            first = left = _unfilled(connection)  # another process may have filled them while this one waited
            for turn in range(FILL_ROUNDS):
                if turn and left:
                    time.sleep(FILL_PAUSE)
                for wg, keys in _by_workgroup(sorted(left)).items():
                    try:
                        _fill(connection, wg, keys, now, online)
                    except Exception:
                        connection.rollback()
                        LOG.exception("%s workgroup %s failed", FILL_JOB, wg)
                left = left & _unfilled(connection)  # links made since are the regular pass's
                if not left:
                    LOG.info("%s filled=%d", FILL_JOB, len(first))
                    return len(first)
            raise RuntimeError(f"{FILL_JOB}: {len(left)} links stayed without a state")
        finally:
            connection.rollback()
            advisory.unlock(connection, "SELECT pg_advisory_unlock(%s)", (LOCK_KEY,), key=LOCK_KEY, owner=FILL_JOB)


def wake() -> None:
    """Begin the next pass now, after the commit of a change of a link or of its pull request. The caller names no link,
    so that pass also works out every ended one that owes an obligation (`UNNAMED`)."""
    UNNAMED.set()
    wake_job(JOB)


def wake_named() -> None:
    """`wake` for a caller that named each ended link its change shows on (`ASKED`): the other ended ones stay out of
    that pass. Only for the changes that come many times a minute - a decision of the auto-merge, a task that takes part
    in a pull request and a device's report of its watches; every other one is a `wake`, which needs no such care."""
    wake_job(JOB)


def wake_moved() -> None:
    """`wake` after the commit of an opening, an end or a task's title of a pull request. The pass finds its links by
    what the hub stored, so they are named to nobody, and a run without the lock comes again soon for them
    (`MOVED`)."""
    MOVED.set()
    wake()


def wake_to_tell(told: Iterable[tuple[UUID, UUID]], links: Iterable[tuple[UUID, Key]] | None = None) -> None:
    """`wake` after a change the hub made without a request: the pass sends the frame `pulls` of the organizations of
    `told` once the rows of the workgroup named with each are stored (module docstring, "What the pages are told").
    `links`: every link the change shows on, each with its workgroup, when the caller knows them (`wake_named`)."""
    pages = set(told)
    TELL.add(pages)
    UNANNOUNCED.hear(wg for _org, wg in pages)
    if links is None:
        wake()
        return
    for wg, key in links:
        ASKED.leave(wg, [key])
    wake_named()
