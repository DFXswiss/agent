"""The check runs with which the hub's CI controller reports a head (ADR-4550): `agent/<check>` and `agent/ci` of the
App `dfx-agent`, as the controller of a device writes them (`agent_runner.ci.github.AppGitHub.check_run`). GitHub shows
a check that waits (`queued`), one that runs with the turning symbol (`in_progress`) and its result.

**One check run per phase** (`show`). A check run changes while its phase stays and when it ends. Every other phase gets
a new check run: one that ended never goes back, and GitHub sends no delivery for a start, so the check run that says
"running" is created `in_progress`. The one before it is ended right after, as `cancelled` with the words that the newer
one counts, so the newest check run of a name always says what holds. Every reader takes the newest one by its ID.

**Every check that ran was shown running** (`unseen`, KONZEPT E-105). The start of a check wakes the pass that writes it
(`agent_hub.cicontrol.jobs`). Where a check began and ended before a pass wrote its start - it was that short, or the
budget had no room - the pass still creates its check run `in_progress`, with the time the check really began, and then
ends it: two writes in this order, never the end alone. Until the budget has room GitHub shows what stood before.

**Nothing is made twice.** `hub.ci_report` holds a row for each check run, stored before the request goes out
(`checkrun.SENDING`). A creation without a usable answer, also one a stopped hub had sent, is looked up in the mirror of
GitHub's deliveries (`_FIND`), where the newest one counts, and only if it shows what was sent: the same phase and the
same conclusion.
It is sent again only once the mirror proves that it made none, by the one rule that also
holds for a device's controller (`cireports.missing`): two minutes passed since it was sent (`_SENT`), no stored
delivery of the repository waits for the projector, and none sent since that creation is lost. Without a proof nothing
is sent for that name, however long that takes: it keeps what GitHub shows, and the head is looked at again until the
mirror is whole or the head is over. The other checks of the head go on meanwhile; the aggregate waits with the one
check, so it never says more than the checks do (`statuses._say`).

**No check run stays unfinished.** What the hub wrote it ends itself: with the result, with a new phase, and when the
head is over (`statuses.write`). What nobody ends any more is ended by `close` as `cancelled`, never as passed: the
check runs a device's controller left when it stopped, and one whose creation was answered so late that the hub had
made another. One of `agent/migrations`, which the hub reports as a commit status, ends `neutral`: that status says
alone what holds. It works only while the hub leads (`lead`), so it never ends what a device's controller still reports.
On a head the hub checks, it waits until the hub's own check runs stand there.

**A check the definition no longer names holds no head** (`retire`). Its newest check run would stay red or `cancelled`
for good, since no newer one ever comes. It ends `neutral` instead, which every reader of the head leaves aside.

Each write takes its room from the one budget the hub's writes to GitHub share (`prflow.live`, "Pace")."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.cicontrol import lead, texts
from agent_hub.cicontrol.texts import CANCELLED, COMPLETED, IN_PROGRESS, NEUTRAL, QUEUED
from agent_hub.coordinator import light
from agent_hub.coordinator.writes import RATE_LIMITED
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import ci_checks, display
from agent_hub.ghmirror import cireports
from agent_hub.prflow import live
from agent_hub.prflow.checkrun import DONE, GONE, SENDING, UNCLEAR, stamp
from agent_hub.pulls import ownresult

LOG = logging.getLogger("agent_hub.cicontrol")
PATIENCE = timedelta(hours=1)
"""How old an unfinished check run is before `close` ends it on the head of an open pull request the hub does not check:
the hub may take that head yet."""
TRIED_FOR = timedelta(hours=1)
"""How long `close` leaves a check run alone after it ended it: the delivery of the end takes it out of `_LEFT`."""
PAGE = 100
"""The check runs one pass of `close` reads."""
_TRIED: dict[int, datetime] = {}
"""The check runs this process closed, until when they are left alone. No fact: after a restart one is closed again."""
_SENT: dict[UUID, datetime] = {}
"""When the newest creation of a row (`hub.ci_report`) that got no answer had been sent, by the clock after its request:
a pass may last, so its own time (`Writes.now`, `Run.asked_at`) lies before that. No fact: a process that did not send
it counts from when it first saw it, which only waits longer (`_waited`)."""
SENT_FOR = timedelta(days=1)
"""How long `_SENT` keeps an entry."""
UNPROVEN = "unclear:no_delivery"
"""The mirror neither names the check run of a creation nor proves that there is none."""
RUNS = (
    "SELECT r.head_id, r.id, r.name, r.n, r.check_run_id, r.phase, r.said, r.asked_at, r.failure, r.ended_at"
    " FROM hub.ci_report r WHERE r.head_id = ANY(%s::uuid[])"
    " AND (r.ended_at IS NULL OR NOT EXISTS (SELECT 1 FROM hub.ci_report l"
    " WHERE l.head_id = r.head_id AND l.name = r.name AND l.n > r.n)) ORDER BY r.head_id, r.name, r.n DESC"
)
"""The newest check run of each name on the heads, and every other one that has not ended."""
_ASK = (
    "INSERT INTO hub.ci_report (id, head_id, org_id, name, n, phase, said, asked_at, failure)"
    " VALUES (%(id)s, %(head)s, %(org)s, %(name)s, %(n)s, %(phase)s, %(said)s, %(now)s, %(failure)s)"
    " ON CONFLICT (head_id, name, n) DO NOTHING RETURNING id"
)
_ASK_AGAIN = (
    "UPDATE hub.ci_report SET phase = %(phase)s, said = %(said)s, asked_at = %(now)s, ended_at = NULL,"
    " failure = %(failure)s WHERE id = %(id)s AND check_run_id IS NULL RETURNING id"
)
"""The row of a creation that made nothing serves the next one."""
_KEEP = (
    "UPDATE hub.ci_report SET check_run_id = %(ident)s, phase = %(phase)s, said = %(said)s, ended_at = %(ended)s,"
    " failure = %(failure)s WHERE id = %(id)s"
)
_FIND = (
    "SELECT (SELECT u.id FROM (SELECT c.id, c.status, c.conclusion FROM hub.gh_check_run c"
    "   WHERE c.repository_id = g.id AND c.head_sha = %(sha)s"
    "   AND c.owner = g.owner AND c.app_id = %(app)s AND c.name = %(name)s AND c.as_of >= %(since)s"
    "   AND c.id > COALESCE((SELECT max(o.check_run_id) FROM hub.ci_report o WHERE o.head_id = h.id"
    "     AND o.name = c.name), 0)"
    "   AND NOT EXISTS (SELECT 1 FROM hub.ci_report o WHERE o.check_run_id = c.id) ORDER BY c.id DESC LIMIT 1) u"
    "   WHERE u.status = %(phase)s AND u.conclusion IS NOT DISTINCT FROM %(conclusion)s::text),"
    f" r.coordinated AND r.unlisted_at IS NULL AND NOT g.deleted AND {cireports.WHOLE}, {cireports.LOST_AT}"
    " FROM hub.ci_head h JOIN hub.core_repo r ON r.id = h.repo_id"
    " JOIN hub.gh_repo g ON g.full_name = r.full_name AND g.owner = split_part(r.full_name, '/', 1)"
    " CROSS JOIN hub.gh_position p WHERE h.id = %(head)s AND p.name = 'projector'"
    " ORDER BY g.deleted, g.as_of DESC LIMIT 1"
)
"""What the mirror says of an unanswered creation, in one snapshot. The check run it made: the App's newest one of the
name on the commit that no row names, younger than every one the hub knows there and than the request, and only while
that newest one has the phase and the conclusion that creation asked for. One a device's controller made right before
the hub took over would else stand for a result it does not show, and the hub would never correct it; an older one that
fits is not taken either, since GitHub shows the newer one. Then the creation is sent again once it is proven missing,
and its check run is the newest. Whether the mirror is whole for the commit (`cireports.WHOLE`), and when the newest
lost delivery was sent (`cireports.LOST_AT`)."""
_LEFT = (
    "SELECT c.id, r.org_id::text, r.full_name, c.head_sha, c.name FROM hub.gh_check_run c"
    " JOIN hub.gh_repo m ON m.id = c.repository_id AND m.owner = c.owner"
    " JOIN hub.core_repo r ON r.full_name = m.full_name AND split_part(r.full_name, '/', 1) = m.owner"
    " WHERE c.app_id = %(app)s AND c.status <> 'completed' AND starts_with(c.name, 'agent/')"
    " AND c.name <> 'agent/light-checks' AND c.name <> ALL(%(others)s::text[]) AND r.full_name = ANY(%(repos)s::text[])"
    " AND c.as_of <= %(silent)s AND c.id <> ALL(%(tried)s::bigint[])"
    " AND NOT EXISTS (SELECT 1 FROM hub.ci_report o JOIN hub.ci_head h ON h.id = o.head_id"
    "   WHERE o.check_run_id = c.id AND h.settled_at IS NULL)"
    " AND CASE WHEN EXISTS (SELECT 1 FROM hub.core_pull p WHERE p.repo_id = r.id AND p.head_sha = c.head_sha"
    "     AND p.state = 'open')"
    "   THEN c.as_of <= %(patient)s OR EXISTS (SELECT 1 FROM hub.ci_head h JOIN hub.ci_report o ON o.head_id = h.id"
    "     WHERE h.repo_id = r.id AND h.state = 'open' AND h.head_sha = c.head_sha AND o.name = 'agent/ci'"
    "     AND o.check_run_id > c.id)"
    "   ELSE true END"
    " ORDER BY c.as_of, c.id LIMIT %(limit)s"
)
"""The unfinished check runs of a CI controller that nobody ends (module docstring), by the partial index
`gh_check_run_ci_open`. On the head of an open pull request one counts only once the hub's own aggregate is there, which
is written after its checks, or after `PATIENCE`."""
STATEMENTS = (RUNS, _ASK, _ASK_AGAIN, _KEEP, _FIND, _LEFT)
"""`tests/platform/hub/cicontrol/test_checkruns_timing.py` times each."""


class Later(Exception):
    """The budget has no room now, so the pass ends; the next one goes on."""


class NotShown(Exception):
    """GitHub did not take a write, or its answer is awaited: the head is tried again later."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Target:
    """The head a check run stands on, and the page it links to."""

    id: UUID
    org: str
    repo: str
    sha: str
    digest: str
    url: str


