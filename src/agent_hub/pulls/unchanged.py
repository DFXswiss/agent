"""The one condition for a pull request whose head adds nothing to its base.

The reader counts the changed files of a head against the merge base (`hub.core_pull.changed_files`) only from an answer
in which GitHub had computed the merge state, and keeps the head it counted (`changed_files_head`). So the condition is
true only while the count is 0 for exactly the kept head; it is false while the count of that head is not known yet.
"""

from __future__ import annotations

from typing import LiteralString

NO_CHANGE_YET = "no_change_yet"
"""The reason every decision of the hub names for such a head."""


def unchanged(pull: LiteralString) -> LiteralString:
    """The SQL condition that the head of the row `pull` (an alias of `hub.core_pull`) adds nothing to its base."""
    return "coalesce(" + pull + ".changed_files = 0 AND " + pull + ".changed_files_head = " + pull + ".head_sha, false)"
