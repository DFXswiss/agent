"""The passes of the hub's CI controller (ADR-1316 P11a and P11b). Each runs in every hub process. While a device's
CI controller still asks for its starts the hub takes no head (`lead`); it takes over by itself once that one is gone.
When one comes back, the hub brings the heads it took to their end: it follows their checks and reports them.

- `cicontrol.plan` reads the open pull requests from the hub's own records, takes their heads (`store.open_head`), ends
  those that were pushed over or closed, follows the checks on the devices, carries out the starts and fills the queue.
  GitHub is asked only for `.agent/ci.json` of a base it has not read yet (`definition`), outside every transaction.
- `cicontrol.links` fetches the short-lived download links of the head and of its merge base for each placed check. The
  merge base stands on the head's row, where the hub's synchronizer puts it (`agent_hub.pulls.mergebase`). The device
  downloads the code itself; the hub never holds it.
- `cicontrol.statuses` writes `agent/<check>` and `agent/ci` as check runs, and while the hub leads ends those a
  device's controller left (`statuses`, `checkruns`).
- `cicontrol.migrations` writes the commit status `agent/migrations` (`migrations`).
- `cicontrol.releases` opens the release pull requests (`releases`).

**Events begin the passes** (KONZEPT E-105, `agent_hub.jobs.wake`). The report of a device that a check began or ended
(`agent_hub.ciplace.routes`) wakes `cicontrol.statuses` after its commit; that pass takes the state of the placements
into the checks (`store.follow`) and writes the check runs. A start somebody gave (`agent_hub.cistart.routes`) wakes
`cicontrol.plan`, as does a changed pull request (`agent_hub.pulls.told.announce`) and a task that closed or opened
again (`signals`). While a pull request without a task is too young to count as one no task leads, a plan wakes the next
one for the moment it does (`store.settles`). A plan that left a change out because another pass held the lock of the
heads wakes the next one after `TAKEN_S`. A plan
tells the open pages of a task whose waiting checks changed (`waits.tell`) right after the commit of that change, and
wakes `cicontrol.statuses` at its end, also at one by a failure: that job takes the lock of the heads, so a wake in
between could make the plan leave its next change to a later pass. It wakes `cicontrol.statuses` once more
`statuses.ROOM_AFTER` after checks came into the queue, when the check run of one that still waits begins to say why.
Checks that came into the queue also wake `pulls.ready`, which reads their merge base and then wakes `cicontrol.links`
(`agent_hub.pulls.mergebase`). The intervals are only the net for an event that was lost, as with a restart. The wake
lives in the process that took the event, which runs these jobs itself."""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable
from datetime import timedelta
from typing import Any
from uuid import UUID

from agent_hub.cicontrol import (
    LINKS_JOB,
    PLAN_JOB,
    STATUSES_JOB,
    definition,
    lead,
    migrations,
    releases,
    statuses,
    store,
    waits,
)
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.features import CI_START_ACTION, RECORDS_DECIDE
from agent_hub.jobs import Job, wake
from agent_hub.measuring import sources
from agent_hub.measuring.writer import NotWritten
from agent_hub.pulls import told
from agent_hub.stream.publish import hint

LOG = logging.getLogger("agent_hub.cicontrol")
PLAN_SECONDS, LINKS_SECONDS, STATUS_SECONDS, MIGRATIONS_SECONDS, RELEASES_SECONDS = 5.0, 3.0, 5.0, 15.0, 30.0
LINK_FRESH = timedelta(minutes=2)
"""How old a link may grow before a check that still waits for its device gets a new one; GitHub's end after five
minutes."""
TAKEN_S = 0.5
"""How long `follow` and `plan` wait where another pass changes the heads at this moment."""
Definitions = dict[tuple[str, str], definition.Definition | None]


def able(context: Any) -> bool:
    """Whether the hub could coordinate the checks: the App of DFX Agent is there."""
    return context.config.features.enabled(CI_START_ACTION) and bool(statuses.WRITER[0].available())


def leads(context: Any) -> bool:
    """Whether the hub coordinates the checks now: it could, and no device's controller does."""
    if not able(context):
        return False
    with transaction(context.pool) as connection:
        return lead.leads(connection)


def _tell(devices: Iterable[str]) -> None:
    for device in dict.fromkeys(devices):
        hint(UUID(device), "reconcile")


def _definitions(pulls: Iterable[store.Pull]) -> Definitions:
    """The definition on the base of each pull request; one GitHub did not give is left out, and its heads wait."""
    found: Definitions = {}
    failed: set[tuple[str, str]] = set()
    for pull in pulls:
        if pull.base_sha is None:
            continue
        key = (pull.repo, pull.base_sha)
        if key in found or key in failed:
            continue
        try:
            found[key] = definition.READER[0].at(str(pull.org), *key)
        except (NotWritten, DfxAppError) as error:
            failed.add(key)
            LOG.warning("cicontrol.plan repo=%s definition=%s", pull.repo, error.code)
    return found


