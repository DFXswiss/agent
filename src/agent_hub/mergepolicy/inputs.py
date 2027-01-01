"""What the merge assessment needs beyond auto-merge's facts, kept by the hub's reader beside them (ADR-1688).

The hub's reader builds auto-merge's facts of a head (`agent_hub.automerge.hubfacts.build`); while the switch
`merge_executor` is on, `with_inputs` adds under `KEY`:

- `config`: the part of the trusted `.github/pr-guard.json` of the default branch the profile reads
  (`agent_hub.mergepolicy.profile`): `a38.exclude` and the lifecycle's `enabled`, `auto_ready` and
  `required_workflows`, and where the file names them its `light_workflows`, which the hub's own start of the light
  checks reads while the review records decide (`agent_hub.prflow.dispatch`), and its `conditional_workflows`
  (`agent_hub.prflow.start`); `{}` without the file. The facts are built only when the file reads (`hubfacts.Unbuilt`
  `config_invalid`), so a kept `config` is always the trusted one of the build.
- `release_gate`: the state on the head of every check a release into the base needs (`gate_state`;
  `assess.RELEASE_GATE_STATES`), which closes ADR-1658 D-6: the release gate (`GATE_STATUS`) of a base the
  organization's setting names (`agent_hub.automerge.mergerules`, `release_gate`) and every context the rulesets of the
  base require (`required_contexts`). The setting is the trusted source of the gate: a ruleset that does not name it -
  removed, disabled or never set - never makes it `none` (Review 2 of #1688 at d71606b). Null when the rules of the
  base (every page of them) or the checks of the head did not read completely.
- `gate_asked`: whether the setting asks for the release gate of the base, so that a check only a ruleset requires is
  never taken for a missing gate (`agent_hub.release.exception.completed`).

Paths, names of people and texts are not kept, only branch names, workflow paths of the trusted file and words (E-67).
A failure of the budget (`rules.read.HOLDING`) is raised like every other read of the build.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from agent_hub.automerge.rules import checks as check_rules
from agent_hub.automerge.rules import guard_config, methods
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
LIGHT_WORKFLOWS = "light_workflows"
"""The lifecycle's key of the light workflows dispatched after Review 1, kept only where the trusted file names it."""
CONDITIONAL_WORKFLOWS = "conditional_workflows"
"""The lifecycle's key of the workflows a base or a label requires, kept only where the trusted file names one: the
start of the light checks on facts of an earlier head must not read such a base as requiring none (`prflow.start`)."""
GATE_ASKED = "gate_asked"
"""The key below `KEY` that says whether the setting asked for the release gate of the base (module docstring)."""
GATE_STATUS = "release gate"
"""The overall commit status of a repository's own release gate workflow (ADR-1065, CONTRIBUTING.md "Merge"), which a
base with the setting `release_gate` waits for. Which repositories' releases wait for it is that setting alone, never a
constant here (`agent_hub.automerge.mergerules`; ADR-1153, amendments of 2026-12-26 and 2026-12-28)."""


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
        started = lifecycle.get(LIGHT_WORKFLOWS)
        if isinstance(started, list):
            kept["lifecycle"][LIGHT_WORKFLOWS] = [path for path in started if isinstance(path, str)]
        conditional = lifecycle.get(CONDITIONAL_WORKFLOWS)
        if isinstance(conditional, list) and conditional:
            kept["lifecycle"][CONDITIONAL_WORKFLOWS] = conditional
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


WORST_FIRST = ("failure", "missing", "pending", "success")


def _worst(states: set[str]) -> str:
    return next(state for state in WORST_FIRST if state in states)


def _one(context: str, runs: Sequence[Mapping[str, Any]], statuses: Sequence[Mapping[str, Any]], gate: bool) -> str:
    """The state of one required context on the head: the worse of the newest check run of that name and its newest
    status (the combined status lists the newest per context first); `missing` without either, and for a release gate
    (`gate`) without its status. A run without an ID has no place in that order and counts beside the newest one
    (`checks.undisplaced`). So does one that does not prove who posted it (`checks.APART`), and only against the
    context: its success proves nothing."""

    def state_of(run: Mapping[str, Any]) -> str:
        if run.get("status") != "completed":
            return "pending"
        return "success" if run.get("conclusion") == "success" else "failure"

    named = [run for run in runs if run.get("name") == context]
    found = {state_of(run) for run in named if run.get(check_rules.APART)} - {"success"}
    proven = [run for run in named if not run.get(check_rules.APART)]
    found |= {state_of(run) for run in check_rules.undisplaced([dict(run) for run in proven])}
    status = next((item for item in statuses if item.get("context") == context), None)
    if status is not None:
        state = status.get("state")
        found.add("success" if state == "success" else ("pending" if state == "pending" else "failure"))
    elif gate:
        found.add("missing")
    return _worst(found) if found else "missing"


def gate_state(
    contexts: Sequence[str],
    runs: Sequence[Mapping[str, Any]],
    statuses: Sequence[Mapping[str, Any]],
    *,
    gates: Collection[str] = (),
) -> str:
    """The state of the required contexts on the head (`assess.RELEASE_GATE_STATES`): `none` without one, else the
    worst of `failure`, `missing`, `pending`, `success`. `gates` are the release gates among them: each is a commit
    status of its repository's gate workflow, so a check run of the same name never stands in for it."""
    if not contexts:
        return "none"
    return _worst({_one(context, runs, statuses, context in gates) for context in contexts})


def _swallow(error: GitHubAppError) -> None:
    if is_holding(error):
        raise error


async def release_gate(read: Any, repo: str, base_ref: str, head: str, *, gated: Collection[str] = ()) -> str | None:
    """The state on `head` of the release gate of `base_ref` where the setting names it (`gated`) and of every check its
    rulesets require (module docstring); None when an answer does not read."""
    from agent_hub.automerge.hubfacts import check_lists  # noqa: PLC0415 - hubfacts imports this module

    try:
        # every page of the rules: a list GitHub would cut beyond `RULE_PAGES` is `invalid_answer`, so not read
        rules = await read.items(f"/repos/{repo}/rules/branches/{base_ref}", max_pages=RULE_PAGES)
    except GitHubAppError as error:
        _swallow(error)
        if not methods.without_rules(error):
            return None
        rules = []  # a repository that can have no rule requires no check; the setting may still ask for the gate
    gates = {GATE_STATUS} if base_ref in gated else set()
    try:
        contexts = tuple(sorted({*gates, *required_contexts(rules)}))
    except ValueError:
        return None
    if not contexts:
        return "none"
    lists = await check_lists(read, repo, head)
    # a check run that only shows a run stands in for no check, whatever it is called (ADR-3794)
    return None if lists is None else gate_state(contexts, check_rules.judged(lists[0]), lists[1], gates=gates)


async def with_inputs(read: Any, repo: str, built: Built, *, gated: Collection[str] = ()) -> Built:
    """`built` with the inputs of the merge assessment under `KEY` (module docstring); `gated` the bases of the
    repository whose releases wait for their gate by the organization's setting."""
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
    gate = await release_gate(read, repo, built.base_ref, built.head_sha, gated=gated)
    policy = {"config": config, "release_gate": gate, GATE_ASKED: built.base_ref in gated}
    return replace(built, facts={**built.facts, KEY: policy})
