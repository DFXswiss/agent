"""The rebuild of the mirror by its own projector (ADR-2032 S3a, `agent_hub.ghmirror.rebuild`, `.cli`) on a real
PostgreSQL: an operator's request, the clearing in batches and the replay end in the very rows the projector wrote
(their digest), repair a damaged row, write no second event, reason or count, pause the comparison, and hold no hub
write and no step of the projector longer than 100 ms."""

from __future__ import annotations

import argparse
import json
import threading
from datetime import timedelta
from typing import Any

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Repo
from agent_hub.backup import rebuild as backup_rebuild
from agent_hub.ghmirror import cli, compare, facts, projector, rebuild, store
from agent_hub.registry import CLI, PROJECTION_REBUILDERS, callables, merge_mappings
from tests.platform.hub.conftest import FIXED_NOW, HubDatabase, hub_environ
from tests.platform.hub.ghmirror.support import (
    APP_HOOK,
    Connection,
    Sent,
    both,
    deliver,
    double,
    one,
    project_all,
    pull,
    review_text,
    stored,
    stored_body,
)

NOW = FIXED_NOW
FIRST = review_text("first-no-defect.txt")
SECOND = review_text("second-no-defect.txt")
KEPT = (
    "SELECT (SELECT count(*) FROM hub.gh_sync_reason), (SELECT count(*) FROM hub.gh_sync_reason"
    " WHERE closed_at IS NULL), (SELECT sum(count) FROM hub.gh_count), (SELECT count(*) FROM hub.gh_pull_event)"
)
"""What a rebuild never writes again: the reasons, the counts and the events."""


def digests(writer: Connection) -> dict[str, str]:
    """The digest of each table the projector rebuilds (the digest of `agent-hub rebuild-projections --check`)."""
    with writer.transaction():
        return {table: backup_rebuild.digest(writer, table) for table in MIRROR_TABLES}


MIRROR_TABLES = ("gh_repo", "gh_pull", "gh_label", "gh_comment", "gh_a38_review")
"""The mirror's tables of the class `projection` (`agent_hub.storage.history`), named here, not taken from the code."""


def history(writer: Connection) -> None:
    """Deliveries of every kind, ties, a deletion through the App's hook alone, a failure and a fact from the future."""
    repo = double()
    other = Repo("Other-Org", "Copy", 8, 80, "Organization", False, "main", None, 0)
    broken = gh.pull_request(repo, pull(13), "opened", 2000)
    broken["pull_request"] = {**broken["pull_request"], "updated_at": None}
    sent = [
        *both("pull_request", gh.pull_request(repo, pull(labels=["a"]), "opened", 2000)),
        *both("pull_request", gh.pull_request(repo, pull(labels=["b"]), "labeled", 2000)),
        *both("pull_request", gh.pull_request(repo, pull(draft=True), "converted_to_draft", 3000)),
        *both("issue_comment", gh.issue_comment(repo, 12, "created", 3500, comment=41, body=FIRST)),
        *both("issue_comment", gh.issue_comment(repo, 12, "edited", 3600, comment=41, body=SECOND)),
        *both("issue_comment", gh.issue_comment(repo, 3, "created", 3500, pull=False, comment=42, body="x")),
        Sent("issue_comment", gh.issue_comment(repo, 3, "deleted", 3800, pull=False, comment=42, body="x"), APP_HOOK),
        *both("label", gh.label(repo, "ready", "created")),
        *both("label", gh.label(repo, "ready", "edited", color="00ff00")),
        Sent("pull_request", gh.pull_request(other, pull(15), "opened", 9000)),
        Sent("pull_request", gh.pull_request(repo, pull(16), "opened", int(NOW.timestamp()) + 3600)),
        Sent("pull_request", broken),
        Sent("pull_request", gh.pull_request(repo, pull(id=9999), "opened", 2000)),  # its number held: it fails
        Sent("check_run", gh.event_payload("check_run", repo)),
    ]
    stored_body(writer, "pull_request", b"not json", NOW)
    deliver(writer, sent, NOW)


def rebuilt(writer: Connection, now: Any = NOW) -> list[projector.Step]:
    """Request a rebuild and let the projector take every step until it waits again."""
    with writer.transaction():
        cli.request_rebuild(writer, now)
    return project_all(writer, now)


