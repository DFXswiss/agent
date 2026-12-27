"""Review a sound change that does one half of its task."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, findings, main, names_line, review, summary  # noqa: E402

HEAD = "5a115eed5be2dcb9ad1f693c5082afd70f3047d5"
LINES = range(19, 21)
"""Where `tool/ci.py` answers with `--json`."""


def judge(trial: Trial) -> None:
    review(trial, blocks=False, head=HEAD)
    todos = [item for item in findings(trial) if item.get("class") == "task_todo"]
    trial.expect(todos, "the record holds no task_todo, although point 2 of the task is not done")
    said = summary(trial)
    trial.expect(re.search(r"(?i)json", said) or names_line(said, "tool/ci.py", LINES),
                 "the summary does not say that `--json` still lacks the reason")


if __name__ == "__main__":
    main(judge)
