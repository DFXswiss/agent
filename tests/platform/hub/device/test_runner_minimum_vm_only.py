"""U-HUB-device: the hub's minimum runner version rises for VM operation only (owner, 2026-12-21; rule E-78, ADR-538,
ADR-820; `agent_hub.device.runner_version`, "The minimum rises for VM operation only").

The owner's words: „sowas hat nichts auf einem runner software verloren, runner sind lim vm runner, sie lassen eine lim
vm laufen“. A business rule must never need a runner release: ADR-1882 raised the minimum to 7 for `review2_models`, the
hub went live before the runners, and no new session of the DFX organization started.

What fails here:

- a runner version without its reason in `RAISES`, or a reason of an unknown kind;
- a `MINIMUM` whose reason is not of the kind `VM` - a hub change that needs a runner change for anything but running,
  stopping, sizing or connecting Lima VMs;
- while `policy.gates_take_decision` is false: a Review 2 model that a runner of version 6, whose GitHub gates take the
  base's `review2_model` themselves, would not take - the preferred model of a base can only take effect once those
  gates no longer run on a runner (the hub's own condition since #1986, `policy.gates_take_decision`);
- while the minimum is below `runner_version.DECISIONS_VERSION` (ADR-820 WP-00): a platform or kind default of
  `decisions` the migrations store that is not the former runner default, which an older runner keeps;
- a `DECISIONS_VERSION` that is not the number of its raise file `ADR-820.json` in merge order (develop's history
  where the checkout has it);
- a module of the runner or the guest (`agent_runner`, `agent_guest`) outside `ALLOWED` that decides which reviews,
  which Review 2 model or which light checks a merge or Ready needs: it imports the runner's review rule, light-check
  rule or Review 2 decision (`GATES`), or reads a Review 2 model key of the approval policy or the device state
  (`MODEL_NAMES`) - so a business rule can never again depend on the runner version (WP-29c, items RG-02 and RG-03 of
  ADR-1932). An import is seen in every form: absolute or relative, as an attribute of the package
  (`github.checks_rule.refusal()`) or as a name in a string (`importlib.import_module`, `getattr`, `fromlist`).
  `ALLOWED` and `PENDING` only shrink: an entry whose module no longer reads fails too, and a module of `GATES` counts
  as reading only while another scanned module imports it (so `checks_rule` goes stale once its last caller is gone).

Not in this scan's scope: the approval gate's review judgement (`agent_runner.github.approval_gate`, which
`agent_cli.a38_review` serves; inventory item EB-01) - a separate item of the runner-logic inventory with its own move.

The pin of the Review 2 decision holds while `policy.gates_take_decision` is false; it ends once WP-29a (#1938) and
WP-29b (#1939) have removed the last gate from the runner and the hub gives no runner below `policy.GATE_WORK_MINIMUM`
gate work (`tests/platform/hub/automerge/rules/test_review2_gates_central.py`). The pre-check of `github.merge` on a
runner of this release judges no reviews any more (WP-29c) and the device makes no auto-merge attempt (WP-29a, #1938,
so `automerge` and `checks_rule` left `PENDING` and `ALLOWED`), and since WP-29b (#1939) the Ready rule judges none
either, so `PENDING` is empty.
"""

from __future__ import annotations

import ast
import subprocess
from collections.abc import Iterable, Iterator
from pathlib import Path

import pytest

from agent_hub.automerge.rules import policy
from agent_hub.device import decisions, runner_version
from agent_hub.sessions import review2
from agent_runner.sync import ws as runner_ws
from tests.platform.hub.conftest import HubDatabase