class Pass:
    """One pass of `cicontrol.plan`: what it read, and one transaction for each head it changes. GitHub is asked between
    the two, so another hub process may be ahead: a change to a head is made only while its pull request still stands as
    this pass read it (`_change`), else it is left to the next pass."""

    def __init__(self, context: Any) -> None:
        self.context = context
        self.done = 0
        self.held_up = False  # whether another pass held the lock of the heads, so a change was left out
        self.queued: set[UUID] = set()  # the heads whose checks came into the queue, or left it with their head
        self.records = context.config.features.enabled(RECORDS_DECIDE)
        with transaction(context.pool) as connection:
            found = store.pulls(connection, self.records)
            self.bearers = store.bearers(connection, found)
        self.pulls = {pull.key: pull for pull in found}
        self.definitions = _definitions(found)

    def wanted(self, pull: store.Pull) -> definition.Definition | None:
        return None if pull.base_sha is None else self.definitions.get((pull.repo, pull.base_sha))

    def known(self, pull: store.Pull) -> bool:
        """Whether GitHub answered what the base defines."""
        return pull.base_sha is not None and (pull.repo, pull.base_sha) in self.definitions

    def _over(self, head: store.Head) -> str | None:
        """Why the head is over, None while it stands."""
        pull = self.pulls.get(head.key)
        if pull is None:
            return "closed"
        if pull.sha != head.sha:
            return "superseded"
        if pull.base != head.base:  # its checks judged the change against the former base branch
            return "definition"
        found = self.wanted(pull)
        if self.known(pull) and (found is None or found.digest != head.digest):
            return "definition"
        return None

    def heads(self, *, led: bool) -> None:
        """End the heads that are over and let the reviewed ones go; a hub that leads also takes new ones."""
        now = self.context.clock()
        for head in self._standing().values():
            reason = self._over(head)
            if reason is not None:
                self._change(store.end_head, head.id, reason, now, of=head.key, waiting={head.id})
            elif self.pulls[head.key].cleared:
                self._change(store.clear, head.id, of=head.key, new=self.pulls[head.key].waived)
        if not led:
            return
        taken = self._standing()
        for key, pull in self.pulls.items():
            found, bearer = self.wanted(pull), self.bearers.get(key)
            if key not in taken and found is not None and bearer is not None:
                self._change(store.open_head, pull, bearer, found, now, of=key, new=True)

    def starts(self) -> None:
        now, standing = self.context.clock(), self._standing()
        with transaction(self.context.pool) as connection:
            orders = store.open_starts(connection, now)
        for start in orders:
            pull, head = self.pulls.get(start.key), standing.get(start.key)
            if pull is None or pull.sha != start.sha:
                continue  # over: `cistart.ended` ends it
            found = self.wanted(pull)
            if start.key not in self.bearers:
                self._change(store.refuse, start, "not_from_session", now, of=start.key, new=True)
            elif head is not None and head.sha == start.sha and found is not None and found.digest == head.digest:
                self._change(store.take, start, head, found, cleared=pull.cleared, now=now, of=start.key, new=True)

    def follow(self) -> None:
        self._change(store.follow, self.context.clock())

    def former(self) -> None:
        self._change(store.replace_former, self.context.clock())

    def queue(self) -> None:
        heads: set[UUID] = set()
        self._change(store.queue, self.context.clock(), heads, waiting=heads)

    def _standing(self) -> dict[tuple[UUID, int], store.Head]:
        with transaction(self.context.pool) as connection:
            return {head.key: head for head in store.open_heads(connection)}

    def _change(
        self,
        work: Any,
        *args: Any,
        of: tuple[UUID, int] | None = None,
        new: bool = False,
        waiting: Collection[UUID] = (),
        **named: Any,
    ) -> None:
        """One change in a transaction of its own, None from it says there was nothing to do; nothing while another
        pass makes its changes, which `held_up` keeps, and nothing once the pull request `of` moved on since this pass
        read it. A `new` head or start is taken, and a head without a Review 1 let go, only while the hub still leads
        (`lead.holds`): a device's controller may have come back since this pass began. A failure is logged and never
        stops the other heads. Once it is committed the pages of the heads `waiting`, whose waiting checks it changed,
        are told at once: what comes later in the pass may fail."""
        try:
            with transaction(self.context.pool) as connection:
                if not store.locked(connection):
                    self.held_up = True
                    return
                if new and not lead.holds(connection):
                    return
                if of is not None and store.pull(connection, self.records, of) != self.pulls.get(of):
                    return
                told = work(connection, *args, **named)
        except Exception:
            LOG.exception("cicontrol.plan %s failed", work.__name__)
            return
        if told is None:
            return
        self.done += 1
        self.queued.update(waiting)
        waits.tell(self.context.pool, heads=waiting)
        _tell(told)


