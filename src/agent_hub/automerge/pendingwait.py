"""The pull requests whose checks still run and of which nothing else changed: no build per step of a check (ADR-2939,
amendment of 2027-01-02).

A pull request is due when the reader recorded a change since its build (`hubfacts`, "Due"), and every step of every
check run and commit status of its head is such a change (`hub.core_pull_changed_by()`): queued, running, ended. While
the checks of a head run, the hub thus built its facts for each of these steps, and each such build asked GitHub for
what the mirror cannot prove so soon after a change (`mirrored.PROVEN_S`). In production on 2027-01-02 the trigger
`changed` caused 19,587 of 25,687 builds of 24 hours and 123,800 of their 196,810 counted requests.

**The rule.** A pull request that is due only for a change (`buildhours.CHANGED`) is not built yet when all of this
holds (`hubfacts._waits`):

- the reader's row says that checks of its head are pending (`hub.core_pull.ci`), and said so when the last build was
  taken: a head whose checks all ended, one with a failed check and one whose green checks run again is built at once;
- nothing but checks changed since the last build of this process was taken, by three witnesses that are each the same
  as then (`Ground`): the reader's row of the pull request without the columns its own trigger leaves out
  (`ROW_APART`: the head, the base, the draft, the title, the labels, GitHub's time of the newest change, the merge
  state, the review columns, the comments), the mirror's rows of the pull request, its comments, reviews, review
  threads, draft events and head (`mirrored.Mirrored.apart`), and the reader's tip of the base branch
  (`hub.core_branch.head_sha`); and the build would take the same from the hub's own tables and switches
  (`hubfacts._inputs`);
- no live merge request names it and it is not the release pull request (`hubfacts._REQUESTED`, `hubfacts._RELEASE`);
- it was not asked for once more (`agent_hub.pulls.told`), and its last build neither failed nor left a fact unread;
- the last build was taken less than `WAIT_S` ago.

It is then left out of the due pull requests until `WAIT_S` after that build, but only while the reader's newest time
of it is the one this was judged at (`hubfacts._WAITS`): every further change, of whatever kind, makes it due at once,
and it is judged again, which asks the hub's own database alone. So a review, a comment, a Ready, a new head or a push
to the base is built as before, and the steps of the checks cost one build per `WAIT_S` instead of one each.

**Nothing is decided on older facts.** The wait changes only when a build runs. Every decision takes kept facts only
while they were built after the reader's newest change of the pull request (`hubfacts.current`: `changed_at` not after
`source_read_at`), and a pull request that waits here has facts older than that change, so no merge, no Ready and no
order is decided on them until the build ran. What the hub shows of the facts of such a pull request - the conditions
of its merge, the state of single checks as the facts name them - may be up to `WAIT_S` older than its newest check
step while its checks run; the CI state and the counts of the reader's row follow every step as before. A decision
that needs only some of the checks (a Ready or a review that waits for the light checks while others still run) follows
the check that ended by up to `WAIT_S` as well.

**Whatever is not known builds.** The memory is the process's, as `unchanged.UNCHANGED`: after a restart, for a pull
request the mirror does not hold or whose lists it is not sure of, for a base without a tip, and with the mirror's
switches off, every change is built at once as before. No key of it decides anything but the time of a build.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.automerge import mirrored
from agent_hub.deliveryledger import ledger

WAIT_S = mirrored.PROVEN_S + int(ledger.PASS_SECONDS)
"""The least time between two builds of a pull request of which only checks change while they run: after it the
ledger has looked `mirrored.PROVEN_S` beyond every change up to one of its passes (`ledger.PASS_SECONDS`) after the
last build, so the mirror can prove the later build whole (`mirrored._reached`) where no further step came in between.
Below the bound of a decision (`hubfacts.MAX_AGE_S`), of a rebuild (`hubfacts.REBUILD_S`) and of a late change
(`hubfacts.LATE_S`)."""
KEPT_MAX = 4096
"""The most pull requests remembered, the least recently built dropped first (as `unchanged.SEEN_MAX`)."""
PENDING = "pending"
"""The word of `hub.core_pull.ci` for a head with a check that has not ended and none that failed (`derive.rollup`)."""
ROW_APART = (
    "read_at",
    "written_by",
    "delivery_seq",
    "claimed",
    "changed_at",
    "ci",
    "ci_counts",
    "class",
    "merge_ready",
    "responsible_task",
    "decision_hold",
    "merge_hold",
    "shown_merge_ready",
    "shown_class",
)
"""The columns of `hub.core_pull` whose change alone is no change of the pull request: the ones its trigger
`hub.core_pull_changed()` leaves out (`20270101031900_core_pull_own_change`), the CI state and its counts among them. A
column added there and not here only makes `SCENE` differ more often, so a build runs as before."""
Key = tuple[UUID, int]
SCENE = (
    "SELECT p.ci, p.head_sha, md5((to_jsonb(p) - %(apart)s::text[])::text),"
    " (SELECT b.head_sha FROM hub.core_branch b WHERE b.repo_id = p.repo_id AND b.name = p.base"
    " AND b.unlisted_at IS NULL), {awaited}"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
)
"""The reader's row of one pull request as the rule reads it, by its key (`scene`): the CI state, the head, the row
without `ROW_APART` hashed, the reader's tip of its base branch by that table's key, and whether a merge or a release
waits for its facts (`{awaited}`: `hubfacts._REQUESTED` or `hubfacts._RELEASE`, which name `p`, `r` and `f`)."""


@dataclass(frozen=True)
class Scene:
    """The reader's row of a pull request when its build was taken (`SCENE`)."""

    ci: str
    sha: str
    row: str
    """The row without `ROW_APART`, hashed."""
    tip: str | None
    """The reader's tip of the base branch, None where it has none."""
    awaited: bool
    """A live merge request names the pull request, or it is the release pull request."""


