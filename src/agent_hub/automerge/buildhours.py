"""What every build of the facts of a merge cost and why it ran (ADR-2939 "What a build cost and why it ran").

`agent_hub.github_calls` counts the hub's requests to GitHub per job, endpoint and outcome. It cannot say which builds
of the facts (`agent_hub.automerge.hubfacts`) spend them, so this module counts the builds themselves. It is measurement
only: nothing reads it to decide what is built, when or how.

`measured` surrounds one pull request a job took (`hubfacts.build_due`, `hubfacts.build_told`), from the question to the
mirror to the kept facts, and counts it once under these labels, all of them fixed words of the hub. A pull request a
job took and left to wait because only its checks changed while they run (`hubfacts._waits`) is no build and counts
under none (`uncounted`):

- `job`: `pulls.read` or `pulls.ready`.
- `trigger`: why the pull request was due, the first that holds (`hubfacts._TRIGGER`):
  `retry` (the last build failed and nothing changed since), `moved` (no facts of this head), `changed` (the reader's
  newest change is younger than the facts), `renewal` (the facts merely aged, are those of a reviewed pull request that
  expire soon, and it was a renewal's turn), `aged` (they merely aged) and `asked` (none of these: the last build left
  the facts missing, `agent_hub.pulls.told`). A failed build that was asked for once more counts as `asked`.
- `mirror`: what `mirrored.load` proved: `whole` (`mirrored.Mirrored.whole`), `part`, `none`, or `checks`: nothing, but
  the checks of a draft's head came from the hub's rows (`heldchecks`).
- `reason`: the first reason why it proved no more, empty for `whole`.
  For `none` and `checks`: `off` (the mirror's switches or its ledger are off), `unfinished` (the question itself
  failed), `projecting` (deliveries stored before were still not projected after `hubfacts.PROJECTED_S`), `unread` (the
  reader does not read the repository now), `not_reconciled` (its last reconciliation is older than
  `mirrored.RECONCILED_S`), `rebuild`, `no_row`, `gap` (the ledger shows one of the repository or of no named one, or
  did not compare every webhook in time), `open_reason`, `late` and `disagree` (the reader's row and the mirror's
  differ).
  For `part`, what lasts before what passes: `unopened` (no delivery opened the pull request), `floor`, `unlisted` and
  `lost` (`mirrored._broken`, `mirrored._lost`), `behind` (the ledger did not look far enough beyond the
  newest change yet) and `rows` (the ledger proves them, but the mirror's rows are not certain or not the reader's).
- `missing`: for `part` what GitHub is asked for, joined by commas in the order of `PARTS`.
- `outcome`: `kept`, `renewed` (kept without a build, `agent_hub.automerge.unchanged`), `superseded` (a build of a newer
  state was kept meanwhile), `moved` (the head moved during the build), `failed`, or `held` (the budget refused it).

The requests of a build are those the one counter of the hub's requests sees in its context (`github_calls.Share`): all
of them, the ones GitHub counted and the free ones (`304`); what is in neither was refused for the rate limit or got no
answer. A read two builds share counts for the one that asked. A request with the App's own JWT spends another limit and
is left out.

The counts live in the hub process until the job `automerge.build_hours` adds them to the current hour of
`hub.core_pull_build_hour` (`flush`), one statement by the primary key for at most `ROWS_PER_PASS` rows, so no request
of the Agent API runs any of it (ADR-1191). A failed pass puts its counts back; a restart loses at most the last
`FLUSH_SECONDS`.
"""

from __future__ import annotations

import contextlib
import contextvars
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from agent_hub import github_calls
from agent_hub.automerge.rules.read import is_holding

READ, READY = "pulls.read", "pulls.ready"
RETRY, MOVED, CHANGED, AGED, RENEWAL, ASKED = "retry", "moved", "changed", "aged", "renewal", "asked"
WHOLE, PART, CHECKS, NONE = "whole", "part", "checks", "none"
OFF, UNFINISHED, PROJECTING = "off", "unfinished", "projecting"
UNREAD, NOT_RECONCILED, REBUILD, NO_ROW = "unread", "not_reconciled", "rebuild", "no_row"
GAP, OPEN_REASON, LATE, DISAGREE = "gap", "open_reason", "late", "disagree"
UNOPENED, FLOOR, UNLISTED, LOST, BEHIND, ROWS = "unopened", "floor", "unlisted", "lost", "behind", "rows"
PARTS = ("comments", "reviews", "timeline", "head", "flows")
"""What the mirror may prove of a pull request (`mirrored.Mirrored`); `flows` is what the head does not have."""
KEPT, RENEWED, SUPERSEDED, FAILED, HELD = "kept", "renewed", "superseded", "failed", "held"
FLUSH_SECONDS = 10.0
"""How often the job `automerge.build_hours` writes, as often as the hub's meter (`hub_meter.FLUSH_SECONDS`)."""
ROWS_PER_PASS = 100
"""The rows one pass writes at most, as `hub_meter.CALLS_PER_PASS`; the ones with the most requests first, and the rest
stays for the next pass."""
Key = tuple[str, str, str, str, str, str]
"""`(job, trigger, mirror, reason, missing, outcome)`."""
Counts = tuple[int, int, int, int]
"""`(builds, requests, counted, not_modified)`."""
UPSERT = (
    "INSERT INTO hub.core_pull_build_hour AS h (hour, job, trigger, mirror, reason, missing, outcome, builds, requests,"
    " counted, not_modified) SELECT date_trunc('hour', %s::timestamptz, 'UTC'), u.* FROM unnest(%s::text[],"
    " %s::text[], %s::text[], %s::text[], %s::text[], %s::text[], %s::bigint[], %s::bigint[], %s::bigint[],"
    " %s::bigint[]) AS u ON CONFLICT (hour, job, trigger, mirror, reason, missing, outcome) DO UPDATE SET"
    " builds = h.builds + EXCLUDED.builds, requests = h.requests + EXCLUDED.requests,"
    " counted = h.counted + EXCLUDED.counted, not_modified = h.not_modified + EXCLUDED.not_modified"
)
"""A pass's builds added to the hour, one statement by the primary key, its keys unique and sorted (`flush`)."""


