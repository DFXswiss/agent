"""U-HUB-evaluation: `agent-hub evaluation self-merge` on PostgreSQL (`agent_hub.evaluation.replay`) - the stored
decisions of a pull request put together again from the row history, the heads the hub would have merged by itself, what
happened to them, an open merge blocker as the command's failure, and the pages of its reads."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import PoolTimeout

from agent_hub.cli import build_parser
from agent_hub.crypto.ids import uuid7
from agent_hub.evaluation import cli, replay
from tests.platform.hub.conftest import HubDatabase, hub_environ

Connection = psycopg.Connection[Any]
ORG = UUID("01930000-0000-7000-8000-000000000002")
A, B = "a" * 40, "b" * 40
DECISION, BLOCKERS_TOTAL = "20261222132748_e93_pull_decision", "20261229125830_decision_blockers_total"
"""The migrations of the stored decision and of the number of its blockers."""


def _migration(stem: str) -> str:
    return files("agent_hub.db").joinpath("migrations", f"{stem}.sql").read_text(encoding="utf-8")


def _now() -> datetime:
    return datetime.now(UTC)  # the row history is written with the database's own clock


def _repo(owner: Connection, name: str = "example-org/one") -> UUID:
    repo = UUID(str(uuid7()))
    owner.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private,"
        " default_branch, coordinated) VALUES (%s, %s, %s, %s, 'ok', 60, false, 'develop', true)",
        (repo, ORG, name, _now() - timedelta(days=9)),
    )
    return repo


def _pull(
    owner: Connection, repo: UUID, number: int, *, state: str = "open", head: str = A, base: str = "develop"
) -> None:
    ended = _now()
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, merged_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
        " VALUES (%s, %s, %s, %s, 'Invented change', 'dev-one', false, %s, %s, 'feature/x', %s, %s, %s, %s, %s,"
        " 'merge_ready', true, true, false, %s, 'reconcile')",
        (
            uuid7(),
            ORG,
            repo,
            number,
            state,
            base,
            head,
            ended,
            ended,
            ended if state == "merged" else None,
            None if state == "open" else ended,
            ended,
        ),
    )


def _decide(owner: Connection, repo: UUID, number: int, *decisions: tuple[str, str | None, str, list[str]]) -> None:
    """Store `decisions` (head, assessed head, verdict, failing rules) one after the other, as the job does."""
    for head, assessed, verdict, blockers in decisions:
        owner.execute(
            "INSERT INTO hub.core_pull_decision (repo_id, number, org_id, head_sha, assessed_sha, verdict, blockers,"
            " rule_version, assessed_at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'v', %s)"
            " ON CONFLICT (repo_id, number) DO UPDATE SET head_sha = EXCLUDED.head_sha,"
            " assessed_sha = EXCLUDED.assessed_sha, verdict = EXCLUDED.verdict, blockers = EXCLUDED.blockers,"
            " assessed_at = EXCLUDED.assessed_at",
            (repo, number, ORG, head, assessed, verdict, blockers, _now()),
        )


def _record(
    owner: Connection,
    repo: UUID,
    number: int,
    run: int,
    *,
    head: str = A,
    blockers: int = 0,
    ago: timedelta = timedelta(0),
) -> None:
    owner.execute(
        "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
        " passes, models, blockers, todos, hints) VALUES (%s, %s, %s, %s, %s, 'review', %s, %s, %s, %s, %s, 1,"
        " ARRAY['model-one'], %s, 0, 0)",
        (uuid7(), ORG, uuid7(), repo, number, head, uuid7(), uuid7(), _now() - ago, run, blockers),
    )


def _report(connection: Connection, page: int = replay.PAGE, days: int = 1) -> replay.Report:
    with connection.transaction():
        return replay.report(connection, _now() - timedelta(days=days), page)


ENDED = (A, None, "ended", list[str]())


def test_a_finished_draft_merged_at_the_same_head(owner: Connection, writer: Connection) -> None:
    repo = _repo(owner)
    _pull(owner, repo, 7, state="merged")
    _decide(
        owner,
        repo,
        7,
        (A, None, "unknown", ["facts"]),
        (A, A, "wait", ["draft", "review1", "checks"]),
        (A, A, "wait", ["draft"]),
        (A, A, "person", []),
        ENDED,
    )
    _record(owner, repo, 7, 1)
    _record(owner, repo, 7, 2)
    found = _report(writer)
    assert found.counts == {"pulls": 1, "merged_same_head": 1}
    (line,) = found.pulls
    assert (line["repo"], line["number"], line["state"]) == ("example-org/one", 7, "merged")
    (head,) = line["heads"]
    assert head["head_sha"] == A
    assert head["draft"] is True  # finished as a draft first, once
    assert (head["outcome"], head["review_records"], head["open_blockers"]) == ("merged_same_head", 2, 0)
    assert "merged_unfinished" not in line


def test_a_head_that_never_held_is_no_finished_head(owner: Connection, writer: Connection) -> None:
    """A failing rule, a decision of another head and one without facts finish nothing; the merge a person made then
    names what failed last."""
    repo = _repo(owner)
    _pull(owner, repo, 7, state="merged")
    _decide(
        owner,
        repo,
        7,
        (A, None, "unknown", []),
        (A, B, "wait", ["draft"]),
        (A, A, "blocked", ["draft_hold"]),
        (A, A, "wait", ["review2", "checks"]),
        ENDED,
    )
    found = _report(writer)
    assert found.counts == {"pulls": 1, "merged_unfinished": 1}
    assert found.pulls[0]["heads"] == []
    assert found.pulls[0]["merged_unfinished"] == {"verdict": "wait", "blockers": ["review2", "checks"]}


def test_a_missing_review_2_holds_nothing_where_it_follows_the_merge(owner: Connection, writer: Connection) -> None:
    """By the organization's setting (`agent_hub.automerge.mergerules`), also while the switch is off: Review 1 and the
    checks finish the head, a merge blocker of its later Review 2 is counted apart, and one of Review 1 stays an open
    one. A merge blocker a Review 2 recorded before the merge is an open one too (10, red before: DFXswiss/agent#3120
    counted as no failure), and a head whose decision already named it was never finished (11)."""
    repo = _repo(owner, "dfxswiss/agent")
    owner.execute(
        "INSERT INTO hub.core_merge_rule (org_id, repo, base, merge_after, pulls, set_at)"
        " VALUES (%s, 'dfxswiss/agent', 'develop', 'review1', 'all', now())",
        (ORG,),
    )
    failing = {7: ["review2"], 8: ["draft", "review2"], 9: ["review1", "merge_blockers"], 10: ["review2"],
               11: ["review2", "merge_blockers"]}  # fmt: skip
    for number, base_rules in failing.items():
        _pull(owner, repo, number, state="merged")
        _decide(owner, repo, number, (A, A, "wait", base_rules), ENDED)
        _record(owner, repo, number, 1, blockers=int(number == 8))
        _record(owner, repo, number, 2, blockers=1, ago=timedelta(minutes=3 * (number == 10)))
    found = _report(writer)
    assert found.counts == {
        "pulls": 5, "merged_same_head": 3, "review2_blockers": 2, "open_blockers": 2, "merged_unfinished": 2
    }  # fmt: skip
    names = ("open_blockers", "review2_blockers")
    counted = {line["number"]: [tuple(head[name] for name in names) for head in line["heads"]] for line in found.pulls}
    assert counted == {7: [(0, 1)], 8: [(1, 1)], 9: [], 10: [(1, 0)], 11: []}


def test_a_missing_review_2_holds_nothing_for_a_released_pull_request(owner: Connection, writer: Connection) -> None:
    """ADR-1153, amendment of 2026-12-30: an admin's release counts as the setting does, for its pull request alone."""
    repo = _repo(owner)
    for number in (7, 8):
        _pull(owner, repo, number, state="merged")
        _decide(owner, repo, number, (A, A, "wait", ["review2"]), ENDED)
        _record(owner, repo, number, 1)
    owner.execute(
        "INSERT INTO hub.core_pull_merge_release (repo_id, number, org_id, released, set_by, set_at, pull_created_at,"
        " pull_author) SELECT p.repo_id, p.number, %s, true, %s, now(), p.created_at, p.author FROM hub.core_pull p"
        " WHERE p.repo_id = %s AND p.number = 7",
        (ORG, uuid7(), repo),
    )
    assert _report(writer).counts == {"pulls": 2, "merged_same_head": 1, "merged_unfinished": 1}


