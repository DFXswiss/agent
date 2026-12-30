"""E-87 / ADR-1191 for the job `github_budgets.fold` (ADR-1914 section 2b): every pass - each report folded into the
hour, the changes of the limit, the breakdown and the defects of its holds, and its row deleted (ADR-1914 gap G6), in
one transaction - holds the maximum at a volume above production's; the time each pass holds the global audit
lock is printed.

The tables a pass writes are seeded and quieted first at the volume of `github_capacity_volume`:
`hub.github_budget_hour` (a year of hours of `BUDGETS` identities), `hub.github_call_hour` and `hub.github_task_hour`
(the breakdown of `CALL_HOURS` hours) and `hub.audit` (`AUDIT_ROWS` rows; the holds' audit rows read the chain's head).
Then, `RUNS` times, each of the two largest reports the route takes (`largest_reports`) is posted - the request is
measured by `test_github_budgets_report_timing.py` - and the job's passes run after it until no report is left, as the
job runs every second. Each pass is timed as a whole (its transaction), and from the start of its audit append, which
takes the audit lock, to the end of its commit, which releases it (`LOCKED`, a part of the pass), and its COMMIT alone
(`COMMITS`). The bound is asserted for every single pass and every single COMMIT, the suite's guard holds every
statement to it; the figures are printed (`pytest -s`).

That test is marked `timing` like the other volume tests of the hub: it runs without the coverage tracer, in a measuring
run (ADR-3753). In every test run `test_a_report_heavier_than_a_whole_pass_is_folded_alone` asserts, without a seed,
that the route takes and keeps the same two reports and that a pass folds each of them.
"""

from __future__ import annotations

import gc
import time
from typing import Any

import pytest

from agent_hub.audit.chain import append_audits
from agent_hub.github_budgets import defects, jobs, store
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring import github_capacity_volume as volume
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_github_budgets import PATH

APPENDS: list[float] = []
"""When the audit append of the running fold pass began (`_timed_append`)."""
LOCKED: list[float] = []
"""How long each fold pass held the global audit lock: from the start of its audit append, which takes the lock, to
the end of its commit, which releases it (ADR-1914 section 2b, Review 1 of 4994c25)."""


WRITTEN: list[float] = []
"""When the statements of the running fold pass ended (`_timed_fold`), before its commit."""
COMMITS: list[float] = []
"""How long each fold pass took from the end of its statements to the end of its transaction: its COMMIT."""


def _timed_append(append: Any) -> Any:
    def timed(connection: Any, rows: Any) -> Any:
        APPENDS.append(time.perf_counter())
        return append(connection, rows)

    return timed


def _timed_fold(fold: Any) -> Any:
    def timed(connection: Any) -> Any:
        found = fold(connection)
        WRITTEN.append(time.perf_counter())
        return found

    return timed


def _fold_passes(watch: Watch) -> list[float]:
    """The passes of the job `github_budgets.fold` until no report is left, each timed as a whole (its transaction),
    the time each held the audit lock (`LOCKED`) and its COMMIT (`COMMITS`)."""
    passes: list[float] = []
    while True:
        APPENDS.clear()
        WRITTEN.clear()
        begun = time.perf_counter()
        folded = jobs.fold_reports(watch.hub)
        ended = time.perf_counter()
        if not folded:
            return passes
        passes.append(ended - begun)
        COMMITS.append(ended - WRITTEN[0])
        if APPENDS:
            LOCKED.append(ended - APPENDS[0])


def test_a_report_heavier_than_a_whole_pass_is_folded_alone(watch: Watch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each of the largest reports weighs more than a pass may take: the route accepts and keeps it, and a pass folds it
    alone, appends the audit rows of its holds once and deletes it."""
    device = watch.fleet.client(watch.shared)
    reports = volume.largest_reports(watch)
    for budgets in reports:
        sent = device.post(PATH, json={"budgets": budgets})
        assert sent.status_code == 200, sent.text
    kept = watch.desk.rows("SELECT budgets FROM hub.github_budget_report")
    assert len(kept) == len(reports)
    assert all(store._weight([store._item(found) for found in row[0]]) > store.FOLD_MAX_WEIGHT for row in kept)
    appended: list[int] = []

    def counted(connection: Any, rows: Any) -> Any:
        appended.append(len(rows))
        return append_audits(connection, rows)

    monkeypatch.setattr(defects, "append_audits", counted)  # the name `defects` calls
    assert [jobs.fold_reports(watch.hub) for _ in range(len(reports) + 1)] == [1, 1, 0]
    assert appended == [3 * len(budgets) for budgets in reports]  # one row per held lane, all in one append per pass
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_report") == [(0,)]


@pytest.mark.timing
def test_every_fold_pass_and_its_audit_lock_hold_the_bound(
    watch: Watch, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    tables = (volume.HOUR_TABLE, volume.CALL_TABLE, volume.TASK_TABLE, volume.AUDIT_TABLE)
    volume.seed(watch, migrated_db, *tables)
    device = watch.fleet.client(watch.shared)
    reports = volume.largest_reports(watch)
    monkeypatch.setattr(defects, "append_audits", _timed_append(append_audits))  # the name `defects` calls
    monkeypatch.setattr(store, "fold", _timed_fold(store.fold))  # the name `jobs.fold_reports` calls
    LOCKED.clear()
    COMMITS.clear()
    gc.collect()  # the garbage of the seeding, noise the job does not cause (as `autofix/test_autofix_timing.py`)
    folds: list[float] = []
    for _run in range(volume.RUNS):
        for budgets in reports:
            sent = device.post(PATH, json={"budgets": budgets}, extensions={"contract": False})
            assert sent.status_code == 200, sent.text
            folds.extend(_fold_passes(watch))  # the job's passes after the report, as it runs every second
    assert len(folds) >= volume.RUNS * len(reports)  # every report folded, one at the contract's maximum per pass
    assert watch.desk.rows("SELECT count(*) FROM hub.github_budget_report") == [(0,)]  # each deleted by its fold
    volume.figures("job github_budgets.fold", folds)
    assert len(LOCKED) == len(folds)  # every pass appended its holds' audit rows once, after its other rows
    volume.figures("job github_budgets.fold audit lock held", LOCKED)
    assert len(COMMITS) == len(folds)
    volume.figures("job github_budgets.fold commit", COMMITS)
    over = volume.over(folds)
    assert not over, f"github_budgets.fold: {len(over)} passes over the maximum: {over}"
    slow = volume.over(COMMITS)
    assert not slow, f"github_budgets.fold: {len(slow)} commits over the maximum: {slow}"
