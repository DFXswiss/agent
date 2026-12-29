"""Merge requests, merge grants, the merge freeze and the hub's single merge executor (ADR-1660).

- `grants`: deny by default - a grant names one person, one repository and one base; a release base needs a release
  grant of its own, and an active admin needs none into any other branch.
- `requests`: one pinned merge (organization, workgroup, repository, number, base, head, actor, grant, policy version),
  idempotent per actor and key, at most one live request per pull request; `enqueue_automatic` for the hub's own paths.
- `pages`: the pages and totals of the lists of grants, requests and managers.
- `freeze`: the emergency stop of every merge of an organization.
- `executor`: one pass of the executor - serialized per base, leased, revalidated right before the single write; the
  assessor and the writer are fail-closed until the decision engine and the hub's write credential exist.
- `routes`, `jobs`: the API (feature `merge_requests`) and the executor's job (feature `merge_executor`).
"""

from __future__ import annotations

import re

from agent_hub.operations.releases import RELEASE_BASES

REPO_NAME = re.compile(r"[a-z0-9_.-]{1,100}/[a-z0-9_.-]{1,100}")
"""The form of a repository's full name in lower case (`owner/name`), checked where no route's model does
(`requests.enqueue_automatic`, the hub's own paths; the routes' `Repo` is GitHub's narrower owner form). It is no
authorization, and the merge path holds
no list of repositories or tenants: the hub admits a repository for a merge or a hand-over only when it is in the
organization's scope - a repository the hub keeps for that organization, listed and coordinated (`requests.PULL`,
`automerge.hubfacts.Kept.in_scope`, and the executor's revalidation before every write) - and the workgroup's
restrictions and the person's grant allow it. A grant is a person's permission for a repository of this form, used only
within that scope. Which repositories the hub keeps for an organization is the reader's (ADR-1137): today the core
repositories of its inventory (`pulls/core_repos.json`) for the one organization of its connection
(`AGENT_HUB_CORE_REPOS_ORG`); deriving that set from the organization's own installation is the shared provider's and
the reader's later work."""
ENDED_SHOWN = 100
"""The newest ended rows a list answers beside every live one; `cut` says when older ones were left out."""


def is_release(base: str) -> bool:
    """`base` is a release base of `operations.releases.RELEASE_BASES`, the bases no merge order names either: a grant
    for one of them is a release grant (ADR-1660 section 1), compared in lower case as the table's `CHECK` does."""
    return base.lower() in RELEASE_BASES
