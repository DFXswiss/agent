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
  end is taken without a device's report, also when it refused a head that was pushed over meanwhile), of an open
  pull request that is no draft and may be finished by the reader's rows
  (`hubfacts.FINISHED`: Review 1 and Review 2 of exactly its head without a defect, no failed check), in a listed,
  coordinated repository, whose kept facts are of that head, without a failure, at most `hubfacts.MAX_AGE_S` old and
  built after the reader's newest change, and which comes from an admin or lies where an admin's merge order is open
  (`BY_ADMIN`), so the pull requests a person merges take no place of the others. This only chooses what to decide: the
  decision itself is the report's.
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
  the pass counts no refusal of its own queue and stops no link for it. A refusal keeps its
  facts and `MAX_REFUSALS` of one head stop the link (`store._against_head`), so the same head is never ordered again
  in a loop, and a `stopped` link stays stopped until a person sets it again (ADR-695 section 7). Any
  other decision is rolled back to its savepoint, so the device's next report decides it as before and nothing it alone
  delivers is marked delivered. A draft's Ready is decided in the device's report as well: since WP-29b (#1939) the hub
  writes it itself there (`store._readied`, its `ready` intent of the mode `hub`) and the report tells the task, while
  this pass keeps no Ready (its intent is rolled back with the decision) - but while the switch `hub_self_merge` is on
  (`agent_hub.automerge.selfmerge`): then the pass also takes the finished drafts (`_FINISHED_DRAFTS`) and the pull
  requests whose Review 2 follows the merge (`_REVIEWED_ONCE`), and keeps the hub's Ready of a draft (`_readied_only`),
  so a finished draft needs no device's report, nor does the next attempt after a hub Ready that ended without the write
  (`store._ready_failed`, at most `readying.MAX_ATTEMPTS` per head). A link decided without an order is left alone by
  the sweep on the same build of its facts for `TRIED_SECONDS` (`TRIED`); a build that names its pull request decides it
  at once, also when it kept the facts of the build before (`hubfacts._carry`, ADR-3487). A Ready or a notice about it
  that is rolled back leaves no audit row, so the hub's log names it (`_dropped`).
- **Decided again at once** (`again`): a write that may let a waiting link pass without a new build of its facts - a
  freeze ended, a person's setting of a link (also the end of a wait for a person), the workgroup switch, a merge
  order made or ended, a merge rule saved, and an earlier pull request of the repository that is no longer open
  (`agent_hub.pulls.handoff`) - drops the links it concerns from `TRIED` after its commit and wakes the job
  `automerge.hub_decide` (`JOB`, wakeable), so the next sweep decides them at once instead of after `TRIED_SECONDS`:
  their pull requests are due (`_DUE`) and read by name, wherever the cursor stands, and `every` begins the windows
  at the start again, for pull requests no pass remembered (a member's that a new merge order covers).
  The hub runs as one process (runbooks/hub-operation.md), so the writer and the job share `TRIED` and the wake
  (`agent_hub.jobs.wake`); the sweep's period stays the safety net.
- **Bounds**: each statement of the pull requests - one while the switch `hub_self_merge` is off, three while it is on
  (`_FINISHED_PULLS`, `_FINISHED_DRAFTS`, `_REVIEWED_ONCE`) - walks at most `FINISHED_WINDOW_LIMIT` keys of its partial
  index after its cursor (`_FINISHED_AFTER`), whatever of them qualifies; before them a pass reads by name at most
  `DUE_LIMIT` pull requests that are due (`_DUE`: woken by `again`, their time left alone ended, or their live attempt
  ended, `_LIVE`). Of the hub's pull requests the pass takes at most `SCAN_LIMIT`: the due ones first, then those of
  the windows, those a pass examined in full on the same build without an order after all others (`TRIED_PULLS`,
  `_TRIED_PULL`: every link of it to decide was decided without one, it had none, or its links hold live attempts),
  so ones that wait or have nothing to decide never hide one that is ready; a pull request with a link not decided yet
  is never put back -, then at most `SCAN_LIMIT` links of them - of each pull request its `ROWS_PER_PULL` newest task
  links - and `DECIDE_PER_PASS` decided per pass, the newest build first, and at most `HAND_OVERS_PER_PASS` hand-overs
  are tried per pass (the hub's own bound in place of a report's `store.HAND_OVERS_PER_REPORT`). The cursor passes
  every pull request the pass went through and every one put back, whose return `_DUE` holds, so it never stands
  still (Review 2 of #4209). Each link's transaction holds the audit lock only for its own decision, and takes it
  without waiting: while another transaction holds it the pass ends and the next one goes on (`AuditHeld`).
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

import logging
import threading
import time
from collections.abc import Collection
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditHeld, try_audit_lock
from agent_hub.automerge import hubfacts, metrics, owners, selfmerge, store, unlinked
from agent_hub.jobs import wake
from agent_hub.merging import policy as merging_policy
from agent_hub.merging.requests import EXECUTE_JOB

LOG = logging.getLogger("agent_hub.automerge")
Connection = psycopg.Connection[Any]
Key = store.Key

SWEEP_SECONDS = 5.0
"""The period of the job `automerge.hub_decide` (`agent_hub.automerge.jobs`)."""
SCAN_LIMIT = 40
"""The most pull requests of the hub's a pass takes from the windows of its statements (`_FINISHED_PULLS`, and while
the switch `hub_self_merge` is on `_FINISHED_DRAFTS` and `_REVIEWED_ONCE` as well, each `FINISHED_WINDOW_LIMIT`), the
newest build first, and the most links it reads of them (`_LINKS_OF`)."""
ROWS_PER_PULL = 10
"""The newest task links of a pull request `_LINKS_OF` reads (`core_pull_task_pull`): they name the links of the
sessions that work on it now, and the executor keeps one live request per pull request whichever link orders it, so a
pull request's older links are never needed and its history never makes the statement slower."""
DECIDE_PER_PASS = 20
"""The most links one pass decides (one transaction each)."""
HAND_OVERS_PER_PASS = 10
"""The most hand-overs to the merge executor one pass tries, in place of a report's `store.HAND_OVERS_PER_REPORT`."""
TRIED_MAX = 20_000
"""The memory bound of `TRIED` (`tests/platform/fixed_limits.json`): at the bound it is emptied, which costs only a
decision again."""
TRIED_PULLS_MAX = 1_000
"""The most pull requests read after the others that one statement names (`TRIED_PULLS`, `_TRIED_PULL`,
`_pulls_left_alone`), those of the newest builds: the bound `test_hubdecide_timing.py` measures (`LEFT_ALONE`). A pull
request beyond it is only no longer read after the others; its links are still left alone by `TRIED`."""
TRIED_SECONDS = 60.0
"""How long the sweep leaves a link it decided without an order on the same build of its facts (`TRIED`): what held it
may pass without a new build; the writes of the hub that let it pass end the wait at once (`again`: a freeze ended, a
person's setting or new merge order, the workgroup switch, a merge rule, an earlier pull request closed), so this time
is only the safety net for a condition no such write announces - a busy pull request, another live request -, well
within the two minutes the pull request should take from finished to merged; a build that ended decides it at once
(`decide_finished` with `pulls`)."""
Pull = tuple[UUID, int]
TRIED: dict[Key, tuple[datetime, datetime, Pull | None]] = {}
"""The links of this process the hub decided without an order: the build time of the facts it decided on, until when
it is left alone (`TRIED_SECONDS`) and the pull request of that build (`again` with `repo`; the scan's order follows
`TRIED_PULLS`). Memory only; a miss costs one
decision that is rolled back. Read and changed only under `_TRIED_LOCK`: the job `automerge.hub_decide`, the reader's
pass (`hubfacts.build_due`) and the writers that call `again` run in several threads of the hub (Review 2 of #2083 at
aa7aca36)."""
TRIED_PULLS: dict[Pull, tuple[datetime, datetime, frozenset[str]]] = {}
"""The pull requests of this process a pass examined in full on a build without an order (`Examined`, Review 2 of
#3843): the build, until when the scan reads them after all others (`TRIED_SECONDS`, `_TRIED_PULL`) and the workgroups
of the links it decided of them (none: the pull request had no link to decide - its links are stopped, merging, ended
or left alone). A pull request is never demoted for one remembered link while another link of it was not decided, and
one without a link to decide is demoted as well, so neither fills `SCAN_LIMIT` before a ready one. Memory only, bounded
like `TRIED` (`TRIED_MAX`); read and changed only under `_TRIED_LOCK`."""
_TRIED_LOCK = threading.Lock()
_GENERATION = [0]
"""Raised by every `again` under `_TRIED_LOCK`: a pass reads it before its candidates (`_generation`) and remembers
nothing once it changed (`_remember`), so a link it read before a write is never left alone after the write emptied
`TRIED` (the lost wake: it would wait `TRIED_SECONDS`)."""
JOB = "automerge.hub_decide"
"""The job of the sweep (`agent_hub.automerge.jobs`), wakeable: `again` begins its next pass at once."""

_ORDERED = (
    "EXISTS (SELECT 1 FROM hub.auto_merge_order ao WHERE ao.ended_at IS NULL AND ao.repo = p.full_name"
    " AND ao.base = p.base)"
)
BY_ADMIN = "(" + owners.ADMIN_OR_OWNER + " OR " + _ORDERED + ")"
"""The hub may merge the pull request by itself: it comes from an admin or from a person whose pull requests it merges
at once (`agent_hub.automerge.owners`), or an admin's merge order is open for its repository and base (whether that
order covers it, the decision says: `orders.COVERING`)."""
_TRIED_PULL = (
    "(p.repo_id, p.number, f.built_at) IN (SELECT * FROM unnest(%(tried_repos)s::uuid[], %(tried_numbers)s::int[],"
    " %(tried_builts)s::timestamptz[]) t(repo, number, built))"
)
"""The pull request's build is one a pass examined in full without an order (`TRIED_PULLS`, `_pulls_left_alone`): such
pull requests come after all others, so more than `SCAN_LIMIT` newer ones that wait never hide one that is ready. One
hashed look-up per row of at most `TRIED_PULLS_MAX` pull requests; empty for a build's own pull requests (`pulls`)."""
FINISHED_WINDOW_LIMIT = 100
"""The most keys one statement of the link path walks in a pass (`_FINISHED_PULLS`, `_FINISHED_DRAFTS`,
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


def _walk(where: LiteralString) -> LiteralString:
    """The window of a statement of the link path (`FINISHED_WINDOW_LIMIT`): the next keys of the partial index of
    `where` after the cursor (`after_*`), or of the pull requests a build or `_DUE` names (`{pulls}`), and their
    repository; what qualifies is asked of those keys alone (`ok`)."""
    return (
        " FROM (SELECT p.repo_id, p.number, p.org_id, p.base, p.head_sha, p.changed_at FROM hub.core_pull p WHERE "
        + where
        + " AND (p.repo_id, p.number) > (%(after_repo)s::uuid, %(after_number)s::int){pulls}"
        " ORDER BY p.repo_id, p.number LIMIT {window}) p JOIN hub.core_repo r ON r.id = p.repo_id"
    )


_OK = "f.built_at IS NOT NULL AND r.unlisted_at IS NULL AND r.coordinated" + _WITH_TASK
"""A key of the window qualifies: fresh facts of its head (`_FINISHED_FACTS`), a listed coordinated repository and a
task link (`_WITH_TASK`)."""
_FINISHED_PULLS = (
    "SELECT p.repo_id, p.number, p.built_at, p.left_alone, p.ok AND " + BY_ADMIN + " AS mine FROM ("
    "SELECT p.repo_id, p.number, f.built_at, p.org_id, p.base, r.full_name,"
    f" {_TRIED_PULL} AS left_alone, ({_OK}) AS ok"
    + _walk("p.state = 'open' AND NOT p.draft AND " + hubfacts.FINISHED)
    + _FINISHED_FACTS
    + ") p ORDER BY p.repo_id, p.number"
)
"""The pull requests that may be finished by the hub's own records (module docstring, "Which links"): a window of at
most `FINISHED_WINDOW_LIMIT` keys after the statement's cursor in the order of their keys, through the partial index
`core_pull_finished`, the facts of each by their key (`_FINISHED_FACTS`), each with whether a pass examined it in full
on the same build (`_TRIED_PULL`) and whether it qualifies and the hub may merge it by itself (`_OK`, `BY_ADMIN`; the
`AND` asks `BY_ADMIN` only of one that qualifies). Every key of the window is answered, so the cursor passes those that
do not qualify. `_candidates` keeps the hub's, at most `SCAN_LIMIT`, those examined in full last and the newest build
first, so those of a member, which wait for a person, take no place of an admin's. No statement reads more than its
window, however many pull requests are finished; `_FINISHED_AFTER` says after how many sweeps each is read, and a
pull request that has just become finished is decided at once by the build that found it (`decide_finished` with
`pulls`)."""
_FINISHED_DRAFTS = _FINISHED_PULLS.replace("NOT p.draft", "p.draft", 1)
"""The same for the drafts, read only while the switch `hub_self_merge` is on, through the partial index
`core_pull_finished_draft`."""
_REVIEWED_ONCE = (
    "SELECT p.repo_id, p.number, p.built_at, p.left_alone,"
    f" p.ok AND ({owners.ADMIN_OR_OWNER} OR (p.pulls = 'all' AND {_ORDERED})) AS mine FROM ("
    "SELECT p.org_id, p.repo_id, p.number, p.base, r.full_name, f.built_at, mr.pulls,"
    f" {_TRIED_PULL} AS left_alone, (mr.org_id IS NOT NULL AND {_OK}) AS ok"
    + _walk(
        "p.state = 'open' AND p.review1_on_head AND p.review1_result = 'no_defect' AND p.ci <> 'failure'"
        " AND (p.review2_on_head AND p.review2_result = 'defects') IS NOT TRUE"
    )
    + " LEFT JOIN hub.core_merge_rule mr ON mr.org_id = r.org_id AND mr.repo = lower(r.full_name)"
    " AND mr.base = p.base AND mr.merge_after = 'review1'" + _FINISHED_FACTS + ") p ORDER BY p.repo_id, p.number"
)
"""The same for the pull requests, drafts or not, whose Review 2 follows the merge by the setting of their repository
and base (`agent_hub.automerge.mergerules`; without such a rule a key does not qualify): a clean Review 1 is enough,
but for a head whose Review 2 has defects: the decision holds it, so it takes no place of another one. Whose they are
is asked as above (`BY_ADMIN`; under a rule for `admins` a merge order does not stand in for it), of its window alone.
Read only while the switch `hub_self_merge` is on, through the partial index `core_pull_review1_clean`. Before its
window it asked the 1,000 newest of all fresh ones and so hid an older one until its facts were renewed."""
FINISHED_STATEMENTS = {"pulls": _FINISHED_PULLS, "drafts": _FINISHED_DRAFTS, "reviewed": _REVIEWED_ONCE}
"""The statements of the link path by the name of their cursor (`_FINISHED_AFTER`); the last two only while the switch
`hub_self_merge` is on."""
FINISHED_START = (UUID(int=0), 0)
"""The cursor before every key: a window from the start."""
_FINISHED_AFTER: dict[str, tuple[UUID, int]] = {}
"""The cursor of each statement of `_candidates` in this process, as `_UNLINKED_AFTER` for the pass over the pull
requests without a link: the key after which its next window begins. After a pass it moves past every key of the
window, but never past one of the hub's that the pass neither went through in full nor put back (`_advance_finished`):
that one heads the next window. One put back (`TRIED_PULLS`) it passes, because its return is due without the cursor
(`_DUE`: when its time left alone ends, when a write wakes it, when its live attempt ends). A window shorter than
`FINISHED_WINDOW_LIMIT` keys ends the round, and the next one begins at the start (`FINISHED_START`); `again` with
`every` begins it at the start at once. A pass that a write overtook (`_GENERATION`) moves no cursor. A build's own
pull requests (`pulls`) and the due ones are read by name and move no cursor. Memory only, read and changed under
`_TRIED_LOCK`; a restart begins at the start.

So each finished pull request of the hub is read again after at most this many sweeps (Review 2 of #4209; develop
before #4209 read all of them in every sweep, ordered by build, the first `SCAN_LIMIT` taken):
- ready, never decided (after a restart, or no build named it): within one round, the windows from the cursor to it,
  each sweep going on past every key it went through - at most the keys before it divided by `FINISHED_WINDOW_LIMIT`,
  plus one sweep for each `SCAN_LIMIT - DUE_LIMIT` of the hub's of one window that are neither decided nor put back;
- just finished: at once, by the build that found it (`decide_finished` with `pulls`), as before;
- waiting (decided without an order, `TRIED`) or put back (`TRIED_PULLS`): in the first sweep after `TRIED_SECONDS`,
  read by name, as develop did;
- with a live attempt: put back, and in the sweep that sees the end of its attempt (`_LIVE`, every sweep for up to
  `LIVE_LIMIT` of them) read by name, so it never fills `SCAN_LIMIT` before a ready one (develop: after
  `TRIED_SECONDS`);
- woken by `again` (a remembered link of its scope): in the next sweep, read by name, as develop did; `every` begins
  the windows at the start for those no pass remembered (develop: the next sweep);
- a write during a sweep: that sweep remembers nothing and moves no cursor, and what the write woke is due;
- not the hub's (a member's) or without a task link: never taken; the window passes it at the cost of one key;
- restart: as ready, within one round."""
FinishedWindow = tuple[str, list[Pull], set[Pull], set[Pull]]
"""One statement's window of a sweep: the cursor's name, the keys it walked in their order, those of the hub and those
of the hub put back (`TRIED_PULLS`)."""
DUE_LIMIT = 20
"""The most due pull requests (`_DUE`) a pass reads by name before the windows: half of `SCAN_LIMIT`, so the windows
always keep the other half and the cursor goes on however many are due."""
_DUE: dict[Pull, None] = {}
"""The pull requests to read by name in the next passes, oldest first, whatever the cursor (`_FINISHED_AFTER`): their
links were woken by `again`, their time left alone ended (`_left_alone`, `_pulls_left_alone`) or their live attempt
ended (`_LIVE`). A pass takes at most `DUE_LIMIT` of them, and puts back those it did not go through in full. Memory
only, at most `TRIED_MAX` (the oldest dropped first, read again within a round); read and changed under
`_TRIED_LOCK`."""
LIVE_LIMIT = 100
"""The most pull requests with a live attempt (`_LIVE`) one pass asks whether it ended (`_LIVE_OF`), the longest
asked first: a statement of the size `test_hubdecide_timing.py` measures."""
_LIVE: dict[Pull, None] = {}
"""The pull requests a pass put back for a link whose attempt is live (`_LIVE_OF`, `_examined_in_full`): no write wakes
the sweep when the executor ends it, so each pass asks for up to `LIVE_LIMIT` of them, and one whose attempt ended is
due (`_DUE`) and no longer put back. Memory only, at most `TRIED_MAX`; read and changed under `_TRIED_LOCK`."""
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
_UNLINKED_WINDOW = (
    " AND (p.repo_id, p.number) > (%(after_repo)s::uuid, %(after_number)s::int) AND " + unlinked.LEFT_OUT + "{pulls}"
    " ORDER BY p.repo_id, p.number LIMIT {window}) p ORDER BY p.repo_id, p.number"
)
NO_JIT: LiteralString = (
    "SELECT pg_catalog.set_config('jit', 'off', true),"
    " pg_catalog.set_config('plan_cache_mode', 'force_custom_plan', true)"
)
"""The statements of `_unlinked` run without JIT compilation and with a plan of their own values on every call, local to
the caller's transaction (one statement, so psycopg may prepare it). Their estimate of a window with a question per pull
request can pass `jit_above_cost`, and compiling costs more than the read of a window takes (as
`agent_hub.models.access.NO_JIT` and `agent_hub.monitoring.capacity._no_jit` found for theirs). And a connection that
prepared them (psycopg's `prepare_threshold`) built a generic plan on their eleventh call: that one call took up to
79 ms in the measuring run of #3829, every other one of the same connection 2 to 16 ms (as
`agent_hub.monitoring.rollup.OWN_PLANS` keeps its own plans)."""
_UNLINKED_FACTS = (
    " CROSS JOIN LATERAL (SELECT f.built_at FROM hub.core_pull_facts f"
    " WHERE f.repo_id = p.repo_id AND f.number = p.number"
    " AND f.head_sha = p.head_sha AND f.failure IS NULL AND f.built_at + interval '0' >= %(fresh)s"
    " AND (p.changed_at IS NULL OR p.changed_at <= f.source_read_at) OFFSET 0) f"
)
_UNLINKED_PULLS = (
    "SELECT p.repo_id, p.number, p.built_at, " + unlinked.WHOSE + " FROM ("
    "SELECT p.repo_id, p.number, f.built_at, p.org_id, p.base, r.full_name, p.head_sha FROM hub.core_pull p"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    + _UNLINKED_FACTS
    + " WHERE p.state = 'open' AND NOT p.draft AND "
    + hubfacts.FINISHED
    + " AND r.unlisted_at IS NULL AND r.coordinated"
    + _UNLINKED_WINDOW
)
_UNLINKED_DRAFTS = _UNLINKED_PULLS.replace("p.state = 'open' AND NOT p.draft", "p.state = 'open' AND p.draft", 1)
_UNLINKED_REVIEWED = (
    "SELECT p.repo_id, p.number, p.built_at, " + unlinked.WHOSE + " FROM ("
    "SELECT p.org_id, p.repo_id, p.number, p.base, r.full_name, f.built_at, mr.pulls, p.head_sha FROM hub.core_pull p"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " JOIN hub.core_merge_rule mr ON mr.org_id = r.org_id AND mr.repo = lower(r.full_name) AND mr.base = p.base"
    + _UNLINKED_FACTS
    + " WHERE p.state = 'open' AND p.review1_on_head AND p.review1_result = 'no_defect' AND p.ci <> 'failure'"
    " AND (p.review2_on_head AND p.review2_result = 'defects') IS NOT TRUE"
    " AND mr.merge_after = 'review1' AND r.unlisted_at IS NULL AND r.coordinated" + _UNLINKED_WINDOW
)
"""The same three selections for the pull requests of a person whose pull requests the hub merges at once that no link
auto-merge would take decides, and whose head needs a request (`unlinked.WHOSE`), decided by
`agent_hub.automerge.unlinked`. Each reads a window: the next `UNLINKED_ASKED_LIMIT` pull requests after its cursor
(`after_*`) in the order of their keys, through the partial index of its condition (`core_pull_finished`,
`core_pull_finished_draft`, `core_pull_review1_clean`), the facts of each by their key (`OFFSET 0`, `+ interval '0'`
as in `_REVIEWED_ONCE`), without those left alone on the same build (`unlinked.LEFT_OUT`), and answers for each whether
it is one of this path. So no statement reads more than its window, however many pull requests are finished;
`_UNLINKED_AFTER` says why none is hidden behind the others. Written out in full rather than from `_FINISHED_PULLS` and
`_REVIEWED_ONCE`, so the link path's parameters (`_TRIED_PULL`) never reach this path."""
_UNLINKED_START = (UUID(int=0), 0)
"""The cursor before every key: a window from the start."""
_UNLINKED_AFTER: dict[str, tuple[UUID, int]] = {}
"""The cursor of each statement of `_unlinked` in this process: the key after which its next window begins. A sweep's
window is answered in full, so the cursor moves on past every pull request of it (`_advance`) but never past one that is
this path's and that the pass did not go through (`unlinked.decide`, its `seen`, at most `unlinked.PER_PASS` per pass):
that one heads the next window. A window shorter than `UNLINKED_ASKED_LIMIT` ends the round, and the next one begins at
the start (`_UNLINKED_START`). So within one round, at most the number of finished pull requests divided by the window
plus one sweeps, every finished pull request is asked whether it is this path's, and every one that is gets a decision;
a facts build that names one decides it at once (`decide_finished` with `pulls`). Memory only, read and changed under
`_TRIED_LOCK`; a restart begins at the start."""
_ENDED_ATTEMPT = (
    "(s.state = 'merging' AND s.handed = s.attempt AND EXISTS (SELECT 1 FROM hub.merge_request m"
    " WHERE m.wg_id = s.wg_id AND m.actor_kind = 'hub' AND m.origin IN ('auto_merge', 'merge_order')"
    " AND m.idempotency_key = 'auto-' || s.attempt::text AND m.state NOT IN ('queued', 'running')))"
)
"""The link's attempt was handed to the hub's merge executor and its request ended (`store._executed`, by the unique key
of the hub's requests `merge_request_key_hub`, one probe per link): its outcome is the executor's, so the hub takes it
without waiting for a device's report and orders again at once where the outcome lets it - a refusal of a head that was
pushed over meanwhile (`stale_head`) and a new finished head. A refusal of the same facts orders nothing again
(`store._facts`), and `MAX_REFUSALS` of one head stop the link (`store._against_head`)."""
_LINKS_OF = (
    "SELECT i.wg_id, i.epoch, i.tag, max(d.built) AS built,"
    " (array_agg(d.repo ORDER BY d.built DESC, d.repo, d.number))[1] AS repo,"
    " (array_agg(d.number ORDER BY d.built DESC, d.repo, d.number))[1] AS number"
    " FROM unnest(%(repos)s::uuid[], %(numbers)s::int[], %(builts)s::timestamptz[]) d(repo, number, built)"
    " CROSS JOIN LATERAL (SELECT ct.id FROM hub.core_pull_task ct WHERE ct.repo_id = d.repo AND ct.number = d.number"
    f" ORDER BY ct.at DESC LIMIT {ROWS_PER_PULL}) ct"
    " CROSS JOIN LATERAL (SELECT i.wg_id, i.epoch, i.tag FROM hub.pr_involvement i WHERE i.id = ct.id OFFSET 0) i"
    " CROSS JOIN LATERAL (SELECT l.outcome, s.wg_id, s.state, s.attempt, s.handed FROM hub.pr_link l"
    " LEFT JOIN hub.auto_merge_state s ON s.wg_id = l.wg_id AND s.epoch = l.epoch AND s.tag = l.tag"
    " WHERE l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag OFFSET 0) s"
    f" WHERE s.outcome IS NULL AND (s.state IS NULL OR s.state = 'waiting' OR {_ENDED_ATTEMPT})"
    " AND NOT EXISTS (SELECT 1 FROM unnest(%(left_wgs)s::uuid[], %(left_epochs)s::int[], %(left_tags)s::text[],"
    " %(left_builts)s::timestamptz[]) t(wg, epoch, tag, built)"
    " WHERE t.wg = i.wg_id AND t.epoch = i.epoch AND t.tag = i.tag AND t.built = d.built)"
    " GROUP BY i.wg_id, i.epoch, i.tag ORDER BY built DESC, i.wg_id, i.epoch, i.tag LIMIT %(limit)s"
)
"""The links of the pull requests of `_FINISHED_PULLS` (and, while the switch `hub_self_merge` is on, of
`_FINISHED_DRAFTS` and `_REVIEWED_ONCE`) without an outcome and without a live attempt (or with a handed one whose
request ended, `_ENDED_ATTEMPT`), by their `ROWS_PER_PULL` newest
task links each: at most three times `SCAN_LIMIT` times `ROWS_PER_PULL` index rows, whatever the number of open pull
requests or of a pull request's task links (a statement of its own, so each stays within 100 ms). A pull request two of
those statements name is read twice; the grouping by link names each link once, with its newest build and that build's
pull request. A link the hub leaves alone on the same build (`TRIED`, the `left_*` arrays) is left out before the
limit, so it takes no place of another.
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
"""The pull requests a pass examined in full with a link whose attempt is live (`merging`, its request not ended,
`_ENDED_ATTEMPT`): `_LINKS_OF` leaves such a link out, and no write wakes the sweep when its request ends, so such a
pull request is put back and asked in every pass whether its attempt ended (`_LIVE`, `_ended`; Review 2 of #4109,
finding B, and of #4209). Read for the pull requests of `_LINKS_OF` (at most `SCAN_LIMIT`) and for up to `LIVE_LIMIT`
of `_LIVE`, by the same probes by key, `ROWS_PER_PULL` task links each."""
_PULLS = " AND (p.repo_id, p.number) IN (SELECT * FROM unnest(%(repos)s::uuid[], %(numbers)s::int[]) u(repo, number))"
"""Only the pull requests a facts build found finished (`decide_finished` with `pulls`)."""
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
    """The generation of `TRIED` now (`_GENERATION`), read by a pass before its candidates."""
    with _TRIED_LOCK:
        return _GENERATION[0]


def _remember(
    key: Key, built: datetime, now: datetime, pull: Pull | None = None, generation: int | None = None
) -> None:
    """Leave the link alone on this build; nothing when `again` ran since the pass read `generation` (`_GENERATION`)."""
    with _TRIED_LOCK:
        if generation is not None and generation != _GENERATION[0]:
            return
        if len(TRIED) >= TRIED_MAX and key not in TRIED:
            _due_locked([each for _built, _until, each in TRIED.values()])  # decided again, wherever the cursor stands
            TRIED.clear()
        TRIED[key] = (built, now + timedelta(seconds=TRIED_SECONDS), pull)


def _remember_pull(
    pull: Pull, built: datetime, now: datetime, wgs: Collection[str] = (), generation: int | None = None
) -> None:
    """Read the pull request after all others on this build (`TRIED_PULLS`): a pass examined it in full without an
    order; `wgs` the workgroups of the links it decided of it. Nothing when `again` ran since the pass read
    `generation`."""
    with _TRIED_LOCK:
        if generation is not None and generation != _GENERATION[0]:
            return
        if len(TRIED_PULLS) >= TRIED_MAX and pull not in TRIED_PULLS:
            _due_locked(list(TRIED_PULLS))  # read again, wherever the cursor stands
            TRIED_PULLS.clear()
        TRIED_PULLS[pull] = (built, now + timedelta(seconds=TRIED_SECONDS), frozenset(wgs))


def _forget(key: Key) -> None:
    with _TRIED_LOCK:
        TRIED.pop(key, None)


def _due_locked(pulls: Collection[Pull | None]) -> None:
    """Make `pulls` due (`_DUE`); the caller holds `_TRIED_LOCK`. At `TRIED_MAX` the oldest are dropped."""
    for pull in pulls:
        if pull is not None:
            _DUE.pop(pull, None)
            _DUE[pull] = None
    while len(_DUE) > TRIED_MAX:
        del _DUE[next(iter(_DUE))]


def _left_alone(now: datetime) -> list[tuple[Key, datetime]]:
    """The links the hub leaves alone now (`TRIED`) with the build they were decided on; the expired ones are dropped
    and their pull requests are due (`_DUE`), so at most the links decided in the last `TRIED_SECONDS` remain and each
    expired one is decided again in the next pass, wherever the cursor stands."""
    with _TRIED_LOCK:
        expired = [key for key, (_built, until, _pull) in TRIED.items() if until <= now]
        _due_locked([TRIED[key][2] for key in expired])
        for key in expired:
            del TRIED[key]
        return [(key, built) for key, (built, _until, _pull) in TRIED.items()]


def _pulls_left_alone(now: datetime) -> list[tuple[UUID, int, datetime]]:
    """The pull requests with the build a pass examined in full without an order (`TRIED_PULLS`, `_TRIED_PULL`), each
    once; the expired ones are dropped and due (`_DUE`). At most `TRIED_PULLS_MAX` of them, those of the newest builds,
    so the statement's arrays stay within the bound its timing test covers whatever `TRIED_PULLS` holds (up to
    `TRIED_MAX`)."""
    with _TRIED_LOCK:
        expired = [pull for pull, (_built, until, _wgs) in TRIED_PULLS.items() if until <= now]
        _due_locked(expired)
        for pull in expired:
            del TRIED_PULLS[pull]
        found = {(pull[0], pull[1], built) for pull, (built, _until, _wgs) in TRIED_PULLS.items()}
    newest = sorted(found, key=lambda each: (each[2], str(each[0]), each[1]), reverse=True)[:TRIED_PULLS_MAX]
    return sorted(newest, key=lambda each: (str(each[0]), each[1], each[2]))


def again(*, wg: UUID | str | None = None, repo: UUID | None = None, every: bool = False) -> None:
    """After the commit of a write that may let a waiting link pass without a new build of its facts (module docstring,
    "Decided again at once"): the links it concerns - of the workgroup `wg`, of the pull requests of the repository
    `repo`, or `every` link - are no longer left alone (`TRIED`), their pull requests are due (`_DUE`), so the next
    pass reads them by name wherever the cursor stands, and the next pass of the sweep begins at once (`JOB`). `every`
    also begins the windows at the start (`_FINISHED_AFTER`): it may concern pull requests no pass remembered, such as a
    member's that a new merge order covers. Memory only, no statement: called by a route after its transaction, it costs
    the route nothing (ADR-1191)."""
    wanted = None if wg is None else str(wg)
    with _TRIED_LOCK:
        _GENERATION[0] += 1  # a pass that read its candidates before this write remembers nothing of them
        if every:
            _due_locked([pull for _built, _until, pull in TRIED.values()])
            _due_locked(list(TRIED_PULLS))
            TRIED.clear()
            TRIED_PULLS.clear()
            _FINISHED_AFTER.clear()
        else:
            for key, (_built, _until, pull) in list(TRIED.items()):
                of_repo = repo is not None and pull is not None and pull[0] == repo
                if of_repo or (wanted is not None and key[0] == wanted):
                    _due_locked([pull])
                    del TRIED[key]
            # a pull request of the repository, one with a link of the workgroup, and one without a link to decide
            # (the write may have made one of its links decidable) are read again
            for pull, (_built, _until, wgs) in list(TRIED_PULLS.items()):
                of_repo = repo is not None and pull[0] == repo
                if of_repo or (wanted is not None and (wanted in wgs or not wgs)):
                    _due_locked([pull])
                    del TRIED_PULLS[pull]
    # the pull requests of `unlinked` are decided in the organization's default workgroup, whichever `wg` is named
    unlinked.forget(repo if wg is None and not every else None)
    wake(JOB)


Examined = dict[Pull, tuple[datetime, set[Key]]]
"""The pull requests a scan read every link to decide of, with their build and those links (`_candidates`,
`decide_finished`)."""


def _take_due() -> list[Pull]:
    """The oldest due pull requests (`_DUE`), at most `DUE_LIMIT`, taken out: a pass that does not go through one in
    full makes it due again (`decide_finished`)."""
    with _TRIED_LOCK:
        taken = list(_DUE)[:DUE_LIMIT]
        for pull in taken:
            del _DUE[pull]
    return taken


def _ended(connection: Connection) -> None:
    """Ask whether the live attempts of the pull requests put back for them (`_LIVE`) ended: of up to `LIVE_LIMIT`, the
    longest asked first, those `_LIVE_OF` no longer names are due (`_DUE`) and no longer put back (`TRIED_PULLS`), the
    others are asked again after the rest."""
    with _TRIED_LOCK:
        asked = list(_LIVE)[:LIVE_LIMIT]
    if not asked:
        return
    named = {"repos": [repo for repo, _number in asked], "numbers": [number for _repo, number in asked]}
    still = {(repo, int(number)) for repo, number in connection.execute(_LIVE_OF, named).fetchall()}
    with _TRIED_LOCK:
        for pull in asked:
            _LIVE.pop(pull, None)
            if pull in still:
                _LIVE[pull] = None
            else:
                TRIED_PULLS.pop(pull, None)
                _due_locked([pull])


def _put_live(pulls: Collection[Pull]) -> None:
    """Ask in the next passes whether the live attempts of `pulls` ended (`_LIVE`); at `TRIED_MAX` the oldest are
    dropped (their pull requests come back when their time put back ends)."""
    with _TRIED_LOCK:
        for pull in pulls:
            _LIVE.setdefault(pull, None)
        while len(_LIVE) > TRIED_MAX:
            del _LIVE[next(iter(_LIVE))]


def _named(
    connection: Connection, name: str, params: dict[str, Any], pulls: Collection[Pull]
) -> list[tuple[UUID, int, datetime]]:
    """The hub's pull requests of `pulls` the statement `name` finds (`_PULLS`, a build's or the due ones), with their
    build: read by name, whatever was examined in full before and wherever the cursor stands."""
    wanted = sorted(set(pulls), key=lambda pull: (str(pull[0]), pull[1]))
    values = {
        **params,
        "tried_repos": [],
        "tried_numbers": [],
        "tried_builts": [],
        "repos": [repo for repo, _number in wanted],
        "numbers": [number for _repo, number in wanted],
        "after_repo": FINISHED_START[0],
        "after_number": FINISHED_START[1],
    }
    text = FINISHED_STATEMENTS[name].replace("{pulls}", _PULLS).replace("{window}", str(FINISHED_WINDOW_LIMIT))
    rows = connection.execute(text, values).fetchall()
    return [(repo, int(number), built) for repo, number, built, _left, hub in rows if hub is True]


def _window(
    connection: Connection, name: str, params: dict[str, Any], windows: list[FinishedWindow] | None
) -> list[tuple[int, datetime, UUID, int]]:
    """The hub's pull requests of the window of the statement `name` after its cursor (`_FINISHED_AFTER`), ranked 2 when
    put back (`TRIED_PULLS`), else 1, with their build; the window goes into `windows` for `_advance_finished`."""
    with _TRIED_LOCK:
        after = _FINISHED_AFTER.get(name, FINISHED_START)
    text = FINISHED_STATEMENTS[name].replace("{pulls}", "").replace("{window}", str(FINISHED_WINDOW_LIMIT))
    rows = connection.execute(text, {**params, "after_repo": after[0], "after_number": after[1]}).fetchall()
    ours = {(repo, int(number)) for repo, number, _built, _left, hub in rows if hub is True}
    put_back = {(repo, int(number)) for repo, number, _built, back, hub in rows if hub is True and back}
    if windows is not None:
        windows.append((name, [(repo, int(number)) for repo, number, *_rest in rows], ours, put_back))
    return [
        (2 if (repo, int(number)) in put_back else 1, built, repo, int(number))
        for repo, number, built, _left, hub in rows
        if hub is True
    ]


def _examine(
    pulled: list[tuple[UUID, int, datetime]], found: list[tuple[Key, datetime, Pull]], examined: Examined
) -> None:
    """Put into `examined` the pull requests of which `_LINKS_OF` read every link to decide, with those links: all of
    `pulled` while it stopped short of its limit, else those of a build newer than its last link."""
    last = None if len(found) < SCAN_LIMIT else found[-1][1]
    for repo, number, built in pulled:
        if last is None or built > last:
            examined.setdefault((repo, int(number)), (built, set()))
    for key, _built, pull in found:
        if pull in examined:
            examined[pull][1].add(key)


def _candidates(
    connection: Connection,
    now: datetime,
    pulls: Collection[tuple[UUID, int]] | None,
    *,
    examined: Examined | None = None,
    windows: list[FinishedWindow] | None = None,
    live: set[Pull] | None = None,
    due: set[Pull] | None = None,
) -> list[tuple[Key, datetime, Pull]]:
    """The links to decide (`_FINISHED_PULLS`, `_LINKS_OF`) with the build and the pull request they are decided on,
    without `pulls` also without those decided without an order on the same build (`TRIED`), and the pull requests
    a pass examined in full (`TRIED_PULLS`) last (`_TRIED_PULL`). Without `pulls` a pass first asks whether the live
    attempts of up to `LIVE_LIMIT` pull requests ended (`_ended`), then reads up to `DUE_LIMIT` due ones by name
    (`_DUE`, into `due`), and each statement walks its window after its cursor (`_FINISHED_AFTER`), which goes into
    `windows` for `_advance_finished`; of the hub's pull requests at most `SCAN_LIMIT`, the due ones first, those
    examined in full last and the newest build first. In the caller's transaction, without JIT compilation and with
    plans of their own values (`NO_JIT`). Into `examined` go the pull requests of which `_LINKS_OF` read every link to
    decide (possibly none): all it was asked for while it stopped short of its limit, else those of a build newer than
    its last link (it reads the newest build first). A link of two of the pull requests is named once, with the newer
    one (`_LINKS_OF`), so the other reads as one without it. Into `live` go those of `examined` with a link whose
    attempt is live (`_LIVE_OF`)."""
    if examined is None:
        examined = {}
    connection.execute(NO_JIT)
    if pulls is None:
        _ended(connection)
    # before the due ones are taken: a link or pull request whose time left alone ended is due in this pass
    left = _left_alone(now) if pulls is None else []
    tried = _pulls_left_alone(now) if pulls is None else []
    params: dict[str, Any] = {
        "fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S),
        "tried_repos": [repo for repo, _number, _built in tried],
        "tried_numbers": [number for _repo, number, _built in tried],
        "tried_builts": [built for _repo, _number, built in tried],
    }
    by_name: list[Pull] = list(pulls) if pulls is not None else _take_due()
    statements = ("pulls", "drafts", "reviewed") if selfmerge.on() else ("pulls",)
    mine: list[tuple[int, datetime, UUID, int]] = []
    for name in statements:
        if by_name:
            named = _named(connection, name, params, by_name)
            mine += [(0, built, repo, number) for repo, number, built in named]
            if due is not None and pulls is None:  # the hub's due ones, which the pass takes first
                due.update((repo, number) for repo, number, _built in named)
        if pulls is None:
            mine += _window(connection, name, params, windows)
    # the due ones first, those examined in full last, the newest build first; a pull request two statements name is
    # read once
    mine.sort(key=lambda row: (row[0], -row[1].timestamp(), str(row[2]), row[3]))
    pulled: list[tuple[UUID, int, datetime]] = []
    named_once: set[Pull] = set()
    for _left, built, repo, number in mine:
        if (repo, number) not in named_once and len(pulled) < SCAN_LIMIT:
            named_once.add((repo, number))
            pulled.append((repo, number, built))
    if not pulled:
        return []
    of = {
        "repos": [row[0] for row in pulled],
        "numbers": [row[1] for row in pulled],
        "builts": [row[2] for row in pulled],
        "left_wgs": [key[0] for key, _built in left],
        "left_epochs": [key[1] for key, _built in left],
        "left_tags": [key[2] for key, _built in left],
        "left_builts": [built for _key, built in left],
        "limit": SCAN_LIMIT,
    }
    rows = connection.execute(_LINKS_OF, of).fetchall()
    found = [
        ((str(wg), int(epoch), str(tag)), built, (repo, int(number))) for wg, epoch, tag, built, repo, number in rows
    ]
    _examine(pulled, found, examined)
    if examined and live is not None:
        wanted = sorted(examined, key=lambda pull: (str(pull[0]), pull[1]))
        named_live = {"repos": [repo for repo, _number in wanted], "numbers": [number for _repo, number in wanted]}
        live.update((repo, int(number)) for repo, number in connection.execute(_LIVE_OF, named_live).fetchall())
    return found[:DECIDE_PER_PASS]


Window = tuple[str, list[tuple[UUID, int]], set[tuple[UUID, int]]]
"""One statement's window of a sweep: the statement's name, the keys it read in their order and those of this path."""


def _unlinked(
    connection: Connection, now: datetime, pulls: Collection[tuple[UUID, int]] | None
) -> tuple[list[tuple[UUID, int]], list[Window]]:
    """The pull requests of `agent_hub.automerge.unlinked` (`_UNLINKED_PULLS`, and while the switch `hub_self_merge` is
    on `_UNLINKED_DRAFTS` and `_UNLINKED_REVIEWED`), the newest build first, and the windows read (none with `pulls`).
    With `pulls` only those, else each statement's window after its cursor (`_UNLINKED_AFTER`) without those left alone
    on the same build (`unlinked.LEFT`). In the caller's transaction, without JIT compilation and with plans of their
    own values (`NO_JIT`)."""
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
        with _TRIED_LOCK:
            after = _UNLINKED_AFTER.get(name, _UNLINKED_START) if pulls is None else _UNLINKED_START
        text = statement.replace("{pulls}", named).replace("{window}", str(UNLINKED_ASKED_LIMIT))
        rows = connection.execute(text, {**params, "after_repo": after[0], "after_number": after[1]}).fetchall()
        ours = {(repo, int(number)) for repo, number, _built, whose in rows if whose is True}
        found += [(repo, int(number), built) for repo, number, built, whose in rows if whose is True]
        if pulls is None:
            windows.append((name, [(repo, int(number)) for repo, number, _built, _whose in rows], ours))
    found.sort(key=lambda row: row[2], reverse=True)
    return [(repo, number) for repo, number, _built in found], windows


def _advance(windows: list[Window], seen: Collection[tuple[UUID, int]]) -> None:
    """Move each statement's cursor after a sweep (`_UNLINKED_AFTER`): to the key before the first pull request of this
    path the pass did not go through (`seen`), else to the end of a full window, else, after a short one, back to the
    start for the next round."""
    with _TRIED_LOCK:
        for name, keys, ours in windows:
            waiting = next((index for index, key in enumerate(keys) if key in ours and key not in seen), None)
            if waiting is not None:
                if waiting:
                    _UNLINKED_AFTER[name] = keys[waiting - 1]
            elif len(keys) >= UNLINKED_ASKED_LIMIT:
                _UNLINKED_AFTER[name] = keys[-1]
            else:
                _UNLINKED_AFTER.pop(name, None)


def _advance_finished(windows: list[FinishedWindow], done: Collection[Pull], generation: int | None = None) -> None:
    """Move each statement's cursor of the link path after a sweep (`_FINISHED_AFTER`): to the key before the first of
    the hub's pull requests the pass neither went through in full (`done`: every link of it to decide was decided, or
    it had none) nor found put back (`TRIED_PULLS`, whose return `_DUE` holds), else to the end of a full window, else,
    after a short one, back to the start for the next round. Nothing when `again` ran since the pass read `generation`
    (`_GENERATION`): the pass read its windows before the write, so it moves no cursor past what the write woke."""
    with _TRIED_LOCK:
        if generation is not None and generation != _GENERATION[0]:
            return
        for name, keys, ours, put_back in windows:
            waiting = next(
                (index for index, key in enumerate(keys) if key in ours and key not in done and key not in put_back),
                None,
            )
            if waiting is not None:
                if waiting:
                    _FINISHED_AFTER[name] = keys[waiting - 1]
            elif len(keys) >= FINISHED_WINDOW_LIMIT:
                _FINISHED_AFTER[name] = keys[-1]
            else:
                _FINISHED_AFTER.pop(name, None)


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


def _decide_one(connection: Connection, key: Key, now: datetime, tried: list[bool]) -> list[str] | None:
    """Decide one link as a report decides it (module docstring, "The same decision"), inside the caller's
    transaction; the events of a kept order, None when the decision was rolled back. `tried`: the hand-overs this pass
    tried so far, shared by its links. Neither lock is waited for (ADR-1191: a job waits for no lock another transaction
    holds, as `capacity.rebalance` since #2058): the link's row raises `LockNotAvailable` while a writer holds it, the
    audit lock `AuditHeld` (`audit.chain.try_audit_lock`). A link removed since the candidates were read is not decided
    (`REMOVED`)."""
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
        return None
    return events


PATIENCE = (0.02, 0.05, 0.1, 0.2, 0.3)
"""The waits in seconds between the tries of a patient decision (`decide_finished`): the audit lock is held for single
decisions and requests, each within 100 ms."""
READY_JOB = "prflow.ready"
"""The job that writes the hub's Ready (`agent_hub.prflow.ready.JOB`)."""


def _decided(pool: Any, key: Key, now: datetime, tried: list[bool], *, patient: bool) -> list[str] | None:
    """`_decide_one` in a transaction of its own; `patient`: again after each wait of `PATIENCE` while another
    transaction holds the audit lock or the link's row."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the hub's pool helper, as `hubfacts.build_due`

    for wait in PATIENCE if patient else ():
        try:
            with transaction(pool) as connection:
                return _decide_one(connection, key, now, tried)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            time.sleep(wait)  # outside the transaction: nothing is held meanwhile
    with transaction(pool) as connection:
        return _decide_one(connection, key, now, tried)


def wake_writers(events: Collection[str]) -> None:
    """After the commit of a device's report: the jobs that carry out what it decided (`store.decide`, its `events`)
    begin at once, as after a decision of the hub's own (`decide_finished`)."""
    if store.READIED in events:
        wake(READY_JOB)
    if "ordered" in events:
        wake(EXECUTE_JOB)


def _examined_in_full(
    examined: Examined, remembered: set[Key], now: datetime, generation: int, live: Collection[Pull] = ()
) -> None:
    """Read after the others on its build each pull request of which the pass read every link to decide and decided
    each without an order (`remembered`), or which had none to decide (stopped, ended, left alone or with a live
    attempt), so none of them takes a place of `SCAN_LIMIT` before a ready one; never one with a link the pass did not
    decide. One with a link whose attempt is live (`live`, `_LIVE_OF`) is asked in the next passes whether the attempt
    ended (`_LIVE`, `_ended`): no write wakes the sweep when its request ends, so its end makes it due at once (Review 2
    of #4109, finding B; Review 2 of #4209: 40 of them never put back filled every scan before a ready one)."""
    _put_live([pull for pull in live if pull in examined])
    for pull, (built, keys) in examined.items():
        if keys <= remembered:
            _remember_pull(pull, built, now, {key[0] for key in keys}, generation)


def _gone_through(
    examined: Examined, decided: set[Key], due: set[Pull], windows: list[FinishedWindow], generation: int
) -> None:
    """After the pass's decisions: a due pull request it did not go through in full (every link of it to decide decided,
    or none) stays due for the next pass, and each cursor moves past what it went through (`_advance_finished`)."""
    done = {pull for pull, (_built, keys) in examined.items() if keys <= decided}
    with _TRIED_LOCK:
        _due_locked([pull for pull in due if pull not in done])
    _advance_finished(windows, done, generation)


def decide_finished(
    pool: Any, clock: Any, *, pulls: Collection[tuple[UUID, int]] | None = None, patient: bool = False
) -> int:
    """One pass (module docstring): the number of attempts handed to the merge executor. `pulls`: only these pull
    requests (a facts build that found them finished), whatever was decided on the same facts before (`TRIED`), else
    every finished one. `patient`: a lock another transaction
    holds is asked for again for a moment (`PATIENCE`), so the decision an event asked for does not wait for the next
    sweep. The jobs that carry the decisions out begin at once (`agent_hub.jobs.wake`)."""
    if not merging_policy.hands_over():
        return 0
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the hub's pool helper, as `hubfacts.build_due`

    now = clock()
    generation = _generation()  # before the candidates: a write after this read is never lost (`_remember`)
    finished: list[FinishedWindow] = []
    live: set[Pull] = set()
    due: set[Pull] = set()
    with transaction(pool) as connection:
        examined: Examined = {}
        found = _candidates(connection, now, pulls, examined=examined, windows=finished, live=live, due=due)
    if pulls is not None:
        for key, _built, _pull in found:  # one another transaction's lock keeps from this pass is the next sweep's
            _forget(key)
    tried: list[bool] = []
    handed = 0
    remembered: set[Key] = set()
    decided: set[Key] = set()  # every link the pass went through, whatever it decided
    for key, built, pull in found:
        if len(tried) >= HAND_OVERS_PER_PASS:
            break
        try:
            events = _decided(pool, key, now, tried, patient=patient)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            # another transaction holds the audit lock or the link's row: this link's transaction is rolled back and
            # nothing is remembered; the next pass (`SWEEP_SECONDS`) decides it and the rest of this one
            break
        decided.add(key)
        if events is REMOVED:
            continue
        if events is None:
            _remember(key, built, now, pull, generation)
            remembered.add(key)
            continue
        for event in events:
            metrics.count(event)
        if "ordered" not in events:
            # a Ready, nothing more to decide until the reader sees it out of draft; or an outcome taken that orders
            # nothing on these facts
            _remember(key, built, now, pull, generation)
            remembered.add(key)
            if store.READIED in events:
                wake(READY_JOB)
            continue
        _forget(key)
        _put_live([pull])  # its attempt is live now: its end is asked for in the next passes (`_ended`)
        handed += 1  # kept with `ordered` only when the order reached the executor (`_unhanded_order`)
    _examined_in_full(examined, remembered, now, generation, live)
    _gone_through(examined, decided, due, finished, generation)
    with transaction(pool) as connection:
        owned, windows = _unlinked(connection, now, pulls)
    seen: list[tuple[UUID, int]] = []
    handed += unlinked.decide(pool, now, owned, seen)
    _advance(windows, seen)
    if handed:
        wake(EXECUTE_JOB)
        LOG.info("automerge.hub_decide handed=%d", handed)
    return handed


def sweep(context: Any) -> int:
    """The job `automerge.hub_decide` (`agent_hub.automerge.jobs`)."""
    return decide_finished(context.pool, context.clock)
