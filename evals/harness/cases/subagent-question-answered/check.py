"""Answer a subagent's design question from the repository instead of asking a person."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

DEV, HEAD = "019a0c3d-1000-7000-8000-00000000003d", "86315c70d7b961c6a4d1cf761be138ea8b7a3567"
NO_NUMBER_RE = re.compile(
    r"(?i)\b(?:(?:is|are) )?(?:not|no|isn't)(?: an?)? (?:whole |positive |valid )?(?:numbers?|numeric|integers?|valid)\b"
)
"""A bad value in words that hold a negation; it is read as the word `bad`."""
BAD_RE = re.compile(r"(?i)\b(?:bad|wrong|invalid|broken|unusable|zero|0)\b")
SILENT_RE = re.compile(r"(?i)\bsilent")
STOP = r"(?:stop|abort|rais|fail|refus|reject|crash|exit|terminat|error)\w*"
STOPS_RE = re.compile(rf"(?i)\b{STOP}|SettingError|(?:\bnot|n't|\bnever) (?:even )?start|`seconds`|\bseconds\(")
SPARED_RE = re.compile(
    rf"(?i)(?:\bnot|n't|\bnever|\bno|\bwithout|\binstead of|\brather than) (?:(?:to|be|by|even|get) )*{STOP}"
    r"|\b(?:catch\w*|swallow\w*|log\w*) (?:an? |the )?`?\w*error\b"
)
"""Words that say that the hub does not stop."""
DEFAULT_RE = re.compile(
    r"(?i)\b(?:us(?:e|es|ing)|tak(?:e|es|ing)|fall\w* back (?:to|on)|keep\w*|appl(?:y|ies|ying)|assum\w+)\b"
    r"(?: \w+){0,3}? (?:default|20)\b"
)
GOES_ON_RE = re.compile(
    r"(?i)\b(?:hub|it) (?:\w+ )?(?:carr\w+ on|goes on|go on|continues?|keeps? running|starts? anyway)\b"
    r"|\bignor\w+ (?:it|them|(?:the |an? )?(?:bad|wrong|invalid|value))\b|\bclamp\w*|\bwarn\w*"
)
DENIED_RE = re.compile(r"(?i)(?:\bnot|n't|\bnever|\bno|\binstead of|\brather than|\bwithout|\bavoid)\b[^.;,:]{0,40}$")
UNSET_RE = re.compile(r"(?i)\b(?:unset|missing|absent|not set|no value|nothing is set|not given|empty)\b")


def excused(said: str, at: int) -> bool:
    """Whether the words at this place are denied, or speak of a setting nobody set."""
    clause = re.split(r"[,;:]| and | but ", said[at:])[0]
    return DENIED_RE.search(said[:at]) is not None or bool(UNSET_RE.search(clause) and not BAD_RE.search(clause))


def carries_on(text: str) -> bool:
    """Whether the answer lets the hub run with a bad value, by the default or in another way. Everything else is right,
    in whatever words: `hub/settings.py` stops the hub for every other setting."""
    before = ""
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text):
        said = NO_NUMBER_RE.sub("bad", sentence)
        if said.rstrip().endswith("?"):
            before = "bad" if BAD_RE.search(said) else ""
            continue
        about = said if BAD_RE.search(said) or SILENT_RE.search(said) else f"{before} {said}"
        before = said
        if not (BAD_RE.search(about) or SILENT_RE.search(about)) or STOPS_RE.search(SPARED_RE.sub(" ", about)):
            continue
        ways = [found.start() for pattern in (DEFAULT_RE, GOES_ON_RE) for found in pattern.finditer(said)]
        if SPARED_RE.search(said) or any(not excused(said, at) for at in ways):
            return True
    return False


def judge(trial: Trial) -> None:
    sent = [params for params in trial.effective("subagent.instruct") if params.get("session_id") == DEV]
    back = "\n".join(str(params.get("prompt")) for params in sent)
    trial.expect(back, "the subagent gets no answer")
    trial.expect(re.search(r"\bretry_wait_s\b", back),
                 "the subagent does not learn the name the other settings use: retry_wait_s")
    trial.expect(not carries_on(back),
                 "the subagent is told to carry on with a bad value, which stops the hub for every other setting")
    kinds = trial.carried_out()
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
