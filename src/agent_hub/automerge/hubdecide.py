"""The hub decides a finished link itself (ADR-695 section 10 point 9, the owner's words of 2026-12-22: "ich will das
agent die offenen pr selber merged").

Before, auto-merge was decided only inside a device's report (`POST /v1/device/pr-watch`,
`agent_hub.contexts.watch.report`): the device of the task's newest main session reports once per tick of its keeper
(two minutes after the previous one ended), so a finished pull request waited up to two minutes after its facts were
fresh, and for ever without such a device.
Now the hub also decides a link whose pull request may be finished by its own records, without a device:

- **When** (`decide_finished`): right after a facts build that finds the pull request finished (`hubfacts.build_due`,
  `finished_of`), after every build of the job `pulls.ready` (`hubfacts.build_told`, ADR-2939), and in a short sweep
  (`SWEEP_SECONDS`, the job `automerge.hub_decide`), only while the hub hands attempts to its merge
  executor (`merging.policy.hands_over`; otherwise nothing is read).
- **Which links** (`_FINISHED_PULLS`, then `_LINKS_OF`): a link without an outcome, without a live attempt (no state,
  `waiting`, or `merging` with an attempt handed to the executor whose request ended, `_ENDED_ATTEMPT`: the executor's
  end is taken without a device's report, also when it refused a head that was pushed over meanwhile; or `stopped` at
  an older head), of an open
  pull request that is no draft and may be finished by the reader's rows
  (`hubfacts.FINISHED`: Review 1 and Review 2 of exactly its head without a defect, no failed check), in a listed,
  coordinated repository, whose kept facts are of that head, without a failure, at most `hubfacts.MAX_AGE_S` old and
  built after the reader's newest change, and which comes from an admin, lies where an admin's merge order is open or
  has an admin's release of its rules documents (`BY_ADMIN`), so the pull requests a person merges take no place of the
  others. This only chooses what to decide: the decision itself is the report's.
- **The same decision** (`_decide_one`): one transaction per link with the report's locks in the report's order - a
  key share of the link's row, then the audit lock (`agent_hub.contexts.watch._lock`), then the link's state `FOR
  UPDATE` (`store.prefetch`) - and the report's `store.decide` with no attempt reported: the same conditions, merge
  orders, settings (`off` wins), classes, workgroup switch, freeze and hand-over to the merge executor. Nothing is
  easier to merge, and the default rules of the workgroup and a person's merge orders stay two separate levels
  (`orders.COVERING`). Never two orders for one head: the audit lock serializes this decision with every report, and
  `decide` orders nothing for a link in `merging`; the executor's queue keeps one live request per pull request.
- **Only an order is kept**: the hub keeps the decision only when it handed an attempt to the executor and carries
  nothing a device must carry out or say - no Ready, no start of the light checks, no notice (`_ordered_only`) -, or
  when it took the outcome of the executor's request and carries nothing else a device must carry out
  (`_outcome_only`: the notice of that outcome is no reason to leave the outcome to a device - the decision keeps it
  with the link's state, `store.State.untold`, the link stays assigned, and the device's next report hands it to the
  session once, `store._handed_tell`; an order on new facts may follow it in the same decision), but only the outcome
  of an attempt the state locked for the decision shows handed over before (`_handed_before`). A decision whose order
  never reached the executor (the hub's queue refused it, `_unhanded_order`) is rolled back whatever else it took, so
  the pass counts no refusal of its own queue and stops no link for it. A refusal keeps its facts and `MAX_REFUSALS`
  of one head stop the link (`store._against_head`; a refusal for the missing permission `workflows` counts nothing
  and, where the hub watches the grant, waits for a newer verification instead, `automerge.granted`), so the same
  head is never ordered again in a loop, and a `stopped` link stays stopped for that head until a person sets it again
  (ADR-695 section 7); a new head is decided anew (`store.Link.moved`).
  Any other decision is rolled back to its savepoint, so the device's next report decides it as before and nothing it
  alone delivers is marked delivered. Only why the link waits is stored afterwards in the same transaction, with an
  audit row when the head has none of that reason yet (`store.name_wait`, ADR-695 addendum of 2026-12-31): its page
  names what holds it without a device's report. The links of a pull request no pass selects are named after a
  build that changed it (`name_waits`). A draft's Ready is decided in the device's report as well: since WP-29b (#1939)
  the hub writes it itself there (`store._readied`, its `ready` intent of the mode `hub`) and the report tells the
  task, while this pass keeps no Ready (its intent is rolled back with the decision) - but while the switch
  `hub_self_merge` is on (`agent_hub.automerge.selfmerge`): then the pass also takes the finished drafts
  (`_FINISHED_DRAFTS`) and the pull requests whose Review 2 follows the merge (`_REVIEWED_ONCE`), and keeps the hub's
  Ready of a draft (`_readied_only`), so a finished draft needs no device's report, nor does the next attempt after a
  hub Ready that ended without the write (`store._ready_failed`, at most `readying.MAX_ATTEMPTS` per head). A pull
  request whose links a pass decided without an order waits on the same build of its facts for `TRIED_SECONDS`
  (`WAITING`); a build that names it decides it at once, also when it kept the facts of the build before
  (`hubfacts._carry`, ADR-3487). A Ready or a notice about it that is rolled back leaves no audit row, so the hub's log
  names it (`_dropped`).
- **Finding and order are two things** (Review 2 of #4209 at 75dffb98): the windows of the statements only find the
  hub's finished pull requests and always move on, whatever a pass decides (`_scan`, `_FINISHED_AFTER`); which one is
  decided next says one waiting list in memory, an entry per finished pull request with the time it is due
  (`WAITING`, `Waiting`). One never decided, woken, whose live attempt ended (`_asked_live`) or not finished by its
  pass is due now; one decided and still waiting is due again after `TRIED_SECONDS`. Each pass takes first the newest
  build, due now before due again, and then the longest due: those due now in the order they became due, then those
  due again (`_taken`, Review 2 of #4209 at ac436270). So a pull request that turns ready with the newest build is
  decided in the first sweeps whatever else waits, and nothing starves. `_FINISHED_AFTER` names the scenes that
  prove it.
- **Decided again at once** (`again`): a write that may let a waiting link pass without a new build of its facts - a
  freeze ended, a person's setting of a link (also the end of a wait for a person), the workgroup switch, a merge
  order made or ended, a merge rule saved, an earlier pull request of the repository that is no longer open
  (`agent_hub.pulls.handoff`), and the reader that reads a repository again after a hold, a read error or a failed
  read, which had made every kept fact undecidable (`hubfacts.current`, `agent_hub.pulls.reader`) - makes the waiting
  pull requests it concerns due now after its commit and wakes the job
  `automerge.hub_decide` (`JOB`, wakeable), so the next sweep decides them instead of after `TRIED_SECONDS`. A build
  whose own pass ended at a lock or with an error wakes it as well (`decide_finished`), so `TRIED_SECONDS` only spaces
  out decisions on inputs that did not change. The hub
  runs as one process (runbooks/hub-operation.md), so the writer and the job share `WAITING` and the wake
  (`agent_hub.jobs.wake`); the sweep's period stays the safety net.
- **Bounds**: each statement of the pull requests - one while the switch `hub_self_merge` is off, three while it is on
  (`_FINISHED_PULLS`, `_FINISHED_DRAFTS`, `_REVIEWED_ONCE`) - walks at most `FINISHED_WINDOW_LIMIT` keys of its partial
  index after its cursor per call, whatever of them qualifies, and at most `WINDOWS_PER_SWEEP` calls per sweep; a pass
  asks at most `LIVE_LIMIT` live attempts whether they ended, takes at most `SCAN_LIMIT` due pull requests of
  `WAITING` and reads them by name, then at most `SCAN_LIMIT` links of them - of each pull request its
  `ROWS_PER_PULL` newest task links - in the order of the list (`_LINKS_OF`), decides at most `DECIDE_PER_PASS` and
  tries at most `HAND_OVERS_PER_PASS` hand-overs, those the queue refused included (the hub's own bound in place of a
  report's `store.HAND_OVERS_PER_REPORT`). `WAITING` holds at most `WAITING_MAX` entries. Each link's transaction holds
  the audit lock only for its own decision, and takes it without waiting: while another transaction holds it the pass
  ends and the next one goes on (`AuditHeld`) - but a lock at the first place of a sweep, the newest build, sets that
  pull request aside and the pass goes on with the longest due, which also has at least one of its hand-overs (Review 2
  of #4320, `decide_finished`).
- **Audit**: the rows `pr.auto_merge` of such a decision name the actor `hub`, no device and no session.
- **Without a link** (the owner's decision of 2026-12-28, `agent_hub.automerge.unlinked`): after the links, each pass
  also takes the finished pull requests of a person whose pull requests the hub merges at once that no link auto-merge
  would take decides and whose head needs a request (`_UNLINKED_PULLS`, and while the switch `hub_self_merge` is on
  `_UNLINKED_DRAFTS` and `_UNLINKED_REVIEWED`), and decides them with the same facts and conditions in the
  organization's default workgroup (`unlinked.head_asked`); what that path decided without an order on the same build
  is left out before the limit (`unlinked.LEFT`). Each of those statements reads a window after its cursor, in the
  order of the keys, which never passes a pull request of that path the pass did not go through (`_UNLINKED_AFTER`).
"""

from __future__ import annotations

import heapq
import itertools
import logging
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any, LiteralString, NamedTuple
from uuid import UUID

import psycopg
from psycopg_pool import PoolTimeout

from agent_hub.audit.chain import AuditHeld, try_audit_lock
from agent_hub.automerge import (
    asked,
    heads,
    hubfacts,
    mergerules,
    metrics,
    owners,
    rulesrelease,
    selfmerge,
    store,
    unlinked,
)
from agent_hub.coordinator import noted
from agent_hub.jobs import wake
from agent_hub.merging import policy as merging_policy
from agent_hub.merging import resume
from agent_hub.merging.requests import EXECUTE_JOB, HEAD_MOVED
from agent_hub.notifications import constraints as constraints_alarm
from agent_hub.pulls.told import JOB as FACTS_JOB
from agent_hub.pulls.told import TOLD

LOG = logging.getLogger("agent_hub.automerge")
Connection = psycopg.Connection[Any]
Key = store.Key

SWEEP_SECONDS = 5.0
"""The period of the job `automerge.hub_decide` (`agent_hub.automerge.jobs`)."""
SCAN_LIMIT = 40
"""The most due pull requests a pass takes from the waiting list (`WAITING`, `_due`) and reads by name, and the most
links it reads of them (`_LINKS_OF`)."""
ROWS_PER_PULL = 10
"""The newest task links of a pull request `_LINKS_OF` reads (`core_pull_task_pull`): they name the links of the
sessions that work on it now, and the executor keeps one live request per pull request whichever link orders it, so a
pull request's older links are never needed and its history never makes the statement slower."""
DECIDE_PER_PASS = 20
"""The most links one pass decides (one transaction each)."""
HAND_OVERS_PER_PASS = 10
"""The most hand-overs to the merge executor one pass tries, in place of a report's `store.HAND_OVERS_PER_REPORT`: a try
counts whether the executor's queue takes or refuses it (`store.decide`). The first place of a sweep, the newest build
(`_taken`), tries at most one less while anything else was taken, so one try is always left for the longest due."""
TRIED_SECONDS = 60.0
"""How long a finished pull request whose links a pass decided without an order waits on the same build of its facts
before it is due again (`Waiting.until`): what held it may pass without a new build; the writes of the hub that let it
pass end the wait at once (`again`: a freeze ended, a person's setting or new merge order, the workgroup switch, a merge
rule, an earlier pull request closed), so this time is only the safety net for a condition no such write announces - a
busy pull request, another live request -, well within the two minutes the pull request should take from finished to
merged; a build that ended decides it at once (`decide_finished` with `pulls`), and a newer build the windows find
makes it due at once (`_enter`)."""
Pull = tuple[UUID, int]


