"""What `github.commit` and `github.merge_base` read of a commit's listing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from runner import bulkio, gitobj
from runner.errors import UpstreamError


async def listing_tree(listing: Mapping[str, Any]) -> str:
    """The tree the listed entries make; `upstream_error` when the answer names another one."""
    try:
        root = await bulkio.run(gitobj.listing_root, listing["tree"])
    except ValueError:
        raise UpstreamError("invalid_response") from None
    if root != listing["sha"]:
        raise UpstreamError("invalid_response")
    return root


async def common_files(client: Any, base: str, head: str) -> list[str]:
    """The paths both commits hold with the same content."""
    ours, theirs = await client.listing(base), await client.listing(head)
    return await bulkio.run(gitobj.same_paths, ours["tree"], theirs["tree"])
