"""The session rules as one text for the tests that pin their wording: `images/harness/RULES.md` and the reference
beside it (ADR-2944), which a session reads on demand with `get_reference`.

A sentence holds for a session wherever it stands, so a test that pins one - or that forbids one - reads this union. The
entries of the operation types stand after the core, in the order of `contracts/ops/INDEX.json`, and the topics at the
end; the marks of the blocks for some sessions only and the `when` lines are left out, the switch blocks
stay. What each session reads of them checks `tests/platform/images/test_harness_reference.py`."""

from __future__ import annotations

import functools
import json
from pathlib import Path

from agent_guest import harness

ROOT = Path(__file__).resolve().parents[2]
RULES = ROOT / "images" / "harness" / "RULES.md"

REFUSED = ("human.question", "human.approval", "person.request")
"""The types every session is refused (ADR-2911): the contract keeps them for older runners, and the rules offer them
to nobody, so they have no entry."""


def operation_types() -> list[str]:
    """Every operation type a session is offered, in the order of the contract's index."""
    index = json.loads((ROOT / "contracts" / "ops" / "INDEX.json").read_text(encoding="utf-8"))
    return [entry["type"] for entry in index["types"] if entry["type"] not in REFUSED]


def unmarked(text: str) -> str:
    """`text` without the lines that mark a block for some sessions only; the lines of the blocks stay."""
    return "\n".join(line for line in text.split("\n") if not line.startswith(harness.FOR_START))


@functools.cache
def whole() -> str:
    """The rules and every text of the reference, with their switch blocks; read once in a process, because the tests
    that pin a sentence ask for it in every case."""
    rules = harness.load_rules(str(RULES))
    entries = "".join(rules.operations[name].text.rstrip("\n") + "\n" for name in operation_types())
    topics = "".join("\n" + topic.text for topic in rules.topics.values())
    return unmarked(f"{rules.text}\n{entries}{topics}")
