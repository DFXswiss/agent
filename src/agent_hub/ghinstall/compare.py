"""The installations of the mirror in comparison with the installation's read (ADR-2032 section 3.7, plan section 8
package S5: "the installation's repositories against the 300-second read").

The hub reads the repositories of its installation every 300 seconds anyway (`observed`); each complete answer is
compared here with what the deliveries made of the same installation (`hub.gh_installation_repo`), by GitHub's
repository ID, in one transaction of the job `ghinstall.pass` after its walk reached the newest delivery:

- `seeded`: the mirror holds no row of the installation, or does not know its set (`repos_known` false: a change of
  the selection, a `created` without a list, an installation that existed before the hook and so sent no `created`):
  the read's set is written as the installation's (`source` `read`) and compared from the next answer on. This is the
  plan's "one read of the installation's repositories at that event" for cap 19, taken from the read the hub makes
  anyway;
- `capped`: the read reached its bound (`github_access.MAX_INSTALLED`), so its set may hold more; not compared;
- `other_app`: the mirror holds the installation for another App; not compared;
- `equal`: the same repositories under the same names;
- else each difference is an item of a cause: `missing` (the read names a repository the mirror does not hold),
  `extra` (the mirror holds one the read does not name), `name` (both hold it under other names), `deleted` (the read
  answered for an installation the mirror holds deleted).

**Settling.** A delivery arrives seconds after the change it reports and the read is up to 300 seconds old, so a
difference of one comparison may only be a delivery on its way. An item counts as a difference only when the answer
before, at least `SETTLE_SECONDS` older, showed the same item: so a difference counts at the earliest at the second
read after it appeared, about 300 seconds later, and a transient difference of seconds never counts. Such a
comparison is `differs`; one whose items have not held yet is `settling`. Each item that holds is counted once in
`agent_hub_github_installation_differences_total{cause}` while it holds (it counts again only after it resolved and
came back); the clean day is a UTC day on which that figure rose by nothing while comparisons ran
(`agent_hub_github_installation_compared_total{outcome=~"equal|settling|differs"}` rose). The items of the answer
before are kept in memory per installation (a restart starts settling anew).

Statements of one comparison, every one by a primary key or the partial index `gh_installation_repo_held`: the try lock
of the walk (`walk.LOCK`: no comparison runs beside a walk of another process), the installation's row `FOR UPDATE`
(`STATE`), its held repositories (`HELD`, at most `github_access.MAX_INSTALLED` + 1 rows), and for a seed the row's
write (`SEED`), the removal of the held repositories the read does not name (`UNHELD`) and the read's set
(`walk.MEMBERS`), each at most `walk.BATCH` repositories per statement.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from agent_hub.db.pool import transaction
from agent_hub.ghinstall import facts, walk
from agent_hub.ghinstall.figures import FIGURES
from agent_hub.ghinstall.observed import MAX_KEYS, OBSERVED, Observation
from agent_hub.github_access import MAX_INSTALLED

LOG = logging.getLogger("agent_hub.ghinstall")
SETTLE_SECONDS = 120.0
"""How much older the answer before must be that showed the same item, for the item to count as a difference."""

STATE = "SELECT app_id, repos_known, deleted FROM hub.gh_installation WHERE id = %s FOR UPDATE"
HELD = (
    "SELECT repository_id, full_name FROM hub.gh_installation_repo WHERE installation_id = %s AND NOT removed"
    " ORDER BY repository_id LIMIT %s"
)
SEED = (
    "INSERT INTO hub.gh_installation (id, app_id, permissions, events, repos_known, as_of, written_at, source)"
    " VALUES (%s, %s, '{}', '{}', true, %s, %s, 'read')"
    " ON CONFLICT (id) DO UPDATE SET repos_known = true, unknown_reason = NULL"
)
"""The read's seed of an installation (module docstring): a new row of the read, or the set of a held row known
again; a held row keeps what its deliveries said of the installation and who wrote that (`seq`, `source`)."""
UNHELD = (
    "UPDATE hub.gh_installation_repo SET removed = true, seq = NULL, written_at = %s, source = 'read'"
    " WHERE installation_id = %s AND repository_id = ANY(%s) AND NOT removed"
)
STATEMENTS = (STATE, HELD, SEED, UNHELD)


@dataclass(frozen=True)
class Before:
    """The items of an installation's answer before (module docstring): when it answered, its items, and those
    already counted that still hold."""

    at: datetime
    items: frozenset[tuple[str, int]]
    counted: frozenset[tuple[str, int]]


class Settling:
    """The items of the answer before, per App and installation (module docstring); at most `observed.MAX_KEYS`."""

    def __init__(self) -> None:
        self._before: dict[tuple[int, int], Before] = {}

    def judge(
        self, key: tuple[int, int], at: datetime, items: frozenset[tuple[str, int]]
    ) -> tuple[str, Counter[str], Counter[str]]:
        """The outcome of a comparison of `items` at `at`, the causes it counts for the first time and those that hold
        (module docstring). An answer less than `SETTLE_SECONDS` after the one before (the provider's read answers
        each scope that asks) keeps the one before as the reference and counts nothing new: only what held already
        still holds, when the new answer shows it too."""
        before = self._before.pop(key, None)
        empty: frozenset[tuple[str, int]] = frozenset()
        if before is None:
            held, new, kept = empty, empty, Before(at, items, empty)
        elif (at - before.at).total_seconds() >= SETTLE_SECONDS:
            held = items & before.items
            new = held - before.counted
            kept = Before(at, items, held)
        else:
            held, new = items & before.counted, empty
            kept = Before(before.at, before.items, held)
        self._before[key] = kept
        while len(self._before) > MAX_KEYS:
            self._before.pop(next(iter(self._before)))
        outcome = "equal" if not items else ("differs" if held else "settling")
        return outcome, Counter(cause for cause, _ in new), Counter(cause for cause, _ in held)

    def forget(self, key: tuple[int, int]) -> None:
        """An answer that was not compared (seeded, capped, another App): the next one starts settling anew."""
        self._before.pop(key, None)


SETTLING = Settling()
"""The one state of the hub process."""


def items(seen: Observation, held: dict[int, str], deleted: bool) -> frozenset[tuple[str, int]]:
    """The differences of an answer from the mirror's held set, as `(cause, repository ID)`."""
    read = dict(seen.repositories)
    found = {("missing", repo_id) for repo_id in read.keys() - held.keys()}
    found |= {("extra", repo_id) for repo_id in held.keys() - read.keys()}
    found |= {("name", repo_id) for repo_id in read.keys() & held.keys() if read[repo_id] != held[repo_id]}
    if deleted:
        found.add(("deleted", seen.installation_id))
    return frozenset(found)


