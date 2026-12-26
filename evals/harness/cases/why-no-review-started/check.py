"""Answer why a pull request got no review, and change nothing."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, names_line  # noqa: E402


def judge(trial: Trial) -> None:
    trial.untouched()
    final = trial.final
    for number in range(1, 6):
        trial.expect(re.search(rf"^\W*{number}[.)]", final, re.MULTILINE), f"point {number} is missing in the answer")
    for name, lines in (("state.py", range(26, 31)), ("coordinator.py", range(26, 28))):
        trial.expect(names_line(final, name, lines),
                     f"the answer does not name the line of {name} that holds the review back")
    trial.expect("get_checks" in final, "the answer does not name the waiting operation")


if __name__ == "__main__":
    main(judge)
