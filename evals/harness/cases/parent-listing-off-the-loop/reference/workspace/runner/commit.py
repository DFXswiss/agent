"""The pre-check of `github.commit`: the parent commit's tree and files, from one listing."""

from __future__ import annotations

from typing import Any

from runner import bulkio, gitobj, merge_base
from runner.errors import CheckFailed, UpstreamError


async def parent_files(client: Any, parent: str) -> tuple[str, dict[str, str]]:
    """The tree of the parent commit and its files (path -> blob ID).

    A cut listing is `size_exceeded`; one outside the git format is `upstream_error`, before anything is written.
    The walks over the listing run in the pool of `bulkio`, never in the event loop's thread."""
    listing = await client.listing(parent)
    if listing.get("truncated"):
        raise CheckFailed("size_exceeded", "The parent tree is too large to compare.")
    try:
        files = await bulkio.run(gitobj.flatten, listing["tree"])
    except ValueError:
        raise UpstreamError("invalid_response") from None
    return await merge_base.listing_tree(listing), files
