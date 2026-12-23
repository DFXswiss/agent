"""The hub's decision of the Review 2 model of a base, as the device takes it (ADR-1882; rule E-76, ADR-820).

A base of the approval policy may name a preferred Review 2 model beside its `review2_model`
(`approval_policy.BaseRule.review2_preferred`). Which of the two Review 2 must name now is the hub's decision alone
(`agent_hub.automerge.rules.policy.decide`, from the release's acceptance record and whether every device the hub
gives gate work takes the decision, ADR-1932 section 2): the hub names it in the device state
(`review2_models`: base -> model, `agent_hub.sessions.review2`), and the device's gates - the merge's review rule, the
auto-merge attempt the hub ordered, the Ready rule and the facts of a merged pull request (`review_rule.requirement`) -
take it from there and decide nothing of their own.

- A base without a preferred model: its `review2_model`, as before; no device state is needed.
- A base with one: the model the newest device state names for the base, which must be one of the base's two models.
  Everything else is `DecisionMissing` (`MISSING`, `decision_missing review2_models`, ADR-820 sections 4 and 5): no
  device state yet (after a restart, before the hub answered), a device state without `review2_models` (a hub before
  ADR-1882, or a state of another form), no entry for the base, or another value. The gates then refuse visibly and
  never take a model of the device's own - also not the base's `review2_model`.

`take` is called with every device state the runner receives (`agent_runner.sessions.reconcile.sessions_step`).

**A task that cannot start the preferred model** (ADR-1882, second amendment of 2026-12-23): the device state also
names, per task of the device's sessions none of whose accesses can start a preferred model in effect, the base's model
the hub decided for that task's pull requests (`review2_task_models`: task -> {preferred: model},
`agent_hub.agents.review2_fallback.task_models`). `for_task` names that model where the base's decision names the
preferred one and the task's entry maps it to the base's `review2_model`; anything else is the base's decision
(`model`). It is the model `github.get_pull_request` names for a session of the task; the hub's gates count it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.github.approval_policy import PolicyInvalid

FIELD = "review2_models"
TASK_FIELD = "review2_task_models"
_UNSET: Any = object()
_HELD: list[Any] = [_UNSET]
"""The `review2_models` of the newest device state: `_UNSET` before the first, `{}` for a state that names none."""
_TASKS: list[dict[str, dict[str, str]]] = [{}]
"""The `review2_task_models` of the newest device state (module docstring); `{}` before the first, for a state of an
older hub without it and for one of another form."""
MISSING = (
    "decision_missing review2_models: the platform's Review 2 model of this base is not known on this device yet, so"
    " nothing that depends on it passes; try again in a minute, and when it stays, tell the person"
)
"""The sentence of every refusal while the hub's decision is not known (printable ASCII)."""


class DecisionMissing(PolicyInvalid):
    """The hub's decision of a base's Review 2 model is not known on this device (module docstring): every caller
    treats it as a policy that does not load, so the gates refuse (`review_unreadable`, with `MISSING`) and the facts
    read `unread`."""


def take(desired: Mapping[str, Any] | None) -> None:
    """Keep the decision of the device state `desired` (None: no state, nothing changes); a state without the field,
    or with a value of another form, names no decision."""
    if desired is None:
        return
    found = desired.get(FIELD)
    _HELD[0] = dict(found) if isinstance(found, Mapping) else {}
    tasks = desired.get(TASK_FIELD)
    _TASKS[0] = (
        {
            str(task): {str(preferred): str(model) for preferred, model in models.items()}
            for task, models in tasks.items()
            if isinstance(models, Mapping)
        }
        if isinstance(tasks, Mapping)
        else {}
    )


def forget() -> None:
    """Back to no device state (tests, a restart)."""
    _HELD[0] = _UNSET
    _TASKS[0] = {}


def model(name: str, base: Any) -> str | None:
    """The model Review 2 into the base `name` must name now (module docstring); `DecisionMissing` when the hub's
    decision is needed and not known."""
    preferred = getattr(base, "review2_preferred", None)
    fallback = getattr(base, "review2_model", None)
    if preferred is None:
        return fallback
    held = _HELD[0]
    if held is _UNSET:
        raise DecisionMissing("no device state yet")
    found = held.get(name)
    if found not in (fallback, preferred):
        raise DecisionMissing(f"review2_models names no model of the base {name}")
    return str(found)


def for_task(name: str, base: Any, task: str | None) -> str | None:
    """The model Review 2 into the base `name` must name now for a pull request of `task` (module docstring, "A task
    that cannot start the preferred model"): the base's `review2_model` where the base's decision (`model`) names the
    preferred model and the hub named the task as one that cannot start it, else the base's decision;
    `DecisionMissing` as `model`."""
    decided = model(name, base)
    preferred = getattr(base, "review2_preferred", None)
    fallback = getattr(base, "review2_model", None)
    if task is None or preferred is None or decided != preferred:
        return decided
    named = _TASKS[0].get(str(task), {}).get(preferred)
    return fallback if named is not None and named == fallback else decided
