"""The known violations of the volume test stay honest by rule (`tests/platform/hub/volume/test_hub_calls_at_volume.py`,
module docstring "The verdict"; ADR-1191 section 7): a listed call decides no verdict of that test, so every row of its
`KNOWN_OVER` must stand for a known violation, not merely name one.

- Its entry is the call's row of `CALLS` and a `### Vn` of the inventory's section "Violations"
  (`docs/platform/hub-call-inventory.md`), and the inventory's section "Routes" marks exactly that method and route
  `violation Vn`: an `M` or `P` entry, or a `V` entry of another route, is refused.
- Its evidence is a run that showed the call over the bound (`<date>, <head>, <k> of <n>`, k at least 1), and that
  entry's text names the head, so the evidence is the inventory's, not free text. It asks for evidence, not for the
  newest run: a field that had to name the last run would force a new head after every run.

- `KNOWN_OVER` is bound once, as a literal at module level, and never changed (`changes`): the reader reads that
  literal only, so a row set after it would escape the check; the volume test also runs `row_problems` on its rows as
  the process holds them (`known_rows_hold`).

Every call of `CALLS` names an entry of the inventory that the route's state names. Removing a row is a person's change
after a re-measurement; this test only keeps the rows truthful. A light consistency test: it reads the files with `ast`
and text only (no import of the hub, no database); a missing inventory fails.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
VOLUME_TEST = ROOT / "tests" / "platform" / "hub" / "volume" / "test_hub_calls_at_volume.py"
INVENTORY = ROOT / "docs" / "platform" / "hub-call-inventory.md"
EVIDENCE = re.compile(r"^(\d{4}-\d{2}-\d{2}), ([0-9a-f]{7,40}), (\d+) of (\d+) ")
"""`<date>, <head>, <k> of <n> <cell ...>`: a run that showed the call over the bound."""
ENTRY_HEADING = re.compile(r"^### ([A-Z]\d+)$", re.MULTILINE)
ROUTE_ROW = re.compile(r"^\| (\S+) \| `([^`]+)` \| \S+ \| \S+ \| (.+) \|$")
"""A row of the inventory's section "Routes": method, path, auth, kind, state (as `test_hub_call_inventory.ROW`)."""


def _string(node: ast.expr) -> str:
    """The text of a string literal, also one split over several lines (implicit concatenation)."""
    value = ast.literal_eval(node)
    assert isinstance(value, str), ast.dump(node)
    return value


def _assigned(tree: ast.Module, name: str) -> ast.expr:
    for node in tree.body:
        if isinstance(node, ast.AnnAssign | ast.Assign):
            targets = [node.target] if isinstance(node, ast.AnnAssign) else node.targets
            if any(isinstance(target, ast.Name) and target.id == name for target in targets) and node.value:
                return node.value
    raise AssertionError(f"{name} not found in {VOLUME_TEST.name}")


def known_over(tree: ast.Module) -> dict[str, tuple[str, str]]:
    """`KNOWN_OVER` as call name -> (entry, evidence), read from its `Known(...)` rows."""
    value = _assigned(tree, "KNOWN_OVER")
    assert isinstance(value, ast.Dict)
    rows: dict[str, tuple[str, str]] = {}
    for key, row in zip(value.keys, value.values, strict=True):
        assert key is not None
        assert isinstance(row, ast.Call), f"{_string(key)}: a row is Known(entry, evidence)"
        assert isinstance(row.func, ast.Name), ast.dump(row.func)
        assert row.func.id == "Known", ast.dump(row.func)
        assert len(row.args) == 2, f"{_string(key)}: a row is Known(entry, evidence)"
        rows[_string(key)] = (_string(row.args[0]), _string(row.args[1]))
    return rows


MUTATORS = frozenset({"update", "setdefault", "pop", "popitem", "clear", "__setitem__", "__delitem__", "__ior__"})


def _is_known(node: ast.AST) -> bool:
    return isinstance(node, ast.Name) and node.id == "KNOWN_OVER"


def _targets(node: ast.AST) -> list[ast.expr]:
    """What `node` binds, sets or deletes."""
    if isinstance(node, ast.Assign | ast.Delete):
        return list(node.targets)
    if isinstance(node, ast.AnnAssign | ast.AugAssign):
        return [node.target]
    return []


def _changed(node: ast.AST, literal: ast.stmt | None) -> list[str]:
    """How `node` binds or changes `KNOWN_OVER`, unless it is the one module-level `literal`."""
    line = getattr(node, "lineno", 0)
    found = []
    for target in _targets(node):
        if _is_known(target) and node is not literal:
            found.append(f"line {line}: KNOWN_OVER bound again")
        elif isinstance(target, ast.Subscript) and _is_known(target.value):
            found.append(f"line {line}: an item of KNOWN_OVER set or deleted")
    func = node.func if isinstance(node, ast.Call) else None
    if isinstance(func, ast.Attribute) and _is_known(func.value) and func.attr in MUTATORS:
        found.append(f"line {line}: KNOWN_OVER.{func.attr}(...)")
    if isinstance(node, ast.Global | ast.Nonlocal) and "KNOWN_OVER" in node.names:
        found.append(f"line {line}: global KNOWN_OVER")
    return found


