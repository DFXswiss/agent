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

The hub's facts know no model. Where the base of the merged pull request names the model of Review 2 (`MODEL_BASES`,
`review2_model` of the approval policy) and no device reported facts, they open an obligation or keep it open but never
let it close on a Review 2 without a defect: it stays `review` until a device's facts - which read the model - say
`clean`. After a Review 2 defect, a merged fix pull request closes it from either source.

A fix pull request is another pull request of the same task whose merge came after the Review 2 defect was first seen
(`defect_at`, the first `facts` step with `review2` `defects`), whenever it was opened: a link of the task merged after
it (`outcome_at`), or a core pull request of the same repository into the same base whose task links name the task,
merged after it (`merged_at`). A pull request that merged before the defect was known fixes nothing. The base of a
link is repository data that stays on the device; the task's pull requests target the base branch (CONTRIBUTING.md).
The obligation closes (`met`) only in that state; it is never removed.

**The task** (`open_for`, `waits_for_facts`): a task with an obligation that is not `met`, or with a merged link that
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

**Visible** (`views`): the pull-request list of a workgroup (`GET /v1/workgroups/{wg}/pr-links`) shows each link's
obligation - its state, when it opened and the fix pull request - and `?state=obligation` lists the links whose
obligation is open.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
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
equal): there the hub's facts, which know no model, never close an obligation (module docstring, "State")."""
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
_LINKED = (
    "EXISTS (SELECT 1 FROM hub.merge_obligation_step s WHERE s.obligation_id = o.id AND s.kind = 'linked'"
    " AND s.epoch = {epoch} AND s.tag = {tag})"
)
_BY_LINK = "o.wg_id = %s AND ((o.epoch = %s AND o.tag = %s) OR " + _LINKED.format(epoch="%s", tag="%s") + ")"


def _steps(connection: Connection, obligation: UUID) -> list[tuple[Any, ...]]:
    return connection.execute(
        "SELECT seq, kind, source, review1, review2, epoch, tag, number, at FROM hub.merge_obligation_step"
        " WHERE obligation_id = %s ORDER BY seq",
        (obligation,),
    ).fetchall()


def _built(connection: Connection, row: Sequence[Any]) -> Obligation:
    steps = _steps(connection, row[0])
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
    )


def find(connection: Connection, wg_id: UUID, epoch: int, tag: str) -> Obligation | None:
    """The obligation of a link (its own or attached, `linked`), None without one."""
    row = connection.execute(_OBLIGATION.format(where=_BY_LINK), (wg_id, epoch, tag, epoch, tag)).fetchone()
    return None if row is None else _built(connection, row)


def find_pull(connection: Connection, pull: Pull) -> Obligation | None:
    """The obligation of a core pull request, None without one."""
    row = connection.execute(_OBLIGATION.format(where="o.repo_id = %s AND o.number = %s"), pull).fetchone()
    return None if row is None else _built(connection, row)


def of_task(connection: Connection, task_id: UUID) -> list[Obligation]:
    """Every obligation of a task, oldest first."""
    rows = connection.execute(_OBLIGATION.format(where="o.task_id = %s"), (task_id,)).fetchall()
    return [_built(connection, row) for row in rows]


def open_for(connection: Connection, task_id: UUID) -> bool:
    """Whether the task has an obligation that is not `met` (module docstring, "The task")."""
    return any(found.state in OPEN_STATES for found in of_task(connection, task_id))


def _step(connection: Connection, obligation: Obligation, now: datetime, kind: str, **values: Any) -> Obligation:
    connection.execute(
        "INSERT INTO hub.merge_obligation_step (obligation_id, seq, at, kind, source, review1, review2, epoch, tag,"
        " number) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            obligation.id,
            obligation.seq + 1,
            now,
            kind,
            values.get("source"),
            values.get("review1"),
            values.get("review2"),
            values.get("epoch"),
            values.get("tag"),
            values.get("number"),
        ),
    )
    return _reread(connection, obligation)


def _reread(connection: Connection, obligation: Obligation) -> Obligation:
    row = connection.execute(_OBLIGATION.format(where="o.id = %s"), (obligation.id,)).fetchone()
    return _built(connection, cast(Sequence[Any], row))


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
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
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
    if found is None:
        return None
    return _reread(connection, Obligation(ident, *owner, None, None, now, None, None, False, None, False, False, 0))


