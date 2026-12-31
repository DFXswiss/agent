"""Why a session runs on its model access: the newest decision of the hub, as its reader may see it (KONZEPT E-73,
ADR-818 section 8; 03-api.md section 4.6).

`decision(connection, session, org, reader, platform)` is `subscriptions.decision` of `GET /v1/sessions/{session}`:
the newest row of the session in the decision log (`hub.access_decision`, written by `agent_hub.models.access.record`),
or null for a session the hub never decided for (one of a hub before ADR-818). Nothing is computed here: every figure
is the one the decision was made with and logged.

- `seq`, `trigger`, `decided_at`, `applied` (false: the session's runner does not obey access orders, so the order was
  recorded and is no placement, ADR-818 section 7), `kind` and `source` of the ordered access, `wait` and `reason`
  (why the session got no access or waits);
- `chosen`: the subscription of the organization the session was placed on (`source` `shared` or `file`), else null -
  also for an order on the owner's own subscription, which is then no candidate either (the candidates are the other
  subscriptions). An order of a session pinned to a further program's family on its organization's record (ADR-1882)
  is logged and reported the same; a row an earlier hub logged without `source`, with the record's ID in `chosen`, is
  reported as that subscription of the organization as well (`source` `shared`, `chosen` the record without a figure,
  named as every other one). The own subscription (`source` `own`,
  without a name) is a candidate only while the decision
  excluded it as refused (`blocked`) or needing a login (`token`), or - eligible, with its selection figure - when it
  competed with the organization's subscriptions and lost (`agent_hub.models.access.Reader.logged`);
- `most_free`: the session runs on the chosen one - it was eligible and the order has no wait -, it had a figure and
  no eligible candidate ranked before it: it had the most left for one more session of the subscriptions the session may
  use. False for a session that keeps the subscription it runs on while another one has become freer (ADR-818
  section 6: it is moved only when its access must change, no running work is interrupted), for a session that waits
  on a subscription that is used up or refuses its model (the one with the earliest release, not the freest), for a
  chosen one without a figure and without a chosen one. The hub says it, so no client compares figures (E-58);
- `in_flight`: the chosen one ranked first although an eligible one that is not close to its limit had more free quota:
  the sessions placed there that its reading does not show yet put it behind (ADR-818 section 4, amendment of
  2026-12-31; so did the penalty per placement before the amendment of 2026-12-16). Always false for a decision logged
  between the two amendments;
- `candidates`: every other subscription the decision looked at, the eligible ones first in the order of the choice
  (`agent_hub.models.access.order_key`: the rank descending, then those without a figure, then those close to their
  limit; at an equal place the fewest placements, then the key), then the excluded ones.

A subscription is `{source, provider, subscription_id | label, eligible, reason, free_percent, measured_at,
placements, rank, until}`: `provider` is its provider family as every list of subscriptions names it (ADR-1882 as
amended on 2026-12-27), also of one listed without a name, null for a record that no longer exists (the own
subscription has the family the session's program is pinned to, a token file is `PROVIDER`'s); `free_percent` is its
selection figure at the decision - the share left of its 5-hour window times the share left of its week, in percent and
unrounded (`agent_hub.models.access.product`, the tighter week of Fable for a Fable session, a window the reading
does not report whole; null only without a reading or when the reading reports neither the 5-hour
window nor the week) -, `measured_at` the time of the reading behind it, `placements` the sessions the hub had placed
on it that this reading does not show yet, `rank` what the choice compares: the figure shared with those sessions and one
more (`agent_hub.models.access.rank_of`), `reason` why it was excluded
(null: eligible) and `until` the release of a used-up one.

**What a reader may see by name** (ADR-703, ADR-788; ADR-081 section 6). The names are what the pages already show
the reader, never more: a further subscription carries its `subscription_id` when it is the reader's own record or the
one rule of the list shows it to the reader (`agent_hub.subscriptions.shared.usable_by`: the page "My subscriptions");
a token file, which only a decision of before 2026-12-27 names (ADR-538), carries its `label` when the reader is an
active member of the session's organization and the verified platform log grants the operator's subscriptions to that
organization or, for an admin's private organization while the switch `admin_private_accesses` is on, to an
organization it is served for (`shared.serving`). Any other subscription is listed without a name - its source, its
provider and its figures only - so the reader still sees how many there were and why the chosen one won. Never an
owner, a sealed name, a token or a credential.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.log.platform import PlatformState
from agent_hub.models.access import order_key
from agent_hub.orgs.logs import member_orgs
from agent_hub.subscription_kinds import BY_FAMILY, SUBSCRIPTIONS
from agent_hub.subscriptions.shared import serving, usable_by
from agent_hub.subscriptions.store import IS_SUBSCRIPTION, PROVIDER, provider_of

Connection = psycopg.Connection[Any]
SHARED = "shared"
FILE = "file"
SUBSCRIPTION = "subscription"
OWN = "own"
FILE_PREFIX = "operator:"
"""The key of a token file in the decision log (`agent_hub.models.access`): `operator:<label>`."""
LATEST = (
    "SELECT seq, trigger, kind, source, chosen, wait, reason, candidates, applied, decided_at"
    " FROM hub.access_decision WHERE session_id = %s ORDER BY seq DESC LIMIT 1"
)
UNPINNED = SUBSCRIPTIONS[0].family
"""The provider family of a session whose task names no program: the registry's first one."""
PINNED_FAMILY = (
    "SELECT COALESCE((SELECT sc.provider_family FROM hub.session_combination sc WHERE sc.session_id = s.id),"
    " (SELECT c.provider_family FROM hub.task_combination c WHERE c.task_id = s.task_id))"
    " FROM hub.session s WHERE s.id = %s"
)
"""The provider family of the session's program: its own combination before the task's; null without one."""
RECORDS = (
    "SELECT c.id::text, c.kind, c.owner_id = %s FROM hub.credential c"
    f" WHERE c.id = ANY(%s::uuid[]) AND {IS_SUBSCRIPTION}"
)
"""The subscriptions a decision looked at that still exist: the kind, which names the provider, and whether the reader
owns it. A record of another kind that has the ID of a deleted one now is not that subscription."""


