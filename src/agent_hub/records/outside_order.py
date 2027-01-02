"""The earlier pull requests a text names that the hub keeps no row of (docs/platform/pull-request-records.md, "The hub
acts outside the core repositories"; ADR-695, addendum of 2027-01-02).

The line `Merge order` of a pull request outside the core repositories names the ones that have to be merged first
(`agent_hub.automerge.holds`). The hub's rows answer for those it keeps (`holds.OUTSIDE`). One without a row - no
platform task opened it - and one of another repository held nothing, so a pull request could be merged before it. Now
the read `agent_hub.records.outside_read` asks GitHub for the state of exactly these, one query per repository named,
and keeps `holds.AFTER_UNMERGED` while one of them is open or its state does not read: who cannot tell whether the
earlier one is merged waits. A number that is no pull request of the repository, and one closed without a merge, hold
nothing, as in the hub's rows. The end of one of them makes the row due at once (`outside_ended`)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, LiteralString
from uuid import UUID

from agent_hub.automerge import holds
from agent_hub.db.pool import transaction
from agent_hub.pulls.github_app import GitHubAppError
from agent_hub.records.outside_ci import HOLDING

REPOS_MAX = 5
"""The most repositories one text makes the hub ask; one that names more waits."""
KNOWN: LiteralString = (
    "SELECT number FROM hub.pull_record_pull WHERE org_id = %(org)s AND repo = %(repo)s"
    " AND number = ANY (%(numbers)s::integer[]) AND state IN ('open', 'closed', 'merged')"
)
"""The named pull requests of the own repository whose state the hub's rows say, each one probe of
`pull_record_pull_key`."""
_NOT_FOUND = "NOT_FOUND"


def _query(numbers: list[int]) -> str:
    asked = " ".join(f"p{number}: pullRequest(number: {number}) {{ state }}" for number in numbers)
    return (
        "query($owner: String!, $name: String!) { rateLimit { remaining resetAt }"
        f" repository(owner: $owner, name: $name) {{ {asked} }} }}"
    )


async def _open(client: Any, repo: str, numbers: list[int]) -> bool:
    """Whether one of `numbers` of `repo` is open at GitHub, also while that does not read."""
    owner, _, name = repo.partition("/")
    try:
        answer = await client.graphql(_query(numbers), {"owner": owner, "name": name})
    except GitHubAppError as error:
        if error.code in HOLDING:
            raise
        return True
    found = answer.data.get("repository")
    if not isinstance(found, Mapping) or any(issue.type != _NOT_FOUND for issue in answer.issues):
        return True
    names = [f"p{number}" for number in numbers]
    # a null is no pull request only where GitHub says so, and a name the answer leaves out was not read
    if any(name not in found or (found[name] is None and not answer.issues) for name in names):
        return True
    states = [found[name] for name in names if found[name] is not None]
    return any(not isinstance(state, Mapping) or state.get("state") not in ("CLOSED", "MERGED") for state in states)


def _unknown(pool: Any, org: UUID, repo: str, numbers: list[int]) -> list[int]:
    """Those of `numbers` of the own repository no row of the hub answers for."""
    if not numbers:
        return []
    with transaction(pool) as connection:
        params = {"org": org, "repo": repo, "numbers": numbers}
        known = {int(row[0]) for row in connection.execute(KNOWN, params).fetchall()}
    return [number for number in numbers if number not in known]


async def unmerged(pool: Any, client: Any, org: UUID, pull: tuple[str, int], body: object) -> list[str]:
    """Every pull request no row of the hub answers for that the text `body` of `pull` (repository and number) names as
    an earlier one (`holds.AFTER_ASKED`), while GitHub shows one of them open (module docstring); none otherwise."""
    repo, number = pull
    named = holds.named_first(body, repo, number)
    own = _unknown(pool, org, repo, named.pop(repo, []))
    asked = {**({repo: own} if own else {}), **named}
    names = [f"{other}#{number}".lower() for other, numbers in asked.items() for number in numbers]
    if len(asked) > REPOS_MAX:
        return names
    for other, numbers in asked.items():
        if await _open(client, other, numbers):
            return names
    return []
