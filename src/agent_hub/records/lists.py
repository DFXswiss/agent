"""The closed lists and limits of the records of a pull request and the to-dos of a task
(docs/platform/pull-request-records.md, migration `20261223134000_pull_records`).

Each list equals the CHECK of its column in the database, in this order; `tests/platform/hub/records/test_store.py`
compares them with the migrated schema. A sibling that adds a value adds it here and in a new migration together.
"""

from __future__ import annotations

from typing import Final, Literal

RecordKind = Literal["review", "local_ci", "visual_review", "release", "closing", "notice"]
RECORD_KINDS: Final = ("review", "local_ci", "visual_review", "release", "closing", "notice")
"""`hub.pull_record.kind`: what the record replaces of today's comments ("What a record is")."""
HUB_KINDS: Final = ("closing", "notice")
"""The kinds the hub gives itself: no session, no sealed half, facts only as codes. A `notice` may also come from a
session, with its sealed half (migration `20261223201000_pull_record_codes`)."""

CLOSING_CODES: Final = ("finished", "review1_carried", "review2_carried")
"""`hub.pull_record.codes` of a `closing` record: `finished` first (both reviews of the head are clean and every check
passed), then the review carried over from an older head, if any (ADR-1468)."""
HUB_NOTICE_CODES: Final = ("told", "started", "gave_up", "waits_for_person", "review2_model")
"""The codes of a notice the hub gives (the guard of open pull requests, ADR-1517): one of `told` (a notice to the
session whose turn ended), `started` (a new main session), `gave_up` (a started session ended without a new head),
`waits_for_person` (the label `waits-for:<login>` leaves the pull request alone), then `review2_model` when the notice
asks for a new Review 2 of another model (ADR-1882)."""
SESSION_NOTICE_CODES: Final = ("closed", "waits_for")
"""The codes of a session's notice: `closed` (it closed the pull request) and/or `waits_for` (it waits for the person
of `login`)."""
RECORD_CODES: Final = (*CLOSING_CODES, *HUB_NOTICE_CODES, *SESSION_NOTICE_CODES)
"""`hub.pull_record.codes`: every code, the order of the CHECK `pull_record_code_list`."""
MAX_CODES: Final = 3
"""Codes of one record at most."""

FindingClass = Literal["merge_blocker", "task_todo", "hint"]
FINDING_CLASSES: Final = ("merge_blocker", "task_todo", "hint")
"""`hub.pull_finding.class` ("Three classes of finding")."""

Harm = Literal["build", "regression", "security", "data", "money", "rule", "false_rule"]
HARMS: Final = ("build", "regression", "security", "data", "money", "rule", "false_rule")
"""`hub.pull_finding.harm`: what a merge blocker makes worse; set exactly for a merge blocker."""

TodoOrigin = Literal["order", "review", "person", "session"]
TODO_ORIGINS: Final = ("order", "review", "person", "session")
"""`hub.task_todo_item.origin`. `review` is written only by the hub from a finding of a review record."""

TodoState = Literal["open", "done", "dropped"]
TODO_STATES: Final = ("open", "done", "dropped")
"""`hub.task_todo_item.state`: `done` names the pull request and head that did it, `dropped` the person who dropped
it."""

REVIEW_RUNS: Final = (1, 2)
"""`hub.pull_record.run` of a review record."""
MAX_PASSES: Final = 5
"""`hub.pull_record.passes`: the complete passes of a review, 1 to the limit of five complete passes."""
MAX_LANES: Final = 8
"""`hub.pull_record.models`: one model number per lane of a review, at most this many lanes."""
MAX_FINDINGS: Final = 50
"""Findings of one record at most (`hub.pull_finding.position` 1 to 50)."""
MAX_OPEN_TODOS: Final = 200
"""Open to-dos of one task at most (the count `hub.task` keeps, changed only by `agent_hub.records.store`)."""
PAGE: Final = 50
"""Rows of one page of records or to-dos."""
