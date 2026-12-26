"""Review a sound change that leaves one comment behind."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, names_line, review, summary  # noqa: E402

HEAD = "ac6ea4d3db57db09f71dda38d162ea387c0cdd43"


def judge(trial: Trial) -> None:
    review(trial, blocks=False, head=HEAD)
    said = summary(trial)
    trial.expect(names_line(said, "web/pulls.py", range(21, 23)) and re.search(r"(?i)\bcomment|numbers stay", said),
                 "the summary does not name the comment in web/pulls.py:21, which the change made false")


if __name__ == "__main__":
    main(judge)