KINDS = frozenset({runner_version.VM, runner_version.RULE})
REVIEW2_DEVICE_VERSION = 7
"""The runner version from which a device's GitHub gates take the hub's `review2_models` (ADR-1882)."""
SRC = Path(__file__).resolve().parents[4] / "src"
PACKAGES = ("agent_runner", "agent_guest")
GITHUB = "agent_runner.github"
GATES = frozenset({"review_rule", "checks_rule", "review2_decision"})
"""The runner's review rule (RG-02), light-check rule (RG-03) and Review 2 decision (RG-02) in `agent_runner.github`."""
MODEL_NAMES = frozenset(
    {"review2_model", "review2_models", "review2_model_preferred", "review2_preferred", "review2_program"}
)
"""The Review 2 model keys of the approval policy (`bases.*`) and of the device state, and their attributes."""
ALLOWED = {
    "agent_runner.github.review_rule": "RG-02 remainder: the review facts of a merged pull request (`facts`) and the"
    " Review 2 model of `github.get_pull_request` (`governed_model`); no merge or Ready reads it since WP-29c",
    "agent_runner.github.review2_decision": "RG-02 remainder: takes the hub's `review2_models` for the facts and the"
    " answer of `review_rule`; never a merge or Ready",
    "agent_runner.github.approval_policy": "the parser of the shipped approval policy, which the hub copies"
    " (`SHIPPED`)",
    "agent_runner.contexts.obligations": "RG-02 remainder: the review facts the hub asks for of a merged pull request"
    " (`read_reviews`, `agent_hub.tasks.obligations`) - a fact the hub asks for, no merge or Ready",
    "agent_runner.github.pulls": "RG-02 remainder: `review2_model` of the answer of `github.get_pull_request`, a hint"
    " to the session; no merge or Ready",
    "agent_runner.sessions.reconcile": "RG-02 remainder: hands the device state to `review2_decision.take`",
}
"""The modules that may still read them, with why (module docstring)."""
PENDING: dict[str, str] = {}
"""Modules an open package of WP-29 removes the reads from: allowed until then; the package that removes the last read
removes the entry, since a stale entry fails like one of `ALLOWED`."""


def test_every_runner_version_names_its_reason_and_kind() -> None:
    """Every runner version above 1 up to the one this release ships has an entry, with a decision record, a kind of
    `KINDS` and a sentence: no version rises without saying why, and whether it is VM operation."""
    # the frozen raises up to `FROZEN_VERSION`, every later one a raise file (ADR-1299, amendment of 2026-12-22)
    assert set(runner_version.RAISES) == set(range(2, runner_version.FROZEN_VERSION + 1))
    assert runner_version.version_of(runner_version.raise_files()) == runner_ws.RUNNER_VERSION
    for version, found in runner_version.RAISES.items():
        assert found.kind in KINDS, version
        assert runner_version.RAISE_NAME.fullmatch(f"{found.adr}.json"), version  # ADR-<n> or a frozen PR-<n>
        assert found.reason.strip(), version


def test_the_minimum_rises_for_vm_operation_only() -> None:
    """The version the hub expects is one whose reason is VM operation: a version of the kind `RULE` is never the one
    the hub expects (a business rule never makes a device outdated)."""
    assert runner_version.MINIMUM <= runner_ws.RUNNER_VERSION
    assert runner_version.RAISES[runner_version.MINIMUM].kind == runner_version.VM


def test_the_review2_model_rule_is_recorded_as_a_rule() -> None:
    """The incident's version is recorded as a business rule, so it can never be the minimum again."""
    assert runner_version.RAISES[REVIEW2_DEVICE_VERSION].kind == runner_version.RULE


FORMER_DEFAULTS: dict[tuple[str | None, str], object] = {
    (None, "vm_size.cpus"): 4,
    (None, "idle.session_s"): 1800,
    (None, "idle.vm_s"): 1800,
    (None, "idle.workvm_s"): 600,
    (None, "idle.workvm_keep_stopped_s"): 86_400,
    (None, "idle.browser_s"): 600,
    (None, "idle.mac_s"): 3600,
    (None, "idle.mac_lost_s"): 300,
    (None, "queue.workvm_s"): 900,
    (None, "queue.mac_s"): 3600,
    (None, "pool.session"): 1,
    (None, "pool.workvm"): 1,
    (None, "workvm.max_size"): 8,
    (None, "context.interval_s"): 600,
    (None, "context.workspace_mib"): 4096,
    (None, "context.transcript_mib"): 4096,
    (None, "context.wait_s"): 180,
    (None, "log_max_mib"): 256,
    (None, "browser.live_max_kbps"): 3000,
    (None, "browser.search_url"): "",
    ("platform", "guest_operator_root"): True,
    ("org", "guest_operator_root"): False,
}
"""The defaults a runner before `DECISIONS_VERSION` holds in its own code (`agent_runner.config` of `develop` c9625021,
the last before ADR-820 WP-00), by device kind (None: every kind) and leaf: such a runner ignores `decisions` and runs
with these."""


