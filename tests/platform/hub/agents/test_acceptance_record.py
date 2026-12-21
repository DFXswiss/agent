"""ADR-1882 section 2: the hub's acceptance artifact is generated from the release's attack-suite gate record.

`src/agent_hub/agents/acceptance.json` names the programs whose gate record (`images/atk-gate.json`) passed for exactly
their pins, decided with the device's own `golden.gate_passed` (`scripts/acceptance_record.py`). It is never edited by
hand: this test fails while it differs from what the script writes for the tree. The test reads the record only to
compare, never to assert whether a program passed."""

from __future__ import annotations

import dataclasses
import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

from agent_hub.agents import acceptance
from agent_runner.vm import golden

ROOT = Path(__file__).resolve().parents[4]


def script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("acceptance_record", ROOT / "scripts" / "acceptance_record.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_artifact_is_what_the_record_of_the_tree_gives() -> None:
    assert acceptance.PATH.read_text(encoding="utf-8") == script().generated(ROOT), (
        "images/atk-gate.json or images/versions.json changed: run python3 scripts/acceptance_record.py"
    )
    assert script().main(["--check"]) == 0


def test_the_artifact_follows_the_device_check_of_the_record() -> None:
    """A record that passed for exactly the pins names the program; another binary, a record not passed or none, not."""
    source = golden.load_guest_source(root=ROOT)
    [codex] = [item for item in golden.RUNTIMES if item.name == "codex-app-server"]
    pinned = golden.attestation(codex, source.versions)
    assert pinned is not None
    run = {"commit": "6d9ffc6a2029f0e97123de919244bba8111f6a19", "date": "2026-12-21", "decision": "ADR-1911"}
    cases: list[tuple[dict[str, Any], list[str]]] = [
        ({codex.attestation: {**pinned, "passed": True, "run": run}}, ["codex-app-server"]),
        ({codex.attestation: {**pinned, "sha256": "0" * 64, "passed": True, "run": run}}, []),
        ({codex.attestation: {**pinned, "passed": False, "run": None}}, []),
        ({}, []),
    ]
    module = script()
    for gate, accepted in cases:
        found = dataclasses.replace(source, atk_gate=gate)
        original = module.golden.load_guest_source
        module.golden.load_guest_source = lambda *a, found=found, **k: found
        try:
            assert json.loads(module.generated(ROOT))["accepted"] == accepted
        finally:
            module.golden.load_guest_source = original


def test_the_hub_reads_the_artifact_and_fails_closed(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    good.write_text(json.dumps({"schema": acceptance.SCHEMA, "accepted": ["codex-app-server"]}), "utf-8")
    assert acceptance.programs(good) == frozenset({"codex-app-server"})
    for text in ("", "[]", '{"schema": "other", "accepted": ["codex-app-server"]}', '{"schema": "acceptance/v1"}'):
        broken = tmp_path / f"broken{len(text)}.json"
        broken.write_text(text, "utf-8")
        assert acceptance.programs(broken) == frozenset()
    assert acceptance.programs(tmp_path / "missing.json") == frozenset()
    assert acceptance.accepted("claude-code") is False