def changes(tree: ast.Module) -> list[str]:
    """Every place of `tree` that binds or changes `KNOWN_OVER` besides its one module-level literal: a second binding,
    an item set or deleted, an augmented assignment, a mutating method, a `global` of it. The reader of the rows reads
    the literal only, so any of these could add a row the check never sees."""
    literal = next(
        (
            node
            for node in tree.body
            if isinstance(node, ast.AnnAssign | ast.Assign) and any(_is_known(t) for t in _targets(node))
        ),
        None,
    )
    found = [] if literal is not None else ["KNOWN_OVER is not bound once at module level"]
    for node in ast.walk(tree):
        found += _changed(node, literal)
    return found


def calls(tree: ast.Module) -> dict[str, str]:
    """`CALLS` as call name (`METHOD route`) -> inventory entry, from its `Call(entry, method, route, ...)` rows."""
    value = _assigned(tree, "CALLS")
    assert isinstance(value, ast.Tuple)
    found: dict[str, str] = {}
    for row in value.elts:
        assert isinstance(row, ast.Call)
        entry, method, route = (_string(arg) for arg in row.args[:3])
        found[f"{method} {route}"] = entry
    return found


def _section(text: str, title: str) -> str:
    """The text of the section `## <title>` up to the next `## `."""
    parts = re.split(r"^## (.+)$", text, flags=re.MULTILINE)
    for heading, body in zip(parts[1::2], parts[2::2], strict=True):
        if heading.strip() == title:
            return body
    raise AssertionError(f"the inventory has no section {title!r}")


def entries(text: str, title: str) -> dict[str, str]:
    """The entries (`### X1`) of the section `title` with their text."""
    parts = ENTRY_HEADING.split(_section(text, title))
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def route_states(text: str) -> dict[str, str]:
    """The section "Routes" as `METHOD path` -> state."""
    states: dict[str, str] = {}
    for line in _section(text, "Routes").splitlines():
        found = ROUTE_ROW.match(line)
        if found and found.group(1) != "Method":
            states[f"{found.group(1)} {found.group(2)}"] = found.group(3)
    return states


def _names(state: str, entry: str) -> bool:
    return f"[{entry}](#{entry.lower()})" in state


def row_problems(name: str, entry: str, evidence: str, table: dict[str, str], text: str) -> list[str]:
    """Why a row `name: Known(entry, evidence)` of `KNOWN_OVER` stands for no known violation of the inventory
    `text`, with `CALLS` as `table` (module docstring); empty when it does."""
    problems: list[str] = []
    if table.get(name) != entry:
        problems.append(f"{name}: entry {entry} is not its row of CALLS ({table.get(name)})")
    violations = entries(text, "Violations")
    if not entry.startswith("V") or entry not in violations:
        problems.append(f"{name}: {entry} is no ### Vn of the section Violations")
    state = route_states(text).get(name, "")
    if not _names(state, entry) or f"violation [{entry}]" not in state:
        problems.append(f"{name}: the section Routes does not mark this route 'violation {entry}' ({state!r})")
    found = EVIDENCE.match(evidence)
    if not found:
        problems.append(f"{name}: evidence must start '<date>, <head>, <k> of <n> ' ({evidence!r})")
    else:
        if not 1 <= int(found.group(3)) <= int(found.group(4)):
            problems.append(f"{name}: the run must show it over ({evidence!r})")
        if found.group(2) not in violations.get(entry, ""):
            problems.append(f"{name}: the entry {entry} does not name the head {found.group(2)} of the evidence")
    return problems


def test_every_known_violation_is_a_violation_of_the_inventory_with_its_evidence() -> None:
    tree = ast.parse(VOLUME_TEST.read_text(encoding="utf-8"))
    rows, table = known_over(tree), calls(tree)
    assert table, "CALLS is read"
    assert rows, "KNOWN_OVER is read"
    text = INVENTORY.read_text(encoding="utf-8")
    problems = [p for name, (entry, evidence) in rows.items() for p in row_problems(name, entry, evidence, table, text)]
    assert problems == []


def test_every_call_names_the_entry_its_route_has() -> None:
    """The rows of `CALLS` name the entry the inventory gives their route, so a listed row copies a real entry."""
    text = INVENTORY.read_text(encoding="utf-8")
    states = route_states(text)
    named = sorted(
        (name, entry)
        for name, entry in calls(ast.parse(VOLUME_TEST.read_text(encoding="utf-8"))).items()
        if not _names(states.get(name, ""), entry)
    )
    assert named == [], "calls whose route's state in the inventory does not name their entry"