def scene(connection: Any, statement: str, repo_id: UUID, number: int) -> Scene | None:
    """The `Scene` of a pull request by `statement` (`SCENE` with its `{awaited}` filled in), None without a row."""
    row = connection.execute(statement, {"apart": list(ROW_APART), "repo": repo_id, "number": number}).fetchone()
    if row is None:
        return None
    return Scene(str(row[0]), str(row[1]), str(row[2]), None if row[3] is None else str(row[3]), row[4] is True)


@dataclass(frozen=True)
class Ground:
    """What the last build of a pull request in this process stood on beside the checks of its head (module
    docstring)."""

    inputs: str
    """What the build took from the hub's own tables and switches (`hubfacts._inputs`)."""
    ci: str
    sha: str
    row: str
    tip: str
    apart: str
    """The mirror's rows of the pull request but the checks (`mirrored.Mirrored.apart`)."""
    built_at: datetime
    """When the build was taken, the time of its facts (`hub.core_pull_facts.built_at`)."""

    def until(self) -> datetime:
        """From when on a change of the checks alone is built again."""
        return self.built_at + timedelta(seconds=WAIT_S)


def ground(inputs: str, found: Scene | None, held: object, at: datetime) -> Ground | None:
    """The `Ground` of a build taken at `at` with the reader's row `found` and the mirror's rows `held`; None where one
    of the witnesses says nothing: no row, no tip of the base, no mirror, or lists the mirror is not sure of."""
    if found is None or found.tip is None or not isinstance(held, mirrored.Mirrored) or not held.apart:
        return None
    return Ground(inputs, found.ci, found.sha, found.row, found.tip, held.apart, at)


def only_checks(last: Ground | None, now: Ground | None) -> bool:
    """Whether nothing but checks changed between the build of `last` and a build that would be taken as `now`, checks
    of the head were pending both times, and both name the head the mirror holds."""
    if last is None or now is None:
        return False
    same = (last.inputs, last.ci, last.sha, last.row, last.tip, last.apart) == (
        now.inputs, now.ci, now.sha, now.row, now.tip, now.apart,
    )  # fmt: skip
    return same and now.ci == PENDING and now.built_at < last.until()


class Waits:
    """The last builds of the process and the pull requests that wait (module docstring). Every method takes one lock
    and is called on any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._built: OrderedDict[Key, Ground] = OrderedDict()
        self._waits: dict[Key, tuple[datetime, datetime]] = {}
        """Per pull request that waits: the reader's newest time of it the wait was judged at, and until when."""
        self._count = 0

    def built(self, key: Key, found: Ground | None) -> None:
        """Remember what the kept build of `key` stood on, or with None that nothing is known of it; its wait ends."""
        with self._lock:
            self._waits.pop(key, None)
            self._built.pop(key, None)
            if found is not None:
                self._built[key] = found
                if len(self._built) > KEPT_MAX:
                    gone, _ = self._built.popitem(last=False)
                    self._waits.pop(gone, None)

    def of(self, key: Key) -> Ground | None:
        with self._lock:
            return self._built.get(key)

    def wait(self, key: Key, read_at: datetime, until: datetime) -> None:
        """`key` waits until `until` while the reader's newest time of it stays `read_at`."""
        with self._lock:
            if key in self._built:
                self._waits[key] = (read_at, until)
                self._count += 1

    def waiting(self, now: datetime) -> dict[Key, datetime]:
        """Every pull request that still waits at `now`, with the reader's time its wait was judged at; a wait that
        ended is forgotten."""
        with self._lock:
            for key in [key for key, (_, until) in self._waits.items() if until <= now]:
                del self._waits[key]
            return {key: read_at for key, (read_at, _) in self._waits.items()}

    @property
    def count(self) -> int:
        """How often a pull request was left to wait since the start of the process or the last `clear`."""
        return self._count

    def clear(self) -> None:
        with self._lock:
            self._built.clear()
            self._waits.clear()
            self._count = 0


WAITS = Waits()
"""The memory of the hub process."""
