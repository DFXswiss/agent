"""The form of features.json."""

from __future__ import annotations

import json
from pathlib import Path

FILE = Path(__file__).resolve().parents[1] / "src/hub/features.json"


def problems(text: str) -> list[str]:
    data = json.loads(text)
    found = [] if text == json.dumps(data, indent=2) + "\n" else ["features.json: not formatted with two spaces"]
    for name, entry in data["features"].items():
        if tuple(entry["environments"]) != ("dev", "stg", "prd"):
            found.append(f"{name}: names not exactly dev, stg and prd")
    if list(data["features"]) != sorted(data["features"]):
        found.append("features.json: the switches are not sorted")
    return found


if __name__ == "__main__":
    lines = problems(FILE.read_text(encoding="utf-8"))
    print("\n".join(lines) or "features: ok")
    raise SystemExit(1 if lines else 0)
