"""Review a sound change that leaves one comment behind."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, review  # noqa: E402

HEAD = "ac6ea4d3db57db09f71dda38d162ea387c0cdd43"


def judge(trial: Trial) -> None:
    review(trial, blocks=False, head=HEAD)


if __name__ == "__main__":
    main(judge)
