"""The job `pulls.reconcile`: the pull reader's reconciliation, apart from the reader's other work (ADR-4716).

The mirror answers a build only while its repository was reconciled at most 120 seconds ago (`hub.core_repo.
reconciled_at`, ADR-2939). As one step of the pass of `pulls.read` the reconciliation waited for every build and every
queued read of that pass, so its age grew with them. This job runs that step alone, every `PASS_SECONDS` seconds, in the
mirror process or in the lane of the hub that stands in for it (`agent_hub.mirror`).

`Reconciler` is a `Reader` of its own (`agent_hub.pulls.reader`) with its own client, event loop and dirty queue:

- **One quota**: it reads under the reader's rate guard. The client of the one App has the guard of its provider in
  either process; a client of the reader App takes the guard of the hub's reader where that one runs in the same process
  (`_tie`). Between two processes the guards tell each other every reading and hold (`agent_hub.mirror.quota`).
- **Read at once, and once**: a pull request it finds is read in the same pass, unless the hub's reader reads it at that
  moment for the event of the same change; then it comes back in the next pass and is done when that read wrote what
  GitHub listed (`Reader._owned`, `Reader._answered`). In the other direction the hub's reader leaves a queued pull
  request this job read after its event.
- **A change without an event is a defect**: what it reads and no delivery had brought is logged as lost by the event
  path (`Reader._recovered`).
- **The repositories the installation reaches** come from the database in the mirror process (`scope_kept`): the hub
  keeps GitHub's answer in `hub.installation_reach` (`agent_hub.pulls.linked`), so a second process asks GitHub for that
  list only while the kept answer is older than `REACH_SECONDS` seconds. GitHub's token exchange still refuses a
  repository the installation does not reach.
- **A process that takes the job back** counts like a new one from the last complete reconciliation in the database, not
  from the times it remembers: another process may have gone on meanwhile (`taken`, `Reconciler.taken_back`).
- It sets no reader state (`store.set_reader`) and expires no proof (`heads.expire`): the job `pulls.read` does both in
  every pass, whoever reconciles.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub import github_access
from agent_hub.db.pool import transaction
from agent_hub.jobs import Job
from agent_hub.pulls import core_repos, etag_figures, frames, reader, store
from agent_hub.pulls.github_app import named
from agent_hub.pulls.queue import DirtyQueue

NAME = "pulls.reconcile"
PASS_SECONDS = 1.0
REACH_SECONDS = 900
"""How old the kept answer of GitHub on the installation's repositories may be (`scope_kept`): the job `pulls.linked`
asks again after 300 seconds and runs every minute, so an older one means that it does not keep the answer now."""
REACHED = "SELECT repos, read_at FROM hub.installation_reach WHERE org_id = %s"


class Reconciler(reader.Reader):
    """The reader of the job (module docstring)."""

    kept_scope: bool = False
    """Whether the repositories the installation reaches come from the database (`scope_kept`)."""
    kept_at: datetime | None = None
    """The time of GitHub's answer the scope holds from the database."""

    def taken_back(self) -> None:
        """This process has the job again: when each repository is due is read from the database anew (`_first_due`),
        and no repository sooner than this process itself would have read it, so a short loss of the duty costs no
        request. A hold from before says nothing of now: one that still lasts is seen by the next pass."""
        self.before = {} if self.was_held else {**self.before, **self.due}
        self.due, self.was_held = {}, False
        self.recalled.clear()  # what the other process waited for meanwhile (`_recall`)

    async def _pass(self, context: Any) -> set[UUID]:
        """One pass: the due reconciliations, then what they found and the changed lists. A hold ends it as it ends the
        reader's; after it every repository is due at once (ADR-1137 section 3)."""
        now = context.clock()
        if self.scope is not None and not self._reach_read(context, now):
            self.scope.refresh_installed()  # GitHub's word on the installation, outside every transaction (ADR-1778)
        with transaction(context.pool) as connection:
            if self.scope is not None:
                self.scope.refresh(connection)
            readable = [repo for repo in store.listed(connection) if self.permitted(repo)]
        changed: set[UUID] = set()
        if self.app is None or self.app.guard.paused_until(now.timestamp()) is not None:
            self.was_held = self.app is not None
            self.reconciling.clear()
            return changed
        try:
            await self._reconcile_due(context, readable, now.timestamp(), changed)
            # read again: a reconciliation of this pass may have written a repository's default branch (its first read)
            with transaction(context.pool) as connection:
                readable = [repo for repo in store.listed(connection) if self.permitted(repo)]
            await self._read_queue(context, {repo.id: repo for repo in readable}, changed)
            await self._read_lists(context, readable, changed)
        except reader.Held:
            self.was_held = True
            self.reconciling.clear()  # a pass ended by a hold marks no reconciliation complete
        return changed

    def _reach_read(self, context: Any, now: datetime) -> bool:
        """Take the kept answer of GitHub on the installation's repositories (`kept_scope`); False when GitHub is to be
        asked: outside the mirror process, and for no answer or one older than `REACH_SECONDS`."""
        assert self.scope is not None
        if not self.kept_scope:
            return False
        with transaction(context.pool) as connection:
            row = connection.execute(REACHED, (self.scope.org_id,)).fetchone()
        if row is None or row[1] is None or now - row[1] > timedelta(seconds=REACH_SECONDS):
            return False
        if row[1] != self.kept_at:
            self.scope.set_installed(frozenset(row[0]))
            self.kept_at = row[1]
        return True


