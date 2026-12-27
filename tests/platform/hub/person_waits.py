"""The wait of a pull request for a person in a test (`agent_hub.personwaits`): the row migration
`20261227120033_pull_person_wait` made of a label, since no session and no label sets one any more."""

from __future__ import annotations

from typing import Any

LOGIN = "dev-one"


def wait(desk: Any, *, login: str | None = LOGIN, table: str = "core_pull", **where: Any) -> None:
    """The pull requests of `hub.<table>` with these column values wait for `login`."""
    named = " AND ".join(f"p.{column} = %s" for column in where) or "true"
    desk.execute(
        "INSERT INTO hub.pull_person_wait (pull_id, org_id, login, set_at) SELECT p.id, p.org_id, %s, now()"
        f" FROM hub.{table} p WHERE {named} ON CONFLICT (pull_id)"
        " DO UPDATE SET login = EXCLUDED.login, ended_at = NULL, ended_by = NULL",
        login,
        *where.values(),
    )


def end(desk: Any, *, table: str = "core_pull", **where: Any) -> None:
    """A person ended the wait of these pull requests."""
    named = " AND ".join(f"p.{column} = %s" for column in where) or "true"
    desk.execute(
        "UPDATE hub.pull_person_wait SET ended_at = now(), ended_by = gen_random_uuid() WHERE pull_id IN"
        f" (SELECT p.id FROM hub.{table} p WHERE {named})",
        *where.values(),
    )