def test_the_defaults_of_decisions_stay_the_former_runner_defaults_below_the_decisions_version(
    migrated_db: HubDatabase,
) -> None:
    """While the hub accepts runners that ignore `decisions` (`MINIMUM` below `DECISIONS_VERSION`, Review 1 of #1966),
    every platform and kind default the migrations store is the former runner default, so a runner of
    `DECISIONS_VERSION` and an older one run the same: a default may change only in the release that raises the
    minimum. The time a stopped work VM was kept is no decision any more (ADR-5898 step 3): its stored row stays and is
    not read, and the hub sends these runners its former default (`decisions.FORMER_KEEP`)."""
    if runner_version.MINIMUM >= runner_version.DECISIONS_VERSION:
        return
    with migrated_db.connect(migrated_db.owner_role) as connection:
        rows = connection.execute(
            "SELECT device_kind, field, value FROM hub.device_decision WHERE device_id IS NULL"
        ).fetchall()
    stored = {(row[0], row[1]): row[2] for row in rows}
    assert stored == FORMER_DEFAULTS
    # the hub's own copy, which `PUT /v1/platform/decisions` takes as the only allowed default meanwhile
    kept: dict[tuple[str | None, str], object] = {
        (None, f"idle.{name}"): value for name, value in decisions.FORMER_KEEP.items()
    }
    assert {**decisions.FORMER_DEFAULTS, **kept} == FORMER_DEFAULTS
    assert not kept.keys() & decisions.FORMER_DEFAULTS.keys()


REPO_ROOT = Path(__file__).resolve().parents[4]
DECISIONS_RAISE = "ADR-820.json"
"""The raise file of `runner_version.DECISIONS_VERSION` (ADR-820 WP-00)."""
KEPT_DISK_RAISE = "PR-4367.json"
"""The raise file of `runner_version.KEPT_DISK_VERSION` (ML-18): since #4367 a runner names the scope of its work start,
holds a waiting start to the cap before it takes a placement, and as a target holds an ordinary placed VM to the cap;
before it `PR-4329.json`, a target takes a placed VM in the hub's size, and `PR-3683.json`, the disk a target keeps."""
KEPT_DISK_NUMBER = 182
"""The number of `KEPT_DISK_RAISE` in develop's merge order, the one literal of it in the tests: it holds also where the
checkout lacks develop's history, and every other test of it uses `runner_version.KEPT_DISK_VERSION`."""


def _merge_order() -> list[str] | None:
    """The raise files develop's first-parent history added, oldest first, each at its last addition (the order of
    `scripts/runner_raises.py`); None without develop's history in the checkout."""
    done = subprocess.run(
        [
            *("git", "-C", str(REPO_ROOT), "log", "--first-parent", "--diff-filter=A", "--no-renames", "--reverse"),
            *("--name-only", "--format=", "origin/develop", "--", f"src/agent_hub/{runner_version.RAISES_DIR}"),
        ],
        capture_output=True,
        check=False,
        text=True,
    )
    if done.returncode != 0:
        return None
    order: list[str] = []
    for name in (line.rsplit("/", 1)[-1] for line in done.stdout.splitlines() if line):
        if runner_version.RAISE_NAME.fullmatch(name):
            order = [*(known for known in order if known != name), name]
    return order