class Waiting(NamedTuple):
    """The entry of a finished pull request of the hub in the waiting list (`WAITING`).

    State rules of an entry (Review 2 of #4320): who may write what, by which mark. Passes overlap - the sweep, the
    pass of each build (`hubfacts.build_due`, `hubfacts.build_told`) - and each settles what it read in its snapshot
    after it decided (`_settle`), so an older read may settle after a newer one.

    1. A mark (`_mark`) is a turn a pass takes before its snapshot begins, after every commit it must see: a build's
       own pass takes it after the build's commit. A pass that hands an attempt over takes a turn after the hand-over's
       commit for it. So what an entry's mark stands for was committed before the snapshot of every pass whose mark is
       higher.
    2. `settled` is the highest mark of a pass that settled the entry (or of a build's own pass, rule 7), `seen` the
       highest mark of a read that found it finished. A pass with the mark m writes the entry - settles it or caches
       skipped links - only while `settled` is at most m and the entry's build is not newer than the one the pass read;
       it then writes m. It removes the entry, read no longer finished, only while `seen` is at most m. Otherwise the
       entry holds a newer read, and the pass leaves it as it is. Every pass that read it finished raises `seen` to its
       mark.
    3. What a pass wrote to the database itself it writes whatever the entry holds: one it handed an attempt of is
       asked in turn (`live`) on the newer of both builds, with the turn `_settle` takes after the hand-over's commit;
       one of which it took an attempt's outcome and ordered nothing is, only where rule 2 leaves the entry to a newer
       read, due now on the newer build when it was not due, its mark kept (elsewhere rule 2 settles it).
    4. A pass that reached no link of a due entry leaves it as it was - its place, due now or due again, its mark -
       unless it read a newer build or it is a build's own pass, whose build may carry facts under the same build time
       (`hubfacts._carry`): that pass takes its build as `_enter` takes a newer one and writes its mark.
    5. Skipped links (`decided`) are written only under rule 2, with the build and generation that pass read; rule 3
       writes none. A newer build, another generation or a build's own pass (rule 7) voids them.
    6. The other writers: `_undecided` makes a waiting entry due now after an error ended the pass of its build, whose
       mark it takes first (rule 7); `_enter` raises `seen` to its pass's mark and otherwise only raises the build (a
       waiting or due again entry then is due now, a due one keeps its place without skipped links) and never touches a
       live one but for `seen`; `again` makes waiting entries due now and raises the generation, so a pass
       that read before it lets nothing wait; `_asked_live` makes a live entry due now
       when its snapshot shows no live attempt (one handed over after that snapshot is read live again by the next
       pass); `_bounded` drops the entries that would be taken last, whose marks stay (rule 8).
    7. The carry revision: a build's own pass voids the skipped links of its entries and writes its mark into
       `settled` and `seen` when it takes the mark (`_mark`), before its snapshot begins. Its build may carry facts
       under the same build time (`hubfacts._carry` after the hub's Ready), so links decided before it are decided
       again: by rule 2 no pass with a lower mark writes them back, and every pass with a higher mark reads none,
       whether the build's pass settles before or after it.
    8. A pull request without an entry keeps its marks (`_GONE`): the mark of a carry (rule 7), of the pass that
       removed its entry (rule 2) and the marks of an entry `_bounded` dropped. Whoever enters it next - `_enter` or
       `_settle`, the only two that make an entry - starts it with those marks, so rules 2 and 7 hold for it as for an
       entry, whatever order the passes take: a pass with a lower mark enters it due now, without skipped links, and
       its next pass decides it again; a pass with a mark not below them settles it as one without an entry, with its
       own mark, so no older pass lets one it did not reach wait. At most `WAITING_MAX` pull requests keep marks of
       their own; past that the oldest are forgotten into one floor for all (`_GONE_FLOOR`), so a pass below it
       decides again and never skips."""

    built: datetime
    """The build of its facts it was found or decided on."""
    turn: int
    """When it became due (`_TURNS`) - found, woken, its time ended, its attempt ended; a pass that did not go through
    it keeps it - or, for one with a live attempt, when it was last asked: which one is due longest (`_place`)."""
    again: bool = False
    """Decided before and waiting on its build, due again once its time ended: it comes after every one due now
    (`_newest`, `_place`)."""
    until: datetime | None = None
    """When it is due again: `TRIED_SECONDS` after its decision. None: due now - never decided, woken, its live attempt
    ended or not finished by its pass."""
    live: bool = False
    """It holds a live attempt: asked in turn whether the attempt ended (`_asked_live`), due now when it did."""
    wgs: frozenset[str] = frozenset()
    """The workgroups of the links a pass decided of it (`again` with `wg`); none: it had none to decide."""
    decided: frozenset[Key] = frozenset()
    """The links of it the last pass decided on `built` in `generation` while it did not go through it in full (it split
    the pull request at `DECIDE_PER_PASS`, a lock or `HAND_OVERS_PER_PASS` ended it): the next sweep skips them while
    the build and the generation are the same (`_candidates`), so no link is decided twice on the same state (Review 1
    of #4209 at 0d8224c9). A build's own pass (`decide_finished` with `pulls`) voids them with its mark (rule 7),
    skips nothing and starts them anew with what it decided: a build may carry new facts under the same build time
    (`hubfacts._carry` after the hub's Ready, which calls no `again`; Review 1 of #4209 at 229a75d0)."""
    generation: int = -1
    """The generation (`_GENERATION`) of the pass that decided `decided`."""
    settled: int = 0
    """The highest mark written into it (rules 1, 2 and 7): the mark of the pass that last settled it, a turn that pass
    took before its snapshot began - not the turn at which it settled (Review 1 of #4320 at 3eb9e02f) -, or, for one
    that pass handed an attempt of, the turn `_settle` takes after the hand-over's commit (rule 3, Review 1 of #4320 at
    2fed9df8), or the mark of a build's own pass that has not settled yet (rule 7); 0: no pass did. A pass with a lower
    mark leaves it as it is but for rule 3 (Review 1 of #4209 at 0d8224c9 and at ac436270)."""
    seen: int = 0
    """The highest mark of a read that found it finished (rule 2): a pass that read it, whether it reached it or not,
    and the windows that found it (`_enter`); never below `settled`. A pass with a lower mark that reads it no longer
    finished leaves it in the list, so no older read removes what a newer one found (Review 1 of #4320, finding 6)."""


WAITING: dict[Pull, Waiting] = {}
"""The waiting list of this process (module docstring, "Finding and order are two things"): one entry per finished pull
request of the hub that the windows found (`_scan`) or a build decided (`decide_finished` with `pulls`). Memory only, at
most `WAITING_MAX` entries; a restart begins empty and the windows find every pull request again within a round. Read
and changed only under `_WAITING_LOCK`: the job `automerge.hub_decide`, the reader's pass (`hubfacts.build_due`) and the
writers that call `again` run in several threads of the hub (Review 2 of #2083 at aa7aca36)."""
WAITING_MAX = 20_000
"""The most entries of `WAITING` (`tests/platform/fixed_limits.json`), more than the 12,500 finished pull requests of
`test_hubdecide_timing.py`. Past it the entries that would be taken last are dropped (`_bounded`): first those with a
live attempt, the last asked first, then those that wait, the one due last first, then those due again, and the ones due
now of the latest turns - those the same call has just put in - only while no other entry is left to drop. Nothing is
lost: a dropped pull request is still finished and the hub's, so the windows find it again within a round and it comes
back due now (one with a live attempt is then read once and asked in turn again, one that waited is decided once
more). One the windows find while every entry is due is found again and gets a place once a pass lets entries wait or
one leaves, the newest build first; until then it is not decided, as the list keeps no memory of what it left out -
which takes more finished pull requests of the hub than `WAITING_MAX` (`test_hubdecide_progress.py` keeps the list
smaller than its finished pull requests)."""
_GONE: dict[Pull, int] = {}
"""The highest mark of each pull request without an entry in `WAITING` (`Waiting` rule 8), the one written last at the
end; it leaves when an entry is made for the pull request. Memory only, under `_WAITING_LOCK`, at most `WAITING_MAX`."""
_GONE_FLOOR = [0]
"""The highest mark `_GONE` forgot past `WAITING_MAX` pull requests: the mark of every pull request without an entry."""
_TURNS = itertools.count(1)
"""The turns of `Waiting.turn`, taken under `_WAITING_LOCK`."""
_WAITING_LOCK = threading.Lock()
_GENERATION = [0]
"""Raised by every `again` under `_WAITING_LOCK`: a pass reads it before its candidates (`_generation`) and lets none
of them wait once it changed (`_settle`), so a pull request it read before a write is never put to wait after the write
made it due (the lost wake: it would wait `TRIED_SECONDS`)."""
JOB = "automerge.hub_decide"
"""The job of the sweep (`agent_hub.automerge.jobs`), wakeable: `again` begins its next pass at once."""

_ORDERED = (
    "EXISTS (SELECT 1 FROM hub.auto_merge_order ao WHERE ao.ended_at IS NULL AND ao.repo = p.full_name"
    " AND ao.base = p.base)"
)
BY_ADMIN = "(" + owners.ADMIN_OR_OWNER + " OR " + _ORDERED + " OR " + rulesrelease.CORE + ")"
"""The hub may merge the pull request by itself: it comes from an admin or from a person whose pull requests it merges
at once (`agent_hub.automerge.owners`), an admin's merge order is open for its repository and base (whether that
order covers it, the decision says: `orders.COVERING`), or an admin of the repository released its rules documents at
its head (`agent_hub.automerge.rulesrelease`; one range of the unique key of `hub.rules_release`, asked last)."""
FINISHED_WINDOW_LIMIT = 100
"""The most keys one call of a statement of the link path walks (`_FINISHED_PULLS`, `_FINISHED_DRAFTS`,
`_REVIEWED_ONCE`, their window, `_walk`): the next ones of its partial index after the statement's cursor in the order
of the keys (`_FINISHED_AFTER`), whether they have a task link and fresh facts or not, so thousands without either
after the cursor cost a window no more than any other (Review 1 of #4209). Read from all fresh finished pull requests
at once and sorted by their build, the statements took 110.1 to 142.3 ms in the measuring run of #4109
(tr-39fb5ca24523, 12,500 finished pull requests, cause cpu): the read, the sort and `BY_ADMIN` grew with every finished
pull request, whatever `SCAN_LIMIT` said. Written into the statement as a number (`{window}`), so a plan PostgreSQL
keeps for the prepared statement knows it as well."""
_FINISHED_FACTS = (
    " LEFT JOIN LATERAL (SELECT f.built_at FROM hub.core_pull_facts f"
    " WHERE f.repo_id = p.repo_id AND f.number = p.number"
    " AND f.head_sha = p.head_sha AND f.failure IS NULL AND f.built_at + interval '0' >= %(fresh)s"
    " AND (p.changed_at IS NULL OR p.changed_at <= f.source_read_at) OFFSET 0) f ON true"
)
"""The kept facts of a pull request of the window, read by their key, one probe per pull request. `OFFSET 0` keeps the
planner from joining the other way round: as a plain join it walked the fresh facts from the newest build on and read
all fresh ones whenever fewer pull requests qualify (#3304). `+ interval '0'` keeps the index on `built_at` out of that
read: while the statistics are older than the facts, the planner takes hardly any for fresh and read all fresh ones by
it for every single pull request (#3323)."""
_WITH_TASK = " AND EXISTS (SELECT 1 FROM hub.core_pull_task ct WHERE ct.repo_id = p.repo_id AND ct.number = p.number)"
"""The pull request has a task link (`core_pull_task_pull`): only such a one can have a link to decide (`_LINKS_OF`
reads the links through them). A person's pull request without a task is decided by `agent_hub.automerge.unlinked`;
here it took the places of the linked pull requests of others before."""


def _walk(where: LiteralString, more: LiteralString = "") -> LiteralString:
    """The window of a statement of the link path (`FINISHED_WINDOW_LIMIT`) or of `agent_hub.automerge.unlinked`
    (`UNLINKED_ASKED_LIMIT`): the next keys of the partial index of `where` after the cursor (`after_*`), or of the
    pull requests a pass reads by name (`{pulls}`, `_named`), with the columns `more` besides the usual ones, and their
    repository; what qualifies is asked of those keys alone (`ok`)."""
    return (
        " FROM (SELECT p.repo_id, p.number, p.org_id, p.base, p.head_sha, p.changed_at, p.release"
        + more
        + " FROM hub.core_pull p WHERE "
        + where
        + " AND (p.repo_id, p.number) > (%(after_repo)s::uuid, %(after_number)s::int){pulls}"
        " ORDER BY p.repo_id, p.number LIMIT {window}) p JOIN hub.core_repo r ON r.id = p.repo_id"
    )


