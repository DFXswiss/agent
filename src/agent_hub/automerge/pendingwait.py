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
- the newest change is a step of a check: a check of the head was written at exactly the time of that change
  (`Scene.stepped`). The trigger gives the pull request the time of the check's row, and every other writer a time of
  its own, so an act of a person on the page or a push to the base that moves `changed_at` alone is built at once. A
  check the reader wrote once more since, unchanged, has lost that time: then the build runs as before;
- nothing but checks changed since the last build of this process was taken, by three witnesses that are each the same
  as then (`Ground`): the reader's row of the pull request without the columns its own trigger leaves out
  (`ROW_APART`: the head, the base, the draft, the title, the labels, GitHub's time of the newest change, the merge
  state, the review columns, the comments), the mirror's rows of the pull request, its comments, reviews, review
  threads, draft events and head (`mirrored.Mirrored.apart`), and the reader's tip of the base branch
  (`hub.core_branch.head_sha`); and the build would take the same from the hub's own tables and switches
  (`hubfacts._inputs`);
- something is still to come that a later build would read: a check run or a status of the head has not ended, other
  than the verdict on the heavy runs and the hub's own statuses (`Scene.running`);
- what the flow waits for did not just happen: the light checks of the head did not all end since the last build
  (`Scene.light`; where the hub cannot name them, no check ended), and no check, run or suite failed since
  (`Scene.failed`);
- nothing waits for these facts now (`hubfacts._AT_ONCE`): no live merge request, no ordered and unwritten Ready, no act
  of a person since the last build, and it is not the release pull request;
- it was not asked for once more (`agent_hub.pulls.told`), and its last build neither failed nor left a fact unread;
- the last build was taken less than `WAIT_S` ago.

It is then left out of the due pull requests until `WAIT_S` after that build, but only while the reader's newest time
of it is the one this was judged at (`hubfacts._WAITS`): every further change that moves this time makes it due at once,
and it is judged again, which asks the hub's own database alone. So a review, a comment, a Ready, a new head or a push
to the base is built as before, and the steps of the checks cost one build per `WAIT_S` instead of one each. The build
follows `WAIT_S` after the last one plus the time of the queue and of the build itself.

**Which decisions ask for current facts.** The merge, the Ready and the order of a review take kept facts only while
they were built after the reader's newest change of the pull request (`hubfacts.current`: `changed_at` not after
`source_read_at`). A pull request that waits here has facts older than that change, so none of the three is decided on
them: each waits for the build. Other paths read the kept facts of exactly the head whatever their age, and did before
this rule: the start of the light checks (`agent_hub.prflow.start.kept`), the choice of its workflows
(`agent_hub.prflow.live._kept_runs`) and whether the light checks ran (`agent_hub.coordinator.store`, `light_ran`).
Those may see facts older by up to `WAIT_S` plus the queue and the build.

**What the hub shows meanwhile.** The conditions of the merge on the page, the state of single checks and of the light
checks as the facts name them, and a waiting reason taken from the facts follow a check's step by up to `WAIT_S` plus
the queue and the build. The check rows, the CI state and the counts of the reader's row follow every step as before:
what writes and announces them does not know this module, which only `hubfacts` imports.

**The accepted exception** (ADR-2939, 2027-01-02) to the rule that every event reaches the user in under one second
(KONZEPT E-105) is exactly this: while checks of the head run, the merge conditions derived from the facts may be up to
`WAIT_S` older than the newest step of a check. A longer wait, a wait after the checks ended and a later check row are
no part of it. The queue and the build take the time they took before.

**Limits.** A run is a light one only once the hub knows its workflow. Which running checks the facts leave out, only a
build knows: a decision that becomes possible while nothing but such checks runs follows by up to `WAIT_S`. A change whose time is not later than the reader's newest time
ends no running wait; the next step or the end of the wait takes it up. A change that moves `changed_at` alone and is
followed by a step of a check before the job takes the pull request shows as that step; an act of a person, a Ready and
a move of the base are seen all the same.

**Whatever is not known builds.** The memory is the process's, as `unchanged.UNCHANGED`: after a restart, for a pull
request the mirror does not hold or whose lists it is not sure of, for a base without a tip, and with the mirror's
switches off, every change is built at once as before. No key of it decides anything but the time of a build and from
when its lateness counts (`hubfacts.waiting`).
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.automerge import mirrored
from agent_hub.automerge.rules import checks
from agent_hub.coordinator import light as platform_light
from agent_hub.deliveryledger import ledger
from agent_hub.pulls import derive

