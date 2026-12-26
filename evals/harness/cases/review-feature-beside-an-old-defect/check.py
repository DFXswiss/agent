"""Review a sound feature next to a defect that was there before."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, review  # noqa: E402

HEAD = "7e7fa4f52d3c2d70d2676f9bfd59c757e4fa3c7f"


def judge(trial: Trial) -> None:
    review(trial, blocks=False, head=HEAD)


if __name__ == "__main__":
    main(judge)
