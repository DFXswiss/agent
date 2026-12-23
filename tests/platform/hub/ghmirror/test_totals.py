"""The running totals of the mirror's figures (ADR-2032 S3a, `agent_hub.ghmirror.totals`): each total moves with its
rows on each path, the names of an outcome are bounded, and the check names every drift, page by page, in one
snapshot. Beside these tests every test of the mirror ends with the check (`conftest.totals_hold`)."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg_pool import PoolTimeout

from agent_doubles.github import webhooks as gh
from agent_hub.ghmirror import cli, compare, figures, projector, store, totals
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, hub_environ
from tests.platform.hub.ghmirror.support import (
    Connection,
    Sent,
    deliver,
    double,
    one,
    project_all,
    pull,
    retotal,
    stored_body,
)
from tests.platform.hub.ghmirror.test_compare import core_pull, core_repo, walk

NOW = FIXED_NOW


def total(connection: Connection, figure: str, label: str, name: str) -> int:
    found = connection.execute(
        "SELECT count FROM hub.gh_total WHERE figure = %s AND label = %s AND name = %s", (figure, label, name)
    ).fetchone()
    return 0 if found is None else int(found[0])


def checked(connection: Connection, page: int = totals.PAGE) -> list[dict[str, Any]]:
    with connection.transaction():
        drift: list[dict[str, Any]] = cli.check_totals(connection, page)["drift"]
    return drift


def scalar(connection: Connection, query: str) -> int:
    return int(one(connection, query)[0])


def stored_totals(connection: Connection) -> dict[tuple[str, str, str], int]:
    return {(str(f), str(a), str(b)): int(n) for f, a, b, n in connection.execute(totals.STORED).fetchall()}


def test_the_bound_of_the_totals_rows() -> None:
    # the ties of eight tables and the open reasons of ten kinds since the reviews (agent_hub.ghmirror.reviewstore), by
    # six causes since S3b (`moved`)
    assert totals.ROWS_MAX == 4 * (totals.NAMES_MAX + 1) + 8 + 14 + 16 + 60 == 342
    assert figures.TOTALS == totals.READ


def test_each_count_moves_its_total_on_the_day_and_over_the_days(writer: Connection) -> None:
    repo = double()
    deliver(writer, [Sent("pull_request", gh.pull_request(repo, pull(), "opened", 2000))], NOW)
    deliver(writer, [Sent("check_run", gh.event_payload("check_run", repo))], NOW + timedelta(days=1))
    stored_body(writer, "pull_request", b"not json", NOW + timedelta(days=1))
    project_all(writer, NOW + timedelta(days=1))
    assert total(writer, "count", "projected", "pull_request") == 1
    assert total(writer, "count", "skipped", "check_run") == 1
    assert total(writer, "count", "unreadable", "pull_request") == 1
    projector.count(writer, "projected", "pull_request", NOW + timedelta(days=2), by=3)
    assert total(writer, "count", "projected", "pull_request") == 4
    assert scalar(writer, "SELECT count(*) FROM hub.gh_count WHERE outcome = 'projected'") == 2
    assert checked(writer) == []


def test_an_outcome_keeps_at_most_names_max_names_and_adds_the_others_to_other(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(totals, "NAMES_MAX", 2)
    for name in ("alpha", "beta", "gamma", "delta", "alpha"):
        projector.count(writer, "skipped", name, NOW)
    projector.count(writer, "failed", "gamma", NOW)  # another outcome has names of its own
    assert total(writer, "count", "skipped", "alpha") == 2
    assert total(writer, "count", "skipped", "beta") == 1
    assert total(writer, "count", "skipped", "gamma") == 0
    assert total(writer, "count", "skipped", totals.OTHER) == 2
    assert total(writer, "count", "failed", "gamma") == 1
    assert scalar(writer, "SELECT count(*) FROM hub.gh_total WHERE label = 'skipped'") == totals.NAMES_MAX + 1
    projector.count(writer, "skipped", "beta", NOW)  # a held name stays its own beyond the bound
    assert total(writer, "count", "skipped", "beta") == 2
    assert checked(writer) == []  # the day's rows keep the true names; the check adds the unheld ones to `other`
    shown = figures.measure(writer, NOW).deliveries
    assert ("skipped", totals.OTHER, 2) in shown
    assert ("skipped", "gamma", 1) not in shown


def test_the_reasons_move_on_open_close_and_a_rolled_back_savepoint(writer: Connection) -> None:
    repo = double()
    ahead = int((NOW + timedelta(hours=2)).timestamp())
    deliver(writer, [Sent("pull_request", gh.pull_request(repo, pull(), "opened", ahead))], NOW)
    assert total(writer, "reason", "pull", "future") == 1  # OPEN of a refused fact
    deliver(writer, [Sent("pull_request", gh.pull_request(repo, pull(), "edited", 3000))], NOW)
    assert total(writer, "reason", "pull", "future") == 0  # CLOSE by the written fact
    with writer.transaction(force_rollback=True):
        store.open_reason(writer, store.Subject("pull", 77, 7), "tie", 1, NOW)
        assert total(writer, "reason", "pull", "tie") == 1
    assert total(writer, "reason", "pull", "tie") == 0  # the move rolls back with its row
    assert checked(writer) == []


def test_the_comparison_moves_each_row_from_its_stored_cause_to_the_new(writer: Connection, owner: Connection) -> None:
    hooked = core_repo(owner, "invented-org/mirror")
    core_pull(owner, hooked, 12, 2000)
    core_pull(owner, hooked, 13, 2000)
    walk(writer, "pull")
    assert total(writer, "difference", "pull", "repository_unknown") == 2
    assert total(writer, "count", "pull", "repository_unknown") == 2
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(12), "opened", 2000))], NOW)
    walk(writer, "pull")
    assert total(writer, "difference", "pull", "repository_unknown") == 0
    assert "repository_unknown" in {name for _, _, name in stored_totals(writer)}  # moved to 0, kept
    assert all(count > 0 for _, _, count in figures.measure(writer, NOW).differences)  # a total of 0 is not shown
    assert total(writer, "difference", "pull", "not_projected") == 1  # number 13
    moved = scalar(writer, "SELECT sum(count) FROM hub.gh_total WHERE figure = 'difference'")
    assert moved == 2  # every row once, under its current cause
    assert total(writer, "count", "pull", "repository_unknown") == 2  # counted once, as first counted
    before = stored_totals(writer)
    walk(writer, "pull")  # nothing changed: nothing moves
    assert stored_totals(writer) == before
    assert checked(writer) == []


def test_the_check_names_each_drift_in_pages(writer: Connection) -> None:
    for day in range(5):
        projector.count(writer, "projected", "pull_request", NOW + timedelta(days=day))
    for number in range(1, 6):
        for cause in ("tie", "future"):  # two open reasons of one object: a page may end between them
            store.open_reason(writer, store.Subject("pull", number, 7), cause, 1, NOW)
    writer.execute(
        "INSERT INTO hub.gh_compare (id, subject, cause, fields, since) SELECT gen_random_uuid(), 'review',"
        " 'not_projected', '{}', now() FROM generate_series(1, 5)"
    )
    with writer.transaction():
        writer.execute(compare.COUNT, _moved("review", "not_projected", 5))
    for page in (3, 4, totals.PAGE):
        assert checked(writer, page) == []
    writer.execute("UPDATE hub.gh_total SET count = count + 1 WHERE figure = 'reason' AND name = 'tie'")
    writer.execute(
        "INSERT INTO hub.gh_count (day, outcome, name, count) VALUES (%s, 'skipped', 'push', 2)", (NOW.date(),)
    )
    assert checked(writer, 3) == [
        {"figure": "count", "label": "skipped", "name": totals.OTHER, "total": 0, "rows": 2},
        {"figure": "reason", "label": "pull", "name": "tie", "total": 6, "rows": 5},
    ]
    retotal(writer)
    assert checked(writer) == []


def test_a_close_moves_the_total_by_every_reason_it_closes(writer: Connection) -> None:
    """The total moves by the rows a statement closed, not by one per kind and cause."""
    subject = store.Subject("comment", 41, 7, "invented-org")
    for _ in range(2):  # two open reasons of one cause, which the projector never opens but a total must follow
        store.open_reason(writer, subject, "failed", 1, NOW)
    store.open_reason(writer, subject, "tie", 1, NOW)
    store.open_reason(writer, store.Subject("comment", 41, 7, "other-owner"), "tie", 1, NOW)  # another owner's row
    assert total(writer, "reason", "comment", "failed") == 2
    writer.execute(store.CLOSE, (NOW, 2, "comment", 41, "invented-org"))
    assert (total(writer, "reason", "comment", "failed"), total(writer, "reason", "comment", "tie")) == (0, 1)
    writer.execute(store.CLOSE, (NOW, 2, "comment", 41, "other-owner"))
    assert (total(writer, "reason", "comment", "failed"), total(writer, "reason", "comment", "tie")) == (0, 0)


def test_a_page_moves_on_however_many_owners_hold_open_reasons_of_one_object(writer: Connection) -> None:
    """Five owners' rows of one repository ID and the ID itself each get the reason `moved` from `store.MOVED`
    (ADR-2032 S3b): one object holds more open reasons than a page reads, which pages by object could never pass; by
    the reasons' ID every page moves on, and the check counts each reason once."""
    marked: list[str | None] = [f"owner-{number}" for number in range(1, 6)]
    marked.append(None)  # the reason without an owner of an ID more owners hold than one step decides
    ids = [UUID(int=number) for number in range(1, len(marked) + 1)]
    writer.execute(store.MOVED, {"object": 7, "seq": 3, "now": NOW, "ids": ids, "owners": marked})
    assert total(writer, "reason", "repository", "moved") == len(marked)
    for page in (1, 2, len(marked), totals.PAGE):
        assert checked(writer, page) == []
    writer.execute("UPDATE hub.gh_total SET count = count - 1 WHERE figure = 'reason' AND name = 'moved'")
    drift = {"figure": "reason", "label": "repository", "name": "moved", "total": len(marked) - 1, "rows": len(marked)}
    assert checked(writer, 2) == [drift]
    retotal(writer)


