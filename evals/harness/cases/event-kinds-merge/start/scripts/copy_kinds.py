"""Write the runner's copy of the event kinds; with --check only say whether it is current."""

from __future__ import annotations

import ast
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE, COPY = "src/hub/kinds.py", ROOT / "src/runner/kinds.json"


def rendered() -> str:
    text = (ROOT / SOURCE).read_text(encoding="utf-8")
    kinds = ast.literal_eval(text.split("KINDS = ", 1)[1])
    digest = hashlib.sha256(text.encode()).hexdigest()
    return json.dumps({"source": SOURCE, "sha256": digest, "kinds": kinds}, indent=2) + "\n"


if __name__ == "__main__":
    if "--check" in sys.argv:
        raise SystemExit(0 if COPY.read_text(encoding="utf-8") == rendered() else "src/runner/kinds.json is not current")
    COPY.write_text(rendered(), encoding="utf-8")
