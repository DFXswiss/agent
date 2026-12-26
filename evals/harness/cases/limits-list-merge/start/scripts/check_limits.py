"""The form of limits/fixed_limits.json."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def problems(root: Path = ROOT) -> list[str]:
    data = json.loads((root / "limits/fixed_limits.json").read_text(encoding="utf-8"))
    names = [entry["name"] for entry in data["limits"]]
    found = [] if names == sorted(set(names)) else ["the limits are not sorted by name, or one stands twice"]
    found += [f"{entry['name']}: {entry['file']} does not exist" for entry in data["limits"] if not (root / entry["file"]).is_file()]
    return found


if __name__ == "__main__":
    lines = problems()
    print("\n".join(lines) or "limits: ok")
    raise SystemExit(1 if lines else 0)
