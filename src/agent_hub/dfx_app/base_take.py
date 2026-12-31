"""What the operation `pull.base` may write (ADR-1759 section 4 as amended by #4680): GitHub's merge of the base branch
into the head of one pull request, pinned to the head the hub judged. `provider.ScopedClient` refuses every other path
and body, so the operation merges no pull request, moves no other ref and writes no content of its own.

It holds the permission `workflows`, since a base merge brings the workflow files the base changed; the branch it writes
is the head of a pull request, never the base itself."""

from __future__ import annotations

import re
from typing import Any

WRITES = (("PUT", re.compile(r"pulls/[0-9]{1,10}/update-branch")),)
_HEAD = re.compile(r"[0-9a-f]{40}")


def allowed(sent: Any) -> bool:
    """Exactly the one field `expected_head_sha` with a full SHA: without it GitHub would merge into whatever head
    stands there."""
    return (
        isinstance(sent, dict)
        and set(sent) == {"expected_head_sha"}
        and isinstance(sent["expected_head_sha"], str)
        and _HEAD.fullmatch(sent["expected_head_sha"]) is not None
    )
