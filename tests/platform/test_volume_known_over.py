"""The known violations of the volume test stay honest by rule (`tests/platform/hub/volume/test_hub_calls_at_volume.py`,
module docstring "The verdict"; ADR-1191 section 7): a listed call decides no verdict of that test, so every row of its
`KNOWN_OVER` must say what it stands for - the entry of the inventory it is (`docs/platform/hub-call-inventory.md`), the
same as the call's row of `CALLS`, and the run that last showed it over the bound (`<date>, <head>, <k> of <n>`, k at
least 1). Removing a row is a person's change after a re-measurement; this test only keeps the rows truthful.

A light consistency test: it reads the files with `ast` and text only (no import of the hub, no database). Every
entry of a row must be one of the inventory's headings (`### V1`, `### M6`, ...); a missing inventory fails as well.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
VOLUME_TEST = ROOT / "tests" / "platform" / "hub" / "volume" / "test_hub_calls_at_volume.py"
INVENTORY = ROOT / "docs" / "platform" / "hub-call-inventory.md"
LAST_OVER = re.compile(r"^(\d{4}-\d{2}-\d{2}), ([0-9a-f]{7,40}), (\d+) of (\d+) ")
"""`<date>, <head>, <k> of <n> <cell ...>`: the run that last showed the call over the bound."""
HEADING = re.compile(r"^### ([VMP]\d+)$", re.MULTILINE)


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
    """`KNOWN_OVER` as call name -> (entry, last_over), read from its `Known(...)` rows."""
    value = _assigned(tree, "KNOWN_OVER")
    assert isinstance(value, ast.Dict)
    rows: dict[str, tuple[str, str]] = {}
    for key, row in zip(value.keys, value.values, strict=True):
        assert key is not None
        assert isinstance(row, ast.Call), f"{_string(key)}: a row is Known(entry, last_over)"
        assert isinstance(row.func, ast.Name), ast.dump(row.func)
        assert row.func.id == "Known", ast.dump(row.func)
        assert len(row.args) == 2, f"{_string(key)}: a row is Known(entry, last_over)"
        rows[_string(key)] = (_string(row.args[0]), _string(row.args[1]))
    return rows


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


def test_every_known_violation_names_its_entry_and_the_run_that_showed_it() -> None:
    tree = ast.parse(VOLUME_TEST.read_text(encoding="utf-8"))
    rows, table = known_over(tree), calls(tree)
    assert table, "CALLS is read"
    for name, (entry, last_over) in rows.items():
        assert name in table, f"{name}: a known violation that is no call of CALLS"
        assert entry == table[name], f"{name}: entry {entry} differs from its row of CALLS ({table[name]})"
        found = LAST_OVER.match(last_over)
        assert found, f"{name}: last_over must start '<date>, <head>, <k> of <n> ' ({last_over!r})"
        assert 1 <= int(found.group(3)) <= int(found.group(4)), f"{name}: the run must show it over ({last_over!r})"
    headings = set(HEADING.findall(INVENTORY.read_text(encoding="utf-8")))
    missing = sorted(entry for entry, _last in rows.values() if entry not in headings)
    assert not missing, f"entries the inventory does not have: {missing}"


def test_every_call_names_an_entry_of_the_inventory() -> None:
    """The rows of `CALLS` are named after the inventory too, so a listed row copies a real entry."""
    headings = set(HEADING.findall(INVENTORY.read_text(encoding="utf-8")))
    entries = calls(ast.parse(VOLUME_TEST.read_text(encoding="utf-8"))).values()
    missing = sorted(entry for entry in entries if entry not in headings)
    assert not missing, f"calls whose entry the inventory does not have: {missing}"


def test_the_readers_refuse_a_row_without_its_facts() -> None:
    """The readers fail on a row that is no `Known(entry, last_over)` and find the rows of the real file."""
    bad = ast.parse('KNOWN_OVER = {"GET /x": "V1: some text"}\nCALLS = ()')
    with pytest.raises(AssertionError, match=r"Known\(entry, last_over\)"):
        known_over(bad)
    rows = known_over(ast.parse(VOLUME_TEST.read_text(encoding="utf-8")))
    assert all(LAST_OVER.match(last) for _entry, last in rows.values())
