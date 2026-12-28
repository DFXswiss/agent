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
  or `waiting`), of an open pull request that is no draft and may be finished by the reader's rows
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
  nothing a device must carry out or say - no Ready, no start of the light checks, no notice (`_ordered_only`). Any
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
- **Bounds**: each statement of the pull requests reads at most `SCAN_LIMIT` of them - one while the switch
  `hub_self_merge` is off, three while it is on (`_FINISHED_PULLS`, `_FINISHED_DRAFTS`, `_REVIEWED_ONCE`), so at most
  three times `SCAN_LIMIT` rows, among them a pull request the first and the third both name -, then at most
  `SCAN_LIMIT` links of them - of each pull request its `ROWS_PER_PULL` newest task links - and `DECIDE_PER_PASS`
  decided per pass, the newest build first, and
  at most `HAND_OVERS_PER_PASS` hand-overs are tried per pass (the hub's own bound in place of a report's
  `store.HAND_OVERS_PER_REPORT`). Each link's transaction holds the audit lock only for its own decision, and takes it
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
"""The most pull requests one statement of a pass reads (`_FINISHED_PULLS`, and while the switch `hub_self_merge` is on
`_FINISHED_DRAFTS` and `_REVIEWED_ONCE` as well, so up to three times this many rows), the newest build first, and the
most links it reads of them (`_LINKS_OF`)."""
ASKED_LIMIT = 1_000
"""The most pull requests of which one statement asks whose they are (`_REVIEWED_ONCE`), the newest build first: with
12,500 open pull requests of members with a clean Review 1, far more than are ever open, it took up to 105 ms without
this bound and stays well within 100 ms with it (`test_hubdecide_timing.py`). The bound limits the question, not the
read before it, which grows with those pull requests. An older one comes up again as soon as its facts are renewed."""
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
TRIED_SECONDS = 60.0
"""How long the sweep leaves a link it decided without an order on the same build of its facts (`TRIED`): what held it
may pass without a new build - a freeze, a busy pull request, another live request, a person's new merge order or a
taken-back `off`, the workgroup switch -, so the hub decides it again after this time, well within the two minutes the
pull request should take from finished to merged; a build that ended decides it at once (`decide_finished` with
`pulls`)."""
TRIED: dict[Key, tuple[datetime, datetime]] = {}
"""The links of this process the hub decided without an order: the build time of the facts it decided on and until when
it is left alone (`TRIED_SECONDS`). Memory only; a miss costs one decision that is rolled back. Read and changed only
under `_TRIED_LOCK`: the job `automerge.hub_decide` and the reader's pass (`hubfacts.build_due`) decide in two threads
of the hub (Review 2 of #2083 at aa7aca36)."""
_TRIED_LOCK = threading.Lock()

