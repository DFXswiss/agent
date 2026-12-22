"""The hub's answer to a session that ended its turn with a moved target branch as its reason (ADR-497).

The text is the runner's answer before P9b (`agent_runner.github.moved_target.ANSWER`) without the quote of the
session's sentence: the hub never reads the session's text (ADR-1316 D-5), so the answer names the rule and the pull
requests the hub's state shows without a conflict. The sender line after the platform's prefix is the hub's own
sentence (`LINE`), formerly the runner's; the device puts the prefix before it (`agent_runner.notices.delivery.hand`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

LINE = "your last turn ended for a reason the session rules exclude, and the interrupted work continues."
"""The sender line after the platform's prefix: the hub's own sentence, formerly the runner's line of its answer
(before ADR-1316 P9b); the runner holds no copy of it."""
ANSWER = (
    "Your last turn ended with the target branch of your pull request as the reason to wait, pause or leave work for"
    " later. That is never a reason. The rule: a moved target branch is never a reason to wait, to pause, to defer"
    ' tests or reviews or to leave work unfinished; "final state" always means the state of your own change. GitHub'
    " reports no conflict for {pulls}, so the target branch holds up nothing. Continue now with the next open step of"
    " your task on the current head (tests, reviews, reports, whatever your task and the repository's rules still"
    " require), and finish it."
)


def named(pulls: Sequence[Mapping[str, Any]]) -> str:
    """The pull requests of an answer as `owner/name#number`, in their order."""
    return ", ".join(f"{pull['repo']}#{pull['number']}" for pull in pulls)


def text(pulls: Sequence[Mapping[str, Any]]) -> str:
    """The answer naming `pulls` (module docstring)."""
    return ANSWER.format(pulls=named(pulls))
