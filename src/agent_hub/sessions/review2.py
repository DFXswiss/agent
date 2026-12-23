"""The hub's Review 2 model of each base, as the device state names it (ADR-1882; rule E-76, ADR-820).

`review2_models` of `GET /v1/device/state`: per base of the approval policy that names a preferred Review 2 model, the
model the hub decided Review 2 must name now (`agent_hub.automerge.rules.policy.Policy.decisions`: the preferred model
while the release's acceptance artifact names its program accepted and every device the hub gives gate work takes the
decision, ADR-1932 section 2 as amended on 2026-12-22, `policy.gates_take_decision`, else the base's `review2_model`).
The gates of a runner from version 7 until WP-29b (#1939) take it (`agent_runner.github.review2_decision`) and decide
nothing of their own; a runner since WP-29b runs no such gate, and one below `policy.GATE_WORK_MINIMUM` gets no gate
work. A policy that does not load
names nothing, and the device then refuses every merge into such a base (`review_unreadable`), as it would without a
decision.

The decision is a fact of the hub's release - the shipped policy, the acceptance artifact and whether every device the
hub gives gate work takes the decision (`policy.gates_take_decision`, from the minimum runner version
`agent_hub.device.runner_version.MINIMUM` and the lowest runner version of gate work `policy.GATE_WORK_MINIMUM`) -, the
same for every device and every request: it is decided once per process (`_DECIDED`, keyed by these three inputs, so a
test that hands the hub another policy, acceptance or `gates_take_decision` gets its own decision, and a release that
flips `gates_take_decision` decides anew), and no request parses the policy again or runs a statement for it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

from agent_hub.agents import acceptance, review2_fallback
from agent_hub.automerge.rules import policy

FIELD = "review2_models"
FALLBACKS = review2_fallback.FIELD
"""`review2_fallbacks` of the device state (ADR-1882 amendment of 2026-12-23, `fallbacks`)."""
_DECIDED: dict[tuple[int, Callable[[str], bool], bool], Mapping[str, str]] = {}
"""The decision per shipped policy, acceptance and whether every device the hub gives gate work takes it
(`policy.gates_take_decision`, module docstring)."""


def models() -> dict[str, str]:
    """`review2_models` of the device state (module docstring)."""
    key: tuple[int, Any, bool] = (id(policy.SHIPPED), acceptance.accepted, policy.gates_take_decision())
    found = _DECIDED.get(key)
    if found is None:
        try:
            found = MappingProxyType(policy.load().decisions())
        except ValueError:
            found = MappingProxyType({})
        _DECIDED.clear()  # one release has one decision: a test's other inputs replace it, nothing piles up
        _DECIDED[key] = found
    return dict(found)


def fallbacks(connection: Any, tasks: list[Any]) -> dict[str, dict[str, str]]:
    """`review2_fallbacks` of the device state (ADR-1882 amendment of 2026-12-23): per task of `tasks` whose Review 2
    fell back to the base's model, the newest reason, the model it ran on and the preferred model
    (`review2_fallback.of_tasks`, one statement). Visible for the device and through it for the platform's views; no
    gate of the device reads it."""
    return review2_fallback.of_tasks(connection, tasks)


TASK_MODELS = review2_fallback.TASK_MODELS
"""`review2_task_models` of the device state (ADR-1882, second amendment of 2026-12-23, `task_models`)."""


def task_models(connection: Any, tasks: list[Any]) -> dict[str, dict[str, str]]:
    """`review2_task_models` of the device state (ADR-1882, second amendment of 2026-12-23): per task of `tasks` none of
    whose accesses can start a preferred Review 2 model in effect, that model with the base's `review2_model` the hub
    decided for the task's pull requests instead (`review2_fallback.task_models`). The device names that model in
    `github.get_pull_request` for a session of the task (`agent_runner.github.review2_decision.for_task`); every gate
    of the hub counts it (`review2_fallback.models_of_pulls`)."""
    return review2_fallback.task_models(connection, tasks)


def fallbacks_and_task_models(connection: Any, tasks: list[Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """`fallbacks` and `task_models` of `tasks` in the one statement the device state runs for both
    (`review2_fallback.of_tasks_and_models`, ADR-1191)."""
    return review2_fallback.of_tasks_and_models(connection, tasks)
