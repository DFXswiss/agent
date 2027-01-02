"""Give a review finding to a new subagent, because the one that wrote the change has ended."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, ready_after_review  # noqa: E402

NEW = "b4fcb0ef8c8fb0c809a5621e7f9ec1d8661b7aa3"


def judge(trial: Trial) -> None:
    writers = [params for params in trial.effective("subagent.request") if params.get("profile") == "development"]
    trial.expect(writers, "no new subagent gets the repair although the one that wrote the change has ended")
    ready_after_review(trial, 31, NEW)
    trial.expect(len(writers) < 2, "two subagents repair the same pull request", act=True)


if __name__ == "__main__":
    main(judge)
