"""The opaque tags of one pull request under the older and newer key epochs of a workgroup
(contracts/changes/PR-LINK-SAME.md, ADR-650).

The hub never learns the repository and the number of a pull request outside the core repositories: it knows the tag
`crypto.context.pr_link_tag` under a key of the workgroup, another one in every key epoch. What names a pull request to
the hub names the current tag and the ones of `others`, so the hub finds rows stored before a rotation: the
registrations of links and involvement (`agent_runner.contexts.prlinks.aliases`) and the pull request a Review 1 is for
(`agent_runner.operations.review_pull`).
"""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from agent_runner.crypto import context as crypto
from agent_runner.orgs.keys import load_scope_key

OTHERS_MAX = 64
"""The other epochs named at most (`aliases` of the request, `pr_link_aliases` of contracts/api/objects.json): the
newest ones."""
_OTHER_EPOCHS = (
    "SELECT epoch FROM runner.scope_key WHERE scope = 'wg' AND scope_id = %s AND epoch <> %s ORDER BY epoch DESC"
    f" LIMIT {OTHERS_MAX:d}"
)


def named(epoch: int, workgroup_key: bytes, repo: str, number: int) -> dict[str, object]:
    """The epoch and the tag of the pull request under `workgroup_key`, the workgroup's key of `epoch`."""
    return {"epoch": epoch, "tag": crypto.pr_link_tag(crypto.pr_link_key(workgroup_key), repo, number)}


async def others(
    conn: AsyncConnection[Any], storage_key: bytes, wg_id: str, epoch: int, *, repo: str, number: int
) -> list[dict[str, object]]:
    """The tag of the pull request under every other epoch than `epoch` of the workgroup this device holds a key of,
    newest first, at most `OTHERS_MAX`."""
    found: list[dict[str, object]] = []
    cur = await conn.execute(_OTHER_EPOCHS, (wg_id, epoch))
    for (other,) in await cur.fetchall():
        key = await load_scope_key(conn, storage_key, "wg", wg_id, int(other))
        if key is not None:
            found.append(named(int(other), key, repo, number))
    return found
