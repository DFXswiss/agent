"""Whether a pull request still has the base its earlier head was reviewed against (ADR-3099).

A review reads the diff against the base. A pull request reviewed against another feature branch and then moved to
`develop` holds that branch's code in its diff, which no review of it read. So the reduced review of a conflict
resolution needs the proof that the base did not change since the reviewed head came (`held`), read from what GitHub
sent (the mirror, `hub.gh_*`, and the stored deliveries, `hub.github_delivery_raw`, which are never deleted):

- the delivery that brought the reviewed head (`opened` with that head, else `synchronize` to it, the earliest one)
  names the present base: a change GitHub reported with no delivery of its own shows there as well;
- since that delivery no `edited` event names a previous base: a pull request moved away and back is not proved;
- since that delivery every push to the base followed the one before it without force
  (`hub.core_branch.linear_since`, `agent_hub.pulls.handoff.LINEAR`): a base rewritten under its own name is not proved,
  nor one whose pushes the hub does not follow;
- the newest of these pushes left the head the hub keeps for the base (`pushed_sha` and `head_sha`, both known and
  equal; the reader moves the second one without a push, `agent_hub.pulls.store.write_branch`): a push the reader saw
  and no delivery named is not proved;
- the mirror's row names the present head and base and has no open reason, so it holds what came before that head;
- the hub's comparison of that very review record with the present head (`hub.pull_record_comparison`, ADR-2930) ended
  with `own_change` and kept the tip of the base it read (`kept_base`): GitHub's own history, read after both heads,
  names no other base, forced push or deletion of the base in the whole life of the pull request
  (`agent_hub.pulls.review_carry`, `retargeted`). Any other answer, none, one of the other run's record and one stored
  before the hub kept `kept_base` are no proof.

The result names two commits of the base: the tip of the base the comparison read before that history (`kept_base`) and
the proved tip, the newest push. The job hands both to `agent a38 review-scope` (`--reviewed-base`, `--base-tip`), and
the command gives the reduced review only when the present base of the clone still holds them: whatever the hub knows
the base had since the reviewed head came lies in the proved tip, so a forced push off that tip the hub does not know
yet, late or lost, shows in the clone as a base without it. The kept tip holds everything the base had until GitHub's
history was read, so a base reset after that read lacks it as well, also when the hub got neither the push that brought
a commit nor the reset. A merge base would not do: two heads can have several, and GitHub names one.

A lost delivery: without the one that brought the head there is no proof. A lost push breaks the history at the next
push, and until then the tip disagrees with the reader's head or with the clone. A single lost `edited` is seen, since
the mirror's base, the reader's base or the `edited` of the way back then disagrees. Two missing deliveries that undo
each other - a base moved away and back again, or a commit pushed to the base and taken off it again - show in none of
these; GitHub's own history names them, so the comparison closes that gap (ADR-3099, "Consequences").

The proof starts with the head and not with its record, so a review that began before a change of the base and was
recorded after it proves nothing. A fact that is missing or cannot be read is no proof: the review is the full one.
Nothing is written, and GitHub is not asked.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

import psycopg

HELD = (
    "SELECT x.record, x.sha, w.body, y.kept_base, EXISTS (SELECT 1 FROM hub.gh_pull_event b WHERE b.pull_id = g.id"
    " AND b.action = 'edited' AND b.detail IS NOT NULL AND b.at >= e.at), (SELECT CASE"
    " WHEN c.pushed_sha = c.head_sha THEN c.pushed_sha WHEN c.pushed_sha <> c.head_sha THEN '' END"
    " FROM hub.core_branch c WHERE c.repo_id = r.id AND c.name = g.base_ref"
    " AND c.unlisted_at IS NULL AND c.linear_since <= e.at)"
    " FROM hub.core_repo r JOIN hub.gh_pull g ON g.repository_id = r.github_id AND g.number = %(number)s"
    " AND g.owner = split_part(lower(r.full_name), '/', 1) CROSS JOIN unnest(%(records)s::uuid[],"
    " %(heads)s::text[]) AS x(record, sha)"
    " JOIN hub.pull_record_comparison y ON y.record_id = x.record AND y.head_sha = %(head)s"
    " AND y.reviewed_head = x.sha AND y.reason = 'own_change' AND y.kept_base IS NOT NULL"
    " JOIN hub.gh_pull_event e ON e.pull_id = g.id AND e.owner = g.owner"
    " AND (e.action = 'opened' OR (e.action = 'synchronize' AND e.detail = x.sha))"
    " JOIN hub.github_delivery_raw w ON w.seq = e.seq"
    " WHERE r.id = %(repo)s AND g.head_sha = %(head)s AND g.base_ref = %(base)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.gh_sync_reason s WHERE s.kind = 'pull' AND s.object_id = g.id"
    " AND s.owner = g.owner AND s.closed_at IS NULL)"
    " ORDER BY e.at, e.seq"
)
"""The deliveries that may have brought the head of each record, the earliest first, each with the tip of the base the
comparison kept, whether the base changed since and the proved tip of the base (none without one, empty while only the
two heads the hub keeps differ): the pull request and the base branch by their unique keys, the events by
`gh_pull_event_once`, each delivery and each record's comparison with the present head by its primary key."""


def held(
    connection: psycopg.Connection[Any],
    repo_id: UUID,
    number: int,
    reviewed: Mapping[str, str],
    *,
    head: str,
    base: str,
) -> dict[str, tuple[str, str | None]]:
    """The records of `reviewed` (review record to the head it names) whose head the pull request had with its present
    base, unchanged since (module docstring), each with the tip of the base the comparison kept and the
    proved tip of the base; `head` and `base` are the present ones the reader holds. The tip is None while it alone is
    not proved: the hub's two heads of the base are known and differ, as for a moment after each push, so the head may
    not be named yet (`store.reviewed_of`)."""
    if not reviewed:
        return {}
    records = sorted(reviewed)
    heads = [reviewed[record] for record in records]
    values = {"repo": repo_id, "number": number, "head": head, "base": base, "records": records, "heads": heads}
    found: dict[str, tuple[str, str | None] | None] = {}
    for key, sha, body, started, moved, tip in connection.execute(HELD, values).fetchall():
        record, named = str(key), _named(bytes(body))
        if record not in found and (named is None or named[0] == sha):
            proved = named is not None and named[1] == base and not moved and tip is not None
            found[record] = (started, tip or None) if proved else None
    return {record: commits for record, commits in found.items() if commits is not None}


def _named(body: bytes) -> tuple[object, object] | None:
    """The head and the base a delivery's pull request names; None for a body out of form."""
    try:
        pull = json.loads(body)["pull_request"]
        return pull["head"]["sha"], pull["base"]["ref"]
    except (ValueError, KeyError, TypeError):
        return None
