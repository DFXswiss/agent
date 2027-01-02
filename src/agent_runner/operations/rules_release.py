"""The clear facts of a `github.release_rules` and the hub's answer (ADR-4767; 03-api.md section 9; the hub's side is
`agent_hub.personacts.rulesops`).

The hosted orchestrator of a person passes on that the person releases one pull request that changes rules documents, at
one head. This device decides nothing (rule E-76): the registration carries the checked parameters in clear (`FIELD`),
the hub stores the release or refuses it, and its answer (`ANSWER`) is the operation's result or its error.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

TYPE = "github.release_rules"
FIELD = "rules_release"
"""The key of the facts in the registration."""
ANSWER = "rules_release"
"""The key of the hub's answer in the registration's answer and in the operation's `checked`."""
NAMES = ("repo", "number", "head_sha")
MESSAGES = {
    "pull_unknown": "The hub keeps no such pull request in a listed core repository of an organization of the person."
    " An admin of the repository merges it on GitHub.",
    "several_orgs": "Several organizations of the person list this repository. The person releases the pull request"
    " with their local agent, which names the organization.",
    "not_open": "The pull request is not open.",
    "stale_head": "The pull request has another head now. A release counts for one head only: show the person what"
    " changed and pass on their release of the new head.",
    "account_unknown": "The hub does not know the person as an admin of the organization this repository belongs to,"
    " and they connected no GitHub account that could be an admin of the repository instead.",
    "account_unconfirmed": "The hub does not know the person as an admin of the organization this repository belongs"
    " to, and GitHub has not confirmed their account yet. Ask again in a few minutes.",
    "right_unread": "The hub does not know the person as an admin of the organization this repository belongs to, and"
    " it has not read their right at GitHub lately. Ask again in a few minutes.",
    "right_missing": "The person is an admin neither of the organization this repository belongs to nor of the"
    " repository on GitHub, so their release does not count.",
    "facts_missing": "The hub does not know all changed files of this head: it has not read them yet, or could not read"
    " all of them. Ask again in a few minutes; a pull request of 3,000 files or more stays unread and has to be split.",
    "rules_mixed": "The pull request changes rules documents and other files. Split it: no release helps.",
    "rules_unchanged": "The pull request changes no rules document, so it needs no release.",
    "first_refused": "The hub did not keep what this operation did, so it counts as refused. Request the release with a"
    " new operation.",
}
"""The sentence of a refused release by its reason (`agent_hub.personacts.rules`)."""


def fields(op_type: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """`rules_release` of a checked `github.release_rules`; empty for every other type."""
    return {FIELD: {name: params[name] for name in NAMES}} if op_type == TYPE else {}