def test_a_finished_head_a_newer_one_replaced(owner: Connection, writer: Connection) -> None:
    repo = _repo(owner)
    _pull(owner, repo, 7, head=B)
    _decide(owner, repo, 7, (A, A, "wait", ["draft"]), (B, B, "wait", ["draft", "review1"]), (B, B, "merge", []))
    found = _report(writer)
    assert found.counts == {"pulls": 1, "replaced": 1, "not_merged": 1}
    assert [(head["head_sha"], head["outcome"]) for head in found.pulls[0]["heads"]] == [
        (A, "replaced"),
        (B, "not_merged"),
    ]


def test_only_the_pull_requests_into_the_default_branch_of_the_period(owner: Connection, writer: Connection) -> None:
    repo = _repo(owner)
    _pull(owner, repo, 7, base="staging")
    _pull(owner, repo, 8, state="closed")
    owner.execute("UPDATE hub.core_pull SET closed_at = now() - interval '5 days' WHERE number = 8")
    for number in (7, 8):
        _decide(owner, repo, number, (A, A, "merge", []))
    assert _report(writer) == replay.Report()


def test_the_pages_answer_the_same_as_one_read(owner: Connection, writer: Connection) -> None:
    for name in ("example-org/one", "example-org/two"):
        repo = _repo(owner, name)
        for number in (7, 8, 9):
            _pull(owner, repo, number, state="merged")
            _decide(owner, repo, number, (A, A, "wait", ["draft", "checks"]), (A, A, "wait", ["draft"]), ENDED)
            _record(owner, repo, number, 1)
    whole = _report(writer)
    assert whole.counts == {"pulls": 6, "merged_same_head": 6}
    assert _report(writer, page=1) == whole
    assert _report(writer, page=2) == whole