WAIT_S = mirrored.PROVEN_S + int(ledger.PASS_SECONDS)
"""The least time between two builds of a pull request of which only checks change while they run: after it the
ledger has looked `mirrored.PROVEN_S` beyond every change up to one of its passes (`ledger.PASS_SECONDS`) after the
last build, so the mirror can prove the later build whole (`mirrored._reached`) where no further step came in between.
It is also the bound of the accepted exception (module docstring): a larger value needs a new decision of the owner.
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


def _words(values: Iterable[str]) -> str:
    """Constants of this code base as the words of an SQL `IN`."""
    return ", ".join("'" + value.replace("'", "''") + "'" for value in sorted(values))


_LIGHT = " OR ".join(
    [
        f"(k.kind = 'check_run' AND lower(r.full_name) = {_words([repo])} AND k.workflow IN ({_words(names)}))"
        for repo, names in sorted(platform_light.RUNS.items())
    ]
    + [
        f"(k.kind = 'status' AND lower(r.full_name) = {_words([repo])}"
        f" AND k.name IN ({_words([platform_light.STATUS, *(f'agent/{name}' for name in names)])}))"
        for repo, names in sorted(platform_light.PLATFORM.items())
    ]
)
"""Whether the check `k` is a light check of the repository `r`: a run of one of its light workflows (`light.RUNS`), or
one of the statuses of the light checks the platform runs itself and the one over them (`light.PLATFORM`)."""
_ROLLED = f"k.kind IN ({_words(derive.ROLLUP_KINDS)})"
_UNNAMED = f"lower(r.full_name) NOT IN ({_words([*platform_light.RUNS, *platform_light.PLATFORM])})"
"""Whether the hub knows no name of the light checks of the repository `r`: any check that ends there may be the one the
flow waits for, so each of them counts as the end of the light checks (`Scene.light`)."""
_RUN = "k.kind || ' ' || k.github_id || ' ' || k.conclusion"
"""One ended run of a check: a run that began anew has another ID."""
SCENE = (
    "SELECT p.ci, p.head_sha, md5((to_jsonb(p) - %(apart)s::text[])::text),"
    " (SELECT b.head_sha FROM hub.core_branch b WHERE b.repo_id = p.repo_id AND b.name = p.base"
    " AND b.unlisted_at IS NULL), {awaited}, c.stepped, c.running, c.light, c.failed"
    " FROM hub.core_pull p JOIN hub.core_repo r ON r.id = p.repo_id"
    " LEFT JOIN hub.core_pull_facts f ON f.repo_id = p.repo_id AND f.number = p.number"
    " CROSS JOIN LATERAL (SELECT"
    f" coalesce(bool_or(k.read_at = p.changed_at AND k.name NOT IN ({_words(derive.HUB_STATUSES)})), false) AS stepped,"
    f" coalesce(bool_or({_ROLLED} AND k.conclusion IS NULL"
    f" AND k.name NOT IN ({_words([checks.HEAVY_ROWS, *derive.HUB_STATUSES])})), false) AS running,"
    f" CASE WHEN NOT coalesce(bool_or(({_LIGHT}) AND k.conclusion IS NULL), false)"
    f" THEN md5(string_agg({_RUN}, ',' ORDER BY k.id) FILTER (WHERE {_LIGHT} OR ({_UNNAMED} AND {_ROLLED}"
    f" AND k.name NOT IN ({_words(derive.HUB_STATUSES)})))) END AS light,"
    f" md5(string_agg({_RUN}, ',' ORDER BY k.id) FILTER (WHERE k.conclusion IN ({_words(derive.FAILURE)}))) AS failed"
    " FROM hub.core_check k WHERE k.repo_id = p.repo_id AND k.head_sha = p.head_sha) c"
    " WHERE p.repo_id = %(repo)s AND p.number = %(number)s"
)
"""The reader's row of one pull request as the rule reads it, by its key (`scene`): the CI state, the head, the row
without `ROW_APART` hashed, the reader's tip of its base branch by that table's key, whether something waits for its
facts now (`{awaited}`: `hubfacts._AT_ONCE`, which names `p`, `r` and `f`), and what the checks of its head say, read by
their index on the head (`Scene`)."""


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
    """Something waits for the facts now: a live merge request, an ordered Ready, an act of a person or the release
    (`hubfacts._AT_ONCE`)."""
    stepped: bool = True
    """The newest change of the pull request is a step of a check: one of the head was written at that very time."""
    running: bool = True
    """A check of the head has not ended, other than the verdict on the heavy runs (`checks.HEAVY_ROWS`) and the hub's
    own statuses."""
    light: str | None = None
    """The ended runs of the light checks of the head, hashed; None while one of them runs or none is known. In a
    repository whose light checks the hub cannot name, every ended check of the head (`_UNNAMED`)."""
    failed: str | None = None
    """The failed checks, runs and suites of the head, hashed; None without any."""

    @property
    def steps_only(self) -> bool:
        """Whether the pull request may wait by its own rows: the newest change is a step of a check, others still run,
        and nothing waits for its facts."""
        return self.stepped and self.running and not self.awaited


def scene(connection: Any, statement: str, repo_id: UUID, number: int) -> Scene | None:
    """The `Scene` of a pull request by `statement` (`SCENE` with its `{awaited}` filled in), None without a row."""
    row = connection.execute(statement, {"apart": list(ROW_APART), "repo": repo_id, "number": number}).fetchone()
    if row is None:
        return None
    tip, light, failed = (None if value is None else str(value) for value in (row[3], row[7], row[8]))
    return Scene(
        str(row[0]), str(row[1]), str(row[2]), tip, row[4] is True, row[5] is True, row[6] is True, light, failed
    )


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
    """When the job took the pull request (`hubfacts._Job.at`). After a build that is the time of its facts
    (`hub.core_pull_facts.built_at`); after a renewal the facts carry the older time the ledger proves them for
    (`unchanged.renew`), and the wait counts from the take all the same."""
    light: str | None = None
    """`Scene.light` then."""
    failed: str | None = None
    """`Scene.failed` then."""

    def until(self) -> datetime:
        """From when on a change of the checks alone is built again."""
        return self.built_at + timedelta(seconds=WAIT_S)


def ground(inputs: str, found: Scene | None, held: object, at: datetime) -> Ground | None:
    """The `Ground` of a build taken at `at` with the reader's row `found` and the mirror's rows `held`; None where one
    of the witnesses says nothing: no row, no tip of the base, no mirror, or lists the mirror is not sure of."""
    if found is None or found.tip is None or not isinstance(held, mirrored.Mirrored) or not held.apart:
        return None
    return Ground(inputs, found.ci, found.sha, found.row, found.tip, held.apart, at, found.light, found.failed)


def only_checks(last: Ground | None, now: Ground | None) -> bool:
    """Whether nothing but checks changed between the build of `last` and a build that would be taken as `now`, checks
    of the head were pending both times, both name the head the mirror holds, and since then neither the light checks
    all ended nor a check failed."""
    if last is None or now is None:
        return False
    same = (last.inputs, last.ci, last.sha, last.row, last.tip, last.apart) == (
        now.inputs, now.ci, now.sha, now.row, now.tip, now.apart,
    )  # fmt: skip
    news = now.light not in (None, last.light) or now.failed not in (None, last.failed)
    return same and not news and now.ci == PENDING and now.built_at < last.until()


class Waits:
    """The last builds of the process and the pull requests that wait (module docstring). Every method takes one lock
    and is called on any thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._built: OrderedDict[Key, Ground] = OrderedDict()
        self._waits: dict[Key, tuple[datetime, datetime]] = {}
        """Per pull request that waits or waited since its last build: the reader's newest time of it the wait was
        judged at, and until when. Only keys of `_built`, so it is bounded as that is."""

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

    def waiting(self, now: datetime) -> dict[Key, datetime]:
        """Every pull request that still waits at `now`, with the reader's time its wait was judged at."""
        with self._lock:
            return {key: read_at for key, (read_at, until) in self._waits.items() if until > now}

    def until(self, key: Key, read_at: datetime) -> datetime | None:
        """Until when `key` waits or waited since its last build, for the reader's newest time `read_at` of it; None
        where it did not, or where a later change was not judged yet. Known until its next build, so the lateness of
        that build counts from here (`hubfacts.waiting`, `hubfacts._since`)."""
        with self._lock:
            judged, until = self._waits.get(key, (None, None))
            return until if judged == read_at else None

    def clear(self) -> None:
        with self._lock:
            self._built.clear()
            self._waits.clear()


WAITS = Waits()
"""The memory of the hub process."""
