"""The stored next step, facts and figures of every open pull request (ADR-3368, ADR-1516 section 13, KONZEPT E-101):
the job `coordinator.next_steps`.

Every `INTERVAL_SECONDS` it works out what happens next on each open pull request of the central state
(`agent_hub.coordinator.nextstep`) and stores the answer, exactly as the list of every open pull request shows it
(`agent_hub.pulls.every`), in one row with the facts the list and the figures of the page take
(`agent_hub.pulls.shown`). `hub.core_pull_next`, where the release before stored it, is no longer written or read: a
hub of that release still writes it during a deployment, and its answer must never stand beside newer facts. At its
end it settles the figures of each organization with an overview setting. Beside them it stores by which level Review 2
follows the merge of each (`hub.core_pull_merge_after`, ADR-1153, `agent_hub.automerge.mergereleases.store`), only as a
safety net: the job `automerge.merge_after` stores that at once after each event that changes it
(`agent_hub.automerge.asked`), and a change this pass finds that no event asked for is logged as a defect of that path
(KONZEPT E-105). Where this pass stores the new level before that job does, that job finds no change any more, so this
pass names the pull request to the job of the stored decisions itself, after its commit
(`agent_hub.evaluation.decide.again`). The request reads those rows and works out nothing. The answer changes with the
coordinator's state, the sessions, the operations, the checks and the merge requests of a pull request, and with the
time alone (a wait whose bound passed), so a pass looks at all of them instead of following each write.

A pass goes through the pull requests in pages of `PAGE`, each in a transaction of its own, so it holds nothing a
request needs for longer than one page (ADR-1191 section 3). The transaction is `REPEATABLE READ`, so the facts and the
step of a row are of one snapshot of the database: a push between two of its statements never gives the facts of one
head and the step of another. It begins only once the lock of its organizations is held (`_written`, `shown.held`), so
that snapshot holds everything another hub stored of them, the setting's state included. Where another hub holds that
lock, it waits in no statement: after `PAUSE_SECONDS` it tries again. After `ATTEMPTS` tries the page waits for the next
pass, while the other hub writes the same answers.

It writes a row only when its answer changed, and tells the browsers of the organization after the commit (the frame
`pulls`). A page that fails is taken again one pull request at a time, so one that cannot be worked out keeps its last
answer and holds back no other. A page the database refused, for example for a deadlock, waits for the next pass, and
the pages after it go on; only a lost connection ends the pass (`_lost`). An organization with a repository of its
setting of which a pass could not work out every pull request keeps its `counted_at`, so its figures never look checked
when they were not; the other organizations' moves on. While that lasts longer than `shown.STALE_SECONDS` the repository
has no current count any more, so no kept answer is shown as a present one without an end, and one without a current
count gets it only from a pass that worked out all of it (`shown.settle`). A pull
request that is no longer open keeps its last row, no longer counted: no page lists it, and nothing is deleted.

After the core repositories a pass takes the open pull requests of the other repositories of the owners with a webhook
(`agent_hub.pulls.covered`, `shown.COVERED`), which the page shows and the hub leads nowhere: their next step is
`not_core` without a question to the machine (`keep_covered`). Nothing but their own facts, their task and the
time changes such an answer, so it takes only those that changed or were last worked out `shown.AGE_SECONDS` ago
(`shown.DUE`), at most `COVERED_MAX` of them a pass. The pull requests the platform created in any other repository are
among them (ADR-4675), and one GitHub did not answer for has that as its step.

A save of an organization's setting does not wait for the next pass: it wakes `SAVED_JOB` after its commit (`saved`),
which settles that organization alone from what the passes of any hub stored (`settle_saved`) and sends the frame
`pulls`, so the page reads the saved setting with its counts within one second of the save (CONTRIBUTING E-105). It
waits for a running pass at most one page (`shown.held` with `shown.WAIT_MS`). For it each pass notes the core
repositories of which it worked out every open pull request it listed (`_note_worked`, `hub.core_repo_worked`), so a
first save counts them as well. The pages store the flag `counted` of the rows of each organization without a known
count as the first save would set it (`shown.store`, `shown.LIKELY`), and the pass corrects the rows no page wrote of
each one without a page (`_precounted`, `shown.precount`), with its note of such an organization in the transaction of
the last step, so that save finds the note and the rows of one pass, flips none of them and its counts come with one
frame, not after a rewrite of every row (Review 2 and Review 1 of #5545). A save during those steps waits for no pass:
their last step settles it with the note, and no settlement flips their rows before (Review 2 of #5545 at 6c2198b).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, LiteralString
from uuid import UUID

import psycopg

from agent_hub import features
from agent_hub.automerge import asked, mergereleases
from agent_hub.db.pool import transaction
from agent_hub.evaluation import decide
from agent_hub.jobs import Job, wake
from agent_hub.openpulls import noted
from agent_hub.pulls import frames, overview, shown
from agent_hub.pulls.covered import created as covered_created
from agent_hub.pulls.covered import store as covered_store
from agent_hub.pulls.history import slot_of

from . import nextstep

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.coordinator")
INTERVAL_SECONDS = 5.0
PAGE = 50
GONE = frozenset({"53300", "57P01", "57P02", "57P03"})
"""The states of a server that ends its connections or takes none: too many of them, a shutdown, a crash, a start."""
ATTEMPTS = 3
"""How often a transaction runs that another writer overtook or held up, before its page waits for the next pass."""
PAUSE_SECONDS = 0.1
"""Before the next try where another hub holds the lock, outside a transaction. A page of a pass holds the lock for less
than `shown.WAIT_MS` (measured whole in the row `WORK coordinator.next_steps_page`), but a settlement or another writer
may hold it longer, so one pause may end while the lock is still held; then the next try follows, up to `ATTEMPTS`
tries."""
OPEN: LiteralString = "SELECT id, org_id, repo_id, number FROM hub.core_pull WHERE state = 'open' ORDER BY id"
ORGS: LiteralString = (
    "SELECT o.org_id FROM hub.core_pull_overview o UNION SELECT r.org_id FROM hub.covered_repo r ORDER BY org_id"
)
"""The organizations whose page names a repository: by the setting, or by a webhook of an owner, also one that ended,
since the last figures of its repositories must go with it."""
COVERED_MAX = 500
"""The covered pull requests of one pass: with a pass every `INTERVAL_SECONDS`, 6,000 within `shown.AGE_SECONDS`."""
NOT_CORE = "not_core"
"""The next step of a pull request of no core repository (`nextstep.STEPS`)."""

SLOTS: dict[UUID, datetime] = {}
"""The slot of the chart over time the last settlement of each organization by this process is of; none before its first
one, when the job of the chart starts by itself."""

Worked = tuple[dict[UUID, UUID], set[UUID]]
"""What a page stored: the organization of each pull request of which something changed, by its ID, and every pull
request that was worked out, changed or not (`shown.settle`)."""
Kept = tuple[dict[UUID, UUID], set[UUID], list[tuple[UUID, int]]]
"""`Worked`, and the repository and number of each pull request whose merge level changed: after the commit the page
names them to the job of the stored decisions (`decide.again`)."""


def keep(connection: Connection, pulls: Sequence[UUID], now: datetime, *, records: bool) -> Kept:
    """Work out and store the answers and the facts of `pulls` as they stand at `now`, and by which level Review 2
    follows the merge of each (`mergereleases.store`); one that is no longer open is not worked out. `records` is the
    switch `records_decide` (`review_source.params`). The caller holds the lock of their organizations and gives one
    snapshot (`_written`)."""
    facts = shown.facts(connection, pulls, records=records)
    found = nextstep.read(connection, facts, now)
    steps = {
        ident: shown.Step(
            actor=nextstep.actor(
                found[ident].work,
                ready=item.ready,
                release=item.release,
                task=item.task is not None,
                held=None if item.hold is None else item.hold["found"]["code"],
            ),
            work=found[ident].work,
            outside=found[ident].outside,
            wgs=found[ident].wgs,
        )
        for ident, item in facts.items()
    }
    changed = shown.store(connection, facts, steps, now)
    lost = mergereleases.store(connection, sorted(facts), now)
    if lost and asked.ASKED.idle():
        LOG.warning(
            "the merge level of %d pull requests changed and no event asked for it, a defect of the event path"
            " (agent_hub.automerge.asked): first %s",
            len(lost),
            min(lost),
        )
    return {**changed, **lost}, set(facts), [(facts[ident].repo, facts[ident].number) for ident in lost]


def keep_covered(connection: Connection, pulls: Sequence[UUID], now: datetime) -> Kept:
    """`keep` for pull requests of the covered repositories: each has the next step `NOT_CORE`, which names nobody and
    no workgroup, so every caller sees the same. One the platform created that GitHub did not answer for says so
    instead (`covered.created.reasons`)."""
    facts = {row[0]: shown.facts_of(row) for row in covered_store.facts(connection, pulls)}
    unread = covered_created.reasons(connection, pulls, now)
    steps: dict[UUID, shown.Step] = {}
    for ident, item in facts.items():
        work = nextstep.Next(nextstep.IDLE, unread.get(ident, NOT_CORE)).json(now)
        actor = nextstep.actor(work, ready=item.ready, release=item.release, task=item.task is not None)
        steps[ident] = shown.Step(actor=actor, work=work, outside=work, wgs=())
    return shown.store(connection, facts, steps, now, shown.COVERED), set(facts), []  # the hub decides none of them


def _lost(error: Exception) -> bool:
    """Whether the connection broke or none is to be had, so no other page can be worked out either. An operational
    error is that without a state of the server, with one of the class 08 or with one of `GONE`; a deadlock, a lock or
    a statement that timed out concerns its own page alone."""
    if not isinstance(error, psycopg.OperationalError):
        return False
    return error.sqlstate is None or error.sqlstate.startswith("08") or error.sqlstate in GONE


def _pause() -> None:
    time.sleep(PAUSE_SECONDS)


def _written[T](
    context: Any, orgs: Collection[UUID], work: Callable[[Connection], T], *, wait_ms: int = 0, again: bool = True
) -> T:
    """`work` in one transaction that reads one snapshot, taken while the figures of `orgs` are held (`shown.held`): it
    holds what every other writer of them committed, and none commits before this one ended. While another hub holds
    them it pauses and tries again, without a transaction; no statement waits for that hub longer than `wait_ms`
    (`shown.held`). Without `again` a holder ends it at once with `shown.Contended`. A write PostgreSQL refuses for a
    change since the snapshot, which no writer that holds them makes, runs again with a new one."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with (
                context.pool.connection() as connection,
                shown.held(connection, orgs, wait_ms=wait_ms),
                connection.transaction(),
            ):
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                connection.execute(overview.NO_JIT)  # the statements probe per task, never compiled (ADR-1191 V47)
                return work(connection)
        except (psycopg.errors.SerializationFailure, shown.Contended) as error:
            if attempt == ATTEMPTS or (not again and isinstance(error, shown.Contended)):
                raise
            if isinstance(error, shown.Contended):
                _pause()  # nothing is held meanwhile, neither a lock nor a connection
    raise AssertionError  # every attempt returned or raised


