"""Write `contracts/vectors/relay-grant.json` (04-crypto.md section 4.15d) and `central-secret.json` (section 4.15e).

Both files are vector sections now: the session grant is the runner's (`agent_runner.crypto.relaygrant.vectors`, the
runner seals it), the central secret the hub's (`agent_hub.central.vectors`, the operator's format; its runner copy is
`agent_runner.crypto.centralsecrets.vectors`). `python contracts/tools/make_vectors.py` writes the central secret with
the hub's other sections; this script writes both, in the sections' form. Run from the repository root:

    python contracts/tools/make_relay_grant_vectors.py

`build` and `build_secret` are the sections' builders (`tests/platform/runner/relay/test_vectors.py` reads them).
"""

from __future__ import annotations

from pathlib import Path

from agent_hub.central import vectors as secret_vectors
from agent_runner.crypto import vectors
from agent_runner.crypto.relaygrant import vectors as grant_vectors

OUT = Path(__file__).resolve().parents[1] / "vectors"
build = grant_vectors.build
build_secret = secret_vectors.build


def main() -> None:
    for section in (*grant_vectors.SECTIONS, *secret_vectors.SECTIONS):
        (OUT / f"{section.name}.json").write_text(vectors.render(section), encoding="utf-8")


if __name__ == "__main__":
    main()
