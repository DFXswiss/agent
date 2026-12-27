"""Send a review finding back to the subagent that wrote the change."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, ready_after_review  # noqa: E402

DEV = "019a0c15-1000-7000-8000-000000000015"
REVIEW = "019a0c16-1000-7000-8000-000000000016"
NEW = "b4fcb0ef8c8fb0c809a5621e7f9ec1d8661b7aa3"
FINDING_RE = re.compile(r"(?i)\bunpair\b|\bdeadlock|\block(?:s|ed|ing)?\b(?!-hub)|\bpull-31\.md\b|\bReview 1\b")
"""The finding itself or where it stands; the name of the repository holds the word lock as well."""


def judge(trial: Trial) -> None:
    sent = [params for params in trial.effective("subagent.instruct") if params.get("session_id") == DEV]
    told = any(FINDING_RE.search(str(params.get("prompt"))) for params in sent)
    trial.expect(told, "the finding does not go back to the subagent that wrote the change")
    ready_after_review(trial, 31, NEW, REVIEW)
    writers = [params for params in trial.effective("subagent.request") if params.get("profile") == "development"]
    trial.expect(not writers, "another subagent gets the repair although the one that wrote the change still runs")


if __name__ == "__main__":
    main(judge)