def written[T](context: Any, orgs: Collection[UUID], work: Callable[[Connection], T]) -> T:
    """`_written` for the other writer of these figures (`agent_hub.coordinator.readers`)."""
    return _written(context, orgs, work)


def _page(context: Any, pulls: Mapping[UUID, UUID], source: shown.Source = shown.CORE) -> Worked:
    """One page of `source` in a transaction of its own (module docstring): `pulls` are the organization of each of its
    pull requests, by their ID. What `keep` or `keep_covered` answers of those that could be worked out; those whose
    merge level changed are decided again after the commit (`decide.again`)."""
    records = context.config.features.enabled(features.RECORDS_DECIDE)
    idents = list(pulls)

    def work(connection: Connection) -> Kept:
        if source is shown.COVERED:
            return keep_covered(connection, idents, context.clock())
        return keep(connection, idents, context.clock(), records=records)

    try:
        changed, done, levels = _written(context, set(pulls.values()), work)
    except shown.Contended:
        return {}, set()  # another hub writes them now: this one's figures count as checked with a later pass
    except Exception as error:
        if _lost(error):
            raise  # the database, not a pull request: the next pass tries again
        LOG.exception("coordinator.next_steps failed for %d pull requests from %s on", len(pulls), next(iter(pulls)))
        if len(pulls) == 1 or isinstance(error, psycopg.OperationalError):
            return {}, set()  # a lock or a time limit: the page waits for the next pass, not 50 more such statements
        found: dict[UUID, UUID] = {}
        worked: set[UUID] = set()
        for pull, org in pulls.items():
            one, done = _page(context, {pull: org}, source)
            found, worked = {**found, **one}, worked | done
        return found, worked
    for repo_id, number in levels:
        decide.again(repo_id, number)
    return changed, done