@dataclass
class Proof:
    """What the mirror gave a build (module docstring); `unfinished` until the question to it ended."""

    mirror: str = NONE
    reason: str = UNFINISHED
    missing: str = ""

    def nothing(self, reason: str) -> None:
        self.mirror, self.reason, self.missing = NONE, reason, ""

    def gave(self, missing: Sequence[str], reason: str) -> None:
        """All of `PARTS` but `missing`, those for `reason`."""
        self.mirror, self.missing = PART if missing else WHOLE, ",".join(missing)
        self.reason = reason if missing else ""


@dataclass
class Build:
    """One pull request a job took for a build (`measured`)."""

    job: str
    requests: github_calls.Share
    """The requests sent for it; its name is the trigger."""
    proof: Proof = field(default_factory=Proof)
    outcome: str = FAILED
    counted: bool = True
    """False for a pull request a job took and deliberately did not build (`uncounted`): no build, so no row."""


CURRENT: contextvars.ContextVar[Build | None] = contextvars.ContextVar("buildhours_current", default=None)
"""The build that runs in this context, None outside one."""


class Builds:
    """The builds since the last pass that wrote; every method takes one lock and is called on any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[Key, Counts] = {}

    def _add(self, key: Key, counts: Counts) -> None:
        builds, requests, counted, free = self._rows.get(key, (0, 0, 0, 0))
        self._rows[key] = (builds + counts[0], requests + counts[1], counted + counts[2], free + counts[3])

    def ended(self, build: Build) -> None:
        """Count a build that ended."""
        sent, proof = build.requests, build.proof
        key = (build.job, sent.name, proof.mirror, proof.reason, proof.missing, build.outcome)
        with self._lock:
            self._add(key, (1, *sent.counts()))

    def drain(self) -> dict[Key, Counts]:
        """Take the rows of the next pass (`ROWS_PER_PASS`), sorted by their key."""
        with self._lock:
            most = sorted(self._rows, key=lambda key: (-self._rows[key][1], key))[:ROWS_PER_PASS]
            return {key: self._rows.pop(key) for key in sorted(most)}

    def restore(self, taken: Mapping[Key, Counts]) -> None:
        """Put back what a pass that failed took."""
        with self._lock:
            for key, counts in taken.items():
                self._add(key, counts)

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()


BUILDS = Builds()
"""The builds of the hub process, of the pull reader and of the job `pulls.ready`."""


@contextlib.contextmanager
def measured(job: str, trigger: str) -> Iterator[Build]:
    """Count the pull request `job` took for `trigger` once this context ends, with every request sent in it; an error
    goes on unchanged."""
    build = Build(job, github_calls.Share(trigger))
    shared, current = github_calls.SHARE.set(build.requests), CURRENT.set(build)
    try:
        yield build
    except BaseException as error:
        build.outcome = HELD if is_holding(error) else FAILED
        raise
    finally:
        CURRENT.reset(current)
        github_calls.SHARE.reset(shared)
        if build.counted:
            BUILDS.ended(build)


def proof() -> Proof:
    """Where to note what the mirror gives the build of this context; a note nobody reads outside one."""
    build = CURRENT.get()
    return Proof() if build is None else build.proof


def ended(outcome: str) -> None:
    """How the build of this context ended."""
    build = CURRENT.get()
    if build is not None:
        build.outcome = outcome


def uncounted() -> None:
    """The pull request of this context is not built: it waits while only its checks change
    (`agent_hub.automerge.pendingwait`). It counts as no build, under no label; the job that took it logs how many it
    left (`hubfacts._waited`)."""
    build = CURRENT.get()
    if build is not None:
        build.counted = False


def flush(context: Any) -> int:
    """One pass of the job `automerge.build_hours` (module docstring); the rows it wrote."""
    from agent_hub.db.pool import transaction  # noqa: PLC0415 - the pool helper, as in `hubfacts`

    taken = BUILDS.drain()
    if not taken:
        return 0
    columns = zip(*((*key, *counts) for key, counts in taken.items()), strict=True)
    try:
        with transaction(context.pool) as connection:
            connection.execute(UPSERT, (context.clock(), *(list(column) for column in columns)))
    except BaseException:
        BUILDS.restore(taken)
        raise
    return len(taken)