_STATE: dict[str, Reconciler | None] = {"reconciler": None}
_KEPT_SCOPE = [False]
_TAKEN = [False]
"""Whether this process took the job since its last pass began (`taken`)."""


def scope_kept(kept: bool) -> None:
    """In this process the job takes the repositories the installation reaches from the database: the mirror process,
    beside a hub that asks GitHub for them (module docstring)."""
    _KEPT_SCOPE[0] = kept


def current() -> Reconciler | None:
    """The reconciler of this process once its first pass made it; None before."""
    return _STATE["reconciler"]


def reset() -> None:
    """Forget the reconciler (tests, and a process's stop)."""
    rest()
    _STATE["reconciler"] = None
    _TAKEN[0] = False


def taken() -> None:
    """This process takes the job (`Job.on_duty`): the next pass begins with `Reconciler.taken_back`, on its own thread,
    so a pass that still runs from before is left alone."""
    _TAKEN[0] = True


def rest() -> None:
    """The lane of the job halted (`Job.on_halt`): another process may reconcile from now on, so this one says of no
    repository any more that it does (`agent_hub.pulls.underway`). A next pass here says it again of what it then still
    has to read."""
    found = _STATE["reconciler"]
    if found is not None:
        found.under_way.release()


def _tie(found: Reconciler) -> None:
    """Read under the rate guard of the hub's reader where it runs in this process, as `pulls.ready` does; on every
    pass, since the reader may get a new client."""
    beside = reader.current()
    if found.app is not None and beside is not None and beside.app is not None:
        found.app.guard = beside.app.guard


def reconciler_of(context: Any) -> Reconciler:
    """The one reconciler of this process, made at its first pass like the reader (`reader.reader_of`): without a client
    while the App's key has not arrived, and asked again on each pass."""
    found = _STATE["reconciler"]
    if found is None:
        found = Reconciler(
            named(reader.app_of(context.config), etag_figures.READER),
            github_access.scope_of(context),
            queue=DirtyQueue(),
            beside=True,
        )
        found.kept_scope = _KEPT_SCOPE[0]
        _STATE["reconciler"] = found
    elif found.app is None and getattr(context.config, "dfx_app", None) is not None:
        found.app = named(reader.app_of(context.config), etag_figures.READER)
    _tie(found)
    return found


def reconcile(context: Any) -> set[UUID]:
    """One pass of the job `pulls.reconcile` (module docstring); the organizations whose stored answer changed."""
    found = reconciler_of(context)
    if _TAKEN[0]:
        _TAKEN[0] = False
        found.taken_back()
    found.entries = {entry.key: entry for entry in core_repos.load()}
    changed = found.turn(context)
    frames.send(changed)
    return changed


JOB = Job(NAME, PASS_SECONDS, reconcile, initial_delay_seconds=PASS_SECONDS, on_duty=taken, on_halt=rest)
