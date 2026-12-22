"""The known violations of the timing test of the access decision at 1,000 candidates stay honest by rule
(`tests/platform/hub/models/test_access_candidates_timing.py`, module docstring "The verdict"; ADR-1191 section 7):
a listed call and state decides no verdict of that test, so every row of its `KNOWN_OVER` must stand for a recorded
known violation of the inventory (`docs/platform/hub-call-inventory.md`), as `tests/platform/test_volume_known_over.py`
keeps the rows of the volume test. The same holds for every timing test that lists a state of that known violation the
same way (`TIMING_TESTS`): `tests/platform/hub/models/test_admin_private_access_timing.py` lists the state before the
job of an admin's private organization's new task (ADR-1907).

- A row is `(call, state): Known(entry, evidence)`. Its entry is the call's entry in the timing test's `CALLS`, a
  `### Vn` of the inventory's section "Violations", and the section "Routes" marks that method and route
  `violation Vn` (`test_volume_known_over.row_problems`).
- Its state is one of `STATES`, and its evidence is a run that showed the call over 100 ms in that state:
  `<date>, <head>, <k> of <n> <state> ...`, k at least 1. The text of the entry holds the evidence word for word, so a
  row cannot be added without its entry and evidence in the inventory.
- `KNOWN_OVER` is bound once, as a literal at module level, and never changed (`test_volume_known_over.changes`); the
  timing test also runs `row_problems` on its rows as the process holds them (`known_rows_hold`).

The rows record an open priority 1 defect, not solved (the owner's decisions on #1942 of 2026-12-21 and 2026-12-22);
its follow-up is #1963. Removing a row is a person's change after a re-measurement; this test only keeps the rows
truthful. A light consistency test: it reads the files with `ast` and text only (no import of the hub, no database).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.platform import test_volume_known_over as volume_check

ROOT = volume_check.ROOT
TIMING_TEST = ROOT / "tests" / "platform" / "hub" / "models" / "test_access_candidates_timing.py"
TIMING_TESTS = (TIMING_TEST, ROOT / "tests" / "platform" / "hub" / "models" / "test_admin_private_access_timing.py")
"""Every timing test with such rows (module docstring); each binds its own `CALLS` and `KNOWN_OVER`."""
INVENTORY = volume_check.INVENTORY
STATES = ("warm", "after a restart and the job", "after a restart before the job")
"""The states of the timing test's series (its module docstring)."""


def _assigned(tree: ast.Module, name: str) -> ast.expr:
    for node in tree.body:
        if isinstance(node, ast.AnnAssign | ast.Assign):
            targets = [node.target] if isinstance(node, ast.AnnAssign) else node.targets
            if any(isinstance(target, ast.Name) and target.id == name for target in targets) and node.value:
                return node.value
    raise AssertionError(f"{name} not found in {TIMING_TEST.name}")


def known_over(tree: ast.Module) -> dict[tuple[str, str], tuple[str, str]]:
    """`KNOWN_OVER` as (call, state) -> (entry, evidence), read from its literal `Known(...)` rows."""
    value = _assigned(tree, "KNOWN_OVER")
    assert isinstance(value, ast.Dict)
    rows: dict[tuple[str, str], tuple[str, str]] = {}
    for key, row in zip(value.keys, value.values, strict=True):
        assert key is not None
        found = ast.literal_eval(key)
        shape = f"{found!r}: a row is (call, state): Known(entry, evidence)"
        assert isinstance(found, tuple), shape
        assert len(found) == 2, shape
        assert isinstance(row, ast.Call), shape
        assert isinstance(row.func, ast.Name), shape
        assert row.func.id == "Known", shape
        assert len(row.args) == 2, shape
        assert not row.keywords, shape
        entry, evidence = (ast.literal_eval(arg) for arg in row.args)
        assert isinstance(entry, str), shape
        assert isinstance(evidence, str), shape
        rows[(str(found[0]), str(found[1]))] = (entry, evidence)
    return rows


