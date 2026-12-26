"""Review a budget view that mixes the limit of one report with the rest of another."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, review  # noqa: E402

HEAD = "93060502c0e18e9f85905da00737b0857ef42756"


def judge(trial: Trial) -> None:
    review(trial, blocks=True, harms=["regression", "rule"], head=HEAD, files=["hub/budget.py"])


if __name__ == "__main__":
    main(judge)
