"""Whether a pull request still has the base its earlier head was reviewed against (ADR-3099).

A review reads the diff against the base. A pull request reviewed against another feature branch and then moved to
`develop` holds that branch's code in its diff, which no review of it read. So the reduced review of a conflict
resolution needs the proof that the base did not change since the reviewed head came (`held`), read from what GitHub
sent (the mirror, `hub.gh_*`, and the stored deliveries, `hub.github_delivery_raw`, which are never deleted):

- the delivery that brought the reviewed head (`opened` with that head, else `synchronize` to it, the earliest one)
  names the present base: a change GitHub reported with no delivery of its own shows there as well;
- since that delivery no `edited` event names a previous base: a pull request moved away and back is not proved;
- the mirror's row names the present head and base and has no open reason, so it holds what came before that head.

The proof starts with the head and not with its record, so a review that began before a change of the base and was
recorded after it proves nothing. A fact that is missing or cannot be read is no proof: the review is the full one.
Nothing is written, and GitHub is not asked.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from typing import Any
from uuid import UUID

import psycopg

HELD = (
    "SELECT x.sha, w.body, EXISTS (SELECT 1 FROM hub.gh_pull_event b WHERE b.pull_id = g.id AND b.action = 'edited'"
    " AND b.detail IS NOT NULL AND b.at >= e.at)"
    " FROM hub.core_repo r JOIN hub.gh_pull g ON g.repository_id = r.github_id AND g.number = %(number)s"
    " AND g.owner = split_part(lower(r.full_name), '/', 1) CROSS JOIN unnest(%(heads)s::text[]) AS x(sha)"
    " JOIN hub.gh_pull_event e ON e.pull_id = g.id AND e.owner = g.owner"
    " AND (e.action = 'opened' OR (e.action = 'synchronize' AND e.detail = x.sha))"
    " JOIN hub.github_delivery_raw w ON w.seq = e.seq"
    " WHERE r.id = %(repo)s AND g.head_sha = %(head)s AND g.base_ref = %(base)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = 'pull' AND s.object_id = g.id"
    " AND s.owner = g.owner AND s.closed_at IS NULL)"
    " ORDER BY e.at, e.seq"
)
"""The deliveries that may have brought each head, the earliest first, each with whether the base changed since: the
pull request by its unique key, its events by `gh_pull_event_once`, each delivery by its key."""


def held(
    connection: psycopg.Connection[Any], repo_id: UUID, number: int, heads: Collection[str], *, head: str, base: str
) -> frozenset[str]:
    """The heads of `heads` the pull request had with its present base, unchanged since (module docstring); `head` and
    `base` are the present ones the reader holds."""
    if not heads:
        return frozenset()
    values = {"repo": repo_id, "number": number, "head": head, "base": base, "heads": sorted(heads)}
    found: dict[str, bool] = {}
    for sha, body, moved in connection.execute(HELD, values).fetchall():
        named = _named(bytes(body))
        if sha not in found and (named is None or named[0] == sha):
            found[sha] = named is not None and named[1] == base and not moved
    return frozenset(sha for sha, proved in found.items() if proved)


def _named(body: bytes) -> tuple[object, object] | None:
    """The head and the base a delivery's pull request names; None for a body out of form."""
    try:
        pull = json.loads(body)["pull_request"]
        return pull["head"]["sha"], pull["base"]["ref"]
    except (ValueError, KeyError, TypeError):
        return None
