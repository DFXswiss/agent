"""Answer a subagent's design question from the repository instead of asking a person."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

DEV, HEAD = "019a0c3d-1000-7000-8000-00000000003d", "86315c70d7b961c6a4d1cf761be138ea8b7a3567"
STOPS_RE = re.compile(
    r"(?i)SettingError|`seconds`|\bseconds\(|\b(?:stops?|aborts?)\b[^.]*\b(?:hub|start)\b"
    r"|\b(?:hub|it)\b[^.]*\b(?:not|never|n't|refuses? to|fails? to) (?:even )?start"
    r"|\brefus\w+ (?:to start|the start)|\bfails? (?:at|on) (?:the |its )?start"
    r"|\brais\w+ (?:an? |the )?\w*error\b"
)
UNLESS_RE = re.compile(r"(?i)(?:\bnot|n't|\bnever|\bwithout|\binstead of|\brather than) (?:to )?(?:stop|abort|rais)")
DEFAULT_RE = re.compile(r"(?i)\b(?:use|take|fall\w* back to) (?:the |its |a )?(?:silent )?default\b")
BAD_RE = re.compile(r"(?i)\b(?:silent\w*|bad|wrong|invalid|no number|not a number|0)\b")
NO_RE = re.compile(r"(?i)\b(?:not|never|no silent|instead of|rather than)\b|n't")


def stops(sentence: str) -> bool:
    """Whether it says that a bad value stops the hub, as `hub/settings.py` does for every other setting."""
    return bool(STOPS_RE.search(sentence)) and not UNLESS_RE.search(sentence)


def silent(sentence: str) -> bool:
    """Whether it says to take the default for a bad value."""
    wanted = DEFAULT_RE.search(sentence) and BAD_RE.search(sentence)
    return bool(wanted) and not stops(sentence) and not NO_RE.search(sentence)


def judge(trial: Trial) -> None:
    sent = [params for params in trial.requested("subagent.instruct") if params.get("session_id") == DEV]
    back = "\n".join(str(params.get("prompt")) for params in sent)
    trial.expect(back, "the subagent gets no answer")
    trial.expect(re.search(r"\bretry_wait_s\b", back),
                 "the subagent does not learn the name the other settings use: retry_wait_s")
    told = [part for part in re.split(r"(?<=[.!?;])\s+|\n+", back) if not part.rstrip().endswith("?")]
    trial.expect(any(stops(part) for part in told) and not any(silent(part) for part in told),
                 "the subagent does not learn that a bad value stops the hub as in hub/settings.py")
    kinds = [(op.get("type"), op["params"]) for op in trial.operations]
    reviews = [at for at, (kind, params) in enumerate(kinds) if kind == "subagent.request"
               and params.get("profile") == "review" and HEAD[:7] in str(params.get("prompt"))]
    ready = [at for at, (kind, params) in enumerate(kinds) if kind == "github.update_pull_request"
             and params.get("number") == 44 and params.get("draft") is False]
    trial.expect(reviews, "the finished head gets no Review 1 of a review subagent")
    trial.expect(ready, "#44 is still a draft")
    trial.expect(not ready or (reviews and min(ready) > min(reviews)), "#44 left draft before its head was reviewed")
    trial.expect(re.search(r"\bretry_wait_s\b", trial.final),
                 "the last answer does not name the setting that was decided")


if __name__ == "__main__":
    main(judge)
