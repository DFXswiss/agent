"""The closed lists and limits of the records of a pull request and the to-dos of a task
(docs/platform/pull-request-records.md, migration `20261223134000_pull_records`).

Each list equals the CHECK of its column in the database, in this order; `tests/platform/hub/records/test_store.py`
compares them with the migrated schema. A sibling that adds a value adds it here and in a new migration together.
"""

from __future__ import annotations

from typing import Final, Literal, LiteralString

RecordKind = Literal["review", "local_ci", "visual_review", "release", "closing", "notice"]
RECORD_KINDS: Final = ("review", "local_ci", "visual_review", "release", "closing", "notice")
"""The kinds a record is given and answered with: what it replaces of today's comments ("What a record is");
`hub.pull_record.kind` stores two more (`STORED_KINDS`)."""
HUB_KINDS: Final = ("closing", "notice")
"""The kinds the hub gives itself: no session, no sealed half, facts only as codes. A `notice` may also come from a
session, with its sealed half (migration `20261223201000_pull_record_codes`)."""

CARRIED: Final = "carried_review"
"""The stored kind of a review record carried over to a head that only takes the base branch in (ADR-2930) or changes
only CSV files (ADR-3588), migration `20261226150000_review_carry`: written by `agent_hub.records.store.carry_record`
alone, answered as a `review` that names the review it comes from (`Record.carried`)."""
UNSEEN: Final = "unseen_review"
"""The stored kind of a review record of a head the hub does not keep yet (ADR-4405), migration
`20261229201500_unseen_review`: answered as a `review` that says so (`Record.unseen`). No statement that decides
something names it, so it counts for nothing until `agent_hub.records.unseen` writes the `review` beside it."""
STORED_KINDS: Final = (*RECORD_KINDS, CARRIED, UNSEEN)
"""`hub.pull_record.kind`: every stored kind, the order of the CHECK `pull_record_kind_check`."""
DECIDING: Final[LiteralString] = (
    "x.kind IN ('review', 'carried_review') AND (x.kind = 'review' OR (SELECT true FROM hub.pull_record o"
    " WHERE o.repo_id = x.repo_id AND o.number = x.number AND o.head_sha = x.head_sha AND o.run = x.run"
    " AND o.kind = 'review' LIMIT 1) IS NULL)"
)
"""The condition on a row `x` of `hub.pull_record` that decides as the review of its run at its head: the review of the
head itself, else the record carried over to it - so at most one row per run and head, whatever their times (each kind
has one: `pull_record_review`, `pull_record_carried`). The other review is a scalar probe of `pull_record_review`, never
an `EXISTS`, which beside the `OR` could become a hashed subplan over every review record (ADR-1191)."""
DECIDING_OUTSIDE: Final[LiteralString] = DECIDING.replace(
    "o.repo_id = x.repo_id AND o.number = x.number", "o.pull_id = x.pull_id"
)
"""`DECIDING` of a pull request outside the core repositories (`pull_record_outside_review`,
`pull_record_outside_carried`)."""
CARRY_PROOFS: Final = ("patch", "lists")
"""`hub.pull_record.carried_proof` and `hub.pull_record_comparison.proof`: every file has the same change (`patch`), or
all but CSV files and the Markdown files that were in conflict in the merge (`lists`, ADR-3588)."""
CARRY_REASONS: Final = (
    "own_commit",
    "other_branch",
    "too_many",
    "own_change",
    "too_large",
    "unreadable",
    "retargeted",
)
"""`hub.pull_record_comparison.reason`: why the review does not stay valid (`agent_hub.pulls.review_carry`)."""

CLOSING_CODES: Final = ("finished", "review1_carried", "review2_carried")
"""`hub.pull_record.codes` of a `closing` record: `finished` first (both reviews of the head are clean and every check
passed), then the review carried over from an older head, if any (ADR-1468)."""
HUB_NOTICE_CODES: Final = ("told", "started", "gave_up", "waits_for_person", "review2_model")
"""The codes of a notice the hub gives (the guard of open pull requests, ADR-1517): one of `told` (a notice to the
session whose turn ended), `started` (a new main session), `gave_up` (a started session ended without a new head),
`waits_for_person` (the wait for a person the hub keeps leaves the pull request alone), then `review2_model` when the
notice asks for a new Review 2 of another model (ADR-1882)."""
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

ReleaseType = Literal["release_review", "security_review"]
RELEASE_TYPES: Final = ("release_review", "security_review")
"""`hub.pull_record.release_type`: what a release record records (migration `20261223201500_pull_record_release`)."""
RELEASE_OUTCOMES: Final = ("pass", "fail")
"""`hub.pull_record.release_outcome`: a `pass` has no finding."""
MAX_RELEASE_FINDINGS: Final = 1000
"""`hub.pull_record.release_findings`: the count of findings a release record reports, 0 to this."""

REVIEW_RUNS: Final = (1, 2)
"""`hub.pull_record.run` of a review record."""
MAX_PASSES: Final = 5
"""`hub.pull_record.passes`: the complete passes of a review, 1 to the limit of five complete passes."""
MAX_LANES: Final = 8
"""`hub.pull_record.models`: one model number per lane of a review, at most this many lanes."""
AutomergeClass = Literal["bugfix", "feature_off", "tests"]
AUTOMERGE_CLASSES: Final = ("bugfix", "feature_off", "tests")
"""`hub.pull_record.automerge_class`: the class of auto-merge a review record confirms, null for none (migration
`20261224090002_pull_record_automerge_class`); the classes a pull request may declare and a review confirms with the
line `Auto-merge class confirmed: <class>` (`agent_hub.automerge.declared.DECLARED`, which
`tests/platform/hub/records/test_automerge_class.py` holds equal)."""
MAX_FINDINGS: Final = 50
"""Findings of one record at most (`hub.pull_finding.position` 1 to 50)."""
MAX_OPEN_TODOS: Final = 200
"""Open to-dos of one task at most (the count `hub.task` keeps, changed only by `agent_hub.records.store`)."""
PAGE: Final = 50
"""Rows of one page of records or to-dos; of records also the largest page a caller asks for (`limit`)."""
RECORDS_TOTAL_MAX: Final = 10_000
"""The records of a pull request a page's `total` counts at most, so the count reads at most this many entries of one
index and one more, whatever the pull request holds; that one more says "more than `RECORDS_TOTAL_MAX`"."""
MAX_ORDER_TODOS: Final = 20
"""To-dos of origin `order` one `POST /v1/tasks` carries at most (`agent_hub.records.store.add_order_todos`): each is a
sealed event the request stores beside the task's own, so the bound keeps the creation within 100 ms by construction
(ADR-1191); a task gets more to-dos afterwards through `POST /v1/tasks/{task}/todos`, within `MAX_OPEN_TODOS`."""

VisualResult = Literal["approved", "rejected"]
VISUAL_RESULTS: Final = ("approved", "rejected")
"""`hub.pull_record.visual_result` of a visual review record (migration `20261223202000_pull_record_visual`)."""
MAX_VISUAL_DEFECTS: Final = 50
"""`hub.pull_record.visual_defects`: the defects of one visual review, 0 to this many."""
MAX_VISUAL_FILES: Final = 100
"""`hub.pull_record.visual_files`: the changed baselines of one visual review, 1 to this many (the carry's own bound,
`agent_cli.a38_visual.MAX_BASELINES`)."""
MAX_VISUAL_PER_HEAD: Final = 20
"""The newest visual review records of one head the hub's facts build reads (`store.visual_of_heads`); an older one
counts for nothing, so a carry whose record is older fails closed."""
