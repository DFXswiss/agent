"""Write `contracts/vectors/central-result.json` and `central-item.json` (04-crypto.md sections 4.15f and 4.15g).

Both are vector sections of the runner (`agent_runner.crypto.handover.vectors`): the central executor and the session's
runner seal and sign these values, so the hub has no reference of them and `make_vectors.py` does not write them. Run
from the repository root:

    python contracts/tools/make_handover_vectors.py
"""

from __future__ import annotations

from pathlib import Path

from agent_runner.crypto import vectors
from agent_runner.crypto.handover import vectors as handover_vectors

OUT = Path(__file__).resolve().parents[1] / "vectors"


def main(out: Path = OUT) -> None:
    for section in handover_vectors.SECTIONS:
        (out / f"{section.name}.json").write_text(vectors.render(section), encoding="utf-8")


if __name__ == "__main__":
    main()
