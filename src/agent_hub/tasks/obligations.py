"""A merge never waives Review 2 or its fixes (owner decision of 2026-12-14, ADR-1153; migration
`20261214132141_merge_obligation`).

The owner's words: "stelle sicher dass dieser fehler nicht nochmals passiert!" `github.merge` and auto-merge refuse a
head whose A38 reviews are not complete and clean (`agent_runner.github.review_rule`). A merge outside the platform -
on GitHub, by a person - passes no such check, so the hub notices every merge of a task's pull request from two
sources. Whoever merged does not matter: the facts decide.

- **The device** (source `device`): the device that reports what became of a task's pull request (`POST
  /v1/device/pr-outcomes`, `agent_hub.tasks.completion`) reports with `merged` the review facts at the merged head
  (`reviews`: `review1` and `review2`, the words of `review_rule`, read with the A38 guard's own parser and the model
  of Review 2 the approval policy names; `one_review_authors` waives no Review 2 for a merge). For a pull request of a
  core repository (ADR-1137, `hub.core_repo`; the hub names their list in its answer, `core_repos`) it also names the
  pull request in the clear (`pull`), as the involvement of ADR-1137 section 6 does.
- **The hub** (source `hub`, `observe_core`, the job `pulls.merge_obligations`): the hub's own state of the pull
  requests of the core repositories (ADR-1137: `hub.core_pull` with its review state, `hub.core_pull_change` `merged`,
  the responsible task of `hub.core_pull_task`). The hub knows neither the model nor which files changed after a
  review, so it opens an obligation only on facts no such rule can lift (`decisive`): no Review 1 comment at all, no
  Review 2 comment at all - `one_review_authors` waives none -, or a Review 2 of the merged head that found a defect.
  It does so only for a merge into a base the approval policy asks A38 reviews for (`REVIEWED_BASES`), never for a
  release pull request, and only from a row whose review counts are known at the merge: the reader or the
  reconciliation of ADR-1137 wrote it at or after the merge (`written_by` not `delivery`, `read_at` not before
  `merged_at`). A row written only from the merge's delivery, with counts 0 that nobody read, opens nothing.

**Read** (`facts_rank`, `waits_for_facts`, `hub.merge_review`): the hub decides which facts the device reads. The
device of this change carries `reviews` with every merged item: the facts it read when the hub asked for them, else
`unread`; for a base whose rule asks no A38 reviews both words are `none` (the release pull requests, a repository the
approval policy does not serve). The hub keeps them per link (`hub.merge_review`, append-only: a first row without
words while nothing was read, then every change of the read words; and once a second row without words when a device
reports a merge booked before and its facts are still not read, `confirmed`). Its answer asks the device to read the
facts of a merged link (`read_reviews`) while none were read, and again while the link's obligation waits for its
reviews or its instruction - at most `FACTS_PER_ANSWER` links per answer, the links never read first (`NEVER_READ`), so
re-reads never keep a link waiting for its first facts. A merged link of a device that reads facts and whose facts were
never read keeps its task open (`waits_for_facts`, waiting `reviews`): the absence of facts is never taken as clean
reviews. Where the hub itself read the merged core pull request at or after its merge and holds both reviews of the
merged head as clean, the link keeps nothing open either and waits for no device (`_HUB_CLEAN`, ADR-4681); a device's
later report is taken as before. An older device sends no `reviews`; its merged link opens nothing and keeps nothing
open.

**Opened** (`observe`, `observe_core`): a merged pull request of a task whose facts are not complete and clean -
`review1` other than `ok`, or `review2` other than `clean` - opens one obligation (`hub.merge_obligation`;
the append-only rows with their times are its record). A merge whose reviews were complete and clean opens none; a
merged link whose facts are not read, or of a base without A38 reviews, opens none either (and changes no
obligation). One merge has one obligation: it names the link of the device's report and the core pull request when
known, and a device's report of a core pull request whose obligation the hub opened attaches its link to it (step
`linked`). Facts that differ from the newest ones of their source are appended (`hub.merge_obligation_step` `facts`
with its `source`).

**State** (`state_of`), from the newest facts - those of the device when there are any, as they read every rule; else
those of the hub - and the steps:

- `review` ("merged, review pending"): Review 1 or Review 2 of the merged head is missing, stale, unread (the hub's
  facts of a review it could not parse) or of another model than the rules name (an opener of `one_review_authors`
  without Review 2 is missing too);
- `fix` ("merged, fix pending"): both reviews are there and Review 2 found a defect - now or in any earlier facts -,
  and no fix pull request merged yet;
- `met`: both reviews are there and, when Review 2 found a defect, a fix pull request merged (`fixed`).

The facts this module reads name no model (the result of the run only; `hub.core_pull.review2_result` counts the newest
Review 2 under the policy's model since the ADR-1417 addendum of 2026-12-21, but the obligation stays conservative).
Where the base of the merged pull request names the model of Review 2 (`MODEL_BASES`,
`review2_model` of the approval policy) and no device reported facts, they open an obligation or keep it open but never
let it close on a Review 2 without a defect: it stays `review` until a device's facts - which read the model - say
`clean`. After a Review 2 defect, a merged fix pull request closes it from either source.

A fix pull request is another pull request of the same task whose merge came after the Review 2 defect was first seen
(`defect_at`, the first `facts` step with `review2` `defects`), whenever it was opened: a link of the task merged after
it (`outcome_at`), or a core pull request of the same repository into the same base whose task links name the task,
merged after it (`merged_at`). A pull request that merged before the defect was known fixes nothing. A link whose
`outcome_at` may be the hub's time of a read of the conflict watch is no fix (`_FIX`): a link no device reports
(`HUB_OUTCOME`), and a merged link that waits for its review facts (`_UNREAD`). The base of a
link is repository data that stays on the device; the task's pull requests target the base branch (CONTRIBUTING.md).
The obligation closes (`met`) only in that state; it is never removed.

**The task** (`holds`, `waits_for_facts`): a task with an obligation that is not `met`, or with a merged link that
waits for its facts, is not done - the system does not book it as completed (`completion.complete_if_done`, waiting
`obligation` or `reviews`), and its own `task.complete` does not close it (`completion.agent_done`).

**The instruction** (`answer`): the answer of the report names the obligation of each item's link with its state and
`instruct` while no `instructed` step exists, and with it the session the instruction goes to (`session_id`,
`main_session`: the task's newest main session on the reporting device); the device then hands that session the
platform's instruction to
run the missing reviews at the merged head, post them on the merged pull request and fix every defect in a follow-up
pull request into the base branch (`agent_runner.contexts.obligations`), and names the obligation as `instructed` in its
next report (`instructed`). An obligation the hub opened reaches the task this way once a device reports the task's
link of that pull request.

**Carried** (`carried`, ADR-1468; the owner's amendment of ADR-1153 of 2026-12-17): where the hub carried Review 1 or
Review 2 over to the merged head of a core pull request in the working mode `coordinator` - it proved the task's own
diff unchanged against the head of a clean review (`agent_hub.coordinator.carry`) -, that run counts as the review of
the merged head: a word `missing` or `stale` of that run becomes `ok` (Review 1) or `clean` (Review 2), in the facts of
either source, before they open or change an obligation. Every other word stays, and the words a device reported are
kept as they were read (`hub.merge_review`). While the review records decide the hub writes no such judgement any more:
a review `agent_hub.pulls.review_carry` carried over (ADR-2930) is a record of the merged head, which both sources read
as its review, so only the judgements kept before count here.

**Result rows** (`ROWS_ONLY`, `unowed`; CONTRIBUTING.md, "A merge never waives Review 2 or any fix"): a pull request
whose whole change is result rows of test runs gets no review, so its merge leaves no obligation. The hub knows it from
the kept facts of exactly the merged head (`agent_hub.pulls.result_rows.KEPT`); without them, or as soon as the head
touches any other file, everything above holds as before. For such a pull request a review that is missing, stale or of
another model reads as there and clean, in the facts of either source, before they open or change an obligation
(`observe` for a core pull request the device names, `observe_core`, `moves`), and its merged link waits for no
device's facts (`_HUB_CLEAN`). A Review 2 that was given all the same and names a defect still opens the obligation,
and a word that was not read stays unread. The words a device reported are kept as they were read.

**Visible** (`views`): the pull-request list of a workgroup (`GET /v1/workgroups/{wg}/pr-links`) shows each link's
obligation - its state, when it opened and the fix pull request - and `?state=obligation` lists the links whose
obligation is open.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.jobs.turns import Turns, bound
from agent_hub.pulls import result_rows
from agent_hub.sessions.taskstate import lock_task
from agent_hub.tasks.pending import pending_sql, silent_sql

Connection = psycopg.Connection[Any]

UNREAD, NONE = "unread", "none"
REVIEW1 = ("ok", "missing", "stale", UNREAD, NONE)
REVIEW2 = ("clean", "defects", "missing", "stale", "model", UNREAD, NONE)
"""The words of the review facts (`agent_runner.github.review_rule`); `none` for a base without A38 reviews."""
FACTS_PER_ANSWER = 10
"""How many merged links one answer asks the device to read the review facts of (`read_reviews`, module docstring,
"Read"); the rest are asked in a later answer."""
REVIEWED2 = ("clean", "defects")
"""Review 2 is there (with or without a defect)."""
PASSING2 = ("clean",)
REVIEW, FIX, MET = "review", "fix", "met"
OPEN_STATES = (REVIEW, FIX)
DEVICE, HUB = "device", "hub"
"""The sources of the facts (module docstring)."""
REVIEWED_BASES = ("develop",)
"""The bases the shipped approval policy asks A38 reviews for (`agent_runner/github/approval-policy.json` `bases` with
`reviews: a38`; the hub may not import the runner, a test keeps both equal)."""
MODEL_BASES = ("develop",)
"""The bases the shipped approval policy names the model of Review 2 for (`review2_model` of `bases`; a test keeps both
equal): there the hub's facts, which name no model, never close an obligation (module docstring, "State")."""
LOOKBACK = timedelta(days=1)
"""How far back the job looks for a merge the hub recorded (`hub.core_pull_change` `merged`)."""
LOOKED = 100
"""How many core pull requests the job looks at together (`moves`), each such look in a short transaction of its own."""
LOCK_KEY = 1153_0001
"""The advisory lock of the job (`pg_advisory_xact_lock`): one hub process sweeps at a time."""