@dataclass(frozen=True)
class Shown:
    """What the reader may see by name (module docstring): the further subscriptions by record ID, and whether the
    labels of the token files; and the provider family of every record looked at, which is named without its name too
    (`providers`, by record ID; none for a record that no longer exists)."""

    records: frozenset[str]
    files: bool
    providers: Mapping[str, str] = field(default_factory=dict)
    own: str = UNPINNED
    """The provider family of the owner's own subscription the decision looked at (`own_family`)."""

    def provider(self, key: str, source: str) -> str | None:
        """The provider family of a subscription (module docstring)."""
        if source == OWN:
            return self.own
        return self.providers.get(key) if source == SHARED else PROVIDER

    def named(self, key: str, source: str) -> dict[str, str]:
        """The name of a subscription for the reader, nothing for one the reader may not see by name."""
        if source == FILE:
            return {"label": key.removeprefix(FILE_PREFIX)} if self.files else {}
        return {"subscription_id": key} if key in self.records else {}


def own_family(connection: Connection, session: UUID) -> str:
    """The provider family of the own subscription a session can run on: the one its program is pinned to
    (`PINNED_FAMILY`), without such a pin the family of a session that names no program."""
    row = connection.execute(PINNED_FAMILY, (session,)).fetchone()
    return row[0] if row is not None and row[0] in BY_FAMILY else UNPINNED


def shown(
    connection: Connection,
    reader: UUID,
    org: UUID,
    platform: PlatformState | None,
    records: list[str],
    *,
    admin_on: bool = False,
    own_provider: str = UNPINNED,
) -> Shown:
    """What `reader` may see by name of the subscriptions a decision for a session of `org` looked at (`records`:
    the record IDs among them). The labels of the token files for a member of an organization whose operator's pool
    served the decision - for an admin's private organization also one it is served for (ADR-1907, `serving`; `admin_on`
    the switch `admin_private_accesses` of the request's configuration). `own_provider`: `own_family` of the session."""
    mine = {str(found.id) for found in member_orgs(connection, reader)}
    served = serving(connection, org, reader, on=admin_on) if str(org) in mine else []
    files = platform is not None and any(found in mine and platform.operator_subscribed(found) for found in served)
    found = connection.execute(RECORDS, (reader, records)).fetchall() if records else []
    own = {record for record, _kind, owned in found if owned}
    usable = {str(item.id) for item in usable_by(connection, reader, platform)} if records else set()
    providers = {record: provider_of(kind) for record, kind, _owned in found}
    return Shown(frozenset(own | (usable & set(records))), files, providers, own_provider)