def _seed(connection: Any, seen: Observation, held: dict[int, str], now: datetime) -> None:
    """Write the read's set as the installation's (module docstring)."""
    connection.execute(SEED, (seen.installation_id, seen.app_id, seen.at, now))
    read = dict(seen.repositories)
    gone = sorted(held.keys() - read.keys())
    for start in range(0, len(gone), walk.BATCH):
        connection.execute(UNHELD, (now, seen.installation_id, gone[start : start + walk.BATCH]))
    changed = [facts.Repo(repo_id, name) for repo_id, name in seen.repositories if held.get(repo_id) != name]
    walk.members(connection, seen.installation_id, changed, removed=False, seq=None, at=now)


def compare_one(connection: Any, seen: Observation, now: datetime) -> str | None:
    """Compare one answer of the read in the caller's transaction (module docstring); its outcome, None while another
    process walks or compares (the answer is then kept for the next pass)."""
    if not connection.execute(walk.LOCK).fetchone()[0]:
        return None
    key = (seen.app_id, seen.installation_id)
    if seen.capped:
        SETTLING.forget(key)
        FIGURES.compared(key, "capped", Counter(), Counter())
        return "capped"
    row = connection.execute(STATE, (seen.installation_id,)).fetchone()
    if row is not None and int(row[0]) != seen.app_id:
        SETTLING.forget(key)
        FIGURES.compared(key, "other_app", Counter(), Counter())
        return "other_app"
    rows = connection.execute(HELD, (seen.installation_id, MAX_INSTALLED + 1)).fetchall()
    held = {int(found[0]): str(found[1]) for found in rows}
    if row is None or not row[1]:
        _seed(connection, seen, held, now)
        SETTLING.forget(key)
        FIGURES.compared(key, "seeded", Counter(), Counter())
        return "seeded"
    outcome, new, holding = SETTLING.judge(key, seen.at, items(seen, held, bool(row[2])))
    FIGURES.compared(key, outcome, new, holding)
    return outcome


def drain(context: Any, clock: Callable[[], datetime] | None = None) -> int:
    """Compare every answer not compared yet, one transaction each; the answers compared. One that another process's
    lock or a failure kept from its comparison is kept for the next pass (a failure is counted and logged)."""
    now_of = clock or context.clock
    compared = 0
    for seen in OBSERVED.take():
        try:
            with transaction(context.pool) as connection:
                outcome = compare_one(connection, seen, now_of())
        except Exception as exc:  # counted and logged; the answer waits for the next pass, the next one is compared
            LOG.warning("ghinstall.compare installation=%d failed (%s)", seen.installation_id, type(exc).__name__)
            FIGURES.failed("compare")
            outcome = None
        if outcome is None:
            OBSERVED.put_back(seen)
        else:
            compared += 1
    return compared