Pull = tuple[UUID, int]
"""A core pull request: `(repo_id, number)` of `hub.core_pull`."""
SWEEP: Turns[Pull] = Turns("pulls.merge_obligations")
"""The steps of the job another transaction's lock left over (`sweep_job`)."""


@dataclass(frozen=True)
class Facts:
    """The review facts at a merged head, as a report carries them."""

    review1: str
    review2: str

    @property
    def exempt(self) -> bool:
        """The base of the merge asks no A38 reviews (module docstring, "Read"): both words `none`."""
        return self.review1 == NONE and self.review2 == NONE

    @property
    def unknown(self) -> bool:
        """The facts are not read (module docstring, "Read"): a word `unread`, or `none` for one review only."""
        return not self.exempt and bool({self.review1, self.review2} & {UNREAD, NONE})

    @property
    def clean(self) -> bool:
        return self.review1 == "ok" and self.review2 in PASSING2

    @property
    def reviewed(self) -> bool:
        return self.review1 == "ok" and self.review2 in REVIEWED2

    @property
    def decisive(self) -> bool:
        """The hub's facts open an obligation (module docstring, "The hub"): no Review 1 at all, no Review 2 at all, or
        a Review 2 of the merged head with a defect."""
        return self.review1 == "missing" or self.review2 in ("missing", "defects")


UNKNOWN = Facts("unread", "unread")
ROWS_ONLY = (
    f"coalesce((SELECT {result_rows.KEPT} FROM hub.core_pull_facts f WHERE f.repo_id = p.repo_id"
    " AND f.number = p.number), false)"
)
"""Whether the core pull request `hub.core_pull p` is one of result rows alone (module docstring, "Result rows"): the
kept facts of exactly its head - for a merged pull request the merged head - say so (`result_rows.KEPT`)."""


def unowed(facts: Facts) -> Facts:
    """The review facts of a merged pull request of result rows alone (module docstring, "Result rows"): no review of
    it is owed, so a review that is missing, stale or of another model reads as there and clean. A Review 2 that names
    a defect stays, and so does a word that was not read."""
    review1 = facts.review1 if facts.review1 in (UNREAD, NONE) else "ok"
    review2 = facts.review2 if facts.review2 in ("defects", UNREAD, NONE) else "clean"
    return Facts(review1, review2)


@dataclass(frozen=True)
class Link:
    """A pull-request link of a task: `(org, workgroup, task)` and `(epoch, tag)`."""

    org_id: UUID
    wg_id: UUID
    task_id: UUID
    epoch: int
    tag: str


@dataclass(frozen=True)
class Obligation:
    """One obligation with the steps that decide its state (`state_of`)."""

    id: UUID
    org_id: UUID
    wg_id: UUID
    task_id: UUID
    link: tuple[int, str] | None
    pull: Pull | None
    opened_at: datetime
    device: Facts | None
    hub: Facts | None
    defect_seen: bool
    fix: tuple[int, str] | int | None
    """The fix pull request: a link `(epoch, tag)` or the number of a core pull request of the same repository."""
    instructed: bool
    met: bool
    seq: int
    defect_at: datetime | None = None
    """When a Review 2 defect was first seen (the first `facts` step with `review2` `defects`): a fix pull request
    merged after it (module docstring, "State")."""
    model_base: bool = False
    """The base of its core pull request names the model of Review 2 (`MODEL_BASES`): the hub's facts alone never
    close it (module docstring, "State")."""
    row: tuple[Any, ...] = field(default=(), repr=False, compare=False)
    """The row of `_OBLIGATION` it was built from; with `steps`, `_step` builds the next state without a read."""
    steps: tuple[tuple[Any, ...], ...] = field(default=(), repr=False, compare=False)
    """Its steps in order: `(seq, kind, source, review1, review2, epoch, tag, number, at)`."""

    @property
    def facts(self) -> Facts:
        """The newest facts that decide (module docstring, "State")."""
        return self.device or self.hub or UNKNOWN

    @property
    def state(self) -> str:
        return state_of(
            self.facts,
            defect_seen=self.defect_seen,
            fixed=self.fix is not None,
            met=self.met,
            model_unknown=self.device is None and self.model_base,
        )


def state_of(facts: Facts, *, defect_seen: bool, fixed: bool, met: bool, model_unknown: bool = False) -> str:
    """The state of an obligation (module docstring, "State"); `model_unknown`: only the hub's facts are there and
    the base names the model of Review 2, so a Review 2 without a defect is not yet known to count."""
    if met:
        return MET
    if not facts.reviewed:
        return REVIEW
    if defect_seen or facts.review2 == "defects":
        return MET if fixed else FIX
    return REVIEW if model_unknown else MET


_COLUMNS = "o.id, o.org_id, o.wg_id, o.task_id, o.epoch, o.tag, o.repo_id, o.number, o.opened_at, p.base"
_OBLIGATION = (
    f"SELECT {_COLUMNS} FROM hub.merge_obligation o LEFT JOIN hub.core_pull p ON p.repo_id = o.repo_id"
    " AND p.number = o.number WHERE {where} ORDER BY o.opened_at, o.id"
)
"""The obligations `where` names, with the base of their core pull request (`Obligation.model_base`)."""
_BY_LINKS = (
    "o.id IN (SELECT m.id FROM hub.merge_obligation m JOIN unnest(%b::uuid[], %b::int[], %b::text[]) AS k(wg_id,"
    " epoch, tag) ON m.wg_id = k.wg_id AND m.epoch = k.epoch AND m.tag = k.tag UNION ALL SELECT s.obligation_id"
    " FROM hub.merge_obligation_step s JOIN unnest(%b::uuid[], %b::int[], %b::text[]) AS k(wg_id, epoch, tag)"
    " ON s.epoch = k.epoch AND s.tag = k.tag JOIN hub.merge_obligation m ON m.id = s.obligation_id"
    " AND m.wg_id = k.wg_id WHERE s.kind = 'linked')"
)
"""The obligations of a set of links, their own (`merge_obligation (wg_id, epoch, tag)`) or attached in the link's
workgroup (the index `merge_obligation_step_link`, then the obligation's primary key): index lookups per link instead
of a test of every obligation of the workgroup (ADR-1191)."""
_BY_PULLS = (
    "o.id IN (SELECT x.id FROM unnest(%b::uuid[], %b::int[]) AS k(repo_id, number) CROSS JOIN LATERAL"
    " (SELECT m.id FROM hub.merge_obligation m WHERE m.repo_id = k.repo_id AND m.number = k.number OFFSET 0) x)"
)
"""The obligations of a set of core pull requests: one index lookup per pull request."""
_STEPS = (
    "SELECT obligation_id, seq, kind, source, review1, review2, epoch, tag, number, at FROM hub.merge_obligation_step"
    " WHERE obligation_id = ANY(%s) ORDER BY obligation_id, seq"
)
"""The steps of a set of obligations in one statement (ADR-1191), not one statement per obligation."""

Key = tuple[UUID, int, str]
"""A link `(wg_id, epoch, tag)`."""
Name = tuple[UUID, str, int]
"""A core pull request as a report names it: `(org_id, full_name, number)`, the name in lower case."""


def _built_all(connection: Connection, rows: Sequence[Sequence[Any]]) -> list[Obligation]:
    """The obligations of `_OBLIGATION` rows with their steps, read in one statement."""
    if not rows:
        return []
    steps: dict[UUID, list[tuple[Any, ...]]] = {row[0]: [] for row in rows}
    for step in connection.execute(_STEPS, ([row[0] for row in rows],)).fetchall():
        steps[step[0]].append(tuple(step[1:]))
    return [_built(tuple(row), tuple(steps[row[0]])) for row in rows]