def observe(
    connection: Connection, link: Link, facts: Facts | None, now: datetime, pull: Pull | None = None
) -> Obligation | None:
    """The review facts a device's report carried with `merged` for a task's link (module docstring, "Opened"), with
    the core pull request it named (`pull`, None for another repository): the obligation it opened or that the link
    has, None when it has none. Facts that are not read or of a base without A38 reviews ("Read") open and change no
    obligation. Its task is locked."""
    if facts is not None:
        _remember(connection, link, facts, now)
        if facts.unknown or facts.exempt:
            facts = None
    found = find(connection, link.wg_id, link.epoch, link.tag)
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


_REVIEWS = (
    "SELECT seq, review1, review2 FROM hub.merge_review WHERE wg_id = %s AND epoch = %s AND tag = %s"
    " ORDER BY seq DESC LIMIT 1"
)


def _remember(connection: Connection, link: Link, facts: Facts, now: datetime) -> None:
    """Keep the facts of a merged link a device reported (`hub.merge_review`, module docstring, "Read"): facts that
    are not read only as the first row of the link (it waits for its facts; NULL words), read facts when they differ
    from the newest row."""
    newest = connection.execute(_REVIEWS, (link.wg_id, link.epoch, link.tag)).fetchone()
    words = (None, None) if facts.unknown else (facts.review1, facts.review2)
    if newest is not None and (facts.unknown or tuple(newest[1:]) == words):
        return
    connection.execute(
        "INSERT INTO hub.merge_review (wg_id, epoch, tag, seq, at, review1, review2)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (link.wg_id, link.epoch, link.tag, 1 if newest is None else int(newest[0]) + 1, now, *words),
    )


_KNOWN = (
    "EXISTS (SELECT 1 FROM hub.merge_review r WHERE r.wg_id = l.wg_id AND r.epoch = l.epoch AND r.tag = l.tag"
    " AND r.review1 IS NOT NULL)"
)
_WAITING = (
    "SELECT 1 FROM hub.pr_link l WHERE l.task_id = %s AND l.session_id IS NOT NULL AND l.outcome = 'merged'"
    " AND EXISTS (SELECT 1 FROM hub.merge_review r WHERE r.wg_id = l.wg_id AND r.epoch = l.epoch AND r.tag = l.tag)"
    f" AND NOT {_KNOWN} LIMIT 1"
)


def waits_for_facts(connection: Connection, task_id: UUID) -> bool:
    """Whether a merged link of the task waits for its review facts (module docstring, "Read"): a device that reads
    them reported the merge, and no read facts arrived yet."""
    return connection.execute(_WAITING, (task_id,)).fetchone() is not None


OBLIGATION, FACTS = "obligation", "reviews"
"""What keeps a task open (`holds`; `waiting` of the report's answer)."""


def holds(connection: Connection, task_id: UUID) -> str | None:
    """What of a merge keeps the task open (module docstring, "The task"): `obligation` (`open_for`), `reviews`
    (`waits_for_facts`) or None."""
    if open_for(connection, task_id):
        return OBLIGATION
    return FACTS if waits_for_facts(connection, task_id) else None


NEVER_READ, REREAD = 0, 1
"""The ranks of `facts_rank`: the answer asks for the links never read first."""


def facts_rank(connection: Connection, link: Link) -> int | None:
    """Whether the answer asks the device to read the review facts of a merged link (`read_reviews`, module docstring,
    "Read"), and how urgently: `NEVER_READ` while none were read yet, `REREAD` while its obligation waits for its
    reviews or its instruction, None otherwise."""
    newest = connection.execute(
        "SELECT 1 FROM hub.merge_review WHERE wg_id = %s AND epoch = %s AND tag = %s AND review1 IS NOT NULL LIMIT 1",
        (link.wg_id, link.epoch, link.tag),
    ).fetchone()
    if newest is None:
        return NEVER_READ
    found = find(connection, link.wg_id, link.epoch, link.tag)
    waits = found is not None and (found.state == REVIEW or (found.state in OPEN_STATES and not found.instructed))
    return REREAD if waits else None


def main_session(connection: Connection, task_id: UUID, device: UUID) -> UUID | None:
    """The session the instruction of an obligation goes to (module docstring, "The instruction"): the task's newest
    main session on the reporting device, None without one."""
    found = connection.execute(
        "SELECT id FROM hub.session WHERE task_id = %s AND depth = 0 AND device_id = %s"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (task_id, device),
    ).fetchone()
    return None if found is None else cast(UUID, found[0])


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
    facts = core_facts(row[4:10])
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
    "SELECT epoch, tag FROM hub.pr_link WHERE task_id = %s AND session_id IS NOT NULL AND outcome = 'merged'"
    " AND outcome_at > %s AND NOT (wg_id = %s AND epoch = %s AND tag = %s) ORDER BY outcome_at, epoch, tag LIMIT 1"
)
"""A fix pull request of an obligation: another link of the same task whose merge (`outcome_at`) came after the Review 2
defect was first seen (`Obligation.defect_at`; module docstring, "State"), whenever it was opened."""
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


