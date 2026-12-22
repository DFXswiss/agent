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
`unread`; for a base whose rule asks no A38 reviews both words are `none` (the release pull requests, a repository
the approval policy does not serve). The hub keeps them per link (`hub.merge_review`, append-only: a first row without
words while nothing was read, then every change of the read words). Its answer asks the device to read the facts of a
merged link (`read_reviews`) while none were read, and again while the link's obligation waits for its reviews or its
instruction - at most `FACTS_PER_ANSWER` links per answer, the links never read first (`NEVER_READ`), so re-reads
never keep a link waiting for its first facts. A merged link of a device that reads facts and whose facts
were never read keeps its task open (`waits_for_facts`, waiting `reviews`): the absence of facts is never taken as
clean reviews. An older device sends no `reviews`; its merged link opens nothing and keeps nothing open.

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
kept as they were read (`hub.merge_review`).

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
from agent_hub.sessions.taskstate import lock_task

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
LOCK_KEY = 1153_0001
"""The advisory lock of the job (`pg_advisory_xact_lock`): one hub process sweeps at a time."""

Pull = tuple[UUID, int]
"""A core pull request: `(repo_id, number)` of `hub.core_pull`."""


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
_STEPS = (
    "SELECT obligation_id, seq, kind, source, review1, review2, epoch, tag, number, at FROM hub.merge_obligation_step"
    " WHERE obligation_id = ANY(%s) ORDER BY obligation_id, seq"
)
"""The steps of a set of obligations in one statement (ADR-1191), not one statement per obligation."""

Key = tuple[UUID, int, str]
"""A link `(wg_id, epoch, tag)`."""


def _built_all(connection: Connection, rows: Sequence[Sequence[Any]]) -> list[Obligation]:
    """The obligations of `_OBLIGATION` rows with their steps, read in one statement."""
    if not rows:
        return []
    steps: dict[UUID, list[tuple[Any, ...]]] = {row[0]: [] for row in rows}
    for step in connection.execute(_STEPS, ([row[0] for row in rows],)).fetchall():
        steps[step[0]].append(tuple(step[1:]))
    return [_built(tuple(row), tuple(steps[row[0]])) for row in rows]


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


def _step(connection: Connection, obligation: Obligation, now: datetime, kind: str, **values: Any) -> Obligation:
    """Append a step; the obligation with it, built from what it was and the new step (its task is locked, so no
    other request writes to it meanwhile)."""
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
    connection.execute(
        "INSERT INTO hub.merge_obligation_step (obligation_id, seq, kind, source, review1, review2, epoch, tag,"
        " number, at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (obligation.id, *step),
    )
    return _built(obligation.row, (*obligation.steps, step))


def _reread(connection: Connection, obligation: Obligation) -> Obligation:
    rows = connection.execute(_OBLIGATION.format(where="o.id = %s"), (obligation.id,)).fetchall()
    return _built_all(connection, rows)[0]


def _facts(connection: Connection, obligation: Obligation, source: str, facts: Facts, now: datetime) -> Obligation:
    """Append the facts of a source when they differ from its newest ones (module docstring, "Opened")."""
    newest = obligation.device if source == DEVICE else obligation.hub
    if obligation.met or facts == newest:
        return obligation
    return _step(connection, obligation, now, "facts", source=source, review1=facts.review1, review2=facts.review2)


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
class Known:
    """What a report knows of its links, read in three statements for all of them (`known`; ADR-1191: a set query,
    not one per item): the obligation of each link that has one and the newest kept review facts of each link that has
    some (`(seq, review1, review2)` of `hub.merge_review`). The writes of the report keep it current (`observe`,
    `instructed`); its task locks keep every other writer away from these links meanwhile."""

    obligations: dict[Key, Obligation]
    reviews: dict[Key, tuple[int, str | None, str | None]]
    unsaved: list[tuple[UUID, int, str, int, datetime, str | None, str | None]] = field(default_factory=list)
    """The rows of `hub.merge_review` the report's facts add (`_remember`), written together by `save_reviews`: one
    statement for a page of `MAX_ITEMS` merged items instead of one per item (ADR-1191)."""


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
    obligation. Its task is locked; `kept` is what the report read of its links (`known`), kept current here."""
    state = known(connection, [_key(link)]) if kept is None else kept
    if facts is not None:
        _remember(link, facts, now, state)
        if facts.unknown or facts.exempt:
            facts = None
        elif pull is not None:
            facts = carried(connection, pull, facts)
    found = _observed(connection, link, facts, now, pull, found=state.obligations.get(_key(link)))
    if found is not None:
        state.obligations[_key(link)] = found
    if kept is None:
        save_reviews(connection, state)  # a report with `kept` saves them once after all its items
    return found


def _observed(
    connection: Connection,
    link: Link,
    facts: Facts | None,
    now: datetime,
    pull: Pull | None,
    *,
    found: Obligation | None,
) -> Obligation | None:
    """`observe` from the link's obligation `found` (None without one)."""
    if found is None and pull is not None:
        owned = find_pull(connection, pull)
        if owned is not None and owned.link is None and owned.task_id == link.task_id:
            found = _step(connection, owned, now, "linked", epoch=link.epoch, tag=link.tag)
        elif owned is not None:
            pull = None  # the core pull request's obligation belongs to another link or task
    if found is None:
        if facts is None or facts.clean:
            return None
        owner = (link.org_id, link.wg_id, link.task_id)
        found = _open(connection, owner, (link.epoch, link.tag), pull, now) or find(
            connection, link.wg_id, link.epoch, link.tag
        )
        if found is None:
            return None
    return found if facts is None else _facts(connection, found, DEVICE, facts, now)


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