def _undo_blockers_total(owner: Connection) -> None:
    """The table as it was before the migration `BLOCKERS_TOTAL`: no column, no trigger that counts, and the history
    trigger of the migration that created the table."""
    owner.execute("DROP TRIGGER core_pull_decision_blockers_total ON hub.core_pull_decision")
    owner.execute("DROP FUNCTION hub.core_pull_decision_blockers_total()")
    owner.execute("DROP TRIGGER core_pull_decision_history ON hub.core_pull_decision")
    owner.execute("ALTER TABLE hub.core_pull_decision DROP COLUMN blockers_total")
    kept = "CREATE TRIGGER core_pull_decision_history "
    owner.execute(kept + _migration(DECISION).split(kept, 1)[1].split(";", 1)[0])


@pytest.mark.parametrize("bumped", [True, False])
def test_the_fill_of_the_number_of_blockers_is_no_decision(owner: Connection, writer: Connection, bumped: bool) -> None:
    """The migration `BLOCKERS_TOTAL` itself over decisions stored before it: each row gets its number, nothing else of
    it moves, no version is kept and the report stays the same. Without the column among the bump columns of the history
    trigger (`bumped` false) the same fill keeps a version of every row, so this test sees one."""
    _undo_blockers_total(owner)
    repo = _repo(owner)
    for number in (7, 8, 9):
        _pull(owner, repo, number)
    _decide(owner, repo, 7, (A, A, "wait", ["draft", "checks"]), (A, A, "wait", ["draft"]))
    _decide(owner, repo, 8, (A, A, "wait", ["review1", "checks", "draft"]))
    _decide(owner, repo, 9, (A, A, "merge", []))
    since = _now() - timedelta(days=1)

    def stored() -> tuple[Any, Any, replay.Report]:
        rows = "SELECT to_jsonb(d) - 'blockers_total' FROM hub.core_pull_decision d ORDER BY number"
        history = "SELECT to_jsonb(h) FROM hub.row_history h WHERE table_name = 'core_pull_decision' ORDER BY id"
        with writer.transaction():
            found = replay.report(writer, since)
        return owner.execute(rows).fetchall(), owner.execute(history).fetchall(), found

    rows, history, found = stored()
    assert len(history) == 1  # the decision of 7 that its second one replaced
    assert found.counts == {"pulls": 3, "not_merged": 2}
    text = _migration(BLOCKERS_TOTAL)
    listed = ",source_changed_at,blockers_total'"
    assert text.count(listed) == 1
    owner.execute(text if bumped else text.replace(listed, ",source_changed_at'"))
    totals = owner.execute("SELECT number, blockers_total FROM hub.core_pull_decision ORDER BY number").fetchall()
    assert totals == [(7, 1), (8, 3), (9, 0)]
    after = stored()
    assert after[0] == rows
    assert len(after[1]) == len(history) + (0 if bumped else 3)
    if bumped:
        assert after == (rows, history, found)


def test_the_command_prints_the_lines_and_fails_on_an_open_blocker(
    migrated_db: HubDatabase, owner: Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name, value in hub_environ(migrated_db).items():
        monkeypatch.setenv(name, value)
    args = build_parser().parse_args(["evaluation", "self-merge", "--days", "2"])
    repo = _repo(owner)
    _pull(owner, repo, 7)
    _decide(owner, repo, 7, (A, A, "wait", ["draft"]))
    assert args.handler(args) == 0
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [line.get("number") for line in lines] == [7, None]
    assert lines[1] == {"counts": {"pulls": 1, "not_merged": 1}, "days": 2}
    _record(owner, repo, 7, 2, blockers=1)
    assert args.handler(args) == cli.EXIT_BLOCKER
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["heads"][0]["open_blockers"] == 1
    assert lines[1]["counts"]["open_blockers"] == 1

    def unreachable(*_: Any, **__: Any) -> Any:
        raise PoolTimeout("no connection")

    monkeypatch.setattr(cli, "open_pool", unreachable)
    assert args.handler(args) == cli.EXIT_UNAVAILABLE
    for name in hub_environ(migrated_db):
        monkeypatch.delenv(name, raising=False)
    assert args.handler(args) == cli.EXIT_USAGE
    with pytest.raises(SystemExit):
        build_parser().parse_args(["evaluation", "self-merge", "--days", "31"])