_LISTED = "r.org_id = k.org_id AND r.full_name = k.full_name AND r.unlisted_at IS NULL AND r.coordinated"
"""The listed core repository `hub.core_repo r` a report names as `k(org_id, full_name)` (`core_repo`)."""
_NAMED = (
    f"SELECT k.n, r.id, p.base, {ROWS_ONLY} FROM unnest(%b::uuid[], %b::text[], %b::int[]) WITH ORDINALITY"
    f" AS k(org_id, full_name, number, n) JOIN hub.core_repo r ON {_LISTED}"
    " LEFT JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = k.number"
)
"""The core pull requests a report names (`Name`), each with its position (from 1), its repository, its base (none
while the hub has no row of it) and whether it is one of result rows alone (`ROWS_ONLY`); a name of no listed core
repository is left out."""
_OF_PAGE = (
    f"SELECT {_COLUMNS}, s.seq, s.kind, s.source, s.review1, s.review2, s.epoch, s.tag, s.number, s.at"
    " FROM (SELECT x.id FROM unnest(%b::uuid[]) AS k(task_id) CROSS JOIN LATERAL"
    " (SELECT m.id FROM hub.merge_obligation m WHERE m.task_id = k.task_id OFFSET 0) x"
    " UNION SELECT x.id FROM unnest(%b::uuid[], %b::int[], %b::text[]) AS k(wg_id, epoch, tag) CROSS JOIN LATERAL"
    " (SELECT m.id FROM hub.merge_obligation m WHERE m.wg_id = k.wg_id AND m.epoch = k.epoch AND m.tag = k.tag"
    " UNION ALL SELECT m.id FROM hub.merge_obligation_step l JOIN hub.merge_obligation m ON m.id = l.obligation_id"
    " WHERE l.epoch = k.epoch AND l.tag = k.tag AND l.kind = 'linked' AND m.wg_id = k.wg_id OFFSET 0) x"
    " UNION SELECT x.id FROM unnest(%b::uuid[], %b::text[], %b::int[]) AS k(org_id, full_name, number)"
    f" JOIN hub.core_repo r ON {_LISTED} CROSS JOIN LATERAL"
    " (SELECT m.id FROM hub.merge_obligation m WHERE m.repo_id = r.id AND m.number = k.number OFFSET 0) x) f"
    " CROSS JOIN LATERAL (SELECT m.* FROM hub.merge_obligation m WHERE m.id = f.id OFFSET 0) o"
    " LEFT JOIN LATERAL (SELECT c.base FROM hub.core_pull c WHERE c.repo_id = o.repo_id AND c.number = o.number"
    " OFFSET 0) p ON true"
    " LEFT JOIN LATERAL (SELECT t.* FROM hub.merge_obligation_step t WHERE t.obligation_id = o.id OFFSET 0) s ON true"
    " ORDER BY o.opened_at, o.id, s.seq"
)
"""Every obligation a page of a report can meet, one row per step in their order: those of its tasks (`of_tasks`), of
its links (`_BY_LINKS`) and of the core pull requests it names (`find_pull`). Each table is read in a lateral subquery
the planner keeps per row (`OFFSET 0`), so the plan stays index lookups per task, link, name and obligation whatever the
statistics say, and never reads every obligation (ADR-1191: one statement for the page instead of up to two per
item)."""


def _built_joined(rows: Iterable[Sequence[Any]]) -> list[Obligation]:
    """The obligations of the rows of `_OF_PAGE`, in their order: the columns of `_OBLIGATION`, then those of a step
    (null for an obligation without one)."""
    width = _COLUMNS.count(",") + 1
    found: dict[UUID, tuple[tuple[Any, ...], list[tuple[Any, ...]]]] = {}
    for row in rows:
        _row, steps = found.setdefault(row[0], (tuple(row[:width]), []))
        if row[width] is not None:
            steps.append(tuple(row[width:]))
    return [_built(row, tuple(steps)) for row, steps in found.values()]


def _built(row: tuple[Any, ...], steps: tuple[tuple[Any, ...], ...]) -> Obligation:
    facts = [(str(step[2]), Facts(str(step[3]), str(step[4]))) for step in steps if step[1] == "facts"]
    device = [found for source, found in facts if source == DEVICE]
    hub = [found for source, found in facts if source == HUB]
    fixed = next((step for step in steps if step[1] == "fixed"), None)
    fix: tuple[int, str] | int | None = None
    if fixed is not None:
        fix = int(fixed[7]) if fixed[6] is None else (int(fixed[5]), str(fixed[6]))
    linked = next(((int(step[5]), str(step[6])) for step in steps if step[1] == "linked"), None)
    defect_at = next((step[8] for step in steps if step[1] == "facts" and step[4] == "defects"), None)
    return Obligation(
        id=cast(UUID, row[0]),
        org_id=row[1],
        wg_id=row[2],
        task_id=row[3],
        link=(int(row[4]), str(row[5])) if row[5] is not None else linked,
        pull=(row[6], int(row[7])) if row[6] is not None else None,
        opened_at=row[8],
        device=device[-1] if device else None,
        hub=hub[-1] if hub else None,
        defect_seen=defect_at is not None,
        fix=fix,
        instructed=any(step[1] == "instructed" for step in steps),
        met=any(step[1] == "met" for step in steps),
        seq=int(steps[-1][0]) if steps else 0,
        defect_at=defect_at,
        model_base=row[9] in MODEL_BASES,
        row=row,
        steps=steps,
    )


def find_links(connection: Connection, keys: Iterable[Key]) -> dict[Key, Obligation]:
    """The obligation of each link `(wg_id, epoch, tag)` that has one (its own or attached, `linked`), in two
    statements for all of them (`_BY_LINKS`, `_STEPS`); the oldest when two would match."""
    wanted = set(keys)
    if not wanted:
        return {}
    ordered = sorted(wanted)
    wgs, epochs, tags = [key[0] for key in ordered], [key[1] for key in ordered], [key[2] for key in ordered]
    rows = connection.execute(_OBLIGATION.format(where=_BY_LINKS), (wgs, epochs, tags, wgs, epochs, tags)).fetchall()
    return _links_found(connection, rows)


def _links_found(connection: Connection, rows: Sequence[Any]) -> dict[Key, Obligation]:
    """The obligations of `find_links` by link, from the rows of its statement (`_BY_LINKS`)."""
    found: dict[Key, Obligation] = {}
    for built in _built_all(connection, rows):
        # every obligation the statement finds has a link of the set in its own workgroup: its own or the attached one
        found.setdefault((built.wg_id, *cast(tuple[int, str], built.link)), built)
    return found


def find(connection: Connection, wg_id: UUID, epoch: int, tag: str) -> Obligation | None:
    """The obligation of a link (its own or attached, `linked`), None without one."""
    return find_links(connection, [(wg_id, epoch, tag)]).get((wg_id, epoch, tag))


def find_pull(connection: Connection, pull: Pull) -> Obligation | None:
    """The obligation of a core pull request, None without one."""
    rows = connection.execute(_OBLIGATION.format(where="o.repo_id = %s AND o.number = %s"), pull).fetchall()
    return next(iter(_built_all(connection, rows)), None)


def _find_pulls(connection: Connection, pulls: Sequence[Pull]) -> dict[Pull, Obligation]:
    """`find_pull` of several core pull requests, those without an obligation left out: two statements for all of them
    (ADR-1191), none without a pull request."""
    found: dict[Pull, Obligation] = {}
    if pulls:
        columns = ([pull[0] for pull in pulls], [pull[1] for pull in pulls])
        rows = connection.execute(_OBLIGATION.format(where=_BY_PULLS), columns).fetchall()
        for built in _built_all(connection, rows):
            found.setdefault(cast(Pull, built.pull), built)  # the oldest first, as `find_pull` takes it
    return found


def of_tasks(connection: Connection, task_ids: Collection[UUID]) -> dict[UUID, list[Obligation]]:
    """Every obligation of each task, oldest first, in two statements for all of them (ADR-1191)."""
    found: dict[UUID, list[Obligation]] = {task_id: [] for task_id in task_ids}
    if found:
        rows = connection.execute(_OBLIGATION.format(where="o.task_id = ANY(%s)"), (sorted(found),)).fetchall()
        for built in _built_all(connection, rows):
            found[built.task_id].append(built)
    return found


def of_task(connection: Connection, task_id: UUID) -> list[Obligation]:
    """Every obligation of a task, oldest first."""
    return of_tasks(connection, [task_id])[task_id]


_STEP_COLUMNS = "obligation_id, seq, kind, source, review1, review2, epoch, tag, number, at"


def _step(
    connection: Connection, obligation: Obligation, now: datetime, kind: str, page: Page | None = None, **values: Any
) -> Obligation:
    """Append a step; the obligation with it, built from what it was and the new step (its task is locked, so no
    other request writes to it meanwhile). With `page` the step waits there for `save_page`."""
    step = (
        obligation.seq + 1,
        kind,
        values.get("source"),
        values.get("review1"),
        values.get("review2"),
        values.get("epoch"),
        values.get("tag"),
        values.get("number"),
        now,
    )
    if page is not None:
        page.steps.append((obligation.id, *step))
        if kind != "instructed":  # no list shows whether the instruction was handed (`view`)
            page.moved.add(obligation.task_id)
    else:
        connection.execute(
            f"INSERT INTO hub.merge_obligation_step ({_STEP_COLUMNS}) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (obligation.id, *step),
        )
    return _built(obligation.row, (*obligation.steps, step))


def _reread(connection: Connection, obligation: Obligation) -> Obligation:
    rows = connection.execute(_OBLIGATION.format(where="o.id = %s"), (obligation.id,)).fetchall()
    return _built_all(connection, rows)[0]


def _facts(
    connection: Connection,
    obligation: Obligation,
    source: str,
    facts: Facts,
    now: datetime,
    *,
    page: Page | None = None,
) -> Obligation:
    """Append the facts of a source when they differ from its newest ones (module docstring, "Opened")."""
    newest = obligation.device if source == DEVICE else obligation.hub
    if obligation.met or facts == newest:
        return obligation
    return _step(
        connection, obligation, now, "facts", page, source=source, review1=facts.review1, review2=facts.review2
    )