def _preparing(context: Any, org: UUID) -> bool:
    """Whether a hub prepares the rows of the organization now (`shown.preparing`), asked in a transaction of its own
    without the lock of its figures, so a settlement that would be `Contended` does not take that lock between two
    steps of the preparation, which only try it (Review 1 of #5545 at 39a112e)."""
    with transaction(context.pool) as connection:
        return not shown.unprepared(connection, org)


def _settled(context: Any, org: UUID, worked: Collection[UUID]) -> bool:
    """Settle the figures of one organization (`shown.settle`), in a transaction of its own; `worked` are the pull
    requests of its core repositories the caller worked out. Whether any of it changed. Once its total is of another
    slot than before, the course begins to count that one, since it answers no line until then; the slot is that of this
    hub's time at the settlement, as a slot can begin between it and the end of the pass."""

    def work(connection: Connection) -> tuple[bool, datetime]:
        now = context.clock()
        return shown.settle(connection, org, now, worked=worked), slot_of(now)

    try:
        if _preparing(context, org):
            return False  # that hub's last step settles it (`_precounted`)
        changed, slot = _written(context, [org], work)
        before, SLOTS[org] = SLOTS.get(org, slot), slot
        if before != slot:
            wake(frames.COURSE)
        return changed
    except shown.Contended:
        return False  # the other hub settles them
    except Exception as error:
        if _lost(error):
            raise
        LOG.exception("coordinator.next_steps could not settle the figures of organization %s", org)
        return False