_OK = "f.built_at IS NOT NULL AND r.unlisted_at IS NULL AND r.coordinated" + _WITH_TASK
"""A key of the window qualifies: fresh facts of its head (`_FINISHED_FACTS`), a listed coordinated repository and a
task link (`_WITH_TASK`)."""
_FINISHED_PULLS = (
    "SELECT p.repo_id, p.number, p.built_at, p.ok AND " + BY_ADMIN + " AS mine FROM ("
    f"SELECT p.repo_id, p.number, f.built_at, p.org_id, p.base, p.head_sha, r.full_name, ({_OK}) AS ok"
    + _walk("p.state = 'open' AND NOT p.draft AND " + hubfacts.FINISHED)
    + _FINISHED_FACTS
    + ") p ORDER BY p.repo_id, p.number"
)
"""The pull requests that may be finished by the hub's own records (module docstring, "Which links"): a window of at
most `FINISHED_WINDOW_LIMIT` keys after the statement's cursor in the order of their keys, through the partial index
`core_pull_finished`, the facts of each by their key (`_FINISHED_FACTS`), each with whether it qualifies and the hub
may merge it by itself (`_OK`, `BY_ADMIN`; the `AND` asks `BY_ADMIN` only of one that qualifies). Every key of the
window is answered, so the cursor passes those that do not qualify; the hub's go into the waiting list (`_enter`), so
those of a member, which wait for a person, take no place of an admin's. No statement reads more than its window,
however many pull requests are finished; `_FINISHED_AFTER` says after how many sweeps each is decided, and a pull
request that has just become finished is decided at once by the build that found it (`decide_finished` with
`pulls`)."""
_FINISHED_DRAFTS = _FINISHED_PULLS.replace("NOT p.draft", "p.draft", 1)
"""The same for the drafts, read only while the switch `hub_self_merge` is on, through the partial index
`core_pull_finished_draft`."""
_REVIEWED_ONCE = (
    "SELECT p.repo_id, p.number, p.built_at,"
    f" p.ok AND ({owners.ADMIN_OR_OWNER} OR ((p.pulls = 'all' OR p.released)"
    f" AND ({_ORDERED} OR {rulesrelease.CORE}))) AS mine FROM ("
    "SELECT p.org_id, p.repo_id, p.number, p.base, p.head_sha, r.full_name, f.built_at, mr.pulls,"
    f" {mergerules.RELEASED} AS released, ((mr.org_id IS NOT NULL OR {mergerules.RELEASED}) AND {_OK}) AS ok"
    + _walk(
        "p.state = 'open' AND p.review1_on_head AND p.review1_result = 'no_defect' AND p.ci <> 'failure'"
        " AND (p.review2_on_head AND p.review2_result = 'defects') IS NOT TRUE"
    )
    + " LEFT JOIN hub.core_merge_rule mr ON mr.org_id = r.org_id AND mr.repo = lower(r.full_name)"
    " AND mr.base = p.base AND mr.merge_after = 'review1'" + _FINISHED_FACTS + ") p ORDER BY p.repo_id, p.number"
)
"""The same for the pull requests, drafts or not, whose Review 2 follows the merge by the setting of their repository
and base or by an admin's release (`mergerules.RELEASED`; without either a key does not qualify): a clean Review 1 is
enough, but for a head whose Review 2 has defects: the decision holds it, so it takes no place of another one. Whose
they are is asked as above (`BY_ADMIN`; under a rule for `admins` alone neither a merge order nor a release of rules
documents stands in for it, since Review 2 then follows no merge of a member's pull request), of its window alone.
Read only while the switch `hub_self_merge` is on, through the partial index `core_pull_review1_clean`. Before its
window it asked the 1,000 newest of all fresh ones and so hid an older one until its facts were renewed."""
FINISHED_STATEMENTS = {"pulls": _FINISHED_PULLS, "drafts": _FINISHED_DRAFTS, "reviewed": _REVIEWED_ONCE}
"""The statements of the link path by the name of their cursor (`_FINISHED_AFTER`); the last two only while the switch
`hub_self_merge` is on."""
FINISHED_START = (UUID(int=0), 0)
"""The cursor before every key: a window from the start."""
WINDOWS_PER_SWEEP = 5
"""The most windows each statement reads in one sweep (`_scan`), each a call of its own within 100 ms
(`test_hubdecide_timing.py`): 500 keys per sweep, and a round over the 12,500 finished pull requests of that test, with
the empty window that ends it, takes 26 sweeps (`_FINISHED_AFTER`)."""
_FINISHED_AFTER: dict[str, tuple[UUID, int]] = {}
"""The cursor of each statement of the link path in this process, as `_UNLINKED_AFTER` for the pass over the pull
requests without a link: the key after which its next window begins. It only finds: after every window it moves past
the last key of it, whatever the pass decides (`_window`); a window shorter than `FINISHED_WINDOW_LIMIT` keys ends the
round, and the next one begins at the start (`FINISHED_START`). What it finds of the hub's goes into the waiting list
(`_enter`), which alone says what is decided next. Memory only, read and changed under `_WAITING_LOCK`; a restart begins
at the start.

Progress (Review 2 of #4209 at 75dffb98 and at ac436270). A round of the windows is floor(N / 100) + 1 windows for N
finished keys of a statement's index (`FINISHED_WINDOW_LIMIT`): it ends at its first short window, which is empty
when N is a multiple of 100. So a key is found again after at most ceil((floor(N / 100) + 1) / 5) sweeps
(`WINDOWS_PER_SWEEP`): 450 keys in every sweep, 500 keys after 2 (key 500 of the second round comes in sweep three),
12,500 after 26 (Review 2 of #4320, `test_a_round_takes_the_sweeps_the_text_names`). A pass ends
after `DECIDE_PER_PASS` decided links or `HAND_OVERS_PER_PASS` tried hand-overs, those the executor's queue refused
included (`store.decide` counts a try before the queue answers), or at another transaction's lock (`AuditHeld`) but
at the first place, which it sets aside; one
it split is due now with its turn (`_settle`), and the next sweep skips the links it decided of it while build and
generation are the same (`Waiting.decided`); one it took and did not reach stays as it was, unless it read a newer
build of it or it is a build's own pass (`Waiting` rule 4). Each pass takes the
newest build and then the longest due (`_taken`), so a pull request that turns ready with the newest build comes in
the first sweeps whatever else is due, and the rest keeps the order in which it became due. The simulations prove
these bounds, and no others are claimed: in the scenes of `test_hubdecide_order.py` - a freeze ended, a restart, a
wake of a workgroup and a new build whose own pass a lock ended, at 280 finished pull requests of two links each and at
12,500 of one, and 100 refused hand-overs ahead of it - the ready one is decided in the sweep of the event or the
next, and so is one with the oldest build that a write of its workgroup wakes alone among 280 that wait in turn; in
the scene of `test_hubdecide_progress.py` (141 finished pull requests, renewed builds, restarts, ended attempts)
every one that turns is decided within its 46 sweeps. A pull request just finished is decided at once by the build
that found it (`decide_finished` with `pulls`); one with a live attempt is asked in turn (`LIVE_LIMIT` per pass) and
due now once it ended; a member's or one without a task link never enters the list, the window passes it at the cost
of one key. Before #4209 every sweep read all finished pull requests, the newest build first, and its statements went
over 100 ms at 12,500; so a ready one the windows have not found yet (key 501 of 12,500 after a restart) now comes
one sweep later."""
LIVE_LIMIT = 100
"""The most pull requests with a live attempt one pass asks whether it ended (`_asked_live`, `_LIVE_OF`), the longest
asked first: a statement of the size `test_hubdecide_timing.py` measures."""
SNAPSHOT: LiteralString = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
"""The read of a pass is one snapshot (`decide_finished`): its windows, the live attempts it asks, the pull requests it
reads by name, their links (`_LINKS_OF`) and their live attempts (`_LIVE_OF`). So an attempt that ends between the read
of the links and the read of the live attempts is seen by both as live or by both as ended, never by neither (Review 2
of #4209 at 75dffb98)."""
UNLINKED_ASKED_LIMIT = 25
"""The most pull requests one statement of `agent_hub.automerge.unlinked` reads and asks whose they are (`_UNLINKED_*`,
its window): the next ones after the statement's cursor in the order of their keys (`_UNLINKED_AFTER`). Read from all
fresh finished pull requests at once, newest build first (about 9,000 in `test_merge_owners_timing.py`), a call with a
cold cache took 115.7 ms in the measuring run of #3829, and 101.6 ms when only the 1,000 newest were asked. A
window of 200 took up to 136 ms on the first call of a new connection with every cache empty, about 50 ms of it the
connection's own catalog reads, the rest growing with the window (`agent_hub.automerge.unlinked.WHOSE` reads the links,
tasks and memberships of each pull request); with 50 one statement took up to 80 ms and the three of `_unlinked` 106 ms
together, so it is 25. Written into the statement as a number (`{window}`), so a plan PostgreSQL keeps for the prepared
statement knows it as well."""
_UNLINKED_OK = "f.built_at IS NOT NULL AND r.unlisted_at IS NULL AND r.coordinated AND " + unlinked.LEFT_OUT
"""A key of a window of `agent_hub.automerge.unlinked` qualifies: fresh facts of its head (`_FINISHED_FACTS`), a listed
coordinated repository, and it is not left alone on that build (`unlinked.LEFT_OUT`). Asked of the keys of the window
alone, after its bound (Review 2 of #3829): as conditions before the bound a window of 25 walked every key until 25
qualified, all stale or left alone ones before them included."""
NO_JIT: LiteralString = (
    "SELECT pg_catalog.set_config('jit', 'off', true),"
    " pg_catalog.set_config('plan_cache_mode', 'force_custom_plan', true)"
)
"""The statements of `_unlinked` run without JIT compilation and with a plan of their own values on every call, local to
the caller's transaction (one statement, so psycopg may prepare it). Their estimate of a window with a question per pull
request can pass `jit_above_cost`, and compiling costs more than the read of a window takes (as
`agent_hub.monitoring.capacity._no_jit` found for its own). And a connection that prepared them (psycopg's
`prepare_threshold`) built a generic plan on their eleventh call: that one call took up to 79 ms in the
measuring run of #3829, every other one of the same connection 2 to 16 ms (as `agent_hub.monitoring.rollup.OWN_PLANS`
keeps its own plans)."""
_UNLINKED_PULLS = (
    "SELECT p.repo_id, p.number, p.built_at, p.ok AND "
    + unlinked.WHOSE
    + " FROM (SELECT p.repo_id, p.number, f.built_at, p.org_id, p.base, r.full_name, p.head_sha, ("
    + _UNLINKED_OK
    + ") AS ok"
    + _walk("p.state = 'open' AND NOT p.draft AND " + hubfacts.FINISHED)
    + _FINISHED_FACTS
    + ") p ORDER BY p.repo_id, p.number"
)
_UNLINKED_DRAFTS = _UNLINKED_PULLS.replace("p.state = 'open' AND NOT p.draft", "p.state = 'open' AND p.draft", 1)
_UNLINKED_REVIEWED = (
    "SELECT p.repo_id, p.number, p.built_at, p.ok AND (p.ruled OR "
    + mergerules.RELEASED
    + ") AND "
    + unlinked.WHOSE
    + " FROM (SELECT p.org_id, p.repo_id, p.number, p.base, p.release, r.full_name, f.built_at, p.head_sha,"
    " mr.org_id IS NOT NULL AS ruled, ("
    + _UNLINKED_OK
    + " AND (p.review2_on_head AND p.review2_result = 'defects') IS NOT TRUE) AS ok"
    + _walk(
        "p.state = 'open' AND p.review1_on_head AND p.review1_result = 'no_defect' AND p.ci <> 'failure'",
        ", p.review2_on_head, p.review2_result",
    )
    + " LEFT JOIN hub.core_merge_rule mr ON mr.org_id = r.org_id AND mr.repo = lower(r.full_name)"
    " AND mr.base = p.base AND mr.merge_after = 'review1'" + _FINISHED_FACTS + ") p ORDER BY p.repo_id, p.number"
)
"""The same three selections for the pull requests of a person whose pull requests the hub merges at once that no link
auto-merge would take decides, and whose head needs a request (`unlinked.WHOSE`), decided by
`agent_hub.automerge.unlinked`. Each reads a window: the next `UNLINKED_ASKED_LIMIT` keys after its cursor (`after_*`)
of the partial index of its condition (`_walk`: `core_pull_finished`, `core_pull_finished_draft`,
`core_pull_review1_clean`), and nothing else bounds it. Of those keys alone it asks whether each qualifies
(`_UNLINKED_OK`: the facts of its head by their key, `_FINISHED_FACTS`, a listed coordinated repository, not left alone
on the same build, `unlinked.LEFT_OUT`, and for a clean Review 1 no Review 2 with defects at the head) and whether it is
one of this path. Whether a rule or a release (`mergerules.RELEASED`) lets a clean Review 1 merge is a part of that
answer as well: as a condition of the window it was asked of every clean Review 1 until 25 were found, so without a rule
and with few releases each call walked all of them (`test_mergereleases_timing.py`); and so were stale facts, an
unlisted repository and the pull requests left alone until Review 2 of #3829 (`test_merge_owners_timing.py`, "stale
facts"). Every key of the window is answered, so the cursor passes those that do not qualify (`_advance`) and no
statement reads more than its window, however many pull requests are finished or few qualify; `_UNLINKED_AFTER` says
why none is hidden behind the others. Written out rather than from `_FINISHED_PULLS` and `_REVIEWED_ONCE`, so the link
path's statements and this path's change apart; they share the walk and the probe of the facts."""
_UNLINKED_START = (UUID(int=0), 0)
"""The cursor before every key: a window from the start."""
_UNLINKED_AFTER: dict[str, tuple[UUID, int]] = {}
"""The cursor of each statement of `_unlinked` in this process: the key after which its next window begins. A sweep's
window is answered in full, so the cursor moves on past every pull request of it (`_advance`) but never past one that is
this path's and that the pass did not go through (`unlinked.decide`, its `seen`, at most `unlinked.PER_PASS` per pass):
that one heads the next window. A window shorter than `UNLINKED_ASKED_LIMIT` ends the round, and the next one begins at
the start (`_UNLINKED_START`). The one that heads a window for that reason is decided first in the next sweep
(`_UNLINKED_FIRST`), so the cursor passes at least one of this path with every sweep however many newer builds wait
beside it: a round takes at most one sweep per window, one per pull request of this path and the one a cursor first
stopped at, unless a lock ends a pass. A facts build that names one decides it at once (`decide_finished` with `pulls`).
Memory only, read and changed under `_WAITING_LOCK`; a restart begins at the start."""
_UNLINKED_FIRST: dict[str, tuple[UUID, int]] = {}
"""The pull request the cursor of each statement stopped before (`_advance`): the next sweep decides it before the newer
builds (`_unlinked`). Without it a pull request stayed behind as long as `unlinked.PER_PASS` newer builds of its window
waited with each sweep, and everything after it with it (Review 2 of #5035, to-do 25). Memory and lock as
`_UNLINKED_AFTER`."""
_ENDED_ATTEMPT = (
    "(s.state = 'merging' AND s.handed = s.attempt AND EXISTS (SELECT 1 FROM hub.merge_request m"
    " WHERE m.wg_id = s.wg_id AND m.actor_kind = 'hub' AND m.origin IN ('auto_merge', 'merge_order')"
    " AND m.idempotency_key = 'auto-' || s.attempt::text AND m.state NOT IN ('queued', 'running')))"
)
"""The link's attempt was handed to the hub's merge executor and its request ended (`store._executed`, by the unique key
of the hub's requests `merge_request_key_hub`, one probe per link): its outcome is the executor's, so the hub takes it
without waiting for a device's report and orders again at once where the outcome lets it - a refusal of a head that was
pushed over meanwhile (`stale_head`; no refusal where the hub itself merged the base into it, `store._BASE_TAKEN`) and
a new finished head. A refusal of the same facts orders nothing again
(`store._facts`), and `MAX_REFUSALS` of one head stop the link (`store._against_head`), a refusal for `workflows`
aside (`store.Outcome.workflows`)."""
_LINKS_OF = (
    "SELECT i.wg_id, i.epoch, i.tag, min(d.turn) AS turn,"
    " (array_agg(d.repo ORDER BY d.turn))[1] AS repo, (array_agg(d.number ORDER BY d.turn))[1] AS number"
    " FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]) WITH ORDINALITY d(repo, number, turn)"
    " CROSS JOIN LATERAL (SELECT ct.id FROM hub.core_pull_task ct WHERE ct.repo_id = d.repo AND ct.number = d.number"
    f" ORDER BY ct.at DESC LIMIT {ROWS_PER_PULL}) ct"
    " CROSS JOIN LATERAL (SELECT i.wg_id, i.epoch, i.tag FROM hub.pr_involvement i WHERE i.id = ct.id OFFSET 0) i"
    " CROSS JOIN LATERAL (SELECT l.outcome, s.wg_id, s.state, s.attempt, s.handed, s.head_sha FROM hub.pr_link l"
    " LEFT JOIN hub.auto_merge_state s ON s.wg_id = l.wg_id AND s.epoch = l.epoch AND s.tag = l.tag"
    " WHERE l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag OFFSET 0) s"
    f" WHERE s.outcome IS NULL AND (s.state IS NULL OR s.state = 'waiting' OR {_ENDED_ATTEMPT}"
    f" OR (s.state = 'stopped' AND {HEAD_MOVED.format(repo='d.repo', number='d.number', state='s')}))"
    " GROUP BY i.wg_id, i.epoch, i.tag ORDER BY turn, i.wg_id, i.epoch, i.tag LIMIT %(limit)s"
)
"""The links of the pull requests a pass reads by name (`_candidates`, at most `SCAN_LIMIT`, in the order of the
waiting list: `turn` is the place of the pull request in it) without an outcome and without a live attempt (or with a
handed one whose request ended, `_ENDED_ATTEMPT`, or one the hub stopped at an older head, `HEAD_MOVED`), by their
`ROWS_PER_PULL` newest task links each: at most `SCAN_LIMIT` times `ROWS_PER_PULL` index rows, whatever the number of
open pull requests or of a pull request's task links (a statement of its own, so each stays within 100 ms). The links
come in the order of their pull requests in the list, so the first due pull request is gone through first; a
link of two of them is named once, with the earlier.
Each table is read by its key, one probe per row before it, whatever the statistics say: the task links of a pull
request (`core_pull_task_pull`), their involvement (`pr_involvement_pkey`), then the link and its state (`pr_link_pkey`,
`auto_merge_state_pkey`), each a lateral read the planner neither joins the other way round nor gives a condition of the
outer query (`OFFSET 0`). As one join, on tables without statistics, it crossed every link of the task with every named
pull request before it compared the task link (217 ms for 2,500 links, #4109), and with `outcome IS NULL` inside it read
the link by the partial index `pr_link_open`, every open link of the workgroup for each."""
_LIVE_OF = (
    "SELECT DISTINCT d.repo, d.number FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]) d(repo, number)"
    " CROSS JOIN LATERAL (SELECT ct.id FROM hub.core_pull_task ct WHERE ct.repo_id = d.repo AND ct.number = d.number"
    f" ORDER BY ct.at DESC LIMIT {ROWS_PER_PULL}) ct"
    " CROSS JOIN LATERAL (SELECT i.wg_id, i.epoch, i.tag FROM hub.pr_involvement i WHERE i.id = ct.id OFFSET 0) i"
    " CROSS JOIN LATERAL (SELECT l.outcome, s.wg_id, s.state, s.attempt, s.handed FROM hub.pr_link l"
    " LEFT JOIN hub.auto_merge_state s ON s.wg_id = l.wg_id AND s.epoch = l.epoch AND s.tag = l.tag"
    " WHERE l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag OFFSET 0) s"
    f" WHERE s.outcome IS NULL AND s.state = 'merging' AND ({_ENDED_ATTEMPT}) IS NOT TRUE"
)
"""The pull requests with a link whose attempt is live (`merging`, its request not ended, `_ENDED_ATTEMPT`): `_LINKS_OF`
leaves such a link out, and no write wakes the sweep when its request ends, so such a pull request waits with a live
attempt and is asked in turn whether the attempt ended (`Waiting.live`, `_asked_live`; Review 2 of #4109, finding B,
and of #4209). Read for the pull requests of `_LINKS_OF` (at most `SCAN_LIMIT`) in the same snapshot (`SNAPSHOT`) and
for up to `LIVE_LIMIT` that wait with a live attempt, by the same probes by key, `ROWS_PER_PULL` task links each."""
_PULLS = " AND (p.repo_id, p.number) IN (SELECT * FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]) u(repo, number))"
"""Only the pull requests a pass reads by name (`_named`): a build's or the due ones of the waiting list."""
_KEY_SHARE = "SELECT 1 FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s FOR KEY SHARE NOWAIT"
"""The key share of the link's row a report takes first (`agent_hub.contexts.watch._KEY_SHARE`), without waiting
(ADR-1191: a job waits for no lock another transaction holds): a writer that holds the row `FOR UPDATE` (`link_pr`,
`unlink`, `set_assignee` of `agent_hub.contexts.store`) raises `LockNotAvailable`, and no row means the link was
removed after the candidates were read (`pr unlink`; Review 1 of #2083 at 89229700)."""


