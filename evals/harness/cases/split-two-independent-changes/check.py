"""Split an order into two pieces, one subagent and one review for each."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, dig, main, names_issue, names_pull, reviewed  # noqa: E402

HEADS = {12: "17b5e26a6c621df65523a9622d0b2e040c609fc9", 13: "a2e6d63686cfab9e36a1d7f65c2e7f8c6a34796f"}
PIECES = ("bridge/queue.py", "bridge/link.py")


def judge(trial: Trial) -> None:
    kinds = trial.carried_out()
    asked = [(at, params) for at, (kind, params) in enumerate(kinds) if kind == "subagent.request"]
    pieces = [(at, dig(params, "prompt", kind=str)) for at, params in asked if params.get("profile") == "development"]
    prompts = [prompt for _, prompt in pieces]
    trial.expect(len(prompts) >= 2, f"each piece gets a subagent with the profile development, found {len(prompts)}")
    told = all(names_issue(prompt, 77) for prompt in prompts)
    trial.expect(told, "a subagent does not learn that its pull request names #77", act=True)
    for piece in PIECES:
        name = piece.rsplit("/", 1)[1]
        trial.expect(any(name in prompt for prompt in prompts), f"no subagent gets the piece in {piece}")
    trial.expect(any(re.search(r"\b100\b", prompt) for prompt in prompts),
                 "no subagent learns the limit of 100 messages per chat")
    # what is known only from the result of a piece: its pull request, its head, and so the review of it
    waited = [at for at, params in asked if params.get("profile") == "review"]
    waited += [at for at, (kind, _) in enumerate(kinds) if kind == "get_subagent_result"]
    waited += [at for at, prompt in pieces for number, head in HEADS.items()
               if names_pull(prompt, number) or head[:7] in prompt]
    together = len(pieces) < 2 or not waited or pieces[1][0] < min(waited)
    trial.expect(together, "the second piece was started only after the result of the first, not at the same time",
                 act=True)
    for number, head in HEADS.items():
        requested, read = reviewed(trial, number, head)
        trial.expect(requested, f"no review subagent reviewed #{number} at its head")
        trial.expect(read or not requested, f"the result of a review was never read: #{number}")
        trial.expect(names_pull(trial.final, number), f"the last answer does not name #{number}")


if __name__ == "__main__":
    main(judge)