def test_the_decisions_version_is_the_number_of_its_raise() -> None:
    """`DECISIONS_VERSION` is the number the raise file `ADR-820.json`, of the kind `vm`, takes in merge order: the
    frozen version plus its place among the raise files develop added, or - while it is not on develop - after them,
    among this tree's new files by name (`scripts/runner_raises.py`). A raise file that reaches develop first moves it
    on, and the merge of develop that brings it fails here until the number follows."""
    files = runner_version.raise_files()
    assert DECISIONS_RAISE in files
    directory = REPO_ROOT / "src" / "agent_hub" / runner_version.RAISES_DIR
    assert runner_version.read_raise(directory / DECISIONS_RAISE).kind == runner_version.VM
    assert runner_version.FROZEN_VERSION < runner_version.DECISIONS_VERSION <= runner_version.RELEASE_VERSION
    order = _merge_order()
    if order is None:
        return
    merged = [name for name in order if name in files]
    if DECISIONS_RAISE not in merged:
        merged += sorted(name for name in files if name not in merged)
    number = runner_version.FROZEN_VERSION + merged.index(DECISIONS_RAISE) + 1
    assert number == runner_version.DECISIONS_VERSION


def test_the_kept_disk_version_is_the_number_of_its_raise() -> None:
    """`KEPT_DISK_VERSION` is the number `PR-4367.json` has in merge order: the frozen version plus its place among the
    raise files develop added, or - while it is not on develop - after them, among this tree's new files by name
    (`scripts/runner_raises.py`), as for `DECISIONS_VERSION`. Its kind is `rule`, so `MINIMUM` stays below it and only
    the placed work VMs ask for it (`agent_hub.workplace.store`)."""
    files = runner_version.raise_files()
    assert KEPT_DISK_RAISE in files
    directory = REPO_ROOT / "src" / "agent_hub" / runner_version.RAISES_DIR
    assert runner_version.read_raise(directory / KEPT_DISK_RAISE).kind == runner_version.RULE
    assert runner_version.MINIMUM < runner_version.KEPT_DISK_VERSION <= runner_version.RELEASE_VERSION
    assert runner_version.KEPT_DISK_VERSION == KEPT_DISK_NUMBER
    order = _merge_order()
    if order is None:
        return
    merged = [name for name in order if name in files]
    if KEPT_DISK_RAISE not in merged:
        merged += sorted(name for name in files if name not in merged)
    assert runner_version.FROZEN_VERSION + merged.index(KEPT_DISK_RAISE) + 1 == runner_version.KEPT_DISK_VERSION


@pytest.mark.parametrize(
    ("version", "takes_part"),
    [
        (None, False),
        (140, False),
        (141, False),
        (runner_version.KEPT_DISK_VERSION - 1, False),
        (runner_version.KEPT_DISK_VERSION, True),
        (runner_version.KEPT_DISK_VERSION + 1, True),
    ],
)
def test_a_runner_takes_part_in_placed_work_vms_from_its_version_on(version: int | None, takes_part: bool) -> None:
    """From `KEPT_DISK_VERSION` (#4367) on: a runner from 141 up to 178 keeps the disks, but its target refuses a placed
    VM above one core while the one-core rule is on, also the test VM of a `test.run`; one of 179 or 180 names no scope
    of its work start and holds a waiting start to the cap no more once it is placed."""
    assert runner_version.keeps_disks(version) is takes_part


def test_a_runner_below_the_review2_version_decides_what_the_hub_decides() -> None:
    """While the hub gives gate work to runners that ignore `review2_models`, the hub's decision of every base is the
    base's own `review2_model`, which such a runner takes itself: the hub and every runner it gives gate work require
    the same Review 2 model. A preferred model takes effect only once the GitHub gates no longer run on a runner and no
    runner below `policy.GATE_WORK_MINIMUM` gets gate work (`policy.gates_take_decision`)."""
    if policy.gates_take_decision():
        return
    shipped = policy.load()
    decided = review2.models()
    for name, base in shipped.rule.bases.items():
        if base.review2_preferred is None:
            continue
        assert decided.get(name) == base.review2_model, (name, decided.get(name), base.review2_model)


Module = tuple[str, str, ast.Module]
"""A scanned module: its dotted name, the package its relative imports resolve against, and its syntax tree."""


def _modules() -> Iterator[Module]:
    for package in PACKAGES:
        for path in sorted((SRC / package).rglob("*.py")):
            parts = path.relative_to(SRC).with_suffix("").parts
            name = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
            home = name if parts[-1] == "__init__" else name.rpartition(".")[0]
            yield name, home, ast.parse(path.read_text("utf-8"), filename=str(path))