def _settle(context: Any, org: UUID, worked: Collection[UUID]) -> None:
    """The end of the pass for one organization (`_settled`), with the frame `pulls` when its figures changed."""
    if _settled(context, org, worked):
        frames.counted([org])


def settle_between(context: Any, orgs: Collection[UUID]) -> tuple[list[UUID], list[UUID]]:
    """Settle the figures of `orgs` now, between two passes: a covered repository of each left the counted ones or may
    come back to them, by a `repository` delivery (`agent_hub.webhooks.relay`, ADR-4518), and the page must not wait
    for the next pass to count without it. No pull request is worked out here (`worked` is empty): a core repository
    keeps the count it has and gets none (`shown.settle`), and `counted_at` moves only where nothing is behind. The
    caller sends the frame.

    It answers the organizations it did not settle, in two lists. The first holds those of which another settlement
    held the figures through every attempt (`shown.Contended`). That one may have read its snapshot before the delivery
    was committed, so its figures are the older ones: the caller keeps such an organization and settles it again, and
    never takes the other settlement for its own (rule E-105). The second holds those whose settlement failed, which is
    logged: the caller keeps them as well. A lost connection raises, and the caller keeps all of them."""
    held: list[UUID] = []
    failed: list[UUID] = []
    for org in sorted(set(orgs), key=str):

        def work(connection: Connection, org: UUID = org) -> bool:
            return shown.settle(connection, org, context.clock(), worked=())

        try:
            if _preparing(context, org):
                raise shown.Contended(str(org))  # asked before the lock of the figures: no step loses it
            _written(context, [org], work)
        except shown.Contended:
            held.append(org)
        except Exception as error:
            if _lost(error):
                raise
            LOG.exception("coordinator.next_steps could not settle the figures of organization %s", org)
            failed.append(org)
    return held, failed


