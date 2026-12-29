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


def known(pull: LiteralString) -> LiteralString:
    """`unchanged`, or the kept facts of auto-merge name it for exactly the head and base of the row `pull` (one probe
    of the primary key of `hub.core_pull_facts`): their build reads GitHub by itself, so it may know it before the
    reader (`agent_hub.automerge.hubfacts`). Against a count of the head they stand only when they were built after the
    row was read: a base that moved on can take the head's change in or give it one again, so the newer answer decides.
    The time of a failed build is none of its facts, which are then older ones."""
    return (
        "(" + unchanged(pull) + " OR EXISTS (SELECT 1 FROM hub.core_pull_facts k WHERE k.repo_id = " + pull + ".repo_id"
        " AND k.number = " + pull + ".number AND k.head_sha = " + pull + ".head_sha AND k.base_ref = " + pull + ".base"
        " AND k.facts ->> 'no_change_yet' = 'true' AND (" + pull + ".changed_files_head IS DISTINCT FROM "
        + pull + ".head_sha OR k.failure IS NULL AND k.built_at > " + pull + ".read_at)))"
    )  # fmt: skip