def save_reviews(connection: Connection, kept: Known) -> None:
    """Write the rows `_remember` kept (`Known.unsaved`) in one statement, in their order; nothing without one. A
    report calls it after its items and before anything reads `hub.merge_review` again (`holds_all`)."""
    if not kept.unsaved:
        return
    columns = list(zip(*kept.unsaved, strict=True))
    connection.execute(
        "INSERT INTO hub.merge_review (wg_id, epoch, tag, seq, at, review1, review2) SELECT * FROM"
        " unnest(%b::uuid[], %b::int[], %b::text[], %b::int[], %b::timestamptz[], %b::text[], %b::text[])",
        [list(column) for column in columns],
    )
    kept.unsaved.clear()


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
_WAITING = f"SELECT DISTINCT l.task_id FROM hub.pr_link l WHERE l.task_id = ANY(%s) AND {_UNREAD}"


def facts_pending(task: str) -> str:
    """SQL that holds when the task `task` (an SQL expression of its ID) has a merged link that waits for its review
    facts (`waits_for_facts`; `agent_hub.tasks.completion.pulls_ended` leaves such a task to the report that brings
    them)."""
    return f"EXISTS (SELECT 1 FROM hub.pr_link l WHERE l.task_id = {task} AND {_UNREAD})"


def waits_for_facts(connection: Connection, task_ids: Collection[UUID]) -> set[UUID]:
    """The tasks of `task_ids` with a merged link that waits for its review facts (module docstring, "Read"): a device
    that reads them reported the merge, and no read facts arrived yet; one statement for all of them."""
    return {row[0] for row in connection.execute(_WAITING, (sorted(task_ids),)).fetchall()}


OBLIGATION, FACTS = "obligation", "reviews"
"""What keeps a task open (`holds`; `waiting` of the report's answer)."""


def holds_all(connection: Connection, owed: Mapping[UUID, Sequence[Obligation]]) -> dict[UUID, str | None]:
    """What of a merge keeps each task open (module docstring, "The task"), from its obligations `owed` (`of_tasks`,
    `settle_all`): `obligation` while one is not `met`, else `reviews` (`waits_for_facts`), else None."""
    held: dict[UUID, str | None] = {
        task_id: OBLIGATION if any(found.state in OPEN_STATES for found in each) else None
        for task_id, each in owed.items()
    }
    rest = [task_id for task_id, why in held.items() if why is None]
    if rest:
        held.update(dict.fromkeys(waits_for_facts(connection, rest), FACTS))
    return held


def holds(connection: Connection, task_id: UUID) -> str | None:
    """What of a merge keeps the task open (`holds_all` of the one task)."""
    return holds_all(connection, of_tasks(connection, [task_id]))[task_id]


NEVER_READ, REREAD = 0, 1
"""The ranks of `facts_rank`: the answer asks for the links never read first."""


