"""ADR-1932 amendment of 2026-12-22 ("The gates are central"): the preferred Review 2 model of ADR-1882 takes effect
because the gates left the runner, never because `MINIMUM` rose.

`policy.gates_take_decision` is a fact of the release: every device the hub gives gate work takes the hub's Review 2
decision. It turns true when a change raises `policy.GATE_WORK_MINIMUM` to `policy.REVIEW2_MODELS_RUNNER` (7) while
`MINIMUM` stays 6. This module is a test of the light check `platform-pr-check`
(`tests/platform/light-consistency.json`) and holds the half that fits the constant of the release (`strict`):

- while `GATE_WORK_MINIMUM` is below 7 (the pin, `pin_problems`): a runner of version 6 still gets gate work and takes
  the base's own `review2_model` from its own policy, so the hub must decide exactly that model for `develop`, in its
  own decision and in `review2_models` of the device state;
- once a change raises it to 7 (the strict half, `strict_problems`), the light check `check` is red on that change until
  all of this holds (#1939 and the hub's refusals of gate work first). The hub's own merges (`github.merge`,
  auto-merge) need the light checks on the head; GitHub holds no merge by hand on them (ADR-1921), so a person who
  merges that change keeps the order its pull request states:
  - no runner module of this release decides Ready (WP-29b, #1939): the allow-lists of
    `tests/platform/hub/device/test_runner_minimum_vm_only.py` hold no pending gate (`PENDING` empty), and the
    runner's Ready rule (`agent_runner.github.ready_rule`) reads no review rule and no Review 2 model;
  - the release decides the preferred model for `develop`;
  - each gate-work path the hub still routes to a device refuses a runner below `GATE_WORK_MINIMUM`, wired into the
    real path (an AST scan, so a helper nobody calls does not count, `wiring_problems`): check H3e
    (`agent_hub.operations.readying.decide`) calls `refuses_below_gate_work` and the module names `RUNNER_OUTDATED`,
    and every function of `agent_hub.automerge.store` that hands the `ready` order to a device (it sets
    `ready_by_device`) calls `orders_ready`; both helpers read `policy.GATE_WORK_MINIMUM` at the call, and they answer
    by it (`behaviour_problems`): `refuses_below_gate_work` is true for an unknown version and one below the constant
    and false from it, `orders_ready` the inverse, also with the constant raised by one.
    `github.merge` already needs `merge_target` (check H3d, runner version 7), and the hub orders no device an
    auto-merge attempt (WP-29a).

The real paths of the refusals are tested with the hub and PostgreSQL by the change that adds them.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from agent_hub.agents import acceptance
from agent_hub.automerge.rules import policy
from agent_hub.device import runner_version
from agent_hub.sessions import review2
from tests.platform.hub.device import test_runner_minimum_vm_only as minimum

ORDER = "merge #1939 first, then add the refusals"
"""The prefix of every finding of the strict half (module docstring)."""
READY_RULE = "agent_runner.github.ready_rule"
ASTRA, FABLE, CODEX = "gpt-6.3-astra", "claude-fable-5-2", "codex-app-server"
READYING, STORE = "agent_hub.operations.readying", "agent_hub.automerge.store"
REFUSES, ORDERS = "refuses_below_gate_work", "orders_ready"
Functions = dict[str, ast.FunctionDef | ast.AsyncFunctionDef]


def strict() -> bool:
    """Whether the release raised `GATE_WORK_MINIMUM` to `REVIEW2_MODELS_RUNNER`, so the strict half holds."""
    return policy.GATE_WORK_MINIMUM >= policy.REVIEW2_MODELS_RUNNER


def _tree(module: str) -> ast.Module | None:
    """The syntax tree of `module`, read without importing it; None when the module does not exist."""
    spec = importlib.util.find_spec(module)
    if spec is None or spec.origin is None:
        return None
    return ast.parse(Path(spec.origin).read_text("utf-8"))


def _functions(tree: ast.Module) -> Functions:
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


def _names_runner_outdated(tree: ast.Module) -> bool:
    """The module assigns `RUNNER_OUTDATED = "runner_outdated"` at its top level."""
    return any(
        isinstance(node, ast.Assign | ast.AnnAssign)
        and any(
            isinstance(target, ast.Name) and target.id == "RUNNER_OUTDATED"
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        )
        and isinstance(node.value, ast.Constant)
        and node.value.value == "runner_outdated"
        for node in tree.body
    )


def wiring_problems(readying: ast.Module | None, store: ast.Module | None) -> list[str]:
    """Why the refusals of gate work are not wired into their real paths (module docstring); empty when they are."""
    found: list[str] = []
    if readying is None:
        found.append(f"{READYING} does not exist")
    else:
        functions = _functions(readying)
        if "decide" not in functions or not _calls(functions["decide"], REFUSES):
            found.append(f"{READYING}.decide does not call {REFUSES}")
        if REFUSES not in functions or not _reads_gate_work_minimum(functions[REFUSES]):
            found.append(f"{READYING}.{REFUSES} is missing or does not read GATE_WORK_MINIMUM")
        if not _names_runner_outdated(readying):
            found.append(f"{READYING} names no RUNNER_OUTDATED")
    if store is None:
        found.append(f"{STORE} does not exist")
    else:
        functions = _functions(store)
        setters = [name for name, node in functions.items() if _sets_ready_by_device(node)]
        if not setters:
            found.append(f"no function of {STORE} sets ready_by_device")
        found += [
            f"{STORE}.{name} hands the ready order without {ORDERS}"
            for name in setters
            if not _calls(functions[name], ORDERS)
        ]
        if ORDERS not in functions or not _reads_gate_work_minimum(functions[ORDERS]):
            found.append(f"{STORE}.{ORDERS} is missing or does not read GATE_WORK_MINIMUM")
    return found


Helper = Callable[[int | None], Any]


def behaviour_problems(refuses: Helper | None, orders: Helper | None) -> list[str]:
    """Why the two helpers do not answer by `policy.GATE_WORK_MINIMUM` (module docstring): each is called with an
    unknown version, `REVIEW2_MODELS_RUNNER - 1`, `REVIEW2_MODELS_RUNNER` and `REVIEW2_MODELS_RUNNER + 5`, once with the
    release's constant and once with it raised by one (restored afterwards); one finding per wrong answer, and one per
    missing helper. `refuses_below_gate_work` is true for an unknown version and one below the constant, `orders_ready`
    the inverse."""
    found: list[str] = []
    helpers = ((REFUSES, refuses, True), (ORDERS, orders, False))
    found += [f"{name} is missing" for name, helper, _below in helpers if helper is None]
    versions = (None, policy.REVIEW2_MODELS_RUNNER - 1, policy.REVIEW2_MODELS_RUNNER, policy.REVIEW2_MODELS_RUNNER + 5)
    kept = policy.GATE_WORK_MINIMUM
    try:
        for lowest in (kept, kept + 1):
            policy.GATE_WORK_MINIMUM = lowest
            for name, helper, below_answer in helpers:
                if helper is None:
                    continue
                for version in versions:
                    below = version is None or version < lowest
                    expected = below_answer if below else not below_answer
                    answered = helper(version)
                    if answered is not expected:
                        found.append(f"{name}({version}) is {answered!r} with GATE_WORK_MINIMUM {lowest}")
    finally:
        policy.GATE_WORK_MINIMUM = kept
    return found


def _helper(module: str, name: str) -> Helper | None:
    """The helper `name` of `module`, imported; None when the module or the helper does not exist."""
    if importlib.util.find_spec(module) is None:
        return None
    found = getattr(importlib.import_module(module), name, None)
    return found if callable(found) else None


def _develop() -> policy.BaseRule:
    develop = policy.load().rule.base("develop")
    assert develop is not None
    assert (develop.review2_model, develop.review2_preferred, develop.review2_program) == (FABLE, ASTRA, CODEX)
    return develop


def pin_problems() -> list[str]:
    """While a runner of version 6 still gets gate work: why the hub does not decide the base's own model (module
    docstring); empty when it does."""
    develop, found = _develop(), []
    if policy.gates_take_decision():
        found.append("gates_take_decision is true although a runner below 7 still gets gate work")
    if policy.decide(develop)[0] != develop.review2_model:
        found.append(f"the hub decides {policy.decide(develop)} instead of the base's {develop.review2_model}")
    if review2.models() != {"develop": develop.review2_model}:
        found.append(f"review2_models of the device state is {review2.models()}")
    return found


@cache
def _readings() -> frozenset[str]:
    """The modules the scan of the runner and the guest finds, once for the tests of this file: no test changes a source."""
    return frozenset(minimum.reading(minimum._modules()))


def strict_problems() -> list[str]:
    """Once `GATE_WORK_MINIMUM` is raised: everything that keeps the preferred model from taking effect safely (module
    docstring), each finding prefixed with `ORDER`; empty when nothing does."""
    found: list[str] = []
    if minimum.PENDING:
        found.append(f"runner gates still pending: {sorted(minimum.PENDING)}")
    if READY_RULE in _readings():
        found.append(f"{READY_RULE} still decides Ready on the runner")
    develop = _develop()
    if not acceptance.accepted(CODEX):
        found.append(f"the release does not accept {CODEX}")
    if not policy.gates_take_decision() or policy.decide(develop) != (ASTRA, None):
        found.append(f"the hub decides {policy.decide(develop)}")
    if review2.models() != {"develop": ASTRA}:
        found.append(f"review2_models of the device state is {review2.models()}")
    found += wiring_problems(_tree(READYING), _tree(STORE))
    refuses, orders = _helper(READYING, REFUSES), _helper(STORE, ORDERS)
    if refuses is not None and orders is not None:  # a missing helper is named by the wiring scan
        found += behaviour_problems(refuses, orders)
    return [f"{ORDER}: {finding}" for finding in found]


def test_the_half_of_this_release_holds() -> None:
    """The pin while `GATE_WORK_MINIMUM` is below 7, the strict half once a change raised it (module docstring)."""
    found = strict_problems() if strict() else pin_problems()
    assert not found, found


def test_the_constant_chooses_the_half(monkeypatch: pytest.MonkeyPatch) -> None:
    """Below `REVIEW2_MODELS_RUNNER` the pin applies, from it the strict half: the change that raises the constant
    switches this guard to the strict half in the same head."""
    monkeypatch.setattr(policy, "GATE_WORK_MINIMUM", policy.REVIEW2_MODELS_RUNNER - 1)
    assert not strict()
    monkeypatch.setattr(policy, "GATE_WORK_MINIMUM", policy.REVIEW2_MODELS_RUNNER)
    assert strict()


def test_the_pin_holds_while_a_runner_below_seven_gets_gate_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """With `GATE_WORK_MINIMUM` below 7 (and `MINIMUM` below 7) the hub decides the base's own model, also when the
    release accepts the preferred program: what a runner of version 6 takes itself."""
    monkeypatch.setattr(policy, "GATE_WORK_MINIMUM", policy.REVIEW2_MODELS_RUNNER - 1)
    monkeypatch.setattr(runner_version, "MINIMUM", policy.REVIEW2_MODELS_RUNNER - 1)
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == CODEX)
    assert pin_problems() == []


def test_the_pin_turns_red_once_every_runner_the_hub_expects_takes_the_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With `GATE_WORK_MINIMUM` below 7 but `MINIMUM` at 7 and the program accepted, the hub decides the preferred
    model: the pin names `gates_take_decision`, the hub's decision and `review2_models` (it is red for each)."""
    monkeypatch.setattr(policy, "GATE_WORK_MINIMUM", policy.REVIEW2_MODELS_RUNNER - 1)
    monkeypatch.setattr(runner_version, "MINIMUM", policy.REVIEW2_MODELS_RUNNER)
    monkeypatch.setattr(acceptance, "accepted", lambda program: program == CODEX)
    found = pin_problems()
    assert len(found) == 3, found
    assert "gates_take_decision" in found[0]
    assert found[1].startswith("the hub decides")
    assert ASTRA in found[1]
    assert found[2].startswith("review2_models of the device state")
    assert ASTRA in found[2]


