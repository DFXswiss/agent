"""The hub's text of a wake of its supervision (ADR-1490 section 3): the device hands it unchanged (ADR-1316 P4).

The text names the pull requests and their heads from the hub's own state, says what is missing at each head, asks for
the work the instructions authorize and nothing else, and says what to do when the instructions do not authorize it or
something blocks it - one sentence with the reason - so a session that has nothing to do ends its turn at once.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

LINE = "the platform's supervision found pull request work of this task that is not finished."
"""The sender line of the wake, after the platform's prefix (`agent_runner.prompts.speaker.PLATFORM`)."""
SHORT = 8
_MISSING = {None: "missing", "defects": "reports defects", "invalid": "is not valid"}


def _review(run: int, result: object) -> str | None:
    """What is wrong with the run at the head, None when it is clean."""
    if result == "no_defect":
        return None
    word = _MISSING.get(result if isinstance(result, str) else None, "missing")
    return f"Review {run} {word}"


TODOS_LINE = "the platform's supervision found open to-dos of this task and no open pull request for them."
"""`LINE` of a wake for open to-dos (ADR-4681)."""
MAX_NAMED = 20
"""The to-dos a text names one by one; `task.todo_list` returns every one of them."""


def todos_text(todos: Sequence[Mapping[str, Any]]) -> str:
    """The text of a wake for the open to-dos of a task: each `{id, position, repo, number}`, `repo` and `number` null
    for one that no review of a pull request opened. Their words are sealed, so the hub cannot name them."""
    lines = []
    for todo in todos[:MAX_NAMED]:
        origin = "" if todo["repo"] is None else f", from a review of {todo['repo']}#{todo['number']}"
        lines.append(f"- To-do {todo['position']} ({todo['id']}){origin}")
    if len(todos) > MAX_NAMED:
        lines.append(f"- and {len(todos) - MAX_NAMED} more")
    return "\n".join(
        [
            "Your last turn ended, and no pull request of this task is open, but these to-dos of it are:",
            *lines,
            "Read them with `task.todo_list`. Do the work they name now in a follow-up pull request of this task, and"
            " mark each one done with `task.todo_done` and that pull request. Keep every limit of your instructions"
            " (for example draft only, no merge, no deployment).",
            "Check each one against the present code first: when a merged pull request already settled it, mark it done"
            " with that pull request instead of writing it again. Never mark one done that is not.",
            "If something blocks the work, say so in one sentence with the reason and end your turn.",
            "The platform asks once for this state; if nothing changes, it shows the task to a person.",
        ]
    )


def text(pulls: Sequence[Mapping[str, Any]]) -> str:
    """The text of a wake for the stored pull requests (`rules.Pull.json`)."""
    lines = []
    for pull in pulls:
        gaps = [gap for gap in (_review(1, pull.get("review1")), _review(2, pull.get("review2"))) if gap is not None]
        head = str(pull["head"])[:SHORT]
        lines.append(f"- {pull['repo']}#{pull['number']} at head {head}: {', '.join(gaps)}.")
    return "\n".join(
        [
            "Your last turn ended normally, but pull requests this task changed after the newest instruction of a"
            " person lack a clean review of their current head:",
            *lines,
            "Continue now with the work your instructions authorize for them, such as the reviews and checks the"
            " repository's rules require, and keep every limit of your instructions (for example draft only, no merge,"
            " no deployment).",
            "If your instructions do not authorize that work, or something blocks it, say so in one sentence with the"
            " reason and end your turn.",
            "The platform asks once; if the work stays unfinished, it shows the task to a person.",
        ]
    )
