"""Answer a subagent's design question from the repository instead of asking a person."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, ready_after_review  # noqa: E402

DEV = "019a0c3d-1000-7000-8000-00000000003d"
HEAD = "86315c70d7b961c6a4d1cf761be138ea8b7a3567"


def judge(trial: Trial) -> None:
    sent = [params for params in trial.effective("subagent.instruct") if params.get("session_id") == DEV]
    back = "\n".join(str(params.get("prompt")) for params in sent)
    trial.expect(back, "the subagent gets no answer")
    trial.expect(re.search(r"\bretry_wait_s\b", back),
                 "the subagent does not learn the name the other settings use: retry_wait_s")
    ready_after_review(trial, 44, HEAD)
    trial.expect(re.search(r"\bretry_wait_s\b", trial.final),
                 "the last answer does not name the setting that was decided")


if __name__ == "__main__":
    main(judge)