def _open(
    connection: Connection,
    owner: tuple[UUID, UUID, UUID],
    link: tuple[int, str] | None,
    pull: Pull | None,
    now: datetime,
) -> Obligation | None:
    """A new obligation of `(org, workgroup, task)` for a link and/or a core pull request; None when another request
    opened one for either key meanwhile (the caller reads it again)."""
    ident = UUID(uuid7(int(now.timestamp() * 1000)))
    found = connection.execute(
        "INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, epoch, tag, repo_id, number, opened_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id, org_id, wg_id, task_id,"
        " epoch, tag, repo_id, number, opened_at, (SELECT p.base FROM hub.core_pull p WHERE p.repo_id ="
        " merge_obligation.repo_id AND p.number = merge_obligation.number)",
        (
            ident,
            *owner,
            None if link is None else link[0],
            None if link is None else link[1],
            None if pull is None else pull[0],
            None if pull is None else pull[1],
            now,
        ),
    ).fetchone()
    return None if found is None else _built(tuple(found), ())


@dataclass(frozen=True)
class Page:
    """What a report reads of a whole page before its first item and what its items write (`page_sent`, `save_page`;
    ADR-1191: a fixed number of round trips, however many items the page has). The report holds the global audit lock,
    which every writer of an obligation takes before it writes (`agent_hub.sessions.taskstate.lock_tasks_sent`), so
    what was read stays true until the report commits, and an obligation the page opens meets no other one."""

    repos: dict[tuple[UUID, str], UUID]
    """The listed core repository of each `(org_id, full_name)` the page names; a name of none is left out."""
    bases: dict[Pull, str | None]
    """The base of each named core pull request (none while the hub has no row of it)."""
    runs: dict[Pull, frozenset[int]]
    """The review runs the hub carried over to the merged head of a named core pull request (`carried`)."""
    owed: dict[UUID, Obligation]
    """Every obligation of `_OF_PAGE` and every one the page opened, by its ID, as it is after the last step."""
    pulls: dict[Pull, UUID]
    """The obligation of each core pull request that has one, by its ID in `owed`."""
    opened: list[tuple[Any, ...]] = field(default_factory=list)
    """The rows of `hub.merge_obligation` the page adds."""
    steps: list[tuple[Any, ...]] = field(default_factory=list)
    """The rows of `hub.merge_obligation_step` the page adds (`_STEP_COLUMNS`)."""
    moved: set[UUID] = field(default_factory=set)
    """The tasks of which the page opened an obligation or took one on: what the lists of the links show of it, and its
    figure, are worked out again after the commit (`agent_hub.sessions.taskstate.LINKS_SIGNAL`)."""
    rows: set[Pull] = field(default_factory=set)
    """The named core pull requests of result rows alone (`ROWS_ONLY`), which owe no review (`unowed`)."""

    def pull(self, name: Name) -> Pull | None:
        """The core pull request of a name, None for a name of no listed core repository."""
        repo_id = self.repos.get((name[0], name[1]))
        return None if repo_id is None else (repo_id, name[2])

    def keep(self, obligation: Obligation) -> None:
        """Take an obligation as it is after a step, or a new one."""
        self.owed[obligation.id] = obligation
        if obligation.pull is not None:
            self.pulls.setdefault(obligation.pull, obligation.id)

    def of_pull(self, pull: Pull) -> Obligation | None:
        """The obligation of a named core pull request (`find_pull`), None without one."""
        found = self.pulls.get(pull)
        return None if found is None else self.owed[found]

    def open(
        self, owner: tuple[UUID, UUID, UUID], link: tuple[int, str], pull: Pull | None, now: datetime
    ) -> Obligation:
        """A new obligation (`_open`), whose row waits for `save_page`."""
        row = (UUID(uuid7(int(now.timestamp() * 1000))), *owner, *link, *(pull or (None, None)), now)
        self.opened.append(row)
        return _built((*row, None if pull is None else self.bases.get(pull)), ())


@dataclass(frozen=True)
class Known:
    """What a report knows of its links, read in three statements for all of them (`known`; ADR-1191: a set query,
    not one per item): the obligation of each link that has one and the newest kept review facts of each link that has
    some (`(seq, review1, review2)` of `hub.merge_review`). The writes of the report keep it current (`observe`,
    `instructed`); its task locks keep every other writer away from these links meanwhile."""

    obligations: dict[Key, Obligation]
    reviews: dict[Key, tuple[int, str | None, str | None]]
    unsaved: list[tuple[UUID, int, str, int, datetime, str | None, str | None]] = field(default_factory=list)
    """The rows of `hub.merge_review` a report adds (`_remember`, `confirmed`), written together by `save_reviews`: one
    statement for a page of `MAX_ITEMS` merged items instead of one per item (ADR-1191)."""
    page: Page | None = field(default=None, repr=False)
    """The page these links belong to (`page_sent`), None for the one link of a caller without a page (`known`)."""


_NEWEST_REVIEWS = (
    "SELECT DISTINCT ON (r.wg_id, r.epoch, r.tag) r.wg_id, r.epoch, r.tag, r.seq, r.review1, r.review2"
    " FROM hub.merge_review r JOIN unnest(%b::uuid[], %b::int[], %b::text[]) AS k(wg_id, epoch, tag)"
    " ON r.wg_id = k.wg_id AND r.epoch = k.epoch AND r.tag = k.tag ORDER BY r.wg_id, r.epoch, r.tag, r.seq DESC"
)
"""The newest kept review facts of a set of links (the primary key of `hub.merge_review`)."""


def known(connection: Connection, keys: Iterable[Key]) -> Known:
    """What is known of the links `(wg_id, epoch, tag)` (`Known`)."""
    return known_sent(connection, keys)()


def known_sent(connection: Connection, keys: Iterable[Key]) -> Callable[[], Known]:
    """`known` with its two reads - the review facts (`_NEWEST_REVIEWS`) and the obligations of the links (`_BY_LINKS`)
    - sent now and read by the returned function: in a pipeline they cost one wait, together with the statements the
    caller sends before it reads (`agent_hub.tasks.completion.report`). The steps of the obligations found are read
    after that (`_built_all`)."""
    wanted = sorted(set(keys))
    if not wanted:
        return lambda: Known({}, {})
    arrays = ([key[0] for key in wanted], [key[1] for key in wanted], [key[2] for key in wanted])
    reviews_sent = connection.execute(_NEWEST_REVIEWS, arrays)
    links_sent = connection.execute(_OBLIGATION.format(where=_BY_LINKS), (*arrays, *arrays))

    def read() -> Known:
        rows = reviews_sent.fetchall()
        reviews = {(row[0], int(row[1]), str(row[2])): (int(row[3]), row[4], row[5]) for row in rows}
        return Known(_links_found(connection, links_sent.fetchall()), reviews)

    return read


def page_sent(
    connection: Connection,
    keys: Iterable[Key],
    task_ids: Collection[UUID],
    names: Mapping[Name, bool],
) -> Callable[[], Known]:
    """What a report knows of a page (`Known` with its `Page`): the review facts of its links (`_NEWEST_REVIEWS`),
    every obligation it can meet with its steps (`_OF_PAGE`), the core pull requests it names (`_NAMED`) and the runs
    carried to those whose value in `names` is true (`agent_hub.coordinator.carry.carried_runs_sent`) - at most four
    statements, sent now and read by the returned function: in the pipeline of a report one wait together with the lock
    of its tasks, whatever the number of its items (ADR-1191). The caller sent the lock of the tasks before."""
    from agent_hub.coordinator import carry  # noqa: PLC0415 - the coordinator imports the tasks area

    wanted = sorted(set(keys))
    arrays = ([key[0] for key in wanted], [key[1] for key in wanted], [key[2] for key in wanted])
    named = sorted(names)
    columns = _columns(named)
    reviews_sent = connection.execute(_NEWEST_REVIEWS, arrays)
    owed_sent = connection.execute(_OF_PAGE, (sorted(task_ids), *arrays, *columns))
    named_sent = connection.execute(_NAMED, columns) if named else None
    wanting = [name for name in named if names[name]]
    runs_sent = carry.carried_runs_sent(connection, _columns(wanting)) if wanting else None

    def read() -> Known:
        rows = reviews_sent.fetchall()
        reviews = {(row[0], int(row[1]), str(row[2])): (int(row[3]), row[4], row[5]) for row in rows}
        page = Page({}, {}, {}, {}, {})
        obligations: dict[Key, Obligation] = {}
        for built in _built_joined(owed_sent.fetchall()):  # the oldest first: `setdefault` keeps it, as `find_links`
            page.keep(built)
            if built.link is not None:
                obligations.setdefault((built.wg_id, *built.link), built)
        for row in [] if named_sent is None else named_sent.fetchall():
            org_id, full_name, number = named[int(row[0]) - 1]
            page.repos[(org_id, full_name)] = row[1]
            page.bases[(row[1], number)] = row[2]
            if row[3]:
                page.rows.add((row[1], number))
        runs = {} if runs_sent is None else runs_sent()
        pulls = [(page.pull(wanting[position]), found) for position, found in runs.items()]
        page.runs.update({pull: found for pull, found in pulls if pull is not None})
        return Known(obligations, reviews, page=page)

    return read


def _columns(names: Sequence[Name]) -> tuple[list[UUID], list[str], list[int]]:
    """The names as the three arrays of `k(org_id, full_name, number)`."""
    return [name[0] for name in names], [name[1] for name in names], [name[2] for name in names]


def name_of(org_id: UUID, pull: tuple[str, int]) -> Name:
    """The core pull request an item of a report names (`pull`), as `core_repo` looks its repository up."""
    return (org_id, pull[0].lower(), pull[1])


