"""The pull request a Review 1 is for, named to the hub (ADR-4487, contracts/changes/REVIEW-1-PULL.md; rule E-76).

A `subagent.request` may name the pull request its child reviews (`pull_request: {repo, number}`). The hub decides which
agent program the reviewer runs (`agent_hub.agents.implementer`): the one of the session that pushed to this pull
request last. It never sees the parameters, so the registration names the pull request beside them as `review_pull`: its
opaque tags, as every link and involvement row names it (`agent_runner.orgs.pull_tags`), the current epoch's first. The
repository and the number stay sealed.

- `field(...)`: `review_pull` of a registration, only towards a hub that takes it (`hub_takes`, `limits.api` `HUB_API`
  or more); an older hub starts the reviewer by the task's own pushes, as without the parameter.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from agent_runner.orgs import pull_tags

TYPE = "subagent.request"
PARAM = "pull_request"
DATA = "review_pull"
HUB_API = 23
"""`limits.api` of a hub that takes `review_pull` in a registration."""


def hub_takes(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `review_pull` in a registration (`limits.api` `HUB_API` or more)."""
    found = None if desired is None else desired.get("limits")
    value = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(value, int) and not isinstance(value, bool) and value >= HUB_API


async def field(
    conn: AsyncConnection[Any],
    op_type: str,
    params: Mapping[str, Any],
    *,
    storage_key: bytes,
    wg_id: str,
    epoch: int,
    workgroup_key: bytes,
    enabled: bool,
) -> dict[str, Any]:
    """The registration's `review_pull` from the checked parameters, empty for every other registration; `epoch` and
    `workgroup_key` are the workgroup's current ones."""
    pull = params.get(PARAM)
    if not enabled or op_type != TYPE or not isinstance(pull, Mapping):
        return {}
    repo, number = str(pull["repo"]), int(pull["number"])
    current = pull_tags.named(epoch, workgroup_key, repo, number)
    others = await pull_tags.others(conn, storage_key, wg_id, epoch, repo=repo, number=number)
    return {DATA: {"tags": [current, *others]}}