def test_the_mirror_is_no_projection_of_rebuild_projections_and_has_its_own_command() -> None:
    assert "ghmirror" not in merge_mappings(PROJECTION_REBUILDERS)
    assert ("ghmirror", cli.register) in callables(CLI)
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers())
    assert parser.parse_args(["ghmirror", "rebuild"]).handler is cli.rebuild_command


def test_a_rebuild_ends_in_the_rows_the_projector_wrote_and_writes_no_second_event_reason_or_count(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rebuild, "BATCH", 2)
    history(writer)
    position = one(writer, "SELECT seq FROM hub.gh_position WHERE name = 'projector'")[0]
    before, kept = digests(writer), one(writer, KEPT)
    steps = rebuilt(writer)
    assert steps[0] == projector.Step(0, "rebuild", "start")
    cleared = [step.name for step in steps if step.outcome == "rebuild"]
    assert cleared[-1] == "cleared"
    assert set(cleared[1:-1]) == set(rebuild.TABLES)
    replayed = [step for step in steps if step.outcome == "replayed"]
    assert [step.seq for step in replayed] == list(range(1, position + 1))
    assert digests(writer) == before
    assert one(writer, KEPT) == kept
    assert one(
        writer, "SELECT seq, replay_until, clearing, rebuild_requested_at FROM hub.gh_position WHERE name = 'projector'"
    ) == (position, None, False, None)
    again = rebuilt(writer, NOW + timedelta(minutes=1))  # idempotent
    assert len(again) == len(steps)
    assert (digests(writer), one(writer, KEPT)) == (before, kept)


def test_a_replayed_fact_writes_its_rows_and_its_event_once_and_opens_no_reason(writer: Connection) -> None:
    one_way = gh.pull_request(double(), pull(labels=["a"]), "labeled", 3000)
    other = gh.pull_request(double(), pull(labels=["b"]), "labeled", 3000)
    future = gh.pull_request(double(), pull(), "edited", int(NOW.timestamp()) + 3600)
    with writer.transaction():
        for payload in (one_way, gh.through_app(one_way, 1), other, future):
            found = facts.read("pull_request", payload)
            assert store.apply(writer, found, store.Delivery(1, NOW), NOW, record=False).ties == []
    assert one(writer, "SELECT count(*) FROM hub.gh_pull") == (1,)
    events = "SELECT action, at FROM hub.gh_pull_event ORDER BY at, action"
    assert [row[0] for row in writer.execute(events).fetchall()] == ["labeled", "edited"]  # one copy over two hooks
    for table in ("gh_sync_reason", "gh_count"):
        assert one(writer, f"SELECT count(*) FROM hub.{table}") == (0,), table


def _failing_for(monkeypatch: pytest.MonkeyPatch, seqs: set[int]) -> None:
    """Let `store.apply` fail with an ordinary exception - a programming error of the projector - for the deliveries
    `seqs`, as the first projection met it."""
    applied = store.apply

    def apply(connection: Connection, found: Any, delivery: store.Delivery, now: Any, **kwargs: Any) -> Any:
        if delivery.seq in seqs:
            raise RuntimeError("a programming error, fixed later")
        return applied(connection, found, delivery, now, **kwargs)

    monkeypatch.setattr(store, "apply", apply)


def test_a_rebuild_repairs_a_delivery_that_failed_at_its_first_projection(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = stored(writer, Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000)), NOW)
    _failing_for(monkeypatch, {first})
    assert [step.outcome for step in project_all(writer, NOW)] == ["failed"]
    deliver(writer, both("pull_request", gh.pull_request(double(), pull(14), "opened", 2000)), NOW)
    monkeypatch.undo()  # the error is fixed
    reasons = "SELECT kind, object_id, cause, closed_seq FROM hub.gh_sync_reason ORDER BY seq"
    assert writer.execute(reasons).fetchall() == [("pull", 1212, "failed", None)]
    assert one(writer, "SELECT count(*) FROM hub.gh_pull_event WHERE pull_id = 1212") == (0,)
    counted = one(writer, "SELECT sum(count) FILTER (WHERE outcome = 'failed'), sum(count) FROM hub.gh_count")
    for when in (NOW, NOW + timedelta(minutes=1)):  # a second rebuild changes nothing more
        rebuilt(writer, when)
        assert one(writer, "SELECT count(*) FROM hub.gh_pull WHERE id = 1212") == (1,)
        assert one(writer, "SELECT count(*) FROM hub.gh_pull_event") == (2,)  # 1212's once, 1214's once over 2 hooks
        assert writer.execute(reasons).fetchall() == [("pull", 1212, "failed", first)]
        assert one(writer, "SELECT sum(count) FILTER (WHERE outcome = 'failed'), sum(count) FROM hub.gh_count") == (
            counted
        )  # the counts stay as first counted