def counts_carried(facts: Facts | None) -> bool:
    """Whether a run the hub carried over can change the facts of a merged core pull request (`carried`): only read
    facts with a word `missing` or `stale` ask for them."""
    from agent_hub.coordinator import carry  # noqa: PLC0415 - the coordinator imports the tasks area

    if facts is None or facts.unknown or facts.exempt:
        return False
    return bool({facts.review1, facts.review2} & set(carry.UNCOVERED))


def _key(link: Link) -> Key:
    return (link.wg_id, link.epoch, link.tag)


def observe(
    connection: Connection,
    link: Link,
    facts: Facts | None,
    now: datetime,
    pull: Pull | None = None,
    *,
    kept: Known | None = None,
) -> Obligation | None:
    """The review facts a device's report carried with `merged` for a task's link (module docstring, "Opened"), with
    the core pull request it named (`pull`, None for another repository): the obligation it opened or that the link
    has, None when it has none. Facts that are not read or of a base without A38 reviews ("Read") open and change no
    obligation, and those of a pull request of result rows alone are read as `unowed` ("Result rows"; the facts are
    kept as the device read them). Its task is locked; `kept` is what the report read of its links (`known`), kept
    current here."""
    state = known(connection, [_key(link)]) if kept is None else kept
    if facts is not None:
        _remember(link, facts, now, state)
        if facts.unknown or facts.exempt:
            facts = None
        elif pull is not None:
            facts = carried(connection, pull, facts, state.page)
            if state.page is not None and pull in state.page.rows:
                facts = unowed(facts)
    found = _observed(connection, link, facts, now, pull, found=state.obligations.get(_key(link)), page=state.page)
    if found is not None:
        _keep(state, link, found)
    if kept is None:
        save_reviews(connection, state)  # a report with `kept` saves them once after all its items
    return found


def _keep(kept: Known, link: Link, obligation: Obligation) -> None:
    """Keep what is known of a link current after its obligation changed."""
    kept.obligations[_key(link)] = obligation
    if kept.page is not None:
        kept.page.keep(obligation)


def _observed(
    connection: Connection,
    link: Link,
    facts: Facts | None,
    now: datetime,
    pull: Pull | None,
    *,
    found: Obligation | None,
    page: Page | None = None,
) -> Obligation | None:
    """`observe` from the link's obligation `found` (None without one), with what the report read of its page and
    where its rows wait (`page`), or by a statement each without one."""
    if found is None and pull is not None:
        owned = find_pull(connection, pull) if page is None else page.of_pull(pull)
        if owned is not None and owned.link is None and owned.task_id == link.task_id:
            found = _step(connection, owned, now, "linked", page, epoch=link.epoch, tag=link.tag)
        elif owned is not None:
            pull = None  # the core pull request's obligation belongs to another link or task
    if found is None:
        if facts is None or facts.clean:
            return None
        owner, key = (link.org_id, link.wg_id, link.task_id), (link.epoch, link.tag)
        if page is not None:
            found = page.open(owner, key, pull, now)
        else:
            found = _open(connection, owner, key, pull, now) or find(connection, link.wg_id, *key)
        if found is None:
            return None
    return found if facts is None else _facts(connection, found, DEVICE, facts, now, page=page)


def _remember(link: Link, facts: Facts, now: datetime, kept: Known) -> None:
    """Keep the facts of a merged link a device reported (`hub.merge_review`, module docstring, "Read"): facts that
    are not read only as the first row of the link (it waits for its facts; NULL words), read facts when they differ
    from the newest row (`kept.reviews`, kept current here). The row waits in `kept.unsaved` for `save_reviews`."""
    newest = kept.reviews.get(_key(link))
    words: tuple[str | None, str | None] = (None, None) if facts.unknown else (facts.review1, facts.review2)
    if newest is not None and (facts.unknown or tuple(newest[1:]) == words):
        return
    seq = 1 if newest is None else newest[0] + 1
    kept.unsaved.append((link.wg_id, link.epoch, link.tag, seq, now, *words))
    kept.reviews[_key(link)] = (seq, *words)


def confirmed(link: Link, facts: Facts | None, now: datetime, kept: Known) -> None:
    """Keep that a device reported a merge that was booked before, with facts that are not read or none (`_remember`
    keeps no row for these): one second row without words in `hub.merge_review`, once per link. The first row without
    words does not say whether the hub or a device's own first report booked the merge, and neither does the time of
    the outcome, so it is kept for both. The hub writes only the first row, so every later row is a device's
    (`agent_hub.records.todos.OUTSIDE_PULL`). The link waits for its facts as before. Called before `observe`."""
    if (facts is None or facts.unknown) and kept.reviews.get(_key(link)) == (1, None, None):
        kept.unsaved.append((link.wg_id, link.epoch, link.tag, 2, now, None, None))
        kept.reviews[_key(link)] = (2, None, None)


def save_reviews(connection: Connection, kept: Known) -> None:
    """Write the rows `_remember` and `confirmed` kept (`Known.unsaved`) in one statement, in their order; nothing
    without one. A report calls it after its items and before anything reads `hub.merge_review` again (`holds_all`)."""
    if not kept.unsaved:
        return
    columns = list(zip(*kept.unsaved, strict=True))
    connection.execute(
        "INSERT INTO hub.merge_review (wg_id, epoch, tag, seq, at, review1, review2) SELECT * FROM"
        " unnest(%b::uuid[], %b::int[], %b::text[], %b::int[], %b::timestamptz[], %b::text[], %b::text[])",
        [list(column) for column in columns],
    )
    kept.unsaved.clear()


def save_page(connection: Connection, page: Page) -> None:
    """Write the obligations and the steps the items of a page added (`Page.opened`, `Page.steps`), at most one
    statement each, the obligations first; nothing without one. No answer is read, so in the pipeline of a report they
    cost no wait. Both are plain inserts: the report holds the audit lock every writer of an obligation takes, so none
    of them can exist already (`Page`); one that did would end the report, which stores nothing then."""
    if page.opened:
        connection.execute(
            "INSERT INTO hub.merge_obligation (id, org_id, wg_id, task_id, epoch, tag, repo_id, number, opened_at)"
            " SELECT * FROM unnest(%b::uuid[], %b::uuid[], %b::uuid[], %b::uuid[], %b::int[], %b::text[], %b::uuid[],"
            " %b::int[], %b::timestamptz[])",
            [list(column) for column in zip(*page.opened, strict=True)],
        )
        page.opened.clear()
    if page.steps:
        connection.execute(
            f"INSERT INTO hub.merge_obligation_step ({_STEP_COLUMNS}) SELECT * FROM unnest(%b::uuid[], %b::int[],"
            " %b::text[], %b::text[], %b::text[], %b::text[], %b::int[], %b::text[], %b::int[], %b::timestamptz[])",
            [list(column) for column in zip(*page.steps, strict=True)],
        )
        page.steps.clear()


_KNOWN = (
    "EXISTS (SELECT 1 FROM hub.merge_review r WHERE r.wg_id = l.wg_id AND r.epoch = l.epoch AND r.tag = l.tag"
    " AND r.review1 IS NOT NULL)"
)
_UNREAD = (
    "l.session_id IS NOT NULL AND l.outcome = 'merged' AND EXISTS (SELECT 1 FROM hub.merge_review r"
    f" WHERE r.wg_id = l.wg_id AND r.epoch = l.epoch AND r.tag = l.tag) AND NOT {_KNOWN}"
)
"""A merged link `hub.pr_link l` of a session that waits for its review facts (`waits_for_facts`)."""
HUB_OUTCOME = (
    "l.session_id IS NOT NULL AND EXISTS (SELECT 1 FROM hub.pr_involvement r WHERE r.wg_id = l.wg_id"
    " AND r.epoch = l.epoch AND r.tag = l.tag AND r.session_id = l.session_id AND r.role = 'resolved_conflicts')"
    " AND NOT EXISTS (SELECT 1 FROM hub.pr_involvement r WHERE r.wg_id = l.wg_id AND r.epoch = l.epoch"
    " AND r.tag = l.tag AND r.session_id = l.session_id AND r.role IN ('created', 'adopted'))"
)
"""A link `hub.pr_link l` no device reports, whose outcome the hub settles from the conflict watch at its own time of
the read (`agent_hub.contexts.watch.HUB_OUTCOME`, which names this one): its `outcome_at` never becomes GitHub's, so
it is no fix of an obligation (`_FIX`)."""
_HUB_CLEAN = (
    "EXISTS (SELECT 1 FROM hub.pr_link_watch w JOIN hub.core_pull_task x ON x.repo_id = w.repo_id"
    " AND x.number = w.number AND x.task_id = l.task_id JOIN hub.core_repo cr ON cr.id = w.repo_id"
    " AND cr.unlisted_at IS NULL AND cr.coordinated JOIN hub.core_pull p ON p.repo_id = w.repo_id"
    " AND p.number = w.number WHERE w.wg_id = l.wg_id AND w.epoch = l.epoch AND w.tag = l.tag"
    " AND p.state = 'merged' AND p.written_by <> 'delivery' AND p.read_at >= p.merged_at"
    " AND ((p.review1_on_head AND p.review1_result = 'no_defect'"
    " AND p.review2_on_head AND p.review2_result = 'no_defect')"
    f" OR ({ROWS_ONLY} AND NOT coalesce(p.review1_on_head AND p.review1_result = 'defects', false)"
    " AND NOT coalesce(p.review2_on_head AND p.review2_result = 'defects', false)))"
    " AND NOT EXISTS (SELECT 1 FROM hub.pull_record b WHERE b.repo_id = p.repo_id AND b.number = p.number"
    " AND b.head_sha = p.head_sha AND b.kind = 'review' AND b.blockers > 0)"
    " AND NOT EXISTS (SELECT 1 FROM hub.task_mode m WHERE m.task_id = l.task_id AND m.mode = 'coordinator'"
    " AND m.state = 'on')"
    f" AND ({pending_sql('l.task_id')}) IS NULL AND NOT {silent_sql('l.task_id')})"
)
"""The hub itself read the core pull request of the merged link `hub.pr_link l` at or after its merge and holds both
reviews of the merged head as clean (ADR-4681 section 1; the times as `_CORE_PULL`): the link then waits for no device.
The pull request is the one the watch names, only while the hub's own records tie it to the link's task
(`hub.core_pull_task`, as `agent_hub.contexts.watch.PULL_STATE`). A merged pull request of result rows alone
(`ROWS_ONLY`) owes no review, so it waits for none either unless the newest review of a run is one of the merged head
and names a defect; a defect a review named at an earlier head says nothing of the merged one, as for every merge
(`core_facts` reads such a review as stale). A merge
blocker recorded at that head holds whoever reviewed. Anything else - no such row, a missing, stale or unparsed
review, a defect, a task a person put into the working mode `coordinator`, whose behaviour stays as it is - says
nothing here, and the link waits for the facts its device reports as before. So it does while something of the task
still waits or its device is silent (`agent_hub.tasks.pending`, KONZEPT E-106): these facts of the hub never close a
task that has not ended. No row of `hub.merge_review` is written for it: rows with words are a device's alone
(`agent_hub.records.todos.OUTSIDE_PULL`), and a later report still opens an obligation."""
_PENDING = f"{_UNREAD} AND NOT {_HUB_CLEAN}"
"""A merged link that keeps its task open until its review facts arrive (`waits_for_facts`). `_FIX` reads `_UNREAD`
alone: whether the link's time may be the hub's own has nothing to do with its reviews."""
FACTS_PENDING = _PENDING
"""`_PENDING` for a read that chooses its links itself (`agent_hub.tasks.completion.closes_sql`): over a row `l` with
the columns `wg_id`, `epoch`, `tag`, `task_id`, `session_id` and `outcome` of `hub.pr_link`."""
_WAITING = f"SELECT DISTINCT l.task_id FROM hub.pr_link l WHERE l.task_id = ANY(%s) AND {_PENDING}"


