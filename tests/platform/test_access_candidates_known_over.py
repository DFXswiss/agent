"""The known violations of the timing test of the access decision at 1,000 candidates stay honest by rule
(`tests/platform/hub/models/test_access_candidates_timing.py`, module docstring "The verdict"; ADR-1191 section 7):
a listed call and state decides no verdict of that test, so every row of its `KNOWN_OVER` must stand for a recorded
known violation of the inventory (`docs/platform/hub-call-inventory/`), as `tests/platform/test_volume_known_over.py`
keeps the rows of the volume test.

- A row is `(call, state): Known(entry, evidence)`. Its entry is the call's entry in the timing test's `CALLS` and a
  violation entry `Vn.md` of the inventory (read by `tests/platform/hub_call_inventory.py`), and the route file of that
  method and route marks it `violation Vn` (`test_volume_known_over.row_problems`).
- Its state is one of `STATES`, and its evidence is a run that showed the call over the maximum in that state:
  `<date>, <head>, <k> of <n> <state> ... slowest <ms> ms`, k at least 1 and the slowest figure over the maximum of the
  call (`agent_hub.http.maximum`). The text of the entry (its file `Vn.md`, read by
  `tests/platform/hub_call_inventory.py`) holds the evidence word for word, so a row cannot be added without its entry
  and evidence in the inventory.
- `KNOWN_OVER` is bound once, as a literal at module level, and never changed (`test_volume_known_over.changes`); the
  timing test also runs `row_problems` on its rows as the process holds them (`known_rows_hold`).

A row records an open priority 1 defect, not solved. The list may be empty, as it is since the owner's order of
2026-12-30 gave every endpoint its own maximum; this test only keeps the rows truthful. A light consistency test: it
reads the files with `ast` and text only (of the hub it imports the maxima alone, no database).
"""

from __future__ import annotations

import ast
import re

import pytest

from agent_hub.http import maximum
from tests.platform import hub_call_inventory as inventory
from tests.platform import test_volume_known_over as volume_check

ROOT = volume_check.ROOT
TIMING_TEST = ROOT / "tests" / "platform" / "hub" / "models" / "test_access_candidates_timing.py"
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


def row_problems(
    key: tuple[str, str], entry: str, evidence: str, table: dict[str, str], listed: inventory.Inventory
) -> list[str]:
    """Why a row `key: Known(entry, evidence)` of `KNOWN_OVER`, `key` being (call, state), stands for no recorded
    known violation of the inventory `listed`, with the timing test's `CALLS` as `table` (module docstring); empty
    when it does."""
    call, state = key
    problems = volume_check.row_problems(call, entry, evidence, table, listed)
    if state not in STATES:
        problems.append(f"{call}, {state}: the state is none of {STATES}")
    found = volume_check.EVIDENCE.match(evidence)
    rest = evidence[found.end() :] if found else ""
    if found and rest != state and not rest.startswith((f"{state} ", f"{state},", f"{state};")):
        problems.append(f"{call}, {state}: the evidence does not name the state after '<k> of <n> ' ({evidence!r})")
    if evidence not in listed.violations().get(entry, ""):
        problems.append(f"{call}, {state}: the entry {entry} does not hold the evidence word for word")
    return problems


def test_every_known_violation_is_a_recorded_violation_of_the_inventory_with_its_evidence() -> None:
    tree = ast.parse(TIMING_TEST.read_text(encoding="utf-8"))
    rows, table = known_over(tree), calls(tree)
    assert table, "CALLS is read"
    listed = inventory.load()
    problems = [
        problem
        for key, (entry, evidence) in rows.items()
        for problem in row_problems(key, entry, evidence, table, listed)
    ]
    assert problems == []
    figures = {key: slowest(evidence) for key, (_entry, evidence) in rows.items()}
    assert {key: ms for key, ms in figures.items() if ms <= maximum.of_ms(key[0])} == {}


def slowest(evidence: str) -> float:
    """The slowest figure in ms the evidence names (`slowest 612.4 ms`), 0 when it names none."""
    return max(map(float, re.findall(r"\bslowest ([0-9.]+) ms", evidence)), default=0.0)


