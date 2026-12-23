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


def test_a_replayed_fact_writes_its_rows_only(writer: Connection) -> None:
    one_way = gh.pull_request(double(), pull(labels=["a"]), "labeled", 3000)
    other = gh.pull_request(double(), pull(labels=["b"]), "labeled", 3000)
    future = gh.pull_request(double(), pull(), "edited", int(NOW.timestamp()) + 3600)
    with writer.transaction():
        for payload in (one_way, other, future):
            found = facts.read("pull_request", payload)
            assert store.apply(writer, found, store.Delivery(1, NOW), NOW, record=False).ties == []
    assert one(writer, "SELECT count(*) FROM hub.gh_pull") == (1,)
    for table in ("gh_pull_event", "gh_sync_reason", "gh_count"):
        assert one(writer, f"SELECT count(*) FROM hub.{table}") == (0,), table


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
        "clearing = true",
        "replay_until = 1",
    ]
    for state in states:
        owner.execute(f"UPDATE hub.gh_position SET {state} WHERE name = 'projector'")
        with writer.transaction():
            assert compare.compare_page(writer, "pull", NOW) == 0
        owner.execute(
            "UPDATE hub.gh_position SET rebuild_requested_at = NULL, clearing = false, replay_until = NULL"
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

    def cancelled(connection: Connection, _now: Any) -> str:
        connection.execute("SET LOCAL statement_timeout = '10ms'")
        connection.execute("SELECT pg_sleep(1)")
        return "never"

    monkeypatch.setattr(rebuild, "clear_step", cancelled)
    with pytest.raises(psycopg.errors.QueryCanceled), writer.transaction():
        projector.project_one(writer, NOW)
    assert one(writer, "SELECT clearing FROM hub.gh_position WHERE name = 'projector'") == (True,)