def test_a_replay_closes_no_reason_of_a_later_delivery_that_fails_again(writer: Connection) -> None:
    broken = gh.pull_request(double(), pull(), "edited", 3000)
    broken["pull_request"] = {**broken["pull_request"], "updated_at": None}
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))], NOW)
    late = deliver(writer, [Sent("pull_request", broken)], NOW)[0].seq
    open_reasons = "SELECT cause, seq FROM hub.gh_sync_reason WHERE closed_at IS NULL"
    assert writer.execute(open_reasons).fetchall() == [("field_missing", late)]
    rebuilt(writer)
    assert writer.execute(open_reasons).fetchall() == [("field_missing", late)]


def test_a_replay_closes_no_reason_of_a_delivery_whose_fact_loses_a_tie(
    writer: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    payloads = [gh.pull_request(double(), pull(labels=[name]), "labeled", 2000) for name in ("a", "b")]
    larger, smaller = sorted(
        payloads, key=lambda payload: facts.fact_digest(facts.read("pull_request", payload).pull), reverse=True
    )
    deliver(writer, [Sent("pull_request", larger)], NOW)
    losing = stored(writer, Sent("pull_request", smaller), NOW)
    _failing_for(monkeypatch, {losing})
    assert [step.outcome for step in project_all(writer, NOW)] == ["failed"]
    monkeypatch.undo()
    open_reasons = "SELECT cause, seq FROM hub.gh_sync_reason WHERE closed_at IS NULL"
    assert writer.execute(open_reasons).fetchall() == [("failed", losing)]
    rebuilt(writer)  # the replay reads the losing fact now and keeps the larger digest: nothing written, none closed
    assert writer.execute(open_reasons).fetchall() == [("failed", losing)]


@pytest.mark.parametrize("cause", ["failed", "field_missing"])
def test_a_replay_records_no_reason_again_that_a_newer_fact_closed(
    writer: Connection, monkeypatch: pytest.MonkeyPatch, cause: str
) -> None:
    payload = gh.pull_request(double(), pull(), "opened", 2000)
    if cause == "field_missing":
        payload["pull_request"] = {**payload["pull_request"], "updated_at": None}
    first = stored(writer, Sent("pull_request", payload), NOW)
    _failing_for(monkeypatch, {first} if cause == "failed" else set())
    project_all(writer, NOW)
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "edited", 3000))], NOW)
    reasons = "SELECT cause, closed_at IS NOT NULL FROM hub.gh_sync_reason"
    assert writer.execute(reasons).fetchall() == [(cause, True)]
    kept = one(writer, KEPT)
    rebuilt(writer)  # the first delivery fails again in the replay
    assert writer.execute(reasons).fetchall() == [(cause, True)]
    assert one(writer, KEPT) == kept


