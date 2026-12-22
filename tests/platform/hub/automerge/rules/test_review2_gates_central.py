"""ADR-1932 amendment of 2026-12-22 ("The gates are central"): the preferred Review 2 model of ADR-1882 takes effect
because the gates left the runner, never because `MINIMUM` rose.

`policy.gates_take_decision` is a fact of the release: every device the hub gives gate work takes the hub's Review 2
decision. `policy.GATE_WORK_MINIMUM` is 6 today, because a runner of version 6 (which takes the base's own
`review2_model` from its own policy) still gets gate work; it rises to `policy.REVIEW2_MODELS_RUNNER` (7) in the same
change that closes the last paths of such work. This module is red until that change is in, and it is a test of the
light check `platform-pr-check` (`tests/platform/light-consistency.json`), so no head merges before:

- no runner module of this release decides Ready (WP-29b, #1939): the allow-lists of
  `tests/platform/hub/device/test_runner_minimum_vm_only.py` hold no pending gate (`PENDING` empty), and the runner's
  Ready rule (`agent_runner.github.ready_rule`) no longer reads a review rule or a Review 2 model;
- `GATE_WORK_MINIMUM` is at least `REVIEW2_MODELS_RUNNER`, and the release decides the preferred model for `develop`;
- each gate-work path the hub still routes to a device refuses a runner below `GATE_WORK_MINIMUM`, wired into the real
  path (an AST scan, so a helper nobody calls does not count): check H3e (`agent_hub.operations.readying.decide`)
  calls `refuses_below_gate_work` and refuses a `github.update_pull_request` without `ready_target` from such a runner
  with `runner_outdated` (its `draft` is sealed, so every update of such a runner), and the function of
  `agent_hub.automerge.store` that hands the `ready` order to a device (`ready_by_device`) calls `orders_ready`; both
  helpers read `policy.GATE_WORK_MINIMUM`. `github.merge` already needs `merge_target` (check H3d, runner version 7),
  and the hub orders no device an auto-merge attempt (WP-29a).

The tests of the real paths themselves (check H3e with a runner of version 6 and one of an unknown version answers
`runner_outdated`; auto-merge sends such a runner no `ready` order) come with the change that adds the refusals.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
from pathlib import Path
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
READYING, STORE = "agent_hub.operations.readying", "agent_hub.automerge.store"
REFUSES, ORDERS = "refuses_below_gate_work", "orders_ready"


def _tree(module: str) -> ast.Module:
    """The syntax tree of `module`, read without importing it."""
    spec = importlib.util.find_spec(module)
    if spec is None or spec.origin is None:
        pytest.fail(f"{ORDER}: {module} does not exist yet")
    return ast.parse(Path(spec.origin).read_text("utf-8"))


def _functions(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    return {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)}


def _calls(node: ast.AST, name: str) -> bool:
    """`node` calls the function `name`, as a bare name or as an attribute (`readying.name(...)`)."""
    for call in ast.walk(node):
        if isinstance(call, ast.Call):
            called = call.func
            if (isinstance(called, ast.Name) and called.id == name) or (
                isinstance(called, ast.Attribute) and called.attr == name
            ):
                return True
    return False


def _reads_gate_work_minimum(node: ast.AST) -> bool:
    """`node` reads `policy.GATE_WORK_MINIMUM` at the time of the call (an attribute of the module, never a copy)."""
    return any(
        isinstance(found, ast.Attribute) and found.attr == "GATE_WORK_MINIMUM" and isinstance(found.ctx, ast.Load)
        for found in ast.walk(node)
    )


def _sets_ready_by_device(node: ast.AST) -> bool:
    return any(
        isinstance(found, ast.Assign)
        and any(isinstance(target, ast.Attribute) and target.attr == "ready_by_device" for target in found.targets)
        for found in ast.walk(node)
    )


def test_no_runner_module_of_this_release_decides_ready() -> None:
    """No runner module may still judge a Ready or a merge with a model of its own: `PENDING` of the runner scan is
    empty and the Ready rule reads nothing (module docstring)."""
    assert not minimum.PENDING, f"{ORDER}: runner gates still pending: {sorted(minimum.PENDING)}"
    reading = minimum.reading(minimum._modules())
    assert READY_RULE not in reading, f"{ORDER}: {READY_RULE} still decides Ready on the runner"


def test_the_release_gives_gate_work_only_to_runners_that_take_the_decision() -> None:
    """`GATE_WORK_MINIMUM` is at least `REVIEW2_MODELS_RUNNER`, so `gates_take_decision` holds while `MINIMUM` stays a
    VM-only minimum."""
    assert policy.GATE_WORK_MINIMUM >= policy.REVIEW2_MODELS_RUNNER, (
        f"{ORDER}: GATE_WORK_MINIMUM is {policy.GATE_WORK_MINIMUM}, below {policy.REVIEW2_MODELS_RUNNER}"
    )
    assert policy.gates_take_decision()


def test_the_release_decides_the_preferred_model_for_develop() -> None:
    """The release accepts the preferred program, every device the hub gives gate work takes the decision, and the hub
    names `gpt-6.3-astra` for `develop` - in its own decision and in `review2_models` of the device state - while the
    base's own model stays `claude-fable-5-2`."""
    develop = policy.load().rule.base("develop")
    assert develop is not None
    assert (develop.review2_model, develop.review2_preferred, develop.review2_program) == (FABLE, ASTRA, CODEX)
    assert acceptance.accepted(CODEX)
    assert policy.decide(develop) == (ASTRA, None), f"{ORDER}: the hub still decides {policy.decide(develop)}"
    assert policy.in_effect(CODEX)
    assert review2.models() == {"develop": ASTRA}


