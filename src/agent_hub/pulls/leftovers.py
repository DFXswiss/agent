"""The statuses of heavy checks an earlier CI controller left on a head (ADR-4552): no heavy check runs in the CI, so
such a status, green, red, pending or stopped, says nothing of the head and the stored CI (`hub.core_pull.ci`) leaves
it out.

Which status is one says the definition `.agent/ci.json` at the tip of the base branch, read by the rule both merge
gates have (`agent_hub.automerge.rules.gate.required_checks_of`); for a check that one does not define any more, the
definition at the base GitHub records for the pull request says it (`hubfacts._heavy`, #4601). The writers
of the stored CI - a webhook's hand-off and the reader's reconciliation, both inside a database transaction - hold no
definition and ask GitHub for none. The build of the facts reads it anyway (`agent_hub.automerge.hubfacts._heavy`) and
keeps the contexts of its heavy checks with the facts of the head (`KEY`); this module reads them there, by the key of
the facts.

It fails closed: without facts of exactly the head, or with facts of a build that could not read the definition or of a
repository whose light checks the platform does not run, nothing is a leftover and every status counts. The CI of a
listed branch (`hub.core_branch.ci`) has no base and no facts, so there every status counts as well. A light check,
a context neither definition names and `heavy test rows` are never one.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

from agent_hub.pulls import derive

KEY = "heavy_checks"
"""The kept fact with the contexts (`agent/<name>`) of the heavy checks of the base (`hubfacts._heavy`), sorted; absent
when there are none or the definition did not read."""
PREFIX = "agent/"
"""How the context of a check of the CI controller begins (`gate.required_checks_of`): a head without such a status has
no leftover, so nothing is asked for it."""

_OF_PULL = (
    f"SELECT f.facts -> '{KEY}' FROM hub.core_pull_facts f WHERE f.repo_id = %s AND f.number = %s AND f.head_sha = %s"
)
_OF_HEAD = (
    f"SELECT f.facts -> '{KEY}' FROM hub.core_pull p LEFT JOIN hub.core_pull_facts f"
    " ON f.repo_id = p.repo_id AND f.number = p.number AND f.head_sha = p.head_sha"
    " WHERE p.repo_id = %s AND p.head_sha = %s AND (p.state = 'open' OR f.repo_id IS NOT NULL)"
)
"""The kept contexts of every pull request of a head, by the index `core_pull_head_sha` and the key of the facts."""


def _names(kept: Any) -> frozenset[str]:
    return frozenset(name for name in kept if isinstance(name, str)) if isinstance(kept, list) else frozenset()


def of_facts(facts: Mapping[str, Any]) -> frozenset[str]:
    """The contexts of the heavy checks in the kept `facts` of a head (`KEY`)."""
    return _names(facts.get(KEY))


def asked(names: Iterable[str], heavy: frozenset[str], checks: Iterable[tuple[str, str]]) -> tuple[str, ...]:
    """Which of the checks `names` a link asks for can be asked for beside the `(kind, name)` checks of the head: a
    heavy one never runs in the CI, so nothing waits for it, but a check run of its name is somebody's check - the
    stored checks do not say which App posted it - and counts like any other. Its status never does, as in the stored
    CI."""
    runs = {name for kind, name in checks if kind == "check_run"}
    return tuple(name for name in names if name not in heavy or name in runs)


def possible(checks: Iterable[tuple[str, str]]) -> bool:
    """Whether one of the `(kind, name)` checks of a head can be a leftover at all, so its facts are worth a read."""
    return any(
        kind == "status" and name.startswith(PREFIX) and name not in derive.HUB_STATUSES for kind, name in checks
    )


def of_pull(connection: Any, repo_id: UUID, number: int, head_sha: str) -> frozenset[str]:
    """The contexts of the heavy checks for the pull request `number` at exactly `head_sha`."""
    row = connection.execute(_OF_PULL, (repo_id, number, head_sha)).fetchone()
    return frozenset() if row is None else _names(row[0])


def of_head(connection: Any, repo_id: UUID, head_sha: str) -> frozenset[str]:
    """The contexts that are heavy checks for every pull request of `head_sha`: its CI is written to all of them at
    once, so a status counts as soon as it counts for one of them, or one that is open has no facts yet."""
    found = [_names(row[0]) for row in connection.execute(_OF_HEAD, (repo_id, head_sha)).fetchall()]
    return frozenset(name for name in found[0] if all(name in names for names in found)) if found else frozenset()