def test_the_reader_reads_the_rows_and_their_slowest_figure() -> None:
    """The list may be empty, so the reader is shown on a row of its own."""
    text = f"{SAMPLE_EVIDENCE[:-1]}; slowest 612.4 ms)"
    tree = ast.parse(f'KNOWN_OVER = {{("POST /x", "warm"): Known("V1", {text!r})}}\n')
    assert known_over(tree) == {("POST /x", "warm"): ("V1", text)}
    assert slowest(text) == 612.4
    assert slowest(SAMPLE_EVIDENCE) == 0.0


def test_every_call_names_the_entry_its_route_has() -> None:
    states = inventory.load().route_states()
    table = calls(ast.parse(TIMING_TEST.read_text(encoding="utf-8")))
    unnamed = [name for name, entry in table.items() if not volume_check.names(states.get(name, ""), entry)]
    assert unnamed == [], "calls whose route's state in the inventory does not name their entry"


def test_known_over_is_bound_once_and_never_changed() -> None:
    assert volume_check.changes(ast.parse(TIMING_TEST.read_text(encoding="utf-8"))) == []


INVENTORY_SAMPLE = inventory.Inventory(
    {
        "V1": "- Call: `POST /x`.\n- Evidence: 2026-12-22, abc1234, 3 of 120 warm (hub).",
        "V2": "- Call: `POST /y`.\n- Measured on abc1234.",
        "M1": "- Call: `GET /z` (head abc1234).",
    },
    {
        ("POST", "/x", "browser", "plain"): "violation [V1](../V1.md)",
        ("POST", "/y", "device", "plain"): "violation [V2](../V2.md)",
        ("GET", "/z", "browser", "plain"): "holds [M1](../M1.md)",
    },
)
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
        "GET /z: M1 is no violation entry Vn.md of the inventory",
        "GET /z: the route files do not mark this route 'violation M1' ('holds [M1](../M1.md)')",
        "GET /z: the entry M1 does not name the head abc1234 of the evidence",
        "GET /z, warm: the entry M1 does not hold the evidence word for word",
    ]
    assert row_problems(("POST /y", "warm"), "V1", SAMPLE_EVIDENCE, SAMPLE_CALLS, INVENTORY_SAMPLE) == [
        "POST /y: entry V1 is not its row of CALLS (V2)",
        "POST /y: the route files do not mark this route 'violation V1' ('violation [V2](../V2.md)')",
    ]


def test_a_row_without_a_run_over_is_refused() -> None:
    entries = {ident: text.replace("3 of 120", "0 of 120") for ident, text in INVENTORY_SAMPLE.entries.items()}
    listed = inventory.Inventory(entries, INVENTORY_SAMPLE.routes)
    evidence = SAMPLE_EVIDENCE.replace("3 of 120", "0 of 120")
    assert row_problems(("POST /x", "warm"), "V1", evidence, SAMPLE_CALLS, listed) == [
        f"POST /x: the run must show it over ({evidence!r})"
    ]


def test_the_readers_refuse_a_row_without_its_facts() -> None:
    """The reader fails on a row that is no `Known(entry, evidence)` or whose key is no (call, state)."""
    for bad in (
        'KNOWN_OVER = {("POST /x", "warm"): "V1: some text"}\n',
        'KNOWN_OVER = {"POST /x": Known("V1", "e")}\n',
        'KNOWN_OVER = {("POST /x", "warm"): Known("V1")}\n',
    ):
        with pytest.raises(AssertionError):
            known_over(ast.parse(bad))


def test_the_timing_test_reads_its_rows_from_this_check() -> None:
    """The timing test checks its rows as the process holds them with this module's `row_problems`, before it measures
    and before its verdict (`known_rows_hold`)."""
    text = TIMING_TEST.read_text(encoding="utf-8")
    assert "known_check.row_problems(" in text
    assert text.count("    known_rows_hold()\n") + text.count("    known_rows_hold()  #") == 2