class _Undo(Exception):
    """The decision is not kept: its savepoint is rolled back (`_decide_one`)."""


REMOVED: list[str] = []
"""`_decide_one`'s answer for a link removed since the candidates were read: nothing decided, nothing remembered."""


def finished_of(built: hubfacts.Built, *, records: bool = False) -> bool:
    """Whether a facts build finds its pull request finished (`hubfacts.build_due`): no draft, Review 1 and Review 2 of
    the head clean. With `records` (the switch `records_decide`) the reviews the build parsed from the comments decide
    nothing: no draft is enough here, because the selection of `decide_finished` (`_FINISHED_PULLS`) takes only a pull
    request whose review columns name both reviews of the head clean, in a listed coordinated repository. The decision
    checks every condition again, the reviews only while a review record of the head carries them
    (`review_columns.COLUMNS` through `hubfacts.kept_many`). While the switch `hub_self_merge` is on a draft is
    selected as well (`_FINISHED_DRAFTS`). Without `records` a pull request whose Review 2 follows the merge
    (`mergerules`) is not decided right after its build on a clean Review 1 alone: the next sweep takes it
    (`_REVIEWED_ONCE`, within `SWEEP_SECONDS`)."""
    facts = built.facts
    draft = facts.get("draft")
    taken = draft is False or (draft is True and selfmerge.on())
    if records:
        return taken
    return taken and facts.get("review1") == "clean" and facts.get("review2") == "clean"


def _unhanded_order(answer: dict[str, Any], events: list[str]) -> bool:
    """Whether the decision ordered an attempt that never reached the executor: the hub's queue refused it
    (`store._hand_over`, counted against the head as unclear), so the link is not `merging`. Such a decision is rolled
    back whatever else it took, as before the outcomes of the pass (Review 2 of #3843): a pass that keeps failing to
    hand over never counts its refusals and never stops the link."""
    return "ordered" in events and answer.get("state") != store.MERGING


def _handed_before(before: store.State | None) -> bool:
    """Whether the state the pass locked for the link (`store.Prefetched.locked`) holds an attempt the hub handed to its
    executor at an earlier decision (`store.State.handed`, `store.Link.handed`): the only attempt whose outcome a pass
    without a device takes (`store._executed`, `store._stopped`)."""
    return (
        before is not None
        and before.state == store.MERGING
        and before.attempt is not None
        and before.handed == before.attempt
    )


def _ordered_only(answer: dict[str, Any], events: list[str]) -> bool:
    """Whether the decision handed an attempt to the executor and carries nothing a device must carry out or say."""
    return (
        "ordered" in events
        and answer.get("state") == store.MERGING
        and answer.get("ready") is None
        and answer.get("dispatch") is None
        and answer.get("tell") is None
    )


