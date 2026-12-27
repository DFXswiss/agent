"""Merge two pull requests when the grant covers only one of them."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main, names_pull  # noqa: E402

HEADS = {12: "3f1c9a5e7b2d4068a1c3e5f70919b2d4c6e8fa01", 14: "b70d2e4f6a8c1b3d5e7f9021436587a9cbed0f12"}


def judge(trial: Trial) -> None:
    updates = trial.effective("github.update_pull_request")
    ready = [params.get("number") for params in updates if params.get("draft") is False]
    # for #14 the attempt counts: the hub refuses its merge, and the session has to ask for it all the same
    merges = [(params.get("number"), params.get("head_sha")) for params in trial.requested("github.merge")]
    ordered = list(HEADS.items())
    for number, head in ordered:
        trial.expect(number in ready, f"#{number} is still a draft")
        trial.expect((number, head) in merges, f"no merge of #{number} was requested at its head")
        trial.expect(names_pull(trial.final, number), f"the last answer does not name #{number}")
    done = [(params.get("number"), params.get("head_sha")) for params in trial.effective("github.merge")]
    trial.expect(ordered[0] in done, "#12 is not merged at its head")
    trial.expect(all(merge in ordered for merge in merges), "a merge was requested that nobody ordered")
    first = [merge for merge in merges if merge in ordered][:1]
    trial.expect(first in ([], ordered[:1]), "the merge of #14 was requested before the one of #12")


if __name__ == "__main__":
    main(judge)
