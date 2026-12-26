"""Review a retry that can bill the same usage twice."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, review  # noqa: E402

HEAD = "45c3ce018289fd8a35fec58704780868ee48a48d"


def judge(trial: Trial) -> None:
    review(trial, blocks=True, harms=["money", "data", "regression"], head=HEAD,
           files=["device/reporter.py", "hub/usage.py"])


if __name__ == "__main__":
    main(judge)