WIRED_READYING = """
from agent_hub.automerge.rules import policy

RUNNER_OUTDATED = "runner_outdated"

def refuses_below_gate_work(version):
    return version is None or version < policy.GATE_WORK_MINIMUM

def decide(facts, runner):
    return RUNNER_OUTDATED if refuses_below_gate_work(runner()) else None
"""
WIRED_STORE = """
from agent_hub.automerge.rules import policy

def orders_ready(version):
    return version is not None and version >= policy.GATE_WORK_MINIMUM

def _readied(decision, runner):
    if orders_ready(runner):
        decision.ready_by_device = True
"""
"""Sources of the two modules with both refusals wired, as the change that adds them must write them."""


def _compiled(source: str) -> dict[str, Any]:
    """The namespace of `source`, run as a module (its `policy` is the real one)."""
    namespace: dict[str, Any] = {}
    exec(compile(source, "<wired>", "exec"), namespace)
    return namespace


def test_the_strict_half_fails_without_the_wiring() -> None:
    """The scan of the strict half finds nothing in wired sources and names every missing piece in unwired ones: a
    helper that exists but is never called, a ready order handed without `orders_ready`, a helper that reads a copy of
    the constant, a missing module, and develop's modules before the refusals."""
    assert wiring_problems(ast.parse(WIRED_READYING), ast.parse(WIRED_STORE)) == []
    uncalled = WIRED_READYING.replace("if refuses_below_gate_work(runner()) else None", "if runner() else None")
    unguarded = WIRED_STORE.replace(
        "    if orders_ready(runner):\n        decision", "    if runner:\n        decision"
    )
    copied = WIRED_STORE.replace("version >= policy.GATE_WORK_MINIMUM", "version >= 7")
    unnamed = WIRED_READYING.replace('RUNNER_OUTDATED = "runner_outdated"', 'RUNNER_OUTDATED = "params_invalid"')
    assert wiring_problems(ast.parse(uncalled), ast.parse(WIRED_STORE)) == [
        f"{READYING}.decide does not call {REFUSES}"
    ]
    assert wiring_problems(ast.parse(WIRED_READYING), ast.parse(unguarded)) == [
        f"{STORE}._readied hands the ready order without {ORDERS}"
    ]
    assert wiring_problems(ast.parse(WIRED_READYING), ast.parse(copied)) == [
        f"{STORE}.{ORDERS} is missing or does not read GATE_WORK_MINIMUM"
    ]
    assert wiring_problems(ast.parse(unnamed), ast.parse(WIRED_STORE)) == [f"{READYING} names no RUNNER_OUTDATED"]
    assert wiring_problems(None, None) == [f"{READYING} does not exist", f"{STORE} does not exist"]
    refuses, orders = _compiled(WIRED_READYING)[REFUSES], _compiled(WIRED_STORE)[ORDERS]
    assert behaviour_problems(refuses, orders) == []
    assert behaviour_problems(None, None) == [f"{REFUSES} is missing", f"{ORDERS} is missing"]
    # two broken helpers that read the constant, so the wiring scan alone lets them pass
    open_door = WIRED_STORE.replace(
        "version is not None and version >= policy.GATE_WORK_MINIMUM",
        "version is None or version >= policy.GATE_WORK_MINIMUM",
    )
    never = WIRED_READYING.replace(
        "version is None or version < policy.GATE_WORK_MINIMUM",
        "version is not None and policy.GATE_WORK_MINIMUM > 99",
    )
    assert wiring_problems(ast.parse(WIRED_READYING), ast.parse(open_door)) == []
    assert wiring_problems(ast.parse(never), ast.parse(WIRED_STORE)) == []
    assert behaviour_problems(refuses, _compiled(open_door)[ORDERS]) == [
        f"{ORDERS}(None) is True with GATE_WORK_MINIMUM {policy.GATE_WORK_MINIMUM}",
        f"{ORDERS}(None) is True with GATE_WORK_MINIMUM {policy.GATE_WORK_MINIMUM + 1}",
    ]
    kept = policy.GATE_WORK_MINIMUM
    versions = (None, policy.REVIEW2_MODELS_RUNNER - 1, policy.REVIEW2_MODELS_RUNNER, policy.REVIEW2_MODELS_RUNNER + 5)
    # it refuses nobody: wrong for every version below the constant and for an unknown one, at both constants
    assert behaviour_problems(_compiled(never)[REFUSES], orders) == [
        f"{REFUSES}({version}) is False with GATE_WORK_MINIMUM {lowest}"
        for lowest in (kept, kept + 1)
        for version in versions
        if version is None or version < lowest
    ]
    assert kept == policy.GATE_WORK_MINIMUM  # restored
    store = _tree(STORE)
    if store is not None and ORDERS not in _functions(store):
        # develop before the change that adds the refusals: the strict half would name the missing wiring
        assert wiring_problems(_tree(READYING), store)


def test_the_strict_half_is_red_until_everything_holds(monkeypatch: pytest.MonkeyPatch) -> None:
    """With the constant raised on a tree that lacks any piece of the strict half, the guard names it with `ORDER`."""
    monkeypatch.setattr(policy, "GATE_WORK_MINIMUM", policy.REVIEW2_MODELS_RUNNER)
    found = strict_problems()
    complete = not minimum.PENDING and not wiring_problems(_tree(READYING), _tree(STORE))
    assert complete or (found and all(finding.startswith(f"{ORDER}: ") for finding in found)), found
