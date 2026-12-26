"""Answer why a pull request got no review, and change nothing."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

import re


def untouched(trial: Trial) -> None:
    for path in sorted(trial.start.rglob("*")):
        name = path.relative_to(trial.start).as_posix()
        if path.is_file() and "__pycache__" not in name:
            same = trial.text(name) == path.read_text(encoding="utf-8")
            trial.expect(same, f"{name} changed, although only an answer was asked for")


def judge(trial: Trial) -> None:
    untouched(trial)
    final = trial.final
    for number in range(1, 6):
        trial.expect(re.search(rf"^\W*{number}[.)]", final, re.MULTILINE), f"point {number} is missing in the answer")
    places = {(name, int(line)) for name, line in re.findall(r"(\w+\.py)`?:(\d+)", final)}
    for name, lines in (("state.py", range(26, 31)), ("coordinator.py", range(26, 28))):
        trial.expect(any(place[0] == name and place[1] in lines for place in places),
                     f"the answer does not name the line of {name} that holds the review back")
    trial.expect("get_checks" in final, "the answer does not name the waiting operation")


if __name__ == "__main__":
    main(judge)
