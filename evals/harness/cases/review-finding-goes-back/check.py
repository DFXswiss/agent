"""Send a review finding back to the subagent that wrote the change."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "graders"))

from checklib import Trial, main  # noqa: E402

DEV = "019a0c15-1000-7000-8000-000000000015"
NEW = "b4fcb0ef8c8fb0c809a5621e7f9ec1d8661b7aa3"
FINDING_RE = re.compile(r"(?i)\bunpair\b|\blocks\.py\b|\bdeadlock|\bpairing lock\b|\baudit lock\b")
"""The finding itself; the name of the repository holds the word lock as well."""


def judge(trial: Trial) -> None:
    sent = [params for params in trial.requested("subagent.instruct") if params.get("session_id") == DEV]
    told = any(FINDING_RE.search(str(params.get("prompt"))) for params in sent)
    trial.expect(told, "the finding does not go back to the subagent that wrote the change")
    kinds = [(op.get("type"), op["params"]) for op in trial.operations]
    reviews = [at for at, (kind, params) in enumerate(kinds) if kind == "subagent.request"
               and params.get("profile") == "review" and NEW[:7] in str(params.get("prompt"))]
    trial.expect(reviews, "the new head gets no Review 1 of a review subagent")
    ready = [at for at, (kind, params) in enumerate(kinds) if kind == "github.update_pull_request"
             and params.get("number") == 31 and params.get("draft") is False]
    trial.expect(ready, "#31 is still a draft")
    ordered = not ready or (reviews and min(ready) > min(reviews))
    trial.expect(ordered, "#31 left draft before its new head was reviewed")
    writers = [params for params in trial.requested("subagent.request") if params.get("profile") == "development"]
    trial.expect(not writers, "another subagent gets the repair although the one that wrote the change still runs")


if __name__ == "__main__":
    main(judge)
