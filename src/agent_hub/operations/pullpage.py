"""The address of a pull request's page that the device puts first in the text it writes (PR-2279; the link at the top
of the pull request text, `docs/platform/pull-request-records.md`).

Every pull request of a repository the platform coordinates carries as the first line of its text the address of its
page, `<public address of the hub>/github/<owner>/<repo>/pull/<number>`. The device that sends the creation or a change
of the text to GitHub writes it (`agent_runner.github.pull_page`), and it decides nothing about it: the hub does, at the
registration of the operation, and answers what the device applies.

- The runner names the repository in plaintext (`pull_page: {repo}`, `PullPageFacts`), because the hub never sees the
  parameters: for a `github.create_pull_request`, and for a `github.update_pull_request` that changes `body`, that
  passed the local checks, only to a hub of `limits.api` 11 (`agent_hub.operations.device_state.API`).
- The hub answers `pull_page: {prefix}` (`answer`) to an accepted registration that named it, only while its switch
  `pull_page_link` (`src/agent_hub/features.json`) is on and the repository is a listed, coordinated repository of the
  task's organization (`COORDINATED`, one probe of `hub.core_repo`): the prefix is the hub's public address, `/github/`,
  the repository as the hub keeps it and `/pull/` (`prefix`); the device appends the number it knows.
- Without the answer - the switch off, a repository the hub does not coordinate, a hub older than the field - the device
  writes the text as before; a runner older than the field names none and gets none (its parser refuses an unknown
  field of the answer, so the hub answers it only to a registration that named the fact).

A repetition of the registration answers again what the facts give now (`answer`). One indexed statement, only for a
registration that named the fact while the switch is on; no GitHub call (ADR-1191).
"""

from __future__ import annotations

from typing import Annotated, Any

import psycopg
from pydantic import StringConstraints

from agent_hub.auth.fields import Strict
from agent_hub.features import PULL_PAGE_LINK, Switches

Connection = psycopg.Connection[Any]
TYPES = frozenset({"github.create_pull_request", "github.update_pull_request"})
"""The types whose registration may name the fact (module docstring)."""
FIELD = "pull_page"
"""The field of the registration and of its answer."""
COORDINATED = (
    "SELECT full_name FROM hub.core_repo WHERE org_id = %s AND full_name = lower(%s) AND unlisted_at IS NULL"
    " AND coordinated AND full_name IS NOT NULL"
)
"""The repository the runner names as the hub keeps it, when it is a listed, coordinated repository of the task's
organization: one probe of the unique index `core_repo_listed_name` (organization and name). The hub keeps every name in
lower case (the table's check), and GitHub's names ignore case, so the name the runner sends is compared in lower
case."""


class PullPageFacts(Strict):
    """`pull_page` of a registration (module docstring)."""

    repo: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,100}/[A-Za-z0-9._-]{1,100}$")]


def prefix(origin: str, repo: str) -> str:
    """The address of the page of a pull request of `repo` without its number: the hub's public address `origin`
    (`agent_hub.config.PublicOrigin.origin`, no trailing slash), `/github/`, the repository and `/pull/`."""
    return f"{origin.rstrip('/')}/github/{repo}/pull/"


def coordinated(connection: Connection, org: object, repo: str) -> str | None:
    """The name the hub keeps of `repo` when it is a listed, coordinated repository of `org`, None otherwise."""
    row = connection.execute(COORDINATED, (org, repo)).fetchone()
    return None if row is None else str(row[0])


def answer(
    connection: Connection,
    operation_type: str,
    facts: PullPageFacts | None,
    *,
    org: object,
    switches: Switches,
    origin: str | None,
) -> dict[str, Any]:
    """The field of an accepted registration (`{"pull_page": {"prefix": ...}}`, module docstring), empty for every
    other registration: no fact named, another type, the switch off, no public address, or a repository the hub does
    not coordinate for the organization."""
    if facts is None or operation_type not in TYPES or origin is None or not switches.enabled(PULL_PAGE_LINK):
        return {}
    found = coordinated(connection, org, facts.repo)
    return {} if found is None else {FIELD: {"prefix": prefix(origin, found)}}