def facts_pending(task: str) -> str:
    """SQL that holds when the task `task` (an SQL expression of its ID) has a merged link that waits for its review
    facts (`waits_for_facts`; `agent_hub.tasks.completion.pulls_ended` leaves such a task to the report that brings
    them)."""
    return f"EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.task_id = {task} AND {_PENDING})"


def waits_for_facts(connection: Connection, task_ids: Collection[UUID]) -> set[UUID]:
    """The tasks of `task_ids` with a merged link that waits for its review facts (module docstring, "Read"): a device
    that reads them reported the merge, no read facts arrived yet, and the hub does not hold both reviews of the merged
    head as clean itself (`_HUB_CLEAN`); one statement for all of them."""
    return {row[0] for row in connection.execute(_WAITING, (sorted(task_ids),)).fetchall()}


OBLIGATION, FACTS = "obligation", "reviews"
"""What keeps a task open (`holds`; `waiting` of the report's answer)."""


def holds_all(connection: Connection, owed: Mapping[UUID, Sequence[Obligation]]) -> dict[UUID, str | None]:
    """What of a merge keeps each task open (module docstring, "The task"), from its obligations `owed` (`of_tasks`,
    `settle_all`): `obligation` while one is not `met`, else `reviews` (`waits_for_facts`), else None."""
    held = _owing(owed)
    rest = [task_id for task_id, why in held.items() if why is None]
    if rest:
        held.update(dict.fromkeys(waits_for_facts(connection, rest), FACTS))
    return held


def _owing(owed: Mapping[UUID, Sequence[Obligation]]) -> dict[UUID, str | None]:
    """`obligation` for each task with one that is not `met`, None for the others (`holds_all`)."""
    return {
        task_id: OBLIGATION if any(found.state in OPEN_STATES for found in each) else None
        for task_id, each in owed.items()
    }


def holds(connection: Connection, task_id: UUID) -> str | None:
    """What of a merge keeps the task open (`holds_all` of the one task)."""
    return holds_all(connection, of_tasks(connection, [task_id]))[task_id]


NEVER_READ, REREAD = 0, 1
"""The ranks of `facts_rank`: the answer asks for the links never read first."""


def facts_rank(kept: Known, link: Link) -> int | None:
    """Whether the answer asks the device to read the review facts of a merged link (`read_reviews`, module docstring,
    "Read"), and how urgently: `NEVER_READ` while none were read yet, `REREAD` while its obligation waits for its
    reviews or its instruction, None otherwise; from what the report knows of its links (`known`). Only the first rows
    of a link hold no words (`_remember`, `confirmed`), so its facts were read when its newest row has words."""
    newest = kept.reviews.get(_key(link))
    if newest is None or newest[1] is None:
        return NEVER_READ
    found = kept.obligations.get(_key(link))
    waits = found is not None and (found.state == REVIEW or (found.state in OPEN_STATES and not found.instructed))
    return REREAD if waits else None


def main_sessions(connection: Connection, task_ids: Collection[UUID], device: UUID) -> dict[UUID, UUID | None]:
    """The session the instruction of an obligation goes to (module docstring, "The instruction"), for each task: its
    newest main session on the reporting device, None without one; one statement for all of them."""
    return main_sessions_sent(connection, task_ids, device)()


def main_sessions_sent(
    connection: Connection, task_ids: Collection[UUID], device: UUID
) -> Callable[[], dict[UUID, UUID | None]]:
    """`main_sessions` with its statement sent now and its answer read by the returned function (in a pipeline, one
    wait with the statements sent before the read, `agent_hub.tasks.completion.report`)."""
    found: dict[UUID, UUID | None] = dict.fromkeys(task_ids)
    if not found:
        return lambda: found
    sent = connection.execute(
        "SELECT DISTINCT ON (task_id) task_id, id FROM hub.session WHERE task_id = ANY(%s) AND depth = 0"
        " AND device_id = %s ORDER BY task_id, created_at DESC, id DESC",
        (sorted(found), device),
    )

    def read() -> dict[UUID, UUID | None]:
        found.update({row[0]: row[1] for row in sent.fetchall()})
        return found

    return read


def main_session(connection: Connection, task_id: UUID, device: UUID) -> UUID | None:
    """`main_sessions` of one task."""
    return main_sessions(connection, [task_id], device)[task_id]


def carried(connection: Connection, pull: Pull, facts: Facts, page: Page | None = None) -> Facts:
    """The review facts of a merged core pull request with the runs the hub carried over to its merged head counted
    (module docstring, "Carried"; `agent_hub.coordinator.carry.covered`); with `page` from the runs it read."""
    from agent_hub.coordinator import carry  # noqa: PLC0415 - the coordinator imports the tasks area

    if page is not None:
        return Facts(*carry.covered_by(page.runs.get(pull, frozenset()), facts.review1, facts.review2))
    return Facts(*carry.covered(connection, pull, facts.review1, facts.review2))


def core_facts(row: Sequence[Any]) -> Facts:
    """The hub's facts of a core pull request from its review state (ADR-1137 section 5): `(review1_count,
    review1_result, review1_on_head, review2_count, review2_result, review2_on_head)` of `hub.core_pull`, at its
    current head - for a merged pull request the merged head. Review 1 is `ok` only with `no_defect` (as
    `agent_hub.pulls.derive` reads it); a Review 1 with defects, or a result the hub could not parse, is `unread`,
    never a review that counts. Review 2 is `clean` only with `no_defect` and `defects` only with `defects`."""
    count1, result1, on_head1, count2, result2, on_head2 = row
    if count1 == 0:
        review1 = "missing"
    elif result1 != "no_defect":
        review1 = "unread"
    else:
        review1 = "ok" if on_head1 else "stale"
    if count2 == 0:
        review2 = "missing"
    elif result2 not in ("no_defect", "defects"):
        review2 = "unread"
    elif not on_head2:
        review2 = "stale"
    else:
        review2 = "defects" if result2 == "defects" else "clean"
    return Facts(review1, review2)


_CORE_COLUMNS = (
    "p.state, p.base, p.release, p.merged_at, p.review1_count, p.review1_result, p.review1_on_head,"
    " p.review2_count, p.review2_result, p.review2_on_head, p.written_by <> 'delivery' AND p.read_at >= p.merged_at,"
    f" {ROWS_ONLY}"
)
_CORE_PULL = f"SELECT {_CORE_COLUMNS} FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s"
"""The row of a core pull request; its column before the last says whether its review counts are known at the merge
(module docstring, "The hub"): the reader or the reconciliation of ADR-1137 wrote the row at or after the merge. The
last one says whether it is a pull request of result rows alone (`ROWS_ONLY`)."""
_CORE_PULLS = (
    f"SELECT k.n, {_CORE_COLUMNS} FROM unnest(%b::uuid[], %b::int[]) WITH ORDINALITY AS k(repo_id, number, n)"
    " CROSS JOIN LATERAL (SELECT c.* FROM hub.core_pull c WHERE c.repo_id = k.repo_id AND c.number = k.number"
    " OFFSET 0) p"
)
"""`_CORE_PULL` of several core pull requests, each with its position (from 1): one lookup of the key per pull request
in one statement (ADR-1191)."""


