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
