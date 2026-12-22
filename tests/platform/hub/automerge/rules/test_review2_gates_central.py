"""ADR-1932 amendment of 2026-12-22 ("The gates are central"): the preferred Review 2 model of ADR-1882 takes effect
because the gates left the runner, never because `MINIMUM` rose.

`policy.gates_take_decision` is a fact of the release: every device the hub gives gate work takes the hub's Review 2
decision. It holds only while both of its halves hold, and this module fails as soon as one does not:

- no runner module of this release decides Ready (WP-29b, #1939): the allow-lists of
  `tests/platform/hub/device/test_runner_minimum_vm_only.py` hold no pending gate (`PENDING` empty), and the runner's
  Ready rule (`agent_runner.github.ready_rule`) no longer reads a review rule or a Review 2 model;
- each gate-work path the hub still routes to a device refuses a runner below `policy.GATE_WORK_MINIMUM`, which a
  runner of version 6 is (it takes the base's own `review2_model` from its own policy): a session's
  `github.update_pull_request` without `ready_target` (check H3e, `agent_hub.operations.readying`, refused
  `runner_outdated`: its `draft` is sealed, so every update of such a runner) and the `ready` order of auto-merge
  (`agent_hub.automerge.store`). `github.merge` already needs `merge_target` (check H3d, runner version 7), and the hub
  orders no device an auto-merge attempt (WP-29a).

The order is mechanical: this module stays red until #1939 is merged into develop and develop into this branch, and
the two refusals are added there; only then may the preferred model take effect. The shipped decision itself - the
release accepts `codex-app-server` and names `gpt-6.3-astra` for `develop` - is pinned here as well.
"""

from __future__ import annotations

import importlib
from types import ModuleType
from typing import Any

import pytest

from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy
from agent_hub.sessions import review2
from tests.platform.hub.device import test_runner_minimum_vm_only as minimum

ORDER = "merge #1939 first, then add the refusals"
"""The message of every failure of the mechanical order (module docstring)."""
READY_RULE = "agent_runner.github.ready_rule"
ASTRA, FABLE, CODEX = "gpt-6.3-astra", "claude-fable-5-2", "codex-app-server"
RUNNER_OUTDATED = "runner_outdated"


def _module(name: str) -> ModuleType:
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as missing:
        pytest.fail(f"{ORDER}: {name} does not exist yet ({missing})")


def _function(module: ModuleType, name: str) -> Any:
    found = getattr(module, name, None)
    if not callable(found):
        pytest.fail(f"{ORDER}: {module.__name__}.{name} is missing")
    return found


def test_no_runner_module_of_this_release_decides_ready() -> None:
    """While the hub takes its Review 2 decision as every device's (`gates_take_decision`), no runner module may still
    judge a Ready or a merge with a model of its own: `PENDING` of the runner scan is empty and the Ready rule reads
    nothing (module docstring)."""
    assert policy.gates_take_decision()
    assert not minimum.PENDING, f"{ORDER}: runner gates still pending: {sorted(minimum.PENDING)}"
    reading = minimum.reading(minimum._modules())
    assert READY_RULE not in reading, f"{ORDER}: {READY_RULE} still decides Ready on the runner"


@pytest.mark.parametrize(
    ("module", "function"),
    [("agent_hub.operations.readying", "refuses_below_gate_work"), ("agent_hub.automerge.store", "orders_ready")],
)
def test_every_gate_work_path_refuses_a_runner_below_the_gate_work_minimum(
    module: str, function: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The two paths that still hand a device gate work read `policy.GATE_WORK_MINIMUM` as their single source: H3e
    refuses a `github.update_pull_request` without `ready_target` from a runner below it (`refuses_below_gate_work`
    true, with `runner_outdated`), and auto-merge orders no `ready` to such a runner (`orders_ready` false); an
    unknown version counts as below (module docstring)."""
    found = _function(_module(module), function)
    below = module.endswith("readying")
    lowest = policy.GATE_WORK_MINIMUM
    for version, refused in ((None, True), (lowest - 1, True), (lowest, False), (lowest + 5, False)):
        assert bool(found(version)) is (refused if below else not refused), (module, version)
    monkeypatch.setattr(policy, "GATE_WORK_MINIMUM", lowest + 1)  # the single source moves the boundary
    assert bool(found(lowest)) is below
    if below:
        assert getattr(_module(module), "RUNNER_OUTDATED", None) == RUNNER_OUTDATED, f"{ORDER}: no runner_outdated"


def test_the_release_decides_the_preferred_model_for_develop() -> None:
    """The release accepts the preferred program, every device the hub gives gate work takes the decision, and the hub
    names `gpt-6.3-astra` for `develop` - in its own decision and in `review2_models` of the device state - while the
    base's own model stays `claude-fable-5-2` and `MINIMUM` does not rise for it."""
    develop = policy.load().rule.base("develop")
    assert develop is not None
    assert (develop.review2_model, develop.review2_preferred, develop.review2_program) == (FABLE, ASTRA, CODEX)
    assert acceptance.accepted(CODEX)
    assert policy.GATE_WORK_MINIMUM >= policy.REVIEW2_MODELS_RUNNER
    assert policy.gates_take_decision()
    assert policy.in_effect(CODEX)
    assert policy.decide(develop) == (ASTRA, None)
    assert review2.models() == {"develop": ASTRA}