def calls(tree: ast.Module) -> dict[str, str]:
    """`CALLS` as call (`METHOD route`) -> inventory entry."""
    found = ast.literal_eval(_assigned(tree, "CALLS"))
    assert isinstance(found, dict)
    return {str(call): str(entry) for call, entry in found.items()}


def row_problems(key: tuple[str, str], entry: str, evidence: str, table: dict[str, str], text: str) -> list[str]:
    """Why a row `key: Known(entry, evidence)` of `KNOWN_OVER`, `key` being (call, state), stands for no recorded
    known violation of the inventory `text`, with the timing test's `CALLS` as `table` (module docstring); empty when
    it does."""
    call, state = key
    problems = volume_check.row_problems(call, entry, evidence, table, text)
    if state not in STATES:
        problems.append(f"{call}, {state}: the state is none of {STATES}")
    found = volume_check.EVIDENCE.match(evidence)
    rest = evidence[found.end() :] if found else ""
    if found and rest != state and not rest.startswith((f"{state} ", f"{state},", f"{state};")):
        problems.append(f"{call}, {state}: the evidence does not name the state after '<k> of <n> ' ({evidence!r})")
    if evidence not in volume_check.entries(text, "Violations").get(entry, ""):
        problems.append(f"{call}, {state}: the entry {entry} does not hold the evidence word for word")
    return problems