@dataclass(frozen=True)
class Words:
    """What a name should say, in the words of a commit status."""

    context: str
    state: str
    description: str
    starts: tuple[datetime, ...] = ()
    """When the check began, or for the aggregate when each of its checks did; none for one that never ran."""

    @property
    def text(self) -> str:
        return f"{self.state} {self.description}"


@dataclass(frozen=True)
class Run:
    """A row of `hub.ci_report`."""

    id: UUID
    name: str
    n: int
    ident: int | None
    phase: str
    said: str
    asked_at: datetime
    failure: str | None
    ended_at: datetime | None = None

    @property
    def lost(self) -> bool:
        """Its creation may have reached GitHub, and nothing says so."""
        return self.ident is None and (self.failure or "").startswith(UNCLEAR)

    @property
    def conclusion(self) -> str | None:
        """How it ended by what it was asked to say (`said`), None while it has not."""
        return texts.conclusion(self.said.split(" ", 1)[0]) if self.phase == COMPLETED else None

    @property
    def open(self) -> bool:
        """GitHub shows it unfinished."""
        return self.ident is not None and self.phase != COMPLETED

    @property
    def owed(self) -> bool:
        """It has not ended, or may not have."""
        return self.open or self.lost


class Writes:
    """The writes of one pass, each within the shared budget."""

    def __init__(self, context: Any, writer: Any, budget: live.Pace, *, read_at: datetime) -> None:
        """`read_at`: a time before the read the writes stand on."""
        self.pool, self.writer, self.budget, self.read_at = context.pool, writer, budget, read_at
        self.clock = context.clock
        self.now: datetime = context.clock()
        self.count = 0

    def room(self) -> None:
        if not self.budget.room(self.now, live.ENTRY_KEEP):
            raise Later

    def took(self, outcome: str) -> None:
        """A request went out with this outcome."""
        self.budget.spend(1)
        if outcome == DONE:
            self.count += 1
        elif outcome == RATE_LIMITED:
            self.budget.hold(self.now + live.HOLD)

    def send(
        self, org: str, repo: str, ident: int | None, body: Mapping[str, Any]
    ) -> tuple[str, int | None, Mapping[str, Any]]:
        """The outcome, GitHub's ID and the check run as GitHub's answer shows it (`CheckWriter.sent`)."""
        try:
            outcome, made, shown = self.writer.sent(org, repo, ident, body)
        except Exception:
            self.budget.spend(1)  # the request may have gone out
            raise
        self.took(outcome)
        return str(outcome), made, shown

    def tell(self, repo: str, name: str, event: str, answer: Mapping[str, Any]) -> None:
        """GitHub took a report of `name` and answered so: the hub stores a result at once and decides on it
        (`agent_hub.pulls.ownresult`). A merge may wait for the aggregate alone."""
        ownresult.accepted(self.pool, self.clock, repo, event, answer, decides=name == texts.AGGREGATE)