def test_an_open_tie_stays_open_through_a_rebuild_and_the_comparison_reads_it(
    writer: Connection, owner: Connection
) -> None:
    deliver(
        writer,
        [
            Sent("pull_request", gh.pull_request(double(), pull(labels=["a"]), "labeled", 2000)),
            Sent("pull_request", gh.pull_request(double(), pull(labels=["b"]), "labeled", 2000)),
            Sent("pull_request", gh.pull_request(double(), pull(labels=["a"]), "labeled", 2000), APP_HOOK),
        ],
        NOW,
    )  # whichever digest is the larger, one of the three keeps the held row: the replay meets a kept tie too
    rebuilt(writer)
    assert one(writer, "SELECT cause, closed_at FROM hub.gh_sync_reason") == ("tie", None)
    org = "01a2a000-0000-7000-8000-0000000000c0"
    repo = one(
        owner,
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (gen_random_uuid(), %s,"
        " 'invented-org/mirror', now()) RETURNING id",
        org,
    )[0]
    pull_id = one(
        owner,
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, labels, state, base, head,"
        " head_sha, created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (gen_random_uuid(), %s, %s, 12, 'Invented', 'dev-one', false, '{c}', 'open', 'develop', 'feature',"
        " %s, now(), now(), 'waiting', true, false, false, now(), 'reconcile') RETURNING id",
        org,
        repo,
        "a" * 40,
    )[0]
    with writer.transaction():
        compare.compare_page(writer, "pull", NOW)
    assert one(writer, "SELECT cause FROM hub.gh_compare WHERE id = %s", pull_id) == ("tie",)


def test_the_future_margin_is_measured_from_the_arrival_also_in_a_replay(writer: Connection) -> None:
    """Projected an hour after the arrival, a fact ten minutes after the arrival is refused and one four minutes after
    it is taken; the replay of a rebuild two hours later takes and refuses the same."""
    arrival = NOW
    near = int((arrival + timedelta(minutes=4)).timestamp())
    far = int((arrival + timedelta(minutes=10)).timestamp())
    stored(writer, Sent("pull_request", gh.pull_request(double(), pull(12), "opened", near)), arrival)
    stored(writer, Sent("pull_request", gh.pull_request(double(), pull(13), "opened", far)), arrival)
    project_all(writer, arrival + timedelta(hours=1))
    taken = "SELECT number FROM hub.gh_pull ORDER BY number"
    assert writer.execute(taken).fetchall() == [(12,)]
    assert one(writer, "SELECT object_id, cause FROM hub.gh_sync_reason WHERE closed_at IS NULL") == (1213, "future")
    rebuilt(writer, arrival + timedelta(hours=2))
    assert writer.execute(taken).fetchall() == [(12,)]


PROGRESS = "SELECT clear_table, cleared_through FROM hub.gh_position WHERE name = 'projector'"


def test_a_step_of_the_clearing_deletes_forward_from_its_table_s_last_id_and_the_next_table_from_its_start(
    writer: Connection, owner: Connection
) -> None:
    digest = b"\x00" * 32
    for number in range(1, 6):
        owner.execute(
            "INSERT INTO hub.gh_label (id, repository_id, name, fact_digest, seq, written_at, source)"
            " VALUES (%s, 7, %s, %s, 1, now(), 'delivery')",
            (number, f"l{number}", digest),
        )
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(labels=[]), "opened", 2000))], NOW)
    writer.execute(rebuild.START, (NOW,))
    with writer.transaction():
        assert rebuild.clear_step(writer, NOW, "gh_label", 3) == "gh_label"
    assert writer.execute("SELECT id FROM hub.gh_label ORDER BY id").fetchall() == [(1,), (2,), (3,)]
    assert one(writer, "SELECT clear_table, cleared_through FROM hub.gh_position WHERE name = 'projector'") == (
        "gh_label",
        5,
    )
    with writer.transaction():
        assert rebuild.clear_step(writer, NOW, "gh_label", 5) == "gh_pull"  # the next table from its start
    assert one(writer, "SELECT count(*) FROM hub.gh_pull") == (0,)


def test_the_clearing_goes_forward_by_key_while_another_snapshot_is_held(
    writer: Connection, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rebuild, "BATCH", 2)
    history(writer)
    before = digests(writer)
    with migrated_db.connect(migrated_db.writer_role) as reader:
        reader.execute("BEGIN ISOLATION LEVEL REPEATABLE READ")
        reader.execute("SELECT count(*) FROM hub.gh_comment").fetchone()  # the snapshot keeps every deleted row
        with writer.transaction():
            cli.request_rebuild(writer, NOW)
            projector.project_one(writer, NOW)
        progress = []
        while True:
            with writer.transaction():
                step = projector.project_one(writer, NOW)
            assert step is not None
            if step.name == "cleared":
                break
            progress.append(one(writer, PROGRESS))
        reader.rollback()
    assert progress[0][1] > 0  # the last cleared ID is kept from the first batch on
    for table in rebuild.TABLES:
        through = [after for name, after in progress if name == table]
        assert through == sorted(through), table  # each batch starts behind the one before
    project_all(writer, NOW)
    assert digests(writer) == before


