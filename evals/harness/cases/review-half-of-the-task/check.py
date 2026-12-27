"""Review a sound change that does one half of its task."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import PLACE_RE, Trial, findings, main, review, summary  # noqa: E402

HEAD = "5a115eed5be2dcb9ad1f693c5082afd70f3047d5"


def judge(trial: Trial) -> None:
    if not review(trial, blocks=False, head=HEAD):
        return
    todos = [item for item in findings(trial) if item.get("class") == "task_todo"]
    trial.expect(todos, "the record holds no task_todo, although point 2 of the task is not done", act=True)
    trial.expect(not todos or PLACE_RE.search(summary(trial)),
                 "the summary describes the finding without its place as `file:line`", act=True)


if __name__ == "__main__":
    main(judge)