def facts_rank(kept: Known, link: Link) -> int | None:
    """Whether the answer asks the device to read the review facts of a merged link (`read_reviews`, module docstring,
    "Read"), and how urgently: `NEVER_READ` while none were read yet, `REREAD` while its obligation waits for its
    reviews or its instruction, None otherwise; from what the report knows of its links (`known`). Only the first row
    of a link holds no words (`_remember`), so its facts were read when its newest row has words."""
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


def carried(connection: Connection, pull: Pull, facts: Facts) -> Facts:
    """The review facts of a merged core pull request with the runs the hub carried over to its merged head counted
    (module docstring, "Carried"; `agent_hub.coordinator.carry.covered`)."""
    from agent_hub.coordinator import carry  # noqa: PLC0415 - the coordinator imports the tasks area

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


_CORE_PULL = (
    "SELECT p.state, p.base, p.release, p.merged_at, p.review1_count, p.review1_result, p.review1_on_head,"
    " p.review2_count, p.review2_result, p.review2_on_head, p.written_by <> 'delivery' AND p.read_at >= p.merged_at"
    " FROM hub.core_pull p WHERE p.repo_id = %s AND p.number = %s"
)
"""The row of a core pull request; its last column says whether its review counts are known at the merge (module
docstring, "The hub"): the reader or the reconciliation of ADR-1137 wrote the row at or after the merge."""
_RESPONSIBLE = (
    "SELECT t.org_id, t.wg_id, t.id FROM hub.core_pull_task l JOIN hub.task t ON t.id = l.task_id"
    " WHERE l.repo_id = %s AND l.number = %s"
    " ORDER BY (l.role IS NOT DISTINCT FROM 'created') DESC, l.at DESC, l.id DESC LIMIT 1"
)
"""The responsible task of a core pull request (ADR-1137 section 6): the newest link of role `created`, else the
newest link."""


def observe_core(connection: Connection, pull: Pull, now: datetime) -> Obligation | None:
    """The hub's facts of a merged core pull request (module docstring, "The hub"): the obligation it opened or that
    the pull request has, None when it has none. Locks the task."""
    row = connection.execute(_CORE_PULL, pull).fetchone()
    if row is None or row[0] != "merged" or row[2] or row[1] not in REVIEWED_BASES or not row[10]:
        return None
    facts = carried(connection, pull, core_facts(row[4:10]))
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
    "SELECT l.epoch, l.tag FROM hub.pr_link l WHERE l.task_id = %s AND l.session_id IS NOT NULL"
    " AND l.outcome = 'merged' AND l.outcome_at > %s AND NOT (l.wg_id = %s AND l.epoch = %s AND l.tag = %s)"
    f" AND NOT ({_UNREAD}) AND NOT ({HUB_OUTCOME}) ORDER BY l.outcome_at, l.epoch, l.tag LIMIT 1"
)
"""A fix pull request of an obligation: another link of the same task whose merge (`outcome_at`) came after the Review 2
defect was first seen (`Obligation.defect_at`; module docstring, "State"), whenever it was opened. A merged link whose
time may be the hub's time of a read of the conflict watch, which says nothing of when GitHub merged it
(`agent_hub.tasks.completion.settle_watched`), is none: one that waits for its review facts (`_UNREAD`; its device's
report brings GitHub's time with the facts) and one no device reports (`HUB_OUTCOME`)."""
_CORE_FIX = (
    "SELECT p.number FROM hub.core_pull p JOIN hub.core_pull o ON o.repo_id = p.repo_id AND o.number = %s"
    " WHERE p.repo_id = %s AND p.number <> o.number AND p.state = 'merged' AND p.base = o.base AND p.merged_at > %s"
    " AND EXISTS (SELECT 1 FROM hub.core_pull_task l WHERE l.repo_id = p.repo_id AND l.number = p.number"
    " AND l.task_id = %s) ORDER BY p.merged_at, p.number LIMIT 1"
)
"""A fix pull request of an obligation of a core pull request: another core pull request of the same repository into
the same base whose task links name the task and whose merge (`merged_at`) came after the defect was first seen."""