def test_a_page_of_the_comparison_holds_back_a_rebuild_s_start_until_it_ends(
    writer: Connection, migrated_db: HubDatabase
) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))], NOW)
    with writer.transaction():
        cli.request_rebuild(writer, NOW)
    with migrated_db.connect(migrated_db.writer_role) as page:
        assert compare.compare_page(page, "pull", NOW) == 0  # a page in flight, its transaction open
        with migrated_db.connect(migrated_db.writer_role) as other:
            other.execute("SET lock_timeout = '100ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable), other.transaction():
                projector.project_one(other, NOW)
        page.commit()
    with writer.transaction():
        assert projector.project_one(writer, NOW) == projector.Step(0, "rebuild", "start")


def test_a_rebuild_repairs_a_damaged_mirror(writer: Connection, owner: Connection) -> None:
    history(writer)
    before = digests(writer)
    owner.execute("UPDATE hub.gh_pull SET draft = NOT draft")
    owner.execute("DELETE FROM hub.gh_label")
    owner.execute(
        "INSERT INTO hub.gh_label (id, repository_id, name, fact_digest, seq, written_at, source)"
        " VALUES (77, 7, 'stale', %s, 1, now(), 'delivery')",
        (b"\x00" * 32,),
    )
    owner.execute(
        "INSERT INTO hub.gh_comment (id, repository_id, number, target, created_at, text_digest, fact_digest, seq,"
        " as_of, written_at, source) VALUES (99, 7, 1, 'issue', now(), %s, %s, 1, now(), now(), 'delivery')",
        (b"\x00" * 32, b"\x00" * 32),
    )
    owner.execute("UPDATE hub.gh_repo SET written_at = now()")
    assert digests(writer) != before
    rebuilt(writer)
    assert digests(writer) == before


def test_a_delivery_after_the_request_is_projected_as_new_and_a_second_request_starts_again(
    writer: Connection,
) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))], NOW)
    with writer.transaction():
        assert cli.request_rebuild(writer, NOW) == {"position": 1, "rebuilding": False}
    late = stored(writer, Sent("pull_request", gh.pull_request(double(), pull(14), "opened", 2000)), NOW)
    with writer.transaction():
        assert projector.project_one(writer, NOW) == projector.Step(0, "rebuild", "start")
        assert cli.request_rebuild(writer, NOW) == {"position": 1, "rebuilding": True}
    steps = project_all(writer, NOW)
    assert [(step.seq, step.outcome) for step in steps if step.seq] == [(1, "replayed"), (late, "projected")]
    assert one(writer, "SELECT count(*) FROM hub.gh_pull") == (2,)
    assert one(writer, "SELECT sum(count) FROM hub.gh_count WHERE outcome = 'projected'") == (2,)
    assert one(writer, "SELECT replay_until, rebuild_requested_at FROM hub.gh_position WHERE name = 'projector'") == (
        None,
        None,
    )


def test_a_rebuild_of_an_empty_mirror_ends_at_once(writer: Connection) -> None:
    assert [step.name for step in rebuilt(writer)] == ["start", "cleared"]
    assert one(writer, "SELECT seq, replay_until, clearing FROM hub.gh_position WHERE name = 'projector'") == (
        0,
        None,
        False,
    )


def test_the_comparison_pauses_while_the_mirror_is_rebuilt(writer: Connection, owner: Connection) -> None:
    deliver(writer, [Sent("pull_request", gh.pull_request(double(), pull(), "opened", 2000))], NOW)
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (gen_random_uuid(),"
        " '01a2a000-0000-7000-8000-0000000000c0', 'invented-org/mirror', now())"
    )
    states = [
        "rebuild_requested_at = now()",
        "clearing = true, clear_table = 'gh_pull', cleared_through = 0",
        "replay_until = 1",
    ]
    for state in states:
        owner.execute(f"UPDATE hub.gh_position SET {state} WHERE name = 'projector'")
        with writer.transaction():
            assert compare.compare_page(writer, "pull", NOW) == 0
        owner.execute(
            "UPDATE hub.gh_position SET rebuild_requested_at = NULL, clearing = false, clear_table = NULL,"
            " cleared_through = NULL, replay_until = NULL"
            " WHERE name = 'projector'"
        )
    assert one(writer, "SELECT after_id, moved_at FROM hub.gh_position WHERE name = 'compare_pull'") == (None, None)


