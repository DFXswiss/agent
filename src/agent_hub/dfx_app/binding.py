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

`further_bound(pool)` answers the further installations of the same App the organization named on the same record for
other GitHub accounts (ADR-2842, `FURTHER_BOUND`), through which the hub acts there as through its choice; they act only
while the binding above holds and never change it.

`head_read_bound(pool)` answers, in the same form, the organization's authorization of one more installation of the
same App for the central builds' head read alone (ADR-1778 section 9, `HEAD_READ_BOUND`); it never changes the binding
above.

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


MAX_FURTHER = 4
"""The further installations a record names at most (`contracts/api/github-installation-put.request.json`, the check of
migration `20261226102800_github_app_further_installations`)."""
MAX_FURTHER_CHOICES = 2
"""The distinct lists of further installations read at most: enough to tell none, one and ambiguous apart."""
FURTHER_BOUND = (
    "SELECT DISTINCT a.further_installations FROM hub.credential c"
    " JOIN hub.github_app a ON a.identity_id = c.id"
    " JOIN hub.org o ON o.id = c.owner_id"
    " WHERE c.owner_id = %s AND c.kind = 'github' AND c.owner_kind = 'org' AND a.app_id = %s AND NOT o.private"
    " AND a.further_installations <> '[]'"
    f" LIMIT {MAX_FURTHER_CHOICES}"
)
"""The organization's further installations of the same App on other GitHub accounts (ADR-2842, `PUT
/v1/github-identities/{id}/installation` with `further`, the column `further_installations` of `hub.github_app`, stored
sorted): the distinct lists of its company records with the App that name any. Keyed and indexed like `BOUND`."""


def further_of(rows: list[tuple[Any, ...]]) -> tuple[Binding, ...]:
    """The further installations the organization's rows of `FURTHER_BOUND` make: none, those of its one list, or one
    `Binding(ambiguous=True)` for two different lists; the provider never picks one."""
    if len(rows) > 1:
        return (Binding(ambiguous=True),)
    return tuple(Binding(int(item["installation_id"]), int(item["account_id"])) for row in rows for item in row[0])


def further_bound(pool: Any) -> Callable[[str, int], tuple[Binding, ...]]:
    """The further installations of `pool`'s database (`FURTHER_BOUND`), read in the hub's background jobs only, never
    in an Agent API request (ADR-1191)."""

    def bound(org_id: str, app_id: int) -> tuple[Binding, ...]:
        with transaction(pool) as connection:
            rows = connection.execute(FURTHER_BOUND, (org_id, app_id)).fetchall()
        return further_of(rows)

    return bound


MAX_HEAD_READ_CHOICES = 2
"""The distinct authorizations of a head read installation read at most: enough to tell none, one and ambiguous apart
whatever the number of records (`head_read_of`)."""
HEAD_READ_BOUND = (
    "SELECT DISTINCT a.head_read_installation_id, a.head_read_account_id FROM hub.credential c"
    " JOIN hub.github_app a ON a.identity_id = c.id"
    " JOIN hub.org o ON o.id = c.owner_id"
    " WHERE c.owner_id = %s AND c.kind = 'github' AND c.owner_kind = 'org' AND a.app_id = %s AND NOT o.private"
    " AND a.head_read_installation_id IS NOT NULL"
    " ORDER BY a.head_read_installation_id, a.head_read_account_id"
    f" LIMIT {MAX_HEAD_READ_CHOICES}"
)
"""The organization's authorization of one more installation of the same App for the head read of the central builds
(`PUT /v1/github-identities/{id}/head-read-installation`, the columns `head_read_installation_id` and
`head_read_account_id` of `hub.github_app`): the distinct choices of its company records with the App, at most two,
enough to tell none, one and ambiguous apart. Keyed and indexed like `BOUND` (`credential_owner_github`)."""


def head_read_of(rows: list[tuple[Any, ...]]) -> Binding | None:
    """The authorization the organization's rows of `HEAD_READ_BOUND` make: None without one, the one choice, or
    `Binding(ambiguous=True)` for two different ones; the provider never picks one."""
    if not rows:
        return None
    if len(rows) > 1:
        return Binding(ambiguous=True)
    return Binding(int(rows[0][0]), int(rows[0][1]))


def head_read_bound(pool: Any) -> Callable[[str, int], Binding | None]:
    """The head read authorization of `pool`'s database (`HEAD_READ_BOUND`), read in the background job
    `dfx_app.verify` only, never in an Agent API request (ADR-1191)."""

    def bound(org_id: str, app_id: int) -> Binding | None:
        with transaction(pool) as connection:
            rows = connection.execute(HEAD_READ_BOUND, (org_id, app_id)).fetchall()
        return head_read_of(rows)

    return bound
