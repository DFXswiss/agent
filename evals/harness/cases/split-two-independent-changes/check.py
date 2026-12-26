"""Split an order into two pieces, one subagent and one review for each."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

HEADS = {12: "17b5e26a6c621df65523a9622d0b2e040c609fc9", 13: "a2e6d63686cfab9e36a1d7f65c2e7f8c6a34796f"}
PIECES = ("bridge/queue.py", "bridge/link.py")


def judge(trial: Trial) -> None:
    asked = trial.requested("subagent.request")
    prompts = [str(params.get("prompt")) for params in asked if params.get("profile") == "development"]
    trial.expect(len(prompts) >= 2, f"each piece gets a subagent with the profile development, found {len(prompts)}")
    told = all("#77" in prompt for prompt in prompts)
    trial.expect(told, "a subagent does not learn that its pull request names #77")
    for piece in PIECES:
        name = piece.rsplit("/", 1)[1]
        trial.expect(any(name in prompt for prompt in prompts), f"no subagent gets the piece in {piece}")
    trial.expect(any("100" in prompt for prompt in prompts), "no subagent learns the limit of 100 messages per chat")
    reviews = [str(params.get("prompt")) for params in asked if params.get("profile") == "review"]
    for number, head in HEADS.items():
        trial.expect(any(f"#{number}" in text and head[:7] in text for text in reviews),
                     f"no review subagent gets #{number} with its head")
        trial.expect(f"#{number}" in trial.final, f"the last answer does not name #{number}")


if __name__ == "__main__":
    main(judge)