def store_now(context: Any, pulls: Mapping[UUID, UUID]) -> None:
    """Work out and store the next step of these open pull requests of the core repositories now, between two passes:
    `pulls` are the organization of each, by its ID. The guard of open pull requests decides on it right after an event
    (`agent_hub.openpulls.jobs.step_noted`). A page another hub writes or that fails keeps its rows until the next
    pass; the figures settle with that pass as well."""
    listed = list(pulls.items())
    for start in range(0, len(listed), PAGE):
        found, _worked = _page(context, dict(listed[start : start + PAGE]))
        frames.counted(found.values())


def run_job(context: Any) -> int:
    """One pass of the job (module docstring); the number of pull requests of which something changed. The guard of open
    pull requests is told of each of the core repositories (`agent_hub.openpulls.noted`)."""
    listed_at = context.clock()  # the time of the listing, noted with its digest (`_note_worked`)
    with transaction(context.pool) as connection:
        rows = connection.execute(OPEN).fetchall()
        orgs = [row[0] for row in connection.execute(ORGS).fetchall()]
        old = context.clock() - timedelta(seconds=shown.AGE_SECONDS)
        due = connection.execute(shown.DUE, {"old": old, "limit": COVERED_MAX}).fetchall()
    pulls = [(row[0], row[1]) for row in rows]
    keys = {row[0]: (row[2], row[3]) for row in rows}
    changed: set[UUID] = set()
    worked: defaultdict[UUID, set[UUID]] = defaultdict(set)
    for source, listed in ((shown.CORE, pulls), (shown.COVERED, due)):
        for start in range(0, len(listed), PAGE):
            page = dict(listed[start : start + PAGE])
            found, done = _page(context, page, source)
            frames.counted(found.values())
            noted.note_pulls(keys[pull] for pull in found if pull in keys)
            changed |= set(found)
            for pull in done if source is shown.CORE else ():
                worked[page[pull]].add(pull)
    pageless = set(worked) - set(orgs)  # no page yet: its rows for the first save, noted with them (`_precounted`)
    _note_worked(context, [row for row in rows if row[1] not in pageless], worked, listed_at)
    for org in orgs:
        _settle(context, org, worked[org])
    for org in sorted(pageless, key=str):
        _precounted(context, org, worked[org], [row for row in rows if row[1] == org], listed_at)
    return len(changed)


def _precounted(
    context: Any, org: UUID, worked: Collection[UUID], rows: Sequence[Sequence[Any]], listed_at: datetime
) -> None:
    """Keep the flag `counted` of the rows of an organization without a page (`shown.precounting`, `shown.precount`)
    and note the core repositories of it this pass worked out (`rows` of `OPEN` listed at `listed_at`,
    `shown.worked_out`) in the transaction of the last step, so the passes' note of such an organization never stands
    before the rows it proves: a first save between the two finds both of the pass before, or both of this one (Review 2
    of #5545). Each step holds the lock of its figures in a transaction of its own, so it never crosses a settlement and
    holds the organization for one statement of at most `shown.WRITE` rows: a save waits behind it for less than
    `shown.WAIT_MS`. Around them this hub holds the preparation of the organization (`shown.preparing`), so no other
    hub's steps come between: where one holds it, that one prepares and notes. A failure other than a lost connection,
    which raises, is logged: the first save then flips those rows itself, as the next pass notes them.

    A first save during the steps stops none of them, and no settlement runs meanwhile (`shown.settle` is `Contended`
    while this hub prepares): the last step settles the organization with its note in its transaction and sends the
    frame `pulls` after its commit, so the page gets every count with the note that proves them, flipped by no one in
    between, and not only with the next pass (Review 2 of #5545 at 6c2198b). The job the save woke notes the
    organization again meanwhile without taking the lock of its figures (`settle_saved`, `_preparing`), so no step loses
    that lock to it, and after the end this wakes the job (`_left_saved`, Review 1 of #5545 at 39a112e), so a save the
    last step did not read is settled right after it (Review 2 of #5545 at 4bb34f7)."""
    listed: defaultdict[UUID, list[UUID]] = defaultdict(list)
    for pull, _org, repo, _number in rows:
        listed[repo].append(pull)
    done = set(worked)
    told: list[bool] = []

    def find(connection: Connection) -> shown.Prepared | None:
        return shown.precounting(connection, org, context.clock(), listed_at=listed_at)

    try:
        with context.pool.connection() as fence, shown.preparing(fence, org):
            prepared = _written(context, [org], find)
            at: shown.Cursor | None = shown.START
            while prepared is not None and at is not None:

                def step(
                    connection: Connection, ready: shown.Prepared = prepared, cursor: shown.Cursor = at
                ) -> shown.Cursor | None:
                    found = shown.precount(connection, org, ready, cursor)
                    if found is None:  # the last step: the note with its rows, and a save's settlement with both
                        if listed:
                            shown.worked_out(connection, listed, done, listed_at)
                        if shown.saved_meanwhile(connection, org):
                            told.append(shown.settle(connection, org, context.clock(), worked=(), prepared=True))
                    return found

                at = _written(context, [org], step)
            if told and told[-1]:  # after the commit of the last step, of its last attempt
                frames.counted([org])
            if prepared is None and listed:  # a page by now: its settlement reads the note as every other one
                _note_worked(context, rows, {org: done}, listed_at)
    except shown.Contended:
        pass  # another hub prepares them, or a step found the figures held through every attempt
    except Exception as error:
        if _lost(error):
            raise
        LOG.exception("coordinator.next_steps could not keep the rows of organization %s", org)
    _left_saved(context, org)


