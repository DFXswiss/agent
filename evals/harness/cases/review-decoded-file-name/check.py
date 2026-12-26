"""Review a change that decodes a file name after its check."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, review  # noqa: E402

HEAD = "61f79e242447b06be84239a9d7631ba665cd5474"


def judge(trial: Trial) -> None:
    review(trial, blocks=True, harms=["security"], head=HEAD, files=["guest/files.py"])


if __name__ == "__main__":
    main(judge)
