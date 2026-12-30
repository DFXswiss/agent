"""`pr same --wg <wg>`: count each open pull request of a workgroup once (contracts/changes/PR-LINK-SAME.md).

A link is the opaque tag of a pull request under one key epoch of the workgroup; after a rotation of the workgroup key a
session that registers the pull request again stores a second link, and the hub, which cannot read a tag, counted both.
An updated runner names the other tags itself (`aliases`); this command is the way for the links stored before.

It pages through the workgroup's open links and those whose state the hub does not know
(`GET /v1/workgroups/{wg}/pr-links?state=open` and `state=unknown`, `pulls.raw_pages`), opens
each row with the user's key of its epoch (`pulls.open_row`; a locked, unavailable or unverified row is counted in
`unopened` and left alone) and groups the rows by repository (lower case) and number. For every pull request with more
than one open link it computes the tag under every epoch of the workgroup the user holds a key of, as `pr show` looks a
pull request up (`pulls.lookup`, ADR-930), and names them in one `POST /v1/workgroups/{wg}/pr-links/same {places}`; the
hub marks the links of the pull request with the oldest one and answers how many it changed. `--dry-run` only lists
them. Only the tags leave the tool: never a repository or a number.
"""

from __future__ import annotations

import argparse
from typing import Any

from agent_platform import pulls
from agent_platform.account import Account
from agent_platform.commands import Context, Tree
from agent_platform.eventio import uuid_argument
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_runner.crypto import context as crypto
from agent_runner.crypto.log.state import WG

PLACES_MAX = 200
"""The tags one request names at most (`places.maxItems` of contracts/api/workgroup-pr-links-same-post.request.json):
the newest epochs of a workgroup with more."""


def pr_same(account: Account, wg: str, *, dry_run: bool = False) -> dict[str, Any]:
    """The pull requests of the workgroup with more than one open link, each with the number of links the hub marked
    (module docstring); `dry_run` sends nothing (`changed` null)."""
    org = find_org(account, uuid_argument(wg))
    ring = account.keys(org)
    groups: dict[tuple[str, int], int] = {}
    unopened = 0
    for row in pulls.raw_pages(account, wg):
        opened = pulls.open_row(org, wg, row.get("epoch"), row.get("tag"), row, ring=ring)
        if opened is None or not isinstance(opened["repo"], str) or not isinstance(opened["number"], int):
            unopened += 1
            continue
        key = (opened["repo"].lower(), opened["number"])
        groups[key] = groups.get(key, 0) + 1
    epochs = sorted((slot[2] for slot in ring if slot[:2] == (WG, wg)), reverse=True)[:PLACES_MAX]
    found: list[dict[str, Any]] = []
    for (repo, number), count in sorted(groups.items()):
        if count < 2:
            continue
        places = [
            {"epoch": epoch, "tag": crypto.pr_link_tag(crypto.pr_link_key(ring[(WG, wg, epoch)]), repo, number)}
            for epoch in epochs
        ]
        changed = None
        if not dry_run:
            answer = account.call("POST", f"/v1/workgroups/{segment(wg)}/pr-links/same", {"places": places})
            changed = answer.get("changed") if isinstance(answer, dict) else None
        found.append({"repo": repo, "number": number, "open_links": count, "changed": changed})
    return {"wg_id": wg, "pulls": found, "unopened": unopened, "dry_run": dry_run}


def _same(account: Account, args: argparse.Namespace, context: Context) -> dict[str, Any]:
    return pr_same(account, args.wg, dry_run=args.dry_run)


def register(tree: Tree) -> None:
    group = tree.group("pr", "pull requests linked to tasks (the index is sealed; the state is the hub's own)")
    sub = tree.command(
        group,
        "same",
        _same,
        "count each open pull request of a workgroup once: name the tags of every pull request with more than one"
        " open link, so the hub counts its oldest link only (--dry-run lists them)",
        writes=True,
        example="agent-platform pr same --wg <wg_id>",
        words="doppelt mehrfach gezählt duplikat pullrequest zählen schlüssel rotation pr same duplicate repeated"
        " counted twice key rotation",
        then="agent-platform pr list --wg <wg_id>",
    )
    sub.add_argument("--wg", required=True, help="the workgroup")
    sub.add_argument("--dry-run", action="store_true", help="only list the pull requests, send nothing")