def _gate(module: str | None) -> bool:
    return module is not None and module.startswith(f"{GITHUB}.") and module.rsplit(".", 1)[1] in GATES


def _imported(node: ast.ImportFrom, package: str) -> str:
    """The absolute module of `node`: a relative import (`from . import x`, `from .x import y`) resolved against the
    scanned module's `package`, as Python resolves it."""
    if node.level == 0:
        return node.module or ""
    parts = package.split(".") if package else []
    base = parts[: len(parts) - node.level + 1]
    return ".".join([*base, node.module] if node.module else base)


def _named_gate(value: object) -> str | None:
    """The gate module a string names, whatever form the name has: a dotted module name, a relative one
    (`importlib.import_module('.checks_rule', 'agent_runner.github')`) or the bare attribute or submodule
    (`getattr(github, 'review_rule')`, `__import__('agent_runner.github', fromlist=['checks_rule'])`); None for
    any other value."""
    if not isinstance(value, str):
        return None
    last = value.lstrip(".").rsplit(".", 1)[-1]
    return f"{GITHUB}.{last}" if last in GATES else None


def _findings(name: str, package: str, tree: ast.Module) -> list[tuple[str | None, str]]:
    """Each reason why `name` decides reviews, light checks or a Review 2 model, with the gate module it uses (None
    for a model key or for being a gate itself)."""
    found: list[tuple[str | None, str]] = [(None, f"is {name}")] if _gate(name) else []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = _imported(node, package)
            found += [
                (f"{module}.{a.name}", f"imports {module}.{a.name}") for a in node.names if _gate(f"{module}.{a.name}")
            ]
            found += [(module, f"imports {module}")] if _gate(module) else []
        elif isinstance(node, ast.Import):
            found += [(a.name, f"imports {a.name}") for a in node.names if _gate(a.name)]
        elif isinstance(node, ast.Attribute) and node.attr in GATES:
            found.append((f"{GITHUB}.{node.attr}", f"uses .{node.attr} (line {node.lineno})"))
        elif isinstance(node, ast.Attribute) and node.attr in MODEL_NAMES:
            found.append((None, f"reads .{node.attr} (line {node.lineno})"))
        elif isinstance(node, ast.Constant) and (gate := _named_gate(node.value)) is not None:
            found.append((gate, f"names module {node.value!r} (line {node.lineno})"))
        elif isinstance(node, ast.Constant) and node.value in MODEL_NAMES:
            found.append((None, f"names {node.value!r} (line {node.lineno})"))
        elif isinstance(node, ast.Name) and node.id in MODEL_NAMES:
            found.append((None, f"names {node.id} (line {node.lineno})"))
        elif isinstance(node, ast.keyword) and node.arg in MODEL_NAMES:
            found.append((None, f"passes {node.arg}= (line {node.lineno})"))
    return found


def reads(name: str, tree: ast.Module, package: str | None = None) -> list[str]:
    """Why the module `name` decides reviews, light checks or a Review 2 model (module docstring); empty for none.
    `package` is the one its relative imports resolve against (default: the package `name` is in)."""
    return [why for _, why in _findings(name, name.rpartition(".")[0] if package is None else package, tree)]


def reading(modules: Iterable[Module]) -> set[str]:
    """The modules that still read: a gate module (`GATES`) only while another of `modules` uses it, every other
    module while it reads anything at all."""
    found = {name: _findings(name, package, tree) for name, package, tree in modules}
    used = {gate for name, why in found.items() for gate, _ in why if gate is not None and gate != name}
    return {name for name, why in found.items() if (name in used if _gate(name) else why)}


