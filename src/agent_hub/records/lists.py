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
"""The kinds the hub gives itself: no session, no sealed half, facts only as codes."""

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

CiOutcome = Literal["pass", "fail", "error", "timeout", "not_applicable"]
CI_OUTCOMES: Final = ("pass", "fail", "error", "timeout", "not_applicable")
"""`hub.pull_record.ci_outcomes`: the result of one job of a local CI record, the results of the report's machine block
(`agent_cli.local_ci.RESULTS`; migration `20261223200500_pull_record_local_ci`)."""
CiOmitted = Literal["markdown", "readme", "guard_docs"]
CI_OMITTED: Final = ("markdown", "readme", "guard_docs")
"""`hub.pull_record.ci_omitted`: why a local CI report omitted its jobs, the reasons of the report's machine block
(`agent_cli.local_ci.OMITTED_REASONS`, in this order: a markdown-only, a README-only and a guard-docs change set)."""
MAX_JOBS: Final = 32
"""Jobs of one local CI record at most (`hub.pull_record.ci_jobs`)."""
MAX_JOB_MS: Final = 2**31 - 1
"""The longest duration or time limit of one job in milliseconds (an `integer` of the database)."""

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