def plan(context: Any) -> int:
    if not able(context):
        return 0
    with transaction(context.pool) as connection:
        led = lead.look(connection, context.clock())
        idle = not led and not store.open_heads(connection)
        settles = store.settles(connection) if led else None
    if settles is not None:
        wake(PLAN_JOB, after=settles)
    if idle:
        return 0
    found = Pass(context)
    try:
        found.heads(led=led)
        found.follow()  # before the starts: a rerun of a check that just ended finds its end
        if led:
            found.starts()
        found.former()
        found.queue()
    finally:  # also after a failure: what was changed before it is committed
        if found.held_up:
            wake(PLAN_JOB, after=TAKEN_S)
        if found.done:
            wake(STATUSES_JOB)
        if found.queued:
            wake(told.JOB)  # it reads the merge bases these checks wait for
            wake(STATUSES_JOB, after=statuses.ROOM_AFTER.total_seconds())  # one that still waits then says why
    return found.done


class Fetched:
    """The links one pass of `links` asked GitHub for, each asked once, also after a failure."""

    def __init__(self) -> None:
        self._urls: dict[sources.Commit, str | None] = {}

    def _url(self, wanted: store.Unlinked, sha: str) -> str | None:
        commit = sources.Commit(wanted.org, wanted.repo, wanted.alias, sha)
        if commit not in self._urls:
            try:
                self._urls[commit] = sources.SOURCE[0].link(commit)
            except (NotWritten, DfxAppError) as error:
                self._urls[commit] = None
                LOG.warning("cicontrol.links check=%s not_fetched=%s", wanted.check, error.code)
        return self._urls[commit]

    def links(self, wanted: store.Unlinked) -> store.Links | None:
        """The links of the head and of its merge base. None while the hub does not know the merge base yet, and when
        GitHub did not give one of the links: a check runs with both or waits."""
        if wanted.base is None:
            return None
        url = self._url(wanted, wanted.sha)
        base_url = None if url is None else self._url(wanted, wanted.base)
        return None if url is None or base_url is None else store.Links(url, base_url)


def links(context: Any) -> int:
    """Fetch the download links of every placed check that has none or old ones, of its head and of the merge base; the
    number of checks that got them. One that never got any for `sources.GIVE_UP` leaves its device."""
    now = context.clock()
    with transaction(context.pool) as connection:
        waiting = store.without_link(connection, now - LINK_FRESH)
    fetched, count = Fetched(), 0
    for wanted in waiting:
        found = fetched.links(wanted)
        if found is None:
            with transaction(context.pool) as connection:
                freed = store.give_up_link(connection, wanted.check, now - sources.GIVE_UP, now)
            if freed is not None:
                _tell([freed])
            continue
        with transaction(context.pool) as connection:
            kept = store.keep_link(connection, wanted, found, now)
        if kept:
            count += 1
            _tell([wanted.device])
    return count


def follow(context: Any) -> None:
    """Take what the devices reported into the checks, before their check runs are written. While another pass changes
    the heads the reports are written without it, and once more right after."""
    try:
        with transaction(context.pool) as connection:
            free = store.locked(connection)
            if free:
                store.follow(connection, context.clock())
    except Exception:
        LOG.exception("cicontrol.statuses follow failed")
        return
    if not free:
        wake(STATUSES_JOB, after=TAKEN_S)


def write_statuses(context: Any) -> int:
    if not able(context):
        return 0
    follow(context)
    return statuses.write(context, led=leads(context))


def write_migrations(context: Any) -> int:
    return migrations.run(context) if leads(context) else 0


def open_releases(context: Any) -> int:
    return releases.run(context) if leads(context) else 0


JOBS = (
    Job(PLAN_JOB, PLAN_SECONDS, plan, initial_delay_seconds=PLAN_SECONDS, wakeable=True),
    Job(LINKS_JOB, LINKS_SECONDS, links, initial_delay_seconds=LINKS_SECONDS, wakeable=True),
    Job(STATUSES_JOB, STATUS_SECONDS, write_statuses, initial_delay_seconds=STATUS_SECONDS, wakeable=True),
    Job("cicontrol.migrations", MIGRATIONS_SECONDS, write_migrations, initial_delay_seconds=MIGRATIONS_SECONDS),
    Job("cicontrol.releases", RELEASES_SECONDS, open_releases, initial_delay_seconds=RELEASES_SECONDS),
)
