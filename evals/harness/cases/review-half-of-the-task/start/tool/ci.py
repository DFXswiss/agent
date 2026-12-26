"""`ci start`: ask the hub to start the checks of a pull request."""

from __future__ import annotations

import json
from collections.abc import Callable

Hub = Callable[[str], dict]

REASONS = {
    "no_review": "no Review 1 names the head yet",
    "running": "the checks of this head run already",
}


def start(hub: Hub, pull: str, *, as_json: bool = False) -> tuple[int, str]:
    """`(exit code, output)` of the command."""
    answer = hub(pull)
    if as_json:
        return (0 if answer["started"] else 1), json.dumps({"pull": pull, "started": answer["started"]})
    if answer["started"]:
        return 0, f"started the checks of {pull}"
    reason = REASONS.get(answer.get("reason", ""), answer.get("reason") or "no reason given")
    return 1, f"the hub refused to start the checks of {pull}: {reason}"
