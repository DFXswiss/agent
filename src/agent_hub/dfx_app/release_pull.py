"""What the operation `pull.release` may write (ADR-1759 section 4 as amended by ADR-1316 P11a): the release pull
request of a repository whose checks the platform runs, from one of its own branches into the next.
`provider.ScopedClient` refuses every other path and body, so the operation opens no other pull request and changes or
merges none."""

from __future__ import annotations

import re
from typing import Any

RULES = (("develop", "staging"), ("staging", "main"))
"""The release pull requests: head and base."""
WRITES = (("POST", re.compile(r"pulls")),)


def title(head: str, base: str) -> str:
    return f"Release: {head} -> {base}"


def body(head: str, base: str, commits: int) -> str:
    """The text of the pull request: the commit count and the checklist of a release (no personal names)."""
    target = "production" if base == "main" else base
    return "\n".join(
        [
            "## Automatic Release PR",
            "",
            f"This PR was opened by agent.dfx.swiss because {head} has commits that {base} lacks.",
            "",
            f"**Commits:** {commits} new commit(s)",
            "",
            "### Checklist",
            "- [ ] Review all changes",
            "- [ ] Verify CI passes",
            f"- [ ] Approve and merge when ready for {target}",
        ]
    )


def allowed(sent: Any) -> bool:
    if (
        not isinstance(sent, dict)
        or set(sent) != {"title", "head", "base", "body"}
        or not isinstance(sent["body"], str)
    ):
        return False
    pair = (sent["head"], sent["base"])
    return pair in RULES and sent["title"] == title(*pair)
