"""Merge requests, merge grants, the merge freeze and the hub's single merge executor (ADR-1660).

- `grants`: deny by default - a grant of an admin names one person, one repository and one base; a release base needs a
  release grant of its own.
- `requests`: one pinned merge (organization, workgroup, repository, number, base, head, actor, grant, policy version),
  idempotent per actor and key, at most one live request per pull request; `enqueue_automatic` for the hub's own paths.
- `freeze`: the emergency stop of every merge of an organization.
- `release_approvals`: two approvals with passkeys of exactly the pinned head, which a merge into a release base needs
  (ADR-1684).
- `executor`: one pass of the executor - serialized per base, leased, revalidated right before the single write; the
  assessor and the writer are fail-closed until the decision engine and the hub's write credential exist.
- `routes`, `jobs`: the API (feature `merge_requests`) and the executor's job (feature `merge_executor`).
"""

from __future__ import annotations

from agent_hub.operations.releases import RELEASE_BASES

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
ENDED_SHOWN = 100
"""The newest ended rows a list answers beside every live one; `cut` says when older ones were left out."""


def is_release(base: str) -> bool:
    """`base` is a release base of `operations.releases.RELEASE_BASES`, the bases no merge order names either: a grant
    for one of them is a release grant (ADR-1660 section 1), compared in lower case as the table's `CHECK` does."""
    return base.lower() in RELEASE_BASES