INVENTORY_SAMPLE = """## Violations

### V1

- Call: `GET /x`.
- Measured: 2026-12-16 by #1 (head abc1234).

### V2

- Call: `GET /y`.
- Measured: 2026-12-16 by #1 (head abc1234).

## Held in every measured cell

### M1

- Call: `GET /z` (head abc1234).

## Routes

| Method | Path | Auth | Kind | State |
|---|---|---|---|---|
| GET | `/x` | browser | plain | violation [V1](#v1) |
| GET | `/y` | browser | plain | open, section 5; violation [V2](#v2) |
| GET | `/z` | browser | plain | holds [M1](#m1) |
"""
SAMPLE_CALLS = {"GET /x": "V1", "GET /y": "V2", "GET /z": "M1"}


def test_a_row_of_a_known_violation_with_its_evidence_passes() -> None:
    for name, entry in (("GET /x", "V1"), ("GET /y", "V2")):
        assert row_problems(name, entry, "2026-12-16, abc1234, 1 of 20 warm", SAMPLE_CALLS, INVENTORY_SAMPLE) == []


def test_a_row_for_a_call_that_holds_is_refused() -> None:
    """The repro of review 1: a row for a call whose entry is `M`, with a head no entry names."""
    problems = row_problems("GET /z", "M1", "2026-12-16, 0000000, 1 of 20 warm", SAMPLE_CALLS, INVENTORY_SAMPLE)
    assert problems == [
        "GET /z: M1 is no ### Vn of the section Violations",
        "GET /z: the section Routes does not mark this route 'violation M1' ('holds [M1](#m1)')",
        "GET /z: the entry M1 does not name the head 0000000 of the evidence",
    ]


def test_a_row_naming_the_violation_of_another_route_is_refused() -> None:
    table = {**SAMPLE_CALLS, "GET /z": "V1"}
    problems = row_problems("GET /z", "V1", "2026-12-16, abc1234, 1 of 20 warm", table, INVENTORY_SAMPLE)
    assert problems == ["GET /z: the section Routes does not mark this route 'violation V1' ('holds [M1](#m1)')"]


def test_a_row_whose_evidence_head_the_entry_does_not_name_is_refused() -> None:
    problems = row_problems("GET /x", "V1", "2026-12-16, 0000000, 1 of 20 warm", SAMPLE_CALLS, INVENTORY_SAMPLE)
    assert problems == ["GET /x: the entry V1 does not name the head 0000000 of the evidence"]


def test_a_row_without_evidence_of_a_run_over_is_refused() -> None:
    assert row_problems("GET /x", "V1", "2026-12-16, abc1234, 0 of 20 warm", SAMPLE_CALLS, INVENTORY_SAMPLE) == [
        "GET /x: the run must show it over ('2026-12-16, abc1234, 0 of 20 warm')"
    ]
    assert row_problems("GET /x", "V1", "it was slow once", SAMPLE_CALLS, INVENTORY_SAMPLE) == [
        "GET /x: evidence must start '<date>, <head>, <k> of <n> ' ('it was slow once')"
    ]


def test_known_over_is_bound_once_and_never_changed() -> None:
    assert changes(ast.parse(VOLUME_TEST.read_text(encoding="utf-8"))) == []


def test_a_change_of_known_over_after_its_literal_is_refused() -> None:
    """The reviewer's case and its kin: rows added or removed after the literal the reader reads."""
    base = "KNOWN_OVER: dict[str, Known] = {}\n"
    cases = {
        'KNOWN_OVER["GET /x"] = Known("V1", "e")\n': ["line 2: an item of KNOWN_OVER set or deleted"],
        'del KNOWN_OVER["GET /x"]\n': ["line 2: an item of KNOWN_OVER set or deleted"],
        'KNOWN_OVER.update({"GET /x": Known("V1", "e")})\n': ["line 2: KNOWN_OVER.update(...)"],
        "KNOWN_OVER |= {}\n": ["line 2: KNOWN_OVER bound again"],
        "KNOWN_OVER = {}\n": ["line 2: KNOWN_OVER bound again"],
        "def f():\n    global KNOWN_OVER\n": ["line 3: global KNOWN_OVER"],
    }
    assert changes(ast.parse(base)) == []
    for added, expected in cases.items():
        assert changes(ast.parse(base + added)) == expected, added
    assert changes(ast.parse("X = 1\n")) == ["KNOWN_OVER is not bound once at module level"]


def test_the_readers_refuse_a_row_without_its_facts() -> None:
    """The readers fail on a row that is no `Known(entry, evidence)` and find the rows of the real file."""
    bad = ast.parse('KNOWN_OVER = {"GET /x": "V1: some text"}\nCALLS = ()')
    with pytest.raises(AssertionError, match=r"Known\(entry, evidence\)"):
        known_over(bad)
    rows = known_over(ast.parse(VOLUME_TEST.read_text(encoding="utf-8")))
    assert all(EVIDENCE.match(evidence) for _entry, evidence in rows.values())
