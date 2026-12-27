"""The refusal texts of Ready on this device (ADR-1298); the rule itself is the hub's (WP-29b, item RG-01 of ADR-1932).

The owner's words after DFXswiss/agent#1290 was marked ready by the platform's App without any review comment at its
head and without CI: "sicherstellen, dass sowas nie wieder passiert". Since WP-29b no runner decides when a pull request
may leave draft and no runner writes it (the owner's rule of 2026-12-21: "sowas hat nichts auf einem runner software
verloren, runner sind lim vm runner, sie lassen eine lim vm laufen"): the hub decides Ready from its own facts and
marks it ready with its own writer (`agent_hub.operations.readying`, `agent_hub.prflow.ready`), and this device only
names the target (`ready_target`). The rule of this module before - `check`, `need_of`, `guard_owns`, `refusal`,
`permit` - is gone; the GitHub client still refuses every write that would take a pull request out of draft
(`ready_shapes`), as the backstop that no path of a runner writes Ready.

What stays here are the codes a device itself still gives, in the form `ready_rule=<code>: <sentence>`
(`refusal_text`): a new pull request that is not a draft (`new_pull_not_draft`) and a write the GitHub client refused
(`ready_not_permitted`, `ready_shapes.MESSAGE`); the sentences of Review 1 and Review 2 the hub's reasons reuse
(`ready_target.REFUSED_SENTENCES`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from agent_runner.github import ready_shapes

PREFIX = "ready_rule="
NODE_ID_RE = re.compile(r"^[A-Za-z0-9_=+/-]{1,128}$")
"""The form of a pull request's node id as GitHub answers it (`pull_update`)."""
CODES: Mapping[str, str] = {
    "review1_missing": (
        "Review 1 of this head is missing: a pull request leaves draft only after the Review 1 comment of exactly its"
        " current head, or with a review the hub kept for that head."
    ),
    "review2_defects": (
        "Review 2 of this head found defects: fix every one and review the new head; the pull request stays a draft."
    ),
    "new_pull_not_draft": (
        "A new pull request is always opened as a draft (draft true): its head carries no Review 1 and Review 2 comment"
        " yet."
    ),
    "ready_not_permitted": ready_shapes.MESSAGE.split(": ", 1)[1],
}
"""The codes with their sentence (module docstring)."""


def refusal_text(found: str) -> str:
    """`ready_rule=<code>: <sentence>` of a code of `CODES`."""
    return f"{PREFIX}{found}: {CODES[found]}"