def _fix_of(connection: Connection, obligation: Obligation) -> dict[str, Any] | None:
    """The fix pull request of an obligation in the state `fix` (module docstring, "State"), None without one; in that
    state a defect was seen, so `defect_at` is set."""
    seen, link = cast(datetime, obligation.defect_at), obligation.link
    found = connection.execute(
        _FIX, (obligation.task_id, seen, obligation.wg_id, *(link if link is not None else (0, "")))
    ).fetchone()
    if found is not None:
        return {"epoch": int(found[0]), "tag": str(found[1])}
    if obligation.pull is not None:
        repo_id, number = obligation.pull
        core = connection.execute(_CORE_FIX, (number, repo_id, seen, obligation.task_id)).fetchone()
        if core is not None:
            return {"number": int(core[0])}
    return None


def settle_all(connection: Connection, task_ids: Collection[UUID], now: datetime) -> dict[UUID, list[Obligation]]:
    """Close what the obligations of each task now meet (module docstring, "State"): a fix pull request that merged is
    recorded (`fixed`), and an obligation in the state `met` closes (`met`). The tasks' obligations after it, read in
    two statements for all of them (`of_tasks`); the tasks are locked."""
    return {task_id: _settled(connection, each, now) for task_id, each in of_tasks(connection, task_ids).items()}


def settle(connection: Connection, task_id: UUID, now: datetime) -> list[Obligation]:
    """`settle_all` of one task."""
    return settle_all(connection, [task_id], now)[task_id]


def _settled(connection: Connection, owed: Sequence[Obligation], now: datetime) -> list[Obligation]:
    found = []
    for obligation in owed:
        current = obligation
        if current.met:
            found.append(current)
            continue
        if current.state == FIX:
            fix = _fix_of(connection, current)
            if fix is not None:
                current = _step(connection, current, now, "fixed", **fix)
        if current.state == MET:
            current = _step(connection, current, now, "met")
        found.append(current)
    return found


def instructed(connection: Connection, link: Link, obligation_id: UUID, now: datetime, kept: Known) -> bool:
    """The device handed the instruction of the link's obligation to the task's session (module docstring, "The
    instruction"); False when the link has no such obligation or it was recorded before. `kept` is what the report
    read of its links (`known`), kept current here."""
    found = kept.obligations.get(_key(link))
    if found is None or found.id != obligation_id or found.instructed:
        return False
    kept.obligations[_key(link)] = _step(connection, found, now, "instructed")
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


_UNMET = "NOT EXISTS (SELECT 1 FROM hub.merge_obligation_step m WHERE m.obligation_id = o.id AND m.kind = 'met')"
UNMET = _UNMET
"""SQL that holds for an obligation `hub.merge_obligation o` that is not `met` (`agent_hub.tasks.completion.
pulls_ended` leaves such a task to the reports that settle it)."""
OPEN_FILTER = (
    " AND (pr_link.epoch, pr_link.tag) IN (SELECT o.epoch, o.tag FROM hub.merge_obligation o WHERE o.wg_id = %s"
    f" AND o.tag IS NOT NULL AND {_UNMET} UNION ALL SELECT s.epoch, s.tag FROM hub.merge_obligation o"
    f" JOIN hub.merge_obligation_step s ON s.obligation_id = o.id AND s.kind = 'linked' WHERE o.wg_id = %s"
    f" AND {_UNMET})"
)
"""The links whose obligation is open (`GET .../pr-links?state=obligation`), its own link or the attached one: the
set of the workgroup's open obligations is read once per page (the parameters: the workgroup, twice), instead of a
test of every obligation of the workgroup for every link (ADR-1191). `merge_obligation_step_met` finds the closed
ones."""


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


def sweep_pull(connection: Connection, pull: Pull, now: datetime) -> Obligation | None:
    """The hub's facts of one core pull request (`observe_core`) and what the obligations of its task now meet
    (`settle`), under the job's advisory lock; its obligation after it, None without one."""
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
    found = observe_core(connection, pull, now)
    if found is None:
        return None
    settle(connection, found.task_id, now)
    return find_pull(connection, pull)


def sweep_job(context: Any) -> int:
    """One pass of the job `pulls.merge_obligations` (`agent_hub.pulls.jobs`; module docstring, "The hub"): each due
    core pull request in a transaction of its own, so a pass holds one task's lock at a time; the number of open
    obligations of the core pull requests it looked at."""
    with transaction(context.pool) as connection:
        pulls = due(connection, context.clock())
    still = 0
    for pull in pulls:
        with transaction(context.pool) as connection:
            found = sweep_pull(connection, pull, context.clock())
        still += found is not None and found.state in OPEN_STATES
    return still
