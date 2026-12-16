"""The merge methods GitHub allows on a base (ADR-1316 P5; owner decision of 2026-12-14): a copy of the judgement of
`agent_runner.github.automerge.merge_methods` over its two answers - the repository (`GET /repos/{r}`) and the rules
of the base (`GET /repos/{r}/rules/branches/{base}`) - compared by `tests/platform/hub/automerge/rules/
test_rules_parity.py` (`test_merge_methods_agree`).

A repository setting that is `false` forbids its method, and every `pull_request` rule that names
`allowed_merge_methods` allows only those; at least one source must name the methods, else none (fail closed). An
answer out of form is `ValueError`, which the caller reads as none.
"""

from __future__ import annotations

from typing import Any

METHODS = ("merge", "squash", "rebase")
"""GitHub's merge methods in `github.merge`'s order (`merge.METHODS`)."""
SETTING_OF = {"merge": "allow_merge_commit", "squash": "allow_squash_merge", "rebase": "allow_rebase_merge"}


def allowed(repository: object, rules: object) -> list[str]:
    """The methods GitHub allows on the base (module docstring); `ValueError` for an answer out of form."""
    if not isinstance(repository, dict) or not isinstance(rules, list):
        raise ValueError("out of form")
    flags = {method: repository.get(flag) for method, flag in SETTING_OF.items()}
    found = {method for method, value in flags.items() if value is not False}
    known = any(isinstance(value, bool) for value in flags.values())
    for raw in rules:
        if not isinstance(raw, dict):
            raise ValueError("rule out of form")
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
    return [method for method in METHODS if method in found] if known else []