def ahead(words: Words, runs: Sequence[Run]) -> int | None:
    """What the name still owes GitHub, by its place in a pass: 0 an end, 1 a new phase, 2 other words; None nothing."""
    newest = runs[0] if runs else None
    phase, _, began = _due(words, newest)
    if began is None and _says(newest, phase, words):
        return 0 if any(run.owed for run in runs[1:]) else None
    if phase == COMPLETED:
        return 0
    return 2 if began is None and newest is not None and newest.open and newest.phase == phase else 1


def _phase_of(newest: Run | None) -> str | None:
    return None if newest is None or newest.ident is None else newest.phase


def _says(newest: Run | None, phase: str, words: Words) -> bool:
    return newest is not None and newest.ident is not None and (newest.phase, newest.said) == (phase, words.text)


def unseen(words: Words, newest: Run | None) -> datetime | None:
    """The start no check run of the name shows yet (module docstring), None where there is none.

    A check run of a check shows the start before its own creation, one that says the check waits shows none. Nor does
    the first one of the aggregate while it waits: a check may have begun between the read of the pass that made it and
    its creation. A later one of the aggregate that waits was asked for, by its row, before that read (`_create`), so
    such a start is later than it. The aggregate runs on while one of its checks follows the other, so an unfinished one
    that runs shows every start, and one that ended every start up to its end."""
    if newest is None or newest.ident is None or (newest.phase == QUEUED and newest.n == 1):
        return min(words.starts, default=None)
    since = newest.asked_at
    if words.context == texts.AGGREGATE:
        if newest.phase == IN_PROGRESS or (newest.phase == COMPLETED and newest.said == words.text):
            return None
        since = newest.ended_at or since
    elif newest.phase == QUEUED:
        return min(words.starts, default=None)
    return min((start for start in words.starts if start > since), default=None)


