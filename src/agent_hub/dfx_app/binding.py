"""The organization's own decision to act through the one GitHub App and with which installation (ADR-1759 section 1,
the owner's decisions of 2026-12-19: access to a repository is a decision of the organization, never of repository code,
and the organization chooses its own GitHub installation).

The hub acts for an organization through the App only while that organization holds a company GitHub record with that
very App (`hub.github_app`, ADR-681) and has chosen on it the installation and the GitHub account the hub acts with
(`installation_id`, `account_id`, `PUT /v1/github-identities/{id}/installation`): an active admin of the organization
stores both, an organization that is private never holds one, the choice goes with the App of its row and the row
with its record. `org_bound(pool)` answers the check the provider makes at every verification
(`provider.DfxAppProvider.verify`):

- None: the organization holds no such record (another organization, another App, a removed record, a private
  organization) - `org_not_bound`;
- `Binding(None, None)`: it holds the App but has chosen no installation - `installation_unbound`;
- `Binding(installation_id, account_id)`: its choice; two records of the organization with different choices are
  `Binding(ambiguous=True)` - `installation_ambiguous`. The provider never picks one.

The check is one indexed read (`credential_owner_github`, the primary keys of `github_app` and `org`) in the hub's
background job `dfx_app.verify` and before a token after a stale verification, never inside an Agent API request
(ADR-1191). The binding is durable: it lives in the organization's record, so a restart of the hub or a changed setting
of the operator never chooses or switches the installation or its account.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agent_hub.db.pool import transaction

MAX_CHOICES = 3
"""The distinct choices of the organization's records with the App read at most: the unchosen pair (both null) and two
different choices, enough to tell none, one and ambiguous apart whatever the number of records (`binding_of`)."""
BOUND = (
    "SELECT DISTINCT a.installation_id, a.account_id FROM hub.credential c"
    " JOIN hub.github_app a ON a.identity_id = c.id"
    " JOIN hub.org o ON o.id = c.owner_id"
    " WHERE c.owner_id = %s AND c.kind = 'github' AND c.owner_kind = 'org' AND a.app_id = %s AND NOT o.private"
    " ORDER BY a.installation_id NULLS FIRST, a.account_id NULLS FIRST"
    f" LIMIT {MAX_CHOICES}"
)
"""The distinct choices (module docstring): no row means no record with the App; the unchosen pair sorts first, so
two different choices are always among the rows read, also behind many records with the same choice or none."""


@dataclass(frozen=True)
class Binding:
    """The organization's choice (module docstring): the installation and the ID of its GitHub account, both None while
    it chose none; `ambiguous` when its records name different choices."""

    installation_id: int | None = None
    account_id: int | None = None
    ambiguous: bool = False


def binding_of(rows: list[tuple[Any, ...]]) -> Binding | None:
    """The binding the organization's rows of `BOUND` make (module docstring)."""
    if not rows:
        return None
    chosen = {(int(row[0]), int(row[1])) for row in rows if row[0] is not None and row[1] is not None}
    if len(chosen) > 1:
        return Binding(ambiguous=True)
    if not chosen:
        return Binding()
    installation_id, account_id = chosen.pop()
    return Binding(installation_id, account_id)


def org_bound(pool: Any) -> Callable[[str, int], Binding | None]:
    """The organization binding of `pool`'s database (module docstring)."""

    def bound(org_id: str, app_id: int) -> Binding | None:
        with transaction(pool) as connection:
            rows = connection.execute(BOUND, (org_id, app_id)).fetchall()
        return binding_of(rows)

    return bound