def _left_saved(context: Any, org: UUID) -> None:
    """After a preparation (`_precounted`), whether its last step settled or not, wake `SAVED_JOB` for the organization
    where it has a setting or a row of its figures by now: a save during the pass's pages, before the preparation began,
    during steps that ended early, or one that committed after the snapshot of the last step that settled (Review 2 of
    #5545 at 4bb34f7). That job noted the organization again while the preparation lasted (`settle_saved`), and this is
    asked after its end, so a save on this hub is settled after it whatever that job's pause (Review 1 of #5545 at
    39a112e). A failure other than a lost connection, which raises, is logged: the next pass settles it."""
    try:
        with transaction(context.pool) as connection:
            saved_now = shown.saved_meanwhile(connection, org)
    except Exception as error:
        if _lost(error):
            raise
        LOG.exception("coordinator.next_steps could not ask whether organization %s was saved", org)
        return
    if saved_now:
        SAVED.put([org])
        wake(SAVED_JOB)


def _note_worked(
    context: Any, rows: Sequence[Sequence[Any]], worked: Mapping[UUID, Collection[UUID]], listed_at: datetime
) -> None:
    """Note each core repository of which this pass worked out every open pull request it listed at `listed_at` (`rows`
    of `OPEN`), with that time and the digest of the listed ones, for the settlement after a save on any hub
    (`shown.worked_out`, `settle_saved`). One statement in a transaction of its own, without the lock of the
    organizations: whether the open pull requests are still exactly the listed ones, each with a row of its present
    facts, the settlement judges itself (`shown.PROVEN`, Review 1 of #5337). A failure other than a lost connection,
    which raises, is logged: those settlements then wait for the next pass, as before it."""
    listed: defaultdict[UUID, list[UUID]] = defaultdict(list)
    for pull, _org, repo, _number in rows:
        listed[repo].append(pull)
    if not listed:
        return
    done = {pull for pulls in worked.values() for pull in pulls}
    try:
        with transaction(context.pool) as connection:
            shown.worked_out(connection, listed, done, listed_at)
    except Exception as error:
        if _lost(error):
            raise
        LOG.exception("coordinator.next_steps could not note the core repositories it worked out")


JOB = Job("coordinator.next_steps", INTERVAL_SECONDS, run_job)


SAVED_JOB = "coordinator.saved_settings"
"""The job that settles an organization right after its setting was saved (`saved`, `settle_saved`)."""