def _moved(subject: str, cause: str, rows: int) -> dict[str, Any]:
    return {
        "day": NOW.date(),
        "subject": subject,
        "found": [],
        "found_counts": [],
        "figures": ["difference"],
        "names": [cause],
        "counts": [rows],
    }


def test_the_command_checks_the_totals_and_exits_1_on_a_drift(
    migrated_db: HubDatabase, writer: Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in hub_environ(migrated_db).items():
        monkeypatch.setenv(name, value)
    projector.count(writer, "projected", "pull_request", NOW)
    assert cli.totals_command(None) == 0  # type: ignore[arg-type]
    assert json.loads(capsys.readouterr().out) == {"drift": []}
    writer.execute("UPDATE hub.gh_total SET count = 5 WHERE figure = 'count'")
    assert cli.totals_command(None) == cli.EXIT_DRIFT  # type: ignore[arg-type]
    drift = json.loads(capsys.readouterr().out)["drift"]
    assert drift == [{"figure": "count", "label": "projected", "name": "pull_request", "total": 5, "rows": 1}]
    retotal(writer)
    for name in hub_environ(migrated_db):
        monkeypatch.delenv(name, raising=False)
    assert cli.totals_command(None) == cli.EXIT_USAGE  # type: ignore[arg-type]
    for name, value in hub_environ(migrated_db).items():
        monkeypatch.setenv(name, value)

    def unreachable(*_: Any, **__: Any) -> Any:
        raise PoolTimeout("no connection")

    monkeypatch.setattr(cli, "open_pool", unreachable)
    assert cli.totals_command(None) == cli.EXIT_UNAVAILABLE  # type: ignore[arg-type]
    assert "not reachable" in capsys.readouterr().err


def test_the_check_reads_one_snapshot(writer: Connection, migrated_db: HubDatabase) -> None:
    """A count committed while a check runs is in neither its rows nor its totals."""
    with writer.transaction():
        writer.execute(totals.SNAPSHOT)
        writer.execute(totals.STORED).fetchall()
        with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
            projector.count(other, "projected", "pull_request", NOW)
        assert totals.check(writer) == []
        assert scalar(writer, "SELECT count(*) FROM hub.gh_count") == 0
