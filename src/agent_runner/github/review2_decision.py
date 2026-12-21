"""The hub's decision of the Review 2 model of a base, as the device takes it (ADR-1882; rule E-76, ADR-820).

A base of the approval policy may name a preferred Review 2 model beside its `review2_model`
(`approval_policy.BaseRule.review2_preferred`). Which of the two Review 2 must name now is the hub's decision alone
(`agent_hub.automerge.rules.policy.decide`, from the release's acceptance record): the hub names it in the device state
(`review2_models`: base -> model, `agent_hub.sessions.review2`), and the device's gates - the merge's review rule, the
auto-merge attempt the hub ordered, the Ready rule and the facts of a merged pull request (`review_rule.requirement`) -
take it from there and decide nothing of their own.

- A base without a preferred model: its `review2_model`, as before; no device state is needed.
- A base with one:
  - no device state yet (after a restart, before the hub answered): `DecisionMissing` - the gates refuse as
    `review_unreadable`, never a model of the device's own;
  - a device state without `review2_models` (a hub before ADR-1882, which knows no preferred model and so requires the
    base's `review2_model`): the base's `review2_model`;
  - a device state with it: the model it names for the base, which must be one of the base's two models; any other
    value, or no entry for the base, is `DecisionMissing`.

`take` is called with every device state the runner receives (`agent_runner.sessions.reconcile.sessions_step`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_runner.github.approval_policy import PolicyInvalid

FIELD = "review2_models"
_UNSET: Any = object()
_HELD: list[Any] = [_UNSET]
"""The `review2_models` of the newest device state: `_UNSET` before the first, None for a hub that names none."""


class DecisionMissing(PolicyInvalid):
    """The hub's decision of a base's Review 2 model is not known on this device (module docstring): every caller
    treats it as a policy that does not load, so the gates refuse (`review_unreadable`) and the facts read `unread`."""


def take(desired: Mapping[str, Any] | None) -> None:
    """Keep the decision of the device state `desired` (None: no state, nothing changes)."""
    if desired is None:
        return
    found = desired.get(FIELD)
    _HELD[0] = dict(found) if isinstance(found, Mapping) else (None if FIELD not in desired else {})


def forget() -> None:
    """Back to no device state (tests, a restart)."""
    _HELD[0] = _UNSET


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
    if held is None:
        return fallback
    found = held.get(name)
    if found not in (fallback, preferred):
        raise DecisionMissing(f"review2_models names no model of the base {name}")
    return str(found)