_ORDERED = (
    "EXISTS (SELECT 1 FROM hub.auto_merge_order ao WHERE ao.ended_at IS NULL AND ao.repo = p.full_name"
    " AND ao.base = p.base)"
)
BY_ADMIN = "(" + owners.ADMIN_OR_OWNER + " OR " + _ORDERED + ")"
"""The hub may merge the pull request by itself: it comes from an admin or from a person whose pull requests it merges
at once (`agent_hub.automerge.owners`), or an admin's merge order is open for its repository and base (whether that
order covers it, the decision says: `orders.COVERING`)."""
_FINISHED = (
    "SELECT p.repo_id, p.number, p.built_at FROM ("
    "SELECT p.repo_id, p.number, f.built_at, p.org_id, p.base, r.full_name, p.head_sha FROM hub.core_pull p"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    f" WHERE p.state = 'open' AND NOT p.draft AND {hubfacts.FINISHED}"
    " AND r.unlisted_at IS NULL AND r.coordinated"
    " AND f.head_sha = p.head_sha AND f.failure IS NULL AND f.built_at >= %(fresh)s"
    " AND (p.changed_at IS NULL OR p.changed_at <= f.source_read_at){pulls}"
    " ORDER BY f.built_at DESC, p.repo_id, p.number OFFSET 0) p"
    " WHERE {whose} ORDER BY p.built_at DESC, p.repo_id, p.number LIMIT %(limit)s"
)
_FINISHED_PULLS = _FINISHED.replace("{whose}", BY_ADMIN, 1)
"""The pull requests that may be finished by the hub's own records (module docstring, "Which links"): at most
`SCAN_LIMIT`, the newest build first - a pull request that has just become finished has the newest build. Whose they are
(`BY_ADMIN`) is asked one after the other in that order until `SCAN_LIMIT` are found (`OFFSET 0` keeps the sort before
it), so those of a member, which wait for a person, take no place of an admin's."""
_FINISHED_DRAFTS = _FINISHED_PULLS.replace("NOT p.draft", "p.draft", 1)
"""The same for the drafts, read only while the switch `hub_self_merge` is on, through the partial index
`core_pull_finished_draft`."""
_REVIEWED = (
    "SELECT p.repo_id, p.number, p.built_at FROM ("
    "SELECT p.org_id, p.repo_id, p.number, p.base, r.full_name, f.built_at, mr.pulls, p.head_sha FROM hub.core_pull p"
    " JOIN hub.core_repo r ON r.id = p.repo_id"
    " JOIN hub.core_merge_rule mr ON mr.org_id = r.org_id AND mr.repo = lower(r.full_name) AND mr.base = p.base"
    " CROSS JOIN LATERAL (SELECT f.built_at FROM hub.core_pull_facts f"
    " WHERE f.repo_id = p.repo_id AND f.number = p.number"
    " AND f.head_sha = p.head_sha AND f.failure IS NULL AND f.built_at + interval '0' >= %(fresh)s"
    " AND (p.changed_at IS NULL OR p.changed_at <= f.source_read_at) OFFSET 0) f"
    " WHERE p.state = 'open' AND p.review1_on_head AND p.review1_result = 'no_defect' AND p.ci <> 'failure'"
    " AND (p.review2_on_head AND p.review2_result = 'defects') IS NOT TRUE"
    " AND mr.merge_after = 'review1' AND r.unlisted_at IS NULL AND r.coordinated{pulls}"
    f" ORDER BY f.built_at DESC, p.repo_id, p.number LIMIT {ASKED_LIMIT}) p"
    " WHERE {whose} ORDER BY p.built_at DESC, p.repo_id, p.number LIMIT %(limit)s"
)
_REVIEWED_ONCE = _REVIEWED.replace("{whose}", f"{owners.ADMIN_OR_OWNER} OR (p.pulls = 'all' AND {_ORDERED})", 1)
"""The same for the pull requests, drafts or not, whose Review 2 follows the merge by the setting of their repository
and base (`agent_hub.automerge.mergerules`): a clean Review 1 is enough, but for a head whose Review 2 has defects: the
decision holds it, so it takes no place of another one. Whose they are is asked as above (`BY_ADMIN`; under a rule for
`admins` a merge order does not stand in for it), of the `ASKED_LIMIT` newest at most.
Read only while the switch `hub_self_merge` is on, through the partial index
`core_pull_review1_clean`. The facts are read by their key, one row per pull request of that index (`OFFSET 0` keeps the
planner from joining the other way round): as a plain join it walked the fresh facts from the newest build on, to stop
at `ASKED_LIMIT` hits, and read all fresh ones whenever fewer pull requests qualify (#3304). `+ interval '0'` keeps the
index on `built_at` out of that read: while the statistics are older than the facts, the planner takes hardly any for
fresh and read all fresh ones by it for every single pull request (#3323)."""
UNLINKED_ASKED_LIMIT = 25
"""The most pull requests one statement of `agent_hub.automerge.unlinked` reads and asks whose they are (`_UNLINKED_*`,
its window): the next ones after the statement's cursor in the order of their keys (`_UNLINKED_AFTER`). Read from all
fresh finished pull requests at once, newest build first (about 9,000 in `test_merge_owners_timing.py`), a call with a
cold cache took 115.7 ms in the measuring run of #3829, and 101.6 ms when only the `ASKED_LIMIT` newest were asked. A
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
as in `_REVIEWED`), without those left alone on the same build (`unlinked.LEFT_OUT`), and answers for each whether it is
one of this path. So no statement reads more than its window, however many pull requests are finished; `_UNLINKED_AFTER`
says why none is hidden behind the others. Written out in full rather than from `_FINISHED` and `_REVIEWED`, so a change
of the link path's parameters (for example the ones of #3843) never reaches this path, and neither order of merging
breaks the other at run time."""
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
_LINKS_OF = (
    "SELECT i.wg_id, i.epoch, i.tag, max(d.built) AS built"
    " FROM unnest(%(repos)s::uuid[], %(numbers)s::int[], %(builts)s::timestamptz[]) d(repo, number, built)"
    " CROSS JOIN LATERAL (SELECT ct.id FROM hub.core_pull_task ct WHERE ct.repo_id = d.repo AND ct.number = d.number"
    f" ORDER BY ct.at DESC LIMIT {ROWS_PER_PULL}) ct"
    " JOIN hub.pr_involvement i ON i.id = ct.id"
    " JOIN hub.pr_link l ON l.wg_id = i.wg_id AND l.epoch = i.epoch AND l.tag = i.tag"
    " LEFT JOIN hub.auto_merge_state s ON s.wg_id = l.wg_id AND s.epoch = l.epoch AND s.tag = l.tag"
    " WHERE l.outcome IS NULL AND (s.state IS NULL OR s.state = 'waiting')"
    " AND NOT EXISTS (SELECT 1 FROM unnest(%(left_wgs)s::uuid[], %(left_epochs)s::int[], %(left_tags)s::text[],"
    " %(left_builts)s::timestamptz[]) t(wg, epoch, tag, built)"
    " WHERE t.wg = i.wg_id AND t.epoch = i.epoch AND t.tag = i.tag AND t.built = d.built)"
    " GROUP BY i.wg_id, i.epoch, i.tag ORDER BY built DESC, i.wg_id, i.epoch, i.tag LIMIT %(limit)s"
)
"""The links of the pull requests of `_FINISHED_PULLS` (and, while the switch `hub_self_merge` is on, of
`_FINISHED_DRAFTS` and `_REVIEWED_ONCE`) without an outcome and without a live attempt, by their `ROWS_PER_PULL` newest
task links each: at most three times `SCAN_LIMIT` times `ROWS_PER_PULL` index rows, whatever the number of open pull
requests or of a pull request's task links (a statement of its own, so each stays within 100 ms). A pull request two of
those statements name is read twice; the grouping by link names each link once, with its newest build. A link the hub
leaves alone on the same build (`TRIED`, the `left_*` arrays) is left out before the limit, so it takes no place of
another."""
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