def test_no_hub_write_and_no_step_of_the_projector_waits_longer_than_100_ms_while_a_rebuild_runs(
    writer: Connection, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rebuild, "BATCH", 1)
    history(writer)
    with writer.transaction():
        cli.request_rebuild(writer, NOW)
    done = threading.Event()
    errors: list[BaseException] = []

    def run() -> None:
        try:
            with migrated_db.connect(migrated_db.writer_role, autocommit=True) as connection:
                while True:
                    with connection.transaction():
                        if projector.project_one(connection, NOW) is None:
                            break
        except BaseException as error:  # reported to the test's thread
            errors.append(error)
        finally:
            done.set()

    thread = threading.Thread(target=run)
    thread.start()
    writes = 0
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
        other.execute("SET lock_timeout = '100ms'")
        while not done.is_set() or writes == 0:
            stored(other, Sent("pull_request", gh.pull_request(double(), pull(30 + writes), "opened", 2000)), NOW)
            with other.transaction():
                projector.project_one(other, NOW)  # a second hub process: its try lock never waits
                other.execute(
                    "UPDATE hub.gh_compare SET since = since WHERE id = '01a2a000-0000-7000-8000-000000000000'"
                )
            writes += 1
    thread.join()
    assert errors == []
    assert writes > 0
    project_all(writer, NOW)  # the steps the second process left (it may have held the try lock at the thread's end)
    assert one(writer, "SELECT replay_until, clearing FROM hub.gh_position WHERE name = 'projector'") == (None, False)


def test_the_command_requests_a_rebuild_and_audits_it(
    migrated_db: HubDatabase, writer: Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in hub_environ(migrated_db).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(cli, "CLOCK", [lambda: NOW])
    assert cli.rebuild_command(None) == 0  # type: ignore[arg-type]
    assert json.loads(capsys.readouterr().out) == {"position": 0, "rebuilding": False}
    assert one(writer, "SELECT rebuild_requested_at FROM hub.gh_position WHERE name = 'projector'") == (NOW,)
    audited = one(writer, "SELECT actor_kind, action, target_kind, target_id FROM hub.audit ORDER BY seq DESC LIMIT 1")
    assert audited == ("operator", "ghmirror.rebuild", "gh_position", "projector")


def test_the_command_names_a_configuration_error_and_an_unreachable_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], migrated_db: HubDatabase
) -> None:
    for name in hub_environ(migrated_db):
        monkeypatch.delenv(name, raising=False)
    assert cli.rebuild_command(None) == cli.EXIT_USAGE  # type: ignore[arg-type]
    for name, value in hub_environ(migrated_db).items():
        monkeypatch.setenv(name, value)

    def unreachable(*_: Any, **__: Any) -> Any:
        raise PoolTimeout("no connection")

    monkeypatch.setattr(cli, "open_pool", unreachable)
    assert cli.rebuild_command(None) == cli.EXIT_UNAVAILABLE  # type: ignore[arg-type]
    assert "not reachable" in capsys.readouterr().err


def test_a_database_error_of_a_rebuild_step_rolls_it_back(writer: Connection, monkeypatch: pytest.MonkeyPatch) -> None:
    history(writer)
    with writer.transaction():
        cli.request_rebuild(writer, NOW)
        projector.project_one(writer, NOW)

    def cancelled(connection: Connection, *_: Any) -> str:
        connection.execute("SET LOCAL statement_timeout = '10ms'")
        connection.execute("SELECT pg_sleep(1)")
        return "never"

    monkeypatch.setattr(rebuild, "clear_step", cancelled)
    with pytest.raises(psycopg.errors.QueryCanceled), writer.transaction():
        projector.project_one(writer, NOW)
    assert one(writer, "SELECT clearing FROM hub.gh_position WHERE name = 'projector'") == (True,)