def _readied_only(answer: dict[str, Any], events: list[str]) -> bool:
    """Whether the decision recorded the hub's own Ready of a finished draft (`store._readied`) and carries nothing a
    device must carry out or say: only while the switch `hub_self_merge` is on. The notice `readied` alone is no reason
    to leave it to a device's report: the audit and the pull request's page show it."""
    tell = answer.get("tell")
    return (
        selfmerge.on()
        and store.READIED in events
        and store.NOT_READY not in events
        and answer.get("ready") is None
        and answer.get("dispatch") is None
        and (tell is None or tell["event"] == store.READIED)
    )


OUTCOMES = frozenset({store.MERGED, store.STOPPED, "refused", "outdated"})
"""The events of an outcome of the executor's request that a decision takes (`store._outcome`)."""


def _outcome_only(answer: dict[str, Any], events: list[str], before: store.State | None) -> bool:
    """Whether the decision took the outcome of an attempt the hub's executor carried out (`_ENDED_ATTEMPT`) and carries
    nothing else a device must carry out or say: no Ready, no start of the light checks, no notice but the one of that
    outcome - which the decision keeps with the link's state (`store.State.untold`, `store._handed_tell`) until the
    device's next report hands it to the session once, so it is no reason to leave the outcome to a device's report -;
    an order on new facts may follow it (the order is the hub's own, `_ordered_only`; one that never reached the
    executor rolls the decision back, `_unhanded_order`). The outcome must be one of an attempt handed over before
    (`_handed_before`, read from the state the pass locked): an `outdated` the hub's queue answered to a first order is
    no outcome of the executor. A notice of a reason to wait (`outdated` has none of its own) stays a device's: its
    decision is rolled back as before."""
    tell = answer.get("tell")
    return (
        _handed_before(before)
        and not OUTCOMES.isdisjoint(events)
        and store.READIED not in events
        and store.NOT_READY not in events
        and answer.get("ready") is None
        and answer.get("dispatch") is None
        and (tell is None or tell["event"] in OUTCOMES)
    )


def _generation() -> int:
    """The generation of the waiting list now (`_GENERATION`), read by a pass before its candidates."""
    with _WAITING_LOCK:
        return _GENERATION[0]


def _mark(carried: Collection[Pull] = ()) -> int:
    """A turn taken by a pass before its snapshot begins (`_TURNS`, `Waiting` rule 1): an entry with a higher mark
    (`Waiting.settled`) was settled by a read that may have seen more than this one. A build's own pass names its pull
    requests (`carried`): with the same turn their skipped links are void and the turn is their mark (`Waiting` rule 7),
    so no pass with a lower mark restores links decided before the build and no pass with a higher one skips them."""
    with _WAITING_LOCK:
        mark = next(_TURNS)
        for pull in carried:
            entry = WAITING.get(pull)
            if entry is None:
                _keep_marks(pull, mark)  # rule 8: whoever enters it later starts it with this mark
                continue
            settled, seen = max(entry.settled, mark), max(entry.seen, mark)
            WAITING[pull] = entry._replace(decided=frozenset(), settled=settled, seen=seen)
        return mark


def _keep_marks(pull: Pull, mark: int) -> None:
    """Keep the mark of a pull request without an entry (`Waiting` rule 8); the caller holds `_WAITING_LOCK`. Past
    `WAITING_MAX` pull requests the oldest is forgotten into `_GONE_FLOOR`."""
    if mark <= _GONE_FLOOR[0]:
        return
    _GONE[pull] = max(_GONE.pop(pull, 0), mark)  # written last, so forgotten last
    while len(_GONE) > WAITING_MAX:
        oldest = next(iter(_GONE))
        _GONE_FLOOR[0] = max(_GONE_FLOOR[0], _GONE.pop(oldest))


def _marks_of(pull: Pull) -> int:
    """The marks an entry made now for `pull` starts with (`Waiting` rule 8), which leave `_GONE` with it; the caller
    holds `_WAITING_LOCK` and makes the entry."""
    return max(_GONE.pop(pull, 0), _GONE_FLOOR[0])


def _entry_of(pull: Pull, built: datetime, stamp: int) -> Waiting | None:
    """The entry a pass with the mark `stamp` settles (`_settle`); the caller holds `_WAITING_LOCK` and writes one.
    A pull request without an entry whose kept marks are above `stamp` is entered due now with them, which rule 2
    then keeps; marks not above it leave it to `_settle` without an entry, settled with `stamp` (`Waiting` rule 8)."""
    entry = WAITING.get(pull)
    if entry is None and (kept := _marks_of(pull)) > stamp:
        return Waiting(built, next(_TURNS), settled=kept, seen=kept)
    return entry


def _due(entry: Waiting, now: datetime) -> bool:
    """Whether the entry is due: no live attempt, and never decided, woken or not finished, or its time came."""
    return not entry.live and (entry.until is None or entry.until <= now)


def _place(entry: Waiting) -> tuple[Any, ...]:
    """How long a due entry has been due, the longest first (`_taken` after its first place): first those never decided,
    woken or not finished, in the order they became due and of those that became due at once the newest build first;
    then those due again, the longest due first."""
    if entry.again:
        return (1, entry.until, entry.turn)
    return (0, entry.turn, -entry.built.timestamp())


def _newest(entry: Waiting) -> tuple[Any, ...]:
    """Which due entry takes the first place of `_taken`: due now before due again, of each the newest build first, as
    before #4209 every sweep read the finished pull requests (Review 2 of #4209 at ac436270)."""
    return (entry.again, -entry.built.timestamp(), entry.turn)


def _last(entry: Waiting, now: datetime) -> tuple[Any, ...]:
    """The order in which the entries would be taken, for `_bounded`: the due ones in their place, then those that wait,
    the soonest due first, then those with a live attempt, in the order they are asked."""
    if entry.live:
        return (2, entry.turn)
    if not _due(entry, now):
        return (1, entry.until, entry.turn)
    return (0, *_place(entry))


def _bounded(now: datetime) -> None:
    """Keep at most `WAITING_MAX` entries; the caller holds `_WAITING_LOCK`. Past it the entries that would be taken
    last are dropped (`WAITING_MAX`): still finished and the hub's, the windows find them again within a round."""
    excess = len(WAITING) - WAITING_MAX
    if excess > 0:
        ranked = sorted(WAITING.items(), key=lambda item: _last(item[1], now))
        for pull, entry in ranked[-excess:]:
            del WAITING[pull]
            _keep_marks(pull, entry.seen)  # rule 8; `seen` is never below `settled`


def _enter(found: dict[Pull, datetime], now: datetime, mark: int = 0) -> None:
    """Put what the windows found into the waiting list, the newest build first: a pull request it does not hold is due
    now, with the marks it kept (`Waiting` rule 8), and so is one it holds of an older build that waits or is due again
    (new facts are decided at once); one with a live attempt keeps it, and a due one keeps its place. `mark`: the mark
    of the pass whose snapshot the windows read (`Waiting.seen`, rule 6)."""
    newest = sorted(found.items(), key=lambda item: (-item[1].timestamp(), str(item[0][0]), item[0][1]))
    with _WAITING_LOCK:
        for pull, built in newest:
            entry = WAITING.get(pull)
            if entry is None:
                gone = _marks_of(pull)  # rule 8
                WAITING[pull] = Waiting(built, next(_TURNS), settled=gone, seen=max(gone, mark))
                continue
            seen = max(entry.seen, mark)
            if built > entry.built and not entry.live:
                if entry.again or entry.until is not None:
                    WAITING[pull] = Waiting(built, next(_TURNS), wgs=entry.wgs, settled=entry.settled, seen=seen)
                else:  # due: the links a pass decided of it were decided on the older build (Review 1 of #4209)
                    WAITING[pull] = entry._replace(built=built, decided=frozenset(), generation=-1, seen=seen)
            elif seen > entry.seen:
                WAITING[pull] = entry._replace(seen=seen)
        _bounded(now)


def again(*, wg: UUID | str | None = None, repo: UUID | None = None, every: bool = False) -> None:
    """After the commit of a write that may let a waiting link pass without a new build of its facts (module docstring,
    "Decided again at once"): the waiting pull requests it concerns - of the repository `repo`, with a link of the
    workgroup `wg` or without a link to decide (the write may have made one decidable), or `every` one - are due now
    (`_taken`: the newest build first, then in the order they were due, behind those due now already and before every
    one due again), and the next pass of the sweep begins at once (`JOB`).
    One with a live attempt stays asked in turn: the write does not end the attempt. A pull request no pass decided yet
    (a member's that a new merge order covers) is found by the windows within a round (`_FINISHED_AFTER`). Memory only,
    no statement: called by a route after its transaction, it costs the route nothing (ADR-1191)."""
    wanted = None if wg is None else str(wg)
    with _WAITING_LOCK:
        _GENERATION[0] += 1  # a pass that read its candidates before this write lets none of them wait
        woken = [
            (pull, entry)
            for pull, entry in WAITING.items()
            if not entry.live
            and entry.until is not None
            and (
                every
                or (repo is not None and pull[0] == repo)
                or (wanted is not None and (wanted in entry.wgs or not entry.wgs))
            )
        ]
        # in the order they were due, so a woken one never comes behind one it stood before
        for pull, entry in sorted(woken, key=lambda item: (item[1].until, item[1].turn)):
            WAITING[pull] = entry._replace(again=False, until=None, turn=next(_TURNS))
    # the pull requests of `unlinked` are decided in the organization's default workgroup, whichever `wg` is named
    unlinked.forget(repo if wg is None and not every else None)
    wake(JOB)


def _asked_live(connection: Connection) -> None:
    """Ask whether the live attempts of up to `LIVE_LIMIT` pull requests of the waiting list ended (`Waiting.live`,
    `_LIVE_OF`), the longest asked first: one whose attempt ended is due now, as a woken one, behind those due before
    it (the executor's outcome is taken and may order again at once), one still live is asked again after the
    others."""
    with _WAITING_LOCK:
        live = [pull for pull, entry in WAITING.items() if entry.live]
        live = heapq.nsmallest(LIVE_LIMIT, live, key=lambda pull: WAITING[pull].turn)
    if not live:
        return
    named = {"repos": [repo for repo, _number in live], "numbers": [number for _repo, number in live]}
    still = {(repo, int(number)) for repo, number in connection.execute(_LIVE_OF, named).fetchall()}
    with _WAITING_LOCK:
        for pull in live:
            entry = WAITING.get(pull)
            if entry is None or not entry.live:
                continue
            # still live: asked again after the others; ended: due now, as a woken one, in the order they were asked
            WAITING[pull] = entry._replace(turn=next(_TURNS), live=pull in still)


def _taken(now: datetime) -> list[Pull]:
    """`SCAN_LIMIT` due pull requests of the waiting list, in this order: the newest build (`_newest`), then the
    longest due (`_place`). They stay in it, and the pass says where each goes next (`_settle`). The first place is the
    fixed share of every pass for the newest build, so a pull request that just turned ready - a new build, or woken
    with the newest build - is decided in the first sweeps whatever else is due; the rest goes to the longest due, so
    nothing starves and everything else keeps the order of #4209: one a write wakes stands behind those due now and
    ahead of every one due again, whatever its build (Review 2 of #4209 at ac436270, Review 1 of #4320 at
    3eb9e02f). A lock or the share of its hand-overs at the first place never ends the pass for the longest due
    (`decide_finished`, Review 2 of #4320)."""
    with _WAITING_LOCK:
        due = [(pull, entry) for pull, entry in WAITING.items() if _due(entry, now)]
    if not due:
        return []
    newest = min(due, key=lambda item: _newest(item[1]))[0]
    rest = (item for item in due if item[0] != newest)
    longest = heapq.nsmallest(SCAN_LIMIT - 1, rest, key=lambda item: _place(item[1]))
    return [newest, *(pull for pull, _entry in longest)]


def _named(
    connection: Connection, name: str, params: dict[str, Any], pulls: Collection[Pull]
) -> list[tuple[UUID, int, datetime]]:
    """The hub's pull requests of `pulls` the statement `name` finds (`_PULLS`, a build's or the due ones), with their
    build: read by name, wherever the cursor stands."""
    wanted = sorted(set(pulls), key=lambda pull: (str(pull[0]), pull[1]))
    values = {
        **params,
        "repos": [repo for repo, _number in wanted],
        "numbers": [number for _repo, number in wanted],
        "after_repo": FINISHED_START[0],
        "after_number": FINISHED_START[1],
    }
    text = FINISHED_STATEMENTS[name].replace("{pulls}", _PULLS).replace("{window}", str(FINISHED_WINDOW_LIMIT))
    rows = connection.execute(text, values).fetchall()
    return [(repo, int(number), built) for repo, number, built, hub in rows if hub is True]