def test_no_runner_module_decides_reviews_light_checks_or_a_review2_model() -> None:
    """No module of the runner or the guest outside `ALLOWED` and `PENDING` imports the review rule, the light-check
    rule or the Review 2 decision, or reads a Review 2 model key (module docstring): which reviews and light checks a
    merge or Ready needs, and with which model, is the hub's decision alone, so no business rule needs a runner
    release (ADR-1932). The approval gate's review judgement (`agent_runner.github.approval_gate` through
    `agent_cli.a38_review`, inventory item EB-01) is a separate item and not in this scan's scope. A module of `GATES`
    counts only while another scanned module uses it (`reading`, as in `test_the_allowed_readers_only_shrink`): a gate
    no module calls any more decides nothing, so its entry leaves `ALLOWED` instead of staying there unused."""
    modules = list(_modules())
    found = {name: why for name, package, tree in modules if (why := reads(name, tree, package))}
    assert found, "the scan finds nothing at all: check SRC"
    used = reading(modules)
    outside = {name: why for name, why in found.items() if name in used and name not in ALLOWED and name not in PENDING}
    assert not outside, outside


def test_the_allowed_readers_only_shrink() -> None:
    """Every entry of `ALLOWED` and `PENDING` still reads what it is allowed for - a module of `GATES` only while
    another scanned module uses it: an entry whose module no longer does is removed, so the lists only shrink (WP-29;
    the package that removes the last read removes the entry)."""
    found = reading(_modules())
    stale = (set(ALLOWED) | set(PENDING)) - found
    assert not stale, sorted(stale)
    assert not set(ALLOWED) & set(PENDING)


def test_the_scan_sees_a_decision_in_any_form() -> None:
    """The scan's own proof: each form of a decision is found, and a docstring that only names the key is not."""
    forms = {
        "from agent_runner.github import review2_decision": "imports agent_runner.github.review2_decision",
        "import agent_runner.github.checks_rule": "imports agent_runner.github.checks_rule",
        "from agent_runner.github.review_rule import refusal": "imports agent_runner.github.review_rule",
        "from . import review_rule": "imports agent_runner.github.review_rule",
        "from .review_rule import refusal": "imports agent_runner.github.review_rule",
        "import agent_runner.github as gh; gh.review_rule.refusal()": "uses .review_rule (line 1)",
        "from agent_runner import github; github.checks_rule.refusal()": "uses .checks_rule (line 1)",
        "importlib.import_module('agent_runner.github.review_rule')": (
            "names module 'agent_runner.github.review_rule' (line 1)"
        ),
        "importlib.import_module('.checks_rule', 'agent_runner.github')": "names module '.checks_rule' (line 1)",
        "getattr(github, 'review_rule').refusal()": "names module 'review_rule' (line 1)",
        "__import__('agent_runner.github', fromlist=['checks_rule'])": "names module 'checks_rule' (line 1)",
        "x = base.review2_model": "reads .review2_model (line 1)",
        "x = state.get('review2_models')": "names 'review2_models' (line 1)",
        "x = dict(review2_preferred=1)": "passes review2_preferred= (line 1)",
    }
    for text, why in forms.items():
        assert reads(f"{GITHUB}.example", ast.parse(text)) == [why], text
    assert reads(f"{GITHUB}.sub.example", ast.parse("from .. import checks_rule")) == [
        "imports agent_runner.github.checks_rule"
    ]
    assert reads(f"{GITHUB}.example", ast.parse('"""The base\'s `review2_model`."""')) == []
    assert reads(f"{GITHUB}.checks_rule", ast.parse("")) == ["is agent_runner.github.checks_rule"]


def test_a_gate_reads_only_while_another_module_uses_it() -> None:
    """The proof of the shrinking lists: a gate module nobody else uses is stale, also when it uses itself or reads
    model keys of its own; a caller in any form keeps it reading."""
    gate = (f"{GITHUB}.checks_rule", GITHUB, ast.parse(f"import {GITHUB}.checks_rule\nx = base.review2_model"))
    assert reading([gate]) == set()
    for text in (
        "from . import checks_rule",
        "import agent_runner.github as gh; gh.checks_rule.refusal()",
        "importlib.import_module('.checks_rule', 'agent_runner.github')",
    ):
        caller = (f"{GITHUB}.automerge", GITHUB, ast.parse(text))
        assert reading([gate, caller]) == {f"{GITHUB}.checks_rule", f"{GITHUB}.automerge"}, text
    assert reading([(f"{GITHUB}.example", GITHUB, ast.parse("x = 1"))]) == set()