def test_check_h3e_refuses_gate_work_below_the_minimum_on_its_real_path() -> None:
    """`readying.decide` (check H3e) calls `refuses_below_gate_work`, which reads `policy.GATE_WORK_MINIMUM`, and the
    module answers `runner_outdated` (module docstring)."""
    functions = _functions(_tree(READYING))
    if "decide" not in functions or REFUSES not in functions:
        pytest.fail(f"{ORDER}: {READYING} has no decide or no {REFUSES}")
    assert _calls(functions["decide"], REFUSES), f"{ORDER}: {READYING}.decide does not call {REFUSES}"
    assert _reads_gate_work_minimum(functions[REFUSES]), f"{ORDER}: {REFUSES} does not read GATE_WORK_MINIMUM"
    assert getattr(importlib.import_module(READYING), "RUNNER_OUTDATED", None) == RUNNER_OUTDATED


def test_auto_merge_orders_no_ready_below_the_minimum_on_its_real_path() -> None:
    """The function of `agent_hub.automerge.store` that hands the `ready` order to a device (it sets `ready_by_device`)
    calls `orders_ready`, which reads `policy.GATE_WORK_MINIMUM` (module docstring)."""
    functions = _functions(_tree(STORE))
    if ORDERS not in functions:
        pytest.fail(f"{ORDER}: {STORE} has no {ORDERS}")
    setters = [name for name, node in functions.items() if _sets_ready_by_device(node)]
    assert setters, f"{ORDER}: no function of {STORE} sets ready_by_device"
    unguarded = [name for name in setters if not _calls(functions[name], ORDERS)]
    assert not unguarded, f"{ORDER}: {unguarded} hand the ready order without {ORDERS}"
    assert _reads_gate_work_minimum(functions[ORDERS]), f"{ORDER}: {ORDERS} does not read GATE_WORK_MINIMUM"


@pytest.mark.parametrize(("module", "function"), [(READYING, REFUSES), (STORE, ORDERS)])
def test_the_refusals_follow_the_gate_work_minimum(module: str, function: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both helpers count an unknown version as below and move with `policy.GATE_WORK_MINIMUM`, their single source."""
    found: Any = getattr(importlib.import_module(module) if importlib.util.find_spec(module) else None, function, None)
    if not callable(found):
        pytest.fail(f"{ORDER}: {module}.{function} is missing")
    refusing = function == REFUSES
    monkeypatch.setattr(policy, "GATE_WORK_MINIMUM", policy.REVIEW2_MODELS_RUNNER)
    lowest = policy.REVIEW2_MODELS_RUNNER
    for version, below in ((None, True), (lowest - 1, True), (lowest, False), (lowest + 5, False)):
        assert bool(found(version)) is (below if refusing else not below), (module, version)
    monkeypatch.setattr(policy, "GATE_WORK_MINIMUM", lowest + 1)
    assert bool(found(lowest)) is refusing
