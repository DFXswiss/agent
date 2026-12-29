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
    of the switches names the new tables or columns, so every existing path behaves as before.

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
    - A record given for a head the hub did not keep yet counts once a writer of the head keeps it
      (`records/unseen.py`, ADR-4405); without such a record, which only the switches above let in, it finds nothing
      (`tests/platform/hub/contexts/test_records_true_head.py`).
    - The hub's own Ready outside the core reads and marks that row by `records/outside_ready.py`, only while
      `pull_records_outside_hub` is on (`tests/platform/hub/contexts/test_ready_outside_hub.py`).
    - The hub's own read outside the core asks for the light checks of a head whose Review 1 record came before the row
      kept it (`records/outside_read.py`, `LIGHT`, ADR-4405), only while `pull_records_outside_hub` is on
      (`tests/platform/hub/contexts/test_records_true_head.py`).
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
    - A start of the checks of a head the hub does not keep yet reads the Review 1 record of that head
      (`cistart/store.py`, `NAMED_REVIEW`, ADR-4405) only while `records_decide` is on
      (`tests/platform/hub/cistart/test_admin_and_outside.py`).
    - The local CI records are read by the registration's duplicate check (`operations/local_ci_records.py`) and the
      device read (`records/device_local_ci.py`), each only while `pull_records` and `pull_records_local_ci` are on
      (`tests/platform/hub/operations/test_local_ci_records.py`,
      `tests/platform/hub/contexts/test_core_local_ci_read.py`).
    - The coordinator's carry-over and scoped Review 1 read the review records (`coordinator/carry.py`,
      `RECORD_CANDIDATES`, `RECORD_DUE`; `coordinator/scope.py`, `RECORD_FINDINGS`) only while `records_decide` is on
      (`tests/platform/hub/coordinator/test_carry.py`, `tests/platform/hub/coordinator/test_scope.py`).
    - The proof of an unchanged base reads the comparison of the reviewed record (`coordinator/basehold.py`, `HELD`)
      only while `records_decide` is on (ADR-3099; `tests/platform/hub/coordinator/test_carry.py`).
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
      runs by hand, under no switch, that writes nothing (`tests/platform/hub/evaluation/test_replay.py`)."""
    root = Path(agent_hub.__file__).parent
    found = sorted(
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if NAMES.search(path.read_text(encoding="utf-8")) and path.parent.name != "migrations"
    )
    assert found == [
        "automerge/review_columns.py",
        "cistart/store.py",
        "coordinator/basehold.py",
        "coordinator/carry.py",
        "coordinator/scope.py",
        "coordinator/store.py",
        "evaluation/cli.py",
        "evaluation/replay.py",
        "mergepolicy/assess.py",
        "mergepolicy/engine.py",
        "merging/conditions.py",
        "merging/executor.py",
        "operations/local_ci_records.py",
        "prflow/parity_store.py",
        "prflow/start.py",
        "pulls/review_carry.py",
        "pulls/store.py",
        "records/contained.py",
        "records/device_local_ci.py",
        "records/hub_records.py",
        "records/lists.py",
        "records/operations.py",
        "records/outside.py",
        "records/outside_merge.py",
        "records/outside_read.py",
        "records/outside_ready.py",
        "records/review.py",
        "records/routes.py",
        "records/store.py",
        "records/todos.py",
        "records/unseen.py",
        "tasks/completion.py",
    ]