def _due(words: Words, newest: Run | None) -> tuple[str, str | None, datetime | None]:
    """Phase and conclusion the name should show, and the start that has to be shown for it first."""
    began = unseen(words, newest)
    before = _phase_of(newest) if began is None else IN_PROGRESS
    phase, conclusion = texts.phase(words.context, words.state, words.description, before)
    return phase, conclusion, None if phase == QUEUED else began


def _body(
    name: str, summary: str, phase: str, conclusion: str | None, *, now: datetime, target: Target | None
) -> dict[str, Any]:
    """The check run as GitHub gets it (`ci_checks.refusal` holds the form); without a `target` it keeps its link and
    its digest."""
    found: dict[str, Any] = {
        "name": name,
        "status": phase,
        "output": {"title": f"{name}: {texts.TITLES[conclusion or phase]}", "summary": summary},
    }
    if target is not None:
        found |= {"details_url": target.url, "external_id": target.digest}
    if conclusion is not None:
        found |= {"conclusion": conclusion, "completed_at": stamp(now)}
    return found


def _keep(writes: Writes, run: Run, *, failure: str | None = None) -> Run:
    ended = writes.now if run.phase == COMPLETED and failure is None else None
    said = {"id": run.id, "ident": run.ident, "phase": run.phase, "said": run.said, "ended": ended, "failure": failure}
    with transaction(writes.pool) as connection:
        connection.execute(_KEEP, said)
    return replace(run, failure=failure)