def _candidate(item: Mapping[str, Any], names: Shown) -> dict[str, Any]:
    source = str(item["source"])
    return {
        "source": source,
        "provider": names.provider(str(item["key"]), source),
        **names.named(str(item["key"]), source),
        "eligible": bool(item["eligible"]),
        "reason": item["reason"],
        "free_percent": item["free"],
        "measured_at": item["measured_at"],
        "placements": int(item["placements"]),
        "rank": item["rank"],
        "until": item["until"],
    }


def _order(item: Mapping[str, Any]) -> tuple[int, int, float, float, str]:
    """Eligible before excluded; within each exactly the order of the choice (`access.order_key`, the one
    implementation) by the logged rank, whichever rule it was made with."""
    rank = item["rank"]
    chosen = order_key(
        None if rank is None else float(rank), int(item["placements"]), str(item["key"]), close=_close(item)
    )
    return (0 if item["eligible"] else 1, *chosen)


def _close(item: Mapping[str, Any]) -> bool:
    """The decision ranked the candidate as close to its limit (`access.close_to_limit`); a decision logged before the
    amendment of 2026-12-31 knew no such rule."""
    return bool(item.get("close"))


def _freer(item: Mapping[str, Any], than: Mapping[str, Any]) -> bool:
    """An eligible candidate whose logged free figure is above the one of `than`, and that its limit did not put
    behind (`_close`)."""
    if not item["eligible"] or item["free"] is None or _close(item):
        return False
    return float(item["free"]) > float(than["free"])


def _unlisted(key: str, source: str) -> dict[str, Any]:
    """The chosen subscription of a decision whose log names no candidate for it (it was kept without a new look at
    the others): known by its key alone."""
    return {
        "key": key,
        "source": source,
        "eligible": True,
        "reason": None,
        "free": None,
        "measured_at": None,
        "placements": 0,
        "rank": None,
        "until": None,
    }


def decision(
    connection: Connection,
    session: UUID,
    org: UUID,
    reader: UUID,
    platform: PlatformState | None,
    *,
    admin_on: bool = False,
) -> dict[str, Any] | None:
    """`subscriptions.decision` of a session for `reader` (module docstring); None without a decision. `admin_on`: the
    switch `admin_private_accesses` of the request's configuration (`shown`)."""
    row = connection.execute(LATEST, (session,)).fetchone()
    if row is None:
        return None
    seq, trigger, kind, source, key, wait, reason, logged, applied, decided_at = row
    if source is None and kind == SUBSCRIPTION and key is not None:
        # the organization's record of a further program's family as an earlier hub logged it (module docstring)
        source = SHARED
    listed = [item for item in logged if isinstance(item, dict)]
    placed = key is not None and source in (SHARED, FILE)
    # an order on the owner's own subscription names no chosen one: the clients say that sentence themselves, and the
    # log does not list the own subscription then - only excluded, or when it competed and lost (`Reader.logged`)
    chosen = next((item for item in listed if placed and item["key"] == key), None)
    others = sorted((item for item in listed if item is not chosen), key=_order)
    if placed and chosen is None:
        chosen = _unlisted(str(key), str(source))
    looked_at = others if chosen is None else [chosen, *others]
    records = [str(item["key"]) for item in looked_at if item["source"] == SHARED]
    own_listed = any(item["source"] == OWN for item in looked_at)
    provider = own_family(connection, session) if own_listed else UNPINNED
    names = shown(connection, reader, org, platform, records, admin_on=admin_on, own_provider=provider)
    # the others are in the order of the choice: the chosen one had the most free quota when none of them is before it
    rival = next((item for item in others if item["eligible"]), None)
    # only of a subscription the session runs on: one it waits on is used up or refuses its model, not the freest
    runs_on = chosen if wait is None and chosen is not None and chosen["eligible"] else None
    most = runs_on is not None and runs_on["free"] is not None and (rival is None or _order(runs_on) <= _order(rival))
    # the starts in flight decided: it ranked first although another one had the higher figure
    flight = most and runs_on is not None and any(_freer(item, runs_on) for item in others)
    return {
        "seq": int(seq),
        "trigger": trigger,
        "decided_at": format_time(decided_at),
        "applied": bool(applied),
        "kind": kind,
        "source": source,
        "wait": wait,
        "reason": reason,
        "chosen": None if chosen is None else _candidate(chosen, names),
        "most_free": most,
        "in_flight": flight,
        "candidates": [_candidate(item, names) for item in others],
    }