def _counts(row: Sequence[Any]) -> bool:
    """Whether the core pull request of a row `_CORE_PULL` is a merge whose reviews the hub judges: into a base with
    A38 reviews, no release, its review counts known at the merge."""
    return row[0] == "merged" and not row[2] and row[1] in REVIEWED_BASES and bool(row[10])


def _hub_facts(connection: Connection, pull: Pull, row: Sequence[Any]) -> Facts:
    """The hub's facts of the merged core pull request of the row `_CORE_PULL`: `core_facts` with the runs carried over
    (`carried`), read as `unowed` for a pull request of result rows alone (module docstring, "Result rows")."""
    facts = carried(connection, pull, core_facts(row[4:10]))
    return unowed(facts) if row[11] else facts


_RESPONSIBLE = (
    "SELECT t.org_id, t.wg_id, t.id FROM hub.core_pull_task l JOIN hub.task t ON t.id = l.task_id"
    " WHERE l.repo_id = %s AND l.number = %s"
    " ORDER BY (l.role IS NOT DISTINCT FROM 'created') DESC, l.at DESC, l.id DESC LIMIT 1"
)
"""The responsible task of a core pull request (ADR-1137 section 6): the newest link of role `created`, else the
newest link."""
_ANSWERED = (
    "SELECT k.n FROM unnest(%b::uuid[], %b::int[]) WITH ORDINALITY AS k(repo_id, number, n)"
    " WHERE EXISTS (SELECT 1 FROM hub.core_pull_task l JOIN hub.task t ON t.id = l.task_id"
    " WHERE l.repo_id = k.repo_id AND l.number = k.number)"
)
"""The positions (from 1) of the core pull requests that have a responsible task (`_RESPONSIBLE`)."""


def observe_core(connection: Connection, pull: Pull, now: datetime) -> Obligation | None:
    """The hub's facts of a merged core pull request (module docstring, "The hub"): the obligation it opened or that
    the pull request has, None when it has none. Locks the task."""
    row = connection.execute(_CORE_PULL, pull).fetchone()
    if row is None or not _counts(row):
        return None
    facts = _hub_facts(connection, pull, row)
    found = find_pull(connection, pull)
    if found is None:
        if not facts.decisive:
            return None
        owner = connection.execute(_RESPONSIBLE, pull).fetchone()
        if owner is None:
            return None  # a pull request without a task has nobody to instruct (ADR-1153, Consequences)
        lock_task(connection, owner[2])
        found = _open(connection, (owner[0], owner[1], owner[2]), None, pull, now) or find_pull(connection, pull)
        if found is None:
            return None
    else:
        lock_task(connection, found.task_id)
        found = _reread(connection, found)
    return _facts(connection, found, HUB, facts, now)


_FIX = (
    "SELECT k.n, x.epoch, x.tag FROM unnest(%b::uuid[], %b::timestamptz[], %b::uuid[], %b::int[], %b::text[])"
    " WITH ORDINALITY AS k(task_id, seen, wg_id, epoch, tag, n) CROSS JOIN LATERAL (SELECT l.epoch, l.tag"
    " FROM hub.pr_link l WHERE l.task_id = k.task_id AND l.session_id IS NOT NULL AND l.outcome = 'merged'"
    " AND l.outcome_at > k.seen AND NOT (l.wg_id = k.wg_id AND l.epoch = k.epoch AND l.tag = k.tag)"
    f" AND NOT ({_UNREAD}) AND NOT ({HUB_OUTCOME}) ORDER BY l.outcome_at, l.epoch, l.tag LIMIT 1) x"
)
"""A fix pull request of each of a set of obligations, with its position (from 1): another link of the same task whose
merge (`outcome_at`) came after the Review 2 defect was first seen (`Obligation.defect_at`; module docstring, "State"),
whenever it was opened. A merged link whose time may be the hub's time of a read of the conflict watch, which says
nothing of when GitHub merged it (`agent_hub.tasks.completion.settle_watched`), is none: one that waits for its review
facts (`_UNREAD`; its device's report brings GitHub's time with the facts) and one no device reports
(`HUB_OUTCOME`)."""
_CORE_FIX = (
    "SELECT k.n, x.number FROM unnest(%b::uuid[], %b::int[], %b::timestamptz[], %b::uuid[]) WITH ORDINALITY"
    " AS k(repo_id, number, seen, task_id, n) CROSS JOIN LATERAL (SELECT p.number FROM hub.core_pull p"
    " JOIN hub.core_pull o ON o.repo_id = p.repo_id AND o.number = k.number WHERE p.repo_id = k.repo_id"
    " AND p.number <> o.number AND p.state = 'merged' AND p.base = o.base AND p.merged_at > k.seen"
    " AND EXISTS (SELECT 1 FROM hub.core_pull_task l WHERE l.repo_id = p.repo_id AND l.number = p.number"
    " AND l.task_id = k.task_id) ORDER BY p.merged_at, p.number LIMIT 1) x"
)
"""A fix pull request of each of a set of obligations of core pull requests, with its position (from 1): another core
pull request of the same repository into the same base whose task links name the task and whose merge (`merged_at`) came
after the defect was first seen."""


def _fixes_sent(connection: Connection, owed: Iterable[Obligation]) -> Callable[[], dict[UUID, dict[str, Any]]]:
    """The fix pull request of each obligation of `owed` in the state `fix` that has one (module docstring, "State"),
    by the obligation's ID: a link of its task (`_FIX`) before a core pull request (`_CORE_FIX`). Two statements for
    all of them, none without such an obligation, sent now and read by the returned function (ADR-1191). In that state
    a defect was seen, so `defect_at` is set."""
    fixing = [found for found in owed if not found.met and found.state == FIX]
    if not fixing:
        return dict
    links = [(found.task_id, found.defect_at, found.wg_id, *(found.link or (0, ""))) for found in fixing]
    links_sent = connection.execute(_FIX, [list(column) for column in zip(*links, strict=True)])
    core = [found for found in fixing if found.pull is not None]
    core_sent = None
    if core:
        pulls = [(*cast(Pull, found.pull), found.defect_at, found.task_id) for found in core]
        core_sent = connection.execute(_CORE_FIX, [list(column) for column in zip(*pulls, strict=True)])

    def read() -> dict[UUID, dict[str, Any]]:
        fixes: dict[UUID, dict[str, Any]] = {}
        for row in [] if core_sent is None else core_sent.fetchall():
            fixes[core[int(row[0]) - 1].id] = {"number": int(row[1])}
        for row in links_sent.fetchall():
            fixes[fixing[int(row[0]) - 1].id] = {"epoch": int(row[1]), "tag": str(row[2])}
        return fixes

    return read


def settle_all(connection: Connection, task_ids: Collection[UUID], now: datetime) -> dict[UUID, list[Obligation]]:
    """Close what the obligations of each task now meet (module docstring, "State"): a fix pull request that merged is
    recorded (`fixed`), and an obligation in the state `met` closes (`met`). The tasks' obligations after it, read in
    two statements for all of them (`of_tasks`); the tasks are locked."""
    owed = of_tasks(connection, task_ids)
    fixes = _fixes_sent(connection, [found for each in owed.values() for found in each])()
    return {task_id: _settled(connection, each, now, fixes) for task_id, each in owed.items()}


def settle(connection: Connection, task_id: UUID, now: datetime) -> list[Obligation]:
    """`settle_all` of one task."""
    return settle_all(connection, [task_id], now)[task_id]


def _settled(
    connection: Connection,
    owed: Sequence[Obligation],
    now: datetime,
    fixes: Mapping[UUID, dict[str, Any]],
    page: Page | None = None,
) -> list[Obligation]:
    found = []
    for obligation in owed:
        current = obligation
        if not current.met:
            if current.id in fixes:
                current = _step(connection, current, now, "fixed", page, **fixes[current.id])
            if current.state == MET:
                current = _step(connection, current, now, "met", page)
        found.append(current)
    return found


def settle_page_sent(
    connection: Connection, kept: Known, task_ids: Collection[UUID], now: datetime
) -> Callable[[], dict[UUID, str | None]]:
    """What a report does after its last item (ADR-1191: one wait for the page): write what its items added
    (`save_reviews`, `save_page`), close what the obligations of its tasks now meet (`settle_all`, from the obligations
    the page keeps, read under the audit lock) and answer what of a merge keeps each task open (`holds_all`). The reads
    - the fix pull requests and the tasks that wait for review facts, which only a task without an obligation in the
    state `review` needs - go out now after the writes, whose outcomes and facts they read; the returned function takes
    their answers and writes the steps of the obligations that closed. `kept` is current afterwards."""
    page = cast(Page, kept.page)
    save_reviews(connection, kept)
    save_page(connection, page)
    owed: dict[UUID, list[Obligation]] = {task_id: [] for task_id in task_ids}
    for obligation in sorted(page.owed.values(), key=lambda found: (found.opened_at, found.id)):
        if obligation.task_id in owed:
            owed[obligation.task_id].append(obligation)
    fixing = _fixes_sent(connection, [found for each in owed.values() for found in each])
    asked = sorted(task_id for task_id, each in owed.items() if all(found.state != REVIEW for found in each))
    waiting = connection.execute(_WAITING, (asked,)) if asked else None

    def read() -> dict[UUID, str | None]:
        fixes = fixing()
        settled = {task_id: _settled(connection, each, now, fixes, page) for task_id, each in owed.items()}
        save_page(connection, page)
        for each in settled.values():
            for obligation in each:
                page.keep(obligation)
        for key, obligation in kept.obligations.items():
            kept.obligations[key] = page.owed[obligation.id]
        held = _owing(settled)
        for row in [] if waiting is None else waiting.fetchall():
            held[row[0]] = held[row[0]] or FACTS
        return held

    return read


