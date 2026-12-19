"""The organization's own decision to act through the one GitHub App (ADR-1759 section 1, the owner's rule of
2026-12-19: access to a repository is a decision of the organization, never of repository code).

The hub acts for an organization through the App only while that organization holds a company GitHub record with that
very App (`hub.github_app`, ADR-681): an active admin of the organization stores it, an organization that is private
never holds one, and it goes away with its record. `org_bound(pool)` answers the check the provider makes at every
verification (`provider.DfxAppProvider.verify`): True only for that organization, that App and an organization that is
not private. Another organization, another App, a removed record or a private organization is no binding, so the
provider refuses (`org_not_bound`) and drops every kept token.

The check is one indexed read (`credential_owner_github`, the primary keys of `github_app` and `org`) in the hub's
background job `dfx_app.verify` and at the hub's start, never inside an Agent API request (ADR-1191).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agent_hub.db.pool import transaction

BOUND = (
    "SELECT EXISTS (SELECT 1 FROM hub.credential c"
    " JOIN hub.github_app a ON a.identity_id = c.id"
    " JOIN hub.org o ON o.id = c.owner_id"
    " WHERE c.owner_id = %s AND c.kind = 'github' AND c.owner_kind = 'org' AND a.app_id = %s AND NOT o.private)"
)


def org_bound(pool: Any) -> Callable[[str, int], bool]:
    """The organization binding of `pool`'s database (module docstring)."""

    def bound(org_id: str, app_id: int) -> bool:
        with transaction(pool) as connection:
            row = connection.execute(BOUND, (org_id, app_id)).fetchone()
        return bool(row is not None and row[0])

    return bound
