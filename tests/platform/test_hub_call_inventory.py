"""The inventory of the hub calls under rule E-87 (ADR-1191 section 7, `docs/platform/hub-call-inventory.md`) lists
every route of the hub and nothing else: its section "Routes" holds exactly the rows `scripts/hub_routes.py` prints
from the routes the app is built from, each with a state of the inventory's forms, and every entry a state names
exists. So a new route, a removed one, or a changed auth class or kind fails here until the inventory names it."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
INVENTORY = ROOT / "docs" / "platform" / "hub-call-inventory.md"
SCRIPT = ROOT / "scripts" / "hub_routes.py"
ROW = re.compile(r"^\| (\S+) \| `([^`]+)` \| (\S+) \| (\S+) \| (.+) \|$")
ENTRY = r"(violation|holds|partly measured) \[([VMP]\d+)\]\(#([vmp]\d+)\)"
STATE = re.compile(rf"^(not measured|open, section 5|{ENTRY}|open, section 5; {ENTRY})$")
PREFIX = {"violation": "V", "holds": "M", "partly measured": "P"}


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("scripts_hub_routes", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = sys.modules.get(spec.name)
    if module is None:
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module  # its dataclass looks its module up while the module runs
        spec.loader.exec_module(module)
    return module


def _section(text: str, title: str) -> list[str]:
    lines = text.splitlines()
    start = lines.index(f"## {title}") + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return lines[start:end]


def _listed() -> dict[tuple[str, str, str, str], str]:
    rows: dict[tuple[str, str, str, str], str] = {}
    for line in _section(INVENTORY.read_text(encoding="utf-8"), "Routes"):
        found = ROW.match(line)
        if found is None or found.group(1) == "Method":
            continue
        key = (found.group(1), found.group(2), found.group(3), found.group(4))
        assert key not in rows, f"listed twice: {key}"
        rows[key] = found.group(5)
    return rows


def test_the_inventory_lists_exactly_the_routes_of_the_hub() -> None:
    built = {(route.method, route.path, route.auth, route.kind) for route in _script().routes()}
    listed = set(_listed())
    assert sorted(built - listed) == [], "routes of the hub the inventory does not list (scripts/hub_routes.py)"
    assert sorted(listed - built) == [], "rows of the inventory that are no route of the hub (or another auth or kind)"


def test_every_state_has_a_form_of_the_inventory_and_names_an_entry_it_has() -> None:
    text = INVENTORY.read_text(encoding="utf-8")
    entries = set(re.findall(r"^### ([VMPFAC]\d+)$", text, flags=re.MULTILINE))
    named: set[str] = set()
    for key, state in _listed().items():
        assert STATE.match(state), f"{key}: state {state!r} is none of the inventory's forms"
        for kind, entry, anchor in re.findall(ENTRY, state):
            assert entry.startswith(PREFIX[kind]), f"{key}: {kind} names {entry}"
            assert anchor == entry.lower(), f"{key}: {entry} links to #{anchor}"
            assert entry in entries, f"{key}: no entry {entry} in the inventory"
            named.add(entry)
    # every entry of a call is named by a route's state, so an entry never outlives its call
    unused = sorted(entry for entry in entries if entry[0] in "VMP" and entry not in named)
    assert unused == [], f"entries no route names: {unused}"


def test_the_script_prints_the_rows_of_the_inventory(capsys: pytest.CaptureFixture[str]) -> None:
    script = _script()
    assert script.main() == 0
    printed = capsys.readouterr().out.splitlines()
    assert printed == [route.row() for route in script.routes()]
    assert all(ROW.match(f"{line} state |") for line in printed)