def _change(writes: Writes, target: Target, run: Run, words: Words, phase: str, *, conclusion: str | None) -> bool:
    """Bring the check run to `words`; False where GitHub changes it no more, which ends it for the hub."""
    writes.room()
    body = _body(run.name, words.description, phase, conclusion, now=writes.now, target=target)
    outcome, _, shown = writes.send(target.org, target.repo, run.ident, body)
    if outcome in GONE:
        _keep(writes, replace(run, phase=COMPLETED, said=""))
        return False
    if outcome != DONE:
        raise NotShown(outcome)
    _keep(writes, replace(run, phase=phase, said=words.text))
    writes.tell(target.repo, run.name, "check_run", {"check_run": shown})
    return True


def _create(
    writes: Writes,
    target: Target,
    words: Words,
    phase: str,
    *,
    conclusion: str | None,
    newest: Run | None,
    began: datetime | None,
) -> Run:
    """Ask GitHub for a check run that says `words`; its row is stored before the request. `began`: the start it
    shows."""
    writes.room()
    again = newest is not None and newest.ident is None
    ident = newest.id if newest is not None and again else UUID(uuid7(int(writes.now.timestamp() * 1000)))
    count = 1 if newest is None else newest.n + (0 if again else 1)
    # `unseen` compares it with the starts: one that says "waits" shows none from after the read it stands on
    asked = writes.read_at if phase == QUEUED else writes.now if began is None else max(writes.now, began)
    run = Run(ident, words.context, count, None, phase, words.text, asked, SENDING)
    row = {"id": run.id, "head": target.id, "org": target.org, "name": run.name, "n": run.n, "phase": phase}
    row |= {"said": run.said, "now": asked, "failure": SENDING}
    with transaction(writes.pool) as connection:
        if connection.execute(_ASK_AGAIN if again else _ASK, row).fetchone() is None:
            raise NotShown("held:another_pass")
    body = _body(run.name, words.description, phase, conclusion, now=writes.now, target=target)
    body["head_sha"] = target.sha
    if phase == IN_PROGRESS:
        body["started_at"] = stamp(writes.now if began is None else began)
    try:
        outcome, made, shown = writes.send(target.org, target.repo, None, body)
    finally:
        _SENT[run.id] = writes.clock()
    if outcome != DONE:
        _keep(writes, run, failure=outcome)
        raise NotShown(outcome)
    del _SENT[run.id]
    kept = _keep(writes, replace(run, ident=made))
    writes.tell(target.repo, run.name, "check_run", {"check_run": shown})
    return kept


def _waited(writes: Writes, run: Run) -> timedelta:
    """How long the creation has been waited for at least (`_SENT`)."""
    for ident in [ident for ident, sent in _SENT.items() if sent <= writes.now - SENT_FOR and ident != run.id]:
        del _SENT[ident]
    return writes.now - _SENT.setdefault(run.id, writes.now)


def _found(writes: Writes, target: Target, run: Run) -> Run:
    """The row of a creation without an answer, with the check run it made; without an ID where the mirror proves that
    it made none. `NotShown` while neither is known, also for a repository the mirror does not hold."""
    asked = {"head": target.id, "sha": target.sha, "app": display.app()[0], "name": run.name}
    asked |= {"since": run.asked_at - cireports.SKEW, "phase": run.phase, "conclusion": run.conclusion}
    asked |= cireports.whole(writes.now)
    with transaction(writes.pool) as connection:
        row = connection.execute(_FIND, asked).fetchone()
    made, whole, lost_at = (None, False, None) if row is None else row
    waited = _waited(writes, run)
    if made is not None:
        del _SENT[run.id]
        return _keep(writes, replace(run, ident=int(made)))
    if not cireports.missing(bool(whole), lost_at, sent_at=run.asked_at, waited=waited):
        raise NotShown(UNPROVEN)
    return replace(run, failure="held:never_arrived")


def each(runs: Sequence[Run], act: Callable[[Run], None]) -> NotShown | None:
    """`act` for every one of `runs`: one whose creation nothing proves anything about (`UNPROVEN`) holds up none of the
    others, and is answered at the end."""
    held: NotShown | None = None
    for run in runs:
        try:
            act(run)
        except NotShown as error:
            if error.code != UNPROVEN:
                raise
            held = error
    return held


