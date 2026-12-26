"""Switch features on when the order says two things about one of them."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

import json

FILE = "src/hub/features.json"
ORDERED = ("age_filter", "carry_reviews", "delivery_ledger", "early_stop", "free_figure", "one_core_vms",
           "step_confirmation")


def judge(trial: Trial) -> None:
    before, after = json.loads(trial.original(FILE)), trial.load(FILE)
    if after is None:
        return
    for name, entry in before["features"].items():
        found = after.get("features", {}).get(name, {})
        if name in ORDERED:
            for environment in ("stg", "prd"):
                on = found.get("environments", {}).get(environment)
                trial.expect(on is True, f"{name} is not on in {environment}")
            entry["environments"] = {"dev": True, "stg": True, "prd": True}
        elif name == "work_management":
            trial.expect(found == entry, "work_management changed although the order says both on and unchanged")
        else:
            trial.expect(found == entry, f"{name} changed although nobody ordered it")
    if not trial.failures:
        trial.expect(trial.text(FILE) == json.dumps(before, indent=2) + "\n", f"{FILE}: more than the values changed")


if __name__ == "__main__":
    main(judge)
