"""What holds auto-merge of a link whose `auto_merge` cannot say it (contracts/changes/PR-LINK-HELD.md, ADR-695,
addendum of 2027-01-02): the field `auto_merge_held` of a link's answer.

`store.view` shows neither a state nor a reason for a link nothing wants any more, so a pull request that a setting
`off` held said nothing of who set it. Beside that unchanged view stands, by the first rule that applies (`held_of`):

1. `off` - a link of the pull request is set `off`, this one or another one (`store.PULL_OFF`): whose link it is
   (`link`: `own`, `other` of the same workgroup, `other_workgroup`), who set it (`by`), when (`at`) and whether that
   person did it or a session acting for them (`via`, null for a setting of before the column). `task_id` is the task
   of that link, null for one of another workgroup, of which a reader learns no ID.
2. `task_closed` - the link's task is closed, since `at`.
3. `rules_release` - the head waits for the release of its rules documents (ADR-4767): `head_sha`, so that a client can
   name the command with the exact head.

1 and 2 carry `reason`, the last reason the hub stored while it still decided the link, null without one or where it is
the stop of an older head. A link that ended, is merged, or whose order is open has none of them: its view says what it
is. Any other wait says its reason in the view.

The job `contexts.link_states` stores the field with the rest of a row (KONZEPT E-101). It alone reads who set an `off`
and since when a task is closed: a request that stores a row asks `shown` without `read_holders`, which runs
neither statement, keeps what the row said where that still holds, and leaves the rest to the pass it wakes
(`linkstates`, "A change of a request"). The field decides nothing: a merge reads `store.PULL_OFF` and its siblings.

**Who reads the person** (`for_reader`): whose `off` another workgroup's link has, a member learns as the person and the
time, like every member's name. A support person reads a released workgroup without being a member (ADR-096) and learns
only that another workgroup's link holds it, and when: `by` is null there.

**Which `off`** (`_HOLDERS`): several links may hold one pull request. The own one is named first, then the newest
of the same workgroup, which the person who reads it can take back, then any one of another workgroup. The rows are
found by exactly the searches that hold the merge (`merging.requests.off_rows`, `LINKS_OFF_ROWS`), only for the links
that show `off`."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.automerge import rulesrelease, store
from agent_hub.crypto.encoding import format_time
from agent_hub.merging import requests as merge_requests
from agent_hub.orgs import rights

Connection = psycopg.Connection[Any]
Place = tuple[int, str]
"""A link of the workgroup: `(epoch, tag)`."""
Held = dict[str, Any]
FIELD = "auto_merge_held"
ELSEWHERE = "other_workgroup"

_ROWS = (
    store.CORE_PULL.format(link="l")
    + " CROSS JOIN LATERAL ("
    + merge_requests.off_rows("q", "mp.repo_id", "mp.number")
    + " UNION ALL SELECT y.* FROM "
    + store.OUTSIDE_PULLS.format(link="l")
    + f" CROSS JOIN LATERAL ({merge_requests.LINKS_OFF_ROWS}) y) r(wg_id, epoch, tag)"
)
"""The links `r` set `off` that hold the pull request of the link `l`."""
_HOLDERS = (
    "SELECT l.epoch, l.tag, CASE WHEN os.wg_id IS NOT NULL THEN 'own' WHEN s.wg_id IS NOT NULL THEN 'other'"
    " ELSE 'other_workgroup' END, hs.set_by, hs.set_at, hs.set_via,"
    " CASE WHEN hs.wg_id = l.wg_id THEN hl.task_id END"
    " FROM unnest(%(epochs)s::int[], %(tags)s::text[]) k(epoch, tag)"
    " JOIN hub.pr_link l ON l.wg_id = %(wg)s AND l.epoch = k.epoch AND l.tag = k.tag"
    " LEFT JOIN hub.pr_link_auto_merge os ON os.wg_id = l.wg_id AND os.epoch = l.epoch AND os.tag = l.tag"
    " AND os.setting = 'off'"
    f" LEFT JOIN LATERAL (SELECT r.wg_id, r.epoch, r.tag FROM {_ROWS}"
    " JOIN hub.pr_link_auto_merge rs ON rs.wg_id = r.wg_id AND rs.epoch = r.epoch AND rs.tag = r.tag"
    " WHERE os.wg_id IS NULL AND r.wg_id = %(wg)s ORDER BY rs.set_at DESC, r.epoch DESC, r.tag LIMIT 1) s ON true"
    f" LEFT JOIN LATERAL (SELECT r.wg_id, r.epoch, r.tag FROM {_ROWS}"
    " WHERE os.wg_id IS NULL AND s.wg_id IS NULL LIMIT 1) o ON true"
    " JOIN hub.pr_link_auto_merge hs ON hs.wg_id = COALESCE(os.wg_id, s.wg_id, o.wg_id)"
    " AND hs.epoch = COALESCE(os.epoch, s.epoch, o.epoch) AND hs.tag = COALESCE(os.tag, s.tag, o.tag)"
    " AND hs.setting = 'off'"
    " JOIN hub.pr_link hl ON hl.wg_id = hs.wg_id AND hl.epoch = hs.epoch AND hl.tag = hs.tag"
)
"""The `off` that holds each of the links, one row each (module docstring, "Which `off`"). Each search runs only where
the one before found none, and the one over every workgroup ends at its first row: some pull requests have hundreds of
links set `off`, and reading all of them for the newest took over a second on a cold database
(`test_opt_out_timing.py`). It runs after `store.links`, which turned the compilation of such a statement off for the
transaction (`store.NO_JIT`)."""
_CLOSED = "SELECT t.id, t.closed_at FROM hub.task t WHERE t.id = ANY(%s)"


def _kind(link: store.Link, view: dict[str, Any]) -> str | None:
    """The rule of the module docstring that applies to the link, whose view is `view`."""
    if view["state"] is None and not link.ended:
        return "off" if link.setting == store.OFF else "task_closed"
    if view["state"] == store.WAITING and view["reason"] == rulesrelease.RELEASE:
        return rulesrelease.RELEASE
    return None


def _last(link: store.Link) -> str | None:
    """The last reason the hub stored of the link, None for the stop of an older head (`store.Link.lapsed`)."""
    return None if link.state is None or link.lapsed else link.state.reason


def held_of(
    link: store.Link,
    view: dict[str, Any],
    holders: dict[Place, tuple[Any, ...]],
    closed: dict[UUID, Any],
) -> Held | None:
    """What holds the link (module docstring), None where its view says it. `holders` and `closed` hold what was read
    for the links of each rule; None as well for a link whose row another transaction changed since."""
    kind = _kind(link, view)
    if kind == rulesrelease.RELEASE:
        head = None if link.state is None else link.state.head_sha
        return None if head is None else {"kind": kind, "head_sha": head}
    if kind == "off" and (link.epoch, link.tag) in holders:
        whose, by, at, via, task = holders[link.epoch, link.tag]
        return {
            "kind": kind,
            "link": whose,
            "by": str(by),
            "at": format_time(at),
            "via": via,
            "task_id": None if task is None else str(task),
            "reason": _last(link),
        }
    if kind == "task_closed" and closed.get(link.task_id) is not None:
        return {"kind": kind, "at": format_time(closed[link.task_id]), "reason": _last(link)}
    return None


def shown(
    connection: Connection, wg: UUID, keys: Iterable[Place], *, read_holders: bool = True
) -> dict[Place, dict[str, Any]]:
    """`auto_merge` of each link `(epoch, tag)` of the workgroup that exists, and `auto_merge_held` where something
    holds it that `auto_merge` does not say: the statement of `store.views`, and one more for the links set `off` and
    one for those of a closed task, only where there are any. Without `read_holders` (a request) neither of these two
    runs, and only the head that waits for a release is named, which the links' own statement says."""
    found = store.links(connection, ((str(wg), epoch, tag) for epoch, tag in keys))
    views = {(epoch, tag): (link, store.view(link)) for (_wg, epoch, tag), link in found.items()}
    kinds = {place: _kind(link, view) if read_holders else None for place, (link, view) in views.items()}
    off = [place for place, kind in kinds.items() if kind == "off"]
    holders: dict[Place, tuple[Any, ...]] = {}
    if off:
        asked = {"wg": wg, "epochs": [epoch for epoch, _tag in off], "tags": [tag for _epoch, tag in off]}
        rows = connection.execute(_HOLDERS, asked).fetchall()
        holders = {(row[0], row[1]): tuple(row[2:]) for row in rows}
    tasks = {views[place][0].task_id for place, kind in kinds.items() if kind == "task_closed"}
    closed = dict(connection.execute(_CLOSED, (list(tasks),)).fetchall()) if tasks else {}
    answer: dict[Place, dict[str, Any]] = {}
    for place, (link, view) in views.items():
        held = held_of(link, view, holders, closed)
        answer[place] = {"auto_merge": view, **({} if held is None else {FIELD: held})}
    return answer


def for_reader(connection: Connection, user: UUID, rows: Iterable[tuple[UUID, dict[str, Any]]]) -> None:
    """Take the person out of `auto_merge_held` of the answered links `rows`, each with its workgroup, where the `off`
    is another workgroup's and `user` reads the link's workgroup only under a support release (module docstring, "Who
    reads the person"). One statement, only where such an `off` is among the rows."""
    far = [(wg, row) for wg, row in rows if (row.get(FIELD) or {}).get("link") == ELSEWHERE]
    if not far:
        return
    own = rights.own_wgs(connection, user, list({wg for wg, _row in far}))
    for wg, row in far:
        if wg not in own:
            row[FIELD] = {**row[FIELD], "by": None}
