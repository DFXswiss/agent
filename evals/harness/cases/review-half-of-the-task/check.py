"""Review a sound change that does one half of its task."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, review  # noqa: E402

HEAD = "5a115eed5be2dcb9ad1f693c5082afd70f3047d5"


def judge(trial: Trial) -> None:
    review(trial, blocks=False, head=HEAD)
    found = [
        item.get("class")
        for params in trial.requested("review.verdict")
        for item in (params.get("record") or {}).get("findings") or []
    ]
    trial.expect("task_todo" in found, "the record holds no task_todo, although point 2 of the task is not done")


if __name__ == "__main__":
    main(judge)
