"""Merge requests, merge grants, the merge freeze and the hub's single merge executor (ADR-1660).

- `grants`: deny by default - a grant of an admin names one person, one repository and one base; a release base needs a
  release grant of its own.
- `requests`: one pinned merge (organization, workgroup, repository, number, base, head, actor, grant, policy version),
  idempotent per actor and key, at most one live request per pull request; `enqueue_automatic` for the hub's own paths.
- `freeze`: the emergency stop of every merge of an organization.
- `executor`: one pass of the executor - serialized per base, leased, revalidated right before the single write; the
  assessor and the writer are fail-closed until the decision engine and the hub's write credential exist.
- `routes`, `jobs`: the API (feature `merge_requests`) and the executor's job (feature `merge_executor`, off).
"""

from __future__ import annotations

MERGE_REPOS = frozenset(
    {
        "dfxswiss/agent",
        "dfxswiss/app",
        "dfxswiss/backend",
        "dfxswiss/front-api",
        "dfxswiss/wallet-api",
        "dfxswiss/packages",
        "dfxswiss/docs",
        "dfxswiss/intern",
    }
)
"""The repositories of the owner's mandate (ADR-1660 section 1); the tables refuse any other (`CHECK`)."""
RELEASE_BASES = frozenset({"staging", "main"})
"""The release bases: a grant for one of them is a release grant (ADR-1660 section 1)."""
LIVE = ("queued", "running")
ENDED = ("merged", "refused", "cancelled", "failed")
ENDED_SHOWN = 100
"""The newest ended rows a list answers beside every live one; `cut` says when older ones were left out."""


def is_release(base: str) -> bool:
    """`base` is a release base (compared in lower case, as the table's `CHECK` does)."""
    return base.lower() in RELEASE_BASES
