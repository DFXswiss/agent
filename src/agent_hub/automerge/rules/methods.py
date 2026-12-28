"""The merge methods GitHub allows on a base (ADR-1316 P5; owner decision of 2026-12-14): a copy of the judgement of
`agent_runner.github.automerge.merge_methods` over its two answers - the repository (`GET /repos/{r}`) and the rules
of the base (`GET /repos/{r}/rules/branches/{base}`) - compared by `tests/platform/hub/automerge/rules/
test_rules_parity.py` (`test_merge_methods_agree`).

A repository setting that is `false` forbids its method, and every `pull_request` rule that names
`allowed_merge_methods` allows only those; at least one source must name the methods, else none (fail closed). An
answer out of form is `ValueError`, which the caller reads as none.

A `merge_queue` rule on the base allows no method of a direct merge (ADR-1471): GitHub refuses the merge call there
(`405`, changes go through the merge queue), and a direct merge call - the one the hub's merge executor writes since
WP-29a (before it, the device's) - has no other way in, so the hub hands over none and the pull request waits with
the reason `merge_method` until a person puts it into the queue. This is the hub's own judgement beyond the device's
copy, which the parity test leaves out.

GitHub names the settings in `GET /repos/{r}` only to a token that may write contents, and the hub's reader never holds
one (`dfx_app.json`, `pulls.read`). Where no rule of the base names the methods either, nothing did, so every finished
pull request of such a repository waited for ever with the reason `merge_method` (2026-12-27: DFXswiss/packages#423,
DFXswiss/backend#7243). The hub then asks GraphQL for the same three settings (`hidden`, `SETTINGS_QUERY`, `settings`).

A private repository of an organization on GitHub Free can have no rule at all: GitHub answers the request for the
rules of its base with `403` and `NO_RULES`. That is the answer "no rule" (`without_rules`), not one that did not read,
so the settings of the repository alone decide. Taken for unread, it left no method, and the hub never merged there
(2026-12-28: DFXswiss/backend#7334).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_hub.pulls.github_app import GitHubAppError

METHODS = ("merge", "squash", "rebase")
"""GitHub's merge methods in the order of `github.merge`'s former device writer (retired by ADR-1905)."""
SETTING_OF = {"merge": "allow_merge_commit", "squash": "allow_squash_merge", "rebase": "allow_rebase_merge"}
QUEUE_RULE = "merge_queue"
"""The type of the rule that requires the merge queue on the base (module docstring)."""
FIELD_OF = {
    "allow_merge_commit": "mergeCommitAllowed",
    "allow_squash_merge": "squashMergeAllowed",
    "allow_rebase_merge": "rebaseMergeAllowed",
}
"""GraphQL's name of each setting of `SETTING_OF`."""
SETTINGS_QUERY = """query MergeSettings($owner: String!, $name: String!) {
  rateLimit { remaining resetAt }
  repository(owner: $owner, name: $name) { mergeCommitAllowed squashMergeAllowed rebaseMergeAllowed }
}"""
"""The settings GitHub hides from a read token in REST (module docstring)."""
NO_RULES = "Upgrade to GitHub Pro"
"""How GitHub's message begins for a repository whose plan knows no rules of a branch (module docstring)."""


def without_rules(error: GitHubAppError) -> bool:
    """Whether GitHub refused the rules of a base because the repository can have none (module docstring); any other
    refusal, a missing permission too, says nothing about them."""
    return error.status == 403 and error.message is not None and error.message.startswith(NO_RULES)


def hidden(repository: object) -> bool:
    """Whether GitHub's REST answer of the repository names none of the settings (module docstring)."""
    return isinstance(repository, Mapping) and not any(
        isinstance(repository.get(flag), bool) for flag in SETTING_OF.values()
    )


def settings(repository: object) -> dict[str, bool]:
    """The settings of `SETTINGS_QUERY`'s `repository` under their REST names; `ValueError` unless it names all."""
    if not isinstance(repository, Mapping):
        raise ValueError("out of form")
    found = {flag: repository.get(field) for flag, field in FIELD_OF.items()}
    if not all(isinstance(value, bool) for value in found.values()):
        raise ValueError("settings out of form")
    return {flag: value is True for flag, value in found.items()}


def allowed(repository: object, rules: object) -> list[str]:
    """The methods GitHub allows on the base (module docstring); `ValueError` for an answer out of form."""
    if not isinstance(repository, dict) or not isinstance(rules, list):
        raise ValueError("out of form")
    flags = {method: repository.get(flag) for method, flag in SETTING_OF.items()}
    found = {method for method, value in flags.items() if value is not False}
    known = any(isinstance(value, bool) for value in flags.values())
    queued = False
    for raw in rules:
        if not isinstance(raw, dict):
            raise ValueError("rule out of form")
        queued = queued or raw.get("type") == QUEUE_RULE
        parameters: Any = raw.get("parameters") or {}
        if not isinstance(parameters, dict):
            raise ValueError("parameters out of form")
        named = parameters.get("allowed_merge_methods")
        if raw.get("type") != "pull_request" or named is None:
            continue
        if not isinstance(named, list):
            raise ValueError("methods out of form")
        found &= set(named)
        known = True
    return [method for method in METHODS if method in found] if known and not queued else []