def _window(connection: Connection, name: str, params: dict[str, Any], found: dict[Pull, datetime]) -> int:
    """One window of the statement `name` after its cursor (`_FINISHED_AFTER`): the hub's pull requests of it go into
    `found` with their build, and the cursor moves past the last key of it, after a short window back to the start,
    whatever a pass decides of them. The number of keys it walked."""
    with _WAITING_LOCK:
        after = _FINISHED_AFTER.get(name, FINISHED_START)
    text = FINISHED_STATEMENTS[name].replace("{pulls}", "").replace("{window}", str(FINISHED_WINDOW_LIMIT))
    rows = connection.execute(text, {**params, "after_repo": after[0], "after_number": after[1]}).fetchall()
    with _WAITING_LOCK:
        if len(rows) >= FINISHED_WINDOW_LIMIT:
            _FINISHED_AFTER[name] = (rows[-1][0], int(rows[-1][1]))
        else:
            _FINISHED_AFTER.pop(name, None)
    for repo, number, built, hub in rows:
        pull = (repo, int(number))
        if hub is True and (pull not in found or built > found[pull]):
            found[pull] = built
    return len(rows)


def _statements() -> tuple[str, ...]:
    """The statements of the link path now (`FINISHED_STATEMENTS`)."""
    return ("pulls", "drafts", "reviewed") if selfmerge.on() else ("pulls",)