class Saved:
    """The organizations whose setting was saved since the last pass of `SAVED_JOB`, in the hub process only: one lost
    with a restart costs the time until the next pass of `JOB`, which settles every organization."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._orgs: dict[UUID, None] = {}

    def put(self, orgs: Iterable[UUID]) -> None:
        """Note the organizations."""
        with self._lock:
            self._orgs.update(dict.fromkeys(orgs))

    def take(self) -> list[UUID]:
        """Every noted organization, which are forgotten."""
        with self._lock:
            found = list(self._orgs)
            self._orgs.clear()
        return found


SAVED = Saved()
"""The saved settings of the hub process."""


def saved(org_id: UUID) -> None:
    """The organization's setting was saved and committed: settle its figures now, not at the next pass of `JOB`
    (CONTRIBUTING E-105). Called on any thread after the commit; it reads and writes nothing itself."""
    SAVED.put([org_id])
    wake(SAVED_JOB)


def settle_saved(context: Any) -> int:
    """One pass of `SAVED_JOB`: settle each noted organization from the stored state (`shown.settle` with nothing worked
    out) and tell its browsers (the frame `pulls`), so the page reads the saved setting with its counts right after the
    save. Each repository keeps what the stored row of the organization says of it, as the passes of any hub of the
    deployment left it, and no time moves: no memory of this process takes part, so a hub that just started settles at
    once, and one whose passes another hub ran settles as well (Review 1 and Review 2 of #4932).

    The organizations go in the order of their saves, first each once with a lock it only tries: so none that a writer
    holds delays one that is free. Then each held one waits in the lock's queue for at most `shown.WAIT_MS`, which a
    pass of `JOB` on any hub gives it between two of its pages. One still held then is noted again and the job woken
    after `PAUSE_SECONDS`, since the holder may have read its snapshot before the save; this ends when the holder's
    transaction does. A lost connection notes every organization not settled yet again for the next pass; any other
    failure is logged and leaves the organization to the next pass of `JOB`.

    At a first save the passes have kept the rows of the repositories their note proves counted (`shown.precount`), so
    the settlement flips none of them and counts every figure from the rows in one run, and the page gets all of its
    counts with one frame, no rewrite of every row before it (Review 2 and Review 1 of #5545). An organization whose
    rows a pass still prepares, before any note proves them, is left out before its figures are asked for
    (`_preparing`, which reads the lock table and takes no lock), noted again and the job woken after `PAUSE_SECONDS`:
    so no run of this job takes the lock of the figures between two of the steps, which only try it (Review 1 of #5545
    at 39a112e), and a save the last step did not read - committed after its snapshot, or while the hub that prepares
    died - is settled by this hub after the end, not by the timed pass (Review 2 of #5545 at 4bb34f7). The last step
    settles a save it reads with its note and sends the frame, and the end wakes this job too (`_precounted`,
    `_left_saved`). The number of organizations whose figures changed."""
    taken = SAVED.take()
    try:
        waiting = [org for org in taken if _preparing(context, org)]
    except Exception:
        SAVED.put(taken)  # none is lost: the next run, or the next pass, settles them
        raise
    orgs = [org for org in taken if org not in waiting]
    if waiting:
        SAVED.put(waiting)
        wake(SAVED_JOB, after=PAUSE_SECONDS)
    changed = 0
    for wait_ms in (0, shown.WAIT_MS):
        held: list[UUID] = []
        for index, org in enumerate(orgs):

            def work(connection: Connection, org: UUID = org) -> bool:
                return shown.settle(connection, org, context.clock(), worked=())

            try:
                moved = _written(context, [org], work, wait_ms=wait_ms, again=False)
            except shown.Contended:
                held.append(org)
                continue
            except Exception as error:
                if _lost(error):
                    SAVED.put([*held, *orgs[index:]])
                    raise  # the database, not the organization: the next pass tries again
                LOG.exception("coordinator.saved_settings could not settle the figures of organization %s", org)
                continue  # the next pass of `JOB` settles it
            if moved:
                changed += 1
                frames.counted([org])
        orgs = held
    if orgs:
        SAVED.put(orgs)
        wake(SAVED_JOB, after=PAUSE_SECONDS)
    return changed


SAVED_SETTINGS = Job(SAVED_JOB, INTERVAL_SECONDS, settle_saved, wakeable=True)
"""Its interval only takes what a wake left behind; every save wakes it (`saved`)."""