def _remember(key: Key, built: datetime, now: datetime) -> None:
    with _TRIED_LOCK:
        if len(TRIED) >= TRIED_MAX and key not in TRIED:
            TRIED.clear()
        TRIED[key] = (built, now + timedelta(seconds=TRIED_SECONDS))


def _forget(key: Key) -> None:
    with _TRIED_LOCK:
        TRIED.pop(key, None)


def _left_alone(now: datetime) -> list[tuple[Key, datetime]]:
    """The links the hub leaves alone now (`TRIED`) with the build they were decided on; the expired ones are dropped,
    so at most the links decided in the last `TRIED_SECONDS` remain."""
    with _TRIED_LOCK:
        for key in [key for key, (_built, until) in TRIED.items() if until <= now]:
            del TRIED[key]
        return [(key, built) for key, (built, _until) in TRIED.items()]


def _candidates(
    connection: Connection, now: datetime, pulls: Collection[tuple[UUID, int]] | None
) -> list[tuple[Key, datetime]]:
    """The links to decide (`_FINISHED_PULLS`, `_LINKS_OF`), without `pulls` also without those decided without an order
    on the same build (`TRIED`)."""
    params: dict[str, Any] = {"fresh": now - timedelta(seconds=hubfacts.MAX_AGE_S), "limit": SCAN_LIMIT}
    if pulls is not None:
        wanted = sorted(set(pulls), key=lambda pull: (str(pull[0]), pull[1]))
        params["repos"] = [repo for repo, _number in wanted]
        params["numbers"] = [number for _repo, number in wanted]
    named = "" if pulls is None else _PULLS
    pulled = connection.execute(_FINISHED_PULLS.replace("{pulls}", named), params).fetchall()
    if selfmerge.on():
        for statement in (_FINISHED_DRAFTS, _REVIEWED_ONCE):
            pulled += connection.execute(statement.replace("{pulls}", named), params).fetchall()
    if not pulled:
        return []
    left = _left_alone(now) if pulls is None else []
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
    return [((str(wg), int(epoch), str(tag)), built) for wg, epoch, tag, built in rows][:DECIDE_PER_PASS]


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
    try:
        with connection.transaction():
            answer, events = store.decide(
                connection, key, store.Report(None), store.Scope(None, None), now=now, prefetched=prefetched
            )
            if not (_ordered_only(answer, events) or _readied_only(answer, events)):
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
    with transaction(pool) as connection:
        found = _candidates(connection, now, pulls)
    if pulls is not None:
        for key, _built in found:  # one the lock of another transaction keeps from this pass is the next sweep's
            _forget(key)
    tried: list[bool] = []
    handed = 0
    for key, built in found:
        if len(tried) >= HAND_OVERS_PER_PASS:
            break
        try:
            events = _decided(pool, key, now, tried, patient=patient)
        except (AuditHeld, psycopg.errors.LockNotAvailable):
            # another transaction holds the audit lock or the link's row: this link's transaction is rolled back and
            # nothing is remembered; the next pass (`SWEEP_SECONDS`) decides it and the rest of this one
            break
        if events is REMOVED:
            continue
        if events is None:
            _remember(key, built, now)
            continue
        for event in events:
            metrics.count(event)
        if "ordered" not in events:  # a Ready: nothing more to decide until the reader sees it out of draft
            _remember(key, built, now)
            wake(READY_JOB)
            continue
        _forget(key)
        handed += 1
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
