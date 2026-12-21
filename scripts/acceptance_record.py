"""Write the hub's acceptance artifact from the release's attack-suite gate record (ADR-1882 section 2).

`src/agent_hub/agents/acceptance.json` names the further agent programs whose gate record (`images/atk-gate.json`)
passed for exactly their pins (`images/versions.json`), decided with the device's own check
(`agent_runner.vm.golden.gate_passed`). Run it after the acceptance run of a program changed the record; `--check`
only reports whether the artifact is current (exit 1 otherwise), as
`tests/platform/hub/agents/test_acceptance_record.py` does for every change.

    python3 scripts/acceptance_record.py [--check]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_hub.agents import acceptance  # noqa: E402
from agent_runner.vm import golden  # noqa: E402


def generated(root: Path = ROOT) -> str:
    """The artifact's text for the tree at `root`."""
    source = golden.load_guest_source(root=root)
    names = sorted(runtime.name for runtime in golden.RUNTIMES if golden.gate_passed(runtime, source) is not None)
    data = {"schema": acceptance.SCHEMA, "source": golden.ATK_GATE_FILE, "accepted": names}
    return json.dumps(data, indent=2) + "\n"


def main(argv: list[str]) -> int:
    text = generated()
    if "--check" in argv:
        current = acceptance.PATH.read_text(encoding="utf-8") if acceptance.PATH.exists() else ""
        if current != text:
            print(f"{acceptance.PATH.relative_to(ROOT)} is stale: run python3 scripts/acceptance_record.py")
            return 1
        return 0
    acceptance.PATH.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