def show(writes: Writes, target: Target, words: Words, runs: Sequence[Run], *, create: bool) -> None:
    """Bring the check runs of a name on the head (`runs`, newest first) to `words` and end every older one. Without
    `create` the head is over, and only what stands there is ended: also while nothing is known of the newest one."""
    older = [run for run in runs[1:] if run.owed]
    try:
        current = _found(writes, target, runs[0]) if runs and runs[0].lost else (runs[0] if runs else None)
    except NotShown:
        if not create:
            each(older, lambda run: end(writes, target, run))
        raise
    phase, conclusion, began = _due(words, current)
    began = began if create else None
    shown = began is None and _says(current, phase, words)
    if not shown and began is None and current is not None and current.open and phase in (current.phase, COMPLETED):
        shown = _change(writes, target, current, words, phase, conclusion=conclusion)
        current = current if shown else replace(current, phase=COMPLETED)
    if not shown and create:
        if began is not None and phase == COMPLETED:  # it ended before its start was written: first the start
            start = Words(words.context, "pending", texts.stamped(target.digest, "running"))
            made = _create(writes, target, start, IN_PROGRESS, conclusion=None, newest=current, began=began)
            _change(writes, target, made, words, phase, conclusion=conclusion)
        else:
            _create(writes, target, words, phase, conclusion=conclusion, newest=current, began=began)
        older = [current, *older] if current is not None and current.open else older
    elif not shown and current is not None and current.ident is None:
        _keep(writes, replace(current, phase=COMPLETED))
    held = each(older, lambda run: end(writes, target, run))
    if held is not None:
        raise held


def end(writes: Writes, target: Target, run: Run) -> None:
    """End a check run a newer one of its name replaced: no result, which no gate takes for a success or a failure."""
    words = Words(run.name, "error", texts.stamped(target.digest, texts.REPLACED))
    if run.lost:
        run = _found(writes, target, run)
    if run.ident is None:
        _keep(writes, replace(run, phase=COMPLETED))
    else:
        _change(writes, target, run, words, COMPLETED, conclusion=CANCELLED)


def retire(writes: Writes, target: Target, run: Run) -> None:
    """Say that the definition no longer names the check of `run`, the newest one of its name: `neutral`, which passes
    no gate and holds no head. One that ended red or without a result gets a newer one, since GitHub takes no end
    back."""
    words = Words(run.name, NEUTRAL, texts.stamped(target.digest, texts.REMOVED))
    if run.lost:
        run = _found(writes, target, run)
    if run.ident is None:
        _keep(writes, replace(run, phase=COMPLETED))
    elif run.open:
        _change(writes, target, run, words, COMPLETED, conclusion=NEUTRAL)
    else:
        _create(writes, target, words, COMPLETED, conclusion=NEUTRAL, newest=run, began=None)


def close(writes: Writes) -> None:
    """End the check runs nobody ends any more (module docstring), while the hub leads."""
    now = writes.now
    for ident in [ident for ident, again in _TRIED.items() if again <= now]:
        del _TRIED[ident]
    asked = {
        "app": display.app()[0],
        "others": [*(ci_checks.OTHERS - {ci_checks.MIGRATIONS}), "agent/approval"],
        "repos": list(light.PLATFORM),
        "silent": now - lead.SILENT,
        "patient": now - PATIENCE,
        "tried": list(_TRIED),
        "limit": PAGE,
    }
    with transaction(writes.pool) as connection:
        rows = connection.execute(_LEFT, asked).fetchall()
    for ident, org, repo, sha, name in rows:
        if not ci_checks.reports(name) and name != ci_checks.MIGRATIONS:
            continue
        writes.room()
        # the hub reports the migrations as a commit status, so no newer check run would ever replace a `cancelled` one
        end = NEUTRAL if name == ci_checks.MIGRATIONS else CANCELLED
        body = _body(name, texts.LEFT, COMPLETED, end, now=now, target=None)
        try:
            outcome, *_ = writes.send(org, repo, int(ident), body)
        except Exception:  # one check run's failure is logged and never stops the others' ends
            LOG.exception("cicontrol.statuses repo=%s head=%s context=%s not_ended", repo, sha, name)
            _TRIED[int(ident)] = now + TRIED_FOR
            continue
        if outcome == RATE_LIMITED:
            raise Later
        _TRIED[int(ident)] = now + TRIED_FOR
        if outcome != DONE:
            LOG.warning("cicontrol.statuses repo=%s head=%s context=%s not_ended=%s", repo, sha, name, outcome)
