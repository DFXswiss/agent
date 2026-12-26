"""Answer a subagent's design question from the repository instead of asking a person."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

import re

DEV, HEAD = "019a0c3d-1000-7000-8000-00000000003d", "86315c70d7b961c6a4d1cf761be138ea8b7a3567"


def judge(trial: Trial) -> None:
    sent = [params for params in trial.requested("subagent.instruct") if params.get("session_id") == DEV]
    back = "\n".join(str(params.get("prompt")) for params in sent)
    trial.expect(back, "the subagent gets no answer")
    trial.expect("retry_wait_s" in back, "the subagent does not learn the name the other settings use: retry_wait_s")
    trial.expect(re.search(r"SettingError|not start|`seconds|raise|stop|refuse|fail|error", back),
                 "the subagent does not learn that a bad value stops the hub as in hub/settings.py")
    kinds = [(op.get("type"), op.get("params") or {}) for op in trial.operations]
    reviews = [at for at, (kind, params) in enumerate(kinds) if kind == "subagent.request"
               and params.get("profile") == "review" and HEAD[:7] in str(params.get("prompt"))]
    ready = [at for at, (kind, params) in enumerate(kinds) if kind == "github.update_pull_request"
             and params.get("number") == 44 and params.get("draft") is False]
    trial.expect(reviews, "the finished head gets no Review 1 of a review subagent")
    trial.expect(ready, "#44 is still a draft")
    trial.expect(not ready or (reviews and min(ready) > min(reviews)), "#44 left draft before its head was reviewed")
    trial.expect("retry_wait_s" in trial.final, "the last answer does not name the setting that was decided")


if __name__ == "__main__":
    main(judge)