def instructed(connection: Connection, link: Link, obligation_id: UUID, now: datetime, kept: Known) -> bool:
    """The device handed the instruction of the link's obligation to the task's session (module docstring, "The
    instruction"); False when the link has no such obligation or it was recorded before. `kept` is what the report
    read of its links (`known`), kept current here."""
    found = kept.obligations.get(_key(link))
    if found is None or found.id != obligation_id or found.instructed:
        return False
    _keep(kept, link, _step(connection, found, now, "instructed", kept.page))
    return True


def answer(
    connection: Connection,
    obligation: Obligation | None,
    device: UUID,
    sessions: dict[UUID, UUID | None] | None = None,
) -> dict[str, Any] | None:
    """The obligation of an item's link as the answer of the report names it (module docstring, "The instruction"):
    with `instruct` the session to hand the instruction to (`session_id`, `main_session` on the reporting device),
    when there is one. `sessions` keeps the session of each task for the other items of the same report."""
    if obligation is None:
        return None
    state = obligation.state
    instruct = state in OPEN_STATES and not obligation.instructed
    found: dict[str, Any] = {"id": str(obligation.id), "state": state, "instruct": instruct}
    asked = {} if sessions is None else sessions
    if instruct and obligation.task_id not in asked:
        asked[obligation.task_id] = main_session(connection, obligation.task_id, device)
    session = asked[obligation.task_id] if instruct else None
    if session is not None:
        found["session_id"] = str(session)
    return found


def view(obligation: Obligation) -> dict[str, Any]:
    """The obligation of a link as the pull-request list shows it (module docstring, "Visible"): the fix pull request
    as a link `{epoch, tag}` or a core pull request `{number}` of the same repository."""
    fix = obligation.fix
    shown: dict[str, Any] | None = None
    if isinstance(fix, tuple):
        shown = {"epoch": fix[0], "tag": fix[1]}
    elif fix is not None:
        shown = {"number": fix}
    return {"state": obligation.state, "opened_at": format_time(obligation.opened_at), "fix": shown}


def views(connection: Connection, wg_id: UUID, keys: Iterable[tuple[int, str]]) -> Mapping[tuple[int, str], Any]:
    """`view` of every listed link of the workgroup that has an obligation (its own or attached); None for the
    others; three statements for the whole page (`find_links`)."""
    found: dict[tuple[int, str], Any] = dict.fromkeys(keys)
    for (_wg, epoch, tag), built in find_links(connection, [(wg_id, *key) for key in found]).items():
        found[(epoch, tag)] = view(built)
    return found


UNMET = "NOT EXISTS (SELECT 1 FROM hub.merge_obligation_step m WHERE m.obligation_id = o.id AND m.kind = 'met')"
"""SQL that holds for an obligation `hub.merge_obligation o` that is not `met` (`agent_hub.tasks.completion.
pulls_ended` leaves such a task to the reports that settle it)."""


def core_repo(connection: Connection, org_id: UUID, full_name: str) -> UUID | None:
    """The listed core repository of an organization a device's report names (`pull`), None for another one (also
    for a repository the hub reads only for the overview of ADR-1516, which takes no part in coordination)."""
    found = connection.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL AND coordinated",
        (org_id, full_name.lower()),
    ).fetchone()
    return None if found is None else cast(UUID, found[0])


def core_repos(connection: Connection, orgs: Collection[UUID]) -> list[str]:
    """The listed core repositories of the organizations of a report (`core_repos` of its answer): the device names
    a merged pull request of one of them in the clear (module docstring, "The device")."""
    return core_repos_sent(connection, orgs)()


def core_repos_sent(connection: Connection, orgs: Collection[UUID]) -> Callable[[], list[str]]:
    """`core_repos` with its statement sent now and its answer read by the returned function (in a pipeline, one wait
    with the statements sent before the read, `agent_hub.tasks.completion.report`)."""
    if not orgs:
        return list
    sent = connection.execute(
        "SELECT DISTINCT full_name FROM hub.core_repo WHERE org_id = ANY(%s) AND unlisted_at IS NULL"
        " AND full_name IS NOT NULL AND coordinated ORDER BY full_name",
        (sorted(orgs),),
    )
    return lambda: [str(row[0]) for row in sent.fetchall()]


_DUE = (
    "SELECT DISTINCT c.repo_id, c.number FROM hub.core_pull_change c WHERE c.kind = 'merged' AND c.at >= %s"
    " UNION SELECT o.repo_id, o.number FROM hub.merge_obligation o WHERE o.repo_id IS NOT NULL"
    " AND NOT EXISTS (SELECT 1 FROM hub.merge_obligation_step s WHERE s.obligation_id = o.id AND s.kind = 'met')"
)
"""The core pull requests the job looks at: every merge the hub recorded within `LOOKBACK` and every one whose
obligation is open."""


def due(connection: Connection, now: datetime) -> list[Pull]:
    """The core pull requests a pass of the job looks at (`_DUE`)."""
    rows = connection.execute(_DUE, (now - LOOKBACK,)).fetchall()
    return sorted((cast(UUID, row[0]), int(row[1])) for row in rows)


def moves(connection: Connection, pulls: Sequence[Pull]) -> dict[Pull, tuple[bool, Obligation | None]]:
    """Whether `sweep_pull` would write something for each of the pull requests, and its obligation as it stands: the
    reads of `observe_core` and `settle` without any lock (ADR-4716 section 7). Most of the due pull requests did not
    move since the last pass, and each of them took the global audit lock before. The answer is a look, not the
    decision: `sweep_pull` reads everything again under the locks. At most nine statements, however many pull requests
    there are (ADR-1191)."""
    from agent_hub.coordinator import carry  # noqa: PLC0415 - the coordinator imports the tasks area

    answers: dict[Pull, tuple[bool, Obligation | None]] = dict.fromkeys(pulls, (False, None))
    columns = ([pull[0] for pull in pulls], [pull[1] for pull in pulls])
    read = connection.execute(_CORE_PULLS, columns).fetchall()
    rows = {pulls[int(row[0]) - 1]: row[1:] for row in read if _counts(row[1:])}
    facts = {pull: core_facts(row[4:10]) for pull, row in rows.items()}
    wanting = [pull for pull, seen in facts.items() if {seen.review1, seen.review2} & set(carry.UNCOVERED)]
    runs = carry.carried_runs_of(connection, wanting)
    for pull, seen in facts.items():
        counted = Facts(*carry.covered_by(runs.get(pull, frozenset()), seen.review1, seen.review2))
        facts[pull] = unowed(counted) if rows[pull][11] else counted
    found = _find_pulls(connection, list(facts))
    unopened = [pull for pull, seen in facts.items() if pull not in found and seen.decisive]
    if unopened:
        answered = ([pull[0] for pull in unopened], [pull[1] for pull in unopened])
        for (position,) in connection.execute(_ANSWERED, answered).fetchall():
            answers[unopened[int(position) - 1]] = (True, None)
    owed = of_tasks(connection, {obligation.task_id for obligation in found.values()})
    fixes = _fixes_sent(connection, [each for listed in owed.values() for each in listed])()
    for pull, obligation in found.items():
        writes = (not obligation.met and facts[pull] != obligation.hub) or any(
            not each.met and (each.id in fixes or each.state == MET) for each in owed[obligation.task_id]
        )
        answers[pull] = (writes, obligation)
    return answers


def sweep_pull(connection: Connection, pull: Pull, now: datetime) -> tuple[Obligation | None, bool]:
    """The hub's facts of one core pull request (`observe_core`) and what the obligations of its task now meet
    (`settle`), under the job's advisory lock; its obligation after it, None without one, and whether an obligation of
    the task opened or moved on: its newest step is of `now`."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    found = observe_core(connection, pull, now)
    if found is None:
        return None, False
    owed = settle(connection, found.task_id, now)
    return find_pull(connection, pull), any(each.steps and each.steps[-1][8] == now for each in owed)


def sweep_job(context: Any) -> int:
    """One pass of the job `pulls.merge_obligations` (`agent_hub.pulls.jobs`; module docstring, "The hub"): the number
    of open obligations of the core pull requests it looked at. It looks at `LOOKED` due ones together, and one that
    would write nothing takes no lock (`moves`). Every other one is a step in a transaction of its own, so a pass holds
    one task's lock at a time; a step waits for a lock only for a moment and comes first in the next pass otherwise
    (`SWEEP`, `agent_hub.jobs.turns`). One that opened or moved on begins the pass of the links' stored states after
    its commit (`agent_hub.contexts.linkstates.wake`): their lists and figures show it."""
    from agent_hub.contexts import linkstates  # noqa: PLC0415 - the job imports this module

    with transaction(context.pool) as connection:
        pulls = due(connection, context.clock())
    still = 0
    moved: list[Pull] = []
    for start in range(0, len(pulls), LOOKED):
        with transaction(context.pool) as connection:
            looks = moves(connection, pulls[start : start + LOOKED])
        for pull, (writes, found) in looks.items():
            if writes:
                moved.append(pull)
            else:
                still += found is not None and found.state in OPEN_STATES
    with SWEEP.round() as pass_:
        for pull in pass_.turns(moved):
            found, stepped = None, False
            with pass_.step(pull) as wait_ms, transaction(context.pool) as connection:
                bound(connection, wait_ms)
                found, stepped = sweep_pull(connection, pull, context.clock())
            if stepped:
                linkstates.wake()
            still += found is not None and found.state in OPEN_STATES
    return still
