"""What the merge assessment needs beyond auto-merge's facts, kept by the hub's reader beside them (ADR-1688).

The hub's reader builds auto-merge's facts of a head (`agent_hub.automerge.hubfacts.build`); while the switch
`merge_executor` is on, `with_inputs` adds under `KEY`:

- `config`: the part of the trusted `.github/pr-guard.json` of the default branch the profile reads
  (`agent_hub.mergepolicy.profile`): `a38.exclude` and the lifecycle's `enabled`, `auto_ready` and
  `required_workflows`; `{}` without the file. The facts are built only when the file reads (`hubfacts.Unbuilt`
  `config_invalid`), so a kept `config` is always the trusted one of the build.
- `release_gate`: the state of every check the rulesets of the base require on the head (`required_contexts`,
  `gate_state`; `assess.RELEASE_GATE_STATES`), for example `release gate` of `main`, which closes ADR-1658 D-6; null
  when the rules of the base (every page of them) or the checks of the head did not read completely.

Paths, names of people and texts are not kept, only branch names, workflow paths of the trusted file and words (E-67).
A failure of the budget (`rules.read.HOLDING`) is raised like every other read of the build.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agent_hub.automerge.rules import guard_config
from agent_hub.automerge.rules.read import is_holding
from agent_hub.features import MERGE_EXECUTOR, Switches
from agent_hub.pulls.github_app import GitHubAppError

if TYPE_CHECKING:
    from agent_hub.automerge.hubfacts import Built

KEY = "merge_policy"
"""The key of the inputs in the kept facts of a head (`hub.core_pull_facts.facts`)."""
RULE_PAGES = 10
"""At most this many pages of the rules of a base (100 each, `rules.read.GitHubRead.items`); more is no answer."""
REQUIRED_RULE = "required_status_checks"


def enabled(switches: Switches | None) -> bool:
    """Whether the reader keeps the inputs: only while the executor that reads them is on (`merge_executor`)."""
    return switches is not None and switches.enabled(MERGE_EXECUTOR)


def config_subset(config: Mapping[str, Any]) -> dict[str, Any]:
    """The part of the normalized trusted file the profile reads (module docstring); `{}` for no file."""
    if not config:
        return {}
    a38 = config.get("a38")
    exclude = a38.get("exclude") if isinstance(a38, Mapping) else None
    lifecycle = config.get("lifecycle")
    kept: dict[str, Any] = {"a38": {"exclude": list(exclude) if isinstance(exclude, list) else []}}
    if isinstance(lifecycle, Mapping):
        required = lifecycle.get("required_workflows")
        kept["lifecycle"] = {
            "enabled": lifecycle.get("enabled") is True,
            "auto_ready": lifecycle.get("auto_ready") is True,
            "required_workflows": list(required) if isinstance(required, list) else [],
        }
    return kept


def required_contexts(rules: object) -> tuple[str, ...]:
    """The contexts every `required_status_checks` rule of the base names (`GET /repos/{r}/rules/branches/{base}`),
    sorted and each once; `ValueError` for an answer out of form."""
    if not isinstance(rules, list):
        raise ValueError("rules out of form")
    found: set[str] = set()
    for raw in rules:
        if not isinstance(raw, dict):
            raise ValueError("rule out of form")
        if raw.get("type") != REQUIRED_RULE:
            continue
        parameters = raw.get("parameters")
        checks = parameters.get("required_status_checks") if isinstance(parameters, dict) else None
        if not isinstance(checks, list):
            raise ValueError("required checks out of form")
        for check in checks:
            context = check.get("context") if isinstance(check, dict) else None
            if not isinstance(context, str) or not context:
                raise ValueError("context out of form")
            found.add(context)
    return tuple(sorted(found))


def _one(context: str, runs: Sequence[Mapping[str, Any]], statuses: Sequence[Mapping[str, Any]]) -> str:
    """The state of one required context on the head: the newest check run of that name, else its newest status (the
    combined status lists the newest per context first)."""
    named = [run for run in runs if run.get("name") == context]
    if named:
        newest = max(named, key=lambda run: run.get("id") or 0)
        if newest.get("status") != "completed":
            return "pending"
        return "success" if newest.get("conclusion") == "success" else "failure"
    status = next((item for item in statuses if item.get("context") == context), None)
    if status is None:
        return "missing"
    state = status.get("state")
    return "success" if state == "success" else ("pending" if state == "pending" else "failure")


def gate_state(
    contexts: Sequence[str], runs: Sequence[Mapping[str, Any]], statuses: Sequence[Mapping[str, Any]]
) -> str:
    """The state of the required contexts on the head (`assess.RELEASE_GATE_STATES`): `none` without one, else the
    worst of `failure`, `missing`, `pending`, `success`."""
    if not contexts:
        return "none"
    states = {_one(context, runs, statuses) for context in contexts}
    return next(state for state in ("failure", "missing", "pending", "success") if state in states)


def _swallow(error: GitHubAppError) -> None:
    if is_holding(error):
        raise error


async def release_gate(read: Any, repo: str, base_ref: str, head: str) -> str | None:
    """The state of the checks the rulesets of `base_ref` require on `head` (module docstring); None when an answer
    does not read."""
    from agent_hub.automerge.hubfacts import check_lists  # noqa: PLC0415 - hubfacts imports this module

    try:
        # every page of the rules: a list GitHub would cut beyond `RULE_PAGES` is `invalid_answer`, so not read
        rules = await read.items(f"/repos/{repo}/rules/branches/{base_ref}", max_pages=RULE_PAGES)
        contexts = required_contexts(rules)
    except GitHubAppError as error:
        _swallow(error)
        return None
    except ValueError:
        return None
    if not contexts:
        return "none"
    lists = await check_lists(read, repo, head)
    return None if lists is None else gate_state(contexts, *lists)


async def with_inputs(read: Any, repo: str, built: Built) -> Built:
    """`built` with the inputs of the merge assessment under `KEY` (module docstring)."""
    default: object = None
    try:
        answer = await read.get(f"/repos/{repo}")
        default = answer.get("default_branch") if isinstance(answer, dict) else None
    except GitHubAppError as error:
        _swallow(error)
    config: dict[str, Any] | None = None
    if isinstance(default, str) and default:
        try:
            config = config_subset(await guard_config.trusted(read, repo, default))
        except GitHubAppError as error:
            _swallow(error)
        except ValueError:
            config = None
    gate = await release_gate(read, repo, built.base_ref, built.head_sha)
    return replace(built, facts={**built.facts, KEY: {"config": config, "release_gate": gate}})