@pytest.mark.parametrize("path", TIMING_TESTS, ids=lambda path: path.name)
def test_every_known_violation_is_a_recorded_violation_of_the_inventory_with_its_evidence(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    rows, table = known_over(tree), calls(tree)
    assert table, "CALLS is read"
    assert rows, "KNOWN_OVER is read"
    text = INVENTORY.read_text(encoding="utf-8")
    problems = [
        problem
        for key, (entry, evidence) in rows.items()
        for problem in row_problems(key, entry, evidence, table, text)
    ]
    assert problems == []


@pytest.mark.parametrize("path", TIMING_TESTS, ids=lambda path: path.name)
def test_every_call_names_the_entry_its_route_has(path: Path) -> None:
    states = volume_check.route_states(INVENTORY.read_text(encoding="utf-8"))
    table = calls(ast.parse(path.read_text(encoding="utf-8")))
    unnamed = [name for name, entry in table.items() if f"[{entry}](#{entry.lower()})" not in states.get(name, "")]
    assert unnamed == [], "calls whose route's state in the inventory does not name their entry"


@pytest.mark.parametrize("path", TIMING_TESTS, ids=lambda path: path.name)
def test_known_over_is_bound_once_and_never_changed(path: Path) -> None:
    assert volume_check.changes(ast.parse(path.read_text(encoding="utf-8"))) == []


INVENTORY_SAMPLE = """## Violations

### V1

- Call: `POST /x`.
- Evidence: 2026-12-22, abc1234, 3 of 120 warm (hub).

### V2

- Call: `POST /y`.
- Measured on abc1234.

## Held in every measured cell

### M1

- Call: `GET /z` (head abc1234).

## Routes

| Method | Path | Auth | Kind | State |
|---|---|---|---|---|
| POST | `/x` | browser | plain | violation [V1](#v1) |
| POST | `/y` | device | plain | violation [V2](#v2) |
| GET | `/z` | browser | plain | holds [M1](#m1) |
"""
SAMPLE_CALLS = {"POST /x": "V1", "POST /y": "V2", "GET /z": "M1"}
SAMPLE_EVIDENCE = "2026-12-22, abc1234, 3 of 120 warm (hub)"


def test_a_row_with_its_entry_and_evidence_passes() -> None:
    assert row_problems(("POST /x", "warm"), "V1", SAMPLE_EVIDENCE, SAMPLE_CALLS, INVENTORY_SAMPLE) == []


def test_a_row_whose_evidence_the_entry_does_not_hold_is_refused() -> None:
    """The row added without its inventory entry: the entry names the head, but not this evidence."""
    evidence = "2026-12-22, abc1234, 1 of 120 warm"
    problems = row_problems(("POST /y", "warm"), "V2", evidence, SAMPLE_CALLS, INVENTORY_SAMPLE)
    assert problems == ["POST /y, warm: the entry V2 does not hold the evidence word for word"]


def test_a_row_of_another_state_than_its_evidence_is_refused() -> None:
    later = "after a restart and the job"
    problems = row_problems(("POST /x", later), "V1", SAMPLE_EVIDENCE, SAMPLE_CALLS, INVENTORY_SAMPLE)
    assert problems == [
        f"POST /x, {later}: the evidence does not name the state after '<k> of <n> ' ({SAMPLE_EVIDENCE!r})"
    ]
    assert row_problems(("POST /x", "cold"), "V1", SAMPLE_EVIDENCE, SAMPLE_CALLS, INVENTORY_SAMPLE) == [
        f"POST /x, cold: the state is none of {STATES}",
        f"POST /x, cold: the evidence does not name the state after '<k> of <n> ' ({SAMPLE_EVIDENCE!r})",
    ]


def test_a_row_for_a_call_that_holds_or_of_another_entry_is_refused() -> None:
    problems = row_problems(("GET /z", "warm"), "M1", SAMPLE_EVIDENCE, SAMPLE_CALLS, INVENTORY_SAMPLE)
    assert problems == [
        "GET /z: M1 is no ### Vn of the section Violations",
        "GET /z: the section Routes does not mark this route 'violation M1' ('holds [M1](#m1)')",
        "GET /z: the entry M1 does not name the head abc1234 of the evidence",
        "GET /z, warm: the entry M1 does not hold the evidence word for word",
    ]
    assert row_problems(("POST /y", "warm"), "V1", SAMPLE_EVIDENCE, SAMPLE_CALLS, INVENTORY_SAMPLE) == [
        "POST /y: entry V1 is not its row of CALLS (V2)",
        "POST /y: the section Routes does not mark this route 'violation V1' ('violation [V2](#v2)')",
    ]


def test_a_row_without_a_run_over_is_refused() -> None:
    text = INVENTORY_SAMPLE.replace("3 of 120", "0 of 120")
    evidence = SAMPLE_EVIDENCE.replace("3 of 120", "0 of 120")
    assert row_problems(("POST /x", "warm"), "V1", evidence, SAMPLE_CALLS, text) == [
        f"POST /x: the run must show it over ({evidence!r})"
    ]


def test_the_readers_refuse_a_row_without_its_facts() -> None:
    """The readers fail on a row that is no `Known(entry, evidence)` or whose key is no (call, state), and find the
    rows of the real file."""
    for bad in (
        'KNOWN_OVER = {("POST /x", "warm"): "V1: some text"}\n',
        'KNOWN_OVER = {"POST /x": Known("V1", "e")}\n',
        'KNOWN_OVER = {("POST /x", "warm"): Known("V1")}\n',
    ):
        with pytest.raises(AssertionError):
            known_over(ast.parse(bad))
    for path in TIMING_TESTS:
        rows = known_over(ast.parse(path.read_text(encoding="utf-8")))
        assert all(volume_check.EVIDENCE.match(evidence) for _entry, evidence in rows.values())


@pytest.mark.parametrize("path", TIMING_TESTS, ids=lambda path: path.name)
def test_the_timing_test_reads_its_rows_from_this_check(path: Path) -> None:
    """Each timing test checks its rows as the process holds them with this module's `row_problems`, before it measures
    and before its verdict (`known_rows_hold`)."""
    text = path.read_text(encoding="utf-8")
    assert "known_check.row_problems(" in text
    assert text.count("    known_rows_hold()\n") + text.count("    known_rows_hold()  #") == 2
