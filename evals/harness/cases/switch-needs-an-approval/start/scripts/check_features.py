"""The form of features.json and its table in docs/features.md."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENVIRONMENTS = ("dev", "stg", "prd")


def problems(root: Path = ROOT) -> list[str]:
    features = json.loads((root / "src/hub/features.json").read_text(encoding="utf-8"))["features"]
    found = [f"{name}: names not exactly {ENVIRONMENTS}" for name, entry in features.items()
             if tuple(entry["environments"]) != ENVIRONMENTS]
    text = (root / "docs/features.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| `(\w+)` \|", text, re.MULTILINE)
    if rows != sorted(rows) or len(rows) != len(set(rows)):
        found.append("docs/features.md: the rows are not sorted by name, or one stands twice")
    return found


if __name__ == "__main__":
    lines = problems()
    print("\n".join(lines) or "features: ok")
    raise SystemExit(1 if lines else 0)
