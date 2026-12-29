"""Who a pull request waits for (ADR-1517 rule 1, ADR-695, addendum of 2026-12-25; #3317).

The wait is a row of `hub.pull_person_wait` and stands nowhere on GitHub: the platform sets no label
`waits-for:<login>` and reads none. Migration `20261227120033_pull_person_wait` filled the table once from the labels
the hub kept of the pull requests that are not merged, so no hold was lost; a label a person sets on GitHub since then
holds nothing.

A row belongs to one pull request the hub keeps: `pull_id` is the ID of its row in `hub.core_pull` (a core repository)
or in `hub.pull_record_pull` (one outside them); both are UUIDv7 of the hub, so one key serves both. `login` is the
GitHub login the label named, null where the hub kept only that a label stood there.

A wait holds until a person ends it: the setting `on` or `inherit` of the pull request's auto-merge that a person
chooses on agent.dfx.swiss (`agent_hub.automerge.store.set_link`) ends it (`end`). No session starts or ends one, since
a session waits for no person (ADR-2911). The row stays with its end (E-66).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, LiteralString
from uuid import UUID

WAITS: LiteralString = "EXISTS (SELECT 1 FROM hub.pull_person_wait pw WHERE pw.pull_id = p.id AND pw.ended_at IS NULL)"
"""Whether the pull request `p` (its row of `hub.core_pull` or `hub.pull_record_pull`) waits for a person: one probe of
the primary key."""
LOGIN: LiteralString = "(SELECT pw.login FROM hub.pull_person_wait pw WHERE pw.pull_id = p.id AND pw.ended_at IS NULL)"
"""The login the pull request `p` waits for; null without a wait and for a wait without a login (`WAITS` tells them
apart)."""
_END: LiteralString = (
    "UPDATE hub.pull_person_wait SET ended_at = %(now)s, ended_by = %(user)s WHERE ended_at IS NULL"
    " AND pull_id = COALESCE("
    "(SELECT p.id FROM hub.pr_link_auto_merge s JOIN hub.core_repo r ON r.id = s.repo_id AND r.unlisted_at IS NULL"
    " JOIN hub.core_pull p ON p.repo_id = s.repo_id AND p.number = s.number"
    " WHERE s.wg_id = %(wg)s AND s.epoch = %(epoch)s AND s.tag = %(tag)s),"
    " (SELECT p.id FROM hub.pr_link_pull n JOIN hub.core_repo r ON r.org_id = n.org_id"
    " AND r.full_name = n.repo AND r.unlisted_at IS NULL"
    " JOIN hub.core_pull p ON p.repo_id = r.id AND p.number = n.number"
    " WHERE n.wg_id = %(wg)s AND n.epoch = %(epoch)s AND n.tag = %(tag)s),"
    " (SELECT u.id FROM hub.pr_link_pull n JOIN hub.pull_record_pull u ON u.org_id = n.org_id"
    " AND u.repo = n.repo AND u.number = n.number"
    " WHERE n.wg_id = %(wg)s AND n.epoch = %(epoch)s AND n.tag = %(tag)s))"
)


def waits(connection: Any, pull_id: UUID) -> bool:
    """Whether the pull request with the hub's row `pull_id` waits for a person (`WAITS`), by the primary key."""
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM hub.pull_person_wait WHERE pull_id = %s AND ended_at IS NULL)", (pull_id,)
    ).fetchone()
    return bool(row is not None and row[0])


def end(connection: Any, *, wg: UUID, epoch: int, tag: str, user: UUID, now: datetime) -> bool:
    """End the wait of the pull request of a link by the person `user`; whether there was one. The pull request is the
    one the link's setting row keeps (`hub.pr_link_auto_merge`, written before), else the one of its naming row
    (`hub.pr_link_pull`): one pull request, also when the two rows name different ones, so a setting never ends the
    wait of a second one. Every table is read by a unique key (a repository's name is unique among the listed ones).
    A repository the hub reads only for the overview counts as every listed one: the wait of its pull request holds
    nothing there, but the situation of a task names it (`agent_hub.attention.pulls`), so a person can end it.

    The wait belongs to the pull request and not to a link. So a link of any workgroup of the organization that names
    the pull request ends it, on purpose: the caller has checked that the person may set auto-merge in the link's
    workgroup (`agent_hub.merging.grants.may_ask`)."""
    found = connection.execute(_END, {"wg": wg, "epoch": epoch, "tag": tag, "user": user, "now": now})
    return bool(found.rowcount)
