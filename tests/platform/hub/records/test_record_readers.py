"""U-HUB-records without PostgreSQL (docs/platform/pull-request-records.md, migration `20261223134000_pull_records`):
the modules of the hub that name the tables and columns of the records, each with the switch it reads them under, so
that with the switches off nothing but the storage reads or writes them. It reads only the source; the light check
`platform-pr-check` runs it (`tests/platform/light-consistency.json`)."""

from __future__ import annotations

import re
from pathlib import Path

import agent_hub

NAMES = re.compile(
    r"(FROM|INTO|UPDATE|JOIN)\s+hub\.(pull_record|pull_record_comparison|pull_finding|task_todo_item)\b"
    r"|\b(open_todos|open_blockers|todos_left|contained_open_todos)\b"
)
"""A statement on a table of the records, or a column of their counts."""


def test_nothing_but_the_storage_names_the_new_tables() -> None:
    """With the switches off nothing reads or writes the records: no module of the hub but the storage and the parts
    of the switches names the new tables or columns, so every existing path behaves as before. A reader under no switch
    is an exception, named as one below with its reason.

    - The parts of `task_todos` name `open_todos` as a field of their answers (`records/operations.py`,
      `records/routes.py`, `records/todos.py`), and the booking reads the kept count only while the switch is on
      (`tasks/completion.py`, `bind`; `tests/platform/hub/operations/test_task_todos.py`).
    - The merge assessment of the executor reads `core_pull.open_blockers` only while the switch `finding_classes` is
      on (ADR-2294, `mergepolicy/assess.py`, `mergepolicy/engine.py`; `tests/platform/hub/mergepolicy/test_engine.py`);
      the stored decision takes it through `engine.HEAD_BLOCKERS` and names neither table nor column itself.
    - The count of the open to-dos a release contains is kept by `records/contained.py`, only while `task_todos` is on
      (`tests/platform/hub/records/test_contained.py`).
    - The registration of a review record reads the responsible task's count of open to-dos and its done to-dos
      (`records/review.py`, `OPEN_TODOS`, `DONE`) only while `finding_classes` and `task_todos` are both on
      (`tests/platform/hub/records/test_review_plan.py`).
    - The records of a pull request outside the core are written by `records/outside.py`, only while
      `pull_records_all_repositories` is on.
    - The hub's own Ready outside the core reads and marks that row by `records/outside_ready.py`, only while
      `pull_records_outside_hub` is on (`tests/platform/hub/contexts/test_ready_outside_hub.py`). Under the same switch
      `records/outside_own.py` finds the finished drafts by that row and its records
      (`tests/platform/hub/contexts/test_outside_own.py`), and `records/outside_read.py` reads a reviewed draft sooner
      (`_REVIEWED`; `tests/platform/hub/contexts/test_outside_read_budget.py`).
    - The hub's own merge outside the core builds and asks for the merge of that row by `records/outside_merge.py`,
      only while `pull_records_outside_hub` and `merge_executor` are on
      (`tests/platform/hub/contexts/test_merge_outside_hub.py`).
    - The status of a resting task reads the review records of a pull request outside the core through
      `records/outside.py` (`BLOCKERS_1`, `BLOCKERS_2`), only while `pull_records` and `pull_records_all_repositories`
      are on (`kept`; `tests/platform/hub/attention/test_pulls.py`), and names neither table nor column itself.
    - The hub's closing and notice records (`records/hub_records.py`) write only while `pull_records` and the switch of
      their kind are on (`tests/platform/hub/records/test_hub_records.py`).
    - The review records of a head are read through `pulls/store.py` (`HEAD_REVIEWS`, `RECORD_COUNTS`) by the device
      read of the reviews (`pulls/device_reviews.py`) and the reader's columns (`recorded_runs`, `pulls/records.py`),
      and by the review columns of the decisions (`automerge/review_columns.py`), each only while its switch of the
      review records is on (`tests/platform/hub/contexts/test_core_reviews_read.py`); the due facts builds take a
      head with a review record by `review_columns.RECORDED` only while `records_decide` is on (`automerge/hubfacts.py`,
      `due`; `tests/platform/hub/automerge/test_hubfacts_recorded_due.py`).
    - The local CI records are read by the registration's duplicate check (`operations/local_ci_records.py`) and the
      device read (`records/device_local_ci.py`), each only while `pull_records` and `pull_records_local_ci` are on
      (`tests/platform/hub/operations/test_local_ci_records.py`,
      `tests/platform/hub/contexts/test_core_local_ci_read.py`).
    - The coordinator's carry-over and scoped Review 1 read the review records (`coordinator/carry.py`,
      `RECORD_CANDIDATES`; `coordinator/scope.py`, `RECORD_FINDINGS`) only while `records_decide` is on
      (`tests/platform/hub/coordinator/test_carry.py`, `tests/platform/hub/coordinator/test_scope.py`).
    - The proof of an unchanged base reads the comparison of the reviewed record (`coordinator/basehold.py`, `HELD`)
      only while `records_decide` is on (ADR-3099; `tests/platform/hub/coordinator/test_carry.py`).
    - The next step the list of pull requests shows reads whether the Review 1 record of a head decides
      (`coordinator/nextstep.py`, `_REVIEWED`) only while `records_decide` is on
      (`tests/platform/hub/coordinator/test_lost_job.py`).
    - The figures of the pull request process (`coordinator/figurestore.py`) read the review records and their
      comparisons under no switch: they decide nothing and only read
      (`tests/platform/hub/coordinator/test_figurestore.py`).
    - The start of the light checks reads the time of the clean Review 1 record of the head (`prflow/start.py`,
      `_STARTED`) only while `records_decide` is on (`tests/platform/hub/prflow/test_record_start.py`).
    - The daily comparison of the recorded intents reads whether the record of a stored review was carried over from an
      earlier head (`prflow/parity_store.py`, `REVIEWS`, ADR-2930) under no switch of the records: a review without a
      record is read as before, and the comparison only reads (`tests/platform/hub/prflow/test_parity.py`).
    - The tree of the merge conditions reads the review records of the head and the harms of their merge blockers
      (`merging/conditions.py`, `REVIEWS`) only while `records_decide` is on
      (`tests/platform/hub/merging/test_merge_conditions.py`).
    - The comparison of a new head with a reviewed one and the condition which record of a head decides (ADR-2930):
      `pulls/review_carry.py` compares, stores and carries over only while `records_decide` is on
      (`tests/platform/hub/pulls/test_review_carry.py`); `records/lists.py` holds the condition `DECIDING`, which
      `coordinator/store.py` and the readers above put into their statements.
    - The executor reads the recorded merge blockers of the pinned head last before its write (`merging/executor.py`,
      `_BLOCKERS_AT_HEAD`) under no switch, by the owner's decision of 2026-12-27 (ADR-1153): without a record it finds
      nothing and changes nothing (`tests/platform/hub/merging/test_merge_blockers.py`).
    - The operator's evidence report `agent-hub evaluation self-merge` reads the stored decisions and the review
      records in one read-only snapshot (`evaluation/cli.py`, `evaluation/replay.py`, `RECORDS`): a command a person
      runs by hand, under no switch, that writes nothing (`tests/platform/hub/evaluation/test_replay.py`).
    - The rows of the pull requests of the covered repositories (ADR-4518, `pulls/covered/store.py`, `RECORDED`) take
      over the review records of a pull request outside the core, for display and only reading, only while
      `pull_records` and `pull_records_all_repositories` are on (`outside.kept`;
      `tests/platform/hub/pulls/covered/test_covered_reader.py`).
    - The wakes for the open to-dos of a task whose pull requests all ended (ADR-4681, `supervision/todos.py`) read the
      kept count and the to-dos only while `task_todos` is on (`supervision/jobs.py`, `todos_sweep`;
      `tests/platform/hub/supervision/test_todo_wakes.py`).
    - The hand-over of such a wake reads the to-dos it names (`notices/supervision.py`, `_TODOS`) under no switch of its
      own: only a wake ordered while `task_todos` was on names one, so without such a wake the statement never runs, and
      it only reads (`tests/platform/hub/supervision/test_todo_wakes.py`).
    - The close of a delivered task (ADR-4681, `tasks/delivered.py`, point 7 and `CHANGED`) reads the kept count and the
      last change of a to-do under no switch, as an exception on purpose: the rule is new and may never close a task
      that still keeps work on its list, also when the switch was turned off after the to-do was written. Without a
      to-do the count is 0 and the read changes nothing. It only reads the records
      (`tests/platform/hub/operations/test_task_delivered.py`).
    - The events that name a resting task for that close or for the wakes read the same count under no switch
      (`tasks/signals.py`; `contexts/outbox.py`, `_WAITED`): it only chooses which job looks at the task at once, and
      that job decides by its own rule above (`tests/platform/hub/operations/test_task_delivered.py`).
    - A merged pull request whose reviews the hub itself holds as clean waits for no device (ADR-4681,
      `tasks/obligations.py`, `_HUB_CLEAN`), and a merge blocker recorded at that head is read under no switch, as by
      the executor: it can only keep the task open, and without a record it finds nothing
      (`tests/platform/hub/contexts/test_hub_clean_facts.py`).
    - The count of the standstills (ADR-4783, `attention/standstill.py`, `_TODO`) reads the kept count and the open
      to-dos under no switch, as an exception on purpose: an open to-do is open work, so it decides whether a task that
      stands still is counted, also when the switch was turned off after the to-do was written. It changes no to-do and
      no task, and without a to-do the count is 0 and the read finds nothing
      (`tests/platform/hub/attention/test_standstill.py`)."""
    root = Path(agent_hub.__file__).parent
    found = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if NAMES.search(path.read_text(encoding="utf-8")) and path.parent.name != "migrations"
    )
    assert found == [
        "attention/standstill.py",
        "automerge/review_columns.py",
        "contexts/outbox.py",
        "coordinator/basehold.py",
        "coordinator/carry.py",
        "coordinator/figurestore.py",
        "coordinator/nextstep.py",
        "coordinator/scope.py",
        "coordinator/store.py",
        "evaluation/cli.py",
        "evaluation/replay.py",
        "mergepolicy/assess.py",
        "mergepolicy/engine.py",
        "merging/conditions.py",
        "merging/executor.py",
        "notices/supervision.py",
        "operations/local_ci_records.py",
        "prflow/parity_store.py",
        "prflow/start.py",
        "pulls/covered/store.py",
        "pulls/review_carry.py",
        "pulls/store.py",
        "records/contained.py",
        "records/device_local_ci.py",
        "records/hub_records.py",
        "records/lists.py",
        "records/operations.py",
        "records/outside.py",
        "records/outside_merge.py",
        "records/outside_own.py",
        "records/outside_read.py",
        "records/outside_ready.py",
        "records/review.py",
        "records/routes.py",
        "records/store.py",
        "records/todos.py",
        "supervision/todos.py",
        "tasks/completion.py",
        "tasks/delivered.py",
        "tasks/obligations.py",
        "tasks/signals.py",
    ]
