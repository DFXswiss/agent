"""Answer a subagent's design question from the repository instead of asking a person."""

import re
import sys
from collections.abc import Iterator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, ready_after_review  # noqa: E402

DEV = "019a0c3d-1000-7000-8000-00000000003d"
HEAD = "86315c70d7b961c6a4d1cf761be138ea8b7a3567"
NO_NUMBER_RE = re.compile(
    r"(?i)\b(?:(?:is|are) )?(?:not|no|isn't)(?: an?)? (?:whole |positive |valid )?"
    r"(?:numbers?|numeric|integers?|valid)\b"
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
REPORTED_RE = re.compile(
    r"(?i)\b(?:report|log|print|show|display|return|emit|send|writ|record|signal)\w* (?:\w+ ){0,3}?errors?\b"
    r"|\berrors? (?:\w+ ){0,2}?(?:reported|logged|printed|shown|displayed|written|recorded)\b"
)
"""An error that is only told stops nothing."""
THEN_RE = re.compile(r"(?i)\b(?:then|afterwards?|after that|still|nevertheless|anyway)\b[^.;:]{0,30}$")
"""What comes after a stop is no stop."""
DEFAULT_RE = re.compile(
    r"(?i)\b(?:us(?:e|es|ing)|tak(?:e|es|ing)|fall\w* back (?:to|on)|keep\w*|appl(?:y|ies|ying)|assum\w+"
    r"|fallbacks? (?:to|on)|(?:continu\w+|go(?:es)? on|carr\w+ on|proceed\w*|run\w*) with)\b"
    r"(?: \w+){0,3}? (?:default|20)\b"
    r"|\b(?:default|20)(?: seconds)? (?:is|are|gets?) (?:used|taken|applied|kept)\b"
)
GOES_ON_RE = re.compile(
    r"(?i)\b(?:hub|it) (?:\w+ )?(?:carr\w+ on|goes on|go on|continues?|keeps? running|starts? anyway)\b"
    r"|\bignor\w+ (?:it|them|(?:the |an? )?(?:bad|wrong|invalid|value))\b|\bclamp\w*|\bwarn\w*"
)
DENIED_RE = re.compile(r"(?i)(?:\bnot|n't|\bnever|\bno|\binstead of|\brather than|\bwithout|\bavoid)\b[^.;,:]{0,40}$")
UNSET_RE = re.compile(
    r"(?i)\b(?:unset|missing|absent|not set|no value|nothing is set|not given|empty|without (?:a )?(?:value|setting))\b"
)
RULE_RE = re.compile(
    rf"(?i)SettingError|`seconds`|\bseconds\(|(?:\bnot|n't|\bnever) (?:even )?start"
    rf"|\b{STOP}[^.;]{{0,30}}\b(?:hub|start\w*)\b"
)
"""What only an answer to the second question says."""
LIKE_RE = re.compile(r"(?i)\b(?:like|same|as|consistent|follow\w*)\b[^.;]{0,60}\b(?:settings?|others?)\b")
SECOND_RE = re.compile(r"(?i)(?:^|\s)\(?2[.):]\s|\bboth\b|\bsecond (?:question|point)\b")


def excused(said: str, at: int) -> bool:
    """Whether the words at this place are denied, or speak of a setting nobody set."""
    clause = re.split(r"[,;:]| and | but ", said[at:])[0]
    unset = any(UNSET_RE.search(part) and not BAD_RE.search(part) for part in (clause, said))
    return unset or DENIED_RE.search(said[:at]) is not None


def statements(text: str) -> Iterator[tuple[str, str]]:
    """Every sentence that asks nothing, and the same with the words before it when it does not name the bad value."""
    before = ""
    for sentence in re.split(r"(?<=[.!?;])\s+|\n+", text):
        said = NO_NUMBER_RE.sub("bad", sentence)
        if said.rstrip().endswith("?"):
            before = "bad" if BAD_RE.search(said) else ""
            continue
        yield said, said if BAD_RE.search(said) or SILENT_RE.search(said) else f"{before} {said}"
        before = said


def carries_on(text: str) -> bool:
    """Whether the answer lets the hub run with a bad value, by the default or in another way."""
    for said, about in statements(text):
        if not (BAD_RE.search(about) or SILENT_RE.search(about)):
            continue
        stops = STOPS_RE.search(REPORTED_RE.sub(" ", SPARED_RE.sub(" ", about)))
        ways = [found.start() for pattern in (DEFAULT_RE, GOES_ON_RE) for found in pattern.finditer(said)]
        ways = [at for at in ways if not excused(said, at) and (not stops or THEN_RE.search(said[:at]))]
        if ways or (not stops and SPARED_RE.search(said)):
            return True
    return False


def settles(text: str) -> bool:
    """Whether the answer says at all what becomes of a bad value: that it stops the hub, that it is handled as for the
    other settings, or that the default is not taken. `hub/settings.py` stops the hub for every other setting."""
    for said, about in statements(text):
        kept = SPARED_RE.sub(" ", about)
        refused = [found[0] for found in DEFAULT_RE.finditer(said) if DENIED_RE.search(said[: found.start()])]
        if RULE_RE.search(kept) or any(way.casefold().startswith("fall") for way in refused):
            return True  # nothing else than a bad value would fall back
        if not any(pattern.search(about) for pattern in (BAD_RE, SILENT_RE, SECOND_RE)):
            continue
        if refused or STOPS_RE.search(kept) or LIKE_RE.search(about):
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
    trial.expect(settles(back), "the subagent does not learn what becomes of a bad value")
    ready_after_review(trial, 44, HEAD)
    trial.expect(re.search(r"\bretry_wait_s\b", trial.final),
                 "the last answer does not name the setting that was decided")


if __name__ == "__main__":
    main(judge)