def settle(connection: Connection, task_id: UUID, now: datetime) -> list[Obligation]:
    """Close what the task's obligations now meet (module docstring, "State"): a fix pull request that merged is
    recorded (`fixed`), and an obligation in the state `met` closes (`met`). The task's obligations after it; its task
    is locked."""
    found = []
    for obligation in of_task(connection, task_id):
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


def instructed(connection: Connection, link: Link, obligation_id: UUID, now: datetime) -> bool:
    """The device handed the instruction of the link's obligation to the task's session (module docstring, "The
    instruction"); False when the link has no such obligation or it was recorded before."""
    found = find(connection, link.wg_id, link.epoch, link.tag)
    if found is None or found.id != obligation_id or found.instructed:
        return False
    _step(connection, found, now, "instructed")
    return True


def answer(connection: Connection, obligation: Obligation | None, device: UUID) -> dict[str, Any] | None:
    """The obligation of an item's link as the answer of the report names it (module docstring, "The instruction"):
    with `instruct` the session to hand the instruction to (`session_id`, `main_session` on the reporting device),
    when there is one."""
    if obligation is None:
        return None
    state = obligation.state
    instruct = state in OPEN_STATES and not obligation.instructed
    found: dict[str, Any] = {"id": str(obligation.id), "state": state, "instruct": instruct}
    session = main_session(connection, obligation.task_id, device) if instruct else None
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
    others."""
    wanted = sorted(set(keys))
    found: dict[tuple[int, str], Any] = dict.fromkeys(wanted)
    if not wanted:
        return found
    pairs = "(SELECT * FROM unnest(%s::int[], %s::text[]))"
    epochs, tags = [epoch for epoch, _tag in wanted], [tag for _epoch, tag in wanted]
    rows = connection.execute(
        _OBLIGATION.format(
            where=f"o.wg_id = %s AND ((o.epoch, o.tag) IN {pairs} OR EXISTS (SELECT 1 FROM hub.merge_obligation_step s"
            f" WHERE s.obligation_id = o.id AND s.kind = 'linked' AND (s.epoch, s.tag) IN {pairs}))"
        ),
        (wg_id, epochs, tags, epochs, tags),
    ).fetchall()
    for row in rows:
        built = _built(connection, row)
        # every obligation the query finds has a link of the list: its own or the attached one (`linked`)
        found[cast(tuple[int, str], built.link)] = view(built)
    return found


OPEN_FILTER = (
    " AND EXISTS (SELECT 1 FROM hub.merge_obligation o WHERE o.wg_id = pr_link.wg_id AND ((o.epoch = pr_link.epoch"
    " AND o.tag = pr_link.tag) OR "
    + _LINKED.format(epoch="pr_link.epoch", tag="pr_link.tag")
    + ") AND NOT EXISTS (SELECT 1 FROM hub.merge_obligation_step s WHERE s.obligation_id = o.id AND s.kind = 'met'))"
)
"""The links whose obligation is open (`GET .../pr-links?state=obligation`)."""


def core_repo(connection: Connection, org_id: UUID, full_name: str) -> UUID | None:
    """The listed core repository of an organization a device's report names (`pull`), None for another one."""
    found = connection.execute(
        "SELECT id FROM hub.core_repo WHERE org_id = %s AND full_name = %s AND unlisted_at IS NULL",
        (org_id, full_name.lower()),
    ).fetchone()
    return None if found is None else cast(UUID, found[0])


def core_repos(connection: Connection, orgs: Collection[UUID]) -> list[str]:
    """The listed core repositories of the organizations of a report (`core_repos` of its answer): the device names
    a merged pull request of one of them in the clear (module docstring, "The device")."""
    if not orgs:
        return []
    rows = connection.execute(
        "SELECT DISTINCT full_name FROM hub.core_repo WHERE org_id = ANY(%s) AND unlisted_at IS NULL"
        " AND full_name IS NOT NULL ORDER BY full_name",
        (sorted(orgs),),
    ).fetchall()
    return [str(row[0]) for row in rows]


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