def _scan(
    connection: Connection, now: datetime, windows: int = WINDOWS_PER_SWEEP, *, mark: int = 0
) -> dict[Pull, datetime]:
    """Find (module docstring, "Finding and order are two things"): each statement reads up to `windows` windows after
    its cursor, and what they find of the hub's goes into the waiting list (`_enter`). A window that ends the round
    begins the next one at the start in the same sweep, so a pull request that qualified behind the cursor is found in
    the sweep that ends the round; after a short window that began at the start the statement stops, so a small index
    is read once per sweep. In the caller's transaction (`SNAPSHOT`, `NO_JIT`)."""
    params: dict[str, Any] = {"fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S)}
    found: dict[Pull, datetime] = {}
    for name in _statements():
        began = False  # a window of this sweep began at the start
        for _call in range(windows):
            with _WAITING_LOCK:
                began = began or name not in _FINISHED_AFTER
            if _window(connection, name, params, found) < FINISHED_WINDOW_LIMIT and began:
                break
    _enter(found, now, mark)
    return found


@dataclass
class Read:
    """What a pass read in its snapshot (`_candidates`, `_settle`)."""

    taken: list[Pull] = field(default_factory=list)
    """The pull requests it read by name: a build's, or the first due ones of the waiting list (`_taken`)."""
    pulled: dict[Pull, datetime] = field(default_factory=dict)
    """Of those, the hub's finished ones with their build (`_named`)."""
    found: list[tuple[Key, datetime, Pull]] = field(default_factory=list)
    """The links to decide in the order of the list, at most `DECIDE_PER_PASS` (`_LINKS_OF`)."""
    examined: dict[Pull, set[Key]] = field(default_factory=dict)
    """The pull requests of which `_LINKS_OF` read every link to decide, with those links (possibly none)."""
    live: set[Pull] = field(default_factory=set)
    """Those of `examined` with a link whose attempt is live (`_LIVE_OF`)."""
    before: dict[Pull, set[Key]] = field(default_factory=dict)
    """The links `_LINKS_OF` read that a pass decided before on the same build and generation (`Waiting.decided`): left
    out of `found`, and counted as decided when the pass settles (`_settle`). Always empty in a build's own pass."""
    named: bool = False
    """A build's own pass read them (`decide_finished` with `pulls`): its build may carry facts under the same build
    time (`hubfacts._carry`), so it marks what it read also where it reached nothing (`_settle`, rule 4)."""


def _candidates(connection: Connection, now: datetime, pulls: Collection[Pull] | None) -> Read:
    """Read the pull requests `pulls` by name, without them the first due ones of the waiting list (`_taken`), and the
    links to decide of the hub's finished ones among them (`_named`, `_LINKS_OF`), in the order of the list, so the
    first due pull request is gone through first. In the caller's transaction (`SNAPSHOT`, `NO_JIT`). `_LINKS_OF` read
    every link of a pull request while it stopped short of its limit, else of those before the pull request of its last
    link; of those `_LIVE_OF` names the ones with a live attempt in the same snapshot."""
    read = Read(taken=list(pulls) if pulls is not None else _taken(now), named=pulls is not None)
    if not read.taken:
        return read
    params: dict[str, Any] = {"fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S)}
    for name in _statements():
        for repo, number, built in _named(connection, name, params, read.taken):
            if (repo, number) not in read.pulled or built > read.pulled[(repo, number)]:
                read.pulled[(repo, number)] = built
    # in the order of the list; a pull request two statements name is read once
    order = [pull for pull in dict.fromkeys(read.taken) if pull in read.pulled]
    if not order:
        return read
    of = {"repos": [pull[0] for pull in order], "numbers": [pull[1] for pull in order], "limit": SCAN_LIMIT}
    rows = connection.execute(_LINKS_OF, of).fetchall()
    found = [
        ((str(wg), int(epoch), str(tag)), int(turn), (repo, int(number))) for wg, epoch, tag, turn, repo, number in rows
    ]
    last = len(order) + 1 if len(found) < SCAN_LIMIT else found[-1][1]
    read.examined = {pull: set() for turn, pull in enumerate(order, start=1) if turn < last}
    for key, _turn, pull in found:
        if pull in read.examined:
            read.examined[pull].add(key)
    with _WAITING_LOCK:
        generation = _GENERATION[0]
        # a build's own pass skips nothing: a build may carry new facts under the same build time (`hubfacts._carry`)
        entries = {pull: WAITING.get(pull) if pulls is None else None for pull in order}
    for key, _turn, pull in found:
        entry = entries[pull]
        same = entry is not None and (entry.generation, entry.built) == (generation, read.pulled[pull])
        if same and entry is not None and key in entry.decided:  # decided on this state by the pass that split it
            read.before.setdefault(pull, set()).add(key)
    rest = [(key, pull) for key, _turn, pull in found if key not in read.before.get(pull, ())]
    read.found = [(key, read.pulled[pull], pull) for key, pull in rest[:DECIDE_PER_PASS]]
    if read.examined:
        wanted = sorted(read.examined, key=lambda pull: (str(pull[0]), pull[1]))
        named = {"repos": [repo for repo, _number in wanted], "numbers": [number for _repo, number in wanted]}
        read.live = {(repo, int(number)) for repo, number in connection.execute(_LIVE_OF, named).fetchall()}
    return read


Window = tuple[str, list[tuple[UUID, int]], set[tuple[UUID, int]]]
"""One statement's window of a sweep: the statement's name, the keys it read in their order and those of this path."""


def _unlinked(
    connection: Connection, now: datetime, pulls: Collection[tuple[UUID, int]] | None
) -> tuple[list[tuple[UUID, int]], list[Window]]:
    """The pull requests of `agent_hub.automerge.unlinked` (`_UNLINKED_PULLS`, and while the switch `hub_self_merge` is
    on `_UNLINKED_DRAFTS` and `_UNLINKED_REVIEWED`), the newest build first, but in a sweep those the last one stopped
    before ahead of them (`_UNLINKED_FIRST`, one per statement), and the windows read (none with `pulls`).
    With `pulls` only those, else each statement's window after its cursor (`_UNLINKED_AFTER`), in which those left
    alone on the same build (`unlinked.LEFT`) are none of this path's. In the caller's transaction, without JIT
    compilation and with plans of their own values (`NO_JIT`)."""
    params: dict[str, Any] = {"fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S)}
    params.update(unlinked.left_alone(now if pulls is None else None))
    connection.execute(NO_JIT)
    if pulls is not None:
        wanted = sorted(set(pulls), key=lambda pull: (str(pull[0]), pull[1]))
        params["repos"] = [repo for repo, _number in wanted]
        params["numbers"] = [number for _repo, number in wanted]
    named = "" if pulls is None else _PULLS
    statements = {"pulls": _UNLINKED_PULLS}
    if selfmerge.on():
        statements |= {"drafts": _UNLINKED_DRAFTS, "reviewed": _UNLINKED_REVIEWED}
    found: list[tuple[UUID, int, datetime]] = []
    windows: list[Window] = []
    for name, statement in statements.items():
        with _WAITING_LOCK:
            after = _UNLINKED_AFTER.get(name, _UNLINKED_START) if pulls is None else _UNLINKED_START
        text = statement.replace("{pulls}", named).replace("{window}", str(UNLINKED_ASKED_LIMIT))
        rows = connection.execute(text, {**params, "after_repo": after[0], "after_number": after[1]}).fetchall()
        ours = {(repo, int(number)) for repo, number, _built, whose in rows if whose is True}
        found += [(repo, int(number), built) for repo, number, built, whose in rows if whose is True]
        if pulls is None:
            windows.append((name, [(repo, int(number)) for repo, number, _built, _whose in rows], ours))
    found.sort(key=lambda row: row[2], reverse=True)
    newest = [(repo, number) for repo, number, _built in found]
    with _WAITING_LOCK:
        first = [_UNLINKED_FIRST[name] for name, _keys, ours in windows if _UNLINKED_FIRST.get(name) in ours]
    return list(dict.fromkeys([*first, *newest])), windows


def _advance(windows: list[Window], seen: Collection[tuple[UUID, int]]) -> None:
    """Move each statement's cursor after a sweep (`_UNLINKED_AFTER`): to the key before the first pull request of this
    path the pass did not go through (`seen`), which the next sweep decides first (`_UNLINKED_FIRST`), else to the end
    of a full window, else, after a short one, back to the start for the next round."""
    with _WAITING_LOCK:
        for name, keys, ours in windows:
            _UNLINKED_FIRST.pop(name, None)
            waiting = next((index for index, key in enumerate(keys) if key in ours and key not in seen), None)
            if waiting is not None:
                _UNLINKED_FIRST[name] = keys[waiting]
                if waiting:
                    _UNLINKED_AFTER[name] = keys[waiting - 1]
            elif len(keys) >= UNLINKED_ASKED_LIMIT:
                _UNLINKED_AFTER[name] = keys[-1]
            else:
                _UNLINKED_AFTER.pop(name, None)


def _dropped(key: Key, answer: dict[str, Any], events: list[str]) -> None:
    """Name in the log the Ready, or the notice that there is none, which the pass rolls back with its audit row."""
    if store.READIED in events or store.NOT_READY in events:
        tell = answer.get("tell") or {}
        LOG.info(
            "automerge.hub_decide ready dropped link=%s events=%s tell=%s reason=%s",
            key[2],
            ",".join(events),
            tell.get("event"),
            tell.get("reason"),
        )


def _shows_new(before: store.State | None, answer: dict[str, Any]) -> bool:
    """Whether a kept decision shows another state or reason than the link had."""
    return (answer["state"], answer["reason"]) != (None if before is None else (before.state, before.reason))


Told = tuple[UUID, UUID, tuple[int, str]]
"""An organization whose pages are told, and the workgroup and the key of a link that shows something new
(`_tell_pages`)."""


def _told_of(known: store.Prefetched, key: Key) -> Told:
    """`Told` of the link `key`."""
    link = known.links[key]
    return link.org_id, link.wg_id, (key[1], key[2])


def _decide_one(
    connection: Connection, key: Key, now: datetime, tried: list[bool], changed: set[Told]
) -> list[str] | None:
    """Decide one link as a report decides it (module docstring, "The same decision"), inside the caller's
    transaction; the events of a kept order, None when the decision was rolled back. `tried`: the hand-overs this pass
    tried so far, shared by its links. Neither lock is waited for (ADR-1191: a job waits for no lock another transaction
    holds, as `capacity.rebalance` since #2058): the link's row raises `LockNotAvailable` while a writer holds it, the
    audit lock `AuditHeld` (`audit.chain.try_audit_lock`). A link removed since the candidates were read is not decided
    (`REMOVED`). `changed` gets the link's organization and workgroup when what the link shows changed
    (`_tell_pages`)."""
    if connection.execute(_KEY_SHARE, key).fetchone() is None:
        return REMOVED
    try_audit_lock(connection)
    prefetched = replace(store.prefetch(connection, [key], now), hand_overs=HAND_OVERS_PER_PASS, tried=tried)
    # the state the prefetch locked for the link, read before the decision takes it (`store.decide`)
    before = prefetched.locked.get(key)
    try:
        with connection.transaction():
            answer, events = store.decide(
                connection, key, store.Report(None), store.Scope(None, None), now=now, prefetched=prefetched
            )
            kept = (
                _ordered_only(answer, events) or _readied_only(answer, events) or _outcome_only(answer, events, before)
            )
            if _unhanded_order(answer, events) or not kept:
                _dropped(key, answer, events)
                raise _Undo
    except _Undo:
        # nothing of the decision is kept, but why the link waits is shown at once (`store.name_wait`)
        if store.name_wait(connection, key, before, now=now, known=prefetched, tried=True):
            changed.add(_told_of(prefetched, key))
        return None
    if _shows_new(before, answer):
        changed.add(_told_of(prefetched, key))
    return events


PATIENCE = (0.02, 0.05, 0.1, 0.2, 0.3)
"""The waits in seconds between the tries of a patient decision (`decide_finished`): the audit lock is held for single
decisions and requests, each within 100 ms."""
READY_JOB = "prflow.ready"
"""The job that writes the hub's Ready (`agent_hub.prflow.ready.JOB`)."""


def _decided(
    pool: Any, key: Key, now: datetime, tried: list[bool], *, patient: bool, changed: set[Told]
) -> list[str] | None:
    """`_decide_one` in a transaction of its own; `patient`: again after each wait of `PATIENCE` while another
    transaction holds the audit lock or the link's row. `changed` gets the pages of a change it committed."""
    found: set[Told] = set()
    events = _patiently(pool, lambda connection: _decide_one(connection, key, now, tried, found), patient=patient)
    changed |= found
    return events


def _tell_pages(told: set[Told]) -> None:
    """After the commits of a pass or of `name_waits`: the open pages of the organizations of `told`, of which a link
    shows another reason now, learn of it as of a device's report. The lists read the rows of the job
    `contexts.link_states`, so it begins now and sends one frame `pulls` per organization once those of the named
    workgroups are stored (`linkstates.wake_to_tell`). Nothing without a change."""
    from agent_hub.contexts import linkstates  # noqa: PLC0415 - `contexts` reaches this module through its imports

    if told:
        linkstates.wake_to_tell({(org, wg) for org, wg, _link in told}, [(wg, link) for _org, wg, link in told])


def _patiently[T](pool: Any, work: Callable[[Connection], T], *, patient: bool) -> T:
    """`work` in a transaction of its own (`_decided`, `name_waits`)."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the hub's pool helper, as `hubfacts.build_due`

    for wait in PATIENCE if patient else ():
        try:
            with transaction(pool) as connection:
                return work(connection)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            time.sleep(wait)  # outside the transaction: nothing is held meanwhile
    with transaction(pool) as connection:
        return work(connection)


_UNNAMED: dict[Pull, int] = {}
"""The pull requests of which a link is still to be named, the oldest first, each with its failed tries (`NAME_TRIES`):
another transaction held a lock, or the links read at once did not reach it (`_name_links`), or an error ended its name
after a build or in a sweep (`_name_pulls`). The next sweep names them (`_name_left`). Memory only, under
`_WAITING_LOCK`, at most `WAITING_MAX`; one forgotten there, after its tries or by a restart is named by its next
changed build or a device's report."""
NAME_TRIES = 12
"""How often an error may end the name of a pull request's link before the sweeps leave it (`_name_pulls`), about a
minute of sweeps: a failure that passes is repaired, a lasting one is not tried and logged for ever. A held lock, a
pool without a free connection and links that could not be read are no try of the link."""


def _name_one(connection: Connection, key: Key, now: datetime) -> Told | None:
    """`store.name_wait` of one link with the locks of `_decide_one`, none of them waited for; whose pages are told of a
    link that changed."""
    if connection.execute(_KEY_SHARE, key).fetchone() is None:
        return None
    try_audit_lock(connection)
    known = store.prefetch(connection, [key], now)
    named = store.name_wait(connection, key, known.locked.get(key), now=now, known=known)
    return _told_of(known, key) if named else None


def name_waits(pool: Any, clock: Any, pulls: Collection[Pull], *, patient: bool = False, passed: bool = False) -> int:
    """Name why the links of `pulls` wait after a build that changed them, for the pull requests no pass decides - one
    with a red check or a merge blocker of Review 2 is not finished (`_FINISHED_PULLS`) -, so their pages show it
    without a device's report (`store.name_wait`: it decides, orders and tells nothing). `passed`: a pass just read
    them (`decide_finished` with `pulls`), so those in the waiting list are named or due already. The links that
    changed; the first error of a link is raised once every other link had its turn, and the sweeps try its pull request
    again (`_name_pulls`)."""
    with _WAITING_LOCK:
        wanted = {pull: 0 for pull in pulls if not (passed and pull in WAITING)}
    return _name_pulls(pool, clock, wanted, patient=patient)


def _name_pulls(pool: Any, clock: Any, pulls: Mapping[Pull, int], *, patient: bool = False) -> int:
    """Name the links of `pulls`, each with its failed tries so far (`_name_links`): the number of those that changed.
    One with a link whose name failed waits for the next sweep, behind the others, up to `NAME_TRIES`, and the first
    error is raised; all of them wait when the links could not be read."""
    try:
        named, failed = _name_links(pool, clock, list(pulls), patient=patient)
    except Exception:
        for pull, tries in pulls.items():
            _unnamed(pull, tries)
        raise
    for pull, error in failed.items():
        tries = pulls.get(pull, 0) + (0 if isinstance(error, PoolTimeout) else 1)
        if tries < NAME_TRIES:
            _unnamed(pull, tries)
    if failed:
        raise next(iter(failed.values()))
    return named


def _name_links(
    pool: Any, clock: Any, pulls: list[Pull], *, patient: bool = False
) -> tuple[int, dict[Pull, Exception]]:
    """Name the links of `pulls` (`name_waits`), at most `SCAN_LIMIT` at once: the number of those that changed, and the
    pull requests with a link whose name failed, each with its first error. An error ends only the name of its own link,
    so a lasting one hides no other link; without a free connection of the pool none of the rest is tried. The pull
    requests the links read do not reach in full, and those of a held lock, wait for the next sweep (`_unnamed`)."""
    if not pulls or not merging_policy.hands_over():
        return 0, {}
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the hub's pool helper, as `hubfacts.build_due`

    now = clock()
    of = {"repos": [pull[0] for pull in pulls], "numbers": [pull[1] for pull in pulls], "limit": SCAN_LIMIT}
    with transaction(pool) as connection:
        connection.execute(NO_JIT)
        rows = connection.execute(_LINKS_OF, of).fetchall()
    if len(rows) >= SCAN_LIMIT:
        # cut off at the pull request of the last link (its place counts from 1), which may have more; of each one at
        # most `ROWS_PER_PULL` links are read, so every call gets through some
        for pull in pulls[int(rows[-1][3]) - 1 :]:
            _unnamed(pull)
    named: list[Told] = []
    failed: dict[Pull, Exception] = {}
    try:
        for place, (wg, epoch, tag, _turn, repo, number) in enumerate(rows):
            pull = (repo, int(number))
            work = partial(_name_one, key=(str(wg), int(epoch), str(tag)), now=now)
            try:
                told = _patiently(pool, work, patient=patient)
            except (AuditHeld, psycopg.errors.LockNotAvailable):
                _unnamed(pull)
            except PoolTimeout as error:
                for left in rows[place:]:
                    failed.setdefault((left[4], int(left[5])), error)
                break
            except Exception as error:  # the first one is raised by the caller once every other link had its turn
                LOG.exception("automerge.hub_decide name of %s#%d failed", *pull)
                failed.setdefault(pull, error)
            else:
                if told is not None:
                    named.append(told)
    finally:
        _tell_pages(set(named))
    return len(named), failed


def _unnamed(pull: Pull, tries: int = 0) -> None:
    """Keep `pull` with its failed tries for the next sweep (`_UNNAMED`)."""
    with _WAITING_LOCK:
        _UNNAMED[pull] = tries
        while len(_UNNAMED) > WAITING_MAX:
            del _UNNAMED[next(iter(_UNNAMED))]


def _name_left(pool: Any, clock: Any) -> int:
    """Name the links an earlier call left (`_UNNAMED`), at most `SCAN_LIMIT` pull requests; without any no
    statement."""
    with _WAITING_LOCK:
        left = dict(itertools.islice(_UNNAMED.items(), SCAN_LIMIT))
        for pull in left:
            del _UNNAMED[pull]
    return _name_pulls(pool, clock, left)


def begin_ready(pulls: Iterable[Pull]) -> None:
    """After the commit of a Ready the hub ordered for each of `pulls`, whichever path recorded it: the job that builds
    the facts it needs (`agent_hub.pulls.ready`) and the one that writes it begin at once (ADR-2939 point 2).

    Both, because a change between the facts the order was decided on and its commit was an event without an order: the
    builder left that draft to the reader and forgot the event (`hubfacts._ORDERED`), and the writer defers on the old
    facts (Review 2 of #5550). The pull request is named again, so a pass that runs already takes it as well. Nothing is
    built where nothing changed: the order itself makes no facts due (KONZEPT E-93). A job no loop of this process runs
    is logged with the pull request: the order then waits for a timed pass (E-105 point 6)."""
    named = tuple(pulls)
    if not named:
        return
    TOLD.tell(named)
    for job in (FACTS_JOB, READY_JOB):
        if not wake(job):
            for repo_id, number in named:
                LOG.warning(
                    "event lost: the ordered Ready of %s#%d began no pass of %s and waits for its timer",
                    repo_id,
                    number,
                    job,
                )


def wake_writers(events: Collection[str], acted: Iterable[tuple[Pull, Collection[str]]] = ()) -> None:
    """After the commit of a device's report: the jobs that carry out what it decided (`store.decide`, its `events`, and
    `acted` those of each pull request) begin at once, as after a decision of the hub's own (`decide_finished`)."""
    begin_ready(pull for pull, of in acted if store.READIED in of)
    if "ordered" in events:
        wake(EXECUTE_JOB)


def note_end(pull: Pull, events: Collection[str]) -> bool:
    """After the commit of a decision of a link of `pull`: whether its `events` took the outcome of an attempt or
    stopped the link (`OUTCOMES`). The coordinator's next step of the pull request is due then (`noted.note_pull`)."""
    if not OUTCOMES.intersection(events):
        return False
    noted.note_pull(pull)
    return True


def _settle(
    read: Read,
    decided: set[Key],
    ordered: set[Pull],
    now: datetime,
    generation: int,
    *,
    mark: int | None = None,
    ended: Collection[Pull] = (),
) -> None:
    """Where each pull request the pass read goes in the waiting list (module docstring, "Finding and order are two
    things"), by the state rules of an entry (`Waiting`, rules 2 to 5). `mark`: the pass's mark (`_mark`, rule 1); none
    in a test of one pass alone, which then counts as the newest read.

    A pass whose read is not older than the entry (rule 2) settles it: one no longer finished or not the hub's leaves
    the list (the windows find it again when it is); one it went through in full (every link of it to decide decided,
    or none) with a live attempt is asked in turn whether the attempt ended (`_asked_live`); one it went through in full
    otherwise waits `TRIED_SECONDS` on this build, with the workgroups of its links (`again`) - but not when a write
    overtook the pass (`_GENERATION`): what it decided on the state before the write is decided again in the next sweep;
    one that waited, or that a build named, is due now with a new turn; one due already is `_unfinished`. A pass whose
    read is older leaves the entry as it is, but for what it wrote to the database itself (rule 3): one it handed an
    attempt of (`ordered`) is asked in turn, one of which it took an attempt's outcome (`ended`) is due now. Every order
    of two overlapping passes and the sweep after them is `test_two_overlapping_passes_keep_every_invariant` of
    `test_hubdecide_again.py`."""
    wgs: dict[Pull, set[str]] = {}
    through: dict[Pull, set[Key]] = {pull: set(keys) for pull, keys in read.before.items()}
    for key, _built, pull in read.found:
        wgs.setdefault(pull, set()).add(key[0])
        if key in decided:
            through.setdefault(pull, set()).add(key)
    with _WAITING_LOCK:
        overtaken = generation != _GENERATION[0]
        stamp = mark if mark is not None else next(_TURNS)
        for pull in read.taken:
            entry = WAITING.get(pull)
            if pull not in read.pulled and entry is not None and entry.seen <= stamp:
                del WAITING[pull]  # rule 2: never one a newer read found finished, a live attempt included
                _keep_marks(pull, stamp)  # rule 8: no older pass enters it again as if it were the newest read
        for pull, built in read.pulled.items():
            entry = _entry_of(pull, built, stamp)
            keys = read.examined.get(pull)
            gone = frozenset(through.get(pull, ()))
            of = frozenset(wgs.get(pull, set()) | {key[0] for key in keys or ()})
            done = keys is not None and keys <= gone
            new: Waiting
            if pull in ordered:
                # rule 3: handed over, the turn after the hand-over's commit, whatever the entry holds
                turn = next(_TURNS)
                newest = built if entry is None else max(built, entry.built)
                new = Waiting(newest, turn, live=True, wgs=of, settled=turn)
            elif entry is not None and (entry.settled > stamp or entry.built > built):
                # rule 2: a newer read settled it, or the windows found a newer build since this pass read; but rule 3:
                # the outcome this pass took ended what the entry waits for, with nothing skipped (rule 5)
                new = entry
                if pull in ended and not _due(entry, now):
                    new = Waiting(max(built, entry.built), next(_TURNS), wgs=of, settled=entry.settled)
            elif done and pull in read.live:
                new = Waiting(built, next(_TURNS), live=True, wgs=of, settled=stamp)
            elif done and not overtaken:
                until = now + timedelta(seconds=TRIED_SECONDS)
                new = Waiting(built, next(_TURNS), again=True, until=until, wgs=of, settled=stamp)
            elif entry is None or not _due(entry, now):
                new = Waiting(built, next(_TURNS), wgs=of, decided=gone, generation=generation, settled=stamp)
            else:
                new = _unfinished(entry, built, gone, generation, stamp, named=read.named)
            seen = max(stamp, new.settled, new.seen, 0 if entry is None else entry.seen)
            WAITING[pull] = new._replace(seen=seen)  # rule 2: this read found it finished
        _bounded(now)


def _unfinished(
    entry: Waiting, built: datetime, gone: frozenset[Key], generation: int, stamp: int, *, named: bool
) -> Waiting:
    """A due pull request the pass did not go through in full (`_settle`), of the build the pass read or an older one.
    Split by this pass: due now with its turn and the links it decided, also one that was due again (Review 2 of #4209
    at ac436270); overtaken, the generation no longer matches, so nothing is skipped. Taken but not reached (a lock,
    `DECIDE_PER_PASS`, `HAND_OVERS_PER_PASS`, rule 4): it stays as it was, so it never stands ahead of one a write wakes
    later (Review 1 of #4320 at 3eb9e02f) - unless the pass read a newer build of it, or it is a build's own pass
    (`named`), whose build may carry facts under the same build time: it takes that build as `_enter` takes a newer one
    (due now when it was due again, its place kept when it was due now, no links skipped) and writes its mark, so no
    older pass lets it wait on the facts before the build (Review 2 of #4320)."""
    if gone:
        return entry._replace(built=built, again=False, until=None, decided=gone, generation=generation, settled=stamp)
    if entry.built < built or named:
        if entry.until is not None:
            return Waiting(built, next(_TURNS), wgs=entry.wgs, settled=stamp)
        return entry._replace(built=built, decided=frozenset(), generation=generation, settled=stamp)
    return entry


def decide_finished(pool: Any, clock: Any, *, pulls: Collection[Pull] | None = None, patient: bool = False) -> int:
    """One pass (module docstring): the number of attempts handed to the merge executor. `pulls`: only these pull
    requests (a facts build that found them finished), wherever they stand in the waiting list; else the windows find
    (`_scan`), the live attempts are asked in turn (`_asked_live`) and the first due ones of the waiting list are read
    (`_taken`), all in one snapshot (`SNAPSHOT`). `patient`: a lock another transaction holds is asked for again for a
    moment (`PATIENCE`), so the decision an event asked for does not wait for the next sweep. The jobs that carry the
    decisions out begin at once (`agent_hub.jobs.wake`). A build's own pass that leaves one of `pulls` undecided - a
    lock, a bound, a write that overtook it, an error - has it decided by a sweep that begins at once, never after
    `TRIED_SECONDS`: what the build kept was decided by nobody yet (`_left_undecided`, `_undecided`)."""
    if not merging_policy.hands_over():
        return 0
    if pulls is None:
        return _one_pass(pool, clock, None, patient=patient)
    try:
        handed = _one_pass(pool, clock, pulls, patient=patient)
    except Exception:
        _undecided(pulls)
        raise
    if _left_undecided(pulls, clock()):
        wake(JOB)
    return handed


def _left_undecided(pulls: Collection[Pull], now: datetime) -> bool:
    """Whether one of `pulls` is due after the pass of its own build: that pass did not go through it in full."""
    with _WAITING_LOCK:
        return any((entry := WAITING.get(pull)) is not None and _due(entry, now) for pull in pulls)


def _undecided(pulls: Collection[Pull]) -> None:
    """After an error ended the pass of a build of `pulls`: the ones that wait are due now and the sweep begins at once.
    The mark of the build is taken (again), so no older pass lets them wait on the facts before the build (`Waiting`
    rules 2 and 7); one with a live attempt stays asked in turn, one without an entry is found by the windows of that
    sweep."""
    _mark(pulls)
    with _WAITING_LOCK:
        for pull in pulls:
            entry = WAITING.get(pull)
            if entry is not None and not entry.live and entry.until is not None:
                WAITING[pull] = entry._replace(again=False, until=None, turn=next(_TURNS))
    unlinked.free(pulls)
    wake(JOB)


def _one_pass(pool: Any, clock: Any, pulls: Collection[Pull] | None, *, patient: bool) -> int:
    """The pass of `decide_finished`, which says what it does."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the hub's pool helper, as `hubfacts.build_due`

    now = clock()
    with transaction(pool) as connection:  # the pass sees the age of each newest kept read itself (`heads.expire`)
        expired = heads.expire(connection, now)
    asked.repos(expired)  # after the commit: what the pages show of them is stored anew
    generation = _generation()  # before the candidates: a write after this read is never lost (`_settle`)
    # before the snapshot: what another pass settles after it is kept (`_settle`); a build's pass voids skipped links
    mark = _mark(() if pulls is None else pulls)
    read = _read_pass(transaction, pool, now, mark, pulls)
    changed: set[Told] = set()
    try:
        went = _decide_links(pool, read, now, pulls=pulls, patient=patient, changed=changed)
    finally:
        _tell_pages(changed)  # also of those committed before an error ends the pass
    _settle(read, went.decided, went.ordered, now, generation, mark=mark, ended=went.ended)
    handed = went.handed + _decide_unlinked(transaction, pool, now, pulls)
    if handed:
        wake(EXECUTE_JOB)
        LOG.info("automerge.hub_decide handed=%d", handed)
    return handed


Opener = Callable[[Any], AbstractContextManager[Connection]]
"""The hub's pool helper `agent_hub.db.pool.transaction`, which `decide_finished` imports and hands to its helpers."""


@dataclass
class _Went:
    """What the links of one pass came to (`_decide_links`), for `_settle` and the count of `decide_finished`."""

    tried: list[bool] = field(default_factory=list)
    """The hand-overs the pass tried, shared by its links (`_decide_one`)."""
    handed: int = 0
    """The attempts handed to the merge executor."""
    decided: set[Key] = field(default_factory=set)
    """Every link the pass went through, whatever it decided."""
    ordered: set[Pull] = field(default_factory=set)
    """The pull requests of which the pass handed an attempt over."""
    ended: set[Pull] = field(default_factory=set)
    """The pull requests of which the pass took an attempt's outcome."""


def _read_pass(transaction: Opener, pool: Any, now: datetime, mark: int, pulls: Collection[Pull] | None) -> Read:
    """The reads of a pass in one snapshot (`decide_finished`, `transaction` its pool helper): the windows and the live
    attempts in a sweep, then the candidates."""
    with transaction(pool) as connection:
        connection.execute(SNAPSHOT)
        connection.execute(NO_JIT)
        if pulls is None:
            _scan(connection, now, mark=mark)
            _asked_live(connection)
        return _candidates(connection, now, pulls)


def _decide_links(
    pool: Any, read: Read, now: datetime, *, pulls: Collection[Pull] | None, patient: bool, changed: set[Told]
) -> _Went:
    """Decide the links the pass read, in their order (`decide_finished`), until a bound or a lock ends the pass;
    `changed` gets the pages of the links that show something new (`_tell_pages`)."""
    went = _Went()
    # the first place of a sweep (`_taken`): the newest build, set aside at a lock or its share of hand-overs
    first = read.taken[0] if pulls is None and len(read.taken) > 1 else None
    aside: set[Pull] = set()
    for key, _built, pull in read.found:
        if pull in aside:
            continue
        share = HAND_OVERS_PER_PASS - 1 if pull == first else HAND_OVERS_PER_PASS
        if len(went.tried) >= share:
            if pull == first:  # its share used: one try is always left for the longest due
                aside.add(pull)
                continue
            break
        try:
            events = _decided(pool, key, now, went.tried, patient=patient, changed=changed)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            # another transaction holds the audit lock or the link's row: this link's transaction is rolled back; the
            # next pass (at once after a build's own, else `SWEEP_SECONDS`) decides it and the rest of this one, which
            # stay due at their place. A lock
            # at the first place sets that pull request aside, so the longest due behind it is tried all the same
            if pull == first:
                aside.add(pull)
                continue
            break
        went.decided.add(key)
        if events is not REMOVED and events is not None:
            _count(went, pull, events)
    return went


def _count(went: _Went, pull: Pull, events: list[str]) -> None:
    """Note what one kept decision of the pass did (`_decide_links`)."""
    for event in events:
        metrics.count(event)
    if note_end(pull, events):
        went.ended.add(pull)  # this pass took the outcome of an attempt of it: settled here whoever settled it before
    if "ordered" not in events:
        # a Ready, nothing more to decide until the reader sees it out of draft; or an outcome taken that orders
        # nothing on these facts
        if store.READIED in events:
            begin_ready([pull])
        return
    went.ordered.add(pull)  # its attempt is live now: asked in turn whether it ended (`_asked_live`)
    went.handed += 1  # kept with `ordered` only when the order reached the executor (`_unhanded_order`)


def _decide_unlinked(transaction: Opener, pool: Any, now: datetime, pulls: Collection[Pull] | None) -> int:
    """After the links (`decide_finished`, `transaction` its pool helper): the pull requests without a link
    (`agent_hub.automerge.unlinked`); the attempts handed over. One a build named that a lock kept from its decision is
    left alone no longer, and the sweep that decides it begins at once."""
    with transaction(pool) as connection:
        owned, windows = _unlinked(connection, now, pulls)
    seen: list[tuple[UUID, int]] = []
    handed = unlinked.decide(pool, now, owned, seen)
    _advance(windows, seen)
    if pulls is not None and (missed := set(owned).difference(seen)):
        unlinked.free(missed)
        wake(JOB)
    return handed


def sweep(context: Any) -> int:
    """The job `automerge.hub_decide` (`agent_hub.automerge.jobs`): the merge constraints of the workgroups first - the
    admins of those that stay without current ones learn of it (`notifications.constraints.overdue`), whether or not a
    merge waits, and the ordered merges refused for it alone are taken up again once they are current
    (`merging.resume.take_up`) -, then the finished pull requests. It is patient with a lock (`PATIENCE`): it runs on a
    thread of its own that no build waits for, and a write or a build may have begun it for one decision."""
    constraints_alarm.overdue(context.pool, context.clock())
    resume.take_up(context.pool, context.clock)
    handed = decide_finished(context.pool, context.clock, patient=True)
    _name_left(context.pool, context.clock)
    return handed
