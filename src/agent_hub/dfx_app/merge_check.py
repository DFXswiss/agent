"""What the operation `merge.check` may write (ADR-1759 section 4): the hub's own branch `merge-check/<base>`, on which
the light checks see the merge result of finished pull requests (ADR-1660 section 4, "The merge result is checked").

It deletes that branch, creates it at a commit and merges commits into it. `provider.ScopedClient` refuses every other
path and body, so the operation moves no other branch, moves none by force and merges no pull request. It holds the
permission `workflows`, since a member may change a workflow file."""

from __future__ import annotations

import re
from typing import Any

PREFIX = "merge-check/"
"""The branches of the operation; the name of the base follows."""
SKIP = "[skip ci]"
"""GitHub starts no workflow for a push whose commit says so: only the hub's own dispatch runs on the branch."""
_BRANCH = re.compile(
    rf"{re.escape(PREFIX)}[A-Za-z0-9][A-Za-z0-9._-]{{0,99}}(?:/[A-Za-z0-9][A-Za-z0-9._-]{{0,99}}){{0,3}}"
)
_SHA = re.compile(r"[0-9a-f]{40}")
_MESSAGE = re.compile(rf"Merge result of #[0-9]{{1,10}} {re.escape(SKIP)}")
_REFS = "refs/heads/"
WRITES = (
    ("DELETE", re.compile(rf"git/{_REFS}{_BRANCH.pattern}")),
    ("POST", re.compile(r"git/refs")),
    ("POST", re.compile(r"merges")),
)


def branch_of(base: str) -> str:
    """The hub's branch for the merge results into `base`."""
    return f"{PREFIX}{base}"


def message_of(number: int) -> str:
    """The message of the merge of a member."""
    return f"Merge result of #{number} {SKIP}"


def _branch(value: Any) -> bool:
    return isinstance(value, str) and _BRANCH.fullmatch(value) is not None


def _sha(value: Any) -> bool:
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def allowed(method: str, rest: str, sent: Any) -> bool:
    """Whether the body names nothing but the hub's branch: none for the deletion, the branch and its commit for the
    creation, the branch, a commit and the hub's message for a merge."""
    if method == "DELETE":
        return sent is None
    if not isinstance(sent, dict):
        return False
    if rest == "git/refs":
        ref = sent.get("ref")
        named = isinstance(ref, str) and ref.startswith(_REFS) and _branch(ref.removeprefix(_REFS))
        return set(sent) == {"ref", "sha"} and named and _sha(sent["sha"])
    said = sent.get("commit_message")
    return (
        set(sent) == {"base", "head", "commit_message"}
        and _branch(sent["base"])
        and _sha(sent["head"])
        and isinstance(said, str)
        and _MESSAGE.fullmatch(said) is not None
    )
